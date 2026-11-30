import { test } from "node:test";
import { createHash } from "node:crypto";
import assert from "node:assert/strict";
import { Refresher } from "../mods/decisions/refresh.js";
import { placeKey, placesOf, newlyPending } from "../mods/decisions/places.js";
import { bySpace } from "../mods/decisions/groups.js";
import { strings } from "../mods/decisions/strings.js";

const decision = (title, status = "pending") => `---\ntitle: ${title}\nstatus: ${status}\nrequester: t1\n---\nBody\n`;
const digest = (text) => createHash("sha256").update(text).digest("hex");
const NOT_A_REPO = { code: 128, stdout: "", stderr: "fatal: not a git repository (or any of the parent directories): .git\n" };

// Panes, files and git repositories on this machine (null) and others, behind Herdr's I/O calls.
// Publishing does what the panel does with a read: merge, announce, count the badge.
class World {
  constructor(fixedRoots = null) {
    this.files = new Map(); this.repos = new Map(); this.panes = []; this.layouts = new Map();
    this.calls = []; this.rules = []; this.offline = new Set(); this.holds = new Map();
    this.terminals = new Map();
    this.announced = new Set(); this.toasts = []; this.publishes = []; this.waiters = [];
    this.refresher = new Refresher({
      exec: (...call) => this.exec(...call),
      readTextFile: (...call) => this.readTextFile(...call),
      panes: () => this.panes,
      machines: () => [{ name: null, layout: "ready" }, ...[...this.layouts].map(([name, layout]) => ({ name, layout }))],
      hc: async (args) => {
        assert.equal(args[0], "get");
        return this.terminals.get(args[1]);
      },
    }, fixedRoots);
  }

  refresh() { return this.refresher.refresh((change) => this.published(change)); }

  pane(on, cwd) {
    const n = this.panes.length + 1;
    this.panes.push({ pane: on ? `${on}/p${n}` : `p${n}`, terminal: on ? `${on}/t${n}` : `t${n}`, tab: "tab", name: null, cwd });
    if (on && !this.layouts.has(on)) this.layouts.set(on, "ready");
  }

  closePanes(on) { this.panes = this.panes.filter((p) => !p.pane.startsWith(`${on}/`)); }
  repo(on, root, ...folders) { for (const folder of [root, ...folders]) this.repos.set(placeKey(on, folder), root); }
  write(on, path, text) { if (text === null) this.files.delete(placeKey(on, path)); else this.files.set(placeKey(on, path), text); }

  hold(on) {
    let release;
    this.holds.set(on, new Promise((resolve) => { release = resolve; }));
    return () => { this.holds.delete(on); release(); };
  }

  async exec(command, args, options) {
    const on = options.on ?? null;
    this.calls.push({ command, args, options });
    if (this.holds.has(on)) await this.holds.get(on);
    if (this.offline.has(on)) throw new Error("machine unreachable");
    const ruled = this.rules.map((rule) => rule(command, args, options)).find((answer) => answer !== undefined);
    if (ruled instanceof Error) throw ruled;
    if (ruled) return ruled;
    if (command === "true") return { code: 0, stdout: "", stderr: "" };
    if (command === "git") {
      const root = this.repos.get(placeKey(on, options.cwd));
      return root ? { code: 0, stdout: `${root}\n`, stderr: "" } : NOT_A_REPO;
    }
    if (command === "find") {
      const prefix = `${placeKey(on, args[0])}/`;
      const inside = [...this.files.keys()].filter((key) => key.startsWith(prefix));
      if (!inside.length) return { code: 1, stdout: "", stderr: `find: ${args[0]}: No such file or directory\n` };
      const listed = inside.filter((key) => !key.slice(prefix.length).includes("/") && key.endsWith(".md"));
      return { code: 0, stdout: listed.map((key) => key.slice(on ? on.length + 1 : 0)).join("\n"), stderr: "" };
    }
    throw new Error(`unexpected exec ${command}`);
  }

