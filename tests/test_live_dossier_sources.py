"""Offline checks against the store's real declaration and mapping code."""

import json
import unittest
from pathlib import Path

from test_pagefile import store_pages


class LiveSources(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pages = store_pages()

    def widget(self, kind, source=None, mapping=None, options=None):
        raw = {"id": "work", "kind": kind, "title": "Work this week"}
        if source:
            raw["source"] = {"name": source}
        if mapping:
            raw["map"] = mapping
        if options:
            raw["options"] = options
        return self.pages.check_widget(raw, lambda text: text)

    def test_diagram_tracks_stages_and_counts_without_a_written_source(self):
        widget = self.widget("diagram", "store.flow")
        steps = [{"from": "Filed", "to": "Started: GPT", "count": 3}, {"from": "Started: GPT", "to": "Working", "count": 2}]
        drawing = self.pages.flow_diagram({"steps": steps})
        self.assertEqual(drawing["lang"], "d2")
        self.assertIn("direction: right", drawing["source"])
        self.assertIn('"Started: GPT"', drawing["source"])
        self.assertIn(" -> ", drawing["source"])
        self.assertIn(": 3", drawing["source"])
        self.assertEqual(drawing, self.pages.flow_diagram({"steps": steps[::-1]}))
        self.assertNotIn("Working", self.pages.flow_diagram({"steps": steps[:1]})["source"])
        self.assertNotIn("source", widget["options"])
        self.assertEqual(self.widget("diagram", options={"lang": "d2", "source": "a -> b"})["options"]["source"], "a -> b")
        for source, options in (("store.flow", {"lang": "d2", "source": "a -> b"}), ("store.stats", None), ("admin.work", None)):
            with self.subTest(source=source), self.assertRaises(self.pages.Invalid):
                self.widget("diagram", source, options=options)

    def test_visuals_map_store_rows_to_json(self):
        flow = self.widget("flow", "store.flow", {"select": "steps", "from": "from", "to": "to", "value": "count"})
        heat = self.widget("heatmap", "store.activity", {"select": "runs", "row": "day", "column": "hour", "value": "count"})
        story = self.widget("timeline", "store.shipped", {"select": "moments", "at": "at", "title": "title", "link": "link"})
        readings = [self.pages.apply_map(flow, {"steps": [{"from": "Reviewed", "to": "Merged", "count": 4}]}),
                    self.pages.apply_map(heat, {"runs": [{"day": "Mon", "hour": 0, "count": 3}]}),
                    self.pages.apply_map(story, {"moments": [{"at": "2026-12-10", "title": "Second"}, {"at": "2026-12-09", "title": "First"}]})]
        links, cells, moments = json.loads(json.dumps(readings, allow_nan=False))
        self.assertEqual(links["links"], [{"from": "Reviewed", "to": "Merged", "value": 4}])
        self.assertEqual(cells, {"x": [0], "y": ["Mon"], "cells": [[0, 0, 3]], "max": 3})
        self.assertEqual([moment["title"] for moment in moments["moments"]], ["First", "Second"])

    def test_gauge_selects_one_objective_and_excludes_cancelled_work(self):
        widget = self.widget("progress", "store.goals", {"select": "by_id.O2", "value": "done", "target": "total"}, {"look": "gauge"})
        goals = self.pages.goals_answer([{"id": "O1"}, {"id": "O2"}], [{"labels": ["O1"], "group": "completed"},
            {"labels": ["o2"], "group": "completed"}, {"labels": ["O2"], "group": "started"}, {"labels": ["O2"], "group": "cancelled"}])
        data = self.pages.apply_map(widget, goals)
        self.assertEqual((data["value"], data["target"], data["fraction"], data["band"]), (1, 2, 0.5, 1))

    def test_spark_keeps_the_latest_days_and_marks_gaps(self):
        widget = self.widget("list", "store.plans", {"select": "plans", "title": "name", "spark": "by_day", "spark_value": "used"})
        days = [{"used": num} for num in range(61)] + [{"used": None}]
        data = self.pages.apply_map(widget, {"plans": [{"name": "Lab", "by_day": days}]})
        self.assertEqual(data["items"][0]["spark"], list(range(2, 61)) + [None])
        with self.assertRaises(self.pages.Invalid):
            self.widget("list", "store.plans", {"select": "plans", "title": "name", "spark_value": "used"})

    def test_render_round_trips_as_a_ticket_backed_picture(self):
        options = {"ticket": "team/app#61", "name": "theme", "caption": "Dark theme"}
        widget = self.widget("render", options=options)
        self.assertEqual(widget, self.widget("picture", options=options))
        self.assertEqual(self.pages.check_widget(widget, lambda text: text), widget)
        with self.assertRaises(self.pages.Invalid):
            self.widget("picture", options={**options, "items": []})

    def test_guide_distinguishes_all_live_visuals(self):
        guide = (Path(__file__).parents[1] / "prompts" / "page-guide.md").read_text(encoding="utf-8")
        rows = [line for line in guide.splitlines() if line.startswith("| ")]
        for kind, term in (("diagram", "store.flow"), ("flow", "stage"), ("heatmap", "hour"), ("timeline", "order"),
                           ("progress", "gauge"), ("list", "spark"), ("picture", "options.ticket")):
            with self.subTest(kind=kind):
                self.assertTrue(any(f"`{kind}`" in row and term in row for row in rows))
