"""The tracker's catalog on the tick's side (scripts/agentlib/trackercatalog.py;
docs/tickets.md "The tracker's catalog"): shaped strictly from the broker's
document, flattened for ticketshape.apply_catalog with the ghost roster,
carried into a scheduled job's tracker snapshot, and the create route's
`fields` and labels as trackeritems.item makes them.

    python3 -m unittest discover -s tests -v
"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import ticketshape, trackercatalog, trackeritems, trackerread  # noqa: E402

CATALOG = {
    "modules": [{"name": "Ghost engine & store", "status": "in-progress", "start": "2026-11-01", "target": "2026-12-31", "about": "The engine."},
                {"name": "", "status": ""}, "not a module"],
    "cycles": [{"name": "Week of 2026-11-30", "start": "2026-11-30", "end": "2026-12-06", "when": "current"},
               {"name": "Week of 2026-12-07", "start": "2026-12-07", "end": "2026-12-13", "when": "next"},
               {"name": "Odd", "start": "yesterday", "end": None, "when": "whenever"}],
    "labels": [{"name": "engine", "about": "The ghost engine.\u0007"}, {"name": "x" * 80}],
    "estimates": ["S", "M", "L", "XL", "huge one"],
    "refs": ["ACME-12", "bromi-3", "ACME-0"],
}


class Catalog(unittest.TestCase):
    def test_shape_keeps_names_dates_and_refs_only(self):
        shaped = trackercatalog.shape(CATALOG)
        self.assertEqual([m["name"] for m in shaped["modules"]], ["Ghost engine & store"])
        self.assertEqual(shaped["cycles"][2], {"name": "Odd", "start": None, "end": None, "when": "later"})
        self.assertEqual(shaped["labels"][0], {"name": "engine", "about": "The ghost engine."})
        self.assertEqual(len(shaped["labels"][1]["name"]), 50)
        self.assertEqual((shaped["estimates"], shaped["refs"]), (["S", "M", "L", "XL"], ["ACME-12"]))
        for bad in (None, [], {"modules": []}, dict(CATALOG, refs="ACME-1")):
            self.assertIsNone(trackercatalog.shape(bad), bad)

    def test_of_a_document_and_flat_for_the_shape_check(self):
        document = {"projects": [{"identifier": "OTHER", "catalog": None}, {"identifier": "ACME", "catalog": CATALOG}]}
        self.assertIsNone(trackercatalog.of_document(document, "OTHER"))
        self.assertIsNone(trackercatalog.of_document(None, "ACME"))
        flat = trackercatalog.flat(trackercatalog.of_document(document, "ACME"), ["VESPER", "scout", ""])
        self.assertEqual(flat, {"modules": ["Ghost engine & store"], "labels": ["engine", "x" * 50], "estimates": ["S", "M", "L", "XL"], "refs": ["ACME-12"],
                                "roster": ["VESPER", "scout"], "cycles": ["current", "next"]})
        self.assertIsNone(trackercatalog.flat(None))

    def test_a_cycle_the_tracker_lacks_is_dropped_and_said(self):
        ticket = dict(ticketshape.normal(), title="t", why="w", acceptance="a", kind="fix", repo="app", size=10, evidence=["app#1"], cycle="next")
        flat = trackercatalog.flat(trackercatalog.shape(dict(CATALOG, cycles=[CATALOG["cycles"][0]])), [])
        made, notes = ticketshape.apply_catalog(ticket, flat)
        self.assertEqual(made["cycle"], "")
        self.assertTrue(any("no such cycle" in note for note in notes))
        made, notes = ticketshape.apply_catalog(ticket, trackercatalog.flat(trackercatalog.shape(CATALOG), []))
        self.assertEqual((made["cycle"], notes), ("next", []))

    def test_the_snapshot_keeps_the_catalog_for_the_model(self):
        document = {"schema": 1, "kind": "plane", "workspace": "bromigos", "projects": [{"identifier": "ACME", "id": "x", "items": [], "catalog": CATALOG}]}
        shaped = trackerread.shape(document)
        self.assertEqual(shaped["projects"][0]["catalog"]["refs"], ["ACME-12"])
        with tempfile.TemporaryDirectory() as tmp:
            text = trackerread.write_into(tmp, {"trackers": [shaped], "could_not_fetch": []})
        self.assertIn("A project's `catalog` is what a ticket may name there", text)
        old = trackerread.shape(dict(document, projects=[{"identifier": "ACME", "id": "x", "items": []}]))
        self.assertNotIn("catalog", old["projects"][0])


class CreateItems(unittest.TestCase):
    def make(self, labels=(), fields=None):
        return trackeritems.item("ghost/1/author/1", "ACME", "A title of a ticket", "text", labels, "", None, fields)

    def test_fields_are_sent_only_when_there_are_any(self):
        self.assertNotIn("fields", self.make())
        made = self.make(["engine", "roadmap", "from:app#7"], {"module": "Ghost engine & store", "cycle": "next", "estimate": "M", "parent": "ACME-12",
                                                               "due": "2026-12-15"})
        self.assertEqual(made["fields"]["parent"], "ACME-12")
        self.assertEqual(trackeritems.fields_of({"module": "M", "cycle": "", "estimate": "S", "labels": ["x"]}), {"module": "M", "estimate": "S"})

    def test_what_an_item_may_never_carry(self):
        for labels in (["ghost-ready"], ["agent-ready"], ["agent-filed"], ["meeting:soon"], ["board:done"], ["from:"], ["<b>"], ["a"] * 8):
            self.assertIsNone(self.make(labels), labels)
        for fields in ({"cycle": "later"}, {"estimate": "huge one"}, {"parent": "bromi-1"}, {"due": "2026-13-01"}, {"assignee": "x"}, {"module": "a\nb"},
                       {"module": ""}):
            self.assertIsNone(self.make([], fields), fields)


if __name__ == "__main__":
    unittest.main()
