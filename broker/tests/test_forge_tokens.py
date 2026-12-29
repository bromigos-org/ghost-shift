"""The ghosts' per-run tokens on the lab forge (broker/forgetokens.py,
broker/egress.py `start_forge`; docs/security.md, "The forge's token"): with
the business's `forge_work` on, a writer's grant names its forge remote and
branches, the proxy's resolve gets the run's own token for its ghost's forge
user, minted once as the engine account, and the run's end revokes it.
Without the switch, neither answer changes by a byte. The forge is a fake.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import base64
import json
import os
import sys
import socket
import threading
import time
import types
import unittest
from unittest import mock
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import egress  # noqa: E402
import forgetokens  # noqa: E402
import relay  # noqa: E402
import test_egress  # noqa: E402
from test_egress import EGRESS, BUSINESSES  # noqa: E402
from test_relay import GITHUB  # noqa: E402

FORGE = "http://forgejo-http.forgejo-example.svc.cluster.local:3000"
MIRROR = "http://git-mirror.git-mirror-example.svc.cluster.local:8081"
PASSWORD = "Pw" * 12
TOKEN = "f0" * 20


def setUpModule():
    test_egress.setUpModule()


class FakeForge:
    def __init__(self):
        self.calls = []
        self.status = {"POST": 201, "DELETE": 204, "GET": 200}
        self.tokens = []                   # the user's listed tokens
        self.answer = None

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "auth": headers.get("Authorization"), "body": json.loads(body) if body else None})
        if self.status[method] is None:
            raise OSError("away")
        if method == "POST":
            return self.status[method], self.answer if self.answer is not None else json.dumps({"id": 7, "name": json.loads(body)["name"], "sha1": TOKEN, "scopes": json.loads(body)["scopes"],
                                                                                                    "repositories": [{**r, "full_name": f"{r['owner']}/{r['name']}"} for r in json.loads(body).get("repositories", [])] or None}).encode()
        if method == "GET":
            return self.status[method], json.dumps([{"id": i, "name": n} for i, n in enumerate(self.tokens)]).encode()
        return self.status[method], b""


class ForgeCase(test_egress.EgressCase):
    def setUp(self):
        super().setUp()
        config = {**EGRESS, "businesses": {"example": {"purposes": ["author", "second-review"]}}}
        self.broker.egress.config = egress.parse_egress_config(json.dumps(config), BUSINESSES)
        self.forge_dir = os.path.join(self.dir.name, "forge")
        os.makedirs(os.path.join(self.forge_dir, "example"))
        for name, value in (("username", "forge-engine"), ("password", PASSWORD)):
            with open(os.path.join(self.forge_dir, "example", name), "w", encoding="ascii") as handle:
                handle.write(value + "\n")
        self.forge = FakeForge()
        self.tokens = forgetokens.ForgeTokens({"example": FORGE}, self.forge_dir, http=self.forge, clock=lambda: self.now)
        self.broker.egress.forge = self.tokens

    def calls(self, count):
        """The forge's calls, once there are `count`: the last come after the resolve's answer."""
        for _ in range(100):
            if len(self.forge.calls) >= count:
                break
            time.sleep(0.05)
        return self.forge.calls

    def posts(self):
        return [c for c in self.forge.calls if c["method"] == "POST"]


class Config(unittest.TestCase):
    def entry(self, **more):
        return json.dumps({"relay": "https://events.example.org", "businesses": {"acme": {"sources": [GITHUB], **more}}})

    def test_off_by_default_and_on_only_beside_the_forge(self):
        forge = FORGE.replace("example", "acme")
        mirror = MIRROR.replace("example", "acme")
        self.assertEqual(relay.parse_events_config(self.entry(mirror=mirror, forge=forge), {"acme"}).forge_work, ())
        self.assertEqual(relay.parse_events_config(self.entry(mirror=mirror, forge=forge, forge_work=False), {"acme"}).forge_work, ())
        self.assertEqual(relay.parse_events_config(self.entry(mirror=mirror, forge=forge, forge_work=True), {"acme"}).forge_work, ("acme",))
        for bad in (self.entry(forge_work=True), self.entry(mirror=mirror, forge=forge, forge_work="yes"),
                    self.entry(mirror=mirror, forge=forge, forge_work=1)):
            with self.subTest(bad=bad), self.assertRaises(relay.EventsConfigError):
                relay.parse_events_config(bad, {"acme"})

    def test_a_list_turns_it_on_for_those_repositories_only(self):
        # A canary first: `forge_work: ["owner/name", ...]`.
        forge = FORGE.replace("example", "acme")
        mirror = MIRROR.replace("example", "acme")
        cfg = relay.parse_events_config(self.entry(mirror=mirror, forge=forge, forge_work=["Acme-Org/App", "acme-org/web"]), {"acme"})
        self.assertEqual((cfg.forge_work, cfg.forge_repos), (("acme",), {"acme": ("acme-org/app", "acme-org/web")}))
        self.assertEqual(relay.parse_events_config(self.entry(mirror=mirror, forge=forge, forge_work=True), {"acme"}).forge_repos, {})
        for bad in ([], ["app"], ["acme-org/app", 3], ["a/b/c"], [" acme-org/app"]):
            with self.subTest(bad=bad), self.assertRaises(relay.EventsConfigError):
                relay.parse_events_config(self.entry(mirror=mirror, forge=forge, forge_work=bad), {"acme"})
        tokens = forgetokens.ForgeTokens({"acme": forge}, "/nowhere", repos=cfg.forge_repos)
        self.assertTrue(tokens.on("acme"))
        self.assertTrue(tokens.on("acme", "acme-org/APP"))
        self.assertFalse(tokens.on("acme", "acme-org/other"))
        self.assertFalse(tokens.on("other", "acme-org/app"))
        self.assertTrue(forgetokens.ForgeTokens({"acme": forge}, "/nowhere").on("acme", "acme-org/other"), "true: every repository")

    def test_names_and_branches(self):
        self.assertEqual(forgetokens.user_for("author"), "ghost-builder")
        self.assertEqual(forgetokens.user_for("author-gpt"), "ghost-builder")
        self.assertEqual(forgetokens.user_for("second-review"), "")
        self.assertEqual(forgetokens.host_of(FORGE), "forgejo-http.forgejo-example.svc.cluster.local:3000")
        self.assertEqual(forgetokens.branches(12, "777001", "2"), ("wip/issue-12/run-777001.2", "agent/issue-12"))


class Account(ForgeCase):
    """What the forge's engine account, an admin's, is used for: `place`."""

    def setUp(self):
        super().setUp()
        self.homes, self.said = {"example-org/moved": "forge"}, []
        self.tokens.home_of = lambda _business, repository: self.homes.get(repository.lower(), "github")
        self.tokens.say = lambda **line: self.said.append(line)
        self.tokens.owners = {"example": "example-org"}

    def why(self, method, path):
        return self.tokens.place("example", method, path)

    def test_what_lives_there_and_the_working_copies(self):
        for method, path in (("POST", "/repos/example-org/moved/issues/3/labels"), ("GET", "/repos/Example-Org/Moved/pulls?state=open"), ("PATCH", "/repos/example-org/moved/pulls/1"),
                             ("POST", "/repos/example-org-work/moved/branches"), ("DELETE", "/repos/example-org-work/app/branches/agent%2Fissue-4"),
                             ("GET", "/repos/example-org/app"), ("GET", "/orgs/example-org/labels"), ("POST", "/users/ghost-builder/tokens"), ("DELETE", "/users/ghost-reviewer/tokens/run-1-2.1-0123abcd")):
            self.assertEqual(self.why(method, path), "", (method, path))

    def test_nothing_else(self):
        for method, path in (("PATCH", "/repos/example-org/app"), ("DELETE", "/repos/example-org/app"), ("GET", "/repos/example-org/app/pulls"), ("POST", "/repos/example-org/app/pulls"),
                             ("GET", "/repos/example-org/moved/../app/pulls"), ("GET", "/repos/example-org/moved/%2e%2e/app/pulls"), ("POST", "/repos/example-org/moved%2Fx/pulls"),
                             ("GET", "/repos/example-org/moved/contents/a%2F..%2F..%2Fapp"), ("GET", "/repos/example-org"), ("POST", "/orgs/example-org/repos"), ("POST", "/orgs/example-org/labels"), ("GET", "/orgs/other-org/labels"), ("GET", "/admin/users"),
                             ("POST", "/users/boss/tokens"), ("POST", "/users/ghost-builder/keys"), ("POST", "/user/repos"), ("POST", "/repos/migrate"), ("GET", "//repos/example-org/moved"),
                             ("PATCH", "/repos/example-org/moved"), ("DELETE", "/repos/example-org/moved"), ("POST", "/repos/example-org/moved/transfer"), ("POST", "/repos/example-org/moved/forks"),
                             ("POST", "/repos/example-org-work/moved/rename"), ("PUT", "/repos/example-org/moved/collaborators/x"), ("POST", "/repos/example-org/moved/keys"),
                             ("POST", "/repos/example-org/moved/pulls/3/merge"), ("POST", "/repos/example-org/moved/pulls/3/update"),
                             ("GET", "/repos/other-org/app"), ("POST", "/repos/other-org-work/app/branches"), ("POST", "/repos/example-org/moved/issuesx")):
            self.assertNotEqual(self.why(method, path), "", (method, path))

    def test_a_list_holds_the_working_copies_and_homes_alone_the_rest(self):
        self.tokens.repos = {"example": frozenset({"example-org/app"})}
        self.assertEqual([self.why("POST", f"/repos/example-org-work/{name}/branches") for name in ("app", "moved", "other")], ["", "", "not_at_home"])
        self.assertEqual((self.why("GET", "/repos/example-org/other"), self.why("POST", "/repos/example-org/app/pulls")), ("not_at_home", "not_at_home"),
                         "being on the list moves nothing")
        self.homes["example-org/app"] = "forge"
        self.assertEqual(self.why("POST", "/repos/example-org/app/pulls"), "", "and a move needs no list")
        self.assertEqual([self.tokens.on("example", f"example-org/{name}") for name in ("app", "moved", "other")], [True, True, False],
                         "nor do its pull requests, checks and runs")

    def test_no_request_goes_out_and_it_is_said(self):
        self.homes["example-org/lost"] = None                    # nobody knows where it lives
        for name in ("app", "lost"):
            self.assertEqual(self.tokens._send("example", "POST", f"/repos/example-org/{name}/pulls", {"title": "x"}), (-2, b""))
            self.assertEqual(self.tokens._read("example", f"/repos/example-org/{name}/pulls/1"), (None, "not_at_home"))
            self.assertEqual(self.tokens.mint("example", "ghost-reviewer", self.now + 60, "7.1", only=f"example-org/{name}"), ("", "", "not_at_home"))
        self.assertEqual((self.forge.calls, len(self.said), self.said[0]), ([], 6, {
            "event": "forge_account", "decision": "refused", "reason": "not_at_home", "business": "example", "method": "POST", "path": "/repos/example-org/app/pulls"}))

    def test_on_a_list_a_runs_token_is_held_to_its_own_working_copy(self):
        self.tokens.repos = {"example": frozenset({"example-org/app"})}
        self.resolve(self.grant(run_id="777001", repository="example-org/app", issue=4)["egress"]["grant"])
        self.calls(2)
        self.assertEqual([p["body"].get("repositories") for p in self.posts()], [[{"owner": "example-org-work", "name": "app"}]])


class Off(ForgeCase):
    def test_without_the_switch_neither_answer_changes(self):
        self.broker.egress.forge = None
        before = self.grant(run_id="777001", repository="example-org/app", issue=4)
        status, resolved_before = self.resolve(before["egress"]["grant"])
        self.assertEqual(status, 200)
        # The switch on for another business only: this one's answers are as they were.
        self.broker.egress.forge = forgetokens.ForgeTokens({"empty": FORGE}, self.forge_dir, http=self.forge)
        after = self.grant(run_id="777002", repository="example-org/app", issue=4)
        status, resolved_after = self.resolve(after["egress"]["grant"])
        self.assertEqual(set(before), set(after))
        self.assertEqual(set(before["egress"]), set(after["egress"]))
        self.assertNotIn("forge", after["egress"])
        strip = lambda r: {k: v for k, v in r.items() if k not in ("run", "github_token", "token_expires_at", "expires_at")}  # noqa: E731
        self.assertEqual(json.dumps(strip(resolved_before), sort_keys=True), json.dumps(strip(resolved_after), sort_keys=True))
        self.assertNotIn("forge", self.egress_line())
        self.assertEqual(self.forge.calls, [])


class On(ForgeCase):
    def test_the_job_is_told_where_and_the_proxy_gets_the_runs_own_token(self):
        answer = self.grant(run_id="777001", repository="example-org/app", issue=4)
        # The working copy, never the read mirror (which takes no push).
        self.assertEqual(answer["egress"]["forge"], {"remote": f"{FORGE}/example-org-work/app.git", "user": "ghost-builder",
                                                     "wip": "wip/issue-4/run-777001.1", "handoff": "agent/issue-4"})
        self.assertEqual(self.forge.calls, [])            # nothing is minted before the proxy asks
        self.assertNotIn(TOKEN, json.dumps(answer))
        status, resolved = self.resolve(answer["egress"]["grant"])
        self.assertEqual(status, 200)
        self.assertEqual(resolved["forge"], {"host": "forgejo-http.forgejo-example.svc.cluster.local:3000", "user": "ghost-builder",
                                             "token": TOKEN, "repository": "example-org-work/app",
                                             "branches": ["wip/issue-4/run-777001.1", "agent/issue-4"]})
        [minted, listed] = self.calls(2)            # the tidying comes after, and nobody waits for it
        self.assertEqual((listed["method"], listed["url"]), ("GET", f"{FORGE}/api/v1/users/ghost-builder/tokens?limit=50"))
        self.assertEqual(minted["url"], f"{FORGE}/api/v1/users/ghost-builder/tokens")
        self.assertEqual(minted["auth"], "Basic " + base64.b64encode(f"forge-engine:{PASSWORD}".encode()).decode())
        self.assertEqual(minted["body"]["scopes"], ["write:repository"])
        self.assertRegex(minted["body"]["name"], rf"^run-{answer['egress']['expires_at']}-777001\.1-[0-9a-f]{{8}}$")
        # Kept with the grant: the next resolve asks the forge nothing.
        self.resolve(answer["egress"]["grant"])
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual(self.egress_line()["forge"], "minted")
        # Never in the log or the state file.
        self.assertNotIn(TOKEN, json.dumps(self.lines))
        self.assertNotIn(TOKEN, json.dumps(self.broker.egress.grants.snapshot(self.now)))
        self.assertNotIn(PASSWORD, json.dumps(self.lines))

    def test_the_working_copy_of_a_repository(self):
        self.assertEqual(forgetokens.work_repository("example-org/app"), "example-org-work/app")
        for bad in ("", "example-org", "/app", "example-org/", "a/b/c", None):
            self.assertEqual(forgetokens.work_repository(bad), "")

    def test_a_repository_the_list_leaves_out_is_told_of_no_forge(self):
        self.tokens.repos = {"example": frozenset({"example-org/app"})}
        on = self.grant(run_id="777001", repository="example-org/app", issue=4)
        self.assertIn("forge", on["egress"])
        off = self.grant(run_id="777002", repository="example-org/other", issue=5)
        self.assertNotIn("forge", off["egress"])
        self.assertNotIn("forge", self.resolve(off["egress"]["grant"])[1])
        self.assertEqual(self.posts(), [], "nothing minted for the repository left out")

    def test_each_run_its_own_token_and_other_purposes_or_no_issue_none(self):
        one = self.grant(run_id="777001", repository="example-org/app", issue=4)["egress"]["grant"]
        two = self.grant(run_id="777002", repository="example-org/app", issue=5)["egress"]["grant"]
        self.resolve(one)
        self.resolve(two)
        names = [c["body"]["name"] for c in self.posts()]
        self.assertEqual(len(set(names)), 2)
        for answer in (self.grant("second-review", run_id="777003", repository="example-org/app", issue=4),
                       self.grant(run_id="777004")):
            self.assertNotIn("forge", answer["egress"])
            self.assertNotIn("forge", self.resolve(answer["egress"]["grant"])[1])
        self.assertEqual(len(self.posts()), 2)

    def test_resolves_at_once_mint_once_and_each_gets_the_token(self):
        # brodec#997, run 49788578024 (2026-12-16): two resolves of a new grant at once; the second was told
        # `waiting` while the first minted, the proxy kept that forge-less answer for a minute, and the run's
        # pushes in that minute were refused. Now the second waits for the first's mint.
        grant = self.grant(run_id="777001", repository="example-org/app", issue=4)["egress"]["grant"]
        slow, real = threading.Event(), self.forge.__call__

        def minting(method, url, headers, body, timeout):
            if method == "POST":
                slow.set()
                time.sleep(0.3)
            return real(method, url, headers, body, timeout)

        self.tokens.http = minting
        answers = []
        first = threading.Thread(target=lambda: answers.append(self.resolve(grant)[1]))
        first.start()
        self.assertTrue(slow.wait(5))
        answers.append(self.resolve(grant)[1])     # while the first is still minting
        first.join(5)
        self.assertEqual(len(answers), 2)
        for answer in answers:
            self.assertEqual(answer["forge"]["token"], TOKEN)
        self.assertEqual(len(self.posts()), 1, "one mint")

    def test_a_forge_that_refuses_or_is_away_gives_none_and_waits_before_asking_again(self):
        grant = self.grant(run_id="777001", repository="example-org/app", issue=4)["egress"]["grant"]
        for status, why in ((403, "refused"), (None, "away")):
            self.forge.status["POST"] = status
            self.now += egress.FORGE_RETRY_SECONDS
            answer = self.resolve(grant)[1]
            self.assertNotIn("forge", answer)
            # Only a forge that is away may have the token soon: the proxy asks again for that one alone.
            self.assertEqual((self.egress_line()["forge"], answer.get("missing")), (why, {"forge": "away"} if why == "away" else None))
            asked = len(self.posts())
            self.now += (egress.GITHUB_RETRY_SECONDS if why == "away" else egress.FORGE_RETRY_SECONDS) - 1
            self.assertNotIn("forge", self.resolve(grant)[1])
            self.assertEqual((self.egress_line()["forge"], len(self.posts())), (why, asked), "not asked again yet")
        self.forge.status["POST"] = 201
        self.now += 1
        self.assertEqual(self.resolve(grant)[1]["forge"]["token"], TOKEN)

    def test_no_account_no_token(self):
        self.tokens.forge_dir = os.path.join(self.dir.name, "nowhere")
        grant = self.grant(run_id="777001", repository="example-org/app", issue=4)["egress"]["grant"]
        self.assertNotIn("forge", self.resolve(grant)[1])
        self.assertEqual(self.egress_line()["forge"], "no_account")
        self.assertEqual(self.forge.calls, [])

    def test_an_answer_without_a_token_is_taken_back(self):
        self.forge.answer = json.dumps({"id": 7, "name": "x"}).encode()
        grant = self.grant(run_id="777001", repository="example-org/app", issue=4)["egress"]["grant"]
        self.assertNotIn("forge", self.resolve(grant)[1])
        self.assertEqual(self.egress_line()["forge"], "forge_answer")
        (made, taken) = self.forge.calls[:2]
        self.assertEqual((taken["method"], taken["url"].rsplit("/", 1)[1]), ("DELETE", made["body"]["name"]))


class Lost(ForgeCase):
    def test_a_token_whose_answer_never_came_is_taken_back_by_its_name(self):
        real = self.forge.__call__

        def lost(method, url, headers, body, timeout):
            answer = real(method, url, headers, body, timeout)
            if method == "POST":
                raise OSError("timed out")
            return answer
        self.tokens.http = lost
        grant = self.grant(run_id="777001", repository="example-org/app", issue=4)["egress"]["grant"]
        self.assertEqual(self.resolve(grant)[1]["missing"], {"forge": "away"})
        (made, taken) = self.forge.calls[:2]
        self.assertEqual((taken["method"], taken["url"].rsplit("/", 1)[1]), ("DELETE", made["body"]["name"]))


    def test_an_answer_cut_short_is_no_answer_and_leaves_no_token(self):
        """A real server that made the token and dropped the connection in the middle of saying so."""
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        asked = []

        def serve():
            for answer in (b"HTTP/1.1 201 Created\r\nTransfer-Encoding: chunked\r\n\r\n40\r\n{\"sha1\":", b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n"):
                peer, _ = server.accept()
                asked.append(peer.recv(65536).split(b" HTTP", 1)[0])
                peer.sendall(answer)
                peer.close()
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.tokens.http, self.tokens.urls = forgetokens._http, {"example": f"http://127.0.0.1:{server.getsockname()[1]}"}
        self.assertEqual(self.tokens.mint("example", "ghost-builder", self.now + 60, "777001.1"), ("", "", "away"))
        thread.join(5)
        self.assertEqual([a.split(b" ", 1)[0] for a in asked], [b"POST", b"DELETE"])

    def test_a_forge_that_hangs_while_tidying_is_asked_once(self):
        self.forge.tokens = [f"run-{int(self.now) - 10}-77700{n}.1-0123abcd" for n in range(5)]
        real, deletes = self.forge.__call__, []

        def hangs(method, url, headers, body, timeout):
            if method == "DELETE":
                deletes.append(url)
                raise OSError("timed out")
            return real(method, url, headers, body, timeout)
        self.tokens.http = hangs
        self.assertEqual((self.tokens.reap("example", "ghost-builder"), len(deletes)), (0, 1))


class Away(ForgeCase):
    """A forge that takes the call and does not answer costs the run its forge token alone."""

    def setUp(self):
        super().setUp()
        self.go, self.began, self.names, real = threading.Event(), threading.Event(), [], self.forge.__call__
        self.addCleanup(self.go.set)

        def held(method, url, headers, body, timeout):
            if method == "POST":
                self.began.set()
                self.names.append(json.loads(body)["name"])
                self.go.wait(20)
            return real(method, url, headers, body, timeout)
        self.tokens.http = held
        self.value = self.grant(run_id="777001", repository="example-org/app", issue=4)["egress"]["grant"]

    def held_grant(self):
        return self.broker.egress.grants.find(self.value, self.now)

    def test_the_rest_of_the_grant_goes_out_in_time_and_the_token_when_it_comes(self):
        began = time.monotonic()
        answer = self.resolve(self.value)[1]
        self.assertLess(time.monotonic() - began, 4, "the proxy gives up at 5")
        self.assertIn("github_token", answer)
        self.assertNotIn("forge", answer)
        self.assertEqual(answer["missing"], {"forge": "slow"})
        # Both away at once: one wait, not two.
        self.broker.egress.start_token, real = (lambda grant, now: egress._Mint(now)), self.broker.egress.start_token
        self.held_grant().forge_minting = None
        self.held_grant().token = ""
        began = time.monotonic()
        self.assertEqual(self.resolve(self.value)[1]["missing"], {"github_token": "github_slow", "forge": "slow"})
        self.assertLess(time.monotonic() - began, 4)
        self.broker.egress.start_token = real
        self.go.set()
        self.assertTrue(self.held_grant().forge_minting.done.wait(5))
        self.assertEqual(self.resolve(self.value)[1]["forge"]["token"], TOKEN)
        self.assertNotIn("missing", self.resolve(self.value)[1])

    def comes_late(self, ends):
        """The forge's token comes after `ends()`: the names taken back."""
        with patch.object(egress, "GITHUB_WAIT_SECONDS", 0.05):
            self.resolve(self.value)
        self.assertTrue(self.began.wait(5))
        held = self.held_grant()
        ends()
        self.go.set()
        for _ in range(100):
            if any(c["method"] == "GET" for c in self.forge.calls):     # the tidying comes last
                break
            time.sleep(0.05)
        self.assertEqual(held.forge_token, "")
        return [c["url"].rsplit("/", 1)[1] for c in self.forge.calls if c["method"] == "DELETE"]

    def test_a_token_that_comes_after_the_run_ended_is_taken_back(self):
        taken = self.comes_late(lambda: self.assertEqual(self.broker.egress.end_forge("example", "777001", "1"), "no_token"))
        self.assertEqual(taken, self.names)
        self.assertNotIn("forge", self.resolve(self.value)[1])
        self.assertEqual(self.egress_line()["forge"], "ended")

    def test_a_token_that_comes_after_the_grant_ended_is_taken_back(self):
        def ends():
            self.now = self.held_grant().expires_at
        self.assertEqual(self.comes_late(ends)[:1], self.names)

    def test_a_run_that_ends_while_github_is_waited_for_gets_none(self):
        self.go.set()
        self.assertEqual(self.resolve(self.value)[1]["forge"]["token"], TOKEN)
        github = egress._Mint(self.now)
        github.wait = lambda: self.broker.egress.end_forge("example", "777001", "1")
        self.broker.egress.start_token = lambda *_args: github
        self.assertNotIn("forge", self.resolve(self.value)[1])
        self.assertEqual(self.egress_line()["forge"], "ended")


