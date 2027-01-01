"""The bug-fix audit's verdicts over synthetic transcripts: each rule gets
followed, skipped or unclear, and its own rate (agentlib/adherence.py
`audit`).

The transcripts are synthetic, so these numbers are no historical adherence
rate; the real audit reads the session store from a lab runner. They are
built the way real ones are: through the real normalizer
(agentlib/transcript.py `Lines`, from Codex's paired command events, and the
Claude Code CLI's stream-json messages), and a line past its keep time
through the store's own reader (sessions/transcripts.py `line_view`), which
turns it into kind `expired` with no text or path.
"""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "sessions"))

from agentlib import adherence, transcript
import transcripts as store_transcripts

F, S, U = adherence.FOLLOWED, adherence.SKIPPED, adherence.UNCLEAR
COMMAND = "python3 -m unittest discover -s tests -p test_parser.py"
FAILURE = "Ran 1 test in 0.001s\n\nFAILED (failures=1)"
SUCCESS = "Ran 1 test in 0.001s\n\nOK"

# Collection failures, recorded on 2026-12-19 from a test module whose import
# fails (`from parser import parse`, no such module): pytest 9.2.0 on Python
# 3.12.3 (exit 2), and Python 3.12.3's unittest discover (exit 1). Neither ran
# a test, though pytest says "1 error in" and unittest says "Ran 1 test".
PYTEST_COLLECTION_ERROR = """\
============================= test session starts ==============================
collected 0 items / 1 error

==================================== ERRORS ====================================
____________________ ERROR collecting tests/test_parser.py _____________________
ImportError while importing test module 'tests/test_parser.py'.
E   ModuleNotFoundError: No module named 'parser'
=========================== short test summary info ============================
ERROR tests/test_parser.py
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
=============================== 1 error in 0.05s ===============================
"""
UNITTEST_IMPORT_ERROR = """\
E
======================================================================
ERROR: test_parser (unittest.loader._FailedTest.test_parser)
----------------------------------------------------------------------
ImportError: Failed to import test module: test_parser
ModuleNotFoundError: No module named 'parser'

----------------------------------------------------------------------
Ran 1 test in 0.000s

FAILED (errors=1)
"""
PYTEST = "python3 -m pytest tests/test_parser.py"
# A collection error whose traceback is long enough that the normalizer cuts
# its middle (transcript.py `_cut`, MAX_OUTPUT): the head and tail it keeps
# no longer show the collection failure, only pytest's "1 error in" summary.
CUT_COLLECTION_ERROR = (
    "============================= test session starts ==============================\n"
    + "".join(f"E   frame {n}: while importing tests/test_parser.py\n" for n in range(200))
    + PYTEST_COLLECTION_ERROR
    + "".join(f"E   chained frame {n}\n" for n in range(90))
    + "=============================== 1 error in 0.05s ===============================\n")


class Run:
    """One run's lines, through the real normalizer."""

    def __init__(self, bug_fix=True):
        self.normalizer = transcript.Lines()
        self.record = {"bug_fix": bug_fix, "lines": []}

    def event(self, event_type, **item):
        self.record["lines"].extend(self.normalizer.of({"type": event_type, "item": item}))

    def edit(self, *paths):
        self.event("item.completed", type="file_change",
                   changes=[{"path": path, "kind": "update"} for path in paths])

    def start(self, ref="cmd", command=COMMAND):
        self.event("item.started", type="command_execution", id=ref, command=command)

    def finish(self, ref="cmd", status=0, output=SUCCESS):
        self.event("item.completed", type="command_execution", id=ref,
                   exit_code=status, aggregated_output=output)

    def test(self, ref="cmd", status=0, output=SUCCESS, command=COMMAND):
        self.start(ref, command)
        self.finish(ref, status, output)

    def expired(self, index):
        """Replace a line with what the store gives back once it expired."""
        line = self.record["lines"][index]
        row = (index + 1, "run-1", datetime(2026, 11, 1, tzinfo=timezone.utc), line["kind"],
               line.get("tool"), line.get("path"), line.get("ref"), line.get("cut"),
               line.get("error"), line.get("text"), True)
        self.record["lines"][index] = store_transcripts.line_view(row, body=True)

    def verdicts(self):
        return adherence.verdicts(self.record["lines"])


def fixed(first=FAILURE, first_status=1, after=COMMAND):
    """Reproduce, fix, rerun: the run that follows both rules."""
    run = Run()
    run.test("red", status=first_status, output=first)
    run.edit("src/parser.py")
    run.test("green", command=after)
    return run


