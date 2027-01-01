"""The control repository's completed runs, kept once in the session store
(docs/sessions.md, "Runs kept once"; ticket 732 follow-up).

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

import contextlib
import io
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


    def test_a_run_asked_of_github_is_kept_for_the_next_run(self):
        """2026-12-14: the store kept runs back to 11-28 only, and the older lines' 238 runs were asked of
        GitHub one by one on every run. A run `ok` had to ask is kept with this run's copy."""
        def copy_with(asked):
            reader = session_tick.Reader(self.gh, fg.cfg(), fg.NOW, False)
            reader.asked_records.update(asked)
            with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                    mock.patch.object(session_tick.brokerclient, "answer", side_effect=self.store.answer):
                return session_tick.copy_runs(reader, BROKER)
        old = dict(run(70, hours=24 * 30), html_url="https://github.com/acme/control/actions/runs/70")
        said = copy_with({70: old})
        self.assertIn(70, [i for i, _a, _u in self.store.runs], "kept beside the listed ones")
        self.assertNotIn("html_url", self.store.newest(70))
        self.assertIn("3 new", said)
        self.assertNotIn(70, [i for i, _a in self.store.jobs], "an old run asked of GitHub: kept, its jobs not read")
        old_work = dict(run(80, ".github/workflows/work.yml", hours=24 * 30))
        self.asks.clear()
        copy_with({80: old_work})
        self.assertFalse([p for p, q in self.asks if p.endswith("/80/jobs")], "no jobs read for an asked work run")
        # And `ok` puts there only a completed run GitHub gave for that id.
        reader = session_tick.Reader(self.gh, fg.cfg(), fg.NOW, False)
        with mock.patch.object(self.gh, "workflow_run", side_effect=lambda o, r, i: {71: dict(run(71)), 72: dict(run(72, status="in_progress"))}.get(i)):
            for number in (71, 72, 73):
                reader.ok(number, ("tick.yml",), None)
        self.assertEqual(sorted(reader.asked_records), [71])

    def test_a_run_that_stops_at_the_cap_keeps_what_it_asked(self):
        """2026-12-14: the store lacked 238 runs and the cap is 150: each run asked the same first
        150 and stopped before its copy. What it asked goes into the store before it stops."""
        reader = session_tick.Reader(self.gh, fg.cfg(), fg.NOW, False)
        with mock.patch.object(self.gh, "workflow_run", side_effect=lambda o, r, i: dict(run(i, hours=24 * 30))):
            with self.assertRaises(session_tick.Unchecked):
                for number in range(1000, 1000 + session_tick.RUN_ASKS_MOST + 1):
                    reader.ok(number, ("tick.yml",), None)
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=self.store.answer), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(session_tick.keep_asked(reader, BROKER), session_tick.RUN_ASKS_MOST)
        self.assertEqual(len({i for i, _a, _u in self.store.runs}), session_tick.RUN_ASKS_MOST)
        self.assertNotIn("html_url", self.store.newest(1000))
        # The store away: nothing kept, and the stop still goes on (the caller re-raises).
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", return_value=(503, {})):
            self.assertEqual(session_tick.keep_asked(reader, BROKER), 0)

    def test_run_keeps_the_asked_runs_when_the_cap_stops_it(self):
        src = open(os.path.join(ROOT, "scripts", "session_tick.py"), encoding="utf-8").read()
        body = src.split("    stored = reader.use_store(broker)", 1)[1].split("    # The Runs ledger into the store", 1)[0]
        self.assertLess(body.index("except Unchecked:"), body.index("keep_asked(reader, broker)"))
        self.assertLess(body.index("keep_asked(reader, broker)"), body.index("raise"))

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

        def read(broker, path, ask, end=None, waits=None):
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


class JobsTooLarge(unittest.TestCase):
    """2026-12-12: the jobs read asked 1,000 runs with their jobs, the broker
    refused an answer over 1 MB (503, answer_too_large), and the run checks lost
    every run the reads by id had brought: each Plan asked ~1,700 runs of GitHub
    and ran past the job's 15 minutes."""

    def test_the_jobs_read_is_paged_small_and_its_failure_keeps_the_runs(self):
        asked = []

        def read(broker, path, ask, end=None, waits=None):
            asked.append(ask)
            if "ids" in ask:
                return {"runs": [run(i) for i in ask["ids"]], "jobs": {}}
            raise ledgers_fetch.NotDone("the store's runs could not be read (the account broker answered 503)")

        parts = {"runs": {"lines": [{"body": "<!-- agent-run kind=start repo=app issue=7 epoch=0 run=4601 -->"}]}}
        with mock.patch.object(ledgers_fetch, "_read", side_effect=read), contextlib.redirect_stdout(io.StringIO()) as said:
            runs = ledgers_fetch.fetch_runs(BROKER, "control", parts, fg.NOW, with_jobs=True)
        self.assertEqual([r["id"] for r in runs["records"]], [4601])
        self.assertEqual(runs["jobs"], {})
        self.assertEqual(asked[1]["limit"], ledgers_fetch.JOBS_A_READ)
        self.assertLessEqual(ledgers_fetch.JOBS_A_READ, 200)
        self.assertIn("the runs' jobs were not fetched", said.getvalue())

    def test_a_read_by_ids_the_store_cut_is_followed_and_a_failure_keeps_what_was_read(self):
        """control#2870: the store cuts a read by ids under its page's bytes and
        says which runs it left (`rest`); those are asked next. A read that
        fails after others keeps the runs already read."""
        asked = []
        ids = list(range(5001, 5008))

        def read(broker, path, ask, end=None, waits=None):
            asked.append(list(ask["ids"]))
            first, rest = ask["ids"][:3], ask["ids"][3:]
            return {"runs": [run(i) for i in first], "jobs": {}, "more": bool(rest), **({"rest": rest} if rest else {})}

        parts = {"runs": {"lines": [{"body": f"<!-- agent-run kind=start repo=app issue=7 epoch=0 run={i} -->"} for i in ids]}}
        with mock.patch.object(ledgers_fetch, "_read", side_effect=read):
            runs = ledgers_fetch.fetch_runs(BROKER, "control", parts, fg.NOW, with_jobs=False)
        self.assertEqual(sorted(r["id"] for r in runs["records"]), ids, "every run, three to a page")
        self.assertEqual(asked, [ids, ids[3:], ids[6:]])

        calls = []

        def failing(broker, path, ask, end=None, waits=None):
            calls.append(1)
            if len(calls) > 1:
                raise ledgers_fetch.NotDone("the store's runs could not be read (the account broker answered 503)")
            return read(broker, path, ask)

        with mock.patch.object(ledgers_fetch, "_read", side_effect=failing), contextlib.redirect_stdout(io.StringIO()) as said:
            runs = ledgers_fetch.fetch_runs(BROKER, "control", parts, fg.NOW, with_jobs=False)
        self.assertEqual([r["id"] for r in runs["records"]], ids[:3], "the page read before the failure is kept")
        self.assertIn("4 run(s) were not read from the store", said.getvalue())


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
