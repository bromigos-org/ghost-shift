"""Gauges on a job's own page, and the Dossiers that carry the live visual kinds (ticket 770, the agents part
ticket 5761; docs/pages.md, "Gauges, sparklines and renders").

A job's page file may hold a gauge over the store's `store.goals`, checked as the store checks it (the same map, the
same bands), so a file the store would refuse is refused before a run sends it. The Fleet plan Dossier keeps its
architecture diagram and the week's work as a flow; the Overnight Dossier keeps its heatmap."""
import json
import os
import sys
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import pagefile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from test_pagefile import STORE_KEEPS, store_pages, store_screen  # noqa: E402

GAUGE = {"id": "goal", "kind": "progress", "title": "The first goal", "size": "compact",
         "hint": "Tickets done of all tickets labelled with the company's first goal. Empty when no ticket carries its label.",
         "source": {"name": "store.goals"}, "map": {"select": "lead", "value": "done", "target": "total"},
         "options": {"look": "gauge", "bands": [0.5, 0.8], "goal": "The first goal in the goals file", "format": "count"}}


def page(*widgets):
    return {"schema": 1, "title": "Goals tonight", "widgets": [*widgets, {"id": "note", "kind": "note", "title": "Tonight"}]}


class GaugeOnAJobsPage(unittest.TestCase):
    def test_live_diagram_round_trips_without_a_fixed_drawing(self):
        source = {"name": "store.flow", "params": {"days": 14}}
        widget = {"id": "route", "title": "Routes", "kind": "diagram", "source": source, "options": {"caption": "Work paths"}}
        checked = pagefile.check(page(widget), "work-paths")
        body = pagefile.save_body(checked, "work-paths", "Routes this week.", "work-paths-1", "this run")
        saved = store_pages().check_declaration(body, store_screen().Screen(STORE_KEEPS))["widgets"][0]
        self.assertEqual((saved["source"], saved["options"]), (source, widget["options"]))
        for bad in (dict(widget, options={"source": "a -> b"}), dict(widget, source={"name": "store.activity"}),
                    dict(widget, source={"name": "store.flow", "params": {"days": 7.0}})):
            with self.subTest(bad=bad), self.assertRaises(pagefile.PageFileError):
                pagefile.check(page(bad), "work-paths")

    def test_the_file_and_the_store_agree_on_looks_and_bands(self):
        """Each look and each count of bands: a file the check takes, the store takes; one it refuses, the store refuses."""
        store, screen = store_pages(), store_screen().Screen(STORE_KEEPS)

        def store_takes(widget) -> bool:
            body = {"schema": 1, "title": "Goals tonight", "widgets": [widget]}
            try:
                store.check_declaration(body, screen)
            except store.Invalid:
                return False
            return True

        def file_takes(widget) -> bool:
            try:
                pagefile.check(page(widget), "goals-tonight")
            except pagefile.PageFileError:
                return False
            return True

        cases = [{**GAUGE, "options": {"look": look}} for look in ("meter", "coins", "gauge", "dial")]
        cases += [{**GAUGE, "options": {"look": "gauge", "bands": [round(0.2 * (n + 1), 1) for n in range(count)]}} for count in (1, 2, 3, 4)]
        verdicts = [(w["options"], file_takes(w), store_takes(w)) for w in cases]
        for options, by_file, by_store in verdicts:
            with self.subTest(options=options):
                self.assertEqual(by_file, by_store)
        self.assertEqual([v[1] for v in verdicts], [True, True, True, False, True, True, True, False],
                         "the three looks and one to three bands are taken; an unknown look and a fourth band are refused")
        self.assertIn("store.goals", store.STORE_SOURCES)

    def test_a_gauge_the_store_takes(self):
        checked = pagefile.check(page(GAUGE), "goals-tonight")
        self.assertEqual(checked["widgets"][0]["options"]["bands"], [0.5, 0.8])
        body = pagefile.save_body(checked, "goals-tonight", "On track.", "goals-tonight-1", "this run")
        declaration = store_pages().check_declaration(body, store_screen().Screen(STORE_KEEPS))
        self.assertEqual([(w["kind"], w["options"].get("look")) for w in declaration["widgets"]], [("progress", "gauge"), ("note", None)])
        self.assertEqual(pagefile.lint(page(GAUGE)), [])

    def test_what_the_store_would_refuse_refuses_the_file(self):
        for widget, words in (({**GAUGE, "options": {"look": "gauge", "bands": [0.9, 0.1]}}, "options.bands"),
                              ({**GAUGE, "options": {"look": "coins", "bands": [0.5]}}, "only on a gauge"),
                              ({**GAUGE, "options": {"look": "dial"}}, "or gauge"),
                              ({**GAUGE, "map": {"select": "lead"}}, "map names value")):
            with self.subTest(widget=widget), self.assertRaises(pagefile.PageFileError) as caught:
                pagefile.check(page(widget), "goals-tonight")
            self.assertIn(words, str(caught.exception))


class TheDossiers(unittest.TestCase):
    def load(self, name):
        path = os.path.join(ROOT, "pages", f"{name}.json")
        if not os.path.isfile(path):
            self.skipTest(f"an engine copy without the business's {name} page")
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)

    def test_fleet_plan_shows_its_architecture_and_the_weeks_work(self):
        data = self.load("fleet-plan")
        kinds = {w["kind"]: w for w in pagefile.check(data, "fleet-plan")["widgets"]}
        self.assertIn("diagram", kinds)
        self.assertEqual(kinds["flow"]["source"]["name"], "store.flow")

    def test_overnight_shows_when_the_ghosts_work(self):
        data = self.load("overnight")
        kinds = {w["kind"]: w for w in pagefile.check(data, "overnight")["widgets"]}
        self.assertEqual(kinds["heatmap"]["source"]["name"], "store.activity")


if __name__ == "__main__":
    unittest.main()
