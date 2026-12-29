"""No progress goes to the lead (reviewcap.no_progress, planner `progress_stop`,
unstick class `no_progress`; docs/how-it-works.md, "No progress goes to the lead").

From 6 to 8 December 2026 northwind-admin#531 was sent back 76 times on 10
commits, the same red tests each time, over 37 starts and 78 writer runs
(118M tokens), and nothing merged. Now two send-backs in a row that bring
nothing new (the same commit again, a commit verify refused as unchanged, or
the same findings again) stop the attempts, and the lead narrows, splits or
closes the ticket with the findings that stand.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import planner, reviewcap, unstick
from agentlib.markers import ReviewEntry

T0 = datetime(2026, 12, 7, 5, 0, tzinfo=timezone.utc)
A, B, C = "1" * 40, "2" * 40, "3" * 40
RED = "The repository's tests failed before review: `pnpm exec vitest run` exited 1 after 42.1 s"


def sendback(sha, run, minutes, reasons=(RED,), error="tests", engine="tests", verdict="request_changes", repo="northwind-admin", issue=531):
    return ReviewEntry(repo, issue, sha, verdict, "medium", error, [f"[new] {r}" for r in reasons], T0 + timedelta(minutes=minutes), "", run, engine)


class NoProgress(unittest.TestCase):
    def count(self, entries, since=None):
        return reviewcap.no_progress(entries, "northwind-admin", 531, since)

    def test_the_same_commit_sent_back_again_is_no_progress(self):
        streak, stands = self.count([sendback(A, 1, 0), sendback(A, 2, 30), sendback(A, 3, 60)])
        self.assertEqual(streak, 2)
        self.assertIn(RED, stands[0])

    def test_new_commits_with_the_same_red_tests_are_no_progress(self):
        # The numbers in a finding (a duration) and its state word do not make it new.
        again = RED.replace("42.1", "39.8")
        self.assertEqual(self.count([sendback(A, 1, 0), sendback(B, 2, 30, (again,)), sendback(C, 3, 60)])[0], 2)

    def test_a_new_commit_with_new_findings_is_progress(self):
        entries = [sendback(A, 1, 0), sendback(A, 2, 30), sendback(B, 3, 60, ("Another test failed: test_admin_tools",))]
        self.assertEqual(self.count(entries)[0], 0)

    def test_verify_refusing_an_unchanged_commit_is_no_progress(self):
        unchanged = sendback(B, 2, 30, ("no change since commit 222222222222 was sent back (tests, 2026-12-07 05:00 UTC): ...",), error="checks", engine="checks")
        self.assertEqual(self.count([sendback(A, 1, 0, ("first",)), unchanged])[0], 1)

    def test_an_approval_ends_the_run(self):
        entries = [sendback(A, 1, 0), sendback(A, 2, 30), sendback(A, 3, 40, (), error="", engine="gate", verdict="approve"), sendback(B, 4, 60)]
        self.assertEqual(self.count(entries)[0], 0)

    def test_the_gate_and_the_second_reviewer_on_one_commit_are_one_round(self):
        entries = [sendback(A, 1, 0, ("x",), error="", engine="gate"), sendback(A, 1, 1, ("y",), error="", engine="second")]
        self.assertEqual(self.count(entries)[0], 0)

    def test_unavailable_reviewers_and_other_tickets_do_not_count(self):
        entries = [sendback(A, 1, 0), sendback(A, 2, 30, (), error="engine", engine="none", verdict="unavailable"), sendback(A, 3, 60, issue=532)]
        self.assertEqual(self.count(entries)[0], 0)

    def test_a_reset_starts_the_count_again(self):
        entries = [sendback(A, 1, 0), sendback(A, 2, 30), sendback(A, 3, 60)]
        self.assertEqual(self.count(entries, since=T0 + timedelta(minutes=45))[0], 0)


class TheLeadActs(unittest.TestCase):
    def fake(self, entries, policy=True, reset=None):
        return SimpleNamespace(
            cfg=SimpleNamespace(limit=lambda key: {"max_no_progress_rounds": 2}[key], allowed_actors=["nick"], bot_login="bot"),
            verdicts=lambda repo, issue: entries, unstick_reset_at=lambda repo, issue: reset,
            gh=SimpleNamespace(comments=lambda org, repo, issue: []), org="northwindinc", unstick_policy=object() if policy else None)

    def test_two_rounds_with_nothing_new_stop_with_the_findings_for_vector(self):
        me = self.fake([sendback(A, 1, 0), sendback(A, 2, 30), sendback(A, 3, 60)])
        why, stands = planner._Planner.progress_stop(me, "northwind-admin", 531)
        self.assertIn("made no progress in 2 send-backs in a row", why)
        self.assertIn("VECTOR narrows, splits or closes it", why)
        self.assertIn("The findings that stand:", stands)
        self.assertEqual(unstick.classify(f"The agent has stopped on this issue: {why}.{stands}"), "no_progress")

    def test_below_the_limit_it_carries_on(self):
        me = self.fake([sendback(A, 1, 0), sendback(A, 2, 30)])
        self.assertEqual(planner._Planner.progress_stop(me, "northwind-admin", 531), ("", ""))

    def test_the_lead_may_only_narrow_or_drop_it(self):
        self.assertEqual(unstick.allowed(0, True, "no_progress"), ("narrow", "drop"))
        self.assertIn("no_progress", unstick.CLASSES)


if __name__ == "__main__":
    unittest.main()
