"""Every state has an owner and a timeout (agentlib/statetable.py; the audit
of 2026-12-09). The table is held to every state the code can put work in:
a new wait kind, held class, grooming reason or lane without a row fails
here, and so does a row that waits on nobody, forever, or on a person
again after a person did not act."""

from __future__ import annotations

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

from agentlib import feed, groom, held, planner, sizeplan, statetable, triage  # noqa: E402


class EveryStateHasARow(unittest.TestCase):
    def test_every_wait_of_the_planner(self):
        source = ""
        for module in (planner, sizeplan):
            with open(module.__file__, encoding="utf-8") as handle:
                source += handle.read()
        kinds = set(re.findall(r"self\.wait\([^\n]*?, \"([a-z-]+)\", ", source))
        self.assertTrue(kinds, "the planner's waits could not be read")
        kinds |= {kind for kind, *_rest in feed.WAIT_RULES} | set(feed.WAIT_ELSEWHERE)
        missing = sorted(kinds - set(statetable.TICKET))
        self.assertEqual(missing, [], "a wait kind needs a row in agentlib/statetable.py TICKET: an owner, a timeout, what then")

    def test_every_held_class(self):
        missing = sorted(set(held.CLASSES) - set(statetable.TICKET))
        self.assertEqual(missing, [], "a class of agentlib/held.py needs a row in agentlib/statetable.py TICKET")

    def test_every_grooming_reason(self):
        missing = sorted(set(groom.REASON_WORDS) - set(statetable.GROOM))
        self.assertEqual(missing, [], "a reason grooming holds an item for needs a row in agentlib/statetable.py GROOM")
        self.assertEqual(sorted(set(statetable.GROOM) - set(groom.REASON_WORDS)), [], "a row for a reason grooming no longer has")

    def test_every_lane(self):
        lanes = set(triage.LABELS.values()) | {triage.MOVED_LABEL}
        self.assertEqual(sorted(lanes - set(statetable.LANES)), [], "a lane label needs a row in agentlib/statetable.py LANES")

    def test_every_tracker_state_the_follow_back_waits_in(self):
        for name in ("Backlog", "Todo", "In Progress", "In Review", "Shipping"):
            self.assertIn(name, statetable.TRACKER)


class EveryRowKeepsTheRule(unittest.TestCase):
    def test_an_owner_a_finite_timeout_and_what_then(self):
        self.assertNotIn("nobody", statetable.OWNERS)
        for name, row in statetable.ALL.items():
            with self.subTest(state=name):
                self.assertIn(row.owner, statetable.OWNERS, "every state has an owner that acts on it")
                self.assertGreater(row.hours, 0)
                self.assertLessEqual(row.hours, statetable.MAX_TIMEOUT_HOURS, "every state times out within two weeks")
                self.assertIn(row.on_timeout, statetable.ON_TIMEOUT)
                self.assertTrue(row.exit.strip(), "every state says how it is left")

    def test_a_founder_is_never_waited_on_past_the_timeout(self):
        for name, row in statetable.ALL.items():
            with self.subTest(state=name):
                if row.owner in statetable.PEOPLE:
                    self.assertIn(row.on_timeout, ("vector", "expire", "start", "retry"), "a founder's state ends in the system's or VECTOR's hands")

    def test_a_timeout_hands_the_state_to_someone_else(self):
        for name, row in statetable.ALL.items():
            with self.subTest(state=name):
                if row.on_timeout in ("vector", "coordinator"):
                    self.assertNotEqual(row.owner, row.on_timeout, "a timeout that hands the state back to its own owner moves nothing")

    def test_the_founder_is_never_a_timeout_target(self):
        self.assertNotIn("founder", statetable.ON_TIMEOUT)

    def test_an_unknown_class_has_an_owner_too(self):
        self.assertEqual(statetable.of_class("no-such-class"), statetable.TICKET["other"])
        self.assertNotEqual(statetable.of_class("other").owner, "nobody")


if __name__ == "__main__":
    unittest.main()
