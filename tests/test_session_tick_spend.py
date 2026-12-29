"""What the session store's run spends of GitHub's allowance (2026-12-14: about
1,400 calls a run, 1,191 of them `actions/runs/N` for runs the store already
kept, and 127 pages of ledger comments the store already held; two runs an hour
were 2,800 of the 5,000 an hour the fleet's jobs share).

What these tests hold:

  * Every run the ledger lines name that the store keeps answers `ok` from the
    store's copy, with no call (`Reader.keep_runs`); only a run the store does
    not have yet, or one younger than the settle window, is asked.
  * The ledgers this run reads whole come from the store first, with only the
    tail after its last complete copy from GitHub (`Reader.use_store`), except
    in a backfill and in the day's whole-comparison hour.

No network: GitHub and the broker are fakes."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone
from unittest import mock

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import ledgers_fetch  # noqa: E402
import session_tick  # noqa: E402
from agentlib import github, ledgerstore, markers  # noqa: E402

OLD = "2026-11-20T10:00:00Z"


def record(number, status="completed"):
    return {"id": number, "name": "tick", "display_title": "tick", "path": ".github/workflows/tick.yml", "head_branch": "main",
            "event": "schedule", "status": status, "conclusion": "success", "created_at": OLD, "updated_at": OLD, "run_attempt": 1}


def line(number, comment_id):
    return {"id": comment_id, "body": f"<!-- agent-start repo=app issue=1 run={number} -->", "issue_url": "https://api.github.com/repos/acme/control/issues/23",
            "user": {"login": "github-actions[bot]"}, "created_at": OLD}


class Reading(unittest.TestCase):
    def setUp(self):
        self.addCleanup(github.KEPT_RUNS.clear)
        github.KEPT_COUNTS.update(kept=0, asked=0, young=0, listed=0)
        self.client = github.GitHub("x")
        with mock.patch.object(self.client, "get", return_value={"default_branch": "main"}):
            self.reader = session_tick.Reader(self.client, fg.cfg(), datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc), False)

    def store_read(self, kept):
        reads = []

        def answer(broker, path, ask, end=None):
            reads.append(len(ask["ids"]))
            return {"schema": 1, "runs": [record(i) for i in ask["ids"] if i in kept] + [record(i, "in_progress") for i in ask["ids"] if i == 1]}
        return reads, answer

    def test_a_thousand_lines_of_kept_runs_cost_no_call(self):
        lines = [line(10_000 + n, 50_000 + n) for n in range(1200)]
        reads, answer = self.store_read({10_000 + n for n in range(1200)})
        with mock.patch.object(ledgers_fetch, "_read", side_effect=answer), \
                mock.patch.object(self.client, "workflow_runs", side_effect=AssertionError("nothing missing: no list")):
            self.assertEqual(self.reader.keep_runs("http://broker:8080", lines), 1200)
        self.assertEqual(reads, [1000, 200], "by id, a thousand a read, as the tick's fetch reads them")
        with mock.patch.object(self.client, "get", side_effect=AssertionError("no call for a kept run")):
            for n in range(1200):
                self.reader.ok(10_000 + n, ("tick.yml",), None)
        self.assertEqual((self.reader.runs_asked, self.reader.runs_listed), (0, 0))

    def test_a_young_kept_run_costs_no_call_either(self):
        young = dict(record(77), created_at=markers.iso(datetime.now(timezone.utc)))
        with mock.patch.object(ledgers_fetch, "_read", return_value={"schema": 1, "runs": [young]}):
            self.reader.keep_runs("http://broker:8080", [line(77, 1)])
        with mock.patch.object(self.client, "get", side_effect=AssertionError("no call")):
            self.reader.ok(77, ("tick.yml",), None)
        self.assertEqual(self.reader.runs_asked, 0)

    def test_a_run_the_store_lacks_is_still_asked(self):
        reads, answer = self.store_read({7})
        newest = [record(8), record(500)]          # GitHub's newest list has 8, not 9
        with mock.patch.object(ledgers_fetch, "_read", side_effect=answer), \
                mock.patch.object(self.client, "workflow_runs", return_value=newest) as listed:
            self.assertEqual(self.reader.keep_runs("http://broker:8080", [line(7, 1), line(8, 2), line(9, 3), line(1, 4)]), 1,
                             "a run in progress is never kept")
        listed.assert_called_once()
        with mock.patch.object(self.client, "get", return_value=record(9)) as get:
            for number in (7, 8, 9):
                self.reader.ok(number, ("tick.yml",), None)
        get.assert_called_once()
        self.assertEqual((self.reader.runs_kept, self.reader.runs_listed, self.reader.runs_asked), (1, 1, 1))

    def test_a_store_that_cannot_be_read_stops_the_run(self):
        """2026-12-14 19:52Z: the broker did not answer once, the run asked GitHub for 1,498 runs and the
        workflow token the tick's dispatches need hit 0. Now it asks the store twice more, then stops."""
        broken = ledgers_fetch.NotDone("the account broker did not answer (URLError)")
        with mock.patch.object(ledgers_fetch, "_read", side_effect=broken) as read, mock.patch.object(session_tick, "_sleep") as slept, \
                mock.patch.object(self.client, "workflow_runs", side_effect=AssertionError("no GitHub fallback")):
            with self.assertRaisesRegex(session_tick.Unchecked, "nothing was sent; the next run starts here again"):
                self.reader.keep_runs("http://broker:8080", [line(7, 1)])
        self.assertEqual(read.call_count, 1 + len(session_tick.STORE_RUNS_WAITS))
        self.assertEqual([c.args[0] for c in slept.call_args_list], list(session_tick.STORE_RUNS_WAITS))
        self.assertFalse(issubclass(session_tick.Unchecked, session_tick.NotSent), "no step on the way swallows it")

    def test_a_store_that_answers_on_the_second_ask(self):
        answers = iter([ledgers_fetch.NotDone("no answer"), {"schema": 1, "runs": [record(7)]}])

        def read(*_args):
            found = next(answers)
            if isinstance(found, Exception):
                raise found
            return found
        with mock.patch.object(ledgers_fetch, "_read", side_effect=read), mock.patch.object(session_tick, "_sleep"):
            self.assertEqual(self.reader.keep_runs("http://broker:8080", [line(7, 1)]), 1)

    def test_more_asks_than_the_cap_stop_the_run(self):
        with mock.patch.object(self.client, "get", return_value=record(1)):
            for n in range(session_tick.RUN_ASKS_MOST):
                self.reader.ok(20_000 + n, ("tick.yml",), None)
            with self.assertRaises(session_tick.Unchecked):
                self.reader.ok(30_000, ("tick.yml",), None)
        self.assertEqual(self.reader.runs_asked, session_tick.RUN_ASKS_MOST)

    def test_a_backfill_may_still_ask_github(self):
        with mock.patch.object(self.client, "get", return_value={"default_branch": "main"}):
            reader = session_tick.Reader(self.client, fg.cfg(), datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc), True)
        with mock.patch.object(ledgers_fetch, "_read", side_effect=ledgers_fetch.NotDone("no")), mock.patch.object(session_tick, "_sleep"):
            self.assertEqual(reader.keep_runs("http://broker:8080", [line(7, 1)]), 0)
        self.assertIn("asked of GitHub", reader.warnings[0])

    def test_the_state_list_is_read_once_a_run(self):
        with mock.patch.object(self.client, "issues", return_value=[{"number": 1}]) as issues:
            for _ in range(5):
                self.assertEqual(self.reader._listed.state_list("acme", "control", "agent-state"), [{"number": 1}])
        issues.assert_called_once_with("acme", "control", labels="agent-state", state="all")

    def test_the_whole_ledgers_come_from_the_store_first(self):
        parts = []

        def fetched(broker, ledger, now):
            parts.append(ledger)
            return {"schema": 1, "ledger": ledger, "lines": [], "complete": None}
        with mock.patch.object(ledgers_fetch, "fetch_ledger", side_effect=fetched), \
                mock.patch.object(ledgers_fetch, "attach_refused", return_value="no line the store refuses") as refused:
            said = self.reader.use_store("http://broker:8080")
        self.assertEqual(parts, list(ledgerstore.READ_WHOLE))
        refused.assert_called_once()
        self.assertEqual(said, f"{len(ledgerstore.READ_WHOLE)} of {len(ledgerstore.READ_WHOLE)} ledgers store-first")
        stored = [line(5, 900)]
        with mock.patch.object(session_tick.ledgerread, "comments", return_value=(stored, {"source": "store"})) as read, \
                mock.patch.object(session_tick.runtime, "ledger_comments", side_effect=AssertionError("not GitHub's whole read")):
            self.assertEqual(self.reader.comments("Runs"), stored)
            self.assertEqual(self.reader.comments("Runs"), stored, "read once a run")
        read.assert_called_once()
        self.assertEqual(self.reader.sources, {"Runs": "store"})

    def test_a_ledger_the_store_cannot_give_is_githubs(self):
        def fetched(broker, ledger, now):
            if ledger == "reviews":
                raise ledgers_fetch.NotDone("the store did not answer")
            return {"schema": 1, "ledger": ledger, "lines": [], "complete": None}
        with mock.patch.object(ledgers_fetch, "fetch_ledger", side_effect=fetched), mock.patch.object(ledgers_fetch, "attach_refused"):
            self.reader.use_store("http://broker:8080")
        self.assertNotIn("reviews", self.reader.parts)
        with mock.patch.object(session_tick.runtime, "ledger_comments", return_value=[]) as whole:
            self.reader.comments("Reviews")
        whole.assert_called_once()
        self.assertIn("Reviews ledger was read whole from GitHub", self.reader.warnings[0])

    def test_the_days_whole_comparison_and_a_backfill_read_github_whole(self):
        for hour, backfill in ((session_tick.WHOLE_READ_HOUR_UTC, False), (17, True)):
            with mock.patch.object(self.client, "get", return_value={"default_branch": "main"}):
                reader = session_tick.Reader(self.client, fg.cfg(), datetime(2026, 12, 14, hour, 5, tzinfo=timezone.utc), backfill)
            with mock.patch.object(ledgers_fetch, "fetch_ledger", side_effect=AssertionError("not the store")):
                self.assertIn("whole from GitHub", reader.use_store("http://broker:8080"))
            self.assertEqual(reader.parts, {})

    def test_a_whole_copy_asked_for_reads_github_whole_at_any_hour(self):
        for whole in (True, False):
            with mock.patch.object(self.client, "get", return_value={"default_branch": "main"}):
                reader = session_tick.Reader(self.client, fg.cfg(), datetime(2026, 12, 14, 17, 5, tzinfo=timezone.utc), False, whole)
            self.assertEqual((reader.whole, reader.backfill), (whole, False), "whole, and still no backfill of two months' events")


if __name__ == "__main__":
    unittest.main()
