"""Ready work does not wait while a Claude account has room it will not need
(planner `writer_for`, `lasts_until`, `week_cap`, `run_cost`).

On 2026-12-22 17 ready tickets waited with "no Claude account is free for it
(limits reported in the last 5 h)". Account 2 read 22% of a week a few hours
old, over its pace line of 9%, while account 1's week reset 3.7 hours later;
account 3 read 46%, 22.7 hours before its reset, and was booked to 74% by
starts counted at 2% each that cost about 0.1%. The rule the pace line is for
stays: from 2026-12-04 every account stood at its cap at once, for days.
"""

from __future__ import annotations

import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import NOW
from agentlib import planner
from test_account_room_to_reset import planner_with, reading, spent
from test_writer_lanes import Base, cfg


def booked(p, account, starts):
    p.actions += [{"type": "work", "account": account, "family": "claude"}] * starts


def cheap(p, cost=0.002):
    p._run_cost = cost
    return p


class LastsUntilAnotherPlan(unittest.TestCase):
    def ask(self, p, account=1):
        p.stretching = True
        try:
            return p.account_room(account)
        finally:
            p.stretching = False

    def the_day(self):
        """2026-12-22 16:20 PT: 1 at its limit until 3.7 hours on; 2 as above, all of it use from outside; 4 at its cap."""
        p = cheap(planner_with({1: reading(1.0, 3.7), 2: reading(0.22, 160.7), 3: reading(0.90, 40), 4: reading(1.0, 33.7)},
                               history={2: [reading(0.0, 160.7, written_hours_ago=7)]}))
        p.limited, p.limited_until = {1: NOW, 4: NOW}, {1: NOW + timedelta(hours=3.7), 4: NOW + timedelta(hours=33.7)}
        return p

    def test_the_pace_line_alone_still_holds_it(self):
        p = self.the_day()
        self.assertIsNone(p.pick_account("app", 1))
        self.assertIn("22% of its week, over its pace line of 9%", p.paced_out[2])

    def test_over_its_line_it_takes_the_start_when_it_lasts_past_another_reset(self):
        p = self.the_day()
        ok, _resets, why = self.ask(p, 2)
        self.assertTrue(ok, why)   # 63 points at 3.1 and 0.2 an hour: 19 hours, and account 1 is back in 3.7
        self.assertIn("the next plan's reset at", p.stretched[2])

    def test_not_past_the_point_where_it_would_run_out_first(self):
        p = self.the_day()
        taken = 0
        while self.ask(p, 2)[0]:
            booked(p, 2, 1)
            taken += 1
            self.assertLess(taken, 500)
        # n runs an hour at 0.2 and the outside's 3.1 use up what is left just before account 1 is back.
        self.assertGreater(taken, 24)
        used = 0.22 + (taken + 1) * 0.002
        self.assertLess(used, 0.85)
        self.assertLessEqual((0.85 - used) / (0.22 / 7 + (taken + 1) * 0.002), 3.8)
        self.assertIn("and it lasts", self.ask(p, 2)[2])

    def test_every_reset_days_away_holds_them_all(self):
        # 2026-12-04 in shape: every account well over its line, each spent in about a day, no reset for days.
        weeks = {a: reading(0.60 + a / 100, 90 + a * 6) for a in (1, 2, 3, 4)}
        p = cheap(planner_with(weeks, history={a: [reading(0.20, 90 + a * 6, written_hours_ago=10)] for a in weeks}))
        self.assertEqual([self.ask(p, a)[0] for a in weeks], [False] * 4)

    def test_its_own_reset_counts_when_it_is_first(self):
        # The others reset days later: 4 points at 1 an hour last past a reset in 3 hours, not past one in 5.
        def p(hours, used):
            p = cheap(planner_with({1: reading(used, hours), 2: reading(1.0, 90), 3: reading(1.0, 120)},
                                   history={1: [reading(used - 0.24, hours, written_hours_ago=24)]}))
            p.cfg = cfg(work_gpt_model="", writers_account_week_pct=98, writers_account_pace_margin_pct=0)
            return p
        for hours, lasts, words in ((3, True, "past its own reset at"), (5, False, "not to its own reset at")):
            with self.subTest(hours=hours):
                account = p(hours, 0.94)
                got, said = account.lasts_until(1, account.usage[1], 0.94, 0.0)
                self.assertEqual(got, lasts, said)
                self.assertIn(words, said)

    def test_a_plan_alone_is_held_only_where_it_would_run_out_before_its_reset(self):
        self.assertTrue(self.ask(cheap(planner_with({1: reading(0.30, 160)})))[0], "55 points at 0.2 an hour")
        held = self.ask(cheap(planner_with({1: reading(0.80, 160)})))
        self.assertFalse(held[0])
        self.assertIn("not to its own reset at", held[2])

    def test_the_chatgpt_plans_reset_counts_only_where_ghosts_write_on_it(self):
        p = cheap(planner_with({1: reading(0.80, 160)}))   # 25 hours: not to its own reset
        p.gpt_usage = {"seven_day": reading(0.98, 5)}
        self.assertEqual(self.ask(p)[0], bool(p.cfg.work_gpt_model))
        p.cfg = cfg()
        self.assertTrue(p.cfg.work_gpt_model)
        self.assertTrue(self.ask(p)[0])

    def test_its_cap_and_its_five_hours_never_give_way(self):
        p = cheap(planner_with({1: reading(0.86, 100), 2: reading(0.10, 2)}))
        self.assertFalse(self.ask(p)[0])
        p = cheap(planner_with({1: reading(0.30, 160), 2: reading(0.10, 2)}))
        self.assertTrue(self.ask(p)[0])
        p.usage_five = {1: {"window": "five_hour", "utilization": 0.80, "resets_at": NOW + timedelta(hours=1), "written": NOW}}
        self.assertFalse(self.ask(p)[0])

    def test_runs_out_now_count_in_its_pace(self):
        p = cheap(planner_with({1: reading(0.80, 100), 2: reading(1.0, 10)}), 0.01)
        self.assertFalse(self.ask(p)[0], "4 points left at 1 an hour, 10 hours to go")
        p = cheap(planner_with({1: reading(0.70, 100), 2: reading(1.0, 10)}), 0.01)
        self.assertTrue(self.ask(p)[0])
        p.in_flight = [(1, NOW - timedelta(minutes=20), "app", n) for n in (7, 8)]
        p.usage[1]["written"] = NOW
        self.assertFalse(self.ask(p)[0], "15 points at 3 an hour")


