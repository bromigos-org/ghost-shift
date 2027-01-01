"""Work an interrupted run left uncommitted comes back after its checkout is
deleted (control#2787), with no fleet retry.

An integration test: the real clone the agent's job makes (work.py
`clone_target`), the real keeping (the run's workspace hook, run as Claude
Code runs it, and work.py `keep-workspace`, the job's `if: always()` step),
real HTTP to a stand-in of the broker's workspace route, the checkout
deleted, and the next attempt's own restore (work.py `restore_workspace`).
What comes back: staged, unstaged and non-ignored untracked changes, as
the run left them on disk.

The stand-in refuses what the real route refuses: broker/broker.py
`MediaPort.handle` (only PUT and GET, 405 otherwise; a bearer grant, 403
without) and `MediaPort.workspace` (only WORKSPACE_NAMES, 400 otherwise;
on PUT the name's exact Content-Type and a non-empty body, 400 otherwise;
404 for a file never kept; a read answered as application/octet-stream),
as broker/tests/test_media.py `Workspace` tests them against the real port.
"""

import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
sys.path.insert(0, HERE)

import work  # noqa: E402
from agentlib import workspacekeep  # noqa: E402
from test_act_and_work import NEW, REAL_PATH, WorkBase, agent, sh  # noqa: E402

SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
# broker/broker.py WORKSPACE_NAMES and MEDIA_TYPES for their extensions.
WORKSPACE_TYPES = {"workspace.bundle": "application/x-git-bundle", "ignored.tar": "application/x-tar",
                   "notes.md": "text/markdown; charset=utf-8", "workspace.json": "application/json"}
ROUTE = "/v1/media/workspace/"
# Bytes a text-mode read or a line-ending conversion would change: the
# restore must give back each file byte for byte.
CRLF_CHANGE = b"print('unstaged change')\r\nprint('second line')\r\n"
RAW_BYTES = b"line one\r\nnot utf-8: \xff\xfe\x00\r\nno final newline"


