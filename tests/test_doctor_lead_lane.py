"""The shift doctor's `lead_lane` check (docs/shift-doctor.md): an issue on
the lead's lane that nothing decided for more than an hour is reported. On
1 Dec 2026 five sat there for up to five hours (brodec#505, lab#344 and
bromigOS#278 split into parts, bromigOS#279 parked, bromigOS#288 stopped),
because the lead decides only the proposals in its triage feed."""

from __future__ import annotations

import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import doctor, schedules

TAKEN = "2026-12-01T08:25:00Z"


def lane(*items, unread=""):
    return {"taken_at": TAKEN, "lead_lane": {"items": list(items), "unread": unread}}


def issue(repo, number, updated):
    return {"repo": repo, "number": number, "title": "A ticket", "updated_at": updated, "url": f"https://example.test/{repo}/issues/{number}"}


class LeadLane(unittest.TestCase):
    def test_tonights_five_are_reported_and_a_fresh_one_is_not(self):
        found = doctor.check_lead_lane(lane(issue("brodec", 505, "2026-12-01T06:03:12Z"), issue("lab", 344, "2026-12-01T06:03:15Z"),
                                            issue("bromigOS", 278, "2026-12-01T02:47:58Z"), issue("bromigOS", 279, "2026-12-01T05:23:10Z"),
                                            issue("bromigOS", 288, "2026-12-01T07:18:58Z"), issue("bromigOS", 300, "2026-12-01T08:00:00Z")))
        self.assertEqual([f.key for f in found], ["lead_lane:brodec#505", "lead_lane:lab#344", "lead_lane:bromigos#278",
                                                  "lead_lane:bromigos#279", "lead_lane:bromigos#288"])
        self.assertIn("for 5 h with no decision", found[2].summary)
        self.assertTrue(all(f.severity == "slow" and f.action == "none" for f in found))

    def test_an_unread_lane_says_so(self):
        (found,) = doctor.check_lead_lane(lane(unread="the search for the lead's lane failed"))
        self.assertEqual((found.key, found.severity), ("lead_lane:unread", "info"))
        self.assertEqual(doctor.check_lead_lane({"taken_at": TAKEN}), [])

    def test_it_is_registered(self):
        self.assertIn(("lead_lane", doctor.check_lead_lane), doctor.CHECKS)
        self.assertIn("lead_lane", schedules.DOCTOR_CHECKS)


if __name__ == "__main__":
    unittest.main()
