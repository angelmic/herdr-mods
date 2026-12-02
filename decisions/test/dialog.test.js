import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { readDialog, dialogStep, answerText } from "../mods/decisions/dialog.js";
import { parse } from "../mods/decisions/decision-file.js";

const screen = (name) => readFileSync(new URL(`fixtures/${name}`, import.meta.url), "utf8");

const card = ({ question, options, multi, index, count }) => parse([
  "---",
  `title: ${question}`,
  "status: pending",
  `options: ${JSON.stringify(options)}`,
  "source: askuserquestion",
  `question: ${JSON.stringify(question)}`,
  ...(multi ? ["multi_select: true"] : []),
  "ask_id: toolu_1",
  `ask_index: ${index}`,
  `ask_count: ${count}`,
  "---",
  question,
].join("\n"), "/r/.decisions/q.md");

const colors = card({ question: "Which colors do you want on the release page?", options: ["Red, dark", "Green", "Blue"], multi: true, index: 1, count: 3 });
const size = card({ question: "Which size?", options: ["Small", "Large"], multi: false, index: 2, count: 3 });
const pets = card({ question: "Which pets?", options: ["Cat", "Dog", "Fish"], multi: true, index: 3, count: 3 });

test("reads a multi-select question page with its ticks", () => {
  assert.deepEqual(readDialog(screen("ask-multi-prechecked.txt")), {
    page: "question",
    tabs: 3,
    question: "Which colors do you want on the release page?",
    lines: ["Which colors do you want on the release page?"],
    multi: true,
    cursor: 0,
    options: [
      { label: "Red, dark", checked: true },
      { label: "Green", checked: false },
      { label: "Blue", checked: false },
      { label: "Type something", checked: false },
    ],
  });
});

test("reads a single-select question page", () => {
  const dialog = readDialog(screen("ask-single-middle.txt"));
  assert.equal(dialog.page, "question");
  assert.equal(dialog.question, "Which size?");
  assert.equal(dialog.multi, false);
  assert.deepEqual(dialog.options.slice(0, 2).map((o) => o.label), ["Small", "Large"]);
});

test("reads the review page", () => {
  assert.deepEqual(readDialog(screen("ask-review.txt")), {
    page: "review",
    tabs: 3,
    answers: [
      { question: "Which colors do you want on the release page?", lines: ["Which colors do you want on the release page?"], answer: ["\"Red, dark\""] },
      { question: "Which size?", lines: ["Which size?"], answer: ["Large"] },
      { question: "Which pets?", lines: ["Which pets?"], answer: ["Cat"] },
    ],
  });
});

test("a closed dialog reads as none", () => {
  assert.equal(readDialog(screen("ask-closed.txt")), null);
  assert.equal(readDialog(""), null);
});

test("a dialog left in the history above the prompt reads as none", () => {
  assert.equal(readDialog(`${screen("ask-multi-first.txt")}\n❯ \n  ⏵⏵ auto mode on\n`), null);
});

test("answers read the way Claude reports them: labels with a comma quoted", () => {
  assert.equal(answerText(["Red, dark", "Green"]), "\"Red, dark\", Green");
  assert.equal(answerText(["Large"]), "Large");
});

test("an older dialog in the history above another prompt reads as none", () => {
  const prompt = "\n────────────────\n Run this command?\n\n❯ 1. Yes\n  2. No\n\n Enter to confirm · Esc to cancel\n";
  assert.equal(readDialog(screen("ask-multi-first.txt") + prompt), null);
});

test("a review page without Submit answers reads as none", () => {
  const review = screen("ask-review.txt").replace("❯ 1. Submit answers\n  2. Cancel", "❯ 1. Cancel");
  assert.equal(readDialog(review), null);
});

test("the review lists ticks in the order they were made, and it still submits", () => {
  const review = readDialog(screen("ask-review.txt").replace("→ Cat", "→ Fish, Cat"));
  assert.deepEqual(dialogStep(pets, [0, 2], review, { acted: true }), { keys: ["1"], submits: true });
  assert.deepEqual(dialogStep(pets, [0, 1], review, { acted: true }), { stop: "mismatch" });
  const quoted = card({ question: "Which pets?", options: ['"Fast" mode', "Slow, steady"], multi: true, index: 3, count: 3 });
  const both = readDialog(screen("ask-review.txt").replace("→ Cat", '→ "Slow, steady", "Fast" mode'));
  assert.deepEqual(dialogStep(quoted, [0, 1], both, { acted: true }), { keys: ["1"], submits: true });
});

