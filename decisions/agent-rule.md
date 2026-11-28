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
python3 "${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py" receive --work
```

For `kind: "details"`, explain the options and address the note. Then run
`decision-file-guard.py ack-details <path> <request>` using the values from that reply. Keep the
card pending and refer the person back to it for approval.

For `kind: "decision"`, re-read the card and verify the saved choice and note. Neither the
prompt hook nor `receive --work` grants permission to start. Run the claim helper with the
reply's `path` and `work.key` from the original Codex session.

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py" claim-work "$card_path" "$work_key"
```

- `start` grants this invocation permission to begin handling the final reply. For
  `rejected`, handle the reason and leave the rejected action unexecuted.
- `claimed` means the session already obtained permission, possibly before an interruption.
  Check the operation's durable outcome. If it already succeeded, proceed to completion.
  A missing result can mean the original handler is still running.
  Resume unfinished work only if the operation proves it is safe to resume, or use the
  operation's own idempotency mechanism with the same operation key. Use `work.key` as that
  key where the operation accepts it. If the outcome is unknown and safe replay is unavailable,
  report the uncertainty and leave the card open.
- `archived` means the card is already closed. `blocked` or a command error requires
  investigation before acting. If a prior agent could have acted through the legacy workflow,
  verify the operation's outcome before starting, even after receiving `start`.

Once you have verified that the decision has been handled, close it with the same key. This
archives the card, and repeating the command on the same final answer is safe.

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py" complete-work "$card_path" "$work_key"
```

The claim survives a restart and uses the same key across notification retries. It records
permission to start. The operation's durable outcome establishes whether its effects happened.
Plain `receive` retains its original reply format for older readers.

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
- When you finish handling a Codex card, use `complete-work` as above. For a handwritten
  card, move it to `.decisions/done/`. The panel stops showing the archived card.
- An answer in the chat counts as the decision. For a Codex card, use
  `decision-file-guard.py record` with one JSON argument containing `path`, `session_id`
  (the original `CODEX_THREAD_ID`), `decision` and `note` (indicate that they answered in
  chat and include their added context). Then use `receive --work` and the claim flow.
  For a handwritten card, set `status: decided`, add `decision`, `note` and `decided_at`,
  then handle and archive it. If the answer settles only part of it, rewrite the pending
  file to ask only what is still open.
- If a pending decision is no longer needed, move its file to `.decisions/done/`.
