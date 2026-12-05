"""A timeline written on the page (docs/pages.md, "A timeline"; EXAMPLE-615,
part): moments a person, a ghost or VECTOR writes (a date or a UTC time, a
title, a detail, a link), read as a timeline from a source is: oldest first.
The shape tests need no database; the live read needs a Postgres
(SESSIONS_TEST_DSN)."""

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

WIDGET = {"id": "story", "kind": "timeline", "title": "How the relay came to be", "size": "wide",
          "options": {"moments": [{"at": "2026-12-02T18:30:00Z", "title": "The relay went live", "link": "https://github.com/acme/app/pull/791"},
                                  {"at": "2026-11-30", "title": "The design was agreed", "detail": "Outbound only: no way into the lab"}]}}


def same(text: str) -> str:
    return text


class Shape(unittest.TestCase):
    def test_moments_written_on_the_page(self):
        widget = P.check_widget(WIDGET, same)
        self.assertEqual([m["title"] for m in widget["options"]["moments"]], ["The relay went live", "The design was agreed"])

    def test_what_a_timeline_refuses(self):
        one = WIDGET["options"]["moments"][1]
        for moments, reason in (([], "widget_story_moments_not_valid"), ([{**one, "at": "yesterday"}], "widget_story_moment_not_valid"),
                                ([{**one, "at": "2026-12-02T10:00:00-08:00"}], "widget_story_moment_not_valid"),
                                ([{**one, "link": "javascript:x"}], "widget_story_moment_link_not_valid"),
                                ([{**one, "colour": "red"}], "widget_story_moment_not_valid")):
            with self.assertRaises(P.Invalid) as caught:
                P.check_widget({**WIDGET, "options": {"moments": moments}}, same)
            self.assertEqual(caught.exception.reason, reason)
        with self.assertRaises(P.Invalid) as caught:
            P.check_widget({**WIDGET, "options": {}}, same)
        self.assertEqual(caught.exception.reason, "widget_story_timeline_needs_moments_or_a_source")
        with self.assertRaises(P.Invalid):
            P.check_widget({"id": "n", "kind": "note", "title": "N", "options": {"text": "x", "moments": WIDGET["options"]["moments"]}}, same)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Live(T.DatabaseCase):
    def test_it_reads_oldest_first(self):
        body = {"schema": 1, "key": "6" * 32, "name": "relay-story", "title": "The relay", "layout": "column", "widgets": [WIDGET]}
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
        status, made = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())[:2]
        self.assertEqual(status, 200, made)
        status, page = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", {"authorization": f"Bearer {KEYS.token()}"},
                                          "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, page)
        reading = page["widgets"][0]["reading"]
        self.assertEqual((reading["state"], [m["title"] for m in reading["data"]["moments"]]), ("ok", ["The design was agreed", "The relay went live"]))


if __name__ == "__main__":
    unittest.main()
