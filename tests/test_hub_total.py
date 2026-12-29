"""The company hub's one live widget (scripts/agentlib/hubtotal.py):
its total read from GitHub's search through this repository's real GitHub
client, shown with its source link and read time, and a failed read shown as
a source error, never a zero.

The stand-in is a local HTTP server in GitHub's place, so the real client's
own handling (statuses, retries, the rate limit, JSON) is what runs. It
serves only `GET /search/issues` and answers as GitHub documents it, read
2026-12-19 (REST API version 2022-11-28, the version the client sends):
https://docs.github.com/en/rest/search/search#search-issues-and-pull-requests
- 200 `{"total_count", "incomplete_results", "items"}`;
- 422 "Validation Failed" when `q` is missing (errors: Search, q, missing);
- 403 with `x-ratelimit-remaining: 0` and `x-ratelimit-reset` for the rate
  limit (https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api);
- 404 "Not Found" for a route it does not serve; 503 when unavailable.
The query `q` itself is held to GitHub's search syntax, read the same day:
https://docs.github.com/en/search-github/searching-on-github/searching-issues-and-pull-requests
(the qualifiers an issue and pull request search takes, and the values of
`is:` and `state:`) and
https://docs.github.com/en/rest/search/search#limitations-on-query-length
(at most 256 characters, at most five AND, OR or NOT operators). A query
outside them is 422 "Validation Failed" with an `invalid` error on `q`; an
`org:`, `user:` or `repo:` GitHub cannot find (or the token cannot see) is
422 with the message GitHub gives for it ("The listed users and repositories
cannot be searched either because the resources do not exist or you do not
have permission to view them."); a `repo:` must name a repository it knows
whole (owner and name), as GitHub refuses a repository that does not exist
or is not accessible even under an organisation it can search:
https://docs.github.com/en/rest/search/search#accessing-search-results
(read 2026-12-19).
The live service is not called here. No network beyond 127.0.0.1."""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import unittest
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import github, hubtotal  # noqa: E402

NOW = datetime(2026, 12, 19, 14, 5, 30, tzinfo=timezone.utc)
ORG = "acme-org"
LINK = "https://github.com/search?q=org%3Aacme-org+is%3Apr+is%3Aopen&type=pullrequests"


# The qualifiers GitHub's issue and pull request search documents (above).
QUALIFIERS = frozenset((
    "in", "user", "org", "repo", "state", "reason", "is", "type", "author", "assignee", "mentions", "commenter",
    "involves", "team", "linked", "label", "milestone", "project", "status", "head", "base", "language", "comments",
    "interactions", "reactions", "draft", "review", "reviewed-by", "review-requested", "user-review-requested",
    "team-review-requested", "created", "updated", "closed", "merged", "archived", "no", "sort", "app"))
IS_VALUES = frozenset(("issue", "pr", "open", "closed", "merged", "unmerged", "public", "private", "locked", "unlocked",
                       "queued", "draft", "blocked", "blocking"))
STATE_VALUES = frozenset(("open", "closed"))
MAX_QUERY = 256
MAX_OPERATORS = 5
UNSEARCHABLE = ("The listed users and repositories cannot be searched either because the resources do not exist "
                "or you do not have permission to view them.")


def invalid(q: str, orgs, repos) -> str | None:
    """Why GitHub refuses this query with 422 (above), or None when it takes it."""
    if len(q) > MAX_QUERY:
        return "The search is longer than 256 characters."
    terms = q.split()
    if sum(t in ("AND", "OR", "NOT") for t in terms) > MAX_OPERATORS:
        return "The search contains more than 5 AND / OR / NOT operators."
    for term in terms:
        key, colon, value = term.lstrip("-").partition(":")
        if not colon:
            continue
        if key not in QUALIFIERS or not value:
            return f"The search qualifier {term!r} is not valid."
        if key == "is" and value not in IS_VALUES or key == "state" and value not in STATE_VALUES:
            return f"The search qualifier {term!r} is not valid."
        if key in ("org", "user") and value not in orgs or key == "repo" and value not in repos:
            return UNSEARCHABLE
    return None


