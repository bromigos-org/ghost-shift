"""What became of each work run, as scores on its trace (ticket 640;
agentlib/attemptscores.py): counted by code from the Runs and Reviews
ledgers and GitHub's reverts, packed by the prepare job, sent by the observe
job for the broker to write; and the attempt's own record on its root span.

    python3 -m unittest discover -s tests -v
"""

import base64
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import doctor  # noqa: E402
import work  # noqa: E402
from agentlib import attemptscores, brokerclient, traces  # noqa: E402

NOW = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)


def start(repo, issue, epoch, at, family="claude", model="claude-opus-5.5"):
    return {"kind": "start", "repo": repo, "issue": issue, "epoch": epoch, "at": at, "family": family, "model": model, "work": 0}


def dispatched(repo, issue, epoch, at, work_run):
    return {"kind": "dispatched", "repo": repo, "issue": issue, "epoch": epoch, "at": at, "work": work_run, "family": "claude", "model": ""}


def merged(repo, issue, pr, at, work_run, sha="a" * 40):
    return {"repo": repo, "issue": issue, "pr": pr, "sha": sha, "at": at, "work": work_run, "run": 1, "by": "tick", "trial": False}


def review(repo, issue, run, verdict, at, sha="b" * 40, round_=1):
    return SimpleNamespace(repo=repo, issue=str(issue), run=run, verdict=verdict, at=at, sha=sha, round=round_, error="")


def by_name(scores):
    return {(s["run"], s["name"]): s["value"] for s in scores}


class Counting(unittest.TestCase):
    def test_a_change_merged_in_time_and_then_left_alone(self):
        first = NOW - 40 * DAY
        runs = [start("app", 7, "E1", first), dispatched("app", 7, "E1", first + timedelta(minutes=1), 111)]
        # Its labelling is older than the look-back: only labellings of the last 37 days are scored.
        self.assertEqual(attemptscores.compute(runs, [merged("app", 7, 70, first + DAY, 111)], [], {}, NOW), [])
        first = NOW - 35 * DAY
        runs = [start("app", 7, "E1", first), dispatched("app", 7, "E1", first + timedelta(minutes=1), 111)]
        scores = by_name(attemptscores.compute(runs, [merged("app", 7, 70, first + 2 * DAY, 111)], [], {}, NOW))
        self.assertEqual((scores[(111, "merged_7d")], scores[(111, "merged_30d")], scores[(111, "merged_hours")]), (True, True, 48.0))
        self.assertEqual((scores[(111, "reverted_7d")], scores[(111, "reverted_30d")]), (False, False), "both windows have passed")
        self.assertEqual((scores[(111, "fixed_again_7d")], scores[(111, "fixed_again_30d")]), (False, False))

    def test_reverted_and_started_again_are_known_at_once_and_windows_wait(self):
        first = NOW - 10 * DAY
        change = merged("app", 8, 80, first + DAY, 222, sha="c" * 40)
        runs = [start("app", 8, "E1", first), dispatched("app", 8, "E1", first, 222), start("app", 8, "E2", first + 3 * DAY)]
        reverts = attemptscores.reverts_of([{"body": "Reverts bromigos-org/app#80", "pull_request": {"merged_at": "2026-11-24T10:00:00Z"}}], "bromigos-org")
        scores = by_name(attemptscores.compute(runs, [change], [], reverts, NOW))
        self.assertEqual((scores[(222, "reverted_7d")], scores[(222, "reverted_30d")]), (True, True))
        self.assertEqual((scores[(222, "fixed_again_7d")], scores[(222, "fixed_again_30d")]), (True, True))
        self.assertEqual(scores[(222, "merged_7d")], True)
        self.assertEqual(scores[(222, "merged_30d")], True)

    def test_unmerged_is_scored_on_its_last_run_once_the_window_passes(self):
        first = NOW - 8 * DAY
        runs = [start("app", 9, "E1", first), dispatched("app", 9, "E1", first, 301), dispatched("app", 9, "E1", first + DAY, 302)]
        scores = by_name(attemptscores.compute(runs, [], [], {}, NOW))
        self.assertEqual(scores, {(302, "merged_7d"): False}, "30 days have not passed: unknown, so not written")

    def test_a_review_is_a_verdict_on_the_run_it_reviewed(self):
        runs = [start("app", 7, "E1", NOW - DAY), dispatched("app", 7, "E1", NOW - DAY, 111)]
        scores = attemptscores.compute(runs, [], [review("app", 7, 111, "reject", NOW - DAY), review("app", 7, 111, "nonsense", NOW - DAY),
                                                  review("app", 7, 0, "approve", NOW - DAY)], {}, NOW)
        (verdict,) = [s for s in scores if s["name"] == "review_verdict"]
        self.assertEqual((verdict["run"], verdict["value"], verdict["family"], verdict["model"], verdict["ticket"]),
                         (111, "reject", "claude", "claude-opus-5.5", "app#7"))

    def test_every_score_is_one_the_broker_takes(self):
        sys.path.insert(0, os.path.join(ROOT, "broker"))
        import tracesread
        self.assertEqual(attemptscores.NAMES, tracesread.SCORE_NAMES)
        first = NOW - 35 * DAY
        runs = [start("app", 7, "E1", first), dispatched("app", 7, "E1", first, 111)]
        scores = attemptscores.compute(runs, [merged("app", 7, 70, first + DAY, 111)], [review("app", 7, 111, "approve", NOW - DAY)], {}, NOW)
        self.assertTrue(tracesread.check_scores({"scores": scores}))

    def test_reverts_named_both_ways_and_only_in_the_organisation(self):
        found = attemptscores.reverts_of([
            {"body": "Reverts other-org/app#80", "closed_at": "2026-11-24T10:00:00Z"},
            {"body": "This reverts commit " + "d" * 40 + ".", "closed_at": "2026-11-25T10:00:00Z"},
            {"body": "Reverts Bromigos-Org/app#81", "pull_request": {"merged_at": "2026-11-26T10:00:00Z"}}], "bromigos-org")
        self.assertEqual(set(found), {"d" * 40, ("app", 81)})

    def test_packed_for_the_observe_job(self):
        scores = [{"run": 1, "name": "merged_7d", "value": True, "key": "k", "family": "claude", "model": "", "ticket": "app#1"}]
        self.assertEqual(attemptscores.unpack(attemptscores.pack(scores)), scores)
        self.assertEqual(attemptscores.unpack("not base64!"), [])
        self.assertEqual(attemptscores.pack([]), "")