  async readTextFile(path, options) {
    const on = options.on ?? null;
    this.calls.push({ command: "readTextFile", args: [path], options });
    if (this.holds.has(on)) await this.holds.get(on);
    if (this.offline.has(on)) throw new Error("machine unreachable");
    return this.files.get(placeKey(on, path)) ?? null;
  }

  published(change) {
    const { projects, warnings } = this.refresher.snapshot();
    const { fresh, announced } = newlyPending(this.announced, projects, new Set(change.first ? [change.on] : []));
    this.announced = announced;
    this.toasts.push(...fresh.map((item) => item.title));
    const view = { ...change, loaded: this.refresher.loaded, titles: projects.flatMap((p) => p.items.map((item) => item.title)), warnings, badge: announced.size };
    this.publishes.push(view);
    this.waiters = this.waiters.filter((waiter) => !(waiter.test(view) && (waiter.resolve(view), true)));
  }

  // The next publish that passes `test`; fails instead of hanging when none comes.
  next(test) {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error("no matching publish")), 500);
      this.waiters.push({ test, resolve: (view) => { clearTimeout(timer); resolve(view); } });
    });
  }

  get last() { return this.publishes.at(-1); }
  callsOn(on, command) { return this.calls.filter((c) => (c.options.on ?? null) === on && c.command === command); }
}

// This machine with /repo and decision "local", m5 with /srv and decision "remote".
const twoMachines = () => {
  const w = new World();
  w.pane(null, "/repo"); w.repo(null, "/repo"); w.write(null, "/repo/.decisions/a.md", decision("local"));
  w.pane("m5", "/srv"); w.repo("m5", "/srv"); w.write("m5", "/srv/.decisions/b.md", decision("remote"));
  return w;
};

test("a machine that is slow to answer holds up no update on this machine", async () => {
  const w = twoMachines();
  await w.refresh();
  const release = w.hold("m5");

  w.write(null, "/repo/.decisions/a.md", decision("local v1"));
  const v1 = w.next((view) => view.on === null);
  w.refresh();
  assert.deepEqual((await v1).titles, ["local v1", "remote"]);

  w.write(null, "/repo/.decisions/a.md", decision("local v2"));
  const v2 = w.next((view) => view.on === null);
  w.refresh();
  assert.deepEqual((await v2).titles, ["local v2", "remote"]);

  w.write("m5", "/srv/.decisions/b.md", decision("remote v1"));
  const remote = w.next((view) => view.on === "m5");
  release();
  assert.deepEqual((await remote).titles, ["local v2", "remote v1"]);
  await w.refresh();
  assert.deepEqual(w.last.titles, ["local v2", "remote v1"]);
});

test("overlapping refreshes publish through the callback that started each machine's reads", async () => {
  const w = twoMachines();
  const published = [];
  const refresh = (owner) => w.refresher.refresh((change) => {
    published.push([owner, change.on]);
    w.published(change);
  });
  const release = w.hold("m5");
  const local = w.next((view) => view.on === null);
  const first = refresh("first");
  try {
    await local;
    await refresh("second");
  } finally {
    release();
    await first;
  }

  assert.deepEqual(published, [
    ["first", null], ["second", null], ["first", "m5"], ["first", "m5"],
  ]);
});

const WIN = "win-4090";
const WIN_PATH = "C:\\Users\\rich\\repo";
const success = (stdout) => ({ code: 0, stdout, stderr: "" });

