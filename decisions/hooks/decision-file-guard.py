#!/usr/bin/env python3
"""Check for missing decision cards on Stop and manage Codex decision cards.

With no arguments, check Claude Code's Stop payload. With --codex, check Codex's
Stop payload. With --codex-inbox, return replies to their owner's prompt hook.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

ASKS = {
    "zh": re.compile(
        "你決定|由你決定|你來決定|你同意的話|你同意後|要你核准|等你核准|需要你核准|請你核准"
        "|等你放行|你放行後|你確認後|等你確認|需要你確認|需要你的決定|等你的決定"
    ),
    "en": re.compile(
        r"your call|up to you|you decide|for you to decide|need your (decision|approval|go-ahead|sign-off)"
        r"|(waiting|wait) (for|on) your (decision|approval|go-ahead|confirmation)"
        r"|once you (approve|confirm|sign off)|if you (approve|agree)",
        re.I,
    ),
}
CODEX_ASKS = {
    "zh": re.compile(
        r"等你(?:整批)?批准|請你?(?:整批)?(?:批准|核可|放行|裁決|選擇|選一)"
        r"|需要你(?:批准|核可|裁決|選擇)|請你?確認是否|仍[待需]你(?:的)?(?:批准|核可|裁決)"
        r"|(?:要不要|是否|可否|批准|同意|核可|選擇|駁回)[^。！？\n]{0,80}(?:嗎[？?]|[？?])"
        r"|(?:要|該)[^。！？\n]{1,80}嗎[？?]"
    ),
    "en": re.compile(
        r"\b(?:please (?:approve|reject|choose|pick|decide|confirm (?:if|whether))"
        r"|(?:do|would) you (?:approve|reject|agree|want me to proceed)"
        r"|(?:can|could|will) you (?:approve|reject|choose|pick|decide)"
        r"|which (?:option|approach|path) (?:do you prefer|should (?:I|we) (?:take|choose|use))"
        r"|should (?:I|we) (?:proceed|go ahead))\b"
        r"|^\s*\**(?:approve|reject) (?:this|the) [^.!?\n]+\?",
        re.I | re.M,
    ),
}
# What makes a matched phrase something other than a request: a negation just before it in the
# same clause ("沒有事要你決定"), or a past marker just after it ("你決定了 A", "你放行後已經建好").
NEGATED = {
    "zh": re.compile(r"(沒有|沒|不用|不需要|不必|不會|不是|不算|不在|並非|無需|無須|無)[^，。；：！？,;:!?\n]{0,8}$|不$"),
    "en": re.compile(r"\b(no|not|nothing|never|without|don't|doesn't|didn't|isn't|needn't)\b[^.,;:!?\n]{0,30}$", re.I),
}
PAST = {"zh": re.compile(r"^(了|過|的|好|[，,]?\s*(我|就)?(已經|已))"), "en": re.compile(r"^d\b")}
# Quoted text and code are talked about, not said.
QUOTED = re.compile(r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"\n]*\"|```.*?```|`[^`\n]*`", re.S)
CODEX_SENTENCE = re.compile(r".*?(?:[。！？；\n]|[.!?;](?=[\s*_~)\]]|$)|$)", re.S)
CODEX_WAIT_SUMMARY = re.compile(
    r"(?:目前|現在)?仍?在?等你(?:整批)?(?:批准|核准|放行|確認)[。！.!]?"
    r"|(?:(?:I am|I'm|we are|we're) )?(?:still )?waiting for your "
    r"(?:decision|approval|go-ahead|confirmation)[.!]?",
    re.I,
)
MENTIONS_FILE = re.compile(r"\.decisions|決策檔|決策面板|待決策|decision file|decisions panel", re.I)
REASONS = {
    "zh": (
        "回覆在請使用者決定，但沒有決策檔：照 ~/.claude/rules/decisions.md 寫 "
        ".decisions/<日期>-<代號>.md；如果其實不需要決定，回一句說明即可"
    ),
    "en": (
        "The reply asks the user to decide, but there is no decision file: write "
        ".decisions/<date>-<slug>.md as ~/.claude/rules/decisions.md describes. "
        "If no decision is needed after all, say so in one sentence."
    ),
}
CODEX_REASONS = {
    "zh": (
        "最後一則回覆在請使用者決策，找不到本 Codex session 的待決策卡。"
        "請依 AGENTS.md，用 decision-file-guard.py create 補上原題、選項、建議理由及批准頁連結，"
        "並在回覆引用卡片路徑。如果這則回覆無需決策，直接說明即可。"
    ),
    "en": (
        "The final reply asks for a decision without a matching pending card for this Codex session. "
        "Follow AGENTS.md and run decision-file-guard.py create with the original question, options, "
        "recommendation and approval links. Cite the card path in the reply. "
        "If the reply needs no decision, say so."
    ),
}


def entries(transcript_path):
    with open(transcript_path, encoding="utf-8") as lines:
        for line in lines:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def text_of(entry):
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")


def turn(transcript_path):
    """The last reply's text and when the prompt it answers was sent (epoch seconds)."""
    reply, started = "", 0.0
    for entry in entries(transcript_path):
        kind = entry.get("type")
        if kind == "user" and not entry.get("isMeta") and text_of(entry).strip():
            reply = ""
            try:
                started = datetime.fromisoformat(entry["timestamp"].replace("Z", "+00:00")).timestamp()
            except (KeyError, ValueError):
                pass
        elif kind == "assistant" and text_of(entry).strip():
            reply = text_of(entry)
    return reply, started


