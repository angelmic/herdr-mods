# Decisions

A side panel that lists the decisions agent sessions are waiting on, across every project with an
open pane, on this machine and on the other machines Herdr is connected to. Each decision is a
markdown file the session wrote in its project. The person reads the context in the panel, clicks a
choice or rejects with a reason, and the panel writes the result back to the file and tells the
session.

![Decisions](preview.png)

## What you see

- A block on the right of the work area, 340 px wide, drawn as a card (10 px radius, 1 px border,
  theme `background`).
- Header, 42 px: "Decisions", a count pill (`blocked` color when above zero), "Expand" / "Restore", and "»".
- A scrolling list grouped by space. A decision belongs to the space its `requester` terminal is
  in; when that terminal is gone, to a space with a pane in the project; otherwise the project is
  its own group. The focused space's name is accented. Pending cards come first in each group,
  projects keep the order of their first open panes across machines (a pane whose folder has that
  project's git root, or is that folder while its root is not confirmed; a pane in a nested
  repository places only its own project), those with no pane open follow in the order they were
  shown, and a card's meta line
  names its project. Until every machine of the first refresh has finished one read, worked or not,
  an empty list says "Loading…".
- With more than one group, a wrapping row of small tabs under the header: "All" and one per group,
  each with its pending count. Clicking one shows only that group.
- A decision card: status dot, title, "<project> · From <who> · <created>", the body as rendered
  markdown, then buttons. A project on another machine is named "<folder> @<machine>". <who> is the
  requester's pane name, else its tab's name when someone named the tab, else its address. When
  another terminal pane in that tab goes by the same name, " · tN" (its terminal id) is added; if
  that is still shared, the full address is shown. A label that still meets another pane's in the
  tab, as when a pane is named after another's address, gets " (<address>)" until none is shared.
  Pending cards have a `blocked`-colored border
  and start open; decided ones start folded and show the decision beside the title.
- Each fenced code block in the body is drawn as its own box in the terminal font with a "Copy"
  button.
- Folded to a 44 px rail: only the count in a circle and "Decide".
- A message strip at the bottom, one line each: "Can't reach <machine>" for a machine that can't be
  reached (", showing the last read" when one of its projects has a last read, even one with no
  cards), "<project>: read failed (<why>)" for a project whose read failed, then the last write or
  notification result.

## How it behaves

- Reads `<git root>/.decisions/*.md` (not subfolders) for every pane's folder. A remote pane's id
  carries a `machine/` prefix; its folder is read on that machine with `exec` and `readTextFile`
  passing `on`, and keyed `machine:path` so equal paths on two machines stay apart. The git root is
  cached only when git confirmed it: the root it printed, or the folder itself when git says it is
  not a repository. A lookup that could not run or failed otherwise reads the folder for that round
  and asks git again next refresh; such a read only adds cards and updates those it finds, and
  never removes one.
- A Windows pane running WSL can report a Windows working directory even while its agent is in a
  different Linux checkout. Resolve the distribution from the live terminal's WSL launcher and
  the current Linux working directory from its foreground process carrying the Herdr terminal ID.
  If the binding is absent or ambiguous, show a warning and omit that pane's project. Include the
  distribution in project and card keys. Read the card and run its helper in that distribution,
  rechecking the Git checkout before acting. Keep the Herdr machine address when notifying a terminal.
- It refreshes when a local `.decisions` folder changes and every 15 seconds. Each machine reads
  on its own and its cards update when it finishes, so a slow machine holds up no other. Each
  machine reads again after its current read when a refresh came in meanwhile.
- On a remote POSIX machine each round starts with `exec("true")`, and that probe, `git` and `find` give
  up after 5 s (`timeout: 5000`). Calls on this machine and the decision write-back keep `exec`'s
  default.
- A machine is unreachable only when Herdr's `machines()` lists it `unavailable` or the probe is
  refused or does not exit 0 (as when it times out). Its projects then keep their last read under the "Can't reach" line. Once the probe
  answered, a failed command fails only its project, which keeps its last read and shows "read
  failed"; the machine's other projects update. A missing `.decisions` folder is an empty project.
