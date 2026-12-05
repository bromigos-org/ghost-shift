"""Acceptance contracts in the checkable shape
(agentlib/contract.py; docs/how-it-works.md, "The contract's checks"): who is
affected, each line's exact check or action and one pass/fail observable,
what the system can judge itself, and the verify job's hand-over to the
tests job. No network."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
import work
from agentlib import contract as C

GOOD = """Affected: a founder running `bromigos connect`: the GitHub row says the events App is connected.

1. The connect command lists the events App.
   check: `bromigos connect --json`
   pass: prints "events"
2. The tests for the receiver pass.
   run: python3 -m unittest sessions.tests.test_connect
   expect: exit 0
3. The Connections screen shows the row.
   do: open the Connections screen and find GitHub
   pass: the row reads "Events App: connected"
"""


class Shape(unittest.TestCase):
    def test_the_affected_person_and_each_line(self):
        parsed = C.parse(GOOD)
        self.assertEqual(parsed["affected"], "a founder running `bromigos connect`: the GitHub row says the events App is connected.")
        self.assertEqual([(r["n"], r["check"], r["do"], r["pass"]) for r in parsed["rows"]], [
            (1, "bromigos connect --json", "", 'prints "events"'),
            (2, "python3 -m unittest sessions.tests.test_connect", "", "exit 0"),
            (3, "", "open the Connections screen and find GitHub", 'the row reads "Events App: connected"')])
        self.assertEqual(C.shape_problems(GOOD), [])

    def test_what_a_contract_lacks(self):
        self.assertEqual(C.shape_problems("The page loads faster."), ["it names no affected person (an `Affected:` line)",
                                                                       "it has no numbered done-when lines"])
        self.assertEqual(C.shape_problems("Affected: users\n\n1. It works.\n   pass: exit 0\n2. It is fast.\n   check: make bench\n"),
                         ["line 1 gives no `check:` command or `do:` action", "line 2 gives no `pass:` observable"])

    def test_at_most_twenty_lines_and_display_controls_cleaned(self):
        text = "Affected: x\n" + "".join(f"{n}. b{n}\n   check: true\n   pass: exit 0\n" for n in range(1, 30))
        self.assertEqual(len(C.parse(text)["rows"]), C.MAX_ROWS)
        self.assertEqual(C.parse("1. \x1b[31mred\n   check: true\n   pass: exit 0")["rows"][0]["behaviour"], "[31mred")


class Observables(unittest.TestCase):
    def test_what_the_system_judges_itself(self):
        cases = {"exit 0": ("exit", 0), "exits 3": ("exit", 3), "exit code 2": ("exit", 2), "passes": ("exit", 0),
                 'prints "ok"': ("prints", "ok"), "output contains `done`": ("prints", "done"), 'does not print "TODO"': ("lacks", "TODO"),
                 "file docs/events.md exists": ("file", "docs/events.md"), "the page looks right": ("other", "")}
        for text, expected in cases.items():
            self.assertEqual(C.observable(text), expected, text)

    def test_judging_a_line(self):
        with tempfile.TemporaryDirectory() as checkout:
            open(os.path.join(checkout, "made.txt"), "w").close()
            self.assertEqual(C.judge({"pass": "exit 0"}, 0, "", checkout), "passed")
            self.assertEqual(C.judge({"pass": "exit 0"}, 1, "", checkout), "failed")
            self.assertEqual(C.judge({"pass": 'prints "ok"'}, 0, "all ok here", checkout), "passed")
            self.assertEqual(C.judge({"pass": 'prints "ok"'}, 1, "ok", checkout), "failed", "a command that failed proves nothing")
            self.assertEqual(C.judge({"pass": 'does not print "TODO"'}, 0, "clean", checkout), "passed")
            self.assertEqual(C.judge({"pass": "file made.txt exists"}, 0, "", checkout), "passed")
            self.assertEqual(C.judge({"pass": "file ../outside exists"}, 0, "", checkout), "failed", "never a path outside the checkout")
            self.assertEqual(C.judge({"pass": "it looks right"}, 0, "", checkout), "unchecked")
            self.assertEqual(C.judge({"pass": "exit 0"}, None, "", checkout), "error")


class HandOver(unittest.TestCase):
    def test_the_verify_jobs_output_and_the_tests_jobs_reading(self):
        out = work.qa_output(GOOD)
        self.assertEqual(json.loads(out), [{"n": 1, "check": "bromigos connect --json", "pass": 'prints "events"'},
                                           {"n": 2, "check": "python3 -m unittest sessions.tests.test_connect", "pass": "exit 0"}])
        self.assertTrue(out.isascii())
        self.assertEqual(work.qa_rows(out), json.loads(out))
        self.assertEqual(work.qa_output("no shape at all"), "")
        self.assertEqual(work.qa_rows('[{"n": 0, "check": "x", "pass": ""}, {"n": 2, "check": "", "pass": ""}, "x"]'), [])
        self.assertEqual(work.qa_rows("not json"), [])

    def test_execution_fields_keep_significant_whitespace_and_control_characters(self):
        command = "printf '%s' 'a\tb\x1bc" + "x" * 400 + "'"
        passes = 'prints "' + "x" * 200 + '"'
        text = f"1. Check bytes.\n   check: {command}\n   pass: {passes}"
        self.assertEqual(work.qa_rows(work.qa_output(text)), [{"n": 1, "check": command, "pass": passes}])

    def test_oversized_handoffs_fail_without_dropping_or_truncating_checks(self):
        text = "Affected: x\n" + "".join(f"{n}. b\n   check: echo {'y' * 390}\n   pass: exit 0\n" for n in range(1, 21))
        with self.assertRaises(SystemExit):
            work.qa_output(text)
        oversized = json.dumps([{"n": 1, "check": "x" * work.MAX_QA_OUTPUT, "pass": "exit 0"}])
        with self.assertRaises(SystemExit):
            work.qa_rows(oversized)

    def test_bounded_long_handoff_keeps_complete_rows(self):
        command = "printf '%s' '" + "x" * 1000 + "'"
        text = f"1. Print.\n   check: {command}\n   pass: exit 0"
        out = work.qa_output(text)
        self.assertLessEqual(len(out), work.MAX_QA_OUTPUT)
        self.assertEqual(work.qa_rows(out), [{"n": 1, "check": command, "pass": "exit 0"}])


if __name__ == "__main__":
    unittest.main()
