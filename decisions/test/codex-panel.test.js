import { registerHooks } from "node:module";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import assert from "node:assert/strict";
import { parse } from "../mods/decisions/decision-file.js";
import { strings } from "../mods/decisions/strings.js";

const fixture = Symbol.for("decisions.panel.test");
const runtimeImports = {
  "gpui-kit": "export class View {}",
  "gpui-base": `
    export const TextView = { markdown: (_, text) => runtime.div().child(text) };
    export const Scrollbar = { vertical: () => runtime.div() };
    export const InputState = {}, Input = {};
    export const Button = { new: (id) => runtime.div().id(id) };
    export const Accordion = { new: (id) => runtime.div().id(id) };
    export const AccordionItem = { new: () => runtime.div() };
    export const AccordionHeader = { new: (trigger) => runtime.div().child(trigger) };
    export const AccordionPanel = { new: () => runtime.div() };
    export const AccordionTrigger = { new: (id) => runtime.div().id(id) };
  `,
  herdr: "",
};
const runtimeFunctions = {
  "gpui-kit": ["div"],
  "gpui-base": ["v_flex", "h_flex"],
  herdr: ["panes", "spaces", "machines", "window", "focused", "props", "layout", "exec", "hc",
    "readTextFile", "writeTextFile", "watchFolder", "theme", "settings", "notify", "setBadge", "checking", "run"],
};

const hook = registerHooks({
  resolve(specifier, context, nextResolve) {
    if (!Object.hasOwn(runtimeImports, specifier)) return nextResolve(specifier, context);
    const exports = runtimeFunctions[specifier]
      .map((name) => `export const ${name} = (...args) => runtime.${name}(...args);`).join("\n");
    const source = `const runtime = globalThis[Symbol.for("decisions.panel.test")];\n${runtimeImports[specifier]}\n${exports}`;
    return nextResolve(`data:text/javascript,${encodeURIComponent(source)}`, context);
  },
});

function uiElement() {
  const node = { nodes: [] };
  const builder = new Proxy(node, {
    get(target, key) {
      if (key in target) return target[key];
      return (...args) => {
        if (key === "child" || key === "header" || (key === "panel" && node.open)) node.nodes.push(args[0]);
        if (key === "children") node.nodes.push(...args[0]);
        if (key === "when" && args[0]) args[1](builder);
        if (key === "id") node.elementId = args[0];
        if (key === "on_click") node.click = args[0];
        if (key === "on_change") node.change = args[0];
        if (["bg", "text_color", "w_full", "flex_wrap", "truncate", "open", "accessibility_label", "tab_index"].includes(key)) node[key] = args.length ? args[0] : true;
        return builder;
      };
    },
  });
  return builder;
}

function flat(node) {
  if (typeof node === "string") return [node];
  return [node, ...node.nodes.flatMap(flat)];
}

const element = (tree, id) => flat(tree).find((node) => node.elementId === id);
const button = (tree, label) => flat(tree).find((node) =>
  typeof node !== "string" && Object.hasOwn(node, "click") && node.nodes.includes(label));

const runtime = { window: () => null };
globalThis[fixture] = runtime;
const { default: Decisions } = await import("../mods/decisions/main.js");
hook.deregister();

const statuses = [
  ["", "", null, "Pending", "待決策"],
  ["", "status: decided\ndecision: approved\n", null, "Decision saved", "決定已儲存"],
  ["askuserquestion", "status: decided\ndecision: approved\n", null, "Decision saved", "決定已儲存"],
  ["codex", "", "failed", "Pending", "待決策"],
  ["codex-structured", "", null, "Pending", "待決策"],
  ["codex-structured", "structured_picked: First option\n", null, "Answer selected", "已選擇答案"],
  ["codex-structured", "structured_picked: First option\nstructured_delivery: unconfirmed\n", null,
    "Awaiting receipt", "送達待確認"],
  ["codex-structured", "status: decided\n", null, "Delivered", "已送達"],
  ["codex-structured", "status: unexpected\n", null, "Awaiting receipt", "送達待確認"],
  ["codex-structured", "status: canceled\n", null, "Canceled", "已取消"],
  ["codex", "status: decided\n", "saved", "Decision saved", "決定已儲存"],
  ["codex", "status: decided\n", "failed", "Notification failed", "通知失敗"],
  ["codex", "status: decided\n", "unknown", "Awaiting receipt", "送達待確認"],
  ["codex", "status: decided\n", null, "Awaiting receipt", "送達待確認"],
  ["codex", "status: decided\n", "confirmed", "Delivered", "已送達"],
  ["codex", "details_request: details-1\n", "saved", "Details requested", "已請求說明"],
  ["codex", "details_request: details-1\n", "failed", "Details notification failed", "說明請求通知失敗"],
  ["codex", "details_request: details-1\n", "unknown", "Details receipt pending", "說明請求送達待確認"],
  ["codex", "details_request: details-1\n", "confirmed", "Details request delivered", "說明請求已送達"],
  ["codex", "details_request: details-1\ndetails_ack: details-1\n", "confirmed", "Pending", "待決策"],
];

