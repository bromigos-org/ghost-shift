"""The goal keeper's `outside-labs` measure (agentlib/goalkeeper.py; goal
O17, control#4038): weeks in a row in which a company other than the ones
named after `except` merged at least one pull request in its own lab,
counted from the outside labs' own weekly reports.

    python3 -m unittest discover -s tests -p test_goalkeeper_outside_labs.py
"""

import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import goalkeeper as gk  # noqa: E402

NOW = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)      # a Thursday of ISO week 2026-W51
LINE = "outside-labs except bromigos,northwind at least 4"
OBJECTIVES = [{"id": "O17", "text": "Another company runs the ghosts in its own lab", "check": "four weeks in a row"}]


def week(n: int) -> str:
    return f"2026-W{n:02d}"


def report(company: str, n: int, merged: int = 1) -> dict:
    return {"company": company, "week": week(n), "merged": merged}


def count(reports):
    return gk.measure(gk.parse_check(LINE), {}, [], NOW, outside=reports)


class Parse(unittest.TestCase):
    def test_line_parses(self):
        check = gk.parse_check("outside-labs  except Bromigos,NORTHWIND at least 4")
        self.assertEqual((check.kind, check.names, check.target, check.at_most), ("outside-labs", ("bromigos", "northwind"), 4, False))

    def test_bad_lines_refused(self):
        for bad in ("outside-labs at least 4", "outside-labs except any at least 4", "outside-labs except tracker at least 1",
                    "outside-labs except bromigos at least all", "outside-labs except bromigos at most 2", "outside-labs except bromigos in 7d at least 2"):
            with self.assertRaises(gk.CheckError, msg=bad):
                gk.parse_check(bad)


class Streak(unittest.TestCase):
    def test_consecutive_weeks_up_to_the_current_week(self):
        out = count([report("acme", 51), report("acme", 50, 3), report("acme", 49)])
        self.assertEqual((out["value"], out["target"], out["source"]), (3, 4, "outside labs' own reports"))

    def test_the_current_week_may_not_have_merged_yet(self):
        self.assertEqual(count([report("acme", 50), report("acme", 49)])["value"], 2)

    def test_a_gap_ends_the_streak(self):
        self.assertEqual(count([report("acme", 51), report("acme", 50), report("acme", 48), report("acme", 47)])["value"], 2)

    def test_a_streak_that_ended_before_last_week_counts_nothing(self):
        self.assertEqual(count([report("acme", 49), report("acme", 48)])["value"], 0)

    def test_a_week_with_no_merge_breaks_the_streak(self):
        self.assertEqual(count([report("acme", 51), report("acme", 50, 0), report("acme", 49)])["value"], 1)

    def test_the_excluded_companies_never_count(self):
        ours = [report(name, n) for name in ("Bromigos", "northwind") for n in (48, 49, 50, 51)]
        self.assertIsNone(count(ours)["value"], "only the companies left out reported: no outside lab's report to count")
        self.assertEqual(count(ours + [report("acme", 51)])["value"], 1)

    def test_the_steadiest_company_sets_the_number(self):
        reports = [report("acme", 51), report("zeta", 51), report("zeta", 50), report("zeta", 49), report("zeta", 48)]
        out = count(reports)
        self.assertEqual(out["value"], 4)
        self.assertEqual(gk.gap(out["value"], out["target"], out["at_most"]), 0.0)

    def test_weeks_cross_the_year(self):
        now = datetime(2027, 1, 6, tzinfo=timezone.utc)                # 2027-W01
        reports = [{"company": "acme", "week": "2027-W01", "merged": 1}, {"company": "acme", "week": "2026-W53", "merged": 1},
                   {"company": "acme", "week": "2026-W52", "merged": 1}]
        self.assertEqual(gk.measure(gk.parse_check(LINE), {}, [], now, outside=reports)["value"], 3)

    def test_company_names_stay_out_of_the_number(self):
        out = count([report("acme", 51)])
        self.assertNotIn("acme", repr(out))


