"""Only distinct later snapshots can confirm a ticketed finding cleared."""

import unittest
from datetime import timedelta

from fake_github import NOW
from test_doctor_close_when_fixed import state_with_ticket, step
from agentlib import doctor


class LaterCleanRuns(unittest.TestCase):
    def test_replayed_or_older_snapshot_cannot_confirm_recovery(self):
        first = step(state_with_ticket(), [], NOW)
        for taken_at in (NOW, NOW - timedelta(hours=1)):
            with self.subTest(taken_at=taken_at):
                replayed = step(first, [], taken_at)
                self.assertEqual(doctor.due_to_close(replayed), [])
                later = step(replayed, [], NOW + timedelta(hours=1))
                self.assertEqual([entry["key"] for entry in doctor.due_to_close(later)], ["ci_gap:brodec"])

    def test_clean_snapshot_must_be_later_than_the_finding(self):
        previous = state_with_ticket()
        previous["findings"]["ci_gap:brodec"]["last_seen"] = doctor.iso(NOW)
        simultaneous = step(previous, [], NOW)
        first_later = step(simultaneous, [], NOW + timedelta(hours=1))
        self.assertEqual(doctor.due_to_close(first_later), [])
        second_later = step(first_later, [], NOW + timedelta(hours=2))
        self.assertEqual([entry["key"] for entry in doctor.due_to_close(second_later)], ["ci_gap:brodec"])
