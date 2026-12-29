"""Work moves to a plan with room at a limit, and the ChatGPT plan's room is
read before a start (control#5496).

1. Kept work carried on is a new attempt. When the family that wrote its
   attempt is out (GPT resting at its limit, or every Claude account
   benched), it goes to the other of Claude and GPT when that one has room,
   as a fix round already does (`fix_elsewhere`), before the lab or a wait.
   On 14 December tickets waited on a resting ChatGPT plan while Claude had
   room.
2. The broker's own reading of the ChatGPT plan (its `gpt_usage`, read from
   the gateway before the tick; account 0 to the planner) counts as the plan's reading when it
   is newer than the ledger's: a plan a person's own chats filled since the
   last review run is no longer drawn for (since 14 December ChatGPT and
   Codex share one allowance with the owner's chats).
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW
from agentlib import markers, planner
from test_spent_plan_held import Ledger, WEEK_END, refusal
from test_writer_shares import cfg, plan_usage

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import lead_tick  # noqa: E402
import plan as plan_script  # noqa: E402
import test_lead_steps as lead_steps  # noqa: E402  (its HTTP stand-in for the broker; a module, so its tests are not run twice)

# The broker's own code, for the answer it serves (as tests/test_groom_tick.py imports it).
with mock.patch.object(sys, "path", [os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "broker"), *sys.path]):
    import broker  # noqa: E402


class CarriedOnWorkMoves(Ledger):
    def gpt_out(self, *more, labels=("agent-ready",), **over):
        self.gh.add_issue("app", 5, labels=labels)
        return self.read(plan_usage(0.98, resets=WEEK_END, when=NOW - timedelta(hours=7)), refusal(120), *more, **over)

    def test_gpts_carried_on_work_goes_to_claude_with_room(self):
        p = self.gpt_out()
        family, account, waits = p.writer_for("app", 5, keep="gpt")
        self.assertEqual((family, account is not None, waits), ("claude", True, ""))
        self.assertEqual(p.choice_code, "plan_room")
        self.assertIn("GPT wrote it and its plan is out: Claude carries on its kept work", p.choice)

    def test_claudes_carried_on_work_goes_to_gpt_with_room(self):
        self.gh.add_issue("app", 5, labels=("agent-ready",))
        p = self.read()
        p.limited = {1: NOW, 2: NOW}
        family, account, waits = p.writer_for("app", 5, keep="claude")
        self.assertEqual((family, waits), ("gpt", ""))
        self.assertIn("Claude wrote it and its plan is out: GPT carries on its kept work", p.choice)

    def test_a_plan_only_at_its_caps_is_not_resting(self):
        """Claude accounts past their caps but benched by no limit: the work
        keeps its family, as before (tests/test_writer_shares.py)."""
        self.gh.add_issue("app", 5, labels=("agent-ready",))
        p = self.read(fx.usage(1, 0.90), fx.usage(2, 0.99))
        self.assertFalse(p.resting("claude"))
        self.assertEqual(p.writer_for("app", 5, keep="claude")[:2], ("claude", None))
        p.limited = {1: NOW, 2: NOW}
        self.assertTrue(p.resting("claude"))

    def test_the_other_family_goes_before_the_lab(self):
        p = self.gpt_out(work_local_model="hive", work_local_when_out=True)
        self.assertEqual(p.writer_for("app", 5, keep="gpt")[0], "claude")

    def test_with_both_out_it_still_waits_or_goes_to_the_lab(self):
        p = self.gpt_out(fx.usage(1, 0.99), fx.usage(2, 0.99))
        family, account, waits = p.writer_for("app", 5, keep="gpt")
        self.assertEqual((family, account), ("gpt", None))
        self.assertIn("GPT has no room until", waits)

    def test_a_rule_that_names_the_writer_keeps_it(self):
        p = self.gpt_out(labels=("agent-ready", "model:gpt"))
        self.assertEqual(p.writer_for("app", 5, keep="gpt")[:2], ("gpt", None))
        p = self.gpt_out()
        with mock.patch.object(p, "one_family", return_value="gpt"):
            self.assertEqual(p.writer_for("app", 5, keep="gpt")[:2], ("gpt", None))

    def test_with_its_own_plan_in_it_stays(self):
        self.gh.add_issue("app", 5, labels=("agent-ready",))
        self.assertEqual(self.read().writer_for("app", 5, keep="gpt")[0], "gpt")
        self.assertEqual(self.read().writer_for("app", 5, keep="claude")[0], "claude")


def gpt_reading(used, window="seven_day", resets=None, read=None):
    return {"account": 0, "window": window, "utilization": used, "resets_at": resets or NOW + timedelta(days=2),
            "read_at": read or NOW - timedelta(minutes=2)}


class ThePlansReadingBeforeAStart(Ledger):
    def planner_with(self, usage, *lines):
        self.gh.state_issue("Accounts", 1, list(lines))
        p = planner._Planner(cfg(), self.gh, NOW, 2, ())
        p.usage_in = usage
        p.load_runs()
        p.load_repos()
        p.load_ledgers()
        return p

    def test_a_newer_reading_from_the_broker_is_the_plans(self):
        """The ledger read the plan at 10% six hours ago; the broker reads it at
        97% now: GPT has no room for a new attempt. Without the broker's
        reading the same ledger leaves room, so only the reading can say no."""
        ledger = plan_usage(0.10, resets=WEEK_END, when=NOW - timedelta(hours=6))
        self.assertEqual(self.planner_with(None, ledger).gpt_ready(), "", "the ledger alone leaves room")
        p = self.planner_with([gpt_reading(0.97, resets=WEEK_END)], ledger)
        self.assertEqual(p.gpt_ready(), f"GPT has no room until {markers.iso(WEEK_END)} (the plan at 97% of its week; new attempts stop at 85%)")
        self.assertEqual((p.gpt_usage["seven_day"]["utilization"], p.gpt_usage["seven_day"]["source"]), (0.97, "plan"))

    def test_an_older_one_leaves_the_ledgers(self):
        p = self.planner_with([gpt_reading(0.97, resets=WEEK_END, read=NOW - timedelta(hours=8))],
                              plan_usage(0.10, resets=WEEK_END, when=NOW - timedelta(hours=6)))
        self.assertEqual(p.gpt_usage["seven_day"]["utilization"], 0.10)
        self.assertEqual(p.gpt_ready(), "")

    def test_a_reading_with_room_after_a_refusal_ends_the_rest(self):
        lines = (plan_usage(0.98, resets=WEEK_END, when=NOW - timedelta(hours=7)), refusal(120))
        self.assertIsNotNone(self.planner_with(None, *lines).gpt_until)
        p = self.planner_with([gpt_reading(0.02, resets=WEEK_END), gpt_reading(0.01, window="five_hour", resets=NOW + timedelta(hours=3))], *lines)
        self.assertIsNone(p.gpt_until)
        self.assertEqual(p.gpt_ready(), "")

    def test_a_window_that_reset_or_an_odd_reading_changes_nothing(self):
        for odd in ([gpt_reading(0.97, resets=NOW - timedelta(minutes=1))], [gpt_reading(0.97, window="seven_day_opus")],
                    [{**gpt_reading(0.97), "resets_at": "soon"}]):
            self.assertEqual(self.planner_with(odd).gpt_usage, {}, odd)

    def test_the_tick_and_the_plan_keep_the_gateways_reading_apart(self):
        """The broker serves the ChatGPT plan as `gpt_usage`, apart from the
        Claude accounts' `usage`, where an account 0 is still left out
        (tests/test_lead_steps.py); the plan hands it on as account 0."""
        raw = [{"window": "seven_day", "utilization": 0.5, "resets_at": markers.iso(WEEK_END), "read_at": markers.iso(NOW)}]
        self.assertEqual(lead_tick.gpt_plan_usage(raw), raw)
        self.assertIsNone(lead_tick.gpt_plan_usage(None))
        for odd in ({**raw[0], "account": 0}, {**raw[0], "window": "seven_day_opus"}, {**raw[0], "utilization": 50},
                    {**raw[0], "utilization": True}, {**raw[0], "read_at": "now"}, "x"):
            self.assertEqual(lead_tick.gpt_plan_usage([odd]), [], odd)
        self.assertEqual(lead_tick.plan_usage([{**raw[0], "account": 0}]), [])
        self.assertIn("The ChatGPT plan is at 50% of its week (the gateway's reading; resets", lead_tick.gpt_said(raw))


class TheGatewaysReadingThroughTheTick(Ledger):
    """The whole chain a ChatGPT reading travels before a start, with the
    real code at every step but the broker's own reader: the broker's answer
    is made by its own `LeadQueue.pending` (broker/broker.py), the tick's
    real `fetch` step writes the lead file from it (through
    tests/test_lead_steps.py's HTTP stand-in, which only hands the bytes
    over), plan.py reads that file, and the planner decides. `gpt_usage` is
    added to the broker's answer in the shape the ready patch's
    `planusage.GatewayReader.for_business` serves it (OUT/ready-patch.md on
    control#5496: [{window, utilization, resets_at, read_at}], times as
    planusage.stamp writes them), since the broker on main has no reader for
    it yet. Without this change the tick drops `gpt_usage` and the plan
    keeps the ledger's 10%, so GPT is drawn for at 97%."""

    LEDGER = None

    def setUp(self):
        super().setUp()
        self.steps = lead_steps.Steps("run_step")
        self.steps.setUp()
        self.addCleanup(self.steps.doCleanups)
        self.LEDGER = plan_usage(0.10, resets=WEEK_END, when=NOW - timedelta(hours=6))

    def tick(self, gpt_usage):
        answer = json.loads(broker.LeadQueue().pending(fx.ORG,
                                                        NOW.timestamp(), [1, 2], usage=([], [])))
        if gpt_usage is not None:
            answer["gpt_usage"] = gpt_usage
        self.steps.broker.queue(200, answer)
        printed = self.steps.run_step("fetch", self.steps.lead)
        found = plan_script.plan_usage(cfg(accounts_source="broker"), self.steps.lead)
        self.gh.state_issue("Accounts", 1, [self.LEDGER])
        p = planner._Planner(cfg(), self.gh, NOW, 2, ())
        p.usage_in = found
        p.load_runs()
        p.load_repos()
        p.load_ledgers()
        return printed, p

    def week(self, used, **over):
        return {"window": "seven_day", "utilization": used, "resets_at": markers.iso(WEEK_END),
                "read_at": markers.iso(NOW - timedelta(minutes=2)), **over}

    def test_the_gateways_reading_stops_a_start_the_ledger_would_allow(self):
        printed, p = self.tick(None)
        self.assertEqual(p.gpt_ready(), "", "the ledger alone leaves room")
        printed, p = self.tick([self.week(0.97)])
        self.assertIn(f"The ChatGPT plan is at 97% of its week (the gateway's reading; resets {markers.iso(WEEK_END)}).", printed)
        self.assertEqual(p.gpt_ready(), f"GPT has no room until {markers.iso(WEEK_END)} (the plan at 97% of its week; new attempts stop at 85%)")
        with open(self.steps.lead, encoding="ascii") as handle:
            kept = json.load(handle)
        self.assertEqual((kept["usage"], kept["gpt_usage"]), ([], [self.week(0.97)]), "the Claude accounts' usage stays apart")

    def test_a_reading_out_of_shape_changes_nothing(self):
        """What the reader never serves (planusage.GatewayReader caps a share
        at 1.0 and names no account) is left out, and the plan keeps the
        ledger's reading."""
        for odd in (self.week(2), self.week(0.97, account=0), self.week(0.97, window="seven_day_opus"), self.week(0.97, read_at="now")):
            printed, p = self.tick([odd])
            self.assertEqual(p.gpt_ready(), "", odd)
            self.assertNotIn("ChatGPT plan is at", printed)

if __name__ == "__main__":
    unittest.main()
