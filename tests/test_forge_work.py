"""A ghost's WIP and handoff branches on the lab forge
(scripts/agentlib/forgework.py; docs/how-it-works.md, "Work in progress on
the lab forge"). A lane test: real git pushes and fetches through a
stand-in egress proxy that serves a stand-in forge (`git http-backend`)
and records every request, so the test sees the run's grant as the proxy
password, the forge's host and nothing else (never GitHub). The broker's
media port is the same stand-in. Without a forge in the run's grant,
nothing is pushed or fetched and every record is as before.
"""

import base64
import http.client
import http.server
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import urllib.parse
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
sys.path.insert(0, HERE)

import account_token  # noqa: E402
import work  # noqa: E402
from agentlib import forgework, handoffnote, workspacekeep  # noqa: E402

GIT_ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "HOME": "/tmp",
           "GIT_AUTHOR_DATE": "2026-12-12T10:00:00Z", "GIT_COMMITTER_DATE": "2026-12-12T10:00:00Z"}
FORGE_HOST = "forgejo-http.forgejo-acme.svc.cluster.local:3000"
GRANT = "G" * 43
MEDIA = "M" * 43
FORGE = {"remote": f"http://{FORGE_HOST}/acme-org-work/app.git", "user": "ghost-builder", "wip": "wip/issue-7/run-41.1", "handoff": "agent/issue-7"}


def sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, capture_output=True, text=True, check=True).stdout.strip()


def write(cwd, path, text):
    full = os.path.join(cwd, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as handle:
        handle.write(text)


class StandIn(http.server.BaseHTTPRequestHandler):
    """The lane's egress proxy with the forge behind it, and the broker's
    media port: a proxied request (absolute URI) for the forge's host is
    served by `git http-backend` from `root`, only with the run's grant."""

    # HTTP/1.0 closes after the 407 and suppresses the 100 Continue that
    # BaseHTTPRequestHandler can send before we read a Git POST body.
    protocol_version = "HTTP/1.1"
    root = ""
    seen: list = []
    kept: dict = {}
    refuse_pushes = False
    away: list = []         # what the next requests to the forge get instead of an answer; 0: the connection just ends
    # The real proxy reads a push whole and refuses one over its limit
    # (lab-infra helm/egress-proxy `maxPushBytes`); 0: no limit here.
    max_push = 0

    def log_message(self, *_args):
        pass

    def _serve(self):
        # We only read Content-Length bodies. Do not parse unread chunk
        # bytes as the next request on a persistent connection.
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
        # Every request gets an answer, and what it got is in `seen` (status last), so a failing test says which
        # request went wrong (the one KeyError: 'forge' on an arm64 runner, 2026-12-15, said nothing).
        try:
            self._serve_one()
        except Exception as error:  # noqa: BLE001 - a stand-in that dies leaves the client with nothing to report
            self.seen.append(("error", self.command, self.path, repr(error)[:200]))
            try:
                self._answer(500, repr(error).encode()[:200])
            except OSError:
                pass

    def send_response(self, code, message=None):
        self.seen.append(("status", self.command, urllib.parse.urlsplit(self.path).path, code))
        super().send_response(code, message)
        if self.close_connection:
            self.send_header("Connection", "close")

    def _serve_one(self):
        parts = urllib.parse.urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) if self.command in ("POST", "PUT") else b""
        if not parts.netloc:
            self.seen.append(("broker", self.command, parts.path, self.headers.get("Authorization")))
            if parts.path.startswith("/v1/media/workspace/"):
                self.kept[parts.path.rsplit("/", 1)[1]] = body
                return self._answer(200, b"{}")
            if parts.path == "/v1/media/forge-end":
                return self._answer(200, b'{"forge": "revoked"}')
            return self._answer(404, b"{}")
        self.seen.append(("proxy", self.command, parts.netloc, self.headers.get("Proxy-Authorization")))
        if self.headers.get("Proxy-Authorization") != "Basic " + base64.b64encode(f"ghost:{GRANT}".encode()).decode():
            self.send_response(407)
            self.send_header("Proxy-Authenticate", 'Basic realm="egress"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        if parts.netloc != FORGE_HOST:
            return self._answer(403, b"refused")
        if self.away:
            code = self.away.pop(0)
            if code:
                return self._answer(code, b"later")
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
            return None
        if self.refuse_pushes and "receive-pack" in (parts.path + parts.query):
            return self._answer(403, b"push refused")
        if self.command == "POST" and parts.path.endswith("/git-receive-pack") and not self.headers.get("Content-Length"):
            # The real proxy reads a push whole before it decides
            # (lab-infra helm/egress-proxy, `maxPushBytes`): one without a
            # length is refused.
            return self._answer(403, b"push-size")
        if self.command == "POST" and parts.path.endswith("/git-receive-pack"):
            self.seen.append(("push_bytes", len(body)))
            if self.max_push and len(body) > self.max_push:
                return self._answer(403, b"push-size")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_PROJECT_ROOT": self.root, "GIT_HTTP_EXPORT_ALL": "1",
               "PATH_INFO": parts.path, "QUERY_STRING": parts.query, "REQUEST_METHOD": self.command, "REMOTE_USER": "ghost-builder",
               "CONTENT_TYPE": self.headers.get("Content-Type", ""), "CONTENT_LENGTH": str(len(body)), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": "/dev/null", "HTTP_GIT_PROTOCOL": self.headers.get("Git-Protocol", "")}
        out = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True).stdout
        head, _, rest = out.partition(b"\r\n\r\n")
        status = 200
        headers = []
        for line in head.decode("latin-1").split("\r\n"):
            name, _, value = line.partition(": ")
            if name.lower() == "status":
                status = int(value.split()[0])
            elif name:
                headers.append((name, value))
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(rest)))
        self.end_headers()
        self.wfile.write(rest)
        return None

    def _answer(self, status, body):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = _serve


