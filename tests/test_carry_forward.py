"""Last call's items carried into the next brief (agentlib/carryforward.py,
docs/meetings.md "Carried into the next brief"): found by identity in the
tracker snapshot, never by title; "no evidence" is never "done"; from a
few days after the call, what has not moved is listed as such. Fixture
data only, for any business."""

import os
import sys
import unittest
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import carryforward, schedules, wrapup  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402


def entry(line, title, **more):
    return dict({"identity": f"meeting/2026-11-29/L{line:04d}", "type": "action", "automation": None, "title": title, "owner": None, "due": None,
                 "ticket": None, "proposed": False, "outward": False, "lines": [line]}, **more)


CARRIED = [
    entry(165, "Watch DM delivery for silent failures", type="automation", automation="monitor", proposed=True, owner="Founder B's agents"),
    entry(369, "Build a trial offer", ticket="ABC-3", owner="Founder A", due="Friday"),
    entry(401, "Compare reach on automated posts", type="automation", automation="monitor", proposed=True),
    entry(408, "Detect the pinned trigger word", type="automation", automation="scheduled"),
    entry(395, "Message everyone who said the trigger word", outward=True),
    entry(430, "Check every call item is moving", type="automation", automation="monitor", proposed=True),
]


def tracked(ref, text, group, updated, state=None):
    return {"ref": ref, "url": f"https://tracker.example/{ref}", "title": "A title that is not compared", "state": state or group.title(), "group": group,
            "assignees": [], "labels": ["meeting:2026-11-29"], "updated_at": updated, "text": text, "truncated": False}


SNAPSHOT = {"schema": 1, "could_not_fetch": [], "trackers": [{"kind": "plane", "projects": [{"identifier": "ABC", "items": [
    tracked("ABC-50", "What this is. ...\n\nFor the system: key meeting/2026-11-29/L0165", "started", "2026-12-01T10:00:00Z"),
    tracked("ABC-3", "An older ticket.", "backlog", "2026-11-20T10:00:00Z"),
    # As Linear's snapshot reads it: the broker's Markdown escapes punctuation.
    tracked("ABC-51", "What this is\\. ...\n\nFor the system\\: key meeting/2026\\-11\\-29/L0430", "unstarted", "2026-11-29T23:00:00Z"),
    # Same title as a carried item, different identity: never matched.
    dict(tracked("ABC-52", "Unrelated.", "started", "2026-12-01T10:00:00Z"), title="Detect the pinned trigger word"),
]}]}]}


def carry(next_call="2026-12-06"):
    body = "Wrap-up.\n\n---\n" + wrapup.block("0123456789abcdef", "2026-11-29", next_call, CARRIED)
    return carryforward.find([
        {"number": 7, "created_at": "2026-11-29T20:00:00Z", "html_url": "https://github.com/acme/control/issues/7", "user": {"login": ACTIONS_BOT}, "body": body},
        {"number": 9, "created_at": "2026-11-30T20:00:00Z", "user": {"login": "mallory"}, "body": body.replace("2026-12-06", "2027-01-01")},
        {"number": 5, "created_at": "2026-11-20T20:00:00Z", "user": {"login": ACTIONS_BOT}, "body": "An older digest with no block."},
    ], ACTIONS_BOT)


class Standing(unittest.TestCase):
    def test_the_newest_block_of_the_bot_is_found(self):
        found = carry()
        self.assertEqual((found["digest"]["number"], found["call"]["next"], len(found["call"]["items"])), (7, "2026-12-06", 6))
        self.assertIsNone(carryforward.find([{"number": 1, "user": {"login": "mallory"}, "body": "x"}], ACTIONS_BOT))

    def test_each_item_stands_where_the_tracker_shows_it_by_identity(self):
        result = carryforward.standing(carry(), SNAPSHOT, date(2026, 12, 3), 3)
        states = {r["identity"][-5:]: r["state"] for r in result["rows"]}
        self.assertEqual(states, {"L0165": "moving", "L0369": "not started", "L0401": "no evidence", "L0408": "said, no ticket",
                                  "L0395": "the founders'", "L0430": "not started"})
        self.assertEqual(next(r for r in result["rows"] if r["identity"].endswith("L0165"))["evidence"]["ref"], "ABC-50")
        self.assertIsNone(next(r for r in result["rows"] if r["identity"].endswith("L0408"))["evidence"], "a title alone is never a match")

    def test_an_item_closed_since_the_call_is_done(self):
        """The snapshot's `closed` (done in its window), known by its key."""
        snapshot = {"schema": 1, "could_not_fetch": [], "trackers": [{"kind": "linear", "projects": [dict(SNAPSHOT["trackers"][0]["projects"][0], closed=[
            dict(tracked("ABC-60", "", "completed", "2026-12-02T10:00:00Z", state="Done"), key="meeting/2026-11-29/L0401", closed_at="2026-12-02T10:00:00Z"),
            dict(tracked("ABC-61", "", "cancelled", "2026-12-02T10:00:00Z", state="Canceled"), key="meeting/2026-11-29/L0408")])]}]}
        states = {r["identity"][-5:]: r["state"] for r in carryforward.standing(carry(), snapshot, date(2026, 12, 3), 3)["rows"]}
        self.assertEqual((states["L0401"], states["L0408"], states["L0165"]), ("done", "declined", "moving"))

    def test_from_a_few_days_after_the_call_what_has_not_moved_is_listed(self):
        early = carryforward.standing(carry(), SNAPSHOT, date(2026, 12, 1), 3)
        self.assertEqual((early["due"], early["still"], early["due_on"]), (False, [], "2026-12-02"))
        late = carryforward.standing(carry(), SNAPSHOT, date(2026, 12, 2), 3)
        self.assertEqual(sorted(r["identity"][-5:] for r in late["still"]), ["L0369", "L0401", "L0408", "L0430"])
        self.assertEqual([r["identity"][-5:] for r in late["untracked"]], ["L0408"])


