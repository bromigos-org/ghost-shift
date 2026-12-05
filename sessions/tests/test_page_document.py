"""A written document (docs/pages.md, "A written document"; EXAMPLE-615, part):
a page whose layout is `document`, read as prose in one column, with live
numbers in its words: `{{id}}` in a note names a number widget on the page,
and the note's reading carries that widget's value now. A name that is no
number on the page is refused. The shape tests need no database; the live
read needs a Postgres (SESSIONS_TEST_DSN)."""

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
from test_sessions import DSN, KEYS  # noqa: E402

WIDGETS = [
    {"id": "intro", "kind": "note", "title": "This week", "options": {"text": "We merged **{{merged}}** pull requests this week; {{waiting}} wait on you."}},
    {"id": "merged", "kind": "number", "title": "Merged", "source": {"name": "store.stats", "params": {"days": 7}}, "map": {"select": "landed.merged", "value": "count"}},
    {"id": "waiting", "kind": "number", "title": "Waiting on you", "source": {"name": "store.stats", "params": {"days": 7}},
     "map": {"select": "waiting_on_you", "value": "count"}},
]


def same(text: str) -> str:
    return text


class Shape(unittest.TestCase):
    def test_a_document_with_live_numbers(self):
        declaration = P.check_declaration({"title": "The week", "layout": "document", "widgets": WIDGETS}, same)
        self.assertEqual(declaration["layout"], "document")
        self.assertEqual(P.INLINE_RE.findall(declaration["widgets"][0]["options"]["text"]), ["merged", "waiting"])

    def test_a_live_number_names_a_number_on_the_page(self):
        for text, reason in (("{{nope}} things", "widget_intro_inline_nope_is_no_number_on_the_page"),
                             ("{{intro}} again", "widget_intro_inline_intro_is_no_number_on_the_page")):
            with self.assertRaises(P.Invalid) as caught:
                P.check_declaration({"title": "T", "layout": "document",
                                     "widgets": [{**WIDGETS[0], "options": {"text": text}}] + WIDGETS[1:]}, same)
            self.assertEqual(caught.exception.reason, reason)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Live(T.DatabaseCase):
    def test_the_notes_reading_carries_its_numbers_now(self):
        body = {"schema": 1, "key": "7" * 32, "name": "week-doc", "title": "The week", "layout": "document", "widgets": WIDGETS}
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
        status, made = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())[:2]
        self.assertEqual(status, 200, made)
        status, page = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", {"authorization": f"Bearer {KEYS.token()}"},
                                          "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, page)
        self.assertEqual(page["layout"], "document")
        by = {w["id"]: w for w in page["widgets"]}
        inline = by["intro"]["reading"]["data"]["inline"]
        self.assertEqual(set(inline), {"merged", "waiting"})
        self.assertEqual(inline["merged"]["value"], by["merged"]["reading"]["data"]["value"])
        self.assertEqual((inline["merged"]["title"], inline["merged"]["source"]), ("Merged", "store.stats"))


if __name__ == "__main__":
    unittest.main()
