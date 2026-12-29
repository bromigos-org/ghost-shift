"""Render the draft comparison directly from the result of compare()."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agentlib import draftjudge  # noqa: E402


RATES = {
    "baseline": {"input": 3, "output": 10},
    "candidate": {"input": 1, "output": 5},
}


def draft(model: str) -> dict:
    return {
        "ticket": "app#1",
        "role": "draft",
        "model": model,
        "input_tokens": 1_000_000,
        "output_tokens": 100_000,
        "merged": True,
    }


class DraftComparisonReport(unittest.TestCase):
    def test_renders_savings_from_compared_drafts(self):
        comparison = draftjudge.compare([draft("baseline")], [draft("candidate")], RATES)

        self.assertEqual(draftjudge.render_comparison(comparison).splitlines(), [
            "Cost per merged change",
            "Before: $4.000000",
            "After: $1.500000",
            "Savings: 62.50%",
        ])

    def test_reports_unavailable_savings_without_an_after_merge(self):
        comparison = draftjudge.compare([draft("baseline")], [], RATES)

        self.assertEqual(draftjudge.render_comparison(comparison).splitlines(), [
            "Cost per merged change",
            "Before: $4.000000",
            "After: unavailable",
            "Savings: unavailable",
        ])
