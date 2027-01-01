"""Each job says what it spent of its GitHub budget (agentlib/runtime.py
`github_calls_lines`): on 2 and 3 Dec 2026 the App installation's budget ran
low and only the tick's Plan step was measured. No network."""

import io
import json
import os
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest import mock

import fake_github  # noqa: F401 - puts scripts/ on the path
from agentlib import github, runtime


def client(sent, free=0, limit=5650, left=1200, reset=1764736440, endpoints=None):
    return SimpleNamespace(calls=sent, not_modified=free, rate={"core": {"limit": limit, "remaining": left, "reset": reset}},
                           endpoint_calls=endpoints or {})


class Calls(unittest.TestCase):
    def test_one_line_per_budget_with_the_free_answers_taken_out(self):
        with mock.patch.dict(os.environ, {"GITHUB_WORKFLOW": "Tick", "GITHUB_JOB": "plan"}):
            lines = runtime.github_calls_lines([
                client(200, free=40, left=1300, endpoints={"issues/N/comments": 76, "pulls": 30}),
                client(50, left=1250, endpoints={"issues/N/comments": 4, "graphql": 9}),
                client(12, limit=1000, left=900, endpoints={"actions/workflows/X/runs": 12}),
                client(0),
            ])
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("GitHub calls (Tick/plan, a budget of 5650/h): 210 counted, 40 answered 304 (free); 1250 left, reset "))
        self.assertIn("Most: issues/N/comments 80, pulls 30, graphql 9.", lines[0])
        self.assertIn("a budget of 1000/h): 12 counted", lines[1])

    def test_nothing_sent_says_nothing_and_outside_actions_nothing_is_printed(self):
        self.assertEqual(runtime.github_calls_lines([client(0)]), [])
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""}), mock.patch("builtins.print") as said:
            runtime.report_github_calls()
        said.assert_not_called()

    def test_every_client_is_counted(self):
        made = github.GitHub("t", api="https://api.example")
        self.assertIn(made, set(github.CLIENTS))

    def test_a_client_a_function_made_and_let_go_is_still_counted(self):
        # 3 Dec 2026: the line of a step whose client was a function's own
        # was never printed, unless an error kept the client alive.
        def step():
            gh = github.GitHub("t", api="https://api.example")
            gh.calls, gh.rate, gh.endpoint_calls = 4, {"core": {"limit": 5000, "remaining": 0, "reset": 1764736440}}, {"repo": 4}
        with mock.patch.object(github, "CLIENTS", github.weakref.WeakSet()), mock.patch.object(github, "SPENT", []), \
                mock.patch.dict(os.environ, {"GITHUB_WORKFLOW": "Tick", "GITHUB_JOB": "tick"}):
            step()
            github.GitHub("t", api="https://api.example")   # sent nothing: no line
            lines = runtime.github_calls_lines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("GitHub calls (Tick/tick, a budget of 5000/h): 4 counted, 0 answered 304 (free); 0 left"), lines[0])
        self.assertIn("Most: repo 4.", lines[0])

    def test_the_counted_ones_by_the_repository_they_were_about(self):
        one, two = client(9, free=2, endpoints={"pulls": 9}), client(3, endpoints={"pulls": 3})
        one.repo_calls, two.repo_calls = {"app": 5, "site": 2, "idle": 0}, {"app": 3}
        lines = runtime.github_calls_lines([one, two])
        self.assertEqual((len(lines), lines[1]), (2, "  Counted by repository: app 8, site 2."))

    def test_which_repository_a_request_is_about(self):
        def query(**variables):
            return json.dumps({"query": "query { x }", "variables": {"owner": "acme", **variables}}).encode()
        self.assertEqual([github.about("/repos/acme/app/pulls/3"), github.about("/api/v3/repos/acme/app"), github.about("/orgs/acme/repos")], ["app", "app", "none"])
        self.assertEqual([github.about("/graphql", q) for q in (query(name="app", number=3), query(n0="app"), query(n0="app", n1="site"), query(), b"x")],
                         ["app", "app", "several", "none", "none"])

    def test_a_free_answer_and_a_second_try_are_counted_right(self):
        gh, answers = github.GitHub("t", api="https://api.example"), [304, 500, None]

        class Opener:
            def open(self, request, timeout):
                code = answers.pop(0)
                if code:
                    raise urllib.error.HTTPError(request.full_url, code, "", {}, io.BytesIO(b""))
                return "ok"
        gh.kept = SimpleNamespace(unchanged=lambda _url: (b"[]", ""))
        request = urllib.request.Request("https://api.example/repos/acme/app/pulls")
        with mock.patch.object(github.time, "sleep"):
            gh._attempts(Opener(), request, "GET", "/repos/acme/app/pulls", False, True, "kept")
            gh._attempts(Opener(), request, "GET", "/repos/acme/app/pulls", False, True)
        self.assertEqual((gh.repo_calls, gh.calls - gh.not_modified), ({"app": 2}, 2))

    def test_a_broken_client_never_fails_the_job(self):
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}), mock.patch.object(runtime, "github_calls_lines", side_effect=ValueError("x")):
            runtime.report_github_calls()


if __name__ == "__main__":
    unittest.main()
