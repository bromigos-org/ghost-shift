"""What the coordinator's lane waits on, as the session store's events
(agentlib/sessions.py `keeper_waiting_event`; the store's sessions/keeping.py):
one `keeper.waiting` per tick that read some of the lane, a builder's step
named first so the owner's line counts them apart; the store itself takes it;
and a store from before it leaves it waiting without a warning. Fixtures
only."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "sessions"))

import session_tick  # noqa: E402
from agentlib import sessions  # noqa: E402

if "store" in sys.modules:
    store = sys.modules["store"]
else:
    _spec = importlib.util.spec_from_file_location("store", os.path.join(ROOT, "sessions", "sessions.py"))
    store = importlib.util.module_from_spec(_spec)
    sys.modules["store"] = store
    _spec.loader.exec_module(store)

CTX = types.SimpleNamespace(tenant="acme")
WAITING = [{"ref": "ACME-18", "created_at": "2026-11-26T00:00:00Z", "waits": ["owner-step"], "lines": ["owner-step r2-bucket-token"]},
           {"ref": "ACME-61", "created_at": "2026-11-30T00:00:00Z", "waits": ["ticket", "coordinator"],
            "lines": ["ticket ACME-63 done", "coordinator workstation"]}]


def relay():
    config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
    return config.tenants["acme"], config.writers[0]


class Events(unittest.TestCase):
    def test_one_event_a_builders_step_named_first(self):
        (event,) = sessions.keeper_waiting_event(CTX, WAITING, {"readied": ["ACME-253"], "closed": []}, "2026-12-01T05:00:00Z", "2026-11-30")
        self.assertEqual((event["type"], event["session"]["anchor"], event["source"]["key"][:25]),
                         ("keeper.waiting", "keeper:cards", "keeper/waiting/2026-11-30"))
        self.assertEqual([(i["ref"], i["kind"], i["line"]) for i in event["payload"]["items"]],
                         [("ACME-18", "owner-step", "owner-step r2-bucket-token"), ("ACME-61", "coordinator", "coordinator workstation")])
        self.assertEqual(event["payload"]["readied"], [{"ref": "ACME-253"}])
        self.assertEqual(sessions.keeper_waiting_event(CTX, [], {}, "2026-12-01T05:00:00Z", "2026-11-30"), [], "nothing to say: no event")
        resent = sessions.keeper_waiting_event(CTX, WAITING, {"readied": ["ACME-253"], "closed": []}, "2026-12-01T05:00:00Z", "2026-11-30")
        self.assertEqual(resent, [event], "the same tick sent again is the same event")
        later = sessions.keeper_waiting_event(CTX, WAITING, {"readied": ["ACME-253"], "closed": []}, "2026-12-01T05:10:00Z", "2026-11-30")
        self.assertNotEqual(later[0]["source"]["key"], event["source"]["key"], "a later tick's reading is its own event")

    def test_a_verified_line_goes_as_a_line_code_checks_and_the_store_takes_it(self):
        """ticket 415: `waits-on: verified lab-infra#<n>` is a line code checks, as
        `pr` is; the store names no `verified`, so it goes as `pr` with its own words."""
        waiting = [{"ref": "ACME-70", "created_at": "2026-12-01T00:00:00Z", "waits": ["verified"], "lines": ["verified lab-infra#704"]}]
        (event,) = sessions.keeper_waiting_event(CTX, waiting, {}, "2026-12-01T05:00:00Z", "2026-11-30")
        self.assertEqual(event["payload"]["items"][0]["kind"], "pr")
        self.assertEqual(event["payload"]["items"][0]["line"], "verified lab-infra#704")
        tenant, writer = relay()
        store.check_event(event, tenant, writer)

    def test_one_key_is_one_content_for_the_store(self):
        """The store's digest of an event holds its time (sessions/sessions.py
        `check_event`). The key once left the time out, and every later tick's
        same reading was refused as `same_key_other_content`: one warning on
        every run of the session store's run (2 December 2026)."""
        tenant, writer = relay()
        seen = {}
        for at in ("2026-12-01T05:00:00Z", "2026-12-01T05:10:00Z", "2026-12-01T05:00:00Z", "2026-12-01T05:20:00Z"):
            for readied in (["ACME-253"], []):
                (event,) = sessions.keeper_waiting_event(CTX, WAITING, {"readied": readied, "closed": []}, at, "2026-11-30")
                digest = store.check_event(event, tenant, writer).digest
                self.assertEqual(seen.setdefault(event["source"]["key"], digest), digest, (at, readied))
        self.assertEqual(len(seen), 6)

    def test_the_store_takes_it(self):
        tenant, writer = relay()
        (event,) = sessions.keeper_waiting_event(CTX, WAITING, {"readied": [], "closed": ["ACME-9"]}, "2026-12-01T05:00:00Z", "2026-11-30")
        found = store.check_event(event, tenant, writer)
        self.assertEqual(found.type, "keeper.waiting")

    def test_an_older_store_leaves_it_waiting_without_a_warning(self):
        tenant, writer = relay()
        events = sessions.keeper_waiting_event(CTX, WAITING, {}, "2026-12-01T05:00:00Z", "2026-11-30")

        def answer(request, max_bytes, timeout):
            receipts = []
            for event in json.loads(request.data)["events"]:
                try:
                    store.check_event(event, tenant, writer)
                    receipts.append({"status": "appended"})
                except store.Invalid as invalid:
                    receipts.append({"status": "refused", "reason": invalid.reason})
            return 200, {"receipts": receipts}

        older_types = tuple(t for t in store.EVENT_TYPES if t != "keeper.waiting")
        with mock.patch.object(store, "EVENT_TYPES", older_types), \
                mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer):
            counts = session_tick.send("http://broker:8080", events)
        self.assertEqual(counts, {"waits_for_store": 1})
        # A real store from before it also knows only the verdicts' keys.
        keeping = sys.modules["keeping"]
        with mock.patch.dict(store.SOURCE_KEYS, {"keeper": keeping.KEY_RE}), \
                mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer):
            counts = session_tick.send("http://broker:8080", events)
        self.assertEqual(counts, {"waits_for_store": 1})


if __name__ == "__main__":
    unittest.main()
