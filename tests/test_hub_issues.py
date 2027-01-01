"""The company hub's second live widget, the open issues
(scripts/agentlib/hubtotal.py `read_issues`, ticket 3399, control#4699): read
from GitHub's search through the same path and the real GitHub client as the
first widget (tests/test_hub_total.py), shown with its total, source link and
read time; amber and stale once its reading is old; and a failed read shown
as a source error, never a zero.

The stand-in is the local HTTP server in GitHub's place that the first
widget's tests already use, `StandInGitHub` in tests/test_hub_total.py
(on the default branch since control#4343, reused here unchanged):
- tests/test_hub_total.py:1-30 cites GitHub's contract for this call, read
  2026-12-19, REST API version 2022-11-28 (the version the client sends):
  https://docs.github.com/en/rest/search/search#search-issues-and-pull-requests
  (200 `{"total_count", "incomplete_results", "items"}`; 422 "Validation
  Failed" with no `q`; 403 with `x-ratelimit-remaining: 0` for the rate limit;
  404 for a route it does not serve; 503 when unavailable), the search syntax
  https://docs.github.com/en/search-github/searching-on-github/searching-issues-and-pull-requests
  (the qualifiers, the values of `is:` and `state:`), and the query limits
  https://docs.github.com/en/rest/search/search#limitations-on-query-length
  (256 characters, five AND/OR/NOT operators);
- tests/test_hub_total.py:56-89 (`QUALIFIERS`, `IS_VALUES`, `invalid`) holds
  the query to that syntax: anything else is 422, and an `org:` GitHub cannot
  search is 422 with GitHub's own message;
- tests/test_hub_total.py:92-128 (`StandInGitHub`) serves only
  `GET /search/issues`: any other route or verb is 404.
The `StandIn` cases below show it refusing each of those for this widget's
own query, so what the widget's tests pass against is no more generous than
GitHub's documented search. The live service is not called here (no token, no
network): a read with `scripts/hub_total.py --widget issues` against GitHub
is what checks it live. No network beyond 127.0.0.1."""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import HTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import github, hubtotal  # noqa: E402
from test_hub_total import StandInGitHub  # noqa: E402

NOW = datetime(2026, 12, 19, 14, 5, 30, tzinfo=timezone.utc)
ORG = "acme-org"
LINK = "https://github.com/search?q=org%3Aacme-org+is%3Aissue+is%3Aopen&type=issues"


