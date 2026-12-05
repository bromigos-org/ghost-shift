"""The tick's side of a late run (docs/schedules.md, "When a job is due"): the
dispatch carries the missed slot and the run's name ends "(late)"; the feed
and the catalog mark the run late, and a store from before the mark takes the
record without it. No network."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import unittest

import fake_github as fx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import act  # noqa: E402
import session_tick  # noqa: E402
from agentlib import markers, schedcatalog, schedules, starts  # noqa: E402

_spec = importlib.util.spec_from_file_location("store_for_late", os.path.join(ROOT, "sessions", "sessions.py"))
store = importlib.util.module_from_spec(_spec)
sys.modules["store_for_late"] = store
_spec.loader.exec_module(store)

JOB = """---
name: Morning
when: daily 06:30
tools: [github-read]
may_file: 0
---
A brief long enough to load, about what moved and what waits for the owner.
"""


class Names(unittest.TestCase):
    def test_a_late_runs_name(self):
        self.assertEqual(markers.parse_run_name("schedule morning (late)"), {"kind": "schedule", "id": "morning", "late": True})
        self.assertEqual(markers.parse_run_name("schedule morning"), {"kind": "schedule", "id": "morning"})
        self.assertIsNone(markers.parse_run_name("schedule morning (later)"))

    def test_the_workflow_names_it_and_takes_the_slot(self):
        with open(os.path.join(ROOT, ".github", "workflows", "schedule.yml"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("${{ inputs.late != '' && ' (late)' || '' }}", text)
        self.assertRegex(text, r"(?m)^      late:\n")
        self.assertLessEqual(len(re.findall(r"(?m)^      [a-z_]+:\n        #", text.split("permissions:")[0])), 25, "GitHub's limit on inputs")


class Dispatch(unittest.TestCase):
    def test_the_late_slot_is_an_input_and_in_the_fingerprint(self):
        control = fx.FakeGitHub()
        actor = act.Actor(fx.cfg(), None, control, "main")
        actor.run({"actions": [{"type": "schedule", "id": "morning", "runner": "acme-lab", "account": 1, "timeout_minutes": 30,
                                "late": "2026-11-27T14:30:00Z", "why": "missed"}]})
        (dispatch,) = control.did("dispatch")
        self.assertEqual(dispatch[3]["late"], "2026-11-27T14:30:00Z")
        plain = dict(dispatch[3], late="")
        self.assertNotEqual(starts.inputs_digest(dispatch[3]), starts.inputs_digest(plain))
        actor = act.Actor(fx.cfg(), None, control, "main")
        actor.run({"actions": [{"type": "schedule", "id": "morning", "runner": "acme-lab", "account": 1, "timeout_minutes": 30, "why": "due"}]})
        self.assertEqual(control.did("dispatch")[-1][3]["late"], "", "an ordinary run's is empty")


class Catalog(unittest.TestCase):
    ENTRY = {"id": "morning", "next_at": "2026-11-28T14:30:00Z", "last_run_at": "2026-11-27T22:20:00Z", "last_outcome": "success",
             "last_words": "a new digest", "last_by_hand": False, "last_late": True, "last_duration_s": 300}

    def events(self, entry):
        job = schedules.parse("morning", JOB)
        return schedcatalog.catalog_events("acme", "Acme", [job], {"schedules": [entry]}, None, "America/Los_Angeles", 3, fx.NOW, "local", cfg=fx.cfg())

    def test_the_mark_reaches_the_store_which_takes_it(self):
        (event,) = self.events(self.ENTRY)
        self.assertIs(event["payload"]["last_run"]["late"], True)
        self.assertNotIn("started_by", event["payload"]["last_run"])
        config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
        store.check_event(event, config.tenants["acme"], config.writers[0])
        (plain,) = self.events({**self.ENTRY, "last_late": False})
        self.assertNotIn("late", plain["payload"]["last_run"])
        (by_hand,) = self.events({**self.ENTRY, "last_by_hand": True})
        self.assertEqual(by_hand["payload"]["last_run"]["started_by"], "by_hand")
        self.assertNotIn("late", by_hand["payload"]["last_run"], "a person's run is never the tick's late run")

    def test_an_older_store_gets_the_record_without_the_mark(self):
        (event,) = self.events(self.ENTRY)
        again = session_tick.older_store_copy(event, "payload_key_not_allowed:last_run.late")
        self.assertNotIn("late", again["payload"]["last_run"])
        self.assertNotEqual(again["source"]["key"], event["source"]["key"])


if __name__ == "__main__":
    unittest.main()
