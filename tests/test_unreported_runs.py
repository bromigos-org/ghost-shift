"""The plans' pace counts the runs in flight their readings do not count
yet (planner `unreported`). 2026-12-14 to 15: account 4 read 24% for sixteen
hours with no new reading and was 88% at the next; Claude accounts ran hot
while the ChatGPT plan read 3-9% of its week. A reading lags its runs by
their length, so every start in between ranked by the old one."""

from __future__ import annotations

import unittest
from datetime import timedelta

import dataclasses

import fake_github as fx
from fake_github import NOW
from agentlib import planner


def week(used, resets_in_hours, written_hours_ago=1):
    return {"window": "seven_day", "utilization": used, "resets_at": NOW + timedelta(hours=resets_in_hours),
            "written": NOW - timedelta(hours=written_hours_ago)}


def start(repo, issue, family="claude", account=1):
    return {"kind": "start", "repo": repo, "issue": issue, "family": family, "account": account}


def bare(usage, gpt=None, flights=(), lines=()):
    p = planner._Planner.__new__(planner._Planner)
    p.cfg, p.now, p.account_count = dataclasses.replace(fx.cfg(), work_gpt_model="gpt-test"), NOW, 4
    p.limited, p.usage, p.usage_five, p.actions = {}, usage, {}, []
    p.running_on, p.reading_now, p.paced_out, p.account_reasons, p.ghost_policy = {}, set(), {}, {}, {}
    p.gpt_usage = {"seven_day": gpt} if gpt else {}
    p.run_lines, p.in_flight, p.shared_in = list(lines), list(flights), None
    return p


class Unreported(unittest.TestCase):
    def test_runs_started_after_the_reading_count_and_older_ones_do_not(self):
        lines = [start("app", n, account=2) for n in (1, 2, 3)] + [start("app", 9, "gpt", 2)]
        flights = [(2, NOW - timedelta(minutes=30), "app", 1), (2, NOW - timedelta(minutes=20), "app", 2),
                   (2, NOW - timedelta(hours=3), "app", 3), (2, NOW - timedelta(minutes=10), "app", 9)]
        p = bare({2: week(0.0, 160, written_hours_ago=1)}, gpt=week(0.09, 145, written_hours_ago=2), flights=flights, lines=lines)
        self.assertEqual(p.unreported("claude", 2), 2, "the run of three hours ago is in the reading already")
        self.assertEqual(p.unreported("gpt"), 1)

    def test_a_just_reset_account_takes_a_few_runs_then_is_over_its_pace_line(self):
        """Account 2 at 0% just after its reset: its line is the margin alone
        (5 points); three runs in flight on it (2 points each) put it over."""
        lines = [start("app", n, account=2) for n in (1, 2, 3)]
        flights = [(2, NOW - timedelta(minutes=10), "app", n) for n in (1, 2, 3)]
        p = bare({2: week(0.0, 167)}, flights=flights[:2], lines=lines)
        self.assertTrue(p.account_room(2)[0], "two in flight: still under its line")
        p = bare({2: week(0.0, 167)}, flights=flights, lines=lines)
        ok, _resets, why = p.account_room(2)
        self.assertFalse(ok)
        self.assertIn("over its pace line", why)

    def test_the_shared_ticket_goes_to_gpt_once_claudes_runs_in_flight_pass_its_share(self):
        """2026-12-15: the ChatGPT plan at 9% of a week a day old (line 19%),
        account 2 at 0% just reset: with the reading alone Claude takes every
        shared ticket; with its runs in flight counted, GPT takes its share."""
        gpt = week(0.09, 147, written_hours_ago=0.5)
        usage = {1: week(0.99, 9), 2: week(0.0, 167), 3: week(0.80, 28), 4: week(0.88, 39)}
        self.assertEqual(bare(usage, gpt=gpt).room_family(), "claude")
        lines = [start("app", n, account=2) for n in (1, 2)]
        flights = [(2, NOW - timedelta(minutes=10), "app", n) for n in (1, 2)]
        self.assertEqual(bare(usage, gpt=gpt, flights=flights, lines=lines).room_family(), "gpt")

    def test_another_businesss_runs_on_a_shared_account_count_too(self):
        """2026-12-15: NORTHWIND shares accounts 1 to 4; account 4 went from 24%
        to 88% of its week in a day while Bromigos's planner saw 4 runs on it."""
        p = bare({4: week(0.24, 39, written_hours_ago=2)})
        p.shared_in = [(4, NOW - timedelta(minutes=m)) for m in (10, 30, 50)] + [(4, NOW - timedelta(hours=3)), (3, NOW - timedelta(minutes=5))]
        self.assertEqual(p.unreported("claude", 4), 3, "the run from before the reading and account 3's are not account 4's now")
        self.assertEqual(p.unreported("gpt"), 0)

    def test_gpt_runs_in_flight_count_toward_its_own_line(self):
        gpt = week(0.17, 147, written_hours_ago=1)
        lines = [start("app", n, "gpt") for n in range(1, 13)]
        flights = [(1, NOW - timedelta(minutes=10), "app", n) for n in range(1, 13)]
        self.assertEqual(bare({}, gpt=gpt).gpt_ready(), "")
        self.assertIn("over its pace line", bare({}, gpt=gpt, flights=flights, lines=lines).gpt_ready())


if __name__ == "__main__":
    unittest.main()
