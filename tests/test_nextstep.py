"""Fix, a cheap retry or the other family, from what the failing checks said
(ticket 1553; agentlib/nextstep.py, planner `fix_or_stuck`). Real-looking
failure output for each branch; then the planner: a flake retries with no
attempt spent, a repeat goes to the clean restart (the other family), a local
failure gets its fix round, and the start line keeps the signature."""

import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, SHA

from agentlib import config, markers, nextstep, stall

import test_stall as ts

UNITTEST_FAIL = """\
2026-12-06T10:01:02.1234567Z ======================================================================
2026-12-06T10:01:02.1234567Z FAIL: test_refund_is_counted (test_planner.Refunds)
2026-12-06T10:01:02.1234567Z ----------------------------------------------------------------------
2026-12-06T10:01:02.1234567Z Traceback (most recent call last):
2026-12-06T10:01:02.1234567Z   File "/home/runner/work/agents/agents/tests/test_planner.py", line 812, in test_refund_is_counted
2026-12-06T10:01:02.1234567Z     self.assertEqual(work["attempt"], 2)
2026-12-06T10:01:02.1234567Z AssertionError: 3 != 2
2026-12-06T10:01:02.1234567Z Ran 4123 tests in 212.4s
2026-12-06T10:01:02.1234567Z FAILED (failures=1)
2026-12-06T10:01:03.0000000Z ##[error]Process completed with exit code 1.
"""
CARGO_FAIL = """\
test fleet::tests::card_shows_round ... FAILED
failures:
---- fleet::tests::card_shows_round stdout ----
thread 'fleet::tests::card_shows_round' panicked at src/fleet.rs:214:9:
assertion `left == right` failed
  left: "Fixing"
 right: "Fixing · round 1"
"""
RUFF = """\
scripts/agentlib/nextstep.py:41:5: F401 [*] `json` imported but unused
Found 1 error.
##[error]Process completed with exit code 1.
"""
RUNNER_LOST = """\
2026-12-06T09:12:44.0000000Z Run python3 -m unittest discover -s tests
2026-12-06T09:31:02.0000000Z ##[error]The runner has received a shutdown signal. This can happen when the runner service is stopped, or a manually started runner is canceled.
2026-12-06T09:31:02.0000000Z ##[error]The operation was canceled.
"""
NPM_RESET = """\
npm error code ECONNRESET
npm error network aborted
npm error network This is a problem related to network connectivity.
"""
OOM = "tests: conclusion: failure\n##[error]Process completed with exit code 137.\nKilled\n"
TIMED_OUT = "unit: conclusion: timed_out\n##[error]The job running on runner lab-x7k2p-runner-9q8wd has exceeded the maximum execution time of 30 minutes.\n"
RUST_BUILD = """\
error[E0308]: mismatched types
  --> src/fleet.rs:88:21
   |
88 |     let round: u32 = card.round;
   |                ---   ^^^^^^^^^^ expected `u32`, found `Option<u32>`
error: could not compile `brodec` (lib) due to 1 previous error
"""
SPREAD = "\n".join(f"src/{name}.ts:{n}:3 - error TS2339: Property 'session' does not exist on type 'Card'."
                   for n, name in enumerate(("fleet", "chat", "calendar", "crew", "docs", "pages", "sessions"), 1))


