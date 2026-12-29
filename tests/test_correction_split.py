"""The split of one ticket's writer work into its first attempt and its
corrections (agentlib/correctionsplit.py).

The ledgers are written with the real line writers (markers.run_marker,
writer_line, spent_line: the ones act.py and work.py use). The two tickets
are the shapes the Runs and Accounts ledgers and the run records held on
2026-12-25 for control#6357 (a first attempt, a fix round and a start
again after VECTOR narrowed it) and control#6358 (one run, merged): their
run ids, epochs, output tokens and the run records' first paragraphs as
scripts/work.py writes them ("7. The run record"), cut after the link.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from agentlib import correctionsplit, markers  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

BOT = "bromigos-agent[bot]"
URL = "https://github.com/example-org/control/actions/runs/"


def _at(text: str) -> str:
    return markers.iso(datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc))


class Ticket:
    def __init__(self, repo: str, issue: int):
        self.repo, self.issue = repo, issue
        self.runs, self.accounts, self.records = [], [], []

    def _add(self, target, body, at, author=ACTIONS_BOT):
        target.append({"body": body, "user": {"login": author}, "created_at": _at(at)})

    def start(self, at, epoch, tick, work, mode="new"):
        self._add(self.runs, markers.run_marker("start", self.repo, self.issue, epoch, mode, 2, task="b" * 32, run=tick), at)
        self._add(self.runs, markers.run_marker("dispatched", self.repo, self.issue, epoch, run=tick, work=work), at)

    def round(self, at, epoch, by, round_):
        """The round line, written by the run that asks for the round (`by`)."""
        self._add(self.runs, markers.run_marker("round", self.repo, self.issue, epoch, "new", 2, run=by, round_=round_), at)

    def writer(self, at, work, round_):
        """The round's own writer line, written by the round's run."""
        self._add(self.runs, markers.writer_line(self.repo, self.issue, work, round_, "cold", "resumed", "ok", "yes", -1), at)

    def spent(self, at, run, output, **more):
        tokens = {"input": 100, "output": output, "cache_read": 1000, "cache_write": 10, **more}
        if output is None:
            tokens.pop("output")
        self._add(self.accounts, markers.spent_line(2, run, self.repo, self.issue, tokens, {"seven_day": (0.21, 0.21)}), at)

    def record(self, at, run, took, author=BOT):
        self._add(self.records, (f"Agent run (new work) for #{self.issue}: started {at}, took {took} (limit 90 min), turns 42 "
                                 "(no turn limit: Claude Code runs until it stops making progress, within the 90-minute limit), "
                                 f"account 2, result: pull request #1 (1 commit(s), 1 file(s)). [Run]({URL}{run})\n\n### Receipt\n"), at, author)

    def split(self):
        return correctionsplit.split(self.repo, self.issue, self.runs, self.accounts, self.records, ledger_author=ACTIONS_BOT, record_author=BOT)


def with_corrections() -> Ticket:
    """control#6357: start 1 became run 51768976623; the reviewer asked for
    changes and fix round 2 ran as 51777411175; VECTOR narrowed the ticket
    and its new labelling's start became 51790872798, which merged."""
    t = Ticket("agents", 6357)
    t.start("2026-12-25T10:15:42Z", "20261225T100224Z", 51765602171, 51768976623)
    t.spent("2026-12-25T11:24:10Z", 51768976623, 31109)
    t.record("2026-12-25T11:24:22Z", 51768976623, "65m 18s")
    t.round("2026-12-25T11:24:16Z", "20261225T100224Z", 51768976623, 2)
    t.writer("2026-12-25T11:54:40Z", 51777411175, 2)
    t.spent("2026-12-25T11:54:33Z", 51777411175, 8110)
    t.record("2026-12-25T11:54:45Z", 51777411175, "27m 54s")
    t.start("2026-12-25T13:15:45Z", "20261225T130245Z", 51787644626, 51790872798)
    t.spent("2026-12-25T14:05:25Z", 51790872798, 31746)
    t.record("2026-12-25T14:05:32Z", 51790872798, "46m 12s")
    return t


