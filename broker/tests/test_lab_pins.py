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
# GitHub's stateless installation token (`ghs_<app id>_<JWT>`, about 520 characters since its 2026 rollout).
STATELESS = "ghs_6118342_eyJhbGciOiJFUzI1NiJ9." + "eyJpbnN0YWxsYXRpb24i" * 18 + "." + "s1g-N_a" * 20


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

    def __call__(self, method, url, headers, body, timeout, limit=None):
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

    def test_a_stateless_token_is_minted_and_dispatched(self):
        self.assertGreater(len(STATELESS), 500)
        good = json.dumps({"token": STATELESS, "expires_at": iso(NOW + 3600), "account": {"login": "example-org"},
                           "permissions": {"contents": "write", "pull_requests": "write", "metadata": "read"},
                           "repositories": [{"name": "lab"}]}).encode()
        self.github.answers["/app/installations/111/access_tokens"] = (201, good)
        status, body = self.ask()
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(body["write_token"], STATELESS)
        self.assertNotIn(STATELESS, json.dumps(self.lines))
        self.github.answers["/app/installations/111/access_tokens"] = (201, json.dumps(
            {"token": STATELESS, "expires_at": iso(NOW + 3600), "account": {"login": "example-org"}, "permissions": {"contents": "write"},
             "repositories": [{"name": "lab"}]}).encode())
        lines = []
        self.assertEqual(labpins.PinKeeper(self.broker.lab_pins, log=lambda **f: lines.append(f), clock=lambda: NOW).once(), "dispatched")

    def test_each_check_on_githubs_answer_is_named_with_safe_facts_only(self):
        odd = "ghs_" + "a" * 30 + "/+= x\u00e9"
        too_long = "ghs_" + "a" * 5000
        cases = [
            (b"<html>not json</html>", "github_answer_json", {}),
            (json.dumps(["a list"]).encode(), "github_answer_json", {"answer_type": "list"}),
            (json.dumps({"token": WRITE}).encode(), "github_answer_fields", {"fields": {"token": "str", "expires_at": "missing"}}),
            (json.dumps({"token": 7, "expires_at": iso(NOW + 3600)}).encode(), "github_answer_fields", {"fields": {"token": "int", "expires_at": "str"}}),
            (json.dumps({"token": odd, "expires_at": iso(NOW + 3600)}).encode(), "github_answer_token_shape",
             {"token_length": len(odd), "token_prefix": "ghs_", "token_outside": ["equals", "non_ascii", "plus", "slash", "space"]}),
            (json.dumps({"token": too_long, "expires_at": iso(NOW + 3600)}).encode(), "github_answer_token_shape",
             {"token_length": 5004, "token_prefix": "ghs_", "token_outside": []}),
            (json.dumps({"token": "nounderscore" * 3, "expires_at": iso(NOW + 3600)}).encode().replace(b"nounderscore", b"no;underscore"),
             "github_answer_token_shape", {"token_length": 39, "token_prefix": "", "token_outside": ["other_punctuation"]}),
            (json.dumps({"token": WRITE, "expires_at": "2027-01-15T09:00:00.123+00:00"}).encode(), "github_answer_expires",
             {"expires_shape": "9999-99-99T99:99:99.999+99:99"}),
        ]
        for raw, check, facts in cases:
            with self.subTest(check=check, facts=facts):
                self.github.answers["/app/installations/111/access_tokens"] = (201, raw)
                status, body = self.ask()
                self.assertEqual(status, 503)
                self.assertEqual((body["reason"], body["check"]), ("github_answer", check))
                line = self.lines[-1]
                self.assertEqual((line["event"], line["reason"], line["check"], line["app"]), ("lab_pins", "github_answer", check, "lab_pins"))
                for name, value in facts.items():
                    self.assertEqual(line[name], value)
                text = json.dumps(self.lines) + json.dumps(body)
                for secret in (odd, too_long, odd[4:], "a" * 30):
                    self.assertNotIn(secret, text)
                lines = []
                keeper = labpins.PinKeeper(self.broker.lab_pins, log=lambda **f: lines.append(f), clock=lambda: NOW)
                self.assertEqual(keeper.once(), "github_answer")
                self.assertEqual((lines[-1]["result"], lines[-1]["check"]), ("github_answer", check))
                self.assertNotIn("a" * 30, json.dumps(lines))

    def test_the_events_apps_answer_is_named_too(self):
        self.github.answers["/app/installations/222/access_tokens"] = (201, json.dumps({"token": READ, "expires_at": "tomorrow"}).encode())
        status, body = self.ask()
        self.assertEqual((status, body["check"]), (503, "github_answer_expires"))
        self.assertEqual((self.lines[-1]["app"], self.lines[-1]["expires_shape"]), ("events", "tomorrow"))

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
        self.broker.egress.send = lambda m, u, h, b, t, limit=None: (200, json.dumps({"slug": "example-lab-pins", "name": "example lab pins"}).encode()) \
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

    def test_the_merge_queues_app_is_held_or_not_by_its_own_files(self):
        """`connect github --merge-queue` (docs/merge-queue.md) asks the same
        question for the merge queue's App: none mounted, not held."""
        token = "t" * 40
        path = os.path.join(self.dir.name, "stop_token")
        with open(path, "w", encoding="ascii") as handle:
            handle.write(token)
        self.broker.merge_queue_app_dir = ""
        ask = lambda kind: self.broker.github_held(f"Bearer {token}", json.dumps({"business": "example", "org": "example-org", "kind": kind}).encode(),
                                                   "192.0.2.80", path)
        status, body = ask("merge-queue")
        self.assertEqual((status, body["held"], body["calls"]), (200, False, 0))
        self.assertEqual(ask("merge_queue")[0], 400, "only the kinds it knows")


if __name__ == "__main__":
    unittest.main()
