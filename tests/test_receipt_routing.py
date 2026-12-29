"""Human-readable reasons for planner fallbacks."""

import unittest

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import markers, receipt


class FallbackReasonTests(unittest.TestCase):
    def test_plan_room_explains_the_fallback(self):
        self.assertEqual(
            receipt.format_fallback_reason("plan_room"),
            "The preferred writer family had no room, so another family took the run.",
        )

    def test_other_routing_rules_do_not_imply_a_fallback(self):
        for code in (*markers.WHY_CODES, "lane:ui"):
            if code != "plan_room":
                with self.subTest(code=code):
                    self.assertEqual(receipt.format_fallback_reason(code), "")

    def test_missing_unknown_and_malformed_codes_are_omitted(self):
        for code in (None, "", "future_rule", "plan_room\nProvider details", ["plan_room"]):
            with self.subTest(code=code):
                self.assertEqual(receipt.format_fallback_reason(code), "")
