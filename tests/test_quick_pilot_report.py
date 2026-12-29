"""The cost report for a supplied pilot cohort of quick tickets on the lab
first (ticket 1657; agentlib/quickpilot.py, scripts/quick_pilot_report.py):
lab starts, fallback starts and merges; starts per merge counts both kinds
of starts, the starts on tickets that never merged among them, and the
baseline is the same calculation. The ledger here is written with the
planner's own line writers (markers.run_marker, markers.merged_marker) and
read back with its own readers, so the report reads what the Runs ledger
really holds. No network."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)

import quick_pilot_report
from agentlib import markers, quickpilot

BOT = "github-actions[bot]"
EPOCH = "20261201T100000Z"
T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)


class Ledger:
    """GitHub comments on the Runs ledger, as the tick writes them."""

    def __init__(self):
        self.comments: list = []
        self.run = 100

    def _add(self, body: str, at: datetime, author: str = BOT):
        self.run += 1
        self.comments.append({"user": {"login": author}, "body": body, "created_at": markers.iso(at)})

    def start(self, repo, issue, family, at, why="lane:quick", handoff="", author=BOT):
        self._add(markers.run_marker("start", repo, issue, EPOCH, "new", 1, run=self.run, family=family, why=why, handoff=handoff) + f"\n{repo}#{issue}: start", at, author)

    def merged(self, repo, issue, at):
        self._add(markers.merged_marker(repo, issue, issue + 1000, "a" * 40, self.run, "tick"), at)

    def lines(self):
        return markers.run_entries(self.comments, BOT), markers.merged_entries(self.comments, BOT)


def pilot_ledger() -> Ledger:
    """Three pilot tickets: #1 solved by the lab alone; #2 the lab, a hand-off
    to Claude, merged; #3 the lab and a GPT hand-off, never merged."""
    led = Ledger()
    led.start("app", 1, "lab", T0)
    led.merged("app", 1, T0 + timedelta(hours=1))
    led.start("app", 2, "lab", T0 + timedelta(hours=2))
    led.start("app", 2, "", T0 + timedelta(hours=3), why="second_try", handoff="limit")
    led.merged("app", 2, T0 + timedelta(hours=4))
    led.start("app", 3, "lab", T0 + timedelta(hours=5))
    led.start("app", 3, "gpt", T0 + timedelta(hours=6), why="second_try", handoff="checks")
    return led


COHORT = [("app", 1), ("app", 2), ("app", 3)]


class Tally(unittest.TestCase):
    def test_lab_and_fallback_starts_and_merges(self):
        runs, merged = pilot_ledger().lines()
        t = quickpilot.tally(COHORT, runs, merged)
        self.assertEqual((t["tickets"], t["lab_starts"], t["fallback_starts"], t["starts"], t["merged"]), (3, 3, 2, 5, 2))
        self.assertEqual([(d["issue"], d["lab_starts"], d["fallback_starts"], d["merged"]) for d in t["tickets_detail"]],
                         [(1, 1, 0, True), (2, 1, 1, True), (3, 1, 1, False)])

    def test_starts_per_merge_counts_both_kinds_and_the_unmerged_tickets(self):
        runs, merged = pilot_ledger().lines()
        t = quickpilot.tally(COHORT, runs, merged)
        # 3 lab + 2 fallback starts over 2 merges; the unmerged #3's two starts are in it.
        self.assertEqual(t["starts_per_merge"], 2.5)
        # Lab starts alone (1.5), or the merged tickets' starts alone (3 / 2 = 1.5), would hide the cost of the hand-offs.
        self.assertNotEqual(t["starts_per_merge"], round(t["lab_starts"] / t["merged"], 2))
        merged_only = quickpilot.tally([("app", 1), ("app", 2)], runs, merged)
        self.assertEqual(merged_only["starts_per_merge"], 1.5)

    def test_nothing_merged_is_no_ratio(self):
        runs, merged = pilot_ledger().lines()
        t = quickpilot.tally([("app", 3)], runs, merged)
        self.assertEqual((t["starts"], t["merged"], t["starts_per_merge"]), (2, 0, None))

    def test_only_the_tick_lines_and_never_a_comparison_trial(self):
        led = pilot_ledger()
        led.start("app", 3, "claude", T0 + timedelta(hours=7), author="someone")
        runs, merged = led.lines()
        runs.append({**runs[0], "trial": True})
        t = quickpilot.tally(COHORT, runs, merged)
        self.assertEqual(t["starts"], 5)

    def test_a_ticket_that_never_started_counts_as_a_ticket(self):
        runs, merged = pilot_ledger().lines()
        t = quickpilot.tally(COHORT + [("app", 9)], runs, merged)
        self.assertEqual((t["tickets"], t["started"], t["starts"]), (4, 3, 5))


