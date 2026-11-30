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
    question: "Which colors do you want on the release page?",
    multi: true,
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
    answers: [
      { question: "Which colors do you want on the release page?", answer: "\"Red, dark\"" },
      { question: "Which size?", answer: "Large" },
      { question: "Which pets?", answer: "Cat" },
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
  assert.deepEqual(dialogStep(pets, [0], null, { acted: true, submitted: true }), { done: true });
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