test("a question whose own text has a numbered list keeps its real options", () => {
  const listed = screen("ask-multi-first.txt").replace("Which colors do you want on the release page?",
    "Which colors do you want on the release page?\n\n1. First idea\n2. Second idea");
  const dialog = readDialog(listed);
  assert.equal(dialog.question, "Which colors do you want on the release page? 1. First idea 2. Second idea");
  assert.deepEqual(dialog.options.map((o) => o.label), ["Red, dark", "Green", "Blue", "Type something"]);
});

test("a single-select label in brackets is not read as a tick box", () => {
  const dialog = readDialog(screen("ask-single-middle.txt").replace("1. Small", "1. [A] Small"));
  assert.equal(dialog.multi, false);
  assert.equal(dialog.options[0].label, "[A] Small");
});

test("a Type something row in use stops the keys: a number would become its text", () => {
  const ticked = readDialog(screen("ask-multi-first.txt").replace("4. [ ] Type something", "4. [✔] my own"));
  assert.deepEqual(dialogStep(colors, [1], ticked), { stop: "custom" });
  const cursor = readDialog(screen("ask-multi-first.txt").replace("❯ 1. [ ] Red, dark", "  1. [ ] Red, dark")
    .replace("  4. [ ] Type something", "❯ 4. [ ] Type something"));
  assert.equal(cursor.cursor, 3);
  assert.deepEqual(dialogStep(colors, [1], cursor), { stop: "custom" });
});

test("only the options that differ from the target are toggled, then the dialog moves on", () => {
  const dialog = readDialog(screen("ask-multi-prechecked.txt"));
  assert.deepEqual(dialogStep(colors, [1, 2], dialog), { keys: ["1", "2", "3"], toggled: true });
  assert.deepEqual(dialogStep(colors, [0], dialog), { keys: ["right"], acted: true });
});

test("toggles that did not take stop instead of toggling back", () => {
  const dialog = readDialog(screen("ask-multi-prechecked.txt"));
  assert.deepEqual(dialogStep(colors, [1], dialog, { toggled: true }), { stop: "mismatch" });
});

test("after moving on from a middle question the answer is done", () => {
  assert.deepEqual(dialogStep(colors, [0], readDialog(screen("ask-single-middle.txt")), { acted: true }), { done: true });
});

test("a single-select question in a mixed batch presses its number once", () => {
  const dialog = readDialog(screen("ask-single-middle.txt"));
  assert.deepEqual(dialogStep(size, [1], dialog), { keys: ["2"], acted: true });
  assert.deepEqual(dialogStep(size, [1], dialog, { acted: true }), { stop: "mismatch" });
});

test("the last question submits only after the review shows its answer", () => {
  const review = readDialog(screen("ask-review.txt"));
  assert.deepEqual(dialogStep(pets, [0], readDialog(screen("ask-multi-last.txt"))), { keys: ["1"], toggled: true });
  assert.deepEqual(dialogStep(pets, [0], review, { toggled: true, acted: true }), { keys: ["1"], submits: true });
  assert.deepEqual(dialogStep(pets, [1], review, { acted: true }), { stop: "mismatch" });
  assert.deepEqual(dialogStep(pets, [0], null, { acted: true, submitted: true }), { closed: true });
  assert.deepEqual(dialogStep(pets, [0], review, { acted: true, submitted: true }), { stop: "mismatch" });
});

test("a dialog on another question is left alone", () => {
  assert.deepEqual(dialogStep(pets, [0], readDialog(screen("ask-multi-first.txt"))),
    { stop: "elsewhere", shown: "Which colors do you want on the release page?" });
  assert.deepEqual(dialogStep(colors, [0], readDialog(screen("ask-review.txt"))), { stop: "elsewhere", shown: "" });
  assert.deepEqual(dialogStep(colors, [0], null), { stop: "unreadable" });
});

test("a card whose options differ from the dialog's is not answered", () => {
  const other = card({ question: "Which colors do you want on the release page?", options: ["Red", "Green", "Blue"], multi: true, index: 1, count: 3 });
  assert.deepEqual(dialogStep(other, [0], readDialog(screen("ask-multi-first.txt"))),
    { stop: "elsewhere", shown: "Which colors do you want on the release page?" });
});

const snacks = card({ question: "Which snacks should we order?", options: ["Ice cream", "Chips", "Fruit, fresh"], multi: true, index: 1, count: 1 });

