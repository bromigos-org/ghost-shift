"""Each schedule on GET /v1/schedules/board says when its time last changed
and when it runs next, as two plain fields the Schedules screen labels
(`time_changed_at`, `next_run`; docs/sessions.md, "A time that changed"). The change date is the moment the planner put the new time in
effect (`effective_at`), the same moment the roster counts missed runs from.

No database: the company is built as the store reads it (test_schedule_retimed),
and the catalog record comes from the real catalog writer and the store's own
validation (test_schedule_effective). The company and job are made up."""

import unittest
from datetime import timedelta

from test_schedule_effective import EffectiveScheduleTest
from test_schedule_retimed import B, CHANGED, NOW, OLD, REGISTERED, company, pt, row_of


class ChangeAndNext(unittest.TestCase):
    catalog_record = EffectiveScheduleTest.catalog_record
    catalog_events = EffectiveScheduleTest.catalog_events

    def test_every_row_has_both_fields(self):
        new = {**OLD, "when": "daily 18:35"}
        cases = {
            "retimed this week": (company(new), new, True),
            "never retimed": (company(OLD), OLD, True),
            "paused": (company(new), new, False),
        }
        cases["never retimed"][0].history = {"s1": [(REGISTERED, OLD), (CHANGED, OLD)]}
        for name, (c, definition, enabled) in cases.items():
            with self.subTest(name):
                row = B._row(c, ("job", "s1", definition, enabled, None, None, REGISTERED), NOW, None, None, "owner", NOW - timedelta(days=7))
                self.assertIn("time_changed_at", row)
                self.assertIn("next_run", row)
                self.assertEqual(row["next_run"], row["next"][0] if row["next"] else None)
        retimed = row_of(company(new), new)
        self.assertEqual(retimed["time_changed_at"], B.iso(CHANGED))
        self.assertEqual(retimed["next_run"], B.iso(pt(10, 18, 35)))
        self.assertIsNone(row_of(cases["never retimed"][0], OLD)["time_changed_at"], "no earlier time held: no change date")
        paused = B._row(company(new), ("job", "s1", new, False, None, None, REGISTERED), NOW, None, None, "owner", NOW - timedelta(days=7))
        self.assertEqual(paused["time_changed_at"], B.iso(CHANGED))
        self.assertIsNone(paused["next_run"], "paused: no next run")

    def test_a_change_older_than_the_week_still_has_its_date(self):
        # The week-long notice is gone, but the screen still labels the date.
        new = {**OLD, "when": "daily 18:35"}
        c = company(new)
        old_change = NOW - timedelta(days=8)
        c.history = {"s1": [(REGISTERED, OLD), (old_change, new)]}
        row = row_of(c, new)
        self.assertIsNone(row["time_changed"])
        self.assertEqual(row["time_changed_at"], B.iso(old_change))

    def test_a_job_the_store_could_not_read_has_both_fields(self):
        c = company(OLD)
        row = B._unknown_row(c, ("job", "s1", OLD, True, None, None, REGISTERED), NOW, None, "owner")
        self.assertIsNone(row["time_changed_at"])
        self.assertEqual(row["next_run"], row["next"][0])
        paused = B._unknown_row(c, ("job", "s1", OLD, False, None, None, REGISTERED), NOW, None, "owner")
        self.assertIsNone(paused["next_run"])

    def test_change_date_is_when_the_planner_put_it_in_effect(self):
        # The planner put 7:10 AM in effect at 7:05 AM; the catalog said so
        # at 7:20 AM. The roster counts slots from 7:05 (test_schedule_effective),
        # so the change date says 7:05 too, on the row and in the notice.
        new = {**OLD, "when": "daily 07:10"}
        effective = "2026-12-10T15:05:00Z"
        c = company(new, runs_days=())
        c.history["s1"][-2:] = [self.catalog_record(new, effective)]
        self.assertEqual(c.history["s1"][-1][0], pt(10, 7, 20), "the record itself is stamped later")
        row = row_of(c, new)
        self.assertEqual(row["time_changed_at"], effective)
        self.assertEqual(row["time_changed"]["at"], effective)
        self.assertIn("Its time changed on Thu 10 Dec at 7:05 AM,", row["time_changed"]["words"])


if __name__ == "__main__":
    unittest.main()