for (const [language, labelIndex] of [["en", 3], ["zh-TW", 4]]) {
  test(`each card header shows its ${language} status with the body open and closed`, () => {
    Object.assign(runtime, { div: uiElement, h_flex: uiElement, v_flex: uiElement });
    const panel = new Decisions();
    panel.text = strings(language);
    panel.toggled = new Set();
    panel.busy = new Set();
    panel.notes = new Map();
    panel.rejecting = new Set();
    const theme = { solid: "#ffffff", solid_foreground: "#111111", blocked: "#f06070", background: "#292929" };
    const title = "A long decision title that needs all of the available width";
    const body = "Review the full decision here.";
    for (const status of statuses) {
      const [source, fields, wake] = status;
      const item = parse(`---\ntitle: ${title}\nsource: ${source}\n${fields}---\n${body}`, "/repo/.decisions/card.md");
      item.key = item.id;
      if (wake) item.wakeState = { wake };
      panel.toggled.clear();
      let open = item.status === "pending";
      for (let count = 0; count < 2; count += 1) {
        const card = panel.card(item, item.id, theme);
        const header = element(card, "dec-head-card");
        const [heading, statusRow] = header.nodes;
        assert.deepEqual(heading.nodes, [title]);
        assert.equal(heading.w_full, true);
        assert.equal(Object.hasOwn(heading, "truncate"), !open);
        assert.equal(statusRow.flex_wrap, true);
        const [tag] = statusRow.nodes;
        assert.deepEqual(tag.nodes, [status[labelIndex]], `${source} ${fields} ${wake}`);
        const pendingTag = status[labelIndex] === panel.text.cardStatus.pending;
        assert.equal(tag.bg, pendingTag ? "#ba2036" : theme.solid);
        assert.equal(tag.text_color, pendingTag ? "#ffffff" : theme.solid_foreground);
        assert.equal(header.accessibility_label, panel.text.cardToggle(title, status[labelIndex], open));
        assert.equal(flat(card).includes(body), open);
        header.click({}, { notify() {} });
        open = !open;
      }
    }
  });
}

for (const [on, language, details] of [[null, "en", false], ["worker", "zh-TW", true]]) {
  test(`the ordinary panel retries a saved reply on ${on ?? "the local machine"}`, async () => {
    const text = strings(language);
    const dir = "/repo/.decisions";
    const path = `${dir}/codex-${"a".repeat(64)}.md`;
    const session = "019b0000-0000-7000-8000-000000000001";
    const choice = "Explain the question and options";
    const selected = details ? choice : "Approve";
    const request = details ? "request-1" : "";
    const kind = details ? "details" : "decision";
    const card = (status = "pending", extra = "") => `---\ntitle: Approve the change?\nsource: codex\nstatus: ${status}\n`
      + `session_id: ${session}\noptions: ["Approve", "${choice}"]\n${extra}---\nReview the change.\n`;
    let contents = card("pending", "requester: t194\n"), state, located = { terminal: "t1bv", binding: "verified" };
    const focusedTerminals = [];
    const calls = [], jobs = [];
    const ok = (stdout = "") => ({ code: 0, stdout, stderr: "" });
    Object.assign(runtime, {
      div: uiElement, h_flex: uiElement, v_flex: uiElement,
      panes: () => [{ pane: on ? `${on}/p1` : "p1", cwd: "/repo" }],
      spaces: () => [], machines: () => on ? [{ name: on, layout: "ready" }] : [],
      run: (name, args) => { assert.equal(name, "agent.focus"); focusedTerminals.push(args.terminal); },
      props: () => ({ lang: language }), theme: () => ({}), focused: () => null, layout: () => null,
      checking: () => true, notify: () => {}, setBadge: () => {},
      watchFolder: () => { throw new Error("watcher not used by the test"); },
      readTextFile: async (file, options) => {
        assert.equal(file, path);
        assert.equal(options.on, on);
        return contents;
      },
      exec: async (command, args, options) => {
        if (command === "git") return ok("/repo\n");
        if (command === "true") return ok();
        if (command === "find") return options.on === on ? ok(contents ? path : "") : { code: 1, stderr: "No such file or directory" };
        const action = args[3];
        assert.equal(command, "sh");
        assert.equal(options.on, on);
        assert.equal(options.cwd, dir);
        calls.push(action);
        if (action === "wake-states") return ok(JSON.stringify({ [path]: state }));
        const data = JSON.parse(args[4]);
        assert.equal(data.session_id, session);
        if (action === "locate-session") return ok(JSON.stringify(located));
        assert.equal(data.path, path);
        if (action === "retry-busy") {
          assert.equal(options.timeout, undefined, "deliveries use the normal exec timeout, including on remote machines");
          assert.equal(data.wake_id, state.wake_id);
          return ok(JSON.stringify({ kind, wake: "failed", reason: "busy" }));
        }
        if (action === "record") {
          assert.equal(data.decision, selected);
          contents = details ? card("pending", "details_request: request-1\n") : card("decided", "decision: Approve\n");
          state = { session_id: session, kind, details_request: request, wake_id: "try-1", wake: "failed" };
        } else {
          assert.equal(action, "retry-wake");
          assert.deepEqual(data, { path, session_id: session, kind, details_request: request, wake_id: "try-1" });
          state = { ...state, wake_id: "try-2", wake: "unknown" };
        }
        return ok(JSON.stringify({ kind: state.kind, wake: state.wake }));
      },
    });
    const cx = { notify() {}, spawn: (fn) => { jobs.push(fn(cx)); } };
    const settle = async () => {
      while (jobs.length) await Promise.all(jobs.splice(0));
    };
    const start = async () => {
      const panel = new Decisions();
      panel.init({}, cx);
      panel.refresh(cx);
      await settle();
      return panel;
    };
    const button = (panel, label) => flat(panel.render()).find((node) =>
      typeof node !== "string" && Object.hasOwn(node, "click") && node.nodes.includes(label));

    const panel = await start();
    button(panel, text.goToSession).click({}, cx);
    await settle();
    assert.deepEqual(focusedTerminals, [on ? on + "/t1bv" : "t1bv"]);
    located = { terminal: "t1bv", binding: "123@456" };
    button(panel, text.goToSession).click({}, cx);
    await settle();
    assert.equal(focusedTerminals.length, 1);
    const launchLabel = text.goToLaunchTerminal(on ? on + "/t1bv" : "t1bv");
    located.binding = "123@457";
    button(panel, launchLabel).click({}, cx);
    await settle();
    assert.equal(focusedTerminals.length, 1);
    button(panel, launchLabel).click({}, cx);
    await settle();
    assert.equal(focusedTerminals.length, 2);
    located = null;
    button(panel, text.goToSession).click({}, cx);
    await settle();
    assert.equal(focusedTerminals.length, 2);
    assert.ok(flat(panel.render()).includes(text.sessionNotLocated));
    button(panel, selected).click({}, cx);
    await settle();
    assert.ok(flat(panel.render()).includes(details ? text.codexDetailsQueued : text.codexQueued));
    assert.ok(flat(panel.render()).includes(text.codexWake.failed));
    assert.equal(button(panel, selected), undefined, "the saved reply leaves the card collapsed");

    state = { ...state, reason: "busy" };
    const restarted = await start();
    assert.ok(calls.includes("retry-busy"));
    assert.ok(flat(restarted.render()).includes(text.codexWake.busy));
    assert.ok(flat(restarted.render()).includes((details ? text.cardStatus.details : text.cardStatus.wake).busy));
    const retry = button(restarted, text.codexRetryWake);
    assert.ok(retry);
    retry.click({}, cx);
    retry.click({}, cx);
    await settle();
    assert.equal(calls.filter((action) => action === "retry-wake").length, 1);
    assert.ok(flat(restarted.render()).includes(text.codexWake.unknown));
    assert.equal(button(restarted, text.codexRetryWake), undefined);

    state = { ...state, wake: "confirmed" };
    restarted.refresh(cx);
    await settle();
    if (!details) element(restarted.render(), "dec-answered-toggle").change(true, cx);
    assert.ok(flat(restarted.render()).includes(text.codexWake.confirmed));
    assert.equal(flat(restarted.render()).includes(text.codexArchiveHint), !details);
    assert.equal(button(restarted, text.codexRetryWake), undefined);

    if (details) {
      contents = card("pending", `details_request: ${request}\ndetails_ack: ${request}\n`);
      restarted.refresh(cx);
      await settle();
      assert.ok(button(restarted, selected));
      assert.equal(flat(restarted.render()).includes(text.codexDetailsQueued), false);
    } else {
      contents = null;
      restarted.refresh(cx);
      await settle();
      assert.equal(flat(restarted.render()).includes("Approve the change?"), false);
    }
  });
}

