"""The Overnight page leads with four figures, all from store.work for the last day.

The ticket names each one: counts.done (merged and finished in the last day), counts.now
(working now), counts.needs_you (waiting on a founder) and stuck_count (stopped), each from
store.work with days 1. The page goes through the page file check and the store's own
declaration check, and each figure is read through the store's real reshaping of the work
answer (sessions/pages.py `store_answer`, "store.work") and its real `apply_map`. The work
answer is a recording from the real Command Center over a seeded test database."""
import json
from pathlib import Path
import unittest

from fake_github import taken_copy
from test_pagefile import ROOT, pagefile, store_pages
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)

HEADLINE = [
    ("merged-24h", "counts.done"),
    ("working-now", "counts.now"),
    ("waiting", "counts.needs_you"),
    ("stopped-count", "stuck_count"),
]


# Captured 2026-12-28 from page_compute (sessions/sessions.py:13029)
# and overview.command (sessions/overview.py:1122) over seeded PostgreSQL 16,
# schema 133 at b55b53c. This callback runs in-process without an HTTP request.
# Replay serves only the recorded request. Missing days raised KeyError in
# the real dispatcher.
def replay_command(route, params):
    if route != "command":
        raise ValueError("no recording for this route")
    days = params["days"]
    if set(params) != {"days"} or type(days) is not int or days != 1:
        raise ValueError("no recording for these params")
    path = Path(__file__).parent / "fixtures" / "overnight" / "headline-work.json"
    return json.loads(path.read_text(encoding="utf-8"))


class OvernightHeadline(unittest.TestCase):
    def setUp(self):
        root = Path(ROOT)
        # Decided as tests/test_overnight_page.py decides it: a checkout that
        # ships the business's page jobs ships this page.
        if not ((root / "tests" / "test_this_business.py").is_file() and not taken_copy()
                or (root / "schedules" / "overnight.md").is_file()):
            self.skipTest("an engine copy: it omits the business's page jobs and their pages")
        page = pagefile.load(root, "overnight")
        body = pagefile.save_body(page, "overnight", "A quiet night.", "overnight-test", "Test")
        self.store = store_pages()
        self.checked = self.store.check_declaration(body, lambda line: line)["widgets"]

    def test_four_numbers_from_the_days_work(self):
        self.assertEqual([w["id"] for w in self.checked[:4]], [wid for wid, _ in HEADLINE])
        for widget, (wid, field) in zip(self.checked[:4], HEADLINE):
            with self.subTest(widget=wid):
                self.assertEqual((widget["kind"], widget["size"]), ("number", "compact"))
                self.assertEqual(widget["source"], {"name": "store.work", "params": {"days": 1}})
                self.assertEqual(widget["map"], {"value": field})

    def test_each_figure_reads_the_store_answer(self):
        # done 7, now 4, needs_you 3; stuck is the stuck card and the failed run (2),
        # not the proposal and not the ticket that left the feed.
        expected = {"merged-24h": 7, "working-now": 4, "waiting": 3, "stopped-count": 2}
        for widget in self.checked[:4]:
            with self.subTest(widget=widget["id"]):
                source = widget["source"]
                answer = self.store.store_answer(source["name"], source["params"], replay_command)
                self.assertEqual(
                    self.store.apply_map(widget, answer),
                    {"value": expected[widget["id"]], "previous": None, "delta": None},
                )

    def test_command_replay_refuses_unrecorded_requests(self):
        with self.assertRaises(KeyError):
            replay_command("command", {})
        for route, params in (
            ("stats", {"days": 1}),
            ("command", {"days": 2}),
            ("command", {"days": 1, "extra": True}),
            ("command", {"days": True}),
            ("command", {"days": 1.0}),
        ):
            with self.subTest(route=route, params=params), self.assertRaises(ValueError):
                replay_command(route, params)

    def test_trend_follows_the_numbers(self):
        trend = self.checked[4]
        self.assertEqual((trend["id"], trend["kind"]), ("merge-trend", "series"))
        self.assertEqual(trend["source"], {"name": "store.stats", "params": {"days": 14}})
        self.assertEqual(trend["map"]["select"], "landed.series")
        self.assertIn("note", [w["id"] for w in self.checked if w["kind"] == "note"])


if __name__ == "__main__":
    unittest.main()
