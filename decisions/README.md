# decisions

A Herdr side panel for the decisions your agent sessions are waiting on. [繁體中文](README.zh-TW.md)

<img src="preview.png" alt="The decisions panel" width="346">

When several agent sessions run at once, their questions end up scattered across chats and you lose
track of what is waiting on you. With this mod, a session that needs a decision writes a small
markdown file in its project. The panel lists every pending file with the context needed to judge
it. You click a choice; the panel records it in the file and tells the session.

## What it does

- Lists `.decisions/*.md` from every project that has an open pane, grouped by the space that asked.
- A row of small tabs, one per space with its pending count, shows one space at a time.
- One button per option the session offered, or Approve when it offered none.
- Reject asks for a reason and sends it along, so the session knows how to continue.
- A Copy button beside every code block, for commands you have to run yourself.
- A notification and a Dock badge when a new decision arrives.
- Expands over the tab area for long reads, and folds to a 44 px rail that shows the count.

## How it works

```
session                         panel                          you
  │ writes .decisions/<id>.md     │                              │
  │ (status: pending) ───────────▶│ shows the card, notifies ───▶│
  │                               │◀──────────── clicks a choice │
  │                               │ rewrites the frontmatter     │
  │◀─── receives the reply ──────│ (status: decided)            │
  │ re-reads the file, acts,      │                              │
  │ moves it to .decisions/done/ ─▶ card disappears              │
```

The file is the source of truth. Claude Code hand-written cards send a notice to the terminal.
Codex reads the reply by session ID.

## Setup

1. Install the mod: `./sync install decisions` from the repository root.
2. Add the block to your layout, in the row that holds the tab block (`work-body` in Herdr's `main`
   layout). Shipped layouts are read-only, so clone one first with
   `herdr-app do layout.clone '{"name":"main"}'`.

   ```json
   { "id": "decisions", "type": "block", "content": { "mod": "decisions" }, "size": { "px": 340 }, "min": 44 }
   ```

3. Tell your agents about it: copy [`agent-rule.md`](agent-rule.md) to where your agent reads its
   rules. For Claude Code that is `.claude/rules/decisions.md` in a project, or `~/.claude/rules/`
   for every project.
   For Codex, include the decision rule in the project’s existing `AGENTS.md`.
