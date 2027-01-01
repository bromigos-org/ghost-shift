"""The review cap counts every send-back: the gate's verdicts,
and the second reviewer's, the system's checks', the writer's own contract
checks' and the stand-in check's, one per reviewed commit and run; never an
unavailable reviewer. The findings rounds stay the gate's own. No network.

On 2026-12-08 control#1910 was reviewed or sent back 15 times in a day while
the cap of 6 counted 4 of them; this replays that shape."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import markers, reviewcap, verdict  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

UTC = timezone.utc
START = datetime(2026, 12, 8, 6, tzinfo=UTC)


def entry(n, engine, verdict_="request_changes", error="", run=None, sha=None):
    return markers.ReviewEntry("agents", 1910, sha or f"{n:040x}", verdict_, "high", error=error, at=START + timedelta(minutes=10 * n),
                               run=run or 48000000000 + n, engine=engine)


class Counted(unittest.TestCase):
    def test_every_engines_send_back_counts(self):
        lines = [entry(1, "checks", error="checks"), entry(2, "tests", error="tests"), entry(3, "standins", error="standins"),
                 entry(4, "gate"), entry(5, "second"), entry(6, "gate", "approve")]
        self.assertEqual(reviewcap.used(lines, "agents", 1910), 6)
        # The gate's own count is unchanged: findings rounds and the earlier review read only the gate.
        self.assertEqual(reviewcap.findings_rounds(lines, "agents", 1910), (1, False))
        self.assertEqual([reviewcap.counted(e) for e in lines], [False, False, False, True, False, True])

    def test_the_gate_and_the_second_reviewer_on_one_commit_are_one(self):
        lines = [entry(1, "gate", "approve", run=7, sha="a" * 40), entry(2, "second", run=7, sha="a" * 40)]
        self.assertEqual(reviewcap.used(lines, "agents", 1910), 1)

    def test_an_unavailable_reviewer_never_counts(self):
        lines = [entry(1, "none", "unavailable"), entry(2, "none", "request_changes")]
        self.assertEqual(reviewcap.used(lines, "agents", 1910), 0)

    def test_a_reset_still_starts_the_count_again(self):
        lines = [entry(n, "checks", error="checks") for n in range(1, 8)]
        self.assertEqual(reviewcap.used(lines, "agents", 1910), 7)
        self.assertEqual(reviewcap.used(lines, "agents", 1910, START + timedelta(minutes=45)), 3)

    def test_another_ticket_is_not_counted(self):
        other = markers.ReviewEntry("agents", 2017, "b" * 40, "request_changes", "high", at=START, run=1, engine="tests", error="tests")
        self.assertEqual(reviewcap.used([other], "agents", 1910), 0)


class FromTheLedger(unittest.TestCase):
    def test_lines_as_the_review_job_writes_them(self):
        """A checks refusal, a red contract check and a gate verdict, rendered and read back as the planner reads the ledger."""
        refusal = {"verdict": "request_changes", "risk": "high", "error": "checks",
                   "reasons": ["The system's checks refused the commits: it is a ticket the lead started."]}
        red = {"verdict": "request_changes", "risk": "medium", "error": "tests",
               "reasons": ["[new] Line 1 of the acceptance contract does not hold on these commits."]}
        gate = {"verdict": "request_changes", "risk": "medium", "error": "", "reasons": ["`a.py:3` is wrong."], "reviewed_paths": ["a.py"], "omitted_paths": [],
                "complete": True}
        bodies = [verdict.render_ledger_comment(refusal, "agents", 1910, "a" * 40, "checks", run=11),
                  verdict.render_ledger_comment(red, "agents", 1910, "b" * 40, "tests", run=12),
                  verdict.render_ledger_comment(gate, "agents", 1910, "c" * 40, "gate", run=13)]
        lines = markers.ledger_entries([fx.comment(body, user=ACTIONS_BOT, at=markers.iso(START + timedelta(minutes=n)), id=n + 1)
                                        for n, body in enumerate(bodies)], ACTIONS_BOT)
        self.assertEqual([e.engine for e in lines], ["checks", "tests", "gate"])
        self.assertEqual(reviewcap.used(lines, "agents", 1910), 3)
        self.assertEqual(reviewcap.findings_rounds(lines, "agents", 1910), (1, True))


if __name__ == "__main__":
    unittest.main()
