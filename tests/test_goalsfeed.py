"""The company's goals on the store (agentlib/goalsfeed.py): the tick sends
the objectives of goals.md as one `goals.synced`, keyed by what they say and
the day; north stars, non-goals and priorities are not objectives."""
import os
import unittest
from datetime import datetime, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import goalsfeed
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

GOALS = """---
status: draft
owner: example-owner
quarter: 2026-Q4
reviewed: "2026-11-29"
---
# Goals

## North star
- G1: Ghosts do the company's software work end to end.

## Objectives
- O1 (G1): The engine runs and improves itself. Check: most merged pull requests started on their own for a week.
- O2 (G1): The Command Center is the landing view. Check: every surface opens on it.

## Non-goals
- N1: No real money.

## Standing priorities
- P1: Docs change with every feature.
"""
NOW = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)


def goals_file(text=GOALS) -> str:
    path = os.path.join(mkdtemp(), "goals.md")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


class GoalsFeed(unittest.TestCase):
    def test_the_objectives_in_one_event(self):
        (event,) = goalsfeed.load_events("example-co", NOW, [], goals_file())
        self.assertEqual(event["type"], "goals.synced")
        self.assertEqual((event["session"]["anchor"], event["session"]["kind"], event["source"]["adapter"]), ("goals:company", "goals", "goals"))
        self.assertEqual([o["id"] for o in event["payload"]["objectives"]], ["O1", "O2"], "objectives only")
        self.assertEqual(event["payload"]["objectives"][0],
                         {"id": "O1", "north_star": "G1", "text": "The engine runs and improves itself.",
                          "check": "most merged pull requests started on their own for a week."})
        self.assertEqual((event["payload"]["quarter"], event["payload"]["status"]), ("2026-Q4", "draft"))
        self.assertRegex(event["source"]["key"], r"^goals/[0-9a-f]{24}/20261202$")

    def test_keyed_by_words_and_day(self):
        first = goalsfeed.load_events("example-co", NOW, [], goals_file())[0]["source"]["key"]
        self.assertEqual(goalsfeed.load_events("example-co", NOW, [], goals_file())[0]["source"]["key"], first, "the same file, the same day")
        changed = goalsfeed.load_events("example-co", NOW, [], goals_file(GOALS.replace("landing view", "first view")))[0]["source"]["key"]
        self.assertNotEqual(changed, first)
        tomorrow = goalsfeed.load_events("example-co", NOW.replace(day=3), [], goals_file())[0]["source"]["key"]
        self.assertNotEqual(tomorrow, first)

    def test_a_later_tick_the_same_day(self):
        """Every tick sends the file at its own time: the same words the same
        day are the same key (the store answers `unchanged`), changed words a
        new key (sessions/tests/test_lines.py, GoalsOnLinesTest)."""
        morning = goalsfeed.load_events("example-co", NOW.replace(hour=7, minute=23), [], goals_file())[0]
        later = goalsfeed.load_events("example-co", NOW.replace(hour=7, minute=35), [], goals_file())[0]
        self.assertEqual(later["source"]["key"], morning["source"]["key"])
        self.assertEqual(later["payload"], morning["payload"])
        self.assertNotEqual(later["occurred_at"], morning["occurred_at"], "each tick's own time")
        changed = goalsfeed.load_events("example-co", NOW.replace(hour=7, minute=35), [], goals_file(GOALS.replace("landing view", "first view")))[0]
        self.assertNotEqual(changed["source"]["key"], morning["source"]["key"])

    def test_no_file_or_a_broken_one_sends_nothing(self):
        warnings = []
        self.assertEqual(goalsfeed.load_events("example-co", NOW, warnings, os.path.join(mkdtemp(), "goals.md")), [])
        self.assertEqual(goalsfeed.load_events("example-co", NOW, warnings, goals_file("not goals")), [])
        self.assertEqual(len(warnings), 1, "a file that does not load is said")


if __name__ == "__main__":
    unittest.main()
