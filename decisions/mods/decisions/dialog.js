// Claude Code's AskUserQuestion dialog as `hc read` prints it, and the keys that answer one
// question in it. Pure functions with no Herdr imports, so they run under `node --test`.
//
// The dialog shows one question per tab. On a multi-select question a number key toggles that
// option and "right" moves on; on a single-select one a number key picks and moves on. After the
// last question comes a review page whose "1" submits every answer. The extra "Type something"
// row takes typed text: a number key pressed while the cursor is on it becomes its text.

const TAB_BAR = /^\s*←.*→\s*$/;
const RULE = /^\s*[─━]{3,}/;
const OPTION = /^\s{0,4}([❯›>]\s*)?(\d+)\.\s+(?:\[([ ✔✓xX×])\]\s+)?(.*?)\s*$/;
const REVIEW = "Review your answers";
// Claude Code 2.1.334 draws a rule before every row of a question: "│ " on its page, " │ " on the review.
const RULED = /^\s*│ ?/;

const spaced = (text) => String(text ?? "").replace(/\s+/g, " ").trim();
const unruled = (line) => line.replace(RULED, "").trim();

// Whether lines wrapped from `text` read back as it: each break may have taken one space or none
// (a wrap inside CJK text), and every other space must match.
function wrapsTo(lines, text) {
  const whole = spaced(text);
  let at = 0;
  for (const [i, line] of lines.map(spaced).filter(Boolean).entries()) {
    if (i > 0 && whole[at] === " ") at += 1;
    if (!whole.startsWith(line, at)) return false;
    at += line.length;
  }
  return at === whole.length;
}

/** The answer text Claude reports for these labels: joined by ", ", a label with a comma quoted. */
export function answerText(labels) {
  return labels.map((label) => (label.includes(",") ? `"${label}"` : label)).join(", ");
}

// Every order of the labels: the review lists ticks in the order they were made.
function orders(labels) {
  if (labels.length < 2) return [labels];
  return labels.flatMap((label, i) => orders(labels.filter((_, j) => j !== i)).map((rest) => [label, ...rest]));
}

/**
 * Whether an answer text, as Claude reports or reviews it, is these options ticked in any order and
 * no other set of the card's options: wrapped rows can read alike ("Ice" "cream" fits both
 * "Ice cream" and "Icecream"), and an answer that fits two sets proves neither.
 */
export function isAnswer(item, picked, lines) {
  const fits = (set) => orders(set.map((i) => item.options[i])).some((order) => wrapsTo(lines, answerText(order)));
  const want = [...picked].sort((a, b) => a - b).join();
  // AskUserQuestion offers at most 4 options; past 6 the sets get too many to list, so ask for one row.
  if (item.options.length > 6) return lines.length === 1 && fits(picked);
  const sets = [];
  for (let mask = 1; mask < 1 << item.options.length; mask++) {
    const set = item.options.map((_, i) => i).filter((i) => mask & (1 << i));
    if (fits(set)) sets.push(set.join());
  }
  return sets.length === 1 && sets[0] === want;
}

/**
 * What the dialog at the bottom of a terminal shows: `{ page: "question", tabs, question, lines,
 * multi, cursor, options: [{ label, checked }] }`, `{ page: "review", tabs, answers: [{ question,
 * lines, answer }] }` (lines keep each wrapped row), or null when no dialog is open at the bottom
 * of the screen. `tabs` counts the questions in the tab bar.
 */
export function readDialog(screen) {
  const lines = String(screen ?? "").replace(/\r/g, "").split("\n");
  let end = lines.length;
  while (end > 0 && !lines[end - 1].trim()) end--;
  let bar = end - 1;
  while (bar >= 0 && !TAB_BAR.test(lines[bar])) bar--;
  if (bar < 0) return null;
  const body = lines.slice(bar + 1, end);
  const tabs = (lines[bar].match(/[☐☒]/g) ?? []).length;
  if (body.some((line) => line.trim() === REVIEW)) return readReview(body, tabs);
  // One rule separates the options from "Chat about this" and the key hints, which end the
  // screen and wrap in a narrow pane. A second rule means the tab bar belongs to an older dialog.
  const rules = body.filter((line) => RULE.test(line)).length;
  const after = body.slice(body.findIndex((line) => RULE.test(line)) + 1).filter((line) => line.trim());
  const footer = lines.slice(Math.max(bar + 1, end - 2), end).join(" ").replace(/\s+/g, " ");
  const open = rules === 1 && after.length <= 3 && /cancel\s*$/.test(lines[end - 1]) && footer.includes("Esc to cancel");
  return open ? readQuestion(body.slice(0, body.findIndex((line) => RULE.test(line))), tabs) : null;
}

