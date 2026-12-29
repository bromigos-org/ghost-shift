"""A weekly job moves after the new daily slot, before its first Friday.

Use the roster's in-memory history (schedboard.Company) and check the
whole week's figures through the store's catalog and Postgres as well.
"""

import unittest
from datetime import timedelta

from test_schedule_retimed import B, OLD, PT, company, pt
from test_stats import StatsCase, catalog


REGISTERED = pt(8, 12)
CHANGED = pt(10, 10)
NOW = pt(10, 14)
WEEKLY = "fri 07:00"
DAILY = "daily 06:35"


class FirstRun(unittest.TestCase):
    def test_moved_before_first_run(self):
        new = {**OLD, "when": DAILY}
        store = company(new, runs_days=())
        store.history["s1"] = [(REGISTERED, {**OLD, "when": WEEKLY}), (CHANGED, new)]
        job = ("job", "s1", new, True, None, None, REGISTERED)
        store.now = NOW
        row = B._row(store, job, NOW, PT, None, "owner", NOW - timedelta(days=7))
        self.assertEqual(row["time_changed"]["at"], B.iso(CHANGED))
        self.assertIn("Next run Fri 11 Dec at 6:35 AM.", row["time_changed"]["words"])
        self.assertEqual(row["health"]["missed"], 0)
        self.assertEqual(row["state"], "on")
        self.assertFalse(row["needs_a_look"])

        store.now = pt(11, 12)
        row = B._row(store, job, store.now, PT, None, "owner", store.now - timedelta(days=7))
        self.assertEqual(row["state"], "missed")
        self.assertEqual(row["health"]["missed"], 1)
        self.assertEqual(row["latest"]["scheduled_for"], B.iso(pt(11, 6, 35)))


class RetimedWeek(StatsCase):
    def test_only_the_real_miss_counts(self):
        morning = pt(10, 7)
        last = {"at": B.iso(morning), "result": "filed", "words": "A new digest"}
        self.receipts([
            catalog("morning", "daily 07:00", PT, pt(10, 6)),
            catalog("morning", "daily 07:00", PT, pt(10, 7, 5), last=last),
            catalog("morning", DAILY, PT, CHANGED, last=last),
            catalog("weekly", WEEKLY, PT, REGISTERED),
            catalog("weekly", DAILY, PT, CHANGED),
            catalog("absent", DAILY, PT, pt(10, 6)),
        ], "example-co")
        board = B.board(self.pool, [(self.example, "owner")], NOW, PT)
        rows = {row["id"]: row for row in board["jobs"]}
        ran = rows["morning"]["latest"]
        self.assertEqual((ran["started_by"], ran["scheduled_for"], ran["late_s"]), ("clock", B.iso(morning), None))
        self.assertEqual(rows["absent"]["state"], "missed")
        self.assertEqual(board["summary"]["week"]["missed"], 1)
        for name in ("morning", "weekly"):
            row = rows[name]
            self.assertEqual(row["time_changed_at"], B.iso(CHANGED))
            self.assertEqual(row["next_run"], B.iso(pt(11, 6, 35)))
            self.assertEqual(row["state"], "on", name)
            self.assertFalse(row["look"]["needs"], name)
