import { execFile } from "node:child_process";
import { mkdtemp, mkdir, readFile, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { promisify } from "node:util";
import assert from "node:assert/strict";
import { parse, withMeta, decidedMeta } from "../mods/decisions/decision-file.js";
import { readWslCard, writeWslCard } from "../mods/decisions/wsl.js";

const run = promisify(execFile);

test("the WSL writer preserves the Linux body and refuses replaced, archived and linked cards", async (t) => {
  const folder = await mkdtemp(join(tmpdir(), "decision repo "));
  t.after(() => rm(folder, { recursive: true, force: true }));
  const cwd = join(folder, ".decisions");
  await mkdir(cwd);
  const item = { on: "windows", wsl: "Ubuntu", path: join(cwd, 'approval "test".md') };
  const calls = [];
  const exec = async (program, argv, options) => {
    calls.push(argv);
    assert.equal(program, "wsl.exe");
    assert.deepEqual(argv.slice(0, 6), ["--distribution", "Ubuntu", "--cd", cwd, "--exec", "python3"]);
    assert.equal(options.on, item.on);
    try {
      const result = await run("python3", argv.slice(6), { cwd });
      return { code: 0, ...result };
    } catch (error) {
      return { code: error.code, stdout: error.stdout, stderr: error.stderr };
    }
  };
  const body = "This text stays inside Linux.\r\n".repeat(4000);
  const initial = '---\r\ntitle: Review\r\nstatus: pending\r\n---\r\n' + body;
  await writeFile(item.path, initial);
  const first = await readWslCard(exec, item);
  assert.equal(first.text, initial);
  const note = 'Two lines, a literal "quote", $HOME and a \\.\n第二行';
  const next = withMeta(first.text, decidedMeta("approved", note, new Date(2026, 0, 1)));

  const changed = initial.replace("Review", "Other");
  await writeFile(item.path, changed);
  await assert.rejects(writeWslCard(exec, item, first, next), /decision changed/);
  assert.equal(await readFile(item.path, "utf8"), changed);
  await writeFile(item.path, initial);
  await writeWslCard(exec, item, first, next);
  const saved = await readFile(item.path, "utf8");
  assert.equal(saved, next);
  assert.equal(parse(saved, item.path).note, note);
  assert.ok(calls.every((argv) => argv.every((arg) => !arg.includes(body))));

  await rm(item.path);
  assert.equal(await readWslCard(exec, item), null);
  await assert.rejects(writeWslCard(exec, item, first, next));
  assert.equal(await readWslCard(exec, item), null);
  const other = join(folder, "other card.md");
  await writeFile(other, initial);
  await symlink(other, item.path);
  await assert.rejects(readWslCard(exec, item), /not a regular card/);
  await assert.rejects(writeWslCard(exec, item, first, next), /not a regular card/);
  assert.equal(await readFile(other, "utf8"), initial);
});

test("an archived WSL card is read only from .decisions/done", async (t) => {
  const folder = await mkdtemp(join(tmpdir(), "decision repo "));
  t.after(() => rm(folder, { recursive: true, force: true }));
  const done = join(folder, ".decisions", "done");
  await mkdir(done, { recursive: true });
  const card = "---\ntitle: Pick\nstatus: decided\ndecision: \"A\"\n---\n";
  await writeFile(join(done, "ask.md"), card);
  const exec = async (program, argv) => {
    assert.deepEqual(argv.slice(0, 4), ["--distribution", "Ubuntu", "--cd", done]);
    const result = await run("python3", argv.slice(6), { cwd: done });
    return { code: 0, ...result };
  };
  const item = { on: "windows", wsl: "Ubuntu", path: join(done, "ask.md") };
  assert.equal((await readWslCard(exec, item, { archived: true })).text, card);
  await assert.rejects(readWslCard(exec, item), /Expected a WSL decision card path/);
  await assert.rejects(readWslCard(exec, { ...item, path: join(folder, ".decisions", "ask.md") }, { archived: true }),
    /Expected a WSL decision card path/);
});