class Lane(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # The forge's copy of the repository, as its pull mirror left it.
        seed = os.path.join(self.tmp, "seed")
        os.makedirs(seed)
        sh(seed, "init", "-q", "-b", "main")
        sh(seed, "config", "user.name", "bot")
        sh(seed, "config", "user.email", "bot@example.com")
        write(seed, "src/app.py", "print(1)\n")
        sh(seed, "add", "-A")
        sh(seed, "commit", "-q", "-m", "start")
        self.main = sh(seed, "rev-parse", "HEAD")
        self.root = os.path.join(self.tmp, "forge")
        bare = os.path.join(self.root, "acme-org-work", "app.git")
        os.makedirs(os.path.dirname(bare))
        subprocess.run(["git", "clone", "-q", "--bare", seed, bare], env=GIT_ENV, check=True, capture_output=True)
        sh(bare, "config", "http.receivepack", "true")
        self.bare, self.seed = bare, seed
        StandIn.root, StandIn.seen, StandIn.kept, StandIn.refuse_pushes, StandIn.max_push, StandIn.away = self.root, [], {}, False, 0, []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StandIn)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        port = self.server.server_address[1]
        # The job's temp directory, as the token step leaves it.
        self.temp = os.path.join(self.tmp, "runner")
        os.makedirs(os.path.join(self.temp, "agent-media"))
        self.media = os.path.join(self.temp, "agent-media", "grant.json")
        with open(self.media, "w", encoding="utf-8") as handle:
            json.dump({"grant": MEDIA, "url": f"http://127.0.0.1:{port}", "expires_at": 1}, handle)
        account_token.keep_egress_grant({"grant": GRANT, "proxy": f"http://127.0.0.1:{port}", "expires_at": 1, "forge": FORGE}, self.temp)
        # The same git as this file's own helper, whatever another test module in this worker left in PATH or
        # HOME (forgework runs git with os.environ's PATH and HOME at the call).
        patcher = mock.patch.dict(os.environ, {"RUNNER_TEMP": self.temp, "PATH": GIT_ENV["PATH"], "HOME": self.tmp})
        patcher.start()
        self.addCleanup(patcher.stop)

    def clone(self, name):
        dest = os.path.join(self.tmp, name)
        subprocess.run(["git", "clone", "-q", self.seed, dest], env=GIT_ENV, check=True, capture_output=True)
        sh(dest, "config", "user.name", "bot")
        sh(dest, "config", "user.email", "bot@example.com")
        sh(dest, "checkout", "-q", "-b", "agent/issue-7")
        return dest

    def test_the_grant_keeps_the_forge_and_only_a_good_one(self):
        with open(os.path.join(self.temp, "agent-egress", "grant.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["forge"], FORGE)
        self.assertEqual(forgework.read(self.temp)["proxy"].split("@")[0], f"http://ghost:{GRANT}")
        for bad in ({**FORGE, "remote": "https://github.com/acme-org/app.git"}, {**FORGE, "wip": "main"}, {**FORGE, "handoff": "agent/issue-8"},
                    {**FORGE, "token": "x"}, {**FORGE, "user": "forge-admin"}, "x"):
            self.assertIsNone(forgework.parse(bad), bad)

    def test_the_proxy_answers_an_authenticated_retry_on_the_same_connection(self):
        target = FORGE["remote"] + "/info/refs?service=git-receive-pack"
        request = f"GET {target} HTTP/1.1\r\nHost: {FORGE_HOST}\r\n"
        auth = base64.b64encode(f"ghost:{GRANT}".encode()).decode()
        with socket.create_connection(self.server.server_address, timeout=5) as conn:
            conn.sendall((request + "\r\n").encode())
            with http.client.HTTPResponse(conn) as response:
                response.begin()
                self.assertEqual(response.status, 407)
                self.assertEqual(response.read(), b"")
            conn.sendall((request + f"Proxy-Authorization: Basic {auth}\r\nConnection: close\r\n\r\n").encode())
            with http.client.HTTPResponse(conn) as response:
                response.begin()
                self.assertEqual(response.status, 200)
                self.assertIn(b"# service=git-receive-pack", response.read())

    def test_the_proxy_answers_expect_continue_before_reading_the_body(self):
        target = FORGE["remote"] + "/git-receive-pack"
        with socket.create_connection(self.server.server_address, timeout=5) as conn, conn.makefile("rb") as replies:
            conn.sendall((
                f"POST {target} HTTP/1.1\r\nHost: {FORGE_HOST}\r\n"
                "Expect: 100-continue\r\nContent-Length: 4\r\nConnection: close\r\n\r\n"
            ).encode())
            self.assertEqual(replies.readline(), b"HTTP/1.1 100 Continue\r\n")
            self.assertEqual(replies.readline(), b"\r\n")
            conn.sendall(b"0000")
            self.assertEqual(replies.readline(), b"HTTP/1.1 407 Proxy Authentication Required\r\n")

    def test_wip_and_handoff_go_to_the_forge_and_the_next_attempt_brings_them_in(self):
        work_dir = self.clone("one")
        write(work_dir, "src/app.py", "print(2)\n")
        sh(work_dir, "commit", "-qam", "half of it")
        write(work_dir, "src/new.py", "x = 1\n")
        # A checkpoint: the WIP commit to the run's own forge branch, said in the record.
        found = workspacekeep.checkpoint(work_dir, self.main, self.media, "41", "1")
        self.assertEqual(found["why"], "")
        record = json.loads(StandIn.kept["workspace.json"])
        self.assertIn("forge", record, f"the WIP push: {found.get('forge_why')!r}; the stand-in saw {StandIn.seen!r}")
        self.assertEqual(record["forge"], {"branch": FORGE["wip"], "head": found["head"]})
        self.assertEqual(sh(self.bare, "rev-parse", f"refs/heads/{FORGE['wip']}"), found["head"])
        # collect: the attempt's commits to the ticket's branch, never forced.
        sh(work_dir, "add", "-A")
        sh(work_dir, "commit", "-qm", "WIP")
        info = {}
        work.forge_handoff(work_dir, "refs/heads/agent/issue-7", info)
        head = sh(work_dir, "rev-parse", "HEAD")
        self.assertEqual(info["forge"], {"branch": "agent/issue-7", "head": head})
        self.assertEqual(sh(self.bare, "rev-parse", "refs/heads/agent/issue-7"), head)
        # The next attempt starts from main and brings the ticket's branch in from the forge.
        nxt = self.clone("two")
        restored = workspacekeep.restore(nxt, self.media, "refs/remotes/origin/main")
        self.assertTrue(restored["restored"])
        self.assertEqual((restored["forge"], sh(nxt, "rev-parse", "HEAD")), (head, head))
        self.assertEqual(sh(nxt, "for-each-ref", "refs/workspace/"), "")
        # Work that does not build on the ticket's branch goes to the run's WIP branch.
        other = self.clone("three")
        write(other, "src/other.py", "y = 2\n")
        sh(other, "add", "-A")
        sh(other, "commit", "-qm", "another way")
        info = {}
        work.forge_handoff(other, "refs/heads/agent/issue-7", info)
        self.assertEqual(info["forge"]["branch"], FORGE["wip"])
        self.assertEqual(sh(self.bare, "rev-parse", "refs/heads/agent/issue-7"), head, "never forced")
        # The run's end revokes its token through the broker.
        self.assertEqual(forgework.end(self.media), "revoked")
        # Every proxied request was for the forge's host, with the run's grant; never GitHub.
        proxied = [s for s in StandIn.seen if s[0] == "proxy"]
        self.assertTrue(proxied)
        self.assertEqual({s[2] for s in proxied}, {FORGE_HOST})
        self.assertFalse([s for s in StandIn.seen if "github" in json.dumps(s)])
        self.assertIn(("broker", "POST", "/v1/media/forge-end", f"Bearer {MEDIA}"), StandIn.seen)

    def test_after_a_closed_pull_request_what_an_attempt_pushed_since_is_under_the_next_ones_push(self):
        """The lane closed a pull request; the attempt after it pushed to the branch, stopped and opened none. The next one's clone is
        at the closed one's commits (work.py `forge_left`), behind the branch, and its push is never forced."""
        def commit(where, path, text):
            write(where, path, text)
            sh(where, "add", "-A")
            sh(where, "commit", "-qm", path)
            return sh(where, "rev-parse", "HEAD")
        first = self.clone("one")
        closed = commit(first, "src/a.py", "a = 1\n")
        work.forge_handoff(first, "refs/heads/agent/issue-7", {})
        second = commit(first, "src/b.py", "b = 1\n")
        work.forge_handoff(first, "refs/heads/agent/issue-7", {})
        self.assertEqual(sh(self.bare, "rev-parse", "refs/heads/agent/issue-7"), second)

        def next_attempt(name):
            dest = self.clone(name)
            sh(dest, "fetch", "-q", self.bare, closed)
            sh(dest, "reset", "-q", "--hard", closed)
            return dest
        third = next_attempt("two")
        self.assertEqual(workspacekeep.restore(third, self.media, "refs/remotes/origin/main")["forge"], second)
        head, info = commit(third, "src/c.py", "c = 1\n"), {}
        work.forge_handoff(third, "refs/heads/agent/issue-7", info)
        self.assertEqual((info["forge"], sh(self.bare, "rev-parse", "refs/heads/agent/issue-7")), ({"branch": "agent/issue-7", "head": head}, head))
        self.assertEqual(sh(third, "rev-list", "--count", f"{closed}..{head}"), "2", "both on top of the closed one's, in one line")
        # When the forge couldn't be asked at the start, its commits go to the run's own branch: kept, and the broker opens from there.
        fourth = next_attempt("three")
        head, info = commit(fourth, "src/a.py", "a = 3\n"), {}
        work.forge_handoff(fourth, "refs/heads/agent/issue-7", info)
        self.assertEqual((info["forge"], sh(self.bare, "rev-parse", f"refs/heads/{FORGE['wip']}")), ({"branch": FORGE["wip"], "head": head}, head))

    def test_a_push_over_gits_default_buffer_still_carries_its_length(self):
        # git sends a body over http.postBuffer (1 MiB by default) chunked,
        # which the lane's proxy refuses; forgework sets the buffer itself.
        work_dir = self.clone("big")
        with open(os.path.join(work_dir, "blob.bin"), "wb") as handle:
            handle.write(os.urandom(3 * 1024 * 1024))
        sh(work_dir, "add", "-A")
        sh(work_dir, "commit", "-qm", "a large file")
        head = sh(work_dir, "rev-parse", "HEAD")
        self.assertEqual(forgework.push(work_dir, forgework.read(self.temp), head, FORGE["wip"], force=True), "")
        self.assertEqual(sh(self.bare, "rev-parse", f"refs/heads/{FORGE['wip']}"), head)

    def test_a_push_carries_only_the_runs_commits_when_the_forges_main_has_moved_on(self):
        # 2026-12-22, brodec#1216 (run 50930891593): the run's clone is shallow, and while the agent worked
        # GitHub's main moved and the forge's copy followed it. The forge then advertised a main the clone
        # did not have, so git found nothing in common and sent the whole tree (about 200 MB for brodec).
        # That is over the proxy's limit; the proxy refused it ("push-malformed": git's probe before a
        # large push), and the handoff went to GitHub's private ref instead. 55 runs in the week before.
        with open(os.path.join(self.seed, "big.bin"), "wb") as handle:
            handle.write(os.urandom(2 * 1024 * 1024))
        sh(self.seed, "add", "-A")
        sh(self.seed, "commit", "-qm", "a large tree")
        sh(self.seed, "push", "-q", self.bare, "main")
        work_dir = os.path.join(self.tmp, "shallow")
        subprocess.run(["git", "clone", "-q", "--depth", "1", "file://" + self.seed, work_dir], env=GIT_ENV, check=True, capture_output=True)
        sh(work_dir, "checkout", "-q", "-b", "agent/issue-7")
        sh(work_dir, "config", "user.name", "bot")
        sh(work_dir, "config", "user.email", "bot@example.com")
        # GitHub's main moves on; the forge's working copy follows.
        write(self.seed, "src/later.py", "z = 3\n")
        sh(self.seed, "add", "-A")
        sh(self.seed, "commit", "-qm", "someone else's change")
        sh(self.seed, "push", "-q", self.bare, "main")
        write(work_dir, "src/app.py", "print(5)\n")
        sh(work_dir, "commit", "-qam", "the run's change")
        head = sh(work_dir, "rev-parse", "HEAD")
        StandIn.max_push = 256 * 1024
        self.assertEqual(forgework.push(work_dir, forgework.read(self.temp), head, FORGE["handoff"]), "", StandIn.seen)
        self.assertEqual(sh(self.bare, "rev-parse", f"refs/heads/{FORGE['handoff']}"), head)
        sizes = [s[1] for s in StandIn.seen if s[0] == "push_bytes"]
        self.assertTrue(sizes and max(sizes) < 64 * 1024, sizes)
        # It found what the forge has by asking it, through the proxy like everything else.
        self.assertIn(("status", "POST", "/acme-org-work/app.git/git-upload-pack", 200), StandIn.seen)

    def _handed_over(self, name, home, a_try=0):
        """The hand-off of one commit, with the grant naming that home and each try taking `a_try` seconds of a clock that
        stands still otherwise: (its result.json `forge`, what it printed, its waits, the commit, the seconds in all)."""
        now, waited, git = [1000.0], [], forgework._git
        clock = types.SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: (waited.append(s), now.__setitem__(0, now[0] + s)))
        slow = lambda *args: (now.__setitem__(0, now[0] + a_try), git(*args))[1]
        work_dir = self.clone(name)
        write(work_dir, "src/app.py", f"print({name!r})\n")
        sh(work_dir, "commit", "-qam", "the run's change")
        path = os.path.join(self.temp, "agent-egress", "grant.json")
        with open(path, encoding="utf-8") as handle:
            grant = {key: value for key, value in json.load(handle).items() if key != "home"}
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({**grant, **({"home": home} if home else {})}, handle)
        info, out = {}, io.StringIO()
        with redirect_stdout(out), mock.patch.object(forgework, "time", clock), mock.patch.object(work.time, "monotonic", clock.monotonic), mock.patch.object(forgework, "_git", slow):
            work.forge_handoff(work_dir, "agent/issue-7", info)
        return info.get("forge"), out.getvalue(), waited, sh(work_dir, "rev-parse", "HEAD"), now[0] - 1000

    def test_work_that_lives_on_the_forge_waits_while_nothing_answers(self):
        for answer in (407, 502, 503, 0):       # the broker away, the forge away, no token yet, the proxy itself starting again
            with self.subTest(answer=answer):
                StandIn.away = [answer] * 2
                found, said, slept, head, _ = self._handed_over(f"away-{answer}", "forge")
                self.assertEqual((found["head"], slept), (head, [5, 10]), said)
                self.assertNotIn(GRANT, said)
                sh(self.bare, "update-ref", "-d", f"refs/heads/{FORGE['handoff']}")

    def test_it_waits_only_so_long_and_only_where_there_is_no_other_way(self):
        StandIn.away = [503] * 99
        found, said, slept, _, took = self._handed_over("long", "forge")
        self.assertEqual((found, slept, took), (None, [5, 10, 20, 40, 60, 60, 5, 10, 20], 230), "both branches share the 240 seconds")
        StandIn.away = [503] * 99
        took = self._handed_over("slow", "forge", a_try=forgework.TIMEOUT_SECONDS)[4]
        self.assertLessEqual(took, forgework.PATIENCE_SECONDS + 2 * forgework.TIMEOUT_SECONDS)
        self.assertLess(took, 7 * 60, "inside the ten minutes that are left after the writer's own limit")
        self.assertIn("::warning::the forge refused the push", said)
        for home in ("", "github", "unknown"):
            self.assertEqual(self._handed_over(f"other-{home}", home)[2], [], home)

    def test_a_refusal_is_never_tried_again(self):
        StandIn.refuse_pushes = True
        found, _, slept, *_ = self._handed_over("refused-home", "forge")
        self.assertEqual((found, slept), (None, []))

    def test_a_wip_push_the_forge_refuses_is_said_and_the_workspace_is_still_kept(self):
        work_dir = self.clone("refused")
        write(work_dir, "src/app.py", "print(3)\n")
        StandIn.refuse_pushes = True
        out = io.StringIO()
        with redirect_stdout(out):
            found = workspacekeep.checkpoint(work_dir, self.main, self.media, "41", "1")
        self.assertEqual(found["why"], "")
        self.assertIn("the forge refused the push", found["forge_why"])
        self.assertIn("::warning::the WIP commit did not reach the lab forge", out.getvalue())
        self.assertNotIn("forge", json.loads(StandIn.kept["workspace.json"]), "no forge branch is named")
        self.assertIn(("status", "GET", "/acme-org-work/app.git/info/refs", 403), StandIn.seen)

    def _round(self, checkout, base, home, mode="fix"):
        """`collect` of one round in that checkout, then what the finish job reads of it: (result.json's word, the forge branch
        that holds what the bundle ends at, which finish publishes from)."""
        cfg, inputs = __import__("fake_github").cfg(), {"issue": 7, "branch": "agent/issue-7", "mode": mode, "attempt": 2, "round": 1}
        account_token.keep_egress_grant({"grant": GRANT, "proxy": f"http://127.0.0.1:{self.server.server_address[1]}", "expires_at": 1, "forge": FORGE,
                                         **({"home": home} if home else {})}, self.temp)
        os.makedirs(os.path.join(self.temp, "agent-area"), exist_ok=True)
        repo = os.path.join(self.temp, "agent-area", "repo")
        if os.path.islink(repo):
            os.remove(repo)
        os.symlink(checkout, repo)
        write(self.temp, "agent-out/note.md", "What the review asked for.\n")
        write(self.temp, "agent-run.json", json.dumps({"outcome": "success", "subtype": "success", "limited": False}))
        with mock.patch.object(work, "setup", lambda: (cfg, inputs)), \
                mock.patch.dict(os.environ, {"BASE_SHA": base, "GITHUB_RUN_ID": "41", "HANDOFF_TAR": os.path.join(self.temp, "agent-out.tar")}), redirect_stdout(io.StringIO()):
            self.assertEqual(work.collect(), 0)
            taken, run = work.take_handoff(cfg, os.path.join(self.tmp, "taken"))[:2]
            head = sh(checkout, "rev-parse", "HEAD")
            return run, work.lab_branch(inputs, run, {"head": head}, taken)

    def test_a_fix_round_of_what_lives_on_the_forge_is_pushed_there(self):
        # In the trial of 2026-12-22 both fix rounds of such a pull request ended in "the lab forge, where this repository
        # lives, does not hold the checked commits": GitHub gets a fix round's from the finish job, the forge got them from nobody.
        work_dir, on_forge = self.clone("one"), lambda: sh(self.bare, "for-each-ref", "--format=%(objectname)", "refs/heads/agent/issue-7", "refs/heads/wip")

        def commit(text):
            write(work_dir, "src/app.py", text)
            sh(work_dir, "commit", "-qam", text)
            return sh(work_dir, "rev-parse", "HEAD")
        first = commit("print(2)")
        self.assertEqual(self._round(work_dir, self.main, "forge", "new")[1], "agent/issue-7")
        self.assertEqual(on_forge(), first)
        second = commit("print(3)")
        # On GitHub nothing goes to the forge: the finish job pushes it.
        for home in ("", "github"):
            self.assertEqual(self._round(work_dir, first, home)[1], "")
            self.assertEqual(on_forge(), first)
        self.assertEqual(self._round(work_dir, first, "forge")[1], "agent/issue-7")
        self.assertEqual(on_forge(), second)
        # A round that only answers changes nothing there, and says where it is all the same.
        run, branch = self._round(work_dir, second, "forge")
        self.assertEqual((run["note"], branch, on_forge()), (work.SAME_HEAD_NOTE, "agent/issue-7", second))
        # A branch that moved meanwhile is not forced: finish is told the run's own, and says so.
        sh(self.bare, "update-ref", "refs/heads/agent/issue-7", sh(self.bare, "-c", "user.name=bot", "-c", "user.email=bot@example.com", "commit-tree", f"{second}^{{tree}}", "-p", second, "-m", "another's"))
        commit("print(4)")
        self.assertEqual(self._round(work_dir, second, "forge")[1], FORGE["wip"])

    def test_a_review_only_run_says_where_the_earlier_round_put_the_kept_work(self):
        # control#3802 on 2026-12-17: the earlier round pushed b1ca3473 to the forge's agent/issue-3802, its review
        # waited (GitHub's allowance had run out), and the review-only run that judged it has no grant to push. Its
        # result said no forge, so its finish pushed the same commit to GitHub's private ref.
        import tarfile
        work_dir = self.clone("review-only")
        write(work_dir, "src/app.py", "print(4)\n")
        sh(work_dir, "commit", "-qam", "kept work")
        head = sh(work_dir, "rev-parse", "HEAD")
        # The earlier round's archive, as its collect packed it.
        packed = os.path.join(self.tmp, "prior.tar")
        result = os.path.join(self.tmp, "result.json")
        for record in ({"forge": {"branch": "agent/issue-7", "head": head}},):
            with open(result, "w", encoding="utf-8") as handle:
                json.dump(record, handle)
            with tarfile.open(packed, "w") as archive:
                archive.add(result, arcname="result.json")
        cfg = __import__("fake_github").cfg()
        self.assertEqual(work.prior_forge(packed, head, cfg), {"branch": "agent/issue-7", "head": head})
        self.assertIsNone(work.prior_forge(packed, "f" * 40, cfg), "another head is not the kept work")
        self.assertIsNone(work.prior_forge(os.path.join(self.tmp, "none.tar"), head, cfg))
        # This run has no grant (no forge in it); its prepare left review-pending.json with the record.
        os.remove(os.path.join(self.temp, "agent-egress", "grant.json"))
        area = os.path.join(self.temp, "agent-area")
        os.makedirs(area, exist_ok=True)
        pending = os.path.join(area, "review-pending.json")
        with open(pending, "w", encoding="utf-8") as handle:
            json.dump({"prior": "p", "head": head, "base": self.main, "forge": {"branch": "agent/issue-7", "head": head}}, handle)
        info = {}
        work.forge_handoff(work_dir, "refs/heads/agent/issue-7", info)
        self.assertEqual(info["forge"], {"branch": "agent/issue-7", "head": head})
        self.assertFalse([s for s in StandIn.seen if s[0] == "proxy"], "nothing pushed: it is there already")
        # Not for another head, and not without the file.
        with open(pending, "w", encoding="utf-8") as handle:
            json.dump({"prior": "p", "head": head, "base": self.main, "forge": {"branch": "agent/issue-7", "head": "e" * 40}}, handle)
        info = {}
        work.forge_handoff(work_dir, "refs/heads/agent/issue-7", info)
        self.assertNotIn("forge", info)
        os.remove(pending)
        work.forge_handoff(work_dir, "refs/heads/agent/issue-7", info)
        self.assertNotIn("forge", info)

    def test_the_finish_job_hands_on_the_forge_branch_only_for_the_bundles_own_commit(self):
        work_dir = self.clone("one")
        write(work_dir, "src/app.py", "print(2)\n")
        sh(work_dir, "commit", "-qam", "half of it")
        head = sh(work_dir, "rev-parse", "HEAD")
        bundle = os.path.join(self.tmp, "branch.bundle")
        sh(work_dir, "bundle", "create", bundle, f"{self.main}..refs/heads/agent/issue-7")
        inputs = {"issue": 7, "branch": "agent/issue-7"}
        self.assertEqual(work.forge_handed({"forge": {"branch": "agent/issue-7", "head": head}}, inputs, bundle), {"branch": "agent/issue-7", "head": head})
        self.assertIsNone(work.forge_handed({"forge": {"branch": "agent/issue-7", "head": self.main}}, inputs, bundle))
        self.assertIsNone(work.forge_handed({"forge": {"branch": "agent/issue-8", "head": head}}, inputs, bundle))
        self.assertIsNone(work.forge_handed({}, inputs, bundle))


class Off(unittest.TestCase):
    """No forge in the grant: nothing pushed or fetched, records as before."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        os.makedirs(os.path.join(self.tmp, "agent-media"))
        account_token.keep_egress_grant({"grant": GRANT, "proxy": "http://egress-proxy:3129", "expires_at": 1}, self.tmp)

    def test_the_grant_file_is_as_before_and_nothing_reaches_a_forge(self):
        with open(os.path.join(self.tmp, "agent-egress", "grant.json"), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), json.dumps({"grant": GRANT, "proxy": "http://egress-proxy:3129", "expires_at": 1}))
        self.assertIsNone(forgework.read(self.tmp))
        self.assertIsNone(forgework.read(""))
        info = {}
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp}), mock.patch.object(forgework, "_git") as git:
            work.forge_handoff(self.tmp, "refs/heads/agent/issue-7", info)
            self.assertEqual(info, {})
            git.assert_not_called()


class Note(unittest.TestCase):
    def test_the_handoff_names_the_forge_branch(self):
        from datetime import datetime, timezone
        sha = "a" * 40
        note = handoffnote.note("goal", "ended", "work", 41, datetime(2026, 12, 12, tzinfo=timezone.utc), None, "none", pushed=False,
                                forge="agent/issue-7", head=sha)
        self.assertEqual((note["forge"], note["head"]), ("agent/issue-7", sha))
        self.assertNotIn("ref", note)
        self.assertIn("Its work is on the lab forge at agent/issue-7 (aaaaaaaaaaaa)", handoffnote.render(note))
        self.assertEqual(handoffnote._valid(json.loads(json.dumps(note)))["forge"], "agent/issue-7")
        # And where that work started, which the next attempt counts from; kept when read back.
        started = handoffnote.note("g", "e", "w", 1, datetime(2026, 12, 12, tzinfo=timezone.utc), None, "none",
                                   forge="agent/issue-7", head=sha, start="b" * 40)
        self.assertEqual(handoffnote._valid(json.loads(json.dumps(started)))["start"], "b" * 40)
        self.assertNotIn("start", handoffnote.note("g", "e", "w", 1, datetime(2026, 12, 12, tzinfo=timezone.utc), None, "none",
                                                   forge="agent/issue-7", head=sha, start="main"))
        for bad in ("main", "refs/heads/agent/issue-7", "agent/issue-7; rm"):
            self.assertNotIn("forge", handoffnote.note("g", "e", "w", 1, datetime(2026, 12, 12, tzinfo=timezone.utc), None, "none", forge=bad))
        # A GitHub ref, when there is one, is what the note names.
        ref = "refs/ghost/acme/app/issue-7/1"
        both = handoffnote.note("g", "e", "w", 1, datetime(2026, 12, 12, tzinfo=timezone.utc), None, "none", ref=ref, forge="agent/issue-7", head=sha)
        self.assertEqual((both["ref"], "forge" in both), (ref, False))


if __name__ == "__main__":
    unittest.main()