class WritersAskedAgain(Base):
    """The whole choice: GPT and the lab first, then an account over its line, and the reason either way."""

    def planner(self, *readings):
        self.gh.state_issue("Accounts", 1, [fx.usage(a, used, resets=NOW + timedelta(hours=hours)) for a, (used, hours) in enumerate(readings, start=1)])
        p = self.planner_for(cfg(writers_account_pace_margin_pct=5), accounts=len(readings))
        p.gpt_until = NOW + timedelta(hours=30)
        return cheap(p)

    def test_a_ticket_nobody_has_room_for_goes_to_the_account_that_lasts(self):
        self.add(1, title="Count the open items once")
        p = self.planner((0.97, 4), (0.22, 160))
        self.assertEqual(p.writer_for("app", 1), ("claude", 2, ""))
        self.assertIn("no other writer has room: account 2: 22% of its week, over its pace line", p.choice)
        self.assertFalse(p.stretching)

    def test_gpt_with_room_still_goes_first(self):
        self.add(1, title="Count the open items once")
        p = self.planner((0.97, 4), (0.22, 160))
        p.gpt_until = None
        self.assertEqual(p.writer_for("app", 1)[0], "gpt")

    def test_a_ticket_for_gpt_by_name_never_moves(self):
        self.add(1, labels=("agent-ready", "model:gpt"))
        family, account, waits = self.planner((0.97, 4), (0.22, 160)).writer_for("app", 1)
        self.assertEqual((family, account), ("gpt", None))
        self.assertIn("GPT has no room", waits)

    def test_the_wait_says_each_accounts_own_reason(self):
        self.add(1, title="Count the open items once")
        p = self.planner((0.90, 100), (0.80, 120))   # 5 points at 0.2 an hour: 25 hours, and account 1 is 100 away
        family, account, waits = p.writer_for("app", 1)
        self.assertEqual((family, account), ("claude", None))
        self.assertIn("no Claude account is free for it (account 1: 90% of its week (new attempts stop at 85%", waits)
        self.assertIn("account 2: 80% of its week, over its pace line of 34%", waits)
        self.assertIn("not to the next plan's reset at", waits)
        self.assertNotIn("limits reported", waits)

    def test_a_reported_limit_is_said_with_its_end(self):
        p = self.planner((0.90, 100), (0.60, 120))
        p.limited, p.limited_until = {1: NOW}, {1: NOW + timedelta(hours=3)}
        p.pick_account("app", 1)
        self.assertIn("(account 1: at its limit until 2026-", p.no_account_reason())
        self.assertIn("; account 2: 60% of its week", p.no_account_reason())

    def test_the_ready_line_names_them_too(self):
        self.gh.add_issue("app", 1, labels=("agent-ready",))
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.90, resets=NOW + timedelta(hours=100))])
        plan = planner.build_plan(cfg(work_gpt_model="", writers_account_pace_margin_pct=5), self.gh, NOW, account_count=1)
        self.assertIn("No writer with room: account 1: 90% of its week", plan["ready_held"]["line"])