function windowsWorld({ native = false } = {}) {
  const w = new World();
  const distros = new Map();
  const wslPane = (distro, args = []) => {
    w.pane(WIN, WIN_PATH);
    const pane = w.panes.at(-1);
    const argv = ["C:\\Windows\\System32\\wsl.exe", "-d", distro, ...args];
    w.terminals.set(pane.terminal, success(JSON.stringify({
      address: pane.terminal, state: "live", foreground: { argv },
    })));
    return pane;
  };
  w.rules.push((command, args, options) => {
    if (options.on !== WIN) return;
    if (native && command === "powershell.exe") {
      assert.equal(options.cwd, WIN_PATH);
      return success("C:/Users/rich/repo/.decisions/card.md\r\n");
    }
    if (native && command !== "wsl.exe") return;
    assert.equal(command, "wsl.exe", "Windows paths must never reach a native probe or Git read");
    assert.ok(!("cwd" in options), "Linux cwd is an argument of wsl.exe");
    const wsl = args[1];
    const cwd = args[2] === "--cd" ? args[3] : undefined;
    const [linux, ...linuxArgs] = args.slice(args.indexOf("--exec") + 1);
    const distro = distros.get(wsl);
    assert.ok(distro, wsl);
    if (linux === "python3" && linuxArgs[2] === wsl) {
      const ids = JSON.parse(linuxArgs[3]);
      return success(JSON.stringify({ distro: wsl, folders: Object.fromEntries(
        ids.filter((id) => distro.folders.has(id)).map((id) => [id, distro.folders.get(id)]),
      ) }));
    }
    if (linux === "git") {
      const root = distro.roots.get(cwd);
      return root ? success(`${root}\n`) : NOT_A_REPO;
    }
    if (linux === "find") {
      return success([...distro.cards.keys()].filter((path) => path.startsWith(`${linuxArgs[0]}/`)).join("\n"));
    }
    const path = linuxArgs.find((arg) => arg.includes("/.decisions/") && arg.endsWith(".md"));
    if (linux === "python3" && path) {
      const text = distro.cards.get(path);
      return success(JSON.stringify(text === undefined ? null : { text, digest: digest(text) }));
    }
    throw new Error(`Unexpected WSL command: ${linux}`);
  });
  return { w, distros, wslPane };
}

test("WSL uses bound foreground cwd, preserves Linux RPC paths, and keys the same repo path by distro", async () => {
  const { w, distros, wslPane } = windowsWorld();
  const ubuntu = wslPane("Ubuntu", ["--cd", "/obsolete-launch-repo"]);
  const debian = wslPane("Debian");
  const card = "/repo/.decisions/card.md";
  const ubuntuFolders = new Map([["t1", "/repo/subdir"]]);
  distros.set("Ubuntu", {
    folders: ubuntuFolders, roots: new Map([["/repo/subdir", "/repo"]]), cards: new Map([[card, decision("Ubuntu")]]),
  });
  distros.set("Debian", {
    folders: new Map([["t2", "/repo"]]), roots: new Map([["/repo", "/repo"]]), cards: new Map([[card, decision("Debian")]]),
  });
  await w.refresh();
  const { projects } = w.refresher.snapshot();
  assert.deepEqual(projects.map((project) => [project.on, project.wsl, project.root, project.items[0].path]), [
    [WIN, "Ubuntu", placeKey(WIN, "/repo", "Ubuntu"), card],
    [WIN, "Debian", placeKey(WIN, "/repo", "Debian"), card],
  ]);
  assert.deepEqual(projects.map((project) => project.items[0].key),
    [placeKey(WIN, card, "Ubuntu"), placeKey(WIN, card, "Debian")]);
  assert.deepEqual(projects.map((project) => project.items[0].cardDigest), [digest(decision("Ubuntu")), digest(decision("Debian"))]);
  assert.deepEqual([w.refresher.rootForPane(ubuntu), w.refresher.rootForPane(debian)], projects.map((project) => project.root));
  const item = projects[0].items[0];
  assert.equal(await w.refresher.verifyWsl(item, { requester: true }), true);
  assert.equal(await w.refresher.verifyWsl({ ...item, requester: debian.terminal }, { requester: true }), false);
  ubuntuFolders.set("t1", "/not-a-repo");
  assert.equal(await w.refresher.verifyWsl(item), false);
  await w.refresh();
  assert.equal(w.refresher.rootForPane(ubuntu), null);
  assert.deepEqual(w.last.titles, ["Debian"]);
});

