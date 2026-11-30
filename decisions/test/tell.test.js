import { test } from "node:test";
import assert from "node:assert/strict";
import { answerCodexQuestion, locateCodex, readCodexWakeStates, recordCodex, retryCodexWake, tellRequester } from "../mods/decisions/tell.js";
import { strings } from "../mods/decisions/strings.js";

const text = strings("en");
const SEND = { address: "m5/t3", label: "LightPlay · t3", message: "[decisions panel] done" };

const recording = (answer) => {
  const calls = [];
  const hc = async (args) => {
    calls.push(args);
    if (answer instanceof Error) throw answer;
    return answer;
  };
  return { hc, calls };
};

test("a delivered message resolves with nothing to show, sent to the full address", async () => {
  const { hc, calls } = recording({ code: 0, stdout: "", stderr: "" });

  assert.equal(await tellRequester(hc, SEND, text), null);
  assert.deepEqual(calls, [["send", "m5/t3", "[decisions panel] done"]]);
});

test("hc refusing names the session by its label and keeps hc's reason", async () => {
  const { hc, calls } = recording({ code: 1, stdout: "", stderr: "no such terminal: m5/t3\n" });
  const line = await tellRequester(hc, SEND, text);

  assert.equal(line, text.notifyFailed("LightPlay · t3", "no such terminal: m5/t3"));
  assert.ok(line.includes("LightPlay · t3") && line.includes("no such terminal: m5/t3"));
  assert.equal(calls[0][1], "m5/t3");
});

test("hc failing to run names the session by its label and keeps the error", async () => {
  const { hc, calls } = recording(new Error("machine m5 is unreachable"));
  const line = await tellRequester(hc, SEND, text);

  assert.ok(line.includes("LightPlay · t3"), line);
  assert.ok(line.includes("machine m5 is unreachable"), line);
  assert.ok(!line.includes("m5/t3"), line);
  assert.equal(calls[0][1], "m5/t3");
});

test("the panel records and requests a wake on the card's machine for its exact session", async () => {
  const item = { on: "m5", path: "/same repo/.decisions/codex-card.md", requester: "m5/t3", sessionId: "session-1", detailsRequest: "" };
  const calls = [];
  const exec = async (...args) => {
    calls.push(args);
    return { code: 0, stdout: '{"kind":"decision","wake":"unknown"}\n', stderr: "" };
  };
  const note = "Keep this exact.\n$(echo literal)";

  assert.deepEqual(await recordCodex(exec, item, "rejected", note), { kind: "decision", wake: "unknown" });
  const [[program, argv, options]] = calls;
  assert.equal(program, "sh");
  assert.deepEqual(JSON.parse(argv.at(-1)), {
    path: item.path, session_id: "session-1", decision: "rejected", note, details_request: "", wake: true,
  });
  assert.deepEqual(options, { on: "m5", cwd: "/same repo/.decisions" });
  assert.ok(!JSON.stringify(calls).includes("m5/t3"));
});

test("an older installed Codex helper still records a details request", async () => {
  const exec = async () => ({ code: 0, stdout: "details\n", stderr: "" });
  const item = { path: "/repo/.decisions/codex-card.md", sessionId: "session-1" };
  assert.deepEqual(await recordCodex(exec, item, "Explain the question and options", ""), { kind: "details" });
});

test("a structured choice goes to the app-server bridge on the card's machine", async () => {
  const item = {
    on: "m5", path: "/same repo/.decisions/question.md", requester: "m5/t3",
    sessionId: "session-1", structuredSocket: "/tmp/herdr-codex-example/codex.sock",
  };
  let call;
  const exec = async (...args) => {
    call = args;
    return { code: 0, stdout: "submitted\n", stderr: "" };
  };
  const choice = "Use `literal` $(text)";

  assert.equal(await answerCodexQuestion(exec, item, choice), "submitted");
  assert.equal(call[0], "sh");
  assert.match(call[1][1], /codex-structured\.py" answer "\$1"/);
  assert.deepEqual(JSON.parse(call[1].at(-1)), {
    endpoint: item.structuredSocket, path: item.path, session_id: "session-1", choice,
  });
  assert.deepEqual(call[2], { on: "m5", cwd: "/same repo/.decisions" });
  assert.ok(!JSON.stringify(call).includes(item.requester));
});

test("all Codex operations use the explicitly bound WSL distribution and fixed argv", async () => {
  const item = {
    on: "win-4090", wsl: "Ubuntu Work", path: "/repo with spaces/.decisions/codex-card.md",
    sessionId: "session-1", requester: "win-4090/t3", detailsRequest: "details-1",
    wakeState: { kind: "details", details_request: "details-1", wake_id: "wake-1" },
    structuredSocket: "/tmp/herdr-codex-example/codex.sock",
    cardDigest: "ab".repeat(32),
  };
  const choice = 'Use "literal" \\ $(text)';
  const note = "First line\n第二行 & $HOME";
  const calls = [];
  const exec = async (program, argv, options) => {
    assert.equal(program, "wsl.exe");
    assert.deepEqual(argv.slice(0, 7), ["--distribution", item.wsl, "--cd", "/repo with spaces/.decisions", "--exec", "sh", "-c"]);
    if (argv[9]?.startsWith("{")) assert.match(argv[7], /codex-structured\.py" answer-checked/);
    calls.push({ action: argv[9], payload: argv[10] && JSON.parse(argv[10]), options });
    return { code: 0, stdout: argv[9]?.startsWith("{") ? "submitted\n" : "null", stderr: "" };
  };

  await recordCodex(exec, item, choice, note);
  await retryCodexWake(exec, item);
  await retryCodexWake(exec, item, true);
  assert.equal(await locateCodex(exec, item), null);
  await readCodexWakeStates(exec, { on: item.on, wsl: item.wsl, cwd: "/repo with spaces/.decisions", timeout: 2000 });
  assert.equal(await answerCodexQuestion(exec, item, choice), "submitted");

  assert.deepEqual(calls.slice(0, 4), [
    { action: "record-checked", options: { on: item.on }, payload: { path: item.path, session_id: item.sessionId,
      decision: choice, note, details_request: item.detailsRequest, wake: true, expected_digest: item.cardDigest } },
    { action: "retry-wake", options: { on: item.on }, payload: { path: item.path, session_id: item.sessionId, ...item.wakeState } },
    { action: "retry-busy", options: { on: item.on }, payload: { path: item.path, session_id: item.sessionId, ...item.wakeState } },
    { action: "wake-states", options: { on: item.on, timeout: 2000 }, payload: undefined },
  ]);
  assert.deepEqual(JSON.parse(calls[4].action), { endpoint: item.structuredSocket, path: item.path, session_id: item.sessionId,
    choice, expected_digest: item.cardDigest });
  assert.deepEqual(calls[4].options, { on: item.on });
  await assert.rejects(recordCodex(exec, { ...item, wsl: "" }, choice, note), /verified WSL distribution/);
  await assert.rejects(recordCodex(exec, { ...item, cardDigest: undefined }, choice, note), /snapshot missing/);
  await assert.rejects(answerCodexQuestion(exec, { ...item, cardDigest: undefined }, choice), /snapshot missing/);
  assert.equal(calls.length, 5);
});
