"""A moved repository's job log through the broker (broker/forgelogs.py, POST
/v1/forge/log): the forge's own reader answers, after the run proves itself,
its workflow may read logs, the repository has moved and is its own
organisation's, a public repository's run asks only about public ones, and
the forge's task list says the task finished. The forge, the reader, the
run's identity (`Broker.prove_run`) and the homes (homes.py) are fakes.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import dataclasses
import json
import os
import sys
import types
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker as broker_mod  # noqa: E402
import forgelogs  # noqa: E402
import runpass  # noqa: E402
import test_forge_tokens  # noqa: E402
import ticks  # noqa: E402

TOKEN = "L" * 48


def setUpModule():
    test_forge_tokens.setUpModule()


class Forge:
    def __init__(self):
        self.private = {"example-org/app": True, "example-org/agents": True, "example-org/site": False}
        self.tasks = [{"id": 300, "status": "failure"}, {"id": 301, "status": "running"}]
        self.repo_tasks = {}         # a repository's own list instead of `tasks` (its working copy's)
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        path = urllib.parse.urlsplit(url).path.split("/api/v1", 1)[1]
        self.calls.append((method, path))
        parts = path.strip("/").split("/")
        if parts[0] != "repos":
            return 404, b"{}"
        repo = "/".join(parts[1:3])
        if len(parts) == 3:
            return (200, json.dumps({"private": self.private[repo]}).encode()) if repo in self.private else (404, b"{}")
        if parts[3:] == ["actions", "tasks"]:
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            limit, page = int(query.get("limit", 50)), int(query.get("page", 1))
            tasks = self.repo_tasks.get(repo, self.tasks)
            return 200, json.dumps({"workflow_runs": tasks[(page - 1) * limit:page * limit], "total_count": len(tasks)}).encode()
        return 404, b"{}"


class Reader:
    def __init__(self):
        self.asks, self.answer = [], (200, {"state": "log", "size": 20, "cut": False, "text": "FAILED test_x\n"})

    def __call__(self, url, token, body, timeout):
        self.asks.append((url, token, json.loads(body)))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Route(test_forge_tokens.ForgeCase):
    def setUp(self):
        super().setUp()
        with open(os.path.join(self.forge_dir, "example", "log_token"), "w", encoding="ascii") as handle:
            handle.write(TOKEN + "\n")
        self.fake, self.reader = Forge(), Reader()
        self.tokens.http = self.fake
        self.broker.forge_logs = forgelogs.ForgeLogs(self.tokens, self.forge_dir, post=self.reader)
        self.homes = {"example-org/app": "forge", "example-org/site": "forge", "example-org/web": "github"}
        self.broker.homes = types.SimpleNamespace(home_of=lambda business, repository, now: self.homes.get(repository.lower()))
        self.proven = {"workflow": "tick.yml", "refuse": None, "place": "github", "visibility": "private"}
        self.broker.prove_writer = self.prove

    def prove(self, token, route, now):
        self.assertEqual(route, "forge_log")
        if self.proven["refuse"] == "unavailable":
            raise broker_mod.Unavailable()
        if self.proven["refuse"]:
            raise broker_mod.Refused(self.proven["refuse"], {})
        return types.SimpleNamespace(business=dataclasses.replace(self.broker.settings.businesses[0], tick=ticks.Switch(self.proven["place"])), place=self.proven["place"], repository="example-org/agents", workflow=self.proven["workflow"],
                                     run_id="4242", run_attempt="1", **({"scope": self.proven["scope"], "spend": None} if "scope" in self.proven else {"spend": f"jti-{token}"}),
                                     claims={"exp": now + 300, "repository_visibility": self.proven["visibility"]})

    def ask(self, token="a.b.c", **changes):
        data = {"repo": "app", "task": 300, "bytes": 8192, **changes}
        return self.broker.handle("POST", forgelogs.LOG_ROUTE, {"authorization": f"Bearer {token}"}, "192.0.2.61", json.dumps(data).encode())

    def test_the_end_of_a_finished_jobs_log_from_the_reader(self):
        status, answer = self.ask()
        self.assertEqual((status, answer), (200, {"state": "log", "cut": False, "size": 20, "text": "FAILED test_x\n"}))
        url, token, body = self.reader.asks[0]
        self.assertEqual((url, token, body), ("http://forgejo-logs.forgejo-example.svc.cluster.local:8093/v1/tail", TOKEN,
                                              {"repo": "example-org/app", "task": 300, "bytes": 8192}))
        self.assertEqual(self.ask()[0], 403, "a token is spent once")

    def test_a_pass_learns_nothing_of_a_repository_it_does_not_name(self):
        """Moved, on GitHub or not there at all: one answer, before anything is looked up."""
        self.proven.update(workflow="work.yml", scope=runpass.Scope(("app",), issue=7))
        self.assertEqual({self.ask(repo=name)[1]["error"] for name in ("web", "not-there", "site")}, {"out_of_scope"})
        self.assertEqual(self.fake.calls, [])

    def test_a_running_task_is_not_finished_and_the_reader_is_not_asked(self):
        self.assertEqual(self.ask(task=301), (200, {"state": "not_finished"}))
        self.assertEqual(self.reader.asks, [])

    def test_no_log_empty_and_an_unknown_layout_are_each_said(self):
        for said, want in (((200, {"state": "no_log"}), (200, {"state": "no_log"})), ((200, {"state": "empty", "size": 0}), (200, {"state": "empty"})),
                           ((500, {"error": "unknown_layout", "why": "x"}), (409, {"error": "unknown_layout"})),
                           ((200, {"state": "log", "text": 3}), (503, {"error": "reader_answer"}))):
            self.reader.answer = said
            self.assertEqual(self.ask(token=f"t.{len(self.reader.asks)}.x"), want, said)
        self.reader.answer = OSError("away")
        self.assertEqual(self.ask(token="away.a.b"), (503, {"error": "reader_away"}))

    def test_only_a_moved_repository_its_own_and_public_runs_public_logs(self):
        self.assertEqual(self.ask(repo="web"), (409, {"error": "not_moved"}))
        self.assertEqual(self.ask(token="d.e.f", repo="other"), (409, {"error": "home_unknown"}))
        self.proven["visibility"] = "public"
        self.assertEqual(self.ask(token="g.h.i"), (403, {"error": "not_allowed"}), "a public repository's run, a private log")
        self.assertEqual(self.ask(token="j.k.l", repo="site")[0], 200, "a public log")
        self.proven["visibility"] = None
        self.assertEqual(self.ask(token="m.n.o"), (403, {"error": "not_allowed"}), "unknown counts as public")
        self.proven.update(place="forge", visibility="private")
        self.fake.private["example-org/agents"] = False
        self.assertEqual(self.ask(token="p.q.r"), (403, {"error": "not_allowed"}), "on the forge, the forge says the run's repository is public")

    def test_a_task_not_this_repositorys_is_never_read(self):
        self.assertEqual(self.ask(task=999), (409, {"error": "unknown_task"}))
        # On a later page within the limit: found and read.
        before = len(self.fake.calls)
        self.fake.tasks = [{"id": 10_000 + n, "status": "failure"} for n in range(2 * forgelogs.TASK_PAGE)] + [{"id": 300, "status": "failure"}]
        self.assertEqual(self.ask(token="p.l.a")[0], 200)
        self.assertEqual(len([c for c in self.fake.calls[before:] if c[1].endswith("/actions/tasks")]), 3)
        # Past the listed pages: not found, never read, and no page past the limit asked.
        before, asked = len(self.fake.calls), len(self.reader.asks)
        self.fake.tasks = [{"id": 10_000 + n, "status": "failure"} for n in range(forgelogs.MAX_TASK_PAGES * forgelogs.TASK_PAGE)] + [{"id": 300, "status": "failure"}]
        self.assertEqual(self.ask(token="p.a.g"), (409, {"error": "unknown_task"}))
        self.assertEqual(len([c for c in self.fake.calls[before:] if c[1].endswith("/actions/tasks")]), forgelogs.MAX_TASK_PAGES)
        self.assertEqual(len(self.reader.asks), asked)
        self.fake.tasks = [{"id": 300, "status": "mystery"}]
        self.assertEqual(self.ask(token="s.t.a"), (409, {"error": "task_state"}), "a state it does not know is never read as ended")

    def test_a_task_of_its_working_copy_is_read_there(self):
        """A change is tested in the repository's working copy: a task the repository doesn't list is looked for there."""
        self.fake.private["example-org-work/app"] = True
        self.fake.repo_tasks["example-org-work/app"] = [{"id": 400, "status": "failure"}, {"id": 401, "status": "running"}]
        self.assertEqual(self.ask(task=400)[0], 200)
        self.assertEqual(self.reader.asks[-1][2], {"repo": "example-org-work/app", "task": 400, "bytes": 8192}, "its log is under the working copy's name")
        self.assertEqual(self.ask(token="r.u.n", task=401), (200, {"state": "not_finished"}))
        self.assertEqual(self.ask(token="n.o.t", task=999), (409, {"error": "unknown_task"}))
        # The repository's own task is its own: the working copy is never asked for it.
        before = len(self.fake.calls)
        self.fake.repo_tasks["example-org-work/app"].append({"id": 300, "status": "failure"})
        self.assertEqual(self.ask(token="o.w.n")[0], 200)
        self.assertEqual(self.reader.asks[-1][2]["repo"], "example-org/app")
        self.assertFalse([c for c in self.fake.calls[before:] if "example-org-work" in c[1]])

    def test_a_working_copy_is_held_to_the_same_rules(self):
        self.fake.repo_tasks["example-org-work/app"] = [{"id": 400, "status": "failure"}]
        asked = len(self.reader.asks)
        self.assertEqual(self.ask(task=400), (409, {"error": "unknown_task"}), "a working copy the forge doesn't show")
        self.fake.private["example-org/site"], self.fake.private["example-org-work/site"] = False, True
        self.fake.repo_tasks["example-org-work/site"] = [{"id": 400, "status": "failure"}]
        self.proven["visibility"] = "public"
        self.assertEqual(self.ask(token="p.u.b", repo="site", task=400), (403, {"error": "not_allowed"}), "a public run reads public logs only, there too")
        self.proven["visibility"] = "private"
        self.proven.update(workflow="work.yml", scope=runpass.Scope(("site",), issue=7))
        self.assertEqual(self.ask(token="s.c.o", repo="site", task=400), (409, {"error": "out_of_scope"}), "by the repository's name, not the copy's")
        self.assertEqual(len(self.reader.asks), asked)
        self.assertEqual(self.broker.forge_logs.refused, {"out_of_scope": 1}, "refused by the copy's task, after it was found")

    def test_a_proof_without_a_spend_is_refused(self):
        real = self.prove
        self.broker.prove_writer = lambda token, route, now: types.SimpleNamespace(**{**vars(real(token, route, now)), "spend": None})
        self.assertEqual(self.ask()[0], 403)
        self.assertEqual(self.reader.asks, [])

    def test_bad_bytes_read_as_replacement_count_as_one(self):
        self.reader.answer = (200, {"state": "log", "size": 9, "cut": True, "text": "\ufffd" * 8192})
        self.assertEqual(self.ask(token="r.e.p")[0], 200)

    def test_a_log_with_no_text_or_more_than_asked_is_no_answer(self):
        for n, said in enumerate(({"state": "log", "size": 5, "cut": False, "text": ""}, {"state": "log", "size": True, "cut": False, "text": "x"},
                                  {"state": "log", "size": 9, "cut": False, "text": "x" * (8192 + 1)},
                                  {"state": "log", "size": 9, "cut": False, "text": "a\ud800b"})):
            self.reader.answer = (200, said)
            self.assertEqual(self.ask(token=f"n.{n}.x"), (503, {"error": "reader_answer"}), said.get("size"))

    def test_who_may_ask(self):
        for refuse, status in (("wrong_workflow", 403), ("unavailable", 503)):
            self.proven["refuse"] = refuse
            self.assertEqual(self.ask()[0], status, refuse)
        self.proven["refuse"] = None
        self.proven["workflow"] = "review.yml"
        self.assertEqual(self.ask(token="s.t.u")[0], 403, "review.yml reads no logs")
        self.proven["workflow"] = "tick.yml"
        for bad in ({"task": 0}, {"task": True}, {"bytes": forgelogs.MAX_LOG_BYTES + 1}, {"repo": "o/app"}, {"repo": "app.git"}, {"path": "/etc"}):
            self.assertEqual(self.ask(token="v.w.x", **bad)[0], 400, bad)
        self.assertEqual(self.reader.asks, [])

    def test_off_without_its_parts(self):
        for part in ("homes", "forge_logs"):
            kept = getattr(self.broker, part)
            setattr(self.broker, part, None)
            self.assertEqual(self.ask()[0], 404, part)
            setattr(self.broker, part, kept)
        os.remove(os.path.join(self.forge_dir, "example", "log_token"))
        self.assertEqual(self.ask(token="y.z.a"), (409, {"error": "off"}))
        self.assertEqual(self.broker.body_limit("POST", forgelogs.LOG_ROUTE), forgelogs.MAX_LOG_BODY)
        self.assertEqual(self.broker.handle("GET", forgelogs.LOG_ROUTE, {}, "192.0.2.61", b"")[0], 405)


class Post(unittest.TestCase):
    def test_the_token_goes_to_the_reader_and_is_never_redirected(self):
        import forgetokens as forgetokens_mod
        import http.server
        import threading
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path, self.headers.get("Authorization")))
                if self.path == "/v1/tail":
                    self.send_response(302)
                    self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"state": "log", "text": "stolen", "cut": false, "size": 6}')

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            status, said = forgelogs._post(f"http://127.0.0.1:{server.server_port}/v1/tail", TOKEN, b"{}", 5)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(status, 302)
        # An error answer cut short is no answer (OSError), never an escape.
        import urllib.request as request_mod

        import io

        class Cut(io.RawIOBase):
            def readable(self):
                return True

            def read(self, n=-1):
                import http.client
                raise http.client.IncompleteRead(b"{", 9)

        class Opener:
            def open(self, request, timeout):
                import urllib.error
                raise urllib.error.HTTPError("http://r", 500, "x", {}, Cut())
        real = request_mod.build_opener
        request_mod.build_opener = lambda *a: Opener()
        try:
            with self.assertRaises(OSError):
                forgelogs._post("http://r/v1/tail", TOKEN, b"{}", 5)
        finally:
            request_mod.build_opener = real
        # A malformed status line from the forge is no answer either (OSError, so 503), never a 500.
        import http.client as client_mod

        class BadLine:
            def open(self, request, timeout):
                raise client_mod.BadStatusLine("garbage")
        request_mod.build_opener = lambda *a: BadLine()
        try:
            with self.assertRaises(OSError):
                forgetokens_mod._http("GET", "http://forge/api/v1/x", {}, None, 5)
        finally:
            request_mod.build_opener = real
        # The forge's own reads (forgetokens._http, the task list and visibility): a refusal whose answer was
        # cut short is no answer either (OSError, so 503), never a crash out of the handler.
        import forgetokens
        request_mod.build_opener = lambda *a: Opener()
        try:
            with self.assertRaises(OSError):
                forgetokens._http("GET", "http://forge/api/v1/x", {}, None, 5)
        finally:
            request_mod.build_opener = real
        self.assertEqual(seen, [("/v1/tail", f"Bearer {TOKEN}")], "never followed to another address")


if __name__ == "__main__":
    unittest.main()