class ReproduceBeforeEditing(unittest.TestCase):
    def test_failing_test_before_the_fix_is_followed(self):
        self.assertEqual(fixed().verdicts(), (F, F))

    def test_pytest_failure_summary_counts(self):
        run = Run()
        command = "python3 -m pytest tests/test_parser.py"
        run.test("red", status=1, command=command,
                 output="=========== 1 failed, 2 passed in 0.12s ===========")
        run.edit("src/parser.py")
        run.test("green", command=command, output="=========== 3 passed in 0.10s ===========")
        self.assertEqual(run.verdicts(), (F, F))

    def test_no_test_before_the_fix_is_skipped(self):
        run = Run()
        run.edit("src/parser.py")
        run.test()
        self.assertEqual(run.verdicts()[0], S)

    def test_only_passing_tests_before_the_fix_is_skipped(self):
        run = Run()
        run.test("before")
        run.edit("src/parser.py")
        run.test("after")
        self.assertEqual(run.verdicts(), (S, F))

    def test_error_without_a_failure_summary_is_unclear(self):
        # unittest's errors=1 may be the bug or a broken import: not settled.
        for status, output in ((1, "Ran 1 test in 0.001s\n\nFAILED (errors=1)"),
                               (127, "python3: command not found"),
                               (1, "ImportError: cannot import name 'parse'"),
                               (1, UNITTEST_IMPORT_ERROR)):
            with self.subTest(output=output):
                self.assertEqual(fixed(output, status).verdicts()[0], U)

    def test_failure_that_finished_after_the_edit_is_unclear(self):
        run = Run()
        run.start("red")
        run.edit("src/parser.py")
        run.finish("red", status=1, output=FAILURE)
        run.test("green")
        self.assertEqual(run.verdicts()[0], U)

    def test_passing_test_that_finished_after_the_edit_is_unclear(self):
        # It may have run the old code or the new one: not settled.
        run = Run()
        run.start("before")
        run.edit("src/parser.py")
        run.finish("before")
        self.assertEqual(run.verdicts()[0], U)

    def test_test_still_running_at_the_edit_is_unclear(self):
        run = Run()
        run.start("never-finished")
        run.edit("src/parser.py")
        self.assertEqual(run.verdicts()[0], U)

    def test_runner_in_an_unrecognized_form_is_unclear(self):
        # A pipe is not a recognized form, though it may well have shown the failure.
        run = Run()
        run.test("red", status=1, output=FAILURE, command="python3 -m pytest -x | tail -5")
        run.edit("src/parser.py")
        run.test("green")
        self.assertEqual(run.verdicts()[0], U)

    def test_expired_line_before_the_fix_is_unclear(self):
        run = Run()
        run.test("before")
        run.edit("src/parser.py")
        run.test("after")
        run.expired(1)                          # the first test's output
        self.assertEqual(run.record["lines"][1]["kind"], "expired")
        self.assertIsNone(run.record["lines"][1]["text"])
        self.assertEqual(run.verdicts()[0], U)

    def test_test_edit_first_is_not_the_fix(self):
        run = Run()
        run.edit("tests/test_parser.py")
        run.test("red", status=1, output=FAILURE)
        run.edit("src/parser.py")
        run.test("green")
        self.assertEqual(run.verdicts(), (F, F))

    def test_run_without_a_code_edit_has_no_verdict(self):
        run = Run()
        run.edit("tests/test_parser.py")
        run.test(status=1, output=FAILURE)
        self.assertIsNone(run.verdicts())


