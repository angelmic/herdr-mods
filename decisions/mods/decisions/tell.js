// Telling the requesting session what was decided. `hc` is passed in, so this runs under `node --test`.
import { wslExec } from "./wsl.js";

/**
 * Sends `message` to the session at `address` with `hc send`. Resolves with null when it went
 * through, else the line for the person, naming the session by `label` and keeping hc's reason.
 */
export async function tellRequester(hc, { address, label, message }, text) {
  try {
    const r = await hc(["send", address, message]);
    return r.code === 0 ? null : text.notifyFailed(label, (r.stderr || r.stdout).trim());
  } catch (e) { return text.notifyFailed(label, e); }
}

/** Record a reply and request a wake for the original session on the card's machine. */
export async function recordCodex(exec, item, decision, note) {
  const response = await codexGuard(exec, item.wsl === undefined ? "record" : "record-checked", cardOptions(item), {
    path: item.path, session_id: item.sessionId, decision, note, details_request: item.detailsRequest, wake: true,
    ...wslSnapshot(item),
  });
  if (response === "decision" || response === "details") return { kind: response };
  return JSON.parse(response);
}

export function canRetryCodexWake(state) {
  return ["saved", "failed"].includes(state?.wake)
    && !["claimed", "blocked"].includes(state.work) && state.reason !== "not_loaded";
}

export async function retryCodexWake(exec, item, auto = false) {
  const { kind, details_request, wake_id } = item.wakeState;
  const response = await codexGuard(exec, auto ? "retry-busy" : "retry-wake", cardOptions(item), {
    path: item.path, session_id: item.sessionId, kind, details_request, wake_id,
  });
  return JSON.parse(response);
}

export async function locateCodex(exec, item) {
  // Windows Herdr reports wsl.exe as foreground, so its terminal cannot be verified by the Linux helper.
  if (item.wsl !== undefined) return null;
  const route = JSON.parse(await codexGuard(exec, "locate-session", cardOptions(item), {
    session_id: item.sessionId,
  }));
  return /^t[0-9a-z]+$/.test(route?.terminal ?? "") && /^(verified|[0-9]+@[0-9]+)$/.test(route.binding) ? route : null;
}

export async function readCodexWakeStates(exec, options) {
  return JSON.parse(await codexGuard(exec, "wake-states", options));
}

const cardOptions = (item) => ({
  on: item.on ?? null, cwd: item.path.slice(0, item.path.lastIndexOf("/")),
  ...(item.wsl === undefined ? {} : { wsl: item.wsl }),
});

const run = (exec, command, args, options) => options.wsl === undefined
  ? exec(command, args, options) : wslExec(exec, command, args, options);

function wslSnapshot(item) {
  if (item.wsl === undefined) return {};
  if (typeof item.cardDigest !== "string" || !/^[a-f0-9]{64}$/.test(item.cardDigest)) {
    throw new Error("WSL decision snapshot missing. Refresh and review it again.");
  }
  return { expected_digest: item.cardDigest };
}

async function codexGuard(exec, action, options, data) {
  const args = data === undefined ? [] : [JSON.stringify(data)];
  const result = await run(exec, "sh", ["-c",
    'exec python3 "${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py" "$@"',
    "decisions", action, ...args,
  ], options);
  if (result.code !== 0) throw new Error((result.stderr || result.stdout).trim());
  return result.stdout.trim();
}

/** Submit a native Codex choice through the launcher on the originating machine. */
export async function answerCodexQuestion(exec, item, choice) {
  const payload = JSON.stringify({
    endpoint: item.structuredSocket, path: item.path, session_id: item.sessionId, choice,
    ...wslSnapshot(item),
  });
  const action = item.wsl === undefined ? "answer" : "answer-checked";
  const result = await run(exec, "sh", ["-c",
    `exec python3 "\${CODEX_HOME:-$HOME/.codex}/hooks/codex-structured.py" ${action} "$1"`,
    "decisions", payload,
  ], cardOptions(item));
  if (result.code !== 0) throw new Error((result.stderr || result.stdout).trim());
  return result.stdout.trim();
}
