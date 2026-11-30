// Herdr can identify the Windows foreground launcher. Its cwd does not follow a Linux shell's cd.
import { wslExec } from "./wsl.js";

export const isWindowsPath = (path) => /^[a-z]:[\\/]|^[\\/]{2}/i.test(path ?? "");

const executable = (argv) => typeof argv?.[0] === "string" ? argv[0].split(/[\\/]/).at(-1).toLowerCase() : "";

function launchDistro(argv) {
  let distro = null;
  for (let index = 1; index < argv.length; index++) {
    const option = argv[index];
    if (["--", "--exec", "-e"].includes(option) || !option.startsWith("-")) break;
    if (option === "--cd" || option === "--shell-type") {
      index++;
    } else if (option === "-d" || option === "--distribution") {
      if (distro !== null || typeof argv[index + 1] !== "string") return null;
      distro = argv[++index];
    } else {
      return null;
    }
  }
  return distro || null;
}

// The WSLENV binding follows the terminal into Linux. Read only the live foreground group leader's
// cwd and require a unique match so a second TTY carrying the same binding cannot choose a checkout.
const foregroundFolders = String.raw`
import json
import os
from pathlib import Path
import sys

distro = os.environ.get("WSL_DISTRO_NAME", "")
expected = {b"HC_TERMINAL_ID=" + value.encode(): value for value in json.loads(sys.argv[2])}
matches = {}
if distro.casefold() == sys.argv[1].casefold():
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            stat = (proc / "stat").read_text().rsplit(")", 1)[1].split()
            if stat[0] == "Z" or stat[4] == "0" or stat[2] != proc.name or stat[5] != proc.name:
                continue
            identifiers = expected.keys() & set((proc / "environ").read_bytes().split(b"\0"))
            if len(identifiers) != 1:
                continue
            terminal = expected[identifiers.pop()]
            cwd = os.readlink(proc / "cwd")
            matches.setdefault(terminal, []).append(cwd)
        except (OSError, ValueError, IndexError):
            continue
print(json.dumps({"distro": distro, "folders": {
    terminal: paths[0] for terminal, paths in matches.items()
    if len(paths) == 1 and paths[0].startswith("/") and Path(paths[0]).is_dir()
}}))
`;

/** Classify the host's panes and find the live Linux folder for each bound WSL pane. */
export async function discoverWslPanes(io, panes, { on, timeout }) {
  const launches = await Promise.all(panes.map(async (pane) => {
    if (!pane.terminal) return null;
    const unverified = { pane };
    try {
      const response = await io.hc(["get", pane.terminal, "--json"]);
      if (response.code !== 0) return unverified;
      const terminal = JSON.parse(response.stdout);
      if (terminal.address !== pane.terminal || terminal.state !== "live") return unverified;
      const program = executable(terminal.foreground?.argv);
      if (!program) return unverified;
      if (program !== "wsl.exe") return executable(terminal.argv) === "wsl.exe" ? unverified : { pane, native: true };
      const id = pane.terminal.split("/").at(-1);
      const wsl = /^t[0-9a-z]+$/.test(id) ? launchDistro(terminal.foreground.argv) : null;
      return { pane, id, wsl };
    } catch {
      return unverified;
    }
  }));
  const byDistro = new Map();
  const unresolved = [];
  const native = [];
  for (const launch of launches.filter(Boolean)) {
    if (launch.native) { native.push(launch.pane); continue; }
    if (!launch.wsl) { unresolved.push(launch.pane); continue; }
    const group = byDistro.get(launch.wsl) ?? [];
    group.push(launch);
    byDistro.set(launch.wsl, group);
  }
  const matches = new Map();
  await Promise.all([...byDistro].map(async ([wsl, group]) => {
    let proof;
    try {
      const result = await wslExec(io.exec, "python3",
        ["-c", foregroundFolders, wsl, JSON.stringify(group.map(({ id }) => id))],
        { on, wsl, timeout });
      if (result.code === 0) proof = JSON.parse(result.stdout);
    } catch { /* no Linux routing proof */ }
    for (const { pane, id } of group) {
      const cwd = proof?.folders?.[id];
      if (typeof proof?.distro === "string" && proof.distro.toLowerCase() === wsl.toLowerCase()
        && typeof cwd === "string" && cwd.startsWith("/") && !/[\u0000-\u001f]/u.test(cwd)) {
        matches.set(pane.pane, { terminal: pane.terminal, cwd, wsl: proof.distro });
      } else {
        unresolved.push(pane);
      }
    }
  }));
  return { matches, unresolved, native };
}
