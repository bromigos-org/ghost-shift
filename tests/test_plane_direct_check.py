"""The shift doctor's `plane_direct` check (agentlib/doctor.py): a whole
day of ticks whose "From the item itself (shadow)" counts were all `same`
files the switch-on ticket for `tickets.plane.direct`, once, while it is off.
The counts reach it on each tick's `Plan cost` line (`pd_*`)."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401 - puts scripts/ on the path

from agentlib import doctor, plancost, schedules

END = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)


def day(n=144, every=10, **counts):
    """Ticks every `every` minutes up to 03:00Z, newest first, each with these counts."""
    found = {"same": 2, "edited": 0, "other": 0, **counts}
    return [{"run": i, "at": (END - timedelta(minutes=every * i)).strftime("%Y-%m-%dT%H:%M:%SZ"), **found} for i in range(n)]


def check(ticks, switch="off"):
    return doctor.check_plane_direct({"plane_direct_ticks": ticks, "plane_direct_switch": switch, "control_repo": "control",
                                      "taken_at": "2026-12-15T03:05:00Z"})


class Check(unittest.TestCase):
    def test_a_whole_day_all_same_files_the_switch_once(self):
        (ticket,) = check(day())
        self.assertEqual((ticket.key, ticket.check, ticket.action, ticket.repo, ticket.lane, ticket.facts),
                         ("plane_direct:switch", "plane_direct", "ticket", "control", "coordinator", {"switch": "direct"}))
        self.assertLessEqual(len(ticket.ticket_title), 70)
        for heading in ("## What this is", "## Why it matters", "## If you accept", "## If you decline", "## Size and risk", "## Who raised it",
                        "## Details for whoever does the work", "## Done when"):
            self.assertIn(heading, ticket.ticket_body)
        self.assertIn("+    direct: true", ticket.ticket_body, "the one-line change")
        self.assertIn("compared 288 ready item(s)", ticket.summary)

    def test_any_item_not_the_same_holds_it(self):
        for change in ({"edited": 1}, {"other": 1}):
            ticks = day()
            ticks[40] = dict(ticks[40], **change)
            self.assertEqual(check(ticks), [], change)

    def test_not_before_a_whole_day_enough_ticks_and_items(self):
        self.assertEqual(check(day(n=100)), [], "under a day")
        self.assertEqual(check(day(n=12, every=120)), [], "too few ticks")
        self.assertEqual(check(day(n=30, every=50, same=0)), [], "nothing compared")
        self.assertEqual(len(check(day(n=24, every=60, same=1))), 1, "a tick an hour with an item each is enough")

    def test_never_while_on_or_without_plane(self):
        self.assertEqual(check(day(), switch="on"), [])
        self.assertEqual(check(day(), switch=""), [])
        self.assertEqual(doctor.check_plane_direct({}), [])

    def test_it_is_registered(self):
        self.assertIn("plane_direct", [name for name, _ in doctor.CHECKS])
        self.assertIn("plane_direct", schedules.DOCTOR_CHECKS)
        self.assertIn("plane_direct", doctor.CONTROL_REPO_CHECKS)


class Line(unittest.TestCase):
    def test_the_cost_line_gives_the_counts_back(self):
        from test_plan_cost import ACTIONS_BOT, SAMPLE
        cost = plancost.with_plane_direct(SAMPLE, {"same": 5, "edited": 1})
        line = plancost.ledger_line(cost)
        self.assertIn(" pd_same=5 pd_edited=1 pd_other=0 ", line)
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line}], ACTIONS_BOT)
        self.assertEqual(entry["plane_direct"], {"same": 5, "edited": 1, "other": 0})
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": plancost.ledger_line(SAMPLE)}], ACTIONS_BOT)
        self.assertIsNone(entry["plane_direct"], "a tick that compared nothing, or a line from before")
        self.assertEqual(plancost.with_plane_direct(SAMPLE, {}), SAMPLE)
        self.assertEqual(plancost.with_plane_direct(SAMPLE, None), SAMPLE)


if __name__ == "__main__":
    unittest.main()
