// Decisions waiting for the person, across every project with an open pane.
// Each decision is one markdown file in <project>/.decisions/<id>.md, written by
// an agent session. Deciding here rewrites the file's frontmatter (the source of
// truth) and routes it to the requesting session. Decisions are grouped by the space
// that asked, with a tab per space to show one at a time.
//
// Block props, all optional:
//   lang   "en" (default) or "zh-TW"
//   block  this block's id in the layout, when it isn't "decisions"
//   roots  project folders to show instead of the open panes' projects; such a
//          copy is a plain view and leaves notifications and the Dock badge alone
import { View, div } from "gpui-kit";
import {
  v_flex, h_flex, Button, InputState, Input, TextView, Scrollbar,
  Accordion, AccordionItem, AccordionHeader, AccordionPanel, AccordionTrigger,
} from "gpui-base";
import { parse, withMeta, decisionHeader, decidedMeta, segments, answerKeys, PENDING, DECIDED, APPROVED, REJECTED, ASKED, CODEX, CODEX_STRUCTURED } from "./decision-file.js";
import { readDialog, dialogStep, answerText, isAnswer } from "./dialog.js";
import { strings } from "./strings.js";
import { bySpace } from "./groups.js";
import { addressOf, requesterLabel, placesOf, newlyPending } from "./places.js";
import { Refresher, DIR } from "./refresh.js";
import { answerCodexQuestion, canRetryCodexWake, recordCodex, retryCodexWake, locateCodex, tellRequester } from "./tell.js";
import { readWslCard, writeWslCard } from "./wsl.js";
import { isWindowsPath } from "./wsl-panes.js";
import { panes, spaces, machines, window, focused, props, layout, exec, hc, readTextFile, writeTextFile, watchFolder, theme, settings, notify, setBadge, checking, run } from "herdr";

const REFRESH_MS = 15000;
const MESSAGE_MS = 8000;
const RAIL_PX = 44;
const OPEN_PX = 340;
const NARROW_BELOW = 120;
const MAIN_BLOCK = "main";
const READING_WIDTH = 860;
const PENDING_TAG_BG = "#ba2036";
const PENDING_TAG_FG = "#ffffff";

const isPending = (item) => item.status === PENDING;

function matchesDisplayedCard(item, current) {
  return addressOf(item.on, current.requester) === item.requester
    && ["title", "created", "source", "body", "askId", "askIndex", "askCount", "question", "multiSelect"].every((key) => current[key] === item[key])
    && JSON.stringify(current.options) === JSON.stringify(item.options);
}

function wakeLabel(state) {
  const { wake, work, reason } = state ?? {};
  if (work === "claimed" || work === "blocked") return work;
  if (wake === "confirmed" && work === "unclaimed") return "unclaimed";
  if (wake === "failed" && ["busy", "not_loaded", "no_route"].includes(reason)) return reason;
  return wake;
}

export default class Decisions extends View {
  notifications = new Map();
  picked = new Map();
  launchCandidate = null;
  answeredOpen = false;

  init(_props, cx) {
    this.projects = []; this.warnings = []; this.known = false; this.announced = new Set(); this.watching = new Set();
    this.text = strings(props()?.lang); this.fixedRoots = Array.isArray(props()?.roots) ? props().roots : null;
    this.toggled = new Set(); this.notes = new Map(); this.rejecting = new Set(); this.busy = new Set(); this.message = null; this.badge = null; this.tab = null;
    this.refresher = new Refresher({ exec, hc, readTextFile, panes, machines, platform: window()?.platform }, this.fixedRoots);
    if (checking()) return;
    this.refresh(cx);
    cx.timer.every(REFRESH_MS, (cx) => this.refresh(cx));
  }

  // Only this machine's folders can be watched; remote ones are read on the refresh timer.
  watch(dir, on, cx) {
    if (on || this.watching.has(dir)) return;
    this.watching.add(dir);
    cx.spawn(async (cx) => {
      try { for (;;) { await watchFolder(dir); this.refresh(cx); } }
      catch { this.watching.delete(dir); }
    });
  }

  refresh(cx) {
    cx.spawn((cx) => this.refresher.refresh((change) => this.publish(change, cx)));
  }

  // One machine's read landed: show every machine's last read, and announce what is new.
  publish({ on, first }, cx) {
    const { projects, warnings } = this.refresher.snapshot();
    if (Date.now() >= (this.keepMessageUntil ?? 0)) this.message = null;
    for (const project of projects) if (project.found && !project.wsl) this.watch(project.dir, project.on, cx);
    if (!this.fixedRoots) this.announce(projects, new Set(first ? [on] : []));
    this.projects = projects;
    this.warnings = warnings.map((w) => this.warning(w));
    this.known = this.refresher.loaded;
    cx.notify();
  }

