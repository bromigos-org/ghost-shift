"""Regression coverage for the board's completion and start evidence."""

import unittest
from unittest.mock import patch

import fake_github as fx
import test_status as ts
from agentlib import feedtext, sessions
from agentlib.github import GitHubError
from test_closed_sessions import close


class BoardCompletion(unittest.TestCase):
    def test_person_finished(self):
        gh = ts.fleet()
        for issue, number in ((7, 70), (8, 80), (10, 90)):
            branch = f"finish-{issue}"
            close(gh, "app", issue, closer={
                "kind": "pull", "repo": "app", "number": number,
                "author": fx.OWNER, "branch": branch,
            })
            gh.closed_pull_map["app"].append(ts.closed_pull(
                number, issue, merged=fx.ago(hours=2) if issue != 10 else None,
                user=fx.OWNER, ref=branch,
            ))

        # The REST List commits on a pull request response is a list of
        # commits with top-level SHA values (agentlib/github.py:567).
        gh.branch_pulls[("app", "agent/issue-7")] = [gh.pulls[("app", 12)]]
        gh.branch_pulls[("app", "agent/issue-8")] = [fx.pull(81, 8)]
        gh.pull_commit_map[("app", 12)] = [{"sha": fx.SHA}]
        gh.pull_commit_map[("app", 70)] = [{"sha": fx.SHA}]
        gh.pull_commit_map[("app", 80)] = [{"sha": fx.SHA2}]
        gh.pull_commit_map[("app", 81)] = [{"sha": fx.SHA}]

        def commits(owner, repo, number):
            # GET /repos/{owner}/{repo}/pulls/{pull_number}/commits
            # returns 404 when the pull request cannot be found.
            if owner != fx.ORG or (repo, number) not in gh.pull_commit_map:
                raise GitHubError(404, "GET", "pull commits", "not found")
            return gh.pull_commit_map[(repo, number)]

        with patch.object(gh, "pull_commits", side_effect=commits):
            plan = ts.plan_of(gh)
        document = ts.built(gh, plan)
        finished = {e["issue"]: e for e in document["person_finished"]}
        self.assertEqual(set(finished), {7, 8})
        self.assertEqual(finished[7]["phrase"], "Finished by a person from the ghost's work")
        self.assertEqual(finished[8]["phrase"], "Finished by a person")
        self.assertEqual(finished[7]["pr_url"], "https://github.com/acme/app/pull/70")
        self.assertNotIn("rejected", {e["outcome"] for e in document["recent"] if e["issue"] in finished})
        self.assertEqual(document["merge_counts"]["today"]["ghost_merged"], 1)
        self.assertEqual(document["merge_counts"]["today"]["person_finished"], 2)
        self.assertIn("1 ghost merge, 2 person-finished", feedtext.render_markdown(document))

        ctx = sessions.Context("acme", "acme", ts.CONTROL, "https://github.com", {"app": 101, "web": 102})
        events = sessions.feed_events(ctx, document) + sessions.closed_events(ctx, plan["status"]["closed"], document)
        state = next(e for e in events if e["type"] == "state.changed" and e["payload"]["issue"] == 7)
        self.assertEqual((state["payload"]["lane"], state["payload"]["phrase"]), ("done", finished[7]["phrase"]))
        self.assertEqual(state["occurred_at"], document["generated_at"])
        self.assertFalse(any(e["type"] == "pr.merged" and e["payload"]["issue"] == 7 for e in events))

    def test_started_proposal(self):
        gh = ts.proposals()
        gh.add_issue("app", 77, labels=("agent-filed", "agent-plane"), user=fx.BOT)
        gh.run_ledger(*[fx.started("app", 77, at=fx.ago(minutes=minute)) for minute in range(20, 7, -1)])
        card = ts.one(ts.built(gh)["proposed"], "app", 77)
        self.assertEqual(card["phrase"], "From Plane, 13 recorded starts")
        self.assertNotIn("nothing has started", card["plain"])

    def test_incomplete_counts(self):
        gh = ts.fleet()
        gh.fail["closed_pulls:app"] = GitHubError(502, "GET", "pulls", "bad gateway")
        document = ts.built(gh)
        self.assertEqual(document["merge_counts"]["today"]["ghost_merged"], 0)
        self.assertEqual(document["merge_counts"]["today"]["person_finished"], 0)
        self.assertIn("at least 0 ghost merges", feedtext.render_markdown(document))