class TheLastDay(unittest.TestCase):
    def test_the_cap_rises_over_the_last_day_and_no_sooner(self):
        p = planner_with({1: reading(0.5, 100)})
        for hours, cap in ((100, 0.85), (24, 0.85), (12, 0.915), (0.01, 0.98)):
            with self.subTest(hours=hours):
                self.assertAlmostEqual(p.week_cap(reading(0.5, hours)), cap, places=3)
        self.assertEqual(p.week_cap({}), 0.85)

    def test_a_business_that_set_its_own_cap_higher_keeps_it(self):
        p = planner_with({1: reading(0.5, 100)})
        p.cfg = cfg(writers_account_week_pct=100)
        self.assertEqual(p.week_cap(reading(0.5, 1)), 1.0)

    def test_room_left_on_the_last_day_is_used(self):
        self.assertEqual(cheap(planner_with({1: reading(0.90, 6)})).pick_account("app", 1), 1)
        self.assertIsNone(cheap(planner_with({1: reading(0.90, 30)})).pick_account("app", 1))
        self.assertIsNone(cheap(planner_with({1: reading(0.98, 1)})).pick_account("app", 1))

    def test_use_from_outside_is_held_against_the_cap_at_the_reset(self):
        # Account 3 on 2026-12-22: half a point an hour from outside for 22.7 hours, on 74%: 85.4% by its reset.
        def p(used, day):
            return cheap(planner_with({1: reading(used, 22.7)}, history={1: [reading(used - day, 22.7, written_hours_ago=24)]}))
        self.assertEqual(p(0.74, 0.12).pick_account("app", 1), 1)
        filling = p(0.74, 0.28)
        self.assertIsNone(filling.pick_account("app", 1), "100% by its reset")
        self.assertIn("new attempts stop at 98%", filling.account_reasons[1])
        self.assertIsNone(p(0.87, 0.0).pick_account("app", 1), "over its cap of today, 86%")


class WhatARunCosts(unittest.TestCase):
    @staticmethod
    def half_day(account, hours_ago, runs, before, after):
        step = (after - before) / runs
        return [spent(account, before + step * n, before + step * (n + 1), hours_ago) for n in range(runs)]

    def lines(self, *costs):
        return [line for n, cost in enumerate(costs) for line in self.half_day(1 + n % 4, 24 * (n + 1), 20, 0.10, 0.10 + 20 * cost)]

    def test_nine_in_ten_half_days_rounded_up(self):
        self.assertAlmostEqual(planner_with({}, spent_lines=self.lines(*[0.0008] * 9, 0.005), count=4).run_cost(), 0.001)
        self.assertAlmostEqual(planner_with({}, spent_lines=self.lines(0.0008, 0.0009, 0.0011, 0.0015), count=4).run_cost(), 0.002)

    def test_runs_that_overlapped_count_their_rise_once(self):
        lines = [spent(a, 0.10, 0.14, 24 * a) for a in (1, 2, 3, 4) for _ in range(20)]
        self.assertAlmostEqual(planner_with({}, spent_lines=lines, count=4).run_cost(), 0.002)

    def test_too_little_to_measure_keeps_the_setting(self):
        p = planner_with({}, spent_lines=self.lines(0.0008, 0.0009, 0.001) + self.half_day(4, 100, 19, 0.1, 0.11), count=4)
        self.assertAlmostEqual(p.run_cost(), p.claude_order()["run_cost_tenths"] / 1000)

    def test_a_run_that_really_costs_more_is_booked_at_more(self):
        self.assertAlmostEqual(planner_with({}, spent_lines=self.lines(*[0.03] * 5), count=4).run_cost(), 0.03)

    def test_never_nothing(self):
        self.assertAlmostEqual(planner_with({}, spent_lines=self.lines(*[0.0] * 5), count=4).run_cost(), 0.001)


if __name__ == "__main__":
    unittest.main()
