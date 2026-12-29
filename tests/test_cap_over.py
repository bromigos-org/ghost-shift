"""The second-cap card tells reaching the review cap from going over it
(ticket 4950, control#5666; agentlib/caprequeue.py `second`). With seven
counted reviews since the requeue and a cap of six, the stop says the cap was
exceeded, never that seven "is the cap"; it is still the review cap's stop,
which unstick.classify reads as `review_cap`. The fixture is the second-cap
test's own (real ledger formats written and read by markers.py and
caprequeue.py). No network."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from agentlib import caprequeue, unstick  # noqa: E402

import test_cap_second as base  # noqa: E402


class OverTheCap(unittest.TestCase):
    """The second-cap test's fixture, with one review past the cap. Its setUp
    and card are borrowed, not inherited, so its own tests do not run twice."""

    setUp = base.SecondCap.setUp
    card = base.SecondCap.card

    def over(self):
        extra = base.review(400, self.now + timedelta(minutes=20))
        entries = self.entries + [extra]
        self.assertEqual(caprequeue.budget(entries, self.lines, base.REPO, base.ISSUE, base.CAP), (base.CAP + 1, base.CAP))
        return self.card(entries=entries)

    def test_seven_reviews_with_a_cap_of_six_say_the_cap_was_exceeded(self):
        card = self.over()
        self.assertEqual((card["used"], card["cap"]), (7, 6))
        self.assertIn("reviewed this ticket 7 times", card["stop"])
        self.assertIn("exceeds the cap by 1", card["stop"])
        self.assertNotIn("which is the cap", card["stop"])
        self.assertTrue(card["text"].startswith(card["stop"]))

    def test_an_over_the_cap_stop_is_still_the_review_cap_class(self):
        self.assertEqual(unstick.classify(self.over()["stop"]), "review_cap")

    def test_exactly_at_the_cap_the_stop_says_it_is_the_cap(self):
        stop = self.card()["stop"]
        self.assertIn(f"reviewed this ticket {base.CAP} times", stop)
        self.assertIn("which is the cap (`max_reviews_per_ticket`", stop)
        self.assertNotIn("exceeds", stop)
        self.assertEqual(unstick.classify(stop), "review_cap")


if __name__ == "__main__":
    unittest.main()
