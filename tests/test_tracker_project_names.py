"""A tracker project's display name on its closing `tracker.synced`
(agentlib/trackerindex.py `index_events`; docs/sessions.md, "The tracker"):
a Plane project's name and a Linear team's, as the broker's index puts them
on the project's envelope (`name`: broker/broker.py `PlaneDesk.index` and
broker/linear.py `index`; whitespace folded, at most 80 characters), so the
store can keep and show them. An index without a name (a broker from before) sends none. No network."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "sessions"))

from agentlib import trackerindex  # noqa: E402

if "store" in sys.modules:
    store = sys.modules["store"]
else:
    _spec = importlib.util.spec_from_file_location("store", os.path.join(ROOT, "sessions", "sessions.py"))
    store = importlib.util.module_from_spec(_spec)
    sys.modules["store"] = store
    _spec.loader.exec_module(store)
store_tracker = sys.modules["tracker"]

TENANT = "acme"
PLANE_ID, TEAM_ID = "1d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e", "11111111-1111-4111-8111-111111111111"


def document(kind: str, ident: str, native: str, **more) -> dict:
    project = {"identifier": ident, "id": native, "complete": True, "items": [], "cycles": [], "modules": [], "intake": [], **more}
    return {"schema": 1, "kind": kind, "workspace": "acme", "web": "https://example.invalid", "projects": [project]}


def relay():
    config = store.parse_config(json.dumps({"tenants": {TENANT: {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": [TENANT]}}}))
    return config.tenants[TENANT], config.writers[0]


def synced(kind: str, doc: dict) -> dict:
    [closing] = [e for e in trackerindex.index_events(TENANT, kind, doc, "p1", None, fg.NOW, lambda g: False) if e["type"] == "tracker.synced"]
    return closing


class ProjectNames(unittest.TestCase):
    def test_a_plane_project_and_a_linear_team_carry_their_names(self):
        tenant, writer = relay()
        for kind, ident, native, name in (("plane", "BROMI", PLANE_ID, "Bromigos"), ("linear", "ENG", TEAM_ID, "Globex Engineering")):
            closing = synced(kind, document(kind, ident, native, name=name))
            self.assertEqual(closing["payload"]["name"], name, kind)
            checked = store.check_event(closing, tenant, writer)
            self.assertIsNone(store_tracker.check_payload(closing["type"], checked.payload, checked.anchor, checked.key, frozenset()))

    def test_a_name_is_one_line_of_at_most_80_characters(self):
        closing = synced("plane", document("plane", "BROMI", PLANE_ID, name="  Bromigos\n  engine " + "x" * 100))
        self.assertEqual(closing["payload"]["name"], ("Bromigos engine " + "x" * 100)[:80])

    def test_no_name_sends_none(self):
        for more in ({}, {"name": None}, {"name": "   "}, {"name": 42}):
            closing = synced("plane", document("plane", "BROMI", PLANE_ID, **more))
            self.assertNotIn("name", closing["payload"], more)

    def test_a_renamed_project_is_a_new_key(self):
        before = synced("plane", document("plane", "BROMI", PLANE_ID, name="Bromigos"))
        after = synced("plane", document("plane", "BROMI", PLANE_ID, name="Bromigos engine"))
        self.assertNotEqual(before["source"]["key"], after["source"]["key"])


if __name__ == "__main__":
    unittest.main()
