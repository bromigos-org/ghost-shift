"""A friction ticket for tickets held before a start is decision-ready (control#6943).

On 2026-12-24 the friction pass filed "45 tickets could not pass as written,
held by the readiness check's question" (ticket 6185, control#6943). Its "If
accepted" offered three fixes and chose none ("fix the step in the engine
..., or the writing of the tickets it rightly holds; or file the fix as a
builder's ticket"), so the readiness check rightly held the ticket itself.
VECTOR narrowed it: the ticket the doctor files must ask for an analysis of
the recorded hold reasons, a ranked breakdown by cause with example ticket
ids, and one corrective action that evidence backs. No network."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, friction

NOW = datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc)
# The eight the filed ticket named (control#6943's body), and 37 more: 45 tickets, one of them held twice (46 times).
NAMED = (4404, 4409, 5364, 5432, 5448, 5449, 5475, 5505)
TICKETS = NAMED + tuple(range(5600, 5637))


def finding_45():
    stops = [{"card": f"agents#{n}", "class": "cannot_pass", "rule": "readiness_hold", "at": doctor.iso(NOW - timedelta(minutes=30 + i))}
             for i, n in enumerate(TICKETS)]
    stops.append({"card": "control#4404", "class": "cannot_pass", "rule": "readiness_hold", "at": doctor.iso(NOW - timedelta(hours=20))})
    (finding,) = doctor.check_friction({"taken_at": doctor.iso(NOW), "control_repo": "agents", "friction": {"reviews": [], "stops": stops}})
    return finding


def section(body: str, heading: str) -> str:
    return body.split(f"## {heading}\n\n", 1)[1].split("\n\n## ", 1)[0]


class ReadinessHoldTicket(unittest.TestCase):
    def setUp(self):
        self.finding = finding_45()
        self.body = self.finding.ticket_body

    def test_it_is_the_finding_of_2026_12_24(self):
        self.assertEqual(len(TICKETS), 45)
        self.assertEqual(self.finding.ticket_title,
                         "Friction: 45 tickets could not pass as written, held by the readiness check's question (2026-12-24)")
        self.assertIn("Friction pass (stop cannot_pass:readiness_hold, 45 tickets, 46 times", self.body)

    def test_it_asks_for_the_recorded_hold_reasons_where_they_are_recorded(self):
        accepted = section(self.body, "If accepted")
        self.assertIn("recorded hold reason", accepted)
        # The readiness check records each hold on the Split ledger (agentlib/sizecheck.py `comment`, `judge`): its rule and reason.
        self.assertIn("Split ledger", accepted)
        self.assertIn("`rule=ready.question`", accepted)
        self.assertIn("`rule=ready.not-needed`", accepted)
        # Every held ticket, so the breakdown covers all 45, not the first eight.
        for n in TICKETS:
            self.assertIn(f"agents#{n}", self.body)

    def test_it_asks_for_a_ranked_breakdown_by_cause_with_example_tickets(self):
        accepted = section(self.body, "If accepted")
        self.assertIn("ranked breakdown by cause", accepted)
        self.assertIn("most tickets first", accepted)
        self.assertIn("example tickets", accepted)
        done = section(self.body, "Done when")
        self.assertIn("ranked breakdown by cause", done)
        self.assertIn("example tickets", done)

    def test_a_cause_of_one_ticket_can_meet_what_it_asks(self):
        # Review of round 1: "two or three example tickets" for every cause, and "at least two" reasons cited, could not be met
        # when a cause, or the top cause, holds a single ticket.
        accepted, done = section(self.body, "If accepted"), section(self.body, "Done when")
        self.assertNotIn("two or three example tickets", accepted)
        self.assertIn("up to three example tickets (each of them, for a cause of one or two)", accepted)
        self.assertIn("(the one there is, when the top cause holds a single ticket)", done)

    def test_it_asks_for_one_corrective_action_the_evidence_backs(self):
        accepted, done = section(self.body, "If accepted"), section(self.body, "Done when")
        self.assertIn("one corrective action", accepted)
        self.assertIn("one corrective action", done)
        self.assertIn("cites", done)

    def test_it_offers_no_unresolved_choice_of_fixes(self):
        accepted = section(self.body, "If accepted")
        self.assertNotIn("; or file the fix as a builder's ticket", accepted)
        self.assertNotIn(", or the writing of the tickets it rightly holds", accepted)
        self.assertNotIn("stops finding this pattern for a week", section(self.body, "Done when"),
                         "a week of quiet is no check a run can make")

    def test_it_never_weakens_the_check(self):
        self.assertIn("never by loosening", section(self.body, "If accepted"))


class OtherHeldSteps(unittest.TestCase):
    def test_another_held_step_points_at_the_words_it_was_held_with(self):
        stops = [{"card": f"app#{n}", "class": "cannot_pass", "rule": "backoff_hold", "at": doctor.iso(NOW - timedelta(hours=n))} for n in (1, 2, 3)]
        (finding,) = doctor.check_friction({"taken_at": doctor.iso(NOW), "control_repo": "agents", "friction": {"reviews": [], "stops": stops}})
        accepted = section(finding.ticket_body, "If accepted")
        self.assertIn("ranked breakdown by cause", accepted)
        self.assertIn("one corrective action", accepted)
        self.assertIn("Held before a start:", accepted)
        self.assertNotIn("Split ledger", accepted)
        # The same breakdown and evidence rule as readiness_hold's: a cause of one ticket can meet them too.
        self.assertIn("up to three example tickets (each of them, for a cause of one or two)", accepted)
        self.assertIn("(the one there is, when the top cause holds a single ticket)", section(finding.ticket_body, "Done when"))

    def test_the_hold_records_name_only_steps_the_pass_knows(self):
        self.assertLessEqual(set(friction.HOLD_RECORDS), set(friction.RULE_WORDS))


if __name__ == "__main__":
    unittest.main()
