"""The control repository's completed runs, kept once in the session store
(docs/sessions.md, "Runs kept once"; EXAMPLE-732 follow-up).

What these tests hold:

  * The session store's run keeps each completed run once, from GitHub's run
    list (100 a call, never a call per run), forward from the newest it keeps
    and back a few pages a pass, and the jobs of new work and review runs
    once (`Copy`).
  * A GitHub client answers a kept run without a call, and counts both
    (`Client`); the fetch step brings the runs the ledgers' lines name, and a
    reader seeds them from its own run's file (`Fetch`).
  * The doctor's arch check takes a kept run's jobs without asking
    (`Doctor`); the Plan cost line says both counts (`Cost`).

No network: GitHub and the broker are fakes."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from datetime import timedelta
from unittest import mock

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import ledgers_fetch  # noqa: E402
import session_tick  # noqa: E402
from agentlib import github, ledgerread, markers, plancost  # noqa: E402

from test_session_tick import Fixture  # noqa: E402

BROKER = "http://broker:8080"


def run(run_id, path=".github/workflows/tick.yml", hours=2, status="completed", attempt=1, conclusion="success", ended=None):
    at = markers.iso(fg.NOW - timedelta(hours=hours))
    return {"id": run_id, "name": "x", "display_title": "x", "path": path, "head_branch": "main", "event": "schedule", "status": status,
            "conclusion": conclusion, "created_at": at, "updated_at": ended or at, "run_attempt": attempt,
            "html_url": "https://github.com/acme/control/actions/runs/1"}


class Store:
    """The store's runs, as migration 077 keeps them: one row per attempt and end; a read takes the newest."""

    def __init__(self):
        self.runs, self.jobs, self.posts = {}, {}, []

    def newest(self, run_id):
        found = sorted((r for (i, _a, _u), r in self.runs.items() if i == run_id), key=lambda r: (r["run_attempt"], r["updated_at"]))
        return found[-1] if found else None

    def answer(self, request, max_bytes=None, timeout=None):
        path = urllib.parse.urlsplit(request.full_url).path
        body = json.loads(request.data)
        if path == "/v1/sessions/runs/read":
            created = sorted(r["created_at"] for r in self.runs.values())
            found = [self.newest(i) for i in body.get("ids") or [] if self.newest(i)]
            return 200, {"schema": 1, "repo": body["repo"], "runs": found, "jobs": {}, "next": 0, "more": False,
                         "oldest": created[0] if created else None, "newest": created[-1] if created else None, "count": len(self.runs)}
        if path == "/v1/sessions/runs":
            self.posts.append(body)
            results = []
            for r in body.get("runs") or []:
                key = (r["id"], r["run_attempt"], r["updated_at"])
                results.append({"run_id": r["id"], "run_attempt": r["run_attempt"], "what": "run", "result": "held" if key in self.runs else "kept"})
                self.runs.setdefault(key, r)
            for j in body.get("jobs") or []:
                self.jobs.setdefault((j["run_id"], j["run_attempt"]), j["jobs"])
            return 200, {"schema": 1, "repo": body["repo"], "results": results}
        return 404, {}


class Copy(Fixture):
    def setUp(self):
        super().setUp()
        self.store = Store()
        self.listed = [run(1), run(2, ".github/workflows/work.yml"), run(3, status="in_progress")]
        self.asks = []

        def paginate(path, params=None, key=None, max_pages=50):
            self.asks.append((path, dict(params or {})))
            if path.endswith("/jobs"):
                return [{"id": 9, "name": "Agent", "labels": ["acme-lab"], "runner_name": "lab-1", "status": "completed", "conclusion": "success",
                         "steps": [{"name": "secret stuff"}]}]
            return list(self.listed)

        self.gh.paginate = paginate

    def copy(self):
        reader = session_tick.Reader(self.gh, fg.cfg(), fg.NOW, False)
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=self.store.answer):
            return session_tick.copy_runs(reader, BROKER), reader

    def test_each_completed_run_once_from_the_list_and_the_new_work_runs_jobs(self):
        said, _reader = self.copy()
        self.assertEqual(sorted(i for i, _a, _u in self.store.runs), [1, 2], "completed runs only")
        self.assertNotIn("html_url", self.store.newest(1), "only the fields the run check reads")
        self.assertEqual([i for i, _a in self.store.jobs], [2], "a work run's jobs, for the doctor; a tick's are not kept")
        self.assertNotIn("steps", self.store.jobs[(2, 1)][0])
        self.assertIn("2 new", said)
        lists = [p for p, q in self.asks if p.endswith("/actions/runs")]
        self.assertEqual(len(lists), 2, "forward, and back toward the oldest it should keep")
        self.asks.clear()
        said, _reader = self.copy()
        self.assertIn("0 new, 2 held already", said)
        self.assertFalse([p for p, q in self.asks if p.endswith("/jobs")], "a run's jobs are read once")
        forward = [q for p, q in self.asks if p.endswith("/actions/runs")][0]
        self.assertTrue(forward["created"].startswith(">="), forward)


    def test_a_re_run_is_kept_again_with_its_jobs_and_read_as_the_newest(self):
        self.listed = [run(5, ".github/workflows/work.yml", hours=72, conclusion="failure")]
        self.copy()
        self.listed = [run(5, ".github/workflows/work.yml", hours=72, attempt=2, conclusion="success",
                           ended=markers.iso(fg.NOW - timedelta(hours=70)))]
        self.asks.clear()
        said, _reader = self.copy()
        self.assertIn("1 new", said, "attempt 2 is kept as a row of its own")
        self.assertEqual(len([p for p, q in self.asks if p.endswith("/jobs")]), 1, "a re-run's jobs are read again")
        self.assertEqual(sorted(self.store.jobs), [(5, 1), (5, 2)])
        # A reader seeded from the store's read takes the newest attempt: success, never attempt 1's failure.
        self.addCleanup(github.KEPT_RUNS.clear)
        github.KEPT_RUNS[("control", 5)] = self.store.newest(5)
        client = github.GitHub("x")
        with mock.patch.object(client, "get", side_effect=AssertionError("no call")):
            found = client.workflow_run("acme", "control", 5)
        self.assertEqual((found["run_attempt"], found["conclusion"]), (2, "success"))


