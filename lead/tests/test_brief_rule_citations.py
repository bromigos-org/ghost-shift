"""Regression for a rules refresh while the lead is drafting a ticket brief."""

import json
import unittest

import test_brief_memory as memory
import test_company_rules_lead as harness
import test_lead


class BriefRuleCitations(unittest.TestCase):
    def test_brief_uses_the_rules_snapshot_supplied_to_the_model(self):
        case = harness.LoadsTheRules()
        self.addCleanup(case.doCleanups)
        case.setUp()

        original = memory.record(1, "preview-first", why='Owner: "Show  the preview."')
        revised = dict(original, why='Owner: "Show the new preview."')
        added = memory.record(2, "later-plan")
        case.rules = [original]

        # Use the existing Responses stream fixture. Replace the cache through
        # the real feed refresh path while the brief response is in flight.
        frontier = case.frontier
        refreshed_rules = ""

        def respond(model, body):
            nonlocal refreshed_rules
            if "write the brief" in body["instructions"]:
                case.rules = [revised, added]
                case.lead.clock = lambda: 1800000000.0 + test_lead.lead.RULES_SECONDS + 1
                refreshed_rules = case.lead.company_rules()
                return 200, json.dumps(test_lead.brief(known="Keep the existing empty-input example."))
            return frontier(model, body)

        case.frontier = respond
        case.process("Please fix the parser. Use CR-1 and CR-2.")

        instructions = case.frontier_calls()[-1]["instructions"]
        self.assertIn('Why: Owner: "Show the preview."', instructions)
        self.assertNotIn(added["rule"], instructions)
        self.assertIn(revised["why"], refreshed_rules)
        self.assertIn(added["rule"], refreshed_rules)

        # Validate the captured POST with the real broker request parser.
        import broker

        sent, = [call for call in case.broker.seen if call["path"] == "/v1/lead/requests"]
        self.assertEqual(sent["method"], "POST")
        accepted = broker.parse_lead_request(sent["body"], case.settings.business)
        self.assertIsNotNone(accepted)
        self.assertEqual(
            accepted["body"].split("## What is known\n", 1)[1].split("\n\n## Read first", 1)[0],
            'Keep the existing empty-input example.\n\n'
            'Memory record CR-1 (preview-first): Owner: "Show  the preview."\n'
            'Applicable owner preference: Use rollout plan 1.',
        )
