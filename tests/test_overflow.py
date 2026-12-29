"""Eligibility for lab overflow can be evaluated from caller-supplied facts."""

import sys
import unittest
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agentlib.overflow import eligible  # noqa: E402


class OverflowEligibility(unittest.TestCase):
    def test_only_all_three_confirmed_conditions_are_eligible(self):
        for light, full, room in product((False, True, None), repeat=3):
            with self.subTest(light=light, full=full, room=room):
                self.assertIs(
                    eligible(
                        repository_is_light=light,
                        lab_memory_is_full=full,
                        plan_window_has_room=room,
                    ),
                    (light, full, room) == (True, True, True),
                )

    def test_truthy_values_do_not_confirm_eligibility(self):
        facts = {
            "repository_is_light": True,
            "lab_memory_is_full": True,
            "plan_window_has_room": True,
        }
        for name in facts:
            with self.subTest(condition=name):
                self.assertIs(eligible(**{**facts, name: "unknown"}), False)
