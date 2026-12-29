"""A job's short version in General on a day with no call (docs/schedules.md,
`post: no_call`; scripts/schedule.py `post_when_no_call`): code reads the
business's calendar, a call day posts nothing, a day without one posts the
answer's "For the channel" section with the page attached, keyed by the day,
and the same words as the last post are not posted again."""
import json
import os
import sys
import unittest
from datetime import date
from unittest import mock
from zoneinfo import ZoneInfo

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import schedules

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import schedule as schedule_script  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

TZ = ZoneInfo("America/Los_Angeles")
DAY = date(2026, 12, 3)
ANSWER = """The brief.

## For the page
The long version.

## For the channel
No call today. Two things merged (app#12), and one waits on you: the pricing page (ABC-9). Run 46837631925 failed once.
"""
JOB = """---
name: Founders brief
when: daily 07:35
tools: [github-read, calendar-read]
page: true
post: no_call
---
The founders' brief, with its short version for the channel.
"""
PAGE = {"written": True, "version": 3, "why": "ok", "page_id": "pg_" + "a" * 26}


def calendar(*events) -> str:
    folder = mkdtemp()
    with open(os.path.join(folder, "_calendar.json"), "w", encoding="utf-8") as handle:
        json.dump({"from": "2026-12-03T08:00:00Z", "to": "2026-12-11T08:00:00Z", "time_zone": "America/Los_Angeles", "events": list(events)}, handle)
    return folder


class Cfg:
    tz = TZ


class CallToday(unittest.TestCase):
    def test_a_call_today_in_the_business_time_zone(self):
        # 23:30 UTC on the 3rd is 15:30 on the 3rd in Los Angeles; 06:00 UTC on the 4th is the evening of the 3rd there too.
        self.assertTrue(schedule_script.call_today(calendar({"start": "2026-12-03T23:30:00Z", "call": True}), TZ, DAY))
        self.assertTrue(schedule_script.call_today(calendar({"start": "2026-12-04T06:00:00Z", "call": True}), TZ, DAY))
        self.assertFalse(schedule_script.call_today(calendar({"start": "2026-12-04T18:00:00Z", "call": True}), TZ, DAY), "tomorrow's")
        self.assertFalse(schedule_script.call_today(calendar({"start": "2026-12-03T18:00:00Z", "call": False}), TZ, DAY), "an event, not a call")
        self.assertIsNone(schedule_script.call_today(mkdtemp(), TZ, DAY), "no calendar: not known")


class Post(unittest.TestCase):
    def setUp(self):
        self.job = schedules.parse("founders-brief", JOB)
        self.sent = []

    def run_post(self, folder, answer=ANSWER, page=PAGE, reply=(200, {"status": "posted", "post_id": "pst_" + "b" * 26})):
        def broker(grant, method, path, body, sleep=None):
            self.sent.append((path, body))
            return reply
        with mock.patch("ghosts_mcp.with_retries", broker):
            return schedule_script.post_when_no_call(Cfg, self.job, answer, {"grant": "S" * 43, "url": "http://127.0.0.1:1"}, page, folder, today=DAY)

    def test_a_day_without_a_call_posts_the_short_version_with_the_page(self):
        record = self.run_post(calendar({"start": "2026-12-05T18:00:00Z", "call": True}))
        self.assertTrue(record["posted"], record)
        (path, body), = self.sent
        self.assertEqual(path, "/v1/session/post")
        self.assertEqual((body["key"], body["target"], body["attachments"], body["unless_same"]),
                         ("founders-brief-2026-12-03", {"kind": "company"}, [{"kind": "page", "page": "pg_" + "a" * 26}], True))
        self.assertIn("No call today", body["text"])
        self.assertNotIn("46837631925", body["text"], "ids taken out")
        self.assertIn("app#12", body["text"])

    def test_a_call_day_posts_nothing(self):
        record = self.run_post(calendar({"start": "2026-12-03T21:00:00Z", "call": True}))
        self.assertEqual((record["posted"], self.sent), (False, []))
        self.assertIn("call today", record["why"])

    def test_nothing_without_a_calendar_a_page_or_words_and_nothing_new(self):
        self.assertFalse(self.run_post(mkdtemp())["posted"])
        self.assertFalse(self.run_post(calendar(), page={"written": False})["posted"])
        self.assertFalse(self.run_post(calendar(), answer="No channel section.")["posted"])
        self.assertEqual(self.sent, [], "none of these reached the broker")
        record = self.run_post(calendar(), reply=(200, {"status": "unchanged"}))
        self.assertEqual((record["posted"], record["why"]), (False, "No post this run: nothing changed since its last post."))

    def test_the_file_rule(self):
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("x", JOB.replace("calendar-read", "tracker-read"))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("x", JOB.replace("page: true\n", ""))
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("x", JOB.replace("no_call", "always"))
        self.assertEqual(self.job.post, "no_call")


if __name__ == "__main__":
    unittest.main()
