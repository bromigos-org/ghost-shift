"""The lab's pin bot's tokens (broker/labpins.py; docs/lab-pins.md): only the
configured workflow of the lab's infrastructure repository, by its identity
token, gets two tokens a round: its lab-pins App's for that one repository
with Contents and Pull requests: write, and its events App's for the source
repositories, read-only. Nothing here touches the network: GitHub is a fake.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import labpins  # noqa: E402
import test_broker  # noqa: E402
from test_broker import NOW, Case, claims, sign  # noqa: E402

LAB, LAB_ID, OWNER_ID = "example-org/lab", "3000003", test_broker.OWNER_ID
PINS = f"{LAB}/.github/workflows/lab-follows-main.yml@refs/heads/master"
CONFIG = {"business": "example", "repository": LAB, "repository_id": LAB_ID, "repository_owner_id": OWNER_ID, "default_branch": "master",
          "workflow": ".github/workflows/lab-follows-main.yml", "reads": ["example-org/engine", "example-org/app", LAB]}
WRITE, READ = "ghs_" + "w" * 36, "ghs_" + "r" * 36


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def pin_claims(**changes) -> dict:
    """The pin workflow's job: the lab's repository, its default branch, its schedule, the lab's runner, no environment."""
    base = {"sub": f"repo:{LAB}:ref:refs/heads/master", "repository": LAB, "repository_id": LAB_ID, "ref": "refs/heads/master",
            "workflow": "lab-follows-main", "event_name": "schedule", "workflow_ref": PINS, "job_workflow_ref": PINS, "run_id": "888001",
            "environment": None}
    base.update(changes)
    return claims(**base)


def iso(t):
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.answers = {}

    def __call__(self, method, url, headers, body, timeout):
        path = url.replace("https://api.github.com", "")
        self.calls.append((method, path, headers.get("Authorization", "")[:16], json.loads(body) if body else None))
        if path in self.answers:
            return self.answers[path]
        if method == "POST" and path == "/app/installations/111/access_tokens":
            asked = json.loads(body)
            return 201, json.dumps({"token": WRITE, "expires_at": iso(NOW + 3600), "account": {"login": "example-org"},
                                    "permissions": dict(asked["permissions"], metadata="read"),
                                    "repositories": [{"name": n} for n in asked["repositories"]]}).encode()
        if method == "POST" and path == "/repos/example-org/lab/dispatches":
            return 204, b""
        if method == "GET" and path == "/orgs/example-org/installation":
            return 200, json.dumps({"id": 222}).encode()
        if method == "POST" and path == "/app/installations/222/access_tokens":
            asked = json.loads(body)
            return 201, json.dumps({"token": READ, "expires_at": iso(NOW + 3600), "account": {"login": "example-org"},
                                    "permissions": asked["permissions"], "repositories": [{"name": n} for n in asked["repositories"]]}).encode()
        return 404, b'{"message":"Not Found"}'