test("legacy and unverified Windows panes cannot open a guessed checkout", async () => {
  const { w, distros, wslPane } = windowsWorld();
  const missing = wslPane("Ubuntu", ["--cd", "/repo"]);
  const malformed = wslPane("Ubuntu");
  const unknown = wslPane("Ubuntu");
  const noLongerLive = wslPane("Ubuntu");
  w.terminals.set(malformed.terminal, success("<invalid JSON>"));
  w.terminals.set(unknown.terminal, success(JSON.stringify({
    address: unknown.terminal, state: "live", argv: ["wsl.exe", "-d", "Ubuntu"], foreground: { argv: ["powershell.exe"] },
  })));
  w.terminals.set(noLongerLive.terminal, success(JSON.stringify({
    address: noLongerLive.terminal, state: "finished", foreground: { argv: ["wsl.exe", "-d", "Ubuntu"] },
  })));
  distros.set("Ubuntu", { folders: new Map(), roots: new Map([["/repo", "/repo"]]), cards: new Map() });
  await w.refresh();
  assert.deepEqual(w.last.titles, []);
  assert.deepEqual(w.panes.map((pane) => w.refresher.rootForPane(pane)), [null, null, null, null]);
  assert.deepEqual(w.last.warnings.map(({ kind, terminal }) => [kind, terminal]).sort(), [
    ["wslUnbound", missing.terminal], ["wslUnbound", malformed.terminal], ["wslUnbound", unknown.terminal], ["wslUnbound", noLongerLive.terminal],
  ]);
  assert.equal(w.callsOn(WIN, "wsl.exe").length, 1, "only look for the one live WSL terminal binding");
});

test("verified native and WSL panes on the same Windows host show their own projects", async () => {
  const { w, distros, wslPane } = windowsWorld({ native: true });
  w.pane(WIN, WIN_PATH);
  const native = w.panes[0];
  w.terminals.set(native.terminal, success(JSON.stringify({
    address: native.terminal, state: "live", foreground: { argv: ["powershell.exe"] },
  })));
  w.repo(WIN, WIN_PATH);
  w.write(WIN, "C:/Users/rich/repo/.decisions/card.md", decision("PowerShell checkout"));
  const ubuntu = wslPane("Ubuntu");
  distros.set("Ubuntu", {
    folders: new Map([["t2", "/repo"]]), roots: new Map([["/repo", "/repo"]]),
    cards: new Map([["/repo/.decisions/card.md", decision("Ubuntu checkout")]]),
  });
  await w.refresh();
  assert.deepEqual(w.last.titles, ["PowerShell checkout", "Ubuntu checkout"]);
  assert.deepEqual([w.refresher.rootForPane(native), w.refresher.rootForPane(ubuntu)],
    [placeKey(WIN, WIN_PATH), placeKey(WIN, "/repo", "Ubuntu")]);
  assert.deepEqual(w.last.warnings, []);
});

test("the first load lasts until every machine it started with has answered once, even with a failure", async () => {
  const w = new World();
  w.pane(null, "/repo"); w.repo(null, "/repo");
  w.pane("m5", "/srv"); w.repo("m5", "/srv"); w.write("m5", "/srv/.decisions/b.md", decision("remote"));
  const release = w.hold("m5");
  w.offline.add("m5");

  const local = w.next((view) => view.on === null);
  const done = w.refresh();
  assert.deepEqual(await local, { on: null, first: true, loaded: false, titles: [], warnings: [], badge: 0 });

  release();
  await done;
  assert.equal(w.last.on, "m5");
  assert.equal(w.last.loaded, true);
});

test("projects keep the order of their first panes, across machines", async () => {
  const w = new World();
  w.pane("m5", "/srv"); w.repo("m5", "/srv"); w.write("m5", "/srv/.decisions/b.md", decision("remote"));
  w.pane(null, "/repo"); w.repo(null, "/repo"); w.write(null, "/repo/.decisions/a.md", decision("local"));
  w.pane("m5", "/web"); w.repo("m5", "/web"); w.write("m5", "/web/.decisions/c.md", decision("remote web"));
  await w.refresh();

  assert.deepEqual(w.last.titles, ["remote", "local", "remote web"]);
});

