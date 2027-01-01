"""A send-back that was the system's own fault is given back
(agentlib/reviewcap.py `system_fault`; docs/how-it-works.md, "An unchanged
commit is not judged again").

On 2026-12-24 from 08:12 to 16:04 UTC the guards check before the gate
(tests/guards_check.py, control#6015) was missing from the checkout of attempts
resumed from an older one: 30 tickets' tests went red with "can't open file",
through no fault of their commits. After control#6073 fixed it, the writer
rightly changed nothing, and the same commit was refused as "sent back
before" (control#5431, start 8). Now that send-back neither stops the same
commit being tested and reviewed in full, nor counts toward the review cap,
the starts or the fix rounds. Only the engine's own words for exactly that
fault, recorded before the fix landed, are excused.
"""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import markers, reviewcap

import work

HEAD = "22ef1f154d2e8a4e10b6f4653c78061b7ce2e9b6"
BASE = "6971493f62195a113943f6a21f5dfadc0045a5ae"
FAULT = ("[new] The repository's tests failed before review: `python3 tests/guards_check.py` exited 2. The end of its output: python3: can't open file "
         "'/home/runner/_work/_temp/agent-area/repo/tests/guards_check.py': [Errno 2] No such file or directory")
BEFORE, AFTER = "2026-12-24T10:17:00Z", "2026-12-24T16:30:00Z"


def line(sha=HEAD, error="tests", reasons=(FAULT,), at=BEFORE, run=51541399163, verdict="request_changes", engine="tests", issue=5431):
    marker = (f"<!-- agent-review repo=agents issue={issue} verdict={verdict} risk=medium sha={sha} base={BASE}" + (f" error={error}" if error else "")
              + f" run={run} round=2 writer=claude -->")
    body = "\n".join([marker, f"agents, issue #{issue}, commit {sha[:12]}: Changes requested (engine {engine})", *(f"- {r}" for r in reasons)])
    return {"user": {"login": work.ACTIONS_BOT}, "body": body, "created_at": at, "updated_at": at}


def entries(*comments):
    return markers.ledger_entries(list(comments), work.ACTIONS_BOT)


def refusal(at="2026-12-24T16:23:59Z", run=51622326652):
    # As the checks wrote it at 16:23 UTC on control#5431, before this change.
    why = (f"{markers.UNCHANGED_SENDBACK} {HEAD[:12]} was sent back (tests, 2026-12-24 10:17 UTC): the same commit is not tested or reviewed again. "
           f"Still open: {FAULT[:200]}")
    return line(error="checks", engine="checks", reasons=(f"The system's checks refused the commits: {why}",), at=at, run=run)


class WhichSendBackIsTheSystems(unittest.TestCase):
    def test_the_engines_words_for_the_missing_guards_check_before_the_fix(self):
        self.assertTrue(reviewcap.system_fault(entries(line())[0]))

    def test_never_after_the_fix_landed(self):
        self.assertFalse(reviewcap.system_fault(entries(line(at=AFTER))[0]))

    def test_never_other_words_or_more_of_them(self):
        for reasons in ((FAULT + " and more",), (FAULT, "[new] Another finding."), ("[new] " + FAULT[6:].replace("exited 2", "exited 1"),),
                        (FAULT.replace("/home/runner/_work/_temp/agent-area/repo", "/tmp/x"),)):
            with self.subTest(reasons=reasons):
                self.assertFalse(reviewcap.system_fault(entries(line(reasons=reasons))[0]))

    def test_never_a_reviewers_line(self):
        self.assertFalse(reviewcap.system_fault(entries(line(error="", engine="gate"))[0]))


class TheSameCommitIsTestedAgain(unittest.TestCase):
    def test_after_such_a_send_back_the_unchanged_commit_is_not_refused(self):
        self.assertIsNone(work.unchanged_sendback(entries(line()), "agents", 5431, HEAD, run=99))

    def test_a_real_send_back_of_the_same_commit_still_stands(self):
        real = line(error="", engine="gate", reasons=("[new] The count is off by one.",), at="2026-12-24T09:00:00Z", run=5)
        why = work.unchanged_sendback(entries(real, line()), "agents", 5431, HEAD, run=99)
        self.assertIn("Still open: [new] The count is off by one.", why)

    def test_a_red_check_after_the_fix_still_stands(self):
        self.assertIsNotNone(work.unchanged_sendback(entries(line(at=AFTER)), "agents", 5431, HEAD, run=99))


