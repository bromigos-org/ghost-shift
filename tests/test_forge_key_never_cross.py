"""A pull request's approval never crosses between GitHub and the lab forge (control#2863; agentlib/pullkeys.py;
scripts/agentlib/reviewguard.py, scripts/act.py, scripts/review.py).

GitHub's pull request 12 and the forge's pull request 12 of the same repository are different changes. An approval
of one must never count for the other, in either direction, whatever else they share: the repository, the issue,
even the very commit (the forge's copies follow GitHub's, so the same commit can be the head of both). Moved
repositories' forge numbers start at 100001, but the key is the rule and the numbers only a belt: every test here
uses the same number on both sides.
"""

import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
sys.path.insert(0, HERE)

import act  # noqa: E402
from agentlib import effectivescope, markers, pullkeys, reviewguard  # noqa: E402

SHA = "a" * 40
CFG = mock.Mock(org="acme", bot_login="acme-agent[bot]", control_repo="control")


def verdict_comment(**extra) -> dict:
    """A Reviews ledger line approving `agents` issue 7 at SHA, as the tick's job writes it, with `extra` fields."""
    fields = " ".join(f"{k}={v}" for k, v in extra.items())
    body = f"<!-- agent-review repo=agents issue=7 verdict=approve risk=low sha={SHA} run=41{' ' + fields if fields else ''} -->\n- fine"
    return {"user": {"login": "github-actions[bot]"}, "body": body, "created_at": "2026-12-22T08:00:00Z", "updated_at": "2026-12-22T08:00:00Z"}


class Keys(unittest.TestCase):
    def test_the_same_number_on_both_sides_is_two_keys(self):
        github, forge = pullkeys.PullKey(pullkeys.GITHUB, "agents", 12), pullkeys.PullKey(pullkeys.FORGE, "agents", 12)
        self.assertNotEqual(github, forge)
        self.assertEqual(pullkeys.parse("control#12"), github, "text from before the forge is GitHub's")
        self.assertEqual(pullkeys.parse("forge:agents!12"), forge)
        with self.assertRaises(ValueError):
            pullkeys.parse("12")

    def test_an_approval_says_where_its_pull_request_lives(self):
        fields = dict(issue=7, head=SHA, run=41)
        github = reviewguard.approval_for("agents", 12, **fields)
        self.assertEqual((github.place, github.key), (pullkeys.GITHUB, pullkeys.PullKey(pullkeys.GITHUB, "agents", 12)))
        self.assertEqual(reviewguard.approval_for("agents", "github:agents!12", **fields), github)
        forge = reviewguard.approval_for("agents", "forge:agents!12", **fields)
        self.assertEqual(forge.place, pullkeys.FORGE)
        self.assertNotEqual(forge, github)
        for bad in ("forge:other!12", "12", "agents!12"):
            with self.assertRaises(effectivescope.ScopeError, msg=bad):
                reviewguard.approval_for("agents", bad, **fields)


class GitHubNeverTakesTheForges(unittest.TestCase):
    def test_a_forge_verdict_line_is_no_ledger_line_at_all(self):
        # A line that names a forge pull request (the broker's store line, `pr=forge:agents!12`) is not one GitHub's
        # reader takes, at the same repository, issue and commit as a GitHub approval.
        self.assertIsNone(markers.parse_review_marker(verdict_comment(pr="forge:agents!12")["body"]))
        self.assertEqual(markers.ledger_entries([verdict_comment(pr="forge:agents!12")], "github-actions[bot]"), [])
        self.assertEqual(len(markers.ledger_entries([verdict_comment()], "github-actions[bot]")), 1, "GitHub's own line still reads")

    def test_githubs_check_refuses_a_forge_approval_before_reading_anything(self):
        target, control = mock.Mock(), mock.Mock()
        forge = reviewguard.approval_for("agents", "forge:agents!12", issue=7, head=SHA, run=41)
        for check in (reviewguard.check, reviewguard.check_subject):
            with self.assertRaises(effectivescope.ScopeError):
                check(target, control, CFG, forge)
        self.assertEqual((target.mock_calls, control.mock_calls), ([], []), "nothing read from GitHub for it")

    def test_a_github_approval_is_checked_as_before(self):
        target = mock.Mock()
        target.pull.return_value = {"state": "closed"}
        github = reviewguard.approval_for("agents", 12, issue=7, head=SHA, run=41)
        with self.assertRaises(effectivescope.ScopeError) as caught:
            reviewguard.check(target, mock.Mock(), CFG, github)
        self.assertIn("changed after approval", str(caught.exception))
        target.pull.assert_called_once_with("acme", "agents", 12)