test("answered cards leave the action list across spaces, refreshes and archiving", async () => {
  const session = "019b0000-0000-7000-8000-000000000001";
  const cards = [];
  const add = (on, title, source, status, fields = "", state) => {
    const cwd = on ? "/beta" : "/alpha";
    const path = `${cwd}/.decisions/${String(cards.length).padStart(2, "0")}.md`;
    const contents = `---\ntitle: ${title}\nstatus: ${status}\nsource: ${source}\nsession_id: ${session}\n${fields}---\nBody of ${title}.`;
    const card = { on, path, cwd, title, contents, state };
    cards.push(card);
    return card;
  };
  const final = (wake, extra) => ({ session_id: session, kind: "decision", details_request: "", wake_id: "wake", wake, ...extra });
  const legacy = add(null, "Legacy delivery", "codex", "decided", "decision: One\n", final("confirmed"));
  const unclaimed = add(null, "Delivered, awaiting claim", "codex", "decided", "decision: Two\n", final("confirmed", { work: "unclaimed" }));
  const unknown = add(null, "Unknown receipt", "codex", "decided", "", final("unknown", { work: "unclaimed" }));
  const blocked = add(null, "Blocked receipt", "codex", "decided", "", final("failed", { work: "blocked", reason: "busy" }));
  const notLoaded = add(null, "Unloaded thread", "codex", "decided", "", final("failed", { work: "unclaimed", reason: "not_loaded" }));
  const structured = add(null, "Submitted form", "codex-structured", "decided", "decision: Form answer\n");
  const canceled = add(null, "Canceled form", "codex-structured", "canceled");
  const handwritten = add(null, "Stored handwritten reply", "", "decided", "requester: t1\ndecision: Yes\n");
  const remote = add("other", "Remote decision", "codex", "decided", "decision: Approved remotely\n", final("failed", { reason: "busy", work: "unclaimed" }));
  const pending = add("other", "Another pending question", "codex", "pending", 'options: ["Yes, please"]\n');
  const details = add("other", "Pending explanation", "codex", "pending", "details_request: current\n", {
    ...final("confirmed"), kind: "details", details_request: "current",
  });
  let guardOffline = false;
  const text = strings("en"), commands = [], jobs = [];
  const ok = (stdout = "") => ({ code: 0, stdout, stderr: "" });
  Object.assign(runtime, {
    div: uiElement, h_flex: uiElement, v_flex: uiElement,
    panes: () => [{ pane: "p1", tab: "tab-a", cwd: "/alpha", terminal: "t1" }, { pane: "other/p2", tab: "tab-b", cwd: "/beta" }],
    spaces: () => [{ id: "a", name: "Local space", tabs: [{ id: "tab-a" }] }, { id: "b", name: "Remote space", tabs: [{ id: "tab-b" }] }],
    machines: () => [{ name: "other", layout: "ready" }],
    props: () => ({ lang: "en" }), theme: () => ({}), focused: () => null, layout: () => null,
    checking: () => true, notify: () => {}, setBadge: () => {},
    watchFolder: () => { throw new Error("watcher not used by the test"); },
    readTextFile: async (path, { on }) => cards.find((card) => card.on === on && card.path === path)?.contents,
    exec: async (command, args, { on, cwd }) => {
      const machineCards = cards.filter((card) => card.on === on && card.contents);
      if (command === "git") return ok(cwd);
      if (command === "true") return ok();
      if (command === "find") return ok(machineCards.map((card) => card.path).join("\n"));
      assert.equal(command, "sh");
      const action = args[3];
      if (action === "wake-states" && guardOffline) throw new Error("guard offline");
      if (action === "wake-states") return ok(JSON.stringify(Object.fromEntries(machineCards.map((card) => [card.path, card.state]))));
      const { path } = JSON.parse(args[4]);
      commands.push({ action, on, path });
      assert.equal(action, "retry-busy");
      return ok(JSON.stringify({ kind: "decision", wake: "failed", reason: "busy" }));
    },
  });
  const cx = { notify() {}, spawn: (fn) => { jobs.push(fn(cx)); } };
  const panel = new Decisions();
  panel.init({}, cx);
  const refresh = async () => {
    panel.refresh(cx);
    while (jobs.length) await Promise.all(jobs.splice(0));
  };
  const visible = () => flat(panel.render()).filter((node) => cards.some((card) => card.title === node));
  const headers = (list) => list.map((card) => card.title);
  const toggle = () => element(panel.render(), "dec-answered-toggle");
  const count = (id) => element(panel.render(), id).nodes[1].nodes[0];
  const cardHeader = ({ title }) => flat(panel.render()).find((node) =>
    Object.hasOwn(node, "elementId") && node.elementId.startsWith("dec-head-") && node.nodes[0].nodes[0] === title);

  await refresh();
  const active = [pending, unknown, blocked, notLoaded, handwritten, details, remote];
  const answered = [legacy, unclaimed, structured, canceled];
  assert.deepEqual(visible(), headers(active));
  assert.deepEqual(commands, [{ action: "retry-busy", on: "other", path: remote.path }]);
  assert.deepEqual([count("dec-tab-all"), count("dec-tab-0"), count("dec-tab-1")], ["2", "0", "2"]);
  assert.deepEqual(element(panel.render(), "dec-pending-count").nodes, ["2"]);
  assert.deepEqual(toggle().nodes, ["▸", "Answered (4)"]);
  assert.equal(toggle().accessibility_label, "Answered (4)");
  assert.equal(toggle().tab_index, 0);
  assert.equal(element(panel.render(), "dec-answered").nodes[0].open, false);
  const staleRetry = button(panel.render(), text.codexRetryWake);
  toggle().change(true, cx);
  assert.deepEqual(toggle().nodes, ["▾", "Answered (4)"]);
  assert.equal(element(panel.render(), "dec-answered").nodes[0].open, true);
  assert.deepEqual(visible(), headers([...active, ...answered]));
  const rendered = flat(panel.render());
  assert.ok(rendered.includes("Delivered · awaiting pickup"));
  assert.ok(rendered.includes("Needs review"));
  assert.ok(rendered.includes("Session not loaded"));
  assert.ok(rendered.includes(text.codexWake.not_loaded));
  assert.ok(rendered.includes(text.cardStatus.details.confirmed));
  assert.ok(rendered.includes("Yes, please"));
  assert.equal(rendered.includes(`Body of ${unclaimed.title}.`), false);
  cardHeader(unclaimed).click({}, cx);
  assert.ok(flat(panel.render()).includes(`Body of ${unclaimed.title}.`));
  cardHeader(notLoaded).click({}, cx);
  const copied = [];
  button(panel.render(), text.codexCopyRetry).click({}, { ...cx, write_to_clipboard: (value) => copied.push(value) });
  assert.deepEqual(copied, [text.codexRetryPrompt]);

  remote.state.work = "claimed";
  await refresh();
  assert.deepEqual(visible(), headers([...active.slice(0, -1), ...answered]));
  assert.equal(toggle().accessibility_label, "Answered (4)");
  assert.equal(cardHeader(remote), undefined);
  assert.equal(flat(panel.render()).includes(text.codexWake.busy), false);
  assert.equal(button(panel.render(), text.codexRetryWake), undefined);
  staleRetry.click({}, cx);
  while (jobs.length) await Promise.all(jobs.splice(0));
  assert.deepEqual(commands, [{ action: "retry-busy", on: "other", path: remote.path }]);

  element(panel.render(), "dec-tab-1").click({}, cx);
  assert.equal(toggle(), undefined);
  assert.deepEqual(visible(), headers([pending, details]));
  remote.contents = null;
  await refresh();
  assert.equal(toggle(), undefined);
  element(panel.render(), "dec-tab-all").click({}, cx);
  toggle().change(false, cx);
  assert.deepEqual(visible(), headers(active.slice(0, -1)));
  toggle().change(true, cx);
  assert.deepEqual(visible(), headers([...active.slice(0, -1), ...answered]));
  assert.ok(flat(panel.render()).includes(`Body of ${unclaimed.title}.`));
  unclaimed.state.work = "claimed";
  await refresh();
  assert.equal(cardHeader(unclaimed), undefined);
  assert.equal(toggle().accessibility_label, "Answered (3)");
  unclaimed.state = undefined; // Archived between reading the card and querying wake-states.
  await refresh();
  assert.equal(cardHeader(unclaimed), undefined);
  guardOffline = true;
  await refresh();
  assert.equal(cardHeader(unclaimed), undefined);
  unclaimed.contents = unclaimed.contents.replace("decision: Two", "decision: Three");
  await refresh();
  assert.ok(cardHeader(unclaimed));
});

