"""The grooming order (control#3632): what other open items wait
on first, then this week's cycle, then next week's, then the owner's
priority, then the oldest. Each case changes one thing and keeps the rest
equal, so it shows that key alone decides."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from agentlib import groom  # noqa: E402


def item(ref, **fields):
    return dict({"ref": ref, "created_at": "2026-12-10T00:00:00Z", "priority": "none"}, **fields)


def order(rows, waits=None):
    return [r["ref"] for r in sorted(rows, key=lambda r: groom.order_key(r, waits or {}))]


class CycleOrder(unittest.TestCase):
    def test_current_then_next_then_none_all_else_equal(self):
        rows = [item("A-1"), item("A-2", cycle="next"), item("A-3", cycle="current")]
        self.assertEqual(order(rows), ["A-3", "A-2", "A-1"])
        self.assertEqual(order(list(reversed(rows))), ["A-3", "A-2", "A-1"], "not the input order")

    def test_the_cycle_goes_before_age(self):
        rows = [item("A-1", created_at="2026-11-01T00:00:00Z"), item("A-2", created_at="2026-12-15T00:00:00Z", cycle="current")]
        self.assertEqual(order(rows), ["A-2", "A-1"], "a newer item in this week's cycle before an older one in none")
        rows = [item("A-1", created_at="2026-11-01T00:00:00Z", cycle="next"), item("A-2", created_at="2026-12-15T00:00:00Z", cycle="current")]
        self.assertEqual(order(rows), ["A-2", "A-1"], "a newer item this week before an older one next week")

    def test_the_cycle_goes_before_priority(self):
        rows = [item("A-1", priority="urgent"), item("A-2", cycle="next")]
        self.assertEqual(order(rows), ["A-2", "A-1"])

    def test_priority_then_age_within_a_cycle(self):
        rows = [item("A-1", cycle="current", created_at="2026-12-01T00:00:00Z"), item("A-2", cycle="current", priority="high"),
                item("A-3", cycle="current", created_at="2026-11-01T00:00:00Z")]
        self.assertEqual(order(rows), ["A-2", "A-3", "A-1"], "the older A-3 before A-1: age, not the reference, decides")

    def test_what_others_wait_on_goes_first(self):
        rows = [item("A-1", cycle="current", priority="urgent"), item("A-2")]
        self.assertEqual(order(rows, {"A-2": 1}), ["A-2", "A-1"], "a blocker before this week's cycle")
        rows = [item("A-1", cycle="current", owner_asked=True), item("A-2")]
        self.assertEqual(order(rows, {"A-2": 1}), ["A-2", "A-1"], "a blocker before the owner's ask")
        rows = [item("A-1"), item("A-2")]
        self.assertEqual(order(rows, {"A-1": 1, "A-2": 3}), ["A-2", "A-1"], "the most waited on first")

    def test_the_cycle_before_the_owner_s_ask(self):
        rows = [item("A-1", cycle="current"), item("A-2", owner_asked=True)]
        self.assertEqual(order(rows), ["A-1", "A-2"], "this week's cycle before an owner's ask in none")
        rows = [item("A-1", cycle="next"), item("A-2", owner_asked=True)]
        self.assertEqual(order(rows), ["A-1", "A-2"], "next week's cycle before an owner's ask in none")

    def test_the_owner_s_ask_before_priority_in_the_same_cycle(self):
        rows = [item("A-1", cycle="current", priority="urgent"), item("A-2", cycle="current", owner_asked=True)]
        self.assertEqual(order(rows), ["A-2", "A-1"])
        rows = [item("A-1", priority="urgent"), item("A-2", owner_asked=True)]
        self.assertEqual(order(rows), ["A-2", "A-1"], "and in no cycle")


if __name__ == "__main__":
    unittest.main()
