"""Adherence over transcript lines produced by the real normalizer."""

import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agentlib import adherence, transcript


COMMAND = "python3 -m unittest discover -s tests -p test_parser.py"
FAILURE = "Ran 1 test in 0.001s\n\nFAILED (failures=1)"
SUCCESS = "Ran 1 test in 0.001s\n\nOK"


class Record:
    """Build a run through Lines.of using Codex's paired command events."""

    def __init__(self, bug_fix=True):
        self.normalizer = transcript.Lines()
        self.value = {"bug_fix": bug_fix, "lines": []}

    def event(self, event_type, **item):
        self.value["lines"].extend(self.normalizer.of({"type": event_type, "item": item}))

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


class ReproduceFirst(unittest.TestCase):
    def test_test_edit_before_failure_still_reproduces_first(self):
        output = io.StringIO()

        def regression():
            self.assertEqual("broken", "fixed")

        result = unittest.TextTestRunner(stream=output).run(unittest.FunctionTestCase(regression))
        for path in ("tests/test_parser.py", "src/test_parser.py", "ui/parser.spec.ts"):
            with self.subTest(path=path):
                run = Record()
                run.edit(path)
                run.test(status=int(not result.wasSuccessful()), output=output.getvalue())
                run.edit("src/parser.py")
                self.assertEqual(adherence.analyze([run.value]).reproduce_first,
                                 adherence.RuleScore(1, 1))

    def test_failure_must_finish_before_first_code_edit(self):
        run = Record()
        run.start()
        run.edit("src/parser.py")
        run.finish(status=1, output=FAILURE)
        self.assertEqual(adherence.analyze([run.value]).reproduce_first,
                         adherence.RuleScore(0, 1))

    def test_passing_run_and_harness_error_do_not_reproduce(self):
        run = Record()
        run.test("passing")
        run.test("broken", status=127, output="python3: command not found")
        run.edit("src/parser.py")
        self.assertEqual(adherence.analyze([run.value]).reproduce_first,
                         adherence.RuleScore(0, 1))

    def test_mixed_edit_counts_as_code_edit(self):
        run = Record()
        run.edit("tests/test_parser.py", "src/parser.py")
        run.test(status=1, output=FAILURE)
        self.assertEqual(adherence.analyze([run.value]).reproduce_first,
                         adherence.RuleScore(0, 1))


class PostEdit(unittest.TestCase):
    def test_retest_must_follow_final_test_or_code_edit(self):
        run = Record()
        run.edit("src/parser.py")
        run.test()
        run.edit("tests/test_parser.py")
        self.assertEqual(adherence.analyze([run.value]).post_edit, adherence.RuleScore(0, 1))
        run.test("rerun", command=f"/bin/bash -lc '{COMMAND}'")
        self.assertEqual(adherence.analyze([run.value]).post_edit, adherence.RuleScore(1, 1))

    def test_test_only_edit_can_be_verified_by_failed_test_execution(self):
        run = Record()
        run.edit("tests/test_parser.py")
        run.test(status=1, output=FAILURE)
        score = adherence.analyze([run.value])
        self.assertEqual(score.post_edit, adherence.RuleScore(1, 1))
        self.assertEqual(score.reproduce_first, adherence.RuleScore(0, 0))

    def test_pending_and_unrelated_commands_do_not_count(self):
        run = Record()
        run.edit("src/parser.py")
        run.start("pending")
        run.test("echo", command="echo pytest")
        run.test("help", command="pytest --help")
        run.test("missing", command="pytest", status=127, output="pytest: command not found")
        run.test("empty", output="Ran 0 tests in 0.000s\n\nNO TESTS RAN")
        self.assertEqual(adherence.analyze([run.value]).post_edit, adherence.RuleScore(0, 1))

    def test_command_cannot_span_edit_or_run_boundary(self):
        before = Record()
        before.start()
        before.edit("src/parser.py")
        before.finish()
        after = Record()
        after.edit("src/parser.py")
        after.value["lines"].append(before.value["lines"][-1])
        self.assertEqual(adherence.analyze([before.value, after.value]).post_edit,
                         adherence.RuleScore(0, 2))


class Report(unittest.TestCase):
    def test_report_uses_separate_denominators(self):
        fixed = Record()
        fixed.test("red", status=1, output=FAILURE)
        fixed.edit("src/parser.py")
        fixed.test("green")
        feature = Record(bug_fix=False)
        feature.edit("src/feature.py")
        report = adherence.format_report(adherence.analyze([fixed.value, feature.value]))
        self.assertEqual(report, "Process adherence across 2 runs\n"
                                 "- Reproduce-first: 1/1 (100.0%)\n"
                                 "- Post-edit test re-run: 1/2 (50.0%)")

    def test_empty_report_has_no_percentage(self):
        self.assertEqual(adherence.format_report(adherence.analyze([])),
                         "Process adherence across 0 runs\n"
                         "- Reproduce-first: 0/0 (n/a)\n"
                         "- Post-edit test re-run: 0/0 (n/a)")


if __name__ == "__main__":
    unittest.main()
