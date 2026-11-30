#!/usr/bin/env python3
"""Mirror Codex app-server's native question requests for an opted-in Codex TUI."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4


QUESTION = "item/tool/requestUserInput"
RESOLVED = "serverRequest/resolved"
SOURCE = "codex-structured"
SOCKET_NAME = "codex.sock"
SOCKET_PREFIX = "herdr-codex-"
RUNTIME = Path("/tmp").resolve()
PANEL_PATH = "/decisions"
SNAPSHOT_PROBE = {"check": "card_digest"}
SNAPSHOT_ACK = {"supports": "card_digest"}
WAKE_PATH = "/inbox-wake"
WAKE_INPUT = [{"type": "text", "text": "[herdr:decisions:inbox]", "text_elements": []}]
THREAD_OPEN = {"thread/start", "thread/resume", "thread/fork"}
WAKE_REQUEST_PREFIX = "herdr-inbox:"


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def render_card(meta, body):
    header = "\n".join(f"{key}: {encode(value)}" for key, value in meta.items())
    return f"---\n{header}\n---\n{body}\n"


def write_card(path, meta, body):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(render_card(meta, body))
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def git_root(cwd):
    result = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"],
                            text=True, capture_output=True, timeout=5)
    return Path(result.stdout.strip()) if result.returncode == 0 and result.stdout.strip() else None


@dataclass
class Card:
    question_id: str
    path: Path
    meta: dict
    body: str

    def save(self):
        try:
            write_card(self.path, self.meta, self.body)
        except OSError as error:
            print(f"codex-structured: {error}", file=sys.stderr)

    def close(self, answers):
        answer = answers.get(self.question_id)
        status = "decided" if self.question_id in answers else "canceled"
        meta = {**self.meta, "status": status}
        meta.pop("structured_picked", None)
        meta.pop("structured_delivery", None)
        # Native free text can contain sensitive information. Archive only known option labels.
        if answer is not None:
            meta["decision"] = answer
        write_card(self.path, meta, self.body)
        destination = self.path.parent / "done"
        destination.mkdir(exist_ok=True)
        self.path.replace(destination / self.path.name)


@dataclass
class Request:
    thread_id: str
    turn_id: str
    cards: list
    picked: dict = field(default_factory=dict)
    response: dict | None = None


class Questions:
    """Serialize both answer sources on the app-server connection's event loop."""

    def __init__(self, terminal, endpoint, root_of=git_root):
        self.terminal = terminal
        self.endpoint = endpoint
        self.root_of = root_of
        self.roots = {}
        self.active = {}
        self.finished = set()
        self.seen = set()
        self.cards = {}

    def opened_thread(self, thread):
        # The app-server supplies the actual thread environment, including after a TUI resume.
        environments = thread.get("environments") or []
        local = next((env for env in environments if env.get("environmentId") == "local"), {})
        cwd = local.get("cwd") if environments else thread.get("cwd")
        if cwd and thread.get("id") and thread["id"] not in self.roots:
            self.roots[thread["id"]] = self.root_of(cwd)

    def open_request(self, request_id, params):
        if request_id in self.active or request_id in self.finished:
            return
        thread, turn, item = (params.get(key) for key in ("threadId", "turnId", "itemId"))
        questions = params.get("questions") or []
        root = self.roots.get(thread)
        if not root or not turn or not item or not questions:
            return
        # A reply resolves the whole form, so keep a mixed form entirely in Codex.
        if any(question.get("isSecret") is not False for question in questions):
            return
        ids = [question.get("id") for question in questions]
        if not all(isinstance(key, str) and key for key in ids) or len(set(ids)) != len(ids):
            return
        binding = (thread, turn, item)
        if binding in self.seen:
            return
        folder = root / ".decisions"
        folder.mkdir(exist_ok=True)
        if folder.is_symlink() or (folder / "done").is_symlink():
            return
        request = Request(thread, turn, [])
        panel_can_answer = all(
            question.get("options") and
            len({option["label"] for option in question["options"]}) == len(question["options"])
            for question in questions
        )
        for question in questions:
            question_id = question["id"]
            digest = hashlib.sha256(encode([*binding, question_id]).encode()).hexdigest()
            path = folder / f"codex-structured-{digest}.md"
            if path.exists() or (folder / "done" / path.name).exists():
                return
            options = question.get("options") or []
            labels = [option["label"] for option in options] if panel_can_answer else []
            title = question.get("header") or question["question"]
            body = question["question"]
            if options:
                body += "\n\n" + "\n".join(f"- **{option['label']}** — {option['description']}" for option in options)
            meta = {
                "title": title, "status": "pending", "requester": self.terminal,
                "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
                "options": labels, "source": SOURCE, "session_id": thread,
                "structured_socket": self.endpoint,
            }
            request.cards.append(Card(question_id, path, meta, body))
        self.active[request_id] = request
        self.seen.add(binding)
        for card in request.cards:
            write_card(card.path, card.meta, card.body)
            self.cards[str(card.path)] = request_id, card

    def server(self, message):
        method, params = message.get("method"), message.get("params") or {}
        if method == "thread/started":
            self.opened_thread(params["thread"])
        elif isinstance(message.get("result"), dict) and isinstance(message["result"].get("thread"), dict):
            self.opened_thread(message["result"]["thread"])
        elif method == QUESTION:
            self.open_request(message["id"], params)
        elif method == RESOLVED:
            key = params.get("requestId")
            request = self.active.get(key)
            if request and request.thread_id == params.get("threadId"):
                self.close(key, request.response)
        elif method in {"turn/completed", "thread/closed"}:
            turn = (params.get("turn") or {}).get("id")
            for key, request in list(self.active.items()):
                if request.thread_id == params.get("threadId") and (method == "thread/closed" or request.turn_id == turn):
                    self.close(key)

    def client(self, message):
        if message.get("method") == "turn/interrupt":
            params = message.get("params") or {}
            interrupted = params.get("threadId"), params.get("turnId")
            for key, request in list(self.active.items()):
                if request.response is None and (request.thread_id, request.turn_id) == interrupted:
                    self.close(key)
            return True
        if "method" in message or "id" not in message:
            return True
        key = message["id"]
        if key in self.finished:
            return False
        if request := self.active.get(key):
            if request.response is not None:
                return False
            result = message.get("result") or {}
            answers = result.get("answers") or {}
            # Keep only an indication for free text. The original response still goes to Codex.
            request.response = {}
            for card in request.cards:
                values = (answers.get(card.question_id) or {}).get("answers") or []
                if len(values) == 1 and values[0] in card.meta["options"]:
                    request.response[card.question_id] = values[0]
                elif any(value.strip() for value in values):
                    request.response[card.question_id] = None
        return True

    def choose(self, payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("path"), str):
            raise ValueError("Invalid Codex question reply.")
        route = self.cards.get(payload.get("path"))
        if route is None:
            raise ValueError("This Codex question is no longer pending.")
        key, card = route
        request = self.active[key]
        if request.thread_id != payload.get("session_id") or payload.get("choice") not in card.meta["options"]:
            raise ValueError("The answer does not match this Codex question.")
        if card.meta.get("structured_delivery") == "unconfirmed":
            raise ValueError("Waiting for Codex to confirm this answer.")
        if request.response is not None or card.question_id in request.picked:
            raise ValueError("An answer has already been submitted.")
        if "expected_digest" in payload:
            canonical = render_card(card.meta, card.body).encode("utf-8")
            changed = "The decision changed. Refresh and review it again."
            if payload["expected_digest"] != hashlib.sha256(canonical).hexdigest() or card.path.parent.is_symlink():
                raise ValueError(changed)
            try:
                with os.fdopen(os.open(card.path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
                    if file.read(len(canonical) + 1) != canonical:
                        raise ValueError(changed)
            except FileNotFoundError:
                raise ValueError(changed) from None
        request.picked[card.question_id] = payload["choice"]
        if len(request.picked) < len(request.cards):
            card.meta["structured_picked"] = payload["choice"]
            card.save()
            return None
        # Claim the form before the first await so the panel and TUI cannot both send it.
        request.response = dict(request.picked)
        answers = {question_id: {"answers": [choice]} for question_id, choice in request.response.items()}
        return {"id": key, "result": {"answers": answers}}

    def await_resolution(self, key):
        request = self.active[key]
        for card in request.cards:
            card.meta["structured_delivery"] = "unconfirmed"
            choice = request.response.get(card.question_id)
            if choice is None:
                card.meta.pop("structured_picked", None)
            else:
                card.meta["structured_picked"] = choice
            card.save()

    async def submit(self, payload, stdin):
        response = self.choose(payload)
        if response is None:
            return "staged"
        key = response["id"]
        frame = (encode(response) + "\n").encode()
        try:
            if stdin.is_closing():
                raise BrokenPipeError("The answer was not sent. Try again.")
            stdin.write(frame)
        except BrokenPipeError:
            # The pipe rejected the write before accepting bytes. Reopen just the last choice.
            _, card = self.cards[payload["path"]]
            request = self.active[key]
            request.picked.pop(card.question_id)
            request.response = None
            raise
        except OSError:
            self.await_resolution(key)
            return "unconfirmed"

        self.await_resolution(key)
        try:
            await stdin.drain()
        except OSError:
            # The app-server may already have read the frame. Only its resolution can clear it.
            return "unconfirmed"
        return "submitted"

    def close(self, key, answers=None):
        request = self.active.pop(key)
        self.finished.add(key)
        for card in request.cards:
            self.cards.pop(str(card.path), None)
        for card in request.cards:
            if card.path.exists():
                try:
                    card.close(answers or {})
                except OSError as error:
                    print(f"codex-structured: {error}", file=sys.stderr)


class WakeOwner:
    """Expose only the thread opened by this launcher's currently connected TUI."""

    def __init__(self, endpoint):
        self.registration = Path(endpoint).with_name("wake-owner.json")
        self.binding = None
        self.previous = None
        self.generation = object()
        self.opening = set()
        self.overlapping_opens = False
        self.recovering = None
        self.requests = {}

    def revoke_registration(self):
        self.generation = object()
        self.recovering = None
        with suppress(OSError):
            self.registration.unlink(missing_ok=True)

    def clear(self):
        self.binding = self.previous = None
        self.opening.clear()
        self.overlapping_opens = False
        self.revoke_registration()

    def forget(self, session):
        if self.previous and session == self.previous[0]:
            self.previous = None
        if self.binding and session == self.binding[0]:
            self.binding = None
            self.revoke_registration()

    def publish(self):
        if not self.binding:
            return
        session, cwd = self.binding
        if project := git_root(cwd):
            # The directory is private and unique to this launcher process.
            draft = self.registration.with_suffix(".tmp")
            draft.write_text(encode({"session_id": session, "project": str(project)}), encoding="utf-8")
            draft.replace(self.registration)

    def bind(self, binding):
        if self.binding != binding:
            self.previous = self.binding
            self.binding = binding
            self.revoke_registration()
        self.publish()

    def client(self, message):
        method, key = message.get("method"), message.get("id")
        params = message.get("params") or {}
        if method in THREAD_OPEN and type(key) in (int, str):
            # Side chats and temporary helpers share the TUI connection with the main thread.
            if params.get("ephemeral") is True or (method == "thread/fork" and params.get("attachToSource") is True):
                return
            if self.opening:
                self.overlapping_opens = True
                if self.binding:
                    self.previous, self.binding = self.binding, None
            self.opening.add(key)
            self.revoke_registration()
        elif method == "thread/unsubscribe":
            self.forget(params.get("threadId"))
        elif method == "turn/start":
            self.recovering = None
            # A real TUI turn can recover an already verified thread after an abandoned switch.
            if not self.opening and type(key) in (int, str) and not self.registration.is_file():
                for binding in (self.binding, self.previous):
                    if binding and params.get("threadId") == binding[0]:
                        self.recovering = key, binding
                        break

    def server(self, message):
        key = message.get("id")
        if "method" not in message and isinstance(key, str) and key.startswith(WAKE_REQUEST_PREFIX):
            waiting = self.requests.get(key)
            if waiting is not None and not waiting.done():
                waiting.set_result(message)
            return False
        if message.get("method") == "thread/closed":
            self.forget((message.get("params") or {}).get("threadId"))
        if "method" in message or type(key) not in (int, str):
            return True
        if self.recovering and key == self.recovering[0]:
            _, binding = self.recovering
            self.recovering = None
            result = message.get("result")
            turn = result.get("turn") if isinstance(result, dict) else None
            if isinstance(turn, dict) and isinstance(turn.get("id"), str) and turn["id"] and "error" not in message:
                if binding in (self.binding, self.previous):
                    self.bind(binding)
            return True
        if key not in self.opening:
            return True
        self.opening.remove(key)
        if self.overlapping_opens:
            # Response order does not establish which overlapping open the TUI selected.
            self.overlapping_opens = bool(self.opening)
            return True
        if "result" not in message and isinstance(message.get("error"), dict):
            self.publish()
            return True
        result = message.get("result")
        thread = result.get("thread") if isinstance(result, dict) and "error" not in message else None
        if isinstance(thread, dict) and thread.get("ephemeral") is True:
            self.publish()
            return True
        self.bind(self.thread_binding(thread))
        return True

    @staticmethod
    def thread_binding(thread):
        if not isinstance(thread, dict):
            return None
        session = thread.get("id", "")
        environments = thread.get("environments")
        if environments is not None:
            if (not isinstance(environments, list) or not environments or not isinstance(environments[0], dict)
                    or environments[0].get("environmentId") != "local"):
                return None
            cwd = environments[0].get("cwd", "")
        else:
            cwd = thread.get("cwd", "")
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not isinstance(session, str) or not session:
            return None
        with suppress(ValueError):
            if str(UUID(session)) == session:
                return session, cwd
        return None

    async def forward(self, message, send):
        method, params, key = message["method"], message["params"], message["id"]
        if self.opening or not self.binding or not self.registration.is_file() or params.get("threadId") != self.binding[0]:
            raise ValueError("The originating Codex TUI does not own this thread.")
        session = self.binding[0]
        if method == "thread/read":
            payload = {"threadId": session, "includeTurns": False}
        elif method == "thread/queue/add":
            wake_id = params["clientUserMessageId"]
            if str(UUID(wake_id)) != wake_id or params.get("input") != WAKE_INPUT:
                raise ValueError("Invalid inbox wake request.")
            payload = {"threadId": session, "clientUserMessageId": wake_id, "input": WAKE_INPUT}
        else:
            raise ValueError("Unsupported inbox wake method.")
        internal = WAKE_REQUEST_PREFIX + str(uuid4())
        done = asyncio.get_running_loop().create_future()
        self.requests[internal] = done
        try:
            await send({"id": internal, "method": method, "params": payload})
            return {**await asyncio.wait_for(done, 4), "id": key}
        finally:
            self.requests.pop(internal, None)


async def relay(websocket, child, questions, connected, owner):
    async def send(message):
        child.stdin.write((encode(message) + "\n").encode())
        await child.stdin.drain()

    async def to_codex():
        async for frame in websocket:
            message = json.loads(frame)
            if questions.client(message):
                owner.client(message)
                await send(message)

    async def to_tui():
        while frame := await child.stdout.readline():
            message = json.loads(frame)
            try:
                if not owner.server(message):
                    continue
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                print(f"codex-structured inbox wake: {error}", file=sys.stderr)
            try:
                questions.server(message)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                print(f"codex-structured: {error}", file=sys.stderr)
            await websocket.send(frame.decode().rstrip("\n"))

    if websocket.request.path == WAKE_PATH:
        generation = owner.generation
        for method in ("thread/read", "thread/queue/add"):
            try:
                message = json.loads(await asyncio.wait_for(websocket.recv(), 3))
                if (not connected.is_set() or owner.generation is not generation
                        or message.get("method") != method):
                    raise ValueError("The originating Codex TUI is unavailable for this inbox wake.")
                result = await owner.forward(message, send)
                await websocket.send(encode(result))
                if "error" in result:
                    break
            except (ValueError, KeyError, TypeError, AttributeError, OSError, asyncio.TimeoutError):
                break
        return

    if websocket.request.path == PANEL_PATH:
        try:
            payload = json.loads(await asyncio.wait_for(websocket.recv(), 3))
            if payload == SNAPSHOT_PROBE and connected.is_set():
                await websocket.send(encode(SNAPSHOT_ACK))
                payload = json.loads(await asyncio.wait_for(websocket.recv(), 3))
                digest = payload.get("expected_digest") if isinstance(payload, dict) else None
                if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
                    raise ValueError("The displayed decision snapshot is required.")
            if not connected.is_set():
                raise ValueError("The originating Codex TUI is not connected.")
            result = {"status": await questions.submit(payload, child.stdin)}
        except (OSError, ValueError, asyncio.TimeoutError) as error:
            result = {"error": str(error)}
        await websocket.send(encode(result))
        return

    if connected.is_set():
        await websocket.close(code=1008, reason="One Codex TUI per launcher")
        return
    connected.set()
    tasks = [asyncio.create_task(to_codex()), asyncio.create_task(to_tui())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        connected.clear()
        owner.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for key, request in list(questions.active.items()):
            if request.response is None:
                questions.close(key)
            else:
                questions.await_resolution(key)


async def handle_connection(websocket, child, questions, connected, owner):
    from websockets.exceptions import ConnectionClosedOK

    # A busy-session probe ends after thread/read, without a queue request.
    with suppress(ConnectionClosedOK):
        await relay(websocket, child, questions, connected, owner)


async def launch(tui_args, server_args):
    from websockets.asyncio.server import unix_serve

    terminal = os.environ.get("HC_TERMINAL_ID")
    if not terminal:
        raise ValueError("Run this launcher from the originating Herdr terminal.")
    if any(arg.startswith("--remote") for arg in tui_args):
        raise ValueError("The launcher supplies the TUI's --remote endpoint.")
    with tempfile.TemporaryDirectory(dir=RUNTIME, prefix=SOCKET_PREFIX) as directory:
        endpoint = str(Path(directory) / SOCKET_NAME)
        questions = Questions(terminal, endpoint)
        owner = WakeOwner(endpoint)
        connected = asyncio.Event()
        async with unix_serve(lambda ws: handle_connection(ws, child, questions, connected, owner), path=endpoint,
                              origins=[None], max_size=32 * 1024 * 1024):
            child = await asyncio.create_subprocess_exec(
                "codex", "app-server", *server_args, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, limit=32 * 1024 * 1024,
            )
            try:
                tui = await asyncio.create_subprocess_exec("codex", "--remote", f"unix://{endpoint}", *tui_args)
                try:
                    return await tui.wait()
                finally:
                    if tui.returncode is None:
                        with suppress(ProcessLookupError):
                            tui.terminate()
                        await tui.wait()
            finally:
                child.stdin.close()
                try:
                    await asyncio.wait_for(child.wait(), 3)
                except asyncio.TimeoutError:
                    with suppress(ProcessLookupError):
                        child.kill()
                    await child.wait()


def panel_answer(data, *, checked=False):
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.client import unix_connect

    if not isinstance(data, dict) or not isinstance(data.get("endpoint"), str):
        raise ValueError("Invalid Codex question endpoint.")
    if checked and (not isinstance(data.get("expected_digest"), str)
                    or not re.fullmatch(r"[a-f0-9]{64}", data["expected_digest"])):
        raise ValueError("The displayed decision snapshot is required.")
    endpoint = Path(data.pop("endpoint"))
    parent = endpoint.parent
    if (endpoint.name != SOCKET_NAME or parent.parent != RUNTIME
            or not re.fullmatch(SOCKET_PREFIX + r"[a-z0-9_]+", parent.name)):
        raise ValueError("Invalid Codex question endpoint.")
    directory, socket = parent.lstat(), endpoint.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_mode & 0o077
            or not stat.S_ISSOCK(socket.st_mode) or directory.st_uid != os.getuid()
            or socket.st_uid != os.getuid()):
        raise ValueError("The Codex question endpoint is not owned by this user.")
    with unix_connect(path=str(endpoint), uri=f"ws://localhost{PANEL_PATH}", open_timeout=3) as conn:
        if checked:
            # Older running launchers safely reject the probe as it contains no card or choice.
            try:
                conn.send(encode(SNAPSHOT_PROBE))
                capability = json.loads(conn.recv(timeout=3))
            except (ConnectionClosed, OSError, ValueError):
                capability = None
            if capability != SNAPSHOT_ACK:
                conn.close()
                raise ValueError("This Codex launcher cannot verify the displayed decision. Reopen the session with the updated launcher.")
        try:
            conn.send(encode(data))
            result = json.loads(conn.recv(timeout=3))
        except (ConnectionClosed, OSError):
            return "unconfirmed"
    if "error" in result:
        raise ValueError(result["error"])
    return result["status"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    run = actions.add_parser("launch")
    run.add_argument("--server-arg", action="append", default=[])
    run.add_argument("tui_args", nargs=argparse.REMAINDER)
    for action in ("answer", "answer-checked"):
        actions.add_parser(action).add_argument("payload")
    args = parser.parse_args()
    try:
        if args.action in {"answer", "answer-checked"}:
            print(panel_answer(json.loads(args.payload), checked=args.action == "answer-checked"))
            return 0
        tui_args = args.tui_args
        if tui_args[:1] == ["--"]:
            tui_args = tui_args[1:]
        # Shell wrappers prefix --no-daemon. This launch already uses a private app-server.
        first_tui_arg = 0
        while first_tui_arg < len(tui_args) and tui_args[first_tui_arg] == "--no-daemon":
            first_tui_arg += 1
        return asyncio.run(launch(tui_args[first_tui_arg:], args.server_arg))
    except (ImportError, OSError, ValueError, TimeoutError) as error:
        parser.exit(1, f"codex-structured: {error}\n")
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