class Refused(unittest.TestCase):
    def test_no_reports_means_no_number(self):
        out = gk.measure(gk.parse_check(LINE), {}, [], NOW)
        self.assertIsNone(out["value"])
        self.assertIn("no number", out["why"])
        self.assertIsNone(gk.gap(out["value"], out["target"], out["at_most"]))

    def test_no_reports_in_the_digest_table(self):
        held = gk.numbers((("O17", gk.parse_check(LINE)),), OBJECTIVES, {}, [], NOW)
        entry = held["objectives"][0]
        self.assertEqual((entry["value"], entry["gap"]), (None, None))
        self.assertIn("no number: no outside lab's reports reached this run", gk.render(gk.plan(held, None, 3, 3)))

    def test_no_reports_in_an_empty_batch_is_no_number(self):
        out = count([])
        self.assertIsNone(out["value"])
        self.assertIn("no number: no usable outside lab's report", out["why"])

    def test_no_reports_usable_when_every_one_is_malformed_or_excluded(self):
        for reports in ([{"company": "acme", "week": "2026-51", "merged": 1}], [report("bromigos", 51), report("NORTHWIND", 50)]):
            out = count(reports)
            self.assertIsNone(out["value"], reports)
            self.assertIn("no number: no usable outside lab's report", out["why"])

    def test_a_valid_report_with_no_merges_counts_zero(self):
        held = gk.numbers((("O17", gk.parse_check(LINE)),), OBJECTIVES, {}, [], NOW, outside=[report("acme", 51, 0)])
        entry = held["objectives"][0]
        self.assertEqual((entry["value"], entry["gap"]), (0, 1.0))

    def test_a_week_ending_in_a_newline_is_left_out(self):
        out = count([{"company": "acme", "week": week(51) + "\n", "merged": 1}, report("acme", 50)])
        self.assertEqual(out["value"], 1)
        self.assertIn("1 report(s) left out", out["why"])

    def test_two_reports_for_one_company_and_week_conflict(self):
        out = count([report("acme", 51), report("acme", 50, 0), report("acme", 50, 2), report("acme", 49), report("acme", 48)])
        self.assertEqual(out["value"], 1, "a week whose reports disagree is not a confirmed merge week, and ends the run")
        self.assertIn("2 report(s) conflict", out["why"])
        self.assertNotIn("acme", out["why"])

    def test_a_streak_longer_than_ten_years_is_counted_whole(self):
        from datetime import timedelta
        monday = NOW.date() - timedelta(days=NOW.date().weekday())
        reports = []
        for back in range(600):
            year, number, _day = (monday - timedelta(weeks=back)).isocalendar()
            reports.append({"company": "acme", "week": f"{year}-W{number:02d}", "merged": 1})
        self.assertEqual(count(reports)["value"], 600)

    def test_a_streak_reaching_the_earliest_week_stops_there(self):
        now = datetime(1, 1, 10, tzinfo=timezone.utc)                  # 0001-W02; 0001-01-01 is the Monday of 0001-W01
        reports = [{"company": "acme", "week": "0001-W01", "merged": 1}]
        self.assertEqual(gk.measure(gk.parse_check(LINE), {}, [], now, outside=reports)["value"], 1)
        reports.append({"company": "acme", "week": "0001-W02", "merged": 1})
        self.assertEqual(gk.measure(gk.parse_check(LINE), {}, [], now, outside=reports)["value"], 2)
        first = datetime(1, 1, 3, tzinfo=timezone.utc)                 # still in 0001-W01: no last week to fall back to
        self.assertEqual(gk.measure(gk.parse_check(LINE), {}, [], first, outside=reports[:1])["value"], 1)
        self.assertEqual(gk.measure(gk.parse_check(LINE), {}, [], first, outside=[{"company": "acme", "week": "0001-W01", "merged": 0}])["value"], 0)

    def test_malformed_and_future_reports_are_left_out_and_said(self):
        bad = [{"company": "acme", "week": "2026-51", "merged": 1}, {"company": "acme", "week": week(51), "merged": True},
               {"company": "acme", "week": week(51), "merged": -1}, {"company": "", "week": week(51), "merged": 1},
               {"company": "acme", "week": week(52), "merged": 1}, {"company": "acme", "week": "2026-W60", "merged": 1}, "acme", None]
        out = count(bad + [report("acme", 50)])
        self.assertEqual(out["value"], 1)
        self.assertIn(f"{len(bad)} report(s) left out", out["why"])
        self.assertEqual(count([report("acme", 51)]).get("why"), None, "nothing is said when every report is whole")

    def test_numbers_feed_other_measures_unchanged(self):
        checks = (("O1", gk.parse_check("merged app in 7d at least 1")), ("O17", gk.parse_check(LINE)))
        objectives = [{"id": "O1", "text": "Ship"}] + OBJECTIVES
        held = gk.numbers(checks, objectives, {"app": {"closed_in_last_14_days": [{"merged_at": "2026-12-16T00:00:00Z"}]}}, [], NOW,
                          outside=[report("acme", 51)])
        self.assertEqual([e["value"] for e in held["objectives"]], [1, 1])


if __name__ == "__main__":
    unittest.main()
