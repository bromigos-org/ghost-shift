"""The shift doctor's `cards_sweep` check (docs/shift-doctor.md): the tick's
status feed left cards out that it names nowhere else, so the session store's
`keeper.carried` is never complete and no card whose ticket left the feed is
retired (2026-12-14: 88 of the 96 cards on the lead's lane were tickets long
closed, each reading "Lead · Sam is sorting this out")."""

import types
import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import doctor

TAKEN = "2026-12-14T17:00:00Z"


def check(**found):
    return doctor.check_cards_sweep({"taken_at": TAKEN, "control_repo": "control", "cards_sweep": found})


class CardsSweep(unittest.TestCase):
    def test_proposals_cut_and_not_named_file_a_ticket(self):
        (finding,) = check(omitted={"proposed": 20}, proposed=30, refs=None, mirror_only=[])
        self.assertEqual((finding.check, finding.severity, finding.action, finding.repo, finding.lane), ("cards_sweep", "slow", "ticket", "control", "coordinator"))
        self.assertIn("20 proposals", finding.summary)
        self.assertEqual(finding.facts, {"day": "2026-12-14"})
        (short,) = check(omitted={"proposed": 20}, proposed=30, refs=40)
        self.assertIn("10 proposals", short.summary)

    def test_a_cut_needs_person_or_waiting_list_files_too(self):
        (finding,) = check(omitted={"proposed": 0, "waiting": 3}, proposed=5, refs=5)
        self.assertIn("3 waiting cards", finding.summary)

    def test_every_card_named_says_nothing(self):
        self.assertEqual(check(omitted={"proposed": 20, "recent": 50}, proposed=30, refs=50), [])
        self.assertEqual(check(omitted={"proposed": 0}, proposed=3, refs=3), [])
        self.assertEqual(doctor.check_cards_sweep({"taken_at": TAKEN}), [])

    def test_refs_the_issue_left_out_for_length_say_nothing(self):
        self.assertEqual(check(omitted={"proposed": 20}, proposed=30, refs=None, mirror_only=["for_lead", "proposed_refs"]), [])

    def test_a_list_nearly_full_says_so_before_it_is(self):
        """2026-12-23: the list was cut at 300 and nobody was told; no card went for days."""
        self.assertEqual(check(omitted={"proposed": 0}, proposed=3, refs=3, named=24000, room=30000), [])
        (finding,) = check(omitted={"proposed": 0}, proposed=3, refs=3, named=24001, room=30000)
        self.assertEqual((finding.check, finding.lane), ("cards_sweep", "coordinator"))
        self.assertIn("names 24001 cards and one tick's list holds 30000", finding.summary)

    def test_proposals_the_file_had_no_room_for_are_said(self):
        (finding,) = check(omitted={"proposed": 97, "proposed_more": 12}, proposed=30, refs=127, named=300, room=30000)
        self.assertIn("12 open proposals did not fit", finding.summary)

    def test_it_is_a_registered_control_repository_check(self):
        self.assertIn("cards_sweep", dict(doctor.CHECKS))
        self.assertIn("cards_sweep", doctor.CONTROL_REPO_CHECKS)

    def test_the_collector_reads_it_from_the_status_feed(self):
        status = {"omitted": {"proposed": 4}, "proposed": [{}] * 30, "proposed_refs": [{"repo": "app", "issue": n} for n in range(1, 35)],
                  "waiting": [{"repo": "app", "issue": 34}, {"repo": "web", "issue": 1}], "mirror_only": ["for_lead"],
                  "generated_at": "2026-12-14T16:59:49Z"}
        seat = types.SimpleNamespace(control_repo="control", status_feed=lambda: (status, ""))
        self.assertEqual(doctor_steps.Collector.cards_sweep(seat), {"omitted": {"proposed": 4}, "proposed": 30, "refs": 34, "named": 35, "room": 30000, "mirror_only": ["for_lead"],
                                                                    "generated_at": "2026-12-14T16:59:49Z"})
        seat.status_feed = lambda: (None, "the Status issue could not be read")
        self.assertEqual(doctor_steps.Collector.cards_sweep(seat), {})


if __name__ == "__main__":
    unittest.main()
