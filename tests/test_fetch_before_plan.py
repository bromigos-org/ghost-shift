"""The two fetches before Plan side by side (scripts/fetch_before_plan.py,
tick.yml "Fetch the ready tracker items and the ledgers from the lab"). On
2026-12-24 they ran one after the other: the trackers' items 20 to 57 s, the
ledgers 78 to 106 s, in every round before Plan.

    python3 -m unittest tests/test_fetch_before_plan.py      (sealed: it starts processes)
"""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

import fake_github  # noqa: F401 - puts scripts/ on the path
import fetch_before_plan


def step(seconds, said, code=0):
    return [sys.executable, "-c", f"import time, sys; time.sleep({seconds}); print({said!r}); sys.exit({code})"]


class SideBySide(unittest.TestCase):
    def run_with(self, commands, most=60):
        lines = []
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(fetch_before_plan, "fetches", lambda d: commands):
            began = time.monotonic()
            code = fetch_before_plan.run(directory, most=most, out=lines.append)
            took = time.monotonic() - began
            self.assertEqual(os.listdir(directory), [], "its own logs go with it")
        return code, took, lines

    def test_both_at_once_and_each_ones_lines_in_order(self):
        code, took, lines = self.run_with([("The ready tracker items", step(1.0, "12 ready Plane item(s)")),
                                           ("The ledgers from the lab", step(1.2, "The ledgers from the store: Runs: 3 line(s)"))])
        self.assertEqual(code, 0)
        self.assertLess(took, 2.0, "side by side, not 2.2 s one after the other")
        self.assertRegex(lines[0], r"\AThe ready tracker items \(1 s\):\Z")
        self.assertEqual(lines[1], "12 ready Plane item(s)")
        self.assertRegex(lines[2], r"\AThe ledgers from the lab \(1 s\):\Z")
        self.assertEqual(lines[3], "The ledgers from the store: Runs: 3 line(s)")
        self.assertRegex(lines[4], r"\ABoth fetched side by side in [12] s\.\Z")

    def test_one_that_fails_is_said_and_the_step_does_not_fail(self):
        code, _took, lines = self.run_with([("The ready tracker items", step(0.1, "::warning::the broker answered 503", 1)),
                                            ("The ledgers from the lab", step(0.1, "fine"))])
        self.assertEqual(code, 0)
        self.assertIn("The ready tracker items (0 s, exit 1):", lines)
        self.assertIn("::warning::the broker answered 503", lines)
        self.assertIn("fine", lines)

    def test_one_too_slow_is_stopped_alone_and_said(self):
        code, took, lines = self.run_with([("The ready tracker items", step(0.1, "quick")),
                                           ("The ledgers from the lab", step(30, "never"))], most=1.5)
        self.assertEqual(code, 0)
        self.assertLess(took, 5)
        self.assertIn("quick", lines)
        self.assertNotIn("never", lines)
        self.assertIn("::warning::The ledgers from the lab: stopped after 2 s; Plan does without it this tick", lines)

    def test_the_two_fetches_are_the_ticks_own(self):
        (tracker, ledgers) = fetch_before_plan.fetches("/tmp/x")
        self.assertEqual(tracker[1][1:], [os.path.join(fetch_before_plan.HERE, "tickets_tick.py"), "fetch", "/tmp/x"])
        self.assertEqual(ledgers[1][1:], [os.path.join(fetch_before_plan.HERE, "ledgers_fetch.py"), "fetch", "/tmp/x/ledgers.json"])


if __name__ == "__main__":
    unittest.main()
