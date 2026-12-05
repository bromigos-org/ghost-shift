"""A board (docs/pages.md, "A board"; EXAMPLE-615, part): columns of cards,
written on the page (a person moves a card, a new version) or over a source
(each row a card in the column its field names, the columns in the order the
widget gives, then as the rows name them). The shape tests need no database;
saving needs a Postgres (SESSIONS_TEST_DSN)."""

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

WRITTEN = {"id": "plan", "kind": "board", "title": "The launch", "size": "wide",
           "options": {"lanes": [{"name": "To do", "cards": [{"text": "Write the guide", "who": "fandroid"}]},
                                 {"name": "Doing", "cards": [{"text": "Record the demo", "detail": "Two takes"}]}, {"name": "Done"}]}}
OVER = {"id": "work", "kind": "board", "title": "Open work", "source": {"name": "store.tracker"},
        "map": {"select": "items", "title": "title", "column": "state", "who": "assignee", "link": "url"},
        "options": {"lanes": [{"name": "Todo"}, {"name": "In Progress"}, {"name": "Done"}]}}


def same(text: str) -> str:
    return text


class Shape(unittest.TestCase):
    def test_a_written_board(self):
        widget = P.check_widget(WRITTEN, same)
        self.assertEqual([l["name"] for l in widget["options"]["lanes"]], ["To do", "Doing", "Done"])
        self.assertEqual(widget["options"]["lanes"][2]["cards"], [])

    def test_a_board_over_a_source(self):
        widget = P.check_widget(OVER, same)
        answer = {"items": [{"title": "Fix the parser", "state": "In Progress", "assignee": "Fandroid", "url": "https://github.com/acme/app/issues/7"},
                            {"title": "New pricing page", "state": "Backlog"}, {"title": "Ship 1.2", "state": "Done", "url": "javascript:x"},
                            {"title": None, "state": "Todo"}]}
        lanes = P.apply_map(widget, answer)["lanes"]
        self.assertEqual([l["name"] for l in lanes], ["Todo", "In Progress", "Done", "Backlog"], "the widget's order, then as the rows name them")
        self.assertEqual(lanes[1]["cards"], [{"text": "Fix the parser", "who": "Fandroid", "link": "https://github.com/acme/app/issues/7"}])
        self.assertIsNone(lanes[2]["cards"][0]["link"], "only an https address or the app's own")
        with self.assertRaises(P.Missing):
            P.apply_map(P.check_widget({**OVER, "map": {**OVER["map"], "title": "name"}}, same), answer)

    def test_what_a_board_refuses(self):
        for options, reason in (({"lanes": []}, "widget_plan_lanes_not_valid"), ({"lanes": [{"name": "A"}, {"name": "A"}]}, "widget_plan_lane_names_repeat"),
                                ({"lanes": [{"name": "A", "cards": [{"text": ""}]}]}, "widget_plan_card"),
                                ({"lanes": [{"name": "A", "cards": [{"text": "x", "colour": "red"}]}]}, "widget_plan_card_not_valid"),
                                ({}, "widget_plan_board_needs_lanes_or_a_source")):
            with self.assertRaises(P.Invalid) as caught:
                P.check_widget({**WRITTEN, "options": options}, same)
            self.assertTrue(caught.exception.reason.startswith(reason), caught.exception.reason)
        with self.assertRaises(P.Invalid):
            P.check_widget({"id": "n", "kind": "note", "title": "N", "options": {"text": "x", "lanes": [{"name": "A"}]}}, same)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Saved(T.DatabaseCase):
    def save(self, body):
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
        answer = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())
        return answer[0], answer[1]

    def test_a_card_moved_is_the_next_version(self):
        status, made = self.save({"schema": 1, "key": "8" * 32, "name": "launch-board", "title": "Launch", "widgets": [WRITTEN, OVER]})
        self.assertEqual(status, 200, made)
        moved = json.loads(json.dumps(WRITTEN))
        moved["options"]["lanes"][1]["cards"].append(moved["options"]["lanes"][0]["cards"].pop(0))
        status, again = self.save({"schema": 1, "key": "9" * 32, "page": made["page_id"], "base": 1, "title": "Launch", "widgets": [moved, OVER],
                                   "why": "Moved: Write the guide → Doing"})
        self.assertEqual((status, again.get("version")), (200, 2), again)
        status, page = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", {"authorization": f"Bearer {KEYS.token()}"},
                                          "192.0.2.4", b"")[:2]
        by = {w["id"]: w for w in page["widgets"]}
        self.assertEqual([c["text"] for c in by["plan"]["options"]["lanes"][1]["cards"]], ["Record the demo", "Write the guide"])
        self.assertEqual(by["work"]["reading"]["state"], "ok", by["work"]["reading"])
        self.assertIn("lanes", by["work"]["reading"]["data"])


if __name__ == "__main__":
    unittest.main()