class Client(unittest.TestCase):
    def setUp(self):
        self.addCleanup(github.KEPT_RUNS.clear)
        self.addCleanup(github.KEPT_JOBS.clear)
        github.KEPT_COUNTS.update(kept=0, asked=0, young=0, listed=0)

    def test_a_kept_run_costs_no_call(self):
        client = github.GitHub("x")
        github.KEPT_RUNS[("control", 7)] = dict(run(7), created_at="2020-01-01T00:00:00Z")
        with mock.patch.object(client, "get", side_effect=AssertionError("no call")):
            self.assertEqual(client.workflow_run("acme", "Control", 7)["id"], 7)
        with mock.patch.object(client, "get", return_value=run(8)) as get:
            client.workflow_run("acme", "control", 8)
        get.assert_called_once()
        self.assertEqual(github.KEPT_COUNTS, {"kept": 1, "asked": 1, "young": 0, "listed": 0}, "the run asked was days old")

    def test_a_young_kept_run_is_asked_all_the_same(self):
        client = github.GitHub("x")
        github.KEPT_RUNS[("control", 9)] = dict(run(9), created_at=markers.iso(github.datetime.now(github.timezone.utc)))
        fresh = dict(run(9, attempt=2), created_at=markers.iso(github.datetime.now(github.timezone.utc)))
        with mock.patch.object(client, "get", return_value=fresh) as get:
            self.assertEqual(client.workflow_run("acme", "control", 9)["run_attempt"], 2)
        get.assert_called_once()
        self.assertEqual(github.KEPT_COUNTS["young"], 1, "counted: what the settle window costs")


class Fetch(unittest.TestCase):
    def test_the_runs_the_lines_name_and_a_reader_takes_them(self):
        self.addCleanup(github.KEPT_RUNS.clear)
        self.addCleanup(github.KEPT_JOBS.clear)
        asked = []

        def read(broker, path, ask):
            asked.append(ask)
            if "ids" in ask:
                return {"runs": [run(i) for i in ask["ids"]], "jobs": {}}
            return {"runs": [run(77, ".github/workflows/work.yml")], "jobs": {"77": {"run_attempt": 1, "jobs": [{"id": 1, "name": "Agent", "labels": ["acme-lab"]}]}},
                    "more": False}

        parts = {"runs": {"lines": [{"body": "<!-- agent-run kind=start repo=app issue=7 epoch=0 run=4601 -->"},
                                    {"body": "<!-- agent-run kind=merged repo=app issue=7 epoch=0 pr=3 sha=x run=4602 by=tick work=4700 -->"}]}}
        with mock.patch.object(ledgers_fetch, "_read", side_effect=read):
            runs = ledgers_fetch.fetch_runs(BROKER, "control", parts, fg.NOW, with_jobs=True)
        self.assertEqual(asked[0]["ids"], [4601, 4602, 4700])
        self.assertEqual(sorted(r["id"] for r in runs["records"]), [77, 4601, 4602, 4700])
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "ledgers.json")
            with open(path, "w", encoding="ascii") as handle:
                json.dump({"schema": 2, "run": 5, "job": "ledgers", "ledgers": {}, "runs": runs}, handle)
            self.assertEqual(ledgerread.use_runs(path, run=6), 0, "another run's file: nothing")
            self.assertEqual(ledgerread.use_runs(path, run=5, job="ledgers"), 4)
        self.assertIn(("control", 4601), github.KEPT_RUNS)
        self.assertEqual(github.KEPT_JOBS[("control", 77)], {"run_attempt": 1, "jobs": [{"id": 1, "name": "Agent", "labels": ["acme-lab"]}]})


