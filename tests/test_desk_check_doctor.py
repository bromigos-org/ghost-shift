"""The shift doctor's `desk_check` check (docs/desk-always-on.md, "The
check before every call"): the desk's end-to-end check failing in the lab."""

from __future__ import annotations

import unittest

from agentlib import doctor, schedules


def answer(**series):
    return {"results": {name: {"status": "ok", "series": [{"labels": labels, "value": value} for labels, value in rows]}
                        for name, rows in series.items()}}


GITHUB = {"control_repo": "example/agents", "taken_at": "2026-12-09T11:30:00Z"}
NS = {"namespace": "deskview-bromigos"}


class DeskCheck(unittest.TestCase):
    def test_a_failed_run_is_a_ticket_for_the_lead(self):
        (found,) = doctor.check_desk_check(GITHUB, answer(desk_check_failed_24h=[(NS, 2)], desk_check_last_success_s=[(NS, 600)]))
        self.assertEqual((found.check, found.severity, found.action, found.repo, found.lane), ("desk_check", "block", "ticket", "example/agents", "lead"))
        self.assertEqual(found.key, "desk_check:deskview-bromigos:2026-12-09")
        self.assertIn("2 run(s) of the desk check in `deskview-bromigos` failed", found.summary)
        self.assertIn("## Done when", found.ticket_body)
        self.assertIn("--context default", found.ticket_body)

    def test_a_check_that_stopped_succeeding_is_said(self):
        (found,) = doctor.check_desk_check(GITHUB, answer(desk_check_failed_24h=[(NS, 0)], desk_check_last_success_s=[(NS, 3 * 3600)]))
        self.assertIn("has not succeeded for 3 h", found.summary)

    def test_one_ticket_a_day(self):
        a = doctor.check_desk_check(GITHUB, answer(desk_check_failed_24h=[(NS, 1)]))[0]
        b = doctor.check_desk_check(GITHUB, answer(desk_check_failed_24h=[(NS, 3)]))[0]
        c = doctor.check_desk_check({**GITHUB, "taken_at": "2026-12-10T11:30:00Z"}, answer(desk_check_failed_24h=[(NS, 1)]))[0]
        self.assertEqual((a.key, a.facts), (b.key, b.facts))
        self.assertNotEqual(a.key, c.key)

    def test_nothing_when_fine_or_unanswered(self):
        self.assertEqual(doctor.check_desk_check(GITHUB, answer(desk_check_failed_24h=[(NS, 0)], desk_check_last_success_s=[(NS, 900)])), [])
        self.assertEqual(doctor.check_desk_check(GITHUB, None), [])
        self.assertEqual(doctor.check_desk_check(GITHUB, {"results": {"desk_check_failed_24h": {"status": "error", "reason": "x"}}}), [])

    def test_registered(self):
        self.assertIn("desk_check", dict(doctor.CHECKS))
        self.assertIn("desk_check", schedules.DOCTOR_CHECKS)
        self.assertIn("desk_check", doctor.CONTROL_REPO_CHECKS)
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["desk_check_failed_24h"], ("namespace",))
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["desk_check_last_success_s"], ("namespace",))


if __name__ == "__main__":
    unittest.main()
