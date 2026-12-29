"""A recurring founders' sync (google_desk.py `every`, `founders`; docs/google.md,
"A recurring meeting"): one act puts a weekly series on the
company's calendar with every founder the business lists and VECTOR's seat
among its guests, so each meeting is on every founder's calendar, and the
answer names the next three meetings as Google reads them back.

Google is a stand-in (SeriesFake, over test_google's FakeGoogle): no real call.

    python3 -m unittest discover -s broker/tests -p test_founders_sync.py
"""

import copy
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import test_broker  # noqa: E402
from test_google import CONFIG, FakeGoogle, desk, write_credentials  # noqa: E402

LA = ZoneInfo("America/Los_Angeles")
NOW = datetime(2026, 11, 29, 16, 0, tzinfo=LA).timestamp()
SEAT = "vector@example.com"
FOUNDERS = {"nick": {"meet_users": ["users/1001"], "email": "nick@example.com"}, "ana": {"meet_users": ["users/1002"], "email": "ana@example.com"}}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class SeriesFake(FakeGoogle):
    """FakeGoogle, plus Calendar's `events/<id>/instances` for a weekly
    series: the next meetings from its start and its RRULE, each with the
    series' guests (as Google lists them on every instance)."""

    def __call__(self, method, url, headers, body, timeout):
        parts = urllib.parse.urlsplit(url)
        if method == "GET" and parts.path.endswith("/instances"):
            self.calls.append((method, url, dict(headers), body))
            calendar, event_id = urllib.parse.unquote(parts.path.split("/")[4]), parts.path.split("/")[6]
            series = next(e for e in self.events[calendar] if e["id"] == event_id)
            rule = dict(p.split("=") for p in series["recurrence"][0][len("RRULE:"):].split(";"))
            start = datetime.fromisoformat(series["start"]["dateTime"])
            most = min(int(dict(urllib.parse.parse_qsl(parts.query))["maxResults"]), int(rule.get("COUNT", 999)))
            return self.ok({"items": [{"start": {"dateTime": (start + timedelta(weeks=int(rule["INTERVAL"]) * n)).isoformat()},
                                       "attendees": copy.deepcopy(series.get("attendees") or [])} for n in range(most)]})
        return super().__call__(method, url, headers, body, timeout)


def configured(founders=True, seat=True):
    config = copy.deepcopy(CONFIG)
    meet = config["businesses"]["example"].setdefault("meet", {})
    if seat:
        meet["seat"] = SEAT
    if founders:
        meet["founders"] = copy.deepcopy(FOUNDERS)
    return config


class Rule(unittest.TestCase):
    def test_every_as_one_rrule_line(self):
        self.assertEqual(gd.every_rule({}), "RRULE:FREQ=WEEKLY;INTERVAL=1")
        self.assertEqual(gd.every_rule({"weeks": 2, "count": 12}), "RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=12")
        self.assertEqual(gd.every_rule({"days": ["TH", "MO", "MO"]}), "RRULE:FREQ=WEEKLY;INTERVAL=1;BYDAY=MO,TH")
        for bad in (None, [], {"weeks": 0}, {"weeks": 5}, {"weeks": True}, {"weeks": "1"}, {"count": 1}, {"count": 105}, {"count": 3.0},
                    {"days": []}, {"days": ["MONDAY"]}, {"days": "MO"}, {"until": "2027-01-01"}, {"freq": "DAILY"}):
            with self.assertRaises(gd.Refusal, msg=bad):
                gd.every_rule(bad)


