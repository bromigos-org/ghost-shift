"""The company hub's third live widget, the pull requests merged in the last
seven days (scripts/agentlib/hubtotal.py `read_merged`, ticket 4682,
control#6478). It is read from GitHub's search through the same path and the
same real GitHub client as the first two widgets (tests/test_hub_total.py,
tests/test_hub_issues.py). It is shown with its total, source link and read
time. It turns amber and stale once its reading is old, and a failed read is
shown as a source error, never a zero.

The stand-in is the local HTTP server in GitHub's place that the first two
widgets' tests use, `StandInGitHub` in tests/test_hub_total.py, reused
unchanged. tests/test_hub_total.py:1-30 cites GitHub's contract for this call
(read 2026-12-19, REST API version 2022-11-28):
https://docs.github.com/en/rest/search/search#search-issues-and-pull-requests
It holds the query to the documented qualifiers and the values of `is:`
(`QUALIFIERS`, `IS_VALUES`). It serves only `GET /search/issues`.

The stand-in does not check the date in `merged:`. Which value GitHub takes
is documented in "Understanding the search syntax", "Query for dates" (read
2026-12-25):
https://docs.github.com/en/search-github/getting-started-with-searching-on-github/understanding-the-search-syntax#query-for-dates
(`YYYY-MM-DD`, optionally after `>`, `>=`, `<` or `<=`). `DateSyntax` holds the
widget's own query to it. What GitHub answers for a malformed date is not
documented, so the stand-in is not made to refuse one. The live service is
not called here: a read with `scripts/hub_total.py --widget merged` against
GitHub is what checks it live. No network beyond 127.0.0.1."""

from __future__ import annotations

import os
import re
import socket
import sys
import threading
import time
import unittest
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from http.server import HTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import github, hubtotal  # noqa: E402
from test_hub_total import StandInGitHub  # noqa: E402

NOW = datetime(2026, 12, 19, 14, 5, 30, tzinfo=timezone.utc)
ORG = "acme-org"
Q = "org:acme-org is:pr is:merged merged:>=2026-12-12"
LINK = "https://github.com/search?q=org%3Aacme-org+is%3Apr+is%3Amerged+merged%3A%3E%3D2026-12-12&type=pullrequests"
TITLE = "Merged pull requests (7 days)"
# GitHub's documented date qualifier value (the docstring's "Query for dates").
DATE_VALUE = re.compile(r"^(>=|<=|>|<)?(\d{4}-\d{2}-\d{2})$")


class Case(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), StandInGitHub)
        self.server.answer = {"total_count": 23, "incomplete_results": False, "items": [{"number": 5}]}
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
        return hubtotal.read_merged(self.gh, ORG, now=NOW)