class Baseline(unittest.TestCase):
    def test_baseline_uses_the_same_calculation(self):
        led = pilot_ledger()
        # Before the pilot, three baseline tickets with the pilot's own pattern, counted by hand:
        # #30 one lab start, merged; #31 a lab start and a Claude start, merged; #32 a lab start
        # and a GPT start, never merged. 3 lab + 2 fallback = 5 starts over 2 merges = 2.5,
        # as for the pilot: a calculation that left out fallback starts (1.5) or the unmerged
        # ticket's starts (1.5) for either side would not give these numbers.
        b0 = T0 - timedelta(days=10)
        led.start("app", 30, "lab", b0)
        led.merged("app", 30, b0 + timedelta(hours=1))
        led.start("app", 31, "lab", b0 + timedelta(hours=2))
        led.start("app", 31, "", b0 + timedelta(hours=3), why="second_try", handoff="limit")
        led.merged("app", 31, b0 + timedelta(hours=4))
        led.start("app", 32, "lab", b0 + timedelta(hours=5))
        led.start("app", 32, "gpt", b0 + timedelta(hours=6), why="second_try", handoff="checks")
        runs, merged = led.lines()
        r = quickpilot.report(COHORT, runs, merged, baseline=[("app", 30), ("app", 31), ("app", 32)])
        for side in ("pilot", "baseline"):
            t = r[side]
            with self.subTest(side=side):
                self.assertEqual((t["tickets"], t["lab_starts"], t["fallback_starts"], t["starts"], t["merged"], t["starts_per_merge"]),
                                 (3, 3, 2, 5, 2, 2.5))
                self.assertEqual([(d["lab_starts"], d["fallback_starts"], d["merged"]) for d in t["tickets_detail"]],
                                 [(1, 0, True), (1, 1, True), (1, 1, False)])
        self.assertEqual(r["change_pct"], 0.0)

    def test_baseline_counts_fallback_and_unmerged_starts_too(self):
        led = pilot_ledger()
        # Before the pilot: #20 took a Claude start and a GPT start and merged; #21 one Claude start, never merged.
        led.start("app", 20, "", T0 - timedelta(days=10))
        led.start("app", 20, "gpt", T0 - timedelta(days=9), why="second_try")
        led.merged("app", 20, T0 - timedelta(days=8))
        led.start("app", 21, "", T0 - timedelta(days=5))
        runs, merged = led.lines()
        r = quickpilot.report(COHORT, runs, merged, baseline=[("app", 20), ("app", 21)])
        self.assertEqual((r["baseline"]["lab_starts"], r["baseline"]["fallback_starts"], r["baseline"]["merged"]), (0, 3, 1))
        self.assertEqual(r["baseline"]["starts_per_merge"], 3.0)
        self.assertEqual(r["baseline_from"], "supplied")
        self.assertEqual(r["change_pct"], round((2.5 / 3.0 - 1) * 100, 1))

    def test_default_baseline_is_the_quick_tickets_of_the_30_days_before(self):
        led = pilot_ledger()
        led.start("app", 20, "", T0 - timedelta(days=10))
        led.merged("app", 20, T0 - timedelta(days=9))
        led.start("app", 21, "", T0 - timedelta(days=40))       # too early
        led.start("app", 22, "", T0 - timedelta(days=3), why="")  # not of the quick lane
        led.start("app", 23, "", T0 + timedelta(days=1))         # after the pilot began
        led.start("app", 24, "", T0 - timedelta(days=4))         # in the window, a GPT hand-off, never merged
        led.start("app", 24, "gpt", T0 - timedelta(days=3), why="second_try")
        runs, merged = led.lines()
        self.assertEqual(quickpilot.baseline_keys(COHORT, runs), [("app", 20), ("app", 24)])
        r = quickpilot.report(COHORT, runs, merged)
        # By hand: #20 one start, merged; #24 two starts, not merged: 3 starts over 1 merge.
        b = r["baseline"]
        self.assertEqual((b["tickets"], b["lab_starts"], b["fallback_starts"], b["starts"], b["merged"], b["starts_per_merge"]),
                         (2, 0, 3, 3, 1, 3.0))
        self.assertEqual([(d["issue"], d["merged"]) for d in b["tickets_detail"]], [(20, True), (24, False)])
        self.assertIn("30 days before", r["baseline_from"])


