"""Draw the Money template offline, not a report of a company's finances.

Use the same aggregate samples as sessions/tests/test_money_page.py, including
its LiveNotes store test. Build the renderer input as in sessions/pages.py:2443
and :2538-2567, with the store's own declaration, reading, map and source-note
checks. No admin or store service is simulated. Check chart inputs here (no
ECharts in the checkout) and the rendered cards in js/money_render.mjs.
"""

import json
from pathlib import Path
import subprocess
import unittest

from sessions import pages


ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = json.loads((ROOT / "templates/pages/money.json").read_text())
SAMPLES = json.loads((ROOT / "sessions/tests/money_stand_in.json").read_text())
COUNTS = SAMPLES["money_counts"]


def dossier(counts):
    declaration = pages.check_declaration(TEMPLATE, str)
    reading, = pages.check_readings({"readings": [{
        "source": "admin.money_counts", "params": {}, "state": "ok", "data": counts, "as_of": "2026-12-02T19:40:00Z",
    }]})["readings"]
    widgets = []
    for widget in declaration["widgets"]:
        shown = {name: value for name, value in widget.items() if name != "map"}
        if widget.get("source"):
            if widget["source"] != {"name": reading["source"], "params": reading["params"]}:
                raise AssertionError(widget["source"])
            notes = pages.source_notes(widget, reading["data"])
            try:
                data = pages.apply_map(widget, reading["data"])
            except pages.Missing:
                if not notes.get("unavailable"):
                    raise
                shown["reading"] = dict(notes, state="unavailable", why=notes["unavailable"][0]["reason"], data=None)
            else:
                shown["reading"] = dict(notes, state="ok", why=None, data=data)
        widgets.append(shown)
    return {"schema": 1, "page": {"title": declaration["title"], "version": 1, "state": declaration["state"]},
            "layout": declaration["layout"], "widgets": widgets}


class MoneyRender(unittest.TestCase):
    def draw(self, case, counts):
        page = dossier(counts)
        result = subprocess.run(["node", Path(__file__).with_name("js") / "money_render.mjs", case],
                                input=json.dumps(page), text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        return {widget["id"]: widget["reading"]["data"] for widget in page["widgets"] if widget.get("source")}

    def test_profitability(self):
        self.assertEqual(TEMPLATE["audience"], "owners")
        self.assertIs(TEMPLATE["pinned"], True)
        data = self.draw("profitability", COUNTS)
        self.assertEqual(data["per-day"], {"names": ["revenue", "cost"], "points": [
            {"x": "2026-11-30", "y": [13400, 4100]}, {"x": "2026-12-01", "y": [None, 4600]}]})
        self.assertEqual(data["cost-by-model"]["bars"], [{"label": "video-large", "value": 71200}, {"label": "image-fast", "value": 31000}])

    def test_goals(self):
        self.draw("goals", COUNTS)

    def test_milestone_and_reduced_motion(self):
        self.draw("milestone", {**COUNTS, "visitors_30d": 2000, "visitor_to_paid_30d": 2.05})

    def test_unavailable_target(self):
        missing = {"section": "visitors_30d", "reason": "Visitor count unavailable."}
        self.draw("noTarget", {**COUNTS, "visitors_30d": None, "visitor_to_paid_30d": None,
                               "unavailable": [*COUNTS["unavailable"], missing]})

    def test_unavailable_readings_and_real_zero(self):
        self.draw("partial", COUNTS)
        self.draw("zero", {**COUNTS, "new_paying_30d": 0, "visitor_to_paid_30d": 0, "net_revenue_30d": 0})
        self.draw("unavailable", SAMPLES["stale"])