test("a handwritten notification failure belongs to its card and clears on retry", async () => {
  const panel = new Decisions();
  panel.text = strings("en");
  const item = { key: "first", title: "Deploy?", path: "/repo/.decisions/a.md", requester: "t1", status: "decided" };
  Object.assign(runtime, { panes: () => [], spaces: () => [], hc: async () => ({ code: 1, stderr: "offline" }) });
  await panel.tell(item, "approved", "");
  assert.equal(panel.cardStatus(item, false), "Notification failed");
  assert.equal(panel.isAnswered(item), false);
  assert.equal(panel.cardStatus({ ...item, key: "second" }, false), "Decision saved");
  runtime.hc = async () => ({ code: 0 });
  await panel.tell(item, "approved", "");
  assert.equal(panel.cardStatus(item, false), "Delivered");
  assert.equal(panel.isAnswered(item), true);
});

test("WSL cards retain their distro for writes and notify only the verified Windows terminal", async () => {
  const path = "/repo with spaces/.decisions/card.md";
  const contents = '---\ntitle: Pick\nrequester: t16\noptions: ["Choice"]\n---\nReview.\n';
  const item = { ...parse(contents, path), key: "windows:Ubuntu:card", on: "win-4090", wsl: "Ubuntu",
    requester: "win-4090/t16" };
  const calls = [];
  const native = [];
  const focusedTerminals = [];
  let routed = true;
  let requester = true;
  Object.assign(runtime, {
    panes: () => [], spaces: () => [],
    readTextFile: () => { throw new Error("must not read a Linux path through Windows"); },
    writeTextFile: () => { throw new Error("must not write a Linux path through Windows"); },
    hc: async (args) => { native.push(args); return { code: 0 }; },
    run: (action, data) => { assert.equal(action, "agent.focus"); focusedTerminals.push(data.terminal); },
    exec: async (program, argv, options) => {
      assert.equal(program, "wsl.exe");
      assert.deepEqual(argv.slice(0, 6), ["--distribution", "Ubuntu", "--cd", "/repo with spaces/.decisions", "--exec", "python3"]);
      assert.deepEqual(options, { on: "win-4090" });
      assert.equal(argv[8], path);
      calls.push(argv.slice(9));
      return { code: 0, stdout: JSON.stringify({ text: contents, digest: "before" }) };
    },
  });
  const panel = new Decisions();
  panel.text = strings("en");
  panel.refresher = {
    verifyWsl: async (candidate, proof) => candidate.path === path && candidate.wsl === "Ubuntu"
      && candidate.on === item.on && routed && (!proof?.requester || requester && candidate.requester === item.requester),
  };

  routed = false;
  await assert.rejects(panel.record(item, "Choice", "note"), /could not verify this WSL project/);
  assert.deepEqual(calls, [[]]);
  routed = true;
  await assert.rejects(panel.record({ ...item, title: "Old question" }, "Choice", "note"), /decision changed/);
  assert.deepEqual(calls, [[], []]);
  await panel.record(item, "Choice", "$HOME\n第二行");
  assert.deepEqual(calls.slice(0, 3), [[], [], []]);
  assert.equal(calls[3][0], "before");
  assert.match(calls[3][1], /note: "\$HOME\\n第二行"/);

  requester = false;
  assert.match(await panel.tell(item, "Choice", "note"), /could not verify this WSL project/);
  assert.deepEqual(native, []);
  requester = true;
  assert.equal(await panel.tell(item, "Choice", "note"), null);
  assert.equal(native.length, 1);
  assert.deepEqual(native[0].slice(0, 2), ["send", "win-4090/t16"]);
  assert.ok(native[0][2].includes(path));

  let action;
  const cx = { notify() {}, spawn: (fn) => { action = fn(cx); } };
  panel.goToSession(item, cx);
  await action;
  panel.goToSession({ ...item, source: "codex", sessionId: "session-1" }, cx);
  await action;
  assert.deepEqual(focusedTerminals, [item.requester]);
  assert.equal(panel.message, panel.text.sessionNotLocated);
});

