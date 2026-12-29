"""A job's written document on the real store (docs/pages.md, "A written
document"): the body a job's run sends for a page file with
`layout: "document"` and live numbers in its fixed words
(scripts/agentlib/pagefile.py `check`, `save_body`) is saved by a ghost on the
writers' port (`POST /v1/ghost/page`, as the broker passes it on) and read back
(`POST /v1/ghost/page/live`, `{"page": <its id>}`): the note's reading carries
each `{{id}}` under that number widget's own id, with its reading. The route
refuses any other verb, and the live read any other body. This is the real
thing the stand-in of tests/test_job_document_page.py answers for. Needs a
Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_pages as TP  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import pagefile  # noqa: E402
from test_sessions import DSN, fleet_event  # noqa: E402

FILE = {
    "schema": 1, "title": "The week as a document", "about": "The week in sentences, each figure read live",
    "topics": ["week"], "pinned": True, "time_zone": "America/Los_Angeles", "layout": "document", "generated_note": False,
    "widgets": [
        {"id": "note", "kind": "note", "title": "The week", "hint": "Written by a ghost; every figure in it is read live",
         "options": {"text": "Yesterday **{{merged}}** people signed up, and {{waiting}} on the first day of the month."}},
        {"id": "merged", "kind": "number", "title": "Signups yesterday", "size": "compact",
         "hint": "Signups on the last day of the week. Empty when the admin system has not been read yet.",
         "source": {"name": "admin.signups", "params": {"days": 7}}, "map": {"value": "days.1.signups"}},
        {"id": "waiting", "kind": "number", "title": "Signups on the first day", "size": "compact",
         "hint": "Signups on the first day of the month. Empty when the admin system has not been read yet.",
         "source": {"name": "admin.signups", "params": {"days": 30}}, "map": {"value": "days.0.signups"}},
    ],
}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class JobDocumentOnTheStore(T.DatabaseCase):
    send, writer_call, readings = TP.PagesTest.send, TP.PagesTest.writer_call, TP.PagesTest.readings
    anchor = "github:42#9311"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.desk_anchor = cls.anchor
        status, answer = cls.post(cls, [fleet_event(key="9311/1", anchor=cls.anchor)])
        assert status == 200, answer

    def body(self, file: dict = FILE) -> dict:
        page = pagefile.check(json.loads(json.dumps(file)), "week-doc")
        # What the broker passes on: the run's body, and who made it, said by the broker (broker.py `pages`).
        return {**pagefile.save_body(page, "week-doc", "The model's answer, never sent.", "week-doc-77-1", "this run"), "by": "ghost"}

    def raw(self, method: str, path: str, body: dict) -> int:
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos",
                   "session-anchor": self.anchor, "session-run": "77.1", "session-as": "ghost"}
        return self.writer.handle(method, path, headers, "192.0.2.5", json.dumps(body).encode())[0]

    def test_the_documents_live_numbers_are_read_back_under_their_widget_ids(self):
        # The broker's readings of the two sources, as it posts them (POST /v1/pages/readings): distinct values,
        # so each live number can only be right under its own widget's id.
        stamp = datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
        status, taken = self.readings([
            {"source": "admin.signups", "params": {"days": 7}, "state": "ok", "as_of": stamp,
             "data": {"days": [{"date": "2026-12-21", "signups": 4}, {"date": "2026-12-22", "signups": 7}]}},
            {"source": "admin.signups", "params": {"days": 30}, "state": "ok", "as_of": stamp,
             "data": {"days": [{"date": "2026-11-23", "signups": 12}]}}], registry=TP.REGISTRY)
        self.assertEqual(status, 200, taken)
        status, made = self.writer_call("/v1/ghost/page", self.body(), anchor=self.anchor, run="77.1", as_="ghost")
        self.assertEqual(status, 200, made)
        pid = made["page_id"]
        self.assertRegex(pid, P.PAGE_ID_RE)
        status, live = self.writer_call("/v1/ghost/page/live", {"page": pid}, anchor=self.anchor, run="77.1", as_="ghost")
        self.assertEqual(status, 200, live)
        self.assertEqual(live["layout"], "document")
        self.assertEqual([w["id"] for w in live["widgets"]], ["note", "merged", "waiting"])
        by = {w["id"]: w for w in live["widgets"]}
        self.assertEqual(by["note"]["options"]["text"], FILE["widgets"][0]["options"]["text"])
        inline = by["note"]["reading"]["data"]["inline"]
        self.assertEqual(list(inline), ["merged", "waiting"])
        self.assertEqual({name: (inline[name]["value"], inline[name]["state"]) for name in inline}, {"merged": (7, "ok"), "waiting": (12, "ok")})
        for name in ("merged", "waiting"):
            self.assertEqual((by[name]["reading"]["state"], by[name]["reading"]["data"]["value"]), ("ok", inline[name]["value"]))
            self.assertEqual((inline[name]["title"], inline[name]["source"]), (by[name]["title"], "admin.signups"))

    def test_the_routes_refuse_another_verb_and_another_body(self):
        self.assertEqual(self.raw("GET", "/v1/ghost/page", {}), 405)
        status, made = self.writer_call("/v1/ghost/page", {**self.body(), "key": "week-doc-77-2"}, anchor=self.anchor, run="77.1", as_="ghost")
        self.assertEqual(status, 200, made)
        self.assertEqual(self.raw("POST", "/v1/ghost/page/live", {"page": made["page_id"], "extra": 1}), 400)
        self.assertEqual(self.raw("POST", "/v1/ghost/page/live", {"page": "pg_" + "z" * 26}), 404)
        # Who made it must be the broker's word: a body saying VECTOR from a ghost's grant is refused.
        self.assertEqual(self.writer_call("/v1/ghost/page", {**self.body(), "by": "vector", "key": "week-doc-77-3"},
                                          anchor=self.anchor, run="77.1", as_="ghost")[0], 403)

    def test_a_document_naming_no_number_is_refused_by_the_store_as_by_the_file_check(self):
        body = self.body()
        body["widgets"][0] = {**body["widgets"][0], "options": {"text": "Of those, {{stuck}} are stuck."}}
        status, refused = self.writer_call("/v1/ghost/page", {**body, "key": "week-doc-77-4"}, anchor=self.anchor, run="77.1", as_="ghost")
        self.assertEqual((status, refused["error"]["message"]), (400, "widget_note_inline_stuck_is_no_number_on_the_page"), refused)


if __name__ == "__main__":
    unittest.main()
