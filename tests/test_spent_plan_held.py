"""A ChatGPT plan that refused a run stays held until its reset, and a fix
round whose family's plan is out goes to the other family (planner `gpt_rest`,
`fix_elsewhere`; markers `gpt_last_refusal`).

On 2026-12-22 the plan read 98% of a week to 26 December at 16:15 UTC. From
21:21 it refused every run ("exceeded retry limit, last status: 429 Too Many
Requests", no reset named). Each refusal rested it for a guess of 15 to 60
minutes, so fix rounds of lab-infra#1342 and lab-infra#1753 were each started four
times and wrote nothing, while Claude had room.
"""

from __future__ import annotations

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW
from agentlib import markers, storesources
from test_writer_shares import Base, cfg, plan_usage

WEEK_END = NOW + timedelta(days=4)


def refusal(minutes_ago, rest=60, issue=5):
    at = NOW - timedelta(minutes=minutes_ago)
    return fx.comment(markers.account_line(0, at, f"work app#{issue}", fx.work_run("app", issue), until=at + timedelta(minutes=rest)),
                      user=fx.ACTIONS_BOT, at=markers.iso(at))


def through(minutes_ago, run=77):
    return fx.comment(markers.spent_line(0, run, "app", 6, {"input": 10, "output": 1}, {}), user=fx.ACTIONS_BOT, at=fx.ago(minutes=minutes_ago))


class Ledger(Base):
    def read(self, *lines, **over):
        self.gh.state_issue("Accounts", 1, list(lines))
        return self.planner_for(cfg(**over))


class HeldToItsReset(Ledger):
    def reading(self, used, minutes_ago, resets=WEEK_END):
        return plan_usage(used, resets=resets, when=NOW - timedelta(minutes=minutes_ago))

    def test_an_older_reading_never_overrules_a_newer_refusal(self):
        # Refused two hours ago, the guess of an hour long over, the reading of 98% older than it.
        p = self.read(self.reading(0.98, 420), refusal(120))
        self.assertEqual(p.gpt_until, WEEK_END)
        self.assertIn(f"GPT has no room until {markers.iso(WEEK_END)}", p.gpt_ready(fix=True))

    def test_while_the_guess_still_runs_too(self):
        self.assertEqual(self.read(self.reading(0.98, 420), refusal(10)).gpt_until, WEEK_END)

    def test_a_reading_after_it_with_room_ends_the_rest(self):
        p = self.read(self.reading(0.98, 420), refusal(120), self.reading(0.99, 30))
        self.assertIsNone(p.gpt_until)
        self.assertEqual(p.gpt_ready(fix=True), "")
        self.assertIn("99% of its week", p.gpt_ready(), "a new attempt still keeps to the caps")
        self.assertEqual(self.read(refusal(120), self.reading(1.0, 30)).gpt_until, WEEK_END, "a full window is no room")

    def test_a_run_that_got_through_ends_it(self):
        self.assertEqual(self.read(self.reading(0.98, 420), refusal(120), through(30)).gpt_ready(fix=True), "")
        self.assertNotEqual(self.read(self.reading(0.98, 420), through(150), refusal(120)).gpt_ready(fix=True), "", "before the refusal says nothing")

    def test_the_reset_ends_it(self):
        p = self.read(self.reading(0.98, 420, resets=NOW - timedelta(minutes=20)), refusal(120))
        self.assertIsNone(p.gpt_until)
        self.assertEqual((p.gpt_one_asks, p.gpt_ready(fix=True)), (False, ""))
        p = self.read(self.reading(0.98, 420, resets=NOW - timedelta(minutes=2)), refusal(10))
        self.assertIsNone(p.gpt_until, "a guess past the reset ends with it")

    def test_a_reset_the_refusal_named_is_believed(self):
        self.assertEqual(self.read(self.reading(0.90, 420), refusal(30, rest=180)).gpt_until, NOW + timedelta(minutes=150))
        self.assertIsNone(self.read(self.reading(0.90, 420), refusal(200, rest=180)).gpt_until)

    def test_a_limit_a_minute_is_not_the_plans(self):
        p = self.read(self.reading(0.90, 420), refusal(5, rest=2))
        self.assertEqual((p.gpt_until, p.gpt_one_asks), (None, False))

    def test_a_line_no_run_of_ours_wrote_holds_nothing(self):
        at = NOW - timedelta(minutes=30)
        bad = fx.comment(markers.account_line(0, at, "work app#5", fx.schedule_run("morning"), until=at + timedelta(hours=1)), user=fx.ACTIONS_BOT, at=markers.iso(at))
        self.assertIsNone(self.read(self.reading(0.98, 420), bad).gpt_until)

    def test_a_waiting_review_keeps_the_refusals_own_rest(self):
        p = self.read(self.reading(0.98, 420), refusal(10))
        with mock.patch.object(p, "review_family", return_value="claude"):
            self.assertEqual(p.review_reset("app", 5), NOW + timedelta(minutes=50))
            p = self.read(self.reading(0.98, 420), refusal(120))
        with mock.patch.object(p, "review_family", return_value="claude"):
            self.assertIsNone(p.review_reset("app", 5), "another plan's gate may answer before the 26th")


