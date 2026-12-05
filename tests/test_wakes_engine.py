"""What wakes the system, the engine's side (scripts/agentlib/wakes.py,
scripts/session_tick.py; docs/sessions.md "What wakes the system"): every
trigger defined once, counted the way the store knows, and every event it
sends is one the store's own check takes. Fixtures only."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

from fake_github import NOW

from agentlib import markers, wakes

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessions"))
import sources  # noqa: E402  (sessions/sources.py: the store's check)

import session_tick  # scripts/session_tick.py


def accepted(event) -> str | None:
    return sources.check_payload(event["type"], event["payload"], event["session"]["anchor"], event["source"]["key"])


class Catalogue(unittest.TestCase):
    def test_every_trigger_once_and_counted_as_the_store_knows(self):
        ids = [t[0] for t in wakes.CATALOGUE]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(set(wakes.COUNTED_BY), set(sources.COUNTED_BY), "the engine and the store agree on how firings are counted")
        self.assertTrue(all(t[5] in wakes.COUNTED_BY for t in wakes.CATALOGUE))
        self.assertIn("outside", {t[5] for t in wakes.CATALOGUE}, "the lab's alerts are listed, never counted here")

    def test_the_definitions_are_what_the_store_takes(self):
        events = wakes.definition_events("acme", NOW, wrapup_jobs=["call-wrapup"])
        self.assertEqual(len(events), len(wakes.CATALOGUE))
        self.assertTrue(all(accepted(e) is None for e in events), [accepted(e) for e in events])
        meeting = next(e for e in events if e["payload"]["trigger"] == "meeting")
        self.assertEqual(meeting["payload"]["jobs"], ["call-wrapup"])
        self.assertEqual({e["session"]["anchor"] for e in events}, {"wakes:engine"})


class Firings(unittest.TestCase):
    def test_a_tick_and_the_bell_that_started_it(self):
        heartbeat = wakes.tick_events("acme", 9001, markers.iso(NOW), "heartbeat")
        self.assertEqual([e["payload"]["trigger"] for e in heartbeat], ["tick"])
        bell = wakes.tick_events("acme", 9002, markers.iso(NOW), "bell")
        self.assertEqual([(e["payload"]["trigger"], e["payload"]["by"]) for e in bell], [("tick", "bell"), ("bell", "tracker")])
        self.assertTrue(all(accepted(e) is None for e in heartbeat + bell))
        self.assertEqual(wakes.tick_events("acme", 0, markers.iso(NOW), "heartbeat"), [])

    def test_the_heartbeats_beats_of_the_last_days(self):
        bot = wakes.markers_bot()
        runs = [{"id": 1, "created_at": markers.iso(NOW - timedelta(hours=2)), "event": "workflow_dispatch", "actor": {"login": bot},
                 "triggering_actor": {"login": bot}},
                {"id": 2, "created_at": markers.iso(NOW - timedelta(hours=1)), "event": "schedule", "actor": {"login": bot}},
                {"id": 3, "created_at": markers.iso(NOW - timedelta(days=9)), "event": "schedule", "actor": {"login": bot}}]
        events = wakes.heartbeat_events("acme", runs, NOW)
        self.assertEqual([(e["payload"]["run_id"], e["payload"]["by"]) for e in events], [(1, "chain"), (2, "clock")])
        self.assertTrue(all(accepted(e) is None for e in events))

    def test_what_the_doctor_filed(self):
        body = "Findings.\n- app is red: " + markers.ticket_marker("app", 12, 555)
        digest = {"created_at": markers.iso(NOW - timedelta(hours=3)), "body": body}
        events = wakes.doctor_events("acme", [digest], None, NOW, lambda state, now: [])
        self.assertEqual([(e["payload"]["trigger"], e["payload"]["ref"]) for e in events], [("doctor_tickets", "app#12")])
        self.assertTrue(all(accepted(e) is None for e in events))

    def test_a_firing_cannot_name_another_trigger(self):
        event = wakes.tick_events("acme", 9003, markers.iso(NOW), "heartbeat")[0]
        event["payload"]["trigger"] = "bell"
        self.assertEqual(accepted(event), "wake_payload_names_another_trigger")


class TickBy(unittest.TestCase):
    def by(self, inputs):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump({"inputs": inputs}, handle)
        self.addCleanup(os.unlink, handle.name)
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": handle.name}):
            return session_tick.tick_by()

    def test_the_ticks_own_input_in_fixed_words(self):
        self.assertEqual(self.by({"by": "bell"}), "bell")
        self.assertEqual(self.by({"by": "heartbeat"}), "heartbeat")
        self.assertEqual(self.by({"by": "anything else"}), "")
        self.assertEqual(self.by({}), "")
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_PATH": "/nonexistent"}):
            self.assertEqual(session_tick.tick_by(), "")


if __name__ == "__main__":
    unittest.main()