  warning(w) {
    if (w.kind === "unreachable") return this.text.unreachable(w.machine, w.stale);
    if (w.kind === "projectFailed") return this.text.projectReadFailed(w.project, w.why);
    if (w.kind === "wslUnbound") return this.text.wslUnbound(w.terminal);
    return this.text.readFailed(w.why);
  }

  // Toasts for decisions that appeared since the last read, and the Dock badge. A machine's
  // first read only sets what counts as seen.
  announce(projects, quiet) {
    const { fresh, announced } = newlyPending(this.announced, projects, quiet);
    for (const item of fresh) notify({ title: this.text.toastTitle(item.project), body: item.title, level: "warning" });
    this.announced = announced;
    const badge = announced.size ? String(announced.size) : null;
    if (badge !== this.badge) { this.badge = badge; setBadge(badge); }
  }

  // InputState can't be created while rendering, so the note field is added by a click.
  addNote(key, cx) {
    if (!this.notes.has(key)) this.notes.set(key, InputState.new({ placeholder: this.text.notePlaceholder }));
    cx.notify();
  }

  // Rejecting asks for the reason first: the session needs it to know how to go on.
  startReject(item, cx) {
    const input = InputState.new({ placeholder: this.text.reasonPlaceholder, value: this.notes.get(item.key)?.value() ?? "" });
    input.on("submit", (_e, cx) => this.decide(item, REJECTED, cx));
    this.notes.set(item.key, input);
    this.rejecting.add(item.key);
    input.focus();
    cx.notify();
  }

  cancelReject(key, cx) {
    this.rejecting.delete(key);
    this.notes.delete(key);
    cx.notify();
  }

  // Who asked, for the person to read. hc send and agent.focus keep the full address.
  who(requester) { return requesterLabel(requester, panes(), spaces()); }

  label(decision) {
    return decision === APPROVED ? this.text.approve : decision === REJECTED ? this.text.rejected : decision;
  }

  async requireWsl(item, options) {
    if (item.wsl !== undefined && !await this.refresher.verifyWsl(item, options)) {
      throw new Error(this.text.wslRouteChanged);
    }
  }

  async pendingWslCard(item) {
    const snapshot = await readWslCard(exec, item);
    if (snapshot === null) throw new Error(this.text.fileGone);
    const current = parse(snapshot.text, item.path);
    if (current?.status !== PENDING) throw new Error(this.text.alreadyDecided);
    if (!matchesDisplayedCard(item, current)) throw new Error(this.text.wslCardChanged);
    return snapshot;
  }

  // Tells the requesting session. Resolves with a message for the person, or null when all went well.
  async tell(item, decision, note, { resending = false } = {}) {
    if (!item.requester) return this.text.noRequester;
    const label = this.who(item.requester);
    const message = this.text.sessionMessage({ title: item.title, rejected: decision === REJECTED, label: this.label(decision), note, path: item.path, dir: DIR });
    let failure;
    try {
      if (item.wsl !== undefined) {
        await this.requireWsl(item, { requester: true });
        if (resending) {
          const card = await readWslCard(exec, item);
          if (card === null) throw new Error(this.text.fileGone);
          if (!item.cardDigest || card.digest !== item.cardDigest) throw new Error(this.text.wslCardChanged);
        }
      }
      failure = await tellRequester(hc, { address: item.requester, label, message }, this.text);
    } catch (e) { failure = this.text.notifyFailed(label, e.message ?? e); }
    this.notifications.set(item.key, failure ? "failed" : "confirmed");
    return failure;
  }

  // Rewrites the file's frontmatter as decided, on the file's machine. Throws when it can't.
  async record(item, decision, note) {
    if (item.wsl !== undefined) {
      const snapshot = await this.pendingWslCard(item);
      await this.requireWsl(item);
      return writeWslCard(exec, item, snapshot, withMeta(snapshot.text, decidedMeta(decision, note, new Date())));
    }
    const on = item.on ?? null;
    const current = await readTextFile(item.path, { on });
    if (current === null) throw new Error(this.text.fileGone);
    const parsed = parse(current, item.path);
    if (parsed?.status !== PENDING) throw new Error(this.text.alreadyDecided);
    const next = withMeta(current, decidedMeta(decision, note, new Date()));
    if (isWindowsPath(item.path) && ![ASKED, CODEX, CODEX_STRUCTURED].includes(item.source)) {
      if (!matchesDisplayedCard(item, parsed)) throw new Error(this.text.cardChanged);
      if (!on) return writeTextFile(item.path, next, current);
      // These values begin with "---"; attach them to their flags so hc parses them as text.
      const r = await hc(["file", "edit", "--on", on, item.path,
        `--old=${decisionHeader(current)}`, `--new=${decisionHeader(next)}`]);
      if (r.code !== 0) throw new Error((r.stderr || r.stdout).trim());
      return;
    }
    // writeTextFile only writes on this machine and may refuse a path outside the app's home:
    // otherwise write through the shell, on the file's machine.
    const shellWrite = async (why) => {
      const r = await exec("sh", ["-c", 'printf %s "$1" > "$2"', "decisions", next, item.path], { on });
      if (r.code !== 0) throw new Error(`${why ?? ""}${why ? "; " : ""}${r.stderr.trim()}`);
    };
    if (on) return shellWrite(null);
    try { await writeTextFile(item.path, next, current); }
    catch (e) { await shellWrite(String(e)); }
  }

