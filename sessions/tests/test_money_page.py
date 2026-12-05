"""The Money Dossier and progress toward a goal (docs/pages.md, "Progress
toward a goal", "The Money Dossier"): the `progress` widget,
its target written, read live and scaled, or the next round milestone (not
agreed), the milestones crossed since before; and the template
(templates/pages/money.json) against a stand-in of the business's money
read (money_stand_in.json: the shape the other company's `money_counts` takes,
visitors and paying customers included; the exact keys come when the read
is live). The shape tests need no database; making the page
needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS  # noqa: E402

with open(os.path.join(HERE, "money_stand_in.json"), encoding="utf-8") as handle:
    STAND_IN = json.load(handle)
with open(os.path.join(ROOT, "templates", "pages", "money.json"), encoding="utf-8") as handle:
    TEMPLATE = json.load(handle)
SOURCES = {"admin.money_counts": STAND_IN["money_counts"]}


def same(text: str) -> str:
    return text


def progress(map_, **options):
    return P.check_widget({"id": "g", "kind": "progress", "title": "G", "source": {"name": "admin.money_counts"}, "map": map_,
                           "options": options}, same)


class Progress(unittest.TestCase):
    def test_a_target_read_live_and_scaled(self):
        data = P.apply_map(progress({"value": "new_paying_30d", "previous": "new_paying_prev_30d", "target": "visitors_30d"},
                                    target_scale=0.02, milestones=[25, 40, 75]), STAND_IN["money_counts"])
        self.assertEqual((data["value"], data["previous"], data["target"], data["target_how"], data["agreed"]), (41, 33, 102.4, "read", True))
        self.assertEqual((data["fraction"], data["reached"], data["crossed"], data["next"]), (0.4004, [25, 40], [40], 75))

    def test_a_written_target_and_crossing_it(self):
        data = P.apply_map(progress({"value": "v", "previous": "p"}, target=0.02), {"v": 0.021, "p": 0.019})
        self.assertEqual((data["target_how"], data["crossed"], data["next"]), ("written", [0.02], None))

    def test_no_target_is_the_next_round_milestone_never_agreed(self):
        data = P.apply_map(progress({"value": "mrr"}, agreed=True), {"mrr": 412300})
        self.assertEqual((data["target"], data["target_how"], data["agreed"]), (500000, "next_round", False))
        self.assertEqual([P.next_round(v) for v in (0, 7, 120, 4800, 10000)], [1, 10, 200, 5000, 20000])

    def test_what_progress_refuses(self):
        for options, reason in (({"milestones": [3, 2]}, "widget_g_milestones_not_valid"), ({"target": -1}, "widget_g_target_not_valid"),
                                ({"look": "pie"}, "widget_g_look_not_valid"), ({"agreed": "yes"}, "widget_g_agreed_not_valid")):
            with self.assertRaises(P.Invalid) as caught:
                progress({"value": "v"}, **options)
            self.assertEqual(caught.exception.reason, reason)
        with self.assertRaises(P.Invalid) as caught:
            P.check_widget({"id": "n", "kind": "note", "title": "N", "options": {"text": "x", "target": 3}}, same)
        self.assertEqual(caught.exception.reason, "widget_n_only_on_progress")
        with self.assertRaises(P.Missing):
            P.apply_map(progress({"value": "v", "target": "visitors"}), {"v": 1})


class SourceNotes(unittest.TestCase):
    """What money_counts says of itself, kept with each widget (docs/pages.md, "What a source says of itself")."""

    def widget(self, wid):
        return next(w for w in P.check_declaration(TEMPLATE, same)["widgets"] if w["id"] == wid)

    def test_a_null_says_why_and_an_estimate_says_so(self):
        answer = STAND_IN["money_counts"]
        cac = P.source_notes(self.widget("cac"), answer)
        self.assertEqual(cac["unavailable"][0]["section"], "unit_economics.cac")
        self.assertIn("No acquisition spend", cac["unavailable"][0]["reason"])
        self.assertEqual(cac["source_link"], "https://admin.exampleco.ai/reports?window=30#money")
        ltv = P.source_notes(self.widget("ltv"), answer)
        self.assertEqual([e["key"] for e in ltv["estimates"]], ["unit_economics.ltv_estimate"])
        self.assertNotIn("unavailable", ltv, "the LTV figure is there: no reason to show")
        pnl = P.source_notes(self.widget("pnl"), answer)
        self.assertEqual(([u["section"] for u in pnl["unavailable"]], [e["key"] for e in pnl["estimates"]]), (["monthly_pnl.ai_cost"], ["monthly_pnl"]))
        self.assertNotIn("unavailable", P.source_notes(self.widget("mrr"), answer), "nothing missing, nothing said")

    def test_a_stale_copy_is_said_on_every_blank_figure(self):
        answer = STAND_IN["stale"]
        mrr = P.source_notes(self.widget("mrr"), answer)
        self.assertTrue(mrr["stale"])
        self.assertEqual({u["section"] for u in mrr["unavailable"]}, {"money_30d", "extras"})
        widget = self.widget("break-even")
        with self.assertRaises(P.Missing):
            P.apply_map(widget, answer)
        self.assertIn("unavailable", P.source_notes(widget, answer), "a null part reads as unavailable, with why, never broken")


class Template(unittest.TestCase):
    def test_every_widget_reads_the_stand_in(self):
        declaration = P.check_declaration(TEMPLATE, same)
        self.assertEqual(TEMPLATE["audience"], "owners", "money is for the company's owners")
        shown = {}
        for widget in declaration["widgets"]:
            if widget.get("source"):
                try:
                    shown[widget["id"]] = P.apply_map(widget, SOURCES[widget["source"]["name"]])
                except P.Missing:
                    shown[widget["id"]] = "missing"
        self.assertEqual(shown["mrr"], {"value": 412300, "previous": 380000, "delta": 32300})
        self.assertEqual((shown["goal-paying"]["value"], shown["goal-paying"]["target"]), (41, 102.4),
                         "new paying customers in 30 days against 2% of the 30 days' visitors")
        self.assertEqual(shown["paying"], {"value": 87, "previous": 71, "delta": 16}, "the stock, its own counter")
        self.assertEqual({w["source"]["name"] for w in declaration["widgets"] if w.get("source")}, {"admin.money_counts"}, "one read")
        self.assertEqual((shown["goal-mrr"]["target"], shown["goal-mrr"]["agreed"]), (500000, False))
        self.assertEqual((shown["goal-conversion"]["value"], shown["goal-conversion"]["target"], shown["goal-conversion"]["agreed"]), (0.8, 2, True),
                         "in percent, as the read gives it")
        self.assertEqual(shown["pnl"]["columns"], ["month", "revenue", "fees", "ai_cost", "cloud_cost", "fixed", "net"])
        self.assertEqual(shown["pnl"]["rows"][1], ["2026-11", 389000, 12000, 142000, 21000, 4900, 209100])
        self.assertEqual(shown["pnl"]["rows"][0][3], None, "a month with no AI cost is blank, never a zero")
        self.assertEqual(shown["by-model"]["rows"][0], ["video-large", 1.4523, 1.6011, True], "a model that loses money, per credit to 4 decimals")
        self.assertEqual(shown["by-plan"]["bars"][0], {"label": "starter", "value": 77.0})
        self.assertEqual(shown["ai-cost"], {"value": 121400, "previous": 118300, "delta": 3100})
        self.assertEqual(shown["margin"]["previous"], 66.8)
        self.assertIsNone(shown["cac"]["value"], "no CAC until there is acquisition spend")
        self.assertEqual(shown["break-even"], "missing", "null today: the live read says why (SourceNotes)")
        self.assertEqual(shown["expenses"]["bars"][3], {"label": "agents", "value": None})
        money = [w for w in declaration["widgets"] if w["options"].get("format") == "money"]
        self.assertTrue(money and all(w["options"].get("cents") for w in money), "the reads count in cents")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Making(T.DatabaseCase):
    def test_the_template_makes_a_pinned_page_for_owners(self):
        body = {**TEMPLATE, "key": "f" * 32}
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
        status, made = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())[:2]
        self.assertEqual(status, 200, made)
        status, page = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", {"authorization": f"Bearer {KEYS.token()}"},
                                          "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, page)
        self.assertEqual((page["page"]["audience"], page["page"]["pinned"]), ("owners", True))
        self.assertEqual(len(page["widgets"]), len(TEMPLATE["widgets"]))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LiveNotes(T.DatabaseCase):
    def test_the_live_read_says_why_a_figure_is_blank(self):
        from datetime import datetime, timezone
        body = {**TEMPLATE, "key": "e" * 32, "name": "money-notes"}
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
        status, made = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())[:2]
        self.assertEqual(status, 200, made)
        registry = [{"name": "admin.money_counts", "about": "Money", "params": {}, "keys": ["mrr"], "every": 3600, "audience": "owners", "min_group": 3}]
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        status, taken = self.writer.handle("POST", "/v1/pages/readings", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                           "192.0.2.5", json.dumps({"schema": 1, "registry": registry, "readings": [
                                               {"source": "admin.money_counts", "params": {}, "state": "ok", "data": STAND_IN["money_counts"], "as_of": stamp}]}).encode())[:2]
        self.assertEqual(status, 200, taken)
        status, page = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", {"authorization": f"Bearer {KEYS.token()}"},
                                          "192.0.2.4", b"")[:2]
        by = {w["id"]: w["reading"] for w in page["widgets"]}
        self.assertEqual((by["break-even"]["state"], by["break-even"]["why"]), ("unavailable", "needs the net of at least 2 full months; 1 known."))
        self.assertEqual((by["cac"]["state"], by["cac"]["unavailable"][0]["section"]), ("ok", "unit_economics.cac"))
        self.assertEqual(by["ai-cost"]["estimates"][0]["key"], "ai_cost_prev_30d")
        self.assertEqual(by["mrr"]["source_link"], "https://admin.exampleco.ai/reports?window=30#money")


if __name__ == "__main__":
    unittest.main()
