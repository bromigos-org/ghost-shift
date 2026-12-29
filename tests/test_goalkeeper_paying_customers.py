"""The goal keeper's `paying-customers` measure (agentlib/goalkeeper.py; goal
O18): how many customers outside the companies pay on
bromigos.org, from the platform's daily count from live Stripe that the
observe job reads through the broker (numbers only; no Stripe key in the
lab). A count that failed is "no number", never 0.

    python3 -m unittest discover -s tests -p test_goalkeeper_paying_customers.py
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
LINE = "paying-customers at least 1"
OBJECTIVES = [{"id": "O18", "text": "The first customers pay", "check": "at least one customer outside the company has paid"}]


def day_end(days_ago: int) -> str:
    """The end of the Pacific day `days_ago` days before today's (08:00 UTC in winter)."""
    end = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc) - timedelta(days=days_ago - 1)
    return end.strftime("%Y-%m-%dT%H:%M:%SZ")


def read(*counts, taken=NOW, complete=True) -> dict:
    """The observe job's sealed read: counts[0] for yesterday (Pacific), then older."""
    return {"schema": 1, "paying_customers": {"taken_at": taken.strftime("%Y-%m-%dT%H:%M:%SZ"), "complete": complete,
                                              "points": [{"day_end": day_end(n + 1), "count": c} for n, c in enumerate(counts) if c is not None]}}


def held() -> dict:
    return gk.numbers(gk.parse_checks({"O18": LINE}), OBJECTIVES, {}, [], NOW)


def entry_of(numbers: dict) -> dict:
    [entry] = numbers["objectives"]
    return entry


class Measure(unittest.TestCase):
    def test_the_line_is_strict(self):
        check = gk.parse_check(LINE)
        self.assertEqual((check.kind, check.target), ("paying-customers", 1))
        for bad in ("paying-customers at least 0", "paying-customers at least one", "paying-customers at most 1", "paying-customers"):
            with self.subTest(bad=bad), self.assertRaises(gk.CheckError):
                gk.parse_check(bad)

    def test_no_number_until_the_observe_job_reads_it(self):
        entry = entry_of(held())
        self.assertIsNone(entry["value"])
        self.assertEqual(entry["why"], "no number: the observe job's count of paying customers did not reach this run")
        # A broker or Stripe failure seals nothing: still no number, never 0.
        for nothing in (None, {}, {"paying_customers": {"points": []}}, {"paying_customers": {"taken_at": "x", "points": []}}):
            entry = entry_of(gk.with_paying_customers(held(), nothing))
            self.assertIsNone(entry["value"], nothing)
            self.assertIsNone(entry["gap"])

    def test_no_count_at_all_is_billing_not_live_yet(self):
        entry = entry_of(gk.with_paying_customers(held(), read()))
        self.assertEqual((entry["value"], entry["gap"]), (None, None))
        self.assertEqual(entry["why"], "no number: Stripe billing isn't live yet (no count of paying customers from the platform)")
        today = gk.plan(gk.with_paying_customers(held(), read()), {"trackers": []}, 3, 3)
        self.assertIn("Stripe billing isn't live yet", gk.render(today))

    def test_yesterdays_count_against_the_target(self):
        entry = entry_of(gk.with_paying_customers(held(), read(3, 2)))
        self.assertEqual((entry["value"], entry["target"], entry["gap"]), (3, 1, 0.0))
        self.assertNotIn("note", entry)
        self.assertNotIn("why", entry)
        # A real 0 from a run that worked is a number, and the whole gap.
        entry = entry_of(gk.with_paying_customers(held(), read(0)))
        self.assertEqual((entry["value"], entry["gap"]), (0, 1.0))
        today = gk.plan(gk.with_paying_customers(held(), read(0)), {"trackers": []}, 3, 3)
        self.assertIn("0 of 1", gk.render(today))

    def test_the_day_before_when_yesterday_has_none_said(self):
        entry = entry_of(gk.with_paying_customers(held(), read(None, 2)))
        self.assertEqual(entry["value"], 2)
        self.assertEqual(entry["note"], "yesterday had no count; this is 2026-12-17's")
        # A read that was not whole (two counts for one time, one kept): no number, not a wrong one.
        entry = entry_of(gk.with_paying_customers(held(), read(0, complete=False)))
        self.assertIsNone(entry["value"])
        self.assertEqual(entry["why"], "no number: the platform's count of paying customers could not be read whole")
        self.assertNotIn("note", entry)

    def test_an_old_count_is_no_number_not_zero(self):
        entry = entry_of(gk.with_paying_customers(held(), read(None, None, 5)))
        self.assertIsNone(entry["value"])
        self.assertEqual(entry["why"], "no number: the newest count of paying customers is of 2026-12-16; the platform's count has stopped")

    def test_two_counts_for_a_day_are_none(self):
        points = [{"day_end": day_end(1), "count": 2}, {"day_end": day_end(1), "count": 7}]
        got = {"paying_customers": {"taken_at": "2026-12-19T14:20:00Z", "complete": True, "points": points}}
        entry = entry_of(gk.with_paying_customers(held(), got))
        self.assertIsNone(entry["value"])
        self.assertEqual(entry["why"], "no number: the platform's counts of paying customers disagree")
        # Two series of the metric: the broker answers no points, not whole.
        entry = entry_of(gk.with_paying_customers(held(), read(complete=False)))
        self.assertEqual(entry["why"], "no number: the platform's count of paying customers could not be read whole")

    def test_as_of_the_read_not_the_clock_and_out_of_shape_left_out(self):
        # Read just after midnight Pacific: yesterday is the day that just ended.
        late = datetime(2026, 12, 19, 8, 5, tzinfo=timezone.utc)
        self.assertEqual(entry_of(gk.with_paying_customers(held(), read(6, taken=late)))["value"], 6)
        bad = {"paying_customers": {"taken_at": "2026-12-19T14:20:00Z", "complete": True, "points": [
            {"day_end": "2026-12-20T08:00:00Z", "count": 99}, {"day_end": "not a time", "count": 99},
            {"day_end": "2026-12-19T08:00:00", "count": 99}, {"day_end": day_end(1), "count": True},
            {"day_end": day_end(1), "count": -3}, {"day_end": day_end(2), "count": 2.5}, "x"]}}
        entry = entry_of(gk.with_paying_customers(held(), bad))
        self.assertIsNone(entry["value"])
        self.assertEqual(entry["why"], "no number: the platform's counts of paying customers were not usable")

    def test_not_met_is_never_rounded_to_met(self):
        self.assertEqual(gk.gap(9999, 10000, False), 0.001)
        self.assertEqual(gk.gap(10001, 10000, True), 0.001)
        self.assertEqual((gk.gap(1, 1, False), gk.gap(0, 1, False)), (0.0, 1.0))

    def test_other_measures_are_left_as_they_were(self):
        numbers = gk.numbers(gk.parse_checks({"O18": LINE, "O16": "outside-users at least 10 on 5 of 7 days"}),
                             OBJECTIVES + [{"id": "O16", "text": "Outside users", "check": "5 of 7 days"}], {}, [], NOW)
        before = [dict(e) for e in numbers["objectives"] if e["id"] == "O16"]
        after = gk.with_paying_customers(numbers, read(1))
        self.assertEqual([e for e in after["objectives"] if e["id"] == "O16"], before)
        self.assertEqual([e for e in after["objectives"] if e["id"] == "O18"][0]["value"], 1)

    def test_the_goal_keepers_schedule_measures_o18(self):
        directory = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schedules")
        if not os.path.exists(os.path.join(directory, "goal-keeper.md")):
            self.skipTest("a copy of the engine without this company's schedules")
        schedule = schedules.load_one(directory, "goal-keeper")
        self.assertEqual(dict(schedule.goal_checks)["O18"].line, LINE)


