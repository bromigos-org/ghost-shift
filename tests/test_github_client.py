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


class BranchRuns(unittest.TestCase):
    """A red suite on main is seen on a busy main too, where the latest 30 runs are twenty minutes."""

    @staticmethod
    def run_(which, conclusion="success", event="push", status="completed"):
        return {"id": which * 100, "workflow_id": which, "name": f"w{which}", "event": event, "status": status, "conclusion": conclusion}

    def ask(self, latest, failed=(), newest=None):
        """`newest`: a workflow's runs, the newest first."""
        gh, asked = github.GitHub("no-token"), []
        dated = {which: [{"created_at": f"2026-12-17T{9999 - place:04}", **r, "id": r["id"] + 1 + place} for place, r in enumerate(runs)] for which, runs in (newest or {}).items()}
        latest = [{"created_at": "2026-12-18", **r} for r in latest]
        whole = [r for runs in dated.values() for r in runs] or [{"created_at": "2026-12-16", **r, "id": r["id"] + 1 + place} for place, r in enumerate(failed)]

        def get(path, **query):
            asked.append((path, query))
            runs = dated.get(int(path.split("/workflows/")[1].split("/")[0]), []) if "/workflows/" in path else whole if query.get("status") else list(latest)
            wanted = [r for r in runs if query.get("event") in (None, r["event"]) and query.get("status") in (None, r["conclusion"])]
            start = query["per_page"] * (query.get("page", 1) - 1)
            return {"workflow_runs": wanted[start:start + query["per_page"]]}
        gh.get = get
        self.ids = lambda: [r["id"] for r in gh.branch_runs("acme", "app", "main")]
        return [(r["id"] // 100 * 100, r["conclusion"]) for r in gh.branch_runs("acme", "app", "main")], asked

    def test_one_red_since_this_morning_comes_after_the_latest(self):
        old = self.run_(7, "failure", "schedule")
        found, asked = self.ask([self.run_(1), self.run_(2, event="workflow_dispatch")], newest={7: [self.run_(7, "cancelled"), old, self.run_(7)]})
        self.assertEqual(found, [(100, "success"), (200, "success"), (700, "failure")])
        self.assertTrue(all(query["branch"] == "main" for _, query in asked))
        self.assertEqual(len(asked), 8, "the latest, two kinds of run with three kinds of failure, and one for the one red workflow")

    def test_one_green_again_since_is_not_brought_back(self):
        for event in ("push", "schedule", "workflow_dispatch"):
            self.assertEqual(self.ask([self.run_(1)], newest={7: [self.run_(7, event=event), self.run_(7, "failure")]})[0], [(100, "success")], event)

    def test_one_seen_already_is_not_asked_for(self):
        found, asked = self.ask([self.run_(7)], [self.run_(7, "failure"), self.run_(7, "failure", "schedule")])
        self.assertEqual((found, len(asked)), ([(700, "success")], 7))

    def test_one_only_running_skipped_or_started_by_hand_among_the_latest_is_still_looked_up(self):
        old = self.run_(7, "failure")
        for seen in (self.run_(7, None, status="in_progress"), self.run_(7, event="workflow_dispatch"), self.run_(7, "skipped"), self.run_(7, "skipped", "schedule")):
            self.assertEqual(self.ask([seen], newest={7: [old]})[0][-1], (700, "failure"))

    def test_skipped_runs_hide_nothing(self):
        """bromigOS's weekly ISO, 2026-12-21: iso.yml also follows `packages`, and has a skipped run for each of its runs."""
        red, green = self.run_(7, "failure", "schedule"), self.run_(7)
        for event in ("workflow_run", "schedule", "push"):
            skipped = [self.run_(7, "skipped", event)] * 40
            self.assertEqual(self.ask([self.run_(1)], newest={7: [*skipped, red]})[0][-1], (700, "failure"), event)
            self.assertEqual(self.ask([self.run_(1)], newest={7: [*skipped, green, *skipped, red]})[0], [(100, "success")], event)

    def test_since_when_it_is_red_and_every_way_to_fail(self):
        """A ticket is due after two days, and on a busy branch the latest 30 are twenty minutes of them."""
        for how in ("failure", "timed_out", "startup_failure"):
            row = [self.run_(7, how)] * 50
            self.ask([self.run_(1)], newest={7: [*row, self.run_(7), self.run_(7, "failure")]})
            self.assertEqual(self.ids(), [100, 701, 750], "the newest and the first since it passed, not the one before")
        self.ask([dict(self.run_(7, "failure"), created_at="2026-12-18")], newest={7: [*[self.run_(7, "failure")] * 3, self.run_(7)]})
        self.assertEqual(self.ids(), [700, 703], "seen among the latest: only since when is added")

    def test_the_first_and_newest_of_each_kind(self):
        """A trigger the file has lost takes its failures away afterwards (`still_counted`): the other kind's must be there."""
        push, timed = self.run_(7, "failure", "push"), self.run_(7, "failure", "schedule")
        self.ask([self.run_(1)], newest={7: [push, push, timed, timed, timed, push, self.run_(7)]})
        self.assertEqual(self.ids(), [100, 701, 703, 705, 706], "the newest first, whatever started it")

    def test_passes_after_another_workflow_do_not_hide_its_own(self):
        after = [dict(self.run_(7, event="workflow_run"), created_at="2026-12-18")] * 120
        red = dict(self.run_(7, "failure"), created_at="2026-12-16")
        self.assertEqual(self.ask([self.run_(1)], newest={7: [*after, red]})[0][-1], (800, "failure"))
        found, asked = self.ask([self.run_(1)], newest={7: [*after, dict(self.run_(7), created_at="2026-12-17"), red]})
        self.assertEqual((found, len(asked)), ([(100, "success")], 11), "asked for by kind only when a whole page was other workflows'")

    def test_a_workflow_that_is_gone_costs_the_others_nothing(self):
        for status in (404, 502):
            gh = github.GitHub("no-token")
            bad = [dict(self.run_(n, "failure"), created_at="2026-12-17") for n in (7, 8)]

            def get(path, **query):
                if "/workflows/7/" in path:
                    raise github.GitHubError(status, "GET", path, "no")
                return {"workflow_runs": [] if "/workflows/" in path or not query.get("status") else [r for r in bad if (query["event"], query["status"]) == (r["event"], r["conclusion"])]}
            gh.get = get
            if status == 404:
                self.assertEqual([r["id"] for r in gh.branch_runs("acme", "app", "main")], [800], "a deleted workflow has nothing to mend")
            else:
                with self.assertRaises(github.GitHubError, msg="not known is not `never passed`"):
                    gh.branch_runs("acme", "app", "main")

    def test_other_workflows_failures_bury_none(self):
        self.ask([self.run_(1)], newest={8: [self.run_(8, "failure")] * 850, 7: [self.run_(7, "failure", "push")]})
        self.assertIn(701, self.ids())

    def test_nothing_there(self):
        gh = github.GitHub("no-token")
        gh.get = lambda path, **query: None
        self.assertEqual(gh.branch_runs("acme", "app", "main"), [])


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


class Pages(github.GitHub):
    """The real client's org_repos over canned paginated answers, by path; an int is GitHub's status."""

    def __init__(self, token, answers):
        super().__init__(token)
        self.answers, self.asked = answers, []

    def paginate(self, path, params=None, key=None, max_pages=50):  # type: ignore[override]
        self.asked.append(path)
        answer = self.answers.get(path, 404)
        if isinstance(answer, int):
            raise github.GitHubError(answer, "GET", path, "canned")
        return answer


class ReposOnAnAccount(unittest.TestCase):
    """The personal space's control repository is on its owner's own account, not in an
    organisation: the planner's list of repositories in scope still finds it."""

    MINE = {"name": "personal-ghosts", "owner": {"login": "Someone"}, "private": True}
    OTHER = {"name": "elsewhere", "owner": {"login": "an-org"}, "private": True}

    def test_an_organisation_is_listed_as_before(self):
        gh = Pages("gho_person", {"orgs/an-org/repos": [self.OTHER]})
        self.assertEqual(gh.org_repos("an-org"), [self.OTHER])
        self.assertEqual(gh.asked, ["orgs/an-org/repos"])

    def test_an_account_lists_what_its_person_owns_there(self):
        gh = Pages("gho_person", {"user/repos": [self.MINE, self.OTHER]})
        self.assertEqual(gh.org_repos("someone"), [self.MINE])
        self.assertEqual(gh.asked, ["orgs/someone/repos", "user/repos"])

    def test_someone_elses_account_lists_its_public_repositories(self):
        public = {"name": "site", "owner": {"login": "someone"}, "private": False}
        gh = Pages("gho_person", {"user/repos": [self.OTHER], "users/someone/repos": [public]})
        self.assertEqual(gh.org_repos("someone"), [public])

    def test_an_installation_on_an_account_answers_its_own_list(self):
        gh = Pages("ghs_installation", {"installation/repositories": [self.MINE, self.OTHER]})
        self.assertEqual(gh.org_repos("someone"), [self.MINE])
        self.assertEqual(gh.asked, ["installation/repositories"])

    def test_another_refusal_is_not_taken_for_an_account(self):
        gh = Pages("gho_person", {"orgs/an-org/repos": 502})
        with self.assertRaises(github.GitHubError):
            gh.org_repos("an-org")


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


def left_open_warnings() -> list:
    """The ResourceWarnings this Python gives for an HTTPError let go unclosed: ["Implicitly
    cleaning up <HTTPError 403: 'Forbidden'>"] on 3.14, none on 3.12 (CI's 3.12.3)."""
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always", ResourceWarning)
        error = urllib.error.HTTPError("http://fixture", 403, "Forbidden", {}, io.BytesIO(b""))
        del error
        gc.collect()
    return [str(w.message) for w in seen if issubclass(w.category, ResourceWarning)]


class ErrorResponseClosure(unittest.TestCase):
    def refused_request(self):
        """A real 403 from a local server through the client: whether each HTTPError was
        closed, and the ResourceWarnings that can be this test's own. An answer left open is
        finalized as "Implicitly cleaning up <HTTPError 403: 'Forbidden'>" (and, when it was not
        read to its end either, may leave "unclosed <socket.socket ...>"). This test opens no file, so an
        "unclosed file <...>" warning is another test's: a process another test started (or its
        leftover thread) can let its pipes go while this one records ("unclosed file
        <_io.BufferedReader name=8>", control#5235 on 2026-12-22), and the collect before
        recording cannot catch what is let go during it."""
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

        gc.collect()
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always", ResourceWarning)
            with mock.patch.object(urllib.request.OpenerDirector, "open", observe):
                client = github.GitHub("fixture", api=f"http://127.0.0.1:{server.server_port}")
                with self.assertRaises(github.GitHubError) as raised:
                    client.request("POST", "graphql", body={})
                self.assertEqual((raised.exception.status, raised.exception.message), (403, "refused"))
            closed = [error.closed for error in captured]
            # The HTTPError lives on as the raised error's __context__ (`raise ... from None`
            # only hides it): let both go, so an answer left open is finalized here.
            captured.clear()
            del raised
            gc.collect()
        own = [str(w.message) for w in seen
               if issubclass(w.category, ResourceWarning) and not str(w.message).startswith("unclosed file <")]
        return closed, own

    def test_actual_refused_response_is_closed_without_finalizer_warning(self):
        closed, own = self.refused_request()
        self.assertEqual(closed, [True])
        self.assertEqual(own, [])

    def test_a_refused_response_left_open_is_still_seen(self):
        """What the check above leaves out (other tests' files) never hides an answer the client
        does not close: it is never closed, and where this Python warns of an HTTPError left
        open (3.14 does, 3.12 does not), the warning is counted."""
        with mock.patch.object(urllib.error.HTTPError, "close", lambda self: None):
            closed, own = self.refused_request()
        self.assertEqual(closed, [False])
        self.assertEqual(own, left_open_warnings())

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



class EditedComments(unittest.TestCase):
    """`lastEditedAt`, for an edit in the second a comment was made (agentlib/approvals.py)."""

    def ask(self, answer, ids=("IC_1", "IC_2")):
        client = github.GitHub("token")
        with mock.patch.object(client, "_graphql", lambda name, body: answer(body["variables"]["ids"])):
            return client.edited_comments(list(ids))

    @staticmethod
    def nodes(ids, edited=()):
        return {"data": {"nodes": [{"id": i, "__typename": "IssueComment", "lastEditedAt": "2026-12-22T00:00:00Z" if i in edited else None} for i in ids]}}

    def test_the_edited_ones_are_named_over_every_page(self):
        many = [f"IC_{n}" for n in range(205)]
        asked = []
        found = self.ask(lambda ids: asked.append(len(ids)) or self.nodes(ids, ("IC_0", "IC_204")), many)
        self.assertEqual((found, asked), ({"IC_0", "IC_204"}, [100, 100, 5]))
        self.assertEqual(self.ask(self.nodes, ()), set())

    def test_anything_not_read_whole_is_an_error_never_unedited(self):
        for answer in (lambda ids: self.nodes(ids[:1]), lambda ids: self.nodes(ids[::-1]), lambda ids: {"errors": [{}], **self.nodes(ids)}, lambda ids: {"data": None}, lambda ids: None,
                       lambda ids: {"data": {"nodes": [None, None]}}, lambda ids: {"data": {"nodes": [{"id": i, "__typename": "IssueComment"} for i in ids]}},
                       lambda ids: {"data": {"nodes": [{"id": i, "__typename": "Issue", "lastEditedAt": None} for i in ids]}}):
            with self.assertRaises(github.GitHubError):
                self.ask(answer)


if __name__ == "__main__":
    unittest.main()
