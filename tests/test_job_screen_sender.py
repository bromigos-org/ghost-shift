"""The tick's side of a job's own screen (docs/sessions.md, "Schedules"; S3d):
the page a job keeps by its title, what its last run filed by name, and the
plan it ran on by its display name. The store takes them; a store from before
them takes the record without them. No network."""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import os
import sys
import unittest

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import session_tick  # noqa: E402
from agentlib import schedcatalog, schedules  # noqa: E402

_spec = importlib.util.spec_from_file_location("store_for_job_screen", os.path.join(ROOT, "sessions", "sessions.py"))
store = importlib.util.module_from_spec(_spec)
sys.modules["store_for_job_screen"] = store
_spec.loader.exec_module(store)

JOB = """---
name: OmO lessons
when: mon,thu 07:05
tools: [tracker-read]
may_file: 2
control_digests: [own]
page: true
model: local
---
Write where each of ACME-740 and ACME-741 stands, long enough for the loader to take it as a brief.
"""
ENTRY = {"id": "omo", "next_at": "2026-12-03T15:05:00Z", "last_run_at": "2026-12-02T15:05:00Z", "last_outcome": "success",
         "last_words": "filed a digest and 2 tickets", "last_wrote": "local", "digest_url": "https://github.com/acme/control/issues/40",
         "tickets": [{"repo": "app", "issue": 7, "url": "https://github.com/acme/app/issues/7"},
                     {"repo": "web", "issue": 9, "url": "https://github.com/acme/web/issues/9"}]}


def events(entry=ENTRY, page_titles=None, titles=None):
    job = schedules.parse("omo", JOB)
    cfg = dataclasses.replace(fg.cfg(), schedule_local_model="hive", schedule_model="local")
    return schedcatalog.catalog_events("acme", "Acme", [job], {"schedules": [entry]}, None, "America/Los_Angeles", 3, fg.NOW, "local", cfg=cfg,
                                       titles=titles if titles is not None else {("app", 7): "Keep the parser's last line"},
                                       page_titles=page_titles if page_titles is not None else {"omo": "What we take from Oh My OpenAgent"})


class Sent(unittest.TestCase):
    def test_the_page_what_it_filed_by_name_and_its_plan(self):
        (event,) = events()
        payload = event["payload"]
        self.assertEqual((payload["page"], payload["page_title"]), (True, "What we take from Oh My OpenAgent"))
        self.assertEqual(payload["last_run"]["filed"], [
            {"title": "Keep the parser's last line", "kind": "ticket", "url": "https://github.com/acme/app/issues/7"},
            {"title": "A ticket in web", "kind": "ticket", "url": "https://github.com/acme/web/issues/9"},
            {"title": "OmO lessons: the digest", "kind": "digest", "url": "https://github.com/acme/control/issues/40"},
            {"title": "What we take from Oh My OpenAgent", "kind": "page"}])
        self.assertEqual(payload["last_run"]["plan"], "The lab's own model")
        self.assertEqual(events(dict(ENTRY, last_wrote="gateway"))[0]["payload"]["last_run"]["plan"], "The ChatGPT plan")

    def test_a_running_or_failed_run_files_nothing_and_a_page_without_its_file_is_still_a_page(self):
        running = events(dict(ENTRY, last_outcome="in_progress"))[0]["payload"]["last_run"]
        self.assertNotIn("filed", running)
        failed = events(dict(ENTRY, last_outcome="failed", tickets=[]))[0]["payload"]["last_run"]
        self.assertNotIn("filed", failed)
        self.assertEqual(failed["plan"], "The lab's own model")
        (event,) = events(page_titles={})
        self.assertEqual((event["payload"]["page"], "page_title" in event["payload"]), (True, False))

    def test_the_store_takes_it_and_an_older_one_without_it(self):
        (event,) = events()
        config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
        store.check_event(event, config.tenants["acme"], config.writers[0])
        again = session_tick.older_store_copy(event, "payload_key_not_allowed:page")
        self.assertNotIn("page", again["payload"])
        self.assertNotIn("filed", again["payload"]["last_run"])
        self.assertNotIn("plan", again["payload"]["last_run"])


if __name__ == "__main__":
    unittest.main()
