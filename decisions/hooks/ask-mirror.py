#!/usr/bin/env python3
"""Claude Code hook: mirrors each AskUserQuestion onto the decisions panel.

The dialog still shows in the terminal (and in the phone app), and the same questions are written to
<git root>/.decisions/ so the panel can answer them too: it presses the option keys in the dialog.
Register it for three events:

  PreToolUse  (matcher AskUserQuestion)  write one pending file per question
  PostToolUse (matcher AskUserQuestion)  record the answers given anywhere, move the files to done/
  Stop                                   move files of dialogs that closed without an answer to done/

It stays out of the way outside Herdr (no $HC_TERMINAL_ID) and outside a git repository. Any failure
lets the session go on: a hook must not trap it.
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

SOURCE = "askuserquestion"
TITLE_MAX = 90
FRONTMATTER = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", re.S)


def git_root(cwd):
    found = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return found.stdout.strip() if found.returncode == 0 else ""


def one_line(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def unquote(value):
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        try:
            return str(json.loads(value))
        except ValueError:
            return value[1:-1]
    return value


def meta_of(text):
    match = FRONTMATTER.match(text)
    if not match:
        return None
    return {k.strip(): unquote(v) for k, v in re.findall(r"^([\w-]+):(.*)$", match.group(1), re.M)}


def with_meta(text, updates):
    match = FRONTMATTER.match(text)
    lines, left = [], dict(updates)
    for line in match.group(1).splitlines():
        key = line.split(":", 1)[0].strip()
        if key in left:
            line = f"{key}: {left.pop(key)}"
        lines.append(line)
    lines += [f"{k}: {v}" for k, v in left.items()]
    return "---\n" + "\n".join(lines) + "\n---\n" + match.group(2)


def mirrored(folder, terminal):
    """(path, meta) of this terminal's mirrored questions still in the panel's folder."""
    for path in sorted(folder.glob("*.md")):
        meta = meta_of(path.read_text(encoding="utf-8", errors="replace")) or {}
        if meta.get("source") == SOURCE and meta.get("requester") == terminal:
            yield path, meta


def archive(path):
    done = path.parent / "done"
    done.mkdir(exist_ok=True)
    path.rename(done / path.name)


def title_of(question):
    text = one_line(question.get("question")) or one_line(question.get("header")) or "需要你決定"
    first = re.split(r"(?<=[。？！?!])\s*", text, maxsplit=1)[0] or text
    return first if len(first) <= TITLE_MAX else first[: TITLE_MAX - 1] + "…"


def render(question, terminal, now, ask_id, index, count, any_multi=False):
    labels = [one_line(o.get("label")) for o in question.get("options", []) if one_line(o.get("label"))]
    head = [
        "---",
        f"title: {title_of(question)}",
        "status: pending",
        f"requester: {terminal}",
        f"created: {now:%Y-%m-%d %H:%M}",
        "options: " + json.dumps(labels, ensure_ascii=False),
        "question: " + json.dumps(str(question.get("question") or "").strip(), ensure_ascii=False),
        *(["multi_select: true"] if question.get("multiSelect") else []),
        f"source: {SOURCE}",
        f"ask_id: {ask_id}",
        f"ask_index: {index}",
        f"ask_count: {count}",
        "---",
    ]
    body = [str(question.get("question") or "").strip(), ""]
    if count > 1:
        # With a multi-select question the panel reads the dialog, so it can skip what the terminal answered.
        body += [f"第 {index}／{count} 題。" if any_multi else f"第 {index}／{count} 題，請依序回答。", ""]
    for option in question.get("options", []):
        label = one_line(option.get("label"))
        if label:
            body.append(f"- **{label}**：{str(option.get('description') or '').strip()}")
            if option.get("preview"):
                body += ["", "```", str(option["preview"]).rstrip(), "```", ""]
    if question.get("multiSelect"):
        body += ["", "可複選：在面板勾選要的選項後按「送出」。"]
    body += ["", "這題也同時顯示在終端（手機）的選擇題，在哪一邊回答都可以。"]
    return "\n".join(head + body) + "\n"


def on_pre(event, folder, terminal):
    # A session shows one dialog at a time, so a mirror still here belongs to a dialog that is gone
    # (denied by another hook, or cancelled).
    for path, meta in mirrored(folder, terminal):
        archive(path)
    questions = (event.get("tool_input") or {}).get("questions") or []
    ask_id = event.get("tool_use_id") or datetime.now().strftime("%H%M%S%f")
    now = datetime.now()
    folder.mkdir(exist_ok=True)
    any_multi = any(q.get("multiSelect") for q in questions)
    for n, question in enumerate(questions, 1):
        path = folder / f"{now:%Y-%m-%d}-ask-{now:%H%M%S}-{n}.md"
        path.write_text(render(question, terminal, now, ask_id, n, len(questions), any_multi), encoding="utf-8")


def on_post(event, folder, terminal):
    answers = {one_line(q): a for q, a in (((event.get("tool_response") or {}).get("answers")) or {}).items()}
    questions = (event.get("tool_input") or {}).get("questions") or []
    ask_id = event.get("tool_use_id")
    for path, meta in mirrored(folder, terminal):
        if meta.get("ask_id") != ask_id:
            continue
        text = path.read_text(encoding="utf-8")
        index = int(meta.get("ask_index") or 0)
        question = questions[index - 1].get("question") if 0 < index <= len(questions) else ""
        answer = answers.get(one_line(question))
        if meta.get("status", "pending") == "pending":
            text = with_meta(text, {
                "status": "decided",
                "decision": json.dumps(str(answer if answer is not None else "answered in the terminal"), ensure_ascii=False),
                "note": json.dumps("在終端或手機回答", ensure_ascii=False),
                "decided_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            })
            path.write_text(text, encoding="utf-8")
        elif answer is not None and meta.get("decision") != str(answer):
            # The panel's keys may not land as intended; the file keeps what Claude received.
            path.write_text(with_meta(text, {"decision": json.dumps(str(answer), ensure_ascii=False)}), encoding="utf-8")
        archive(path)


def on_stop(event, folder, terminal):
    for path, meta in mirrored(folder, terminal):
        archive(path)


def main():
    try:
        event = json.load(sys.stdin)
        terminal = os.environ.get("HC_TERMINAL_ID", "")
        if not terminal:
            return
        root = git_root(event.get("cwd") or os.getcwd())
        if not root:
            return
        folder = Path(root, ".decisions")
        kind = event.get("hook_event_name")
        if kind in ("PreToolUse", "PostToolUse") and event.get("tool_name") != "AskUserQuestion":
            return
        if kind != "PreToolUse" and not folder.is_dir():
            return
        {"PreToolUse": on_pre, "PostToolUse": on_post, "Stop": on_stop}.get(kind, lambda *_: None)(event, folder, terminal)
    except Exception as error:  # never trap a session on a hook failure
        print(f"ask-mirror: {error}", file=sys.stderr)


if __name__ == "__main__":
    main()
