import unittest
from unittest.mock import patch

import fake_github as fx
from agentlib import effectivescope, planner, runtime
from agentlib.github import GitHubError


class PlanningScopeReads(unittest.TestCase):
    def setUp(self):
        self.cfg = fx.cfg()
        self.gh = fx.FakeGitHub()
        self.gh.add_repo(fx.CONTROL)
        self.gh.state_issue("Unstick", 90, [])
        self.gh.control_issues[0]["comments"] = 2500

    def make_plan(self):
        return planner._Planner(self.cfg, self.gh, fx.NOW, 2, ())

    def test_a_planning_pass_discovers_and_reads_scope_ledgers_once_for_many_tickets(self):
        with patch.object(runtime, "now", return_value=fx.NOW), \
                patch.object(self.gh, "comments", wraps=self.gh.comments) as comments, \
                patch.object(self.gh, "labelled_issues_graphql", wraps=self.gh.labelled_issues_graphql) as discovery:
            plan = self.make_plan()
            for issue in range(1, 41):
                self.assertEqual(plan.verdict_scope("app", issue), ({}, None))
            self.assertEqual(comments.call_count, 1)
            self.assertEqual(discovery.call_count, 1)
            self.assertTrue(discovery.call_args.kwargs["strict"])

    def test_failed_discovery_never_supplies_absent_narrowing(self):
        self.gh.fail["labelled_issues_graphql"] = 503
        with patch.object(runtime, "now", return_value=fx.NOW):
            plan = self.make_plan()
            for issue in (1, 2):
                with self.assertRaises(GitHubError):
                    plan.verdict_scope("app", issue)

    def test_a_new_pass_and_non_planning_read_repeat_discovery(self):
        with patch.object(runtime, "now", return_value=fx.NOW):
            self.assertEqual(self.make_plan().verdict_scope("app", 1), ({}, None))
            self.gh.fail["labelled_issues_graphql"] = 503
            with self.assertRaises(GitHubError):
                self.make_plan().verdict_scope("app", 1)
            with self.assertRaises(GitHubError):
                effectivescope.has_narrowing(self.gh, self.cfg, "app", 1)

    def test_target_comments_stay_live_and_cannot_mutate_the_ledger_snapshot(self):
        with patch.object(runtime, "now", return_value=fx.NOW):
            plan = self.make_plan()
            plan.verdict_scope("app", 1)
            plan.scope_reads.comments(fx.ORG, fx.CONTROL, 90).append(fx.comment("not a ledger record"))
            self.assertEqual(plan.scope_reads.comments(fx.ORG, fx.CONTROL, 90), [])
            for repo in ("app", fx.CONTROL):
                self.assertEqual(plan.scope_reads.comments(fx.ORG, repo, 91), [])
                self.gh.comment_map[(repo, 91)] = [fx.comment("fresh target text")]
                self.assertEqual(plan.scope_reads.comments(fx.ORG, repo, 91)[0]["body"], "fresh target text")


if __name__ == "__main__":
    unittest.main()
