"""A job's written document with live numbers (docs/pages.md, "A written
document"): a page file with `layout: "document"` whose fixed
note says `{{id}}` for number widgets in the file, sent by the job's run
(scripts/schedule.py `write_page`) and read back (`read_back`).

The broker's stand-in answers as the broker and the store do, and refuses what
they refuse:
- a route or verb the broker does not serve: `SessionPort.ROUTES` is read from
  broker/broker.py itself, and an unknown path is its NOT_FOUND, a wrong verb its
  NOT_ALLOWED;
- a body that says who made it (broker.py `pages`: 400, who made it is the
  broker's to say); the broker then names `by: ghost` for a ghost's grant;
- a save the store's own check refuses (sessions/pages.py `check_save`, loaded
  from the file), answered as the store's writer port does (sessions/sessions.py
  `_pages`, `/v1/ghost/page`: 400 `{"error": {"code": "bad_request", "message": <reason>}}`);
- a live read whose body is anything but `{"page": <page id>}` (400, as
  sessions/sessions.py `/v1/ghost/page/live`), and a page it never saved (404).
The same save and live read against the real store, on Postgres, are held in
sessions/tests/test_job_document_page.py.

No schedule file is used: the job is the few fields `write_page` reads."""
import json
import os
import shutil
import sys
import types
import unittest
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import pagefile

from test_pagefile import ROOT, STORE_KEEPS, store_pages, store_screen

sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "broker"))
import broker  # noqa: E402
import schedule as schedule_script  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401

STORE = store_pages()
ROUTES = broker.SessionPort.ROUTES
JOB = types.SimpleNamespace(id="week-doc", name="The week as a document", page_audience="members")
GRANT = {"grant": "S" * 43, "url": "http://127.0.0.1:1"}
PAGE_ID = "pg_" + "a" * 26

PAGE = {
    "schema": 1, "title": "The week as a document", "about": "The week in sentences, each figure read live",
    "topics": ["week"], "pinned": True, "time_zone": "America/Los_Angeles", "layout": "document", "generated_note": False,
    "widgets": [
        {"id": "note", "kind": "note", "title": "The week", "hint": "Written by a ghost; every figure in it is read live",
         "options": {"text": "We merged **{{merged}}** pull requests, *{{opened}}* are open, and {{waiting}} wait on a founder."}},
        {"id": "merged", "kind": "number", "title": "Merged this week", "size": "compact",
         "hint": "Pull requests merged in 7 days. Empty when the store has not read pull requests yet.",
         "source": {"name": "store.prs", "params": {"days": 7}}, "map": {"value": "merged"}},
        {"id": "opened", "kind": "number", "title": "Open now", "size": "compact",
         "hint": "Pull requests open now. Empty when the store has not read pull requests yet.",
         "source": {"name": "store.prs", "params": {"days": 7}}, "map": {"value": "open"}},
        {"id": "waiting", "kind": "number", "title": "Waiting on a founder", "size": "compact",
         "hint": "Decisions only a founder makes. Empty when the store has not counted them yet.",
         "source": {"name": "store.stats", "params": {"days": 7}}, "map": {"select": "waiting_on_you", "value": "count"}},
    ],
}
NUMBER_IDS = ["merged", "opened", "waiting"]


class Broker:
    """The broker's page routes for a ghost's grant, in front of the store."""

    def __init__(self):
        self.calls = []
        self.saved = {}

    def __call__(self, grant, method, path, body, sleep=None):
        self.calls.append((method, path))
        if path not in ROUTES:
            return broker.NOT_FOUND
        if method != ROUTES[path]:
            return broker.NOT_ALLOWED
        if path == "/v1/session/page":
            if not isinstance(body, dict) or "by" in body:
                return 400, {"error": "bad_request", "reason": "a JSON object; who made it is the broker's to say"}
            try:
                save = STORE.check_save({**body, "by": "ghost"}, store_screen().Screen(STORE_KEEPS), writer=True)
            except STORE.Invalid as invalid:
                return 400, {"error": {"code": "bad_request", "message": invalid.reason}}
            self.saved[PAGE_ID] = save
            return 200, {"status": "saved", "version": 1, "page_id": PAGE_ID}
        if path == "/v1/session/page/live":
            if not isinstance(body, dict) or set(body) != {"page"} or not isinstance(body["page"], str) or not STORE.PAGE_ID_RE.fullmatch(body["page"]):
                return 400, {"error": {"code": "bad_request", "message": "bad request"}}
            save = self.saved.get(body["page"])
            if save is None:
                return 404, {"error": {"code": "not_found", "message": "not found"}}
            # A source not read yet is `waiting` (sessions/pages.py live); the note carries its numbers' readings.
            widgets = [{"id": w["id"], "kind": w["kind"], "title": w.get("title"), "source": w.get("source"), "options": w.get("options"),
                        "reading": {"state": "waiting" if w.get("source") else "ok", "data": None}}
                       for w in save["declaration"]["widgets"]]
            return 200, {"schema": 1, "layout": save["declaration"]["layout"], "widgets": widgets}
        return broker.NOT_FOUND