  // The cards of one AskUserQuestion call: the dialog asks them one tab after another.
  batchOf(item) {
    return this.projects.flatMap((p) => p.items)
      .filter((o) => o.source === ASKED && o.askId === item.askId && o.on === item.on && o.wsl === item.wsl);
  }

  // A batch with a multi-select question is answered by reading the dialog first: an option the
  // person ticked in the terminal stays ticked, and a question answered there is not asked again.
  readsDialog(item) {
    return item.source === ASKED && (item.multiSelect || this.batchOf(item).some((o) => o.multiSelect));
  }

  // The options ticked on a multi-select card, kept per dialog and option list so a refreshed or
  // replaced card starts empty.
  draftKey(item) { return `${item.key}|${item.askId}|${JSON.stringify(item.options)}`; }

  pickedOf(item) {
    if (!this.picked.has(this.draftKey(item))) this.picked.set(this.draftKey(item), new Set());
    return this.picked.get(this.draftKey(item));
  }

  togglePick(item, at, cx) {
    if (this.busy.has(item.key)) return;
    const picked = this.pickedOf(item);
    if (picked.has(at)) picked.delete(at); else picked.add(at);
    cx.notify();
  }

  // The card file as it stands now, or null once it is gone (the hook archives answered cards).
  async cardText(item, path = item.path) {
    if (item.wsl !== undefined) return (await readWslCard(exec, { ...item, path }, { archived: path !== item.path }))?.text ?? null;
    return readTextFile(path, { on: item.on ?? null });
  }

  // What Claude received for this card: the session's PostToolUse hook archives the card to done/
  // with the answer. Null while the card is still pending or archived by another dialog.
  async received(item) {
    if (await this.cardText(item) !== null) return null;
    const at = Math.max(item.path.lastIndexOf("/"), item.path.lastIndexOf("\\"));
    const done = `${item.path.slice(0, at + 1)}done${item.path[at]}${item.path.slice(at + 1)}`;
    const card = parse(await this.cardText(item, done) ?? "", done);
    return card?.askId === item.askId && card.status === DECIDED ? card.decision : null;
  }

  // Reads the dialog, presses the keys it calls for, and reads again, until the card's answer is in.
  // Stops without pressing more when the dialog shows something else: no key is sent twice blindly.
  async answerOnScreen(item, picked, run, cx) {
    const read = async () => {
      if (item.wsl !== undefined) await this.requireWsl(item, { requester: true });
      const r = await hc(["read", item.requester]);
      if (r.code !== 0) throw new Error((r.stderr || r.stdout).trim());
      return r.stdout;
    };
    const stopped = (step) => Object.assign(new Error(this.text.dialogStopped(step)), { dialogStop: true });
    // The hook archives a dialog's cards when a new dialog starts, so a card still pending with its
    // ask_id belongs to the dialog on screen.
    const stillAsked = async () => {
      if (item.wsl !== undefined) {
        try { return await this.pendingWslCard(item); } catch (e) { throw Object.assign(e, { dialogStop: true }); }
      }
      const card = parse(await this.cardText(item) ?? "", item.path);
      if (card?.status !== PENDING || card.askId !== item.askId) throw stopped({ stop: "stale" });
    };
    // A step reads only the screen and what was sent, so a screen still redrawing asks for no new
    // key: keep reading it for a while before calling the stop final.
    let screen = await read(), progress = {}, sent = 0, waited = 0;
    while (sent <= 4) {
      const step = dialogStep(item, picked, readDialog(screen), progress);
      if (step.done) return;
      if (step.closed) {
        for (let wait = 0; wait < 20; wait++) {
          // A failed read is not an answer either way: keep waiting until the time is up.
          const answer = await this.received(item).catch(() => null);
          if (answer !== null) {
            if (isAnswer(item, picked, [answer])) return;
            throw stopped({ stop: "mismatch" });
          }
          await cx.sleep(200);
        }
        throw stopped({ stop: "unconfirmed" });
      }
      if (step.stop && (!sent || waited >= 14)) throw stopped(step);
      if (step.stop) { waited += 1; await cx.sleep(150); screen = await read(); continue; }
      await stillAsked();
      await run(["keys", item.requester, ...step.keys]);
      progress = { toggled: progress.toggled || step.toggled, acted: progress.acted || step.acted, submitted: step.submits };
      sent += 1; waited = 0;
      await cx.sleep(150); screen = await read();
    }
    throw stopped({ stop: "mismatch" });
  }

