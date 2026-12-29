"""Dossier readings through the store ports, using real Postgres events and the shipped D2 engine when installed."""

import os
import sys
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S
import pages
import test_pages as TP
import test_sessions as T
from test_stats import tracker_item


@unittest.skipUnless(T.DSN, "SESSIONS_TEST_DSN is not set")
class LiveDiagram(T.DatabaseCase):
    send = TP.PagesTest.send

    def test_new_work_changes_the_drawing_and_the_other_readings(self):
        widgets = [
            {"id": "route", "title": "The route", "kind": "diagram", "source": {"name": "store.flow"}},
            {"id": "stages", "title": "Stages", "kind": "flow", "source": {"name": "store.flow"},
             "map": {"select": "steps", "from": "from", "to": "to", "value": "count"}},
            {"id": "hours", "title": "Runs", "kind": "heatmap", "source": {"name": "store.activity"},
             "map": {"select": "runs", "column": "hour", "row": "day", "value": "count"}},
            {"id": "story", "title": "What shipped", "kind": "timeline", "source": {"name": "store.shipped", "params": {"since": "7d"}},
             "map": {"select": "moments", "at": "at", "title": "title"}},
            {"id": "goal", "title": "Progress", "kind": "progress", "source": {"name": "store.goals"},
             "map": {"select": "by_id.O2", "value": "done", "target": "total"}, "options": {"look": "gauge"}},
            {"id": "plans", "title": "Daily use", "kind": "list", "source": {"name": "store.plans"},
             "map": {"select": "plans", "title": "name", "spark": "by_day", "spark_value": "used"}},
        ]
        status, made = self.send("POST", "/v1/t/bromigos/pages", TP.page_body(11, name="live-work", widgets=widgets))
        self.assertEqual(status, 200, made)
        base = f"/v1/t/bromigos/pages/{made['page_id']}"

        def read(path):
            status, result = self.send("GET", base + path, sub=T.MEMBER, scp=TP.READ)
            self.assertEqual(status, 200, result)
            return result

        before = read("/live")["widgets"][0]["options"]["source"]
        now = datetime.now(timezone.utc).replace(microsecond=0)
        events = [T.fleet_event(occurred_at=S.iso(now)), tracker_item("i7", "EXA-7", now, group="completed", labels=["O2"]),
                  {"type": "goals.synced", "session": {"anchor": "goals:company", "kind": "goals", "title": "Goals"}, "occurred_at": S.iso(now),
                   "actor": {"kind": "planner", "id": "tick"}, "source": {"adapter": "goals", "key": "goals/" + "a" * 24 + "/20261202"}, "class": "index",
                   "payload": {"quarter": "2026-Q4", "status": "draft", "objectives": [{"id": "O2", "north_star": "G2", "text": "Ship", "check": "Live"}]}}]
        status, result = self.post(events)
        self.assertEqual(status, 200, result)
        self.assertTrue(all(row["status"] == "appended" for row in result["receipts"]), result)
        route, flow, heat, story, gauge, plans = read("/live")["widgets"]
        drawn = read("/widgets/route/diagram")
        self.assertNotEqual(before, drawn["source"])
        self.assertEqual(route["options"]["source"], drawn["source"])
        self.assertIn("Working", drawn["source"])
        if pages.diagram.engines()["d2"]:
            self.assertEqual(drawn["state"], "ok", drawn)
            self.assertEqual(route["reading"]["data"]["hash"], drawn["hash"])
        else:
            self.assertEqual((route["reading"]["state"], drawn["state"]), ("failed", "failed"))
        self.assertIn("Working", flow["reading"]["data"]["nodes"])
        self.assertEqual(sum(cell[2] for cell in heat["reading"]["data"]["cells"]), 1)
        self.assertIn("moments", story["reading"]["data"])
        self.assertEqual([moment["title"] for moment in story["reading"]["data"]["moments"]], ["Item EXA-7"])
        self.assertEqual(gauge["reading"]["data"]["fraction"], 1, gauge)
        rows = plans["reading"]["data"]["items"]
        self.assertTrue(rows and all(len(row["spark"]) == 7 for row in rows), plans)