test("a one-question multi-select dialog has its own tab bar and review page", () => {
  const page = readDialog(screen("ask-one-question.txt"));
  assert.equal(page.tabs, 1);
  assert.deepEqual(dialogStep(snacks, [0, 2], page), { keys: ["1", "3"], toggled: true });
  const ticked = readDialog(screen("ask-one-question.txt").replace("[ ] Ice cream", "[✔] Ice cream").replace("[ ] Fruit, fresh", "[✔] Fruit, fresh"));
  assert.deepEqual(dialogStep(snacks, [0, 2], ticked, { toggled: true }), { keys: ["right"], acted: true });
  const review = readDialog(screen("ask-one-review.txt"));
  assert.deepEqual(review.answers[0].answer, ["\"Fruit, fresh\", Ice cream"]);
  assert.deepEqual(dialogStep(snacks, [0, 2], review, { toggled: true, acted: true }), { keys: ["1"], submits: true });
});

test("a card is not answered in a dialog with a different number of questions", () => {
  const lone = card({ question: "Which pets?", options: ["Cat", "Dog", "Fish"], multi: true, index: 1, count: 1 });
  assert.deepEqual(dialogStep(lone, [0], readDialog(screen("ask-review.txt"))), { stop: "elsewhere", shown: "" });
  assert.deepEqual(dialogStep(lone, [0], readDialog(screen("ask-multi-last.txt"))),
    { stop: "elsewhere", shown: "Which pets?" });
  const three = { ...snacks, askIndex: 3, askCount: 3 };
  assert.deepEqual(dialogStep(three, [0], readDialog(screen("ask-one-question.txt"))),
    { stop: "elsewhere", shown: "Which snacks should we order?" });
});

test("options that only look alike are different options", () => {
  const catfish = card({ question: "Which pets?", options: ["Catfish", "Dog", "Fish"], multi: true, index: 3, count: 3 });
  assert.deepEqual(dialogStep(catfish, [0], readDialog(screen("ask-multi-last.txt"))), { stop: "elsewhere", shown: "Which pets?" });
  const icecream = card({ question: "Which snacks should we order?", options: ["Icecream", "Chips", "Fruit, fresh"], multi: true, index: 1, count: 1 });
  assert.deepEqual(dialogStep(icecream, [0, 2], readDialog(screen("ask-one-question.txt"))),
    { stop: "elsewhere", shown: "Which snacks should we order?" });
  const review = readDialog(screen("ask-one-review.txt").replace('"Fruit, fresh", Ice cream', '"Fruit, fresh", Icecream'));
  assert.deepEqual(dialogStep(snacks, [0, 2], review, { acted: true }), { stop: "mismatch" });
});

test("text wrapped across rows still matches, with or without a space at the break", () => {
  const wrapped = screen("ask-multi-first.txt").replace("Which colors do you want on the release page?",
    "Which colors do you want\non the release page?");
  const colorsCard = card({ question: "Which colors do you want on the release page?", options: ["Red, dark", "Green", "Blue"], multi: true, index: 1, count: 3 });
  assert.deepEqual(dialogStep(colorsCard, [1], readDialog(wrapped)), { keys: ["2"], toggled: true });
  const cjk = card({ question: "要先處理哪些審查節點的設定？", options: ["Red, dark", "Green", "Blue"], multi: true, index: 1, count: 3 });
  const cjkScreen = screen("ask-multi-first.txt").replace("Which colors do you want on the release page?", "要先處理哪些審查\n節點的設定？");
  assert.deepEqual(dialogStep(cjk, [1], readDialog(cjkScreen)), { keys: ["2"], toggled: true });
  const spaced = card({ question: "要先處理哪些審 查節點的設定？", options: ["Red, dark", "Green", "Blue"], multi: true, index: 1, count: 3 });
  assert.equal(dialogStep(spaced, [1], readDialog(cjkScreen)).stop, "elsewhere");
});

test("the review answer is the card's own row, even when another question reads the same", () => {
  const twice = screen("ask-review.txt").replace("● Which colors do you want on the release page?\n   → \"Red, dark\"",
    "● Which pets?\n   → Dog");
  const review = readDialog(twice);
  assert.deepEqual(dialogStep(pets, [1], review, { acted: true }), { stop: "mismatch" });
  assert.deepEqual(dialogStep(pets, [0], review, { acted: true }), { keys: ["1"], submits: true });
  const short = readDialog(screen("ask-review.txt").replace(" ● Which size?\n   → Large\n", ""));
  assert.deepEqual(dialogStep(pets, [0], short, { acted: true }), { stop: "mismatch" });
});

