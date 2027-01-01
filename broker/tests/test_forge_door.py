"""The door to the lab's forge for a sandbox's broker (forgedoor.py): what is on its list, who may ask, and that the
broker's own code gets through it with what the tick does."""

import base64
import json
import os
import socket
import sys
import threading
import types
import unittest
import unittest.mock
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import forgedoor  # noqa: E402
import forgetokens  # noqa: E402
import relay  # noqa: E402
import test_forge_issue  # noqa: E402
import test_forge_org_labels  # noqa: E402
import test_forge_pr  # noqa: E402
import test_forge_reads  # noqa: E402
import test_tick_clock  # noqa: E402
from test_broker import setUpModule  # noqa: E402,F401  (its keys)

A, OWN = "a" * 40, "own-token-of-the-pod" + "x" * 1200
CONFIG = {"business": "acme", "repositories": ["Example-Org/app"], "workflows": {"tick.yml": ["run_id"]}, "ghosts": ["ghost-builder", "ghost-reviewer"],
          "caller": {"namespace": "agent-broker-sandbox", "service_account": "agent-broker", "audience": "agent-broker-forge-door"}, "until": "2027-01-05"}
FORGE = "http://forgejo-http.forgejo-acme.svc.cluster.local:3000"
HOME, WORK = "/api/v1/repos/Example-Org/app", "/api/v1/repos/Example-Org-work/app"


def config(**changes):
    return forgedoor.parse_door_config(json.dumps({**CONFIG, **changes}), {"acme"})


class Reviewer:
    """Kubernetes' answer about a token, asked each time."""

    def __init__(self):
        self.asked, self.why = [], None

    def review(self, token, site):
        self.asked.append((token, site.audience, site.namespace, site.service_account))
        return (None, self.why) if self.why or token != OWN else ({"pod_name": "agent-broker-1", "pod_uid": "u"}, None)


