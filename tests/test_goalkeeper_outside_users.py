"""The goal keeper's `outside-users` measure (agentlib/goalkeeper.py; goal
O16): of the last W days, how many had at least N people outside
the companies using their apps, from the platform's daily count that the
observe job reads through the broker (numbers only).

    python3 -m unittest discover -s tests -p test_goalkeeper_outside_users.py
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import base64  # noqa: E402
import json  # noqa: E402
from unittest import mock  # noqa: E402

import doctor  # noqa: E402
from agentlib import brokerclient, schedules  # noqa: E402
from agentlib import goalkeeper as gk  # noqa: E402

NOW = datetime(2026, 12, 19, 14, 20, tzinfo=timezone.utc)   # the goal keeper's run, 06:20 Pacific
LINE = "outside-users at least 10 on 5 of 7 days"
OBJECTIVES = [{"id": "O16", "text": "People outside the company use BRODEC and bromigOS every day", "check": "5 of every 7 days, 10 people"}]


def day_end(days_ago: int) -> str:
    """The end of the Pacific day `days_ago` days before today's (08:00 UTC in winter)."""
    end = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc) - timedelta(days=days_ago - 1)
    return end.strftime("%Y-%m-%dT%H:%M:%SZ")


def read(*counts, taken=NOW, complete=True) -> dict:
    """The observe job's sealed read: counts[0] for yesterday (Pacific), then older."""
    return {"schema": 1, "outside_users": {"taken_at": taken.strftime("%Y-%m-%dT%H:%M:%SZ"), "complete": complete,
                                           "points": [{"day_end": day_end(n + 1), "count": c} for n, c in enumerate(counts) if c is not None]}}


def held() -> dict:
    return gk.numbers(gk.parse_checks({"O16": LINE}), OBJECTIVES, {}, [], NOW)


