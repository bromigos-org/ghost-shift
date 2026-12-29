"""New cards a day made from stopped tickets (the shift doctor's `stopped_cards`;
docs/shift-doctor.md). 2026-12-18: 771 stopped tickets had made 1,237 new
cards since 2 December, 47% of all the engine wrote, and nothing said so."""

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

import doctor as doctor_steps
from agentlib import doctor, schedules, trackeritems


def day(made, every=300, rests=0):
    return {"all": every, "refiled": made - rests, "rests": rests}


def check(*days):
    return doctor.check_stopped_cards({"taken_at": "2026-12-18T20:00:00Z", "control_repo": "agents", "stopped_cards": list(days)})


class Check(unittest.TestCase):
    def test_it_alarms_on_a_climb_and_on_a_high_day(self):
        (found,) = check(day(208, 460, 140), day(134), day(134), day(73), day(19), day(25), day(82), day(62))
        self.assertIn("208 new cards in the last day (68 filed again, 140 the rest of a narrowed ticket), 45% of all new cards", found.summary)
        self.assertIn("208, 134, 134, 73", found.evidence[1])
        self.assertEqual(len(check(day(70), *[day(30)] * 7)), 1, "more than half as many again as the week before")
        self.assertEqual(check(day(70), *[day(60)] * 7), [], "an ordinary day")
        self.assertEqual(check(day(40), *[day(5)] * 7), [], "never under the floor")
        self.assertEqual(len(check(day(160), *[day(150)] * 7)), 1, "a high day is said even when every day is high")

    def test_unread_or_misshapen_says_nothing(self):
        for days in (None, [], [{"all": 1}], ["x"]):
            self.assertEqual(doctor.check_stopped_cards({"stopped_cards": days}), [])

    def test_it_runs(self):
        self.assertIn("stopped_cards", dict(doctor.CHECKS))
        self.assertIn("stopped_cards", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("stopped_cards", schedules.DOCTOR_CHECKS)


class Gathered(unittest.TestCase):
    def test_each_item_counts_once_on_the_day_it_was_written(self):
        def line(key, hours):
            return fx.comment(trackeritems.comment("plane", "lead:unstick", fx.TICK_RUN, trackeritems.item(key, "T", "A title", "text"), "x"),
                              user=ACTIONS_BOT, at=fx.ago(hours=hours))
        steps = doctor_steps.Collector(mock.Mock(), "acme", [], NOW, control_repo="control")
        comments = [line("unstick/app/1", 2), line("unstick/app/1", 1), line("unstick/app/1/follow", 3), line("unstick/app/2/follow12", 30),
                    line("finding/a/20261126", 4), line("unstick/app/9", 24 * 9)]
        with mock.patch.object(steps, "ledger", return_value=comments) as read:
            days = steps.stopped_cards()
        self.assertEqual(read.call_args.args, ("Tracker", NOW - timedelta(days=8)))
        self.assertEqual(days[:3], [{"all": 3, "refiled": 1, "rests": 1}, {"all": 1, "refiled": 0, "rests": 1}, {"all": 0, "refiled": 0, "rests": 0}])
        with mock.patch.object(steps, "ledger", return_value=[]):
            self.assertIsNone(steps.stopped_cards(), "not read: nothing is claimed")


if __name__ == "__main__":
    unittest.main()