class Case(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), StandInGitHub)
        self.server.answer = {"total_count": 37, "incomplete_results": False, "items": [{"number": 3}]}
        self.server.fail = None
        self.server.seen = []
        self.server.orgs = {ORG}
        self.server.repos = {f"{ORG}/app"}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        patcher = mock.patch.object(github.time, "sleep", lambda s: None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gh = github.GitHub("test", api=f"http://127.0.0.1:{self.server.server_port}", timeout=5)

    def read(self):
        return hubtotal.read_issues(self.gh, ORG, now=NOW)


class Reading(Case):
    def test_the_total_comes_from_the_live_search(self):
        widget = self.read()
        self.assertEqual(widget, {"title": "Open issues", "source": "GitHub", "link": LINK,
                                  "read_at": "2026-12-19T14:05:30Z", "state": "ok", "total": 37, "error": None})
        (path, query), = self.server.seen
        self.assertEqual((path, query["q"], query["per_page"]), ("/search/issues", ["org:acme-org is:issue is:open"], ["1"]))

    def test_another_answer_is_another_total(self):
        self.server.answer = {"total_count": 1204, "incomplete_results": False, "items": []}
        self.assertEqual(self.read()["total"], 1204)

    def test_the_widget_shows_the_total_the_read_time_and_the_source_link(self):
        self.assertEqual(hubtotal.show(self.read()), f"Open issues: 37 · read 2026-12-19 14:05 UTC · source {LINK}")
        self.assertEqual(hubtotal.show(self.read(), now=NOW + timedelta(minutes=5)),
                         f"Open issues: 37 · read 2026-12-19 14:05 UTC · source {LINK}")

    def test_the_link_opens_the_same_search(self):
        parts = urllib.parse.urlsplit(LINK)
        self.assertEqual((parts.scheme, parts.netloc, parts.path), ("https", "github.com", "/search"))
        self.assertEqual(urllib.parse.parse_qs(parts.query), {"q": [hubtotal.issues_query(ORG)], "type": ["issues"]})
        self.assertEqual(hubtotal.issues_link(ORG), LINK)

    def test_a_bad_org_or_a_naive_time_is_refused_before_any_read(self):
        for org in ("", "  ", "acme org", None):
            with self.assertRaises(ValueError):
                hubtotal.read_issues(self.gh, org, now=NOW)
        with self.assertRaises(ValueError):
            hubtotal.read_issues(self.gh, ORG, now=datetime(2026, 12, 19))
        self.assertEqual(self.server.seen, [])


class Stale(Case):
    def test_an_old_reading_is_amber_and_says_when_it_was_read(self):
        widget = self.read()
        later = NOW + timedelta(hours=25)
        self.assertEqual(hubtotal.freshness(widget, later), "stale")
        self.assertEqual(hubtotal.TONES[hubtotal.freshness(widget, later)], "amber")
        self.assertEqual(hubtotal.show(widget, now=later),
                         f"Open issues: 37 · stale (amber): read 2026-12-19 14:05 UTC · source {LINK}")

    def test_a_reading_within_the_line_is_fresh(self):
        widget = self.read()
        for later in (NOW, NOW + timedelta(hours=23), NOW + hubtotal.STALE_AFTER):
            with self.subTest(later=later):
                self.assertEqual(hubtotal.freshness(widget, later), "ok")
                self.assertEqual(hubtotal.TONES["ok"], "green")
                self.assertNotIn("stale", hubtotal.show(widget, now=later))
        self.assertEqual(hubtotal.freshness(widget, NOW + hubtotal.STALE_AFTER + timedelta(seconds=1)), "stale")

    def test_the_line_can_be_drawn_elsewhere(self):
        widget = self.read()
        self.assertEqual(hubtotal.freshness(widget, NOW + timedelta(hours=2), stale_after=timedelta(hours=1)), "stale")
        self.assertIn("stale (amber)", hubtotal.show(widget, now=NOW + timedelta(hours=2), stale_after=timedelta(hours=1)))

    def test_without_now_nothing_is_stale(self):
        widget = self.read()
        self.assertEqual(hubtotal.freshness(widget), "ok")
        self.assertNotIn("stale", hubtotal.show(widget))

    def test_a_failed_read_stays_a_source_error_however_old(self):
        self.server.fail = (503, {"message": "Service Unavailable"})
        widget = self.read()
        later = NOW + timedelta(days=3)
        self.assertEqual((hubtotal.freshness(widget, later), hubtotal.TONES["failed"]), ("failed", "red"))
        line = hubtotal.show(widget, now=later)
        self.assertTrue(line.startswith("Open issues: source error (GitHub: github_503) · tried "))
        self.assertNotIn("stale", line)

    def test_a_naive_now_is_refused(self):
        with self.assertRaises(ValueError):
            hubtotal.freshness(self.read(), datetime(2026, 12, 21))


class Failure(Case):
    def failed(self, error):
        widget = self.read()
        self.assertEqual((widget["state"], widget["error"], widget["total"]), ("failed", error, None))
        self.assertEqual((widget["link"], widget["read_at"]), (LINK, "2026-12-19T14:05:30Z"))
        line = hubtotal.show(widget)
        self.assertEqual(line, f"Open issues: source error (GitHub: {error}) · tried 2026-12-19 14:05 UTC · source {LINK}")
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
                       {"total_count": "37", "items": []}, {"total_count": -1, "items": []},
                       {"total_count": True, "items": []}, {"total_count": 2.5, "items": []}, []):
            with self.subTest(answer=answer):
                self.server.answer = answer
                self.failed("bad_answer")

    def test_an_answer_that_is_not_json_is_a_source_error(self):
        self.server.fail = (200, b"<html>Unicorn!</html>")
        self.failed("bad_answer")

    def test_an_unfinished_search_is_a_source_error(self):
        self.server.answer = {"total_count": 90, "incomplete_results": True, "items": []}
        self.failed("incomplete")

    def test_an_org_github_cannot_search_is_a_source_error(self):
        self.server.orgs = {"someone-else"}
        self.failed("github_422")

    def test_a_real_empty_answer_is_a_healthy_zero(self):
        self.server.answer = {"total_count": 0, "incomplete_results": False, "items": []}
        widget = self.read()
        self.assertEqual((widget["state"], widget["total"], widget["error"]), ("ok", 0, None))
        self.assertTrue(hubtotal.show(widget).startswith("Open issues: 0 · read "))


