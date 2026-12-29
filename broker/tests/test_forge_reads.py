"""The tick's reads of the lab forge (broker/forgereads.py, POST
/v1/forge/read; docs/security.md, "What else the broker does with that
account"): who may ask, what may be asked, and what the forge is sent.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import base64
import http.server
import json
import os
import sys
import threading
import types
import unittest
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import forgereads  # noqa: E402
import shiftcontroller  # noqa: E402
import test_forge_identity  # noqa: E402
import test_forge_tokens  # noqa: E402
import test_ledger_relay  # noqa: E402
from test_broker import REPO, claims, sign, tick_claims  # noqa: E402
from test_cache import cache_claims, work_claims  # noqa: E402

NOT_THERE = b'{"message": "The target couldn\'t be found.", "url": "http://localhost:3000/api/swagger"}'
NO_TREE = b'{"message": "sha not found [' + b"a" * 40 + b']", "url": "http://localhost:3000/api/swagger"}'
OWNER = REPO.split("/", 1)[0]
A, B = "a" * 40, "b" * 40
HOME, WORK = f"repos/{OWNER}/app", f"repos/{OWNER}-work/app"


def setUpModule():
    test_forge_tokens.setUpModule()


class Reads(test_forge_tokens.ForgeCase):
    def setUp(self):
        super().setUp()
        self.calls, self.said = [], (200, "3", b'[{"number": 1, "title": "a company\'s words"}]')
        self.reader = (200, "", b'{"login": "ghost-reviewer"}')
        self.homes = {f"{OWNER}/app": "forge", f"{OWNER}/web": "github"}
        self.broker.homes = types.SimpleNamespace(home_of=lambda _business, repository, _now: self.homes.get(repository.lower()))
        whole = self.tokens.read

        def fetch(url, headers, timeout=0):
            if url.endswith("/api/v1/user"):
                return self.reader
            self.calls.append((url, headers))
            if isinstance(self.said, Exception):
                raise self.said
            return self.said
        self.tokens.read = lambda business, asked, **more: whole(business, asked, http=fetch, **more)

    def test_only_a_repository_that_lives_there(self):
        self.tokens.home_of = lambda _business, repository: {"example-org/app": "forge"}.get(repository)
        self.assertEqual(self.ask("repos/example-org/app/pulls")[0], 200)
        self.calls.clear()
        self.assertEqual((self.ask("repos/example-org/other/pulls")[0], self.calls), (403, []))

    def post(self, document, token=None, method="POST"):
        body = document if isinstance(document, bytes) else json.dumps(document).encode()
        return self.broker.handle(method, forgereads.READ_ROUTE, {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.61", body)

    def ask(self, path, /, **params):
        return self.post({"schema": 1, "path": path, "params": params})

    def test_the_ticks_job_reads_as_the_ghosts_reviewer(self):
        status, raw = self.ask(f"{HOME}/pulls", state="open", limit=50, page=1)
        self.assertEqual((status, json.loads(raw)), (200, {"schema": 1, "status": 200, "total": "3", "answer": [{"number": 1, "title": "a company's words"}]}))
        [(url, headers)] = self.calls
        self.assertEqual(url, f"{test_forge_tokens.FORGE}/api/v1/{HOME}/pulls?state=open&limit=50&page=1")
        self.assertEqual(headers["Sudo"], "ghost-reviewer", "never as the engine's account, which is an admin")
        self.assertEqual(headers["Authorization"], "Basic " + base64.b64encode(f"forge-engine:{test_forge_tokens.PASSWORD}".encode()).decode())
        logged = json.dumps([line for line in self.lines if line.get("event") == "forge_read"])
        self.assertIn('"read": "pulls"', logged)
        for never in ("a company's words", test_forge_tokens.PASSWORD, "state=open"):
            self.assertNotIn(never, logged)

    def test_no_other_identity_reaches_it(self):
        ledgers = test_ledger_relay.LedgersJob.ledgers_claims(test_ledger_relay.LedgersJob)
        others = {"an account's job": claims(), "work.yml in agents": work_claims(), "cache.yml": cache_claims(), "a ledgers job": ledgers,
                  "the tick without its environment": tick_claims(environment=None), "an account's environment": tick_claims(environment="agent-account-1"),
                  "a pull request": tick_claims(event_name="pull_request"), "a hosted runner": tick_claims(runner_environment="github-hosted"),
                  "another branch": tick_claims(ref="refs/heads/other"), "another repository": tick_claims(repository_id="999", repository=f"{OWNER}/other")}
        for why, them in others.items():
            self.assertEqual(self.post({"schema": 1, "path": HOME}, sign(them))[0], 403, why)
        for bearer in ({}, {"authorization": "Bearer x"}, {"authorization": "Basic eDp4"}):
            self.assertEqual(self.broker.handle("POST", forgereads.READ_ROUTE, bearer, "x", b"{}")[0], 403)
        token, self.said = sign(tick_claims()), (200, "", b'{"full_name": "x"}')
        self.assertEqual([self.post({"schema": 1, "path": HOME}, token)[0] for _ in range(2)], [200, 403], "a token is used once")
        self.assertEqual(self.post({"schema": 1, "path": HOME}, method="GET")[0], 405)
        self.assertEqual(len(self.calls), 1)
        for wider in (broker.SESSIONS_ROUTES, broker.LEDGER_READ_ROUTES, (broker.PLANE_ITEM_ROUTE, broker.IMPROVING_READ_ROUTE), shiftcontroller.SHADOW_ROUTES):
            self.assertNotIn(forgereads.READ_ROUTE, wider)

    def test_what_may_be_read(self):
        for path, params in ((HOME, {}), (WORK, {}), (HOME.upper().replace("REPOS", "repos"), {}), (f"{HOME}/branches/agent%2Fissue-4", {}), (f"{WORK}/git/commits/{A}", {}),
                             (f"{HOME}/commits", {"path": "src/a b.py", "limit": 50, "page": 1, "stat": "false", "files": "false", "verification": "false"}),
                             (f"{HOME}/git/trees/{A}", {"recursive": "true", "per_page": 1000, "page": 2}), (f"{HOME}/contents/src/a%20b.py", {"ref": A}),
                             (f"{HOME}/git/blobs/{A}", {}), (f"{HOME}/compare/{A}...{B}", {}), (f"{HOME}/compare/{A}...{OWNER}-work:{B}", {}),
                             (f"{HOME}/pulls", {"state": "all", "sort": "oldest", "limit": 50, "page": 100}), (f"{HOME}/pulls/12", {}),
                             (f"{HOME}/pulls/12/files", {"limit": 50, "page": 1}), (f"{HOME}/pulls/12/commits", {"verification": "false", "files": "false"}),
                             (f"{HOME}/issues", {"state": "all", "type": "issues", "labels": "agent-ready,not planned", "since": "2026-12-22T07:00:00Z", "sort": "recentupdate", "limit": 50, "page": 1}),
                             (f"{HOME}/issues/12", {}), (f"{HOME}/issues/12/comments", {}), (f"{HOME}/issues/12/timeline", {}), (f"{HOME}/issues/comments", {"since": "2026-12-22T07:00:00Z"}),
                             (f"{HOME}/labels", {"limit": 50, "page": 1}), (f"{HOME}/milestones", {"state": "open", "limit": 50, "page": 1}),
                             (f"{HOME}/commits/{A}/statuses", {"sort": "oldest", "limit": 50, "page": 1}), (f"{HOME}/actions/runs/12", {}), (f"{HOME}/actions/tasks", {"limit": 50, "page": 1}),
                             (f"{HOME}/actions/runs", {"head_sha": A, "event": "push", "status": "failure", "workflow_id": "ci.yml", "ref": "refs/heads/agent/issue-4", "limit": 50, "page": 1})):
            one = {"id": 1, "title": "x", "full_name": "x", "name": "x", "sha": A, "tree": [], "path": "x", "commits": [], "workflow_runs": [], "number": 1, "filename": "x", "status": "x"}
            lists = path.endswith(("/commits", "/pulls", "/files", "/issues", "/comments", "/timeline", "/labels", "/milestones", "/statuses"))
            self.said = (200, "1", json.dumps([one] if lists else one).encode())
            self.assertEqual(self.ask(path, **params)[0], 200, (path, params))
            self.said = (200, "1", json.dumps(one if lists else [one] if "/contents/" not in path else [[one]]).encode())
            self.assertEqual(self.ask(path, **params)[0], 503, (path, params))

    def test_all_the_planners_reader_asks(self):
        """Every read its proofs made of a real Forgejo (tests/forge_*proof.py): on the list, and the answer goes through whole."""
        here, seen = os.path.dirname(os.path.abspath(__file__)), set()
        for name in ("forge-15.0.13", "forge-tickets-15.0.13", "forge-checks-15.0.13"):
            with open(os.path.join(here, "..", "..", "tests", "fixtures", f"{name}.json"), encoding="utf-8") as handle:
                asks = json.load(handle)["asks"]
            for ask, answers in asks.items():
                path, _, query = ask.partition("?")
                read = forgereads.parse({"schema": 1, "path": path, "params": dict(urllib.parse.parse_qsl(query))}, "acme")
                self.assertIsNotNone(read, ask)
                seen.add(read.kind)
                for status, total, answer in answers:
                    self.assertIn(status, read.answers, ask)
                    said = forgereads.answer(read.kind, status, total or "", json.dumps(answer).encode())
                    self.assertIsNotNone(said, ask)
                    self.assertEqual(json.loads(said)["answer"], None if status != 200 else [] if answer is None else answer)
        self.assertEqual(seen, {kind for kind, _shape, _params in forgereads.READS} - {"pull_files", "pull_commits"}, "two nothing asks")

    def test_a_list_with_nothing_in_it_is_the_forge_s_null(self):
        """A ticket nothing happened to has a timeline of `null`, with a total of 0. Without the total, or for one thing, it is no answer."""
        self.assertEqual(json.loads(forgereads.answer("timeline", 200, "0", b"null")), {"schema": 1, "status": 200, "total": "0", "answer": []})
        for kind, total in (("timeline", ""), ("timeline", "3"), ("issue", "0"), ("pull", "")):
            self.assertIsNone(forgereads.answer(kind, 200, total, b"null"), (kind, total))

    def test_nothing_else(self):
        for path in ("", "repos", f"repos/{OWNER}", "version", "admin/users", "users/ghost-reviewer/tokens", f"orgs/{OWNER}/repos", "repos/other/app", f"repos/{OWNER}-workx/app",
                     f"repos/{OWNER}/..", f"{HOME}/", f"{HOME}/hooks", f"{HOME}/keys", f"{HOME}/actions/secrets", f"{HOME}/actions/variables", f"{HOME}/actions/runners", f"{HOME}/actions/runs/0", f"{HOME}/actions/workflows/ci.yml/dispatches", f"{HOME}/commits/main/statuses", f"{HOME}/branches", f"{HOME}/branch_protections", f"{HOME}/pulls/0",
                     f"{HOME}/pulls/12/merge", f"{HOME}/pulls/12/reviews", f"{HOME}/pulls/12.diff", f"{HOME}/git/commits/main", f"{HOME}/git/trees/main", f"{HOME}/compare/main...{A}",
                     f"{HOME}/compare/{A}...other:{B}", f"{HOME}/contents", f"{HOME}/contents/..", f"{HOME}/contents/../hooks", f"{HOME}/contents/%2E%2E/hooks", f"{HOME}/contents/a%2F..%2F..%2Fhooks",
                     f"{HOME}/contents/a//b", f"{HOME}/contents/a%5Cb", f"{HOME}/contents/a%0Ab", f"{HOME}/branches/..", f"{HOME}/branches/%2E%2E%2Fhooks", f"{HOME}/branches/main?token=1", f"{HOME}?a=b",
                     f"{HOME}#x", f"/{HOME}", f"{HOME}/pulls/12\n", f"http://elsewhere/{HOME}", f"repos/{OWNER}%2Fapp/app", f"{HOME}/issues/0", f"{HOME}/issues/12/assets", f"{HOME}/issues/12/labels", f"{HOME}/issues/comments/3",
                     f"{HOME}/issues/12/comments/", f"{HOME}/issues/12/subscriptions", f"{HOME}/labels/3", 12, None):
            self.assertEqual(self.ask(path)[0], 400, path)
        for path, params in ((HOME, {"sudo": "forge-engine"}), (f"{HOME}/pulls", {"token": "x"}), (f"{HOME}/pulls", {"state": "open&sudo=x"}), (f"{HOME}/pulls", {"limit": True}), (f"{HOME}/pulls", {"page": 0}),
                             (f"{HOME}/pulls", {"page": [1]}), (f"{HOME}/contents/x", {"ref": "main"}), (f"{HOME}/pulls/12", {"page": 1}), (f"{HOME}/commits", {"path": "\ud800"}),
                             (f"{HOME}/issues", {"since": "yesterday"}), (f"{HOME}/issues", {"created_by": "x"}), (f"{HOME}/issues/12/comments", {"limit": 5}), (f"{HOME}/labels", {"q": "x"})):
            self.assertEqual(self.ask(path, **params)[0], 400, (path, params))
        for bad in (b"", b"[]", b"{", {"path": HOME}, {"schema": 2, "path": HOME}, {"schema": True, "path": HOME}, {"schema": 1.0, "path": HOME}, {"schema": 1, "path": HOME, "method": "DELETE"}, {"schema": 1, "path": HOME, "params": []}):
            self.assertEqual(self.post(bad)[0], 400, bad)
        self.assertEqual(self.calls, [])

    def test_what_the_forge_said_is_passed_on_and_its_trouble_is_not_an_answer(self):
        self.said = (404, "", NOT_THERE)
        status, raw = self.ask(f"{HOME}/pulls/9")
        self.assertEqual((status, json.loads(raw)), (200, {"schema": 1, "status": 404, "total": "", "answer": None}))
        for other in (b"", b"<html>404</html>", b"{}", b'{"message": "no", "url": 1}', b"[]"):
            self.said, kept = (404, "", other), self.said
            self.assertEqual(self.ask(f"{HOME}/pulls/9")[0], 503, "not the forge's own words")
            self.said = kept
        for nobody in ((404, "", b""), (200, "", b'{"login": "forge-engine"}'), (200, "", b"[]")):
            self.reader, kept = nobody, self.reader
            self.assertEqual(self.ask(f"{HOME}/pulls/9")[0], 503, "the forge does not know who asks: nothing is said of the pull request")
            self.reader = kept
        for words in (NOT_THERE, NO_TREE.replace(A.encode(), B.encode())):
            self.said = (400, "", words)
            self.assertEqual(self.ask(f"{HOME}/git/trees/{A}")[0], 503, "a bad request for another reason")
        self.said = (400, "", NO_TREE)
        self.assertEqual(self.ask(f"{HOME}/pulls")[0], 503, "a bad request is no answer, but of a tree that isn't there")
        self.assertEqual(json.loads(self.ask(f"{HOME}/git/trees/{A}")[1])["status"], 400)
        self.said = (200, '3","x":"', b"[]")
        self.assertEqual(json.loads(self.ask(f"{HOME}/pulls")[1])["total"], "")
        for said in (OSError("away"), (401, "", b""), (403, "", b""), (302, "", b""), (408, "", b""), (429, "", b""), (204, "", b""), (500, "", b""), (502, "", b"<html>"), (200, "", b"<html>"), (200, "", b'{"cut'), (200, "", b"null"), (200, "", b"{}"), (200, "", b'{"message": "no", "url": "x"}'), (200, "", b"[]"), (200, "", b"NaN"), (200, "", b'[Infinity]'), (200, "", '{"a": 1}'.encode("utf-16")), (200, "", b'"\xff"'), (200, "", b"0" * (forgereads.MAX_READ_ANSWER + 1))):
            self.said = said
            self.assertEqual(self.ask(HOME)[0], 503, str(said)[:60])

    def given(self, *repos, kinds=("forge_read",), **scope):
        """The pass of a work run on the forge for these repositories."""
        self.there = getattr(self, "there", None) or test_forge_identity.moved_in(self, REPO)
        self.broker.sessions = mock.Mock(url="http://sessions.example:8091")
        body = {"schema": 1, "kinds": list(kinds), "scope": {"repos": list(repos), "issue": None, "pull": None, "subject": None, **scope}}
        status, raw = self.broker.handle("POST", broker.LEDGER_PASS_ROUTE, {"authorization": f"Bearer {self.there()}"}, "192.0.2.61", json.dumps(body).encode())
        self.assertEqual(status, 200, raw)
        return (raw if isinstance(raw, dict) else json.loads(raw))["pass"]

    def why(self) -> str:
        return [line for line in self.lines if line.get("event") == "forge_read"][-1]["reason"]

    def test_a_run_reads_with_its_pass_what_the_pass_names(self):
        value = self.given("app", issue=7)
        for path in (f"{HOME}/pulls", f"{WORK}/pulls", f"{HOME}/issues/9", f"{HOME}/issues/7"):
            self.said = (200, "1", json.dumps({"id": 1, "number": 9} if "/issues/" in path else [{"number": 1}]).encode())
            for _again in range(2):
                self.assertEqual(self.post({"schema": 1, "path": path, "params": {}}, value)[0], 200, path)
        self.assertEqual(self.calls[-1][1]["Sudo"], "ghost-reviewer")
        self.calls.clear()
        for path in (f"repos/{OWNER}/web/pulls", f"repos/{OWNER}-work/web/pulls", f"repos/{OWNER}/app-2/pulls"):
            self.assertEqual((self.post({"schema": 1, "path": path, "params": {}}, value)[0], self.why()), (403, "not_its_repository"), path)
        self.assertEqual(self.post({"schema": 1, "path": "repos/another/app/pulls", "params": {}}, value)[0], 400)
        self.assertEqual(self.calls, [], "the forge was asked nothing")
        self.assertEqual((self.post({"schema": 1, "path": f"{HOME}/pulls", "params": {}}, self.given("app", kinds=("forge_issue", "forge_log"), issue=7))[0], self.why()), (403, "not_its_kind"))
        self.assertEqual((self.post({"schema": 1, "path": f"{HOME}/pulls", "params": {}}, "A" * 43)[0], self.why()), (403, "unknown_pass"))
        self.assertNotIn(value, json.dumps(self.lines))

    def test_a_pass_reads_nothing_of_a_repository_whose_home_is_github(self):
        """The forge has a mirror of it, and GitHub is what its run reads."""
        for repo, homes in (("web", self.broker.homes), ("not-known", self.broker.homes), ("app", None)):
            with mock.patch.object(self.broker, "homes", homes):
                value = self.given(repo, issue=7)
                self.assertEqual((self.post({"schema": 1, "path": f"repos/{OWNER}/{repo}/pulls", "params": {}}, value)[0], self.why()), (403, "not_moved"), repo)
        self.assertEqual(self.calls, [])

    def test_each_kind_reads_what_a_github_token_of_its_right_does(self):
        asks = {"tickets": "/issues/7", "tickets ": "/issues", "pulls": "/pulls/12", "pulls ": "/pulls", "code": f"/git/commits/{A}", "code ": f"/compare/{A}...{B}",
                "checks": f"/commits/{A}/statuses", "checks ": "/actions/tasks", "checks  ": "/actions/runs/12"}
        one = {"id": 1, "number": 1, "sha": A, "commits": [], "workflow_runs": [], "status": "x"}
        for kinds, may in {("forge_read",): {"tickets", "pulls", "code", "checks"}, ("forge_tickets",): {"tickets"}, ("forge_pulls",): {"pulls"}, ("forge_code",): {"code"},
                           ("forge_tickets", "forge_pulls", "forge_issue"): {"tickets", "pulls"}}.items():
            value = self.given("app", kinds=kinds, issue=7)
            for what, path in asks.items():
                self.said = (200, "1", json.dumps([one] if path in ("/issues", "/pulls") or path.endswith("/statuses") else one).encode())
                status = self.post({"schema": 1, "path": f"{HOME}{path}", "params": {}}, value)[0]
                self.assertEqual((status, self.why() if status == 403 else ""), (200, "") if what.strip() in may else (403, "not_its_kind"), (kinds, path))
        every = set.union(*(set(reads) for kind, reads in forgereads.PASS_KINDS.items() if kind != "forge_read"))
        self.assertEqual({kind for kind, _shape, _allowed in forgereads.READS} - every, {"statuses", "runs", "run", "tasks"}, "GitHub's checks, statuses and actions rights: with `forge_read` alone")

    def test_off_without_the_forge(self):
        self.broker.egress.forge = None
        self.assertEqual(self.ask(HOME)[0], 404)
        self.assertEqual(self.broker.body_limit("POST", forgereads.READ_ROUTE), forgereads.MAX_READ_BODY)


class Fetch(unittest.TestCase):
    """The one GET itself, against a server that misbehaves."""

    def setUp(self):
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                test.asked.append((self.path, self.headers.get("Sudo")))
                self.wfile.write(test.raw)
                self.close_connection = True

            def log_message(self, *_args):
                pass
        self.asked = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/api/v1/x"

    def fetch(self, raw):
        self.raw = raw
        return forgereads.fetch(self.url, {"Sudo": "ghost-reviewer"}, timeout=5)

    def test_an_answer_and_a_refusal(self):
        self.assertEqual(self.fetch(b"HTTP/1.1 200 OK\r\nX-Total-Count: 2\r\nContent-Length: 2\r\n\r\n[]"), (200, "2", b"[]"))
        self.assertEqual(self.fetch(b"HTTP/1.1 404 No\r\nContent-Length: 2\r\n\r\n{}"), (404, "", b"{}"))

    def test_a_redirect_is_not_followed(self):
        where = self.url.replace("/x", "/elsewhere").encode()
        self.assertEqual(self.fetch(b"HTTP/1.1 302 Found\r\nLocation: " + where + b"\r\nContent-Length: 0\r\n\r\n")[0], 302)
        self.assertEqual(self.asked, [("/api/v1/x", "ghost-reviewer")])

    def test_an_answer_cut_short_is_none(self):
        for raw in (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nff\r\n[1,", b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n", b"nonsense\r\n\r\n", b"",
                    b"HTTP/1.1 200 OK\r\nContent-Length: 90\r\n\r\n[]", b"HTTP/1.1 404 No\r\nContent-Length: 900\r\n\r\n" + NOT_THERE,
                    b"HTTP/1.1 404 No\r\nContent-Length: 70000\r\n\r\n" + b"x" * 70000):
            with self.assertRaises(OSError, msg=raw):
                self.fetch(raw)


if __name__ == "__main__":
    unittest.main()
