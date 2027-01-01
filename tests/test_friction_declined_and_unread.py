"""Declined questions and stops with no readable step, on the same day, both reach the friction report.

The friction pass keeps, per ticket, why no step shows for a `blocked` stop
(`unread`, control#7147). The declined branch used the same name for its count
of tickets not fully recorded, so when the `declined` pattern came before the
`blocked` pattern with step and reason unknown, the pass raised AttributeError
('int' object has no attribute 'get') and no friction ticket was filed.
Reproduced in control#7158's run with three of each. No network."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import friction

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)


def declined(card, hours):
    # As the Collector hands a decline on (doctor.py friction): the ledger's move and why, no step read.
    return {"card": card, "class": "declined", "at": NOW - timedelta(hours=hours), "move": "narrow", "why": "Narrower."}


def blocked(card, hours, read=friction.NO_HEADING):
    # A stop whose comments show no heading the engine writes: step and reason unknown.
    return {"card": card, "class": "blocked", "at": NOW - timedelta(hours=hours), "read": read}


class DeclinedThenUnread(unittest.TestCase):
    def test_three_declines_before_three_unreadable_stops_give_both_patterns(self):
        stops = [declined("control#1", 6), declined("control#2", 5), declined("control#3", 4),
                 blocked("control#4", 3), blocked("control#5", 2), blocked("control#6", 1, read=friction.UNREADABLE)]
        patterns = {p["key"]: p for p in friction.evaluate([], stops, NOW)}
        unknown = f"blocked:{friction.UNKNOWN}:{friction.UNKNOWN}"
        self.assertEqual(set(patterns), {"declined", unknown})
        self.assertEqual(patterns["declined"]["every"], ["control#1", "control#2", "control#3"])
        self.assertEqual(patterns[unknown]["every"], ["control#4", "control#5", "control#6"])
        # The per-ticket read map still groups the unreadable stops by why no step shows.
        self.assertEqual(patterns[unknown]["unread"],
                         [(friction.NO_HEADING, ["control#4", "control#5"]), (friction.UNREADABLE, ["control#6"])])
        # The declined pattern's count of tickets not fully recorded is still in its words.
        self.assertIn("3 not fully recorded", patterns["declined"]["words"])

    def test_the_order_of_the_two_kinds_does_not_matter(self):
        stops = [blocked("control#4", 6), blocked("control#5", 5), blocked("control#6", 4),
                 declined("control#1", 3), declined("control#2", 2), declined("control#3", 1)]
        keys = {p["key"] for p in friction.evaluate([], stops, NOW)}
        self.assertEqual(keys, {"declined", f"blocked:{friction.UNKNOWN}:{friction.UNKNOWN}"})


if __name__ == "__main__":
    unittest.main()