class StandInGitHub(BaseHTTPRequestHandler):
    """GitHub's search route, as documented (above). `server.answer` is what
    a good search answers; `server.fail` an (status, body, headers) to answer
    instead; `server.seen` every request's path and query."""

    def log_message(self, *args):
        pass

    def send(self, status, body, headers=None):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parts = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parts.query)
        self.server.seen.append((parts.path, query))
        if parts.path != "/search/issues":
            return self.send(404, {"message": "Not Found", "documentation_url": "https://docs.github.com/rest"})
        if not query.get("q"):
            return self.send(422, {"message": "Validation Failed",
                                   "errors": [{"resource": "Search", "field": "q", "code": "missing"}]})
        why = invalid(query["q"][0], self.server.orgs, self.server.repos)
        if why:
            return self.send(422, {"message": "Validation Failed",
                                   "errors": [{"message": why, "resource": "Search", "field": "q", "code": "invalid"}]})
        if self.server.fail:
            return self.send(*self.server.fail)
        return self.send(200, self.server.answer)

    def do_POST(self):
        self.send(404, {"message": "Not Found"})


class Case(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), StandInGitHub)
        self.server.answer = {"total_count": 12, "incomplete_results": False, "items": [{"number": 7}]}
        self.server.fail = None
        self.server.seen = []
        self.server.orgs = {ORG}
        self.server.repos = {f"{ORG}/app"}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        # The client pauses between retries of a 5xx; not in a test.
        patcher = mock.patch.object(github.time, "sleep", lambda s: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gh = github.GitHub("test", api=f"http://127.0.0.1:{self.server.server_port}", timeout=5)

    def read(self):
        return hubtotal.read(self.gh, ORG, now=NOW)


class Reading(Case):
    def test_the_total_comes_from_the_live_search(self):
        widget = self.read()
        self.assertEqual(widget, {"title": "Open pull requests", "source": "GitHub", "link": LINK,
                                  "read_at": "2026-12-19T14:05:30Z", "state": "ok", "total": 12, "error": None})
        (path, query), = self.server.seen
        self.assertEqual((path, query["q"], query["per_page"]), ("/search/issues", ["org:acme-org is:pr is:open"], ["1"]))

    def test_another_answer_is_another_total(self):
        self.server.answer = {"total_count": 431, "incomplete_results": False, "items": []}
        self.assertEqual(self.read()["total"], 431)

    def test_the_widget_shows_the_total_the_read_time_and_the_source_link(self):
        self.assertEqual(hubtotal.show(self.read()),
                         f"Open pull requests: 12 · read 2026-12-19 14:05 UTC · source {LINK}")

    def test_the_link_opens_the_same_search(self):
        parts = urllib.parse.urlsplit(LINK)
        self.assertEqual((parts.scheme, parts.netloc, parts.path), ("https", "github.com", "/search"))
        self.assertEqual(urllib.parse.parse_qs(parts.query)["q"], [hubtotal.query(ORG)])

    def test_a_bad_org_or_a_naive_time_is_refused_before_any_read(self):
        for org in ("", "  ", "acme org"):
            with self.assertRaises(ValueError):
                hubtotal.read(self.gh, org, now=NOW)
        with self.assertRaises(ValueError):
            hubtotal.read(self.gh, ORG, now=datetime(2026, 12, 19))
        self.assertEqual(self.server.seen, [])


class Failure(Case):
    def failed(self, error):
        widget = self.read()
        self.assertEqual((widget["state"], widget["error"], widget["total"]), ("failed", error, None))
        self.assertEqual((widget["link"], widget["read_at"]), (LINK, "2026-12-19T14:05:30Z"))
        line = hubtotal.show(widget)
        self.assertEqual(line, f"Open pull requests: source error (GitHub: {error}) · tried 2026-12-19 14:05 UTC · source {LINK}")
        self.assertNotIn(": 0", line)
        return widget

    def test_github_unavailable_is_a_source_error_not_zero(self):
        self.server.fail = (503, {"message": "Service Unavailable"})
        self.failed("github_503")
        self.assertEqual(len(self.server.seen), 4, "the client asked again, as it does for a 5xx")

    def test_a_refusal_is_a_source_error(self):
        self.server.fail = (403, {"message": "Resource not accessible by integration"})
        self.failed("github_403")

    def test_the_rate_limit_is_a_source_error(self):
        reset = str(int(time.time()) + 600)
        self.server.fail = (403, {"message": "API rate limit exceeded"}, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset})
        self.failed("github_rate_limited")

    def test_github_out_of_reach_is_a_source_error(self):
        with socket.socket() as spare:
            spare.bind(("127.0.0.1", 0))
            port = spare.getsockname()[1]
        self.gh = github.GitHub("test", api=f"http://127.0.0.1:{port}", timeout=2)
        self.failed("github_unreachable")

    def test_an_answer_without_a_whole_total_is_a_source_error(self):
        for answer in ({"incomplete_results": False, "items": []}, {"total_count": None, "items": []},
                       {"total_count": "12", "items": []}, {"total_count": -1, "items": []},
                       {"total_count": True, "items": []}, {"total_count": 1.5, "items": []}, []):
            with self.subTest(answer=answer):
                self.server.answer = answer
                self.failed("bad_answer")

    def test_an_answer_that_is_not_json_is_a_source_error(self):
        self.server.fail = (200, b"<html>Unicorn!</html>")
        self.failed("bad_answer")

    def test_an_unfinished_search_is_a_source_error(self):
        self.server.answer = {"total_count": 40, "incomplete_results": True, "items": []}
        self.failed("incomplete")

    def test_an_org_github_cannot_search_is_a_source_error(self):
        self.server.orgs = {"someone-else"}
        self.failed("github_422")

    def test_a_real_empty_answer_is_a_healthy_zero(self):
        self.server.answer = {"total_count": 0, "incomplete_results": False, "items": []}
        widget = self.read()
        self.assertEqual((widget["state"], widget["total"], widget["error"]), ("ok", 0, None))
        self.assertTrue(hubtotal.show(widget).startswith("Open pull requests: 0 · read "))


