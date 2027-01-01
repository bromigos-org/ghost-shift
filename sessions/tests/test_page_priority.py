"""A page's widget priority order (docs/pages.md, "Priority order"; ticket 5803,
part of ticket 947): a widget may declare `priority`, the store keeps it with
the version, and every read hands the clients `order`, the widgets' ids in the
order the phone draws them in one column and the watch takes its top one or
two from. No database for the shape; the reads need a Postgres
(SESSIONS_TEST_DSN)."""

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

NOTE = {"id": "why", "kind": "note", "title": "Why", "options": {"text": "Plan clicks against signups."}}
MERGED = {"id": "merged", "kind": "number", "title": "Merged this week", "source": {"name": "store.stats", "params": {"days": 7}},
          "map": {"select": "landed.merged", "value": "count"}}
OPEN = {"id": "open", "kind": "bars", "title": "Open work by state", "size": "wide", "source": {"name": "store.tracker"},
        "map": {"select": "by_group", "label": "key", "value": "count"}}


def declare(widgets) -> dict:
    return P.check_declaration({"title": "Signups", "widgets": widgets}, lambda t: t)


class Shape(unittest.TestCase):
    def test_a_priority_is_kept_with_the_widget(self):
        clean = declare([NOTE, {**MERGED, "priority": 1}, {**OPEN, "priority": 2}])
        self.assertEqual([w.get("priority") for w in clean["widgets"]], [None, 1, 2])
        self.assertNotIn("priority", clean["widgets"][0], "a widget without one says nothing")
        self.assertEqual(declare([{**MERGED, "priority": P.MAX_WIDGETS}])["widgets"][0]["priority"], P.MAX_WIDGETS)

    def test_a_wrong_priority_is_refused_and_said(self):
        for bad in (0, -1, P.MAX_WIDGETS + 1, True, "1", 1.5, None):
            data = {"title": "Signups", "widgets": [NOTE, {**MERGED, "priority": bad}]}
            with self.assertRaises(P.Invalid, msg=repr(bad)) as caught:
                P.check_declaration(data, lambda t: t)
            self.assertEqual(caught.exception.reason, "widget_merged_priority_not_valid")
            said = P.refused_say(data, caught.exception.reason)
            self.assertIn("`priority`", said)
            self.assertIn("1 to 24", said)
        # A writer told what a widget takes hears of `priority` too: the refusal of an unknown field lists it.
        data = {"title": "Signups", "widgets": [{**MERGED, "rank": 1}]}
        with self.assertRaises(P.Invalid) as caught:
            P.check_declaration(data, lambda t: t)
        self.assertEqual(caught.exception.reason, "widget_not_valid")
        self.assertIn("priority", P.refused_say(data, caught.exception.reason).split("A widget has", 1)[1])

    def test_a_save_keeps_it(self):
        body = {"schema": 1, "key": "7" * 32, "name": "signups", "title": "Signups", "widgets": [{**MERGED, "priority": 2}, {**OPEN, "priority": 1}]}
        save = P.check_save(body, lambda t: t)
        self.assertEqual([w["priority"] for w in save["declaration"]["widgets"]], [2, 1])


class Order(unittest.TestCase):
    def test_priority_first_then_the_stored_order(self):
        clean = declare([NOTE, {**MERGED, "priority": 2}, {**OPEN, "priority": 1}])
        self.assertEqual(P.priority_order(clean), ["open", "merged", "why"])

    def test_no_priority_keeps_the_stored_order(self):
        self.assertEqual(P.priority_order(declare([NOTE, MERGED, OPEN])), ["why", "merged", "open"])

    def test_a_tie_keeps_the_stored_order(self):
        # Two writers' merged versions may give two widgets the same number: neither is lost, the stored order breaks it.
        clean = declare([{**NOTE, "priority": 3}, {**MERGED, "priority": 3}, {**OPEN, "priority": 1}])
        self.assertEqual(P.priority_order(clean), ["open", "why", "merged"])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Live(T.DatabaseCase):
    def test_the_reads_carry_the_priority_and_the_order(self):
        body = {"schema": 1, "key": "8" * 32, "name": "priority-page", "title": "Signups",
                "widgets": [NOTE, {**MERGED, "priority": 2}, {**OPEN, "priority": 1}]}
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
        status, made = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())[:2]
        self.assertEqual(status, 200, made)
        read = {"authorization": f"Bearer {KEYS.token()}"}
        status, page = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", read, "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, page)
        self.assertEqual([w["id"] for w in page["widgets"]], ["why", "merged", "open"], "the stored order stays the desktop's")
        self.assertEqual([w.get("priority") for w in page["widgets"]], [None, 2, 1])
        self.assertEqual(page["order"], ["open", "merged", "why"])
        status, kept = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/versions/1", read, "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, kept)
        self.assertEqual([w.get("priority") for w in kept["declaration"]["widgets"]], [None, 2, 1])
        status, shown = self.reader.handle("POST", f"/v1/t/bromigos/pages/{made['page_id']}/shown", {"authorization": f"Bearer {token}"}, "192.0.2.4",
                                           json.dumps({"schema": 1, "key": "9" * 32, "label": "On the call"}).encode())[:2]
        self.assertEqual((status, shown.get("status")), (200, "kept"), shown)
        status, copy = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/shown/{shown['number']}", read, "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, copy)
        self.assertEqual(copy["order"], ["open", "merged", "why"])
        self.assertEqual([w.get("priority") for w in copy["widgets"]], [None, 2, 1])

if __name__ == "__main__":
    unittest.main()
