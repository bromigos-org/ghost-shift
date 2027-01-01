"""The shift doctor's `builder_lane` check (docs/shift-doctor.md, "The builder
lane"; docs/lead.md, "Starting builders"): a card on the builder lane for more
than a day, which the lead's building pass and the builder host should have
moved, files one ticket on the coordinator's lane."""

import unittest
from datetime import datetime, timedelta, timezone

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import doctor, schedules

TAKEN = datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def card(issue, cls, hours, repo="agents"):
    return {"repo": repo, "issue": issue, "title": f"Card {issue}", "url": f"https://github.com/acme/{repo}/issues/{issue}", "class": cls,
            "since": iso(TAKEN - timedelta(hours=hours))}


def lane(items, **more):
    return doctor.check_builder_lane({"taken_at": iso(TAKEN), "control_repo": "agents", "held_cards": {"items": items, "unread": ""}, **more})


class BuilderLane(unittest.TestCase):
    def test_only_builder_cards_older_than_a_day(self):
        (finding,) = lane([card(1, "for-builder", 30), card(2, "for-builder", 5), card(3, "needs-lane", 50), card(4, "parked", 90),
                           card(5, "working", 40)])
        self.assertEqual((finding.key, finding.check, finding.severity, finding.action, finding.repo, finding.lane),
                         ("builder_lane", "builder_lane", "slow", "ticket", "agents", "coordinator"))
        self.assertEqual(finding.facts, {"cards": ["control#1", "control#3"]})
        self.assertTrue(finding.summary.startswith("2 cards on the builder lane for more than 24 h: control#3, control#1"), "the oldest first")
        self.assertIn("lead/building.py", "\n".join(finding.evidence))
        self.assertIn("never start a builder by hand", finding.ticket_body)

    def test_nothing_to_say(self):
        self.assertEqual(lane([card(1, "for-builder", 2)]), [])
        self.assertEqual(lane([]), [])
        self.assertEqual(doctor.check_builder_lane({"taken_at": iso(TAKEN)}), [])
        self.assertEqual(lane([{"repo": "agents", "issue": "x", "class": "for-builder", "since": iso(TAKEN - timedelta(days=3))}]), [])

    def test_a_check_a_schedule_may_list(self):
        self.assertIn("builder_lane", schedules.DOCTOR_CHECKS)
        self.assertIn(("builder_lane", doctor.check_builder_lane), doctor.CHECKS)
        self.assertIn("builder_lane", doctor.CONTROL_REPO_CHECKS)


class UntoldTickets(unittest.TestCase):
    """Tickets on the lab forge changed while the broker was away: one finding, however many."""

    def found(self, items):
        return doctor.check_untold_tickets({"taken_at": iso(TAKEN), "control_repo": "agents", "held_cards": {"items": items, "unread": ""}})

    def test_many_are_one_ticket_and_the_same_one(self):
        (one,) = self.found([card(n, "not-told", 0) for n in range(1, 41)] + [card(50, "parked", 90)])
        self.assertEqual((one.key, one.action, one.lane, one.title), ("untold_tickets", "ticket", "coordinator", "40 tickets wait to be read again after the broker was away"))
        (other,) = self.found([card(3, "not-told", 5)])
        self.assertEqual((one.key, one.facts, one.ticket_title), (other.key, other.facts, other.ticket_title), "no new ticket while any is left")
        self.assertIn("puts it on again", other.ticket_body)
        self.assertEqual(self.found([card(1, "stuck", 3)]), [])
        self.assertEqual(doctor.check_untold_tickets({}), [])

    def test_vector_has_his_for_six_hours(self):
        his = lambda hours: {**card(4, "not-told", hours), "vector": True}  # noqa: E731
        self.assertEqual(self.found([his(1), his(5)]), [])
        (one,) = self.found([his(1), his(7), card(3, "not-told", 1)])
        self.assertTrue(one.title.startswith("2 tickets"), one.title)

    def test_a_check_a_schedule_may_list(self):
        self.assertIn("untold_tickets", schedules.DOCTOR_CHECKS)
        self.assertIn(("untold_tickets", doctor.check_untold_tickets), doctor.CHECKS)
        self.assertIn("untold_tickets", doctor.CONTROL_REPO_CHECKS)


if __name__ == "__main__":
    unittest.main()
