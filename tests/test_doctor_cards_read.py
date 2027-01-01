"""The shift doctor's `cards_read` check (docs/shift-doctor.md): cards the
card keeper reads again and again with no outcome (15 to 22 December 2026:
one 47 times, and nothing said so)."""

import types
import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import doctor

UNDECIDED = {"card": "ACME-29", "times": 6, "since": "2026-12-15T08:00:00Z", "line": "The lab's model: owner; the frontier: agent"}


def check(*undecided):
    return doctor.check_cards_read({"taken_at": "2026-12-22T17:00:00Z", "control_repo": "control", "cards_read": {"days": {}, "undecided": list(undecided)}})


class CardsRead(unittest.TestCase):
    def test_a_card_read_six_times_with_no_outcome_files_a_ticket(self):
        (finding,) = check(UNDECIDED, dict(UNDECIDED, card="ACME-30", times=3))
        self.assertEqual((finding.check, finding.action, finding.repo, finding.lane), ("cards_read", "ticket", "control", "coordinator"))
        self.assertIn("ACME-29", finding.summary)
        self.assertNotIn("ACME-30", finding.summary)

    def test_what_the_rule_allows_says_nothing(self):
        self.assertEqual(check(dict(UNDECIDED, times=5)), [])
        self.assertEqual(doctor.check_cards_read({"taken_at": "2026-12-22T17:00:00Z"}), [])

    def test_it_is_registered_and_read_from_the_status_feed(self):
        self.assertIn("cards_read", dict(doctor.CHECKS))
        self.assertIn("cards_read", doctor.CONTROL_REPO_CHECKS)
        seat = types.SimpleNamespace(control_repo="control", status_feed=lambda: ({"keeper_readings": {"undecided": [UNDECIDED]}}, ""))
        self.assertEqual(doctor_steps.Collector.cards_read(seat), {"undecided": [UNDECIDED]})
        seat.status_feed = lambda: (None, "could not be read")
        self.assertEqual(doctor_steps.Collector.cards_read(seat), {})


if __name__ == "__main__":
    unittest.main()
