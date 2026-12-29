"""The friction pass never counts the tick's own "written again by one
family" move (Unstick class `one_writer`) as friction (ticket 5421,
control#6055): a change both Claude and GPT wrote for is closed and written
again by one family on purpose (agentlib/unstickplan.py `close_again`), so
three such tickets are the intended route, not a stuck step. No network."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, friction, unstick
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 23, 22, 0, tzinfo=timezone.utc)
CARDS = (("agents", 4638), ("agents", 4659), ("agents", 4675))


def ledger_line(card, klass, move, hours):
    """A real Unstick ledger line, as the tick writes it (unstick.comment), read back as the doctor collects it."""
    fields = {"why": "Claude and GPT both wrote parts of the first change.", "title": "", "done_when": ""}
    line = unstick.comment(card, klass, move, False, "issue", 0, "", 42, fields, None)
    at = (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return fx.comment(line, user=ACTIONS_BOT, at=at)


def stops(klass, move):
    return friction.stops_of(unstick.lines([ledger_line(card, klass, move, n + 1) for n, card in enumerate(CARDS)], ACTIONS_BOT))


class OneWriterIsNotFriction(unittest.TestCase):
    def test_the_ledger_holds_the_three_one_writer_lines(self):
        self.assertEqual(sorted((s["card"], s["class"]) for s in stops("one_writer", "drop")),
                         [("control#4638", "one_writer"), ("control#4659", "one_writer"), ("control#4675", "one_writer")])

    def test_three_tickets_written_again_by_one_family_are_no_pattern(self):
        self.assertEqual(friction.evaluate([], stops("one_writer", "drop"), NOW), [])

    def test_three_tickets_stopped_another_way_still_are(self):
        (pattern,) = friction.evaluate([], stops("starts", "again"), NOW)
        self.assertEqual((pattern["kind"], pattern["key"], pattern["how_many"]), ("stop", "starts", 3))

    def test_the_doctor_files_no_ticket_for_them(self):
        found = stops("one_writer", "drop")
        github = {"taken_at": doctor.iso(NOW), "control_repo": "control",
                  "friction": {"reviews": [], "stops": [dict(s, at=doctor.iso(s["at"])) for s in found]}}
        self.assertEqual(doctor.check_friction(github), [])


if __name__ == "__main__":
    unittest.main()
