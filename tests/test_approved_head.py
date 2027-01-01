"""A fix run that found nothing to change on an approved commit (docs/how-it-works.md,
"Nothing to change on an approved commit"; agentlib/approvedhead.py). brodec#1455, 24 December
2026: the gate approved the commit, a runner was taken away, a fix run started on the red check
and rightly committed nothing, and "changes requested" was written on the approved commit. Seven
fix runs, two hours and three quarters. What the run itself writes: tests/test_same_head_review.py."""

import unittest
from datetime import datetime, timezone

import fake_github as fx
from fake_github import ACTIONS_BOT, SHA

from agentlib import approvedhead, handoffnote, stall

import test_nextstep as tn
import test_stall as ts

LOG = ("2026-12-24T19:20:00.1Z Run cargo test\n2026-12-24T19:20:03.2Z error: the disk of `runner-3` is full @everyone\n"
       "2026-12-24T19:20:03.3Z cleaning up\n")
REFUSED = f"The system's checks refused the commits: {approvedhead.UNKNOWN}."


class ApprovedHead(unittest.TestCase):
    setUp, plan, pull, stalls = ts.Stalled.setUp, ts.Stalled.plan, ts.Stalled.pull, ts.Stalled.stalls

    def said(self, minutes, sha=SHA, words=approvedhead.nothing):
        """The note a fix run left `minutes` ago."""
        note = handoffnote.note("app#7", f"start 2 pushed nothing ({words(sha)})", "none", 940, datetime.now(timezone.utc), None, "none")
        return fx.comment(handoffnote.comment("app", 7, "a" * 32, note), user=ACTIONS_BOT, at=fx.ago(minutes=minutes))

    def again(self, minutes, try_=1):
        return fx.comment(stall.comment(("app", 7), 12, SHA, "red", "rerun", try_, fx.TICK_RUN, "retry"), user=ACTIONS_BOT, at=fx.ago(minutes=minutes))

    def red(self, *reviews, stalls=(), log=LOG, began=300, labeled=600):
        self.setUp()
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA, "approve", "low", reasons=[], at=fx.ago(minutes=400), engine="gate"), *reviews])
        self.stalls(*stalls)
        self.pull(checks=[fx.check("unit", conclusion="failure", id=41)])
        self.gh.sha_runs = {("app", SHA): [{"id": 9, "name": "CI", "path": ".github/workflows/ci.yml", "event": "pull_request", "status": "completed", "conclusion": "failure",
                                           "created_at": fx.ago(minutes=300), "run_started_at": fx.ago(minutes=began), "updated_at": fx.ago(minutes=2)}]}
        self.gh.job_log_tail = lambda owner, name, job_id, tail: log
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(minutes=labeled))]
        return self.plan(cfg=tn.CHOOSING)

    def test_a_red_check_gets_its_fix_run_until_one_says_nothing_is_wrong(self):
        for lines in ((), (self.said(60, sha="b" * 40),), (self.said(60, words=lambda _sha: "the agent stopped without committing anything"),)):
            (work,) = ts.kinds(self.red(*lines), "work")
            self.assertEqual((work["mode"], work["reason"]), ("fix", "checks"))

    def test_what_failed_runs_once_more_after_it_and_no_work_starts(self):
        """Also where it was tried before the fix run: that try was another one."""
        for before in ((), (self.again(120),)):
            p = self.red(self.said(60), stalls=before)
            self.assertEqual(ts.kinds(p, "work") + ts.kinds(p, "stuck"), [])
            (again,) = ts.kinds(p, "stall")
            self.assertEqual((again["shape"], again["step"], again["pr"], again["sha"], again["try_"]), ("red", "rerun", 12, SHA, len(before) + 1))
            self.assertTrue(again["found_right"])

    def test_just_started_again_it_waits(self):
        p = self.red(self.said(60), stalls=(self.again(5),))
        self.assertEqual([ts.kinds(p, kind) for kind in ("work", "stall", "stuck")], [[], [], []])

    def test_red_again_it_is_the_leads_with_the_check_and_the_line_that_failed(self):
        for asked, began in ((40, 30), (40, 300), (5, 3)):
            p = self.red(self.said(60), stalls=(self.again(asked),), began=began)
            self.assertEqual(ts.kinds(p, "work") + ts.kinds(p, "stall"), [])
            (stuck,) = ts.kinds(p, "stuck")
            self.assertEqual(stuck["number"], 12)
            self.assertTrue(stuck["comment"].startswith(approvedhead.HEADING))
            self.assertIn("failing checks: unit", stuck["comment"])
            self.assertIn("error: the disk of `runner-3` is full", stuck["comment"])
            self.assertNotIn("@everyone", stuck["comment"], "a log mentions nobody")
        p = self.red(self.said(60), stalls=(self.again(40),), log=tn.UNITTEST_FAIL)
        self.assertIn("test_refund_is_counted (test_planner)", ts.kinds(p, "stuck")[0]["comment"])

    def test_started_again_since_it_gets_a_fix_run_as_any_other(self):
        """By a person's label or VECTOR's ruling: the next run has new words to go by."""
        p = self.red(self.said(60), stalls=(self.again(40),), labeled=20)
        self.assertEqual([a["reason"] for a in ts.kinds(p, "work")], ["checks"])

    def green(self, *reviews):
        self.setUp()
        self.gh.state_issue("Reviews", 2, list(reviews))
        self.pull()
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready", at=fx.ago(minutes=600))]
        return self.plan()

    def test_the_approval_merges_it_once_its_check_is_green(self):
        yes = fx.ledger("app", 7, SHA, "approve", "low", reasons=[], at=fx.ago(minutes=400), engine="gate")
        p = self.green(yes, self.said(60))
        self.assertEqual((len(ts.kinds(p, "merge")), ts.kinds(p, "work") + ts.kinds(p, "review")), (1, []))

    def test_an_approved_commit_refused_before_this_gets_one_review_and_no_fix_run(self):
        yes = fx.ledger("app", 7, SHA, "approve", "low", reasons=[], at=fx.ago(minutes=400), engine="gate")
        old = lambda minutes, why=REFUSED: fx.ledger("app", 7, SHA, "request_changes", "medium", "checks", [why], at=fx.ago(minutes=minutes))  # noqa: E731
        no = fx.ledger("app", 7, SHA, "request_changes", "medium", reasons=["[new] It drops a line."], at=fx.ago(minutes=350), engine="gate")
        again = fx.ledger("app", 7, SHA, "approve", "low", reasons=[], at=fx.ago(minutes=20), engine="gate")
        for lines, kind in (((yes, old(300)), "review"), ((yes, old(300), old(200)), "review"), ((yes, old(300), again), "merge"), ((yes, no, old(300)), "work"),
                            ((old(300),), "work"), ((yes, old(300, "The system's checks refused the commits: a credential.")), "work"), ((yes, old(300), no | {"created_at": fx.ago(minutes=100)}), "work")):
            p = self.green(*lines)
            self.assertEqual([a["type"] for a in p["actions"] if a["type"] in ("work", "review", "merge", "stuck")], [kind], len(lines))

    def test_the_line_that_failed(self):
        line = approvedhead.failing_line
        self.assertEqual(line(tn.RUFF), "##[error]Process completed with exit code 1.")
        self.assertEqual(line("unit: conclusion: failure\nall was well\n"), "all was well")
        self.assertEqual(line(""), "")

    def test_a_registrys_limit_is_no_fault_of_the_change(self):
        """echomancer#24, 25 December 2026: a fix run was started for it."""
        log = ("2026-12-25T09:28:48.4Z ##[command]/usr/bin/docker pull public.ecr.aws/docker/library/neo4j\n"
               "2026-12-25T09:28:48.9Z Error response from daemon: error from registry: Data limit exceeded\n##[error]Docker pull failed with exit code 1\n")
        p = self.red(log=log)
        self.assertEqual((len(ts.kinds(p, "stall")), ts.kinds(p, "work")), (1, []))
        self.assertIn("the container registry timed out or refused", ts.kinds(p, "stall")[0]["why"])
        self.assertEqual(len(ts.kinds(self.red(log="AssertionError: Data limit exceeded\n"), "work")), 1, "a product's own words are its own")


if __name__ == "__main__":
    unittest.main()