class StandIn(unittest.TestCase):
    """The stand-in refuses what the broker refuses."""

    def test_it_serves_only_the_brokers_page_routes_and_verbs(self):
        fake = Broker()
        self.assertEqual((ROUTES["/v1/session/page"], ROUTES["/v1/session/page/live"]), ("POST", "POST"))
        self.assertEqual(fake(GRANT, "GET", "/v1/session/page", {})[0], 405)
        self.assertEqual(fake(GRANT, "PUT", "/v1/session/page/live", {"page": PAGE_ID})[0], 405)
        self.assertEqual(fake(GRANT, "POST", "/v1/ghost/page", {})[0], 404)
        self.assertEqual(fake(GRANT, "POST", "/v1/session/page/save", {})[0], 404)
        self.assertEqual(fake(GRANT, "POST", "/v1/session/page", {"by": "vector"})[0], 400)
        self.assertEqual(fake(GRANT, "POST", "/v1/session/page/live", {"page": PAGE_ID})[0], 404)
        self.assertEqual(fake(GRANT, "POST", "/v1/session/page/live", {"page": PAGE_ID, "keep": {}})[0], 400)


class JobDocument(unittest.TestCase):
    def tree(self, page: dict) -> str:
        root = mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "pages"))
        with open(os.path.join(root, "pages", f"{JOB.id}.json"), "w", encoding="utf-8") as handle:
            json.dump(page, handle)
        return root

    def run_job(self, page: dict, answer: str = "Read: overnight.") -> tuple[dict, Broker]:
        fake = Broker()
        with mock.patch("ghosts_mcp.with_retries", fake):
            record = schedule_script.write_page(JOB, answer, GRANT, root=self.tree(page), run="7-1")
        return record, fake

    def test_the_run_saves_the_document_on_the_page_route_and_reads_it_back(self):
        record, fake = self.run_job(PAGE)
        self.assertTrue(record["written"], record["why"])
        self.assertEqual(fake.calls, [("POST", "/v1/session/page"), ("POST", "/v1/session/page/live")])
        declaration = fake.saved[PAGE_ID]["declaration"]
        self.assertEqual(declaration["layout"], "document")
        self.assertEqual([w["id"] for w in declaration["widgets"]], ["note", *NUMBER_IDS])
        note = declaration["widgets"][0]
        # The words the file fixed, whatever the model answered, naming the number widgets by their ids.
        self.assertEqual(note["options"]["text"], PAGE["widgets"][0]["options"]["text"])
        self.assertEqual(STORE.INLINE_RE.findall(note["options"]["text"]), NUMBER_IDS)
        self.assertEqual(record["read_back"], {"widgets": 4, "sent": 4, "states": {"ok": 1, "waiting": 3}})

    def test_a_file_naming_no_number_is_refused_before_anything_is_sent(self):
        for name in ("stuck", "note"):
            with self.subTest(name=name):
                page = json.loads(json.dumps(PAGE))
                page["widgets"][0]["options"]["text"] = "Of those, {{" + name + "}} are stuck; {{merged}} merged."
                record, fake = self.run_job(page)
                self.assertFalse(record["written"])
                self.assertIn("page file is wrong", record["why"])
                self.assertIn("{{" + name + "}}", record["why"])
                self.assertEqual(fake.calls, [])

    def test_a_models_note_naming_no_number_costs_the_version(self):
        # The note left to the model: the store refuses its wrong name, and the run says why.
        page = json.loads(json.dumps(PAGE))
        page.pop("generated_note")
        page["widgets"][0].pop("options")
        record, fake = self.run_job(page, "Read: overnight.\n\n## For the page\nOf the {{merged}} merged, {{stuck}} are stuck.")
        self.assertFalse(record["written"])
        self.assertIn("broker answered 400: widget_note_inline_stuck_is_no_number_on_the_page", record["why"])
        self.assertEqual(fake.calls, [("POST", "/v1/session/page")])
        self.assertEqual(fake.saved, {})


if __name__ == "__main__":
    unittest.main()
