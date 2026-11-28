import { registerHooks } from "node:module";
import { test } from "node:test";
import assert from "node:assert/strict";
import { strings } from "../mods/decisions/strings.js";

const fixture = Symbol.for("decisions.panel.test");
const runtimeImports = {
  "gpui-kit": "export class View {}",
  "gpui-base": `
    export const TextView = { markdown: (_, text) => runtime.div().child(text) };
    export const Scrollbar = { vertical: () => runtime.div() };
    export const InputState = {}, Input = {};
  `,
  herdr: "",
};
const runtimeFunctions = {
  "gpui-kit": ["div"],
  "gpui-base": ["v_flex", "h_flex"],
  herdr: ["panes", "spaces", "machines", "focused", "props", "layout", "exec", "hc",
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
        if (key === "child") node.nodes.push(args[0]);
        if (key === "children") node.nodes.push(...args[0]);
        if (key === "when" && args[0]) args[1](builder);
        if (key === "id") node.elementId = args[0];
        if (key === "on_click") node.click = args[0];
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

const runtime = {};
globalThis[fixture] = runtime;
const { default: Decisions } = await import("../mods/decisions/main.js");
hook.deregister();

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
    let contents = card(), state;
    const calls = [], jobs = [];
    const ok = (stdout = "") => ({ code: 0, stdout, stderr: "" });
    Object.assign(runtime, {
      div: uiElement, h_flex: uiElement, v_flex: uiElement,
      panes: () => [{ pane: on ? `${on}/p1` : "p1", cwd: "/repo" }],
      spaces: () => [], machines: () => on ? [{ name: on, layout: "ready" }] : [],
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
        if (command === "find") return options.on === on ? ok(path) : { code: 1, stderr: "No such file or directory" };
        const action = args[3];
        assert.equal(command, "sh");
        assert.equal(options.on, on);
        assert.equal(options.cwd, dir);
        calls.push(action);
        if (action === "wake-states") return ok(JSON.stringify({ [path]: state }));
        const data = JSON.parse(args[4]);
        assert.equal(data.path, path);
        assert.equal(data.session_id, session);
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
    button(panel, selected).click({}, cx);
    await settle();
    assert.ok(flat(panel.render()).includes(details ? text.codexDetailsQueued : text.codexQueued));
    assert.ok(flat(panel.render()).includes(text.codexWake.failed));
    assert.equal(button(panel, selected), undefined, "the saved reply leaves the card collapsed");

    const restarted = await start();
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
    assert.ok(flat(restarted.render()).includes(text.codexWake.confirmed));
    assert.equal(button(restarted, text.codexRetryWake), undefined);
  });
}