def asking_language(reply, codex=False):
    """The language of the first phrase that really asks for a decision, or None."""
    said = QUOTED.sub(" ", reply)
    for lang, asks in ASKS.items():
        patterns = (asks, CODEX_ASKS[lang]) if codex else (asks,)
        for pattern in patterns:
            for match in pattern.finditer(said):
                if not NEGATED[lang].search(said[: match.start()]) and not PAST[lang].match(said[match.end() :]):
                    return lang
    return None


def git_root(cwd):
    found = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return found.stdout.strip() if found.returncode == 0 else ""


def pending_files(root, terminal):
    """mtimes of this terminal's pending decision files."""
    mtimes = []
    for path in Path(root, ".decisions").glob("*.md"):
        head = path.read_text(encoding="utf-8", errors="replace").split("\n---", 1)[0]
        meta = dict(re.findall(r"^(\w+):\s*(.*?)\s*$", head, re.M))
        if meta.get("requester", "").strip("\"'") != terminal:
            continue
        if meta.get("status", "pending").strip("\"'") == "pending":
            mtimes.append(path.stat().st_mtime)
    return mtimes


def block_reason(event, terminal):
    """Why this reply must not end the turn yet, or None to let it through."""
    if event.get("stop_hook_active") or not terminal:
        return None
    root = git_root(event.get("cwd") or os.getcwd())
    if not root:
        return None
    reply, started = turn(event["transcript_path"])
    reply = event.get("last_assistant_message") or reply
    lang = asking_language(reply)
    if not lang:
        return None
    mtimes = pending_files(root, terminal)
    if any(mtime >= started for mtime in mtimes):
        return None
    # Pointing the user at a decision that is already on the panel needs no new file.
    if mtimes and MENTIONS_FILE.search(reply):
        return None
    return REASONS[lang]


CODEX_CARD = re.compile(r"codex-[0-9a-f]{64}\.md")
EXPLAIN_OPTIONS = {"詳細解釋問題與選項", "Explain the question and options", "Detailed explanation of the question and options"}
WAKE_MESSAGE = "[herdr:decisions:inbox]"
WAKE_TIMEOUT = 5
WAKE_CONFIRM_TIMEOUT = 2
WAKE_BLOCK_REASONS = {"active": "busy", "notLoaded": "not_loaded"}
WAKE_FAILURE_REASONS = (*WAKE_BLOCK_REASONS.values(), "no_route")
STANDALONE_RUNTIME = Path("/tmp").resolve()
STANDALONE_PATH = "/inbox-wake"
WORK_INSTRUCTIONS = {
    "claimed": (
        "Check the operation's durable outcome. An absent result can mean work is still in flight. "
        "Resume only with evidence it is safe or with the operation's own idempotency key. "
        "If the outcome is unknown and safe replay is unavailable, report it and leave the card open."
    ),
    "blocked": "The final reply or its claim cannot be verified. Investigate before acting.",
    "archived": "This final decision is already archived. Do not start work.",
}


@contextmanager
def lock_folder(folder):
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def create_card(data, cwd, terminal, session):
    if not terminal or not session:
        raise ValueError("create requires HC_TERMINAL_ID and CODEX_THREAD_ID")
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    key, question, body = (data.get(field) for field in ("key", "question", "body"))
    if any(not isinstance(value, str) or not value.strip() for value in (key, question, body)):
        raise ValueError("key, question and body must be nonempty strings")
    if len(question.strip().splitlines()) != 1:
        raise ValueError("question must fit on one line")
    options = data.get("options", [])
    if not isinstance(options, list) or any(not isinstance(option, str) or not option.strip() for option in options):
        raise ValueError("options must be an array of nonempty strings")
    root = git_root(cwd)
    if not root:
        raise ValueError("create requires a git repository")
    digest = hashlib.sha256(json.dumps([session, key.strip()]).encode()).hexdigest()
    folder = Path(root, ".decisions")
    path = folder / f"codex-{digest}.md"
    archived = folder / "done" / path.name
    folder.mkdir(exist_ok=True)
    meta = {
        "title": question.strip(),
        "status": "pending",
        "requester": terminal,
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "options": options,
        "source": "codex",
        "session_id": session,
        "session_cwd": str(Path(cwd).resolve()),
    }
    header = "\n".join(f"{field}: {json.dumps(value, ensure_ascii=False)}" for field, value in meta.items())
    # Serialize creators so that a concurrent retry cannot recreate a card after it moves to done/.
    with lock_folder(folder):
        if path.exists():
            return path
        if archived.exists():
            return archived
        # The panel should only ever read a complete file at the published path.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder) as draft:
            draft.write(f"---\n{header}\n---\n{body}\n")
            draft.flush()
            os.link(draft.name, path)
        return path


def card_header(text):
    match = re.fullmatch(r"---\r?\n(.*?)\r?\n---(?:\r?\n(.*)|$)", text, re.S)
    if not match:
        raise ValueError("the file has no frontmatter")
    return match[1], match[2] or ""


def card_meta(header):
    def value(field, raw):
        return json.loads(raw) if raw.startswith('"') or field == "options" else raw.strip("'")

    return {
        field: value(field, raw.strip())
        for field, raw in re.findall(r"^(\w+):[ \t]*(.*)$", header, re.M)
    }