class NothingCountsAgainstTheTicket(unittest.TestCase):
    def test_no_review_of_the_cap_and_no_send_back_without_progress(self):
        lines = entries(line(), refusal())
        self.assertEqual(reviewcap.faulted_runs(lines), frozenset({51541399163, 51622326652}))
        self.assertEqual(reviewcap.used(lines, "agents", 5431), 0)
        self.assertEqual(reviewcap.no_progress(lines, "agents", 5431)[0], 0)

    def test_a_refusal_that_cites_a_real_send_back_still_counts(self):
        real = line(error="", engine="gate", reasons=("[new] The count is off by one.",), at="2026-12-24T09:00:00Z", run=5)
        lines = entries(real, line(), refusal())
        self.assertEqual(reviewcap.faulted_runs(lines), frozenset({51541399163}))
        self.assertEqual(reviewcap.used(lines, "agents", 5431), 2)

    def test_the_start_and_the_fix_round_it_spent_are_given_back(self):
        def run_line(kind, run, **more):
            return {"kind": kind, "repo": "agents", "issue": 5431, "epoch": "e", "run": run, "mode": "fix", "account": 1, "task": "t", **more}
        lines = [run_line("start", 1), run_line("dispatched", 1, work=100), run_line("round", 100, round=2),
                 run_line("start", 2), run_line("dispatched", 2, work=51622326652)]
        item = markers.WorkItem(lines, reviewcap.faulted_runs(entries(line(), refusal())))
        self.assertEqual([s["run"] for s in item.starts], [1])
        self.assertEqual(len(item.rounds), 1, "the round line is by run 100, which no fault ended")
        self.assertEqual(len(markers.WorkItem(lines, frozenset({100, 51622326652})).rounds), 0)
        self.assertEqual(len(markers.WorkItem(lines).starts), 2, "without faults, as before")


UNREAD = ("[new] The repository's tests failed before review: `if [ -f tests/guards_check.py ]; then python3 tests/guards_check.py; else echo no guards_check.py "
          "in this checkout, CI runs the guards; fi` exited 1. The end of its output: File \"/home/runner/_work/_temp/agent-area/repo/tests/mcp_wire.py\", "
          "line 89, in sdk_client from mcp import Client, StdioServerParameters ModuleNotFoundError: No module named 'mcp' ===== ERROR: test_the_sdk_client_calls_a_tool "
          "---------- Ran 898 tests in 134.362s FAILED (errors=5, skipped=2) red: test_desk. The change's base can't be read here, so these stand as the change's.")
IN_WINDOW, BEFORE_IT, AFTER_IT = "2026-12-26T06:01:25Z", "2026-12-26T05:58:00Z", "2026-12-26T16:12:00Z"


class TheBaseThatCouldNotBeRead(unittest.TestCase):
    """From 2026-12-26 06:01 UTC until control#6687 landed (16:11 UTC), ten
    tickets' kept work, carried on from 24 December, was sent back because
    the guards check could not read the change's base: the clone held too
    little of the default branch. Only packages the check machine lacks
    were red (`mcp`, `yaml`), on the base too. Those send-backs are given
    back; nothing outside that window or those words."""

    def test_the_tests_jobs_words_in_the_window(self):
        for at in (IN_WINDOW, "2026-12-26T13:43:28Z"):
            with self.subTest(at=at):
                self.assertTrue(reviewcap.system_fault(entries(line(reasons=(UNREAD,), at=at))[0]))
        yaml = UNREAD.replace("No module named 'mcp'", "No module named 'yaml'").replace("red: test_desk.", "red: test_batched_reads, test_old_runs_on_the_forge.")
        self.assertTrue(reviewcap.system_fault(entries(line(reasons=(yaml,), at=IN_WINDOW))[0]))

    def test_never_before_or_after_it(self):
        for at in (BEFORE_IT, AFTER_IT, BEFORE):
            with self.subTest(at=at):
                self.assertFalse(reviewcap.system_fault(entries(line(reasons=(UNREAD,), at=at))[0]))

    def test_never_a_red_of_the_changes_own_or_other_words(self):
        for reasons in ((UNREAD.replace("ModuleNotFoundError: No module named 'mcp'", "AssertionError: 2 != 3"),),
                        (UNREAD.replace("No module named 'mcp'", "No module named 'requests'"),),
                        (UNREAD + " and more",), (UNREAD, "[new] Another finding."),
                        (UNREAD.replace("The change's base can't be read here", "Its base is red too"),),
                        (UNREAD.replace("exited 1", "exited 2"),)):
            with self.subTest(reasons=reasons[0][-120:]):
                self.assertFalse(reviewcap.system_fault(entries(line(reasons=reasons, at=IN_WINDOW))[0]))

    def test_never_a_reviewers_line(self):
        self.assertFalse(reviewcap.system_fault(entries(line(reasons=(UNREAD,), at=IN_WINDOW, error="", engine="gate"))[0]))

    def test_the_same_commit_is_tested_again_and_nothing_counts(self):
        lines = entries(line(reasons=(UNREAD,), at=IN_WINDOW, issue=5482, run=51902696778))
        self.assertIsNone(work.unchanged_sendback(lines, "agents", 5482, HEAD, run=99))
        self.assertEqual(reviewcap.faulted_runs(lines), frozenset({51902696778}))
        self.assertEqual(reviewcap.used(lines, "agents", 5482), 0)
        self.assertEqual(reviewcap.no_progress(lines, "agents", 5482)[0], 0)


if __name__ == "__main__":
    unittest.main()