class WorkspaceRoute(http.server.BaseHTTPRequestHandler):
    """The broker's media port for one ticket's workspace: the last write of
    each name wins, any grant for the ticket reads it back."""

    grant = ""
    kept: dict = {}
    seen: list = []

    def log_message(self, *_args):
        pass

    def _answer(self, status, body=b"{}", kind="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.seen.append((self.command, self.path))
        if not self.path.startswith(ROUTE):
            return self._answer(404)
        if self.command not in ("PUT", "GET"):
            return self._answer(405)
        if self.headers.get("Authorization") != f"Bearer {self.grant}":
            return self._answer(403)
        name = self.path[len(ROUTE):]
        if name not in WORKSPACE_TYPES:
            return self._answer(400)
        if self.command == "PUT":
            if self.headers.get("Content-Type") != WORKSPACE_TYPES[name] or not body:
                return self._answer(400)
            self.kept[name] = body
            return self._answer(200)
        if name not in self.kept:
            return self._answer(404)
        return self._answer(200, self.kept[name], "application/octet-stream")

    do_GET = do_PUT = do_POST = do_DELETE = _serve


def said(test) -> str:
    """What work.py printed in this test (WorkBase puts sys.stdout in a StringIO): keep_workspace says
    why it kept nothing, which a bare "[] != [...]" never did (CI, 2026-12-16)."""
    out = sys.stdout.getvalue() if hasattr(sys.stdout, "getvalue") else ""
    return out[-1500:]


class InterruptedRun(WorkBase):
    def setUp(self):
        super().setUp()
        self.remote()
        WorkspaceRoute.grant, WorkspaceRoute.kept, WorkspaceRoute.seen = "W" * 43, {}, []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), WorkspaceRoute)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        # The media grant as the account step leaves it (scripts/account_token.py).
        os.makedirs(os.path.join(self.tmp.name, "agent-media"))
        with open(os.path.join(self.tmp.name, "agent-media", "grant.json"), "w", encoding="utf-8") as handle:
            json.dump({"grant": WorkspaceRoute.grant, "url": f"http://127.0.0.1:{self.server.server_address[1]}", "expires_at": 1}, handle)
        # The control repository's scripts where the run step finds the hook.
        self.area = os.path.join(self.tmp.name, "agent-area")
        os.makedirs(os.path.join(self.area, "control"))
        os.symlink(SCRIPTS, os.path.join(self.area, "control", "scripts"))

    def write(self, checkout, path, data):
        full = os.path.join(checkout, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as handle:   # raw bytes: no newline or encoding translation
            handle.write(data if isinstance(data, bytes) else data.encode("utf-8"))

    def read(self, checkout, path):
        """The file's raw bytes, so a restore that changed a line ending or a
        byte is caught (a text-mode read would turn CRLF into LF)."""
        with open(os.path.join(checkout, path), "rb") as handle:
            return handle.read()

    def first_attempt(self):
        """The first attempt's clone, and the run's work in every state git
        knows, left as it was when the run was stopped."""
        checkout, base, _ = self.clone()
        self.env(BASE_SHA=base)
        self.write(checkout, ".gitignore", "*.log\n")
        agent(checkout, "src/committed.py", "done = 1\n", "the part it committed")  # with the .gitignore
        self.write(checkout, "src/staged_new.py", "staged = 'new'\n")
        self.write(checkout, "src/file0.py", "print('staged change')\n")
        self.write(checkout, "src/file1.py", "print('staged first')\n")
        sh(checkout, "add", "src/staged_new.py", "src/file0.py", "src/file1.py")
        self.write(checkout, "src/file1.py", "print('then changed again')\n")   # staged, then changed on disk
        self.write(checkout, "src/file2.py", CRLF_CHANGE)                       # CRLF line endings, unstaged
        os.remove(os.path.join(checkout, "src", "file3.py"))                     # an unstaged deletion
        self.write(checkout, "notes/untracked.md", "a new file, never added\n")
        self.write(checkout, "notes/raw.bin", RAW_BYTES)                         # not UTF-8, CRLF, no final newline
        self.write(checkout, "debug.log", "ignored by .gitignore\n")
        self.write(checkout, ".env", "kept out\n")
        status = sh(checkout, "status", "--porcelain", "--untracked-files=all").splitlines()
        self.assertEqual(sorted(status), sorted(["A  src/staged_new.py", "M  src/file0.py", "MM src/file1.py", " M src/file2.py", " D src/file3.py",
                                                 "?? notes/untracked.md", "?? notes/raw.bin", "?? .env"]), "every kind of uncommitted work is there")
        return checkout, base

    def delete_and_restore(self):
        """The runner deletes the job's whole area (the checkout with it);
        the next attempt clones afresh and brings the kept work in itself."""
        shutil.rmtree(self.area)
        self.assertFalse(os.path.exists(os.path.join(self.area, "repo")))
        inputs = dict(NEW, attempt=2)
        checkout, base, _ = self.clone(inputs)
        self.assertFalse(os.path.exists(os.path.join(checkout, "src", "committed.py")), "nothing was pushed: the new clone starts from main")
        work.restore_workspace(checkout, inputs)
        return checkout, base

    def assert_restored(self, checkout):
        self.assertEqual(self.read(checkout, "src/committed.py"), b"done = 1\n")
        self.assertEqual(self.read(checkout, "src/staged_new.py"), b"staged = 'new'\n", "a staged new file")
        self.assertEqual(self.read(checkout, "src/file0.py"), b"print('staged change')\n", "a staged change")
        self.assertEqual(self.read(checkout, "src/file1.py"), b"print('then changed again')\n", "as it was on disk, not as staged")
        self.assertEqual(self.read(checkout, "src/file2.py"), CRLF_CHANGE, "an unstaged change, its CRLF line endings kept")
        self.assertFalse(os.path.exists(os.path.join(checkout, "src", "file3.py")), "an unstaged deletion")
        self.assertEqual(self.read(checkout, "notes/untracked.md"), b"a new file, never added\n", "an untracked file")
        self.assertEqual(self.read(checkout, "notes/raw.bin"), RAW_BYTES, "an untracked file, byte for byte")
        self.assertEqual(self.read(checkout, ".gitignore"), b"*.log\n")
        self.assertFalse(os.path.exists(os.path.join(checkout, ".env")), "a secret-shaped file is never kept")
        self.assertEqual(sh(checkout, "status", "--porcelain"), "", "the work is in the branch's history, nothing half-applied")
        self.assertIn(workspacekeep.WIP_SUBJECT, sh(checkout, "log", "--format=%s"))
        self.assertEqual(sh(checkout, "symbolic-ref", "HEAD"), "refs/heads/agent/issue-7")

    def assert_no_retry(self):
        self.assertEqual(self.gh.did("dispatch") + self.control.did("dispatch"), [], "no workflow was started")
        self.assertTrue(WorkspaceRoute.seen)
        self.assertEqual([path for _method, path in WorkspaceRoute.seen if not path.startswith(ROUTE)], [],
                         "only the broker's workspace route was called")

    def test_a_killed_run_leaves_its_uncommitted_work_for_the_next_attempt(self):
        checkout, _ = self.first_attempt()
        # What Claude Code runs after a tool call (work.py `workspace_hook`), as its own process.
        command = work.workspace_hook(self.area, checkout, dict(NEW))
        self.assertTrue(command)
        done = subprocess.run(command, shell=True, input="{}", text=True, capture_output=True, timeout=120,
                              env={"PATH": REAL_PATH, "HOME": self.tmp.name})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(sorted(WorkspaceRoute.kept), ["workspace.bundle", "workspace.json"], "kept mid-run")
        # Killed here: no collect, no keep-workspace, nothing pushed.
        restored, _ = self.delete_and_restore()
        self.assert_restored(restored)
        self.assertFalse(os.path.exists(os.path.join(restored, "debug.log")), "ignored files are kept only at the job's end")
        self.assert_no_retry()

    def test_a_cancelled_job_keeps_its_uncommitted_work_in_its_last_step(self):
        self.first_attempt()
        # The job's `if: always()` step, which runs also when the job is cancelled (.github/workflows/work.yml).
        self.assertEqual(work.keep_workspace(), 0)
        self.assertEqual(sorted(WorkspaceRoute.kept), ["ignored.tar", "workspace.bundle", "workspace.json"], said(self))
        restored, _ = self.delete_and_restore()
        self.assert_restored(restored)
        self.assertEqual(self.read(restored, "debug.log"), b"ignored by .gitignore\n", "the kept ignored file, put back")
        self.assertEqual(sh(restored, "check-ignore", "debug.log"), "debug.log", "and still ignored, never committed")

    def test_the_runs_forge_token_ends_also_when_the_workspace_could_not_be_kept(self):
        self.first_attempt()
        with mock.patch.object(work.workspacekeep, "checkpoint", side_effect=OSError("disk full")), \
                mock.patch.object(work.forgework, "to_end", return_value=True), mock.patch.object(work.forgework, "end", return_value="revoked") as end:
            self.assertEqual(work.keep_workspace(), 0)
        end.assert_called_once()
        self.assertIn("not kept: OSError", said(self))

    def test_restoring_starts_no_fleet_retry(self):
        self.first_attempt()
        self.assertEqual(work.keep_workspace(), 0)
        self.assertEqual(sorted(WorkspaceRoute.kept), ["ignored.tar", "workspace.bundle", "workspace.json"], said(self))
        before = len(WorkspaceRoute.seen)
        restored, _ = self.delete_and_restore()
        self.assert_restored(restored)
        self.assertEqual({method for method, _ in WorkspaceRoute.seen[before:]}, {"GET"}, "the restore only reads")
        self.assert_no_retry()

    def test_the_stand_in_refuses_what_the_real_route_refuses(self):
        grant = WorkspaceRoute.grant
        call = workspacekeep._call
        good = {"grant": grant, "url": f"http://127.0.0.1:{self.server.server_address[1]}"}
        self.assertEqual(call(good, "GET", "workspace.json")[0], 404, "never kept")
        self.assertEqual(call(dict(good, grant="X" * 43), "PUT", "notes.md", b"x")[0], 403, "another grant")
        self.assertEqual(call(good, "PUT", "notes.md", b"x")[0], 200)
        self.assertEqual(call(good, "GET", "notes.md"), (200, b"x"))
        import urllib.request
        port = self.server.server_address[1]

        def raw(method, name, body=None, kind=None, auth=True):
            headers = {"Authorization": f"Bearer {grant}"} if auth else {}
            if kind:
                headers["Content-Type"] = kind
            request = urllib.request.Request(f"http://127.0.0.1:{port}{ROUTE}{name}", data=body, method=method, headers=headers)
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as answer:
                    return answer.status
            except urllib.error.HTTPError as error:
                with error:
                    return error.code

        self.assertEqual(raw("GET", "notes.md", auth=False), 403)
        for name in ("x.bundle", "workspace.tar", "a.mp4"):
            self.assertEqual(raw("PUT", name, b"data", "application/x-git-bundle"), 400, name)
        self.assertEqual(raw("PUT", "ignored.tar", b"data", "application/x-git-bundle"), 400, "the wrong type for the name")
        self.assertEqual(raw("PUT", "notes.md", b"", "text/markdown; charset=utf-8"), 400, "an empty file")
        self.assertEqual(raw("DELETE", "notes.md"), 405)
        self.assertEqual(raw("POST", "notes.md", b"x", "text/markdown; charset=utf-8"), 405)


if __name__ == "__main__":
    unittest.main()