class StandIn(Case):
    """The stand-in refuses what GitHub refuses (the docs cited above), through the real client."""

    def test_an_unserved_route_is_404(self):
        with self.assertRaises(github.GitHubError) as caught:
            self.gh.get("/search/pulls", q="org:acme-org")
        self.assertEqual(caught.exception.status, 404)

    def test_a_search_with_no_query_is_422(self):
        with self.assertRaises(github.GitHubError) as caught:
            self.gh.get("/search/issues", per_page=1)
        self.assertEqual(caught.exception.status, 422)
        self.assertIn("q missing", caught.exception.message)

    def refused(self, q, words):
        with self.assertRaises(github.GitHubError) as caught:
            self.gh.get("/search/issues", q=q, per_page=1)
        self.assertEqual(caught.exception.status, 422)
        self.assertIn(words, caught.exception.message)

    def test_an_unknown_qualifier_is_422(self):
        self.refused("invalid:syntax", "is not valid")
        self.refused("org:acme-org is:pr colour:blue", "is not valid")

    def test_an_unknown_is_or_state_value_is_422(self):
        self.refused("org:acme-org is:pullrequest", "is not valid")
        self.refused("org:acme-org state:half", "is not valid")
        self.refused("org:acme-org is:", "is not valid")

    def test_an_org_github_cannot_find_is_422(self):
        self.refused("org:nobody-here is:pr is:open", "cannot be searched")
        self.refused("repo:nobody-here/app is:pr", "cannot be searched")

    def test_an_unknown_repository_under_a_known_org_is_422(self):
        self.refused("repo:acme-org/nonexistent is:pr", "cannot be searched")
        self.refused("repo:acme-org is:pr", "cannot be searched")
        self.assertEqual(self.gh.get("/search/issues", q="repo:acme-org/app is:pr is:open", per_page=1)["total_count"], 12)

    def test_a_query_over_the_documented_limits_is_422(self):
        self.refused("org:acme-org " + "x" * 250, "longer than 256 characters")
        self.refused("org:acme-org " + " OR ".join("abcdefg"), "more than 5 AND / OR / NOT")

    def test_the_widgets_own_query_is_taken(self):
        self.assertEqual(self.gh.get("/search/issues", q=hubtotal.query(ORG), per_page=1)["total_count"], 12)
        self.assertEqual(self.gh.get("/search/issues", q="org:acme-org -label:bot state:open type:pr", per_page=1)["total_count"], 12)

    def test_a_write_is_not_served(self):
        with self.assertRaises(github.GitHubError) as caught:
            self.gh.request("POST", "/search/issues", body={"q": "x"})
        self.assertEqual(caught.exception.status, 404)


class Command(Case):
    def test_the_command_prints_the_widget_and_says_a_failure_by_its_exit(self):
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import hub_total
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "test", "GITHUB_API_URL": self.gh.api}), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(hub_total.main(["--org", ORG]), 0)
            self.server.fail = (503, {"message": "Service Unavailable"})
            self.assertEqual(hub_total.main(["--org", ORG]), 1)
        printed = "".join(call.args[0] for call in out.write.call_args_list)
        self.assertIn("Open pull requests: 12 · read ", printed)
        self.assertIn("Open pull requests: source error (GitHub: github_503)", printed)


if __name__ == "__main__":
    unittest.main()