class TheObserveJob(unittest.TestCase):
    def test_it_sends_them_in_batches_with_its_identity(self):
        scores = [{"run": n + 1, "name": "merged_7d", "value": True, "key": "k", "family": "", "model": "", "ticket": ""} for n in range(700)]
        sent = []

        def post(broker, path, token, body, timeout=None, max_bytes=None):
            sent.append((path, token(), len(body["scores"])))
            return 200, {"written": len(body["scores"]), "refused": 0}
        with mock.patch.object(brokerclient, "post", post):
            doctor.trace_scores("http://broker:8080", lambda broker: "id-token", attemptscores.pack(scores))
        self.assertEqual(sent, [("/v1/traces/scores", "id-token", 500), ("/v1/traces/scores", "id-token", 200)])

    def test_the_workflow_carries_them(self):
        with open(os.path.join(ROOT, ".github", "workflows", "schedule.yml"), encoding="utf-8") as handle:
            workflow = handle.read()
        self.assertIn("trace_scores: ${{ steps.prepare.outputs.trace_scores }}", workflow)
        self.assertIn("TRACE_SCORES: ${{ needs.prepare.outputs.trace_scores }}", workflow)


class TheAttemptsRecord(unittest.TestCase):
    def test_round_reason_and_wait_on_the_root_span(self):
        labelled = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
        record = work.attempt_record({"round": 2, "mode": "fix", "reason": "review", "tries": 3, "pr": 70, "epoch": "20261202T100000Z"},
                                     int((labelled + timedelta(minutes=95)).timestamp() * 1e9))
        self.assertEqual(record, {"round": 2, "mode": "fix", "reason": "review", "tries": 3, "pr": 70, "waited_minutes": 95})
        fresh = work.attempt_record({"round": 1, "mode": "new", "reason": "", "tries": 1, "pr": None, "epoch": "0"}, 0)
        self.assertEqual((fresh["reason"], fresh["pr"], "waited_minutes" in fresh), ("start", None, False))

    def test_the_run_names_its_trace(self):
        import inspect
        source = inspect.getsource(work.run)
        self.assertIn("trace_id=traces_mod.run_trace_id(cfg.business, runtime.run_id())", source)
        self.assertIn("**attempt_record(inputs, trace.start)", source)
        self.assertEqual(len(traces.run_trace_id("Bromigos", 4242)), 32)
        self.assertEqual(traces.run_trace_id("Bromigos", 4242), traces.run_trace_id("bromigos", 4242))


if __name__ == "__main__":
    unittest.main()