class Series(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        write_credentials(self.tmp.name)
        self.fake = SeriesFake()
        self.desk = desk(configured(), self.fake, self.tmp.name, now=NOW)
        self.n = 0

    def act(self, op, desk_=None, **args):
        self.n += 1
        return (desk_ or self.desk).act("example", op, args, f"k{self.n}", "run-7.1")

    def test_a_weekly_founders_sync_on_every_founders_calendar(self):
        """The ticket's Done-when, against the stand-in: a series puts the next three meetings on every founder's calendar, VECTOR's seat invited."""
        made = self.act("meeting_hold", calendar="founders", title="Founders' sync", start="2026-12-03T10:00:00-08:00",
                        end="2026-12-03T10:45:00-08:00", founders=True, every={"weeks": 1})
        sent = self.fake.events["c_founders@group.calendar.google.com"][-1]
        self.assertEqual(sent["recurrence"], ["RRULE:FREQ=WEEKLY;INTERVAL=1"], "a series with no end")
        self.assertEqual(sent["start"]["timeZone"], "America/Los_Angeles", "a series needs its time zone")
        self.assertEqual(sent["attendees"], [{"email": "nick@example.com"}, {"email": "ana@example.com"}, {"email": SEAT}])
        self.assertEqual(sent["query"]["sendUpdates"], "none", "the company's own people only: nobody outside is mailed")
        self.assertIn("conferenceData", sent, "one Meet link for every meeting of the series")
        self.assertEqual((made["every"], made["founders"], made["vector"], made["undo"]), ("RRULE:FREQ=WEEKLY;INTERVAL=1", 2, True, "event_cancel"))
        self.assertEqual(made["next"], [{"start": "2026-12-03T10:00:00-08:00", "attendees": 3}, {"start": "2026-12-10T10:00:00-08:00", "attendees": 3},
                                        {"start": "2026-12-17T10:00:00-08:00", "attendees": 3}],
                         "the next three meetings, read back from Google, each with both founders and the seat")
        (asked,) = [c for c in self.fake.calls if c[1].split("?")[0].endswith("/instances")]
        self.assertEqual(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(asked[1]).query))["maxResults"], "3")

    def test_guests_named_beside_the_founders_and_a_count(self):
        made = self.act("meeting_hold", title="Sync", start="2026-12-03T10:00:00-08:00", end="2026-12-03T10:30:00-08:00", founders=True,
                        guests=["nick@example.com", "lee@example.com"], every={"weeks": 2, "count": 2})
        sent = self.fake.events["primary"][-1]
        self.assertEqual([a["email"] for a in sent["attendees"]], ["nick@example.com", "lee@example.com", "ana@example.com", SEAT], "each once")
        self.assertEqual([m["start"] for m in made["next"]], ["2026-12-03T10:00:00-08:00", "2026-12-17T10:00:00-08:00"], "a count of two: two")

    def test_founders_without_a_list_is_refused_and_without_every_is_one_meeting(self):
        bare = desk(configured(founders=False), self.fake, self.tmp.name, now=NOW)
        with self.assertRaises(gd.Refusal) as caught:
            self.act("meeting_hold", bare, title="Sync", start="2026-12-03T10:00:00-08:00", end="2026-12-03T10:30:00-08:00", founders=True)
        self.assertIn("meet.founders", caught.exception.why)
        made = self.act("meeting_hold", title="Sync", start="2026-12-03T10:00:00-08:00", end="2026-12-03T10:30:00-08:00", founders=True)
        self.assertNotIn("recurrence", self.fake.events["primary"][-1])
        self.assertNotIn("next", made)
        self.assertFalse([c for c in self.fake.calls if c[1].split("?")[0].endswith("/instances")], "no series: nothing read back")

    def test_what_is_refused(self):
        for bad in ({"founders": "yes"}, {"every": {"weeks": 9}}, {"every": "weekly"}):
            with self.assertRaises(gd.Refusal, msg=bad):
                self.act("meeting_hold", title="x", start="2026-12-03T10:00:00-08:00", end="2026-12-03T10:30:00-08:00", **bad)
        with self.assertRaises(gd.Refusal):
            self.act("event_create", title="x", start="2026-12-03", end="2026-12-04", all_day=True, every={})
        with self.assertRaises(gd.Refusal, msg="a series is changed whole, never turned into one by an update"):
            self.act("event_update", event_id="evtweekly01", calendar="founders", every={})

    def test_event_create_makes_a_series_too(self):
        made = self.act("event_create", title="Office hours", start="2026-12-02T15:00:00-08:00", end="2026-12-02T16:00:00-08:00",
                        attendees=["nick@example.com"], every={"days": ["MO", "WE"], "count": 6})
        self.assertEqual(self.fake.events["primary"][-1]["recurrence"], ["RRULE:FREQ=WEEKLY;INTERVAL=1;BYDAY=MO,WE;COUNT=6"])
        self.assertEqual(len(made["next"]), 3)

    def test_google_not_reading_it_back_still_makes_the_series(self):
        broken = self.fake.__class__.__call__

        def no_instances(method, url, headers, body, timeout):
            if url.split("?")[0].endswith("/instances"):
                return 503, {}, b"{}"
            return broken(self.fake, method, url, headers, body, timeout)

        made = self.act("meeting_hold", desk(configured(), no_instances, self.tmp.name, now=NOW), title="Sync", start="2026-12-03T10:00:00-08:00",
                        end="2026-12-03T10:30:00-08:00", founders=True, every={})
        self.assertEqual((made["every"], made["next"]), ("RRULE:FREQ=WEEKLY;INTERVAL=1", None))


if __name__ == "__main__":
    unittest.main()