class Doctor(unittest.TestCase):
    def test_the_arch_check_takes_a_kept_runs_jobs(self):
        import doctor
        self.addCleanup(github.KEPT_JOBS.clear)
        github.KEPT_JOBS[("control", 77)] = {"run_attempt": 1, "jobs": [{"name": "Agent", "labels": ["acme-lab"], "runner_name": "lab-1"}]}
        lanes = mock.Mock(amd64="acme-amd64", lane="acme-lab", any=set(), unread=False)
        collector = doctor.Collector(mock.Mock(), "acme", [], fg.NOW, control_repo="control")
        collector.lane_settings = lanes
        work = dict(run(77, ".github/workflows/work.yml"), display_title="work app#7 new a1", name="Work")
        collector.window_runs = lambda name: [work]
        collector.gh.paginate.side_effect = AssertionError("no call for a kept run's jobs")
        _settings, out = collector.arch()
        self.assertEqual(out[0]["jobs"][0]["labels"], ["acme-lab"])
        # Re-run since: the list shows attempt 2, the store kept attempt 1's jobs; GitHub is asked.
        collector.window_runs = lambda name: [dict(work, run_attempt=2)]
        collector.gh.paginate.side_effect = None
        collector.gh.paginate.return_value = [{"name": "Agent", "labels": ["acme-amd64"], "runner_name": "lab-2"}]
        _settings, out = collector.arch()
        self.assertEqual(out[0]["jobs"][0]["labels"], ["acme-amd64"])


class Window(unittest.TestCase):
    def test_two_hours_as_measured(self):
        # 35 of 6,604 runs re-run in the week to 2026-12-03, all by hand, the longest 34 minutes after its first end.
        self.assertEqual(github.KEPT_SETTLED_HOURS, 2)
        now = github.datetime.now(github.timezone.utc)
        self.assertTrue(github._settled({"created_at": markers.iso(now - timedelta(hours=3))}))
        self.assertFalse(github._settled({"created_at": markers.iso(now - timedelta(minutes=50))}))


class Listed(unittest.TestCase):
    def test_a_run_check_the_ticks_own_list_answered_is_counted_once(self):
        from types import SimpleNamespace

        from agentlib import planner
        self.addCleanup(github.KEPT_COUNTS.update, dict(github.KEPT_COUNTS))
        github.KEPT_COUNTS.update(kept=0, asked=0, young=0, listed=0)
        listed = run(11)
        me = SimpleNamespace(_run_cache={11: listed}, _listed={11}, control_branch="main", org="acme", control="control",
                             gh=SimpleNamespace(workflow_run=lambda *a: (_ for _ in ()).throw(AssertionError("no call"))))
        planner._Planner.run_ok(me, 11, ("tick.yml",))
        planner._Planner.run_ok(me, 11, ("tick.yml",))
        self.assertEqual((github.KEPT_COUNTS["listed"], github.KEPT_COUNTS["asked"]), (1, 0), "once, and never asked")


class Cost(unittest.TestCase):
    def test_runs_from_the_ticks_own_list_are_counted_too(self):
        cost = plancost.with_runs_kept(plancost.snapshot("ok", 1.0, 1, 0, 0.0, {}), {"kept": 0, "asked": 0, "young": 0, "listed": 12})
        line = plancost.ledger_line(cost)
        self.assertIn("listed_runs=12", line)
        (entry,) = plancost.entries([{"user": {"login": fg.ACTIONS_BOT}, "body": line}], fg.ACTIONS_BOT)
        self.assertEqual(entry["listed_runs"], 12)
        self.assertTrue(any("12 from this tick's own run list" in l for l in plancost.summary_lines(cost)))

    def test_the_line_says_both_counts(self):
        cost = plancost.with_runs_kept(plancost.snapshot("ok", 1.0, 1, 0, 0.0, {}), {"kept": 140, "asked": 3, "young": 2})
        line = plancost.ledger_line(cost)
        self.assertIn("store_runs=140 asked_runs=3 young_runs=2", line)
        (entry,) = plancost.entries([{"user": {"login": fg.ACTIONS_BOT}, "body": line}], fg.ACTIONS_BOT)
        self.assertEqual((entry["store_runs"], entry["asked_runs"], entry["young_runs"]), (140, 3, 2))
        self.assertTrue(any(l.startswith("Run checks: 140 run(s) from the session store") for l in plancost.summary_lines(cost)))


if __name__ == "__main__":
    unittest.main()
