"""A founders' call as the session store's events (agentlib/callevents.py;
the store's sessions/calls.py): what the wrap-up carries forward becomes one
`call.item` each, where it stands; a page the desk kept becomes one
`call.page.made`; the store itself takes them; and a store from before them
leaves them waiting without a warning. Fixtures only."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "sessions"))

import session_tick  # noqa: E402
from agentlib import callevents, wrapup  # noqa: E402

if "store" in sys.modules:
    store = sys.modules["store"]
else:
    _spec = importlib.util.spec_from_file_location("store", os.path.join(ROOT, "sessions", "sessions.py"))
    store = importlib.util.module_from_spec(_spec)
    sys.modules["store"] = store
    _spec.loader.exec_module(store)
calls_mod = sys.modules["calls"]

CARRIED = [{"identity": "meeting/2026-11-29/L0165", "type": "automation", "automation": "monitor", "title": "Check the DMs every day", "owner": None,
            "due": None, "ticket": None, "proposed": True, "outward": False, "lines": [165]},
           {"identity": "meeting/2026-11-29/L0201", "type": "action", "automation": None, "title": "Email the partners", "owner": "Nick",
            "due": "Friday", "ticket": None, "proposed": False, "outward": True, "lines": [201]},
           {"identity": "meeting/2026-11-29/L0220", "type": "open_question", "automation": None, "title": "Which plan do we price first", "owner": None,
            "due": None, "ticket": "ACME-41", "proposed": False, "outward": False, "lines": [220]}]


def digest(date="2026-11-29", carried=CARRIED) -> str:
    return "Wrap-up.\n\n" + wrapup.block("0123456789abcdef", date, None, carried)


def relay():
    config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
    return config.tenants["acme"], config.writers[0]


class Events(unittest.TestCase):
    def test_each_carried_item_where_it_stands(self):
        events = callevents.item_events("acme", [(digest(), "2026-11-29T21:00:00Z", "https://github.com/acme/control/issues/90")])
        self.assertEqual([(e["payload"]["identity"], e["payload"]["state"]) for e in events],
                         [("meeting/2026-11-29/L0165", "proposed"), ("meeting/2026-11-29/L0201", "founders"), ("meeting/2026-11-29/L0220", "ticketed")])
        self.assertEqual(events[2]["payload"]["ref"], "ACME-41")
        self.assertEqual({e["session"]["anchor"] for e in events}, {"call:2026-11-29"})
        older = callevents.item_events("acme", [(digest(carried=CARRIED[:1]), "2026-11-29T19:00:00Z", None),
                                                (digest(), "2026-11-29T21:00:00Z", None)])
        self.assertEqual(len(older), 3, "the newest digest of a call stands for it")

    def test_the_store_takes_them_and_checks_them(self):
        tenant, writer = relay()
        pages = callevents.page_events("acme", [("2026-11-29", [{"items": [
            {"name": "pricing.html", "key": "acme/900-1/pricing.html", "sha256": "a" * 64, "kind": "page", "title": "Pricing options"},
            {"name": "shot.png", "key": "acme/900-1/shot.png", "sha256": "b" * 64, "kind": "screenshot"}]}], "2026-11-29T20:00:00Z")])
        self.assertEqual([e["payload"]["name"] for e in pages], ["pricing.html"], "pages only")
        for event in callevents.item_events("acme", [(digest(), "2026-11-29T21:00:00Z", None)]) + pages:
            found = store.check_event(event, tenant, writer)
            self.assertIsNone(calls_mod.check_payload(found.type, found.payload, found.anchor, found.key), event["payload"])

    def test_an_older_store_leaves_them_waiting_without_a_warning(self):
        tenant, writer = relay()
        events = callevents.item_events("acme", [(digest(), "2026-11-29T21:00:00Z", None)])

        def answer(request, max_bytes, timeout):
            receipts = []
            for event in json.loads(request.data)["events"]:
                try:
                    store.check_event(event, tenant, writer)
                    receipts.append({"status": "appended"})
                except store.Invalid as invalid:
                    receipts.append({"status": "refused", "reason": invalid.reason})
            return 200, {"receipts": receipts}

        older_types = tuple(t for t in store.EVENT_TYPES if t not in callevents.TYPES)
        with mock.patch.object(store, "EVENT_TYPES", older_types), \
                mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer):
            counts = session_tick.send("http://broker:8080", events)
        self.assertEqual(counts, {"waits_for_store": 3})


if __name__ == "__main__":
    unittest.main()
