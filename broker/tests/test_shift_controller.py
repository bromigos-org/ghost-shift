"""The shift controller in the broker (shiftcontroller.py; docs/shift-controller.md):
its pod proves itself with its projected ServiceAccount token (a stand-in
TokenReview), and in shadow it gets its read token, the store's ledgers and
runs, and its own bell, and nothing else; the heartbeat's bell is never one it
takes. The API server, the store and GitHub are stand-ins. No network.

Run: python3 -m unittest discover -s broker/tests -v
"""

import base64
import json
import os
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import shiftcontroller  # noqa: E402
import test_broker  # noqa: E402
import webhook  # noqa: E402
from test_broker import sign, tick_claims  # noqa: E402
from test_session_grant import APPEND, RELAY_TOKEN, SessionCase  # noqa: E402

AUDIENCE = "agent-broker-example-controller"
POD = "shift-controller-7d9f-abcde"
UID = "0f6c1a2b-3c4d-4e5f-8a9b-0c1d2e3f4a5b"
OWN = "broker-own-sa-token-" + "z" * 20


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def projected(name: str) -> str:
    """A stand-in projected token: the cluster as its issuer, never GitHub."""
    body = base64.urlsafe_b64encode(json.dumps({"iss": "https://kubernetes.default.svc.cluster.local", "sub": name}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJSUzI1NiJ9.{body}.signature-{name}"


CONTROLLER = projected("controller")
DESK = projected("desk")
UNBOUND = projected("unbound")


def review_answer(sa="shift-controller", ns="shift-controller-example", audiences=(AUDIENCE,), bound=True):
    user = {"username": f"system:serviceaccount:{ns}:{sa}", "uid": "x"}
    if bound:
        user["extra"] = {"authentication.kubernetes.io/pod-name": [POD], "authentication.kubernetes.io/pod-uid": [UID]}
    return {"status": {"authenticated": True, "audiences": list(audiences), "user": user}}


class FakeApiServer:
    def __init__(self):
        self.calls, self.down = 0, False
        self.answers = {CONTROLLER: review_answer(), DESK: review_answer(sa="desk", ns="business-example"), UNBOUND: review_answer(bound=False)}

    def __call__(self, url, headers, body, timeout):
        assert url.endswith("/apis/authentication.k8s.io/v1/tokenreviews"), url
        assert headers["Authorization"] == f"Bearer {OWN}"
        if self.down:
            raise OSError("connection refused")
        self.calls += 1
        spec = json.loads(body)["spec"]
        answer = self.answers.get(spec["token"])
        if answer is None:
            return 201, json.dumps({"status": {"authenticated": False}}).encode()
        answer = json.loads(json.dumps(answer))
        answer["status"]["audiences"] = [a for a in answer["status"]["audiences"] if a in spec["audiences"]]
        return 201, json.dumps(answer).encode()


class FakeGitHub:
    def __init__(self, clock):
        self.clock = clock
        self.mints, self.permissions, self.account = [], dict(shiftcontroller.READ_PERMISSIONS), "example-org"
        # The events App's installation (GET /orgs/<owner>/installation), as GitHub answers it.
        self.installed = dict(shiftcontroller.READ_PERMISSIONS, actions="write", actions_variables="read")
        self.reads = 0

    def __call__(self, method, url, headers, body, timeout, limit=None):
        assert headers["Authorization"] == "Bearer app-jwt"
        if url.endswith("/orgs/example-org/installation"):
            assert method == "GET" and body is None
            self.reads += 1
            return 200, json.dumps({"id": 4242, "account": {"login": "example-org"}, "permissions": self.installed}).encode()
        assert method == "POST" and url.endswith("/app/installations/4242/access_tokens"), url
        asked = json.loads(body)
        self.mints.append(asked)
        assert "repositories" not in asked, "every repository the installation holds"
        if any(shiftcontroller._LEVELS.get(self.installed.get(k, ""), 0) < shiftcontroller._LEVELS[v] for k, v in asked["permissions"].items()):
            return 422, b'{"message": "The permissions requested are not granted to this installation."}'
        return 201, json.dumps({"token": "ghs_" + "r" * 36, "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock() + 3600)), "permissions": self.permissions,
                                "account": {"login": self.account}, "repository_selection": "selected"}).encode()


class Controller(SessionCase):
    def setUp(self):
        super().setUp()
        self.store_calls = []

        def send(url, headers, body, timeout):
            self.store_calls.append(url)
            return 200, json.dumps({"schema": 1, "ledger": "runs", "lines": [], "next": 0, "more": False, "check": {}}).encode()

        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, send)
        own = os.path.join(self.dir.name, "sa-token")
        with open(own, "w", encoding="ascii") as handle:
            handle.write(OWN)
        app = os.path.join(self.dir.name, "events-app", "example")
        os.makedirs(app)
        for name, value in (("github_app_id", "12345"), ("github_app_private_key", "not a key: the fake JWT maker never reads it")):
            with open(os.path.join(app, name), "w", encoding="ascii") as handle:
                handle.write(value + "\n")
        config = shiftcontroller.parse_controller_config(json.dumps({"businesses": {"example": {"namespace": "shift-controller-example",
                                                                                               "owner": "example-org"}}}), {"example"})
        self.api, self.github = FakeApiServer(), FakeGitHub(lambda: self.now)
        self.broker.controller = shiftcontroller.ControllerDesk(
            shiftcontroller.ControllerConfig(config.sites, config.api_server, own, ""), os.path.dirname(app), send=self.github,
            jwt=lambda app_id, key, now: "app-jwt", review_send=self.api, clock=lambda: self.now)

    def post(self, path, body, token):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", path, {"authorization": f"Bearer {token}"}, "192.0.2.40", raw)

    def last(self, event):
        return [line for line in self.lines if line.get("event") == event][-1]

    def test_the_config(self):
        site = self.broker.controller.config.sites["example"]
        self.assertEqual((site.service_account, site.audience, site.mode), ("shift-controller", AUDIENCE, "shadow"))
        for bad in ({"businesses": {"other": {"namespace": "x", "owner": "o"}}}, {"businesses": {"example": {"namespace": "x", "owner": "o", "mode": "act"}}},
                    {"businesses": {"example": {"namespace": "x", "owner": "o", "audience": "kubernetes"}}},
                    {"businesses": {"example": {"namespace": "x"}}}, {"businesses": {"example": {"namespace": "x", "owner": "o", "token": "t"}}}):
            with self.assertRaises(shiftcontroller.ControllerConfigError, msg=bad):
                shiftcontroller.parse_controller_config(json.dumps(bad), {"example"})

    def test_its_read_token_once_an_hour(self):
        status, answer = self.post(shiftcontroller.TOKEN_ROUTE, b"", CONTROLLER)
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(answer["permissions"], shiftcontroller.READ_PERMISSIONS)
        self.assertEqual(self.github.mints, [{"permissions": shiftcontroller.READ_PERMISSIONS}])
        line = self.last("controller_token")
        self.assertEqual((line["decision"], line["controller"], line["business"]), ("minted", POD, "example"))
        self.assertNotIn("ghs_", json.dumps(self.lines), "never a token in the log")
        self.assertEqual(self.post(shiftcontroller.TOKEN_ROUTE, b"", CONTROLLER)[1]["token"], answer["token"])
        self.assertEqual((len(self.github.mints), self.last("controller_token")["decision"]), (1, "kept"))
        self.assertEqual(self.api.calls, 1, "a token's review is remembered a minute")

    def test_the_mint_asks_exactly_the_tick_s_reads_of_every_repository(self):
        """The request's shape, pinned: one GET of the owner's installation, then
        one POST to its access_tokens whose body is exactly the read
        permissions (no `repositories`: all the installation holds)."""
        self.assertEqual(self.post(shiftcontroller.TOKEN_ROUTE, b"", CONTROLLER)[0], 200)
        self.assertEqual(shiftcontroller.READ_PERMISSIONS, {"actions": "read", "checks": "read", "contents": "read", "issues": "read", "metadata": "read",
                                                            "pull_requests": "read", "statuses": "read"})
        self.assertEqual((self.github.reads, self.github.mints), (1, [{"permissions": shiftcontroller.READ_PERMISSIONS}]))

    def test_an_installation_without_a_permission_names_it_and_the_owners_step(self):
        """2026-12-14: Bromigos's events App, made before control#2849, held no
        Commit statuses; GitHub answered the mint 422 and the controller saw
        only `github_422`. Now it is never asked, and the answer says what."""
        del self.github.installed["statuses"]
        self.assertEqual(self.post(shiftcontroller.TOKEN_ROUTE, b"", CONTROLLER),
                         (503, {"error": "unavailable", "reason": "events_app_lacks_statuses"}))
        line = self.last("controller_token")
        self.assertEqual((line["decision"], line["reason"], line["lacks"], line["step"]),
                         ("unavailable", "events_app_lacks_statuses", ["statuses"], "bromigos connect github --company example --events"))
        self.assertEqual(self.github.mints, [], "a permission it lacks is never asked for")
        # The owner grants it: the next ask reads the installation again and mints.
        self.github.installed["statuses"] = "read"
        self.assertEqual(self.post(shiftcontroller.TOKEN_ROUTE, b"", CONTROLLER)[0], 200)
        self.assertEqual((self.github.reads, len(self.github.mints)), (2, 1))

    def test_what_the_installation_lacks(self):
        lacks = shiftcontroller.installation_lacks
        self.assertEqual(lacks(dict(shiftcontroller.READ_PERMISSIONS)), [])
        self.assertEqual(lacks({"actions": "write", "checks": "read", "contents": "write", "issues": "read", "pull_requests": "read", "statuses": "read"}), [],
                         "more than read is enough; metadata comes with every token")
        self.assertEqual(lacks({"actions": "read", "checks": "read", "contents": "read", "issues": "read", "pull_requests": "read"}), ["statuses"])
        self.assertEqual(lacks(None), ["actions", "checks", "contents", "issues", "pull_requests", "statuses"])

    def test_a_token_with_more_or_another_owner_is_not_handed_out(self):
        self.github.permissions = dict(shiftcontroller.READ_PERMISSIONS, contents="write")
        self.assertEqual(self.post(shiftcontroller.TOKEN_ROUTE, b"", CONTROLLER), (503, {"error": "unavailable", "reason": "other_permissions"}))
        self.github.permissions, self.github.account = dict(shiftcontroller.READ_PERMISSIONS), "someone-else"
        self.assertEqual(self.post(shiftcontroller.TOKEN_ROUTE, b"", CONTROLLER)[1]["reason"], "other_account")

    def test_only_the_controllers_pod(self):
        for token in (DESK, UNBOUND, projected("stranger")):
            self.assertEqual(self.post(shiftcontroller.TOKEN_ROUTE, b"", token)[0], 403, token)
        self.assertEqual(self.github.mints, [])
        # A GitHub token is not a controller's, even the tick's own.
        self.assertEqual(self.post(shiftcontroller.TOKEN_ROUTE, b"", sign(tick_claims()))[0], 403)
        self.api.down = True
        self.assertEqual(self.post(shiftcontroller.TOKEN_ROUTE, b"", projected("later"))[0], 503)

    def test_in_shadow_it_reads_the_ledgers_and_nothing_else(self):
        status, _ = self.post("/v1/sessions/ledger/read", {"schema": 1, "ledger": "runs"}, CONTROLLER)
        self.assertEqual(status, 200, self.lines[-1])
        self.assertTrue(self.store_calls[-1].endswith("/v1/ledger/read"))
        calls = len(self.store_calls)
        for path, body in (("/v1/sessions/ledger", {"schema": 1, "ledger": "runs", "lines": []}), ("/v1/sessions/events", {"events": []}),
                           ("/v1/sessions/held", {"keys": []}), ("/v1/feed", {"schema": 1})):
            self.assertEqual(self.post(path, body, CONTROLLER)[0], 403, path)
        self.assertEqual(len(self.store_calls), calls, "nothing written")
        self.assertEqual(self.broker.handle("GET", "/v1/lead/pending", {"authorization": f"Bearer {CONTROLLER}"}, "x")[0], 403)
        refused = [line for line in self.lines if line.get("reason") == "controller_route_not_allowed"]
        self.assertTrue(refused and all(line["mode"] == "shadow" for line in refused))

    def test_no_config_no_controller(self):
        self.broker.controller = shiftcontroller.ControllerDesk()
        self.assertEqual(self.post(shiftcontroller.TOKEN_ROUTE, b"", CONTROLLER)[0], 404)
        self.assertEqual(self.post("/v1/sessions/ledger/read", {"schema": 1, "ledger": "runs"}, CONTROLLER)[0], 403)

    def test_its_bell_is_its_own(self):
        self.broker.wakes = webhook.Wakes(clock=lambda: self.now, min_seconds=0)
        self.broker.wakes.ring("example", "event")
        self.assertEqual(self.broker.wake(f"Bearer {CONTROLLER}", "x", b""), (200, {"wake": True, "because": ["event"]}))
        self.assertEqual(self.broker.wake(f"Bearer {CONTROLLER}", "x", b""), (200, {"wake": False, "because": []}))
        self.assertTrue(self.broker.wakes.take("example"), "the heartbeat still gets the ring the controller took")
        self.assertEqual(self.broker.wake(f"Bearer {DESK}", "x", b"")[0], 403)


class Listeners(unittest.TestCase):
    def test_each_listener_takes_each_ring_once(self):
        wakes = webhook.Wakes(clock=lambda: 1000.0, min_seconds=0)
        wakes.ring("example", "plane")
        self.assertEqual(wakes.wait("example", 0, listener="controller"), (True, ("plane",)))
        self.assertEqual(wakes.wait("example", 0), (True, ("plane",)))
        self.assertEqual((wakes.take("example"), wakes.take("example", "controller")), (False, False))
        with self.assertRaises(ValueError):
            wakes.take("example", "someone")

    def test_a_waiting_controller_wakes_on_a_ring(self):
        wakes = webhook.Wakes(min_seconds=0)
        got = []
        waiter = threading.Thread(target=lambda: got.append(wakes.wait("example", 5, listener="controller")))
        waiter.start()
        wakes.ring("example", "event")
        waiter.join(5)
        self.assertEqual(got, [(True, ("event",))])

    def test_the_issuer_picks_the_check(self):
        self.assertFalse(shiftcontroller.looks_like_github(CONTROLLER))
        self.assertTrue(shiftcontroller.looks_like_github(sign(tick_claims())))
        self.assertTrue(shiftcontroller.looks_like_github("not-a-jwt"), "anything unreadable goes to GitHub's check, which refuses it")


if __name__ == "__main__":
    unittest.main()