def without_corrections() -> Ticket:
    """control#6358: one start, run 51770542550, merged as #6365."""
    t = Ticket("agents", 6358)
    t.start("2026-12-25T10:28:18Z", "20261225T100232Z", 51767864530, 51770542550)
    t.spent("2026-12-25T11:23:40Z", 51770542550, 30397)
    t.record("2026-12-25T11:23:47Z", 51770542550, "52m 16s")
    return t


class WithCorrections(unittest.TestCase):
    def test_with_corrections_split_agrees_with_the_records(self):
        t = with_corrections()
        result = t.split()
        self.assertEqual([r["run"] for r in result["first"]["runs"]], [51768976623])
        self.assertEqual(result["first"]["output"], 31109)
        self.assertEqual(result["first"]["active_s"], 65 * 60 + 18)
        self.assertEqual([(r["run"], r["event"], r["round"]) for r in result["corrections"]["runs"]],
                         [(51777411175, "round", 2), (51790872798, "new", 0)])
        self.assertEqual(result["corrections"]["output"], 8110 + 31746)
        self.assertEqual(result["corrections"]["active_s"], 27 * 60 + 54 + 46 * 60 + 12)
        self.assertEqual(result["unplaced"], [])
        reconciled = correctionsplit.reconcile(result, "agents", 6357)
        self.assertTrue(reconciled["agrees"], reconciled["problems"])
        self.assertEqual((reconciled["runs"], reconciled["output"]), (3, 70965))

    def test_with_corrections_table(self):
        t = with_corrections()
        result = t.split()
        table = correctionsplit.render(result, correctionsplit.reconcile(result, "agents", 6357))
        self.assertIn("| First attempt | 1 | first attempt | 31,109 | 65m 18s |", table)
        self.assertIn("| Corrections | 2 | fix round 2, start again | 39,856 | 74m 6s |", table)
        self.assertIn("Agrees with the Accounts ledger: 3 run(s), 70,965 output tokens.", table)

    def test_with_corrections_a_fix_start_and_a_restart_are_named(self):
        t = without_corrections()
        t.start("2026-12-25T12:00:00Z", "20261225T100232Z", 51767864531, 51770542551, mode="fix")
        t.start("2026-12-25T13:00:00Z", "20261225T100232Z", 51767864532, 51770542552, mode="restart")
        events = [r["event"] for r in t.split()["corrections"]["runs"]]
        self.assertEqual(events, ["fix", "restart"])


class WithoutCorrections(unittest.TestCase):
    def test_without_corrections_all_work_is_the_first_attempt(self):
        result = without_corrections().split()
        self.assertEqual(result["first"]["output"], 30397)
        self.assertEqual(result["first"]["active_s"], 52 * 60 + 16)
        self.assertEqual(result["corrections"]["runs"], [])
        self.assertEqual((result["corrections"]["output"], result["corrections"]["active_s"]), (0, 0))
        reconciled = correctionsplit.reconcile(result, "agents", 6358)
        self.assertTrue(reconciled["agrees"])
        table = correctionsplit.render(result, reconciled)
        self.assertIn("| Corrections | 0 | none | 0 | 0m 0s |", table)


class Missing(unittest.TestCase):
    def test_missing_spent_line_is_unknown_not_zero(self):
        t = with_corrections()
        t.accounts = [c for c in t.accounts if "run=51777411175" not in c["body"]]
        result = t.split()
        self.assertIsNone(result["corrections"]["output"])
        self.assertEqual(result["corrections"]["output_recorded"], 31746)
        self.assertEqual(result["corrections"]["output_missing"], 1)
        self.assertEqual(result["first"]["output"], 31109)
        table = correctionsplit.render(result)
        self.assertIn("unknown (31,746 recorded; 1 run(s) with no spent line)", table)
        self.assertNotIn("| 31,746 |", table)

    def test_missing_output_count_on_a_spent_line_is_unknown(self):
        t = without_corrections()
        t.accounts = []
        t.spent("2026-12-25T11:23:40Z", 51770542550, None)
        result = t.split()
        self.assertIsNone(result["first"]["output"])
        self.assertIn("unknown (0 recorded; 1 run(s) with no spent line)", correctionsplit.render(result))

    def test_missing_duration_took_unknown_is_unknown(self):
        t = without_corrections()
        t.records = []
        t.record("2026-12-25T11:23:47Z", 51770542550, "unknown")
        result = t.split()
        self.assertIsNone(result["first"]["active_s"])
        self.assertIn("unknown (0m 0s recorded; 1 run(s) with no recorded time)", correctionsplit.render(result))

    def test_missing_run_record_is_unknown(self):
        t = with_corrections()
        t.records = [c for c in t.records if "51790872798" not in c["body"]]
        result = t.split()
        self.assertIsNone(result["corrections"]["active_s"])
        self.assertEqual(result["corrections"]["active_s_recorded"], 27 * 60 + 54)

    def test_missing_first_start_says_so(self):
        t = with_corrections()
        t.runs = []
        result = t.split()
        self.assertIsNone(result["first"])
        self.assertTrue(any("first attempt is not known" in p for p in result["problems"]))
        self.assertIn("| First attempt | unknown |", correctionsplit.render(result))


