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
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import uuid4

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


def update_card(path, header, body, updates):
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
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as draft:
        temp = Path(draft.name)
        try:
            draft.write("---\n" + "\n".join(lines) + "\n---\n" + body)
            draft.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def codex_card_path(cwd, path):
    root = git_root(cwd)
    card = Path(path).absolute()
    if not root or card.parent != Path(root, ".decisions") or not CODEX_CARD.fullmatch(card.name) or card.is_symlink():
        raise ValueError("expected a Codex card under this repository's .decisions folder")
    return card


def owns_card(meta, session):
    return bool(session) and meta.get("source") == "codex" and meta.get("session_id") == session


def record_codex(cwd, path, session, decision, note, observed_request):
    if not all(isinstance(value, str) for value in (path, session, decision, note, observed_request)) or not decision:
        raise ValueError("expected string fields for the Codex reply")
    card = codex_card_path(cwd, path)
    with lock_folder(card.parent):
        # The owner can archive a result while an earlier write is being retried.
        archived = card.parent / "done" / card.name
        try:
            header, body = card_header(card.read_text(encoding="utf-8"))
        except FileNotFoundError:
            header, body = card_header(archived.read_text(encoding="utf-8"))
            if card_meta(header).get("status") != "decided":
                raise ValueError("the decision card has already been archived")
        meta = card_meta(header)
        if not owns_card(meta, session):
            raise ValueError("the decision card belongs to a different Codex session")
        if meta.get("status") == "decided" and (meta.get("decision"), meta.get("note", "")) == (decision, note):
            return "decision"
        if meta.get("status") != "pending":
            raise ValueError("the decision card has already been answered")
        options = meta.get("options") or ["approved"]
        if decision != "rejected" and (not isinstance(options, list) or decision not in options):
            raise ValueError("the selected option is no longer on this card")
        if decision in EXPLAIN_OPTIONS:
            request = meta.get("details_request", "")
            if request == observed_request and request == meta.get("details_ack", ""):
                update_card(card, header, body, {"details_request": uuid4().hex, "details_note": note})
            return "details"
        update_card(card, header, body, {
            "status": "decided", "decision": decision, "note": note,
            "decided_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        })
        return "decision"


def ack_details(cwd, path, session, request):
    card = codex_card_path(cwd, path)
    with lock_folder(card.parent):
        header, body = card_header(card.read_text(encoding="utf-8"))
        meta = card_meta(header)
        if not owns_card(meta, session) or meta.get("details_request") != request or not request:
            raise ValueError("the details request does not belong to this Codex session and card")
        if meta.get("status") == "pending" and meta.get("details_ack") != request:
            update_card(card, header, body, {"details_ack": request})


def codex_inbox(root, session):
    """Read durable replies for one session. A read never acknowledges work."""
    replies = []
    if not root or not session:
        return replies
    for card in sorted(Path(root, ".decisions").glob("codex-*.md")):
        if not CODEX_CARD.fullmatch(card.name) or card.is_symlink():
            continue
        try:
            header, _ = card_header(card.read_text(encoding="utf-8"))
            meta = card_meta(header)
        except (OSError, ValueError):
            continue
        if not owns_card(meta, session):
            continue
        if meta.get("status") == "decided" and meta.get("decision"):
            replies.append({"path": str(card), "kind": "decision", "decision": meta["decision"], "note": meta.get("note", "")})
        elif meta.get("status") == "pending" and meta.get("details_request") and meta["details_request"] != meta.get("details_ack"):
            replies.append({"path": str(card), "kind": "details", "request": meta["details_request"], "note": meta.get("details_note", "")})
    return replies


def codex_prompt_output(event, shell_session):
    session = event.get("session_id")
    if (event.get("hook_event_name") != "UserPromptSubmit" or not isinstance(session, str)
            or not session.strip() or (shell_session and shell_session != session)):
        return None
    replies = codex_inbox(git_root(event.get("cwd") or os.getcwd()), session)
    if not replies:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": (
            "Replies from the Decisions panel for this Codex session. Re-read each card before acting. "
            "A details request keeps the approval pending. After handling it, acknowledge its request ID "
            "with decision-file-guard.py ack-details. After handling a final decision once, archive the card "
            "in .decisions/done/. A repeated delivery for the same card or request is the same reply.\n"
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
    mode.add_argument("action", nargs="?", choices=["create", "record", "receive", "ack-details"])
    parser.add_argument("arguments", nargs="*", metavar="ARG")
    parser.add_argument("--wait", type=float, default=0, help="seconds to wait for replies with receive")
    args = parser.parse_args()
    terminal = os.environ.get("HC_TERMINAL_ID", "")
    session = os.environ.get("CODEX_THREAD_ID", "")
    if args.action:
        expected = {"create": 0, "record": 1, "receive": 0, "ack-details": 2}[args.action]
        if len(args.arguments) != expected or not 0 <= args.wait < float("inf") or (args.wait and args.action != "receive"):
            parser.error(f"{args.action} expects {expected} positional argument(s); --wait is for receive")
        cwd = os.getcwd()
        try:
            if args.action == "create":
                print(create_card(json.load(sys.stdin), cwd, terminal, session))
            elif args.action == "record":
                data = json.loads(args.arguments[0])
                print(record_codex(cwd, data["path"], data["session_id"], data["decision"], data["note"],
                                   data.get("details_request", "")))
            elif args.action == "ack-details":
                ack_details(cwd, args.arguments[0], session, args.arguments[1])
            else:
                root = git_root(cwd)
                if not root or not session:
                    raise ValueError("receive requires a git repository and CODEX_THREAD_ID")
                deadline = time.monotonic() + args.wait
                while True:
                    replies = codex_inbox(root, session)
                    remaining = deadline - time.monotonic()
                    if replies or remaining <= 0:
                        print(json.dumps(replies, ensure_ascii=False))
                        break
                    time.sleep(min(0.25, remaining))
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.exit(1, f"decision-file-guard: {error}\n")
        return
    if args.arguments or args.wait:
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