def update_card(path, header, body, updates, *, durable=False):
    # Callers hold the folder lock. Publish a complete card even if the panel loses the response.
    remaining = dict(updates)
    lines = []
    for line in header.splitlines():
        field = line.partition(":")[0]
        if field in updates:
            if field in remaining:
                lines.append(f"{field}: {json.dumps(remaining.pop(field), ensure_ascii=False)}")
        else:
            lines.append(line)
    lines.extend(f"{field}: {json.dumps(value, ensure_ascii=False)}" for field, value in remaining.items())
    write_atomic(path, "---\n" + "\n".join(lines) + "\n---\n" + body, durable=durable)


def write_atomic(path, text, *, durable):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as draft:
        temp = Path(draft.name)
        try:
            draft.write(text)
            if durable:
                draft.flush()
                os.fsync(draft.fileno())
            draft.close()
            temp.replace(path)
            if durable:
                sync_path(path.parent)
        finally:
            temp.unlink(missing_ok=True)


def sync_path(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def codex_card_path(cwd, path):
    root = git_root(cwd)
    card = Path(path).absolute()
    if not root or card.parent != Path(root, ".decisions") or not CODEX_CARD.fullmatch(card.name) or card.is_symlink():
        raise ValueError("expected a Codex card under this repository's .decisions folder")
    return card


def owns_card(meta, session):
    return bool(session) and meta.get("source") == "codex" and meta.get("session_id") == session


def daemon_socket():
    # The managed daemon publishes this rendezvous path for local app-server clients.
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    alias = home / "app-server-control" / "app-server-control.sock"
    endpoint = alias.resolve(strict=True)
    uid = os.getuid()
    socket_info = endpoint.lstat()
    for directory, mask in ((alias.parent, 0o022), (endpoint.parent, 0o077)):
        info = directory.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & mask:
            raise PermissionError("the Codex control socket directory is not owned and protected")
    if (alias.lstat().st_uid != uid or not stat.S_ISSOCK(socket_info.st_mode)
            or socket_info.st_uid != uid or socket_info.st_mode & 0o077):
        raise PermissionError("the Codex control socket is not private to this user")
    return endpoint


@contextmanager
def connect_app_server(endpoint, route="/"):
    from websockets.exceptions import WebSocketException
    from websockets.sync.client import unix_connect

    try:
        with unix_connect(path=str(endpoint), uri="ws://localhost" + route,
                          open_timeout=2, close_timeout=0.5) as conn:
            yield conn
    except WebSocketException as error:
        raise OSError("Codex app-server WebSocket failed") from error


def connect_daemon():
    return connect_app_server(daemon_socket())


def standalone_endpoints(session, project):
    for binding in STANDALONE_RUNTIME.glob("herdr-codex-*/wake-owner.json"):
        try:
            directory, registration = binding.parent.lstat(), binding.lstat()
            if (not stat.S_ISDIR(directory.st_mode) or not stat.S_ISREG(registration.st_mode)
                    or directory.st_uid != os.getuid() or directory.st_mode & 0o077
                    or registration.st_uid != os.getuid()):
                continue
            owner = json.loads(binding.read_text(encoding="utf-8"))
            if owner != {"session_id": session, "project": str(project)}:
                continue
            endpoint = binding.parent / "codex.sock"
            info = endpoint.lstat()
            if stat.S_ISSOCK(info.st_mode) and info.st_uid == os.getuid():
                yield endpoint
        except (OSError, ValueError):
            continue


def process_stamp(pid):
    stamp = subprocess.run(["ps", "-p", str(pid), "-o", "lstart="], capture_output=True,
                           text=True, env={**os.environ, "LC_ALL": "C"}, timeout=2)
    if stamp.returncode == 0 and stamp.stdout.strip():
        started = time.mktime(time.strptime(stamp.stdout.strip(), "%a %b %d %H:%M:%S %Y"))
        return f"{pid}@{int(started)}"
    return None


def terminal_route(term, session, endpoints):
    fg = term.get("foreground") or {}
    argv, pid = fg.get("argv") or [], fg.get("pid")
    if term.get("state") != "live" or not argv or not isinstance(pid, int):
        return None
    executable = Path(argv[0]).name
    launcher = any(Path(arg).name == "codex-structured.py" for arg in argv[1:4]) and "launch" in argv[2:5]
    if launcher and endpoints:
        files = subprocess.run(["lsof", "-a", "-p", str(pid), "-U", "-Fn"],
                               capture_output=True, text=True, timeout=3)
        if files.returncode == 0 and any(f"n{p}" in files.stdout.splitlines() for p in endpoints):
            return "verified"
    if executable != "codex":
        return None
    args = argv[1:]
    if "--remote" in args:
        index = args.index("--remote") + 1
        if index < len(args) and args[index].startswith("unix:///") and Path(args[index][7:]).resolve() in endpoints:
            return "verified"
        return None
    stamp = process_stamp(pid)
    if not stamp:
        return None
    labels = term.get("labels") or {}
    if labels.get("resume.agent") == stamp:
        if (labels.get("resume.harness") == "codex" and labels.get("resume.session") == session
                and not labels.get("resume.ended", "").startswith(f"{session}:{pid}:")):
            return "verified"
        return None
    if args[:1] == ["--no-daemon"]:
        args = args[1:]
    # A TUI can switch threads without changing argv. Offer its launch terminal separately.
    return stamp if args == ["resume", session] else None


def query_herdr(*args):
    binary = Path.home() / ".local/bin/hc"
    result = subprocess.run([str(binary) if binary.is_file() else "hc", *args], capture_output=True,
                            text=True, timeout=4)
    if result.returncode:
        for output in (result.stdout, result.stderr):
            try:
                if args[0] == "get" and json.loads(output)["error"]["kind"] == "not_found":
                    return {}
            except (ValueError, KeyError, TypeError):
                continue
        raise OSError("Herdr terminal lookup failed")
    return json.loads(result.stdout)


def locate_session(cwd, session):
    if str(UUID(session)) != session:
        raise ValueError("Expected a full Codex session ID")
    project = git_root(cwd)
    if not project:
        return None
    def lookup(address):
        term = query_herdr("get", address)
        if term.get("address") == address:
            endpoints = set(standalone_endpoints(session, Path(project)))
            return terminal_route(term, session, endpoints)
        return None
    matches = []
    for row in query_herdr("ls", "--json")["terminals"]:
        address = row["address"]
        if row.get("state") == "live" and re.fullmatch(r"t[0-9a-z]+", address):
            if route := lookup(address):
                matches.append((address, route))
    verified = [match for match in matches if match[1] == "verified"]
    candidates = verified or matches
    if len(candidates) == 1:
        address, route = candidates[0]
        if lookup(address) == route:
            return {"terminal": address, "binding": route}
    return None


def app_server_request(conn, method, params, deadline):
    conn.send(json.dumps({"id": method, "method": method, "params": params}))
    while (remaining := deadline - time.monotonic()) > 0:
        response = json.loads(conn.recv(timeout=remaining))
        if response.get("id") == method and "method" not in response:
            return response
    raise TimeoutError("no matching Codex response")


def wake_codex(card, session, session_cwd, wake_id, still_current):
    """Queue once on the exact loaded thread. Only its hook can confirm the reply."""
    delivery = "failed"
    try:
        if str(UUID(session)) != session:
            return delivery
        project = card.parent.parent
        if card.parent.is_symlink():
            return delivery
        cwd = Path(session_cwd) if session_cwd else None
        if cwd is not None and (not cwd.is_absolute() or git_root(cwd) != str(project)):
            return delivery
        endpoints = list(standalone_endpoints(session, project))
        if len(endpoints) > 1:
            return delivery
        deadline = time.monotonic() + WAKE_TIMEOUT
        if endpoints:
            connection = connect_app_server(endpoints[0], STANDALONE_PATH)
        else:
            try:
                connection = connect_daemon()
            except FileNotFoundError:
                return "no_route"
        with connection as conn:
            if not endpoints:
                initialize = app_server_request(conn, "initialize", {
                    "clientInfo": {"name": "herdr_decisions", "version": "1"},
                    "capabilities": {"experimentalApi": True},
                }, deadline)
                if not isinstance(initialize.get("result"), dict) or "error" in initialize:
                    return delivery
                conn.send(json.dumps({"method": "initialized", "params": {}}))
            response = app_server_request(conn, "thread/read", {"threadId": session, "includeTurns": False}, deadline)
            if "error" in response:
                return delivery
            thread = response["result"]["thread"]
            if thread.get("id") != session:
                return delivery
            environments = thread.get("environments")
            reported_cwd = Path(thread["cwd"])
            if environments is not None:
                if not environments or environments[0].get("environmentId") != "local":
                    return delivery
                reported_cwd = Path(environments[0]["cwd"])
            if (not reported_cwd.is_absolute() or git_root(reported_cwd) != str(project)
                    or (cwd is not None and reported_cwd.resolve() != cwd)
                    or time.monotonic() >= deadline):
                return delivery
            thread_state = thread["status"]["type"]
            if thread_state != "idle":
                return WAKE_BLOCK_REASONS.get(thread_state, delivery)
            if not still_current():
                return delivery
            # Queueing avoids steering a turn if another client starts one after the idle check.
            delivery = "unknown"
            response = app_server_request(conn, "thread/queue/add", {
                "threadId": session,
                "clientUserMessageId": wake_id,
                "input": [{"type": "text", "text": WAKE_MESSAGE, "text_elements": []}],
            }, deadline)
            if "error" in response and "result" not in response:
                if response["error"]["code"] in {-32601, -32602}:
                    delivery = "failed"
            elif "error" not in response:
                queued = response["result"]["queuedSubmission"]
                if queued.get("clientUserMessageId") == wake_id and isinstance(queued.get("id"), str) and queued["id"]:
                    delivery = "accepted"
    except (ImportError, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        pass  # Transport or decode failure after the send may already have delivered it.
    return delivery


def wake_receipt(card, wake_id, suffix):
    return card.with_name(f".{card.stem}.wake-{wake_id}.{suffix}")


def load_receipt(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def wake_status(card, session, wake_id):
    if not wake_id:
        return "unknown"
    try:
        if str(UUID(wake_id)) == wake_id:
            if load_receipt(wake_receipt(card, wake_id, "seen")) == {"session_id": session, "wake_id": wake_id}:
                return "confirmed"
            if load_receipt(wake_receipt(card, wake_id, "failed")) == wake_id:
                return "failed"
    except (ValueError, AttributeError):
        pass
    if load_receipt(card.with_name("." + card.stem + ".wake")) == {"id": wake_id, "status": "failed"}:
        return "failed"
    return "unknown"


def saved_reply(card, meta):
    if meta.get("status") == "decided" and meta.get("decision"):
        return {"path": str(card), "kind": "decision", "decision": meta["decision"], "note": meta.get("note", "")}
    request = meta.get("details_request")
    if meta.get("status") == "pending" and request and request != meta.get("details_ack"):
        return {"path": str(card), "kind": "details", "request": request, "note": meta.get("details_note", "")}
    return None


def final_work_key(card, session, reply):
    value = [str(card), session, reply["decision"], reply["note"]]
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def work_claim_file(card):
    return card.with_name(f".{card.stem}.work-claim")


def work_status(card, key):
    claim = work_claim_file(card)
    try:
        if not stat.S_ISREG(claim.lstat().st_mode):
            return "blocked"
        saved_key = claim.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return "unclaimed"
    except (OSError, ValueError):
        return "blocked"
    return "claimed" if saved_key == key else "blocked"


def work_result(key, status):
    result = {"key": key, "status": status}
    if status in WORK_INSTRUCTIONS:
        result["instruction"] = WORK_INSTRUCTIONS[status]
    return result


def ambiguous_archive(archived):
    done = archived.parent
    return done.is_symlink() or (done.exists() and not done.is_dir()) or archived.is_symlink()


def active_work_status(card, key):
    archived = card.parent / "done" / card.name
    if card.parent.is_symlink() or ambiguous_archive(archived) or archived.exists():
        return "blocked"
    return work_status(card, key)


def decision_work(cwd, path, session, key, *, complete=False):
    if not session:
        raise ValueError("decision work requires CODEX_THREAD_ID")
    location = Path(path).absolute()
    if location.parent.name == "done":
        location = location.parent.parent / location.name
    card = codex_card_path(cwd, location)
    folder = card.parent
    if folder.is_symlink():
        raise ValueError("expected a local .decisions folder")
    archived = folder / "done" / card.name
    with lock_folder(folder):
        if ambiguous_archive(archived) or (card.exists() and archived.exists()):
            raise ValueError("the decision archive is ambiguous")
        current = archived if archived.exists() else card
        header, _ = card_header(current.read_text(encoding="utf-8"))
        meta = card_meta(header)
        if not owns_card(meta, session):
            raise ValueError("the decision card belongs to a different Codex session")
        reply = saved_reply(card, meta)
        if not reply or reply["kind"] != "decision" or final_work_key(card, session, reply) != key:
            raise ValueError("the final decision does not match the work key")
        status = work_status(card, key)
        if current == archived:
            if status == "blocked":
                raise ValueError("the archived decision does not match its work claim")
        elif complete:
            if status != "claimed":
                raise ValueError("completion requires a matching final decision claim")
            archived.parent.mkdir(exist_ok=True)
            card.rename(archived)
            current = archived
        elif status == "unclaimed":
            sync_path(card)
            write_atomic(work_claim_file(card), key + "\n", durable=True)
            status = "start"
        if current == archived:
            if complete:
                sync_path(archived.parent)
                sync_path(folder)
            status = "archived"
        return {"path": str(current), **work_result(key, status)}


def retry_file(card):
    return card.with_name(f".{card.stem}.wake-retry")


def reply_binding(meta, reply):
    value = [meta["session_id"], meta.get("wake_id", ""), {k: v for k, v in reply.items() if k != "path"}]
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def reply_wake(card, meta, reply):
    base_id = meta.get("wake_id", "")
    path = retry_file(card)
    try:
        retry = json.loads(path.read_text(encoding="utf-8"))
        attempt = retry["wake_id"]
        if str(UUID(attempt)) != attempt or not re.fullmatch(r"[0-9a-f]{64}", retry["binding"]):
            return base_id, "unknown"
        if retry["binding"] == reply_binding(meta, reply):
            return attempt, wake_status(card, meta["session_id"], attempt)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return base_id, "unknown"
    if base_id:
        return base_id, wake_status(card, meta["session_id"], base_id)
    if "wake_id" not in meta and not any(p.name.startswith(f".{card.stem}.wake") for p in card.parent.iterdir()):
        return "", "saved"
    return "", "unknown"


def wake_result(card, kind, wake_id, wake):
    state = {"kind": kind, "wake": wake}
    if wake == "failed":
        for reason in WAKE_FAILURE_REASONS:
            if load_receipt(wake_receipt(card, wake_id, reason)) == wake_id:
                state["reason"] = reason
                break
    return state


def reply_state(card, meta, reply):
    wake_id, wake = reply_wake(card, meta, reply)
    state = {**wake_result(card, reply["kind"], wake_id, wake), "details_request": reply.get("request", ""),
             "session_id": meta["session_id"], "wake_id": wake_id}
    if reply["kind"] == "decision":
        state["work"] = active_work_status(card, final_work_key(card, meta["session_id"], reply))
    return state


def record_result(kind, card, meta):
    reply = saved_reply(card, meta)
    wake_id, wake = reply_wake(card, meta, reply) if reply and reply["kind"] == kind else ("", "unknown")
    return wake_result(card, kind, wake_id, wake)


def reserve_retry(card, meta, reply, wake_id):
    write_atomic(retry_file(card), json.dumps({"binding": reply_binding(meta, reply), "wake_id": wake_id}), durable=True)


def deliver_wake(card, session, session_cwd, wake_id, reply, *, previous_busy=None):
    reserved = previous_busy is None

    def still_current():
        nonlocal reserved
        with lock_folder(card.parent):
            try:
                header, _ = card_header(card.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return False
            meta = card_meta(header)
            if not owns_card(meta, session) or saved_reply(card, meta) != reply:
                return False
            if reply["kind"] == "decision" and active_work_status(card, final_work_key(card, session, reply)) != "unclaimed":
                return False
            current = reply_wake(card, meta, reply)
            if previous_busy is None:
                return current == (wake_id, "unknown")
            if current != (previous_busy, "failed") or (card.parent / "done" / card.name).exists():
                return False
            # Keep the busy attempt eligible until the same verified connection is ready to send.
            reserve_retry(card, meta, reply, wake_id)
            reserved = True
            return True

    status = wake_codex(card, session, session_cwd, wake_id, still_current)
    if not reserved:
        return wake_result(card, reply["kind"], previous_busy, wake_status(card, session, previous_busy))
    if status == "failed" or status in WAKE_FAILURE_REASONS:
        try:
            if status != "failed":
                write_atomic(wake_receipt(card, wake_id, status), json.dumps(wake_id), durable=True)
            write_atomic(wake_receipt(card, wake_id, "failed"), json.dumps(wake_id), durable=True)
        except OSError:
            pass
    deadline = time.monotonic() + WAKE_CONFIRM_TIMEOUT
    while True:
        wake = wake_status(card, session, wake_id)
        remaining = deadline - time.monotonic()
        if previous_busy is not None or status != "accepted" or wake != "unknown" or remaining <= 0:
            result = wake_result(card, reply["kind"], wake_id, wake)
            if previous_busy is not None:
                result["wake_id"] = wake_id
            return result
        time.sleep(min(0.05, remaining))


def retry_codex(cwd, path, session, kind, request, observed_wake, *, auto=False):
    if not all(isinstance(value, str) for value in (path, session, kind, request, observed_wake)):
        raise ValueError("expected string fields for the Codex retry")
    card = codex_card_path(cwd, path)
    with lock_folder(card.parent):
        if card.parent.is_symlink() or (card.parent / "done" / card.name).exists():
            raise ValueError("the decision card is no longer active")
        header, _ = card_header(card.read_text(encoding="utf-8"))
        meta = card_meta(header)
        if not owns_card(meta, session):
            raise ValueError("the decision card belongs to a different Codex session")
        reply = saved_reply(card, meta)
        if not reply or (reply["kind"], reply.get("request", "")) != (kind, request):
            raise ValueError("the saved reply is no longer active")
        current, wake = reply_wake(card, meta, reply)
        result = wake_result(card, kind, current, wake)
        if current != observed_wake or wake not in {"saved", "failed"}:
            return result
        if kind == "decision" and active_work_status(card, final_work_key(card, session, reply)) != "unclaimed":
            return result
        if auto and result.get("reason") != "busy":
            return result
        wake_id = str(uuid4())
        if not auto:
            reserve_retry(card, meta, reply, wake_id)
    return deliver_wake(card, session, meta.get("session_cwd", ""), wake_id, reply,
                        previous_busy=observed_wake if auto else None)


def wake_states(root):
    folder = Path(root, ".decisions")
    states = {}
    if folder.is_symlink() or not folder.is_dir():
        return states
    with lock_folder(folder):
        for card in folder.glob("codex-*.md"):
            if not CODEX_CARD.fullmatch(card.name) or card.is_symlink():
                continue
            try:
                header, _ = card_header(card.read_text(encoding="utf-8"))
                meta = card_meta(header)
                if not owns_card(meta, meta.get("session_id")):
                    continue
                if reply := saved_reply(card, meta):
                    states[str(card)] = reply_state(card, meta, reply)
            except (OSError, ValueError):
                continue
    return states


def record_codex(cwd, path, session, decision, note, observed_request, *, wake=False, expected_digest=None):
    if not all(isinstance(value, str) for value in (path, session, decision, note, observed_request)) or not decision:
        raise ValueError("expected string fields for the Codex reply")
    card = codex_card_path(cwd, path)
    kind = "details" if decision in EXPLAIN_OPTIONS else "decision"
    with lock_folder(card.parent):
        # The owner can archive a result while an earlier write is being retried.
        archived = card.parent / "done" / card.name
        try:
            if expected_digest is None:
                content = card.read_text(encoding="utf-8")
            else:
                with os.fdopen(os.open(card, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
                    raw = file.read()
                if hashlib.sha256(raw).hexdigest() != expected_digest:
                    raise ValueError("The decision changed. Refresh and review it again.")
                content = raw.decode("utf-8")
            header, body = card_header(content)
        except FileNotFoundError:
            if expected_digest is not None:
                raise ValueError("The decision changed. Refresh and review it again.") from None
            header, body = card_header(archived.read_text(encoding="utf-8"))
            if card_meta(header).get("status") != "decided":
                raise ValueError("the decision card has already been archived")
        meta = card_meta(header)
        if not owns_card(meta, session):
            raise ValueError("the decision card belongs to a different Codex session")
        if meta.get("status") == "decided" and (meta.get("decision"), meta.get("note", "")) == (decision, note):
            return record_result("decision", card, meta) if wake else "decision"
        if meta.get("status") != "pending":
            raise ValueError("the decision card has already been answered")
        options = meta.get("options") or ["approved"]
        if decision != "rejected" and (not isinstance(options, list) or decision not in options):
            raise ValueError("the selected option is no longer on this card")
        if kind == "details":
            request = meta.get("details_request", "")
            if request != observed_request or request != meta.get("details_ack", ""):
                return record_result(kind, card, meta) if wake else kind
            updates = {"details_request": uuid4().hex, "details_note": note}
        else:
            updates = {"status": "decided", "decision": decision, "note": note,
                       "decided_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
        if wake:
            updates["wake_id"] = str(uuid4())
        elif meta.get("wake_id"):
            updates["wake_id"] = ""
        update_card(card, header, body, updates, durable=wake or kind == "decision")
        if not wake:
            return kind
        reply = saved_reply(card, {**meta, **updates})
    return deliver_wake(card, session, meta.get("session_cwd", ""), updates["wake_id"], reply)


def ack_details(cwd, path, session, request):
    card = codex_card_path(cwd, path)
    with lock_folder(card.parent):
        header, body = card_header(card.read_text(encoding="utf-8"))
        meta = card_meta(header)
        if not owns_card(meta, session) or meta.get("details_request") != request or not request:
            raise ValueError("the details request does not belong to this Codex session and card")
        if meta.get("status") == "pending" and meta.get("details_ack") != request:
            update_card(card, header, body, {"details_ack": request})


def codex_inbox(root, session, *, wake_cwd=None, work=False):
    """Read durable replies for one session. A read never acknowledges work."""
    replies = []
    if not root or not session:
        return replies
    folder = Path(root, ".decisions")
    symlink = folder.is_symlink()
    if symlink:
        wake_cwd = None
    if not folder.is_dir():
        return replies
    with lock_folder(folder) if (wake_cwd is not None or work) and not symlink else nullcontext():
        for card in sorted(folder.glob("codex-*.md")):
            if not CODEX_CARD.fullmatch(card.name) or card.is_symlink():
                continue
            try:
                header, _ = card_header(card.read_text(encoding="utf-8"))
                meta = card_meta(header)
            except (OSError, ValueError):
                continue
            if not owns_card(meta, session) or not (reply := saved_reply(card, meta)):
                continue
            if work and reply["kind"] == "decision":
                key = final_work_key(card, session, reply)
                replies.append({**reply, "work": work_result(key, active_work_status(card, key))})
            else:
                replies.append(reply)
            if wake_cwd is not None and meta.get("session_cwd") in {None, "", str(wake_cwd)}:
                wake_id, wake = reply_wake(card, meta, reply)
                try:
                    if wake != "confirmed" and str(UUID(wake_id)) == wake_id:
                        seen = {"session_id": session, "wake_id": wake_id}
                        write_atomic(wake_receipt(card, wake_id, "seen"), json.dumps(seen), durable=True)
                except (OSError, ValueError, AttributeError):
                    pass
    return replies


def codex_prompt_output(event, shell_session):
    session = event.get("session_id")
    if (event.get("hook_event_name") != "UserPromptSubmit" or not isinstance(session, str)
            or not session.strip() or (shell_session and shell_session != session)):
        return None
    cwd = event.get("cwd") or os.getcwd()
    wake_cwd = None
    turn = event.get("turn_id")
    if (event.get("prompt") == WAKE_MESSAGE and isinstance(turn, str) and turn
            and event.get("cwd") and Path(cwd).is_absolute() and not event.get("agent_id")):
        wake_cwd = Path(cwd).resolve()
    replies = codex_inbox(git_root(cwd), session, wake_cwd=wake_cwd, work=True)
    if not replies:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": (
            "Replies from the Decisions panel for this Codex session. Re-read each card before acting. "
            "A details request keeps the approval pending. After handling it, acknowledge its request ID "
            "with decision-file-guard.py ack-details. For a final decision, run "
            "decision-file-guard.py claim-work <path> <work.key> in this session. Only status start grants "
            "permission to begin. For status claimed, follow the reconciliation instruction in work. "
            "Rejection does not authorize the proposed action. "
            "After verifying the work is settled, run decision-file-guard.py complete-work <path> <work.key>.\n"
            + json.dumps(replies, ensure_ascii=False)
        ),
    }}


def codex_card_metadata(path, session):
    try:
        head = re.match(r"^---\n(.*?)\n---(?:\n|$)", path.read_text(encoding="utf-8"), re.S)
        if not head:
            return None
        meta = {
            field: json.loads(value) if value.startswith('"') else value.strip("'")
            for field, value in re.findall(r"^(\w+):[ \t]*(.+)$", head[1], re.M)
            if field in {"status", "requester", "source", "session_id", "title"}
        }
    except (OSError, ValueError):
        return None
    if meta.get("status") == "pending" and owns_card(meta, session):
        return meta
    return None


def codex_asks(reply):
    # Preserve offsets so we can still read a path inside inline code in the same sentence.
    said = QUOTED.sub(lambda quote: " " * len(quote[0]), reply)
    for sentence in CODEX_SENTENCE.finditer(said):
        if lang := asking_language(" ".join(sentence[0].split()), codex=True):
            yield lang, sentence[0], reply[sentence.start():sentence.end()]


def codex_card_covers(meta, reference, terminal, sentence, raw, reply):
    title = r"\s+".join(re.escape(word) for word in meta.get("title", "").split())
    if title:
        # Match the original wording, including any quoted subject within a real question.
        for match in re.finditer(title, raw):
            prefix = raw[:match.start()].strip(" *#-~")
            previous_reference = re.fullmatch(r"(?:前一題|上一題)(?:在|是).+?[,，]\s*", prefix)
            suffix = raw[match.end():].strip(" \t\n*_~。！？.!?")
            if not suffix and (not prefix or previous_reference) and sentence[match.start():match.end()].strip():
                return meta.get("requester") == terminal or reference.search(reply) is not None
    if CODEX_WAIT_SUMMARY.fullmatch(sentence.strip()):
        return reference.search(reply) is not None
    # An imperative approving a new action can contain an unrelated old link.
    # Only a pointer to the card itself may stand in for its title.
    link = reference.search(raw)
    if not link:
        return False
    after = raw[link.end():].strip(" \t\n`」)*_~。！？.!?")
    if after not in {"", "決定", "作答", "選擇"}:
        return False
    before = raw[:link.start()]
    return re.fullmatch(
        r"\s*(?:(?:目前|仍)?等你(?:整批)?(?:批准|核准|放行|確認)[，,。 ]*)?"
        r"(?:請看|請見|請到|請回到|請在|(?:please |can you )?(?:see|review|approve) (?:the )?(?:card (?:at )?)?)"
        r"\s*(?:[「`(]?(?:/[^\s`「」()]*)?)?", before, re.I,
    ) is not None


def codex_block_reason(event, terminal, shell_session):
    if event.get("hook_event_name") != "Stop" or event.get("stop_hook_active") or not terminal:
        return None
    session = event.get("session_id")
    if not isinstance(session, str) or not session.strip() or (shell_session and shell_session != session):
        return None
    reply = event.get("last_assistant_message")
    if not isinstance(reply, str):
        return None
    asks = list(codex_asks(reply))
    if not asks:
        return None
    # A bare waiting line can introduce a specific question or refer to an existing card.
    specific = [ask for ask in asks if not CODEX_WAIT_SUMMARY.fullmatch(ask[1].strip())]
    root = git_root(event.get("cwd") or os.getcwd())
    if not root:
        return None
    cards = [
        (meta, re.compile(rf"\.decisions/{re.escape(path.name)}(?![\w./-])"))
        for path in Path(root, ".decisions").glob("codex-*.md")
        if (meta := codex_card_metadata(path, session)) is not None
    ]
    for lang, sentence, raw in specific or asks:
        if not any(codex_card_covers(meta, reference, terminal, sentence, raw, reply) for meta, reference in cards):
            return CODEX_REASONS[lang]
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--codex", action="store_true", help="read a Codex Stop event")
    mode.add_argument("--codex-inbox", action="store_true", help="read a Codex UserPromptSubmit event")
    actions = {"create": 0, "record": 1, "record-checked": 1, "retry-wake": 1, "wake-states": 0, "retry-busy": 1, "locate-session": 1, "receive": 0,
               "ack-details": 2, "claim-work": 2, "complete-work": 2}
    mode.add_argument("action", nargs="?", choices=actions)
    parser.add_argument("arguments", nargs="*", metavar="ARG")
    parser.add_argument("--wait", type=float, default=0, help="seconds to wait for replies with receive")
    parser.add_argument("--work", action="store_true", help="include decision work status with receive")
    args = parser.parse_args()
    terminal = os.environ.get("HC_TERMINAL_ID", "")
    session = os.environ.get("CODEX_THREAD_ID", "")
    if args.action:
        expected = actions[args.action]
        if len(args.arguments) != expected or not 0 <= args.wait < float("inf"):
            parser.error(f"{args.action} expects {expected} positional argument(s) and a finite, nonnegative --wait")
        if (args.wait or args.work) and args.action != "receive":
            parser.error("--wait and --work are for receive")
        cwd = os.getcwd()
        try:
            if args.action == "create":
                print(create_card(json.load(sys.stdin), cwd, terminal, session))
            elif args.action in {"record", "record-checked"}:
                data = json.loads(args.arguments[0])
                digest = None
                if args.action == "record-checked":
                    digest = data.get("expected_digest")
                    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
                        raise ValueError("The displayed decision snapshot is required.")
                result = record_codex(cwd, data["path"], data["session_id"], data["decision"], data["note"],
                                      data.get("details_request", ""), wake=data.get("wake") is True, expected_digest=digest)
                print(json.dumps(result) if isinstance(result, dict) else result)
            elif args.action in {"retry-wake", "retry-busy"}:
                data = json.loads(args.arguments[0])
                print(json.dumps(retry_codex(cwd, data["path"], data["session_id"], data["kind"],
                                             data["details_request"], data["wake_id"], auto=args.action == "retry-busy")))
            elif args.action == "locate-session":
                print(json.dumps(locate_session(cwd, json.loads(args.arguments[0])["session_id"])))
            elif args.action == "wake-states":
                root = git_root(cwd)
                print(json.dumps(wake_states(root) if root else {}))
            elif args.action == "ack-details":
                ack_details(cwd, args.arguments[0], session, args.arguments[1])
            elif args.action in {"claim-work", "complete-work"}:
                result = decision_work(cwd, args.arguments[0], session, args.arguments[1],
                                       complete=args.action == "complete-work")
                print(json.dumps(result, ensure_ascii=False))
            else:
                root = git_root(cwd)
                if not root or not session:
                    raise ValueError("receive requires a git repository and CODEX_THREAD_ID")
                deadline = time.monotonic() + args.wait
                while True:
                    replies = codex_inbox(root, session, work=args.work)
                    remaining = deadline - time.monotonic()
                    if replies or remaining <= 0:
                        print(json.dumps(replies, ensure_ascii=False))
                        break
                    time.sleep(min(0.25, remaining))
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.exit(1, f"decision-file-guard: {error}\n")
        return
    if args.arguments or args.wait or args.work:
        parser.error("unexpected arguments to hook mode")
    try:
        event = json.load(sys.stdin)
        if args.codex_inbox:
            output = codex_prompt_output(event, session)
        else:
            reason = codex_block_reason(event, terminal, session) if args.codex else block_reason(event, terminal)
            output = {"decision": "block", "reason": reason} if reason else None
    except Exception as error:  # never trap a session on a guard failure
        print(f"decision-file-guard: {error}", file=sys.stderr)
        return
    if output:
        print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
