"""Flows, heatmaps and timelines (docs/pages.md, "Flows, heatmaps and
timelines"; EXAMPLE-770, part): rows of a source mapped into a Sankey (pairs
added up, no loops, no back-and-forth), a heatmap (axes in the order first
seen, cells added up) and a timeline (moments oldest first, links only when
they are https or the app's own); a map that names a missing field is
broken, never a crash. No database."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, fleet_event  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402


def same(text: str) -> str:
    return text


def widget(kind, map_):
    return P.check_widget({"id": "v", "kind": kind, "title": "V", "source": {"name": "admin.x"}, "map": map_}, same)


class Visual(unittest.TestCase):
    def test_a_flow(self):
        rows = {"steps": [{"a": "filed", "b": "started", "n": 10}, {"a": "started", "b": "merged", "n": 6}, {"a": "started", "b": "stopped", "n": 3},
                          {"a": "filed", "b": "started", "n": 2}, {"a": "merged", "b": "merged", "n": 1}, {"a": "stopped", "b": "started", "n": 1},
                          {"a": "x", "b": "y", "n": 0}]}
        data = P.apply_map(widget("flow", {"select": "steps", "from": "a", "to": "b", "value": "n"}), rows)
        self.assertEqual(data["nodes"], ["filed", "started", "merged", "stopped"])
        self.assertIn({"from": "filed", "to": "started", "value": 12}, data["links"], "the same pair added up")
        self.assertNotIn("stopped", [l["from"] for l in data["links"]], "a pair both ways is left out: a Sankey has no loops")

    def test_a_heatmap(self):
        rows = {"cells": [{"day": "Mon", "hour": 9, "runs": 3}, {"day": "Mon", "hour": 10, "runs": 1}, {"day": "Tue", "hour": 9, "runs": 2},
                          {"day": "Mon", "hour": 9, "runs": 1}, {"day": None, "hour": 1, "runs": 1}]}
        data = P.apply_map(widget("heatmap", {"select": "cells", "column": "hour", "row": "day", "value": "runs"}), rows)
        self.assertEqual((data["x"], data["y"], data["max"]), ([9, 10], ["Mon", "Tue"], 4))
        self.assertIn([0, 0, 4], data["cells"])

    def test_a_timeline(self):
        rows = {"events": [{"at": "2026-12-02T18:00:00Z", "what": "Merged", "url": "https://github.com/x/y/pull/1"},
                           {"at": "2026-12-01T09:00:00Z", "what": "Filed", "url": "javascript:alert(1)"}]}
        data = P.apply_map(widget("timeline", {"select": "events", "at": "at", "title": "what", "link": "url"}), rows)
        self.assertEqual([m["title"] for m in data["moments"]], ["Filed", "Merged"])
        self.assertEqual([m["link"] for m in data["moments"]], [None, "https://github.com/x/y/pull/1"])

    def test_maps_that_do_not_fit(self):
        with self.assertRaises(P.Missing):
            P.apply_map(widget("flow", {"select": "steps", "from": "nope", "to": "b", "value": "n"}), {"steps": [{"a": 1, "b": 2, "n": 1}]})
        with self.assertRaises(P.Invalid):
            widget("heatmap", {"select": "cells", "column": "hour"})
        with self.assertRaises(P.Invalid):
            P.check_widget({"id": "v", "kind": "timeline", "title": "V", "map": {"select": "e", "at": "at", "title": "t"}}, same)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class StoreSources(T.DatabaseCase):
    """`store.activity` and `store.flow` from the store's own events."""

    def test_activity_and_flow(self):
        tenant = self.config.tenants["bromigos"]
        at = (datetime.now(timezone.utc) - timedelta(days=1)).replace(microsecond=0)
        stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        events = []
        for n, family in ((7701, "gpt"), (7702, None)):
            payload = {"repo": "app", "issue": n, "mode": "new", "run_id": n, **({"family": family} if family else {})}
            events.append(fleet_event(key=f"{n}/1", anchor=f"github:42#{n}", payload=payload, occurred_at=stamp))
        events.append(fleet_event(type_="review.verdict", key="7701/2", anchor="github:42#7701", occurred_at=stamp,
                                  payload={"repo": "app", "issue": 7701, "reviewer": "gate", "verdict": "approve"}))
        events.append(fleet_event(type_="pr.merged", key="7701/3", anchor="github:42#7701", occurred_at=stamp, payload={"repo": "app", "pr": 3},
                                  source={"adapter": "gh-pr", "key": "pr/42/7701/merged"}))
        status, answer = self.post(events)
        self.assertEqual(status, 200, answer)
        self.assertTrue(all(r["status"] == "appended" for r in answer["receipts"]), answer)
        flow = P.flow_answer(self.store.pool, tenant, 7, datetime.now(timezone.utc))
        steps = {(s["from"], s["to"]): s["count"] for s in flow["steps"]}
        self.assertEqual(steps, {("Filed", "Started: GPT"): 1, ("Filed", "Started: Claude"): 1, ("Started: GPT", "Reviewed"): 1,
                                 ("Reviewed", "Merged"): 1, ("Started: Claude", "Working"): 1})
        activity = P.activity_answer(self.store.pool, tenant, 7, datetime.now(timezone.utc), "UTC")
        self.assertEqual((len(activity["runs"]), activity["total"], activity["runs"][0]["day"]), (168, 2, "Mon"))
        cell = [r for r in activity["runs"] if r["day"] == P.WEEKDAYS[at.isoweekday() - 1] and r["hour"] == at.hour][0]
        self.assertEqual(cell["count"], 2)
        # As a page reads them: a heatmap and a flow over the store's own sources.
        heat = P.apply_map(P.check_widget({"id": "h", "kind": "heatmap", "title": "H", "source": {"name": "store.activity"},
                                           "map": {"select": "runs", "column": "hour", "row": "day", "value": "count"}}, same), activity)
        self.assertEqual((len(heat["x"]), heat["y"]), (24, list(P.WEEKDAYS)))
        sankey = P.apply_map(P.check_widget({"id": "f", "kind": "flow", "title": "F", "source": {"name": "store.flow"},
                                             "map": {"select": "steps", "from": "from", "to": "to", "value": "count"}}, same), flow)
        self.assertIn("Merged", sankey["nodes"])


if __name__ == "__main__":
    unittest.main()
