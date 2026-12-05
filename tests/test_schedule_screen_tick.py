"""What the tick sends for the Schedules screen (docs/sessions.md, "The
Schedules screen"): a job's purpose, group and template from its file, why
the tick holds a due job, what started a run, which model wrote it and how
long it took; and the catalog that keeps going while the lab's store is
older than these keys. No network."""

from __future__ import annotations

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

_spec = importlib.util.spec_from_file_location("store_for_screen", os.path.join(ROOT, "sessions", "sessions.py"))
store = importlib.util.module_from_spec(_spec)
sys.modules["store_for_screen"] = store
_spec.loader.exec_module(store)

JOB = """---
name: Mission Control
purpose: "Your brief: what moved and what waits"
category: brief
when: daily 07:05,13:05
tools: [github-read]
may_file: 0
skip_unchanged: true
---
A brief long enough to load, about what moved and what waits for the owner.
"""


def relay_writer():
    config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
    return config.tenants["acme"], config.writers[0]


class Loader(unittest.TestCase):
    def test_purpose_category_and_template(self):
        job = schedules.parse("mission-control", JOB)
        self.assertEqual((job.purpose, job.category, job.template), ("Your brief: what moved and what waits", "brief", ""))
        made = schedules.parse("stale", JOB.replace("category: brief", "category: keeper\ntemplate: stale-tickets"))
        self.assertEqual((made.category, made.template), ("keeper", "stale-tickets"))
        for bad in ("category: chores", "template: Not An Id", 'purpose: "' + "x" * 121 + '"'):
            key = bad.split(":")[0]
            text = "\n".join(line for line in JOB.split("\n") if not line.startswith(key + ":"))
            with self.assertRaises(schedules.ScheduleError, msg=bad):
                schedules.parse("mission-control", text.replace("name: Mission Control", "name: Mission Control\n" + bad))



class Catalog(unittest.TestCase):
    ENTRY = {"id": "mission-control", "next_at": "2026-12-01T15:05:00Z", "last_run_at": "2026-11-30T21:06:00Z", "last_outcome": "success",
             "last_words": "a new digest", "last_by_hand": True, "last_duration_s": 540, "last_wrote": "local",
             "held": "due, but every Claude account is resting"}

    def events(self, entry=None, cfg=None):
        job = schedules.parse("mission-control", JOB)
        cfg = cfg or dataclasses.replace(fg.cfg(), schedule_local_model="hive", schedule_model="local")
        return schedcatalog.catalog_events("acme", "acme", [job], {"schedules": [entry or self.ENTRY]}, None, "America/Los_Angeles", 3, fg.NOW,
                                           cfg.schedule_model, cfg=cfg)

    def test_the_screens_keys(self):
        (event,) = self.events()
        payload = event["payload"]
        self.assertEqual((payload["purpose"], payload["category"], payload["skip_unchanged"], payload["quiet_hours"]),
                         ("Your brief: what moved and what waits", "brief", True, 24))
        self.assertEqual(payload["note"], "due, but every Claude account is resting")
        self.assertEqual(payload["last_run"]["started_by"], "by_hand")
        self.assertEqual((payload["last_run"]["wrote"], payload["last_run"]["duration_s"]), ("local", 540))
        # A run the tick started says nothing of who started it: the store
        # tells the clock, a run now and a retry apart.
        (plain,) = self.events({**self.ENTRY, "last_by_hand": False, "held": None})
        self.assertNotIn("started_by", plain["payload"]["last_run"])
        self.assertNotIn("note", plain["payload"])

    def test_the_feed_carries_each_reason_a_due_run_did_not_start(self):
        from agentlib import feed
        for why in ("due, but it waits: 3 scheduled runs already hold lane pods (at most 3 at once; the ghosts' work and the tick go first)",
                    "due, but no Claude account is free for it (limits reported in the last 5 h)",
                    "ran 2 times today without filing a digest; giving up until tomorrow", "its run is in progress",
                    "not started while GitHub reports a major outage of Actions (githubstatus.com)",
                    "its 06:35 run was missed; it runs once, late, but it waits: 2 runs already call the lab's model (at most 2 at once, so nothing slows it for everyone else)"):
            self.assertEqual(feed.held_note(why), why)
        for why in ("not due yet; next today at 10:35", "already ran today (#12)", "its 06:35 run was missed (no run was started in its window); it runs once, late", ""):
            self.assertIsNone(feed.held_note(why), why)

    def test_the_store_in_this_checkout_takes_them(self):
        tenant, writer = relay_writer()
        for event in self.events():
            store.check_event(event, tenant, writer)

    def test_an_older_store_gets_the_record_without_them(self):
        events = self.events() + [{"type": "x", "occurred_at": "2026-11-27T00:00:00Z", "source": {"adapter": "feed", "key": "1"}, "payload": {}}]
        sent = []

        def answer(request, max_bytes, timeout):
            batch = json.loads(request.data)["events"]
            sent.append(batch)
            receipts = []
            for event in batch:
                extra = sorted(set(event.get("payload") or {}) & {"purpose", "category", "note"})
                receipts.append({"status": "refused", "reason": f"payload_key_not_allowed:{extra[0]}"} if extra else {"status": "appended"})
            return 200, {"receipts": receipts}

        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer):
            counts = session_tick.send("http://broker:8080", events)
        self.assertEqual(counts, {"appended": 2})
        self.assertEqual(len(sent), 2)
        self.assertEqual([e["payload"]["id"] for e in sent[1]], ["mission-control"])


if __name__ == "__main__":
    unittest.main()