4. Keep pending files out of git: add `.decisions/` to `.gitignore`, unless you want the record.
5. Install the [Codex card helper and hooks](#plain-text-decisions-in-codex) for Codex, or
   optionally install the [Claude Code guard](#guard-for-claude-code).

### Plain-text decisions in Codex

Codex runs the helper before asking for approval or a choice. The card has the original question,
option buttons, and the Markdown context you need to decide, including links to any approval pages.
A rebuild of the same card uses the same session and key and keeps any answer already recorded.

```sh
mkdir -p "${CODEX_HOME:-$HOME/.codex}/hooks"
cp decisions/hooks/decision-file-guard.py "${CODEX_HOME:-$HOME/.codex}/hooks/"
```

In `${CODEX_HOME:-$HOME/.codex}/hooks.json`, append these entries to `hooks.Stop` and
`hooks.UserPromptSubmit`. Keep your existing hooks and create the arrays if needed.

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 \"${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py\" --codex",
            "timeout": 10
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 \"${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py\" --codex-inbox",
            "timeout": 10
          }
        ]
      }
    ]
  }
}
```

Open `/hooks` in Codex and trust both commands. For remote projects, install the helper and hooks
on the remote machine. The panel uses the card's machine and that machine's `CODEX_HOME` (default
`$HOME/.codex`) to record a reply. The [agent rule](agent-rule.md#how-codex-opens-a-card) shows
how to create a card. Creation uses
`CODEX_THREAD_ID` and `HC_TERMINAL_ID`, set by Codex and Herdr respectively.

When a final reply asks for a decision, the Stop hook looks for the pending card in the same
Codex session. It matches the original question in the original terminal, or the exact card path
even after that session moves to another terminal. The hook uses common English and Traditional
Chinese decision phrases. If it recognizes a missing card, it asks Codex to create one and lets
the follow-up reply end the turn.

The panel saves the choice, rejection reason, or note on the card. The prompt hook reads only
cards whose `session_id` matches the current Codex session. A resumed session can receive its
answer from another terminal. Two Codex sessions in the same checkout each receive their own
answers, even if they used the same Herdr terminal at different times.

When the session is already waiting in the helper, it can receive the answer during that turn.
The panel also tries to wake an idle session through the managed Codex app-server daemon or the
[optional launcher](#native-codex-questions). Both use the Codex 0.172.0 app-server queue and
Python's `websockets` package (14 or later) on the card's machine. The helper verifies the full
thread ID and working directory over a private Unix socket. For an older card without a stored
working directory, it verifies that the thread's directory belongs to the card's Git checkout.
The queue input contains a fixed inbox marker. The panel confirms receipt when the original
session's prompt hook reads the saved reply.

The panel shows whether the reply was saved and whether its original session received it.
**Retry Codex notification** sends the saved reply's notification after a definite failure or
when a legacy card has no prior attempt. If the panel is waiting for confirmation, a later
receipt updates the card when the panel refreshes. **Copy prompt to check for replies in Codex**
gives you a prompt to submit in the session shown on the card. If the panel reports **Session not loaded**, open or resume that session and paste the prompt there.
If it reports **No session connection**, the decision is saved. Paste the prompt in the original session to collect it. Launch or resume that session through Herdr to establish a connection for future notifications.
The reply stays on the card until its session handles it. Selecting **Explain the question
and options** or **詳細解釋問題與選項** requests an explanation and keeps the approval pending.

The main list keeps pending decisions, explanation requests and replies that need attention visible. The red **Pending** tag marks a decision awaiting your answer. Expand **Answered** to see delivered replies awaiting pickup. A matching final Codex claim removes the card from all views and counts while preserving the work record until completion.

### Native Codex questions

Use the optional launcher from a Herdr terminal with Codex CLI 0.172.0, Python 3.10 or later, and the
`websockets` package (14 or later). Copy the helper alongside the plain-text helper on each
machine that will run it.

```sh
cp decisions/hooks/codex-structured.py "${CODEX_HOME:-$HOME/.codex}/hooks/"
python3 "${CODEX_HOME:-$HOME/.codex}/hooks/codex-structured.py" launch
```

Put Codex TUI arguments after `launch --`, for example `launch -- resume SESSION_ID`.
The launcher consumes leading `--no-daemon` arguments from shell wrappers because it starts its
own app-server.
The same launcher supports ordinary decision cards in its standalone Codex session. To use it
with a preexisting card, resume the original full session ID in the card's checkout.
Switch to Plan mode in Codex to use `request_user_input`. To opt into the experimental native
question in Default mode, pass `--server-arg=--enable --server-arg=default_mode_request_user_input`
before the `--`. The launcher connects the stock TUI to its own Codex app-server over a private
Unix socket.

For preset choices the panel and the TUI answer the same form. The first whole-form reply
forwarded to Codex wins. If there are multiple cards, panel choices are held until all have a
selection. A failure before sending lets you retry the last choice. While delivery is unconfirmed,
the card waits for the original request to resolve or for Codex to end the turn.
Answer free-text forms or cancel in the TUI. A form containing a secret field stays in Codex,
and native free-text replies are excluded from the decision files. The desktop's separate
`request_user_input_async` message format is outside this launcher.

### Guard for Claude Code

An agent that has the rule in context can still ask in the chat and write no file, and then the
panel shows nothing. [`hooks/decision-file-guard.py`](hooks/decision-file-guard.py) is a Stop hook
that catches this: when a reply asks you to decide ("your call", "once you approve", 「請你決定」…)
and the terminal wrote no pending decision file during that turn, it sends the agent back once to
write one, or to say that no decision is needed.

```sh
mkdir -p ~/.claude/hooks
cp decisions/hooks/decision-file-guard.py ~/.claude/hooks/
```

Then add it to the `Stop` hooks in `~/.claude/settings.json`:

```json
{ "matcher": "", "hooks": [{ "type": "command", "command": "python3 ~/.claude/hooks/decision-file-guard.py", "timeout": 10 }] }
```

- It blocks a reply at most once, so a session is never stuck.
- A reply that points at a decision already pending on the panel passes.
- It stays out of the way outside Herdr (no `HC_TERMINAL_ID`) and outside a git repository.
- It matches phrases, so it also fires on a report such as "you decided A, done". That costs one
  extra reply.

### AskUserQuestion on the panel (Claude Code)

[`hooks/ask-mirror.py`](hooks/ask-mirror.py) puts the questions Claude Code asks with its
AskUserQuestion dialog on the panel too, so you can answer at the desk or from the phone app. Each
question becomes a pending file marked `source: askuserquestion`. Clicking an option on the panel
presses its number key in the session's dialog (and "Submit answers" after the last of several
questions). A multi-select question (`multi_select: true`) shows its options as ticks and a Send
button. A rejection, a note, or an option past the ninth closes the dialog with Esc and sends
your words instead. The file moves to `.decisions/done/` with the answer Claude received, wherever
it was given.

```sh
cp decisions/hooks/ask-mirror.py ~/.claude/hooks/
```

Register the same command for three events in `~/.claude/settings.json`:

```json
"PreToolUse":  [{ "matcher": "AskUserQuestion", "hooks": [{ "type": "command", "command": "python3 ~/.claude/hooks/ask-mirror.py", "timeout": 10 }] }],
"PostToolUse": [{ "matcher": "AskUserQuestion", "hooks": [{ "type": "command", "command": "python3 ~/.claude/hooks/ask-mirror.py", "timeout": 10 }] }],
"Stop":        [{ "matcher": "", "hooks": [{ "type": "command", "command": "python3 ~/.claude/hooks/ask-mirror.py", "timeout": 10 }] }]
```

- Several questions in one call must be answered in order on the panel; the dialog asks them one
  after another.
- When one of them is multi-select, the panel reads the session's dialog with `hc read` before each
  step: it answers the question the dialog shows (so questions answered in the terminal can be
  skipped), toggles only the options that differ from your ticks, and presses "Submit answers"
  only after the review page shows your answer. If the dialog shows anything else, it stops and
  asks you to answer in the terminal.
- A dialog that closes without an answer (cancelled, or denied by another hook) leaves the panel at
  the next question or when the turn ends.
- This dialog integration applies to Claude Code. Use the [Codex card helper](#plain-text-decisions-in-codex)
  for Codex plain-text questions.

### Windows panes running WSL

Install the Claude and Codex hooks in the Linux distribution that runs the agents. In Windows, add `HC_TERMINAL_ID/u` to your user's colon-separated `WSLENV` setting. Keep existing entries. New Herdr processes will pass the pane ID to WSL. [Microsoft’s WSLENV reference](https://learn.microsoft.com/en-us/windows/wsl/filesystems#wslenv-flags)

For new interactive panes opened by an already running Herdr core, install the shell helper in WSL:

```sh
mkdir -p ~/.local/share/herdr-decisions
cp decisions/hooks/herdr-wsl-terminal.sh ~/.local/share/herdr-decisions/
```

Add this line to the startup file for each interactive shell you use (`~/.bashrc` or `~/.zshrc`):

```sh
. "$HOME/.local/share/herdr-decisions/herdr-wsl-terminal.sh"
```

Open a new Herdr pane and run `printenv HC_TERMINAL_ID`. Check that it matches the terminal ID shown by `hc get`. In WSL Codex, open `/hooks` to review and trust the installed decision commands. Running a helper by hand verifies its installation only.

An existing WSL agent started without a pane ID may need a new pane. A Windows checkout and a Linux checkout can have the same name. Use the verified Linux project when looking up a decision card.

If the panel reports that the Codex launcher cannot verify the displayed decision, answer in the current terminal or resume the session with the updated launcher. If the question itself changed, refresh the panel and review the new wording before answering.

### Options

Set them in the block's `content.props`:

| Prop | Default | Meaning |
|---|---|---|
| `lang` | `"en"` | Interface language and the language of messages to sessions: `"en"` or `"zh-TW"`. |
| `block` | `"decisions"` | This block's id in the layout, when you gave it another one. |
| `roots` | none | Project folders to show instead of the open panes' projects. A copy with `roots` is a plain view: it posts no notifications and leaves the Dock badge alone. |

## The decision file

`<git root>/.decisions/<date>-<slug>.md`:

````markdown
---
title: Pick the retry policy for failed webhook deliveries
status: pending
requester: t7
created: 2026-11-20 14:10
options: ["A: Exponential backoff, 6 tries", "B: Fixed 30 s, 3 tries"]
---
## Background
Why a decision is needed now.

## What to weigh
What each option costs and risks, and what the session recommends.

```sh
make report-webhooks SINCE=7d
```
````

| Field | Written by | Meaning |
|---|---|---|
| `title` | session | One line that says what is being decided. |
| `status` | both | `pending`, then `decided` once you click. |
| `requester` | session | The original `$HC_TERMINAL_ID`. Claude Code replies use this address. |
| `session_id` | Codex | The Codex session that can receive this card's reply. |
| `created` | session | Shown on the card. |
| `options` | session | A JSON array on one line. Omit it for a plain approve or reject. |
| `decision` | panel | The option you clicked, or `approved` / `rejected`. |
| `note` | panel | Your note, or the reason for a rejection. |
| `decided_at` | panel | Local time of the click. |

Each field takes one line; multi-line YAML values are not read. See [`demo/`](demo/) for sample
files, and point `roots` at them to try the panel without a real session.

## Limits

- Panes on other machines (`hc machine add`) are read through herdr-core. Their folders can't be
  watched, so their decisions show up on the 15 s refresh instead of at once.
- Automatic wake requires a loaded thread in the managed daemon or a session connected through
  the optional launcher. A session started with an embedded app-server can read its saved reply
  on its next prompt. Herdr's terminal send condition checks idle status alone.
- The Dock badge is shared by all mods; the last one to set it wins.
- Expanding hides the layout block with the id `main`. A layout without one cannot expand.

## Development

```sh
npm test    # from the repository root
```

`decision-file.js` (the file format), `dialog.js` (reading the AskUserQuestion dialog), `groups.js` (grouping by space) and `strings.js` (the two languages) are covered by tests in
[`test/`](test/), and so is the guard, which `npm test` runs with Python's `unittest`. [`RECIPE.md`](RECIPE.md) describes the mod for an agent that rebuilds it.