class Measure(unittest.TestCase):
    def test_the_line_is_strict(self):
        check = gk.parse_check(LINE)
        self.assertEqual((check.kind, check.least, check.target, check.days), ("outside-users", 10, 5, 7))
        for bad in ("outside-users at least 10 on 8 of 7 days", "outside-users at least 10 on 0 of 7 days", "outside-users at least 10 on 5 of 15 days",
                    "outside-users at least ten on 5 of 7 days", "outside-users at least 10 on 5 of 7"):
            with self.subTest(bad=bad), self.assertRaises(gk.CheckError):
                gk.parse_check(bad)

    def test_no_number_until_the_observe_job_reads_it(self):
        [entry] = held()["objectives"]
        self.assertIsNone(entry["value"])
        self.assertIn("no number", entry["why"])
        for nothing in (None, {}, {"outside_users": {"points": []}}, {"outside_users": {"taken_at": "x", "points": []}}):
            [entry] = gk.with_outside_users(held(), nothing)["objectives"]
            self.assertIsNone(entry["value"], nothing)
            self.assertIsNone(entry["gap"])

    def test_days_met_of_the_window(self):
        [entry] = gk.with_outside_users(held(), read(12, 10, 9, 30, 11, 10, 2, 50))["objectives"]
        # Of the 7 days: 12, 10, 30, 11, 10 meet it; 9 and 2 do not; the 8th day is outside the window.
        self.assertEqual((entry["value"], entry["target"], entry["gap"]), (5, 5, 0.0))
        self.assertNotIn("note", entry)

    def test_a_day_without_a_count_is_not_met_and_the_digest_says_so(self):
        [entry] = gk.with_outside_users(held(), read(12, None, 15, None, 11, 10, 10))["objectives"]
        self.assertEqual((entry["value"], entry["gap"]), (5, 0.0))
        self.assertEqual(entry["note"], "2 of the last 7 days had no count, counted as not met")
        today = gk.plan(gk.with_outside_users(held(), read(12, None, 15, None, 11, 10, 10)), {"trackers": []}, 3, 3)
        self.assertIn("2 of the last 7 days had no count", gk.render(today))
        [entry] = gk.with_outside_users(held(), read())["objectives"]
        self.assertEqual((entry["value"], entry["gap"]), (0, 1.0))
        self.assertIn("7 of the last 7 days had no count", entry["note"])
        [entry] = gk.with_outside_users(held(), read(12, 12, 12, 12, 12, 12, 12, complete=False))["objectives"]
        self.assertEqual(entry["note"], "the read was not whole")

    def test_whole_pacific_days_as_of_the_read_not_the_clock(self):
        # Read just after midnight Pacific: yesterday is the day that just ended.
        late = datetime(2026, 12, 19, 8, 5, tzinfo=timezone.utc)
        [entry] = gk.with_outside_users(held(), read(12, 12, 12, 12, 12, taken=late))["objectives"]
        self.assertEqual(entry["value"], 5)
        # Across the autumn clock change: the 25-hour day is one day.
        fall = datetime(2026, 11, 3, 14, 20, tzinfo=timezone.utc)
        points = [{"day_end": "2026-11-03T08:00:00Z", "count": 20}, {"day_end": "2026-11-02T08:00:00Z", "count": 20},
                  {"day_end": "2026-11-01T07:00:00Z", "count": 20}]
        check = gk.parse_check(LINE)
        self.assertEqual(gk.outside_users_days(check, points, fall), (3, 4))
        # An intraday point counts for its own day only, and two counts for one day are none.
        points = [{"day_end": "2026-12-18T20:00:00Z", "count": 50}, {"day_end": "2026-12-19T08:00:00Z", "count": 50},
                  {"day_end": "2026-12-18T08:00:00Z", "count": 50}, {"day_end": "2026-12-18T08:00:00Z", "count": 1}]
        self.assertEqual(gk.outside_users_days(check, points, NOW), (1, 6))

    def test_points_out_of_shape_or_after_the_read_are_left_out(self):
        bad = {"outside_users": {"taken_at": "2026-12-19T14:20:00Z", "complete": True, "points": [
            {"day_end": "2026-12-20T08:00:00Z", "count": 99}, {"day_end": "not a time", "count": 99},
            {"day_end": "2026-12-19T08:00:00", "count": 99}, {"day_end": day_end(1), "count": True},
            {"day_end": day_end(2), "count": -3}, {"day_end": day_end(3), "count": 2.5}, "x"]}}
        [entry] = gk.with_outside_users(held(), bad)["objectives"]
        self.assertEqual(entry["value"], 0)

    def test_other_measures_are_left_as_they_were(self):
        numbers = gk.numbers(gk.parse_checks({"O16": LINE, "O9": "digests docs-keeper in 7d at least all"}),
                             OBJECTIVES + [{"id": "O9", "text": "Docs", "check": "every week"}], {}, [], NOW)
        before = [dict(e) for e in numbers["objectives"] if e["id"] == "O9"]
        after = gk.with_outside_users(numbers, read(12))
        self.assertEqual([e for e in after["objectives"] if e["id"] == "O9"], before)

    def test_the_goal_keepers_schedule_measures_o16(self):
        directory = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schedules")
        if not os.path.exists(os.path.join(directory, "goal-keeper.md")):
            self.skipTest("a copy of the engine without this company's schedules")
        schedule = schedules.load_one(directory, "goal-keeper")
        self.assertEqual(dict(schedule.goal_checks)["O16"].line, LINE)


class Sealed(unittest.TestCase):
    """The observe job seals a checked time and whole numbers, nothing else of the answer."""

    def seal(self, answer, status=200) -> dict | None:
        sealed = {}
        with mock.patch.object(brokerclient, "post", lambda broker, path, token, body: (status, answer)), \
             mock.patch.object(doctor, "hand_on", lambda name, value: sealed.__setitem__(name, value)):
            doctor.outside_users_numbers("https://broker", lambda broker: "token")
        if "outside_users" not in sealed:
            return None
        return json.loads(base64.b64decode(sealed["outside_users"]))["outside_users"]

    def test_only_times_and_counts(self):
        got = self.seal({"schema": 1, "taken_at": "2026-12-19T14:20:00Z", "outside_users": {
            "complete": True, "metric": "m", "points": [{"day_end": "2026-12-19T08:00:00+00:00", "count": 12, "who": "jane@example.com"},
                                                        {"day_end": "jane@example.com", "count": 3}, {"day_end": "2026-12-18T08:00:00Z", "count": -1}]}})
        self.assertEqual(got, {"taken_at": "2026-12-19T14:20:00Z", "complete": False,
                               "points": [{"day_end": "2026-12-19T08:00:00Z", "count": 12}]})
        self.assertNotIn("jane", json.dumps(got))

    def test_nothing_sealed_without_a_good_answer(self):
        self.assertIsNone(self.seal({}, status=404))
        self.assertIsNone(self.seal({"schema": 1, "outside_users": {"points": []}}), "no time")


if __name__ == "__main__":
    unittest.main()
