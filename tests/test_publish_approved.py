"""An approved change whose publish failed is published next cycle
(ticket 478; docs/how-it-works.md, "GitHub's rate limit").

On 2026-12-01 changes the reviewers had already approved lost their
publish to GitHub's allowance, the start was refunded, and the next attempt
wrote, checked and reviewed the whole change again. Now the finish job keeps
the approved commits with their verdict (an `agent-kept ... pending=publish`
line), and the next attempt publishes them as they stand: no writer, and no
model asked to review them again."""

from __future__ import annotations

import copy
import io
import os
from unittest import mock

import fake_github as fx
import test_rounds as rounds
import work
from agentlib import markers
from agentlib.github import ACTIONS_BOT, RateLimited


def out_of_allowance_in_finish(gh):
    """The App's allowance is gone by the time the finish job runs: every
    request of its client is refused (agentlib/github.py `limit_wait`, past
    the step's wait). The jobs before it are not touched."""
    def refusing(real):
        def call(*args, **kwargs):
            if os.environ.get("RUNNER_TEMP", "").endswith(os.sep + "finish"):
                raise RateLimited(403, "GET", "repos/acme/app", "API rate limit exceeded for installation.", 0)
            return real(*args, **kwargs)
        return call
    return mock.patch.multiple(gh, repo=refusing(gh.repo), issue=refusing(gh.issue), create_pull=refusing(gh.create_pull))


# Its tests that build a plan, the only ones tests/test_batched_reads.py runs again with batched reads
# (fake_github.py: one that builds a plan and is not named here fails).
BATCHED_READS_ONLY = (
    "PublishApproved.test_the_tick_carries_it_on_with_no_writer_and_says_why",
)


