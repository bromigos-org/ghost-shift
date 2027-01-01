"""The shift doctor's `merge_queue_unread` check (agentlib/doctor.py): red when the lab merge queue's list of a line is
not GitHub's for ten minutes (2026-12-22: 50 of 61 labelled pull requests read, the rest gone without a word)."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401 - puts scripts/ on the path

from agentlib import doctor, schedules


def check(*rows, status="ok"):
    series = [{"labels": {"repo": repo, "what": what}, "value": value} for repo, what, value in rows]
    return doctor.check_merge_queue_unread({"control_repo": "control", "org": "acme"}, {"schema": 1, "results": {"merge_queue_week": {"status": status, "series": series}}})


class Unread(unittest.TestCase):
    def test_a_line_that_is_not_whole_is_red(self):
        (red,) = check(("agents", "unread_10m", 11), ("lab-infra", "unread_10m", 0), ("agents", "lost_7d", 3))
        self.assertEqual((red.key, red.severity, red.action, red.repo, red.lane, red.facts), ("merge_queue_unread:agents", "block", "ticket", "control", "coordinator", {"repo": "agents"}))
        self.assertIn("11", red.summary)
        for heading in ("## What this is", "## Why it matters", "## If you accept", "## If you decline", "## Size and risk", "## Who raised it", "## Done when"):
            self.assertIn(heading, red.ticket_body)

    def test_nothing_when_it_is_whole_or_the_lab_does_not_answer(self):
        self.assertEqual(check(("agents", "unread_10m", 0)), [])
        self.assertEqual(check(("agents", "unread_10m", 4), status="error"), [])
        self.assertEqual(doctor.check_merge_queue_unread({}, None), [])

    def test_it_is_one_of_the_doctors_checks(self):
        self.assertIn("merge_queue_unread", [name for name, _ in doctor.CHECKS])
        for names in (schedules.DOCTOR_CHECKS, doctor.CONTROL_REPO_CHECKS, doctor.LAB_CHECKS):
            self.assertIn("merge_queue_unread", names)


if __name__ == "__main__":
    unittest.main()
