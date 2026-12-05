import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agentlib.file_review_history import matching_findings


class FileReviewHistoryTests(unittest.TestCase):
    def test_selects_exact_recorded_paths_in_finding_order(self):
        first = {"path": "src/parser.py", "reason": "Handle empty input."}
        second = {"path": "tests/test_parser.py", "reason": "Cover the empty input case."}
        third = {"path": "src/parser.py", "reason": "Preserve the error message."}
        findings = [
            first,
            {"path": "vendor/src/parser.py", "reason": "Keep the vendored copy intact."},
            {"path": "src/parser.py.bak", "reason": "Remove the backup."},
            second,
            {"path": "other/parser.py", "reason": "See also src/parser.py."},
            {"reason": "A general review comment about src/parser.py."},
            third,
        ]

        self.assertEqual(
            matching_findings(["tests/test_parser.py", "src/parser.py", "src/parser.py"], findings),
            [first, second, third],
        )

    def test_without_touched_paths_returns_no_findings(self):
        findings = [{"path": "src/parser.py", "reason": "Handle empty input."}]
        self.assertEqual(matching_findings([], findings), [])

    def test_missing_and_empty_paths_are_not_file_locations(self):
        findings = [{"reason": "General feedback."}, {"path": "", "reason": "No recorded file."}]
        self.assertEqual(matching_findings([""], findings), [])
