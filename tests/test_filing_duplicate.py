"""A desk's ticket that an open issue already covers (ticket 1420;
agentlib/filing.py `desk_result`): it is answered `never`, rule `duplicate`,
with that issue's ID as its `ref`, and nothing is created. Only a ticket no
open issue covers is created, once.

The open issues and the create call go through the real GitHub client
(agentlib/github.py `open_items`, `create_issue`), over HTTP, to a local
stand-in for the two GitHub REST calls it uses, as GitHub documents them
(REST API version 2022-11-28, the version the client sends; read 2026-12-18):

  * "List repository issues", GET /repos/{owner}/{repo}/issues
    (https://docs.github.com/en/rest/issues/issues#list-repository-issues):
    a JSON array of issues; GitHub's REST API counts every pull request as
    an issue and lists it here with a `pull_request` object.
  * "Create an issue", POST /repos/{owner}/{repo}/issues
    (https://docs.github.com/en/rest/issues/issues#create-an-issue): body
    fields title (required), body, assignee, milestone, labels (strings or
    objects), assignees, type; 201 with the new issue (number, html_url,
    title, state); 422 "Validation Failed" when the body does not validate,
    404 for a repository it cannot see, 401 without credentials.

The stand-in serves nothing else (any other route or verb: 404). It takes
only the fixture credential the test gives the client (anything else, or
none: 401 "Bad credentials" / "Requires authentication"); a second, read-only
fixture credential may list issues but not create one (403 "Resource not
accessible by integration", GitHub's answer to a token without issues
write). A create is held to the documented body: title required (string or
integer, not blank), body a string (may be left out, never null; the
document types it "string", where assignee, milestone and type are "or null"),
assignee a string or null, milestone a string, integer or null, type a string
or null, labels an array of strings or of objects with a string name,
assignees an array of strings, and no other field; anything
else is 422 "Validation Failed". It records every POST it receives, before
any check, so "no create call" means no attempt at all, not only none that
succeeded. Each result is read back by the broker's own parser for the
tick's report (broker/desktickets.py `parse_results`), so a result the real
broker would refuse fails here. The live GitHub API is not called."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import filing, github  # noqa: E402

_BROKER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker", "desktickets.py")
_spec = importlib.util.spec_from_file_location("desktickets_for_filing_test", _BROKER)
desktickets = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(desktickets)

KEY = "7100001.1/1"
OWNER = "acme"
_ISSUES = re.compile(r"\A/repos/acme/(?P<repo>[A-Za-z0-9._-]+)/issues\Z")
# "Create an issue": the body parameters GitHub documents.
_CREATE_FIELDS = {"title", "body", "assignee", "milestone", "labels", "assignees", "type"}
# The fixture credentials: one that may write issues, one that may only read.
WRITER, READER = "fixture-issues-write", "fixture-issues-read"


def _text(value):
    """A string or null, as the document types assignee and type."""
    return isinstance(value, str) or value is None


def _create_ok(data) -> bool:
    """The body "Create an issue" documents, field by field."""
    if not isinstance(data, dict) or set(data) - _CREATE_FIELDS:
        return False
    title = data.get("title")
    if isinstance(title, bool) or not (isinstance(title, int) or (isinstance(title, str) and title.strip())):
        return False
    labels, assignees = data.get("labels", []), data.get("assignees", [])
    return (("body" not in data or isinstance(data["body"], str)) and _text(data.get("assignee")) and _text(data.get("type"))
            and (data.get("milestone") is None or (isinstance(data["milestone"], (str, int)) and not isinstance(data["milestone"], bool)))
            and isinstance(labels, list) and all(isinstance(label, str) or (isinstance(label, dict) and isinstance(label.get("name"), str))
                                                 for label in labels)
            and isinstance(assignees, list) and all(isinstance(login, str) for login in assignees))


def issue(number, title, pull=False):
    """An issue as "List repository issues" returns it (the fields this code reads, and a few more)."""
    item = {"number": number, "title": title, "state": "open", "labels": [], "user": {"login": "alice"},
            "html_url": f"https://github.com/{OWNER}/app/{'pull' if pull else 'issues'}/{number}"}
    if pull:
        item["pull_request"] = {"url": f"https://api.github.com/repos/{OWNER}/app/pulls/{number}"}
    return item


class IssuesService:
    """GitHub's two issue routes for one owner's repositories, and nothing else."""

    def __init__(self, items):
        self.items, self.created, self.posts = items, [], []
        service = self

        class Handler(BaseHTTPRequestHandler):
            def send(self, status, payload):
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def route(self, write=False):
                given = self.headers.get("Authorization")
                if not given:
                    return None, (401, {"message": "Requires authentication"})
                if given not in (f"Bearer {WRITER}", f"Bearer {READER}"):
                    return None, (401, {"message": "Bad credentials"})
                match = _ISSUES.match(self.path.split("?", 1)[0])
                if not match or match["repo"] not in service.items:
                    return None, (404, {"message": "Not Found"})
                if write and given != f"Bearer {WRITER}":
                    return None, (403, {"message": "Resource not accessible by integration"})
                return match["repo"], None

            def do_GET(self):
                repo, refused = self.route()
                if refused:
                    return self.send(*refused)
                self.send(200, [item for item in service.items[repo] if item["state"] == "open"])

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                service.posts.append(self.path)  # every attempt, before any check
                repo, refused = self.route(write=True)
                if refused:
                    return self.send(*refused)
                try:
                    data = json.loads(body or b"null")
                except ValueError:
                    return self.send(400, {"message": "Problems parsing JSON"})
                if not _create_ok(data):
                    return self.send(422, {"message": "Validation Failed"})
                number = 1 + max((item["number"] for item in service.items[repo]), default=0)
                made = {**issue(number, str(data["title"])), "html_url": f"https://github.com/{OWNER}/{repo}/issues/{number}"}
                service.items[repo].append(made)
                service.created.append((repo, data["title"]))
                self.send(201, made)

            def unserved(self):
                self.send(404, {"message": "Not Found"})

            do_PATCH = do_PUT = do_DELETE = unserved

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.api = f"http://127.0.0.1:{self.server.server_port}"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class DeskProposalAgainstOpenIssues(unittest.TestCase):
    def setUp(self):
        self.service = IssuesService({"app": [issue(12, "The parser drops the last line of a file"),
                                              issue(30, "Retry the upload when the network drops")]})
        self.addCleanup(self.service.stop)
        self.gh = github.GitHub(WRITER, api=self.service.api)

    def creates(self):
        return self.service.created

    def attempts(self):
        return self.service.posts

    def file(self, title):
        ticket = {"repo": "app", "title": title, "kind": "fix"}
        return filing.desk_result(KEY, ticket, self.gh.open_items(OWNER, "app"),
                                  lambda t: self.gh.create_issue(OWNER, t["repo"], t["title"], "body", ["agent-filed"]))

    def test_the_stand_in_refuses_what_github_refuses(self):
        post = lambda body, gh=None: (gh or self.gh).request("POST", f"repos/{OWNER}/app/issues", body=body)  # noqa: E731
        reader, stranger = github.GitHub(READER, api=self.service.api), github.GitHub("fixture-unknown", api=self.service.api)
        refusals = (
            ("blank title", 422, lambda: self.gh.create_issue(OWNER, "app", "", "body", [])),
            ("no title", 422, lambda: post({"body": "body"})),
            ("unknown field", 422, lambda: post({"title": "x", "colour": "red"})),
            ("labels not a list", 422, lambda: post({"title": "x", "labels": "bug"})),
            ("a number in labels", 422, lambda: post({"title": "x", "labels": [7]})),
            ("assignees a string", 422, lambda: post({"title": "x", "assignees": "alice"})),
            ("body not a string", 422, lambda: post({"title": "x", "body": ["y"]})),
            ("body null", 422, lambda: post({"title": "x", "body": None})),
            ("unknown repository", 404, lambda: self.gh.create_issue(OWNER, "elsewhere", "A title", "body", [])),
            ("unserved verb", 404, lambda: self.gh.request("DELETE", f"repos/{OWNER}/app/issues")),
            ("a credential it does not know", 401, lambda: stranger.open_items(OWNER, "app")),
            ("a read-only credential creating", 403, lambda: reader.create_issue(OWNER, "app", "A title", "body", [])),
        )
        for why, status, call in refusals:
            with self.subTest(why, status=status):
                with self.assertRaises(github.GitHubError) as raised:
                    call()
                self.assertEqual(raised.exception.status, status)
        # Without credentials (the client always sends them): 401.
        with self.assertRaises(urllib.error.HTTPError) as raised:
            urllib.request.urlopen(f"{self.service.api}/repos/{OWNER}/app/issues", timeout=5).close()
        self.assertEqual(raised.exception.code, 401)
        raised.exception.close()
        self.assertEqual(self.creates(), [])
        # What the documents allow is taken: the read-only credential lists, labels may be objects.
        self.assertEqual([item["number"] for item in reader.open_items(OWNER, "app")], [12, 30])
        self.assertEqual(post({"title": "x", "labels": [{"name": "bug"}], "assignees": ["alice"], "milestone": None})["number"], 31)
        self.assertEqual(post({"title": "y"})["number"], 32, "body may be left out")

    def test_a_title_matching_an_open_issue_returns_its_id_and_creates_nothing(self):
        result = self.file("Parser drops the last line of a file")
        self.assertEqual(result, {"key": KEY, "outcome": "never", "rule": "duplicate", "ref": "app#12", "url": None})
        self.assertEqual(self.attempts(), [], "no create call for a duplicate, not even a refused one")

    def test_the_broker_takes_the_duplicate_result_with_the_issue_it_matched(self):
        result = self.file("Parser drops the last line of a file")
        (taken,) = desktickets.parse_results(json.dumps({"results": [result]}).encode())
        self.assertEqual((taken["outcome"], taken["rule"], taken["ref"]), ("never", "duplicate", "app#12"))

    def test_a_title_matching_nothing_open_is_created_once(self):
        result = self.file("Show the call's agenda on the desk's screen")
        self.assertEqual(self.creates(), [("app", "Show the call's agenda on the desk's screen")])
        self.assertEqual(len(self.attempts()), 1, "one create call, no retry")
        self.assertEqual((result["outcome"], result["rule"], result["ref"]), ("proposed", None, "app#31"))
        self.assertEqual(desktickets.parse_results(json.dumps({"results": [result]}).encode())[0]["ref"], "app#31")

    def test_a_pull_request_with_the_same_title_is_not_a_ticket(self):
        self.service.items["app"].append(issue(40, "Show the call's agenda on the desk's screen", pull=True))
        result = self.file("Show the call's agenda on the desk's screen")
        self.assertEqual(result["outcome"], "proposed")
        self.assertEqual(len(self.creates()), 1)

    def test_several_matches_name_the_lowest_number(self):
        self.service.items["app"].insert(0, issue(77, "The parser drops the last line of a file"))
        self.assertEqual(self.file("Parser drops the last line of a file")["ref"], "app#12")

    def test_a_ticket_without_a_repository_or_title_is_refused_before_anything(self):
        for ticket in ({"title": "x"}, {"repo": "app", "title": " "}, {"repo": "../x", "title": "y"}):
            with self.subTest(ticket=ticket), self.assertRaises(ValueError):
                filing.desk_result(KEY, ticket, [], lambda t: self.fail("created"))

    def test_a_create_that_returns_no_number_is_an_error(self):
        with self.assertRaises(ValueError):
            filing.desk_result(KEY, {"repo": "app", "title": "New thing entirely"}, [], lambda t: {"html_url": "https://x"})


if __name__ == "__main__":
    unittest.main()
