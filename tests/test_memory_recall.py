import subprocess
import sys
import unittest
from pathlib import Path

from scripts.memory_recall import score


class MemoryRecallTests(unittest.TestCase):
    def test_eighth_result_counts_and_ninth_does_not(self):
        distractors = {str(i): "x" for i in range(8)}
        ranked_ids = list(distractors)
        dataset = {
            "messages": {**distractors, "answer": "\u00e9"},
            "cases": [
                {"question": "At eight?", "answer": "answer", "reply": ranked_ids[:7] + ["answer"]},
                {"question": "At nine?", "answer": "answer", "reply": ranked_ids + ["answer"]},
                {"question": "Empty?", "answer": "answer", "reply": []},
                {"question": "Absent?", "answer": "answer", "reply": ["0"]},
            ],
        }
        # Full reply sizes are 9, 10, 0, and 1 bytes.
        self.assertEqual(score(dataset), (4, 1, 5.0))

    def test_unknown_result_id_is_rejected(self):
        dataset = {
            "messages": {"answer": "Answer text"},
            "cases": [{"question": "Which answer?", "answer": "answer", "reply": ["missing"]}],
        }
        with self.assertRaisesRegex(ValueError, "ranked list of known message IDs"):
            score(dataset)

    def test_default_cli_reports_synthetic_fixture_metrics(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            [sys.executable, "scripts/memory_recall.py"],
            cwd=root, capture_output=True, text=True, check=True,
        )
        self.assertEqual(result.stdout.splitlines(), [
            "questions: 50",
            "found8: 0.8 (40/50)",
            "median_reply_bytes: 209.0",
        ])
