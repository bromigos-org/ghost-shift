"""No call to GitHub about a repository that moved to the lab forge
(agentlib/moved.py), whoever asks and in whatever form, against a local
server that counts what it is asked."""

import http.server
import json
import os
import re
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import github, moved  # noqa: E402


def of(projects: str | None, business: str = "org: acme\ncontrol_repo: agents\n") -> moved.Moved:
    with tempfile.TemporaryDirectory() as where:
        for name, text in (("business.yml", business), ("projects.yml", projects)):
            if text is not None:
                with open(os.path.join(where, name), "w", encoding="utf-8") as handle:
                    handle.write(text)
        return moved.Moved(where)


MIXED = "projects:\n  agents:\n    home: github\n  app:\n    home: forge\n  web:\n    home: github\n"


class Stays(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.asked, cls.issues = [], {}
        asked = cls.asked

        class Handler(http.server.BaseHTTPRequestHandler):
            def _any(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                asked.append(f"{self.command} {self.path}")
                note = re.fullmatch(r"/repos/acme/agents/issues/comments/([0-9]+)", self.path)
                one = re.fullmatch(r"/repos/acme/agents/issues/([0-9]+)", self.path)
                labels, who = cls.issues.get(int(one.group(1)), []) if one else [], github.ACTIONS_BOT
                if isinstance(labels, tuple):
                    labels, who = labels
                said = {"number": int(one.group(1)), "user": {"login": who}, "labels": [{"name": name} for name in labels or []] if isinstance(labels, list) or labels is None else [],
                        **({"pull_request": {}} if labels is None else {})} if one else {}
                if note:
                    said = {"id": int(note.group(1)), "issue_url": f"https://api.github.com/repos/acme/agents/issues/{int(note.group(1)) % 100}"}
                if self.path.startswith("/repos/acme/agents/issues?") and any(isinstance(row, tuple) for row in cls.issues.values()):
                    said = [{"number": number, "user": {"login": row[1]}, "labels": [{"name": name} for name in row[0]]} for number, row in cls.issues.items() if isinstance(row, tuple)]
                body = json.dumps(said or ([{"number": 1}] if "/issues" in self.path else {})).encode()
                self.send_response(labels if isinstance(labels, int) else 200)
                self.send_header("Content-Length", str(len(body)))
                if self.path.startswith("/repos/acme/web/issues"):
                    self.send_header("Link", f'<http://127.0.0.1:{self.server.server_port}/repositories/7/issues?page=2>; rel="next"')
                self.end_headers()
                self.wfile.write(body)
            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _any

            def log_message(self, *_args):
                pass
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.asked.clear()
        self.addCleanup(self.issues.clear)
        self.addCleanup(setattr, github.GitHub, "moved", github.GitHub.moved)
        github.GitHub.moved = of(MIXED)

    def client(self, base: str = "", **more):
        return github.GitHub("no-token", api=f"http://127.0.0.1:{self.server.server_port}{base}", **more)

    def test_nothing_about_a_moved_repository_is_sent(self):
        for base in ("", "/api/v3"):
            gh = self.client(base)
            for ask in (lambda: gh.get("repos/acme/app/pulls/3"), lambda: gh.get("/repos/ACME/App"), lambda: gh.get("repos/acme%2Fapp/issues"),
                        lambda: gh.get("repos//acme/app/issues"), lambda: gh.get("repos/acme/%61pp/issues"), lambda: gh.get("repos/acme/web/../app/issues"),
                        lambda: gh.get("Repos/acme/app/issues"), lambda: gh._open("GET", f"{gh.api}/repos/acme/app/issues"),
                        lambda: gh.paginate("repos/acme/app/issues"), lambda: gh.text("repos/acme/app/pulls/3", "application/vnd.github.diff", 9),
                        lambda: gh.comment("acme", "app", 3, "x"), lambda: gh.merge("acme", "app", 3, "a" * 40, "squash"),
                        lambda: gh.job_log_tail("acme", "app", 3, 9), lambda: gh.issue_edits("acme", "app", 3),
                        lambda: gh.request("POST", "graphql", body={"query": 'query{repository(owner: "acme", name: "app"){id}}'}),
                        lambda: gh.request("POST", "graphql", body={"query": "query($owner:String!,$n0:String!,$n1:String!){a:repository(owner:$owner,name:$n0){id} b:repository(owner:$owner,name:$n1){id}}", "variables": {"owner": "acme", "n0": "web", "n1": "app"}}),
                        lambda: gh.request("POST", "graphql", body={"query": "query($o:String!,$r:String!){repository(owner:$o, name:$r){id}}", "variables": {"o": "acme", "r": "app"}}),
                        lambda: gh.request("POST", "graphql", body={"query": "query($r:String!){repository(name:$r, owner:\"acme\"){id}}", "variables": {}}),
                        lambda: gh.request("POST", "graphql", body={"query": "mutation{closeIssue(input:{issueId:\"x\"}){clientMutationId}}"}),
                        lambda: gh.get("search/code", q="org:acme repo:acme/app x"), lambda: gh.get("search/issues", q='repo:"ACME/app" is:open'),
                        lambda: gh.request("PATCH", "repositories/7/issues/3", body={})):
                with self.assertRaises(github.GitHubError) as refused:
                    ask()
                self.assertEqual(refused.exception.status, 0)
                self.assertIn("not asked", refused.exception.message)
        self.assertEqual(self.asked, [])

    def test_whether_a_ledger_line_was_edited_is_the_one_read_by_id_that_is_asked(self):
        """The two approvals need it (approvals.py), and an id doesn't say whose comment it is."""
        for base in ("", "/api/v3"):
            self.asked.clear()
            gh = self.client(base)
            with self.assertRaises(github.GitHubError) as said:
                gh.edited_comments(["IC_1"])
            self.assertNotIn("not asked", said.exception.message)
            self.assertEqual(len(self.asked), 1)
            for path, query in (("graphql", github._EDITED.replace("lastEditedAt", "lastEditedAt body")), ("graphql", github._EDITED + " "), ("graphql", github._EDITED + "#"),
                                ("graphql", github._EDITED + " mutation{closeIssue(input:{issueId:\"x\"}){clientMutationId}}"), ("graphql", "query($ids:[ID!]!){nodes(ids:$ids){id}}"),
                                ("repos/acme/app/issues", github._EDITED)):
                with self.assertRaises(github.GitHubError) as refused:
                    gh.request("POST", path, body={"query": query, "variables": {"ids": ["IC_1"]}})
                self.assertIn("not asked", refused.exception.message, (path, query))
            self.assertEqual(len(self.asked), 1)

    def test_the_others_are_asked_as_before(self):
        gh = self.client()
        gh.get("repos/acme/web/pulls/3")
        gh.get("repos/actions/checkout/releases")
        gh.get("orgs/acme/repos")
        self.assertEqual(len(gh.paginate("repos/acme/web/issues", max_pages=2)), 2, "the next page comes by the repository's number")
        gh.request("POST", "graphql", body={"query": "query($o:String!,$r:String!,$name:String!){repository(owner:$o,name:$r){label(name:$name){id}}}",
                                            "variables": {"o": "acme", "r": "web", "name": "app"}})
        gh.get("search/issues", q="org:acme is:pr is:open")
        gh.get("search/code", q="repo:acme/web x")
        self.assertEqual(len(self.asked), 8)

    def test_one_nobody_knows_the_home_of_is_not_asked_either(self):
        gh = self.client()
        with self.assertRaisesRegex(github.GitHubError, "does not list it"):
            gh.get("repos/acme/renamed/issues")
        github.GitHub.moved = of("projects:\n  app:\n    hme: forge\n")
        for repo in ("app", "web"):
            with self.assertRaisesRegex(github.GitHubError, "can't be read"):
                gh.get(f"repos/acme/{repo}/issues")
        gh.get("repos/acme/agents/issues")
        self.assertEqual(len(self.asked), 1, "where the run says what went wrong")
        github.GitHub.moved = of(MIXED, business=None)
        with self.assertRaises(github.GitHubError):
            gh.get("repos/acme/app/issues")

    def test_where_nothing_moved_nothing_is_refused(self):
        gh = self.client()
        for projects in (None, "projects:\n  app:\n    home: github\n"):
            github.GitHub.moved = of(projects)
            gh.get("repos/acme/app/issues")
            gh.get("repos/acme/unlisted/issues")
        self.assertEqual(len(self.asked), 4)

    def test_nothing_is_pushed_to_its_copy(self):
        here = of(MIXED)
        for url in ("https://github.com/acme/app.git", "https://github.com/Acme/APP", "ssh://git@github.com/acme/app.git", "git@github.com:acme/app.git"):
            self.assertTrue(here.pushed(url), url)
        for url in ("https://github.com/acme/web.git", "https://github.com/other/app.git", "file:///tmp/x/remote.git", "/tmp/app.git"):
            self.assertEqual(here.pushed(url), "", url)
        self.assertEqual(of(None).pushed("https://github.com/acme/app.git"), "")

    def test_what_stayed_behind_is_read_by_one_who_says_so_and_never_written(self):
        gh = self.client(leftovers=True)
        gh.get("repos/acme/app/issues")
        self.assertEqual(len(self.asked), 1)
        with self.assertRaises(github.GitHubError):
            gh.comment("acme", "app", 3, "x")
        # Who wrote a ticket and who edited it, word for word; tests/test_reopen.py (`Behind`) reads whole tickets so.
        ask = lambda client, query: client.request("POST", "graphql", body={"query": query, "variables": {"owner": "acme", "name": "app", "number": 1}})  # noqa: E731
        for query in (github._TICKET_EDITS, github._TICKET_TRUST):
            ask(gh, query)
            for client, other in ((self.client(), query), (gh, query + " "), (gh, query.replace("login", "login id", 1)), (gh, query + " mutation{closeIssue(input:{issueId:\"x\"}){clientMutationId}}")):
                with self.assertRaisesRegex(github.GitHubError, "not asked"):
                    ask(client, other)
        with self.assertRaisesRegex(github.GitHubError, "not asked"):
            ask(gh, "mutation{closeIssue(input:{issueId:\"x\"}){clientMutationId}}")
        with self.assertRaisesRegex(github.GitHubError, "not asked"):
            gh.request("POST", "repos/acme/app/issues", body={"query": github._TICKET_EDITS})
        self.assertEqual(self.asked[1:], ["POST /graphql"] * 2)
        with os.popen(f"grep -rln 'leftovers=True' {ROOT}/scripts") as found:
            users = [os.path.relpath(line.strip(), ROOT) for line in found if not line.strip().endswith((".pyc", "agentlib/moved.py"))]
        # The shift doctor, from its schedule and from a terminal: releases, a search of the whole organisation, reviews from before a move (docs/shift-doctor.md, "What stays on GitHub"). A doctor's first run on the forge: the state its last run at GitHub left.
        # The tick on the forge: the digests of runs that began at GitHub before the switch. And the tickets that are opened again on the forge.
        self.assertEqual(sorted(users), ["scripts/doctor.py", "scripts/plan.py", "scripts/reopen.py", "scripts/schedule.py"], "each one that reads leftovers is named here, with why")

    def split(self, **more):
        """The control repository has moved; the engine still runs on GitHub."""
        github.GitHub.moved = of(MIXED.replace("home: github", "home: forge", 1), "org: acme\ncontrol_repo: agents\nlabels:\n  state: agent-state\n  digest: digest\n")
        return self.client(**more)

    def test_the_engines_runs_and_records_stay_where_it_runs(self):
        gh = self.split()
        self.issues.update({7: ["agent-state"], 8: ["schedule:doctor"], 9: ["agent-ready"], 10: ["digest"], 11: ["desk-call"]})
        said = {}
        for what, ask in {"start a run": lambda: gh.dispatch("acme", "agents", "work.yml", "main", {}), "its runs": lambda: gh.get("repos/acme/agents/actions/runs"),
                          "a job": lambda: gh.get("repos/acme/agents/actions/runs/3/jobs"), "what it said of itself": lambda: gh.paginate("repos/acme/agents/check-runs/4/annotations"), "the ledgers": lambda: gh.get("repos/acme/agents/issues", labels="agent-state", state="all"),
                          "read a ledger": lambda: gh.comments("acme", "agents", 7), "write one": lambda: gh.comment("acme", "agents", 7, "x"),
                          "a digest's list": lambda: gh.get("repos/acme/agents/issues", labels="schedule:doctor"), "a digest": lambda: gh.request("PATCH", "repos/acme/agents/issues/8", body={}),
                          "a new digest": lambda: gh.create_issue("acme", "agents", "t", "b", ["digest", "schedule:x"]), "a call": lambda: gh.comments("acme", "agents", 11),
                          "a line of one": lambda: gh.get("repos/acme/agents/issues/comments/5"), "to change one": lambda: gh.update_comment("acme", "agents", 507, "x"),
                          "by query": lambda: gh.request("POST", "graphql", body={"query": "query($owner:String!,$name:String!,$label:String!){repository(owner:$owner,name:$name){issues(first:100,labels:[$label],states:[OPEN]){nodes{number}}}}", "variables": {"owner": "acme", "name": "agents", "label": "agent-state"}}),
                          "its lines by query": lambda: gh.request("POST", "graphql", body={"query": "query($owner:String!,$n0:String!,$n1:String!){r0:repository(owner:$owner,name:$n0){i7:issueOrPullRequest(number:7){... on Issue{id}}} r1:repository(owner:$owner,name:$n1){pullRequests(first:2){nodes{id}}}}", "variables": {"owner": "acme", "n0": "agents", "n1": "web"}})}.items():
            try:
                ask()
            except github.GitHubError as error:
                said[what] = error.message
        self.assertEqual(said, {})
        self.assertEqual(self.asked.count("GET /repos/acme/agents/issues/7"), 1, "asked once whether it is one")
        self.assertEqual([gh.is_record(number) for number in (7, 9, 7)], [True, False, True])
        self.assertEqual(self.asked.count("GET /repos/acme/agents/issues/7"), 1)

    def test_its_code_and_tickets_are_not_asked_for_there(self):
        gh = self.split()
        self.issues.update({9: ["agent-ready"], 10: None})
        for what, ask in {"a file": lambda: gh.file_text("acme", "agents", "business.yml", "main"), "a pull request": lambda: gh.get("repos/acme/agents/pulls/3"),
                          "a branch": lambda: gh.branch_sha("acme", "agents", "main"), "a check": lambda: gh.get("repos/acme/agents/commits/" + "a" * 40 + "/check-runs"), "one check": lambda: gh.get("repos/acme/agents/check-runs/4"), "a check of ours": lambda: gh.request("POST", "repos/acme/agents/check-runs", body={}),
                          "a merge": lambda: gh.merge("acme", "agents", 3, "a" * 40, "squash"), "a ticket's old copy": lambda: gh.comment("acme", "agents", 9, "x"),
                          "a pull request's comments": lambda: gh.comments("acme", "agents", 10), "all its tickets": lambda: gh.get("repos/acme/agents/issues", state="open"),
                          "by a ticket's label": lambda: gh.get("repos/acme/agents/issues", labels="agent-ready"), "a new ticket": lambda: gh.create_issue("acme", "agents", "t", "b", ["agent-filed"]),
                          "a ticket by query": lambda: gh.issue_edits("acme", "agents", 9), "closed ones by query": lambda: gh.closed_issues("acme", "agents", "2026-12-01T00:00:00Z"),
                          "a label by query": lambda: gh.labelled_issues_graphql("acme", "agents", "agent-ready"),
                          "a file by query": lambda: gh.request("POST", "graphql", body={"query": "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){issue(number:7){id} object(expression:\"main:x\"){id}}}", "variables": {"owner": "acme", "name": "agents"}}),
                          "a ticket's comment": lambda: gh.update_comment("acme", "agents", 509, "x"), "every comment": lambda: gh.request("DELETE", "repos/acme/agents/issues/comments"),
                          "by a node's id": lambda: gh.request("POST", "graphql", body={"query": "query($i:ID!){node(id:$i){id}}", "variables": {"i": "x"}}),
                          "a write after a remark": lambda: gh.request("POST", "graphql", body={"query": "# hello\nmutation{closeIssue(input:{issueId:\"x\"}){clientMutationId}}"}),
                          "a search": lambda: gh.get("search/issues", q="repo:acme/agents is:open")}.items():
            with self.assertRaises(github.GitHubError, msg=what) as refused:
                ask()
            self.assertIn("not asked", refused.exception.message, what)
        self.assertEqual(set(self.asked), {"GET /repos/acme/agents/issues/9", "GET /repos/acme/agents/issues/10", "GET /repos/acme/agents/issues/comments/509"}, "only what each of those is")

    def test_a_records_label_on_a_ticket_makes_it_none(self):
        """Whoever may label could put it there; only a workflow writes as the workflows' own account."""
        self.assertEqual(moved.OURS, github.ACTIONS_BOT)
        gh = self.split()
        self.issues.update({7: (["agent-state"], github.ACTIONS_BOT), 8: (["agent-state"], "blackflame"), 9: (["digest", "agent-ready"], "bromigos-agent[bot]"), 10: (["schedule:x"], "github-actions")})
        for number in (8, 9, 10):
            for ask in (lambda: gh.comments("acme", "agents", number), lambda: gh.get(f"repos/acme/agents/issues/{number}"), lambda: gh.comment("acme", "agents", number, "x"), lambda: gh.update_comment("acme", "agents", 500 + number, "x")):
                with self.assertRaisesRegex(github.GitHubError, "not asked"):
                    ask()
        self.assertEqual([row["number"] for row in gh.issues("acme", "agents", labels="agent-state", state="all")], [7], "nor is it in a list")
        self.assertEqual([row["number"] for row in gh.request("GET", "repos/acme/agents/issues", {"labels": "agent-state"})], [7])
        with mock.patch.object(gh, "_graphql", return_value={"data": {"repository": {"issues": {"nodes": [
                {"number": n, "title": "Runs 2026-12", "state": "OPEN", "author": {"__typename": kind, "login": who}} for n, kind, who in ((7, "Bot", "github-actions"), (8, "User", "blackflame"))]}}}}):
            self.assertEqual([row["number"] for row in gh.labelled_issues_graphql("acme", "agents", "agent-state")], [7])

    def test_on_the_forge_none_of_it_is_github_s(self):
        gh = self.split()
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"}):
            for ask in (lambda: gh.get("repos/acme/agents/actions/runs"), lambda: gh.comment("acme", "agents", 7, "x")):
                with self.assertRaisesRegex(github.GitHubError, "not asked"):
                    ask()
        self.assertEqual(self.asked, [])

    def test_what_one_client_or_another_owner_says_stays_theirs(self):
        gh = self.split()
        github.GitHub.moved.org = "acme"
        self.issues.update({7: 404})
        with self.assertRaisesRegex(github.GitHubError, "this token can see"):
            gh.comment("acme", "agents", 7, "x")
        self.issues.update({7: ["agent-state"]})
        self.client().comment("acme", "agents", 7, "x")
        gh._noted("https://api.github.com/repos/other/agents/issues/9", {"number": 9, "user": {"login": github.ACTIONS_BOT}, "labels": [{"name": "agent-state"}]})
        self.issues.update({9: ["agent-ready"]})
        with self.assertRaises(github.GitHubError):
            gh.comment("acme", "agents", 9, "x")

    def test_an_issue_that_cant_be_read_is_not_written_to(self):
        gh = self.split()
        self.issues.update({7: 500})
        for _again in range(2):
            with self.assertRaises(github.GitHubError):
                gh.comment("acme", "agents", 7, "x")
        self.assertTrue(self.asked and set(self.asked) == {"GET /repos/acme/agents/issues/7"}, self.asked)

    def test_every_query_says_its_repository_where_this_reads_it(self):
        with open(os.path.join(ROOT, "scripts", "agentlib", "github.py"), encoding="utf-8") as handle:
            text = handle.read()
        names = re.findall(r"repository\(\s*owner:\s*(\S+?),\s*name:\s*(\S+?)\)", text)
        self.assertGreater(len(names), 6)
        for owner, name in names:
            self.assertEqual(owner, "$owner")
            self.assertRegex(name.replace("{n}", "0"), r"\A\$(?:name|n0)\Z")
        self.assertEqual(text.count("repository("), len(names), "one is written in a way this test doesn't see")


if __name__ == "__main__":
    unittest.main()