  // A mirrored AskUserQuestion is answered in the dialog the session is showing: the option's
  // number key, or for a batch with a multi-select question the keys the dialog calls for. A
  // rejection or a note closes the dialog and says it in words instead. The session's PostToolUse
  // hook archives the file with the answer Claude received.
  async answerDialog(item, decision, note, picked, cx) {
    if (item.wsl !== undefined) await this.pendingWslCard(item);
    const run = async (args) => {
      if (item.wsl !== undefined) await this.requireWsl(item, { requester: true });
      const r = await hc(args);
      if (r.code !== 0) throw new Error((r.stderr || r.stdout).trim());
    };
    const answering = decision !== REJECTED && !note;
    const onScreen = answering && this.readsDialog(item) && picked.length > 0
      && picked.every((i) => i >= 0 && i <= 8 && i < item.options.length);
    const keys = answering && !this.readsDialog(item) ? answerKeys(item, decision) : null;
    if (onScreen) await this.answerOnScreen(item, picked, run, cx);
    else if (keys) await run(["keys", item.requester, ...keys]);
    else {
      await run(["keys", item.requester, "esc"]);
      await run(["send", item.requester, this.text.dialogReply({ title: item.title, rejected: decision === REJECTED, label: this.label(decision), note })]);
    }
    return this.text.answeredDialog(this.who(item.requester));
  }

  decide(item, decision, cx) {
    const asked = item.source === ASKED && Boolean(item.requester);
    // Keys for one session go one answer at a time, or two answers could interleave in its dialog.
    const session = asked ? `session:${item.requester}` : null;
    if (this.busy.has(item.key) || (session && this.busy.has(session))) return;
    // Without reading the dialog, its number keys answer whichever question it shows: keep order.
    const earlier = asked && !this.readsDialog(item)
      && this.batchOf(item).find((o) => o.askIndex < item.askIndex && isPending(o));
    if (earlier) { this.say(this.text.answerInOrder(earlier.title), cx); return; }
    const picked = item.multiSelect ? [...this.pickedOf(item)].sort((a, b) => a - b) : [item.options.indexOf(decision)];
    if (asked && item.multiSelect && decision !== REJECTED) {
      if (!picked.length) { this.say(this.text.pickFirst, cx); return; }
      decision = answerText(picked.map((i) => item.options[i]));
    }
    this.busy.add(item.key);
    if (session) this.busy.add(session);
    const note = (this.notes.get(item.key)?.value() ?? "").trim();
    cx.spawn(async (cx) => {
      try {
        if (asked) {
          this.message = await this.answerDialog(item, decision, note, picked, cx);
          this.notifications.set(item.key, "confirmed");
          await this.record(item, decision, note).catch(() => null);
        } else if (item.source === CODEX) {
          if (item.wsl !== undefined) await this.requireWsl(item);
          const result = await recordCodex(exec, item, decision, note);
          const { kind } = result;
          if (kind === "details") this.toggled.add(item.key);
          const saved = kind === "details" ? this.text.codexDetailsQueued : this.text.codexQueued;
          this.message = [saved, this.text.codexWake[wakeLabel(result)]].filter(Boolean).join(" ");
        } else if (item.source === CODEX_STRUCTURED) {
          if (item.wsl !== undefined) await this.requireWsl(item);
          const status = await answerCodexQuestion(exec, item, decision);
          this.message = {
            staged: this.text.codexQuestionStaged(decision),
            submitted: this.text.codexQuestionSubmitted,
            unconfirmed: this.text.codexQuestionUnconfirmed,
          }[status];
        } else {
          await this.record(item, decision, note);
          this.message = await this.tell(item, decision, note);
        }
        this.notes.delete(item.key); this.rejecting.delete(item.key); this.picked.delete(this.draftKey(item));
      } catch (e) { this.message = e.dialogStop ? e.message : this.text.writeFailed(e.message ?? e); }
      finally {
        this.busy.delete(item.key); if (session) this.busy.delete(session);
        this.keepMessageUntil = Date.now() + MESSAGE_MS;
        this.refresh(cx); cx.notify();
      }
    });
    cx.notify();
  }

  // A message the next read of the folders leaves on screen for a while.
  say(message, cx) {
    this.message = message;
    this.keepMessageUntil = Date.now() + MESSAGE_MS;
    cx.notify();
  }

