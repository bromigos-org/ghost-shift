"""The shift doctor's friction pass (agentlib/friction.py;
docs/shift-doctor.md, "friction"): the same finding on several tickets, or
several tickets stopped the same way, is one decision-ready engine ticket on
VECTOR's lane, once a day per pattern. No network."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, friction, markers, unstick
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 2, 22, 0, tzinfo=timezone.utc)
STAND_IN = "[new, medium] Stand-in more generous than the real thing: the fake answers every call."


def verdict(repo, issue, reasons, at, verdict_="request_changes"):
    return markers.ReviewEntry(repo, issue, "a" * 40, verdict_, "medium", reasons=reasons, at=at)


class Patterns(unittest.TestCase):
    def test_the_same_finding_on_three_tickets_is_a_pattern_and_on_two_it_is_not(self):
        entries = [verdict("app", n, [STAND_IN], NOW - timedelta(hours=n)) for n in (1, 2, 3)]
        entries.append(verdict("app", 9, ["[ok] The parser checks out."], NOW - timedelta(hours=1)))
        entries.append(verdict("app", 8, [STAND_IN], NOW - timedelta(hours=1), verdict_="approve"))     # an approval at medium risk counts
        found = friction.evaluate(friction.reviews_of(entries), [], NOW)
        (pattern,) = found
        self.assertEqual((pattern["kind"], pattern["key"], pattern["how_many"]), ("finding", "Stand-in more generous than the real thing", 4))
        self.assertEqual(pattern["tickets"], ["app#1", "app#2", "app#3", "app#8"])
        self.assertEqual(friction.evaluate(friction.reviews_of(entries[:2]), [], NOW), [], "two tickets are not yet a pattern")
        old = [verdict("app", n, [STAND_IN], NOW - timedelta(hours=60)) for n in (1, 2, 3)]
        self.assertEqual(friction.evaluate(friction.reviews_of(old), [], NOW), [], "older than the window")

    def test_three_tickets_stopped_the_same_way_is_a_pattern(self):
        stops = [{"card": f"app#{n}", "class": "starts", "at": NOW - timedelta(hours=n)} for n in (1, 2, 3)]
        stops.append({"card": "app#1", "class": "starts", "at": NOW - timedelta(hours=4)})
        (pattern,) = friction.evaluate([], stops, NOW)
        self.assertEqual((pattern["kind"], pattern["key"], pattern["how_many"], pattern["count"]), ("stop", "starts", 3, 4))
        self.assertEqual(pattern["words"], "3 tickets used up its starts")

    def test_the_ledgers_read_as_the_doctor_collects_them(self):
        line = unstick.comment(("app", 7), "starts", "again", True, "issue", 0, "", 42, {"why": "Stopped on its starts, climbing.", "done_when": "",
                                                                                        "title": ""}, None)
        (stop,) = friction.stops_of(unstick.lines([fx.comment(line, user=ACTIONS_BOT, at="2026-12-02T20:00:00Z")], ACTIONS_BOT))
        self.assertEqual((stop["card"], stop["class"]), ("app#7", "starts"))


class Check(unittest.TestCase):
    def github(self, reviews, stops=()):
        return {"taken_at": doctor.iso(NOW), "control_repo": "control",
                "friction": {"reviews": [dict(r, at=doctor.iso(r["at"])) for r in reviews], "stops": [dict(s, at=doctor.iso(s["at"])) for s in stops]}}

    def test_one_decision_ready_ticket_on_vectors_lane_per_pattern_per_day(self):
        reviews = friction.reviews_of([verdict("app", n, [STAND_IN], NOW - timedelta(hours=n)) for n in (1, 2, 3)])
        (finding,) = doctor.check_friction(self.github(reviews))
        self.assertEqual((finding.check, finding.action, finding.repo, finding.lane), ("friction", "ticket", "control", "lead"))
        self.assertTrue(finding.ticket_title.startswith("Friction: The reviewer found \"Stand-in more generous than the real thing\" on 3 tickets"))
        for part in ("## Why", "## If accepted", "## If declined", "## Size", "## Done when"):
            self.assertIn(part, finding.ticket_body)
        self.assertNotIn("the fake answers every call", finding.ticket_body, "never a finding's own text")
        self.assertEqual(finding.facts, {"kind": "finding", "key": "Stand-in more generous than the real thing", "day": "2026-12-02"})
        self.assertIn("friction", doctor.CONTROL_REPO_CHECKS)
        self.assertEqual(doctor.check_friction(self.github([])), [])

    def test_it_runs_in_every_doctor_that_lists_no_checks(self):
        from agentlib import schedules
        self.assertIn("friction", schedules.DOCTOR_CHECKS)
        self.assertIn("friction", [name for name, _ in doctor.CHECKS])
        self.assertNotIn("friction", doctor.OPT_IN)


if __name__ == "__main__":
    unittest.main()
