"""An older session store and the job catalog's one retry (docs/sessions.md,
"What the tick sends for it"). The store refuses a record by naming only the
first key it does not know, so the tick's retry leaves out every key of
`session_tick.NEWER_KEYS` for the record's type, also the later keys that
store would have taken. The older store here is the real store's validator
(sessions/sessions.py `check_event`) with the keys it did not have yet taken
out of its schedule record: that is what a store from before them is. No network."""

from __future__ import annotations

import copy
import dataclasses
import importlib.util
import json
import os
import sys
import unittest
from unittest import mock

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import session_tick  # noqa: E402
from agentlib import schedcatalog, schedules  # noqa: E402

_spec = importlib.util.spec_from_file_location("store_for_older_retry", os.path.join(ROOT, "sessions", "sessions.py"))
store = importlib.util.module_from_spec(_spec)
sys.modules["store_for_older_retry"] = store
_spec.loader.exec_module(store)

JOB = """---
name: OmO lessons
when: mon,thu 07:05
tools: [tracker-read]
may_file: 2
control_digests: [own]
purpose: Says where the OmO lessons stand
model: local
---
Write where each of ACME-740 and ACME-741 stands, long enough for the loader to take it as a brief.
"""
ENTRY = {"id": "omo", "next_at": "2026-12-03T15:05:00Z", "last_run_at": "2026-12-02T15:05:00Z", "last_outcome": "success",
         "last_words": "filed a digest", "last_wrote": "local", "digest_url": "https://github.com/acme/control/issues/40", "tickets": []}
CONFIG = json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}})


def schedule_event():
    job = schedules.parse("omo", JOB)
    cfg = dataclasses.replace(fg.cfg(), schedule_local_model="hive", schedule_model="local")
    (event,) = schedcatalog.catalog_events("acme", "Acme", [job], {"schedules": [ENTRY]}, None, "America/Los_Angeles", 3, fg.NOW, "local",
                                           cfg=cfg, titles={}, page_titles={})
    event = copy.deepcopy(event)
    event["payload"]["last_run"]["reason"] = "The model step stopped"
    return event


def older_payloads(*last_run_keys):
    """The real store's schedule records without some of last_run's keys."""
    payloads = {}
    for kind in ("schedule.registered", "schedule.changed"):
        record = dict(store.PAYLOADS[kind])
        shape, fields = record["last_run"]
        record["last_run"] = (shape, {k: v for k, v in fields.items() if k not in last_run_keys})
        payloads[kind] = record
    return payloads


def refusal(event):
    config = store.parse_config(CONFIG)
    try:
        store.check_event(event, config.tenants["acme"], config.writers[0])
    except store.Invalid as error:
        return str(error)
    return None


class OlderStoreRetry(unittest.TestCase):
    def test_the_current_store_takes_the_whole_record(self):
        event = schedule_event()
        self.assertEqual(event["payload"]["purpose"], "Says where the OmO lessons stand")
        self.assertIsNone(refusal(event))

    def test_an_older_store_names_only_its_first_unknown_key(self):
        event = schedule_event()
        with mock.patch.dict(store.PAYLOADS, older_payloads("reason", "failed_step")):
            event["payload"]["last_run"]["failed_step"] = "Write the digest"
            reason = refusal(event)
        self.assertEqual(reason, "payload.last_run_key_not_allowed:failed_step")

    def test_the_retry_also_leaves_out_later_keys_the_older_store_would_take(self):
        event = schedule_event()
        with mock.patch.dict(store.PAYLOADS, older_payloads("reason")):
            reason = refusal(event)
            self.assertEqual(reason, "payload.last_run_key_not_allowed:reason")
            again = session_tick.older_store_copy(event, reason)
            self.assertIsNotNone(again)
            # The older store takes the copy...
            self.assertIsNone(refusal(again))
            # ...and would have taken `purpose` too, yet the copy goes without it.
            with_purpose = copy.deepcopy(again)
            with_purpose["payload"]["purpose"] = event["payload"]["purpose"]
            self.assertIsNone(refusal(with_purpose))
        self.assertNotIn("reason", again["payload"]["last_run"])
        self.assertNotIn("purpose", again["payload"])
        self.assertTrue(set(session_tick.SCREEN_KEYS) <= set(session_tick.NEWER_KEYS[event["type"]]))


if __name__ == "__main__":
    unittest.main()