test("WSL Notify again rechecks the displayed card after verifying its requester", async () => {
  const path = "/repo/.decisions/card.md";
  const contents = "---\ntitle: Pick\nrequester: t16\nstatus: decided\ndecision: approved\n---\nReview.\n";
  const item = { ...parse(contents, path), key: "windows:Ubuntu:card", on: "win-4090", wsl: "Ubuntu",
    requester: "win-4090/t16", cardDigest: "ab".repeat(32) };
  let card = null;
  const calls = [];
  Object.assign(runtime, {
    panes: () => [], spaces: () => [],
    exec: async (program, argv, options) => {
      assert.equal(program, "wsl.exe");
      assert.equal(argv[1], "Ubuntu");
      assert.equal(argv[8], path);
      assert.equal(options.on, "win-4090");
      calls.push("read");
      return { code: 0, stdout: JSON.stringify(card) };
    },
    hc: async (args) => { calls.push(args.slice(0, 2)); return { code: 0 }; },
  });
  const panel = new Decisions();
  panel.text = strings("en");
  panel.refresher = { verifyWsl: async (_, { requester }) => { assert.equal(requester, true); calls.push("verified"); return true; } };
  let action;
  const cx = { notify() {}, spawn: (fn) => { action = fn(cx); } };
  const resend = async () => { panel.resend(item, cx); await action; };

  await resend();
  assert.match(panel.message, /file no longer exists/);
  card = { text: contents.replace("Review", "Amended"), digest: "ff".repeat(32) };
  await resend();
  assert.match(panel.message, /decision changed/);
  assert.deepEqual(calls, ["verified", "read", "verified", "read"]);
  card = { text: contents, digest: item.cardDigest };
  await resend();
  assert.deepEqual(calls.slice(4), ["verified", "read", ["send", item.requester]]);
});

