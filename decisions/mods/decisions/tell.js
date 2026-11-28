// Telling the requesting session what was decided. `hc` is passed in, so this runs under `node --test`.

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

/** Record a reply on the card's machine for the Codex inbox to read by session ID. */
export async function recordCodex(exec, item, decision, note) {
  const reply = JSON.stringify({
    path: item.path, session_id: item.sessionId, decision, note, details_request: item.detailsRequest,
  });
  const result = await exec("sh", ["-c",
    'exec python3 "${CODEX_HOME:-$HOME/.codex}/hooks/decision-file-guard.py" record "$1"',
    "decisions", reply,
  ], { on: item.on ?? null, cwd: item.path.slice(0, item.path.lastIndexOf("/")) });
  if (result.code !== 0) throw new Error((result.stderr || result.stdout).trim());
  return result.stdout.trim();
}

/** Submit a native Codex choice through the launcher on the originating machine. */
export async function answerCodexQuestion(exec, item, choice) {
  const payload = JSON.stringify({
    endpoint: item.structuredSocket, path: item.path, session_id: item.sessionId, choice,
  });
  const result = await exec("sh", ["-c",
    'exec python3 "${CODEX_HOME:-$HOME/.codex}/hooks/codex-structured.py" answer "$1"',
    "decisions", payload,
  ], { on: item.on ?? null, cwd: item.path.slice(0, item.path.lastIndexOf("/")) });
  if (result.code !== 0) throw new Error((result.stderr || result.stdout).trim());
  return result.stdout.trim();
}
