"""Adherence over supplied run records: an edit to test configuration or a
snapshot is a test edit, not the run's first code edit.

Which files are test configuration is the repository's own rule,
agentlib/protected.py `is_test_config` (`_TEST_CONFIG_NAMES`, and any file
under `__snapshots__/`); the runs are built through the real normalizer
(agentlib/transcript.py `Lines`), from Codex's paired command events.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agentlib import adherence, transcript


COMMAND = "python3 -m pytest tests/test_parser.py"
FAILURE = "=========== 1 failed, 2 passed in 0.12s ==========="
SUCCESS = "=========== 3 passed in 0.10s ==========="


class Run:
    def __init__(self, bug_fix=True):
        self.normalizer = transcript.Lines()
        self.record = {"bug_fix": bug_fix, "lines": []}

    def event(self, event_type, **item):
        self.record["lines"].extend(self.normalizer.of({"type": event_type, "item": item}))

    def edit(self, *paths):
        self.event("item.completed", type="file_change", changes=[{"path": p, "kind": "update"} for p in paths])

    def test(self, ref, status=0, output=SUCCESS):
        self.event("item.started", type="command_execution", id=ref, command=COMMAND)
        self.event("item.completed", type="command_execution", id=ref, exit_code=status, aggregated_output=output)


CONFIG_PATHS = ("conftest.py", "pytest.ini", "jest.config.js", "web/vitest.config.ts",
                "web/src/__snapshots__/parser.test.ts.snap", "ui/__snapshots__/view.snap")


class TestConfigEdits(unittest.TestCase):
    def test_config_or_snapshot_edit_before_failure_still_reproduces_first(self):
        for path in CONFIG_PATHS:
            with self.subTest(path=path):
                run = Run()
                run.edit(path)
                run.test("red", status=1, output=FAILURE)
                run.edit("src/parser.py")
                run.test("green")
                score = adherence.analyze([run.record])
                self.assertEqual(score.reproduce_first, adherence.RuleScore(1, 1))
                self.assertEqual(score.post_edit, adherence.RuleScore(1, 1))

    def test_config_only_run_is_not_held_to_reproduce_first(self):
        for path in CONFIG_PATHS:
            with self.subTest(path=path):
                run = Run()
                run.edit(path)
                run.test("after")
                score = adherence.analyze([run.record])
                self.assertEqual(score.reproduce_first, adherence.RuleScore(0, 0))
                self.assertEqual(score.post_edit, adherence.RuleScore(1, 1))

    def test_code_edit_beside_config_edit_is_still_a_code_edit(self):
        run = Run()
        run.edit("jest.config.js", "src/parser.py")
        run.test("red", status=1, output=FAILURE)
        self.assertEqual(adherence.analyze([run.record]).reproduce_first, adherence.RuleScore(0, 1))

    def test_ordinary_config_files_stay_code(self):
        for path in ("pyproject.toml", "package.json", "src/config.py", "web/vite.config.ts"):
            with self.subTest(path=path):
                run = Run()
                run.edit(path)
                run.test("red", status=1, output=FAILURE)
                self.assertEqual(adherence.analyze([run.record]).reproduce_first, adherence.RuleScore(0, 1))

    def test_report_over_supplied_records(self):
        snapshot = Run()
        snapshot.edit("web/src/__snapshots__/parser.test.ts.snap")
        snapshot.test("red", status=1, output=FAILURE)
        snapshot.edit("web/src/parser.ts")
        snapshot.test("green")
        untested = Run()
        untested.edit("conftest.py", "src/parser.py")
        feature = Run(bug_fix=False)
        feature.edit("src/feature.py")
        feature.test("after")
        report = adherence.format_report(adherence.analyze([snapshot.record, untested.record, feature.record]))
        self.assertEqual(report, "Process adherence across 3 runs\n"
                                 "- Reproduce-first: 1/2 (50.0%)\n"
                                 "- Post-edit test re-run: 2/3 (66.7%)")


if __name__ == "__main__":
    unittest.main()
