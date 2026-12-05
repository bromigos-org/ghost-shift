"""Forking a page (docs/pages.md, "Forking a page"): a new page
from one that exists, made by name with `forked_from`, its own versions from
then on, and its source's link in the company's one graph (page:<new>
forked_from page:<source>). Like its source on purpose: no near-duplicate
refusal. Only from a page its maker may read; an owners' page is forked by
an owner. Needs a Postgres (SESSIONS_TEST_DSN)."""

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
from test_sessions import DSN, KEYS, MEMBER  # noqa: E402

SEND = ("openid", "lab:read", "ghosts:send")
WIDGETS = [{"id": "how", "kind": "note", "title": "How it works", "options": {"text": "The relay wakes the tick early."}},
           {"id": "steps", "kind": "checklist", "title": "Steps", "options": {"items": [{"text": "Relay live", "done": False}]}}]


class Shape(unittest.TestCase):
    def test_a_fork_is_a_new_page_by_name(self):
        body = {"schema": 1, "key": "a" * 32, "name": "copy", "title": "Copy", "widgets": WIDGETS, "forked_from": "pg_0123456789abcdefghjkmnpqrs"}
        self.assertEqual(P.check_save(body, lambda t: t)["forked_from"], "pg_0123456789abcdefghjkmnpqrs")
        for bad in ({**body, "forked_from": "nope"}, {**body, "page": "pg_0123456789abcdefghjkmnpqrs"}):
            with self.assertRaises(P.Invalid):
                P.check_save(bad, lambda t: t)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Fork(T.DatabaseCase):
    def save(self, body, sub=None):
        token = KEYS.token(sub=sub, scp=SEND) if sub else KEYS.token(scp=SEND)
        answer = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())
        return answer[0], answer[1]

    def test_a_fork_keeps_its_source_link_and_its_own_versions(self):
        status, source = self.save({"schema": 1, "key": "1" * 32, "name": "fleet-plan-f", "title": "Fleet plan", "widgets": WIDGETS})
        self.assertEqual(status, 200, source)
        status, fork = self.save({"schema": 1, "key": "2" * 32, "name": "fleet-plan-events", "title": "Fleet plan: events", "widgets": WIDGETS[:1],
                                  "forked_from": source["page_id"]}, sub=MEMBER)
        self.assertEqual((status, fork.get("version")), (200, 1), fork)
        self.assertNotIn("similar", fork, "a fork is like its source on purpose")
        node = quote(f"page:{fork['page_id']}", safe="")
        status, graph = self.reader.handle("GET", f"/v1/t/bromigos/graph?node={node}", {"authorization": f"Bearer {KEYS.token()}"}, "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, graph)
        self.assertEqual([(o["kind"], o["to"]["ref"], o["by"]) for o in graph["out"]], [("forked_from", source["page_id"], "person")])
        status, again = self.save({"schema": 1, "key": "3" * 32, "page": fork["page_id"], "title": "Fleet plan: events", "widgets": WIDGETS, "base": 1})
        self.assertEqual((status, again.get("version")), (200, 2), "its own versions")

    def test_only_from_a_page_its_maker_may_read(self):
        status, secret = self.save({"schema": 1, "key": "4" * 32, "name": "owners-f", "title": "Owners", "widgets": WIDGETS, "audience": "owners"})
        self.assertEqual(status, 200, secret)
        status, _ = self.save({"schema": 1, "key": "5" * 32, "name": "leak-f", "title": "Leak", "widgets": WIDGETS, "forked_from": secret["page_id"]},
                              sub=MEMBER)
        self.assertEqual(status, 404, "a member cannot read it, so cannot fork it")
        status, _ = self.save({"schema": 1, "key": "6" * 32, "name": "none-f", "title": "None", "widgets": WIDGETS,
                               "forked_from": "pg_0123456789abcdefghjkmnpqrs"})
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
