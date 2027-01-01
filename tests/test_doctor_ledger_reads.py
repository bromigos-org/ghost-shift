"""The shift doctor reads each control-repository ledger once a snapshot
: the state issues are listed once, and each issue's comments
are read once and shared by every check that asks, never the whole Runs
ledger of two months when a check wants seven days."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fake_github import NOW  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import runtime

TAKEN = datetime(2026, 12, 3, 6, 0, tzinfo=timezone.utc)
ISSUES = [{"number": 1, "title": "Runs 2026-12"}, {"number": 2, "title": "Runs 2026-11"}, {"number": 3, "title": "Reviews 2026-12"},
          {"number": 4, "title": "Runs 2026-10"}, {"number": 5, "title": "Plan cost 2026-11"}]


def comment(n, at):
    return {"id": n, "body": f"line {n}", "created_at": at, "updated_at": at, "user": {"login": "github-actions[bot]"}}


class LedgerReads(unittest.TestCase):
    def setUp(self):
        self.gh = mock.Mock()
        self.gh.paginate.return_value = ISSUES
        self.store = {1: [comment(1, "2026-11-20T00:00:00Z"), comment(2, "2026-12-02T00:00:00Z"), comment(3, "2026-12-03T05:00:00Z")],
                      2: [comment(4, "2026-11-28T00:00:00Z")], 3: [comment(5, "2026-12-03T01:00:00Z")]}

        def comments(org, repo, number, since=None):
            return [c for c in self.store.get(number, []) if since is None or c["updated_at"] >= since]
        self.gh.comments.side_effect = comments
        patcher = mock.patch.object(runtime, "STORE_LEDGERS", None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.collector = doctor_steps.Collector(self.gh, "acme", [{"name": "app"}], TAKEN, control_repo="control")

    def numbers(self, comments):
        return sorted(c["id"] for c in comments)

    def test_the_issues_are_listed_once_and_each_ledger_read_once(self):
        week = TAKEN - timedelta(days=7)
        self.assertEqual(self.numbers(self.collector.ledger("Runs", week)), [2, 3, 4])
        self.assertEqual(self.numbers(self.collector.ledger("Runs", TAKEN - timedelta(hours=6))), [3], "served from the first read")
        self.assertEqual(self.numbers(self.collector.ledger("Reviews", week)), [5])
        self.assertEqual(self.collector.ledger_issues(), ISSUES)
        self.assertEqual(self.gh.paginate.call_count, 1)
        self.assertEqual(sorted(c.args[2] for c in self.gh.comments.call_args_list), [1, 2, 3], "this month's and the last's, never October's")

    def test_an_earlier_since_reads_again_and_none_reads_all(self):
        self.collector.ledger("Runs", TAKEN - timedelta(days=1))
        self.assertEqual(self.numbers(self.collector.ledger("Runs")), [1, 2, 3, 4])
        self.assertEqual(self.numbers(self.collector.ledger("Runs", TAKEN - timedelta(days=2))), [2, 3])
        self.assertEqual(self.gh.comments.call_count, 4, "two issues, read twice: the wider read serves every later one")

    def test_a_ledger_read_whole_later_is_read_whole_first_once(self):
        """2026-12-07: skill_use and house_rules read a window of Runs and
        Reviews before same_family read both whole, so both were read twice
        (177 comment pages became 228). A ledger the snapshot reads whole
        is read whole once, and a window is served from it."""
        self.collector.whole_ledgers = {"Runs", "Reviews"}
        self.assertEqual(self.numbers(self.collector.ledger("Runs", TAKEN - timedelta(days=1))), [3])
        self.assertEqual(self.numbers(self.collector.ledger("Reviews", TAKEN - timedelta(days=1))), [5])
        self.assertEqual(self.numbers(self.collector.ledger("Runs")), [1, 2, 3, 4])
        self.assertEqual(self.numbers(self.collector.ledger("Runs", TAKEN - timedelta(days=7))), [2, 3, 4])
        self.assertEqual(sorted(c.args[2] for c in self.gh.comments.call_args_list), [1, 2, 3], "each issue once")
        self.assertTrue(all(c.kwargs.get("since") is None for c in self.gh.comments.call_args_list))

    def test_collect_reads_runs_and_reviews_whole(self):
        import inspect
        source = inspect.getsource(doctor_steps.Collector.collect_all)
        self.assertIn('self.whole_ledgers = {"Runs", "Reviews"}', source)
        self.assertLess(source.index("self.whole_ledgers"), source.index("self.skill_use("))

    def test_one_month_and_a_failed_read_is_not_kept(self):
        self.assertEqual(self.collector.ledger("Plan cost", TAKEN - timedelta(hours=1), months=1), [])
        self.gh.comments.side_effect = OSError("502")
        self.assertEqual(self.collector.ledger("Reviews"), [])
        self.assertNotIn(3, self.collector._ledger_reads)


if __name__ == "__main__":
    unittest.main()