  goToSession(item, cx) {
    const codex = [CODEX, CODEX_STRUCTURED].includes(item.source);
    if (!codex && item.wsl === undefined) {
      run("agent.focus", { terminal: item.requester });
      return;
    }
    const previous = this.launchCandidate;
    cx.spawn(async (cx) => {
      try {
        if (item.wsl !== undefined) await this.requireWsl(item, { requester: !codex });
        if (!codex) {
          run("agent.focus", { terminal: item.requester });
          return;
        }
        const route = await locateCodex(exec, item);
        const terminal = route && addressOf(item.on, route.terminal);
        this.launchCandidate = null;
        if (route?.binding === "verified" || (route && previous?.key === item.key
          && previous.session === item.sessionId && previous.terminal === terminal && previous.binding === route.binding)) {
          run("agent.focus", { terminal });
        } else if (route) {
          this.launchCandidate = { key: item.key, session: item.sessionId, terminal, binding: route.binding };
        } else this.message = this.text.sessionNotLocated;
      } catch { this.launchCandidate = null; this.message = this.text.sessionNotLocated; }
      cx.notify();
    });
  }

  resend(item, cx) {
    cx.spawn(async (cx) => {
      this.message = (await this.tell(item, item.decision, item.note, { resending: true })) ?? this.text.notified(this.who(item.requester));
      cx.notify();
    });
  }

  retryWake(item, cx) {
    const current = this.projects.flatMap((project) => project.items).find((candidate) => candidate.key === item.key);
    if (this.busy.has(item.key) || !canRetryCodexWake(current?.wakeState)
      || current.wakeState.wake_id !== item.wakeState?.wake_id) return;
    this.busy.add(item.key);
    cx.spawn(async (cx) => {
      try {
        if (current.wsl !== undefined) await this.requireWsl(current);
        this.message = this.text.codexWake[wakeLabel(await retryCodexWake(exec, current))];
      }
      catch (e) { this.message = this.text.codexRetryFailed(e.message ?? e); }
      finally { this.busy.delete(item.key); this.refresh(cx); cx.notify(); }
    });
    cx.notify();
  }

  codexReply(item, key, t, busy) {
    const text = this.text;
    return v_flex().px(10).pb(8).gap(6)
      .child(div().text_size(11).text_color(t.muted).child(isPending(item) ? text.codexDetailsQueued : text.codexQueued))
      .child(div().text_size(11).text_color(t.muted).child(text.codexWake[wakeLabel(item.wakeState)] ?? text.codexWake.unknown))
      .when(this.isAnswered(item), (e) => e.child(div().text_size(11).text_color(t.muted).child(text.codexArchiveHint)))
      .when(canRetryCodexWake(item.wakeState), (e) => e.child(h_flex().child(
        this.button(`dec-retry-wake-${key}`, busy ? text.working : text.codexRetryWake, t, false, (_e, cx) => this.retryWake(item, cx))
      )));
  }

  block() { return props()?.block ?? "decisions"; }

  // Zoomed means the tab area is hidden and this panel takes its room. It is read from the
  // layout, so it stays right after a reload. Pane zoom (pane.zoom) is separate and untouched.
  zoomed() {
    const find = (node) => node?.id === MAIN_BLOCK ? node : (node?.children ?? []).map(find).find(Boolean);
    return Boolean(find(layout())?.hidden);
  }

  resize(px) {
    if (this.zoomed()) run("layout.show", { id: MAIN_BLOCK });
    run("layout.resize", { id: this.block(), px });
  }

  toggleZoom() {
    if (this.zoomed()) return this.resize(OPEN_PX);
    run("layout.resize", { id: this.block(), weight: 1 });
    run("layout.hide", { id: MAIN_BLOCK });
  }

  tabChip(id, label, count, selected, here, t, onClick) {
    return h_flex().id(id).flex_none().max_w(160).h(22).px(7).gap(5).items_center().rounded(6).border_1().cursor_pointer().text_size(11)
      .border_color(selected ? t.accent : t.border).bg(selected ? t.raised : t.background).text_color(selected || here ? t.foreground : t.muted)
      .hover((s) => s.bg(t.hover)).on_click(onClick)
      .child(div().min_w(0).truncate().when(here, (e) => e.font_semibold()).child(label))
      .child(div().flex_none().px(4).rounded(4).text_size(10).font_semibold().bg(count ? t.blocked : t.raised).text_color(count ? t.background : t.dim).child(String(count)));
  }

  button(id, label, t, primary, onClick) {
    return Button.new(id).flex().min_h(28).px(10).py(4).items_center().rounded(7).border_1().cursor_pointer().text_size(12)
      .border_color(primary ? t.solid : t.input).bg(primary ? t.solid : t.raised).text_color(primary ? t.solid_foreground : t.foreground)
      .hover((s) => s.opacity(0.85)).focus((s) => s.border_color(t.accent)).tab_index(0).accessibility_label(label).on_click(onClick).child(label);
  }

