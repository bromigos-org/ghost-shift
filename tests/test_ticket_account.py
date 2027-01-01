"""A GPT or lab run's account (planner `ticket_account`): its Claude review
spends that account, so it goes to the one with the most headroom under its
pace line. 2026-12-15: in turn from account 1 every tick, a day's GPT starts
took account 1 32 times and account 2 16 times; they read 99% and 93% of
their weeks while accounts 3 and 4 read 10% and 24%."""

from __future__ import annotations

import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import NOW
from agentlib import planner


def week(used, resets_in_hours):
    return {"window": "seven_day", "utilization": used, "resets_at": NOW + timedelta(hours=resets_in_hours)}


def bare(usage, count=4):
    p = planner._Planner.__new__(planner._Planner)
    p.cfg, p.now, p.account_count = fx.cfg(), NOW, count
    p.limited, p.usage, p.usage_five, p.actions = {}, usage, {}, []
    p.running_on, p.reading_now, p.paced_out, p.account_reasons, p.ghost_policy = {}, set(), {}, {}, {}
    return p


# The four accounts of 2026-12-15 06:13Z, and their resets.
DEC15 = {1: week(0.99, 22), 2: week(0.93, 11), 3: week(0.10, 41), 4: week(0.24, 52)}


class TicketAccount(unittest.TestCase):
    def test_it_goes_to_the_account_with_the_most_headroom_not_account_1(self):
        p = bare(DEC15)
        self.assertEqual(p.ticket_account(), 3)

    def test_a_ticks_runs_spread_as_they_add_up(self):
        p = bare({1: week(0.99, 22), 2: week(0.93, 11), 3: week(0.30, 80), 4: week(0.30, 80)})
        taken = [p.ticket_account() for _ in range(6)]
        self.assertEqual(sorted(set(taken)), [3, 4], "neither 1 nor 2 (past their lines), and both 3 and 4")
        self.assertLessEqual(abs(taken.count(3) - taken.count(4)), 1)

    def test_no_account_with_room_takes_them_in_turn_and_the_words_stay_the_starts(self):
        p = bare({a: week(0.99, 22) for a in (1, 2, 3, 4)})
        p.account_reasons = {9: "kept"}
        self.assertEqual([p.ticket_account() for _ in range(5)], [1, 2, 3, 4, 1])
        self.assertEqual((p.account_reasons, p.paced_out), ({9: "kept"}, {}))

    def test_no_account_at_all_is_account_1(self):
        self.assertEqual(bare({}, count=0).ticket_account(), 1)


if __name__ == "__main__":
    unittest.main()
