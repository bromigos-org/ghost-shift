"""A handoff record's labels by name (docs/plane.md, "The handoff record"; P4b, 3c-5).

A ghost that stops writes its handoff record on its Plane item, and the item
carries `handoff` and one `stop:<reason>` label. The tick sends them as an
update's `labels`; the broker adds them once the comment is on the item, makes
them when missing (system labels), and a new `stop:` label replaces the item's
other one. Its items say `add_labels: true`, so a tick sends them only then."""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import test_broker as base  # noqa: E402
import test_groom_backlog as G  # noqa: E402


def setUpModule():
    base.setUpModule()


def shaped(n, labels, key="handoff/" + "a" * 16, text="Handoff record (coder, attempt 1)\n\nStatus: failed\nStop: ci"):
    return broker.parse_plane_updates(json.dumps({"updates": [{"project": G.PROJECT, "item": G.wid(n), "key": key, "links": [], "state": "",
                                                               "text": text, "labels": labels}]}).encode())


class Parse(unittest.TestCase):
    def test_only_the_handoff_labels_by_name(self):
        (update,) = shaped(1, ["handoff", "stop:ci"])
        self.assertEqual(update["labels"], ["handoff", "stop:ci"])
        self.assertEqual(shaped(1, [])[0]["labels"], [])
        for bad in (["ghost-ready"], ["stop:nope"], ["handoff", "stop:ci", "stop:quota"], ["stop:ci", "stop:quota"], "handoff",
                    ["handoff", "handoff"], [7], ["<b>"]):
            self.assertIsNone(shaped(1, bad), bad)

    def test_the_reasons_are_the_engines(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"))
        from agentlib import planeitem
        self.assertEqual(broker.STOP_REASONS, planeitem.STOP_REASONS)

    def test_they_are_system_labels(self):
        self.assertTrue(broker.system_label("handoff") and broker.system_label("stop:turn_limit"))
        self.assertFalse(broker.system_label("stop:whatever"))


class Apply(unittest.TestCase):
    setUp = G.Backlog.setUp

    def names(self, n):
        return sorted(self.plane.labels[label] for label in self.plane.items[G.wid(n)]["labels"])

    def test_made_when_missing_and_added_after_the_comment(self):
        self.plane.add(1, labels=[G.REPO_APP])
        result = self.desk.updates("example", shaped(1, ["handoff", "stop:ci"]))[0]
        self.assertEqual((result["result"], result["labels"]), ("posted", "ok"), result)
        self.assertEqual(self.names(1), ["handoff", "repo:app", "stop:ci"], "the item's other labels stay")
        result = self.desk.updates("example", shaped(1, ["handoff", "stop:ci"]))[0]
        self.assertEqual((result["result"], result["labels"]), ("present", "unchanged"), "sent again: nothing changes")

    def test_a_new_stop_replaces_the_old_one(self):
        self.plane.add(1)
        self.desk.updates("example", shaped(1, ["handoff", "stop:ci"]))
        result = self.desk.updates("example", shaped(1, ["handoff", "stop:quota"], key="handoff/" + "b" * 16, text="Handoff record (coder, attempt 2)"))[0]
        self.assertEqual((result["result"], result["labels"]), ("posted", "ok"), result)
        self.assertEqual(self.names(1), ["handoff", "stop:quota"])
        made = [name for name in self.plane.labels.values() if name.startswith("stop:")]
        self.assertEqual(sorted(made), ["stop:ci", "stop:quota"], "each made once in the project")

    def reader_says(self, label, key):
        """As VECTOR's seat puts a label on (seatwrites.py): the update's `ready`."""
        update = broker.parse_plane_updates(json.dumps({"updates": [{"project": G.PROJECT, "item": G.wid(1), "key": f"seat/{key * 32}", "links": [],
                                                                     "state": "", "text": "Read.", "ready": label}]}).encode())
        return self.desk.updates("example", update)[0]["ready"]

    def test_what_a_drafts_reader_says_is_made_when_missing_and_replaced(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"))
        from agentlib import generalwords
        self.plane.add(1, labels=[G.REPO_APP])
        self.assertEqual(self.reader_says(generalwords.CLEAN, "a"), "ok")
        self.assertEqual(self.names(1), ["draft:clean", "repo:app"])
        self.assertEqual(self.reader_says(generalwords.CLEAN, "b"), "unchanged")
        self.assertEqual(self.reader_says(generalwords.PRIVATE, "c"), "ok")
        self.assertEqual(self.names(1), ["draft:private", "repo:app"], "one of the two, the newest")
        for other in ("draft:maybe", "docs"):
            self.assertEqual(self.reader_says(other, "d" if other == "docs" else "e"), "no_label", "every other label is found, never made")
        self.assertEqual(self.names(1), ["draft:private", "repo:app"])

    def test_no_labels_no_change(self):
        self.plane.add(1, labels=[G.REPO_APP])
        result = self.desk.updates("example", shaped(1, []))[0]
        self.assertNotIn("labels", result)
        self.assertEqual(self.names(1), ["repo:app"])

    def test_the_items_say_they_take_labels(self):
        self.plane.add(1)
        doc = self.desk.items("example", ("ACME",), "ghost-ready", accounts={"ghosts": "ghosts@ghosts.acme.invalid"}, start=("ghosts",), backlog=True)
        self.assertIs(doc["add_labels"], True)


if __name__ == "__main__":
    unittest.main()