class Choose(unittest.TestCase):
    def step(self, text, **history):
        return nextstep.choose(text, history)

    def test_a_named_test_with_an_assertion_is_a_fix_round(self):
        step, why = self.step(UNITTEST_FAIL)
        self.assertEqual(step, "fix")
        self.assertIn("test_planner.Refunds.test_refund_is_counted", why)
        self.assertEqual(self.step(CARGO_FAIL)[0], "fix")

    def test_a_lint_line_in_a_file_is_a_fix_round(self):
        step, why = self.step(RUFF, touched=["scripts/agentlib/nextstep.py"])
        self.assertEqual(step, "fix")
        self.assertIn("scripts/agentlib/nextstep.py", why)

    def test_infrastructure_is_a_cheap_retry_once_per_head(self):
        for text in (RUNNER_LOST, NPM_RESET, OOM, TIMED_OUT):
            step, why = self.step(text)
            self.assertEqual(step, "retry", text)
            self.assertIn("no attempt is spent", why)
        step, why = self.step(RUNNER_LOST, retries=1)
        self.assertEqual(step, "fix", "after its retry, a fix round in case the change is the cause")
        self.assertIn("after 1 cheap retry", why)

    def test_a_test_that_passed_in_an_earlier_round_is_a_flake(self):
        self.assertEqual(self.step(UNITTEST_FAIL, passed=["test_planner.Refunds.test_refund_is_counted"])[0], "retry")
        self.assertEqual(self.step(UNITTEST_FAIL, passed=["test_other.Case.test_x"])[0], "fix")

    def test_an_assertion_next_to_a_network_word_is_not_infrastructure(self):
        self.assertEqual(self.step(UNITTEST_FAIL + "\nconnection reset by peer\n")[0], "fix")

    def test_the_same_failure_after_a_fix_round_escalates(self):
        later = UNITTEST_FAIL.replace("212.4s", "198.0s").replace("10:01:02", "11:40:09")
        self.assertEqual(nextstep.signature(UNITTEST_FAIL), nextstep.signature(later), "times and counts are not the failure")
        step, why = self.step(later, earlier=[nextstep.signature(UNITTEST_FAIL)], fix_rounds=1)
        self.assertEqual(step, "escalate")
        self.assertIn("same failure", why)
        self.assertNotEqual(nextstep.signature(CARGO_FAIL), nextstep.signature(UNITTEST_FAIL))

    def test_no_build_after_a_fix_round_escalates_but_not_before(self):
        self.assertEqual(self.step(RUST_BUILD)[0], "fix")
        self.assertEqual(self.step(RUST_BUILD, fix_rounds=1)[0], "escalate")

    def test_failures_across_many_files_escalate(self):
        step, why = self.step(SPREAD)
        self.assertEqual(step, "escalate")
        self.assertIn("7 files", why)

    def test_nothing_named_is_the_usual_fix_round(self):
        self.assertEqual(self.step("tests: conclusion: failure\n##[error]Process completed with exit code 1.\n")[0], "fix")
        self.assertEqual(self.step("")[0], "fix")


CHOOSING = config.parse(fx.BUSINESS + "fix_rounds:\n  choose_from_tests: true\n")


