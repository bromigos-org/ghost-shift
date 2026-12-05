"""The real GitHub client, called without a network.

The planner's tests run against `fake_github.FakeGitHub`, so a method of the
real client that cannot even be called (a keyword that collides with
`get(path, **params)`) passes every other suite and then fails the tick.
"""
import ast
import pathlib
import sys
import unittest
import gc
import io
import threading
import urllib.error
import urllib.request
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))

from agentlib import github  # noqa: E402

CLIENT = pathlib.Path(github.__file__)


class Recorder(github.GitHub):
    def __init__(self):
        super().__init__("no-token")
        self.calls = []

    def request(self, method, path, params=None, body=None, **kw):  # type: ignore[override]
        self.calls.append((method, path, dict(params or {})))
        return [{"sha": "0" * 40}]


class PathChangedSince(unittest.TestCase):
    def test_it_asks_for_commits_on_that_path_since_that_time(self):
        gh = Recorder()
        self.assertTrue(gh.path_changed_since("org", "repo", "docs/board.md", "2026-11-30T07:31:00Z"))
        self.assertEqual(
            gh.calls,
            [("GET", "repos/org/repo/commits", {"path": "docs/board.md", "since": "2026-11-30T07:31:00Z", "per_page": "1"})],
        )


class Answers(github.GitHub):
    """The real client's methods over canned GET answers, by URL."""

    def __init__(self, answers):
        super().__init__("no-token")
        self.answers, self.asked = answers, []

    def get(self, path, **params):  # type: ignore[override]
        self.asked.append((path, params))
        answer = self.answers.get(path)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def paginate(self, path, params=None, key=None, max_pages=50):  # type: ignore[override]
        self.asked.append((path, dict(params or {})))
        answer = self.answers.get(path)
        if isinstance(answer, Exception):
            raise answer
        return list(answer or [])


class CheckScopeReads(unittest.TestCase):
    """planner.CheckScope: which workflow files still exist and which checks
    a branch requires (FakeGitHub stands in for both elsewhere)."""

    def test_workflow_paths(self):
        gh = Answers({"repos/o/r/contents/.github/workflows": [{"type": "file", "path": ".github/workflows/ci.yml"}, {"type": "dir", "path": ".github/workflows/x"}]})
        self.assertEqual(gh.workflow_paths("o", "r", "main"), [".github/workflows/ci.yml"])
        self.assertEqual(gh.asked, [("repos/o/r/contents/.github/workflows", {"ref": "main"})])
        self.assertEqual(Answers({"repos/o/r/contents/.github/workflows": github.GitHubError(404, "GET", "x", "Not Found")}).workflow_paths("o", "r", "main"), [])
        with self.assertRaises(github.GitHubError):
            Answers({"repos/o/r/contents/.github/workflows": github.GitHubError(500, "GET", "x", "boom")}).workflow_paths("o", "r", "main")

    def test_required_checks_from_branch_protection_and_rulesets(self):
        gh = Answers({
            "repos/o/r/branches/main": {"protection": {"required_status_checks": {"contexts": ["tests"], "checks": [{"context": "lint", "app_id": 15368}]}}},
            "repos/o/r/rules/branches/main": [{"type": "pull_request"}, {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "e2e"}]}}],
        })
        self.assertEqual(gh.required_checks("o", "r", "main"), {"tests", "lint", "e2e"})
        self.assertEqual(Answers({"repos/o/r/branches/main": {"protected": False}}).required_checks("o", "r", "main"), set())
        # A private repository on GitHub's Free plan has no rulesets: 403.
        free = Answers({"repos/o/r/branches/main": {"protection": {"required_status_checks": {"contexts": ["tests"]}}},
                        "repos/o/r/rules/branches/main": github.GitHubError(403, "GET", "rules", "Upgrade to GitHub Pro")})
        self.assertEqual(free.required_checks("o", "r", "main"), {"tests"})


class NoKeywordHidesTheUrl(unittest.TestCase):
    def test_no_call_passes_get_or_paginate_a_keyword_named_like_their_own_arguments(self):
        taken = {"get": {"path"}, "paginate": {"path", "params", "key", "max_pages"}, "request": {"method", "path", "params", "body"}}
        bad = []
        for node in ast.walk(ast.parse(CLIENT.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if not (isinstance(node.func.value, ast.Name) and node.func.value.id == "self"):
                continue
            name = node.func.attr
            if name != "get" or not node.args:
                continue
            for kw in node.keywords:
                if kw.arg in taken[name]:
                    bad.append(f"line {node.lineno}: self.{name}(…, {kw.arg}=…)")
        self.assertEqual(bad, [], "a query parameter named like the method's own argument: pass it in a dict to request()")


class ErrorResponseClosure(unittest.TestCase):
    def test_actual_refused_response_is_closed_without_finalizer_warning(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                body = b'{"message":"refused"}'
                self.send_response(403)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        captured = []
        original = urllib.request.OpenerDirector.open

        def observe(opener, *args, **kwargs):
            try:
                return original(opener, *args, **kwargs)
            except urllib.error.HTTPError as error:
                captured.append(error)
                raise

        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always", ResourceWarning)
            with mock.patch.object(urllib.request.OpenerDirector, "open", observe):
                client = github.GitHub("fixture", api=f"http://127.0.0.1:{server.server_port}")
                with self.assertRaises(github.GitHubError) as raised:
                    client.request("POST", "graphql", body={})
                self.assertEqual((raised.exception.status, raised.exception.message), (403, "refused"))
            closed = [error.closed for error in captured]
            captured.clear()
            gc.collect()
            self.assertEqual(closed, [True])
            self.assertEqual([str(w.message) for w in seen if issubclass(w.category, ResourceWarning)], [])

    def test_consumed_errors_close_on_malformed_body_retry_and_rate_limit(self):
        for status, body, headers, method in (
                (403, b"not json", {}, "POST"),
                (403, b"[]", {}, "POST"),
                (500, b'{"message":"retry"}', {}, "GET"),
                (429, b'{"message":"limited"}', {"Retry-After": "60"}, "POST")):
            with self.subTest(status=status, body=body):
                errors = [urllib.error.HTTPError("http://fixture", status, "refused", headers, io.BytesIO(body))
                          for _ in range(4 if status == 500 else 1)]
                opener = mock.Mock()
                opener.open.side_effect = errors
                client = github.GitHub("fixture", limit_wait=0)
                try:
                    with mock.patch.object(github.time, "sleep"), self.assertRaises(github.GitHubError):
                        client._attempts(opener, object(), method, "fixture", False, True)
                    self.assertTrue(all(error.closed for error in errors))
                    self.assertEqual(opener.open.call_count, len(errors))
                finally:
                    for error in errors:
                        error.close()

    def test_unfollowed_redirect_remains_owned_by_caller(self):
        error = urllib.error.HTTPError("http://fixture", 302, "redirect", {}, io.BytesIO(b""))
        try:
            opener = mock.Mock()
            opener.open.side_effect = error
            result = github.GitHub("fixture")._attempts(opener, object(), "GET", "fixture", False, False)
            self.assertIs(result, error)
            self.assertFalse(error.closed)
        finally:
            error.close()


if __name__ == "__main__":
    unittest.main()
