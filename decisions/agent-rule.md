# When you need the user's decision: write a decision file

The user's Herdr window has a Decisions panel. It lists the decision files in each project's
`.decisions/` folder, and the user decides there with a click. When you need their decision and
have other work you can do meanwhile, write a decision file instead of asking in the chat and
stopping.

## When to write one

- There are several workable directions and the choice is theirs to make: scope, trade-offs,
  spending money, publishing, anything hard to undo.
- You finished a piece of work and need approval for the next step, such as pushing after a commit.

Don't write one when the answer follows from the code, the docs or a sensible default, or when a decision is already pending for this question.

**Codex inside Herdr.** Create the pending file even when the answer blocks all remaining work. While it is pending, continue authorized steps that can proceed under every option. For example, review the draft while awaiting approval of a ticket split. Allocate permanent ticket IDs only after explicit approval. When only dependent steps remain, wait. A request for details keeps the approval open.

**Claude Code.** When fully blocked, use AskUserQuestion. Inside Herdr, the `ask-mirror` hook copies an AskUserQuestion onto the panel: the dialog still shows
in the terminal (and the phone app), the panel lists the same question, and an answer from either
side reaches your dialog. You don't write a file for it, and don't avoid AskUserQuestion to get on
the panel.

## How Codex opens a card

Inside Herdr, run the installed helper before asking the user. Pass JSON on stdin from the project
directory. Use a stable `key` for the approval or choice, such as a ticket and proposal version.
Keep the same key when you retry, repeat the question, or explain its options. Use a new key for a
revised proposal that needs a new approval.

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py" create <<'JSON'
{
  "key": "retry-policy-v1",
  "question": "Which retry policy should we use for failed webhook deliveries?",
  "options": ["Exponential backoff (recommended)", "Fixed 30-second interval"],
  "body": "Start with exponential backoff to limit bursts after an outage. The fixed interval makes retry timing predictable.\n\n[Approval page](https://example.com/retry-policy)"
}
JSON
```

Use the original question as `question`. Put the context, option trade-offs, recommendation and its
reason, and any approval-page links in the Markdown `body`. Omit `options` for a plain approval.
The helper prints the card's path and returns that same card on retry, including after you archive it.
Read the returned card for its current status. When you tell the user a choice is pending, include
the exact path printed by the helper. If the Stop hook prompts you to fill a gap, use the same
helper with the question you were about to ask.

The prompt hook brings this session's saved replies into the next turn in the project. When you
are already waiting for the answer, or need to retry a lost delivery, read from the original
session using the helper. Add `--wait 30` to wait up to 30 seconds during the current turn.

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py" receive
```

For `kind: "details"`, explain the options and address the note. Then run
`decision-file-guard.py ack-details <path> <request>` using the values from that reply. Keep the
card pending and refer the person back to it for approval. For `kind: "decision"`, re-read the
card, handle the choice and note once, and archive it in `.decisions/done/`. A repeated report
for the same card or details request is a retry of the same reply.

## How to write a card by hand

Create `.decisions/<date>-<short-slug>.md` in the project's git root:

````markdown
---
title: One line that says what is being decided
status: pending
requester: <your $HC_TERMINAL_ID, for example t7>
created: 2026-11-20 14:10
options: ["A: first approach", "B: second approach"]
---
## Background
Why a decision is needed now, in two or three sentences.

## What to weigh
What each option changes, costs and risks, and which one you recommend and why.
````

- Get `requester` from `echo $HC_TERMINAL_ID`. The panel sends the result there.
- `options` is a JSON array on one line; each entry becomes a button, and the panel always adds
  Reject. Omit `options` when a plain approve or reject is enough.
- One line per frontmatter field. Multi-line values are not read.
- Write the body so the user can decide without going back to the chat: full sentences, with the
  numbers, file paths and links that matter.
- Put a command the user must run themselves in a fenced code block. The panel shows a Copy button
  beside each block and copies the whole block. One block holds one set of commands to paste
  together; keep explanations outside it and leave out comments and prompt symbols (`$`).
- After writing the file, say in one sentence which decision you opened, then carry on with work
  that does not depend on it.

## After the user decides

The panel sets `status: decided` and adds `decision`, `note` and `decided_at`. Claude Code's
handwritten cards use `hc send`. Codex cards use the session's prompt hook or `receive`.

- The file is the source of truth. When notified, read the file again and act on `decision` and
  `note`. `decision` is the text of the option they clicked, or `approved` or `rejected`.
- On a rejection (`decision: "rejected"`), `note` is their reason. Do not proceed as proposed;
  adjust to the reason. If the adjusted plan needs their decision too, write a new decision file.
- Check even without a notification: read your open decision files after each piece of work and
  before you touch anything a decision covers.
- When you have handled it, move the file to `.decisions/done/`. The panel stops showing it.
- An answer in the chat counts as the decision. Do not wait for the panel: set `status: decided`
  yourself, add `decision` (what they chose), `note` (say it was answered in the chat, plus
  anything they added) and `decided_at`, act on it, then move the file to `.decisions/done/`.
  If the answer settles only part of it, rewrite the file to ask only what is still open.
- If the decision is no longer needed, move the file to `.decisions/done/` as well.
