"""Runs the AskUserQuestion mirror hook as Claude Code does: one JSON event on stdin."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).parent.parent / "hooks" / "ask-mirror.py"
QUESTIONS = [
    {"question": "Pick a fruit", "header": "Fruit", "multiSelect": False,
     "options": [{"label": "Apple", "description": "red"}, {"label": "Banana", "description": "long"}]},
    {"question": "Pick a color", "header": "Color", "multiSelect": False,
     "options": [{"label": "Red", "description": ""}, {"label": "Blue", "description": ""}]},
]


class AskMirrorTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = Path(self.dir.name, "repo")
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.folder = self.repo / ".decisions"

    def tearDown(self):
        self.dir.cleanup()

    def run_hook(self, event, terminal="t7"):
        env = {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}
        if terminal:
            env["HC_TERMINAL_ID"] = terminal
        event = {"cwd": str(self.repo), **event}
        done = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(event), capture_output=True, text=True, env=env)
        self.assertEqual(done.stdout, "", "the hook never blocks the dialog")
        return done

    def pre(self, tool_use_id="toolu_1", terminal="t7"):
        return self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion", "tool_use_id": tool_use_id,
                              "tool_input": {"questions": QUESTIONS}}, terminal)

    def pending(self):
        return sorted(self.folder.glob("*.md"))

    def test_writes_one_pending_file_per_question(self):
        self.pre()
        files = self.pending()
        self.assertEqual(len(files), 2)
        first = files[0].read_text()
        self.assertIn("status: pending", first)
        self.assertIn("requester: t7", first)
        self.assertIn('options: ["Apple", "Banana"]', first)
        self.assertIn("source: askuserquestion", first)
        self.assertIn("ask_id: toolu_1", first)
        self.assertIn("ask_index: 1", first)
        self.assertIn("ask_count: 2", first)

    def test_answers_from_the_dialog_are_recorded_and_archived(self):
        self.pre()
        self.run_hook({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "tool_use_id": "toolu_1",
                       "tool_input": {"questions": QUESTIONS},
                       "tool_response": {"answers": {"Pick a fruit": "Banana", "Pick a color": "Red"}}})
        self.assertEqual(self.pending(), [])
        done = sorted((self.folder / "done").glob("*.md"))
        self.assertEqual(len(done), 2)
        self.assertIn('decision: "Banana"', done[0].read_text())
        self.assertIn('decision: "Red"', done[1].read_text())

    def test_an_answer_from_the_panel_is_kept(self):
        self.pre()
        path = self.pending()[0]
        path.write_text(path.read_text().replace("status: pending", 'status: decided\ndecision: "Apple"'))
        self.run_hook({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "tool_use_id": "toolu_1",
                       "tool_input": {"questions": QUESTIONS},
                       "tool_response": {"answers": {"Pick a fruit": "Apple", "Pick a color": "Red"}}})
        self.assertIn('decision: "Apple"', (self.folder / "done" / path.name).read_text())

    def test_a_multi_select_question_is_marked_and_carries_its_question(self):
        questions = [QUESTIONS[0], {"question": "Pick toppings", "header": "Top", "multiSelect": True,
                                    "options": [{"label": "Cheese, extra", "description": ""}, {"label": "Ham", "description": ""}]}]
        self.run_hook({"hook_event_name": "PreToolUse", "tool_name": "AskUserQuestion", "tool_use_id": "toolu_1",
                       "tool_input": {"questions": questions}})
        single, multi = [p.read_text() for p in self.pending()]
        self.assertNotIn("multi_select", single)
        self.assertIn('question: "Pick a fruit"', single)
        self.assertIn("multi_select: true", multi)
        self.assertIn('question: "Pick toppings"', multi)
        self.assertIn('options: ["Cheese, extra", "Ham"]', multi)
        self.assertNotIn("面板只能選一項", multi)
        self.assertIn("第 1／2 題。", single)
        self.assertNotIn("請依序回答", multi)

    def test_the_archived_file_records_what_claude_received(self):
        self.pre()
        path = self.pending()[0]
        path.write_text(path.read_text().replace("status: pending", 'status: decided\ndecision: "Apple"\nnote: "from the panel"'))
        self.run_hook({"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "tool_use_id": "toolu_1",
                       "tool_input": {"questions": QUESTIONS},
                       "tool_response": {"answers": {"Pick a fruit": "Banana", "Pick a color": "Red"}}})
        done = (self.folder / "done" / path.name).read_text()
        self.assertIn('decision: "Banana"', done)
        self.assertNotIn('decision: "Apple"', done)
        self.assertIn('note: "from the panel"', done)

    def test_a_dialog_closed_without_an_answer_leaves_the_panel_at_stop(self):
        self.pre()
        self.run_hook({"hook_event_name": "Stop"})
        self.assertEqual(self.pending(), [])

    def test_a_new_question_replaces_a_mirror_whose_dialog_is_gone(self):
        self.pre("toolu_1")
        self.pre("toolu_2")
        self.assertEqual([p.read_text().count("ask_id: toolu_2") for p in self.pending()], [1, 1])

    def test_other_terminals_files_are_left_alone(self):
        self.pre(terminal="t8")
        self.run_hook({"hook_event_name": "Stop"}, terminal="t7")
        self.assertEqual(len(self.pending()), 2)

    def test_outside_herdr_nothing_is_written(self):
        self.pre(terminal=None)
        self.assertFalse(self.folder.exists())


if __name__ == "__main__":
    unittest.main()