class BothJobs(unittest.TestCase):
    """The model job and the file job apply the same sealed reads (schedule.py
    `with_observed_counts`) and so count the same."""

    def test_the_sealed_reads_reach_both_measures(self):
        import schedule

        def sealed(data):
            return base64.b64encode(json.dumps(data).encode()).decode()
        outside = {"schema": 1, "outside_users": {"taken_at": "2026-12-19T14:20:00Z", "complete": True,
                                                  "points": [{"day_end": day_end(n), "count": 12} for n in range(1, 8)]}}
        checks = gk.parse_checks({"O18": LINE, "O16": "outside-users at least 10 on 5 of 7 days"})
        goals = OBJECTIVES + [{"id": "O16", "text": "Outside users", "check": "5 of 7 days"}]
        with mock.patch.dict(os.environ, {"PAYING_COUNT": sealed(read(2)), "OUTSIDE_USERS": sealed(outside)}):
            first = schedule.with_observed_counts(gk.numbers(checks, goals, {}, [], NOW))
            again = schedule.with_observed_counts(gk.numbers(checks, goals, {}, [], NOW))
        self.assertEqual(first, again)
        by_id = {e["id"]: e for e in first["objectives"]}
        self.assertEqual((by_id["O18"]["value"], by_id["O18"]["gap"]), (2, 0.0))
        self.assertEqual((by_id["O16"]["value"], by_id["O16"]["gap"]), (7, 0.0))
        with mock.patch.dict(os.environ, {"PAYING_COUNT": "not base64", "OUTSIDE_USERS": ""}):
            nothing = schedule.with_observed_counts(gk.numbers(checks, goals, {}, [], NOW))
        self.assertEqual({e["id"]: e["value"] for e in nothing["objectives"]}, {"O18": None, "O16": None})

    def test_the_file_jobs_plan_is_the_model_jobs(self):
        """The file job's archived_goal_plan and the model job's model_goal_plan (what run_model calls),
        from the same prepare numbers and sealed reads, make the same plan, both with the counts."""
        import inspect
        import tempfile

        import schedule

        def sealed(data):
            return base64.b64encode(json.dumps(data).encode()).decode()
        checks = gk.parse_checks({"O18": LINE, "O16": "outside-users at least 10 on 5 of 7 days"})
        goals = OBJECTIVES + [{"id": "O16", "text": "Outside users", "check": "5 of 7 days"}]
        outside = {"schema": 1, "outside_users": {"taken_at": "2026-12-19T14:20:00Z", "complete": True,
                                                  "points": [{"day_end": day_end(n), "count": 12} for n in range(1, 4)]}}
        prepared = gk.numbers(checks, goals, {}, [], NOW)
        tracker = {"trackers": []}
        with tempfile.TemporaryDirectory() as runner_temp:
            def unpack(tar, digest, area):
                os.makedirs(os.path.join(area, "data"), exist_ok=True)
                with open(os.path.join(area, "data", gk.FILE), "w", encoding="utf-8") as handle:
                    json.dump(prepared, handle)
                return True
            data_dir = os.path.join(runner_temp, "model-data")
            os.makedirs(data_dir)
            with open(os.path.join(data_dir, gk.FILE), "w", encoding="utf-8") as handle:
                json.dump(prepared, handle)
            env = {"PAYING_COUNT": sealed(read(None, 3)), "OUTSIDE_USERS": sealed(outside), "RUNNER_TEMP": runner_temp}
            with mock.patch.dict(os.environ, env), mock.patch.object(schedule.handoff, "unpack_verified", unpack), \
                 mock.patch.object(schedule, "tracker_snapshot", lambda: tracker):
                modelled = schedule.model_goal_plan(data_dir, tracker, 3, 24)
                filed = schedule.archived_goal_plan(mock.Mock(limit=lambda name: 24), mock.Mock(may_file=3))
            with open(os.path.join(data_dir, gk.PLAN_FILE), encoding="utf-8") as handle:
                written = json.load(handle)
        self.assertEqual(filed, modelled)
        self.assertEqual(written, modelled, "the model reads the plan with the counts")
        by_id = {e["id"]: e for e in filed["objectives"]}
        self.assertEqual((by_id["O18"]["value"], by_id["O18"]["note"]), (3, "yesterday had no count; this is 2026-12-17's"))
        self.assertEqual(by_id["O16"]["value"], 3)
        # run_model's goal keeper plans through model_goal_plan, nothing of its own.
        self.assertIn("today = model_goal_plan(data_dir, snapshot, schedule.may_file, cfg.limit(\"max_parallel_work\"))", inspect.getsource(schedule.run_model))


