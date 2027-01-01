"""`store.shipped`: what shipped since the founders' last call (sessions/shipped.py;
docs/pages.md, "Sources"; docs/meetings.md, "Before the call")."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import sessions as S  # noqa: E402,F401
import pages as P  # noqa: E402
import shipped  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN  # noqa: E402
from test_calls import item_event  # noqa: E402


def same(text: str) -> str:
    return text


def item(native, ref, state, group, modules=(), when=None) -> dict:
    payload = {"tracker": "plane", "project": "ACME", "item": native, "ref": ref, "title": f"Item {ref}", "state": state, "group": group,
               "priority": "none", "assignees": [], "labels": [], "modules": list(modules), "url": f"https://plane.example/acme/browse/{ref}/", "pass": "p1"}
    record = {k: v for k, v in payload.items() if k != "pass"}
    digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    return {"type": "tracker.item", "session": {"anchor": "tracker:plane/ACME", "kind": "tracker", "title": "Tracker ACME"},
            "occurred_at": when or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "tracker", "key": f"tracker/plane/ACME/item/{native}/{digest}"}, "class": "index", "payload": payload}


def module(native, name) -> dict:
    payload = {"tracker": "plane", "project": "ACME", "module": native, "name": name, "pass": "p1"}
    record = {k: v for k, v in payload.items() if k != "pass"}
    digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    return {"type": "tracker.module", "session": {"anchor": "tracker:plane/ACME", "kind": "tracker", "title": "Tracker ACME"},
            "occurred_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "tracker", "key": f"tracker/plane/ACME/module/{native}/{digest}"}, "class": "index", "payload": payload}


class Source(unittest.TestCase):
    """The source as a page declares it: its windows, and the widgets the
    "Since last call" page reads from it."""

    def test_it_is_a_store_source_for_members_with_closed_windows(self):
        self.assertEqual(P.STORE_SOURCES["store.shipped"]["params"], {"since": ["last_call", "7d", "14d"]})
        self.assertEqual(P.source_audience("store.shipped", []), "members")
        with self.assertRaises(P.Invalid):
            P.check_widget({"id": "x", "kind": "list", "title": "X", "source": {"name": "store.shipped", "params": {"since": "2026-12-01"}},
                            "map": {"select": "closed", "title": "title"}}, same)

    def test_live_is_the_trackers_own_word(self):
        self.assertTrue(shipped.is_live({"group": "completed", "state": "Live"}))
        self.assertTrue(shipped.is_live({"group": "completed", "state": "Live and verified"}))
        self.assertFalse(shipped.is_live({"group": "completed", "state": "Done"}), "done is not live")
        self.assertFalse(shipped.is_live({"group": "started", "state": "Live"}), "only a completed item")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Answer(T.DatabaseCase):
    def test_closed_and_live_since_the_last_call_by_feature(self):
        tenant = self.config.tenants["bromigos"]
        now = datetime.now(timezone.utc)
        last = (now - timedelta(days=2)).date().isoformat()
        older = (now - timedelta(days=9)).date().isoformat()
        mod = "77777777-7777-4777-8777-777777777771"
        events = [module(mod, "Meetings"),
                  item("77777777-7777-4777-8777-777777777772", "ACME-1", "Live", "completed", [mod]),
                  item("77777777-7777-4777-8777-777777777773", "ACME-2", "Done", "completed"),
                  item("77777777-7777-4777-8777-777777777774", "ACME-3", "In Progress", "started"),
                  item("77777777-7777-4777-8777-777777777775", "ACME-4", "Cancelled", "cancelled"),
                  item_event(f"meeting/{older}/L0001", date=older), item_event(f"meeting/{last}/L0001", date=last)]
        status, answer = self.post(events)
        self.assertEqual(status, 200, answer)
        self.assertTrue(all(r["status"] in ("appended", "unchanged") for r in answer["receipts"]), answer)
        with self.store.pool.connection() as conn, conn.transaction():
            P._as_tenant(conn, tenant.id)
            found = shipped.answer(conn, tenant, "last_call", now, "UTC")
            self.assertEqual(shipped.previous_call(conn, tenant.id, now.date().isoformat()), last, "the newest call before today")
            weekly = shipped.answer(conn, tenant, "7d", now, "UTC")
        self.assertEqual((found["previous_call"], found["since"]), (last, last))
        self.assertEqual(sorted(c["ref"] for c in found["closed"]), ["ACME-1", "ACME-2"], "done items only, never cancelled or open")
        self.assertEqual([c["ref"] for c in found["live"]], ["ACME-1"])
        self.assertEqual((found["closed_count"], found["live_count"]), (2, 1))
        self.assertEqual({f["key"]: f["count"] for f in found["features"]}, {"Meetings": 1, "ACME": 1}, "a module is a feature, else the project")
        self.assertTrue(all(c["link"].startswith("https://") for c in found["closed"]))
        self.assertIsNone(weekly["previous_call"])
        self.assertIn("7 days", weekly["since_why"])
        # As the "Since last call" page reads it.
        listed = P.apply_map(P.check_widget({"id": "l", "kind": "list", "title": "Live", "source": {"name": "store.shipped"},
                                             "map": {"select": "live", "title": "title", "detail": "feature", "link": "link"}}, same), found)
        self.assertEqual([i["title"] for i in listed["items"]], ["Item ACME-1"])


if __name__ == "__main__":
    unittest.main()
