"""Exercise ordinary panel replies with a local app-server protocol fixture."""
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, nullcontext, redirect_stdout
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "decision_file_guard", Path(__file__).parents[1] / "hooks" / "decision-file-guard.py",
)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

SESSION = "019b0000-0000-7000-8000-000000000001"
OTHER_SESSION = "019b0000-0000-7000-8000-000000000002"
EXPLAIN = "Explain the question and options"


class AppServer:
    def __init__(self, cwd):
        self.thread = {"id": SESSION, "cwd": str(cwd), "status": {"type": "idle"}}
        self.calls = []
        self.replies = []
        self.on_queue = lambda payload: None
        self.queue_error = None

    def send(self, frame):
        request = json.loads(frame)
        self.calls.append(request)
        method = request["method"]
        if method == "initialized":
            return
        if method == "initialize":
            result = {"result": {"userAgent": "test-app-server"}}
        elif method == "thread/read":
            result = {"result": {"thread": self.thread}}
        elif method == "thread/queue/add":
            payload = request["params"]
            self.on_queue(payload)
            if self.queue_error is not None:
                if isinstance(self.queue_error, Exception):
                    raise self.queue_error
                result = {"error": self.queue_error}
            else:
                result = {"result": {"queuedSubmission": {
                    "clientUserMessageId": payload["clientUserMessageId"], "id": "queue-fixture-id",
                }}}
        else:
            raise AssertionError(f"Unexpected RPC: {method}")
        self.replies.append({"id": request["id"], **result})

    def recv(self, timeout):
        return json.dumps(self.replies.pop(0))

    @property
    def queued(self):
        return [call["params"] for call in self.calls if call["method"] == "thread/queue/add"]


class CodexWakeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, capture_output=True)
        self.cwd = self.repo / "nested"
        self.cwd.mkdir()
        self.server = AppServer(self.cwd)
        discover = patch.object(guard, "STANDALONE_RUNTIME", self.repo / "private")
        discover.start()
        self.addCleanup(discover.stop)
        confirmation = patch.object(guard, "WAKE_CONFIRM_TIMEOUT", 0)
        confirmation.start()
        self.addCleanup(confirmation.stop)

    def card(self, key="test"):
        return guard.create_card({
            "key": key, "question": "Approval with private context", "body": "Card body stays in the project.",
            "options": ["Approve choice", EXPLAIN],
        }, self.cwd, "fixture-terminal", SESSION)

    def record(self, card, choice="Approve choice", note="private note", details_request="", session=SESSION):
        payload = json.dumps({
            "path": str(card), "session_id": session, "decision": choice, "note": note,
            "details_request": details_request, "wake": True,
        })
        with (patch.object(sys, "argv", [str(spec.origin), "record", payload]),
              patch.object(os, "getcwd", return_value=str(card.parent)),
              patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)),
              redirect_stdout(io.StringIO()) as stdout):
            guard.main()
        return json.loads(stdout.getvalue())

    def inbox(self):
        return guard.codex_inbox(self.repo, SESSION)

    def states(self):
        result = subprocess.run([sys.executable, str(spec.origin), "wake-states"], check=True,
                                cwd=self.cwd, capture_output=True, text=True, timeout=15)
        return json.loads(result.stdout)

    def retry(self, card, state, *, auto=False):
        return guard.retry_codex(self.cwd, str(card), SESSION, state["kind"],
                                 state["details_request"], state["wake_id"], auto=auto)

    def prompt(self, *, session=SESSION, shell_session=SESSION, cwd=None, prompt=guard.WAKE_MESSAGE,
               event_name="UserPromptSubmit"):
        return subprocess.run([sys.executable, str(spec.origin), "--codex-inbox"], check=True,
                              cwd=self.cwd, env={**os.environ, "CODEX_THREAD_ID": shell_session},
                              capture_output=True, text=True, timeout=15, input=json.dumps({
                                  "hook_event_name": event_name, "session_id": session,
                                  "turn_id": "fixture-window", "cwd": str(cwd or self.cwd), "prompt": prompt,
                              })).stdout

    def receiver_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(spec.origin), *args], check=True, cwd=self.cwd,
            env={**os.environ, "CODEX_THREAD_ID": SESSION}, capture_output=True, text=True, timeout=15,
        )

    def prompt_replies(self):
        context = json.loads(self.prompt())["hookSpecificOutput"]["additionalContext"]
        return json.loads(context.split("\n", 1)[1])

    def test_approval_is_persisted_before_opaque_wake_of_exact_idle_thread(self):
        card = self.card()
        original = {"path": str(card), "kind": "decision", "decision": "Approve choice", "note": "private note"}

        def after_send(payload):
            self.assertEqual(self.inbox(), [original])
            self.assertEqual(guard.codex_inbox(self.repo, OTHER_SESSION), [])
            self.assertIn(payload["clientUserMessageId"], card.read_text())
            self.assertIn("private note", self.prompt())
            [reply] = json.loads(self.receiver_cli("receive", "--work").stdout)
            key = reply["work"]["key"]
            self.assertEqual(json.loads(self.receiver_cli("claim-work", str(card), key).stdout)["status"], "start")
            self.assertEqual(json.loads(self.receiver_cli("complete-work", str(card), key).stdout)["status"], "archived")

        self.server.on_queue = after_send
        self.assertEqual(self.record(card), {"kind": "decision", "wake": "confirmed"})
        self.assertEqual(self.record(card), {"kind": "decision", "wake": "confirmed"})
        self.assertFalse(card.exists())
        self.assertEqual([call["method"] for call in self.server.calls],
                         ["initialize", "initialized", "thread/read", "thread/queue/add"])
        self.assertEqual(self.server.calls[2]["params"], {"threadId": SESSION, "includeTurns": False})
        [wake] = self.server.queued
        self.assertEqual(wake["threadId"], SESSION)
        self.assertEqual(wake["input"], [{"type": "text", "text": "[herdr:decisions:inbox]", "text_elements": []}])

    def test_misbound_or_busy_targets_keep_rejection_in_the_inbox_without_sending(self):
        for i, (alteration, reason) in enumerate((
            ({"id": OTHER_SESSION, "status": {"type": "notLoaded"}}, None),
            ({"cwd": str(self.repo), "status": {"type": "notLoaded"}}, None),
            ({"status": {"type": "active"}}, "busy"),
            ({"status": {"type": "notLoaded"}}, "not_loaded"),
            ({"environments": [{"environmentId": "remote", "cwd": str(self.cwd)}]}, None),
            ({"environments": [{"environmentId": "local", "cwd": str(self.repo)}]}, None),
        )):
            with self.subTest(alteration=alteration):
                self.server.thread = {**AppServer(self.cwd).thread, **alteration}
                card = self.card(str(i))
                self.assertEqual(self.record(card, "rejected")["wake"], "failed")
                self.assertEqual(self.states()[str(card)].get("reason"), reason)
                self.assertIn({"path": str(card), "kind": "decision", "decision": "rejected",
                               "note": "private note"}, self.inbox())
        self.assertEqual(self.server.queued, [])

    def test_missing_daemon_without_an_owner_keeps_reply_available_for_pickup(self):
        card = self.card()
        with patch.object(guard, "connect_daemon", side_effect=FileNotFoundError):
            result = guard.record_codex(self.cwd, str(card), SESSION, "Approve choice", "", "", wake=True)
            self.assertEqual(result, {"kind": "decision", "wake": "failed", "reason": "no_route"})
        self.assertEqual(self.states()[str(card)]["reason"], "no_route")
        self.assertEqual(self.server.queued, [])
        self.assertEqual(self.inbox()[0]["path"], str(card))

    def test_unloaded_thread_receipt_skips_automatic_retry_and_allows_manual_retry(self):
        card = self.card()
        self.server.thread["status"]["type"] = "notLoaded"
        failure = {"kind": "decision", "wake": "failed", "reason": "not_loaded"}
        self.assertEqual(self.record(card), failure)
        state = self.states()[str(card)]
        self.assertEqual(state, {**failure, "details_request": "", "session_id": SESSION,
                                 "wake_id": state["wake_id"], "work": "unclaimed"})
        self.server.thread["status"]["type"] = "idle"
        self.server.on_queue = lambda _: self.prompt()
        with patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)) as connect:
            self.assertEqual(self.retry(card, state, auto=True), failure)
            connect.assert_not_called()
            self.assertEqual(self.retry(card, state), {"kind": "decision", "wake": "confirmed"})
        self.assertEqual(len(self.server.queued), 1)
        self.assertNotIn("reason", self.states()[str(card)])

    def test_busy_reply_retries_on_idle_once_and_never_steers_an_active_turn(self):
        self.server.thread["status"]["type"] = "active"
        card = self.card()
        self.assertEqual(self.record(card), {"kind": "decision", "wake": "failed", "reason": "busy"})
        initial = self.states()[str(card)]
        self.server.on_queue = lambda _: self.prompt()
        with patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)):
            self.retry(card, initial, auto=True)
            self.assertEqual(self.states()[str(card)], initial)
            self.assertEqual(self.server.queued, [])
            self.server.thread["status"]["type"] = "idle"
            for _ in range(2):
                self.retry(card, initial, auto=True)
                self.assertEqual(self.states()[str(card)]["wake"], "confirmed")
        self.assertEqual(len(self.server.queued), 1)
        self.assertEqual(self.server.queued[0]["threadId"], SESSION)

    def test_auto_retry_keeps_busy_attempt_after_transient_connection_failure(self):
        self.server.thread["status"]["type"] = "active"
        card = self.card()
        self.record(card)
        initial = self.states()[str(card)]
        with patch.object(guard, "connect_daemon", side_effect=OSError("temporarily offline")):
            self.assertEqual(self.retry(card, initial, auto=True)["reason"], "busy")
        self.assertEqual(self.states()[str(card)], initial)
        self.server.thread["status"]["type"] = "idle"
        with patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)):
            self.retry(card, initial, auto=True)
            self.retry(card, initial, auto=True)
        self.assertEqual(len(self.server.queued), 1)

    def test_stale_manual_and_automatic_retries_skip_a_claimed_reply(self):
        card = self.card()
        self.server.thread["status"]["type"] = "active"
        self.record(card)
        observed = self.states()[str(card)]
        [reply] = json.loads(self.receiver_cli("receive", "--work").stdout)
        self.receiver_cli("claim-work", str(card), reply["work"]["key"])
        self.server.thread["status"]["type"] = "idle"
        with patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)) as connect:
            self.retry(card, observed)
            self.retry(card, observed, auto=True)
        connect.assert_not_called()
        self.assertEqual(self.server.queued, [])
        self.assertEqual(self.states()[str(card)], {**observed, "work": "claimed"})
        card.write_text(card.read_text().replace('note: "private note"', 'note: "edited after claim"'))
        self.assertEqual(self.states()[str(card)], {**observed, "work": "blocked"})
        with patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)) as connect:
            self.retry(card, observed)
            self.retry(card, observed, auto=True)
        connect.assert_not_called()
        self.assertEqual(self.server.queued, [])

    def test_wake_confirmation_does_not_claim_or_archive_and_mismatched_claim_is_blocked(self):
        card = self.card()
        self.server.on_queue = lambda _: self.prompt()
        self.assertEqual(self.record(card)["wake"], "confirmed")
        state = self.states()[str(card)]
        self.assertEqual((state["wake"], state["work"]), ("confirmed", "unclaimed"))
        [reply] = self.prompt_replies()
        key = reply["work"]["key"]
        self.assertEqual(json.loads(self.receiver_cli("claim-work", str(card), key).stdout)["status"], "start")
        self.assertEqual(self.states()[str(card)], {**state, "work": "claimed"})
        card.write_text(card.read_text().replace('note: "private note"', 'note: "edited after claim"'))
        self.assertEqual(self.states()[str(card)], {**state, "work": "blocked"})
        self.assertEqual(self.prompt_replies()[0]["work"]["status"], "blocked")
        self.assertFalse((card.parent / "done" / card.name).exists())

    def test_retry_in_preflight_skips_a_reply_claimed_by_manual_receive(self):
        for auto in (False, True):
            with self.subTest(auto=auto):
                self.server.thread["status"]["type"] = "active"
                card = self.card(str(auto))
                self.assertEqual(self.record(card)["wake"], "failed")
                state = self.states()[str(card)]
                replies = json.loads(self.receiver_cli("receive", "--work").stdout)
                reply = next(reply for reply in replies if reply["path"] == str(card))
                queued = list(self.server.queued)
                self.server.thread["status"]["type"] = "idle"

                def connect():
                    self.receiver_cli("claim-work", str(card), reply["work"]["key"])
                    return nullcontext(self.server)

                with patch.object(guard, "connect_daemon", side_effect=connect):
                    self.assertEqual(self.retry(card, state, auto=auto)["wake"], "failed")
                self.assertEqual(self.server.queued, queued)

    def test_queued_wake_after_manual_completion_does_not_replay_the_decision(self):
        card = self.card()
        self.assertEqual(self.record(card)["wake"], "unknown")
        state = self.states()[str(card)]
        [reply] = json.loads(self.receiver_cli("receive", "--work").stdout)
        key = reply["work"]["key"]
        self.assertEqual(json.loads(self.receiver_cli("claim-work", str(card), key).stdout)["status"], "start")
        original = card.read_bytes()
        archived = card.parent / "done" / card.name
        closed = json.loads(self.receiver_cli("complete-work", str(card), key).stdout)
        self.assertEqual((closed["path"], closed["key"], closed["status"]), (str(archived), key, "archived"))
        for path in (str(card), archived):
            self.assertEqual(json.loads(self.receiver_cli("complete-work", path, key).stdout), closed)
        self.assertEqual(archived.read_bytes(), original)
        self.assertEqual(self.prompt(), "")
        self.assertEqual(json.loads(self.receiver_cli("receive", "--work").stdout), [])
        self.assertEqual(self.states(), {})
        for auto in (False, True):
            with self.assertRaisesRegex(ValueError, "the decision card is no longer active"):
                self.retry(card, state, auto=auto)
        self.assertEqual(len(self.server.queued), 1)

    def test_lookup_rechecks_owner_after_final_get_and_refuses_ambiguity(self):
        def terminal(address):
            return {"address": address, "state": "live", "foreground": {
                "argv": ["codex", "--remote", "unix:///tmp/herdr-example/codex.sock"], "pid": 123}}
        endpoint = Path("/tmp/herdr-example/codex.sock").resolve()
        rows = [terminal("t1"), terminal("t2")]
        with patch.object(guard, "query_herdr", side_effect=lambda cmd, arg:
                          {"terminals": rows} if cmd == "ls" else terminal(arg)):
            with patch.object(guard, "standalone_endpoints", return_value=[endpoint]):
                self.assertIsNone(guard.locate_session(self.cwd, SESSION))
            rows.pop()
            with patch.object(guard, "standalone_endpoints", side_effect=[[endpoint], []]):
                self.assertIsNone(guard.locate_session(self.cwd, SESSION))
            with patch.object(guard, "standalone_endpoints", return_value=[endpoint]):
                self.assertEqual(guard.locate_session(self.cwd, SESSION), {"terminal": "t1", "binding": "verified"})

    def test_bare_resume_is_only_a_launch_candidate_and_ended_owner_is_excluded(self):
        term = {"state": "live", "foreground": {"pid": 7, "argv": ["codex", "resume", SESSION]}}
        with patch.object(guard, "process_stamp", return_value="7@123"):
            self.assertEqual(guard.terminal_route(term, SESSION, set()), "7@123")
            term["labels"] = {"resume.agent": "7@123", "resume.session": SESSION, "resume.harness": "codex"}
            self.assertEqual(guard.terminal_route(term, SESSION, set()), "verified")
            term["labels"]["resume.ended"] = f"{SESSION}:7:other"
            self.assertIsNone(guard.terminal_route(term, SESSION, set()))
            term["labels"]["resume.session"] = OTHER_SESSION
            self.assertIsNone(guard.terminal_route(term, SESSION, set()))

    def test_explicit_rejection_differs_from_lost_ack_and_neither_is_retried(self):
        for expected, error in (
            ("failed", {"code": -32601, "message": "Method not found"}),
            ("unknown", TimeoutError()),
            ("unknown", {"code": -32603, "message": "Internal error"}),
            ("unknown", {"code": -32001, "message": "Server error"}),
        ):
            with self.subTest(error=error):
                card = self.card(str(len(self.server.queued)))
                self.server.queue_error = error
                first = self.record(card)
                submissions = len(self.server.queued)
                self.assertEqual(first, {"kind": "decision", "wake": expected})
                self.assertEqual(self.record(card), first)
                self.assertEqual(len(self.server.queued), submissions)

    def test_ambiguous_original_queue_error_blocks_retry_until_the_owner_confirms(self):
        card = self.card()
        self.server.queue_error = {"code": -32600, "message": "Invalid request"}
        recorded = self.record(card)
        waiting = self.states()[str(card)]
        [submission] = self.server.queued
        self.assertEqual(waiting["wake_id"], submission["clientUserMessageId"])

        with patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)):
            self.assertEqual(self.retry(card, waiting), {"kind": "decision", "wake": "unknown"})
            self.assertEqual(self.server.queued, [submission])

        self.assertEqual(recorded, {"kind": "decision", "wake": "unknown"})
        self.assertEqual(waiting["wake"], "unknown")
        self.assertEqual(self.states()[str(card)], waiting)
        self.assertIn("private note", self.prompt())
        self.assertEqual(self.states()[str(card)], {**waiting, "wake": "confirmed"})
        self.assertEqual(self.server.queued, [submission])

    def test_a_new_details_request_and_final_approval_are_distinct_deliveries(self):
        card = self.card()
        self.server.on_queue = lambda _: self.prompt()
        self.assertEqual(self.record(card, EXPLAIN), {"kind": "details", "wake": "confirmed"})
        [request] = self.inbox()
        self.assertEqual(request["kind"], "details")
        self.assertIn('status: "pending"', card.read_text())
        self.assertEqual(self.record(card, EXPLAIN)["wake"], "confirmed")
        self.assertEqual(len(self.server.queued), 1)
        guard.ack_details(self.cwd, str(card), SESSION, request["request"])
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.record(card, details_request=request["request"])["wake"], "confirmed")
        self.assertEqual([reply["kind"] for reply in self.inbox()], ["decision"])
        self.assertEqual(len({wake["clientUserMessageId"] for wake in self.server.queued}), 2)

    def test_lost_receipt_after_intent_is_unknown_and_never_resubmitted(self):
        card = self.card()

        def stop_after_send(_):
            raise KeyboardInterrupt

        self.server.on_queue = stop_after_send
        with self.assertRaises(KeyboardInterrupt):
            self.record(card)
        self.assertEqual(self.inbox()[0]["decision"], "Approve choice")
        self.assertEqual(self.record(card), {"kind": "decision", "wake": "unknown"})
        self.assertEqual(len(self.server.queued), 1)

    def test_private_socket_discovery_refuses_a_non_socket(self):
        home = self.repo / "codex-home"
        control = home / "app-server-control"
        control.mkdir(parents=True, mode=0o700)
        (control / "app-server-control.sock").touch(mode=0o600)
        with patch.dict(os.environ, {"CODEX_HOME": str(home)}), self.assertRaises(PermissionError):
            guard.daemon_socket()

    def test_a_legacy_card_without_a_captured_cwd_uses_the_validated_owning_project(self):
        card = self.card()
        card.write_text("\n".join(
            line for line in card.read_text().split("\n") if not line.startswith("session_cwd:")
        ))
        self.server.on_queue = lambda _: self.prompt()
        self.assertEqual(self.record(card), {"kind": "decision", "wake": "confirmed"})
        self.assertEqual(self.inbox()[0]["decision"], "Approve choice")
        self.assertEqual(len(self.server.queued), 1)

    def test_ack_can_run_synchronously_during_delivery_without_the_folder_lock(self):
        card = self.card()

        def after_send(_):
            self.prompt()
            request = self.inbox()[0]["request"]
            subprocess.run([sys.executable, str(spec.origin), "ack-details", str(card), request], check=True,
                           cwd=self.cwd, timeout=15, env={**os.environ, "CODEX_THREAD_ID": SESSION})

        self.server.on_queue = after_send
        self.assertEqual(self.record(card, EXPLAIN)["wake"], "confirmed")
        self.assertEqual(self.inbox(), [])

    def test_queue_ack_is_not_confirmation_and_the_hook_receipt_survives_process_restart(self):
        card = self.card()
        self.assertEqual(self.record(card)["wake"], "unknown")
        self.assertEqual(self.prompt(session=OTHER_SESSION, shell_session=OTHER_SESSION), "")
        self.assertEqual(self.prompt(shell_session=OTHER_SESSION), "")
        self.assertEqual(self.prompt(event_name="Stop"), "")
        self.assertIn("private note", self.prompt(prompt="an ordinary manual prompt"))
        self.assertIn("private note", self.prompt(cwd=self.repo))
        self.assertEqual(self.record(card)["wake"], "unknown")
        self.assertIn("private note", self.prompt())
        self.assertIn("private note", self.prompt())
        self.assertEqual(len(list(card.parent.glob(".*.seen"))), 1)
        payload = json.dumps({"path": str(card), "session_id": SESSION, "decision": "Approve choice",
                              "note": "private note", "wake": True})
        restart = subprocess.run([sys.executable, str(spec.origin), "record", payload], check=True,
                                 cwd=self.cwd, capture_output=True, text=True, timeout=15)
        self.assertEqual(json.loads(restart.stdout), {"kind": "decision", "wake": "confirmed"})
        self.assertEqual(len(self.server.queued), 1)

    def test_failed_approval_can_be_retried_concurrently_without_starting_work_twice(self):
        card = self.card()
        self.server.thread["status"]["type"] = "active"
        self.assertEqual(self.record(card)["wake"], "failed")
        self.assertEqual(self.server.queued, [])
        saved = card.read_bytes()
        state = self.states()[str(card)]
        self.assertEqual(state["wake"], "failed")
        [original] = json.loads(self.receiver_cli("receive", "--work").stdout)
        key = original["work"]["key"]
        self.assertEqual(original["work"]["status"], "unclaimed")

        self.server.thread["status"]["type"] = "idle"
        submissions = Event()
        release = Event()
        ready = Barrier(2)

        def after_send(_):
            submissions.set()
            if not release.wait(15):
                raise TimeoutError("the duplicate did not return while the wake was in flight")

        def click():
            ready.wait(timeout=15)
            return self.retry(card, state)["wake"]

        both_read = Barrier(2)

        def claim_after_read(read):
            [reply] = read()
            both_read.wait(timeout=15)
            result = self.receiver_cli("claim-work", reply["path"], reply["work"]["key"])
            return reply, json.loads(result.stdout)

        self.server.on_queue = after_send
        with (patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)),
              ThreadPoolExecutor(max_workers=2) as pool):
            clicks = [pool.submit(click) for _ in range(2)]
            try:
                self.assertTrue(submissions.wait(15))
                finished, _ = wait(clicks, timeout=15, return_when=FIRST_COMPLETED)
                self.assertEqual([click.result() for click in finished], ["unknown"])
                self.assertNotEqual(self.states()[str(card)]["wake_id"], state["wake_id"])
                with ThreadPoolExecutor(max_workers=2) as receivers:
                    hook = receivers.submit(claim_after_read, self.prompt_replies)
                    manual = receivers.submit(claim_after_read, lambda: json.loads(
                        self.receiver_cli("receive", "--work").stdout))
                    hook_reply, hook_claim = hook.result(timeout=15)
                    manual_reply, manual_claim = manual.result(timeout=15)
                self.assertEqual(hook_reply, original)
                self.assertEqual(manual_reply, original)
                self.assertCountEqual([hook_claim["status"], manual_claim["status"]], ["start", "claimed"])
                self.assertEqual(hook_claim["key"], manual_claim["key"])
            finally:
                release.set()
            self.assertCountEqual([click.result() for click in clicks], ["unknown", "confirmed"])
            self.assertEqual(self.retry(card, state)["wake"], "confirmed")
        self.assertEqual(len(self.server.queued), 1)
        [replayed] = self.prompt_replies()
        self.assertEqual(replayed, json.loads(self.receiver_cli("receive", "--work").stdout)[0])
        self.assertEqual((replayed["work"]["status"], replayed["work"]["key"]), ("claimed", key))
        self.assertIn("durable outcome", replayed["work"]["instruction"])
        self.assertEqual(json.loads(self.receiver_cli("receive").stdout), self.inbox())
        self.assertEqual(card.read_bytes(), saved)
        self.assertEqual(self.states()[str(card)]["wake"], "confirmed")

    def test_interrupted_receiver_recovers_with_one_start_and_one_idempotent_effect(self):
        # Separate processes model the caller going away on either side of its durable effect.
        caller = """
import json
import os
import sqlite3
import subprocess
import sys

helper, card, key, database, phase = sys.argv[1:]
claim = json.loads(subprocess.check_output([sys.executable, helper, "claim-work", card, key]))
print(claim["status"], flush=True)
if phase == "before":
    os._exit(23)
if claim["status"] == "start" or (claim["status"] == "claimed" and phase == "resume"):
    effects = sqlite3.connect(database)
    effects.execute("INSERT INTO effects VALUES (?) ON CONFLICT DO NOTHING", (key,))
    effects.commit()
    effects.close()
if phase == "after":
    os._exit(23)
"""
        for phase in ("before", "after"):
            with self.subTest(phase=phase):
                card = self.card(phase)
                self.assertEqual(guard.record_codex(self.cwd, str(card), SESSION,
                                                    "Approve choice", "harmless effect", ""), "decision")
                [reply] = json.loads(self.receiver_cli("receive", "--work").stdout)
                key = reply["work"]["key"]
                database = self.repo / f"effect-{phase}.sqlite"

                def observed_effects():
                    with closing(sqlite3.connect(database)) as effects:
                        return effects.execute("SELECT work_key FROM effects").fetchall()

                with closing(sqlite3.connect(database)) as effects:
                    effects.execute("CREATE TABLE effects (work_key TEXT PRIMARY KEY)")

                def run_caller(step):
                    return subprocess.run(
                        [sys.executable, "-c", caller, str(spec.origin), str(card), key, str(database), step],
                        cwd=self.cwd, env={**os.environ, "CODEX_THREAD_ID": SESSION},
                        capture_output=True, text=True, timeout=15,
                    )

                crashed = run_caller(phase)
                self.assertEqual((crashed.returncode, crashed.stdout.strip()), (23, "start"), crashed.stderr)
                self.assertEqual(observed_effects(), [] if phase == "before" else [(key,)])
                [redelivered] = self.prompt_replies()
                self.assertEqual((redelivered["work"]["status"], redelivered["work"]["key"]), ("claimed", key))
                self.assertIn("outcome is unknown", redelivered["work"]["instruction"])
                self.assertTrue(card.exists())
                # The example effect accepts the work key and deduplicates safely even across concurrent recovery.
                with ThreadPoolExecutor(max_workers=2) as receivers:
                    for result in receivers.map(run_caller, ("resume", "resume")):
                        self.assertEqual((result.returncode, result.stdout.strip()), (0, "claimed"), result.stderr)
                self.assertEqual(observed_effects(), [(key,)])
                closed = json.loads(self.receiver_cli("complete-work", str(card), key).stdout)
                self.assertEqual(closed["status"], "archived")
                self.assertEqual(json.loads(self.receiver_cli("receive", "--work").stdout), [])
                self.assertEqual(json.loads(self.receiver_cli("claim-work", str(card), key).stdout), closed)

    def test_failed_retry_advances_the_token_even_if_the_retry_itself_fails(self):
        card = self.card()
        self.server.queue_error = {"code": -32602}
        self.assertEqual(self.record(card)["wake"], "failed")
        initial = self.states()[str(card)]
        with patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)):
            self.assertEqual(self.retry(card, initial)["wake"], "failed")
            self.assertEqual(self.retry(card, initial)["wake"], "failed")
        later = self.states()[str(card)]
        self.assertEqual(later["wake"], "failed")
        self.assertNotEqual(initial["wake_id"], later["wake_id"])
        self.assertEqual(len(self.server.queued), 2)

    def test_retry_command_uses_the_saved_reply_after_restart(self):
        card = self.card()
        self.server.thread["status"]["type"] = "active"
        self.assertEqual(self.record(card)["wake"], "failed")
        initial = self.states()[str(card)]
        command = [sys.executable, str(spec.origin), "retry-wake", json.dumps({**initial, "path": str(card)})]
        result = subprocess.run(command, check=True, cwd=self.cwd, capture_output=True, text=True, timeout=15,
                                env={**os.environ, "CODEX_HOME": str(self.repo / "unused-codex-home")})
        self.assertEqual(json.loads(result.stdout), {"kind": "decision", "wake": "failed", "reason": "no_route"})
        self.assertNotEqual(self.states()[str(card)]["wake_id"], initial["wake_id"])
        self.assertEqual(self.inbox()[0]["note"], "private note")

    def test_retry_lost_ack_remains_unconfirmed_across_restart_until_the_hook_runs(self):
        card = self.card()
        self.server.thread["status"]["type"] = "active"
        self.assertEqual(self.record(card)["wake"], "failed")
        initial = self.states()[str(card)]
        self.server.thread["status"]["type"] = "idle"
        self.server.queue_error = TimeoutError()
        with patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)):
            self.assertEqual(self.retry(card, initial)["wake"], "unknown")
            waiting = self.states()[str(card)]
            self.assertEqual(waiting["wake"], "unknown")
            self.assertEqual(self.retry(card, waiting)["wake"], "unknown")
            self.assertIn("private note", self.prompt())
            self.assertEqual(self.states()[str(card)]["wake"], "confirmed")
            self.assertEqual(self.retry(card, waiting)["wake"], "confirmed")
        self.assertEqual(len(self.server.queued), 1)

    def test_never_attempted_legacy_reply_is_ready_but_orphaned_history_is_ambiguous(self):
        clean = self.card("pre-wake")
        uncertain = self.card("orphan")
        for card in (clean, uncertain):
            self.assertEqual(guard.record_codex(self.cwd, str(card), SESSION, "Approve choice", "Legacy note", ""), "decision")
        (uncertain.parent / f".{uncertain.stem}.wake").write_text('{"status": "unknown"}')
        states = self.states()
        self.assertEqual(states[str(clean)]["wake"], "saved")
        self.assertEqual(states[str(uncertain)]["wake"], "unknown")
        with patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)):
            self.assertEqual(self.retry(uncertain, states[str(uncertain)])["wake"], "unknown")
            self.assertEqual(self.retry(clean, states[str(clean)])["wake"], "unknown")
            self.assertEqual(self.retry(clean, states[str(clean)])["wake"], "unknown")
        self.assertEqual(len(self.server.queued), 1)
        self.assertIn("Legacy note", self.prompt())
        self.assertEqual(self.states()[str(clean)]["wake"], "confirmed")

    def test_matching_legacy_negative_receipt_allows_one_retry_of_the_original_approval(self):
        card = self.card()
        self.server.thread["status"]["type"] = "active"
        self.assertEqual(self.record(card)["wake"], "failed")
        original = self.states()[str(card)]
        saved = card.read_bytes()
        guard.wake_receipt(card, original["wake_id"], "failed").unlink()
        legacy_receipt = card.with_name(f".{card.stem}.wake")
        legacy_receipt.write_text(json.dumps({"id": OTHER_SESSION, "status": "failed"}))
        self.assertEqual(self.states()[str(card)]["wake"], "unknown")
        legacy_receipt.write_text(json.dumps({"id": original["wake_id"], "status": "failed"}))
        self.assertEqual(self.states()[str(card)], original)
        self.assertEqual(self.server.queued, [])

        self.server.thread["status"]["type"] = "idle"
        with patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)):
            self.assertEqual(self.retry(card, original)["wake"], "unknown")
            waiting = self.states()[str(card)]
            self.assertNotEqual(waiting["wake_id"], original["wake_id"])
            self.assertEqual(self.retry(card, original)["wake"], "unknown")
            self.assertEqual(self.retry(card, waiting)["wake"], "unknown")

        [submission] = self.server.queued
        self.assertEqual(submission["clientUserMessageId"], waiting["wake_id"])
        self.assertIn("private note", self.prompt())
        self.assertEqual(self.states()[str(card)], {**waiting, "wake": "confirmed"})
        self.assertEqual(card.read_bytes(), saved)

    def test_stale_details_click_and_ack_cannot_change_a_newer_request(self):
        card = self.card()
        self.server.thread["status"]["type"] = "active"
        self.assertEqual(self.record(card, EXPLAIN, "First note")["wake"], "failed")
        first = self.states()[str(card)]
        self.assertNotIn("work", first)
        guard.ack_details(self.cwd, str(card), SESSION, first["details_request"])
        self.assertNotIn(str(card), self.states())
        self.assertEqual(self.record(card, EXPLAIN, "Second note", first["details_request"])["wake"], "failed")
        second = self.states()[str(card)]
        with self.assertRaises(ValueError):
            self.retry(card, first)
        with self.assertRaises(ValueError):
            guard.ack_details(self.cwd, str(card), SESSION, first["details_request"])
        self.server.thread["status"]["type"] = "idle"
        self.server.on_queue = lambda _: self.prompt()
        with patch.object(guard, "connect_daemon", return_value=nullcontext(self.server)):
            self.assertEqual(self.retry(card, second)["wake"], "confirmed")
        self.assertEqual(self.inbox(), [{"path": str(card), "kind": "details",
                                        "request": second["details_request"], "note": "Second note"}])
        self.assertEqual(len(self.server.queued), 1)
        self.assertIn('status: "pending"', card.read_text())

    def test_archive_during_retry_preflight_prevents_the_queue_and_keeps_card_archived(self):
        card = self.card()
        self.server.thread["status"]["type"] = "active"
        self.assertEqual(self.record(card)["wake"], "failed")
        state = self.states()[str(card)]
        archived = card.parent / "done" / card.name
        original = card.read_bytes()
        [reply] = json.loads(self.receiver_cli("receive", "--work").stdout)
        key = reply["work"]["key"]
        self.server.thread["status"]["type"] = "idle"

        def connect():
            self.receiver_cli("claim-work", str(card), key)
            self.receiver_cli("complete-work", str(card), key)
            return nullcontext(self.server)

        with patch.object(guard, "connect_daemon", side_effect=connect):
            self.assertEqual(self.retry(card, state)["wake"], "failed")
            with self.assertRaises(ValueError):
                self.retry(card, state)
        self.assertEqual(self.server.queued, [])
        self.assertFalse(card.exists())
        self.assertEqual(archived.read_bytes(), original)
        self.assertNotIn(str(card), self.states())

    def test_selected_standalone_channel_replaces_daemon_discovery_without_retry(self):
        card = self.card()
        endpoint = self.repo / "fake.sock"
        self.server.queue_error = TimeoutError()
        with (patch.object(guard, "standalone_endpoints", return_value=[endpoint]),
              patch.object(guard, "connect_app_server", return_value=nullcontext(self.server)) as connect,
              patch.object(guard, "connect_daemon", side_effect=AssertionError("wrong transport"))):
            self.assertEqual(self.record(card)["wake"], "unknown")
            self.assertEqual(self.record(card)["wake"], "unknown")
        connect.assert_called_once_with(endpoint, guard.STANDALONE_PATH)
        self.assertEqual([call["method"] for call in self.server.calls], ["thread/read", "thread/queue/add"])

    def test_ambiguous_standalone_owners_leave_the_reply_in_the_inbox(self):
        card = self.card()
        with (patch.object(guard, "standalone_endpoints", return_value=[self.repo / "a", self.repo / "b"]),
              patch.object(guard, "connect_app_server", side_effect=AssertionError("ambiguous transport"))):
            self.assertEqual(self.record(card)["wake"], "failed")
            self.assertEqual(self.record(card)["wake"], "failed")
        self.assertEqual(self.server.calls, [])
        self.assertEqual(self.inbox()[0]["decision"], "Approve choice")


if __name__ == "__main__":
    unittest.main()