  body(item, key, t) {
    return segments(item.body).map((part, i) => {
      const id = `${key}-${i}`;
      if (part.text !== undefined) return div().w_full().text_size(12).text_color(t.foreground).child(TextView.markdown(`dec-body-${id}`, part.text).selectable(true));
      const copied = this.copied === `${item.key}#${i}`;
      return h_flex().w_full().gap(8).items_start().p(8).rounded(7).border_1().border_color(t.border).bg(t.raised)
        .child(div().flex_1().min_w(0).font_family(settings().font_family ?? "JetBrains Mono").text_size(11).text_color(t.foreground).child(part.code))
        .child(div().id(`dec-copy-${id}`).flex_none().px(8).py(3).rounded(6).border_1().border_color(copied ? t.done : t.input).text_size(11)
          .text_color(copied ? t.done : t.foreground).cursor_pointer().hover((s) => s.bg(t.hover))
          .on_click((_e, cx) => { cx.write_to_clipboard(part.code); this.copied = `${item.key}#${i}`; cx.notify(); })
          .child(copied ? this.text.copied : this.text.copy));
    });
  }

  cardStatus(item, hasCodexReply) {
    const status = this.text.cardStatus;
    const pending = isPending(item);
    if (hasCodexReply) {
      const labels = pending ? status.details : status.wake;
      const wake = wakeLabel(item.wakeState);
      return Object.hasOwn(labels, wake) ? labels[wake] : labels.unknown;
    }
    if (item.source === CODEX_STRUCTURED) {
      if (item.status === "canceled") return status.canceled;
      if (item.status === DECIDED) return status.wake.confirmed;
      if (!pending) return status.wake.unknown;
      if (item.structuredDelivery === "unconfirmed") return status.wake.unknown;
      if (item.structuredPicked) return status.selected;
    }
    return pending ? status.pending : status.wake[this.notifications.get(item.key) ?? "saved"];
  }

  isAnswered(item) {
    if (item.source === CODEX) {
      return item.status === DECIDED && ["confirmed", "unclaimed"].includes(wakeLabel(item.wakeState));
    }
    if (item.source === CODEX_STRUCTURED && item.status === "canceled") return true;
    return item.status === DECIDED && (item.source === CODEX_STRUCTURED || this.notifications.get(item.key) === "confirmed");
  }

  needsDecision(item) {
    return isPending(item) && !(item.source === CODEX && item.detailsPending)
      && !(item.source === CODEX_STRUCTURED && (item.structuredDelivery === "unconfirmed" || item.structuredPicked));
  }