- A machine's last read is kept while it has panes or is not ready, and dropped once it has no
  pane and `machines()` lists it `ready`.
- A decision that appears after a machine's baseline posts a notification. A machine gets its
  baseline from its first read of a project under a confirmed git root that read without error;
  reads before that, on a machine reached later too, only set what has been seen. Decisions are tracked by
  machine and path, so a machine that comes back posts nothing again. The Dock badge shows the
  pending count, which keeps an offline machine's last read.
- Buttons: one per entry in the file's `options`, or "Approve" when there are none, plus "Reject…"
  and "+ Note". Claude Code cards offer "Go to session" (`agent.focus` on the requester's full
  address). Codex cards resolve the full session ID on the card's machine at click time.
  A unique live launcher binding or current process-bound session record opens the terminal.
  A bare `codex resume <id>` invocation identifies its launch terminal only. The panel
  labels that terminal separately and rechecks its process before opening it on a second click.
- "Reject…" swaps the buttons for a focused reason field with "Send rejection" and "Cancel"; Enter submits.
- Deciding records `status: decided`, `decision` (the option text, `approved` or `rejected`), `note`
  and `decided_at`. A hand-written card on this machine uses `writeTextFile`, falling back to
  `sh -c 'printf %s "$1" > "$2"'` when that refuses; on another machine it writes with that shell
  command on the file's machine. It then runs `hc send <requester> <text>` with the full address (a
  remote session's bare `$HC_TERMINAL_ID` becomes `machine/tN`); a rejection's text carries the
  reason and tells the session not to proceed as proposed. "Told …" and "could not be told" lines
  name the requester the way the card does.
- Codex replies are written by `decision-file-guard.py record` on the card's machine. The helper
  checks the card's original session ID and replaces the file atomically. It records the wake
  intent before releasing the folder lock. It then verifies the original idle thread in the
  managed daemon or the launcher's private app-server bridge and queues a fixed marker. It matches
  the recorded working directory or, for legacy cards, the owning Git checkout. The original
  thread's prompt hook writes a receipt per saved reply it reads on that marker. The usual panel
  refresh reads wake states once per project with saved Codex replies. An unconfirmed wake stays
  unconfirmed until the hook writes its receipt. When the verified thread is busy, the reply
  is saved and the main panel checks again on refresh. It retries only after the thread
  becomes idle, using the same attempt comparison as a manual retry. Read-only fixed-root
  views do not trigger delivery.
  An explanation has a request ID and keeps `status: pending`. The original session reads replies
  via `UserPromptSubmit` or `receive`. It acknowledges an explanation after handling it and
  archives final decisions in `.decisions/done/`.
- A decided hand-written card offers "Notify again". A saved Codex reply offers "Retry Codex
  notification" after a definite failure or when the legacy card has no wake history. The retry
  helper compares the reply and attempt under the folder lock, writes a new attempt before sending,
  and releases the lock before contacting the app-server. "Copy prompt to check for replies in
  Codex" lets the user read the saved reply in the original session.
- Keep actionable cards ahead of a collapsed, expandable Answered section. Keep pending explanation requests and delivery failures visible. Use the red status color for the pending-decision tag. Remove cards from every view and count upon a matching final work claim. Preserve the work record until the owning session completes it.
- A card leaves the panel when the session moves it to `.decisions/done/`.
- "Expand" hides the tab block and gives the panel its room (content centered, 860 px wide at most);
  "Restore" brings it. Pane zoom (`pane.zoom`) is separate.
- "»" resizes the block to the rail; clicking the rail opens it to 340 px.

## Built from

