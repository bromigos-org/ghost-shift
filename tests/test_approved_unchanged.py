"""An approved change that a person merges keeps its approval while the change
itself is the same, line for line (planner `approved_unchanged`, 2026-12-17).
Before, every merge into the default branch asked both reviewers again: one
pull request's second review was repeated 22 times on two commits that never
changed."""

from __future__ import annotations

import unittest
import unittest.mock

import fake_github as fx
from fake_github import CONTROL, SHA, SHA2, TIP

import test_planner
from agentlib import planner
from test_planner import actions, plan, waiting

GATED = "scripts/agentlib/planner.py"
PATCH = "@@ -10,3 +10,4 @@ def one():\n a = 1\n+b = 2\n c = 3"
MOVED_DOWN = "@@ -42,3 +42,4 @@ def two():\n a = 1\n+b = 2\n c = 3"


def changed(patch=PATCH, name=GATED, **more):
    return {"filename": name, "status": "modified", "changes": 1, **({} if patch is None else {"patch": patch}), **more}


class ApprovedUnchanged(unittest.TestCase):
    MOVED = test_planner.PullRequests.MOVED

    def plan(self, *seats, head=SHA, before=None, now=None, queue=True, more=()):
        """SHA approved against TIP by `seats`; the default branch is at MOVED
        and the pull request at `head`. `before` and `now`: the change's files then and now."""
        before = [changed()] if before is None else before
        self.gh = fx.FakeGitHub()
        self.gh.add_repo(CONTROL)
        pull = self.gh.add_pull(CONTROL, 12, 7)
        pull["head"]["sha"] = head
        self.gh.checks[(CONTROL, head)] = [fx.check()]
        self.gh.state_issue("Reviews", 2, [*(fx.ledger(CONTROL, 7, SHA, "approve", "low", engine=seat) for seat in seats), *more])
        self.gh.tips[CONTROL] = self.MOVED
        compare = f"repos/{fx.ORG}/{CONTROL}/compare/"
        self.gh.searches = {
            f"{compare}{TIP}...{self.MOVED}": {"status": "ahead", "files": [{"filename": "docs/other.md"}]},
            f"{compare}{TIP}...{SHA}": {"status": "diverged", "files": before},
            f"{compare}{self.MOVED}...{head}": {"status": "diverged", "files": before if now is None else now}}
        with unittest.mock.patch.object(planner._Planner, "merge_queue", lambda self, name: queue):
            return plan(self.gh, cfg=fx.gated_cfg())

    def kept(self, p):
        self.assertEqual(actions(p, "review") + actions(p, "merge"), [])
        (wait,) = waiting(p, repo=CONTROL, number=12)
        self.assertIn("a person merges", wait["why"])
        self.assertIn("the merge queue tests it on the newest one", wait["why"])

    def reviewed(self, p, head=SHA):
        self.assertEqual([a["sha"] for a in actions(p, "review")], [head])

    def test_the_default_branch_moving_asks_nobody_again(self):
        self.kept(self.plan("gate", "second"))

    def test_lines_moved_by_the_default_branch_are_not_a_change(self):
        self.kept(self.plan("gate", "second", now=[changed(MOVED_DOWN)]))

    def test_a_rebase_that_changes_nothing_keeps_the_approval(self):
        self.kept(self.plan("gate", "second", head=SHA2, now=[changed(MOVED_DOWN)]))

    def test_a_rebase_that_alters_one_line_is_reviewed_again(self):
        for now in ([changed(PATCH.replace("b = 2", "b = 3"))], [changed(PATCH.replace("a = 1", "a = 9"))], [changed(), changed(name="scripts/x.py")],
                    [changed(name="scripts/work.py")], [changed(status="removed")]):
            with self.subTest(now=now):
                self.reviewed(self.plan("gate", "second", head=SHA2, now=now), SHA2)
                self.reviewed(self.plan("gate", "second", now=now))

    def test_what_github_shows_no_patch_for_is_reviewed_again(self):
        self.reviewed(self.plan("gate", "second", before=[changed(None)]))
        self.kept(self.plan("gate", "second", before=[changed(), changed(None, "a.py", status="renamed", changes=0, previous_filename="b.py")]))

    def test_one_review_alone_or_a_later_refusal_is_not_an_approval(self):
        self.reviewed(self.plan("gate"))
        later = fx.ledger(CONTROL, 7, SHA2, "request_changes", "high", engine="gate")
        self.assertNotIn("not a line of it differs", str(self.plan("gate", "second", head=SHA2, more=(later,))["waiting"]))

    def test_without_a_merge_queue_to_test_it_the_change_is_reviewed_again(self):
        self.reviewed(self.plan("gate", "second", queue=False))

    def test_a_change_the_system_merges_goes_on_as_before(self):
        files = [changed(name="docs/how-it-works.md")]
        p = self.plan("gate", "second", before=files)
        self.assertEqual((actions(p, "review"), len(actions(p, "merge"))), ([], 1))
        self.reviewed(self.plan("gate", "second", before=files, head=SHA2), SHA2)


if __name__ == "__main__":
    unittest.main()
