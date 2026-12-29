"""Where the broker restart refund warning shows (control#5590, ticket 4882;
docs/shift-doctor.md, "Broker restarts"): a `Warning:` line in the run's
receipt under the `broker_restarts:refund_report` finding, not a check, a
finding or a ticket of its own, and not on the `Shift doctor` issue. The
snapshot comes from the real collector (scripts/doctor.py
`Collector.broker_restarts`) over Runs ledger lines written by the real
`markers.run_marker`, as tests/test_doctor_restart_refunds.py does."""

import os
import re
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fake_github import ACTIONS_BOT  # also sets up the scripts import path

import doctor as doctor_steps
from agentlib import doctor, markers, runtime


NOW = datetime(2026, 12, 3, tzinfo=timezone.utc)
CUTOFF = NOW - timedelta(days=7)
BUSY_RESTART = NOW - timedelta(days=2)
QUIET_RESTART = NOW - timedelta(days=1)
DOC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "docs", "shift-doctor.md")


def findings_for(busy_refunds: int, quiet: bool = True, cause: str | None = None):
    """The doctor's findings for a week with one restart of `busy_refunds`
    refunds (with `cause=` on its lines when given) and, with `quiet`, one of
    two, read by the collector from Runs ledger lines."""
    collector = doctor_steps.Collector(None, "acme", [], NOW, control_repo="control")
    collector._ledger_issues = [{"number": 2, "title": "Runs 2026-12"}]
    lines = []
    runs = [(100 + n, BUSY_RESTART) for n in range(busy_refunds)] + ([(201, QUIET_RESTART), (202, QUIET_RESTART)] if quiet else [])
    for run, restart in runs:
        body = markers.run_marker("refund", "app", 42, markers.epoch_of(CUTOFF), run=run, restart=restart,
                                  **({"cause": cause} if cause and restart == BUSY_RESTART else {}))
        lines.append({"id": run, "body": body, "user": {"login": ACTIONS_BOT}, "created_at": doctor.iso(restart), "updated_at": doctor.iso(restart)})
    collector._ledger_reads = {2: (None, lines)}
    with patch.object(runtime, "STORE_LEDGERS", None):
        snapshot = collector.broker_restarts()
    findings, problems = doctor_steps.findings_from(
        {"checks": ["broker_restarts"], "broker_restarts": snapshot,
         "taken_at": doctor.iso(NOW), "org": "acme", "control_repo": "control", "lab_read": False}, None)
    return findings, problems


def doc_section() -> str:
    with open(DOC, encoding="utf-8") as handle:
        text = handle.read()
    start = text.index("## Broker restarts")
    return re.sub(r"\s+", " ", text[start:text.index("\n## ", start + 1)])


NUMBER_WORDS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]


def code_facts() -> dict:
    """What the guide must say, each read from what the code does now, never
    from the guide: the report's key, title, check and summary, the refund
    count at which a restart's line gets its prefix and the prefix itself,
    the levels without and with it, the action's words, and the voiding
    finding's title and thresholds."""
    for warn_at in range(1, len(NUMBER_WORDS)):
        findings, problems = findings_for(warn_at, quiet=False)
        line = next((l for l in doctor.render_receipt(findings, "act", {}, problems).splitlines() if doctor.iso(BUSY_RESTART) in l), "")
        prefix = line.split(doctor.iso(BUSY_RESTART))[0].strip(" -")
        if prefix:
            break
    else:
        raise AssertionError("no refund count up to nine gives a restart's line a prefix")
    (quiet,) = findings_for(warn_at - 1, quiet=False)[0]
    (report,) = [f for f in findings if f.check == "broker_restarts" and f.action == "none"]
    (two,) = [f for f in findings_for(warn_at)[0] if f.key == report.key]
    (voiding,) = [f for f in findings_for(1, cause="crash")[0] if f.action == "ticket"]
    return {
        "the report's key": f"`{report.key}`",
        "the report's title": f'"{report.title}"',
        "the check": f"The check is `{report.check}`",
        "the summary": two.summary.rstrip("."),
        "the prefix": f"start with `{prefix}`",
        "when it is added": f"more than {NUMBER_WORDS[warn_at - 1]} refunds",
        "the level change": f"from `{quiet.severity}` to `{report.severity}`",
        "the action": f'"{doctor._ACTION_WORDS[report.action]}" (`{report.action}`)',
        "the voiding finding": f'"{voiding.title}"',
        "its thresholds": f"more than {round(100 * doctor.RESTART_VOIDED_SHARE)}% of at least {doctor.RESTART_MIN_STARTS} starts",
    }


def guide_misses() -> list:
    """The facts of `code_facts` the guide's "Broker restarts" section does not state."""
    section = doc_section()
    return [name for name, words in code_facts().items() if words not in section]


class WarningIsInTheReceipt(unittest.TestCase):
    def test_the_warning_is_a_receipt_line_under_the_refund_report(self):
        findings, problems = findings_for(3)
        receipt = doctor.render_receipt(findings, "act", {}, problems)
        lines = receipt.splitlines()
        warning = next(i for i, line in enumerate(lines) if "Warning: " in line)
        heading = next(i for i in range(warning, -1, -1) if lines[i].startswith("- **"))
        self.assertEqual(lines[heading], "- **Broker restart refunds** (broker_restarts, slow; action: report only)")
        self.assertIn(doctor.iso(BUSY_RESTART) + ": 3 refund(s)", lines[warning])

    def test_it_is_no_finding_or_ticket_of_its_own(self):
        findings, _ = findings_for(3)
        (report,) = [f for f in findings if f.key == "broker_restarts:refund_report"]
        self.assertEqual((report.check, report.severity, report.action, report.ticket_body), ("broker_restarts", "slow", "none", ""))
        self.assertFalse([f for f in findings if "Warning" in f.title or "Warning" in f.summary])
        # No start lines, fewer than RESTART_MIN_STARTS: no voiding ticket either, so nothing at all is filed.
        self.assertEqual([f.action for f in findings], ["none"])

    def test_the_level_is_info_without_a_warning(self):
        findings, _ = findings_for(2)
        (report,) = findings
        self.assertEqual((report.severity, report.action), ("info", "none"))
        self.assertNotIn("Warning: ", doctor.render_receipt(findings, "act", {}, []))

    def test_the_shift_doctor_issue_shows_the_count_only(self):
        findings, problems = findings_for(3)
        issue = doctor.render_issue({"findings": {}}, findings, "act", "", problems)
        self.assertIn("2 broker restart(s) with refunds in the last 7 days.", issue)
        self.assertNotIn("Warning: ", issue)

    def test_the_guide_states_what_the_code_does(self):
        self.assertEqual(guide_misses(), [])


if __name__ == "__main__":
    unittest.main()