class NoResetKnown(Ledger):
    def test_the_guess_then_one_run_at_a_time(self):
        for lines in ((refusal(10),), (plan_usage(0.30, resets=WEEK_END, when=NOW - timedelta(hours=7)), refusal(10))):
            self.assertEqual(self.read(*lines).gpt_until, NOW + timedelta(minutes=50))
        p = self.read(refusal(120))
        self.assertIsNone(p.gpt_until)
        self.assertEqual(p.gpt_ready(fix=True), "", "the first one asks")
        p.actions.append({"type": "work", "repo": "app", "issue": 9, "family": "gpt"})
        self.assertIn("one run is asking", p.gpt_ready(fix=True))
        p.actions.clear()
        p.in_flight = [(1, NOW - timedelta(minutes=5), "app", 9)]
        p.run_lines = [{"kind": "start", "repo": "app", "issue": 9, "family": "gpt"}]
        self.assertIn("one run is asking", p.gpt_ready())
        p.run_lines[0]["family"] = "claude"
        self.assertEqual(p.gpt_ready(fix=True), "")

    def test_nothing_refused_asks_nothing(self):
        p = self.read(through(30))
        p.actions.append({"type": "work", "repo": "app", "issue": 9, "family": "gpt"})
        self.assertEqual((p.gpt_one_asks, p.gpt_ready(fix=True)), (False, ""))


class AFixRoundElsewhere(Ledger):
    def out(self, *more, labels=("agent-ready",), **over):
        self.gh.add_issue("app", 5, labels=labels)
        return self.read(plan_usage(0.98, resets=WEEK_END, when=NOW - timedelta(hours=7)), refusal(120), *more, **over)

    def test_gpts_goes_to_claude(self):
        p = self.out()
        family, account, waits = p.writer_for("app", 5, keep="gpt", fix=True)
        self.assertEqual((family, account is not None, waits), ("claude", True, ""))
        self.assertEqual(p.choice_code, "plan_room")
        self.assertIn("GPT wrote it and its plan is out: Claude makes this fix round", p.choice)

    def test_it_keeps_to_the_lines_of_a_new_attempt(self):
        p = self.out(fx.usage(1, 0.90), fx.usage(2, 0.99))
        self.assertEqual(p.writer_for("app", 5, keep="gpt", fix=True)[:2], ("gpt", None))

    def test_a_rule_that_names_the_writer_keeps_it(self):
        self.assertEqual(self.out(labels=("agent-ready", "model:gpt")).writer_for("app", 5, keep="gpt", fix=True)[:2], ("gpt", None))
        p = self.out()
        with mock.patch.object(p, "one_family", return_value="gpt"):
            family, account, waits = p.writer_for("app", 5, keep="gpt", fix=True)
        self.assertEqual((family, account), ("gpt", None))
        self.assertIn("GPT has no room until", waits)
        self.assertEqual(p.writer_for(p.control, 0, keep="gpt", fix=True)[:2], ("gpt", None), "an item with no issue: its paths are not known here")
        self.assertEqual(p.writer_for("app", 0, keep="gpt", fix=True)[0], "claude")

    def test_claudes_goes_to_gpt_and_canon_never_does(self):
        self.gh.add_issue("app", 5, labels=("agent-ready",))
        self.gh.add_issue("app", 6, labels=("agent-ready", "canon"))
        p = self.read(work_gpt_claude_labels=("canon",))
        p.limited = {1: NOW, 2: NOW}
        self.assertEqual(p.writer_for("app", 5, keep="claude", fix=True)[0::2], ("gpt", ""))
        self.assertEqual(p.writer_for("app", 6, keep="claude", fix=True)[:2], ("claude", None))

    def test_with_its_own_plan_in_it_stays(self):
        self.gh.add_issue("app", 5, labels=("agent-ready",))
        self.assertEqual(self.read().writer_for("app", 5, keep="gpt", fix=True)[0], "gpt")
        self.assertEqual(self.read().writer_for("app", 5, keep="claude", fix=True)[0], "claude")


class ThePlansPage(unittest.TestCase):
    def test_the_refusal_is_newer_than_the_reading(self):
        accounts = {"gpt_until": "2026-12-26T21:59:35Z", "gpt_refused_at": "2026-12-23T00:02:21Z",
                    "gpt_usage": {"seven_day": {"utilization": 0.98, "resets_at": "2026-12-26T21:59:35Z", "as_of": "2026-12-22T16:15:06Z"}}}
        (gpt,) = storesources.plan_events("example-co", {"generated_at": "2026-12-23T01:00:00Z"}, {"accounts": accounts}, None)
        self.assertEqual((gpt["payload"]["state"], gpt["payload"]["until"], gpt["payload"]["as_of"], gpt["payload"]["used_pct"]),
                         ("resting", "2026-12-26T21:59:35Z", "2026-12-23T00:02:21Z", 98))


if __name__ == "__main__":
    unittest.main()
