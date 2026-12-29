"""The shift doctor's `desk_calls` check (docs/shift-doctor.md): a call
VECTOR was invited to that no desk run joined, and a company whose desk
cannot join any invited call. 2026-12-11: NORTHWIND's founders' call invited
its seat, no desk joined, and nothing said so (the lab never set
`meet.seat`, so the broker's joins never started)."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, schedules

GITHUB = {"control_repo": "agents"}
JOIN = "dsj_" + "a" * 24


def lab(seat=True, joins="on", desk=True, items=(), taken_at="2026-12-11T20:00:00Z"):
    return {"schema": 1, "taken_at": taken_at, "results": {},
            "desk_calls": {"schema": 1, "desk": desk, "seat": seat, "joins": joins, "grace_minutes": 10, "items": list(items)}}


def item(start="2026-12-11T19:00:00Z", state="dispatched", taken=False, join=JOIN):
    return {"join": join, "start": start, "end": "2026-12-11T20:00:00Z", "state": state, "taken": taken}


class DeskCalls(unittest.TestCase):
    def test_registered(self):
        self.assertIn("desk_calls", dict(doctor.CHECKS))
        self.assertIn("desk_calls", schedules.DOCTOR_CHECKS)
        self.assertIn("desk_calls", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("desk_calls", doctor.LAB_CHECKS)

    def test_a_desk_with_no_seat_joins_nothing(self):
        """NORTHWIND on 2026-12-11: a desk, and no `meet.seat` in the broker's Google configuration."""
        (found,) = doctor.check_desk_calls(GITHUB, lab(seat=False, joins="off"))
        self.assertEqual((found.key, found.check, found.severity, found.action, found.repo, found.lane),
                         ("desk_calls:setup:no_seat", "desk_calls", "block", "ticket", "agents", "lead"))
        self.assertIn("meet.seat", found.summary)
        self.assertIn("desk.seat", found.ticket_body)

    def test_joins_that_do_not_run_say_why(self):
        (found,) = doctor.check_desk_calls(GITHUB, lab(joins="no_desk_starter"))
        self.assertEqual(found.key, "desk_calls:setup:no_desk_starter")
        self.assertIn("desk starter", found.summary)

    def test_an_invited_call_no_desk_took(self):
        (found,) = doctor.check_desk_calls(GITHUB, lab(items=[item()]))
        self.assertEqual((found.key, found.facts), (f"desk_calls:{JOIN}", {"join": JOIN, "state": "dispatched"}))
        self.assertIn("no desk run took its ticket", found.summary)
        (missed,) = doctor.check_desk_calls(GITHUB, lab(items=[item(state="missed")]))
        self.assertIn("never dispatched it in time", missed.summary)

    def test_a_joined_cancelled_or_just_begun_call_files_nothing(self):
        self.assertEqual(doctor.check_desk_calls(GITHUB, lab(items=[item(taken=True)])), [])
        self.assertEqual(doctor.check_desk_calls(GITHUB, lab(items=[item(state="cancelled")])), [])
        self.assertEqual(doctor.check_desk_calls(GITHUB, lab(items=[item(start="2026-12-11T19:55:00Z")])), [], "within the grace")

    def test_nothing_without_a_desk_or_the_block(self):
        self.assertEqual(doctor.check_desk_calls(GITHUB, lab(desk=False, seat=False)), [])
        self.assertEqual(doctor.check_desk_calls(GITHUB, {"schema": 1, "results": {}}), [])
        self.assertEqual(doctor.check_desk_calls(GITHUB, None), [])
        self.assertEqual(doctor.check_desk_calls(GITHUB, lab(items=[item(join="not-a-join")])), [])


if __name__ == "__main__":
    unittest.main()