class Cohort(unittest.TestCase):
    def test_parsed_in_order_once_each(self):
        self.assertEqual(quickpilot.parse_cohort(["app#1", "bromigos-org/site#2", {"repo": "app", "issue": 3}, "app#1"]),
                         [("app", 1), ("site", 2), ("app", 3)])
        self.assertEqual(quickpilot.parse_cohort({"tickets": ["app#4"]}), [("app", 4)])

    def test_refused(self):
        for bad in ("app#1", ["app"], ["app#0"], [{"repo": "app", "issue": "3"}], [{"issue": 3}], [7]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                quickpilot.parse_cohort(bad)


class Command(unittest.TestCase):
    def _run(self, *extra, cohort=None):
        led = pilot_ledger()
        led.start("app", 120, "", T0 - timedelta(days=10))
        led.merged("app", 120, T0 - timedelta(days=9))
        cohort = cohort if cohort is not None else [f"app#{n}" for n in range(1, 31)]
        with tempfile.TemporaryDirectory() as area:
            paths = {}
            for name, data in (("cohort", cohort), ("runs", [led.comments[:4], led.comments[4:]])):
                paths[name] = os.path.join(area, f"{name}.json")
                with open(paths[name], "w") as handle:
                    json.dump(data, handle)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = quick_pilot_report.main(["--cohort", paths["cohort"], "--runs", paths["runs"], *extra])
        return code, out.getvalue(), err.getvalue()

    def test_command_prints_lab_fallback_and_merges(self):
        code, out, err = self._run()
        self.assertEqual(code, 0, err)
        self.assertIn("Pilot (30 of 30 tickets): 30 tickets (3 started), 3 lab starts, 2 fallback starts, 5 starts in all, 2 merged; 2.5 starts per merge", out)
        self.assertIn("Baseline (quick tickets of the 30 days before): 1 tickets (1 started), 0 lab starts, 1 fallback starts, 1 starts in all, 1 merged; 1.0 starts per merge", out)
        self.assertIn("Against the baseline: starts per merge +150.0%.", out)
        self.assertIn("- app#3: 1 lab, 1 fallback, not merged", out)
        self.assertEqual(err, "")

    def test_command_json_and_a_short_cohort_is_said(self):
        code, out, err = self._run("--json", cohort=["app#1", "app#2", "app#3"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["pilot"]["starts_per_merge"], 2.5)
        self.assertIn("3 tickets, not 30", err)

    def test_command_unreadable_cohort_exits_2(self):
        code, _, err = self._run(cohort={"no": "tickets"})
        self.assertEqual(code, 2)
        self.assertIn("not a list of tickets", err)


if __name__ == "__main__":
    unittest.main()