test("Windows handwritten records edit the exact remote header and keep local compare-and-swap", async () => {
  const header = '---\r\ntitle: Review\r\nrequester: t3\r\nstatus: pending\r\noptions: ["Yes"]\r\n---\r\n';
  const original = header + "Original document.\r\n";
  const path = "C:/Temp/Checkout Name/.decisions/card.md";
  const item = { ...parse(original, path), path, on: "win-4090", requester: "win-4090/t3" };
  const note = 'Use "the quote"\n第二行 $HOME';
  const calls = [];
  let read = original;
  let disk = header + "Concurrent body edit.\r\n";
  Object.assign(runtime, {
    exec: () => { throw new Error("Windows handwritten writes must not use a shell"); },
    hc: async (args) => {
      calls.push(args);
      assert.deepEqual(args.slice(0, 6), ["file", "edit", "--on", "win-4090", path, `--old=${header}`]);
      assert.equal(args.length, 7);
      if (!disk.startsWith(header)) return { code: 1, stderr: "expected text missing" };
      disk = args[6].slice("--new=".length) + disk.slice(header.length);
      return { code: 0 };
    },
    readTextFile: async (file, options) => {
      assert.equal(file, path);
      assert.ok([null, "win-4090"].includes(options.on));
      return read;
    },
    writeTextFile: async (file, next, expected) => {
      calls.push([file, parse(next, file).note, expected]);
      throw new Error("local snapshot changed");
    },
  });
  const panel = new Decisions();
  panel.text = strings("en");
  await panel.record(item, "Yes", note);
  assert.equal(parse(disk, path).note, note);
  assert.ok(disk.endsWith("Concurrent body edit.\r\n"));

  const decided = disk;
  await assert.rejects(panel.record(item, "Yes", "Competing note"), /expected text missing/);
  assert.equal(disk, decided);
  assert.equal(calls.length, 2);

  read = original.replace("Review", "Rewrite");
  await assert.rejects(panel.record(item, "Yes", note), /decision changed/);
  assert.equal(calls.length, 2);

  read = original;
  await assert.rejects(panel.record({ ...item, on: null, requester: "t3" }, "Yes", note), /local snapshot changed/);
  assert.deepEqual(calls.slice(2), [[path, note, original]]);
});

const screen = (name) => readFileSync(new URL(`fixtures/${name}`, import.meta.url), "utf8");
const askCard = (fields) => parse([
  "---", `title: ${fields.question}`, "status: pending", "requester: t7", `options: ${JSON.stringify(fields.options)}`,
  "source: askuserquestion", `question: ${JSON.stringify(fields.question)}`, ...(fields.multi ? ["multi_select: true"] : []),
  "ask_id: toolu_1", `ask_index: ${fields.index}`, "ask_count: 3", "---", fields.question,
].join("\n"), `/repo/.decisions/ask-${fields.index}.md`);

// A session whose dialog screens come one after another; each press of keys moves to the next.
// `received` maps each question to the answer Claude gets on Submit: the session's hook then
// archives the batch to done/, which is how the panel learns the answers were taken.
function dialogSession(screens, { perRead = false, cards = panelCards, received = null, archivedAskId = "toolu_1" } = {}) {
  const pressed = [], written = [], sent = [];
  const files = new Map(cards.map((c) => [c.path, c.text]));
  const done = (path) => path.replace("/.decisions/", "/.decisions/done/");
  let shown = 0;
  Object.assign(runtime, {
    panes: () => [], spaces: () => [],
    hc: async (args) => {
      if (args[0] === "read") {
        const stdout = screens[Math.min(shown, screens.length - 1)];
        if (perRead) shown += 1;
        return { code: 0, stdout };
      }
      if (args[0] === "keys") {
        const onReview = screens[Math.min(shown, screens.length - 1)].includes("Review your answers");
        if (received && onReview && args.slice(2).join() === "1") {
          for (const c of cards) {
            files.delete(c.path);
            files.set(done(c.path), `${c.text.replace("status: pending", "status: decided").replace("ask_id: toolu_1", `ask_id: ${archivedAskId}`)}`
              .replace("---\n", `---\ndecision: ${JSON.stringify(received[c.item.question] ?? "")}\n`));
          }
        }
        pressed.push(args.slice(2)); if (!perRead) shown += 1; return { code: 0 };
      }
      if (args[0] === "send") sent.push(args.slice(2));
      return { code: 0 };
    },
    readTextFile: async (path) => files.get(path) ?? null,
    writeTextFile: async (path, text) => { written.push({ path, text }); },
  });
  const panel = new Decisions();
  panel.text = strings("en");
  panel.busy = new Set(); panel.notes = new Map(); panel.rejecting = new Set(); panel.toggled = new Set();
  panel.refresh = () => {};
  panel.projects = [{ items: cards.map((c) => c.item) }];
  const cx = { notify() {}, sleep: async () => {}, spawn(work) { this.done = work(cx); } };
  return { panel, pressed, written, sent, cx };
}

