"""The shift doctor's `owner_answers` check (docs/shift-doctor.md): an answer
of the owner's with nothing done since.

Business-neutral: every fixture here is made up."""

import unittest
from datetime import timedelta

from fake_github import NOW

from agentlib import doctor, schedules


def github(*hours):
    return {"taken_at": doctor.iso(NOW), "control_repo": "agents", "schedule_filing": {"owner_answers": [
        {"ref": f"ACME-{n}", "title": "Sell in one country only", "at": doctor.iso(NOW - timedelta(hours=h)), "lane": "needs-owner"}
        for n, h in enumerate(hours, 31)]}}


class OwnerAnswers(unittest.TestCase):
    def test_two_hours_with_nothing_done_is_urgent_and_the_coordinators(self):
        (found,) = doctor.check_owner_answers(github(31, 1, 3))
        self.assertEqual((found.severity, found.action, found.lane, found.repo, found.facts), ("block", "ticket", "coordinator", "agents", {"items": ["ACME-31", "ACME-33"]}))
        self.assertIn("2 answers of the owner's with nothing done since, the oldest 31 h ago", found.title)
        self.assertIn("ACME-31 Sell in one country only", found.ticket_body)

    def test_nothing_late_nothing_said(self):
        self.assertEqual(doctor.check_owner_answers(github(1, 2)), [])
        self.assertEqual(doctor.check_owner_answers(github()), [])
        self.assertEqual(doctor.check_owner_answers({"taken_at": doctor.iso(NOW), "schedule_filing": {"owner_answers": None}}), [], "not read")

    def test_it_is_on_every_list(self):
        self.assertIn(("owner_answers", doctor.check_owner_answers), doctor.CHECKS)
        self.assertIn("owner_answers", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("owner_answers", schedules.DOCTOR_CHECKS)


if __name__ == "__main__":
    unittest.main()
