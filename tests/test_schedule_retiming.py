"""The roster and planner agree when a weekly job moves to a file's times.

Replay the checked-in Thursday schedules as changes just after the last
possible Thursday slot, before the job's first Friday. The catalog writer
and store validator supply the history read by schedboard.Company.
"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "sessions")]

from agentlib import feed, schedcatalog, schedules
from sessions import overview, schedboard


class RetimedSchedules(unittest.TestCase):
    def test_after_the_last_slot_only_the_next_run_is_due(self):
        registered = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
        changed = datetime(2026, 12, 10, 23, 59, 30, tzinfo=timezone.utc)
        now = changed + timedelta(seconds=10)
        company = schedboard.Company.__new__(schedboard.Company)
        company.tenant = SimpleNamespace(slug="example-co")
        company.now, company.since = now, registered
        company.tracker_name, company.runs, company.run_now = "the tracker", {}, {}
        jobs = [schedules.load_one(path.parent, path.stem) for path in (ROOT / "schedules").glob("*.md")]
        due = [job for job in jobs if job.enabled and not job.hourly and not job.month_day and changed.weekday() in job.days]
        self.assertTrue(due)
        for job in due:
            with self.subTest(job=job.id):
                event, = schedcatalog.catalog_events("example-co", "example", [job], None, None, "UTC", 3, changed)
                payload = event["payload"]
                self.assertIsNone(overview.check_payload(event["type"], payload, event["session"]["anchor"], event["source"]["key"], set()))
                company.history = {job.id: [(registered, {**payload, "when": "fri 07:00"}), (changed, payload)]}
                record = (job.id, job.id, overview.definition_of(payload), True, None, None, registered)
                row = schedboard._row(company, record, now, "UTC", None, "owner", now - timedelta(days=7))
                self.assertEqual(row["time_changed"]["next"], overview.iso(feed.next_time(job, now, timezone.utc)))
                self.assertEqual(row["health"]["missed"], 0)
                self.assertFalse(row["needs_a_look"], row["state_words"])
                self.assertEqual(row["state"], "on")
