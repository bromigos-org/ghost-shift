"""The founders' own items (docs/meetings.md, "The founders' own items"): a replayed call that gives two founders an item each files both
for them in the tracker, each with a due day; the tick takes them as asked;
and the next brief says of each whether it is done, with the tracker item that
says so. What is nobody's own stays as it was: an outward action nobody was
named for is never filed, and an ask for the ghosts is the ghosts'. Fixture
data only."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import fake_github as fx  # noqa: E402
import test_tracker_items as tti  # noqa: E402
from agentlib import carryforward, meetingread, planner, saidday, schedules, trackeritems, wrapup  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

CALLED = date(2026, 12, 1)         # a Tuesday

WORDS = ["Robin Vale: I will write to the press contact by Friday.",
         "Sam Oke: I'll go through the supplier contract.",
         "Robin Vale: Somebody should message the partner about the delay.",
         "Robin Vale: Have the ghosts check the funnel every morning.",
         "Guest: Alex, that is me, will send the slides tomorrow."]


def said(line, title, **more):
    return dict({"type": "action", "title": title, "text": title + ".", "line": line, "quote": WORDS[line - 1].split(": ", 1)[1], "owner": None}, **more)


ITEMS = [said(1, "Write to the press contact", owner="Robin", due="by Friday", outward=True),
         said(2, "Read the supplier contract through", owner="Sam Oke"),
         said(3, "Message the partner about the delay", outward=True),
         said(4, "Check the funnel every morning", type="automation", automation="scheduled", owner="Robin"),
         said(5, "Send the slides to everyone", owner="Alex", due="tomorrow")]
RECORD = {"date": "2026-12-01", "title": "Founders call", "ref": "rec-1", "record": "rec-1", "text": "\n".join(WORDS), "kind": "google",
          "attendance": {"present": ["robinv", "samo"], "absent": []}, "called": {"robinv": ["Robin Vale", "Robin"], "samo": ["Sam Oke", "Sam"]}}
PEOPLE = {"robinv", "samo"}


def replay(record=RECORD, items=ITEMS, cap=8, person=PEOPLE.__contains__, next_date=None):
    built = wrapup.build("Part 1:\n```json\n" + json.dumps({"items": items}) + "\n```", record["text"], set())
    notes: list = []
    entries = wrapup.tracker_entries(record, built, cap, company="Acme", notes=notes, person=person, next_date=next_date)
    return built, entries, notes


class SaidDays(unittest.TestCase):
    def test_what_people_say(self):
        nxt = date(2026, 12, 8)
        for words, day in (("by Friday", "2026-12-04"), ("Tuesday", "2026-12-08"), ("next Friday", "2026-12-11"), ("tomorrow", "2026-12-02"),
                           ("end of day", "2026-12-01"), ("end of the week", "2026-12-04"), ("next week", "2026-12-11"), ("in two weeks", "2026-12-15"),
                           ("within 3 days", "2026-12-04"), ("end of the month", "2026-12-31"), ("December 14th", "2026-12-14"), ("14 Dec", "2026-12-14"),
                           ("12/14", "2026-12-14"), ("January 5", "2027-01-05"), ("2026-12-20", "2026-12-20"), ("before the next call", "2026-12-08")):
            with self.subTest(words=words):
                self.assertEqual(str(saidday.day_of(words, CALLED, nxt)), day)

    def test_what_it_does_not_know_is_no_day(self):
        for words in (None, "", "soon", "when the money is in", "November 20", "2025-01-01", "February 30", "a week from Friday", "2031-01-01"):
            with self.subTest(words=words):
                self.assertIsNone(saidday.day_of(words, CALLED))
        self.assertIsNone(saidday.day_of("the next call", CALLED), "no next call is known")

    def test_a_december_month_end_and_a_friday(self):
        self.assertEqual(saidday.day_of("this month", date(2026, 11, 3)), date(2026, 11, 30))
        self.assertEqual(saidday.day_of("Friday", date(2026, 12, 4)), date(2026, 12, 11), "said on a Friday, it is the next one")


class Filed(unittest.TestCase):
    def test_both_founders_items_are_filed_for_them_with_a_due_day(self):
        _built, entries, notes = replay()
        own = [e for e in entries if e["assignee"]]
        self.assertEqual([(e["title"], e["assignee"], e["fields"], e["identity"]) for e in own],
                         [("Write to the press contact", "robinv", {"due": "2026-12-04"}, "meeting/2026-12-01/L0001"),
                          ("Read the supplier contract through", "samo", {"due": "2026-12-08"}, "meeting/2026-12-01/L0002")], notes)
        self.assertIn("It is Robin Vale's own, due 2026-12-04 (\"by Friday\", as said in the call). No ghost starts it.", own[0]["text"])
        self.assertIn("due 2026-12-08 (a week after the call: no day was said)", own[1]["text"])
        self.assertTrue(all(e["labels"] == ["meeting:2026-12-01"] for e in own))

    def test_the_next_call_is_the_day_when_none_was_said(self):
        _built, entries, _notes = replay(next_date="2026-12-10")
        self.assertEqual([e["fields"]["due"] for e in entries if e["assignee"]], ["2026-12-04", "2026-12-10"])

    def test_what_is_nobodys_own_stays_as_it_was(self):
        _built, entries, _notes = replay()
        titles = {e["title"]: e for e in entries}
        self.assertNotIn("Message the partner about the delay", titles, "an outward action nobody was named for is never filed")
        for title in ("Check the funnel every morning", "Send the slides to everyone"):
            self.assertEqual((titles[title]["assignee"], "fields" in titles[title]), ("", False), title)

    def test_a_founder_the_tracker_does_not_know_is_not_filed_for_nobody(self):
        built, entries, _notes = replay(person=lambda name: name == "samo")
        self.assertEqual([e["assignee"] for e in entries if e["assignee"]], ["samo"])
        self.assertNotIn("Write to the press contact", [e["title"] for e in entries], "outward, and with no person it stays in the wrap-up")
        self.assertIn("a founder's own action", wrapup.render(RECORD, built, entries))

    def test_without_the_names_of_the_call_nobody_is_guessed(self):
        record = {k: v for k, v in RECORD.items() if k not in ("called", "attendance")}
        self.assertEqual([e for e in replay(record)[1] if e["assignee"]], [])

    def test_the_founders_own_go_first_when_the_cap_is_small(self):
        items = [dict(ITEMS[3]), *ITEMS[:2]]
        self.assertEqual([e["assignee"] for e in replay(items=items, cap=2)[1]], ["robinv", "samo"])

    def test_a_name_two_founders_share_is_nobodys(self):
        record = dict(RECORD, called={"robinv": ["Robin Vale", "Robin"], "samo": ["Robin Oke", "Robin"]})
        self.assertIsNone(wrapup.named_founder("Robin", wrapup.spoken_names(record)))
        self.assertEqual(wrapup.named_founder("robin oke", wrapup.spoken_names(record)), "samo")

    def test_the_brokers_names_are_held_to_their_shape(self):
        shaped = meetingread.shape({"meeting": dict(RECORD)})
        self.assertEqual(shaped["called"], RECORD["called"])
        for bad in ({"robinv": "Robin"}, {"robinv": []}, {"robinv": ["a@example.com"]}, {"bad name": ["Robin"]}, ["robinv"]):
            self.assertNotIn("called", meetingread.shape({"meeting": dict(RECORD, called=bad)}), bad)


class TheTick(unittest.TestCase):
    """The planner's own fixture company has one person, alice (`Alice A` in the tracker)."""

    def plan(self, founder):
        gh = fx.FakeGitHub()
        job = schedules.parse("wrap", tti.SCHEDULE.format(may_file=2).replace("may_file", "kind: wrapup\nmay_file").replace("[github-read]", "[meeting-read]"))
        run = fx.schedule_run("wrap")
        record = dict(RECORD, attendance={"present": [founder], "absent": []}, called={founder: ["Robin Vale", "Robin"]})
        entries = [{k: v for k, v in e.items() if k != "line"} for e in replay(record, ITEMS[:1], person=lambda _name: True)[1]]
        gh.digest(50, "wrap", body="The wrap-up.\n\n---\n" + trackeritems.block("wrap", run, entries))
        return planner.build_plan(tti.cfg(), gh, fx.NOW, 2, [job])

    def test_the_tick_files_it_for_the_person_with_its_day_kept_for_the_catalog(self):
        for name in ("alice", "Alice A"):
            with self.subTest(name=name):
                (act,) = [a for a in self.plan(name)["actions"] if a["type"] == "file_tracker_item"]
                self.assertEqual((act["item"]["assignee"], act["item"]["key"]), ("Alice A", "meeting/2026-12-01/L0001"))

    def test_a_person_nobody_knows_is_not_filed_for_nobody(self):
        plan = self.plan("mallory")
        self.assertEqual([a for a in plan["actions"] if a["type"] == "file_tracker_item"], [])
        self.assertIn("mallory's own item", json.dumps(plan))