test("a review answer that two tick sets could both have printed gets no Submit", () => {
  const alike = card({ question: "Which snacks should we order?", options: ["Ice cream", "Icecream", "Fruit, fresh"], multi: true, index: 1, count: 1 });
  const wrapped = readDialog(screen("ask-one-review.txt").replace('→ "Fruit, fresh", Ice cream', "→ Ice\n     cream"));
  assert.deepEqual(wrapped.answers[0].answer, ["Ice", "cream"]);
  assert.deepEqual(dialogStep(alike, [0], wrapped, { acted: true }), { stop: "mismatch" });
  assert.deepEqual(dialogStep(alike, [1], wrapped, { acted: true }), { stop: "mismatch" });
  const oneLine = readDialog(screen("ask-one-review.txt").replace('→ "Fruit, fresh", Ice cream', "→ Ice cream"));
  assert.deepEqual(dialogStep(alike, [0], oneLine, { acted: true }), { keys: ["1"], submits: true });
  assert.deepEqual(dialogStep(alike, [1], oneLine, { acted: true }), { stop: "mismatch" });
});

// Claude Code 2.1.334 draws a rule before every row of the question: "│ " on the question page and
// " │ " on the review page. Both screens were captured at 84 columns, where the question wraps.
const disk = card({
  question: "磁碟只剩 12.6 GiB，而且還在掉。接下來 #127 的固定測試組需要空間。cleanmymac 找到一項可以清的。另外模擬器 dyld 快取有 19.6 GB，屬於 root，只能由你自己用 sudo 清，指令在掃描報告裡。要清哪些？",
  options: ["DerivedData-CLI（3.3 GB）", "我自己清 dyld 快取（19.6 GB）"], multi: true, index: 1, count: 1,
});

test("a question drawn with a rule before each row reads without the rule", () => {
  const page = readDialog(screen("ask-gutter-question.txt"));
  assert.deepEqual(page.lines, [
    "磁碟只剩 12.6 GiB，而且還在掉。接下來 #127 的固定測試組需要空間。cleanmymac",
    "找到一項可以清的。另外模擬器 dyld 快取有 19.6 GB，屬於 root，只能由你自己用 sudo",
    "清，指令在掃描報告裡。要清哪些？",
  ]);
  assert.equal(page.multi, true);
  assert.deepEqual(dialogStep(disk, [0, 1], page), { keys: ["1", "2"], toggled: true });
  const ticked = readDialog(screen("ask-gutter-question.txt").replace("1. [ ]", "1. [✔]").replace("2. [ ]", "2. [✔]"));
  assert.deepEqual(dialogStep(disk, [0, 1], ticked, { toggled: true }), { keys: ["right"], acted: true });
});

test("a review page drawn with a rule before each row of the question still submits", () => {
  const review = readDialog(screen("ask-gutter-review.txt"));
  assert.deepEqual(review.answers, [{
    question: "磁碟只剩 12.6 GiB，而且還在掉。接下來 #127 的固定測試組需要空間。cleanmymac 找到一項可以清的。另外模擬器 dyld 快取有 19.6 GB，屬於 root，只能由你自己用 sudo 清，指令在掃描報告裡。要清哪些？",
    lines: [
      "磁碟只剩 12.6 GiB，而且還在掉。接下來 #127 的固定測試組需要空間。cleanmymac",
      "找到一項可以清的。另外模擬器 dyld 快取有 19.6 GB，屬於 root，只能由你自己用",
      "sudo 清，指令在掃描報告裡。要清哪些？",
    ],
    answer: ["DerivedData-CLI（3.3 GB）, 我自己清 dyld 快取（19.6 GB）"],
  }]);
  assert.deepEqual(dialogStep(disk, [0, 1], review, { toggled: true, acted: true }), { keys: ["1"], submits: true });
  assert.deepEqual(dialogStep(disk, [0], review, { toggled: true, acted: true }), { stop: "mismatch" });
});

test("a review answer wrapped where only one tick set fits still submits", () => {
  const english = readDialog(screen("ask-one-review.txt").replace('→ "Fruit, fresh", Ice cream', '→ "Fruit, fresh", Ice\n     cream'));
  assert.deepEqual(dialogStep(snacks, [0, 2], english, { acted: true }), { keys: ["1"], submits: true });
  const cjkCard = card({ question: "Which snacks should we order?", options: ["冰淇淋", "洋芋片", "水果"], multi: true, index: 1, count: 1 });
  const cjk = readDialog(screen("ask-one-review.txt").replace('→ "Fruit, fresh", Ice cream', "→ 水果, 冰\n     淇淋"));
  assert.deepEqual(dialogStep(cjkCard, [0, 2], cjk, { acted: true }), { keys: ["1"], submits: true });
});

