"""Regression for the planner's Done when readiness check (control#3613)."""

import unittest

import test_ghost_tickets as gt
from agentlib import ghosttickets


class PlannerReadiness(unittest.TestCase):
    setUp_planning, reviews, filed = gt.Planning.setUp, gt.Planning.reviews, gt.Planning.filed
    setUp, plan, small = gt.Starting.setUp, gt.Starting.plan, gt.Starting.small

    def test_empty_checklist_is_proposed_while_a_check_can_start(self):
        # Both values pass author intake. The ledger reader normalizes the
        # punctuation-only checklist before passing it to the planner.
        ticket = self.small()
        for acceptance, expected in (
            ("- [ ]", ("propose", "ghost.no-done-when")),
            (ticket["acceptance"], ("start", "start_alone.fix")),
        ):
            with self.subTest(acceptance=acceptance):
                (entry,) = gt.items(dict(ticket, acceptance=acceptance))
                self.assertEqual(entry["acceptance"], acceptance)
                request = gt.request_line([entry])
                self.reviews(request)

                (action,) = self.filed(self.plan())
                self.assertEqual((action["outcome"], action["rule"]), expected)
                (ledger_entry,) = ghosttickets.request_entries([request], gt.ACTIONS_BOT)
                (ledger_ticket,) = ledger_entry["items"]
                self.assertEqual(
                    ledger_ticket["acceptance"], "" if acceptance == "- [ ]" else acceptance
                )
