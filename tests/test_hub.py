"""The tracker hub on the tick's side (docs/hub.md): business.yml's `hub`
block, the report step's mirror of a ghost's outcomes into the business's
internal workspace (`/v1/hub/mirror`), with the ghost the Runs ledger names,
and the internal ghost project indexed for the session store. No network."""

from __future__ import annotations

import json
import os
import sys
import unittest

import fake_github as fx
from test_linear import LINEAR, Steps, cfg, uid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import tickets_tick  # noqa: E402
from agentlib import config, trackerindex, trackers  # noqa: E402

TRUSTED = "f5745934-3ae8-46b1-a115-479a0ab1067e"
HUB = """
hub:
  plane:
    workspace: acme-ghosts
    project: GHOST
  mirror:
    from: linear
    trusted_authors: [%s]
""" % TRUSTED


class HubConfig(unittest.TestCase):
    def test_the_block_and_its_safe_defaults(self):
        hub = cfg(LINEAR + HUB).hub
        self.assertEqual((hub.workspace, hub.project, hub.mirror_from, hub.body, hub.titles, hub.trusted_authors),
                         ("acme-ghosts", "GHOST", "linear", "link_only", "neutral", (TRUSTED,)))
        self.assertIsNone(cfg().hub)

    def test_refusals(self):
        for bad, words in ((HUB.replace("GHOST", "ghost"), "hub.plane.project"), (HUB + "    body: everything\n", "link_only"),
                           (HUB + "    titles: all\n", "neutral"), (HUB.replace(TRUSTED, "nick"), "user ids"),
                           (HUB + "  extra: 1\n", "hub"), (HUB.replace("from: linear", "from: jira"), "hub.mirror.from")):
            with self.assertRaises(config.ConfigError) as caught:
                cfg(LINEAR + bad)
            self.assertIn(words, str(caught.exception), bad)
        with self.assertRaises(config.ConfigError) as caught:
            config.parse(fx.BUSINESS + HUB)
        self.assertIn("needs `tickets.linear`", str(caught.exception))

    def test_the_ghost_project_and_linears_teams_are_indexed(self):
        # The ghosts' project in Plane, and Linear's own teams (docs/sessions.md, "The tracker").
        self.assertEqual(trackerindex.projects_of(cfg(LINEAR + HUB)), [("plane", ("GHOST",)), ("linear", ("ENG", "OPS"))])
        self.assertEqual(trackerindex.projects_of(cfg()), [("linear", ("ENG", "OPS"))], "no hub: Linear's teams still, every title neutral")
        self.assertEqual(trackerindex.policy_of(cfg()), {"titles": "neutral", "trusted": []})
        hub = cfg(LINEAR + HUB).hub
        self.assertEqual(trackerindex.policy_of(cfg(LINEAR + HUB)), {"titles": hub.titles, "trusted": list(hub.trusted_authors)})


class MirrorItems(unittest.TestCase):
    def test_outcomes_only_with_their_ghost(self):
        updates = [trackers.update(uid(1), "t", "picked/app/1", "picked", [{"title": "GitHub: app#1", "url": "https://github.com/acme/app/issues/1"}]),
                   trackers.update(uid(2), "t", "merged/app/9", "done"), trackers.update(uid(3), "t", "refused/repo-missing/abc", "no"),
                   trackers.update(uid(4), "t", "waiting/abc", "wait"), trackers.update(uid(5), "t", "closed/app/2", "closed"),
                   trackers.update(uid(2), "t", "shipping/app/9/publish", "shipping"), trackers.update(uid(2), "t", "live/app/9", "live")]
        items = tickets_tick.mirror_items(updates, {uid(1): "deepwire", uid(2): "Not An Id"})
        # A merge is not the end (EXAMPLE-1233): merged and shipping are started, live is completed.
        self.assertEqual([(i["item"], i["ghost"], i["state"]) for i in items],
                         [(uid(1), "deepwire", "group:started"), (uid(2), None, "group:started"), (uid(5), None, "group:cancelled"),
                          (uid(2), None, "group:started"), (uid(2), None, "group:completed")])
        self.assertEqual(items[0]["links"], [{"title": "GitHub: app#1", "url": "https://github.com/acme/app/issues/1"}])


class Report(Steps):
    def write_plan(self):
        plan = os.path.join(self.dir, "plan.json")
        picked = trackers.update(uid(7), "11111111-1111-4111-8111-111111111112", "picked/app/501", "A ghost picked this up.")
        with open(plan, "w", encoding="utf-8") as handle:
            json.dump({"linear_updates": [picked], "linear_ghosts": {uid(7): "deepwire"}}, handle)
        return plan

    def test_the_report_mirrors_into_the_internal_workspace(self):
        plan = self.write_plan()
        self.broker.queue(200, {"schema": 1, "results": [{"item": uid(7), "key": "picked/app/501", "result": "posted"}]})
        self.broker.queue(200, {"schema": 1, "results": [{"item": uid(7), "key": "picked/app/501", "result": "mirrored"}]})
        printed = self.run_step("report", "linear", plan, os.path.join(self.dir, "none.json"), business=cfg(LINEAR + HUB))
        self.assertEqual([s["path"] for s in self.broker.seen], ["/v1/linear/updates", "/v1/hub/mirror"])
        sent = json.loads(self.broker.seen[1]["body"])
        self.assertEqual((sent["source"], sent["project"], sent["policy"]), ("linear", "GHOST", {"body": "link_only", "titles": "neutral",
                                                                                                 "trusted": [TRUSTED]}))
        self.assertEqual([(i["item"], i["ghost"], i["state"]) for i in sent["items"]], [(uid(7), "deepwire", "group:started")])
        self.assertIn("Internal workspace (acme-ghosts GHOST): 1 mirrored, 0 failed.", printed)

    def test_a_failed_item_says_why_in_the_brokers_codes(self):
        plan = self.write_plan()
        self.broker.queue(200, {"schema": 1, "results": [{"item": uid(7), "key": "picked/app/501", "result": "posted"}]})
        self.broker.queue(200, {"schema": 1, "results": [{"item": uid(7), "key": "picked/app/501", "result": "failed", "why": "upsert_405"}]})
        printed = self.run_step("report", "linear", plan, os.path.join(self.dir, "none.json"), business=cfg(LINEAR + HUB))
        self.assertIn("Internal workspace (acme-ghosts GHOST): 0 mirrored, 1 failed. Why: upsert_405 x1.", printed)

    def test_a_broker_without_the_mirror_only_warns(self):
        plan = self.write_plan()
        self.broker.queue(200, {"schema": 1, "results": [{"item": uid(7), "key": "picked/app/501", "result": "posted"}]})
        self.broker.queue(404, {"error": "not found"})
        printed = self.run_step("report", "linear", plan, os.path.join(self.dir, "none.json"), business=cfg(LINEAR + HUB))
        self.assertIn("::warning::the internal workspace was not told this tick", printed)
        self.assertIn("Linear: 1 update(s) posted", printed)

    def test_without_a_hub_nothing_is_mirrored(self):
        plan = self.write_plan()
        self.broker.queue(200, {"schema": 1, "results": []})
        self.run_step("report", "linear", plan, os.path.join(self.dir, "none.json"))
        self.assertEqual([s["path"] for s in self.broker.seen], ["/v1/linear/updates"])


if __name__ == "__main__":
    unittest.main()
