"""The work start check reads only new ledger lines on a retry (EXAMPLE-1276).

When the run ledger does not show this run's start line yet, the start
check looks again (start_check.LOOK_AGAIN_SECONDS). Each look read the
whole Runs ledger from GitHub (two months, a page per hundred lines) when
the store's copy could not be used. Now the process `remember`s
(agentlib/ledgerread.py): the first look reads the ledger whole, a look
again asks GitHub only for what was written since. What these tests hold:

  * a retry is one `since=` read, and finds the line written in between;
  * the line is held to the same checks as before: one the planner's run
    did not write is refused on a retry too;
  * the start check forgets what it remembered when it ends.

No network: GitHub is a fake."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import start_check  # noqa: E402
from agentlib import ledgerread, runtime, starts  # noqa: E402
from test_starts import ME, TICK, Scene, run_info  # noqa: E402

RUNS_ISSUE = 3


class Retry(unittest.TestCase):
    def setUp(self):
        self.addCleanup(ledgerread.forget)

    def scene(self, **more):
        # The tick wrote its line a moment ago by GitHub's clock: a look again
        # asks for what was written since the last look, ten minutes before it.
        written = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=40)
        scene = Scene("work", written=written, **more)
        lines = scene.gh.comment_map[(fx.CONTROL, RUNS_ISSUE)]
        scene.gh.comment_map[(fx.CONTROL, RUNS_ISSUE)] = []
        scene.reads = []
        real = scene.gh.comments

        def comments(owner, name, number, since=None):
            scene.reads.append((number, since))
            return real(owner, name, number, since=since)

        scene.gh.comments = comments
        # GitHub shows the line only after the first look.
        scene.sleep = lambda _seconds: scene.gh.comment_map.__setitem__((fx.CONTROL, RUNS_ISSUE), lines)
        return scene

    def look(self, scene):
        # The planner's clock is the fixtures' (the ledger's month); GitHub's is the wall's.
        with mock.patch.object(runtime, "now", return_value=fx.NOW):
            return start_check.checked(scene.gh, fx.cfg(), "work", scene.inputs, ME, 1, False, sleep=scene.sleep)

    def test_a_retry_reads_only_the_new_lines_and_finds_the_line(self):
        scene = self.scene()
        ledgerread.remember("", 0)
        line = self.look(scene)
        self.assertEqual((line["kind"], line["run"]), ("start", TICK))
        self.assertEqual([number for number, _ in scene.reads], [RUNS_ISSUE, RUNS_ISSUE])
        self.assertIsNone(scene.reads[0][1], "the first look reads the ledger")
        self.assertIsNotNone(scene.reads[1][1], "the look again asks only for what was written since")

    def test_without_remember_every_look_was_the_whole_ledger(self):
        scene = self.scene()
        self.look(scene)
        self.assertEqual(scene.reads, [(RUNS_ISSUE, None), (RUNS_ISSUE, None)])

    def test_a_line_the_planner_did_not_write_is_refused_on_a_retry_too(self):
        scene = self.scene(tick=run_info(TICK, "tick.yml", "tick", created=fx.NOW - timedelta(minutes=2), branch="other"))
        ledgerread.remember("", 0)
        with self.assertRaises(starts.Refused) as caught:
            self.look(scene)
        self.assertIn("not written by a run of the planner", str(caught.exception))
        self.assertIsNotNone(scene.reads[-1][1])


class Forgets(unittest.TestCase):
    def test_the_start_check_forgets_when_it_ends(self):
        seen = []

        def body(*_args):
            ledgerread.remember("", 0)
            seen.append(ledgerread._MEMO)
            return 0

        with mock.patch.object(start_check, "_main", side_effect=body):
            self.assertEqual(start_check.main(["work"]), 0)
        self.assertEqual(seen, [{}])
        self.assertIsNone(ledgerread._MEMO)
        self.assertIsNone(runtime.STORE_LEDGERS)

    def test_it_forgets_when_it_fails_too(self):
        def body(*_args):
            ledgerread.remember("", 0)
            raise SystemExit(1)

        with mock.patch.object(start_check, "_main", side_effect=body), self.assertRaises(SystemExit):
            start_check.main(["work"])
        self.assertIsNone(ledgerread._MEMO)


if __name__ == "__main__":
    unittest.main()