class Render(unittest.TestCase):
    def test_the_section_says_where_each_item_stands_with_its_evidence(self):
        found = carry()
        text = carryforward.render(found, carryforward.standing(found, SNAPSHOT, date(2026, 12, 3), 3), "call-wrapup")
        self.assertTrue(text.startswith("## Since the last call (2026-11-29) ([wrap-up](https://github.com/acme/control/issues/7))"))
        self.assertIn("Next call: 2026-12-06.", text)
        self.assertIn("which is not the same as done", text)
        self.assertIn("- Watch DM delivery for silent failures [Founder B's agents]: **moving**, ABC-50 (https://tracker.example/ABC-50), Started.", text)
        self.assertIn("- Build a trial offer [Founder A; due Friday]: **not started**", text)
        self.assertIn("**no evidence**, no evidence in the tracker snapshot", text)
        untracked = text.split("### Said in the call, still no ticket")[1].split("###")[0]
        self.assertIn("Detect the pinned trigger word", untracked)
        still = text.split("### No movement since the call")[1]
        self.assertIn("Check every call item is moving", still)
        self.assertNotIn("Watch DM delivery", still)

    def test_no_next_call_and_no_wrap_up_are_said(self):
        found = carry(next_call=None)
        text = carryforward.render(found, carryforward.standing(found, SNAPSHOT, date(2026, 11, 30), 3), "call-wrapup")
        self.assertIn("Next call: not set.", text)
        self.assertIn("- Checked from 2026-12-02, a few days after the call.", text)
        self.assertIn("No wrap-up of a call was found (`call-wrapup` has filed none yet)", carryforward.render(None, None, "call-wrapup"))


class Dashboard(unittest.TestCase):
    def test_counts_by_state_and_owner_and_what_moved(self):
        found = carry()
        text = carryforward.dashboard(found, carryforward.standing(found, SNAPSHOT, date(2026, 12, 3), 3), date(2026, 12, 3), lambda t: t.replace("@", "@\u200b"))
        self.assertTrue(carryforward.DASHBOARD_RE.match(text))
        self.assertIn("As of 2026-12-03, from the tracker snapshot: 6 item(s) from the call, 1 moved, 4 with no movement. No evidence is not done.", text)
        self.assertIn("```mermaid\npie showData title Items by state\n    \"moving\" : 1\n    \"not started\" : 2", text)
        self.assertIn("| not started | 2 |", text)
        self.assertIn("| Founder A | 1 | 0 | 1 |", text)
        self.assertIn("| owner unclear | 4 | 0 | 3 |", text)
        self.assertTrue(text.index("| Founder B's agents |") < text.index("| owner unclear |"))
        self.assertIn("- Watch DM delivery for silent failures: **moving**, ABC-50", text.split("### Moved since the call")[1])
        self.assertIn("Detect the pinned trigger word [owner unclear]: **said, no ticket**", text.split("### No movement")[1])

    def test_before_the_check_is_due_it_says_when(self):
        found = carry(next_call=None)
        text = carryforward.dashboard(found, carryforward.standing(found, SNAPSHOT, date(2026, 11, 30), 3), date(2026, 11, 30), str)
        self.assertIn("(the follow-through check starts 2026-12-02)", text)
        self.assertIn("Next call: not set.", text)


class Loader(unittest.TestCase):
    BODY = ("---\nname: Founders brief\nwhen: weekdays 07:00\ntools: [github-read, tracker-read]\ncarry_forward: call-wrapup\nfollow_through_days: 4\n---\n"
            "The founders' brief, with last call's items first.\n")

    def test_carry_forward_is_for_a_digest_that_reads_the_tracker(self):
        job = schedules.parse("founders-brief", self.BODY)
        self.assertEqual((job.carry_forward, job.follow_through_days), ("call-wrapup", 4))
        self.assertEqual(schedules.parse("x", self.BODY.replace("follow_through_days: 4\n", "")).follow_through_days, 3)
        for bad in (self.BODY.replace(", tracker-read", ""), self.BODY.replace("follow_through_days: 4", "follow_through_days: 30"),
                    self.BODY.replace("carry_forward: call-wrapup\n", ""), self.BODY.replace("call-wrapup", "Not An Id!")):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("founders-brief", bad)


if __name__ == "__main__":
    unittest.main()
