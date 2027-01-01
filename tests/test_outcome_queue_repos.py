"""The outcome candidates' queue across the company's in-scope repositories
(ticket 5340; agentlib/outcomequeue.py `discover`): each repository's default
branch read through GitHub, and each candidate listed only once GitHub
confirms the pull requests it names merged as the commits it found.

The stand-in is a local HTTP server that the real GitHub client
(agentlib/github.py) talks to, backed by real git repositories. It serves
only the four reads `discover` makes. Their shapes and their refusals are
those of GitHub's published REST description, API version 2022-11-28, read
2026-12-24 from the generated package githubkit-schemas-2022-11-28 26.12.12
and kept next to this test with each source, in
tests/fixtures/github_rest_outcome_reads.json (`Documented` below holds the
stand-in to it):

  GET /repos/{owner}/{repo}/branches/{branch}
      https://docs.github.com/rest/branches/branches#get-a-branch
      {name, commit: {sha}}; 404 for an unknown branch.
  GET /repos/{owner}/{repo}/commits?sha&since&per_page&page
      https://docs.github.com/rest/commits/commits#list-commits
      every commit reachable from `sha` committed after `since`, newest
      first, at most 100 a page (per_page), with a `Link: rel="next"` header;
      each {sha, parents: [{sha, url}], commit: {message, committer: {date}}}
      (commit.committer may be null and its date missing); 404 for an
      unknown repository or commit, 422 for a `since` that is not ISO 8601.
  GET /repos/{owner}/{repo}/pulls/{pull_number}
      https://docs.github.com/rest/pulls/pulls#get-a-pull-request
      {number, merged_at (null until merged), merge_commit_sha, base: {ref}};
      404 for an unknown pull request.
  GET /repos/{owner}/{repo}/compare/{base}...{head}
      https://docs.github.com/rest/commits/commits#compare-two-commits
      the diff with Accept: application/vnd.github.diff, else JSON;
      404 for an unknown commit.

Any other route or verb, or another owner, is 404 Not Found.
"""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import re
import subprocess
import sys
import threading
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import github, outcomequeue  # noqa: E402
from test_outcome_queue import NOW, ORG, Repo, history  # noqa: E402


def _git(repo: Repo, *args: str) -> str:
    return subprocess.run(["git", "-C", repo.dir, *args], check=True, capture_output=True, text=True).stdout


def pulls_of(repo: Repo, branch: str = "main") -> dict:
    """GitHub's pull requests for a squash-merged history: each subject's (#N)
    merged into `branch` as that commit."""
    out = {}
    for line in _git(repo, "log", "--first-parent", "--format=%H%x1f%cI%x1f%s", branch).splitlines():
        sha, at, subject = line.split("\x1f")
        found = re.search(r"\(#(\d+)\)\s*$", subject)
        if found and int(found.group(1)) not in out:
            out[int(found.group(1))] = {"number": int(found.group(1)), "merged_at": at, "merge_commit_sha": sha, "base": {"ref": branch}}
    return out


