"""The published Overnight page shows the first five rows of each list.

The lists read store.work, whose answer keeps up to MAX_ROWS rows (sessions/pages.py
`store_answer`); `options.limit` is the store's own cut (sessions/pages.py
`check_options` and `apply_map`). The rows are left in the source's order: each list
reads one state, and the store offers no sort option."""
import json
from pathlib import Path
import unittest

from fake_github import taken_copy
from test_pagefile import ROOT, pagefile, store_pages
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)

LISTS = {
    "needs-you": "needs_you",
    "stopped": "stopped",
    "set-aside": "set_aside",
    "now": "now",
    "done": "done",
}
# Recorded 2026-12-28 from store_answer (sessions/pages.py:1562) with the
# real page_compute callback and Command Center, PostgreSQL 16 schema 133
# at b55b53c. Each source has six ordered rows before the widget is applied.
WORK = Path(__file__).parent / "fixtures" / "overnight" / "lists-work.json"


class OvernightLists(unittest.TestCase):
    def setUp(self):
        root = Path(ROOT)
        # Decided as tests/test_overnight_page.py decides it: a checkout that
        # ships the business's page jobs ships this page.
        if not ((root / "tests" / "test_this_business.py").is_file() and not taken_copy()
                or (root / "schedules" / "overnight.md").is_file()):
            self.skipTest("an engine copy: it omits the business's page jobs and their pages")
        page = pagefile.load(root, "overnight")
        self.assertEqual((page["title"], page["pinned"]), ("Overnight", True))
        self.assertEqual(page["topics"], ["overnight", "morning", "work"])
        body = pagefile.save_body(page, "overnight", "A quiet night.", "overnight-test", "Test")
        self.store = store_pages()
        self.checked = self.store.check_declaration(body, lambda line: line)["widgets"]

    def test_numbers_then_trend_lead(self):
        self.assertEqual([w["kind"] for w in self.checked[:5]], ["number"] * 4 + ["series"])
        self.assertIn("note", [w["id"] for w in self.checked if w["kind"] == "note"])

    def test_every_list_shows_five_rows(self):
        lists = [w for w in self.checked if w["kind"] == "list"]
        self.assertEqual([w["id"] for w in lists], list(LISTS))
        answer = json.loads(WORK.read_text(encoding="utf-8"))
        for widget in lists:
            with self.subTest(widget=widget["id"]):
                self.assertEqual(widget["source"], {"name": "store.work", "params": {"days": 1}})
                select = LISTS[widget["id"]]
                self.assertEqual(widget["map"]["select"], select)
                self.assertGreater(len(answer[select]), 5)
                shown = self.store.apply_map(widget, answer)
                self.assertEqual([r["title"] for r in shown["items"]], [f"Ticket {i}" for i in range(5)])
                self.assertEqual(widget["options"].get("limit"), 5)


if __name__ == "__main__":
    unittest.main()
