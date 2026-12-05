"""The Schedules screen's words box and preview: `POST /v1/schedules/parse`
and `POST /v1/schedules/preview` (docs/sessions.md, "The Schedules screen"),
and the words-to-schedule rules in scripts/agentlib/whenwords.py, on more
than fifty phrasings. The companies and jobs here are made up."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import schedpreview as P  # noqa: E402
from agentlib import whenwords as W  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER  # noqa: E402
from test_stats import StatsCase, catalog  # noqa: E402

UTC = timezone.utc
PT = "America/Los_Angeles"

# (the words, the file's `when` they make, or None when the box must ask)
PHRASINGS = [
    ("weekdays at 7, noon and 5, a few minutes past", "weekdays 07:05,12:05,17:05"),
    ("every weekday at 7 and again after lunch", "weekdays 07:00,13:00"),
    ("every 2 hours from 6", "daily 06:00,08:00,10:00,12:00,14:00,16:00,18:00,20:00"),
    ("every 3 hours from 8am to 8pm", "daily 08:00,11:00,14:00,17:00,20:00"),
    ("every monday at 9", "mon 09:00"),
    ("Mondays and Thursdays at 8:45", "mon,thu 08:45"),
    ("at 6:35, 10:35, 2:35 and 6:35", "daily 06:35,10:35,14:35,18:35"),
    ("daily at 18:35", "daily 18:35"),
    ("9am and 9pm every day", "daily 09:00,21:00"),
    ("every day at 9 AM and 9 PM", "daily 09:00,21:00"),
    ("every hour at 20 past", "hourly :20"),
    ("hourly at :20", "hourly :20"),
    ("hourly :20", "hourly :20"),
    ("every hour", "hourly :00"),
    ("on the 1st of every month at 9", "monthly 1 09:00"),
    ("the 15th of each month at 10:30", "monthly 15 10:30"),
    ("monthly on the 3rd at 8am", "monthly 3 08:00"),
    ("first of the month at 9", "monthly 1 09:00"),
    ("sat and sun at 10", "weekends 10:00"),
    ("weekends at noon", "weekends 12:00"),
    ("every weekend at 11am", "weekends 11:00"),
    ("mon-fri 8:15am", "weekdays 08:15"),
    ("monday to friday at 7:05", "weekdays 07:05"),
    ("business days at 4pm", "weekdays 16:00"),
    ("every workday at 6:30", "weekdays 06:30"),
    ("monday through thursday at half past 7", "mon,tue,wed,thu 07:30"),
    ("quarter to 5 on fridays", "fri 16:45"),
    ("quarter past nine on tuesdays", "tue 09:15"),
    ("every morning", "daily 07:00"),
    ("every morning at 9", "daily 09:00"),
    ("every evening at 7", "daily 19:00"),
    ("every night at 11", "daily 23:00"),
    ("tuesdays in the afternoon at 3", "tue 15:00"),
    ("at 5 in the morning", "daily 05:00"),
    ("every day at 8 in the evening", "daily 20:00"),
    ("first thing every weekday", "weekdays 08:00"),
    ("end of day on fridays", "fri 17:00"),
    ("every day at midnight", "daily 00:00"),
    ("mon wed fri 08:20", "mon,wed,fri 08:20"),
    ("Mon, Wed and Fri at 8:20 AM", "mon,wed,fri 08:20"),
    ("every day except sunday at 9", "mon,tue,wed,thu,fri,sat 09:00"),
    ("every day at seven", "daily 07:00"),
    ("at 7 and 19:30", "daily 07:00,19:30"),
    ("weekdays at 7.30", "weekdays 07:30"),
    ("daily 06:35,10:35", "daily 06:35,10:35"),
    ("tue,fri 15:10", "tue,fri 15:10"),
    ("3 times a day at 8, 12 and 5", "daily 08:00,12:00,17:00"),
    ("thursdays at 4:10pm", "thu 16:10"),
    ("every Wednesday at lunchtime", "wed 12:00"),
    ("weekday mornings at 6:30", "weekdays 06:30"),
    ("at 6 and 18 on weekdays", "weekdays 06:00,18:00"),
    ("Sundays at 10 o'clock", "sun 10:00"),
    ("every day at 07:05, 13:05 and 21:50", "daily 07:05,13:05,21:50"),
    ("each day at 5:50am, 1:50pm and 9:50pm", "daily 05:50,13:50,21:50"),
    # The box asks rather than guess.
    ("twice a day", None),
    ("three times a week", None),
    ("every other day at 9", None),
    ("every 15 minutes", None),
    ("every half hour", None),
    ("tomorrow", None),
    ("monthly", None),
    ("on mondays", None),
    ("whenever", None),
    ("", None),
]


class PhrasingsTest(unittest.TestCase):
    def test_more_than_fifty(self):
        self.assertGreaterEqual(len(PHRASINGS), 50)
        for words, expected in PHRASINGS:
            got = W.parse_words(words)
            if expected is None:
                self.assertIsInstance(got, W.Unsure, words)
                self.assertTrue(got.ask.endswith((".", "?", "\".")), words)
            else:
                self.assertIsInstance(got, W.Parsed, words)
                self.assertEqual(got.file, expected, words)
                # What it made loads, and says itself back the same.
                self.assertEqual(W.to_file(W.parse_file(got.file)), expected, words)

    def test_what_it_assumed_is_said_back(self):
        got = W.parse_words("every weekday at 7 and again after lunch")
        self.assertIn("after lunch as 1:00 PM", got.assumed)
        self.assertIn("every day", W.parse_words("at 7").assumed)
        self.assertEqual(W.parse_words("weekdays at 07:05").assumed, ())


class ModelTest(unittest.TestCase):
    def test_the_models_answer_is_held_to_the_shape(self):
        settings = P.ModelSettings("http://gateway.test/v1/chat/completions", "gpt-test", "/key")
        key = lambda _path: b"k" * 40  # noqa: E731

        def reply(content):
            return lambda _request: json.dumps({"choices": [{"message": {"content": content}}]}).encode()

        self.assertEqual(P.ask_model(settings, "x", key, reply('{"days": "weekdays", "times": ["07:05"]}')), {"days": "weekdays", "times": ["07:05"]})
        self.assertIsNone(P.ask_model(settings, "x", key, reply("I think every day")))
        self.assertIsNone(P.ask_model(settings, "x", lambda _p: None, reply("{}")))

        def broken(_request):
            raise OSError("no route")
        self.assertIsNone(P.ask_model(settings, "x", key, broken))

    def test_parse_config(self):
        with tempfile.TemporaryDirectory() as d:
            base = {"tenants": {"example-co": {}}, "writers": {}}
            cfg = S.parse_config(json.dumps({**base, "parse_model": {"url": "http://gateway.test:4000/v1/chat/completions", "model": "gpt-6.2-sol",
                                                                     "key_file": f"{d}/key"}}))
            self.assertEqual(cfg.parse_model.model, "gpt-6.2-sol")
            self.assertIsNone(S.parse_config(json.dumps(base)).parse_model)
            with self.assertRaises(S.ConfigError):
                S.parse_config(json.dumps({**base, "parse_model": {"url": "ftp://x", "model": "m", "key_file": f"{d}/key"}}))

    def test_routes(self):
        self.assertEqual(S._route_method(["schedules", "preview"]), "POST")
        self.assertEqual(S._route_method(["schedules", "parse"]), "POST")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class PreviewTest(StatsCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        reg = cls.now - timedelta(days=3)
        events = [catalog("founders-brief", "daily 07:35", PT, reg, title="Founders' brief"),
                  catalog("mission-control", "daily 07:05,13:05", PT, reg, title="Mission Control"),
                  catalog("shift-doctor", "hourly :20", PT, reg, kind="doctor", title="Shift doctor")]
        headers = {"authorization": f"Bearer {cls.tokens['writer_broker']}", "session-tenant": "example-co"}
        status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.1", json.dumps({"schema": 1, "events": events}).encode())
        assert status == 200 and all(r["status"] == "appended" for r in answer["receipts"]), answer

    def call(self, what, body, token=None):
        answer = self.reader.handle("POST", f"/v1/schedules/{what}", {"authorization": f"Bearer {token or KEYS.token()}"}, "192.0.2.2",
                                    json.dumps(body).encode())
        return answer[0], answer[1]

    def test_a_clean_change(self):
        status, answer = self.call("preview", {"company": "example-co", "job": "mission-control", "tz": PT,
                                               "when": {"days": "weekdays", "times": ["07:05", "12:05", "17:05"]}})
        self.assertEqual(status, 200, answer)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["when"]["file"], "weekdays 07:05,12:05,17:05")
        self.assertEqual(answer["when"]["words"], "Every weekday at 7:05 AM, 12:05 PM and 5:05 PM")
        self.assertEqual(len(answer["next"]), 5)
        self.assertEqual(answer["change"], {"before": 14.0, "after": 15.0, "words": "15 runs a week instead of 14"})

    def test_a_shared_minute_and_the_hour(self):
        status, answer = self.call("preview", {"company": "example-co", "job": "mission-control", "when": {"days": "daily", "times": ["07:35", "13:00"]}})
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["clashes"], [{"id": "founders-brief", "title": "Founders' brief", "at": "07:35"}])
        self.assertEqual(answer["on_the_hour"], ["13:00"])
        (better,) = answer["suggest"]
        self.assertEqual(better["structured"]["times"], ["07:40", "13:05"])
        # The hourly doctor's minute, past every hour.
        status, answer = self.call("preview", {"company": "example-co", "when": {"days": "daily", "times": ["09:20"]}})
        self.assertEqual([c["id"] for c in answer["clashes"]], ["shift-doctor"])

    def test_what_the_engine_refuses(self):
        status, answer = self.call("preview", {"company": "example-co", "job": "mission-control", "when": {"hourly": 25}})
        self.assertEqual(answer["problems"], ["Only a doctor runs every hour."])
        status, answer = self.call("preview", {"company": "example-co", "job": "shift-doctor", "when": {"hourly": 25}})
        self.assertTrue(answer["ok"], answer)
        status, answer = self.call("preview", {"company": "example-co", "when": {"days": "daily", "times": ["07:05", "07:45"]}})
        self.assertEqual(answer["problems"], ["Times must be at least an hour apart."])
        status, answer = self.call("preview", {"company": "example-co", "when": {"days": "someday", "times": ["07:05"]}})
        self.assertEqual((status, answer["error"]["message"]), (400, "days are daily, weekdays, weekends or a list of mon to sun"))

    def test_the_words_box(self):
        status, answer = self.call("parse", {"company": "example-co", "text": "every weekday at 7 and again after lunch", "tz": PT})
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["understood"], answer["by"], answer["when"]["file"]), (True, "rules", "weekdays 07:00,13:00"))
        self.assertEqual(answer["said"], "Every weekday at 7:00 AM and 1:00 PM")
        status, answer = self.call("parse", {"company": "example-co", "text": "twice a day"})
        self.assertEqual(answer, {"schema": 1, "understood": False, "ask": "At which times? For example \"at 7 AM, 1 PM and 6 PM\"."})

    def test_only_a_member_of_the_company(self):
        self.assertEqual(self.call("preview", {"company": "example-co", "when": {"days": "daily", "times": ["07:05"]}},
                                   token=KEYS.token(sub=MEMBER))[0], 200)
        self.assertEqual(self.call("preview", {"company": "example-co", "when": {"days": "daily", "times": ["07:05"]}},
                                   token=KEYS.token(sub=OUTSIDER))[0], 404)
        self.assertEqual(self.call("parse", {"company": "no-such-co", "text": "at 7"})[0], 404)
        self.assertEqual(self.call("parse", {"company": "example-co", "text": "at 7", "extra": 1})[0], 400)
        self.assertEqual(self.reader.handle("GET", "/v1/schedules/preview", {"authorization": f"Bearer {KEYS.token()}"}, "192.0.2.2")[0], 405)


if __name__ == "__main__":
    unittest.main()
