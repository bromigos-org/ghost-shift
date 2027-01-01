"""A shift doctor rule's renew-by deadline is read over its whole string
(scripts/agentlib/rulerenewals.py).

The weekly report (scripts/rule_renewal_report.py) used to accept any
ten-character string `date.fromisoformat` reads. On Python 3.11 and later that
also reads ISO 8601's basic and week forms, so "20260214xx" and "2026-W07-6"
were both taken as 14 February 2026, and a damaged entry was counted instead
of named as unreadable. The stored entries are the doctor's own
(agentlib/doctor.py `check_renewals` writes `day.isoformat()`: YYYY-MM-DD).
"""

import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agentlib import rulerenewals  # noqa: E402
import rule_renewal_report  # noqa: E402

# Each starts with, or is read by fromisoformat as, a valid day.
MALFORMED = ["20260214xx", "2026-W07-6", "2026-02-14x", "2026-02-14 ", " 2026-02-14", "2026-02-14T00:00",
             "2026-02-14\n", "2026-02-1x", "2026-02-30", "２０２６-02-14", "2026-2-14", "soon", "", None, 20260214]


class DeadlineTest(unittest.TestCase):
    def test_a_well_formed_day_is_read(self):
        self.assertEqual(rulerenewals.deadline("2026-02-14"), date(2026, 2, 14))
        self.assertEqual(rulerenewals.deadline(date(2026, 2, 14).isoformat()), date(2026, 2, 14))

    def test_a_malformed_deadline_with_a_valid_prefix_is_refused(self):
        for text in MALFORMED:
            with self.subTest(text=text):
                self.assertIsNone(rulerenewals.deadline(text))


class ReportReadsTheWholeDeadlineTest(unittest.TestCase):
    def test_an_entry_with_a_malformed_deadline_is_named_unreadable_not_overdue(self):
        for text in ("20260214xx", "2026-W07-6"):
            with self.subTest(text=text):
                state = {"check_renewals": {"test_damaged_rule": {"added_on": "2026-01-15", "renew_by": text, "fire_count": 1},
                                            "test_good_rule": {"added_on": "2026-01-15", "renew_by": "2026-02-14", "fire_count": 2}}}
                report = rule_renewal_report.overdue(state, date(2026, 3, 1))
                self.assertEqual(report["unreadable"], ["test_damaged_rule"])
                self.assertEqual([row["check"] for row in report["overdue"]], ["test_good_rule"])

    def test_a_malformed_report_date_is_refused(self):
        self.assertEqual(rule_renewal_report.main(["--issue", "/nonexistent", "--date", "20260301xx"]), 2)


if __name__ == "__main__":
    unittest.main()