const panelCards = [
  { question: "Which colors do you want on the release page?", options: ["Red, dark", "Green", "Blue"], multi: true, index: 1 },
  { question: "Which size?", options: ["Small", "Large"], multi: false, index: 2 },
  { question: "Which pets?", options: ["Cat", "Dog", "Fish"], multi: true, index: 3 },
].map((fields) => {
  const item = askCard(fields);
  item.key = item.id;
  return { item, path: item.path, text: `---\ntitle: ${item.title}\nstatus: pending\nask_id: toolu_1\n---\n` };
});

test("a multi-select card toggles only what differs from the dialog, then moves on", async () => {
  const prechecked = screen("ask-multi-prechecked.txt");
  const toggled = prechecked.replace("[✔] Red, dark", "[ ] Red, dark").replace("[ ] Green", "[✔] Green").replace("[ ] Blue", "[✔] Blue");
  const { panel, pressed, written, cx } = dialogSession([prechecked, toggled, screen("ask-single-middle.txt")]);
  const [colors] = panelCards.map((c) => c.item);
  panel.decide(colors, "", cx);
  assert.equal(pressed.length, 0, "nothing is pressed before an option is ticked");
  assert.match(panel.message, /Tick at least one option/);
  panel.togglePick(colors, 1, cx);
  panel.togglePick(colors, 2, cx);
  panel.decide(colors, "", cx);
  await cx.done;
  assert.deepEqual(pressed, [["1", "2", "3"], ["right"]]);
  assert.match(written[0].text, /decision: "Green, Blue"/);
  assert.equal(panel.pickedOf(colors).size, 0, "the draft clears once answered");
});

test("a later card in a multi-select batch answers the question the dialog shows, without the in-order rule", async () => {
  const { panel, pressed, cx } = dialogSession([screen("ask-multi-last.txt"), screen("ask-multi-last.txt").replace("[ ] Dog", "[✔] Dog"),
    screen("ask-review.txt").replace("→ Cat", "→ Dog"), screen("ask-closed.txt")], { received: { "Which pets?": "Dog" } });
  const pets = panelCards[2].item;
  panel.togglePick(pets, 1, cx);
  panel.decide(pets, "", cx);
  await cx.done;
  assert.deepEqual(pressed, [["2"], ["right"], ["1"]]);
});

test("a dialog on another question gets no keys", async () => {
  const { panel, pressed, cx } = dialogSession([screen("ask-multi-first.txt")]);
  const size = panelCards[1].item;
  panel.decide(size, "Large", cx);
  await cx.done;
  assert.deepEqual(pressed, []);
  assert.match(panel.message, /dialog is on "Which colors do you want on the release page\?" now/);
});

test("a dialog still redrawing after the keys is read again, not answered again", async () => {
  const prechecked = screen("ask-multi-prechecked.txt");
  const halfway = prechecked.replace("[✔] Red, dark", "[ ] Red, dark");
  const toggled = halfway.replace("[ ] Green", "[✔] Green").replace("[ ] Blue", "[✔] Blue");
  const { panel, pressed, cx } = dialogSession([prechecked, halfway, halfway, toggled, screen("ask-single-middle.txt")], { perRead: true });
  const [colors] = panelCards.map((c) => c.item);
  panel.togglePick(colors, 1, cx);
  panel.togglePick(colors, 2, cx);
  panel.decide(colors, "", cx);
  await cx.done;
  assert.deepEqual(pressed, [["1", "2", "3"], ["right"]]);
});

test("one session takes one answer at a time, and ticks hold while it is sent", async () => {
  const { panel, pressed, cx } = dialogSession([screen("ask-multi-prechecked.txt")]);
  const [colors, size] = panelCards.map((c) => c.item);
  let release;
  cx.sleep = () => new Promise((resolve) => { release = resolve; });
  panel.togglePick(colors, 1, cx);
  panel.decide(colors, "", cx);
  const first = cx.done;
  await new Promise((resolve) => setImmediate(resolve));
  panel.decide(size, "Large", cx);
  panel.togglePick(colors, 2, cx);
  assert.deepEqual([...panel.pickedOf(colors)], [1]);
  assert.deepEqual(pressed, [["1", "2"]]);
  cx.sleep = async () => {};
  release();
  await first;
});

