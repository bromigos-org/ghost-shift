"""The shift doctor's `forge_room` check (agentlib/doctor.py): two ticks in a row that weren't told how many places the
lab's room for models has, and so counted on one (planner.py `forge_place`). It reaches the doctor on each tick's
`Plan cost` line (`forge_room`)."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github  # noqa: F401 - puts scripts/ on the path
from test_plan_cost import ACTIONS_BOT, SAMPLE

import doctor as doctor_script
from agentlib import doctor, plancost, schedules

NOW = datetime(2027, 1, 3, 20, 45, tzinfo=timezone.utc)


def check(*told, **more):
    """The ticks of the last hours, newest first: what each was told (None: its line says nothing of it)."""
    plans = [{"at": doctor.iso(NOW - timedelta(minutes=18 * n)), "outcome": "ok", **({} if room is None else {"forge_room": room})} for n, room in enumerate(told)]
    return doctor.check_forge_room({"control_repo": "control", "plan_outcomes": plans, **more})


class Check(unittest.TestCase):
    def test_two_ticks_in_a_row_are_a_ticket_for_the_coordinator(self):
        for told, ticks in ((("unsaid", "unsaid"), 2), (("unsaid", "unsaid", 8), 2), (("unsaid", None, "unsaid", "unsaid"), 3)):
            with self.subTest(told=told):
                (found,) = check(*told)
                self.assertEqual((found.key, found.check, found.lane, found.action, found.severity, found.repo), ("forge_room", "forge_room", "coordinator", "ticket", "slow", "control"))
                self.assertIn(f"{ticks} ticks in a row, the last at 2027-01-03T20:45:00Z", found.summary)
                self.assertIn("counted on one place", found.ticket_body)

    def test_one_tick_or_one_told_since_is_quiet(self):
        for told in ((), ("unsaid",), ("unsaid", 8, "unsaid", "unsaid"), (8, "unsaid", "unsaid"), (0, 0), (None, None), (None, "unsaid", None)):
            with self.subTest(told=told):
                self.assertEqual(check(*told), [])
        self.assertEqual(doctor.check_forge_room({}), [])

    def test_registered(self):
        self.assertIn("forge_room", [name for name, _check in doctor.CHECKS])
        self.assertIn("forge_room", schedules.DOCTOR_CHECKS)
        self.assertIn("forge_room", doctor.CONTROL_REPO_CHECKS)


class Line(unittest.TestCase):
    def test_the_cost_line_gives_it_back_and_the_doctor_reads_it(self):
        for room, written in (("unsaid", " forge_room=unsaid"), (8, " forge_room=8"), (0, " forge_room=0"), (None, ""), ("<b>", ""), (True, "")):
            with self.subTest(room=room):
                line = plancost.ledger_line(plancost.with_forge_room(SAMPLE, room))
                self.assertEqual(line == plancost.ledger_line(SAMPLE), not written)
                self.assertIn(written, line)
                comments = [{"user": {"login": ACTIONS_BOT}, "body": line}]
                (entry,) = plancost.entries(comments, ACTIONS_BOT)
                self.assertEqual(entry["forge_room"], room if written else None)
                collector = mock.Mock(control_repo="control", now=entry["at"] + timedelta(minutes=5), ledger=lambda *_a, **_k: comments)
                (told,) = doctor_script.Collector.plan_outcomes(collector)
                self.assertEqual(told, {"at": doctor.iso(entry["at"]), "outcome": entry["outcome"], **({"forge_room": room} if written else {})})


if __name__ == "__main__":
    unittest.main()