  card(item, key, t) {
    const rejecting = this.rejecting.has(item.key);
    const text = this.text, pending = isPending(item), open = pending !== this.toggled.has(item.key), busy = this.busy.has(item.key);
    const choices = item.options.length ? item.options : [APPROVED];
    const multi = item.source === ASKED && item.multiSelect && Boolean(item.requester);
    const picks = this.picked.get(this.draftKey(item)) ?? new Set();
    const codex = item.source === CODEX;
    const structured = item.source === CODEX_STRUCTURED;
    const hasCodexReply = codex && (!pending || item.detailsPending);
    const unconfirmed = item.structuredDelivery === "unconfirmed";
    const origin = codex || structured ? text.codexFrom(item.sessionId) : item.requester && text.from(this.who(item.requester));
    const status = this.cardStatus(item, hasCodexReply), pendingTag = this.needsDecision(item);
    return v_flex().w_full().max_w(READING_WIDTH).flex_none().rounded(8).border_1().border_color(pending ? t.blocked : t.border).bg(t.surface)
      .child(Button.new(`dec-head-${key}`).flex().flex_col().items_start().w_full().px(10).py(8).gap(4).cursor_pointer()
        .accessibility_label(text.cardToggle(item.title, status, open)).tab_index(0).focus((s) => s.bg(t.hover))
        .on_click((_e, cx) => { if (this.toggled.has(item.key)) this.toggled.delete(item.key); else this.toggled.add(item.key); cx.notify(); })
        .child(div().w_full().min_w(0).font_semibold().when(!open, (e) => e.truncate()).child(item.title))
        .child(h_flex().w_full().flex_wrap().items_center().gap(6)
          .child(div().min_w(0).max_w_full().px(6).py(2).rounded(4).text_size(12).font_semibold()
            .bg(pendingTag ? PENDING_TAG_BG : t.solid).text_color(pendingTag ? PENDING_TAG_FG : t.solid_foreground).child(status))
          .when(!pending && Boolean(item.decision), (e) => e.child(
            div().min_w(0).max_w(120).truncate().text_size(11).text_color(t.muted).child(this.label(item.decision))))))
      .when(open && this.launchCandidate?.key === item.key, (e) => e.child(div().px(10).child(text.launchTerminalHint)))
      .when(hasCodexReply, (e) => e.child(this.codexReply(item, key, t, busy)))
      .when(open, (e) => e.child(v_flex().w_full().px(10).pb(10).gap(8)
        .child(div().text_size(11).text_color(t.dim).child([item.project, origin, item.created].filter(Boolean).join(" · ") || item.id))
        .children(this.body(item, key, t))
        .when(pending && structured, (e) => e
          .when(unconfirmed, (e) => e.child(div().text_size(11).text_color(t.muted).child(text.codexQuestionUnconfirmed)))
          .when(!unconfirmed && Boolean(item.structuredPicked), (e) => e.child(div().text_size(11).text_color(t.muted).child(text.codexQuestionStaged(item.structuredPicked))))
          .when(!unconfirmed && !item.options.length, (e) => e.child(div().text_size(11).text_color(t.muted).child(text.codexQuestionInTerminal)))
          .when(!unconfirmed && !item.structuredPicked && item.options.length > 0, (e) => e.child(h_flex().w_full().flex_wrap().gap(6)
            .children(item.options.map((choice, i) => this.button(`dec-yes-${key}-${i}`, busy ? text.working : choice, t, true, (_e, cx) => this.decide(item, choice, cx)))))))
        .when(pending && !structured, (e) => e
          .when(this.notes.has(item.key), (e) => e.child(div().id(`dec-note-${key}`).w_full().h(30).px(8).flex().items_center().rounded(7).border_1().border_color(t.border).cursor_text()
            .on_mouse_down("left", (_e, cx) => cx.stop_propagation()).child(Input.new(this.notes.get(item.key)).h_full().text_size(12).text_color(t.foreground))))
          .when(rejecting, (e) => e.child(h_flex().w_full().gap(6)
            .child(this.button(`dec-reject-send-${key}`, busy ? text.working : text.sendReject, t, true, (_e, cx) => this.decide(item, REJECTED, cx)))
            .child(this.button(`dec-reject-cancel-${key}`, text.cancel, t, false, (_e, cx) => this.cancelReject(item.key, cx)))))
          .when(!rejecting && multi, (e) => e.child(h_flex().w_full().flex_wrap().gap(6)
            .children(item.options.map((choice, i) => this.button(`dec-pick-${key}-${i}`, `${picks.has(i) ? "☑" : "☐"} ${choice}`, t, picks.has(i), (_e, cx) => this.togglePick(item, i, cx))))))
          .when(!rejecting, (e) => e.child(h_flex().w_full().flex_wrap().gap(6)
            .when(multi, (e) => e.child(this.button(`dec-send-${key}`, busy ? text.working : text.sendPicked(picks.size), t, true, (_e, cx) => this.decide(item, "", cx))))
            .when(!multi, (e) => e.children(choices.map((choice, i) => this.button(`dec-yes-${key}-${i}`, busy ? text.working : this.label(choice), t, true, (_e, cx) => this.decide(item, choice, cx)))))
            .child(this.button(`dec-no-${key}`, text.reject, t, false, (_e, cx) => this.startReject(item, cx)))
            .when(!this.notes.has(item.key), (e) => e.child(this.button(`dec-addnote-${key}`, text.addNote, t, false, (_e, cx) => this.addNote(item.key, cx)))))))
        .when(!pending && Boolean(item.decision), (e) => e.child(div().text_size(11).text_color(t.muted).child(text.decidedLine(this.label(item.decision), item.note))))
        .when(open && this.launchCandidate?.key === item.key, (e) => e.child(div().px(10).child(text.launchTerminalHint)))
      .when(hasCodexReply && !this.isAnswered(item), (e) => e
          .child(this.button(`dec-copy-inbox-${key}`, text.codexCopyRetry, t, false, (_e, cx) => {
            cx.write_to_clipboard(text.codexRetryPrompt);
            this.message = text.copied;
            cx.notify();
          })))
        .when(Boolean(item.requester || ((codex || structured) && item.sessionId)), (e) => e.child(h_flex().gap(6)
          .child(this.button(`dec-go-${key}`, this.launchCandidate?.key === item.key ? text.goToLaunchTerminal(this.launchCandidate.terminal) : text.goToSession, t, false, (_e, cx) => this.goToSession(item, cx)))
          .when(!pending && !codex && !structured, (e) => e.child(this.button(`dec-again-${key}`, text.notifyAgain, t, false, (_e, cx) => this.resend(item, cx))))))));
  }

  groupCards(groups, t, here, include) {
    return groups.flatMap((group) => {
      const items = group.items.filter(include);
      if (!items.length) return [];
      return [
        div().w_full().max_w(READING_WIDTH).flex_none().pt(2).text_size(11).font_semibold().text_color(group.id === here ? t.accent : t.muted).child(group.name),
        ...items.map((item) => this.card(item, item.key.replace(/[^A-Za-z0-9]/g, "-"), t)),
      ];
    });
  }

