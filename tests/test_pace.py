"""The pace (agentlib/pace.py; scripts/plan.py; docs/how-it-works.md,
"The pace"): a woken tick yields when GitHub's allowance is behind the
pace, never two full Plans within four minutes, a scheduled tick always
runs unless what is left is under the reserve. A tick that does not run a
full Plan writes no plan, acts on nothing, and says why on its cost line.
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx

import plan as plan_script
from agentlib import pace, plancost
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 2, 0, 40, tzinfo=timezone.utc)


def line(minutes_ago, remaining, rest=480, not_modified=0, reset_in=40, outcome="ok", yielded=""):
    """One Plan cost ledger line, as plancost.entries reads it."""
    at = NOW - timedelta(minutes=minutes_ago)
    return {"at": at, "outcome": outcome, "rest": rest, "not_modified": not_modified, "yielded": yielded, "calls": rest,
            "rate": {"core": {"remaining": remaining, "limit": 5650, "reset": NOW + timedelta(minutes=reset_in)}}}


class Decide(unittest.TestCase):
    def test_a_woken_tick_yields_when_the_allowance_is_behind_the_pace(self):
        # 40 minutes to the reset at a 10-minute beat: 4 scheduled Plans, and
        # this one: 5 x 480 = 2,400 and the reserve of 1,000.
        lines = [line(6, 3000)]
        for by in ("work", "review", "bell"):
            got = pace.decide(lines, by, NOW, 10, 1000)
            self.assertEqual((got.go, got.why), (False, "behind_pace"), by)
        got = pace.decide([line(6, 3400)], "work", NOW, 10, 1000)
        self.assertEqual((got.go, got.why), (True, ""))
        # No full Plan for a whole beat: the woken tick is the beat's Plan.
        got = pace.decide([line(10, 3000)], "work", NOW, 10, 1000)
        self.assertEqual((got.go, got.why), (True, ""))
        self.assertIn("the beat's Plan", got.words)

    def test_a_scheduled_tick_runs_unless_under_the_reserve(self):
        for by in ("heartbeat", "", "anything"):
            self.assertTrue(pace.decide([line(10, 1001)], by, NOW, 10, 1000).go, by)
            got = pace.decide([line(10, 999)], by, NOW, 10, 1000)
            self.assertEqual((got.go, got.why), (False, "no_allowance"), by)
        # A woken tick under the reserve: no allowance too.
        self.assertEqual(pace.decide([line(10, 500)], "work", NOW, 10, 1000).why, "no_allowance")

    def test_never_two_full_plans_within_four_minutes(self):
        for by in ("heartbeat", "work", ""):
            got = pace.decide([line(3, 5000)], by, NOW, 10, 1000)
            self.assertEqual((got.go, got.why), (False, "too_soon"), by)
        self.assertTrue(pace.decide([line(5, 5000)], "work", NOW, 10, 1000).go)
        # A tick that yielded, or that ran out, is not a full Plan.
        self.assertTrue(pace.decide([line(10, 5000), line(1, 5000, outcome="yielded", yielded="too_soon")], "work", NOW, 10, 1000).go)
        self.assertTrue(pace.decide([line(10, 5000), line(1, 0, outcome="no_allowance", yielded="no_allowance")], "heartbeat", NOW, 10, 1000).why
                        in ("no_allowance",))

    def test_after_the_reset_and_without_lines_it_runs(self):
        self.assertTrue(pace.decide([line(10, 0, reset_in=-1)], "work", NOW, 10, 1000).go)
        self.assertTrue(pace.decide([], "work", NOW, 10, 1000).go)
        self.assertTrue(pace.decide([{"at": NOW - timedelta(minutes=9), "outcome": "ok", "rest": 400}], "work", NOW, 10, 1000).go)

    def test_the_cost_is_the_counted_calls_of_recent_full_plans(self):
        # With answers 304 the counted calls are lower: the same allowance covers more.
        cheap = [line(60 - n, 2000, rest=480, not_modified=300) for n in range(5)] + [line(6, 2000, rest=480, not_modified=300)]
        self.assertTrue(pace.decide(cheap, "work", NOW, 10, 1000).go)
        dear = [line(60 - n, 2000) for n in range(5)] + [line(6, 2000)]
        self.assertFalse(pace.decide(dear, "work", NOW, 10, 1000).go)


def ledger(entries) -> list:
    """Plan cost lines as comments of the ledger, written by the tick."""
    out = []
    for n, (minutes_ago, remaining, outcome) in enumerate(entries):
        at = NOW - timedelta(minutes=minutes_ago)
        cost = plancost.snapshot(outcome, 200.0, 480, 30, 180.0, {}, "", 1000 + n, at)
        cost["rate"] = {"core": {"remaining": remaining, "limit": 5650, "reset": int((NOW + timedelta(minutes=40)).timestamp())}}
        out.append(fx.comment(plancost.ledger_line(cost), user=ACTIONS_BOT, at=at.strftime("%Y-%m-%dT%H:%M:%SZ"), id=1000 + n))
    return out


class PlanStep(unittest.TestCase):
    def run_plan(self, by, comments, event="workflow_dispatch"):
        from test_plan_cost import busy_org
        out = io.StringIO()
        gh = busy_org()
        gh.state_issue("Plan cost", 9, comments, month=f"{NOW:%Y-%m}")
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), \
                mock.patch.dict(os.environ, {"GH_TOKEN": "t", "GITHUB_RUN_ID": "77", "GITHUB_STEP_SUMMARY": os.path.join(folder, "summary"),
                                             "GITHUB_OUTPUT": os.path.join(folder, "output"), "TICK_BY": by, "GITHUB_EVENT_NAME": event,
                                             "GITHUB_ACTOR": ACTIONS_BOT, "GITHUB_TRIGGERING_ACTOR": ACTIONS_BOT}), \
                mock.patch.object(plan_script, "GitHub", lambda token, api=None: gh), \
                mock.patch.object(plan_script.config, "load", lambda path=None: fx.cfg()), \
                mock.patch.object(plan_script.schedules, "load_all", lambda path: []), \
                mock.patch.object(plan_script.ghosts_mod, "load", lambda root: None), \
                mock.patch.object(plan_script.projects, "trial_refusals", lambda *a: []), \
                mock.patch.object(plan_script, "shipped_due", lambda cfg, now: False), \
                mock.patch.object(plan_script.runtime, "now", lambda: NOW):
            code = plan_script.main(["--out", os.path.join(folder, "plan.json")])
            written = os.path.exists(os.path.join(folder, "plan.json"))
            with open(os.path.join(folder, plan_script.COST_FILE), encoding="utf-8") as handle:
                cost = json.load(handle)
        return code, out.getvalue(), written, cost

    def test_a_woken_tick_behind_the_pace_yields_and_says_so(self):
        code, said, written, cost = self.run_plan("work", ledger([(6, 2500, "ok")]))
        self.assertEqual((code, written, cost["outcome"], cost.get("yielded")), (0, False, "yielded", "behind_pace"))
        self.assertIn("Yielded: the allowance is behind the pace", said)
        line_ = plancost.ledger_line(cost)
        self.assertIn(" yielded=behind_pace", line_)
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line_}], ACTIONS_BOT)
        self.assertEqual((entry["outcome"], entry["yielded"]), ("yielded", "behind_pace"))
        self.assertLess(cost["calls"], 6, "a handful of calls")

    def test_the_heartbeat_runs_with_the_same_numbers(self):
        code, said, written, cost = self.run_plan("heartbeat", ledger([(6, 2500, "ok")]))
        self.assertEqual((code, written, cost["outcome"]), (0, True, "ok"))
        self.assertNotIn("yielded", cost)
        self.assertIn("pace", cost["phases"])

    def test_too_soon_and_no_allowance(self):
        code, said, written, cost = self.run_plan("heartbeat", ledger([(2, 5000, "ok")]))
        self.assertEqual((written, cost["outcome"], cost.get("yielded")), (False, "yielded", "too_soon"))
        code, said, written, cost = self.run_plan("heartbeat", ledger([(9, 400, "ok")]))
        self.assertEqual((code, written, cost["outcome"], cost.get("yielded")), (0, False, "no_allowance", "no_allowance"))

    def test_a_person_typing_by_work_is_not_a_wake(self):
        """`by` counts only from a dispatch made with a workflow's own token."""
        code, said, written, cost = self.run_plan("work", ledger([(6, 2500, "ok")]), event="workflow_dispatch")
        self.assertFalse(written)   # the tick's own dispatch: a wake
        with mock.patch.object(plan_script.feed, "driver_of", lambda *a: None):
            code, said, written, cost = self.run_plan("work", ledger([(6, 2500, "ok")]))
        self.assertTrue(written)    # a person's: runs as a scheduled one


if __name__ == "__main__":
    unittest.main()