class End(ForgeCase):
    def test_the_runs_end_revokes_its_token_through_the_media_port(self):
        grant = self.grant(run_id="777001", repository="example-org/app", issue=4)["egress"]["grant"]
        self.resolve(grant)
        self.calls(2)           # the mint, and the tidying after its answer: later, it would count as a call made after the end
        name = self.posts()[0]["body"]["name"]
        lines = []
        media = types.SimpleNamespace(config=object(), grants=types.SimpleNamespace(
            find=lambda value, now: types.SimpleNamespace(business="example", run_id="777001", run_attempt="1")))
        port = broker.MediaPort(desk=media, clock=lambda: self.now, log=lambda **f: lines.append(f), forge_end=self.broker.egress.end_forge)
        status, answer = port.handle("POST", "/v1/media/forge-end", {"authorization": "Bearer " + "m" * 43}, "192.0.2.40")
        self.assertEqual((status, answer), (200, {"forge": "revoked"}))
        self.assertEqual((self.forge.calls[-1]["method"], self.forge.calls[-1]["url"]),
                         ("DELETE", f"{FORGE}/api/v1/users/ghost-builder/tokens/{name}"))
        self.assertEqual(lines[-1]["reason"], "revoked")
        # Ended: the proxy gets no token for it again, and the forge is not asked.
        calls = len(self.forge.calls)
        self.now += egress.FORGE_RETRY_SECONDS
        self.assertNotIn("forge", self.resolve(grant)[1])
        self.assertEqual(self.egress_line()["forge"], "ended")
        self.assertEqual(len(self.forge.calls), calls)
        # A second end is harmless.
        self.assertEqual(port.handle("POST", "/v1/media/forge-end", {"authorization": "Bearer " + "m" * 43}, "")[1], {"forge": "no_token"})
        self.assertEqual(port.handle("GET", "/v1/media/forge-end", {"authorization": "Bearer " + "m" * 43}, ""), broker.NOT_ALLOWED)

    def test_without_the_switch_the_route_answers_off(self):
        self.broker.egress.forge = None
        self.assertEqual(self.broker.egress.end_forge("example", "777001", "1"), "off")
        media = types.SimpleNamespace(config=object(), grants=types.SimpleNamespace(
            find=lambda value, now: types.SimpleNamespace(business="example", run_id="777001", run_attempt="1")))
        port = broker.MediaPort(desk=media, log=lambda **f: None)
        self.assertEqual(port.handle("POST", "/v1/media/forge-end", {"authorization": "Bearer " + "m" * 43}, ""), (200, {"forge": "off"}))

    def test_spent_run_tokens_are_reaped_with_a_mint_and_nothing_else(self):
        spent = f"run-{int(self.now) - 10}-777000.1-0123abcd"
        live = f"run-{int(self.now) + 3600}-777009.1-89abcdef"
        self.forge.tokens = [spent, live, "a-persons-token", f"run-{int(self.now) - 10}-oops"]
        grant = self.grant(run_id="777001", repository="example-org/app", issue=4)["egress"]["grant"]
        self.resolve(grant)
        deleted = [c["url"].rsplit("/", 1)[1] for c in self.calls(3) if c["method"] == "DELETE"]
        self.assertEqual(deleted, [spent])
        self.assertEqual(self.tokens.revoke("example", "ghost-builder", "not-a-run-token"), "off")
        self.assertEqual(self.tokens.revoke("example", "../admin", spent), "off")

    def test_a_spent_one_behind_a_full_page_is_reaped_too(self):
        names = [f"run-{int(self.now) + 3600}-{n}.1-89abcdef" for n in range(1, 51)] + [f"run-{int(self.now) - 1}-9.1-89abcdef"]
        gone, asked = [], []

        def http(method, url, *_rest, **_more):
            if method == "DELETE":
                gone.append(url.rsplit("/", 1)[1])
                return 204, b""
            asked.append(url)
            page = int(url.rsplit("page=", 1)[1]) if "page=" in url else 1
            return 200, json.dumps([{"name": n} for n in names[(page - 1) * 50:page * 50]]).encode()
        self.tokens.http = http
        self.assertEqual((self.tokens.reap("example", "ghost-reviewer"), gone, len(asked)), (1, [names[-1]], 2))

    def test_one_that_hangs_ends_a_mints_reaping_and_not_a_sweeps(self):
        names, asked = [f"run-{int(self.now) - 1}-{n}.1-89abcdef" for n in (1, 2, 3)], []

        def http(method, url, *_rest, **_more):
            if method != "DELETE":
                return 200, json.dumps([{"name": n} for n in names]).encode()
            asked.append(url.rsplit("/", 1)[1])
            if asked[-1] == names[0]:
                raise OSError("timed out")
            return 204, b""
        self.tokens.http = http
        with mock.patch.object(forgetokens.random, "shuffle") as shuffled:
            self.assertEqual((self.tokens.reap("example", "ghost-reviewer"), asked), (0, names[:1]))
            asked.clear()
            self.assertEqual((self.tokens.reap("example", "ghost-reviewer", 3), asked), (2, names))
        self.assertEqual(shuffled.call_count, 2, "the next sweep begins at another one")


if __name__ == "__main__":
    unittest.main()
