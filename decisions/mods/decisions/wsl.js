/** Send argv through the Windows host to one explicitly named WSL distribution. */
export function wslExec(exec, command, args, { wsl, cwd, ...options }) {
  if (typeof wsl !== "string" || !wsl.trim() || /^[\s-]|[\u0000-\u001f]/u.test(wsl)) {
    throw new Error("Expected a verified WSL distribution.");
  }
  if (cwd !== undefined && (typeof cwd !== "string" || !cwd.startsWith("/") || /[\u0000-\u001f]/u.test(cwd))) {
    throw new Error("Expected an absolute Linux working directory.");
  }
  return exec("wsl.exe", ["--distribution", wsl, ...(cwd === undefined ? [] : ["--cd", cwd]), "--exec", command, ...args], options);
}

const READ_CARD = `import hashlib, json, os, stat, sys
from pathlib import Path

path = Path(sys.argv[1])
try:
    if path.parent.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
        raise SystemExit("The WSL decision is not a regular card.")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as card:
        text = card.read(1048577)
except FileNotFoundError:
    print("null")
else:
    if len(text) > 1048576:
        raise SystemExit("The WSL decision exceeds the card size limit.")
    print(json.dumps({"text": text.decode("utf-8"), "digest": hashlib.sha256(text).hexdigest()}))
`;

const UPDATE_CARD = `import fcntl, hashlib, os, re, stat, sys, tempfile
from pathlib import Path

path = Path(sys.argv[1])
expected, header = sys.argv[2:]
folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
try:
    fcntl.flock(folder, fcntl.LOCK_EX)
    original = path.lstat()
    if not stat.S_ISREG(original.st_mode):
        raise SystemExit("The WSL decision is not a regular card.")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as card:
        before = card.read(1048577)
    frontmatter = re.match(br"---\\r?\\n[\\s\\S]*?\\r?\\n---\\r?\\n?", before)
    if len(before) > 1048576 or hashlib.sha256(before).hexdigest() != expected or not frontmatter:
        raise SystemExit("The WSL decision changed. Refresh and try again.")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as draft:
        temporary = Path(draft.name)
        try:
            os.fchmod(draft.fileno(), stat.S_IMODE(original.st_mode))
            draft.write(header.encode("utf-8") + before[frontmatter.end():])
            draft.close()
            latest = path.lstat()
            if not os.path.samestat(latest, original) or latest.st_ctime_ns != original.st_ctime_ns:
                raise SystemExit("The WSL decision changed. Refresh and try again.")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
finally:
    os.close(folder)
`;

// `archived` reads a card the session's hook moved to .decisions/done/; writes stay in .decisions/.
async function runCard(exec, { on, wsl, path }, script, args, { timeout, archived = false } = {}) {
  const cwd = path.slice(0, path.lastIndexOf("/"));
  if (!cwd.endsWith(archived ? "/.decisions/done" : "/.decisions") || !path.endsWith(".md") || /(?:^|\/)\.{1,2}(?:\/|$)|[\u0000-\u001f]/u.test(path)) {
    throw new Error("Expected a WSL decision card path.");
  }
  const result = await wslExec(exec, "python3", ["-c", script, path, ...args], {
    on: on ?? null, wsl, cwd, ...(timeout === undefined ? {} : { timeout }),
  });
  if (result.code !== 0) throw new Error((result.stderr || result.stdout).trim());
  return result.stdout;
}

export async function readWslCard(exec, item, options) {
  return JSON.parse(await runCard(exec, item, READ_CARD, [], options));
}

export async function writeWslCard(exec, item, snapshot, next) {
  const end = next.indexOf("\n---\n", 4);
  if (end < 0) throw new Error("Expected decision frontmatter.");
  // WSL command lines have a Windows size limit. Keep the card body inside Linux.
  await runCard(exec, item, UPDATE_CARD, [snapshot.digest, next.slice(0, end + 5)]);
}