class Reading(Case):
    def test_the_total_comes_from_the_live_search(self):
        widget = self.read()
        self.assertEqual(widget, {"title": TITLE, "source": "GitHub", "link": LINK,
                                  "read_at": "2026-12-19T14:05:30Z", "state": "ok", "total": 23, "error": None})
        (path, query), = self.server.seen
        self.assertEqual((path, query["q"], query["per_page"]), ("/search/issues", [Q], ["1"]))

    def test_another_answer_is_another_total(self):
        self.server.answer = {"total_count": 418, "incomplete_results": False, "items": []}
        self.assertEqual(self.read()["total"], 418)

    def test_the_widget_shows_the_total_the_read_time_and_the_source_link(self):
        self.assertEqual(hubtotal.show(self.read()), f"{TITLE}: 23 · read 2026-12-19 14:05 UTC · source {LINK}")

    def test_the_link_opens_the_same_search(self):
        parts = urllib.parse.urlsplit(LINK)
        self.assertEqual((parts.scheme, parts.netloc, parts.path), ("https", "github.com", "/search"))
        self.assertEqual(urllib.parse.parse_qs(parts.query), {"q": [Q], "type": ["pullrequests"]})
        self.assertEqual(hubtotal.merged_link(ORG, NOW), LINK)
        self.assertEqual(hubtotal.merged_query(ORG, NOW), Q)

    def test_the_seven_days_count_back_from_the_read_in_utc(self):
        # Late on the 19th in Los Angeles is already the 20th in UTC.
        pacific = timezone(timedelta(hours=-8))
        self.assertEqual(hubtotal.merged_query(ORG, datetime(2026, 12, 19, 20, 0, tzinfo=pacific)),
                         "org:acme-org is:pr is:merged merged:>=2026-12-13")
        self.assertEqual(hubtotal.merged_query(ORG, datetime(2027, 1, 3, 0, 0, tzinfo=timezone.utc)),
                         "org:acme-org is:pr is:merged merged:>=2026-12-27")
        self.assertEqual(hubtotal.MERGED_DAYS, 7)

    def test_a_read_without_now_counts_back_from_the_clock(self):
        widget = hubtotal.read_merged(self.gh, ORG)
        (_, query), = self.server.seen
        read_at = datetime.strptime(widget["read_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        self.assertEqual(query["q"], [hubtotal.merged_query(ORG, read_at)])
        self.assertEqual(widget["link"], hubtotal.merged_link(ORG, read_at))

    def test_a_bad_org_or_a_naive_time_is_refused_before_any_read(self):
        for org in ("", "  ", "acme org", None):
            with self.assertRaises(ValueError):
                hubtotal.read_merged(self.gh, org, now=NOW)
        with self.assertRaises(ValueError):
            hubtotal.read_merged(self.gh, ORG, now=datetime(2026, 12, 19))
        with self.assertRaises(ValueError):
            hubtotal.merged_query(ORG, datetime(2026, 12, 19))
        self.assertEqual(self.server.seen, [])


class DateSyntax(unittest.TestCase):
    """The `merged:` value is GitHub's documented date syntax, and a real date."""

    def test_the_query_carries_a_documented_date(self):
        for now in (NOW, datetime(2028, 3, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, 0, 0, 1, tzinfo=timezone.utc)):
            with self.subTest(now=now):
                term, = [t for t in hubtotal.merged_query(ORG, now).split() if t.startswith("merged:")]
                found = DATE_VALUE.match(term.partition(":")[2])
                self.assertIsNotNone(found, term)
                self.assertEqual(found.group(1), ">=")
                self.assertEqual(date.fromisoformat(found.group(2)), (now - timedelta(days=7)).date())


class Stale(Case):
    def test_an_old_reading_is_amber_and_says_when_it_was_read(self):
        widget = self.read()
        later = NOW + timedelta(hours=25)
        self.assertEqual(hubtotal.freshness(widget, later), "stale")
        self.assertEqual(hubtotal.TONES[hubtotal.freshness(widget, later)], "amber")
        self.assertEqual(hubtotal.show(widget, now=later),
                         f"{TITLE}: 23 · stale (amber): read 2026-12-19 14:05 UTC · source {LINK}")

    def test_a_reading_within_the_line_is_fresh(self):
        widget = self.read()
        for later in (NOW, NOW + timedelta(hours=23), NOW + hubtotal.STALE_AFTER):
            with self.subTest(later=later):
                self.assertEqual(hubtotal.freshness(widget, later), "ok")
                self.assertNotIn("stale", hubtotal.show(widget, now=later))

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
        self.assertTrue(line.startswith(f"{TITLE}: source error (GitHub: github_503) · tried "))
        self.assertNotIn("stale", line)


class Failure(Case):
    def failed(self, error):
        widget = self.read()
        self.assertEqual((widget["state"], widget["error"], widget["total"]), ("failed", error, None))
        self.assertEqual((widget["link"], widget["read_at"]), (LINK, "2026-12-19T14:05:30Z"))
        line = hubtotal.show(widget)
        self.assertEqual(line, f"{TITLE}: source error (GitHub: {error}) · tried 2026-12-19 14:05 UTC · source {LINK}")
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
                       {"total_count": "23", "items": []}, {"total_count": -1, "items": []},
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
        self.assertTrue(hubtotal.show(widget).startswith(f"{TITLE}: 0 · read "))


class StandIn(Case):
    """The stand-in takes the third widget's query and refuses its near
    misses, as GitHub's documented search does (test_hub_total.py cites it)."""

    def refused(self, q, words):
        with self.assertRaises(github.GitHubError) as caught:
            self.gh.get("/search/issues", q=q, per_page=1)
        self.assertEqual(caught.exception.status, 422)
        self.assertIn(words, caught.exception.message)

    def test_the_widgets_own_query_is_taken(self):
        self.assertEqual(self.gh.get("/search/issues", q=hubtotal.merged_query(ORG, NOW), per_page=1)["total_count"], 23)

    def test_near_misses_of_the_query_are_422(self):
        self.refused("org:acme-org is:pr is:merge merged:>=2026-12-12", "is not valid")
        self.refused("org:acme-org is:pr state:merged merged:>=2026-12-12", "is not valid")
        self.refused("org:acme-org is:pr is:merged merge:>=2026-12-12", "is not valid")
        self.refused("org:acme-org is:pr is:merged merged:", "is not valid")
        self.refused("org:nobody-here is:pr is:merged merged:>=2026-12-12", "cannot be searched")

    def test_an_unserved_route_or_verb_is_404(self):
        for call in (lambda: self.gh.get("/search/pulls", q=Q),
                     lambda: self.gh.request("POST", "/search/issues", body={"q": Q})):
            with self.assertRaises(github.GitHubError) as caught:
                call()
            self.assertEqual(caught.exception.status, 404)


class Others(Case):
    def test_the_first_two_widgets_read_and_show_as_before(self):
        prs = hubtotal.read(self.gh, ORG, now=NOW)
        issues = hubtotal.read_issues(self.gh, ORG, now=NOW)
        self.assertEqual([q["q"] for _, q in self.server.seen],
                         [["org:acme-org is:pr is:open"], ["org:acme-org is:issue is:open"]])
        self.assertEqual((prs["title"], prs["link"]),
                         ("Open pull requests", "https://github.com/search?q=org%3Aacme-org+is%3Apr+is%3Aopen&type=pullrequests"))
        self.assertEqual((issues["title"], issues["link"]),
                         ("Open issues", "https://github.com/search?q=org%3Aacme-org+is%3Aissue+is%3Aopen&type=issues"))


class Command(Case):
    def test_the_command_reads_the_merged_widget_and_says_a_failure_by_its_exit(self):
        import hub_total
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "test", "GITHUB_API_URL": self.gh.api}), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(hub_total.main(["--org", ORG, "--widget", "merged"]), 0)
            self.server.fail = (503, {"message": "Service Unavailable"})
            self.assertEqual(hub_total.main(["--org", ORG, "--widget", "merged"]), 1)
        printed = "".join(call.args[0] for call in out.write.call_args_list)
        self.assertIn(f"{TITLE}: 23 · read ", printed)
        self.assertIn(f"{TITLE}: source error (GitHub: github_503)", printed)
        q = self.server.seen[0][1]["q"][0]
        self.assertTrue(q.startswith("org:acme-org is:pr is:merged merged:>="), q)

    def test_the_default_is_still_the_pull_requests(self):
        import hub_total
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "test", "GITHUB_API_URL": self.gh.api}), \
                mock.patch("sys.stdout") as out:
            self.assertEqual(hub_total.main(["--org", ORG]), 0)
        printed = "".join(call.args[0] for call in out.write.call_args_list)
        self.assertIn("Open pull requests: 23 · read ", printed)


if __name__ == "__main__":
    unittest.main()
