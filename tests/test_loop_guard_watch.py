"""The loop guard in the engine's lab runs (GS-886): business.yml
`work_local.loop_guard` reaches ghost's layer as its option, each lab run's
spent line names the mode, and the shift doctor's `loop_guard` check compares
the live runs before and after the switch, weekly."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

import doctor as doctor_steps
import work
from agentlib import doctor, loopwatch, markers, schedules


def spent(run, mode="", days=10, issue=None, tokens=(1000, 100), repo="app", trial=False):
    text = markers.spent_line(0, run, repo, issue or run, {"input": tokens[0], "output": tokens[1]}, {}, family="lab", loop_guard=mode, trial=trial)
    (seen,) = markers.spent_entries([{"body": text, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(hours=24 * days)}], ACTIONS_BOT)
    return seen


def merged(run, days, issue=None, repo="app", work_run=None):
    return {"repo": repo, "issue": issue or run, "pr": 1, "sha": "a" * 40, "run": 9, "by": "tick", "work": run if work_run is None else work_run,
            "trial": False, "at": NOW - timedelta(days=days)}


class TheLine(unittest.TestCase):
    def test_a_lab_runs_spent_line_names_its_loop_guard_and_old_readers_skip_it(self):
        text = markers.spent_line(0, 601, "app", 7, {"input": 10, "output": 2}, {}, family="lab", loop_guard="stop_first")
        self.assertEqual(text, "lab spent run=601 repo=app issue=7 input=10 output=2 loop_guard=1")
        (seen,) = markers.spent_entries([{"body": text, "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(minutes=5)}], ACTIONS_BOT)
        self.assertEqual((seen["loop_guard"], seen["tokens"], seen["windows"]), ("stop_first", {"input": 10, "output": 2}, {}))
        self.assertIsNone(spent(602)["loop_guard"], "a line from before the switch has none")
        for bad in ({"family": "", "loop_guard": "stop_first"}, {"family": "lab", "loop_guard": "sometimes"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                markers.spent_line(1, 1, "app", 1, {"input": 1}, {}, **bad)

    def test_the_business_setting_is_the_layers_option(self):
        cfg = fx.cfg()
        self.assertEqual(work.layer_options(cfg), {"loopGuard": {"mode": "stop_first"}})
        import dataclasses
        self.assertEqual(work.layer_options(dataclasses.replace(cfg, work_local_loop_guard="redirect")), {"loopGuard": {"mode": "redirect"}})

    def test_the_check_is_registered(self):
        self.assertIn("loop_guard", schedules.DOCTOR_CHECKS)
        self.assertIn("loop_guard", [name for name, _ in doctor.CHECKS])
        self.assertIn("loop_guard", doctor.CONTROL_REPO_CHECKS)


class Measure(unittest.TestCase):
    def runs(self, after_merged=8, before_merged=8, after_tokens=(1000, 100), n=12):
        # Before: 12 runs 30 to 41 days ago with no guard; after: 12 runs 4 to 15 days ago with stop_first.
        lines = [spent(100 + i, days=30 + i) for i in range(n)] + [spent(200 + i, "stop_first", days=4 + i, tokens=after_tokens) for i in range(n)]
        done = [merged(100 + i, 25) for i in range(before_merged)] + [merged(200 + i, 2) for i in range(after_merged)]
        return loopwatch.lab_runs(lines, done)

    def test_before_and_after_the_switch(self):
        found = loopwatch.compare(self.runs(), NOW)
        self.assertEqual((found["before"]["runs"], found["before"]["passed"], found["after"]["runs"], found["after"]["passed"]), (12, 8, 12, 8))
        self.assertEqual((found["before"]["tokens_median"], found["after"]["tokens_total"]), (1100, 12 * 1100))
        self.assertTrue(found["enough"])
        self.assertEqual(found["regression"], [])

    def test_a_lower_pass_rate_or_dearer_runs_is_a_regression(self):
        self.assertEqual(loopwatch.compare(self.runs(after_merged=5), NOW)["regression"], ["the pass rate fell from 67% to 42%"])
        self.assertEqual(loopwatch.compare(self.runs(after_tokens=(1300, 100)), NOW)["regression"],
                         ["the median run's tokens rose from 1,100 to 1,400"])
        self.assertEqual(loopwatch.compare(self.runs(n=5), NOW)["regression"], [], "too few runs: numbers only")
        self.assertFalse(loopwatch.compare(self.runs(n=5), NOW)["enough"])

    def test_what_counts(self):
        self.assertIsNone(loopwatch.compare(loopwatch.lab_runs([spent(1, days=5)], []), NOW), "nothing to compare before the switch")
        # A trial repository's run, and a run not yet merged nor 3 days old, are left out.
        lines = [spent(1, "stop_first", days=5), spent(2, "stop_first", days=1), spent(3, "stop_first", days=6, trial=True)]
        found = loopwatch.compare(loopwatch.lab_runs(lines, []), NOW)
        self.assertEqual(found["after"]["runs"], 1)
        # A merged line with no work run counts for its ticket when it came after the run.
        runs = loopwatch.lab_runs([spent(5, "stop_first", days=6, issue=50), spent(6, "stop_first", days=6, issue=60)],
                                  [merged(0, 5, issue=50, work_run=0), merged(0, 7, issue=60, work_run=0)])
        self.assertEqual([r["merged"] for r in runs], [True, False])


class Check(unittest.TestCase):
    def data(self, found):
        return {"loop_guard": None if found is None else {**found, "switch_at": markers.iso(found["switch_at"])}, "control_repo": "control",
                "taken_at": markers.iso(NOW)}

    def test_one_finding_a_week_with_the_numbers(self):
        (finding,) = doctor.check_loop_guard(self.data(loopwatch.compare(Measure.runs(Measure()), NOW)))
        year, week, _ = NOW.isocalendar()
        self.assertEqual((finding.key, finding.severity, finding.action), (f"loop_guard:{year}w{week:02d}", "info", "none"))
        self.assertIn("no regression since stop_first", finding.summary)
        self.assertIn("Before the switch: 12 run(s), 8 merged (67%), median 1,100 tokens a run", finding.summary)
        self.assertEqual(doctor.check_loop_guard(self.data(None)), [])

    def test_a_regression_is_a_ticket(self):
        (finding,) = doctor.check_loop_guard(self.data(loopwatch.compare(Measure.runs(Measure(), after_merged=4), NOW)))
        self.assertEqual((finding.severity, finding.action, finding.repo), ("slow", "ticket", "control"))
        self.assertIn("the pass rate fell from 67% to 33%", finding.summary)
        self.assertIn("work_local.loop_guard: redirect", finding.ticket_body)
        self.assertIn("## Done when", finding.ticket_body)


class TheCollector(unittest.TestCase):
    def test_mondays_only_from_the_accounts_and_runs_ledgers(self):
        monday = datetime(2026, 12, 14, 15, 20, tzinfo=timezone.utc)
        collector = doctor_steps.Collector(mock.Mock(), "acme", [], monday, control_repo="agents")
        lines = [{"body": markers.spent_line(0, 200 + i, "app", 200 + i, {"input": 10, "output": 1}, {}, family="lab", loop_guard="stop_first"),
                  "user": {"login": ACTIONS_BOT}, "created_at": markers.iso(monday - timedelta(days=5))} for i in range(2)]
        asked = []

        def ledger(base, since=None, months=2):
            asked.append((base, months))
            return lines if base == "Accounts" else []
        with mock.patch.object(collector, "ledger", side_effect=ledger):
            found = collector.loop_guard()
        self.assertEqual(asked, [("Accounts", 3), ("Runs", 3)])
        self.assertEqual((found["after"]["runs"], found["switch_at"]), (2, markers.iso(monday - timedelta(days=5))))
        tuesday = doctor_steps.Collector(mock.Mock(), "acme", [], monday + timedelta(days=1), control_repo="agents")
        with mock.patch.object(tuesday, "ledger", side_effect=AssertionError("read on a Tuesday")):
            self.assertIsNone(tuesday.loop_guard())


if __name__ == "__main__":
    unittest.main()
