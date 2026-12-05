"""Project health on every screen (docs/schedules.md, "The project keeper";
docs/sessions.md, "Schedules and the calendar"): the status feed takes each
project's newest health from a rota job's digests (github-actions[bot]'s
only), the job catalog carries it on that job's record, and the session
store takes it, numbers and states only."""

import importlib.util
import json
import os
import sys
import unittest

import fake_github as fx
from fake_github import ACTIONS_BOT, FakeGitHub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import feed, projecthealth, schedcatalog, schedules  # noqa: E402

_spec = importlib.util.spec_from_file_location("store_for_health", os.path.join(ROOT, "sessions", "sessions.py"))
store = importlib.util.module_from_spec(_spec)
sys.modules["store_for_health"] = store
_spec.loader.exec_module(store)

KEEPER = schedules.parse("project-keeper", """---
name: Project keeper
when: daily 05:40
tools: [github-read]
may_file: 9
file_to: tracker
shape: ticket
citations: true
rota: projects
---
Say how each of today's projects is doing, and what to do next.
""")
OTHER = schedules.parse("morning", "---\nname: Morning\nwhen: weekdays 07:00\ntools: [github-read]\n---\nRead the snapshot and say what happened.\n")


def health(project, checked, overall="attention", **more):
    return {"project": project, "status": "active", "overall": overall, "ci": "green", "open_bugs": 1, "untriaged_bugs": 0,
            "days_since_release": 41, "unreleased_commits": 3, "docs_gaps": 1, "checked_at": checked,
            "checks": {"ci-green": "ok", "release-cadence": "attention"}, **more}


def gh_with_digests():
    gh = FakeGitHub()
    for name in ("app", "control"):
        gh.add_repo(name)
    gh.digest(50, "project-keeper", body="Older.\n" + projecthealth.block("project-keeper", 1, [health("tool", "2026-11-23T13:40:00Z", "healthy")]),
              created=fx.ago(days=6))
    gh.digest(51, "project-keeper", body="Newer.\n" + projecthealth.block("project-keeper", 2, [health("tool", "2026-11-26T13:40:00Z"),
                                                                                                health("site", "2026-11-26T13:40:00Z", "healthy")]),
              created=fx.ago(days=1))
    # Someone else's issue with the same label and a planted block: not the bot's, never read.
    gh.digest(52, "project-keeper", body=projecthealth.block("project-keeper", 3, [health("tool", "2026-11-27T00:00:00Z", "healthy")]),
              created=fx.ago(hours=2), user="mallory")
    return gh


class Feed(unittest.TestCase):
    def test_the_feed_has_each_projects_newest_health_from_the_bots_digests(self):
        gh = gh_with_digests()
        built = feed.build(fx.cfg(), gh, {}, [KEEPER, OTHER], fx.NOW, True, 1)
        keeper, other = (next(s for s in built["schedules"] if s["id"] == job) for job in ("project-keeper", "morning"))
        self.assertNotIn("projects", other)
        self.assertEqual([(p["project"], p["overall"], p["checked_at"]) for p in keeper["projects"]],
                         [("site", "healthy", "2026-11-26T13:40:00Z"), ("tool", "attention", "2026-11-26T13:40:00Z")])
        self.assertEqual(ACTIONS_BOT, "github-actions[bot]")


class Catalog(unittest.TestCase):
    def test_the_rota_jobs_record_carries_the_health_and_the_store_takes_it(self):
        entry = {"id": "project-keeper", "projects": [{**health("tool", "2026-11-26T13:40:00Z"), "schedule": "project-keeper", "run": 2}]}
        events = schedcatalog.catalog_events("acme", "acme", [KEEPER, OTHER], {"schedules": [entry]}, None, "UTC", 3, fx.NOW)
        keeper, other = (next(e for e in events if e["payload"]["id"] == job) for job in ("project-keeper", "morning"))
        self.assertNotIn("projects", other["payload"])
        (tool,) = keeper["payload"]["projects"]
        self.assertEqual(set(tool), set(schedcatalog.HEALTH_KEYS))
        self.assertEqual(tool["checks"], {"ci_green": "ok", "release_cadence": "attention"})
        config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
        tenant, writer = config.tenants["acme"], config.writers[0]
        for event in events:
            store.check_event(event, tenant, writer)
        planted = json.loads(json.dumps(keeper))
        planted["payload"]["projects"][0]["title"] = "words a person wrote"
        with self.assertRaises(store.Invalid):
            store.check_event(planted, tenant, writer)
        planted = json.loads(json.dumps(keeper))
        planted["payload"]["projects"][0]["checks"] = {"vibes": "ok"}
        with self.assertRaises(store.Invalid):
            store.check_event(planted, tenant, writer)

    def test_the_store_keeps_it_only_for_a_rota_job(self):
        overview = sys.modules.get("overview") or store.overview
        with_projects = overview.definition_of({"id": "project-keeper", "when": "daily 05:40", "projects": [{"project": "tool"}]})
        without = overview.definition_of({"id": "morning", "when": "weekdays 07:00"})
        self.assertEqual(with_projects["projects"], [{"project": "tool"}])
        self.assertNotIn("projects", without)


if __name__ == "__main__":
    unittest.main()