// The options are the last run numbered from 1, so a numbered list inside the question stays text.
function readQuestion(lines, tabs) {
  const marks = lines.map((line) => OPTION.exec(line));
  let start = marks.length - 1;
  while (start >= 0 && marks[start]?.[2] !== "1") start--;
  if (start < 0) return null;
  const options = [];
  let multi = false, cursor = -1;
  for (const m of marks.slice(start)) {
    if (!m || Number(m[2]) !== options.length + 1) continue;
    if (m[1]) cursor = options.length;
    if (m[3] !== undefined) multi = true;
    options.push({ label: m[4], checked: m[3] !== undefined && m[3] !== " " });
  }
  const rows = lines.slice(0, start).map(unruled).filter(Boolean);
  return { page: "question", tabs, question: rows.join(" "), lines: rows, multi, cursor, options };
}

function readReview(body, tabs) {
  const answers = [];
  let field = null, submit = false;
  const start = body.findIndex((l) => l.trim() === REVIEW) + 1;
  for (const [at, line] of body.slice(start).entries()) {
    const text = unruled(line);
    const option = OPTION.exec(line);
    if (option) {
      if (option[2] === "1" && option[4] === "Submit answers") submit = true;
      if (option[4] !== "Cancel") continue;
      if (!submit || !answers.length || start + at !== body.length - 1) return null;
      return { page: "review", tabs, answers: answers.map((a) => ({ question: a.question.join(" "), lines: a.question, answer: a.answer })) };
    }
    if (text.startsWith("● ")) { answers.push({ question: [text.slice(2).trim()], answer: [] }); field = "question"; }
    else if (text.startsWith("→ ") && answers.length) { answers.at(-1).answer = [text.slice(2).trim()]; field = "answer"; }
    else if (text && field) answers.at(-1)[field].push(text);
  }
  return null;
}

// The card's question in this dialog: as many tabs as the card's batch has questions, the same
// question text, and the same options plus the one "Type something" row.
function isThisQuestion(item, dialog) {
  return dialog.page === "question" && dialog.tabs === item.askCount && wrapsTo(dialog.lines, item.question)
    && dialog.options.length === item.options.length + 1
    && item.options.every((label, i) => spaced(dialog.options[i].label) === spaced(label));
}

/**
 * The next keys that answer `item` with the options at `picked` (positions in item.options),
 * judged from what the dialog shows now. `progress` says what earlier steps did. Returns
 * `{ keys, toggled | acted | submits }`, `{ done: true }`, `{ closed: true }` once the dialog is gone
 * after Submit, or `{ stop, shown? }`: "unreadable" when
 * no dialog shows, "elsewhere" when it shows another question, "custom" when its "Type something"
 * row is in use, "mismatch" when it didn't take the keys as expected. A stop means no more keys:
 * the person answers in the terminal.
 */
export function dialogStep(item, picked, dialog, progress = {}) {
  const last = item.askIndex === item.askCount;
  // A dialog gone after Submit is not yet proof Claude took the answers: the caller confirms it.
  if (progress.submitted) return dialog ? { stop: "mismatch" } : { closed: true };
  if (!dialog) return { stop: progress.acted ? "mismatch" : "unreadable" };
  if (dialog.page === "review") {
    if (!last) return progress.acted ? { done: true } : { stop: "elsewhere", shown: "" };
    if (dialog.tabs !== item.askCount) return { stop: progress.acted ? "mismatch" : "elsewhere", shown: "" };
    // The review lists every question in order; take the card's own row, not one that reads alike.
    const mine = dialog.answers.length === item.askCount ? dialog.answers[item.askIndex - 1] : null;
    const ok = mine && wrapsTo(mine.lines, item.question) && isAnswer(item, picked, mine.answer);
    return ok ? { keys: ["1"], submits: true } : { stop: "mismatch" };
  }
  if (!isThisQuestion(item, dialog)) {
    if (progress.acted) return last ? { stop: "mismatch" } : { done: true };
    return { stop: "elsewhere", shown: dialog.question };
  }
  if (progress.acted) return { stop: "mismatch" };
  const extra = dialog.options.slice(item.options.length);
  if (dialog.cursor >= item.options.length || extra.some((o) => o.checked)) return { stop: "custom" };
  if (!item.multiSelect) return { keys: [String(picked[0] + 1)], acted: true };
  if (!dialog.multi) return { stop: "mismatch" };
  const toggles = item.options.map((_, i) => i).filter((i) => dialog.options[i].checked !== picked.includes(i));
  if (!toggles.length) return { keys: ["right"], acted: true };
  return progress.toggled ? { stop: "mismatch" } : { keys: toggles.map((i) => String(i + 1)), toggled: true };
}
