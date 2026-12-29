"""A reviewer that cannot answer, again and again (work.py
`unanswered_before`, `unanswered_out_of_tries`; docs/how-it-works.md). Over
the 7 days to 2026-12-09, 69 runs ended with "the reviewer could not give a
verdict, so nothing was pushed", 260M writer tokens. Now the last of
`review_tries` non-answers on the same commit pushes it for the pull
request's own checks and its review, instead of keeping it to wait again."""

from __future__ import annotations

import unittest
from unittest import mock

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import markers

import work

HEAD = "1953d87e7d24e529085f8ad0967b301cd7f43bd3"
OTHER = "780ec38f123cb30bc775ea3bd2d04f57e21fccc1"
BASE = "6ab6cdfcefe7fda731f4d1ae01d303165a14c43f"


def line(sha=HEAD, verdict="unavailable", error="engine", run=11, issue=531, repo="app", engine="none"):
    marker = f"<!-- agent-review repo={repo} issue={issue} verdict={verdict} risk=unknown sha={sha} base={BASE}"
    marker += (f" error={error}" if error else "") + f" run={run} round=1 -->"
    body = f"{marker}\n{repo}, issue #{issue}, commit {sha[:12]}: Reviewer unavailable (engine {engine})\n- the gate's job did not hand on a verdict"
    return {"user": {"login": work.ACTIONS_BOT}, "body": body, "created_at": "2026-12-07T05:03:41Z"}


def entries(*comments):
    return markers.ledger_entries(list(comments), work.ACTIONS_BOT)


class Cfg:
    control_repo = "control"

    def limit(self, name):
        return {"review_tries": 3}[name]


class UnansweredBefore(unittest.TestCase):
    def test_an_earlier_runs_non_answer_on_this_commit_counts(self):
        self.assertEqual(work.unanswered_before(entries(line()), "app", 531, HEAD, run=12), 1)
        self.assertEqual(work.unanswered_before(entries(line(error="parse", engine="gate")), "app", 531, HEAD, run=12), 1)

    def test_a_runs_several_lines_count_once(self):
        self.assertEqual(work.unanswered_before(entries(line(), line(engine="gate"), line(run=10)), "app", 531, HEAD, run=12), 2)

    def test_the_last_of_review_tries_pushes(self):
        for earlier, out in (((), False), ((11,), False), ((10, 11), True)):
            comments = [line(run=run) for run in earlier]
            with mock.patch.object(work.runtime, "ledger_comments", return_value=comments), \
                    mock.patch.object(work.runtime, "run_id", return_value=12):
                self.assertEqual(work.unanswered_out_of_tries(None, Cfg(), {"repo": "app", "issue": 531}, HEAD), out, earlier)

    def test_this_runs_own_non_answer_is_not_a_retry(self):
        self.assertEqual(0, work.unanswered_before(entries(line(run=12)), "app", 531, HEAD, run=12))

    def test_another_commit_issue_or_repository_does_not_count(self):
        self.assertEqual(0, work.unanswered_before(entries(line(sha=OTHER)), "app", 531, HEAD, run=12))
        self.assertEqual(0, work.unanswered_before(entries(line(issue=532)), "app", 531, HEAD, run=12))
        self.assertEqual(0, work.unanswered_before(entries(line(repo="api")), "app", 531, HEAD, run=12))

    def test_verdicts_and_check_refusals_are_not_silence(self):
        for comment in (line(verdict="request_changes", error=""), line(verdict="approve", error=""),
                        line(verdict="request_changes", error="checks")):
            self.assertEqual(0, work.unanswered_before(entries(comment), "app", 531, HEAD, run=12), comment["body"].splitlines()[0])

    def test_an_unreadable_ledger_keeps_the_work_as_before(self):
        with mock.patch.object(work.runtime, "ledger_comments", side_effect=work.GitHubError(500, "GET", "/issues", "boom")):
            self.assertFalse(work.unanswered_out_of_tries(None, Cfg(), {"repo": "app", "issue": 531}, HEAD))

    def test_the_run_record_never_says_approved_for_it(self):
        self.assertNotIn("approved", work.UNREVIEWED_WORDS)
        self.assertIn("nothing merges without an approval", work.UNREVIEWED_WORDS)


if __name__ == "__main__":
    unittest.main()
