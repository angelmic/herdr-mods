"""Exercise Codex card creation and its Stop hook through their stdin interfaces."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "decision-file-guard.py"
QUESTION = "批准這份規格與拆票方式嗎？"
CHOICES = ["批准票單（建議）", "調整票單", "取消", "詳細解釋問題與選項"]
BODY = "先建立交易基準，再用相同案例檢查改動。\n\n[B′ 批准頁](https://example.com/review/b-prime)"


class CodexDecisionsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Path(self.directory.name).resolve() / "repo"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.env = {**os.environ, "HC_TERMINAL_ID": "t99", "CODEX_THREAD_ID": "session-1"}
        self.input = {"key": "ticket-split-v9", "question": QUESTION, "options": CHOICES, "body": BODY}
        self.folder = self.repo / ".decisions"

    def run_command(self, action, payload, cwd=None, **env):
        return subprocess.run(
            [sys.executable, str(HOOK), action], input=json.dumps(payload), capture_output=True,
            text=True, cwd=cwd or self.repo, env={**self.env, **env},
        )

    def create(self, payload=None, cwd=None, **env):
        result = self.run_command("create", payload if payload is not None else self.input, cwd, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return Path(result.stdout.strip())

    def stop(self, reply, terminal="t99", shell_session="", **overrides):
        event = {
            "hook_event_name": "Stop", "session_id": "session-1", "cwd": str(self.repo),
            "stop_hook_active": False, "last_assistant_message": reply,
            # Codex Stop can work from the message alone.
            "transcript_path": str(self.repo / "missing.jsonl"), **overrides,
        }
        result = self.run_command("--codex", event, HC_TERMINAL_ID=terminal, CODEX_THREAD_ID=shell_session)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout) if result.stdout.strip() else None

    def record(self, card, session, decision, note, details_request=""):
        return subprocess.run(
            [sys.executable, str(HOOK), "record", json.dumps({
                "path": str(card), "session_id": session, "decision": decision,
                "note": note, "details_request": details_request,
            })], cwd=self.repo, capture_output=True, text=True,
        )

    def receive(self, session, terminal="t99", *, work=False):
        result = subprocess.run(
            [sys.executable, str(HOOK), "receive", *(["--work"] if work else [])],
            capture_output=True, text=True, cwd=self.repo,
            env={**self.env, "CODEX_THREAD_ID": session, "HC_TERMINAL_ID": terminal},
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def prompt(self, session, shell_session="", terminal="t99", *, work=False):
        result = self.run_command("--codex-inbox", {
            "hook_event_name": "UserPromptSubmit", "session_id": session, "cwd": str(self.repo),
        }, CODEX_THREAD_ID=shell_session, HC_TERMINAL_ID=terminal)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        if not result.stdout:
            return []
        context = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(context["hookEventName"], "UserPromptSubmit")
        replies = json.loads(context["additionalContext"].split("\n", 1)[1])
        if not work:
            for reply in replies:
                reply.pop("work", None)
        return replies

    def work_command(self, action, reply, session="session-1"):
        return subprocess.run(
            [sys.executable, str(HOOK), action, reply["path"], reply["work"]["key"]],
            capture_output=True, text=True, cwd=self.repo,
            env={**self.env, "CODEX_THREAD_ID": session},
        )

    def test_preserves_question_options_context_and_approval_link_at_the_git_root(self):
        subdir = self.repo / "nested"
        subdir.mkdir()
        card = self.create(cwd=subdir)
        self.assertEqual(card.parent, self.folder)
        _, frontmatter, body = card.read_text().split("---\n", 2)
        meta = {key: json.loads(value) for key, value in (line.split(": ", 1) for line in frontmatter.splitlines())}
        self.assertEqual(meta["title"], QUESTION)
        self.assertEqual(meta["options"], CHOICES)
        self.assertEqual(meta["source"], "codex")
        self.assertEqual(meta["status"], "pending")
        self.assertEqual(meta["requester"], "t99")
        self.assertEqual(meta["session_id"], "session-1")
        self.assertEqual(body, BODY + "\n")

    def test_checked_record_rejects_changed_scope_without_saving_or_waking(self):
        card = self.create()
        original = card.read_bytes()
        altered = original.replace(QUESTION.encode(), "確認不同範圍？".encode()).replace(BODY.encode(), b"New scope.")
        card.write_bytes(altered)
        payload = {
            "path": str(card), "session_id": "session-1", "decision": CHOICES[0],
            "note": "test approval", "wake": True,
        }

        def record_checked(**fields):
            return subprocess.run(
                [sys.executable, str(HOOK), "record-checked", json.dumps({**payload, **fields})],
                cwd=self.repo, capture_output=True, text=True,
            )

        missing = record_checked()
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("snapshot is required", missing.stderr)
        stale = record_checked(expected_digest=hashlib.sha256(original).hexdigest())
        self.assertNotEqual(stale.returncode, 0)
        self.assertIn("decision changed", stale.stderr)
        self.assertEqual(card.read_bytes(), altered)
        self.assertEqual(self.receive("session-1"), [])
        self.assertEqual(list(card.parent.glob(".*.wake-*")), [])

        current = record_checked(expected_digest=hashlib.sha256(altered).hexdigest())
        self.assertEqual(current.returncode, 0, current.stderr)
        self.assertEqual(json.loads(current.stdout)["kind"], "decision")
        self.assertEqual(self.receive("session-1"), [
            {"path": str(card), "kind": "decision", "decision": CHOICES[0], "note": "test approval"},
        ])
        self.assertIn(b"New scope.", card.read_bytes())

    def test_repeated_creation_keeps_the_active_decision_and_the_archived_card(self):
        card = self.create()
        # Use the same format as the panel when it writes a decision.
        recorded = card.read_text().replace('status: "pending"', 'status: decided\ndecision: "rejected"')
        card.write_text(recorded)
        self.assertEqual(self.create({**self.input, "body": "Retry of approval"}), card)
        self.assertEqual(card.read_text(), recorded)
        done = self.folder / "done"
        done.mkdir()
        archived = card.rename(done / card.name)
        self.assertEqual(self.create(), archived)
        self.assertEqual(archived.read_text(), recorded)
        self.assertEqual(list(self.folder.glob("*.md")), [])

    def test_concurrent_retries_publish_one_complete_card(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            cards = list(pool.map(lambda _: self.create(), range(4)))
        self.assertEqual(list(self.folder.iterdir()), cards[:1])
        self.assertEqual(len(set(cards)), 1)
        self.assertIn(BODY, cards[0].read_text())

    def test_session_and_key_distinguish_cards(self):
        card = self.create()
        self.assertNotEqual(self.create(CODEX_THREAD_ID="session-2"), card)
        self.assertNotEqual(self.create({**self.input, "key": "ticket-split-v10"}), card)
        self.assertEqual(len(list(self.folder.glob("*.md"))), 3)

    def test_panel_replies_are_isolated_when_the_same_terminal_runs_two_sessions(self):
        first = self.create()
        second = self.create(CODEX_THREAD_ID="session-2")
        wrong = self.record(first, "session-2", "rejected", "Wrong session")
        self.assertNotEqual(wrong.returncode, 0)
        self.assertIn('status: "pending"', first.read_text())

        reason = "先保留現有拆票\n等另一份規格"
        self.assertEqual(self.record(first, "session-1", "rejected", reason).returncode, 0)
        self.assertEqual(self.prompt("session-2"), [])
        note = "Include a rollout check."
        self.assertEqual(self.record(second, "session-2", CHOICES[0], note).returncode, 0)

        # Session 1 resumes in t12 while session 2 occupies its old t99.
        self.assertEqual(self.prompt("session-1", terminal="t12"), [
            {"path": str(first), "kind": "decision", "decision": "rejected", "note": reason},
        ])
        self.assertEqual(self.prompt("session-2"), [
            {"path": str(second), "kind": "decision", "decision": CHOICES[0], "note": note},
        ])
        self.assertEqual(self.prompt("session-1", shell_session="session-2"), [])
        self.assertEqual(self.prompt(""), [])

    def test_lost_delivery_can_be_read_again_without_overwriting_or_recreating_the_answer(self):
        card = self.create()
        self.assertEqual(self.record(card, "session-1", "rejected", "Keep the current plan").returncode, 0)
        saved = card.read_bytes()
        # Discard the first hook output as if the turn was interrupted before consuming it.
        self.prompt("session-1")
        self.assertEqual(self.record(card, "session-1", "rejected", "Keep the current plan").returncode, 0)
        self.assertNotEqual(self.record(card, "session-1", CHOICES[0], "").returncode, 0)
        self.assertEqual(self.receive("session-1"), self.prompt("session-1"))
        self.assertEqual(card.read_bytes(), saved)

        [work_reply] = self.receive("session-1", work=True)
        done = card.parent / "done"
        done.mkdir()
        archived = card.rename(done / card.name)
        self.assertEqual(self.record(card, "session-1", "rejected", "Keep the current plan").returncode, 0)
        self.assertEqual(self.receive("session-1"), [])
        self.assertFalse(card.exists())
        self.assertEqual(archived.read_bytes(), saved)
        result = self.work_command("claim-work", work_reply)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["status"], "archived")

    def test_receive_waits_for_a_reply_on_the_active_turn(self):
        card = self.create()
        command = [sys.executable, str(HOOK), "receive", "--wait", "5"]
        with subprocess.Popen(command, cwd=self.repo, env=self.env, stdout=subprocess.PIPE, text=True) as receiver:
            self.assertEqual(self.record(card, "session-1", CHOICES[0], "Test while waiting").returncode, 0)
            stdout, _ = receiver.communicate(timeout=7)
            self.assertEqual(receiver.returncode, 0)
        self.assertEqual(json.loads(stdout), self.prompt("session-1"))
        self.assertEqual(json.loads(stdout)[0]["note"], "Test while waiting")

    def test_details_keeps_the_original_approval_pending_and_has_an_idempotent_ack(self):
        card = self.create()
        explanation = CHOICES[-1]
        self.assertEqual(self.record(card, "session-1", explanation, "Compare risks").stdout.strip(), "details")
        [request] = self.prompt("session-1", work=True)
        self.assertEqual(request["kind"], "details")
        self.assertEqual(request["note"], "Compare risks")
        self.assertIn('status: "pending"', card.read_text())
        self.assertIsNone(self.stop(QUESTION))
        self.assertEqual(self.create(), card)
        self.assertEqual(self.prompt("session-2"), [])
        self.assertEqual(self.record(card, "session-1", explanation, "Compare risks").returncode, 0)
        self.assertEqual(self.receive("session-1"), [request])
        self.assertEqual(self.receive("session-1", work=True), [request])
        self.assertNotIn("work", request)
        pending = {**request, "work": {"key": "0" * 64}}
        self.assertNotEqual(self.work_command("claim-work", pending).returncode, 0)

        ack = [sys.executable, str(HOOK), "ack-details", str(card), request["request"]]
        self.assertNotEqual(subprocess.run(ack, cwd=self.repo, capture_output=True,
                                          env={**self.env, "CODEX_THREAD_ID": "session-2"}).returncode, 0)
        for _ in range(2):
            subprocess.run(ack, cwd=self.repo, env=self.env, check=True)
        self.assertEqual(self.record(card, "session-1", explanation, "Compare risks").returncode, 0)
        self.assertEqual(self.prompt("session-1"), [])
        self.assertIn('status: "pending"', card.read_text())
        self.assertIn(BODY, card.read_text())
        self.assertEqual(self.record(card, "session-1", explanation, "Compare time", request["request"]).returncode, 0)
        [next_request] = self.receive("session-1")
        self.assertNotEqual(next_request["request"], request["request"])
        self.assertEqual(next_request["note"], "Compare time")
        self.assertEqual(self.record(card, "session-1", CHOICES[0], "").returncode, 0)
        self.assertEqual(self.receive("session-1")[0]["kind"], "decision")

    def test_ticket_split_allocates_only_once_after_approval_even_if_delivery_repeats(self):
        approved = self.create()
        rejected = self.create(CODEX_THREAD_ID="session-2")
        allocations = self.repo / "allocated-ids.jsonl"
        plan = self.repo / "split-plan.json"
        plan.write_text(json.dumps({"B-prime": "baseline", "C": "B-prime"}))
        def assigned():
            return [json.loads(row) for row in allocations.read_text().splitlines()] if allocations.exists() else []

        def apply_reply(reply, expected_status, session="session-1"):
            card = Path(reply["path"])
            _, header, _ = card.read_text().split("---\n", 2)
            frontmatter = dict(line.split(": ", 1) for line in header.splitlines())
            self.assertEqual(json.loads(frontmatter["status"]), "decided")
            self.assertEqual(json.loads(frontmatter["decision"]), reply["decision"])
            self.assertEqual(json.loads(frontmatter["note"]), reply["note"])
            claimed = self.work_command("claim-work", reply, session)
            self.assertEqual(claimed.returncode, 0, claimed.stderr)
            self.assertEqual(json.loads(claimed.stdout)["status"], expected_status)
            if expected_status != "start":
                return
            previous = assigned()
            if reply["decision"] == CHOICES[0]:
                sequence = len(previous) + 1
                with allocations.open("a") as ledger:
                    ledger.write(json.dumps({"card": card.name, "ids": [f"TEST-B-{sequence}", f"TEST-C-{sequence}"]}) + "\n")

        counts = {}
        self.assertEqual(self.receive("session-1"), [])
        self.assertEqual(self.receive("session-2"), [])
        dependencies = json.loads(plan.read_text())
        self.assertEqual(dependencies[dependencies["C"]], "baseline")
        review = self.repo / "dependency-review.txt"
        review.write_text("".join(f"{ticket} requires {dependency}\n" for ticket, dependency in dependencies.items()))
        self.assertEqual(review.read_text().splitlines(), ["B-prime requires baseline", "C requires B-prime"])
        self.assertIn('status: "pending"', approved.read_text())
        self.assertIn('status: "pending"', rejected.read_text())
        counts["pending_after_independent_review"] = len(assigned())
        self.assertFalse(allocations.exists())

        detail = self.record(approved, "session-1", CHOICES[-1], "Explain the dependencies")
        self.assertEqual(detail.returncode, 0, detail.stderr)
        [request] = self.receive("session-1")
        self.assertEqual((request["kind"], request["note"]), ("details", "Explain the dependencies"))
        ack = subprocess.run([sys.executable, str(HOOK), "ack-details", str(approved), request["request"]],
                             cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(ack.returncode, 0, ack.stderr)
        self.assertEqual(self.receive("session-1"), [])
        self.assertIn('status: "pending"', approved.read_text())
        counts["after_details"] = len(assigned())
        self.assertFalse(allocations.exists())

        def record_approval():
            result = self.record(approved, "session-1", CHOICES[0], "Proceed with the split")
            self.assertEqual(result.returncode, 0, result.stderr)

        record_approval()
        [reply] = self.prompt("session-1", terminal="t12", work=True)
        self.assertEqual(reply["note"], "Proceed with the split")
        self.assertEqual(self.prompt("session-2"), [])
        apply_reply(reply, "start")
        counts["after_approval"] = len(assigned())

        record_approval()
        [redelivery] = self.receive("session-1", work=True)
        self.assertEqual(redelivery["work"]["key"], reply["work"]["key"])
        apply_reply(redelivery, "claimed")
        counts["after_approval_redelivery"] = len(assigned())
        self.assertEqual(self.work_command("complete-work", redelivery).returncode, 0)
        record_approval()
        self.assertEqual(self.receive("session-1"), [])
        counts["after_archive_and_resend"] = len(assigned())

        result = self.record(rejected, "session-2", "rejected", "Keep the original ticket")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.receive("session-1"), [])
        [reply] = self.receive("session-2", work=True)
        self.assertEqual((reply["decision"], reply["note"]), ("rejected", "Keep the original ticket"))
        rows_before_rejection = len(assigned())
        apply_reply(reply, "start", session="session-2")
        counts["rejection_allocations"] = len(assigned()) - rows_before_rejection
        self.assertEqual(self.work_command("complete-work", reply, "session-2").returncode, 0)
        self.assertEqual(self.prompt("session-2"), [])

        self.assertEqual(counts, {"pending_after_independent_review": 0, "after_details": 0,
                                  "after_approval": 1, "after_approval_redelivery": 1,
                                  "after_archive_and_resend": 1, "rejection_allocations": 0})
        self.assertEqual(assigned(), [{"card": approved.name, "ids": ["TEST-B-1", "TEST-C-1"]}])
        print("Ticket split allocation counts:", json.dumps(counts))

    def test_work_commands_verify_owner_card_and_exact_final_reply(self):
        card = self.create()
        other = self.create({**self.input, "key": "different-card"})
        for path in (card, other):
            self.assertEqual(self.record(path, "session-1", CHOICES[0], "same note").returncode, 0)
        replies = {reply["path"]: reply for reply in self.receive("session-1", work=True)}
        first, second = replies[str(card)], replies[str(other)]
        self.assertNotEqual(first["work"]["key"], second["work"]["key"])
        for command in ("claim-work", "complete-work"):
            self.assertNotEqual(self.work_command(command, first, "session-2").returncode, 0)
            self.assertNotEqual(self.work_command(command, {**first, "path": str(other)}).returncode, 0)
        self.assertNotEqual(self.work_command("complete-work", first).returncode, 0)
        self.assertEqual(json.loads(self.work_command("claim-work", first).stdout)["status"], "start")

        original = card.read_text()
        changes = (
            ('note: "same note"', 'note: "edited note"'),
            (f'decision: "{CHOICES[0]}"', f'decision: "{CHOICES[1]}"'),
        )
        for before, after in changes:
            with self.subTest(after=after):
                changed = original.replace(before, after)
                self.assertNotEqual(original, changed)
                card.write_text(changed)
                self.assertNotEqual(self.work_command("claim-work", first).returncode, 0)
                modified = next(reply for reply in self.receive("session-1", work=True)
                                if reply["path"] == str(card))
                self.assertEqual(modified["work"]["status"], "blocked")
                self.assertEqual(json.loads(self.work_command("claim-work", modified).stdout)["status"], "blocked")
                self.assertNotEqual(self.work_command("complete-work", modified).returncode, 0)
        card.write_text(original)
        closed = self.work_command("complete-work", first)
        self.assertEqual(closed.returncode, 0, closed.stderr)
        archived = json.loads(closed.stdout)["path"]
        for command in ("claim-work", "complete-work"):
            for path in (str(card), archived):
                replay = self.work_command(command, {**first, "path": path})
                self.assertEqual(replay.returncode, 0, replay.stderr)
                self.assertEqual(json.loads(replay.stdout)["status"], "archived")
                self.assertNotEqual(self.work_command(command, {**first, "path": path}, "session-2").returncode, 0)
        self.assertEqual(self.receive("session-1", work=True), [second])

    def test_simultaneous_conflicting_panel_writes_keep_one_complete_answer(self):
        card = self.create()
        with ThreadPoolExecutor(max_workers=2) as pool:
            records = list(pool.map(lambda choice: self.record(card, "session-1", choice, choice), CHOICES[:2]))
        self.assertEqual(sorted(result.returncode for result in records), [0, 1])
        [reply] = self.receive("session-1")
        self.assertIn(reply["decision"], CHOICES[:2])
        self.assertEqual(reply["decision"], reply["note"])
        self.assertIn(BODY, card.read_text())

    def test_plain_approval_may_omit_options(self):
        data = {key: value for key, value in self.input.items() if key != "options"}
        self.assertIn("options: []", self.create(data).read_text())

    def test_invalid_input_never_publishes_a_card(self):
        invalid = [
            self.run_command("create", self.input, CODEX_THREAD_ID=""),
            self.run_command("create", self.input, HC_TERMINAL_ID=""),
            self.run_command("create", {**self.input, "question": "First\nSecond"}),
            self.run_command("create", {**self.input, "options": [""]}),
        ]
        for result in invalid:
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
        self.assertFalse(self.folder.exists())

    def test_stop_reminds_once_without_creating_a_card(self):
        reply = f"目前等你整批批准。\n\n**{QUESTION}**"
        verdict = self.stop(reply)
        self.assertEqual(verdict["decision"], "block")
        self.assertIn("decision-file-guard.py create", verdict["reason"])
        self.assertIsNone(self.stop(reply, stop_hook_active=True))
        self.assertFalse(self.folder.exists())

    def test_stop_accepts_the_original_question_or_reference_to_its_pending_card(self):
        card = self.create()
        self.assertIsNone(self.stop(f"**{QUESTION}**", shell_session="session-1"))
        self.assertIsNone(self.stop(f"目前等你整批批准。\n\n**{QUESTION}**"))
        self.assertIsNone(self.stop(f"等你批准，請看 `{card}`。"))
        card.write_text(card.read_text().replace('status: "pending"', "status: pending"))
        self.assertIsNone(self.stop(QUESTION))
        self.assertIsNotNone(self.stop(f"等你批准，請看 `{card}.bak`。"))

    def test_stop_requires_the_new_question_card_even_when_reply_mentions_the_old_card(self):
        old = self.create({**self.input, "key": "draft", "question": "是否批准草稿？"})
        question = "是否批准發佈？"
        cases = (
            f"前一題是『是否批准草稿？』。{question}",
            f"前一題在 `{old}`。{question}",
            f"前一題在 `{old}`，{question}",
        )
        for reply in cases:
            with self.subTest(reply=reply):
                self.assertEqual(self.stop(reply)["decision"], "block")
                self.assertIsNone(self.stop(reply, stop_hook_active=True))

        new_request = {**self.input, "key": "publish", "question": question}
        new = self.create(new_request)
        for reply in cases:
            with self.subTest(reply=reply):
                self.assertIsNone(self.stop(reply))
        self.assertEqual(self.create(new_request), new)
        self.assertEqual(set(self.folder.glob("*.md")), {old, new})

    def test_incidental_old_card_does_not_cover_a_new_request(self):
        old = self.create({**self.input, "key": "old", "question": "是否批准？"})
        for reply in (
            f"請看 `{old}`，另外是否批准發佈 v2？",
            f"See `{old}`, and should we proceed with the v2 release?",
            "要發佈 v2 到正式環境，是否批准？",
            f"請你批准發佈 v2，前一張 `{old}` 仍待決。",
            f"Please approve the v2 release (old card `{old}` is still pending).",
            "是否批准修改 `" + "long-directory/" * 12 + "config.yaml`？",
        ):
            with self.subTest(reply=reply):
                self.assertEqual(self.stop(reply)["decision"], "block")
        self.assertIsNone(self.stop(f"Can you approve the card at `{old}`?"))

    def test_stop_checks_each_question_even_after_referring_the_user_to_a_pending_card(self):
        card = self.create()
        referral = f"等你批准，請看 `{card}`。"
        self.assertIsNone(self.stop(referral, terminal="t12"))
        self.assertEqual(self.stop(f"{referral} 另外，可否發佈？", terminal="t12")["decision"], "block")
        self.assertEqual(self.stop(f"{QUESTION} 請選擇交付方式。 ")["decision"], "block")

    def test_stop_matches_the_quoted_subject_of_the_current_question(self):
        self.create({**self.input, "question": "是否批准「草稿」？"})
        question = "是否批准「發佈」？"
        self.assertEqual((self.stop(question) or {}).get("decision"), "block")
        self.create({**self.input, "key": "publish", "question": question})
        self.assertIsNone(self.stop(question))

    def test_stop_checks_both_session_and_terminal_and_only_matching_pending_cards(self):
        self.create(CODEX_THREAD_ID="session-2")
        self.assertIsNotNone(self.stop(QUESTION))
        own = self.create()
        self.assertIsNotNone(self.stop(QUESTION, terminal="t12"))
        self.assertIsNone(self.stop(f"等你批准，請看 `{own}`。", terminal="t12"))
        self.assertIsNotNone(self.stop(f"等你批准，請看 `{own}`。", terminal="t12", session_id="session-3"))
        self.assertIsNotNone(self.stop("Please choose a delivery strategy."))
        own.write_text(own.read_text().replace('status: "pending"', "status: decided"))
        self.assertIsNotNone(self.stop(QUESTION))

    def test_stop_ignores_reports_unrelated_events_and_missing_identity(self):
        self.assertIsNone(self.stop("你已批准票單，兩個子票 ID 已分配。"))
        self.assertIsNone(self.stop(f"先前的題目是「{QUESTION}」。"))
        self.assertIsNone(self.stop(QUESTION, terminal=""))
        self.assertIsNone(self.stop(QUESTION, hook_event_name="SessionStart"))
        self.assertIsNone(self.stop(QUESTION, session_id=""))
        self.assertIsNone(self.stop(QUESTION, shell_session="different-session"))
        self.assertIsNone(self.stop(QUESTION, cwd=self.directory.name))
        self.assertIsNone(self.stop(None))


if __name__ == "__main__":
    unittest.main()
