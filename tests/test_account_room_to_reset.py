"""Which Claude account a start takes, by its room an hour until its reset
(planner `account_need`, `account_order`, `outside_rate`).

The order before this one was the share of its pace line used, so an account
just reset (its line the 5-point margin, its use 0) went first. On 2026-12-15
account 2 reset at 17:00 UTC and took every start while account 3 ended its
week at 75% (12-16 23:00) and account 4 at 88% (12-17 10:00), their room
unspent. And use from outside our runs (the owner's and the builders' Claude
Code, another company's fleet) counted only as a reading: from 12-17 23:53 to
12-19 00:11 account 1 went from 46% to 100% and account 2 to 96% with none of
our runs on them, days before their resets (22 and 23 December).
"""

from __future__ import annotations

import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import NOW
from agentlib import planner


def reading(used, resets_in_hours, written_hours_ago=0.0, source=None):
    line = {"window": "seven_day", "utilization": used, "resets_at": NOW + timedelta(hours=resets_in_hours),
            "written": NOW - timedelta(hours=written_hours_ago), "run": 1}
    if source:
        line["source"] = source
    return line


def spent(account, before, after, hours_ago):
    return {"account": account, "family": "claude", "run": 1, "repo": "app", "issue": 1, "tokens": {},
            "windows": {"seven_day": (before, after)}, "at": NOW - timedelta(hours=hours_ago)}


def planner_with(usage, history=None, spent_lines=(), count=None):
    gh = fx.FakeGitHub()
    gh.add_repo("app")
    p = planner._Planner(fx.cfg(), gh, NOW, count or len(usage), ())
    p.usage = dict(usage)
    p.usage_history = {a: list(lines) for a, lines in (history or {}).items()}
    p.spent_lines = list(spent_lines)
    return p


