"""Searching what pages say (docs/pages.md, "Searching what pages say"):
every word of the query somewhere in a page's own words (titles,
notes, checklists, decision logs, widget titles, written tables), best
first, each with where it says them; the reader's own access; never a
reading's numbers. The shape tests need no database; the rest needs a
Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, VIEWER  # noqa: E402

PLAN = {"title": "Fleet plan", "about": "How the fleet works", "widgets": [
    {"id": "how", "kind": "note", "title": "How it works", "options": {"text": "Events reach the bus through the relay; the tick wakes early."}},
    {"id": "steps", "kind": "checklist", "title": "The steps", "options": {"items": [{"text": "Event relay live for GitHub", "done": False}]}},
    {"id": "log", "kind": "decisions", "title": "Decisions", "options": {"items": [{"what": "Outbound relay only", "why": "No public entry into the lab"}]}},
    {"id": "n", "kind": "number", "title": "Merged", "source": {"name": "store.stats"}, "map": {"value": "x"}}]}


class Shape(unittest.TestCase):
    def test_every_word_somewhere_and_where(self):
        score, hits = P.contents_hits(PLAN, ["relay", "events"])
        self.assertGreater(score, 0)
        self.assertEqual(hits[0]["widget"], "how", "the place that says most words first")
        self.assertIn("relay", hits[0]["text"])
        self.assertEqual(P.contents_hits(PLAN, ["relay", "pricing"]), (0, []), "every word must be on the page")
        self.assertEqual(P.contents_hits(PLAN, ["lab"])[1][0]["title"], "Decisions", "a decision's why")
        self.assertEqual(P.contents_hits(PLAN, ["merged"])[1][0]["widget"], "n", "a widget's title, never its numbers")

    def test_long_words_are_cut_to_a_snippet(self):
        page = {"title": "T", "widgets": [{"id": "a", "kind": "note", "title": "A", "options": {"text": "word " * 100 + "needle " + "word " * 100}}]}
        text = P.contents_hits(page, ["needle"])[1][0]["text"]
        self.assertIn("needle", text)
        self.assertLessEqual(len(text), P.SNIPPET + 2)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Search(T.DatabaseCase):
    def make(self, n, name, title, text, **more):
        body = {"schema": 1, "key": f"{n:032x}", "name": name, "title": title,
                "widgets": [{"id": "how", "kind": "note", "title": "How it works", "options": {"text": text}}], **more}
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
        status, made = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())[:2]
        self.assertEqual(status, 200, made)
        return made["page_id"]

    def find(self, q, sub=None):
        token = KEYS.token(sub=sub) if sub else KEYS.token()
        answer = self.reader.handle("GET", f"/v1/t/bromigos/pages/search?q={q}", {"authorization": f"Bearer {token}"}, "192.0.2.4", b"")
        return answer[0], answer[1]

    def test_people_and_ghosts_find_what_pages_say(self):
        plan = self.make(501, "fleet-plan-s", "Fleet plan", "The event relay wakes the tick early.")
        self.make(502, "pricing-s", "Pricing", "Plans and packs.")
        secret = self.make(503, "owners-s", "Owners only", "The event relay budget.", audience="owners")
        status, found = self.find("relay+event")
        self.assertEqual(status, 200, found)
        self.assertEqual({p["page_id"] for p in found["pages"]}, {plan, secret}, "an owner finds both")
        self.assertIn("relay", found["pages"][0]["hits"][0]["text"])
        status, member = self.find("relay", sub=MEMBER)
        self.assertEqual([p["page_id"] for p in member["pages"]], [plan], "a member never finds an owners' page")
        status, viewer = self.find("relay", sub=VIEWER)
        self.assertTrue(status == 404 or viewer["pages"] == [], "a viewer finds nothing")
        self.assertEqual(self.find("")[0], 400)
        # A ghost, through the writers' port, as the page tools are.
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": "github:42#5011",
                   "session-as": "ghost", "session-run": "5.1"}
        self.post([T.fleet_event(key="5011/1", anchor="github:42#5011")])
        status, ghost = self.writer.handle("POST", "/v1/ghost/pages", headers, "192.0.2.5", json.dumps({"q": "relay", "contents": True}).encode())[:2]
        self.assertEqual(status, 200, ghost)
        self.assertEqual([p["page_id"] for p in ghost["pages"]], [plan], "a ghost: members' pages and those opened to ghosts")
        status, _ = self.writer.handle("POST", "/v1/ghost/pages", headers, "192.0.2.5", json.dumps({"contents": True}).encode())[:2]
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
