"""A job whose model cannot be worked out (schedules.model_of raises
ScheduleError, e.g. `model: local` with no `schedule_local.model`) is
reported, not shown as running on a Claude account. The real
runner refuses such a job (scripts/schedule.py `model_purpose`, which calls
model_of and lets the error stop the run), so the catalog must not say it ran
or will run on Claude. The record is checked against the session store's own
schema (sessions/sessions.py `check_event`). No network."""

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

from agentlib import schedcatalog, schedules  # noqa: E402

_spec = importlib.util.spec_from_file_location("store_for_model_error", os.path.join(ROOT, "sessions", "sessions.py"))
store = importlib.util.module_from_spec(_spec)
sys.modules["store_for_model_error"] = store
_spec.loader.exec_module(store)

JOB = """---
name: Lab digest
when: mon,thu 07:05
tools: [tracker-read]
may_file: 2
model: {model}
---
Write where each open item stands, long enough for the loader to take it as a brief.
"""
ENTRY = {"id": "lab-digest", "next_at": "2026-12-03T15:05:00Z", "last_run_at": "2026-12-02T15:05:00Z", "last_outcome": "failed",
         "last_words": "the model job failed"}


def run(model: str, entry=ENTRY, **cfg_changes):
    job = schedules.parse("lab-digest", JOB.format(model=model))
    cfg = dataclasses.replace(fg.cfg(), **cfg_changes)
    warnings: list[str] = []
    (event,) = schedcatalog.catalog_events("acme", "Acme", [job], {"schedules": [entry]}, None, "UTC", 3, fg.NOW, "", cfg=cfg,
                                           warnings=warnings)
    return job, cfg, event, warnings


def check(test, event):
    config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
    store.check_event(event, config.tenants["acme"], config.writers[0])


class ModelError(unittest.TestCase):
    def test_the_catalog_agrees_with_the_real_runner(self):
        # The runner's own entry point (scripts/schedule.py model_purpose) refuses the job
        # the catalog reports, and runs the one the catalog places on the lab's model.
        import schedule as runner
        for model, changes, refused in (("local", {"schedule_local_model": ""}, True),
                                        ("gateway", {"schedule_local_model": "hive", "schedule_gateway_model": ""}, True),
                                        ("local", {"schedule_local_model": "hive"}, False)):
            job, cfg, event, warnings = run(model, accounts_source="broker", **changes)
            with mock.patch.dict(os.environ, {"SCHEDULE_FALLBACK": ""}):
                if refused:
                    with self.assertRaises(schedules.ScheduleError):
                        runner.model_purpose(cfg, job)
                else:
                    self.assertEqual(runner.model_purpose(cfg, job), ("local", "schedule-local"))
            # Never the Claude subscription tier for a job the runner refuses; reported in both places.
            self.assertNotEqual(event["payload"]["model_tier"], "subscription", (model, changes))
            self.assertEqual(bool(warnings), refused, warnings)
            self.assertEqual("note" in event["payload"], refused, event["payload"])

    def test_a_local_job_without_the_labs_model_is_not_shown_on_claude(self):
        _job, _cfg, event, warnings = run("local", schedule_local_model="")
        payload = event["payload"]
        self.assertEqual(payload["model_tier"], "local")
        self.assertIsNone(payload.get("model"))
        self.assertNotIn("plan", payload["last_run"])
        self.assertIn("schedule_local.model", payload["note"])
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("lab-digest", warnings[0])
        self.assertIn("schedule_local.model", warnings[0])
        check(self, event)

    def test_a_gateway_job_without_its_model_is_reported(self):
        _job, _cfg, event, warnings = run("gateway", schedule_local_model="hive", schedule_gateway_model="")
        payload = event["payload"]
        self.assertEqual((payload["model_tier"], payload.get("model")), ("frontier", None))
        self.assertNotIn("plan", payload["last_run"])
        self.assertIn("schedule_local.gateway_model", payload["note"])
        self.assertEqual(len(warnings), 1, warnings)
        check(self, event)

    def test_the_plan_the_feed_says_wrote_is_kept(self):
        # What a run did write is a fact from the feed, not a guess from the job's path.
        entry = {**ENTRY, "last_outcome": "success", "last_wrote": "local"}
        _job, _cfg, event, _warnings = run("local", entry=entry, schedule_local_model="")
        self.assertEqual(event["payload"]["last_run"]["plan"], "The lab's own model")

    def test_a_job_that_resolves_is_unchanged_and_warns_nothing(self):
        _job, _cfg, event, warnings = run("local", schedule_local_model="hive")
        payload = event["payload"]
        self.assertEqual((payload["model"], payload["model_tier"]), ("hive", "local"))
        self.assertNotIn("note", payload)
        self.assertEqual(warnings, [])


if __name__ == "__main__":
    unittest.main()