class ActNeverMergesAForgePullRequest(unittest.TestCase):
    def actor(self):
        actor = act.Actor.__new__(act.Actor)
        actor.records = []
        actor.record = lambda what, where, outcome, ok=True: actor.records.append((what, where, outcome, ok))
        actor.need_write = mock.Mock(side_effect=AssertionError("GitHub was asked"))
        actor.cfg = CFG
        actor.homes = act.projects.Registry(())         # as Act's own default: no repository moved (#4953)
        return actor

    def test_a_forge_key_is_never_merged_nor_github_asked(self):
        actor = self.actor()
        actor.merge({"type": "merge", "repo": "agents", "pr": "forge:agents!12", "sha": SHA, "issue": 7})
        self.assertEqual(actor.records, [("merge skipped", "forge:agents!12", "a forge pull request is landed by the forge's lane, never merged here", False)])
        actor.need_write.assert_not_called()

    def test_a_key_for_another_repository_or_no_key_is_refused(self):
        for pr in ("github:other!12", "nonsense"):
            actor = self.actor()
            actor.merge({"type": "merge", "repo": "agents", "pr": pr, "sha": SHA, "issue": 7})
            self.assertFalse(actor.records[0][3], pr)
            actor.need_write.assert_not_called()

    def test_githubs_key_goes_on_as_its_number(self):
        for pr in ("github:agents!12", "control#12", 12):
            actor = self.actor()
            gh = mock.Mock()
            gh.pull.return_value = {"state": "closed"}         # it stops there: what matters is what GitHub was asked
            actor.need_write = mock.Mock(return_value=gh)
            actor.merge({"type": "merge", "repo": "agents", "pr": pr, "sha": SHA, "issue": 7})
            gh.pull.assert_called_once_with("acme", "agents", 12)
            self.assertIs(type(gh.pull.call_args.args[2]), int, pr)

    def test_numbers_past_what_a_key_names_are_refused(self):
        with self.assertRaises(effectivescope.ScopeError):
            reviewguard.Approval("agents", 7, 10 ** 10, SHA, 1)
        self.assertEqual(reviewguard.Approval("agents", 7, 10 ** 10 - 1, SHA, 1).key.number, 10 ** 10 - 1)


class ReviewNeverReadsAForgePullRequestFromGitHub(unittest.TestCase):
    def setup(self, pr, repo="agents"):
        import review
        env = {"IN_REPO": repo, "IN_PR": pr, "IN_SHA": SHA, "AGENTS_ENABLED": "true"}
        with mock.patch.object(review.runtime, "env", lambda name, default="": env.get(name, default)), \
                mock.patch.object(review.runtime, "require_enabled"), mock.patch.object(review.config, "load", return_value=CFG), \
                mock.patch.object(review.runtime, "require_control_repo"):
            return review.setup()

    def test_a_forge_key_stops_the_review_before_anything(self):
        for pr in ("forge:agents!12", "github:other!12", "agents!12", "nonsense"):
            with self.subTest(pr), self.assertRaises(SystemExit):
                self.setup(pr)

    def test_githubs_key_and_a_bare_number_are_the_same_review(self):
        for pr in ("12", "github:agents!12", "control#12"):
            with self.subTest(pr):
                _cfg, inputs = self.setup(pr)
                self.assertEqual(inputs["pr"], 12)
        self.assertEqual(self.setup("github:agents!9999999999")[1]["pr"], 9999999999, "as far as a key names")


if __name__ == "__main__":
    unittest.main()