class Records(unittest.TestCase):
    def test_only_the_bots_records_for_this_ticket_count(self):
        t = without_corrections()
        t.records = []
        t.record("2026-12-25T11:23:47Z", 51770542550, "1m 0s", author="someone")
        t.record("2026-12-25T11:23:47Z", 51770542550, "52m 16s")
        other = Ticket("agents", 1)
        other.record("2026-12-25T11:23:47Z", 51770542550, "9m 0s")
        t.records += other.records
        self.assertEqual(t.split()["first"]["active_s"], 52 * 60 + 16)

    def test_disagreeing_records_are_unknown(self):
        t = without_corrections()
        t.record("2026-12-25T11:30:00Z", 51770542550, "10m 0s")
        self.assertIsNone(t.split()["first"]["active_s"])

    def test_a_spent_line_written_twice_counts_once(self):
        t = without_corrections()
        t.spent("2026-12-25T11:23:41Z", 51770542550, 30397)
        result = t.split()
        self.assertEqual(result["first"]["output"], 30397)
        self.assertTrue(correctionsplit.reconcile(result, "agents", 6358)["agrees"])

    def test_disagreeing_spent_lines_are_unknown(self):
        t = without_corrections()
        t.spent("2026-12-25T11:23:41Z", 51770542550, 5)
        result = t.split()
        self.assertIsNone(result["first"]["output"])
        self.assertTrue(result["problems"])

    def test_a_run_no_event_names_is_unplaced(self):
        t = without_corrections()
        t.spent("2026-12-25T12:00:00Z", 51770542599, 700)
        result = t.split()
        self.assertEqual([r["run"] for r in result["unplaced"]], [51770542599])
        self.assertEqual(result["corrections"]["runs"], [])
        self.assertTrue(correctionsplit.reconcile(result, "agents", 6358)["agrees"])


class Command(unittest.TestCase):
    def test_command_prints_the_table_and_agrees(self):
        t = with_corrections()
        with tempfile.TemporaryDirectory() as tmp:
            paths = {}
            for name in ("runs", "accounts", "records"):
                paths[name] = Path(tmp) / f"{name}.json"
                paths[name].write_text(json.dumps(getattr(t, name)), encoding="utf-8")
            done = subprocess.run([sys.executable, str(ROOT / "scripts" / "correction_split.py"), "--runs", str(paths["runs"]),
                                   "--accounts", str(paths["accounts"]), "--records", str(paths["records"]), "--repo", "agents",
                                   "--issue", "6357", "--bot", BOT], capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("| Corrections | 2 | fix round 2, start again | 39,856 | 74m 6s |", done.stdout)
            as_json = subprocess.run([sys.executable, str(ROOT / "scripts" / "correction_split.py"), "--runs", str(paths["runs"]),
                                      "--accounts", str(paths["accounts"]), "--records", str(paths["records"]), "--repo", "agents",
                                      "--issue", "6357", "--bot", BOT, "--json"], capture_output=True, text=True, timeout=60)
            self.assertEqual(json.loads(as_json.stdout)["reconciled"]["output"], 70965)


if __name__ == "__main__":
    unittest.main()
