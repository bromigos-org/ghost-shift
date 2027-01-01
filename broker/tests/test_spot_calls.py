"""A call started on the spot shows on the company calendar within minutes
(google_desk.py `spot_calls`, meetcalls.py; docs/google.md, "A call started
on the spot"): a Meet call no calendar event holds is put on the
business's `calls` calendar once, while it is on and without mailing anyone,
and its event is moved to the call's real end when it ends. A call already
on a calendar is left alone.

Against test_meet_calls' stand-in for Google; never the real one.

    python3 -m unittest discover -s broker/tests -p test_spot_calls.py
"""

import json
import os
import sys
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import meetcalls  # noqa: E402
from test_google import desk  # noqa: E402
from test_meet_calls import DeskCase, Wakes, meet_config  # noqa: E402

CALLS = "c_calls@group.calendar.google.com"
NOW = 1796015400.0         # 2026-11-30 05:10 UTC: the 29th, 21:10 in Los Angeles


def with_calls(**meet):
    config = meet_config(**meet)
    config["businesses"]["example"]["calendars"]["calls"] = CALLS
    return config


class Spot(DeskCase):
    def setUp(self):
        super().setUp()
        self.fake.events[CALLS] = []
        # A call started on the spot at 05:02 UTC, still on; the founders' call (rec-live) is on the founder's own calendar.
        self.fake.records.append({"name": "conferenceRecords/rec-spot", "startTime": "2026-11-30T05:02:00.250Z", "space": "spaces/space-spot"})
        self.fake.spaces["space-spot"] = "spt-call-now"
        self.fake.events["primary"][0]["hangoutLink"] = "https://meet.google.com/abc-mnop-xyz"
        self.desk = desk(config=with_calls(), fake=self.fake, directory=self.tmp.name, now=NOW)

    def added(self):
        return [e for e in self.fake.events[CALLS] if (e.get("extendedProperties") or {}).get("private", {}).get(gd.SPOT_PROPERTY)]

    def test_a_call_started_on_the_spot_is_put_on_the_company_calendar_once(self):
        self.assertEqual(self.desk.spot_calls("example"), {"calendar": "calls", "added": 1, "moved": 0})
        (event,) = self.added()
        self.assertEqual(event["extendedProperties"]["private"], {gd.SPOT_PROPERTY: "rec-spot"})
        self.assertEqual(event["summary"], gd.SPOT_TITLE, "no title is known of a call nobody scheduled")
        self.assertEqual(event["start"], {"dateTime": "2026-11-30T05:02:00.250000+00:00", "timeZone": "America/Los_Angeles"})
        self.assertEqual(event["end"]["dateTime"], "2026-11-30T05:40:00+00:00", "on now: it runs half an hour past now")
        self.assertEqual(event["conferenceData"]["entryPoints"][0]["uri"], "https://meet.google.com/spt-call-now", "its own call's link")
        self.assertEqual((event["query"]["sendUpdates"], event["query"]["conferenceDataVersion"]), ("none", "1"), "nobody is mailed")
        self.assertNotIn("attendees", event)
        self.assertEqual(self.desk.spot_calls("example")["added"], 0, "once: the next look finds it by its record")
        self.assertEqual(len(self.added()), 1)
        filters = [dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(c[1]).query)).get("filter") for c in self.fake.calls
                   if urllib.parse.urlsplit(c[1]).path == "/v2/conferenceRecords"]
        self.assertTrue(filters and all(f == 'start_time>="2026-11-30T02:10:00.000Z"' for f in filters), "Meet's documented grammar only")

    def test_its_event_ends_when_the_call_did(self):
        self.desk.spot_calls("example")
        self.fake.records[-1]["endTime"] = "2026-11-30T05:31:00Z"
        self.assertEqual(self.desk.spot_calls("example"), {"calendar": "calls", "added": 0, "moved": 1})
        self.assertEqual(self.added()[0]["end"]["dateTime"], "2026-11-30T05:31:00+00:00")
        self.assertEqual(self.desk.spot_calls("example")["moved"], 0, "moved once")

    def test_a_call_already_on_a_calendar_is_left_alone(self):
        self.fake.events[CALLS].append({"id": "evtcompany1", "summary": "Sync", "start": {"dateTime": "2026-11-29T21:00:00-08:00"},
                                        "end": {"dateTime": "2026-11-29T21:30:00-08:00"}, "hangoutLink": "https://meet.google.com/spt-call-now"})
        self.assertEqual(self.desk.spot_calls("example")["added"], 0, "the company calendar holds its code")
        self.assertEqual(self.added(), [])
        self.fake.events[CALLS] = []
        self.fake.records[-1]["space"] = "spaces/space-founders"
        self.assertEqual(self.desk.spot_calls("example")["added"], 0, "the organiser's own calendar holds it")

    def test_no_calls_calendar_nothing_is_asked(self):
        bare = desk(config=meet_config(), fake=self.fake, directory=self.tmp.name, now=NOW)
        before = len(self.fake.calls)
        self.assertEqual(bare.spot_calls("example"), {"calendar": None, "added": 0, "moved": 0})
        self.assertEqual(len(self.fake.calls), before)

    def test_the_keeper_looks_every_few_minutes_and_at_once_on_an_event(self):
        now = [NOW]
        keeper = meetcalls.MeetCalls(self.desk, Wakes(), clock=lambda: now[0], state_dir=self.tmp.name, log=lambda **f: self.lines.append(f))
        self.lines = []
        keeper.once()
        self.assertEqual(len(self.added()), 1)
        self.assertEqual([(l["result"], l["added"]) for l in self.lines if l["result"] == "spot_calls"], [("spot_calls", 1)])
        self.fake.records.append({"name": "conferenceRecords/rec-spot2", "startTime": "2026-11-30T05:11:00Z", "space": "spaces/space-spot2"})
        self.fake.spaces["space-spot2"] = "spt-twoo-now"
        now[0] += 60
        keeper.once()
        self.assertEqual(len(self.added()), 1, "not before SPOT_SECONDS")
        keeper.heard("example", "call.ended")
        keeper.once()
        self.assertEqual(len(self.added()), 2, "a Meet event: at once")
        now[0] += meetcalls.SPOT_SECONDS
        self.fake.records = [r for r in self.fake.records if r["name"] != "conferenceRecords/rec-spot2"]
        keeper.once()
        logged = json.dumps(self.lines)
        for words in ("spt-call-now", "spt-twoo-now", gd.SPOT_TITLE):
            self.assertNotIn(words, logged, "counts only in the log")


if __name__ == "__main__":
    unittest.main()