class StandIn(Case):
    """The stand-in takes the second widget's query and refuses its near
    misses, as GitHub's documented search does (test_hub_total.py cites it)."""

    def refused(self, q, words):
        with self.assertRaises(github.GitHubError) as caught:
            self.gh.get("/search/issues", q=q, per_page=1)
        self.assertEqual(caught.exception.status, 422)
        self.assertIn(words, caught.exception.message)

    def test_the_widgets_own_query_is_taken(self):
        self.assertEqual(self.gh.get("/search/issues", q=hubtotal.issues_query(ORG), per_page=1)["total_count"], 37)

    def test_near_misses_of_the_query_are_422(self):
        self.refused("org:acme-org is:issues is:open", "is not valid")
        self.refused("org:acme-org is:issue state:opened", "is not valid")
        self.refused("org:nobody-here is:issue is:open", "cannot be searched")

    def test_a_search_with_no_query_is_422(self):
        with self.assertRaises(github.GitHubError) as caught:
            self.gh.get("/search/issues", per_page=1)
        self.assertEqual(caught.exception.status, 422)

    def test_a_query_github_does_not_take_is_422(self):
        self.refused("org:acme-org is:issue is:opened", "is not valid")
        self.refused("org:acme-org is:issue status-of:open", "is not valid")
        self.refused("org:acme-org is:issue is:open " + "x" * 250, "longer than 256")
        self.refused("org:acme-org is:issue " + " OR ".join(["a"] * 7), "more than 5")

    def test_a_good_answer_has_the_documented_fields(self):
        answer = self.gh.get("/search/issues", q=hubtotal.issues_query(ORG), per_page=1)
        self.assertEqual(set(answer), {"total_count", "incomplete_results", "items"})

    def test_the_rate_limit_answer_carries_githubs_headers(self):
        reset = str(int(time.time()) + 600)
        self.server.fail = (403, {"message": "API rate limit exceeded"},
                            {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset})
        with self.assertRaises(github.RateLimited):
            self.gh.get("/search/issues", q=hubtotal.issues_query(ORG), per_page=1)

    def test_another_verb_is_refused(self):
        with self.assertRaises(github.GitHubError) as caught:
            self.gh.request("POST", "/search/issues", body={"q": hubtotal.issues_query(ORG)})
        self.assertEqual(caught.exception.status, 404)

    def test_an_unserved_route_is_404(self):
        with self.assertRaises(github.GitHubError) as caught:
            self.gh.get("/search/issues/count", q=hubtotal.issues_query(ORG))
        self.assertEqual(caught.exception.status, 404)


class Others(Case):
    def test_the_pull_request_widget_reads_and_shows_as_before(self):
        widget = hubtotal.read(self.gh, ORG, now=NOW)
        self.assertEqual((widget["title"], widget["total"], widget["state"]), ("Open pull requests", 37, "ok"))
        (_, query), = self.server.seen
        self.assertEqual(query["q"], ["org:acme-org is:pr is:open"])
        self.assertTrue(hubtotal.show(widget).startswith("Open pull requests: 37 · read 2026-12-19 14:05 UTC · source "))


class Command(Case):
    def test_the_command_reads_the_issues_widget_and_says_a_failure_by_its_exit(self):
        import hub_total
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "test", "GITHUB_API_URL": self.gh.api}), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(hub_total.main(["--org", ORG, "--widget", "issues"]), 0)
            self.server.fail = (503, {"message": "Service Unavailable"})
            self.assertEqual(hub_total.main(["--org", ORG, "--widget", "issues"]), 1)
        printed = "".join(call.args[0] for call in out.write.call_args_list)
        self.assertIn("Open issues: 37 · read ", printed)
        self.assertIn(f"source {LINK}", printed)
        self.assertIn("Open issues: source error (GitHub: github_503)", printed)
        self.assertEqual(self.server.seen[0][1]["q"], ["org:acme-org is:issue is:open"])

    def test_the_default_is_still_the_pull_requests(self):
        import hub_total
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "test", "GITHUB_API_URL": self.gh.api}), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(hub_total.main(["--org", ORG]), 0)
        printed = "".join(call.args[0] for call in out.write.call_args_list)
        self.assertIn("Open pull requests: 37 · read ", printed)


if __name__ == "__main__":
    unittest.main()
