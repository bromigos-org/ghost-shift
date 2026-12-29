"""Exercise the planner's clean restart after red checks.

The documented second-try rules permit a restart on GPT when Claude's
red-check fix rounds are spent. Require exactly one restart so a planner
that drops all work fails the test.

The fixtures use the shared FakeGitHub and the run markers written by the
engine. See scripts/agentlib/planner.py, _Planner.dispatch_work, for the
restart and fix ledger modes.
"""

from __future__ import annotations

import dataclasses
import unittest

import fake_github as fx
from fake_github import NOW, SHA, FakeGitHub

from agentlib import markers, planner


def cfg(second_try):
    """A business that writes on GPT too, with the given second-try rule."""
    return dataclasses.replace(fx.cfg(), work_gpt_model="gpt-6.2-sol", writers_second_try=second_try)


def gpt_start(mode):
    """A start line of the run ledger that names GPT as the writer."""
    return fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, mode, 1, run=fx.TICK_RUN, family="gpt") + "\nnote", user=fx.ACTIONS_BOT)


class AfterGPTsCleanRestart(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7, labels=("agent-ready", "important"))
        self.first = fx.started("app", 7, task="f" * 32)
        self.fix = fx.started("app", 7, mode="fix")

    def plan(self, second_try="important"):
        return planner.build_plan(cfg(second_try), self.gh, NOW, 2)

    def red_pull(self):
        """The clean restart's pull request, open on the kept branch, its checks red."""
        pull = self.gh.add_pull("app", 13, 7)
        self.gh.branch_pulls[("app", "agent/issue-7")] = [dict(pull, state="open")]
        self.gh.checks[("app", SHA)] = [fx.check("lint", conclusion="failure")]

    def restart_planned(self, second_try):
        """Where the documented rules permit the restart (docs/how-it-works.md:
        after `max_fix_attempts` (2) fix rounds with red checks, ONE clean
        restart) and only Claude has tried: exactly one work item, the clean
        restart, on GPT. Not a fix round, not stuck, and not nothing."""
        self.red_pull()
        self.gh.run_ledger(self.first, self.fix, self.fix)
        p = self.plan(second_try)
        work_actions = [action for action in p["actions"] if action["type"] == "work"]
        self.assertEqual(len(work_actions), 1, "expected exactly one work action for the clean restart")
        (work,) = work_actions
        self.assertEqual((work["mode"], work["reason"], work["family"], work["attempt"]), ("new", "restart", "gpt", 4))
        self.assertEqual([a for a in p["actions"] if a["type"] == "stuck"], [])

    def test_the_restart_the_rules_permit_is_planned_on_gpt(self):
        self.restart_planned("important")

    def test_under_other_family_too_the_restart_is_planned_on_gpt(self):
        self.restart_planned("other_family")

    def test_a_gpt_fix_inside_claudes_attempt_still_leaves_the_restart_to_gpt(self):
        """Claude's attempt spent its two red-check fix rounds, the second on
        GPT: a fix round is not a new attempt (docs/how-it-works.md, "A new
        attempt only"), so the clean restart is still planned, exactly once,
        on GPT. Not a fix round, not stuck, and not nothing."""
        self.red_pull()
        self.gh.run_ledger(self.first, self.fix, gpt_start("fix"))
        p = self.plan()
        work_actions = [action for action in p["actions"] if action["type"] == "work"]
        self.assertEqual(len(work_actions), 1, "expected exactly one work action for the clean restart")
        (work,) = work_actions
        self.assertEqual((work["mode"], work["reason"], work["family"], work["attempt"]), ("new", "restart", "gpt", 4))
        self.assertEqual(work["restart"]["pr"], 13, "the restart closes the red pull request")
        self.assertEqual([a for a in p["actions"] if a["type"] == "stuck"], [])

    def test_gpts_restart_with_red_checks_gets_its_own_fix_round(self):
        """Claude's attempt escalated to the clean restart after one fix round;
        GPT wrote the restart and its checks are red: one fix round, on GPT,
        for that pull request. Not a new attempt, and not nothing."""
        self.red_pull()
        self.gh.run_ledger(self.first, self.fix, gpt_start("restart"))
        p = self.plan()
        (work,) = [a for a in p["actions"] if a["type"] == "work"]
        self.assertEqual((work["mode"], work["reason"], work["family"], work["pr"], work["attempt"]), ("fix", "checks", "gpt", 13, 4))
        self.assertNotIn("GPT (Codex), once", work["why"], "the retry rule chose nothing: the fix keeps its attempt's family")
        self.assertEqual([a for a in p["actions"] if a["type"] == "stuck"], [])

    def test_spent_starts_after_gpts_restart_end_in_stuck(self):
        """Claude's attempt used its two fix rounds, GPT wrote the clean restart
        and its checks are red: the four starts are spent, so the ticket stops
        as stuck and nothing more is started, on either family."""
        self.red_pull()
        starts = (self.first, self.fix, self.fix, gpt_start("restart"))
        self.gh.run_ledger(*starts)
        spent = cfg("important")
        self.assertEqual(len(starts), spent.start_cap, "the setup spends exactly the business's starts")
        p = self.plan()
        self.assertEqual([a for a in p["actions"] if a["type"] == "work"], [])
        (stuck,) = [a for a in p["actions"] if a["type"] == "stuck"]
        self.assertIn(f"started on it {len(starts)} times (the limit is {spent.start_cap})", stuck["why"])
        # The contrast: the same history with one more start allowed is not
        # stuck: GPT's restart gets its fix round. So the stop above comes from
        # the spent starts, not from anything else in the history.
        roomier = dataclasses.replace(spent, limits=dict(spent.limits, max_fix_attempts=spent.limits["max_fix_attempts"] + 1))
        p = planner.build_plan(roomier, self.gh, NOW, 2)
        self.assertEqual([a for a in p["actions"] if a["type"] == "stuck"], [])
        (work,) = [a for a in p["actions"] if a["type"] == "work"]
        self.assertEqual((work["mode"], work["reason"], work["family"], work["pr"]), ("fix", "checks", "gpt", 13))


if __name__ == "__main__":
    unittest.main()