class Planner(unittest.TestCase):
    setUp, plan, pull, stalls = ts.Stalled.setUp, ts.Stalled.plan, ts.Stalled.pull, ts.Stalled.stalls

    def red(self, log, *ledger):
        self.pull(checks=[fx.check(conclusion="failure", id=41)])
        self.gh.job_log_tail = lambda owner, name, job_id, tail: log
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        if ledger:
            self.gh.run_ledger(*ledger)
        return self.plan(cfg=CHOOSING)

    def test_off_by_default_in_the_engine(self):
        self.assertFalse(fx.cfg().fix_rounds_choose_from_tests)

    def test_a_flake_restarts_the_checks_with_no_attempt_spent(self):
        p = self.red(RUNNER_LOST)
        self.assertEqual(ts.kinds(p, "work"), [])
        (rerun,) = ts.kinds(p, "stall")
        self.assertEqual((rerun["shape"], rerun["step"], rerun["pr"], rerun["sha"], rerun["try_"]), ("red", "rerun", 12, SHA, 1))
        self.assertIn("the tests say retry", rerun["why"])

    def stopped(self, *lines, began=180, ended=100):
        self.stalls(*lines)
        self.pull(checks=[fx.check(), fx.check("unit", conclusion="cancelled", id=41)])
        self.gh.sha_runs[("app", SHA)] = [{"id": 9, "name": "CI", "path": ".github/workflows/ci.yml", "event": "pull_request", "status": "completed", "conclusion": "cancelled",
                                           "run_started_at": fx.ago(minutes=began), "updated_at": fx.ago(minutes=ended)}]
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        return self.plan(cfg=CHOOSING)

    def started(self, minutes, try_=1):
        return fx.comment(stall.comment(("app", 7), 12, SHA, "cancelled", "rerun", try_, fx.TICK_RUN, "cancelled"), user=ACTIONS_BOT, at=fx.ago(minutes=minutes))

    def test_cancelled_checks_start_again_and_no_work_does(self):
        p = self.stopped()
        self.assertEqual(ts.kinds(p, "work"), [])
        (rerun,) = ts.kinds(p, "stall")
        self.assertEqual((rerun["shape"], rerun["step"], rerun["pr"], rerun["sha"], rerun["try_"]), ("cancelled", "rerun", 12, SHA, 1))

    def test_cancelled_and_in_conflict_it_is_rebased(self):
        self.pull(checks=[fx.check("unit", conclusion="cancelled", id=41)], mergeable=False)
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        p = self.plan(cfg=CHOOSING)
        self.assertEqual(([a["reason"] for a in ts.kinds(p, "work")], ts.kinds(p, "stall")), (["conflict"], []))

    def test_whoever_cancelled_them_may_start_them_again_first(self):
        for lines, ended in (([], 5), ([self.started(5)], 100)):
            self.setUp()
            p = self.stopped(*lines, ended=ended)
            self.assertEqual(ts.kinds(p, "work") + ts.kinds(p, "stall"), [], (lines, ended))

    def test_a_start_that_brought_no_run_is_no_second_cancel(self):
        """The `Stalls` line is written before the checks are started, and a retry of a flake is a line too."""
        (rerun,) = ts.kinds(self.stopped(self.started(40)), "stall")
        self.assertEqual(rerun["try_"], 2)
        self.setUp()
        retry = fx.comment(stall.comment(("app", 7), 12, SHA, "red", "rerun", 1, fx.TICK_RUN, "retry"), user=ACTIONS_BOT, at=fx.ago(minutes=200))
        self.assertEqual([a["try_"] for a in ts.kinds(self.stopped(retry), "stall")], [1])
        self.setUp()
        p = self.stopped(*[self.started(m, n) for m, n in ((40, 3), (70, 2), (95, 1))], began=300)
        self.assertEqual(ts.kinds(p, "work") + ts.kinds(p, "stall"), [])

    def test_cancelled_a_second_time_it_is_the_changes(self):
        """A job past its time limit ends cancelled too: a test that hangs gets its fix run."""
        (work,) = ts.kinds(self.stopped(self.started(60), began=59, ended=20), "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "checks"))
        self.assertIn("checks cancelled twice, with no result: unit", work["why"])

    def test_a_start_of_cancelled_checks_is_no_retry(self):
        """2026-12-22: the queue's cancels are started again, and the one retry of a machine's failure is still there after it."""
        self.stalls(self.started(30))
        with mock.patch.object(nextstep, "choose", wraps=nextstep.choose) as choose:
            self.red(RUNNER_LOST)
        self.assertEqual(choose.call_args.args[1]["retries"], 0)

    def test_after_its_retry_a_flake_gets_a_fix_round(self):
        retried = fx.comment(stall.comment(("app", 7), 12, SHA, "red", "rerun", 1, fx.TICK_RUN, "retry"), user=ACTIONS_BOT, at=fx.ago(minutes=30))
        self.stalls(retried)
        (work,) = ts.kinds(self.red(RUNNER_LOST), "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "checks"))
        self.assertIn("after 1 cheap retry", work["why"])

    def test_a_local_failure_gets_its_fix_round_with_the_signature(self):
        (work,) = ts.kinds(self.red(UNITTEST_FAIL), "work")
        self.assertEqual((work["mode"], work["reason"]), ("fix", "checks"))
        self.assertIn("the tests say fix", work["why"])
        self.assertEqual(work["tests"], nextstep.signature(UNITTEST_FAIL))

    def test_the_same_failure_again_goes_to_the_clean_restart(self):
        fix = fx.comment(markers.run_marker("start", "app", 7, fx.EPOCH, "fix", 1, run=fx.TICK_RUN, tests=nextstep.signature(UNITTEST_FAIL)) + "\nnote",
                         user=ACTIONS_BOT)
        (work,) = ts.kinds(self.red(UNITTEST_FAIL, fx.started("app", 7), fix), "work")
        self.assertEqual((work["mode"], work["reason"], work["restart"]["pr"]), ("new", "restart", 12))
        self.assertIn("the tests say escalate", work["why"])

    def test_the_start_line_keeps_the_signature(self):
        line = markers.run_marker("start", "app", 7, fx.EPOCH, "fix", 1, run=5, tests="0123456789ab")
        (entry,) = markers.run_entries([{"body": line, "user": {"login": ACTIONS_BOT}, "created_at": "2026-12-06T10:00:00Z"}], ACTIONS_BOT)
        self.assertEqual(entry["tests"], "0123456789ab")
        with self.assertRaises(ValueError):
            markers.run_marker("refund", "app", 7, fx.EPOCH, "new", 1, run=5, tests="0123456789ab")


if __name__ == "__main__":
    unittest.main()
