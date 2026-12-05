"""A deck (docs/pages.md, "A deck"; EXAMPLE-615, part): a page whose layout is
`deck`, each widget a slide; the store keeps the layout with the version and
a job's page file may use it. No database for the shape; the live read needs
a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS  # noqa: E402

SLIDES = [{"id": "why", "kind": "note", "title": "Why we are here", "options": {"text": "Two things to decide today."}},
          {"id": "merged", "kind": "number", "title": "Merged this week", "source": {"name": "store.stats", "params": {"days": 7}},
           "map": {"select": "landed.merged", "value": "count"}}]


class Shape(unittest.TestCase):
    def test_a_deck_is_a_layout(self):
        self.assertEqual(P.check_declaration({"title": "Tuesday's call", "layout": "deck", "widgets": SLIDES}, lambda t: t)["layout"], "deck")
        with self.assertRaises(P.Invalid):
            P.check_declaration({"title": "T", "layout": "slides", "widgets": SLIDES}, lambda t: t)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Live(T.DatabaseCase):
    def test_the_live_read_says_deck(self):
        body = {"schema": 1, "key": "5" * 32, "name": "tuesday-deck", "title": "Tuesday's call", "layout": "deck", "widgets": SLIDES}
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
        status, made = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())[:2]
        self.assertEqual(status, 200, made)
        status, page = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", {"authorization": f"Bearer {KEYS.token()}"},
                                          "192.0.2.4", b"")[:2]
        self.assertEqual((status, page["layout"], [w["id"] for w in page["widgets"]]), (200, "deck", ["why", "merged"]))


if __name__ == "__main__":
    unittest.main()
