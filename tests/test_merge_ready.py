"""Exercise the command with the planner's GitHub response and ledger fixtures."""

import contextlib
import io
import unittest
from unittest.mock import patch

import fake_github as fx
from agentlib.github import GitHubError


class ReviewGitHub(fx.FakeGitHub):
    """Serve workflow metadata only for runs installed in this fixture."""

    def __init__(self):
        super().__init__()
        self.control_runs = {}

    def workflow_run(self, owner, name, run_id):
        # GET repos/{owner}/{repo}/actions/runs/{id} is repository-scoped.
        # agentlib/github.py:796 normalizes its 404 to None. The fixture
        # serves the response fields consumed by agentlib/starts.py:193.
        if (owner, name) != (fx.ORG, fx.CONTROL):
            return None
        run = self.control_runs.get(run_id)
        return dict(run) if run is not None else None


class MergeReady(unittest.TestCase):
    def setUp(self):
        # The review ledger is issue comments (agentlib/github.py:1141).
        # GitHub supplies comment author and timestamps. The real engine
        # checks the body and author (agentlib/markers.py:279) and binds
        # the named workflow to the review (agentlib/planner.py:1950).
        self.gh = ReviewGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.gh.add_issue("app", 7)
        self.pull = self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", fx.SHA)] = [fx.check()]

    def check(self, sha=fx.SHA, pr="12"):
        import merge_ready

        output = io.StringIO()
        with (
            patch("agentlib.config.load", return_value=fx.cfg()),
            patch("agentlib.runtime.github_from_env", return_value=self.gh),
            patch("agentlib.runtime.now", return_value=fx.NOW),
            contextlib.redirect_stdout(output),
        ):
            status = merge_ready.main(["app", pr, sha])
        return status, output.getvalue().splitlines()

    def control_run(self, run, issue=7):
        fx.register(run, "work.yml", f"work app#{issue} new a1")
        self.gh.control_runs[run] = dict(fx.RUN_INFOS[run])
        return run

    def approve(self, run=None, **kwargs):
        if run is None:
            run = self.control_run(42)
        entry = fx.ledger("app", 7, fx.SHA, "approve", "low", run=run, **kwargs)
        self.gh.state_issue("Reviews", 2, [entry])

    def test_approved_head(self):
        self.approve()
        status, lines = self.check()
        self.assertEqual(status, 0, lines)
        self.assertEqual(len(lines), 1)
        self.assertIn("run 42", lines[0])

    def test_refuses_mismatched_head(self):
        self.approve()
        status, lines = self.check(fx.SHA2)
        self.assertEqual(status, 1)
        self.assertEqual(len(lines), 1)
        self.assertIn("current head", lines[0])

    def test_refuses_unreviewed_newer_head(self):
        self.gh.state_issue("Reviews", 2, [
            fx.ledger("app", 7, fx.SHA2, "request_changes", "high", run=self.control_run(42)),
        ])
        status, lines = self.check()
        self.assertEqual(status, 1)
        self.assertEqual(len(lines), 1)
        self.assertIn(fx.SHA, lines[0])
        self.assertIn("review", lines[0])

    def test_refuses_moved_base_without_comparison(self):
        self.approve(base=fx.SHA2)
        status, lines = self.check()
        self.assertEqual(status, 1)
        self.assertEqual(len(lines), 1)
        self.assertIn("moved since the review", lines[0])

    def test_refuses_gated_head(self):
        self.pull["labels"].append({"name": "agent-gated-path"})
        self.approve(engine="gate")
        status, lines = self.check()
        self.assertEqual(status, 1)
        self.assertEqual(len(lines), 1)
        self.assertIn("a person merges", lines[0])

    def test_refuses_failed_checks_before_missing_approval(self):
        self.gh.checks[("app", fx.SHA)] = [fx.check(conclusion="failure")]
        status, lines = self.check()
        self.assertEqual(status, 1)
        self.assertEqual(len(lines), 1)
        self.assertIn("failing checks", lines[0])

    def test_refuses_missing_checks(self):
        self.approve()
        del self.gh.checks[("app", fx.SHA)]
        self.assertEqual(self.check(), (1, ["no checks reported for the requested head"]))

    def test_refuses_approval_without_a_matching_run(self):
        self.approve(run=self.control_run(43, issue=8))
        status, lines = self.check()
        self.assertEqual(status, 1)
        self.assertEqual(len(lines), 1)
        self.assertIn("needs a qualifying review", lines[0])

    def test_refuses_approval_when_run_is_absent_from_control_repo(self):
        # A suitable run in the shared fixture registry is not evidence that
        # the control repository's workflow run endpoint can serve that ID.
        self.approve(run=fx.register(44, "work.yml", "work app#7 new a1"))
        status, lines = self.check()
        self.assertEqual(status, 1, lines)
        self.assertEqual(len(lines), 1)
        self.assertIn("needs a qualifying review", lines[0])

    def test_refuses_approval_comment_from_another_author(self):
        self.approve(user=fx.OWNER)
        status, lines = self.check()
        self.assertEqual(status, 1, lines)
        self.assertEqual(len(lines), 1)
        self.assertIn("needs a qualifying review", lines[0])

    def test_refuses_malformed_approval_comment(self):
        self.approve()
        comment = self.gh.comment_map[(fx.CONTROL, 2)][0]
        comment["body"] = comment["body"].replace("issue=7", "issue=invalid")
        status, lines = self.check()
        self.assertEqual(status, 1, lines)
        self.assertEqual(len(lines), 1)
        self.assertIn("needs a qualifying review", lines[0])

    def test_refuses_invalid_pull_number(self):
        self.assertEqual(self.check(pr="no"), (1, ["PR must be a positive pull request number"]))

    def test_refuses_when_pull_cannot_be_read(self):
        # GitHub.pull raises GitHubError when its GET fails (github.py:1144).
        self.gh.fail["pull"] = GitHubError(404, "GET", "repos/org/app/pulls/12", "Not Found")
        self.assertEqual(self.check(), (1, ["GitHub could not complete the readiness check (HTTP 404)"]))