class TheNextBrief(unittest.TestCase):
    def brief(self, today, **states):
        built, entries, _notes = replay()
        body = "Wrap-up.\n\n---\n" + wrapup.block("0123456789abcdef", "2026-12-01", None, wrapup.carry(RECORD, built, entries))
        carry = carryforward.find([{"number": 7, "created_at": "2026-12-01T20:00:00Z", "html_url": "https://github.com/acme/control/issues/7",
                                    "user": {"login": ACTIONS_BOT}, "body": body}], ACTIONS_BOT)
        items = [{"ref": f"ABC-{line}", "url": f"https://tracker.example/ABC-{line}", "title": "x", "state": group.title(), "group": group,
                  "updated_at": "2026-12-01T21:00:00Z", "text": "", "key": f"meeting/2026-12-01/L000{line}"} for line, group in ((1, states.get("one")), (2, states.get("two"))) if group]
        result = carryforward.standing(carry, {"trackers": [{"projects": [{"items": items}]}]}, today, 3)
        text = carryforward.render(carry, result, "call-wrapup")
        return text.split("### The founders' own", 1)[1].split("###", 1)[0].strip().splitlines()

    def test_each_is_done_or_not_done_with_its_evidence(self):
        lines = self.brief(date(2026, 12, 6), one="completed", two="unstarted")
        self.assertEqual(lines, ["- Write to the press contact [Robin Vale, due 2026-12-04]: **done**, ABC-1 (https://tracker.example/ABC-1), Completed.",
                                 "- Read the supplier contract through [Sam Oke, due 2026-12-08]: **not done**, ABC-2 (https://tracker.example/ABC-2), Unstarted."])

    def test_late_due_today_under_way_and_no_evidence(self):
        self.assertIn("**not done, 2 days late**", self.brief(date(2026, 12, 6), one="started")[0])
        self.assertIn("**not done, due today**", self.brief(date(2026, 12, 4), one="started")[0])
        self.assertIn("**not done, under way**", self.brief(date(2026, 12, 2), one="started")[0])
        self.assertIn("**not known**, no evidence in the tracker snapshot", self.brief(date(2026, 12, 6), two="started")[0])

    def test_a_call_with_no_founders_own_says_nothing_of_it(self):
        carry = {"call": {"date": "2026-12-01", "next": None, "items": []}, "digest": {"number": 7, "url": None, "created_at": None}}
        self.assertNotIn("The founders' own", carryforward.render(carry, carryforward.standing(carry, None, date(2026, 12, 6), 3), "call-wrapup"))


if __name__ == "__main__":
    unittest.main()
