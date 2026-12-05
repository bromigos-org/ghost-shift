"""A failed dispatch does not spend the planner's issue-start budget."""

import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import CONTROL, NOW, FakeGitHub
from fake_actor import ActorFixture
from agentlib.github import ACTIONS_BOT, GitHubError


class DispatchPlan(ActorFixture, unittest.TestCase):
    def test_four_ticks_whose_dispatch_failed_leave_nothing_stuck(self):
        # A workflow file that cannot be dispatched (a typo, an outage) must
        # not burn the issue's starts: after four such ticks the planner still
        # sees a fresh issue.
        self.control.fail["dispatch"] = GitHubError(500, "POST", "x", "boom")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            for _ in range(4):
                self.actor.run({"actions": [self.work_action(account=1)]})
        lines = [fx.comment(entry[3], user=ACTIONS_BOT) for entry in self.control.did("comment")]
        self.assertEqual(len(lines), 8)
        from agentlib import planner
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        gh.run_ledger(*lines)
        plan = planner.build_plan(fx.cfg(), gh, NOW, 2, [])
        self.assertEqual([a["type"] for a in plan["actions"]], ["work"])
        self.assertEqual(plan["actions"][0]["attempt"], 1)
        # Without the cancel lines the same four ticks would have ended it.
        gh.comment_map[(CONTROL, 3)] = [line for line in lines if "kind=cancel" not in line["body"]]
        self.assertEqual([a["type"] for a in planner.build_plan(fx.cfg(), gh, NOW, 2, [])["actions"]], ["stuck"])