class Sealed(unittest.TestCase):
    """The observe job seals a checked time and whole numbers, nothing else of the answer."""

    def seal(self, answer, status=200, path=None) -> dict | None:
        sealed, asked = {}, []

        def post(broker, route, token, body):
            asked.append(route)
            return status, answer
        with mock.patch.object(brokerclient, "post", post), \
             mock.patch.object(doctor, "hand_on", lambda name, value: sealed.__setitem__(name, value)):
            doctor.paying_customers_numbers("https://broker", lambda broker: "token")
        self.assertEqual(asked, ["/v1/usage/paying"])
        if "paying_customers" not in sealed:
            return None
        return json.loads(base64.b64decode(sealed["paying_customers"]))["paying_customers"]

    def test_only_times_and_counts(self):
        got = self.seal({"schema": 1, "taken_at": "2026-12-19T14:20:00Z", "paying_customers": {
            "complete": True, "metric": "m", "points": [{"day_end": "2026-12-19T08:00:00+00:00", "count": 2, "customer": "cus_123 jane@example.com"},
                                                        {"day_end": "jane@example.com", "count": 3}]}})
        self.assertEqual(got, {"taken_at": "2026-12-19T14:20:00Z", "complete": False, "points": [{"day_end": "2026-12-19T08:00:00Z", "count": 2}]})
        self.assertNotIn("jane", json.dumps(got))
        self.assertNotIn("cus_", json.dumps(got))

    def test_a_failed_read_seals_nothing(self):
        # The broker's 503 (Google or the read failing), a 404 (read off): nothing, so "no number".
        self.assertIsNone(self.seal({"error": "unavailable"}, status=503))
        self.assertIsNone(self.seal({}, status=404))
        self.assertIsNone(self.seal({"schema": 1, "paying_customers": {"points": []}}), "no time")

    def test_sealed_under_its_own_name(self):
        self.assertEqual(doctor.SEALED["paying_customers"], "PAYING_COUNT")


if __name__ == "__main__":
    unittest.main()