test("a project keeps its place by its other panes when its first pane closes", async () => {
  const w = new World();
  w.pane("m5", "/one/sub1"); w.pane("m5", "/one/sub2"); w.repo("m5", "/one", "/one/sub1", "/one/sub2");
  w.write("m5", "/one/.decisions/a.md", decision("one"));
  w.pane("m5", "/two"); w.repo("m5", "/two"); w.write("m5", "/two/.decisions/a.md", decision("two"));
  await w.refresh();
  const before = w.publishes.length;

  w.panes = w.panes.filter((p) => p.cwd !== "/one/sub1");
  const release = w.hold("m5");
  const local = w.next((view) => view.on === null);
  const done = w.refresh();
  await local;
  release();
  await done;

  const views = w.publishes.slice(before);
  assert.deepEqual(views.map((view) => view.on), [null, "m5"]);
  for (const view of views) assert.deepEqual(view.titles, ["one", "two"], `after ${view.on ?? "this machine"} published`);
});

test("a pane in a nested repository places only its own project, not the one around it", async () => {
  const w = new World();
  w.pane("m5", "/outer/inner"); w.repo("m5", "/outer/inner"); w.write("m5", "/outer/inner/.decisions/a.md", decision("inner"));
  w.pane("m5", "/other"); w.repo("m5", "/other"); w.write("m5", "/other/.decisions/a.md", decision("other"));
  w.pane("m5", "/outer"); w.repo("m5", "/outer"); w.write("m5", "/outer/.decisions/a.md", decision("outer"));
  await w.refresh();

  assert.deepEqual(w.last.titles, ["inner", "other", "outer"]);
});

test("projects with no pane open follow, in the order they were last shown", async () => {
  const w = new World();
  w.pane("m6", "/c"); w.repo("m6", "/c"); w.write("m6", "/c/.decisions/c.md", decision("c"));
  w.pane("m5", "/a"); w.repo("m5", "/a"); w.write("m5", "/a/.decisions/a.md", decision("a"));
  w.pane(null, "/b"); w.repo(null, "/b"); w.write(null, "/b/.decisions/b.md", decision("b"));
  await w.refresh();
  w.panes = [w.panes[1], w.panes[2], w.panes[0]];
  await w.refresh();
  assert.deepEqual(w.last.titles, ["a", "b", "c"]);

  w.closePanes("m5"); w.closePanes("m6");
  w.layouts.set("m5", "unavailable"); w.layouts.set("m6", "unavailable");
  await w.refresh();

  assert.deepEqual(w.last.titles, ["b", "a", "c"]);
});

test("reads on another machine time out after 5 s, and reads here keep exec's default", async () => {
  const w = twoMachines();
  await w.refresh();

  for (const command of ["true", "git", "find"]) {
    assert.ok(w.callsOn("m5", command).length, command);
    for (const call of w.callsOn("m5", command)) assert.equal(call.options.timeout, 5000, command);
  }
  for (const call of w.calls.filter((c) => !c.options.on && c.command !== "readTextFile")) assert.ok(!("timeout" in call.options), call.command);
  for (const call of w.calls.filter((c) => c.command === "readTextFile")) assert.deepEqual(Object.keys(call.options), ["on"]);
  assert.equal(w.callsOn(null, "true").length, 0);
});

test("one project read reconciles all remote wakes and drops a stale details state", async () => {
  const w = new World();
  const dir = "/repo/.decisions";
  const decided = `${dir}/codex-a.md`;
  const details = `${dir}/codex-b.md`;
  const card = (fields) => `---\nsource: codex\nsession_id: session\n${fields}\n---\nBody\n`;
  w.pane("m5", "/repo");
  w.repo("m5", "/repo");
  w.write("m5", decided, card("status: decided\ndecision: approved"));
  w.write("m5", details, card("status: pending\ndetails_request: current"));
  const state = { session_id: "session", wake: "confirmed", wake_id: "attempt" };
  w.rules.push((command, args) => command === "sh" && args[3] === "wake-states"
    ? { code: 0, stdout: JSON.stringify({
      [decided]: { ...state, kind: "decision", details_request: "" },
      [details]: { ...state, kind: "details", details_request: "older" },
    }) } : undefined);

  await w.refresh();
  const [call] = w.callsOn("m5", "sh");
  assert.equal(w.callsOn("m5", "sh").length, 1);
  assert.deepEqual(call.options, { on: "m5", cwd: dir, timeout: 5000 });
  const [{ items }] = w.refresher.snapshot().projects;
  assert.deepEqual(items.map((item) => item.wakeState?.wake), ["confirmed", undefined]);
});

