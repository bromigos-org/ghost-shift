"""A ghost is not woken again within an hour on a ticket that is unchanged
(control#6490, ticket 3303; VECTOR's narrowing of 2026-12-25).

What wakes a ghost on a stopped ticket is the planner offering it to VECTOR,
the lead ghost (agentlib/unstickplan.py `unstick_cards`, and `lead_may`, the
list VECTOR is asked about). After VECTOR started a ticket again once, a stop
that comes back with the ticket as it was leaves VECTOR only `narrow` or
`drop`, and the planner holds the card back until `unstick.restart_wait(1)`
(one hour, agentlib/unstick.py `RESTART_WAITS`) has passed since that restart.
`self.now - last < restart_wait` holds it, so 59 min 59 s is held and exactly
60 min is offered.

These tests change nothing in the planner; they read what the default branch
does, with tests/test_unstick.py's own fixtures (the repository's
fake_github.FakeGitHub), as tests/test_unstick.py uses them. tests/test_planner.py
stays as it is.
"""

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx

from agentlib import markers, unstick

import test_unstick as tu

CARD = "app#12"


class WakeHour(unittest.TestCase):
    """A ticket stopped on the review cap, started again once by VECTOR's
    ruling, and stopped again: its title and text never change here."""

    setUp, stopped, ledger, plan = tu.Planned.setUp, tu.Planned.stopped, tu.Planned.ledger, tu.Planned.plan

    def restarted(self, since: timedelta) -> dict:
        self.setUp()
        self.stopped()
        self.ledger(tu.ledger_line(card=CARD, move="rule", at=markers.iso(fx.NOW - since)))
        return self.plan()

    def as_filed(self) -> tuple:
        (item,) = self.gh.items["app"]
        return item["title"], item["body"]

    def assert_not_woken(self, since: timedelta):
        p = self.restarted(since)
        self.assertEqual(p["unstick_queue"], [], f"VECTOR is offered nothing {since} after its restart")
        self.assertNotIn(CARD, p["lead_may"] or [], f"nor asked about it {since} after its restart")

    def assert_woken(self, since: timedelta) -> dict:
        p = self.restarted(since)
        (entry,) = p["unstick_queue"]
        self.assertEqual((entry["card"], entry["moves"]), (CARD, ["narrow", "drop"]), f"offered {since} after its restart")
        self.assertIn("started again once and stopped again", entry["stop"])
        self.assertIn(CARD, p["lead_may"])
        self.assertEqual((entry["title"], entry["text"]), self.as_filed(), "the ticket as it was filed, unchanged")
        self.assertEqual(self.as_filed(), (tu.TITLE, "The parser drops a file's last line."))
        return entry

    def test_not_woken_again_within_the_hour_when_the_ticket_is_unchanged(self):
        for since in (timedelta(minutes=1), timedelta(minutes=30), timedelta(minutes=59, seconds=59)):
            with self.subTest(since=since):
                self.assert_not_woken(since)

    def test_woken_again_at_the_hour_and_after(self):
        for since in (timedelta(hours=1), timedelta(hours=1, minutes=1), timedelta(hours=3)):
            with self.subTest(since=since):
                self.assert_woken(since)


class NoHourNoHold(WakeHour):
    """With the hour taken out (`RESTART_WAITS` set to zero), the same card
    within the hour is offered at once: the hold above is the hour's doing,
    not something else in the fixture."""

    def test_without_the_hour_the_card_is_offered_at_once(self):
        with mock.patch.object(unstick, "RESTART_WAITS", (timedelta(0), timedelta(0))):
            for since in (timedelta(minutes=1), timedelta(minutes=59, seconds=59)):
                with self.subTest(since=since):
                    self.assert_woken(since)


# Only its own case runs in NoHourNoHold; WakeHour runs the rest.
for _name in [n for n in dir(WakeHour) if n.startswith("test_")]:
    if _name not in NoHourNoHold.__dict__:
        setattr(NoHourNoHold, _name, None)


if __name__ == "__main__":
    unittest.main()
