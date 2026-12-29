"""A ticket's size in Plane (ticket 367; tracker.md, "Size"; agentlib/trackeritems.py
`sized`, scripts/tickets_tick.py `create`).

Plane 1.5.1's public API serves no estimates: the broker answers a create's
`estimate` field `unsupported` and drops it (broker.py `_fields`; proved against
the real Plane in broker/tests/plane_e2e.py, "the estimate said unsupported").
So the tick sends a Plane item's estimate as the label `size:<S|M|L|XL>`, which
the broker makes when the project lacks it, and the store's card reads it
back (sessions/tests/test_tracker_size.py). Linear keeps its real estimate.

What the broker is sent is read by the broker's own parser
(`parse_create_request`), so nothing here passes that the real route refuses;
the Plane behind the broker is broker/tests/test_triage_move.py's stand-in,
whose label route is the one the real Plane serves (`POST projects/<id>/labels/`
with a name: broker/tests/plane_e2e.py, where the triage labels are made that way).
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import fake_github as fx

import tickets_tick
from agentlib import trackeritems, trackers, worth

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "broker"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "broker", "tests"))

import broker  # noqa: E402
import test_triage_move as moving  # noqa: E402


def item(key="lead/" + "a" * 32, labels=("repo:app",), fields=None):
    made = {"key": key, "project": "BROMI", "title": "Fix the pricing page", "text": "Why: it is slow.", "labels": list(labels), "assignee": "",
            "link": None}
    if fields is not None:
        made["fields"] = fields
    return made


class Sized(unittest.TestCase):
    def test_the_scale(self):
        self.assertEqual(trackeritems.SIZES, ("S", "M", "L", "XL"))
        self.assertEqual([trackeritems.size_label(v) for v in ("S", "m", " L ", "XL", "XXL", "3", "", None)],
                         ["size:S", "size:M", "size:L", "size:XL", "", "", "", ""])
        self.assertEqual(tuple(worth.SIZE), trackeritems.SIZES, "the lead's worth reads the same scale")
        self.assertEqual(worth.facts_in(["size:XL"]).size, "XL")

    def test_plane_gets_the_label_and_not_the_field(self):
        made = trackeritems.sized(item(fields={"estimate": "M", "due": "2026-12-31"}), "plane")
        self.assertEqual((made["labels"], made["fields"]), (["repo:app", "size:M"], {"due": "2026-12-31"}))
        made = trackeritems.sized(item(fields={"estimate": "XL"}), "plane")
        self.assertEqual(made["labels"], ["repo:app", "size:XL"])
        self.assertNotIn("fields", made, "no field left: none sent")

    def test_linear_keeps_its_estimate(self):
        given = item(fields={"estimate": "3"})
        self.assertIs(trackeritems.sized(given, "linear"), given)
        given = item(fields={"estimate": "M"})
        self.assertIs(trackeritems.sized(given, "linear"), given)

    def test_nothing_is_guessed(self):
        for given in (item(), item(fields={}), item(fields={"estimate": "3"}), item(fields={"due": "2026-12-31"})):
            self.assertIs(trackeritems.sized(given, "plane"), given)
        over = item(labels=[f"l{n}" for n in range(trackeritems.MAX_LABELS + 1)], fields={"estimate": "S"})
        self.assertIs(trackeritems.sized(over, "plane"), over, "past what the broker takes (no item() makes one): left as it was")

    def test_an_item_full_of_labels_still_gets_its_size(self):
        """item() holds an item to MAX_LABELS; the broker's create route takes
        one more (broker.py MAX_CREATE_LABELS), the room the size label goes in."""
        full = trackeritems.item("lead/" + "a" * 32, "BROMI", "Fix the pricing page", "Why: it is slow.",
                                 [f"l{n}" for n in range(trackeritems.MAX_LABELS)], fields={"estimate": "S"})
        self.assertIsNotNone(full)
        made = trackeritems.sized(full, "plane")
        self.assertEqual(made["labels"][-1], "size:S")
        self.assertNotIn("fields", made, "no estimate for Plane to drop")

    def test_a_size_label_it_has_stays(self):
        made = trackeritems.sized(item(labels=["size:L"], fields={"estimate": "S"}), "plane")
        self.assertEqual(made["labels"], ["size:L"])
        self.assertNotIn("fields", made)


class Create(unittest.TestCase):
    def step(self, source, wanted):
        """What the broker's own parser makes of each batch the create step sends."""
        parsed = []

        def call(broker_url, path, body, most):
            items = broker.parse_create_request(body)
            self.assertIsNotNone(items, f"the broker refuses the batch: {body[:300]!r}")
            parsed.extend(items)
            return 200, {"results": [{"key": i["key"], "result": "created"} for i in items]}

        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "tracker-create.json"), "w") as handle:
                json.dump({"items": [{"kind": source.kind, "item": made} for made in wanted]}, handle)
            plan = os.path.join(directory, "plan.json")
            with open(plan, "w") as handle:
                json.dump({"tracker_resend": [{"kind": source.kind, "item": item(key="lead/" + "c" * 32, fields={"estimate": "L"})}]}, handle)
            with mock.patch.object(tickets_tick, "_call", call), mock.patch.object(tickets_tick, "_broker", lambda c, s: "http://broker:8080"), \
                    mock.patch.object(tickets_tick.config, "load", lambda: fx.cfg()):
                tickets_tick.create(source, plan, directory)
        return {made["key"]: made for made in parsed}

    def test_create_sends_the_size_as_a_label_to_plane(self):
        sent = self.step(trackers.PLANE, [item(fields={"estimate": "M", "due": "2026-12-31"}), item(key="lead/" + "b" * 32)])
        first = sent["lead/" + "a" * 32]
        self.assertIn("size:M", first["labels"])
        self.assertEqual(first["fields"], {"due": "2026-12-31"}, "no estimate for Plane to drop")
        self.assertFalse([name for name in sent["lead/" + "b" * 32]["labels"] if name.startswith("size:")], "no size, no label")
        self.assertIn("size:L", sent["lead/" + "c" * 32]["labels"], "an item sent again gets it too")

    def test_create_sends_the_size_of_an_item_full_of_labels(self):
        full = item(key="lead/" + "d" * 32, labels=[f"l{n}" for n in range(trackeritems.MAX_LABELS)], fields={"estimate": "XL"})
        sent = self.step(trackers.PLANE, [full])["lead/" + "d" * 32]
        self.assertEqual([name for name in sent["labels"] if name.startswith(("l", "size:"))], [*full["labels"], "size:XL"],
                         "the broker's own parser takes the batch with it")
        self.assertNotIn("estimate", sent.get("fields") or {})

    def test_create_sends_linear_its_estimate(self):
        sent = self.step(trackers.LINEAR, [item(fields={"estimate": "M"})])
        first = sent["lead/" + "a" * 32]
        self.assertEqual(first["fields"], {"estimate": "M"})
        self.assertFalse([name for name in first["labels"] if name.startswith("size:")])


