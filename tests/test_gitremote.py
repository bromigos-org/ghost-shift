"""A repository's git server follows its home, wherever the job runs, and each
token reaches its own server alone (agentlib/gitremote.py; work.py and
schedule.py use it). With git itself against two servers that note what they
are shown: one stands for GitHub, one for the lab's forge."""

from __future__ import annotations

import base64
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import bench  # noqa: E402
import public_sync  # noqa: E402
import schedule  # noqa: E402
import work  # noqa: E402
from agentlib import gitremote, repohome, runtime  # noqa: E402

GITHUB_TOKEN, FORGE_TOKEN = "ghs_" + "a" * 36, "f" * 40
MOVED = repohome.Homes((repohome.Lives("moved", "forge"), repohome.Lives("stayed", "github")))
CFG = mock.Mock(org="acme")


class Server:
    """Asks for a sign-in, notes every one it is shown, and has no repository. `to`: sends everybody there instead, with
    `asks` only once they signed in. `answers`: has a repository, so that git goes on to a second request."""

    def __init__(self, test, to="", asks=False, answers=False):
        self.shown, self.asked, outer = [], 0, self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.asked += 1
                found = self.headers.get("Authorization", "")
                if found:
                    outer.shown.append(base64.b64decode(found.split()[-1]).decode())
                moves = to and (found or not asks)
                body = f"{'a' * 40}\trefs/heads/main\n".encode() if answers and self.path.partition("?")[0].endswith("/info/refs") else b""
                self.send_response(302 if moves else 200 if body else 404 if found or answers else 401)
                self.send_header("Location", to + self.path) if moves else self.send_header("WWW-Authenticate", 'Basic realm="git"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{server.server_port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        test.addCleanup(server.server_close)
        test.addCleanup(server.shutdown)


class TwoServers(unittest.TestCase):
    def setUp(self):
        self.github, self.forge = Server(self), Server(self)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for patch in (mock.patch.object(gitremote, "GITHUB", self.github.address), mock.patch.object(work.projects_mod, "load_homes", lambda: MOVED),
                      mock.patch.dict(os.environ, {"RUNNER_TEMP": temp.name, "GH_TOKEN": GITHUB_TOKEN})):
            patch.start()
            self.addCleanup(patch.stop)

    def job(self, where):
        """A job's own environment, at GitHub or on the forge. Either may hold both tokens."""
        server = {"github": self.github.address, "forge": self.forge.address}[where]
        return mock.patch.dict(os.environ, {"GITHUB_SERVER_URL": server, "FORGE_INTERNAL_URL": self.forge.address, "FORGE_GIT_TOKEN": FORGE_TOKEN})

    def test_wherever_the_job_runs_each_repository_is_asked_for_at_its_home_with_its_own_token(self):
        for where in ("github", "forge"):
            for repo, home, token in (("stayed", self.github, GITHUB_TOKEN), ("moved", self.forge, FORGE_TOKEN)):
                with self.subTest(job=where, repo=repo), self.job(where):
                    for server in (self.github, self.forge):
                        server.shown, server.asked = [], 0
                    url, given = work.remote_and_token(CFG, repo)
                    self.assertEqual((url, given), (f"{home.address}/acme/{repo}.git", token))
                    work.git(["ls-remote", url], given, check=False)
                    self.assertEqual(set(home.shown), {f"x-access-token:{token}"})
                    [other] = [server for server in (self.github, self.forge) if server is not home]
                    self.assertEqual((other.asked, other.shown), (0, []))

    def test_a_wrong_address_is_shown_no_token(self):
        with self.job("forge"):
            for token, wrong in ((GITHUB_TOKEN, self.forge), (FORGE_TOKEN, self.github)):
                self.assertNotEqual(work.git(["ls-remote", f"{wrong.address}/acme/app.git"], token, check=False).returncode, 0)
                self.assertGreater(wrong.asked, 0, "it was asked, and asked back")
                self.assertEqual(wrong.shown, [])

    def test_a_server_that_sends_git_elsewhere_gives_no_token_away(self):
        def scan(url):
            with mock.patch.object(gitremote, "url", lambda *_: url):
                self.assertEqual(schedule.bundle_repos(mock.Mock(org="acme"), [{"name": "app"}], os.environ["RUNNER_TEMP"], MOVED)[0], [])

        ways = {"work.py": lambda url: work.git(["ls-remote", url], GITHUB_TOKEN, check=False), "schedule.py": scan,
                "bench.py": lambda url: bench.git(["ls-remote", url], token=GITHUB_TOKEN, check=False),
                "public_sync.py": lambda url: subprocess.run(["git", "ls-remote", url], env=public_sync.git_env(GITHUB_TOKEN), capture_output=True)}
        for first in (200, 302):        # at once, or only after the first answer, when git has signed in
            for name, way in ways.items():
                with self.subTest(script=name, first=first):
                    elsewhere = Server(self, answers=True)
                    sender = Server(self, to=elsewhere.address, asks=first == 200)
                    with mock.patch.object(gitremote, "GITHUB", sender.address):
                        way(f"{sender.address}/acme/app.git")
                    self.assertGreater(elsewhere.asked, 0)
                    self.assertEqual(elsewhere.shown, [])
                    if first == 200:
                        self.assertEqual(set(sender.shown), {f"x-access-token:{GITHUB_TOKEN}"})

    def test_a_step_with_no_way_or_no_token_says_so_and_ends(self):
        for env, repo, said in (({}, "moved", "no way there"), ({"FORGE_INTERNAL_URL": self.forge.address}, "moved", "no token for the lab's forge"),
                                ({"FORGE_INTERNAL_URL": self.forge.address, "FORGE_GIT_TOKEN": GITHUB_TOKEN}, "moved", "the same token"),
                                ({"FORGE_INTERNAL_URL": self.forge.address, "FORGE_GIT_TOKEN": GITHUB_TOKEN}, "stayed", "the same token"),
                                ({"FORGE_GIT_TOKEN": GITHUB_TOKEN}, "stayed", "the same token"), ({}, "unknown", "nobody knows where")):
            with self.subTest(repo=repo, said=said), mock.patch.dict(os.environ, env), mock.patch("builtins.print") as printed:
                with self.assertRaises(runtime.Stop):
                    work.remote_and_token(CFG, repo)
                self.assertIn(said, printed.call_args.args[0])
        with mock.patch.object(work.projects_mod, "load_homes", side_effect=repohome.ProjectsError("torn")), self.assertRaises(gitremote.NoRemote):
            work.remote_url(CFG, "stayed")
        with mock.patch.object(work.projects_mod, "load_homes", side_effect=ValueError("a number of 5,000 digits")), self.assertRaises(gitremote.NoRemote):
            work.remote_url(CFG, "stayed")
        with mock.patch.dict(os.environ, {"FORGE_INTERNAL_URL": self.forge.address, "FORGE_GIT_TOKEN": GITHUB_TOKEN}), self.assertRaises(gitremote.NoRemote):
            public_sync.git_env(GITHUB_TOKEN)


class Words(unittest.TestCase):
    def test_where_nothing_moved_all_is_as_before_and_the_runners_server_is_not_looked_at(self):
        with mock.patch.dict(os.environ, {"GITHUB_SERVER_URL": "http://forge.test:3000"}):
            self.assertEqual(gitremote.url("acme", "app", repohome.Homes()), "https://github.com/acme/app.git")

    def test_odd_names_and_addresses_lead_nowhere(self):
        for org, repo in (("acme", ".."), ("acme", "."), ("acme", "../x"), ("acme", ""), ("a b", "x"), ("acme", "x/y"), ("acme", "x\n")):
            with self.subTest(repo=repo), self.assertRaises(gitremote.NoRemote):
                gitremote.url(org, repo, repohome.Homes())
        for name in (".github", "a..b", "-x"):
            self.assertEqual(gitremote.url("acme", name, repohome.Homes()), f"https://github.com/acme/{name}.git", "GitHub takes such a name")
        for bad in ("", "forge:3000", "http://u:p@forge:3000", "http://forge:3000/x", "https://github.com", "https://github.com:443", "http://github.com.:80", "https://api.github.com",
                    "file:///srv"):
            self.assertEqual(gitremote.forge({"FORGE_INTERNAL_URL": bad}), "", bad)
        self.assertEqual(gitremote.token_for("https://github.com.evil.test/acme/app.git", {"GH_TOKEN": "x"}), "")
        self.assertEqual(gitremote.token_for("http://forge.test:30001/a/b.git", {"FORGE_INTERNAL_URL": "http://forge.test:3000", "FORGE_GIT_TOKEN": "x"}), "")


if __name__ == "__main__":
    unittest.main()
