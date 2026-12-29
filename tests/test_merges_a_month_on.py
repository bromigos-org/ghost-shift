"""The merge tests that write a Reviews ledger stay green after the ledger's
month has passed (control#5368, ticket 4534; docs/clock-ahead.md).

Their fixtures title the ledger by NOW's month (fake_github.state_issue), and the
tick reads ledgers for this month and the one before by `runtime.now()`
(runtime.ledger_months). Read on the real clock, the ledger is gone from the
first day of the month after next, and the tests fail on main and every branch
at once. They set the tick's clock to NOW themselves.

This runs them again 30 days ahead (the shift doctor's
`tests/clock_ahead/suites.sh 30 OUT`) and 60 days ahead, needing no docker, so
CI sees a fixed date come back before the weekly job does. Where a C compiler
is on the machine it is the weekly job's own sweep: ahead.c built as its
Dockerfile builds it, preloaded by tests/clock_ahead/run.py. Where none is (a
runner image without gcc) the child's `datetime.now()`, `time.time()` and
`time.time_ns()` are moved instead: the time of day ahead.c moves for Python.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
DAYS = (30, 60)
NAMED = ["test_merge_queue.Act", "test_records.InTheTick"]
# The four tests the shift doctor named, as its sweep names a test: module.Class.test.
FOUR = ["test_merge_queue.Act.test_a_failed_enqueue_is_tried_again_next_tick",
        "test_merge_queue.Act.test_queued_not_merged_with_the_engines_own_words",
        "test_merge_queue.Act.test_without_the_queue_it_merges_as_before",
        "test_records.InTheTick.test_a_merge_by_the_tick_writes_its_line"]

# Without a compiler: swaps datetime.datetime for one whose now() and utcnow() are
# DAYS ahead, and time.time/time_ns with it, before anything imports them. The
# monotonic clock and sleeps stay real, as under ahead.c. argv[1] is the days.
SHIFT = """
import datetime as _d, sys, time as _t
_SHIFT = _d.timedelta(days=int(sys.argv[1]))
_time, _time_ns = _t.time, _t.time_ns
_t.time = lambda: _time() + _SHIFT.total_seconds()
_t.time_ns = lambda: _time_ns() + int(_SHIFT.total_seconds()) * 10**9
class _Ahead(_d.datetime):
    @classmethod
    def now(cls, tz=None):
        return super().now(tz) + _SHIFT
    @classmethod
    def utcnow(cls):
        return super().now(_d.timezone.utc).replace(tzinfo=None) + _SHIFT
_d.datetime = _Ahead
"""
# The named tests, run on that clock.
AHEAD = SHIFT + 'import unittest\nunittest.main(module=None, argv=["ahead", "-v", *sys.argv[2:]])\n'
# The engine's own ledger reader on that clock: which Reviews ledgers would the tick read?
WINDOW = SHIFT + ("sys.path.insert(0, '../scripts'); sys.path.insert(0, '.')\n"
                  "from agentlib import runtime\nimport fake_github as fx\n"
                  "print('fixture', runtime.ledger_title('Reviews', fx.NOW))\n"
                  "print('reads', '|'.join(runtime.ledger_title('Reviews', m) for m in runtime.ledger_months(runtime.now())))\n")


class AMonthOn(unittest.TestCase):
    def test_on_the_moved_clock_the_engine_no_longer_reads_the_fixtures_ledger(self):
        """The sweep tests what broke: on the clock it moves, the engine's own reader (runtime.ledger_months and
        ledger_title, unpatched) no longer reaches the ledger month the fixtures write. A merge test that passes
        there passes because it set its own clock, not because the ledger was still in reach."""
        for days in DAYS:
            with self.subTest(days=days):
                out = subprocess.run([sys.executable, "-c", WINDOW, str(days)], cwd=TESTS, capture_output=True, text=True, timeout=120)
                self.assertEqual(out.returncode, 0, out.stderr)
                said = dict(line.split(" ", 1) for line in out.stdout.splitlines())
                self.assertEqual(said["fixture"], "Reviews 2026-11")
                self.assertNotIn(said["fixture"], said["reads"].split("|"), out.stdout)

    def test_the_merge_tests_pass_with_the_clock_one_and_two_months_ahead(self):
        for days in DAYS:
            with self.subTest(days=days):
                self.passes_ahead(days)

    def passes_ahead(self, days):
        compiler = shutil.which("gcc") or shutil.which("cc")
        if compiler:
            self.sweeps_clean(days, compiler)
        run = subprocess.run([sys.executable, "-c", AHEAD, str(days), *NAMED], cwd=TESTS, capture_output=True, text=True,
                             timeout=600, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(run.returncode, 0, run.stderr[-4000:])
        # The four tests the shift doctor named are among them: a renamed class runs none and proves nothing.
        ran = re.search(r"^Ran ([0-9]+) tests?\b", run.stderr, re.M)
        self.assertIsNotNone(ran, run.stderr[-4000:])
        self.assertGreaterEqual(int(ran.group(1)), 4, run.stderr[-4000:])
        for name in FOUR:
            self.assertIn(f"{name.rsplit('.', 1)[1]} ", run.stderr, f"{name} did not run ahead")

    def sweeps_clean(self, days, compiler):
        """The weekly job's own sweep over the named tests: ahead.c preloaded by run.py."""
        with tempfile.TemporaryDirectory() as build:
            library = os.path.join(build, "libahead.so")
            made = subprocess.run([compiler, "-O2", "-Wall", "-Werror", "-shared", "-fPIC", "-o", library,
                                   str(TESTS / "clock_ahead" / "ahead.c"), "-ldl"], capture_output=True, text=True, timeout=120)
            self.assertEqual(made.returncode, 0, made.stderr)
            run = subprocess.run([sys.executable, str(TESTS / "clock_ahead" / "run.py"), "--days", str(days), "--dir", str(TESTS), "--",
                                  sys.executable, "-m", "unittest", "-v", *NAMED], cwd=TESTS, capture_output=True, text=True, timeout=900,
                                 env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "CLOCK_AHEAD_LIB": library})
        # Any count of tests (a test added to Act or InTheTick must not break this one), at least the four named.
        swept = re.search(rf"\b{days} days ahead: ([0-9]+) tests; ([0-9]+) fail for their date alone", run.stdout)
        self.assertIsNotNone(swept, run.stdout[-4000:] + run.stderr[-2000:])
        self.assertGreaterEqual(int(swept.group(1)), 4, run.stdout[-4000:])
        # The narrowed Done when, in the sweep's own words: it names none of the four.
        for name in FOUR:
            self.assertNotIn(name, run.stdout, f"the sweep {days} days ahead names {name}")
        self.assertEqual(swept.group(2), "0", run.stdout[-4000:])
        self.assertEqual(run.returncode, 0, run.stdout[-4000:] + run.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
