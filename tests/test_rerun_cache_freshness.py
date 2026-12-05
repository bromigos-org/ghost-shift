from __future__ import annotations

import unittest
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import timedelta
from unittest import mock

import fake_github as fg
import session_tick
from agentlib import github, kept, markers, starts, planner
from test_runs_kept import run, Copy
from test_starts import Scene, TICK


class RerunFreshness(unittest.TestCase):
    def setUp(self):
        self.addCleanup(github.KEPT_RUNS.clear)
        self.old = run(77, hours=72)
        self.fresh = dict(self.old, run_attempt=2, updated_at=markers.iso(fg.NOW))
        github.KEPT_RUNS[("control", 77)] = self.old
        self.client = github.GitHub("test")
        self.client.repo = lambda *args: {"default_branch": "main"}
        self.reader = session_tick.Reader(self.client, fg.cfg(), fg.NOW, False)
        self.requests = []
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fixture.requests.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(fixture.fresh).encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.client.api = f"http://127.0.0.1:{server.server_port}"
        url = f"{self.client.api}/repos/acme/control/actions/runs/77"
        self.client.kept = kept.Kept("acme", "control", "agent-state", github.ACTIONS_BOT,
                                    {url: {"body": json.dumps(self.old).encode(), "etag": "old", "link": "",
                                           "read_at": time.time(), "checked_at": time.time()}})

    def test_three_day_rerun_line_refreshes_once(self):
        self.assertFalse(starts.run_checks_out(self.client.workflow_run("acme", "control", 77), ("tick.yml",), "main", at=fg.NOW))
        self.assertEqual(self.client.get("repos/acme/control/actions/runs/77")["run_attempt"], 1)
        self.assertEqual(self.requests, [])
        for _ in range(3):
            self.assertTrue(self.reader.ok(77, ("tick.yml",), fg.NOW))
        self.assertEqual(self.requests, ["/repos/acme/control/actions/runs/77"])
        self.assertEqual(self.client.kept.kept_used, 1)

    def test_old_valid_line_keeps_zero_request_behavior(self):
        self.assertTrue(self.reader.ok(77, ("tick.yml",), fg.NOW - timedelta(hours=72)))
        self.assertEqual(self.requests, [])

    def test_refreshed_wrong_identity_and_late_line_are_refused(self):
        for changes, at in (({"path": ".github/workflows/evil.yml"}, fg.NOW),
                            ({"head_branch": "other"}, fg.NOW),
                            ({"event": "pull_request"}, fg.NOW),
                            ({"id": 78}, fg.NOW),
                            ({}, fg.NOW + timedelta(hours=1))):
            with self.subTest(changes=changes, at=at):
                self.client._refreshed_runs.clear()
                self.fresh = dict(self.old, run_attempt=2, updated_at=markers.iso(fg.NOW), **changes)
                self.assertFalse(self.reader.ok(77, ("tick.yml",), at))
        self.assertEqual(len(self.requests), 5)

    def test_wrong_cached_identity_does_not_prompt_refresh(self):
        self.reader._runs[77] = dict(self.old, head_branch="other")
        self.assertFalse(self.reader.ok(77, ("tick.yml",), fg.NOW))
        self.assertEqual(self.requests, [])

    def test_planner_cached_run_uses_same_authoritative_proof(self):
        plan = object.__new__(planner._Planner)
        plan.gh, plan.cfg, plan.control_branch = self.client, fg.cfg(), "main"
        plan._run_cache, plan._listed = {77: self.old}, set()
        self.assertTrue(plan.run_ok(77, ("tick.yml",), at=fg.NOW))
        self.assertFalse(plan.run_ok(77, ("work.yml",), at=fg.NOW))
        self.assertEqual(len(self.requests), 1)

    def test_start_check_refreshes_writer_but_retains_input_binding(self):
        scene = Scene("work", tick=dict(self.old, id=TICK))
        self.fresh = dict(self.fresh, id=TICK)
        scene.gh.refresh_workflow_run = self.client.refresh_workflow_run
        self.assertEqual(scene.check()["run"], TICK)
        with self.assertRaises(starts.Refused):
            scene.check(inputs=dict(scene.inputs, account="3"))
        self.assertEqual(len(self.requests), 1)

    def test_forged_start_line_never_prompts_refresh(self):
        scene = Scene("work", tick=dict(self.old, id=TICK))
        scene.gh.refresh_workflow_run = self.client.refresh_workflow_run
        for comment in scene.comments:
            comment["user"] = {"login": "untrusted"}
        with self.assertRaises(starts.Refused):
            scene.check()
        self.assertEqual(self.requests, [])

    def test_wrong_target_after_refresh_stays_refused(self):
        old = dict(self.old, display_title="work app#7 new a2", path=".github/workflows/work.yml")
        self.fresh = dict(old, display_title="work other#7 new a2", updated_at=markers.iso(fg.NOW), run_attempt=2)
        self.assertFalse(starts.checked_run(self.client, "acme", "control", 77, old, ("work.yml",), "main", at=fg.NOW,
                                           match=lambda parsed: parsed["repo"] == "app"))
        self.assertEqual(len(self.requests), 1)

    def test_failed_refresh_is_not_repeated(self):
        error = github.GitHubError(503, "GET", "run", "unavailable")
        with mock.patch.object(self.client, "_open", side_effect=error) as opened:
            for _ in range(3):
                self.assertFalse(self.reader.ok(77, ("tick.yml",), fg.NOW))
        self.assertEqual(opened.call_count, 1)


class CopyWindowGap(Copy):
    def test_created_window_does_not_discover_three_day_old_rerun(self):
        for record in (run(1, hours=186 * 24), run(77, hours=72), run(99, hours=0)):
            self.store.runs[(record["id"], record["run_attempt"], record["updated_at"])] = record
        rerun = run(77, hours=72, attempt=2, ended=markers.iso(fg.NOW))
        queries = []

        def paginate(path, params=None, **kwargs):
            window = params["created"]
            queries.append(window)
            self.assertTrue(window.startswith(">="))
            return [r for r in (rerun, run(99, hours=0)) if r["created_at"] >= window[2:]]

        self.gh.paginate = paginate
        self.copy()
        self.assertEqual(queries, [">=" + markers.iso(fg.NOW - timedelta(hours=1))])
        self.assertEqual(self.store.newest(77)["run_attempt"], 1)
