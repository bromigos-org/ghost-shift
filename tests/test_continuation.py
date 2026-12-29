"""A writer keeps going while its own todo list has open items
(agentlib/continuation.py; docs/how-it-works.md, "Open todos"): the list read
from Claude Code's and Codex's own messages, one more turn in the same
session while items are open, the caps, the reasons it stops, and the run's
record. No CLI and no network: a stand-in for the CLI call."""

from __future__ import annotations

import os
import tempfile
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
import work
from agentlib import continuation as C


def todo_write(*items):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "TodoWrite", "id": "t",
                                                          "input": {"todos": [{"content": c, "status": s} for c, s in items]}}]}}


def bash():
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "id": "b", "input": {"command": "pytest"}}]}}


def codex_plan(*items, kind="item.updated"):
    return {"type": kind, "item": {"type": "todo_list", "items": [{"text": t, "completed": done} for t, done in items]}}


class Reading(unittest.TestCase):
    def test_claude_codes_list(self):
        todos = C.Todos()
        todos.see(todo_write(("write the test", "completed"), ("fix the parser", "in_progress"), ("update docs", "pending")))
        self.assertEqual(todos.open(), [("fix the parser", "in_progress"), ("update docs", "pending")])
        todos.see(todo_write(("write the test", "completed"), ("fix the parser", "completed"), ("update docs", "cancelled")))
        self.assertEqual(todos.open(), [])

    def test_codexs_plan_and_its_tool_calls(self):
        todos = C.Todos()
        todos.see(codex_plan(("read the code", True), ("change it", False)))
        self.assertEqual(todos.open(), [("change it", "pending")])
        before = todos.activity
        todos.see({"type": "item.completed", "item": {"type": "command_execution", "command": "make"}})
        todos.see({"type": "item.completed", "item": {"type": "agent_message", "text": "done"}})
        self.assertEqual(todos.activity, before + 1, "a command is activity, its words are not")

    def test_other_shapes_are_no_list(self):
        todos = C.Todos()
        for message in (None, "text", {"type": "assistant", "message": "x"}, {"type": "item.updated", "item": {"type": "todo_list", "items": "x"}},
                        {"type": "result"}):
            todos.see(message)
        self.assertEqual((todos.items, todos.open()), ([], []))


class Fake:
    """The CLI, resumed: each call runs one scripted turn of messages."""

    def __init__(self, todos, turns):
        self.todos, self.turns, self.calls = todos, list(turns), []

    def __call__(self, text, resume, timeout):
        self.calls.append((text, resume, timeout))
        messages, result = self.turns.pop(0) if self.turns else ([], {})
        for message in messages:
            self.todos.see(message)
        return {"ok": True, "turns": 4, "session_id": f"s{len(self.calls) + 1}", "subtype": "success", **result}


