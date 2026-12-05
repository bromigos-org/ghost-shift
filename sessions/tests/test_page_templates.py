"""Page templates (docs/pages.md, "Templates"; EXAMPLE-954): a page a company
keeps as the starting point for a line of work or a call series (migration
070), listed by line or series with the reader's own access, and a page made
from one as a fork of it. The shape tests need no database; the rest needs a
Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, VIEWER  # noqa: E402

SEND = ("openid", "lab:read", "ghosts:send")
WIDGETS = [{"id": "agenda", "kind": "checklist", "title": "Agenda", "options": {"items": [{"text": "Decisions needed", "done": False}]}},
           {"id": "notes", "kind": "note", "title": "Notes", "options": {"text": "What we decided."}}]


class Shape(unittest.TestCase):
    def test_what_a_page_may_be_the_template_for(self):
        self.assertEqual(P.check_template_for({"line": "6f1c2a9e-8b7d-4c5f-9e3a-2b1c0d9e8f7a"}), {"line": "6f1c2a9e-8b7d-4c5f-9e3a-2b1c0d9e8f7a"})
        self.assertEqual(P.check_template_for({"series": "founders-weekly"}), {"series": "founders-weekly"})
        self.assertIsNone(P.check_template_for(None))
        for bad in ({"line": "x", "series": "y"}, {"series": "Founders Weekly"}, {"page": "x"}, "founders-weekly"):
            with self.assertRaises(P.Invalid):
                P.check_template_for(bad)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Templates(T.DatabaseCase):
    def save(self, body, sub=None):
        token = KEYS.token(sub=sub, scp=SEND) if sub else KEYS.token(scp=SEND)
        answer = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())
        return answer[0], answer[1]

    def listed(self, query="", sub=None):
        token = KEYS.token(sub=sub) if sub else KEYS.token()
        answer = self.reader.handle("GET", f"/v1/t/bromigos/pages/templates{query}", {"authorization": f"Bearer {token}"}, "192.0.2.4", b"")
        return answer[0], answer[1]

    def test_a_series_template_and_a_page_made_from_it(self):
        status, kept = self.save({"schema": 1, "key": "a1" * 16, "name": "weekly-agenda", "title": "Weekly call", "widgets": WIDGETS,
                                  "template_for": {"series": "founders-weekly"}})
        self.assertEqual(status, 200, kept)
        status, other = self.save({"schema": 1, "key": "a2" * 16, "name": "desktop-line", "title": "Desktop line", "widgets": WIDGETS[1:],
                                   "template_for": {"line": "6f1c2a9e-8b7d-4c5f-9e3a-2b1c0d9e8f7a"}})
        self.assertEqual(status, 200, other)
        status, found = self.listed("?series=founders-weekly")
        self.assertEqual(status, 200, found)
        self.assertEqual([(t["page_id"], t["template_for"]) for t in found["templates"]], [(kept["page_id"], {"series": "founders-weekly"})])
        self.assertEqual(len(self.listed()[1]["templates"]), 2)
        status, viewer = self.listed(sub=VIEWER)
        self.assertTrue(status == 404 or viewer["templates"] == [], "a viewer finds none")
        # This week's page, made from the template: a fork, its own page and no template itself.
        status, made = self.save({"schema": 1, "key": "a3" * 16, "name": "weekly-2026-12-02", "title": "Weekly call, 2 Dec", "widgets": WIDGETS,
                                  "forked_from": kept["page_id"]}, sub=MEMBER)
        self.assertEqual(status, 200, made)
        status, page = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", {"authorization": f"Bearer {KEYS.token()}"},
                                          "192.0.2.4", b"")[:2]
        self.assertIsNone(page["page"]["template_for"], "a page made from a template is no template")
        node = quote(f"page:{made['page_id']}", safe="")
        graph = self.reader.handle("GET", f"/v1/t/bromigos/graph?node={node}", {"authorization": f"Bearer {KEYS.token()}"}, "192.0.2.4", b"")[1]
        self.assertEqual([(o["kind"], o["to"]["ref"]) for o in graph["out"]], [("forked_from", kept["page_id"])])
        # No longer a template: taken off the list, the page stays.
        status, cleared = self.save({"schema": 1, "key": "a4" * 16, "page": kept["page_id"], "base": 1, "title": "Weekly call", "widgets": WIDGETS,
                                     "template_for": None})
        self.assertEqual((status, cleared.get("status")), (200, "saved"), cleared)
        self.assertEqual(self.listed("?series=founders-weekly")[1]["templates"], [])
        self.assertEqual(self.listed("?series=Not%20A%20Series")[0], 400)


if __name__ == "__main__":
    unittest.main()
