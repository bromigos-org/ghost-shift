"""The shift doctor's `plan_pace` check (agentlib/planpace.py): a plan on
course to run out before its reset, with the date. On 2026-12-16 the Copilot
plan was on course to end around the 23rd and nothing said so."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # noqa: F401 - puts scripts/ on the path

import doctor as doctor_steps
import schedule
from agentlib import doctor, planpace, schedules

NOW = datetime(2026, 12, 17, 2, 20, tzinfo=timezone.utc)
DAY = timedelta(days=1)


def lab(copilot=None, gemini=None):
    def rows(route, value):
        return {"status": "ok", "series": [{"labels": {"requested_model": route, "api_key_alias": "acme-review-gate"}, "value": value}]}
    series = {}
    if copilot is not None:
        series["copilot_credits_month"] = rows("copilot-gemini-4-neon", copilot)
    if gemini is not None:
        series["gemini_usd_month"] = rows("gemini-4-carbon", gemini)
    return {"results": series}


def data(now=NOW, **more):
    return {"taken_at": doctor.iso(now), "control_repo": "control", "copilot": {"on": True, "plan_credits": 20000, "owner_credits": 2000, "month": "2026-12"},
            "gemini": {"on": True, "monthly_cap_usd": 100, "month": "2026-12"}, **more}


def week(account, used, resets, at=NOW, before=None):
    """An account's reading now, and one a day earlier."""
    rows = [{"account": account, "used": used, "resets": doctor.iso(resets), "at": doctor.iso(at)}]
    return rows if before is None else [{**rows[0], "used": before, "at": doctor.iso(at - DAY)}, *rows]


class Project(unittest.TestCase):
    START, RESETS = datetime(2026, 12, 14, 22, 0, tzinfo=timezone.utc), datetime(2026, 12, 21, 22, 0, tzinfo=timezone.utc)

    def test_the_last_days_pace_counts_before_the_average(self):
        at = self.START + 3 * DAY
        found = planpace.project([(at - DAY, 0.10), (at, 0.40)], self.START, self.RESETS)
        self.assertAlmostEqual(found["pace"], 0.30)
        self.assertEqual(found["runs_out"], at + 2 * DAY)
        self.assertTrue(planpace.early(found))
        calm = planpace.project([(at - DAY, 0.39), (at, 0.40)], self.START, self.RESETS)
        self.assertIsNone(calm["runs_out"], "a burst that is over is not a pace")

    def test_a_busy_afternoon_is_not_a_days_pace(self):
        at = self.START + 3 * DAY
        found = planpace.project([(at - timedelta(hours=3), 0.10), (at, 0.30)], self.START, self.RESETS)
        self.assertIsNone(found["recent"])
        self.assertIsNone(found["runs_out"])

    def test_too_early_too_little_or_just_before_the_reset_says_nothing(self):
        self.assertIsNone(planpace.project([(self.START + timedelta(hours=5), 0.2)], self.START, self.RESETS))
        self.assertIsNone(planpace.project([], self.START, self.RESETS))
        at = self.START + 2 * DAY
        self.assertFalse(planpace.early(planpace.project([(at - DAY, 0.0), (at, 0.05)], self.START, self.RESETS)))
        self.assertFalse(planpace.early(planpace.project([(at, 0.2905)], self.START, self.RESETS)), "it ends within half a day of the reset")

    def test_kept_readings_are_one_every_three_hours_for_four_days(self):
        rows = []
        for hour in range(0, 24 * 7):
            rows = planpace.keep(rows, self.START + timedelta(hours=hour), hour / 1000)
        self.assertLessEqual(len(rows), 33)
        self.assertGreaterEqual(planpace.parse(rows[0][0]), self.START + timedelta(hours=24 * 7 - 1) - planpace.KEEP - planpace.STEP)
        self.assertEqual(planpace.keep("broken", self.START, 0.5), [["2026-12-14T22:00:00Z", 0.5]])