class DoorCase(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        os.makedirs(os.path.join(self.dir.name, "acme"))
        for name, value in (("username", "forge-engine"), ("password", "the-admins-password")):
            with open(os.path.join(self.dir.name, "acme", name), "w", encoding="ascii") as handle:
                handle.write(value)
        self.now, self.sent, self.lines, self.answer, self.reviewer = 1_797_926_400.0, [], [], (200, b"{}"), Reviewer()
        self.door = forgedoor.Door(config(), FORGE, self.dir.name, self.reviewer, lambda **line: self.lines.append(line), lambda: self.now,
                                   http=self.http, fetch=self.fetch)

    def http(self, method, url, headers, body, timeout):
        self.sent.append((method, url, headers, body))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def fetch(self, url, headers, timeout=0):
        status, raw = self.http("GET", url, headers, None, timeout)
        return status, "7", raw

    def ask(self, method, target, body=None, sudo="", token=OWN, user="forge-engine"):
        headers = {"authorization": "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode(), **({"sudo": sudo} if sudo else {})}
        return self.door.handle(method, target, headers, "192.0.2.9", body if isinstance(body, bytes) else b"" if body is None else json.dumps(body).encode())


class Who(DoorCase):
    def test_the_token_is_reviewed_each_time_for_the_doors_audience(self):
        self.assertEqual([self.ask("GET", HOME)[0] for _ in range(2)], [200, 200])
        self.assertEqual(self.reviewer.asked, [(OWN, "agent-broker-forge-door", "agent-broker-sandbox", "agent-broker")] * 2)

    def test_nobody_else_and_nothing_is_sent(self):
        for status, asked in ((401, {"token": "another"}), (401, {"user": "root"})):
            self.assertEqual(self.ask("GET", HOME, **asked)[0], status)
        self.assertEqual(self.door.handle("GET", HOME, {"authorization": f"Bearer {OWN}"})[0], 401)
        self.assertEqual(self.door.handle("GET", HOME, {})[0], 401)
        self.reviewer.why = "unavailable"
        self.assertEqual(self.ask("GET", HOME)[0], 503)
        self.reviewer.why = "not_the_desk"
        self.assertEqual(self.ask("GET", HOME)[0], 401)
        self.assertEqual(self.sent, [])
        self.assertEqual({line["decision"] for line in self.lines}, {"refused"})
        self.assertNotIn(OWN, json.dumps(self.lines))

    def test_the_account_is_the_doors_and_the_callers_token_stays(self):
        self.ask("GET", HOME + "/pulls?state=open", sudo="ghost-reviewer")
        _method, url, headers, _body = self.sent[0]
        self.assertEqual((url, headers["Sudo"]), (FORGE + HOME + "/pulls?state=open", "ghost-reviewer"))
        self.assertEqual(base64.b64decode(headers["Authorization"].split()[1]), b"forge-engine:the-admins-password")
        self.assertNotIn(OWN, json.dumps(headers))

    def test_past_its_last_day_it_answers_nothing(self):
        import datetime
        self.now = datetime.datetime(2027, 1, 5, 23, 59, tzinfo=datetime.timezone.utc).timestamp()
        self.assertEqual(self.ask("GET", HOME)[0], 200)
        self.now += 60
        self.assertEqual((self.ask("GET", HOME)[0], self.lines[-1]["reason"]), (410, "ended"))


class List(DoorCase):
    def refused(self, *asks):
        for method, target, *rest in asks:
            self.sent.clear()
            with self.subTest(method=method, target=target, rest=rest):
                status, answer, *_ = self.ask(method, target, *rest)
                self.assertEqual((status, self.sent, answer["error"]), (403, [], "refused"))
                self.assertEqual(self.lines[-1]["decision"], "refused")

    def test_no_way_to_another_repository(self):
        self.refused(*[("GET", target) for target in (
            "/api/v1/repos/example-org/agents", "/api/v1/repos/example-org/app/../agents", "/api/v1/repos/example-org/app%2F..%2Fagents", "/api/v1/repos/example-org/app/%2e%2e/agents",
            "/api/v1/repos/example-org/app/pulls/../../agents", "/api/v1/repos/example-org%2Fagents/app", "//api/v1/repos/example-org/app", "/api/v1//repos/example-org/app",
            "/api/v1/repos/example-org/app/contents/a/../../../agents", "/api/v1/repos/example-org/app/contents/a%2F..%2F..%2F..%2Fagents", "/api/v1/repos/other/app",
            "/api/v1/repos/example-org/app/branches/..%2F..%2Fagents", "/api/v1/repos/example-org/app/branches/a%2F..%2Fb", "/api/v1/repos/example-org/app/branches/%252e%252e",
            f"/api/v1/repos/example-org/app/compare/{A}...other:{A}", "/api/v1/repos/search", "/api/v1/repositories/1", "/api/v1/orgs/example-org/repos", "/api/v1/admin/users",
            "/api/v1/users/ghost-builder/tokens", "/api/v1/user", "/api/v1/orgs/other/labels", "/api/v1/repos/example-org/app/keys", "/api/v1/repos/example-org/app/hooks",
            "/api/v1/repos/example-org/app/actions/secrets", "/example-org/app", "/api/v1/repos/example-org/app#x", "/api/v1/repos/example-org/app?")])

    def test_no_change_of_a_repository_and_no_merge(self):
        new = {"name": "agents", "new_owner": "example-org"}
        self.refused(("PATCH", HOME, {"name": "agents"}), ("DELETE", HOME), ("POST", HOME + "/transfer", new), ("POST", HOME + "/forks", {"organization": "x"}), ("POST", HOME + "/rename", new),
                     ("POST", HOME + "/pulls/3/merge", {"Do": "merge"}), ("POST", HOME + "/pulls/3/update"), ("PUT", HOME + "/collaborators/x", {}), ("POST", HOME + "/mirror-sync"),
                     ("PUT", HOME + "/contents/a", {"content": "x"}), ("POST", HOME + "/git/refs", {}), ("POST", HOME + "/branches", {"new_branch_name": "x", "old_ref_name": A}),
                     ("DELETE", HOME + "/branches/agent%2Fissue-1"), ("POST", "/api/v1/user/repos", new), ("POST", "/api/v1/repos/migrate", new),
                     ("POST", "/api/v1/users/ghost-builder/tokens", {"name": "x", "scopes": ["write:repository"]}), ("DELETE", "/api/v1/users/ghost-builder/tokens/x"))

    def test_a_label_comes_off_by_its_number_or_its_name(self):
        for asked, sent in (("12", "12"), ("agent-ready", "agent-ready"), ("schedule%3Anightly", "schedule%3Anightly"), ("%61gent%20ready", "agent%20ready")):
            self.sent.clear()
            self.assertEqual(self.ask("DELETE", HOME + "/issues/3/labels/" + asked)[0], 200, asked)
            self.assertTrue(self.sent[0][1].endswith(HOME + "/issues/3/labels/" + sent), self.sent[0][1])
        for keep in ([], [4, 12]):
            self.assertEqual(self.ask("PUT", HOME + "/issues/3/labels", {"labels": keep})[0], 200)
        self.refused(*[("PUT", HOME + "/issues/3/labels", body) for body in ({"labels": ["agent-ready"]}, {"labels": [True]}, {"labels": 4}, {}, {"labels": [4], "x": 1})])
        self.refused(*[("DELETE", HOME + "/issues/3/labels" + rest) for rest in ("", "/", "/..", "/.", "/%2E%2E", "/a%2Fb", "/a/b", "/%252e%252e", "/a%5Cb", "/a%3Fb", "/a%23b", "/a%00b", "/a%0Ab", "/%C3%A9", "/a?x=1", "/" + "a" * 101)],
                     ("DELETE", HOME + "/issues/3/labels/agent-ready", {"x": 1}), ("DELETE", HOME + "/labels/agent-ready"))

    def test_each_field_of_a_body_is_on_the_list(self):
        pull = {"head": "Example-Org-work:agent/issue-7", "base": "main", "title": "t", "body": "b"}
        self.assertEqual(self.ask("POST", HOME + "/pulls", pull)[0], 200)
        for state in ("closed", "open"):          # `again` closes one and opens it, for its checks once more
            self.assertEqual(self.ask("PATCH", HOME + "/pulls/3", {"state": state})[0], 200)
        self.refused(*[("POST", HOME + "/pulls", {**pull, **more}) for more in (
            {"head": "other:agent/issue-7"}, {"head": "example-org/agents:main"}, {"head": "Example-Org-work:../x"}, {"assignee": "x"}, {"base": 3}, {"title": "x" * 300}, {"head": None})],
            ("POST", HOME + "/pulls", {k: v for k, v in pull.items() if k != "base"}), ("POST", HOME + "/pulls", b'{"head":"a","head":"b","base":"main","title":"t","body":"b"}'),
            ("POST", HOME + "/pulls", b"[]"), ("POST", HOME + "/pulls", b"\xff"), ("POST", HOME + "/pulls?x=1", pull), ("GET", HOME + "/pulls", pull),
            ("PATCH", HOME + "/pulls/3", {"state": "merged"}), ("PATCH", HOME + "/pulls/3", {"state": "closed", "base": "x"}), ("PATCH", HOME + "/issues/3", {}),
            ("PATCH", HOME + "/issues/3", {"title": "x"}), ("POST", HOME + "/issues", {"title": "t", "body": "b", "milestone": "1"}), ("POST", HOME + "/issues", {"title": "t", "body": "b", "due_date": "2026-12-31"}),
            ("PATCH", WORK + "/issues/3", {"state": "closed"}), ("POST", HOME + "/issues/3/comments", {"body": "x", "updated_at": "2020-01-01T00:00:00Z"}),
            ("POST", HOME + "/issues/3/labels", {"labels": [True]}), ("POST", HOME + "/issues/3/labels", {"labels": [{"id": 1}]}))

    def test_an_approval_is_a_ghosts_and_no_name_is_taken_that_isnt_on_the_list(self):
        review = {"event": "APPROVED", "body": "ok", "commit_id": A}
        self.assertEqual(self.ask("POST", HOME + "/pulls/3/reviews", review, "ghost-reviewer")[0], 200)
        self.refused(("POST", HOME + "/pulls/3/reviews", review), ("POST", HOME + "/pulls/3/reviews", {**review, "event": "REQUEST_CHANGES"}, "ghost-reviewer"),
                     *[("GET", HOME + "/pulls", None, who) for who in ("ghost-lead", "owner", "forge-engine", "ghost-reviewer ", "Ghost-Reviewer")])

    def test_a_start_names_the_workflow_main_and_words(self):
        there = HOME + "/actions/workflows/tick.yml/dispatches"
        self.assertEqual([self.ask("POST", there, body)[0] for body in ({"ref": "main"}, {"ref": "refs/heads/main", "inputs": {"run_id": "7"}, "return_run_info": True})], [200, 200])
        self.refused(("POST", there, {"ref": "agent/x"}), ("POST", there, {"ref": "main", "inputs": {"run_id": {"b": 1}}}), ("POST", there, {"ref": "main", "inputs": {"another": "7"}}), ("POST", there, {"ref": "main"}, "ghost-builder"),
                     ("POST", there.replace("tick.yml", "work.yml"), {"ref": "main"}), ("POST", there.replace("tick.yml", "..%2Ftick.yml"), {"ref": "main"}),
                     ("POST", WORK + "/actions/workflows/tick.yml/dispatches", {"ref": "main"}))

    def test_parameters_are_known_and_come_once(self):
        self.refused(*[("GET", HOME + rest) for rest in ("/pulls?state=open&state=all", "/pulls?sudo=root", "/pulls?access_token=x", "/pulls?state=", "/pulls?state", "/issues?q=x",
                                                         "/pulls/3/reviews?limit=5&limit=6", "/actions/runs?workflow_id=../x", "?sudo=root")])

    def test_what_was_asked_is_logged_when_it_writes(self):
        self.ask("GET", HOME + "/pulls")
        self.assertEqual(self.lines, [])
        self.ask("POST", HOME + "/issues/3/comments", {"body": "a company's words"}, "ghost-builder")
        self.assertEqual(self.lines, [{"event": "forge_door", "decision": "answered", "what": "write_comment", "status": 200, "repository": "Example-Org/app", "user": "ghost-builder",
                                       "pod": "agent-broker-1", "remote": "192.0.2.9"}])

    def test_the_forges_answer(self):
        self.answer = (404, b'{"message": "no"}')
        self.assertEqual(self.ask("GET", HOME + "/pulls/3"), (404, b'{"message": "no"}', {"X-Total-Count": "7"}))
        for answer in ((307, b"elsewhere"), (401, b"wrong password"), OSError("away")):
            self.answer = answer
            self.assertEqual(self.ask("PATCH", HOME + "/pulls/3", {"state": "closed"})[:2], (502, b"{}"), "sent elsewhere, refused itself or away: no answer")
        with self.assertRaises(OSError):
            forgedoor.through(lambda: (502, b""))()


class Config(unittest.TestCase):
    def test_every_part_is_needed_and_held(self):
        self.assertEqual(config().repositories, ("Example-Org/app",))
        for bad in ({"business": "other"}, {"repositories": []}, {"repositories": ["a/b/c"]}, {"repositories": ["x-work/app"]}, {"repositories": "a/b"}, {"workflows": {"../x.yml": []}}, {"workflows": ["tick.yml"]}, {"workflows": {"tick.yml": "all"}},
                    {"ghosts": ["forge-engine"]}, {"until": "soon"}, {"until": "2027-02-30"}, {"caller": {"namespace": "x"}}, {"more": 1},
                    {"caller": {**CONFIG["caller"], "audience": "x"}}):
            with self.subTest(bad=bad), self.assertRaises(forgedoor.DoorConfigError):
                config(**bad)

    def test_the_callers_side(self):
        def parsed(**entry):
            return relay.parse_events_config(json.dumps({"relay": "https://events.example.org", "businesses": {"acme": {"sources": [], **entry}}}), {"acme"})
        url = "http://agent-broker.agent-broker.svc.cluster.local:8094"
        found = parsed(forge_door=url, forge_work=["example-org/app"])
        self.assertEqual((found.forges, found.doors, found.forge_repos), ({"acme": url}, ("acme",), {"acme": ("example-org/app",)}))
        self.assertEqual(parsed().doors, ())
        for bad in ({"forge_door": url}, {"forge_door": url, "forge_work": True}, {"forge_door": url.replace("8094", "8080"), "forge_work": ["a/b"]},
                    {"forge_door": "http://elsewhere:8094", "forge_work": ["a/b"]}, {"forge_door": url, "forge": FORGE, "mirror": "x", "forge_work": ["a/b"]}):
            with self.subTest(bad=bad), self.assertRaises(relay.EventsConfigError):
                parsed(**bad)

    def test_through_a_door_a_run_gets_no_git(self):
        tokens = forgetokens.ForgeTokens({"acme": "x"}, "/nowhere", repos={"acme": ("example-org/app",)}, doors=("acme",))
        self.assertEqual((tokens.on("acme", "example-org/app"), tokens.works("acme", "example-org/app"), tokens.mint("acme", "ghost-builder", 1.0, "1.1")), (True, False, ("", "", "off")))


class Port(DoorCase):
    """The broker's side: a port only with the file, and the whole way over it."""

    def setUp(self):
        super().setUp()
        self.broker = types.SimpleNamespace(settings=types.SimpleNamespace(businesses=[types.SimpleNamespace(name="acme")]), log=lambda **line: self.lines.append(line))
        self.events = relay.EventsConfig("", forges={"acme": FORGE})
        self.path = os.path.join(self.dir.name, "forge-door.json")

    def open(self, events=None):
        return broker.forge_door_listener(self.broker, events or self.events, self.path, "127.0.0.1", 0)

    def test_no_file_no_port(self):
        with unittest.mock.patch.object(broker, "Server", side_effect=AssertionError("a port was opened")):
            self.assertIsNone(self.open())
            self.assertIsNone(broker.forge_door_listener(self.broker, self.events, "", "127.0.0.1"))
        self.assertEqual(self.lines, [])

    def test_only_beside_a_forge_of_its_own(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(CONFIG, handle)
        for events in (relay.EventsConfig(""), relay.EventsConfig("", forges={"acme": "x"}, doors=("acme",))):
            with self.assertRaises(forgedoor.DoorConfigError):
                self.open(events)

    def test_the_whole_way_over_the_port(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(CONFIG, handle)
        listener = self.open()
        listener.app = self.door
        threading.Thread(target=listener.serve_forever, daemon=True).start()
        self.addCleanup(listener.server_close)
        self.addCleanup(listener.shutdown)
        with socket.create_connection(listener.server_address, timeout=5) as raw:
            raw.sendall(b"POST /api/v1/user HTTP/1.1\r\nContent-Length: 999999\r\n\r\n")
            self.assertIn(b" 413 ", raw.recv(200))
        self.assertEqual((self.lines[-1]["decision"], self.lines[-1]["reason"], self.lines[-1]["status"]), ("refused", "body too large", 413))
        os.makedirs(os.path.join(self.dir.name, "callers", "sandbox"))
        for name, value in (("username", "forge-engine"), ("password", OWN)):
            with open(os.path.join(self.dir.name, "callers", "sandbox", name), "w", encoding="ascii") as handle:
                handle.write(value)
        tokens = forgetokens.ForgeTokens({"sandbox": f"http://127.0.0.1:{listener.server_address[1]}"}, os.path.join(self.dir.name, "callers"), doors=("sandbox",),
                                         repos={"sandbox": ("example-org/app",)}, home_of=lambda _b, _r: "forge")
        self.answer = (200, b'[{"number": 3}]')
        self.assertEqual(tokens._read("sandbox", "/repos/example-org/app/pulls?state=open&limit=50&page=1"), ([{"number": 3}], ""))
        self.assertEqual(tokens._send("sandbox", "PATCH", "/repos/example-org/app/pulls/3", {"state": "closed"})[0], 200)
        self.assertEqual(tokens._send("sandbox", "GET", "/repos/example-org/agents/pulls")[0], 403)
        self.assertEqual([(m, u) for m, u, *_ in self.sent], [("GET", FORGE + HOME + "/pulls?state=open&limit=50&page=1"), ("PATCH", FORGE + HOME + "/pulls/3")])
        answer, _why = tokens.read("sandbox", test_forge_reads.forgereads.parse({"schema": 1, "path": "repos/example-org/app/pulls"}, "example-org"))
        self.assertEqual(json.loads(answer), {"schema": 1, "status": 200, "total": "7", "answer": [{"number": 3}]})


class ThroughTheDoor:
    """A test case of the broker's own whose forge is asked through the door."""

    def setUp(self):
        super().setUp()
        self.refusals = []
        entry = {**CONFIG, "business": "example", "repositories": [f"{test_forge_pr.OWNER}/app"], "until": "2099-01-01"}
        door = forgedoor.Door(forgedoor.parse_door_config(json.dumps(entry), {"example"}), self.tokens.urls["example"], self.forge_dir, Anyone(),
                              lambda **line: self.refusals.append(line) if line["decision"] == "refused" else None, lambda: self.now)
        self.tokens.doors = frozenset({"example"})
        forge = self.tokens.http

        def asked(method, url, headers, body, timeout=0):
            parts = urllib.parse.urlsplit(url)
            door.http = forge
            door.fetch = getattr(self, "door_fetch", None) or (lambda u, h, t=0: (lambda a: (a[0], "", a[1]))(forge("GET", u, h, None, t)))
            status, raw, *more = door.handle(method, parts.path + (f"?{parts.query}" if parts.query else ""), {k.lower(): v for k, v in headers.items()}, "", body or b"")
            return status, raw if isinstance(raw, bytes) else json.dumps(raw).encode() if raw else b"", (more or [{}])[0]
        self.asked = asked
        self.tokens.http = forgedoor.through(lambda *a: asked(*a)[:2])

    def tearDown(self):
        self.assertEqual(self.refusals, [], "what the broker does is on the list")
        super().tearDown()


class Anyone:
    def review(self, _token, _site):
        return {"pod_name": "p", "pod_uid": "u"}, None


class PullRequests(ThroughTheDoor, test_forge_pr.Route):
    """Act's opens, closes, landings and drops."""


class Tickets(ThroughTheDoor, test_forge_issue.Writes):
    """What a run or the tick writes on a ticket (forgewrites.py)."""
    test_one_businesss_keys_never_meet_anothers = None      # asks a repository this door doesn't have


class OrgLabels(ThroughTheDoor, test_forge_org_labels.OrgFirst, test_forge_org_labels.Round2):
    """The organisation's labels: put on and taken off by its number and its name."""


class Reads(ThroughTheDoor, test_forge_reads.Reads):
    """The tick's reads."""

    def setUp(self):
        super().setUp()

        def forge(url, headers, timeout=0):
            if url.endswith("/api/v1/user"):
                return self.reader
            self.calls.append((url, headers))
            if isinstance(self.said, Exception):
                raise self.said
            return self.said
        self.door_fetch, self.asks = forge, 0

        def door(url, headers, timeout=0):
            self.asks += 1
            status, raw, more = self.asked("GET", url, headers, None)
            return status, more.get("X-Total-Count", ""), raw
        self.tokens.read = lambda business, asked, **more: forgetokens.ForgeTokens.read(self.tokens, business, asked, http=forgedoor.through(door), **more)

    def test_the_door_is_what_is_asked(self):
        self.ask("repos/example-org/app/issues", limit="1000", state="all")
        self.assertEqual((self.asks, len(self.calls)), (1, 1))


class Clock(test_tick_clock.Clock):
    """The tick's clock (tickclock.py): the sandbox's broker starts its tick through the door."""

    def setUp(self):
        super().setUp()
        with open(os.path.join(self.folder, "example", "username"), "w", encoding="ascii") as handle:
            handle.write(forgedoor.ENGINE)
        self.refusals, repository = [], test_tick_clock.switch.REPO
        entry = {**CONFIG, "business": "example", "repositories": [repository], "until": "2099-01-01"}

        def fetch(url, headers, timeout=0):
            status, raw = forge("GET", url, headers, None, timeout)
            return status, "", raw
        door, forge = forgedoor.Door(forgedoor.parse_door_config(json.dumps(entry), {"example"}), test_tick_clock.API, self.folder, Anyone(),
                                     lambda **line: self.refusals.append(line) if line["decision"] == "refused" else None, lambda: self.now,
                                     http=lambda *a: forge(*a), fetch=fetch), self.clock.http

        def asked(method, url, headers, body, timeout=0):
            parts = urllib.parse.urlsplit(url)
            status, raw, *_more = door.handle(method, parts.path + (f"?{parts.query}" if parts.query else ""), {k.lower(): v for k, v in headers.items()}, "", body or b"")
            return status, raw if isinstance(raw, bytes) else json.dumps(raw).encode() if raw else b""
        self.clock.http = forgedoor.through(asked)

    def tearDown(self):
        self.assertEqual(self.refusals, [], "what the clock does is on the list")
        super().tearDown()


if __name__ == "__main__":
    unittest.main()
