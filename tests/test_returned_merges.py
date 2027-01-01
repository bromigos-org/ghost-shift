"""The shift doctor's returned-ticket count, from ledger comments to report."""

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from doctor import Collector  # noqa: E402
from agentlib import caprequeue, doctor, markers, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

NOW = datetime(2026, 12, 3, 16, tzinfo=timezone.utc)
HEAD = "a" * 40


def comment(body, at, author=ACTIONS_BOT):
    # Collector.ledger reads the GitHub comment shape from its snapshot cache.
    return {"body": body, "created_at": at, "updated_at": at, "user": {"login": author}}


def requeue(issue, at, author=ACTIONS_BOT, repo="app"):
    return comment(caprequeue.marker(repo, issue, {"run": 101, "head": HEAD}), at, author)


def merge(issue, number, at, **kwargs):
    return comment(markers.merged_marker("app", issue, number, HEAD, 102, "tick", **kwargs), at)


class ReturnedMerges(unittest.TestCase):
    def test_report_counts_distinct_tickets_merged_after_their_requeue(self):
        today = "2026-12-03T10:00:00Z"
        older = "2026-11-20T10:00:00Z"
        collector = Collector(None, "acme", [{"name": "app"}], NOW, control_repo="control")
        collector._ledger_issues = [
            {"number": 1, "title": "Runs 2026-12"},
            {"number": 2, "title": "Reviews 2026-12"},
            {"number": 3, "title": "Reviews 2026-11"},
            {"number": 4, "title": "Runs 2026-11"},
        ]
        collector._ledger_reads = {
            1: (None, [
                merge(7, 70, today),
                merge(7, 71, today),
                merge(8, 80, today),  # Requeue recorded after the merge.
                merge(9, 90, today),  # A person's requeue line.
                merge(10, 100, today),  # A marker for another repository.
                merge(11, 110, "2026-12-01T10:00:00Z"),  # Week only.
                merge(12, 120, today, trial=True),
            ]),
            2: (None, [
                requeue(8, "2026-12-03T11:00:00Z"),
                requeue(9, "2026-12-03T09:00:00Z", "person"),
                requeue(10, "2026-12-03T09:00:00Z", repo="elsewhere"),
                requeue(14, "2026-12-03T09:00:00Z"),  # No merge.
            ]),
            3: (None, [
                requeue(7, older),
                requeue(11, older),
                requeue(12, older),
                requeue(13, "2026-11-19T10:00:00Z"),
            ]),
            4: (None, [merge(13, 130, older)]),  # Outside both windows.
        }

        with patch.object(runtime, "STORE_LEDGERS", None):
            numbers = collector.yield_day()
        findings = doctor.check_yield_day({"taken_at": markers.iso(NOW), "yield_day": numbers})
        report = doctor.render_receipt(findings, "report", {}, [])
        self.assertRegex(report, r"Last 24 h: [^\n]*1 ticket merged after review-cap requeue\b")
        self.assertRegex(report, r"Last 7 days: [^\n]*2 tickets merged after review-cap requeue\b")