class Check(unittest.TestCase):
    def test_copilot_on_2026_12_16_is_a_ticket_with_the_date(self):
        """About 9,000 credits by the 17th, 2,400 of them in the last day."""
        history = {"copilot": [[doctor.iso(NOW - DAY), 6600 / 18000]]}
        (found,) = doctor.check_plan_pace(data(plan_history=history), lab(copilot=9000))
        self.assertEqual((found.check, found.action, found.repo), ("plan_pace", "ticket", "control"))
        self.assertIn("around 20 December", found.title)
        self.assertEqual(found.key, "plan_pace:copilot:2027-01-01")
        self.assertIn("a day over the last day", found.summary)
        self.assertIn("## Done when", found.ticket_body)
        self.assertNotIn("owner", found.ticket_body.lower().split("## what to do")[1], "never a person's to answer")

    def test_a_month_that_lasts_says_nothing(self):
        history = {"copilot": [[doctor.iso(NOW - DAY), 8800 / 18000]]}
        self.assertEqual(doctor.check_plan_pace(data(plan_history=history), lab(copilot=9000, gemini=8)), [])

    def test_the_chatgpt_week_and_the_gemini_cap(self):
        resets = datetime(2026, 12, 21, 22, 2, tzinfo=timezone.utc)
        found = doctor.check_plan_pace(data(plan_weeks=week(0, 0.60, resets, before=0.30), plan_history={"gemini": [[doctor.iso(NOW - DAY), 0.2]]}),
                                       lab(gemini=50))
        self.assertEqual(sorted(f.facts["plan"] for f in found), ["chatgpt", "gemini"])
        self.assertTrue(all(f.severity == "block" for f in found), "within two days")

    def test_one_full_claude_account_is_normal_and_none_with_room_is_not(self):
        resets = NOW + 3 * DAY
        full, easy = week(1, 0.97, resets, before=0.80), week(2, 0.20, resets, before=0.15)
        self.assertEqual(doctor.check_plan_pace(data(plan_weeks=full + easy, claude_accounts=2), lab()), [])
        both = full + week(2, 0.80, resets + DAY, before=0.50)
        (found,) = doctor.check_plan_pace(data(plan_weeks=both, claude_accounts=2), lab())
        self.assertIn("No Claude account has room", found.title)
        self.assertEqual(len(found.evidence), 2)
        self.assertEqual(doctor.check_plan_pace(data(plan_weeks=both, claude_accounts=3), lab()), [], "an account nobody has read may have room")

    def filling(self, runs=(), hours=4, before=0.30, used=0.54, resets=None):
        """Account 2's week, read by the broker every half hour: `before` some hours ago, `used` now."""
        resets = resets or NOW + 5 * DAY
        steps = int(hours * 2)
        kept = [[doctor.iso(NOW - timedelta(minutes=30 * (steps - n))), before + (used - before) * n / steps] for n in range(steps)]
        return data(claude_accounts=4, plan_history={"account-2": kept}, account_readings=week(2, used, resets),
                    account_spent=[{"account": 2, "at": doctor.iso(NOW - timedelta(hours=1)), "dollars": d} for d in runs])

    def test_an_account_filled_by_a_session_outside_the_runs_is_said_with_the_hour(self):
        """2026-12-16: a coordinator's session and its builders on a workstation took account 2 up some 6 points an hour; its sessions
        would have stopped when it was full, and the doctor knew only of a time when no account at all had room."""
        (found,) = doctor.check_plan_pace(self.filling(runs=[21.0]), lab())
        self.assertEqual((found.key, found.lane, found.severity), ("plan_pace:account-2:2026-12-22", "coordinator", "block"))
        self.assertIn("Claude account 2", found.title)
        self.assertIn("full in about 8 hour(s)", found.summary)
        self.assertIn("up 24 points in 4.0 hours; this company's own runs explain about 1", found.summary)
        self.assertEqual(found.ticket_title, "Claude account 2 is filling from outside this company's runs", "one title while the numbers move")
        self.assertEqual(found.facts, {"plan": "account-2", "resets": doctor.iso(NOW + 5 * DAY)})

    def test_our_own_runs_a_slow_rise_and_a_near_reset_are_not_that(self):
        self.assertEqual(doctor.check_plan_pace(self.filling(runs=[200.0, 150.0]), lab()), [], "our own runs explain it")
        self.assertEqual(doctor.check_plan_pace(self.filling(before=0.52), lab()), [], "two points are within a run still going")
        self.assertEqual(doctor.check_plan_pace(self.filling(hours=1), lab()), [], "an hour is too short to tell")
        later = {**self.filling(), "taken_at": doctor.iso(NOW + timedelta(hours=3))}
        self.assertEqual(doctor.check_plan_pace(later, lab()), [], "nobody has read the account for three hours")
        self.assertEqual(doctor.check_plan_pace(self.filling(resets=NOW + timedelta(hours=10)), lab()), [], "it resets about when it would be full")

    def test_the_accounts_readings_are_kept_between_runs_every_twenty_minutes(self):
        before = {"plan_history": {"account-2": [[doctor.iso(NOW - timedelta(hours=1)), 0.5]]}}
        kept = doctor.plan_history(data(account_readings=week(2, 0.54, NOW + DAY)), None, NOW, before)
        self.assertEqual([share for _, share in kept["account-2"]], [0.5, 0.54])
        again = doctor.plan_history(data(account_readings=week(2, 0.54, NOW + DAY)), None, NOW + timedelta(hours=1), {"plan_history": kept})
        self.assertEqual(len(again["account-2"]), 2, "the same reading is not kept twice")

    def test_what_the_doctor_reads_for_each_account(self):
        collector = doctor_steps.Collector(None, "acme", [], NOW, lab_repo="lab", control_repo="control")
        accounts = [{"number": 1, "utilization": None}, {"number": 2, "utilization": 0.54, "window": "seven_day", "resets_at": "2026-12-22T17:00:00Z", "as_of": "2026-12-17T02:10:00Z"},
                    {"number": 3, "utilization": 0.2, "window": "five_hour", "resets_at": "2026-12-17T05:00:00Z", "as_of": "2026-12-17T02:10:00Z"}]
        collector.status_feed = lambda: ({"accounts": accounts}, "")
        self.assertEqual(collector.account_readings(), [{"account": 2, "used": 0.54, "resets": "2026-12-22T17:00:00Z", "at": "2026-12-17T02:10:00Z"}])
        line = {"tokens": {"input": 1000, "output": 50000, "cache_read": 2_000_000, "cache_write": 100_000}, "at": NOW - timedelta(hours=1)}
        collector.ledger = lambda name, since: []
        with mock.patch("agentlib.markers.spent_entries", return_value=[{**line, "account": 2}, {**line, "account": 0}, {**line, "account": None},
                                                                        {**line, "account": 2, "at": NOW - timedelta(hours=12)}]):
            self.assertEqual(collector.account_spent(), [{"account": 2, "at": doctor.iso(line["at"]), "dollars": 2.304}], "our Claude runs of the last hours")
        collector.status_feed = lambda: (None, "unread")
        self.assertEqual(collector.account_readings(), [])

    def test_no_lab_no_readings_no_finding(self):
        self.assertEqual(doctor.check_plan_pace(data(), None), [])
        self.assertEqual(doctor.check_plan_pace({}, None), [])

    def test_it_runs_every_hour_in_the_control_repository_and_keeps_its_history(self):
        self.assertIn("plan_pace", schedules.DOCTOR_CHECKS)
        self.assertIn("plan_pace", [name for name, _ in doctor.CHECKS])
        self.assertIn("plan_pace", doctor.CONTROL_REPO_CHECKS)
        saved = {"state": {"plan_history": {"copilot": [[doctor.iso(NOW - DAY), 6600 / 18000]]}}}
        findings, _problems, state, _ = schedule.doctor_view(data(checks=["plan_pace"]), saved, lab(copilot=9000))
        self.assertEqual([f.check for f in findings], ["plan_pace"])
        self.assertEqual(len(state["plan_history"]["copilot"]), 2)


if __name__ == "__main__":
    unittest.main()