class BrokerMakesIt(unittest.TestCase):
    """The broker as it is: the item it creates in Plane carries the size label, made when missing."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        os.makedirs(os.path.join(self.dir.name, "example", "ghosts"))
        with open(os.path.join(self.dir.name, "example", broker.PLANE_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(moving.SHARED + "\n")
        self.plane = moving.Plane()
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": moving.URL, "workspace": "acme", "web": "https://plane.example"}}}),
                                          {"example"})
        self.desk = broker.PlaneDesk(sites, self.dir.name, send=self.plane, clock=lambda: 1800000000.0, monotonic=lambda: 0.0)

    def test_a_new_item_gets_its_size_label(self):
        for size in ("S", "M", "L"):
            made = trackeritems.sized(dict(item(key=f"lead/{size.lower() * 32}", labels=[], fields={"estimate": size}), project="ACME"), "plane")
            (parsed,) = broker.parse_create_request(json.dumps({"items": [made]}).encode())
            (result,) = self.desk.create("example", [parsed], 10)
            self.assertEqual((result["result"], result["labels"]), ("created", "ok"), result)
            created = next(d for d in self.plane.all_items() if d["id"] == result["id"])
            self.assertIn(f"size:{size}", [self.plane.labels[label] for label in created["labels"]])
            self.assertNotIn("fields", result, "no estimate sent, none said unsupported")


if __name__ == "__main__":
    unittest.main()