test("a project that fails to read keeps its last read, and the machine's other projects update", async () => {
  const w = new World();
  w.pane("m5", "/srv/a"); w.repo("m5", "/srv/a"); w.write("m5", "/srv/a/.decisions/a.md", decision("a1"));
  w.pane("m5", "/srv/b"); w.repo("m5", "/srv/b"); w.write("m5", "/srv/b/.decisions/b.md", decision("b1"));
  await w.refresh();

  w.rules.push((command, args) => (command === "find" && args[0] === "/srv/a/.decisions" ? new Error("no such folder") : undefined));
  w.write("m5", "/srv/b/.decisions/c.md", decision("b2"));
  await w.refresh();

  assert.deepEqual(w.last.titles, ["a1", "b1", "b2"]);
  assert.deepEqual(w.last.warnings, [{ kind: "projectFailed", project: "a @m5", why: "no such folder" }]);
});

test("a machine whose probe is refused keeps every project's last read and says it can't be reached", async () => {
  const w = new World();
  w.pane("m5", "/srv/a"); w.repo("m5", "/srv/a"); w.write("m5", "/srv/a/.decisions/a.md", decision("a1"));
  w.pane("m5", "/srv/b"); w.repo("m5", "/srv/b"); w.write("m5", "/srv/b/.decisions/b.md", decision("b1"));
  await w.refresh();
  const before = w.calls.length;

  w.offline.add("m5");
  await w.refresh();

  assert.deepEqual(w.last.titles, ["a1", "b1"]);
  assert.deepEqual(w.last.warnings, [{ kind: "unreachable", machine: "m5", stale: true }]);
  assert.deepEqual(w.calls.slice(before).map((c) => c.command), ["true"]);
});

test("a probe that does not exit 0, as when it timed out, counts as unreachable", async () => {
  const w = twoMachines();
  await w.refresh();

  w.rules.push((command) => (command === "true" ? { code: 124, stdout: "", stderr: "timed out\n" } : undefined));
  await w.refresh();

  assert.deepEqual(w.last.titles, ["local", "remote"]);
  assert.deepEqual(w.last.warnings, [{ kind: "unreachable", machine: "m5", stale: true }]);
});

test("a machine Herdr lists as unavailable keeps its last read without being asked", async () => {
  const w = twoMachines();
  await w.refresh();
  const before = w.callsOn("m5", "true").length;

  w.layouts.set("m5", "unavailable");
  await w.refresh();

  assert.deepEqual(w.last.titles, ["local", "remote"]);
  assert.deepEqual(w.last.warnings, [{ kind: "unreachable", machine: "m5", stale: true }]);
  assert.equal(w.callsOn("m5", "true").length, before);
});

test("a machine never reached shows only the warning", async () => {
  const w = twoMachines();
  w.offline.add("m5");
  await w.refresh();

  assert.deepEqual(w.last.titles, ["local"]);
  assert.deepEqual(w.last.warnings, [{ kind: "unreachable", machine: "m5", stale: false }]);
  assert.deepEqual(w.toasts, []);
});

test("a confirmed empty read replaces the last one", async () => {
  const w = twoMachines();
  w.pane("m5", "/srv/two"); w.repo("m5", "/srv/two"); w.write("m5", "/srv/two/.decisions/c.md", decision("two"));
  await w.refresh();
  assert.equal(w.last.badge, 3);

  w.write("m5", "/srv/.decisions/b.md", null);
  w.write("m5", "/srv/two/.decisions/c.md", null);
  w.write("m5", "/srv/two/.decisions/done/c.md", decision("two", "decided"));
  await w.refresh();

  assert.deepEqual(w.last.titles, ["local"]);
  assert.deepEqual(w.last.warnings, []);
  assert.equal(w.last.badge, 1);
});

