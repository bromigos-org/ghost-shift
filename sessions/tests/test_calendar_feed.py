"""The business's own calendar (docs/sessions.md, "The business's calendar"):
the events of the Google calendars a business marked shareable, as time,
title and `call` or `meeting`, on the calendar and the Command Center's
upcoming list. Never an attendee, a description or a link: the payload has
no field for them.

Like the other store tests: the first part needs only the store's
dependencies, the second a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import calendar_feed  # noqa: E402
import test_overview as V  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, DatabaseCase  # noqa: E402

UTC = timezone.utc


def at(hours: float) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


_PASSES = iter(range(1, 10_000))


def synced(events, pass_=None) -> dict:
    """A `calendar.synced` event, as the tick's session step sends it: each
    pass its own word, as each tick's is."""
    pass_ = pass_ or f"20261130T150000Z-{next(_PASSES)}"
    return {"type": "calendar.synced", "session": {"anchor": "calendar:google", "kind": "calendar", "title": "Calendar", "origin": "calendar"},
            "occurred_at": V.iso(datetime.now(UTC)), "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "calendar", "key": f"calendar/google/{pass_}"}, "class": "index",
            "payload": {"pass": pass_, "timezone": "America/Los_Angeles", "events": events}}


def call(event_id="evtweekly01", hours=3, title="Founders call", kind="call") -> dict:
    return {"id": event_id, "start": at(hours), "end": at(hours + 1), "all_day": False, "title": title, "kind": kind}


class CalendarCheckTest(unittest.TestCase):
    def setUp(self):
        self.tenant = S.Tenant("bromigos", ids.tenant_id("bromigos"), (), dict(S.DEFAULT_RETENTION))
        self.relay = S.Writer("broker", "relay", "/w", ("bromigos",))

    def refused(self, raw, writer=None) -> str:
        with self.assertRaises(S.Invalid) as caught:
            S.check_event(raw, self.tenant, writer or self.relay)
        return caught.exception.reason

    def test_accepted_and_refused(self):
        found = S.check_event(synced([call()]), self.tenant, self.relay)
        self.assertEqual((found.kind, found.anchor), ("calendar", "calendar:google"))
        raw = synced([dict(call(), attendees=["a@example.com"])])
        self.assertIn("key_not_allowed", self.refused(raw), "no attendee, description or link has a field")
        raw = synced([dict(call(), description="private words")])
        self.assertIn("key_not_allowed", self.refused(raw))
        raw = synced([dict(call(), kind="party")])
        self.assertIn("not_known", self.refused(raw))
        raw = synced([call(), call()])
        self.assertEqual(calendar_feed.check_payload(raw["type"], raw["payload"], "calendar:google", raw["source"]["key"]), "calendar_event_twice",
                         "checked when the batch is taken")
        late = synced([dict(call(), end=at(1))])
        self.assertEqual(calendar_feed.check_payload(late["type"], late["payload"], "calendar:google", late["source"]["key"]), "calendar_event_not_valid")
        raw = synced([call()])
        raw["session"]["anchor"], raw["session"]["kind"] = "github:1#7", "fleet_task"
        self.assertEqual(self.refused(raw), "calendar_events_need_the_calendar_adapter")
        raw = synced([call()])
        raw["source"]["key"] = "calendar/google/../x"
        self.assertEqual(self.refused(raw), "source_not_for_this_writer")
        ghost = S.Writer("broker_ghosts", "ghost", "/w", ("bromigos",))
        self.assertEqual(self.refused(synced([call()]), ghost), "type_not_for_this_writer", "the tick's relay only")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class CalendarTest(DatabaseCase):
    def receipts(self, events, tenant="bromigos"):
        status, answer = self.post(events, tenant=tenant)
        self.assertEqual(status, 200, answer)
        return answer["receipts"]

    def calendar(self):
        start, end = datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC) + timedelta(days=7)
        status, cal = self.get(f"/v1/calendar?from={V.iso(start)}&to={V.iso(end)}&companies=bromigos")
        self.assertEqual(status, 200, cal)
        return [i for i in cal["items"] if i["kind"] in ("call", "meeting")]

    def test_the_founders_call_on_the_calendar_and_the_command_center(self):
        first = [call(), call("evtlunch001", 27, "Lunch with the team", "meeting")]
        self.assertEqual([r["status"] for r in self.receipts([synced(first)])], ["appended"])
        items = self.calendar()
        self.assertEqual([(i["kind"], i["title"]) for i in items], [("call", "Founders call"), ("meeting", "Lunch with the team")])
        self.assertEqual(items[0]["company"], "bromigos")
        upcoming = self.get("/v1/command?companies=bromigos")[1]["upcoming"]
        self.assertIn(("call", "Founders call"), [(u["kind"], u["title"]) for u in upcoming])
        # The same list again, from the next tick: not written again.
        self.assertEqual([r["status"] for r in self.receipts([synced(first)])], ["unchanged"])
        # The call moved: the new list stands, and a cancelled event is gone.
        moved = [call(hours=5)]
        self.assertEqual([r["status"] for r in self.receipts([synced(moved)])], ["appended"])
        self.assertEqual([i["title"] for i in self.calendar()], ["Founders call"])
        # Back to the first list: written again (the pass is new), and shown.
        self.assertEqual([r["status"] for r in self.receipts([synced(first)])], ["appended"])
        self.assertEqual(len(self.calendar()), 2)

    def test_another_company_never_sees_it(self):
        self.receipts([synced([call()])])
        start, end = datetime.now(UTC) - timedelta(hours=1), datetime.now(UTC) + timedelta(days=7)
        status, cal = self.get(f"/v1/calendar?from={V.iso(start)}&to={V.iso(end)}&companies=example-co")
        self.assertTrue(status != 200 or not [i for i in cal["items"] if i["kind"] in ("call", "meeting")])


if __name__ == "__main__":
    unittest.main()
