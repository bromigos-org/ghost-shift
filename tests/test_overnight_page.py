"""The published Overnight layout and its real store widget mappings."""
from datetime import date, timedelta
from pathlib import Path
import unittest

from fake_github import taken_copy
from test_pagefile import PAGE, ROOT, pagefile, store_pages
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)

FIXTURE = Path(__file__).parent / "fixtures" / "overnight"


class ScheduledPageCapacity(unittest.TestCase):
    def test_widget_limits(self):
        number, note = PAGE["widgets"][2:]
        for schedule_id, limit in (("another-page", 12), ("overnight", 14)):
            with self.subTest(schedule_id=schedule_id):
                numbers = [dict(number, id=f"count-{i}") for i in range(limit)]
                page = dict(PAGE, widgets=[*numbers[:-1], note])
                self.assertEqual(len(pagefile.check(page, schedule_id)["widgets"]), limit)
                page["widgets"].insert(-1, numbers[-1])
                with self.assertRaisesRegex(pagefile.PageFileError, f"widgets: a list of 1 to {limit}$"):
                    pagefile.check(page, schedule_id)


class OvernightPage(unittest.TestCase):
    def setUp(self):
        root = Path(ROOT)
        # Engine copies omit this business's marker and its page jobs.
        # Keep checking the real declaration where the business ships it.
        if not ((root / "tests" / "test_this_business.py").is_file() and not taken_copy()
                or (root / "schedules" / "overnight.md").is_file()):
            root = FIXTURE
        self.copy = root == FIXTURE
        page = pagefile.load(root, "overnight")
        body = pagefile.save_body(page, "overnight", "A quiet night.", "overnight-test", "Test")
        self.widgets = body["widgets"]
        self.store = store_pages()
        self.checked = self.store.check_declaration(body, lambda line: line)["widgets"]

    def test_headline_counts(self):
        if self.copy:
            # The engine copy fixture still uses prs_answer, waiting_on_you
            # from sessions/stats.py, and the broader stopped_count.
            cases = [
                ("merged-24h", "store.prs", 1, {"merged": 6}, 6),
                ("working-now", "store.work", 1, {"counts": {"now": 9}}, 9),
                ("waiting", "store.stats", 7, {"waiting_on_you": {"count": 2}}, 2),
                ("stopped-count", "store.work", 1, {"stopped_count": 3}, 3),
            ]
        else:
            # The shipping page reads counts and stuck_count from
            # store_answer's store.work response in sessions/pages.py.
            answer = {"counts": {"done": 6, "now": 9, "needs_you": 2}, "stuck_count": 1}
            cases = [
                ("merged-24h", "store.work", 1, answer, 6),
                ("working-now", "store.work", 1, answer, 9),
                ("waiting", "store.work", 1, answer, 2),
                ("stopped-count", "store.work", 1, answer, 1),
            ]
        self.assertEqual([w["id"] for w in self.widgets[:4]], [case[0] for case in cases])
        for checked, (wid, source, days, answer, value) in zip(self.checked[:4], cases):
            with self.subTest(widget=wid):
                self.assertEqual((checked["kind"], checked["size"]), ("number", "compact"))
                self.assertEqual(checked["source"], {"name": source, "params": {"days": days}})
                self.assertEqual(self.store.apply_map(checked, answer)["value"], value)

    def test_trend_shows_fourteen_complete_days(self):
        widget = self.checked[4]
        self.assertEqual((widget["id"], widget["kind"]), ("merge-trend", "series"))
        self.assertEqual(widget["source"], {"name": "store.stats", "params": {"days": 14}})
        # sessions/stats.py: Window.keys and landed.series emit oldest first,
        # with the current partial day as the fifteenth bucket.
        buckets = [
            {"at": (date(2026, 12, 1) + timedelta(days=i)).isoformat(),
             "count": i, "partial": i == 14}
            for i in range(15)
        ]
        mapped = self.store.apply_map(widget, {"landed": {"series": buckets}})
        self.assertEqual(mapped["points"], [{"x": b["at"], "y": [b["count"]]} for b in buckets[:14]])

    def test_bars_keep_their_definitions(self):
        # The published page ends each hint with when it is empty;
        # the engine copy's fixture keeps the older words.
        empty = ("", "") if self.copy else (
            ". Empty when nothing merged this week.", ". Empty when no account's use has been read yet.")
        self.assertEqual([w for w in self.widgets if w["kind"] == "bars"], [
            {
                "id": "merged-by-project",
                "kind": "bars",
                "title": "Merged this week, by project",
                "hint": "Pull requests merged in the last 7 days, for each project" + empty[0],
                "source": {"name": "store.prs", "params": {"days": 7}},
                "map": {"select": "by_repo", "label": "key", "value": "merged"},
            },
            {
                "id": "accounts",
                "kind": "bars",
                "title": "Model accounts: this week used",
                "hint": "How much of each model account's weekly limit is used; it resets on the day its account says" + empty[1],
                "source": {"name": "store.stats", "params": {"days": 7}},
                "map": {"select": "accounts.accounts", "label": "label", "value": "used_pct"},
                "options": {"unit": "%", "format": "number", "lower_is_better": True},
            },
        ])
