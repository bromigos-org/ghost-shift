"""A late run of a missed slot on the Schedules screen (docs/schedules.md,
"When a job is due"; docs/sessions.md, "Schedules"). When no run of a job was
started in its slot's window, the tick runs it once, late, and says so
(`last_run.late`). The store shows it as `started_by: late`, with the missed
slot as its `scheduled_for` and how late it ran, and that slot as made up,
not missed.

The first part needs only the store's dependencies, the second a Postgres
(SESSIONS_TEST_DSN). The company and job here are made up."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import overview as O  # noqa: E402
import schedboard as B  # noqa: E402
from test_sessions import DSN  # noqa: E402
from test_stats import StatsCase, catalog, local  # noqa: E402

PT = "America/Los_Angeles"
UTC = timezone.utc


class Words(unittest.TestCase):
    def test_the_store_takes_the_mark_and_says_it(self):
        self.assertIn("late", B.STARTED_BY)
        self.assertIn("late", O.RUN_DETAIL)
        registered = datetime(2026, 11, 1, tzinfo=UTC)
        strip = [{"outcome": "found", "at": "2026-12-01T22:20:00Z", "started_by": "late", "late_s": 18900}]
        state, words = B._state({"when": "daily 09:05", "timezone": PT}, True, registered, strip, {"runs": 0, "days": 0},
                                datetime(2026, 12, 1, 23, tzinfo=UTC), timedelta(hours=3))
        self.assertEqual(state, "late")
        self.assertEqual(words, "Last run ran late: its slot was missed, so it ran once when the system was back")
        self.assertFalse(B.look_of(state, words, strip)["needs"], "a late run is not a look")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LateRunTest(StatsCase):
    """Example Co: a job at 09:05 every day. Two days ago the system was off in
    the morning; the tick ran it at 14:20, late."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        today = cls.now.astimezone(B.whenwords.zone(PT)).date()
        cls.day = today - timedelta(days=2)
        reg = cls.now - timedelta(days=20)
        cls.slot, cls.at = local(PT, cls.day, 9, 5), local(PT, cls.day, 14, 20)
        events = [catalog("late-job", "daily 09:05", PT, reg),
                  catalog("late-job", "daily 09:05", PT, cls.at + timedelta(minutes=1),
                          last={"at": O.iso(cls.at), "result": "filed", "words": "a new digest", "late": True})]
        import json
        headers = {"authorization": f"Bearer {cls.tokens['writer_broker']}", "session-tenant": "example-co"}
        status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.1", json.dumps({"schema": 1, "events": events}).encode())
        assert status == 200, answer
        refused = [r for r in answer["receipts"] if r["status"] not in ("appended", "unchanged")]
        assert not refused, refused

    def test_the_late_run_takes_its_missed_slot(self):
        start = local(PT, self.day, 0, 0)
        status, answer = self.get(f"/v1/schedules/runs?from={O.iso(start)}&to={O.iso(start + timedelta(days=1))}&tz={PT}")
        self.assertEqual(status, 200, answer)
        lane = next(lane for lane in answer["lanes"] if lane["id"] == "late-job")
        (run,) = lane["runs"]
        self.assertEqual((run["outcome"], run["started_by"], run["at"]), ("found", "late", O.iso(self.at)))
        self.assertEqual(run["scheduled_for"], O.iso(self.slot))
        self.assertEqual(run["late_s"], int((self.at - self.slot).total_seconds()))
        self.assertEqual(lane["days"], [{"date": self.day.isoformat(), "expected": 1, "ran": 1, "missed": 0, "to_come": 0}],
                         "made up, not missed")

    def test_the_days_before_still_show_their_misses(self):
        start = local(PT, self.day - timedelta(days=1), 0, 0)
        status, answer = self.get(f"/v1/schedules/runs?from={O.iso(start)}&to={O.iso(start + timedelta(days=1))}&tz={PT}")
        self.assertEqual(status, 200, answer)
        lane = next(lane for lane in answer["lanes"] if lane["id"] == "late-job")
        self.assertEqual([r["outcome"] for r in lane["runs"]], ["missed"], "a late run makes up only its own slot")


if __name__ == "__main__":
    unittest.main()