class FakeGitHub:
    """A local GitHub for `repos` ({name: {"repo": Repo, "branch": str, "pulls": {n: pull}}})."""

    def __init__(self, repos: dict):
        self.repos = repos
        self.asked: list[str] = []
        # (verb, path, status) of every answer, for `Documented`.
        self.statuses: list[tuple[str, str, int]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status: int, body, headers=None, raw: bool = False):
                data = body.encode() if raw else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/plain" if raw else "application/json")
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                fake.statuses.append((self.command, self.path, 404))
                self._send(404, {"message": "Not Found"})

            do_PUT = do_PATCH = do_DELETE = do_POST

            def do_GET(self):
                fake.asked.append(self.path)
                status, body, headers, raw = fake.answer(self.path, self.headers.get("Accept", ""), self.server.server_port)
                fake.statuses.append(("GET", self.path, status))
                self._send(status, body, headers, raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.api = f"http://127.0.0.1:{self.server.server_port}"
        self.gh = github.GitHub("x", api=self.api, limit_wait=0)

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def answer(self, path: str, accept: str, port: int):
        missing = (404, {"message": "Not Found"}, None, False)
        parts = urlsplit(path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        found = re.fullmatch(r"/repos/([^/]+)/([^/]+)/(.+)", parts.path)
        if not found or found.group(1) != ORG or found.group(2) not in self.repos:
            return missing
        entry, rest = self.repos[found.group(2)], found.group(3)
        repo = entry["repo"]

        def commit_of(ref: str) -> str:
            try:
                return _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
            except subprocess.CalledProcessError:
                return ""

        if m := re.fullmatch(r"branches/([^/]+)", rest):
            if m.group(1) != entry["branch"]:
                return (404, {"message": "Branch not found"}, None, False)
            return (200, {"name": m.group(1), "commit": {"sha": commit_of(m.group(1))}}, None, False)
        if rest == "commits":
            sha = commit_of(query.get("sha", entry["branch"]))
            if not sha:
                return missing
            since = query.get("since", "")
            try:
                if since:
                    datetime.fromisoformat(since.replace("Z", "+00:00"))
            except ValueError:
                return (422, {"message": "Validation Failed"}, None, False)
            per_page, page = min(int(query.get("per_page", 30)), 100), int(query.get("page", 1))
            args = ["log", "--format=%H%x1f%P%x1f%cI%x1f%B%x1e", sha] + ([f"--since={since}"] if since else [])
            records = [r.strip("\n") for r in _git(repo, *args).split("\x1e") if r.strip("\n")]
            listed = []
            for record in records:
                commit, parents, at, message = record.split("\x1f", 3)
                listed.append({"sha": commit, "parents": [{"sha": p, "url": f"{self.api}/repos/{ORG}/{found.group(2)}/commits/{p}"} for p in parents.split()],
                               "commit": {"message": message.rstrip("\n"), "committer": {"date": at}}})
            chunk = listed[(page - 1) * per_page: page * per_page]
            headers = {}
            if page * per_page < len(listed):
                nxt = {**query, "page": str(page + 1)}
                headers["Link"] = f'<{self.api}{parts.path}?{"&".join(f"{k}={v}" for k, v in nxt.items())}>; rel="next"'
            return (200, chunk, headers, False)
        if m := re.fullmatch(r"pulls/(\d+)", rest):
            pull = entry["pulls"].get(int(m.group(1)))
            return (200, pull, None, False) if pull else missing
        if m := re.fullmatch(r"compare/([0-9a-f]{40})\.\.\.([0-9a-f]{40})", rest):
            if not commit_of(m.group(1)) or not commit_of(m.group(2)):
                return missing
            if "application/vnd.github.diff" not in accept:
                changed = _git(repo, "diff", "--name-only", m.group(1), m.group(2)).split()
                return (200, {"files": [{"filename": name} for name in changed]}, None, False)
            return (200, _git(repo, "diff", "--no-color", "--no-ext-diff", m.group(1), m.group(2)), None, True)
        return missing


def second_repo() -> tuple[Repo, dict]:
    """Another in-scope repository with its own squash merges and a revert."""
    repo = Repo()
    shas = {"first": repo.commit("index.html", "<p>hi</p>\n", "Start the site (#1)", 30)}
    shas["banner"] = repo.commit("banner.js", "show();\n", "Show the banner (#20)", 6)
    shas["revert"] = repo.revert(shas["banner"], 'Revert "Show the banner (#20)" (#21)', 5)
    return repo, shas


class Across(unittest.TestCase):
    def setUp(self):
        self.app, self.app_shas = history()
        self.web, self.web_shas = second_repo()
        self.addCleanup(self.app.close)
        self.addCleanup(self.web.close)
        self.repos = {"app": {"repo": self.app, "branch": "main", "pulls": pulls_of(self.app)},
                      "web": {"repo": self.web, "branch": "main", "pulls": pulls_of(self.web)}}
        self.fake = FakeGitHub(self.repos)
        self.addCleanup(self.fake.close)
        self.listed = [{"name": "app", "default_branch": "main"}, {"name": "web", "default_branch": "main"}]

    def discover(self, outcome_data=None, listed=None):
        return outcomequeue.discover(self.fake.gh, ORG, self.listed if listed is None else listed,
                                     {"org": ORG, "cases": []} if outcome_data is None else outcome_data, NOW)


class Discover(Across):
    def test_a_revert_in_a_second_repository_is_a_pending_candidate_with_its_diff(self):
        prepared = self.discover()
        by_id = {c["id"]: c for c in prepared["candidates"]}
        self.assertEqual(sorted(by_id), ["app#10", "app#11", "web#20"])
        web = by_id["web#20"]
        self.assertEqual((web["repo"], web["pr"], web["merged_sha"], web["undone_by"], web["undone_sha"], web["status"]),
                         ("web", 20, self.web_shas["banner"], 21, self.web_shas["revert"], "pending"))
        self.assertIn("+++ b/banner.js", web["diff"])
        self.assertNotIn("parser.py", web["diff"])
        self.assertEqual(prepared["repos"], ["app", "web"])
        self.assertEqual(prepared["unread"], [])

    def test_the_same_candidates_as_the_checkout_gives(self):
        local = outcomequeue.prepare(self.app.dir, "app", {"org": ORG, "cases": []}, NOW)["candidates"]
        remote = [c for c in self.discover()["candidates"] if c["repo"] == "app"]
        self.assertEqual(remote, local)

    def test_the_section_names_the_second_repository(self):
        text = outcomequeue.section(self.discover())
        self.assertIn("across 2 repositories", text)
        self.assertIn("- web#20 (", text)

    def test_a_case_already_in_the_replay_set_is_not_asked_again(self):
        prepared = self.discover({"org": ORG, "cases": [{"repo": "web", "pr": 20}]})
        self.assertNotIn("web#20", [c["id"] for c in prepared["candidates"]])

    def test_the_history_is_read_page_by_page(self):
        # 105 more squash merges on top, in one git fast-import (a git process per commit is slow).
        at = int((NOW - timedelta(days=4)).timestamp())
        stream = [f"reset refs/heads/main\nfrom {self.web_shas['revert']}\n"]
        for n in range(105):
            message = f"Note {n} (#{100 + n})".encode()
            stream.append(f"commit refs/heads/main\ncommitter Fixture <fixture@example.invalid> {at + n} +0000\n"
                          f"data {len(message)}\n{message.decode()}\nM 644 inline notes.txt\ndata {len(str(n)) + 1}\n{n}\n\n")
        subprocess.run(["git", "-C", self.web.dir, "fast-import", "--quiet"], input="".join(stream), text=True, check=True)
        self.repos["web"]["pulls"] = pulls_of(self.web)
        prepared = self.discover()
        self.assertIn("web#20", [c["id"] for c in prepared["candidates"]])
        self.assertTrue(any("page=2" in p for p in self.fake.asked if "/web/commits" in p))


class Verify(Across):
    def unmapped_why(self, prepared, repo="web"):
        return [u["why"] for u in prepared["unmapped"] if u["repo"] == repo]

    def test_a_pull_request_github_does_not_know_is_not_listed(self):
        del self.repos["web"]["pulls"][20]
        prepared = self.discover()
        self.assertNotIn("web#20", [c["id"] for c in prepared["candidates"]])
        self.assertEqual(self.unmapped_why(prepared), ["GitHub has no pull request #20 in web"])

    def test_a_pull_request_that_merged_as_another_commit_is_not_listed(self):
        self.repos["web"]["pulls"][20]["merge_commit_sha"] = self.web_shas["first"]
        prepared = self.discover()
        self.assertNotIn("web#20", [c["id"] for c in prepared["candidates"]])
        self.assertEqual(self.unmapped_why(prepared), [f"#20 in web merged as {self.web_shas['first'][:12]}, not {self.web_shas['banner'][:12]}"])

    def test_a_pull_request_merged_into_another_branch_is_not_listed(self):
        self.repos["web"]["pulls"][20]["base"] = {"ref": "release"}
        self.assertEqual(self.unmapped_why(self.discover()), ["#20 in web merged into release, not main"])

    def test_an_undoing_pull_request_that_never_merged_is_not_listed(self):
        self.repos["web"]["pulls"][21]["merged_at"] = None
        prepared = self.discover()
        self.assertNotIn("web#20", [c["id"] for c in prepared["candidates"]])
        self.assertEqual(self.unmapped_why(prepared), ["#21 in web was never merged"])

    def test_the_section_lists_the_unverified_one_with_its_repository(self):
        del self.repos["web"]["pulls"][20]
        text = outcomequeue.section(self.discover())
        self.assertIn(f"- web {self.web_shas['revert'][:12]} ", text)


class Unread(Across):
    def test_a_repository_github_will_not_give_is_named_never_an_empty_queue(self):
        prepared = self.discover(listed=[*self.listed, {"name": "gone", "default_branch": "main"}])
        (row,) = prepared["unread"]
        self.assertEqual(row["repo"], "gone")
        self.assertIn("404", row["error"])
        self.assertIn("web#20", [c["id"] for c in prepared["candidates"]])
        self.assertIn("- gone: ", outcomequeue.section(prepared))

    def test_an_unknown_branch_is_named(self):
        prepared = self.discover(listed=[{"name": "web", "default_branch": "trunk"}])
        self.assertEqual([r["repo"] for r in prepared["unread"]], ["web"])
        self.assertEqual(prepared["candidates"], [])
        self.assertIn("Not read, so not looked at", outcomequeue.section(prepared))


class NoDate(Across):
    def test_a_commit_github_gives_no_committer_date_names_the_repository_unread(self):
        answer = self.fake.answer

        def dateless(path, accept, port):
            status, body, headers, raw = answer(path, accept, port)
            if "/web/commits" in path and isinstance(body, list) and body:
                body[0]["commit"]["committer"] = None  # allowed by the description (fixtures/github_rest_outcome_reads.json)
            return status, body, headers, raw

        self.fake.answer = dateless
        prepared = self.discover()
        self.assertEqual([(r["repo"], r["error"][:42]) for r in prepared["unread"]],
                         [("web", f"GitHub gave commit {self.web_shas['revert'][:12]} of {ORG}/web"[:42])])
        self.assertNotIn("web#20", [c["id"] for c in prepared["candidates"]])


class StandIn(Across):
    """The stand-in refuses what GitHub refuses."""

    def test_unknown_routes_and_verbs_are_refused(self):
        for path in (f"repos/{ORG}/nope/pulls/1", f"repos/{ORG}/web/pulls/999", f"repos/{ORG}/web/issues", f"repos/other/web/pulls/20"):
            with self.assertRaises(github.GitHubError) as caught:
                self.fake.gh.get(path)
            self.assertEqual(caught.exception.status, 404, path)
        with self.assertRaises(github.GitHubError) as caught:
            self.fake.gh.request("POST", f"repos/{ORG}/web/pulls/20", body={})
        self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(github.GitHubError) as caught:
            self.fake.gh.get(f"repos/{ORG}/web/commits", since="yesterday")
        self.assertEqual(caught.exception.status, 422)


DOCUMENTED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "github_rest_outcome_reads.json")
_ROUTES = (("get_branch", r"/repos/[^/]+/[^/]+/branches/[^/?]+"), ("list_commits", r"/repos/[^/]+/[^/]+/commits"),
           ("get_pull", r"/repos/[^/]+/[^/]+/pulls/\d+"), ("compare", r"/repos/[^/]+/[^/]+/compare/[^/?]+"))


def _field(thing, dotted: str):
    """The value at `dotted` ("parents[].sha": each parent's), or KeyError."""
    head, _, rest = dotted.partition(".")
    if head.endswith("[]"):
        return [_field(item, rest) for item in thing[head[:-2]]]
    value = thing[head]
    return _field(value, rest) if rest else value


class Documented(Across):
    """The stand-in holds to GitHub's published description, as recorded in
    tests/fixtures/github_rest_outcome_reads.json: every refusal it makes on
    a documented route is one the description lists for that route, and every
    answer carries the fields the description requires and `discover` reads."""

    def setUp(self):
        super().setUp()
        with open(DOCUMENTED, encoding="utf-8") as handle:
            self.spec = json.load(handle)["endpoints"]

    def endpoint(self, path: str) -> str:
        bare = urlsplit(path).path
        return next((name for name, pattern in _ROUTES if re.fullmatch(pattern, bare)), "")

    def test_every_refusal_on_a_documented_route_is_one_github_documents(self):
        del self.repos["web"]["pulls"][20]
        self.discover(listed=[*self.listed, {"name": "gone", "default_branch": "main"}, {"name": "app", "default_branch": "trunk"}])
        for path in (f"repos/{ORG}/web/commits?since=yesterday", f"repos/{ORG}/web/compare/{'0' * 40}...{self.web_shas['banner']}"):
            with self.assertRaises(github.GitHubError):
                self.fake.gh.get(path)
        refused = [(verb, path, status) for verb, path, status in self.fake.statuses if status >= 400]
        self.assertGreaterEqual({status for _, _, status in refused}, {404, 422})
        for verb, path, status in refused:
            name = self.endpoint(path)
            if verb == "GET" and name:
                self.assertIn(status, self.spec[name]["errors"], f"{path} answered {status}")

    def test_every_answer_carries_the_fields_github_requires(self):
        gh, web = self.fake.gh, self.web_shas
        answers = {"get_branch": [gh.get(f"repos/{ORG}/web/branches/main")],
                   "list_commits": gh.get(f"repos/{ORG}/web/commits", sha="main"),
                   "get_pull": [gh.get(f"repos/{ORG}/web/pulls/20")]}
        for name, items in answers.items():
            self.assertTrue(items, name)
            for item in items:
                for dotted in self.spec[name]["required"]:
                    _field(item, dotted)  # KeyError when a required field is missing
        self.assertTrue(all(p["url"].endswith(p["sha"]) for c in answers["list_commits"] for p in c["parents"]))
        self.assertEqual(answers["get_pull"][0]["base"]["ref"], "main")
        diff, _cut = gh.text(f"repos/{ORG}/web/compare/{web['first']}...{web['banner']}", self.spec["compare"]["media_type"], 100000)
        self.assertTrue(diff.startswith("diff --git a/banner.js b/banner.js"))


class ByHome(Across):
    """The command's own discovery (scripts/outcome_queue.py `_discover`) asks each repository where it lives (agentlib/homes.py
    `by_home`, tests/test_client_makers.py): one that moved to the lab forge has only a copy on GitHub, which could be old, so
    nothing of it is read there. With no account broker to ask the forge through, as in a hand run, it is named unread."""

    def run_discover(self, **homes_of):
        import outcome_queue
        from agentlib import config, runtime
        import test_plane as plane
        from test_repos_unread import registry

        # GitHub's list of the organisation's repositories (GET /orgs/{org}/repos) is not one of the four reads the stand-in
        # serves: the client is handed the list, and every read of a repository's own goes to the stand-in.
        self.fake.gh.org_repos = lambda org: [{**row, "id": n, "private": True, "visibility": "private"} for n, row in enumerate(self.listed, 70)]
        with mock.patch.object(config, "load", plane.cfg), mock.patch.object(runtime, "github_from_env", lambda _name: self.fake.gh), \
                mock.patch.dict(os.environ, {"AGENT_BROKER_URL": ""}), contextlib.redirect_stdout(io.StringIO()):
            return outcome_queue._discover({"org": ORG, "cases": []}, NOW, outcomequeue.DAYS, registry=registry(**homes_of))

    def test_a_repository_on_the_forge_is_never_read_from_its_github_copy(self):
        prepared = self.run_discover(app=("github", 70, "private"), web=("forge", 71, "private"))
        self.assertEqual([c["id"] for c in prepared["candidates"] if c["repo"] == "web"], [])
        self.assertEqual([r["repo"] for r in prepared["unread"]], ["web"])
        self.assertIn("account broker", prepared["unread"][0]["error"])
        self.assertEqual([p for p in self.fake.asked if p.startswith(f"/repos/{ORG}/web/")], [])
        self.assertIn("app#10", [c["id"] for c in prepared["candidates"]])

    def test_while_nothing_moved_every_repository_is_read_from_github(self):
        prepared = self.run_discover(app=("github", 70, "private"), web=("github", 71, "private"))
        self.assertEqual(sorted(c["id"] for c in prepared["candidates"]), ["app#10", "app#11", "web#20"])
        self.assertEqual(prepared["unread"], [])


if __name__ == "__main__":
    unittest.main()
