import asyncio
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "codex_structured", Path(__file__).parents[1] / "hooks" / "codex-structured.py"
)
structured = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = structured
spec.loader.exec_module(structured)


def question(question_id, secret=False):
    return {
        "id": question_id, "header": "Choice", "question": "Select a test option",
        "isOther": True, "isSecret": secret,
        "options": [{"label": "Alpha", "description": "First"}, {"label": "Beta", "description": "Second"}],
    }


def rpc_response(request_id, **choices):
    return {"id": request_id, "result": {"answers": {key: {"answers": [choice]} for key, choice in choices.items()}}}


class CodexLauncherArgsTests(unittest.TestCase):
    def test_launch_consumes_the_codexr_and_superme_prefix(self):
        codex_args = ["-m", "test-model", "-c", "key=value", "Test prompt"]
        for prefix in ([], ["--no-daemon"], ["--no-daemon", "--no-daemon"]):
            with self.subTest(prefix=prefix):
                argv = ["codex-structured.py", "launch", "--server-arg=--enable", "--", *prefix, *codex_args]
                with patch.object(sys, "argv", argv), patch.object(structured, "launch", return_value=17) as launch:
                    self.assertEqual(structured.main(), 17)
                launch.assert_awaited_once_with(codex_args, ["--enable"])

    def test_launch_preserves_no_daemon_in_other_argument_positions(self):
        for codex_args in (
            ["--", "--no-daemon"],
            ["A prompt mentioning --no-daemon"],
            ["Test prompt", "--no-daemon"],
            ["resume", "SESSION_ID", "--no-daemon"],
            ["-c", "--no-daemon"],
            ["--no-daemon=false"],
        ):
            with self.subTest(codex_args=codex_args):
                argv = ["codex-structured.py", "launch", "--", "--no-daemon", *codex_args]
                with patch.object(sys, "argv", argv), patch.object(structured, "launch", return_value=0) as launch:
                    self.assertEqual(structured.main(), 0)
                launch.assert_awaited_once_with(codex_args, [])


class CodexStructuredTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.folder = self.root / ".decisions"
        self.state = structured.Questions("test-terminal", "/test.sock", lambda _: self.root)
        self.owner = structured.WakeOwner(self.root / "codex.sock")
        for session in ("thread-1", "thread-2"):
            self.state.server({"method": "thread/started", "params": {
                "thread": {"id": session, "environments": [{"cwd": str(self.root), "environmentId": "local"}]},
            }})

    def request(self, request_id=0, thread="thread-1", blocking=True, questions=None):
        event = {"method": structured.QUESTION, "id": request_id, "params": {
            "threadId": thread, "turnId": "test-turn", "itemId": "test-call", "isBlocking": blocking,
            "questions": questions if questions is not None else [question("choice")],
        }}
        self.state.server(event)
        return event

    def resolve(self, request_id=0, thread="thread-1"):
        self.state.server({"method": structured.RESOLVED, "params": {"requestId": request_id, "threadId": thread}})

    def choose(self, path, choice="Beta", thread="thread-1"):
        return self.state.choose({"path": str(path), "session_id": thread, "choice": choice})

    async def panel_submit(self, path, stdin, choice="Beta"):
        sent = []

        class WebSocket:
            request = SimpleNamespace(path=structured.PANEL_PATH)

            async def recv(self):
                return json.dumps({"path": str(path), "session_id": "thread-1", "choice": choice})

            async def send(self, frame):
                sent.append(json.loads(frame))

        connected = asyncio.Event()
        connected.set()
        await structured.relay(WebSocket(), SimpleNamespace(stdin=stdin), self.state, connected, self.owner)
        return sent

    def test_busy_probe_can_close_cleanly_and_reconnect_to_same_owner(self):
        try:
            from websockets.asyncio.client import unix_connect
            from websockets.asyncio.server import unix_serve
        except ImportError:
            self.skipTest("launcher websocket runtime required")

        async def exercise():
            connected = asyncio.Event()
            connected.set()
            owner = SimpleNamespace(generation=object())
            generation = owner.generation
            methods = []

            async def forward(message, send):
                methods.append(message["method"])
                return {"id": message["id"], "result": {"thread": {"status": {"type": "active"}}}}

            owner.forward = forward
            with tempfile.TemporaryDirectory(dir="/tmp") as directory:
                path = str(Path(directory) / "probe.sock")
                async def handler(ws):
                    await structured.handle_connection(ws, None, None, connected, owner)

                with self.assertNoLogs("websockets.server", level="ERROR"):
                    async with unix_serve(handler, path=path):
                        for _ in range(2):
                            async with unix_connect(path=path, uri="ws://localhost" + structured.WAKE_PATH) as ws:
                                await ws.send(json.dumps({"id": 1, "method": "thread/read"}))
                                response = json.loads(await asyncio.wait_for(ws.recv(), 2))
                                self.assertEqual(response["result"]["thread"]["status"]["type"], "active")
            self.assertEqual(methods, ["thread/read", "thread/read"])
            self.assertTrue(connected.is_set())
            self.assertIs(owner.generation, generation)

        asyncio.run(exercise())

    def test_checked_choice_requires_the_saved_snapshot_and_live_request_to_agree(self):
        self.request()
        card, = self.folder.glob("*.md")
        initial = card.read_bytes()
        edited = initial.replace(b"Select a test option", b"Approve a different scope")
        card.write_bytes(edited)
        payload = {"path": str(card), "session_id": "thread-1", "choice": "Beta"}
        for contents in (initial, edited):
            with self.assertRaisesRegex(ValueError, "decision changed"):
                self.state.choose({**payload, "expected_digest": hashlib.sha256(contents).hexdigest()})
            self.assertEqual(card.read_bytes(), edited)

        card.write_bytes(initial)
        self.assertEqual(self.state.choose({**payload, "expected_digest": hashlib.sha256(initial).hexdigest()}),
                         rpc_response(0, choice="Beta"))

    def test_checked_panel_sends_choices_only_after_the_launcher_acknowledges_the_snapshot_check(self):
        try:
            from websockets.asyncio.server import unix_serve
            from websockets.exceptions import ConnectionClosedOK
        except ImportError:
            self.skipTest("launcher websocket runtime required")

        async def exercise():
            with tempfile.TemporaryDirectory(dir=structured.RUNTIME, prefix=structured.SOCKET_PREFIX) as folder:
                path = str(Path(folder) / structured.SOCKET_NAME)
                payload = {"endpoint": path, "path": "/fixture", "session_id": "thread-1", "choice": "Beta",
                           "expected_digest": "ab" * 32}
                received = []

                async def legacy(ws):
                    received.append(json.loads(await ws.recv()))
                    await ws.send(json.dumps({"error": "Invalid Codex question reply."}))
                    try:
                        received.append(json.loads(await ws.recv()))
                    except ConnectionClosedOK:
                        pass

                async with unix_serve(legacy, path=path):
                    with self.assertRaisesRegex(ValueError, "cannot verify the displayed decision"):
                        await asyncio.to_thread(structured.panel_answer, dict(payload), checked=True)
                self.assertEqual(received, [{"check": "card_digest"}])

                class Questions:
                    async def submit(self, message, stdin):
                        received.append(message)
                        return "submitted"

                connected = asyncio.Event()
                connected.set()

                async def current(ws):
                    await structured.relay(ws, SimpleNamespace(stdin=None), Questions(), connected, self.owner)

                async with unix_serve(current, path=path):
                    self.assertEqual(await asyncio.to_thread(structured.panel_answer, dict(payload), checked=True), "submitted")
                self.assertEqual(received[1:], [{key: value for key, value in payload.items() if key != "endpoint"}])

        asyncio.run(exercise())

    def test_standalone_wake_uses_the_connected_tuis_thread_and_inert_queue_input(self):
        session = "019b0000-0000-7000-8000-000000000001"
        other_session = "019b0000-0000-7000-8000-000000000002"
        wake_id = "019b0000-0000-7000-8000-000000000003"
        thread = {"id": session, "cwd": str(self.root), "status": {"type": "idle"}}
        owner = self.owner
        with patch.object(structured, "git_root", return_value=self.root):
            owner.server({"id": 99, "result": {"thread": thread}})
            self.assertFalse(owner.registration.exists())
            owner.client({"id": 99, "method": "thread/resume"})
            owner.server({"id": 99, "result": {"thread": thread}})
            self.assertEqual(json.loads(owner.registration.read_text()),
                             {"session_id": session, "project": str(self.root)})

        async def simulate(target, *, switch=False, wake_input=structured.WAKE_INPUT):
            incoming = iter([
                {"id": "read", "method": "thread/read", "params": {"threadId": target}},
                {"id": "queue", "method": "thread/queue/add", "params": {
                    "threadId": target, "clientUserMessageId": wake_id, "input": wake_input,
                }},
            ])
            forwarded, responses = [], []

            class Panel:
                request = SimpleNamespace(path=structured.WAKE_PATH)

                async def recv(self):
                    return json.dumps(next(incoming))

                async def send(self, response):
                    responses.append(json.loads(response))
                    if switch:
                        owner.clear()

            class AppServerInput:
                def write(self, frame):
                    request = json.loads(frame)
                    forwarded.append(request)
                    result = {"thread": thread} if request["method"] == "thread/read" else {
                        "queuedSubmission": {"id": "entry", "clientUserMessageId": wake_id},
                    }
                    self_response = {"id": request["id"], "result": result}
                    if owner.server(self_response):
                        raise AssertionError("An internal RPC response reached the TUI")

                async def drain(self):
                    pass

            connected = asyncio.Event()
            connected.set()
            await structured.relay(Panel(), SimpleNamespace(stdin=AppServerInput()), self.state, connected, owner)
            return forwarded, responses

        self.assertEqual(asyncio.run(simulate(other_session)), ([], []))
        sent, replies = asyncio.run(simulate(session, wake_input=[{"type": "text", "text": "private"}]))
        self.assertEqual([rpc["method"] for rpc in sent], ["thread/read"])
        self.assertEqual([reply["id"] for reply in replies], ["read"])
        sent, replies = asyncio.run(simulate(session))
        self.assertEqual([reply["id"] for reply in replies], ["read", "queue"])
        self.assertEqual(sent[-1]["params"], {
            "threadId": session, "clientUserMessageId": wake_id, "input": structured.WAKE_INPUT,
        })
        sent, replies = asyncio.run(simulate(session, switch=True))
        self.assertEqual([rpc["method"] for rpc in sent], ["thread/read"])
        self.assertEqual([reply["id"] for reply in replies], ["read"])
        self.assertFalse(owner.registration.exists())

    def test_failed_tui_switch_and_background_forks_keep_the_verified_owner(self):
        current = "019b0000-0000-7000-8000-000000000001"
        other = "019b0000-0000-7000-8000-000000000002"
        owner = self.owner
        with patch.object(structured, "git_root", return_value=self.root):
            owner.client({"id": 1, "method": "thread/start"})
            owner.server({"id": 1, "result": {"thread": {"id": current, "cwd": str(self.root)}}})
            original = json.loads(owner.registration.read_text())
            self.assertEqual(original, {"session_id": current, "project": str(self.root)})
            generation = owner.generation
            for key, params in enumerate(({"ephemeral": True}, {"attachToSource": True}), start=2):
                owner.client({"id": key, "method": "thread/fork", "params": {"threadId": current, **params}})
                owner.server({"id": key, "result": {"thread": {"id": other, "cwd": str(self.root)}}})
                owner.server({"method": "thread/closed", "params": {"threadId": other}})
                self.assertEqual(json.loads(owner.registration.read_text()), original)
                self.assertIs(owner.generation, generation)

            owner.client({"id": 4, "method": "thread/resume", "params": {"threadId": other}})
            self.assertFalse(owner.registration.exists())
            self.assertIsNot(owner.generation, generation)
            owner.server({"id": 4, "error": {"code": -32602}})
            self.assertEqual(json.loads(owner.registration.read_text()), original)

    def test_tui_turn_can_recover_a_verified_session_after_an_abandoned_switch(self):
        current = "019b0000-0000-7000-8000-000000000001"
        candidate = "019b0000-0000-7000-8000-000000000002"
        unrelated = "019b0000-0000-7000-8000-000000000003"
        owner = self.owner
        with patch.object(structured, "git_root", return_value=self.root):
            for key, session in enumerate((current, candidate), start=1):
                owner.client({"id": key, "method": "thread/start"})
                owner.server({"id": key, "result": {"thread": {"id": session, "cwd": str(self.root)}}})
                self.assertEqual(json.loads(owner.registration.read_text())["session_id"], session)
            owner.client({"id": 3, "method": "thread/unsubscribe", "params": {"threadId": candidate}})
            self.assertFalse(owner.registration.exists())

            owner.server({"method": "thread/started", "params": {"thread": {"id": unrelated, "cwd": str(self.root)}}})
            owner.server({"id": 4, "result": {"turn": {"id": "foreign"}}})
            self.assertFalse(owner.registration.exists())
            owner.client({"id": 4, "method": "turn/start", "params": {"threadId": unrelated}})
            owner.server({"id": 4, "result": {"turn": {"id": "foreign"}}})
            self.assertFalse(owner.registration.exists())

            owner.client({"id": 5, "method": "turn/start", "params": {"threadId": current}})
            self.assertFalse(owner.registration.exists())
            owner.server({"id": 5, "error": {"code": -32602}})
            self.assertFalse(owner.registration.exists())
            owner.client({"id": 6, "method": "turn/start", "params": {"threadId": current}})
            owner.server({"id": 6, "result": {"turn": {"id": "local"}}})
            self.assertEqual(json.loads(owner.registration.read_text()),
                             {"session_id": current, "project": str(self.root)})

    def test_overlapping_open_responses_cannot_publish_until_the_tui_confirms_a_known_thread(self):
        current = "019b0000-0000-7000-8000-000000000001"
        unintended = "019b0000-0000-7000-8000-000000000002"
        owner = self.owner
        with patch.object(structured, "git_root", return_value=self.root):
            owner.client({"id": 1, "method": "thread/start"})
            owner.server({"id": 1, "result": {"thread": {"id": current, "cwd": str(self.root)}}})
            original = json.loads(owner.registration.read_text())
            results = ({"error": {"code": -32602}},
                       {"result": {"thread": {"id": unintended, "cwd": str(self.root)}}})
            for first_id, newest_result in zip((2, 6), results):
                with self.subTest(newest_result=newest_result):
                    owner.client({"id": first_id, "method": "thread/resume", "params": {"threadId": unintended}})
                    owner.client({"id": first_id + 1, "method": "thread/start"})
                    owner.server({"id": first_id + 1, **newest_result})
                    self.assertFalse(owner.registration.exists())
                    owner.client({"id": first_id + 2, "method": "turn/start", "params": {"threadId": current}})
                    owner.server({"id": first_id, "error": {"code": -32602}})
                    owner.server({"id": first_id + 2, "result": {"turn": {"id": "still-overlapping"}}})
                    self.assertFalse(owner.registration.exists())

                    owner.client({"id": first_id + 3, "method": "turn/start", "params": {"threadId": current}})
                    owner.server({"id": first_id + 3, "result": {"turn": {"id": "after-switch"}}})
                    self.assertEqual(json.loads(owner.registration.read_text()), original)

    def test_native_answer_closes_only_after_server_resolution_and_replay_cannot_reopen(self):
        event = self.request()
        path, = self.folder.glob("*.md")
        self.assertTrue(self.state.client(rpc_response(0, choice="Alpha")))
        self.assertTrue(path.exists())
        self.resolve(thread="thread-2")
        self.assertTrue(path.exists())
        with self.assertRaises(ValueError):
            self.choose(path)
        self.resolve()
        self.assertFalse(path.exists())
        archived = path.parent / "done" / path.name
        self.assertIn('decision: "Alpha"', archived.read_text())
        self.state.server(event)
        self.state.server({**event, "id": 20})
        self.resolve()
        self.assertFalse(path.exists())

    def test_panel_choice_is_native_response_and_later_tui_response_is_dropped(self):
        self.request(blocking=False)
        path, = self.folder.glob("*.md")
        with self.assertRaises(ValueError):
            self.choose(path, thread="thread-2")
        self.assertEqual(self.choose(path), rpc_response(0, choice="Beta"))
        self.assertFalse(self.state.client(rpc_response(0, choice="Alpha")))
        self.assertTrue(path.exists())
        self.resolve()
        self.assertIn('decision: "Beta"', (self.folder / "done" / path.name).read_text())

    def test_partial_panel_choices_do_not_override_a_complete_native_response(self):
        self.request(questions=[question("one"), question("two")])
        first, second = (card.path for card in self.state.active[0].cards)
        self.assertIsNone(self.choose(first))
        self.assertIn('structured_picked: "Beta"', first.read_text())
        self.assertTrue(self.state.client(rpc_response(0, one="Alpha", two="Beta")))
        with self.assertRaises(ValueError):
            self.choose(second)
        self.resolve()
        archived = (self.folder / "done" / first.name).read_text()
        self.assertIn('decision: "Alpha"', archived)
        self.assertNotIn("structured_picked", archived)

    def test_panel_sends_whole_form_once(self):
        self.request(questions=[question("one"), question("two")])
        first, second = (card.path for card in self.state.active[0].cards)
        self.assertIsNone(self.choose(second))
        self.assertEqual(self.choose(first, "Alpha"), rpc_response(0, one="Alpha", two="Beta"))

    def test_identical_calls_in_different_threads_and_cancellation(self):
        self.request()
        self.request(1, thread="thread-2")
        first = self.state.active[0].cards[0].path
        second = self.state.active[1].cards[0].path
        self.assertNotEqual(first, second)
        self.assertTrue(self.state.client({"method": "turn/interrupt", "id": 30, "params": {
            "threadId": "thread-1", "turnId": "test-turn",
        }}))
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())
        self.assertFalse(self.state.client(rpc_response(0, choice="Alpha")))
        self.state.server({"method": "turn/completed", "params": {"threadId": "thread-2", "turn": {"id": "test-turn"}}})
        for archived in (self.folder / "done").glob("*.md"):
            self.assertIn('status: "canceled"', archived.read_text())
            self.assertNotIn("decision:", archived.read_text())

    def test_empty_native_reply_closes_without_a_decision(self):
        self.request()
        path, = self.folder.glob("*.md")
        self.assertTrue(self.state.client(rpc_response(0)))
        self.resolve()
        self.assertIn('status: "canceled"', (self.folder / "done" / path.name).read_text())

    def test_any_secret_question_suppresses_the_entire_form(self):
        self.request(questions=[question("normal"), question("secret", secret=True)])
        self.assertFalse(self.folder.exists())
        self.assertTrue(self.state.client(rpc_response(0, secret="secret content")))
        self.resolve()
        self.assertFalse(self.folder.exists())

    def test_native_free_text_never_goes_into_a_panel_file(self):
        self.request(questions=[{**question("choice"), "options": None}])
        path, = self.folder.glob("*.md")
        self.assertIn("options: []", path.read_text())
        self.assertTrue(self.state.client(rpc_response(0, choice="sensitive value")))
        self.resolve()
        archive = (self.folder / "done" / path.name).read_text()
        self.assertIn('status: "decided"', archive)
        self.assertNotIn("sensitive value", archive)
        self.assertNotIn("decision:", archive)

    def test_panel_relay_writes_native_rpc_without_ordinary_prompt(self):
        self.request()
        path, = self.folder.glob("*.md")
        frames = []

        class Stdin:
            def is_closing(self):
                return False

            def write(self, frame):
                frames.append(json.loads(frame))

            async def drain(self):
                pass

        sent = asyncio.run(self.panel_submit(path, Stdin()))
        self.assertEqual(frames, [rpc_response(0, choice="Beta")])
        self.assertEqual(sent, [{"status": "submitted"}])

    def test_panel_retry_after_zero_byte_failure_preserves_other_staged_choices(self):
        self.request(questions=[question("one"), question("two")])
        first, second = (card.path for card in self.state.active[0].cards)
        writes = []

        class Stdin:
            failure_mode = ""

            def is_closing(self):
                return self.failure_mode == "closed"

            def write(self, frame):
                if self.failure_mode == "write":
                    raise BrokenPipeError("test pipe failed before accepting bytes")
                writes.append(os.write(receiver.stdin.fileno(), frame))

            async def drain(self):
                pass

        receive = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"]
        with subprocess.Popen(receive, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as receiver:
            stdin = Stdin()
            self.assertEqual(asyncio.run(self.panel_submit(first, stdin, "Alpha")), [{"status": "staged"}])
            for mode, message in (("closed", "The answer was not sent. Try again."),
                                  ("write", "test pipe failed before accepting bytes")):
                stdin.failure_mode = mode
                self.assertEqual(asyncio.run(self.panel_submit(second, stdin)), [{"error": message}])
            bytes_before_retry = sum(writes)
            self.assertEqual(bytes_before_retry, 0)
            self.assertIn('structured_picked: "Alpha"', first.read_text())
            self.assertNotIn("structured_picked", second.read_text())
            self.assertEqual(list((self.folder / "done").glob("*.md")), [])

            stdin.failure_mode = ""
            self.assertEqual(asyncio.run(self.panel_submit(second, stdin)), [{"status": "submitted"}])
            output, _ = receiver.communicate(timeout=5)
            self.assertEqual(receiver.returncode, 0)
        frames = [json.loads(line) for line in output.splitlines()]
        self.assertEqual(writes, [len(output)])
        self.assertEqual(frames, [rpc_response(0, one="Alpha", two="Beta")])
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.resolve()
        for path, choice in ((first, "Alpha"), (second, "Beta")):
            self.assertFalse(path.exists())
            self.assertIn(f'decision: "{choice}"', (self.folder / "done" / path.name).read_text())
        print(f"Native retry pipe: bytes_before_retry={bytes_before_retry}, frames_received={len(frames)}")

    def test_panel_does_not_resend_when_write_outcome_is_unknown(self):
        self.request(questions=[question("one"), question("two")])
        first, second = (card.path for card in self.state.active[0].cards)
        self.assertIsNone(self.choose(first, "Alpha"))
        frames = []
        test = self

        class Stdin:
            def is_closing(self):
                return False

            def write(self, frame):
                frames.append(json.loads(frame))

            async def drain(self):
                await asyncio.sleep(0)
                test.assertFalse(test.state.client(rpc_response(0, one="Beta", two="Alpha")))
                raise ConnectionResetError("test lost the delivery receipt")

        stdin = Stdin()
        self.assertEqual(asyncio.run(self.panel_submit(second, stdin)), [{"status": "unconfirmed"}])
        for path, choice in ((first, "Alpha"), (second, "Beta")):
            self.assertIn('status: "pending"', path.read_text())
            self.assertIn('structured_delivery: "unconfirmed"', path.read_text())
            self.assertIn(f'structured_picked: "{choice}"', path.read_text())
        self.resolve(thread="thread-2")
        self.resolve(request_id=1)
        [duplicate] = asyncio.run(self.panel_submit(second, stdin))
        self.assertIn("error", duplicate)
        self.assertTrue(second.exists())
        self.assertEqual(frames, [rpc_response(0, one="Alpha", two="Beta")])
        self.resolve()
        for path, choice in ((first, "Alpha"), (second, "Beta")):
            self.assertFalse(path.exists())
            archived = (self.folder / "done" / path.name).read_text()
            self.assertIn(f'decision: "{choice}"', archived)
            self.assertNotIn("structured_delivery", archived)

    def test_tui_relay_forwards_the_native_answer_and_cancellation(self):
        self.request()
        self.request(1, thread="thread-2")
        answered = self.state.active[0].cards[0].path
        canceled = self.state.active[1].cards[0].path
        answer = rpc_response(0, choice="Alpha")
        interrupt = {"id": 30, "method": "turn/interrupt", "params": {"threadId": "thread-2", "turnId": "test-turn"}}
        resolved = {"method": structured.RESOLVED, "params": {"requestId": 0, "threadId": "thread-1"}}
        frames = []
        events = []
        test = self

        async def exercise():
            connected = asyncio.Event()
            output = asyncio.StreamReader()

            class Stdin:
                def write(self, frame):
                    frames.append(json.loads(frame))

                async def drain(self):
                    pass

            stdin = Stdin()

            class Tui:
                request = SimpleNamespace(path="/")

                async def __aiter__(self):
                    yield json.dumps(answer)
                    [duplicate] = await test.panel_submit(answered, stdin)
                    test.assertIn("error", duplicate)
                    test.assertTrue(answered.exists())
                    output.feed_data((json.dumps(resolved) + "\n").encode())
                    yield json.dumps(interrupt)
                    output.feed_eof()
                    await asyncio.Future()

                async def send(self, frame):
                    events.append(json.loads(frame))

            child = SimpleNamespace(stdin=stdin, stdout=output)
            await asyncio.wait_for(structured.relay(Tui(), child, self.state, connected, self.owner), timeout=3)

        asyncio.run(exercise())
        self.assertEqual(frames, [answer, interrupt])
        self.assertEqual(events, [resolved])
        self.assertIn('decision: "Alpha"', (self.folder / "done" / answered.name).read_text())
        self.assertIn('status: "canceled"', (self.folder / "done" / canceled.name).read_text())

    def test_disconnect_without_resolution_keeps_an_unconfirmed_answer_pending(self):
        self.request()
        path, = self.folder.glob("*.md")
        self.assertTrue(self.state.client(rpc_response(0, choice="Alpha")))

        class Tui:
            request = SimpleNamespace(path="/")

            async def __aiter__(self):
                for frame in ():
                    yield frame

        async def disconnect():
            output = asyncio.StreamReader()
            output.feed_eof()
            child = SimpleNamespace(stdout=output)
            await structured.relay(Tui(), child, self.state, asyncio.Event(), self.owner)

        asyncio.run(disconnect())
        self.assertIn('status: "pending"', path.read_text())
        self.assertIn('structured_delivery: "unconfirmed"', path.read_text())
        self.resolve()
        self.assertFalse(path.exists())
        self.assertIn('decision: "Alpha"', (self.folder / "done" / path.name).read_text())


if __name__ == "__main__":
    unittest.main()
