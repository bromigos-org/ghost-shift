"""Starting work from the Plane item itself, with no GitHub issue copy
(docs/plane.md, "Starting from the item", P4b 3c-3): behind
`tickets.plane.direct` (off by default), and only when the broker read one
item by its reference this tick, a member's hand-over starts a work run with
`issue` 0 and the item's subject; the copy is the fallback otherwise.

Run: python3 -m unittest discover -s tests -p test_plane_direct.py
"""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

import fake_github as fx
from fake_actor import ActorFixture
from fake_github import EPOCH

from agentlib import config, markers, planeitem, trackers
from agentlib.github import GitHubError

import test_plane
from test_plane import PLANE, document, item

DIRECT = PLANE.replace("    per_tick: 2\n", "    per_tick: 2\n    direct: true\n")


def direct_cfg(text: str = DIRECT):
    return config.parse(fx.BUSINESS + text)


def with_route(doc: dict, route=True) -> dict:
    return dict(doc, item_route=route) if route is not None else doc


class Config(unittest.TestCase):
    def test_direct_is_off_unless_on_and_a_boolean(self):
        self.assertFalse(test_plane.cfg().plane.direct)
        self.assertTrue(direct_cfg().plane.direct)
        with self.assertRaises(config.ConfigError):
            direct_cfg(PLANE.replace("    per_tick: 2\n", "    per_tick: 2\n    direct: yes please\n"))


class Planner(test_plane.Base):
    def setUp(self):
        super().setUp()
        self.cfg = direct_cfg()

    def work(self, p):
        return [a for a in p["actions"] if a["type"] == "work"]

    def test_a_handed_over_item_starts_from_itself_with_no_copy(self):
        p = self.plan(doc=with_route(document(item())))
        self.assertEqual(self.filed(p), [], "no issue copy is filed")
        (action,) = self.work(p)
        (one,), _ = trackers.PLANE.parse_items(document(item()), self.cfg.plane)
        _title, _body, task = planeitem.run_task(one, self.cfg.plane.ready_label)
        self.assertEqual((action["repo"], action["issue"], action["subject"], action["mode"], action["attempt"], action["task_hash"], action["label_number"]),
                         ("app", 0, "plane:ACME-7", "new", 1, task.fingerprint, 0))
        self.assertEqual(action["epoch"], markers.epoch_of(markers.parse_time(item()["ready_by"]["at"])))
        (update,) = [u for u in p["plane_updates"] if u["key"].startswith("direct/")]
        self.assertEqual(update["key"], f"direct/{task.fingerprint}")
        self.assertIn("from this item itself", update["text"])

    def test_without_the_route_or_the_switch_the_copy_is_filed(self):
        for doc, cfg_ in ((with_route(document(item()), False), self.cfg), (with_route(document(item()), None), self.cfg),
                          (with_route(document(item())), test_plane.cfg())):
            with self.subTest(route=doc.get("item_route"), direct=cfg_.plane.direct):
                p = self.plan(doc=doc, cfg_=cfg_)
                self.assertEqual(len(self.filed(p)), 1)
                self.assertEqual(self.work(p), [])

    def test_an_item_started_in_this_hand_over_is_not_started_again(self):
        epoch = markers.epoch_of(markers.parse_time(item()["ready_by"]["at"]))
        line = markers.run_marker("start", "app", 0, epoch, "new", 1, "c" * 32, run=fx.TICK_RUN, subject="plane:ACME-7")
        self.gh.run_ledger(fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago(minutes=3)))
        p = self.plan(doc=with_route(document(item())))
        self.assertEqual((self.filed(p), self.work(p)), ([], []))

    def test_another_items_start_does_not_hold_this_one(self):
        epoch = markers.epoch_of(markers.parse_time(item()["ready_by"]["at"]))
        line = markers.run_marker("start", "app", 0, epoch, "new", 1, "c" * 32, run=fx.TICK_RUN, subject="plane:ACME-8")
        self.gh.run_ledger(fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago(minutes=3)))
        p = self.plan(doc=with_route(document(item())))
        self.assertEqual(len(self.work(p)), 1)


