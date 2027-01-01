"""Exercise the offline commands using the real Runs and Accounts line writers."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from agentlib import markers

BOT = "github-actions[bot]"
SINCE = datetime(2026, 12, 1, tzinfo=timezone.utc)
UNTIL = SINCE + timedelta(hours=1)
EPOCH = "20261130T230000Z"


class Ledgers:
    """Synthetic comments. The writers are used by act.py (start_work,
    merged_line) and work.py (the round dispatch and finish's spent line).
    In particular the Runs marker's run= is not generally a writer run ID.
    """

    def __init__(self):
        self.runs = []
        self.accounts = []

    def _add(self, target, body, minute, author=BOT):
        target.append({"body": body, "user": {"login": author},
                       "created_at": markers.iso(SINCE + timedelta(minutes=minute))})

    def start(self, issue, minute, work, *, why="lane:quick", trial=False, author=BOT, mode="new", family="claude"):
        tick = 10_000 + len(self.runs)
        self._add(self.runs, markers.run_marker("start", "app", issue, EPOCH, mode, 1,
                                                run=tick, why=why, trial=trial, family=family), minute, author)
        self._add(self.runs, markers.run_marker("dispatched", "app", issue, EPOCH,
                                                run=tick, work=work, trial=trial), minute, author)

    def round(self, issue, parent, minute):
        self._add(self.runs, markers.run_marker("round", "app", issue, EPOCH, "new", 1,
                                                run=parent, round_=2), minute)

    def spent(self, issue, run, minute, tokens, *, family="claude", author=BOT):
        account = 0 if family == "gpt" else 1
        self._add(self.accounts, markers.spent_line(account, run, "app", issue, tokens,
                                                    None, family=family), minute, author)

    def merge(self, issue, minute, work=0, *, pr=None, author=BOT):
        pr = pr if pr is not None else 500 + issue
        # The tick writes the merge record, including for a person's merge
        # where the ledger writer has no work run ID.
        by = "tick" if work else "person"
        self._add(self.runs, markers.merged_marker("app", issue, pr, "a" * 40,
                                                  9000 + pr, by, work), minute, author)


def fixture():
    ledgers = Ledgers()
    ledgers.start(1, 0, 101)
    ledgers.spent(1, 101, 2, {"input": 100, "output": 12, "cache_read": 40, "cache_write": 10})
    ledgers.round(1, 101, 3)
    ledgers.spent(1, 201, 4, {"input": 50, "output": 5, "cache_read": 30})
    ledgers.merge(1, 5, work=201)
    ledgers.start(1, 6, 301, mode="fix", why="keep")
    ledgers.spent(1, 301, 7, {"input": 5000, "output": 900})

    ledgers.start(2, 1, 102)
    # Legacy merge has no work=. It can pass the ticket without crediting a run.
    ledgers.merge(2, 8)
    ledgers.start(3, 2, 103)
    ledgers.start(3, 6, 203, mode="fix", why="second_try", family="gpt")
    ledgers.spent(3, 203, 9, {"input": 20, "output": 3, "cache_read": 5}, family="gpt")
    ledgers.start(3, 12, 303, mode="restart", why="second_try")  # no cost row
    ledgers.spent(3, 303, 13, {"input": 900, "output": 90}, author="unaffiliated")
    for issue in range(4, 32):
        ledgers.start(issue, issue, 100 + issue)
        ledgers.spent(issue, 100 + issue, issue + 1, {"input": 10, "output": 1})

    ledgers.start(50, -2, 150)
    ledgers.start(50, 0, 250)
    ledgers.start(51, 0, 151, why="weights")
    ledgers.start(51, 1, 251)
    ledgers.start(52, 0, 152, trial=True)
    ledgers.start(53, 0, 153, author="unaffiliated")
    ledgers.start(54, 60, 154)
    ledgers.merge(3, 10, work=203, author="unaffiliated")
    # Files can be paginated and arrive out of time order.
    ledgers.runs.reverse()
    ledgers.accounts.reverse()
    return ledgers


class CascadeBaseline(unittest.TestCase):
    def command(self, action, ledgers, claim=None):
        with tempfile.TemporaryDirectory() as temp:
            area = Path(temp)
            runs, accounts = area / "runs.json", area / "accounts.json"
            runs.write_text(json.dumps([ledgers.runs[:30], ledgers.runs[30:]]), encoding="utf-8")
            accounts.write_text(json.dumps(ledgers.accounts), encoding="utf-8")
            command = [sys.executable, str(ROOT / "scripts/cascade_baseline.py"), action,
                       "--runs", str(runs), "--accounts", str(accounts),
                       "--since", markers.iso(SINCE), "--until", markers.iso(UNTIL)]
            if claim is not None:
                report = area / "report.json"
                report.write_text(json.dumps(claim), encoding="utf-8")
                command += ["--report", str(report)]
            return subprocess.run(command, check=False, cwd=ROOT, capture_output=True, text=True)

    def report(self, ledgers):
        result = self.command("report", ledgers)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def assertVerified(self, ledgers, report):
        result = self.command("verify", ledgers, report)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Verified 30 tickets against the supplied ledgers", result.stdout)

    def assertRejected(self, ledgers, report, explanation):
        result = self.command("verify", ledgers, report)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(explanation, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_reports_costs_and_outcomes(self):
        report = self.report(fixture())
        rows = report["tickets"]
        self.assertEqual([row["ticket"] for row in rows], [f"app#{i}" for i in range(1, 31)])
        self.assertEqual(rows[0]["initial"], {"run": 101, "tokens": {"input": 150, "cached": 40, "output": 12}})
        self.assertEqual(rows[0]["corrections"], [{"run": 201, "tokens": {"input": 80, "cached": 30, "output": 5}}])
        self.assertTrue(rows[0]["final_pass"])
        self.assertEqual(rows[0]["merge"]["work_run"], 201)
        self.assertTrue(rows[1]["final_pass"])
        self.assertIsNone(rows[1]["merge"]["work_run"])
        self.assertFalse(rows[2]["final_pass"])
        self.assertIsNone(rows[2]["initial"]["tokens"])
        self.assertEqual(rows[2]["corrections"], [
            {"run": 203, "tokens": {"input": 20, "cached": 5, "output": 3}},
            {"run": 303, "tokens": None},
        ])
        # The fixture records eligible merges for app#1 and app#2 out of its 30 selected tickets.
        self.assertEqual(report["totals"], {
            "initial": {"runs": 30, "missing_costs": 2, "input": 420, "cached": 40, "output": 39},
            "corrections": {"runs": 3, "missing_costs": 1, "input": 100, "cached": 35, "output": 8},
            "passed": 2, "pass_rate": 2 / 30,
        })

    def test_reports_costs_and_outcomes_after_a_correction_merges(self):
        ledgers = fixture()
        ledgers.merge(3, 10, work=203)
        report = self.report(ledgers)
        self.assertEqual([row["ticket"] for row in report["tickets"] if row["final_pass"]],
                         ["app#1", "app#2", "app#3"])
        self.assertEqual(report["tickets"][2]["merge"]["work_run"], 203)
        # Three of the 30 tickets now pass. The merge precedes the restart
        # without usage on app#3, leaving two correction runs with known costs.
        self.assertEqual(report["totals"], {
            "initial": {"runs": 30, "missing_costs": 2, "input": 420, "cached": 40, "output": 39},
            "corrections": {"runs": 2, "missing_costs": 0, "input": 100, "cached": 35, "output": 8},
            "passed": 3, "pass_rate": 0.1,
        })

    def test_independently_reconciles_claim_against_ledger_changes(self):
        ledgers = fixture()
        report = self.report(ledgers)
        self.assertVerified(ledgers, report)

        for field in ("initial", "corrections", "pass_rate", "passed"):
            with self.subTest(field=field):
                changed = copy.deepcopy(report)
                if isinstance(changed["totals"][field], dict):
                    changed["totals"][field]["input"] += 1
                else:
                    changed["totals"][field] = 0
                self.assertRejected(ledgers, changed, f"totals.{field}")

        # Same totals and pass rate, but wrong individual spend and outcome.
        changed = copy.deepcopy(report)
        changed["tickets"][0]["corrections"][0]["tokens"]["output"] += 1
        self.assertRejected(ledgers, changed, "app#1")
        changed = copy.deepcopy(report)
        changed["tickets"][1]["final_pass"] = False
        changed["tickets"][2]["final_pass"] = True
        self.assertRejected(ledgers, changed, "app#2")

        ledgers.accounts = [row for row in ledgers.accounts if "run=201 " not in row["body"]]
        ledgers.spent(1, 201, 4, {"input": 51, "output": 5, "cache_read": 30})
        self.assertRejected(ledgers, report, "app#1")

    def test_rejects_wrong_cohort_even_with_the_expected_count(self):
        ledgers = fixture()
        report = self.report(ledgers)
        for substitute in ("app#31", "app#50", "app#51", "app#52", "app#53", "app#54", "app#1"):
            with self.subTest(substitute=substitute):
                changed = copy.deepcopy(report)
                changed["tickets"][-1]["ticket"] = substitute
                self.assertRejected(ledgers, changed, "cohort")
        report["tickets"].pop()
        self.assertRejected(ledgers, report, "cohort")

        report = self.report(ledgers)
        ledgers.runs = [row for row in ledgers.runs if "repo=app issue=30 " not in row["body"]]
        self.assertEqual(self.report(ledgers)["tickets"][-1]["ticket"], "app#31")
        self.assertRejected(ledgers, report, "cohort")

    def test_rejects_unresolved_work_ids_and_never_falls_back(self):
        ledgers = fixture()
        ledgers.merge(3, 10, work=999)             # missing from both ledgers
        ledgers.merge(3, 10, work=201, pr=603)     # present, but belongs to app#1
        ledgers.merge(3, 10, work=303, pr=703)     # same ticket, dispatched after this merge
        ledgers.merge(3, 10, work=-1, pr=803)      # corrupt explicit ID must never become a legacy merge
        report = self.report(ledgers)
        row = report["tickets"][2]
        self.assertFalse(row["final_pass"])
        rejected = row["rejected_merges"]
        self.assertEqual([m["work_run"] for m in rejected], [999, 201, 303, None])
        self.assertEqual([m["reason"] for m in rejected], ["unresolved work run"] * 4)
        self.assertVerified(ledgers, report)
        row["merge"] = {k: v for k, v in rejected[0].items() if k != "reason"}
        row["final_pass"] = True
        report["totals"].update(passed=3, pass_rate=3 / 30)
        self.assertRejected(ledgers, report, "app#3")

    def test_rejects_outside_window_and_accepts_the_lower_boundary(self):
        ledgers = fixture()
        ledgers.merge(3, -1, work=103)
        ledgers.merge(3, 1, work=103, pr=603)  # inside global window, before first work
        ledgers.merge(3, 60, work=203, pr=703)  # exclusive upper boundary
        ledgers.merge(3, 61, pr=803)           # legacy merge after the cutoff
        ledgers.merge(4, 4, work=104)          # same second as first dispatch is eligible
        report = self.report(ledgers)
        row = report["tickets"][2]
        self.assertFalse(row["final_pass"])
        self.assertEqual([m["reason"] for m in row["rejected_merges"]], ["outside eligible window"] * 4)
        self.assertTrue(report["tickets"][3]["final_pass"])
        self.assertEqual(report["tickets"][3]["initial"]["tokens"], {"input": 10, "cached": 0, "output": 1})
        self.assertVerified(ledgers, report)
        row["merge"] = {k: v for k, v in row["rejected_merges"][2].items() if k != "reason"}
        row["final_pass"] = True
        report["totals"].update(passed=4, pass_rate=4 / 30)
        self.assertRejected(ledgers, report, "app#3")

    def test_requires_an_initial_dispatch_for_each_selected_ticket(self):
        ledgers = fixture()
        ledgers.runs = [row for row in ledgers.runs if "work=101 " not in row["body"]]
        result = self.command("report", ledgers)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("app#1: expected one dispatch for the initial start, found 0", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_requires_thirty_eligible_tickets(self):
        ledgers = Ledgers()
        ledgers.start(1, 0, 101)
        result = self.command("report", ledgers)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("eligible cohort has 1 tickets, needs 30", result.stderr)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
