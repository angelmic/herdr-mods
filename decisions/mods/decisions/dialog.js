// Claude Code's AskUserQuestion dialog as `hc read` prints it, and the keys that answer one
// question in it. Pure functions with no Herdr imports, so they run under `node --test`.
//
// The dialog shows one question per tab. On a multi-select question a number key toggles that
// option and "right" moves on; on a single-select one a number key picks and moves on. After the
// last question comes a review page whose "1" submits every answer.

const TAB_BAR = /^\s*←.*→\s*$/;
const RULE = /^\s*[─━]{3,}/;
const OPTION = /^\s{0,4}(?:[❯›>]\s*)?(\d+)\.\s+(?:\[(.)\]\s+)?(.*?)\s*$/;
const REVIEW = "Review your answers";

const squash = (text) => String(text ?? "").replace(/\s+/g, "");

/** The answer text Claude reports for these labels: joined by ", ", a label with a comma quoted. */
export function answerText(labels) {
  return labels.map((label) => (label.includes(",") ? `"${label}"` : label)).join(", ");
}

/**
 * What the dialog at the bottom of a terminal shows: `{ page: "question", question, multi,
 * options: [{ label, checked }] }`, `{ page: "review", answers: [{ question, answer }] }`, or null
 * when no dialog is open.
 */
export function readDialog(screen) {
  const lines = String(screen ?? "").replace(/\r/g, "").split("\n");
  let end = lines.length;
  while (end > 0 && !lines[end - 1].trim()) end--;
  let bar = end - 1;
  while (bar >= 0 && !TAB_BAR.test(lines[bar])) bar--;
  if (bar < 0) return null;
  const body = lines.slice(bar + 1, end);
  if (body.some((line) => line.trim() === REVIEW)) return readReview(body);
  // The key hints end the screen while a question is open; a narrow pane wraps them.
  const footer = lines.slice(Math.max(bar + 1, end - 2), end).join(" ").replace(/\s+/g, " ");
  return /cancel\s*$/.test(lines[end - 1]) && footer.includes("Esc to cancel") ? readQuestion(body) : null;
}

function readQuestion(body) {
  const question = [], options = [];
  let multi = false;
  for (const line of body) {
    if (RULE.test(line)) break;
    const match = OPTION.exec(line);
    if (match && Number(match[1]) === options.length + 1) {
      if (match[2] !== undefined) multi = true;
      options.push({ label: match[3], checked: match[2] !== undefined && match[2] !== " " });
    } else if (!options.length && line.trim()) question.push(line.trim());
  }
  return options.length ? { page: "question", question: question.join(" "), multi, options } : null;
}

function readReview(body) {
  const answers = [];
  let field = null;
  const start = body.findIndex((l) => l.trim() === REVIEW) + 1;
  for (const [at, line] of body.slice(start).entries()) {
    const text = line.trim();
    if (OPTION.test(line)) {
      if (!/^\d+\.\s+Cancel$/.test(text.replace(/^[❯›>]\s*/, ""))) continue;
      return answers.length && start + at === body.length - 1 ? { page: "review", answers } : null;
    }
    if (text.startsWith("● ")) { answers.push({ question: text.slice(2).trim(), answer: "" }); field = "question"; }
    else if (text.startsWith("→ ") && answers.length) { answers.at(-1).answer = text.slice(2).trim(); field = "answer"; }
    else if (text && field) answers.at(-1)[field] += ` ${text}`;
  }
  return null;
}

function isThisQuestion(item, dialog) {
  return dialog.page === "question" && squash(dialog.question) === squash(item.question)
    && item.options.every((label, i) => dialog.options[i] && squash(dialog.options[i].label)
      && squash(label).startsWith(squash(dialog.options[i].label)));
}

/**
 * The next keys that answer `item` with the options at `picked` (positions in item.options),
 * judged from what the dialog shows now. `progress` says what earlier steps did. Returns
 * `{ keys, toggled | acted | submits }`, `{ done: true }`, or `{ stop, shown? }`: "unreadable" when
 * no dialog shows, "elsewhere" when it shows another question, "mismatch" when it didn't take the
 * keys as expected. A stop means no more keys: the person answers in the terminal.
 */
export function dialogStep(item, picked, dialog, progress = {}) {
  const last = item.askIndex === item.askCount;
  if (progress.submitted) return dialog ? { stop: "mismatch" } : { done: true };
  if (!dialog) return { stop: progress.acted ? "mismatch" : "unreadable" };
  if (dialog.page === "review") {
    if (!last) return progress.acted ? { done: true } : { stop: "elsewhere", shown: "" };
    const mine = dialog.answers.find((a) => squash(a.question) === squash(item.question));
    const expected = answerText(picked.map((i) => item.options[i]));
    return mine && squash(mine.answer) === squash(expected) ? { keys: ["1"], submits: true } : { stop: "mismatch" };
  }
  if (!isThisQuestion(item, dialog)) {
    if (progress.acted) return last ? { stop: "mismatch" } : { done: true };
    return { stop: "elsewhere", shown: dialog.question };
  }
  if (progress.acted) return { stop: "mismatch" };
  if (!item.multiSelect) return { keys: [String(picked[0] + 1)], acted: true };
  if (!dialog.multi) return { stop: "mismatch" };
  const toggles = item.options.map((_, i) => i).filter((i) => dialog.options[i].checked !== picked.includes(i));
  if (!toggles.length) return { keys: ["right"], acted: true };
  return progress.toggled ? { stop: "mismatch" } : { keys: toggles.map((i) => String(i + 1)), toggled: true };
}