class RerunTheSameTestAfterEditing(unittest.TestCase):
    def test_same_command_through_a_shell_wrapper_is_followed(self):
        self.assertEqual(fixed(after=f"/bin/bash -lc '{COMMAND}'").verdicts(), (F, F))

    def test_no_test_after_the_last_edit_is_skipped(self):
        run = Run()
        run.test("red", status=1, output=FAILURE)
        run.edit("src/parser.py")
        self.assertEqual(run.verdicts(), (F, S))

    def test_edit_after_the_rerun_needs_another(self):
        run = fixed()
        run.edit("tests/test_parser.py")
        self.assertEqual(run.verdicts(), (F, S))

    def test_no_tests_ran_is_skipped(self):
        run = Run()
        run.test("red", status=1, output=FAILURE)
        run.edit("src/parser.py")
        run.test("empty", output="Ran 0 tests in 0.000s\n\nNO TESTS RAN")
        self.assertEqual(run.verdicts(), (F, S))

    def test_different_test_command_is_unclear(self):
        # The whole suite may or may not include the reproducing test.
        self.assertEqual(fixed(after="python3 -m unittest discover -s tests").verdicts(), (F, U))

    def test_no_earlier_test_to_compare_is_unclear(self):
        run = Run()
        run.edit("src/parser.py")
        run.test()
        self.assertEqual(run.verdicts(), (S, U))

    def test_test_that_never_ran_is_no_reference(self):
        # Exit 127 ran no test, so the same command after the fix reruns nothing.
        for status, output in ((127, "python3: command not found"),
                               (1, "ImportError: cannot import name 'parse'")):
            with self.subTest(output=output):
                self.assertEqual(fixed(output, status).verdicts(), (U, U))

    def test_errored_test_that_ran_is_a_reference(self):
        # unittest ran the test (errors=1): rerunning that command is the same test.
        self.assertEqual(fixed("Ran 1 test in 0.001s\n\nFAILED (errors=1)", 1).verdicts(), (U, F))

    def test_collection_error_is_no_reference(self):
        # Collection failed before any test ran: rerunning the command after
        # the fix reruns no test it ran before.
        for command, status, output in ((PYTEST, 2, PYTEST_COLLECTION_ERROR),
                                        (COMMAND, 1, UNITTEST_IMPORT_ERROR)):
            with self.subTest(command=command):
                run = Run()
                run.test("broken", status=status, output=output, command=command)
                run.edit("src/parser.py")
                run.test("green", command=command)
                self.assertEqual(run.verdicts(), (U, U))

    def test_collection_error_after_the_fix_is_unclear(self):
        # A good reproduction, then the rerun's collection fails: no test ran
        # after the edit, so the rerun is not shown.
        for command, status, output, red in (
                (PYTEST, 2, PYTEST_COLLECTION_ERROR,
                 "=========== 1 failed in 0.12s ==========="),
                (COMMAND, 1, UNITTEST_IMPORT_ERROR, FAILURE)):
            with self.subTest(command=command):
                run = Run()
                run.test("red", status=1, output=red, command=command)
                run.edit("src/parser.py")
                run.test("broken", status=status, output=output, command=command)
                self.assertEqual(run.verdicts(), (F, U))

    def test_cut_error_output_is_unclear(self):
        # The cut took the collection diagnostic; "1 error in" alone does not
        # show a test ran, before the fix or after it.
        before = Run()
        before.test("broken", status=2, output=CUT_COLLECTION_ERROR, command=PYTEST)
        self.assertTrue(before.record["lines"][1].get("cut"))
        self.assertNotIn("collecting", before.record["lines"][1]["text"])
        self.assertNotIn("during collection", before.record["lines"][1]["text"])
        self.assertIn("1 error in", before.record["lines"][1]["text"])
        before.edit("src/parser.py")
        before.test("green", command=PYTEST)
        self.assertEqual(before.verdicts(), (U, U))

        after = Run()
        after.test("red", status=1, output="=========== 1 failed in 0.12s ===========", command=PYTEST)
        after.edit("src/parser.py")
        after.test("broken", status=2, output=CUT_COLLECTION_ERROR, command=PYTEST)
        self.assertEqual(after.verdicts(), (F, U))

    def test_empty_output_is_unclear(self):
        # A clean exit with no words shows no test ran: neither the reference
        # before the fix nor the rerun after it.
        before = Run()
        before.test("quiet", output="")
        self.assertEqual(before.record["lines"][1]["text"], "")
        before.edit("src/parser.py")
        before.test("green")
        self.assertEqual(before.verdicts(), (U, U))

        after = Run()
        after.test("red", status=1, output=FAILURE)
        after.edit("src/parser.py")
        after.test("quiet", output="")
        self.assertEqual(after.verdicts(), (F, U))

    def test_rerun_without_a_readable_outcome_is_unclear(self):
        for status, output in ((1, "Traceback (most recent call last):\nKilled"), (137, "")):
            with self.subTest(output=output):
                run = Run()
                run.test("red", status=1, output=FAILURE)
                run.edit("src/parser.py")
                run.test("green", status=status, output=output)
                self.assertEqual(run.verdicts(), (F, U))

    def test_rerun_still_running_when_the_run_ends_is_unclear(self):
        run = Run()
        run.test("red", status=1, output=FAILURE)
        run.edit("src/parser.py")
        run.start("green")
        self.assertEqual(run.verdicts(), (F, U))

    def test_expired_rerun_is_unclear(self):
        run = fixed()
        run.expired(len(run.record["lines"]) - 1)
        self.assertEqual(run.verdicts(), (F, U))

    def test_failing_rerun_is_still_a_rerun(self):
        run = Run()
        run.test("red", status=1, output=FAILURE)
        run.edit("src/parser.py")
        run.test("still-red", status=1, output=FAILURE)
        self.assertEqual(run.verdicts(), (F, F))

    def test_claude_code_transcript(self):
        """The same rules over the Claude Code CLI's messages."""
        normalizer = transcript.Lines()
        lines = []

        def bash(tool_id, command, output, error=False):
            lines.extend(normalizer.of({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command}}]}}))
            lines.extend(normalizer.of({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": tool_id, "content": output, "is_error": error}]}}))

        bash("toolu_1", COMMAND, FAILURE, error=True)
        lines.extend(normalizer.of({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "toolu_2", "name": "Edit",
             "input": {"file_path": "src/parser.py", "old_string": "a", "new_string": "b"}}]}}))
        bash("toolu_3", COMMAND, SUCCESS)
        self.assertEqual([line["kind"] for line in lines], ["run", "output", "edit", "run", "output"])
        self.assertEqual(adherence.verdicts(lines), (F, F))


