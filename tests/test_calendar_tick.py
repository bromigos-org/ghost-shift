"""The business's own calendar for the session store (scripts/agentlib/
calendarfeed.py; docs/sessions.md, "The business's calendar"): the account
broker's shareable events, every tick, as one `calendar.synced` event the
store itself accepts (sessions/sessions.py `check_event`, imported here). A
business without Google sends nothing; a connection that needs signing in
again is a warning. Made-up names; the broker is a stand-in."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import session_tick  # noqa: E402
from agentlib import calendarfeed  # noqa: E402

_spec = importlib.util.spec_from_file_location("store", os.path.join(ROOT, "sessions", "sessions.py"))
store = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("store", store)
_spec.loader.exec_module(store)

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)
ANSWER = {"schema": 1, "time_zone": "America/Los_Angeles", "events": [
    {"id": "evtweekly01", "start": "2026-12-01T13:00:00-08:00", "end": "2026-12-01T14:00:00-08:00", "all_day": False, "title": "Founders call", "kind": "call"},
    {"id": "evtoffsite1", "start": "2026-12-05", "end": "2026-12-06", "all_day": True, "title": "Offsite", "kind": "event"},
    {"id": "bad id!", "start": "2026-12-01T13:00:00Z", "end": "2026-12-01T14:00:00Z", "title": "x", "kind": "call"},
    {"id": "evtbackward", "start": "2026-12-01T14:00:00Z", "end": "2026-12-01T13:00:00Z", "title": "x", "kind": "call"},
]}


def relay():
    config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
    return config.tenants["acme"], config.writers[0]


class CalendarFeed(unittest.TestCase):
    def test_one_event_the_store_takes(self):
        (event,) = calendarfeed.events_of("acme", ANSWER, "20261130T150000Z-42", NOW)
        tenant, writer = relay()
        store.check_event(event, tenant, writer)
        self.assertEqual(event["source"], {"adapter": "calendar", "key": "calendar/google/20261130T150000Z-42"})
        events = event["payload"]["events"]
        self.assertEqual([(e["id"], e["start"], e["kind"]) for e in events],
                         [("evtweekly01", "2026-12-01T21:00:00Z", "call"), ("evtoffsite1", "2026-12-05T08:00:00Z", "meeting")],
                         "times in UTC; an all-day event at midnight in the business's time zone; anything malformed left out")
        self.assertEqual(store.calendar_feed.check_payload(event["type"], event["payload"], event["session"]["anchor"], event["source"]["key"]), "")

    def test_an_answer_of_another_shape_sends_nothing(self):
        for bad in (None, {}, {"schema": 2, "events": []}, {"schema": 1, "events": "x"}):
            self.assertEqual(calendarfeed.events_of("acme", bad, "w", NOW), [])

    def test_a_business_without_google_sends_nothing_and_a_refusal_is_a_warning(self):
        warnings = []
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", return_value=(404, {})):
            self.assertEqual(session_tick.calendar_events("http://broker:8080", "acme", NOW, warnings), [])
        self.assertEqual(warnings, [])
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", return_value=(502, {"error": "google", "reason": "consent_needed"})):
            self.assertEqual(session_tick.calendar_events("http://broker:8080", "acme", NOW, warnings), [])
        self.assertEqual(warnings, ["the business's calendar was not sent this tick: the Google connection needs signing in again"])
        seen = []

        def answer(request, max_bytes, timeout):
            seen.append((request.full_url, json.loads(request.data)))
            return 200, ANSWER

        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer):
            (event,) = session_tick.calendar_events("http://broker:8080", "acme", NOW, warnings)
        self.assertEqual(seen, [("http://broker:8080/v1/google/calendar", {"schema": 1, "days": session_tick.CALENDAR_DAYS})])
        self.assertEqual(event["type"], "calendar.synced")


if __name__ == "__main__":
    unittest.main()