class KeepGoing(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.now = 1000.0
        self.deadline = self.now + 3600
        self.todos = C.Todos()
        self.todos.see(todo_write(("a", "completed"), ("b", "pending"), ("c", "pending")))
        self.first = {"ok": True, "turns": 10, "session_id": "s1", "subtype": "success", "tokens": {"input": 100}}

    def go(self, fake, first=None, **kw):
        return C.keep_going(fake, first or self.first, self.todos, self.dir.name, self.deadline, clock=lambda: self.now, **kw)

    def test_open_todos_go_on_until_the_list_is_done(self):
        fake = Fake(self.todos, [([bash(), todo_write(("a", "completed"), ("b", "completed"), ("c", "pending"))], {"tokens": {"input": 5}}),
                                 ([bash(), todo_write(("a", "completed"), ("b", "completed"), ("c", "completed"))], {})])
        result, record = self.go(fake)
        self.assertEqual(record, {"continued": 2, "continue_stopped": "no_open_todos", "continue_turns": 8})
        self.assertEqual([c[1] for c in fake.calls], ["s1", "s2"], "each goes on from the last part's session")
        self.assertIn("- [pending] b", fake.calls[0][0])
        self.assertNotIn("keep going until", fake.calls[0][0].lower())
        self.assertEqual((result["turns"], result["session_id"], result["tokens"]), (18, "s3", {"input": 105}))

    def test_at_most_five(self):
        fake = Fake(self.todos, [([bash()], {})] * 10)
        _result, record = self.go(fake)
        self.assertEqual((record["continued"], record["continue_stopped"]), (C.MAX_CONTINUES, "cap"))

    def test_three_in_a_row_with_nothing_done_stop_it(self):
        fake = Fake(self.todos, [([], {})] * 10)
        _result, record = self.go(fake)
        self.assertEqual((record["continued"], record["continue_stopped"]), (C.MAX_STALLS, "no_progress"))

    def test_never_when_it_stopped_on_purpose_or_cannot(self):
        cases = [({"limited": True}, "limited"), ({"killed": True}, "killed"), ({"subtype": "timeout"}, "timeout"),
                 ({"session_id": ""}, "no_session"), ({"stopped": True}, "stopped")]
        for change, why in cases:
            fake = Fake(self.todos, [])
            _result, record = self.go(fake, dict(self.first, **change))
            self.assertEqual((record["continued"], record["continue_stopped"], fake.calls), (0, why, []), why)
        with open(os.path.join(self.dir.name, "blocked.md"), "w") as handle:
            handle.write("needs a person")
        _result, record = self.go(Fake(self.todos, []))
        self.assertEqual(record["continue_stopped"], "stopped_on_purpose")

    def test_not_without_time_or_after_an_owners_stop(self):
        self.now = self.deadline - 100
        _result, record = self.go(Fake(self.todos, []))
        self.assertEqual(record["continue_stopped"], "no_time")
        self.now = 1000.0
        _result, record = self.go(Fake(self.todos, []), stopped=lambda: True)
        self.assertEqual(record["continue_stopped"], "stopped")

    def test_a_continuation_never_outlasts_the_job(self):
        fake = Fake(self.todos, [([bash(), todo_write(("a", "completed"), ("b", "completed"), ("c", "completed"))], {})])
        self.go(fake)
        self.assertLessEqual(fake.calls[0][2], self.deadline - self.now - 60)

    def test_nothing_open_is_one_run(self):
        todos = C.Todos()
        result, record = C.keep_going(Fake(todos, []), self.first, todos, self.dir.name, self.deadline, clock=lambda: self.now)
        self.assertEqual((result["turns"], record["continued"], record["continue_stopped"]), (10, 0, "no_open_todos"))


class TheWorkJob(unittest.TestCase):
    """session_writer hands Claude's and Codex's runs to the continuation; OpenCode keeps its own."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.saved = []
        self.orig = (work.restore_session, work.save_session)
        work.restore_session = lambda inputs, home, checkout, harness, importer: ("", "first_round")
        work.save_session = lambda inputs, home, checkout, session_id, token, harness, exporter: self.saved.append(session_id) or "yes"
        self.addCleanup(self.restore)

    def restore(self):
        work.restore_session, work.save_session = self.orig

    def run_with(self, harness):
        todos = C.Todos()
        calls = []

        def call(text, resume="", timeout_s=None):
            calls.append(resume)
            todos.see(todo_write(("x", "pending")) if not resume else todo_write(("x", "completed")))
            todos.see(bash())
            return {"ok": True, "turns": 3, "session_id": f"id{len(calls)}", "subtype": "success"}

        import time
        result, writer = work.session_writer({"round": 1}, harness, call, "prompt", "/tmp", "t",
                                             keep=(todos, self.dir.name, time.time() + 3600, lambda: False))
        return result, writer, calls

    def test_claude_and_codex_go_on_and_keep_the_last_session(self):
        for harness in ("claude", "codex"):
            self.saved.clear()
            result, writer, calls = self.run_with(harness)
            self.assertEqual(calls, ["", "id1"], harness)
            self.assertEqual(result["continuation"], {"continued": 1, "continue_stopped": "no_open_todos", "continue_turns": 3,
                                                      "contract_precheck": "no_failing_line"}, "no contract: nothing to check")
            self.assertEqual((result["turns"], self.saved), (6, ["id2"]), "the session kept is the one it ended in")

    def test_opencode_is_left_to_its_own_layer(self):
        result, _writer, calls = self.run_with("opencode")
        self.assertEqual(calls, [""])
        self.assertNotIn("continuation", result)


if __name__ == "__main__":
    unittest.main()