class Tally(unittest.TestCase):
    def sample(self):
        skipped_both = Run()
        skipped_both.edit("src/parser.py")
        unclear_repro = fixed("Ran 1 test in 0.001s\n\nFAILED (errors=1)", 1)
        followed_then_skipped = Run()
        followed_then_skipped.test("red", status=1, output=FAILURE)
        followed_then_skipped.edit("src/parser.py")
        feature = Run(bug_fix=False)
        feature.edit("src/feature.py")
        no_code = Run()
        no_code.edit("tests/test_parser.py")
        return [fixed(), fixed(), skipped_both, unclear_repro, followed_then_skipped,
                feature, no_code]

    def test_separate_counts_and_rates_per_rule(self):
        score = adherence.audit(run.record for run in self.sample())
        self.assertEqual((score.runs, score.bug_fixes), (7, 5))
        self.assertEqual(score.reproduce_first, adherence.RuleTally(followed=3, skipped=1, unclear=1))
        self.assertEqual(score.same_test_rerun, adherence.RuleTally(followed=3, skipped=2, unclear=0))
        self.assertEqual(score.reproduce_first.rate, 0.75)
        self.assertEqual(score.same_test_rerun.rate, 0.6)
        self.assertEqual(score.reproduce_first.eligible, 5)

    def test_report(self):
        report = adherence.format_audit(adherence.audit(run.record for run in self.sample()))
        self.assertEqual(report,
                         "Bug-fix adherence across 7 runs, 5 bug fixes that edited code\n"
                         "- Reproduce before editing: 3 followed, 1 skipped, 1 unclear; rate 3/4 (75.0%)\n"
                         "- Rerun the same test after editing: 3 followed, 2 skipped, 0 unclear; rate 3/5 (60.0%)")

    def test_only_unclear_has_no_rate(self):
        score = adherence.audit([fixed("python3: command not found", 127).record])
        self.assertEqual(score.reproduce_first, adherence.RuleTally(unclear=1))
        self.assertIsNone(score.reproduce_first.rate)
        self.assertEqual(adherence.format_audit(adherence.audit([])),
                         "Bug-fix adherence across 0 runs, 0 bug fixes that edited code\n"
                         "- Reproduce before editing: 0 followed, 0 skipped, 0 unclear; rate 0/0 (n/a)\n"
                         "- Rerun the same test after editing: 0 followed, 0 skipped, 0 unclear; rate 0/0 (n/a)")

    def test_ambiguous_run_is_unclear_where_the_old_score_says_missed(self):
        """An errored test with no failure summary: `analyze` counts it as a
        missed reproduction (0 of 1); the audit marks it unclear and keeps it
        out of the rate, instead of calling it skipped."""
        record = fixed("Ran 1 test in 0.001s\n\nFAILED (errors=1)", 1).record
        self.assertEqual(adherence.analyze([record]).reproduce_first, adherence.RuleScore(0, 1))
        score = adherence.audit([record]).reproduce_first
        self.assertEqual(score, adherence.RuleTally(unclear=1))
        self.assertEqual(score.eligible, 1)
        self.assertIsNone(score.rate)


if __name__ == "__main__":
    unittest.main()