class PublishApproved(rounds.Replay):
    CASE = "acme-admin-475"

    def setUp(self) -> None:
        super().setUp()
        self.case = copy.deepcopy(self.case)
        first = dict(self.case["rounds"][0], gate={"verdict": "approve", "risk": "low", "reasons": []})
        # A second gate answer that would hold the change: it must never be asked.
        second = {"author": {}, "gate": {"verdict": "request_changes", "risk": "medium", "reasons": ["[new] never asked"]}}
        self.case["rounds"] = [first, second]
        self.codes: list[int] = []
        finish = work.finish

        def through_main():
            # The finish step as `work.py finish` runs it: a RateLimited it
            # raises meets main's handler (`refund_for_limit`), and the step fails.
            try:
                code = finish()
            except RateLimited as error:
                work.refund_for_limit(error)
                code = 1
            self.codes.append(code)
            return 0
        patch = mock.patch.object(work, "finish", through_main)
        patch.start()
        self.addCleanup(patch.stop)

    def control_comments(self) -> list[dict]:
        return [c for (name, _n), cs in self.control.comment_map.items() if name == rounds.CONTROL for c in cs]

    def kept_lines(self) -> list[dict]:
        return markers.kept_entries(self.control_comments(), ACTIONS_BOT)

    def first_run_out_of_allowance(self) -> tuple[dict, str]:
        with out_of_allowance_in_finish(self.gh):
            _next, archive, verified = self.one_run(701, self.first_inputs())
        self.assertEqual(self.codes, [1], "the step fails, as before")
        return verified, archive

    def test_the_approved_commits_are_kept_and_the_next_attempt_publishes_them_without_writer_or_review(self):
        verified, archive = self.first_run_out_of_allowance()
        (line,) = self.kept_lines()
        self.assertEqual((line["run"], line["archive"], line["sha256"], line["head"]), (701, 7011, verified["handoff_sha256"], verified["head_sha"]))
        self.assertTrue(line["pending_publish"])
        self.assertTrue(line["pending_review"], "carried on with no writer, as work awaiting review is")
        self.assertEqual(self.published(), [])
        refunds = [e for e in markers.run_entries(self.control_comments(), ACTIONS_BOT) if e["kind"] == "refund"]
        self.assertEqual(len(refunds), 1, "the start is still taken back")

        resumed = dict(self.first_inputs(), attempt=2, round=2, reason="resume",
                       prior=work.prior_text([701], line["archive"], line["sha256"], line["head"], line["base"], line["contract"]))
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            self.one_run(702, resumed, archive)
        self.assertEqual(self.codes, [1, 0])
        self.assertEqual(len(self.prompts["author"]), 1, "no writer")
        self.assertEqual(len(self.prompts["gate"]), 1, "no model asked to review again")
        (pull,) = self.published()
        self.assertEqual([(e.run, e.verdict) for e in self.reviews()], [(701, "approve")], "nothing new recorded: the earlier approval is the review")
        self.assertIn("published from the earlier approved run (run 701)", out.getvalue())
        self.assertEqual(rounds.sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "agent/issue-7"), verified["head_sha"])

    def test_the_tick_carries_it_on_with_no_writer_and_says_why(self):
        from agentlib import planner
        self.control.run_ledger(fx.comment(markers.run_marker("start", "app", 7, rounds.EPOCH, "new", 1, self.task, run=fx.TICK_RUN, family="claude"),
                                           user=ACTIONS_BOT, at=fx.ago(hours=2)))
        self.first_run_out_of_allowance()
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(hours=3))]
        # The run's working label, gone stale, was cleared by an earlier tick.
        self.gh.items["app"][0]["labels"] = [{"name": "agent-ready"}]
        self.gh.control_issues = self.control.control_issues
        self.gh.comment_map.update(self.control.comment_map)
        planned = planner.build_plan(fx.cfg(review_retry_minutes=0), self.gh, rounds.NOW, 2, ())
        work_actions = [a for a in planned["actions"] if a["type"] == "work"]
        (action,) = work_actions
        self.assertEqual(action["reason"], "resume")
        self.assertEqual(work.parse_prior(action["resume"]["prior"])["run"], 701)
        self.assertIn("approved; only its publish failed, so it is published as it stands", action["why"])

    def test_without_the_approval_in_the_ledger_the_gate_is_asked(self):
        """A `pending=publish` line whose approval is not in the ledger (or not
        for those commits) is not taken on its word: the gate reviews."""
        _verified, archive = self.first_run_out_of_allowance()
        (line,) = self.kept_lines()
        for (name, number), comments in self.control.comment_map.items():
            if name == rounds.CONTROL:
                self.control.comment_map[(name, number)] = [c for c in comments if "agent-review " not in c["body"] or "run=701" not in c["body"]]
        resumed = dict(self.first_inputs(), attempt=2, round=2, reason="resume",
                       prior=work.prior_text([701], line["archive"], line["sha256"], line["head"], line["base"], line["contract"]))
        self.one_run(702, resumed, archive)
        self.assertEqual(len(self.prompts["author"]), 1, "still no writer")
        self.assertEqual(len(self.prompts["gate"]), 2, "the gate is asked")
        self.assertEqual(self.published(), [])

    def test_only_an_approval_is_kept_for_its_publish(self):
        self.case["rounds"][0]["gate"] = {"verdict": "unavailable"}
        with out_of_allowance_in_finish(self.gh):
            self.one_run(701, self.first_inputs())
        self.assertFalse(any(line["pending_publish"] for line in self.kept_lines()))

    def test_the_kept_line_reads_back(self):
        sha, head, base = "a" * 64, "b" * 40, "c" * 40
        line = markers.kept_marker("app", 7, 1, 701, 7011, sha, head, base, "none", [701], False, None, pending_publish=True)
        self.assertIn(" pending=publish -->", line)
        (entry,) = markers.kept_entries([fx.comment(line, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry["pending_publish"], entry["pending_review"]), (True, True))
        (review,) = markers.kept_entries([fx.comment(line.replace("publish", "review"), user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((review["pending_publish"], review["pending_review"]), (False, True))


if __name__ == "__main__":
    import unittest
    unittest.main()
