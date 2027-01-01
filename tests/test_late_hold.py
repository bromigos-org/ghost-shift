"""A hold put on a ticket after the plan that started it (agentlib/latehold.py):
the run's prepare job stops before a model is asked, and the start counts for
nothing. bromigos.org#197 and #198, 2026-12-26."""
import dataclasses
import os
import sys
import unittest
from unittest import mock

import fake_github as fx
import test_act_and_work as aw
from fake_github import ACTIONS_BOT, NOW, OWNER, FakeGitHub

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import work  # noqa: E402
from agentlib import config, latehold, planner  # noqa: E402

LANE = 'writers:\n  outside:\n    founders:\n      label: "outside:founders"\n      who: "the founders\' own agents"\n'
BUILDER = "a-builder"


class TheTicketOfThatMorning(aw.WorkBase):
    """The plan, then the label, then the start."""

    def cfg(self):
        return dataclasses.replace(config.parse(fx.BUSINESS + LANE), limits=dict(fx.cfg().limits, clone_depth=3))

    def test_a_label_after_the_plan_stops_the_run_before_its_model_and_the_next_plan_waits(self):
        gh = self.gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        plan = lambda: planner.build_plan(self.cfg(), gh, NOW, 2, ())      # noqa: E731
        (start,) = [a for a in plan()["actions"] if a["type"] == "work"]
        gh.items["app"][0]["labels"].append({"name": "outside:founders"})
        gh.events[("app", 7)].append(fx.labeled("outside:founders", BUILDER, fx.ago(minutes=2)))
        self.env(GH_TOKEN="read-token-value", IN_ISSUE="7", IN_TASK_HASH=start["task_hash"], IN_EPOCH=start["epoch"])
        with mock.patch.object(work.config, "load", lambda path=None: self.cfg()), \
                mock.patch.object(work, "clone_target", side_effect=AssertionError("cloned")):
            self.assertEqual(work.prepare(), 0)
        self.assertEqual(self.outputs["status"], "late_hold")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "agent-in.tar")))
        self.assertEqual(gh.log, [], "the run's preparation changes nothing")
        after = plan()
        self.assertEqual([a for a in after["actions"] if a["type"] == "work"], [])
        self.assertEqual([w["kind"] for w in after["waiting"] if w["number"] == 7], ["outside"])
        # The label off: it starts again.
        gh.items["app"][0]["labels"].pop()
        self.assertEqual(len([a for a in plan()["actions"] if a["type"] == "work"]), 1)


class WhatCounts(unittest.TestCase):
    CFG = config.parse(fx.BUSINESS + LANE)

    def found(self, *labels, mode="new", reason="", issue=7, actor=ACTIONS_BOT):
        return latehold.found(self.CFG, {"repo": "app", "issue": issue, "mode": mode, "reason": reason}, {"labels": [{"name": name} for name in labels]}, actor)

    def test_what_keeps_the_planner_from_a_new_start(self):
        self.assertEqual(self.found("agent-ready", "agent-working", "bug"), "")
        for label in ("outside:founders", "Outside:Founders", "agent-stuck", "agent-blocked"):
            self.assertIn(label.lower(), self.found("agent-ready", "agent-working", label), label)
        self.assertEqual(self.found("agent-working"), "it no longer carries `agent-ready`")

    def test_work_under_way_and_a_persons_own_start_go_on(self):
        on = ("outside:founders", "agent-stuck")
        for kw in ({"mode": "fix"}, *({"reason": r} for r in latehold.GOES_ON), {"issue": 0}, {"actor": OWNER}):
            self.assertEqual(self.found(*on, **kw), "", kw)
        # A resumed, a parked and a restarted attempt start anew, as #197 did.
        for reason in set(work.REASONS) - set(latehold.GOES_ON):
            self.assertTrue(self.found(*on, reason=reason), reason)


if __name__ == "__main__":
    unittest.main()
