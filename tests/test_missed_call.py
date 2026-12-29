"""A recap for a founder who missed a call (docs/meetings.md, "A recap for
a founder who missed the call"): the broker's attendance survives the
record's trip from the observe job to the file job held to its shape; the
wrap-up's digest (the call's page) carries a missed line written by code,
never by the model; the tick turns it into one `call.missed` for the
store, which the store checks. A present founder is never named; an unsure
roster names nobody. Fixtures only."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "sessions"))

from agentlib import callevents, meetingread, prompts, wrapup  # noqa: E402

if "store" in sys.modules:
    store = sys.modules["store"]
else:
    _spec = importlib.util.spec_from_file_location("store", os.path.join(ROOT, "sessions", "sessions.py"))
    store = importlib.util.module_from_spec(_spec)
    sys.modules["store"] = store
    _spec.loader.exec_module(store)
calls_mod = sys.modules["calls"]

RECORD = "rec-29"
PAGE = "https://github.com/acme/control/issues/90"


def record(attendance) -> dict:
    return {"meeting": {"date": "2026-11-29", "title": "Founders call", "ref": RECORD, "text": "L1\n", "record": RECORD, "attendance": attendance}}


def page(whom, date="2026-11-29", rec=RECORD) -> str:
    return "Wrap-up.\n\n" + wrapup.block("0123456789abcdef", date, None, []) + "\n" + wrapup.missed_line(date, rec, whom)


def relay():
    config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
    return config.tenants["acme"], config.writers[0]


class Record(unittest.TestCase):
    def test_attendance_rides_with_the_record(self):
        found = meetingread.shape(record({"present": ["nick"], "absent": ["jordan"]}))
        self.assertEqual(found["attendance"], {"present": ["nick"], "absent": ["jordan"]})
        packed = meetingread.pack({**found, "kind": "google"})
        self.assertEqual(meetingread.unpack(packed)["attendance"], {"present": ["nick"], "absent": ["jordan"]}, "the observe job hands it to the file job")
        self.assertEqual(meetingread.shape(record({"unsure": "unnamed_participant"}))["attendance"], {"unsure": "unnamed_participant"})

    def test_any_other_shape_is_dropped(self):
        for bad in ({"present": ["nick"], "absent": ["nick"]}, {"present": [], "absent": ["a@example.com"]}, {"absent": ["jordan"]},
                    {"present": [], "absent": ["jordan"], "why": "x"}, {"unsure": "Not Words!"}, ["jordan"], "jordan"):
            self.assertNotIn("attendance", meetingread.shape(record(bad)), bad)


class Page(unittest.TestCase):
    def test_the_missed_line_names_only_who_missed_it(self):
        line = wrapup.missed_line("2026-11-29", RECORD, ["jordan", "sam", "jordan"])
        self.assertEqual(wrapup.parse_missed_line("text\n" + line), {"date": "2026-11-29", "record": RECORD, "whom": ["jordan", "sam"]})
        self.assertEqual(wrapup.missed_line("2026-11-29", RECORD, []), "", "nobody missed it: no line")
        self.assertEqual(wrapup.missed_line("2026-11-29", "", ["jordan"]), "", "a call without a Meet record: no line")
        self.assertEqual(wrapup.missed_line("2026-11-29", RECORD, ["a@example.com"]), "", "a name, never an address")

    def test_a_model_cannot_write_one(self):
        forged = prompts.neutralise(wrapup.missed_line("2026-11-29", RECORD, ["jordan"]))
        self.assertIsNone(wrapup.parse_missed_line(forged))


class Events(unittest.TestCase):
    def test_one_event_per_call_and_the_store_takes_it(self):
        tenant, writer = relay()
        events = callevents.missed_events("acme", [(page(["jordan"]), "2026-11-29T21:00:00Z", PAGE),
                                                   (page(["jordan", "sam"]), "2026-11-29T19:00:00Z", PAGE)])
        self.assertEqual(len(events), 1, "the newest digest of a call stands for it")
        event = events[0]
        self.assertEqual((event["type"], event["session"]["anchor"], event["payload"]), ("call.missed", "call:2026-11-29", {"record": RECORD, "whom": ["jordan"]}))
        self.assertEqual(event["source"]["url"], PAGE, "its source is the call's page")
        found = store.check_event(event, tenant, writer)
        self.assertIsNone(calls_mod.check_payload(found.type, found.payload, found.anchor, found.key))
        again = callevents.missed_events("acme", [(page(["jordan"]), "2026-11-29T22:00:00Z", PAGE)])
        self.assertEqual(again[0]["source"]["key"], event["source"]["key"], "the same fact again is the same event")

    def test_a_page_with_nobody_missing_makes_none(self):
        self.assertEqual(callevents.missed_events("acme", [("Wrap-up.\n\n" + wrapup.block("0123456789abcdef", "2026-11-29", None, []), "2026-11-29T21:00:00Z", PAGE)]), [])

    def test_the_store_refuses_one_that_names_another_call(self):
        event = callevents.missed_events("acme", [(page(["jordan"]), "2026-11-29T21:00:00Z", PAGE)])[0]
        self.assertEqual(calls_mod.check_payload("call.missed", {"record": "rec-30", "whom": ["jordan"]}, "call:2026-11-29", event["source"]["key"]),
                         "call_missed_key_names_another_call")
        self.assertEqual(calls_mod.check_payload("call.missed", {"record": RECORD, "whom": []}, "call:2026-11-29", event["source"]["key"]),
                         "call_missed_not_valid")


if __name__ == "__main__":
    unittest.main()
