"""An unchanged commit is not judged again (work.py `unchanged_sendback`;
docs/how-it-works.md, "An unchanged commit is not judged again").

From 6 to 8 December 2026 northwind-admin#531 handed the same commit over again
and again: kept work resumed, the writer changed nothing, and the tests ran on
commit 1953d87e7d24 nine times in nine runs, each red the same way. The ticket
took 78 writer runs and 118M tokens with no merge. Now verify refuses a commit
an earlier run already sent back, with the earlier findings, before the tests
job, the stand-ins or the gate spend a round on it.
"""

from __future__ import annotations

import unittest
from unittest import mock

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import markers

import work

HEAD = "1953d87e7d24e529085f8ad0967b301cd7f43bd3"
OTHER = "780ec38f123cb30bc775ea3bd2d04f57e21fccc1"
BASE = "6ab6cdfcefe7fda731f4d1ae01d303165a14c43f"


def line(sha, verdict="request_changes", error="", engine="tests", run=47746351529, repo="northwind-admin", issue=531,
         reasons=("The repository's tests failed before review: `pnpm exec vitest run` exited 1",), at="2026-12-07T05:03:41Z"):
    marker = f"<!-- agent-review repo={repo} issue={issue} verdict={verdict} risk=medium sha={sha} base={BASE}"
    marker += f" error={error}" if error else ""
    marker += f" run={run} round=1 -->"
    word = "Changes requested" if verdict == "request_changes" else ("Approved" if verdict == "approve" else "Unavailable")
    body = "\n".join([marker, f"{repo}, issue #{issue}, commit {sha[:12]}: {word} (engine {engine})", *(f"- {r}" for r in reasons)])
    return {"user": {"login": work.ACTIONS_BOT}, "body": body, "created_at": at, "updated_at": at}


def entries(*comments):
    return markers.ledger_entries(list(comments), work.ACTIONS_BOT)


class UnchangedSendback(unittest.TestCase):
    def test_red_tests_on_the_same_commit_in_an_earlier_run_stand(self):
        why = work.unchanged_sendback(entries(line(HEAD, error="tests")), "northwind-admin", 531, HEAD, run=47754267304)
        self.assertIsNotNone(why)
        self.assertIn("no change since commit 1953d87e7d24 was sent back (tests, 2026-12-07 05:03 UTC)", why)
        self.assertIn("Still open: The repository's tests failed before review", why)

    def test_a_gate_or_second_request_for_changes_stands_too(self):
        for engine in ("gate", "second"):
            with self.subTest(engine=engine):
                why = work.unchanged_sendback(entries(line(HEAD, engine=engine, reasons=("Remove the steering text.",))), "northwind-admin", 531, HEAD, run=2)
                self.assertIn(f"({engine},", why)
                self.assertIn("Still open: Remove the steering text.", why)

    def test_the_stand_ins_send_back_stands(self):
        why = work.unchanged_sendback(entries(line(HEAD, error="standins", engine="standins")), "northwind-admin", 531, HEAD, run=2)
        self.assertIn("(standins,", why)

    def test_a_new_commit_is_judged(self):
        self.assertIsNone(work.unchanged_sendback(entries(line(OTHER, error="tests")), "northwind-admin", 531, HEAD, run=2))

    def test_the_same_run_is_not_its_own_earlier_verdict(self):
        self.assertIsNone(work.unchanged_sendback(entries(line(HEAD, error="tests", run=7)), "northwind-admin", 531, HEAD, run=7))

    def test_approvals_unavailable_reviewers_and_check_refusals_do_not_stand(self):
        for comment in (line(HEAD, verdict="approve", engine="gate"), line(HEAD, verdict="unavailable", engine="gate"),
                        line(HEAD, error="checks", engine="checks")):
            with self.subTest(body=comment["body"].splitlines()[0]):
                self.assertIsNone(work.unchanged_sendback(entries(comment), "northwind-admin", 531, HEAD, run=2))

    def test_another_issue_or_repository_does_not_count(self):
        self.assertIsNone(work.unchanged_sendback(entries(line(HEAD, issue=532)), "northwind-admin", 531, HEAD, run=2))
        self.assertIsNone(work.unchanged_sendback(entries(line(HEAD, repo="northwind-api")), "northwind-admin", 531, HEAD, run=2))

    def test_the_latest_send_back_is_quoted(self):
        why = work.unchanged_sendback(entries(line(HEAD, reasons=("old finding",), at="2026-12-07T05:03:41Z"),
                                              line(HEAD, engine="gate", reasons=("new finding",), run=9, at="2026-12-07T08:37:08Z")),
                                      "northwind-admin", 531, HEAD, run=10)
        self.assertIn("new finding", why)
        self.assertNotIn("old finding", why)

    def test_an_unreadable_ledger_judges_as_before(self):
        with mock.patch.object(work.runtime, "ledger_comments", side_effect=work.GitHubError(500, "GET", "/issues", "boom")):
            self.assertIsNone(work.unchanged_sendback_of(None, None, {"repo": "northwind-admin", "issue": 531}, HEAD))

    def test_verify_refuses_before_the_tests_job(self):
        # The check sits in verify, after the same-head rebuttal and before the round's delta,
        # so a refused commit never reaches the tests job, the stand-ins or the gate.
        import inspect
        source = inspect.getsource(work.verify)
        self.assertLess(source.index("unchanged_sendback_of("), source.index("prior = prior_of(inputs)"))
        self.assertLess(source.index("same_head_findings("), source.index("unchanged_sendback_of("))


class WhatTheRefusalCountsAs(unittest.TestCase):
    """The refusal says an earlier reviewer's word again: the planner counts it
    as a rejection where that reviewer sent the commit back, never where the
    tests or the stand-ins did; its CI workflow tickets are written down."""

    def refusal(self, engine):
        why = work.unchanged_sendback(entries(line(HEAD, repo="app", issue=7, engine=engine, error=engine if engine in ("tests", "standins") else "")),
                                      "app", 7, HEAD, run=9)
        return entries(line(HEAD, repo="app", issue=7, error="checks", engine="checks", run=9,
                            reasons=(f"The system's checks refused the commits: {why}",)))[0]

    def test_a_reviewers_send_back_said_again_is_a_rejection(self):
        for engine in ("gate", "second"):
            with self.subTest(engine=engine):
                self.assertTrue(markers.restates_review(self.refusal(engine)))

    def test_red_tests_or_stand_ins_said_again_are_not(self):
        for engine in ("tests", "standins"):
            with self.subTest(engine=engine):
                self.assertFalse(markers.restates_review(self.refusal(engine)))

    def test_another_check_refusal_is_not(self):
        other = entries(line(HEAD, error="checks", engine="checks", reasons=("The system's checks refused the commits: a workflow file changed",)))[0]
        self.assertFalse(markers.restates_review(other))


if __name__ == "__main__":
    unittest.main()
