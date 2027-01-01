"""Exercise the receipt from real Runs ledger markers and cached comments."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fake_github import ACTIONS_BOT  # also sets up the scripts import path

import doctor as doctor_steps
from agentlib import doctor, markers, runtime


NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)
CUTOFF = NOW - timedelta(days=7)
BUSY_RESTART = CUTOFF + timedelta(hours=1)
QUIET_RESTART = NOW - timedelta(days=1)


def receipt(with_refunds=True):
    collector = doctor_steps.Collector(None, "acme", [], NOW, control_repo="control")
    collector._ledger_issues = [{"number": 1, "title": "Runs 2026-11"},
                                {"number": 2, "title": "Runs 2026-12"}]
    collector._ledger_reads = {1: (None, []), 2: (None, [])}

    def add(kind, run, written, restart=None, author=ACTIONS_BOT, updated=None):
        body = markers.run_marker(kind, "app", 42, markers.epoch_of(CUTOFF), run=run, restart=restart)
        collector._ledger_reads[1 if written.month == 11 else 2][1].append(
            {"id": run, "body": body, "user": {"login": author},
             "created_at": doctor.iso(written), "updated_at": doctor.iso(updated or written)})

    if with_refunds:
        for run in (101, 102, 103):
            add("refund", run, BUSY_RESTART, BUSY_RESTART)
        for run in (201, 202):
            add("refund", run, QUIET_RESTART, QUIET_RESTART)
        add("refund", 301, NOW, author="someone", restart=QUIET_RESTART)
        add("refund", 302, NOW)
        add("start", 303, NOW)
        old = CUTOFF - timedelta(seconds=1)
        add("refund", 304, old, old, updated=NOW)
        future = NOW + timedelta(seconds=1)
        add("refund", 305, future, future)

    with patch.object(runtime, "STORE_LEDGERS", None):
        snapshot = collector.broker_restarts()
    findings, problems = doctor_steps.findings_from(
        {"checks": ["broker_restarts"], "broker_restarts": snapshot,
         "taken_at": doctor.iso(NOW), "org": "acme", "control_repo": "control", "lab_read": False}, None)
    return doctor.render_receipt(findings, "observe", {}, problems)


class RestartRefundReceipt(unittest.TestCase):
    def test_counts_ledger_backed_restarts(self):
        self.assertIn("2 broker restart(s) with refunds in the last 7 days", receipt())

    def test_counts_zero_in_an_empty_window(self):
        self.assertIn("0 broker restart(s) with refunds in the last 7 days", receipt(False))

    def test_lists_refund_counts_and_affected_runs(self):
        report = receipt()
        busy = next((line for line in report.splitlines() if "2026-11-26T01:00:00Z: 3 refund(s)" in line), "")
        quiet = next((line for line in report.splitlines() if "2026-12-02T00:00:00Z: 2 refund(s)" in line), "")
        for run in (101, 102, 103):
            self.assertIn(f"github.com/acme/control/actions/runs/{run}", busy)
        for run in (201, 202):
            self.assertIn(f"github.com/acme/control/actions/runs/{run}", quiet)
        for run in (301, 302, 303, 304, 305):
            self.assertNotIn(f"/actions/runs/{run}", report)

    def test_warns_only_for_more_than_two_refunds(self):
        report = receipt()
        self.assertIn("Warning: 2026-11-26T01:00:00Z: 3 refund(s)", report)
        self.assertNotIn("Warning: 2026-12-02T00:00:00Z", report)