test("each machine's first read is silent, offline keeps the badge, and a reconnect replays nothing", async () => {
  const w = twoMachines();
  await w.refresh();
  assert.deepEqual(w.toasts, []);
  assert.equal(w.last.badge, 2);

  w.offline.add("m5");
  await w.refresh();
  assert.equal(w.last.badge, 2);

  w.offline.delete("m5");
  await w.refresh();
  assert.deepEqual(w.toasts, []);

  w.write("m5", "/srv/.decisions/c.md", decision("new on m5"));
  await w.refresh();
  await w.refresh();
  assert.deepEqual(w.toasts, ["new on m5"]);
  assert.equal(w.last.badge, 3);
});

test("a machine read empty and then unreachable says it shows that last read", async () => {
  const w = new World();
  w.pane("m5", "/srv"); w.repo("m5", "/srv");
  await w.refresh();
  assert.deepEqual(w.last.warnings, []);

  w.layouts.set("m5", "unavailable");
  await w.refresh();

  assert.deepEqual(w.last.warnings.map((x) => strings("en").unreachable(x.machine, x.stale)), ["Can't reach m5, showing the last read"]);
});

test("a machine whose every project failed to read has no baseline, and claims no last read", async () => {
  const w = new World();
  w.pane("m5", "/srv"); w.repo("m5", "/srv");
  let failing = true;
  w.rules.push((command) => (command === "find" && failing ? new Error("no such folder") : undefined));
  await w.refresh();

  w.offline.add("m5");
  await w.refresh();
  assert.deepEqual(w.last.warnings, [{ kind: "unreachable", machine: "m5", stale: false }]);

  w.offline.delete("m5"); failing = false;
  w.write("m5", "/srv/.decisions/a.md", decision("waiting"));
  await w.refresh();
  assert.deepEqual(w.last.titles, ["waiting"]);
  assert.deepEqual(w.toasts, []);
});

test("a machine first reached later joins silently, and its next decision notifies", async () => {
  const w = twoMachines();
  w.offline.add("m5");
  await w.refresh();
  w.offline.delete("m5");
  await w.refresh();
  assert.deepEqual(w.toasts, []);
  assert.deepEqual(w.last.titles, ["local", "remote"]);

  w.write("m5", "/srv/.decisions/c.md", decision("later"));
  await w.refresh();
  assert.deepEqual(w.toasts, ["later"]);
});

test("a machine whose panes are gone keeps its read while offline and drops it once ready", async () => {
  const w = twoMachines();
  await w.refresh();

  w.closePanes("m5");
  w.layouts.set("m5", "unavailable");
  await w.refresh();
  assert.deepEqual(w.last.titles, ["local", "remote"]);
  assert.deepEqual(w.last.warnings, [{ kind: "unreachable", machine: "m5", stale: true }]);

  w.layouts.set("m5", "ready");
  await w.refresh();
  assert.deepEqual(w.last.titles, ["local"]);
  assert.equal(w.last.badge, 1);
  assert.ok(!w.refresher.machines.has("m5"));
});

test("a git lookup that could not run is tried again, and cached once it answers", async () => {
  const w = new World();
  w.pane("m5", "/srv/app/sub"); w.repo("m5", "/srv/app", "/srv/app/sub"); w.write("m5", "/srv/app/.decisions/a.md", decision("at the root"));
  let refused = 1;
  w.rules.push((command) => (command === "git" && refused-- > 0 ? new Error("no such folder") : undefined));

  await w.refresh();
  assert.deepEqual(w.last.titles, []);
  await w.refresh();
  assert.deepEqual(w.last.titles, ["at the root"]);
  await w.refresh();
  assert.equal(w.callsOn("m5", "git").length, 2);
});

test("a folder git says is not a repository is its own root, and is not asked again", async () => {
  const w = new World();
  w.pane("m5", "/notes"); w.write("m5", "/notes/.decisions/n.md", decision("notes"));

  await w.refresh();
  await w.refresh();

  assert.deepEqual(w.last.titles, ["notes"]);
  assert.equal(w.callsOn("m5", "git").length, 1);
});

