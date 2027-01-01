"""Roster cutoff with a delayed catalog update and a known effective time."""

import unittest

from test_schedule_retimed import B, OLD, S, company, pt, row_of
from agentlib import schedcatalog, schedules


class EffectiveScheduleTest(unittest.TestCase):
    def catalog_events(self, new, effective, *, planned_when=None, planned_zone=None, recorded_at=None):
        job = schedules.parse("job", f"""---
name: Example digest
when: {new["when"]}
tools: [tracker-read]
may_file: 0
---
Write a digest of the changes since the last run, with links to the work.
""")
        plan = {"generated_at": effective, "schedules": [
            {"id": "job", "when": planned_when or new["when"]},
        ]}
        feed = {"timezone": planned_zone or new["timezone"], "schedules": [{"id": "job", "when": plan["schedules"][0]["when"]}]}
        return schedcatalog.catalog_events("example-co", "example", [job], feed, None, new["timezone"], 3,
                                           recorded_at or pt(10, 7, 20), plan=plan)

    def catalog_record(self, new, effective, **kwargs):
        event, = self.catalog_events(new, effective, **kwargs)
        # Use the real catalog writer and store validation, with history in
        # memory in the shape read by Company.__init__.
        payload = S._payload(event["type"], event["payload"])
        self.assertIsNone(B.overview.check_payload(event["type"], payload, event["session"]["anchor"], event["source"]["key"], set()))
        return B.overview.parse_time(event["occurred_at"]), payload

    def history(self, new, effective="2026-12-10T15:05:00Z"):
        c = company(new, runs_days=())
        c.history["s1"][-2:] = [self.catalog_record(new, effective)]
        return c

    def test_historical_run_near_new_slot_uses_old_clock(self):
        new = {**OLD, "when": "daily 07:10"}
        c = self.history(new, "2026-12-10T15:09:00Z")
        # The run was four minutes early for the new slot, but the old rule
        # was still in effect. This run cannot cover the new slot either.
        c.runs["job"] = [{"at": pt(10, 7, 6), "result": "filed", "words": "a new digest",
                          "url": None, "digest_url": None, "tickets": None, "detail": {}, "seq": 1}]
        row = row_of(c, new)
        run = next(run for run in row["strip"] if run["outcome"] == "found")
        self.assertEqual(run["scheduled_for"], "2026-12-10T15:00:00Z")
        self.assertEqual(row["health"]["missed"], 1)

    def test_slots_before_and_after_effective_change(self):
        # Catalog validation requires multiple slots to be an hour apart.
        # 06:05 passed before the change, while 07:05 and 07:10 each exercise
        # a separate valid schedule observed at or after the change.
        for when, missed in (
            ("daily 06:05,07:05", "2026-12-10T15:05:00Z"),
            ("daily 06:05,07:10", "2026-12-10T15:10:00Z"),
        ):
            with self.subTest(when=when):
                new = {**OLD, "when": when}
                row = row_of(self.history(new), new)
                self.assertEqual([run["scheduled_for"] for run in row["strip"] if run["outcome"] == "missed"], [missed])

    def test_historical_rule_cannot_claim_slot_before_it_took_effect(self):
        interim = {**OLD, "when": "daily 07:04"}
        current = {**OLD, "when": "daily 08:00"}
        for detail in ({}, {"late": True}):
            with self.subTest(detail=detail):
                c = self.history(interim)
                c.history["s1"].append(self.catalog_record(current, B.iso(pt(10, 7, 30)), recorded_at=pt(10, 8)))
                c.runs["job"] = [{"at": pt(10, 7, 6), "result": "filed", "words": "a new digest",
                                  "url": None, "digest_url": None, "tickets": None, "detail": detail, "seq": 1}]
                run = next(run for run in row_of(c, current)["strip"] if run["outcome"] == "found")
                self.assertIsNone(run["scheduled_for"])

    def test_catalog_observation_only_for_the_rule_the_planner_used(self):
        new = {**OLD, "when": "daily 07:10"}
        effective = "2026-12-10T15:05:00Z"
        for mismatch in ({"planned_when": OLD["when"]}, {"planned_zone": "UTC"}):
            with self.subTest(mismatch=mismatch):
                self.assertEqual(self.catalog_events(new, effective, **mismatch), [])
        first, = self.catalog_events(new, effective)
        later, = self.catalog_events(new, "2026-12-10T15:15:00Z")
        self.assertEqual(first["payload"]["effective_at"], effective)
        self.assertEqual(first["source"]["key"], later["source"]["key"])