- Layout: one block appended to the row that holds the tab block (`work-body` in Herdr's `main`):
  `{ "id": "decisions", "type": "block", "content": { "mod": "decisions" }, "size": { "px": 340 }, "min": 44 }`.
  The tab block's id must be `main`. Pass `props: { "block": "<id>" }` if the block has another id.
  Shipped layouts are read-only: `layout.clone` first.
- `mods/decisions/main.js` is the view. These have no Herdr imports, so `node --test` covers them:
  `decision-file.js` (parsing and rewriting the file), `groups.js` (grouping by space),
  `places.js` (machine prefixes, place keys, requester addresses and labels, where spaces,
  terminals and projects are, merging the machines' reads, which decisions to announce), `refresh.js` (the `Refresher`: reading every machine, with
  Herdr's I/O passed in; the timer and the folder watch call its `refresh()`), `tell.js` (terminal
  notifications and Codex reply storage), `strings.js` (English and Traditional Chinese). `mod.json` is
  `{ "place": "none" }`.
- Props: `lang` (`"en"` default, `"zh-TW"`), `block` (the block's id), `roots` (folders on this
  machine to show as they are instead of the open panes' projects; such a copy reads no other
  machine, posts no notifications, sets no badge, and groups no project by a pane's folder).
- `herdr`: `panes`, `spaces`, `machines`, `focused`, `layout`, `props`, `theme`, `settings`, `exec`
  (`true` as a probe, `git rev-parse`, `find`, a shell fallback for writing), `hc` (`send`),
  `readTextFile`, `writeTextFile`, `watchFolder`, `notify`, `setBadge`, `checking`, `run`
  (`layout.resize`, `layout.show`, `layout.hide`, `agent.focus`).
- `gpui-base`: `InputState`, `Input`, `TextView.markdown`, `Scrollbar`. Copying uses
  `cx.write_to_clipboard`.
- The agent rule tells a session when to open and archive its decision file. Put it where the agent
  reads its rules. Install the Codex helper and the two hooks as described in [README.md](README.md).

## Watch out

- `InputState.new` cannot run during render. The note and reason fields are created in click
  handlers.
- Herdr does not hot-reload a mod folder that is a symlink. Keep a real folder in `mods/`.
- The frontmatter parser reads one `key: value` per line. `options` must be a JSON array on one
  line; multi-line YAML values are not read.
- `hc send` addresses terminals. Codex replies use the file on the original machine and the Codex
  session ID. A reused terminal therefore has no role in delivering a Codex reply.
- `watchFolder` and `writeTextFile` take no `on` and only work on this machine. A remote project
  is seen on the 15 second refresh, not when its folder changes, and is written through `sh` there.
- Remote reads need a timeout: `exec` waits 30 s by default. Keep machines independent too; one
  shared "loading" flag would let a slow machine hold back this machine's updates.
- `exec` rejects for a missing command, a missing `cwd` and an unreachable machine alike, so only
  the probe or `machines()` decides that a machine is unreachable.
- `setBadge` is shared by all mods; the last caller wins.
- Zoom state is read from the layout (`main` hidden), so a layout without a `main` block cannot
  zoom.
- Every string the person or a session sees comes from `strings.js`; add a language there, and the
  test checks it defines every key.

## Done when

- `npm test` passes, `herdr-app check mods/decisions` passes and `herdr-app status` lists no errors.
- A file in `<project>/.decisions/` with `status: pending` shows up within a few seconds, with a
  notification and a Dock badge. On another machine it shows up within 15 seconds.
- With another machine's core stopped, its cards stay with "Can't reach <machine>, showing the last
  read", the badge keeps its count, and nothing is notified again when it comes back.
- Clicking an option writes `status: decided` and the choice to the file. The requester terminal
  gets the notification for a hand-written card. The originating Codex session reads its saved
  reply even if both sessions shared the same checkout and the same Herdr terminal at different times.
- Rejecting with a reason writes `decision: "rejected"` and the reason in `note`, and the message
  carries the reason.
- A code block's "Copy" puts exactly that block on the clipboard.
- "Expand" and "Restore" swap the panel and the tab area; "»" and the rail fold and unfold it.
- Moving the file to `.decisions/done/` removes the card.