test("any other git error is not cached, and the next refresh finds the root", async () => {
  const w = new World();
  w.pane("m5", "/srv/app/sub"); w.repo("m5", "/srv/app", "/srv/app/sub"); w.write("m5", "/srv/app/.decisions/a.md", decision("at the root"));
  let failing = 1;
  w.rules.push((command) => (command === "git" && failing-- > 0 ? { code: 128, stdout: "", stderr: "fatal: detected dubious ownership in repository at '/srv/app'\n" } : undefined));

  await w.refresh();
  assert.deepEqual(w.last.titles, []);
  await w.refresh();

  assert.deepEqual(w.last.titles, ["at the root"]);
  assert.equal(w.refresher.roots.get("m5", "/srv/app/sub"), "/srv/app");
  assert.equal(w.callsOn("m5", "git").length, 2);
});

test("a read under an unconfirmed root never clears that project's cards", async () => {
  const w = new World();
  w.pane("m5", "/srv/x"); w.write("m5", "/srv/x/.decisions/x.md", decision("x1"));
  w.rules.push((command) => (command === "git" ? new Error("git timed out") : undefined));

  await w.refresh();
  assert.deepEqual(w.last.titles, ["x1"]);
  w.write("m5", "/srv/x/.decisions/x.md", null);
  await w.refresh();

  assert.deepEqual(w.last.titles, ["x1"]);
});

test("a read under an unconfirmed root only adds cards, so none drops out and comes back as new", async () => {
  const w = new World();
  w.pane("m5", "/srv"); w.repo("m5", "/srv");
  w.pane("m5", "/srv/x");
  w.rules.push((command, _args, options) => (command === "git" && options.cwd === "/srv/x" ? new Error("git timed out") : undefined));
  const badges = [];
  for (const files of [["a", "b"], ["b"], ["a", "b"]]) {
    for (const name of ["a", "b"]) w.write("m5", `/srv/x/.decisions/${name}.md`, files.includes(name) ? decision(name) : null);
    await w.refresh();
    badges.push(w.last.badge);
  }

  assert.deepEqual(badges, [2, 2, 2]);
  assert.deepEqual(w.last.titles, ["a", "b"]);
  assert.deepEqual(w.toasts, []);
});

test("a card added under an unconfirmed root takes its place in path order", async () => {
  const w = new World();
  w.pane("m5", "/srv/x"); w.write("m5", "/srv/x/.decisions/b.md", decision("b"));
  w.rules.push((command) => (command === "git" ? new Error("git timed out") : undefined));
  await w.refresh();

  w.write("m5", "/srv/x/.decisions/a.md", decision("a"));
  await w.refresh();

  assert.deepEqual(w.last.titles, ["a", "b"]);
});

test("fixed roots are read on this machine as they are, with no git and no other machine", async () => {
  const w = new World(["/fixed"]);
  w.pane("m5", "/srv"); w.write("m5", "/srv/.decisions/b.md", decision("remote"));
  w.write(null, "/fixed/.decisions/f.md", decision("fixed"));

  await w.refresh();

  assert.deepEqual(w.last.titles, ["fixed"]);
  assert.deepEqual(w.calls.map((c) => [c.command, c.options.on ?? null]), [["find", null], ["readTextFile", null]]);
});

test("fixed roots are not grouped into the space of a pane open on the same folder", async () => {
  const w = new World(["/fixed"]);
  w.pane(null, "/fixed");
  w.write(null, "/fixed/.decisions/f.md", "---\ntitle: fixed\nstatus: pending\nrequester: t9\n---\n");
  await w.refresh();

  const spaces = [{ id: "s1", name: "Space", tabs: [{ id: "tab", name: "tab", named: false }] }];
  const places = placesOf(spaces, w.panes, (on, folder) => w.refresher.rootOf(on, folder));
  const groups = bySpace(w.refresher.snapshot().projects, places);

  assert.deepEqual(groups.map((g) => [g.id, g.items.map((i) => i.title)]), [["project:/fixed", ["fixed"]]]);
});