class RoomToReset(unittest.TestCase):
    def test_room_a_reset_soon_would_lose_goes_before_a_fresh_week(self):
        # 2026-12-15 17:00 UTC, in shape: 2 just reset, 3 and 4 a day or two from theirs with room left.
        p = planner_with({1: reading(0.99, 11), 2: reading(0.0, 168), 3: reading(0.60, 30), 4: reading(0.70, 41)})
        self.assertEqual(p.pick_account("app", 1), 3, p.account_reasons)

    def test_a_ticks_starts_move_on_as_the_room_is_taken(self):
        p = planner_with({1: reading(0.05, 160), 2: reading(0.60, 30)})
        taken = []
        for issue in range(1, 8):
            account = p.pick_account("app", issue)
            taken.append(account)
            p.actions.append({"type": "work", "account": account, "family": "claude"})
        # 2 has 25 points for 30 hours (0.8 an hour), 1 has 80 for 160 (0.5): 2 first, until its room an hour falls to 1's.
        self.assertEqual(taken[:5], [2] * 5)
        self.assertIn(1, taken[5:])

    def test_equal_room_and_reset_keep_turns(self):
        p = planner_with({1: reading(0.10, 100), 2: reading(0.10, 100), 3: reading(0.10, 100)})
        p.last_account = 1
        self.assertEqual(p.pick_account("app", 1), 2)

    def test_use_outside_our_runs_that_fills_the_week_first_leaves_the_account_to_it(self):
        # Account 1 in shape, 2026-12-18: our reading 30% a day ago, Anthropic's 50% now (under its
        # pace line of 60%), none of our runs since: at 0.8 points an hour it is full days before its reset.
        p = planner_with({1: reading(0.50, 76, source="plan"), 2: reading(0.30, 120)},
                         history={1: [reading(0.30, 76, written_hours_ago=24)]})
        self.assertAlmostEqual(p.outside_rate(1), 0.20 / 24, places=6)
        self.assertEqual(p.pick_account("app", 1), 2)
        self.assertIn("use outside our runs (0.8 points an hour)", p.paced_out[1])
        ok, _resets, why = p.account_room(1)
        self.assertFalse(ok, why)

    def test_our_own_runs_are_never_charged_to_the_outside(self):
        history = {1: [reading(0.10, 100, written_hours_ago=24), reading(0.25, 100, written_hours_ago=12)]}
        runs = [spent(1, 0.10, 0.20, 20), spent(1, 0.20, 0.30, 10), spent(1, 0.28, 0.40, 1)]
        p = planner_with({1: reading(0.40, 100)}, history=history, spent_lines=runs)
        self.assertEqual(p.outside_rate(1), 0.0)
        # A run of another account, or one before the window, is not ours here.
        p.spent_lines = [spent(2, 0.10, 0.40, 5), spent(1, 0.0, 0.30, 30)]
        self.assertAlmostEqual(p.outside_rate(1), 0.30 / 24, places=6)

    def test_overlapping_runs_count_once(self):
        # 10% to 40% in a day; two runs that overlapped each saw 10% to 20%: the other twenty points are the outside's.
        p = planner_with({1: reading(0.40, 75)}, history={1: [reading(0.10, 75, written_hours_ago=24)]},
                         spent_lines=[spent(1, 0.10, 0.20, 12), spent(1, 0.10, 0.20, 11)])
        self.assertAlmostEqual(p.outside_rate(1), 0.20 / 24, places=6)
        ok, _resets, why = p.account_room(1)
        self.assertFalse(ok, "40% and 0.83 points an hour for 75 hours is past 98%")
        self.assertIn("use outside our runs", why, "under its pace line: refused for the outside's use")

    def test_a_run_of_ours_still_out_is_not_the_outside(self):
        history = {1: [reading(0.20, 100, written_hours_ago=24), reading(0.22, 100, written_hours_ago=3)]}
        p = planner_with({1: reading(0.32, 100)}, history=history)
        p.in_flight = [(1, NOW - timedelta(hours=2), "app", 7)]
        self.assertAlmostEqual(p.outside_rate(1), 0.02 / 24, places=6, msg="from 22% on, the run's")
        p.in_flight = [(2, NOW - timedelta(hours=2), "app", 7)]
        self.assertAlmostEqual(p.outside_rate(1), 0.12 / 24, places=6, msg="a run on another account is not this one's")
        p.usage[1] = reading(0.32, 100, written_hours_ago=1)
        p.in_flight = [(1, NOW - timedelta(minutes=30), "app", 7)]
        self.assertAlmostEqual(p.outside_rate(1), 0.12 / 23, places=6, msg="one started after the latest reading had no part in it")

    def test_outside_use_since_an_old_reading_counts(self):
        # Read at 47% twelve hours ago, the outside at a point an hour, 40 hours to the reset: 99% by then, not 87%.
        history = {1: [reading(0.23, 40, written_hours_ago=36)]}
        p = planner_with({1: reading(0.47, 40, written_hours_ago=12)}, history=history)
        self.assertAlmostEqual(p.outside_rate(1), 0.01, places=6)
        ok, _resets, why = p.account_room(1)
        self.assertFalse(ok)
        self.assertIn("takes it to 99%", why)

    def test_no_reading_within_the_window_says_nothing_of_the_outside(self):
        p = planner_with({1: reading(0.30, 100, written_hours_ago=30)}, history={1: [reading(0.10, 100, written_hours_ago=31)]})
        self.assertEqual(p.outside_rate(1), 0.0)

    def test_a_first_start_that_would_pass_the_cap_is_not_made(self):
        self.assertIsNone(planner_with({1: reading(0.84, 30)}).pick_account("app", 1), "84% and a run of 2: 86%")
        self.assertEqual(planner_with({1: reading(0.83, 30)}).pick_account("app", 1), 1, "83% and a run of 2: 85%")
        p = planner_with({1: reading(0.81, 30)})
        p.actions = [{"type": "work", "account": 1, "family": "claude"}]
        self.assertTrue(p.account_room(1)[0], "81% and two runs of 2 is 85% exactly, not 85.00000000000001%")

    def test_a_run_that_ended_after_the_latest_reading_is_still_ours(self):
        p = planner_with({1: reading(0.40, 100, written_hours_ago=1)}, history={1: [reading(0.20, 100, written_hours_ago=24)]},
                         spent_lines=[spent(1, 0.20, 0.45, 0.5)])
        self.assertEqual(p.outside_rate(1), 0.0)

    def test_this_ticks_starts_never_take_an_account_past_its_cap(self):
        p = planner_with({1: reading(0.80, 30)})
        taken = []
        for issue in range(1, 6):
            account = p.pick_account("app", issue)
            taken.append(account)
            if account:
                p.actions.append({"type": "work", "account": account, "family": "claude"})
        self.assertEqual(taken, [1, 1, None, None, None], "80%, 82%, 84%: a third would be 86%")
        self.assertIn("with the runs on it that no reading counts yet", p.account_reasons[1])

    def test_outside_use_counts_against_the_room_an_hour(self):
        # Both 30% with 100 hours left; 1's owner adds 0.3 points an hour: 2 goes first.
        history = {1: [reading(0.228, 100, written_hours_ago=24)]}
        p = planner_with({1: reading(0.30, 100), 2: reading(0.30, 100)}, history=history)
        p.last_account = 2
        self.assertGreater(p.outside_rate(1), 0)
        self.assertTrue(p.account_room(1)[0], "0.3 an hour for 100 hours stays under 85%")
        self.assertEqual(p.pick_account("app", 1), 2)

    def test_under_an_hour_of_readings_says_nothing_of_the_outside(self):
        p = planner_with({1: reading(0.50, 100)}, history={1: [reading(0.20, 100, written_hours_ago=0.5)]})
        self.assertEqual(p.outside_rate(1), 0.0)

    def test_a_reading_of_an_earlier_week_is_not_a_base(self):
        p = planner_with({1: reading(0.50, 100)}, history={1: [reading(0.05, -10, written_hours_ago=20)]})
        self.assertEqual(p.outside_rate(1), 0.0)
        p.usage_history[1].append(reading(0.05, 100, written_hours_ago=20))
        self.assertGreater(p.outside_rate(1), 0.0, "the same reading in this week is one")

    def test_a_reset_minutes_away_is_measured_in_minutes(self):
        # 3 points for 15 minutes (12 an hour) before 5 points for an hour.
        p = planner_with({1: reading(0.82, 0.25), 2: reading(0.80, 1)})
        self.assertGreater(p.account_need(1), p.account_need(2))

    def test_a_gpt_or_lab_runs_account_follows_the_same_order(self):
        p = planner_with({1: reading(0.99, 11), 2: reading(0.0, 168), 3: reading(0.60, 30), 4: reading(0.70, 41)})
        self.assertEqual(p.ticket_account(), 3)

    def test_an_account_being_read_goes_after_one_with_a_reading(self):
        p = planner_with({1: reading(0.40, 100)}, count=2)
        p.running_on = {2: 1}
        self.assertEqual(p.ticket_account(), 1, "2 has no reading and a run on it now: it is being read")

    def test_an_unread_account_is_read_once_then_waits_its_reading(self):
        p = planner_with({1: reading(0.40, 100)}, count=2)
        self.assertEqual([p.ticket_account() for _ in range(3)], [2, 1, 1], "2 is read by the first; the rest go by room")


if __name__ == "__main__":
    unittest.main()