class LabPins(Case):
    def setUp(self):
        super().setUp()
        self.apps = {}
        for kind, values in (("pins", {"github_app_id": "4001", "github_app_installation_id": "111", "github_app_private_key": "a stand-in"}),
                             ("events", {"github_app_id": "4002", "github_app_private_key": "a stand-in"})):
            base = os.path.join(self.dir.name, f"{kind}-app")
            os.makedirs(os.path.join(base, "example"))
            for name, value in values.items():
                with open(os.path.join(base, "example", name), "w", encoding="ascii") as handle:
                    handle.write(value)
            self.apps[kind] = base
        self.github = FakeGitHub()
        config = labpins.parse_lab_pins_config(json.dumps(CONFIG), {"example", "empty"})
        self.broker.lab_pins = labpins.LabPinsDesk(config, self.apps["pins"], self.apps["events"], send=self.github,
                                                   jwt=lambda app_id, key, now: f"jwt-{app_id}")

    def ask(self, token=None):
        headers = {"authorization": f"Bearer {token if token is not None else sign(pin_claims())}"}
        return self.broker.handle("POST", "/v1/lab-pins/token", headers, "192.0.2.70", b"")

    def test_the_pin_workflow_gets_its_two_tokens(self):
        status, body = self.ask()
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual((body["write_token"], body["read_token"], body["repository"]), (WRITE, READ, LAB))
        mints = [c for c in self.github.calls if c[1].endswith("/access_tokens")]
        self.assertEqual(mints[0][2], "Bearer jwt-4001")
        self.assertEqual(mints[0][3], {"repositories": ["lab"], "permissions": {"contents": "write", "pull_requests": "write"}})
        self.assertEqual(mints[1][2], "Bearer jwt-4002")
        self.assertEqual(mints[1][3]["repositories"], ["engine", "app", "lab"])
        self.assertTrue(all(v == "read" for v in mints[1][3]["permissions"].values()))
        # Minted every round, never kept; the events App's installation is found once.
        self.assertEqual(self.ask()[0], 200)
        self.assertEqual(len([c for c in self.github.calls if c[1].endswith("/access_tokens")]), 4)
        self.assertEqual(len([c for c in self.github.calls if c[1] == "/orgs/example-org/installation"]), 1)

    def test_only_that_workflow_by_its_identity(self):
        for other in (claims(), pin_claims(event_name="push"), pin_claims(environment="agents"), pin_claims(runner_environment="github-hosted"),
                      pin_claims(ref="refs/heads/feature", job_workflow_ref=PINS.replace("master", "feature"), workflow_ref=PINS.replace("master", "feature")),
                      pin_claims(job_workflow_ref=PINS.replace("lab-follows-main", "validate"), workflow_ref=PINS.replace("lab-follows-main", "validate")),
                      pin_claims(workflow_ref=PINS.replace("lab-follows-main", "other")), pin_claims(repository_id="9"),
                      pin_claims(repository_owner_id="9"), pin_claims(repository="example-org/other"), pin_claims(aud="someone-else")):
            self.assertEqual(self.ask(sign(other))[0], 403, other)
        self.assertEqual(self.broker.handle("POST", "/v1/lab-pins/token", {}, "192.0.2.70", b"")[0], 403)
        self.assertEqual(self.broker.handle("GET", "/v1/lab-pins/token", {}, "192.0.2.70", b"")[0], 405)
        self.assertFalse([c for c in self.github.calls if c[1].endswith("/access_tokens")], "a refused job costs no mint")

    def test_one_identity_token_once(self):
        token = sign(pin_claims())
        self.assertEqual(self.ask(token)[0], 200)
        self.assertEqual(self.ask(token)[0], 403)
        self.assertEqual(self.lines[-1]["reason"], "replayed_token")

    def test_github_giving_more_or_elsewhere_is_refused(self):
        for answer in ({"permissions": {"contents": "write", "pull_requests": "write", "workflows": "write"}, "repositories": [{"name": "lab"}]},
                       {"permissions": {"contents": "write", "pull_requests": "write"}, "repositories": [{"name": "lab"}, {"name": "x"}]},
                       {"permissions": {"contents": "write", "pull_requests": "write"}, "repositories": [{"name": "lab"}], "account": {"login": "other"}}):
            self.github.answers["/app/installations/111/access_tokens"] = (201, json.dumps(dict({"token": WRITE, "expires_at": iso(NOW + 3600)}, **answer)).encode())
            status, body = self.ask()
            self.assertEqual(status, 503)
            self.assertIn(body["reason"], ("other_permissions", "other_repositories", "other_account"))
            self.assertNotIn(WRITE, json.dumps(body))

    def test_no_app_or_no_install_is_unavailable_and_no_config_is_no_route(self):
        os.remove(os.path.join(self.apps["pins"], "example", "github_app_installation_id"))
        self.assertEqual(self.ask(), (503, {"error": "unavailable", "reason": "lab_pins_app_not_installed"}))
        os.remove(os.path.join(self.apps["pins"], "example", "github_app_id"))
        self.assertEqual(self.ask()[1]["reason"], "lab_pins_app_no_app")
        self.broker.lab_pins.config = None
        self.assertEqual(self.ask()[0], 404)

    def test_no_line_holds_a_token(self):
        self.ask()
        text = json.dumps(self.lines)
        self.assertNotIn(WRITE, text)
        self.assertNotIn(READ, text)
        self.assertIn("minted", text)

    def test_the_configuration_is_read_strictly(self):
        for bad in (dict(CONFIG, business="nobody"), dict(CONFIG, reads=["other-org/x"]), dict(CONFIG, reads=[]), dict(CONFIG, extra=1),
                    dict(CONFIG, workflow="lab.yml"), {k: v for k, v in CONFIG.items() if k != "reads"}):
            with self.assertRaises(labpins.LabPinsConfigError):
                labpins.parse_lab_pins_config(json.dumps(bad), {"example"})

    def test_the_keeper_starts_the_round_with_a_token_for_that_one_call(self):
        lines = []
        keeper = labpins.PinKeeper(self.broker.lab_pins, log=lambda **f: lines.append(f), clock=lambda: NOW)
        self.assertEqual(keeper.once(), "dispatched")
        mint, dispatch = self.github.calls
        self.assertEqual(mint[3], {"repositories": ["lab"], "permissions": {"contents": "write"}})
        self.assertEqual((dispatch[0], dispatch[1], dispatch[2], dispatch[3]),
                         ("POST", "/repos/example-org/lab/dispatches", "Bearer " + WRITE[:9], {"event_type": "lab-follows-main"}))
        self.assertEqual(lines, [{"event": "lab_pins_keeper", "result": "dispatched"}])
        self.assertNotIn(WRITE, json.dumps(lines))
        # The round the dispatch starts is answered like the schedule's.
        self.assertEqual(self.ask(sign(pin_claims(event_name="repository_dispatch")))[0], 200)
        os.remove(os.path.join(self.apps["pins"], "example", "github_app_id"))
        self.assertEqual(keeper.once(), "lab_pins_app_no_app")
        self.broker.lab_pins.config = None
        self.assertIsNone(labpins.PinKeeper(self.broker.lab_pins, log=lambda **f: None).start(), "no configuration: no keeper")

    def test_the_receiver_asks_whether_the_app_is_held(self):
        token = "t" * 40
        path = os.path.join(self.dir.name, "stop_token")
        with open(path, "w", encoding="ascii") as handle:
            handle.write(token)
        self.broker.egress.send = lambda m, u, h, b, t: (200, json.dumps({"slug": "example-lab-pins", "name": "example lab pins"}).encode()) \
            if u.endswith("/app") else (200, json.dumps([{"id": 111, "account": {"login": "example-org"}, "repository_selection": "selected",
                                                          "permissions": {"contents": "write"}}]).encode())
        import egress
        real = egress.app_jwt
        egress.app_jwt = lambda app_id, key, now: f"jwt-{app_id}"
        try:
            status, body = self.broker.github_held(f"Bearer {token}", json.dumps({"business": "example", "org": "example-org", "kind": "lab-pins"}).encode(),
                                                   "192.0.2.80", path)
        finally:
            egress.app_jwt = real
        self.assertEqual(status, 200, body)
        self.assertEqual((body["held"], body["slug"], body["installation"]), (True, "example-lab-pins", 111))


if __name__ == "__main__":
    unittest.main()