class Act(ActorFixture, unittest.TestCase):
    def action(self, **over):
        return self.work_action(**{"issue": 0, "label_number": 0, "subject": "plane:ACME-7", "attempt": 1, **over})

    def test_a_start_from_the_item_labels_no_issue_and_names_the_subject(self):
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            self.actor.run({"actions": [self.action()]})
        self.assertEqual(self.write.log, [], "no issue is labelled")
        ((_, workflow, _ref, inputs),) = self.control.did("dispatch")
        self.assertEqual((workflow, inputs["issue"], inputs["subject"]), ("work.yml", "0", "plane:ACME-7"))
        comments = [{"body": e[3], "user": {"login": fx.ACTIONS_BOT}} for e in self.control.did("comment")]
        (line,) = markers.run_entries(comments, fx.ACTIONS_BOT)
        self.assertEqual((line["kind"], line["issue"], line.get("subject")), ("start", 0, "plane:ACME-7"))
        self.assertIn("app plane:ACME-7: start", self.control.did("comment")[0][3])
        self.assertEqual(self.actor.failed, 0)

    def test_issue_0_without_a_subject_or_a_subject_with_an_issue_starts_nothing(self):
        for over in ({"subject": ""}, {"issue": 7, "label_number": 7}, {"subject": "plane:acme-7"}, {"mode": "fix", "pr": 12}):
            self.setUp()
            with self.subTest(over=over), mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
                self.actor.run({"actions": [self.action(**over)]})
                self.assertEqual(self.control.did("dispatch"), [])
                self.assertEqual(self.actor.failed, 1)

    def test_a_refused_dispatch_takes_the_start_back_by_its_subject(self):
        self.control.fail["dispatch"] = GitHubError(422, "POST", "x", "no")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            self.actor.run({"actions": [self.action()]})
        comments = [{"body": e[3], "user": {"login": fx.ACTIONS_BOT}} for e in self.control.did("comment")]
        kinds = [(line["kind"], line.get("subject")) for line in markers.run_entries(comments, fx.ACTIONS_BOT)]
        self.assertEqual(kinds, [("start", "plane:ACME-7"), ("cancel", "plane:ACME-7")])
        self.assertEqual(self.write.log, [])


class Fetch(test_plane.Steps):
    def test_the_tick_asks_once_whether_the_broker_reads_one_item(self):
        self.broker.queue(200, document(item()))
        self.broker.queue(200, document(item()))
        with mock.patch.object(test_plane.plane_tick.policies, "load", side_effect=OSError):
            printed = self.run_step("fetch", self.file, business=direct_cfg())
        self.assertIn("Starting from the item: on", printed)
        self.assertEqual([seen["path"] for seen in self.broker.seen], ["/v1/plane/items", "/v1/plane/item"])
        self.assertEqual(json.loads(self.broker.seen[1]["body"]), {"ref": "ACME-7", "label": "ghost-ready"})
        with open(self.file) as handle:
            self.assertIs(json.load(handle)["item_route"], True)

    def test_a_broker_from_before_the_route_files_copies(self):
        self.broker.queue(200, document(item()))
        self.broker.queue(404, {"error": "not found"})
        with mock.patch.object(test_plane.plane_tick.policies, "load", side_effect=OSError):
            printed = self.run_step("fetch", self.file, business=direct_cfg())
        self.assertIn("copies are filed instead", printed)
        with open(self.file) as handle:
            self.assertIs(json.load(handle)["item_route"], False)

    def test_without_the_switch_nothing_more_is_asked(self):
        self.broker.queue(200, document(item()))
        with mock.patch.object(test_plane.plane_tick.policies, "load", side_effect=OSError):
            self.run_step("fetch", self.file)
        self.assertEqual([seen["path"] for seen in self.broker.seen], ["/v1/plane/items"])
        with open(self.file) as handle:
            self.assertNotIn("item_route", json.load(handle))


# test_plane's own tests run there, not again here.
for _cls in (Planner, Fetch):
    for _name in dir(_cls.__mro__[1]):
        if _name.startswith("test_") and _name not in vars(_cls):
            setattr(_cls, _name, None)
del _cls, _name

del EPOCH


if __name__ == "__main__":
    unittest.main()