  answeredSection(groups, answered, t, here) {
    const label = this.text.answered(answered.size);
    const trigger = AccordionTrigger.new("dec-answered-toggle").flex().w_full().items_center().gap(6).px(8).py(5)
      .rounded(6).border_1().border_color(t.border).bg(t.raised).text_color(t.foreground).font_semibold().cursor_pointer()
      .tab_index(0).accessibility_label(label)
      .on_change((open, cx) => { this.answeredOpen = open; cx.notify(); })
      .child(this.answeredOpen ? "▾" : "▸").child(label);
    const panel = AccordionPanel.new().flex().flex_col().gap(8).pt(8)
      .when(this.answeredOpen, (e) => e.children(this.groupCards(groups, t, here, (item) => answered.has(item))));
    return Accordion.new("dec-answered").w_full().max_w(READING_WIDTH).flex_none()
      .child(AccordionItem.new().open(this.answeredOpen).header(AccordionHeader.new(trigger)).panel(panel));
  }

  render() {
    const zoomed = this.zoomed(), text = this.text;
    const t = theme(), here = focused()?.space;
    const groups = bySpace(this.projects, placesOf(spaces(), panes(), (on, folder) => this.refresher.rootOf(on, folder),
      (pane) => this.refresher.rootForPane(pane)));
    const pending = groups.reduce((n, group) => n + group.pending, 0);
    const shown = groups.filter((group) => group.id === this.tab);
    const listed = shown.length ? shown : groups;
    const answered = new Set(listed.flatMap((group) => group.items.filter((item) => this.isAnswered(item))));
    const pick = (id) => (_e, cx) => { this.tab = id; cx.notify(); };
    const lines = [...this.warnings, this.message].filter(Boolean);
    const root = v_flex().id("decisions").size_full().min_h(0).rounded(10).overflow_hidden().bg(t.background).border_1().border_color(t.border)
      .text_color(t.foreground).text_size(13).on_size_change((size, cx) => { this.narrow = size.width < NARROW_BELOW; cx.notify(); });
    if (this.narrow) {
      return root.cursor_pointer().items_center().pt(12).gap(8).on_click(() => this.resize(OPEN_PX))
        .child(div().w(22).h(22).flex().items_center().justify_center().rounded(11).text_size(11).font_semibold()
          .bg(pending ? t.blocked : t.raised).text_color(pending ? t.background : t.dim).child(String(pending)))
        .child(div().text_size(10).text_color(t.dim).child(text.rail));
    }
    return root
      .child(h_flex().h(42).flex_none().px(14).gap(8).items_center().border_b(1).border_color(t.border)
        .child(div().font_semibold().child(text.title))
        .child(div().id("dec-pending-count").px(6).py(1).rounded(4).text_size(10).font_semibold().bg(pending ? t.blocked : t.raised).text_color(pending ? t.background : t.muted).child(String(pending)))
        .child(div().flex_1())
        .child(div().id("dec-zoom").px(6).py(2).rounded(5).text_size(12).text_color(zoomed ? t.accent : t.muted).cursor_pointer().hover((s) => s.bg(t.hover)).on_click(() => this.toggleZoom()).child(zoomed ? text.restore : text.expand))
        .child(div().id("dec-fold").px(6).py(2).rounded(5).text_size(12).text_color(t.muted).cursor_pointer().hover((s) => s.bg(t.hover)).on_click(() => this.resize(RAIL_PX)).child("»")))
      .when(groups.length > 1, (e) => e.child(h_flex().flex_none().flex_wrap().px(10).py(8).gap(5).border_b(1).border_color(t.border)
        .child(this.tabChip("dec-tab-all", text.all, pending, !shown.length, false, t, pick(null)))
        .children(groups.map((group, g) => this.tabChip(`dec-tab-${g}`, group.name, group.pending, Boolean(shown.length) && group.id === this.tab, group.id === here, t, pick(group.id))))))
      .child(div().flex_1().min_h(0).relative()
        .child(v_flex().id("dec-list").absolute().inset_0().overflow_y_scroll().p(10).gap(8).when(zoomed, (e) => e.items_center())
          .children(this.groupCards(listed, t, here, (item) => this.needsDecision(item)))
          .children(this.groupCards(listed, t, here, (item) => !this.needsDecision(item) && !answered.has(item)))
          .when(answered.size > 0, (e) => e.child(this.answeredSection(listed, answered, t, here)))
          .when(!groups.length, (e) => e.child(div().p(4).text_color(t.dim).child(this.known ? text.empty(DIR) : text.loading))))
        .child(Scrollbar.vertical("dec-list").absolute().inset_0()))
      .when(lines.length > 0, (e) => e.child(v_flex().flex_none().px(12).py(8).gap(2).border_t(1).border_color(t.border).text_size(11).text_color(t.blocked)
        .children(lines.map((line) => div().child(line)))));
  }
}