test("a batch of single-select questions keeps the number keys and the in-order rule", async () => {
  const cards = [1, 2].map((index) => {
    const item = askCard({ question: `Q${index}?`, options: ["A", "B"], multi: false, index });
    item.key = item.id;
    return { item, path: item.path, text: `---\ntitle: ${item.title}\nstatus: pending\nask_id: toolu_1\n---\n` };
  });
  const { panel, pressed, cx } = dialogSession(["no dialog is read for these"], { cards });
  panel.decide(cards[1].item, "B", cx);
  assert.match(panel.message, /answer "Q1\?" first/);
  assert.deepEqual(pressed, []);
  panel.decide(cards[0].item, "B", cx);
  await cx.done;
  assert.deepEqual(pressed, [["2"]]);
});

test("rejecting a multi-select card closes the dialog and says why", async () => {
  const { panel, pressed, sent, cx } = dialogSession([screen("ask-multi-prechecked.txt")]);
  const [colors] = panelCards.map((c) => c.item);
  panel.notes.set(colors.key, { value: () => "not now" });
  panel.decide(colors, "rejected", cx);
  await cx.done;
  assert.deepEqual(pressed, [["esc"]]);
  assert.match(sent[0][0], /I rejected .*Reason: not now/);
});

test("a stop is shown as itself and outlasts the refresh that follows", async () => {
  const { panel, pressed, cx } = dialogSession([screen("ask-multi-first.txt")]);
  const size = panelCards[1].item;
  panel.decide(size, "Large", cx);
  await cx.done;
  assert.deepEqual(pressed, []);
  assert.doesNotMatch(panel.message, /Could not record/);
  panel.refresher = { snapshot: () => ({ projects: [], warnings: [] }), loaded: true };
  panel.fixedRoots = [];
  panel.publish({ on: null, first: false }, cx);
  assert.match(panel.message, /dialog is on "Which colors/);
});

test("a dialog gone after Submit is not reported answered until Claude's answer is archived", async () => {
  const screens = [screen("ask-review.txt").replace("→ Cat", "→ Dog"), screen("ask-closed.txt")];
  const pets = panelCards[2].item;
  const unconfirmed = dialogSession(screens);
  unconfirmed.panel.togglePick(pets, 1, unconfirmed.cx);
  unconfirmed.panel.decide(pets, "", unconfirmed.cx);
  await unconfirmed.cx.done;
  assert.deepEqual(unconfirmed.pressed, [["1"]]);
  assert.match(unconfirmed.panel.message, /hasn't confirmed/);
  assert.equal(unconfirmed.panel.notifications.get(pets.key), undefined);
  const confirmed = dialogSession(screens, { received: { "Which pets?": "Dog" } });
  confirmed.panel.togglePick(pets, 1, confirmed.cx);
  confirmed.panel.decide(pets, "", confirmed.cx);
  await confirmed.cx.done;
  assert.deepEqual(confirmed.pressed, [["1"]]);
  assert.equal(confirmed.panel.notifications.get(pets.key), "confirmed");
});

test("a card that is no longer pending for its dialog gets no keys", async () => {
  const [colors] = panelCards.map((c) => c.item);
  const stale = dialogSession([screen("ask-multi-prechecked.txt")], {
    cards: [{ ...panelCards[0], text: panelCards[0].text.replace("ask_id: toolu_1", "ask_id: toolu_2") }],
  });
  stale.panel.togglePick(colors, 1, stale.cx);
  stale.panel.decide(colors, "", stale.cx);
  await stale.cx.done;
  assert.deepEqual(stale.pressed, []);
  assert.match(stale.panel.message, /no longer belongs/);
});

test("after Submit, a blank frame and the review again stay unconfirmed, with no key resent", async () => {
  const review = screen("ask-review.txt").replace("→ Cat", "→ Dog");
  const pets = panelCards[2].item;
  const { panel, pressed, written, cx } = dialogSession([review, "", review], { perRead: true });
  panel.togglePick(pets, 1, cx);
  panel.decide(pets, "", cx);
  await cx.done;
  assert.deepEqual(pressed, [["1"]]);
  assert.deepEqual(written, []);
  assert.deepEqual([...panel.pickedOf(pets)], [1]);
  assert.match(panel.message, /hasn't confirmed/);
});

test("an archived answer that differs from the ticks, or from another dialog, is not success", async () => {
  const screens = [screen("ask-review.txt").replace("→ Cat", "→ Dog"), screen("ask-closed.txt")];
  const pets = panelCards[2].item;
  const partial = dialogSession(screens, { received: { "Which pets?": "Cat" } });
  partial.panel.togglePick(pets, 1, partial.cx);
  partial.panel.decide(pets, "", partial.cx);
  await partial.cx.done;
  assert.deepEqual(partial.pressed, [["1"]]);
  assert.match(partial.panel.message, /didn't take the answer as expected/);
  const other = dialogSession(screens, { received: { "Which pets?": "Dog" }, archivedAskId: "toolu_9" });
  other.panel.togglePick(pets, 1, other.cx);
  other.panel.decide(pets, "", other.cx);
  await other.cx.done;
  assert.deepEqual(other.pressed, [["1"]]);
  assert.match(other.panel.message, /hasn't confirmed/);
});

test("an old card whose file was archived gets no keys, even on a review that reads the same", async () => {
  const pets = panelCards[2].item;
  const archived = dialogSession([screen("ask-review.txt").replace("→ Cat", "→ Dog")], { cards: [{ ...panelCards[2], text: null }] });
  archived.panel.togglePick(pets, 1, archived.cx);
  archived.panel.decide(pets, "", archived.cx);
  await archived.cx.done;
  assert.deepEqual(archived.pressed, []);
  assert.match(archived.panel.message, /no longer belongs/);
});
