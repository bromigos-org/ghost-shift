"""The egress grant (broker/egress.py; docs/security.md, "The egress grant"):
a model's job whose purpose has one gets a grant with its token, bound to
the repository and issue its trusted ticket job named; the lane's egress
proxy, with its business's proxy token, resolves the grant to that run and
gets the run's GitHub token, minted for that one repository with read
permissions. Nothing here touches the network: GitHub is a fake.

Run (needs `cryptography`, from broker/requirements.txt):
    python3 -m unittest discover -s broker/tests -v
"""

import base64
import json
import os
import sys
import unittest

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import egress  # noqa: E402
import test_broker  # noqa: E402
from test_broker import Case, claims, sign  # noqa: E402

EGRESS = {"proxy_url": "http://egress-proxy:3129", "grant_seconds": 3600,
          "github_permissions": {"contents": "read", "metadata": "read"},
          "businesses": {"example": {"purposes": ["author"]}}}
BUSINESSES = {"example", "empty"}
PROXY_TOKEN = "p" * 64
APP_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.status = 201
        self.account = "example-org"

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": json.loads(body)})
        return self.status, json.dumps({"token": f"ghs_minted{len(self.calls):04d}" + "x" * 30,
                                        "expires_at": "2027-01-15T09:00:00Z", "account": {"login": self.account}}).encode()


class EgressCase(Case):
    def setUp(self):
        super().setUp()
        self.github = FakeGitHub()
        tokens = os.path.join(self.dir.name, "egress")
        apps = os.path.join(self.dir.name, "egress-app")
        os.makedirs(os.path.join(tokens, "example"))
        os.makedirs(os.path.join(apps, "example"))
        with open(os.path.join(tokens, "example", "proxy_token"), "w", encoding="ascii") as handle:
            handle.write(PROXY_TOKEN + "\n")
        pem = APP_KEY.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption())
        for name, value in (("github_app_id", b"123456"), ("github_app_installation_id", b"987654321"), ("github_app_private_key", pem)):
            with open(os.path.join(apps, "example", name), "wb") as handle:
                handle.write(value)
        self.apps = apps
        config = egress.parse_egress_config(json.dumps(EGRESS), BUSINESSES)
        self.broker.egress = egress.EgressDesk(config, tokens, apps, send=self.github, clock=lambda: self.now)
        self.port = egress.EgressPort(desk=self.broker.egress, log=lambda **f: self.lines.append(f))

    def ask_with(self, purpose="author", **extra):
        body = json.dumps({"purpose": purpose, **extra}).encode()
        return self.ask(sign(claims()), purpose, body)

    def grant(self, purpose="author", **extra):
        status, body = self.ask_with(purpose, **extra)
        self.assertEqual(status, 200, self.last())
        status, answer = self.redeem(body["ticket"])
        self.assertEqual(status, 200)
        return answer

    def resolve(self, grant, token=PROXY_TOKEN, body=None):
        body = json.dumps({"grant": grant}).encode() if body is None else body
        return self.port.handle("POST", "/v1/egress/resolve", {"authorization": f"Bearer {token}"}, "192.0.2.30", body)

    def egress_line(self):
        return [line for line in self.lines if line.get("event") == "egress"][-1]


class Config(unittest.TestCase):
    def test_a_good_configuration(self):
        config = egress.parse_egress_config(json.dumps(EGRESS), BUSINESSES)
        self.assertEqual(config.businesses, {"example": ("author",)})
        self.assertEqual(config.proxy_url, "http://egress-proxy:3129")

    def test_the_example_file_parses(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "egress.example.json"), encoding="utf-8") as handle:
            egress.parse_egress_config(handle.read(), {"example"})

    def test_bad_configurations_are_refused(self):
        def changed(**update):
            return json.dumps({**EGRESS, **update})
        for bad in (changed(extra=1), changed(proxy_url="https://x:1"), changed(grant_seconds=5),
                    changed(github_permissions={"contents": "write"}), changed(github_permissions={"administration": "read"}),
                    changed(github_permissions={}), changed(businesses={"other": {"purposes": ["author"]}}),
                    changed(businesses={"example": {"purposes": []}}), changed(businesses={"example": {"purposes": ["author"], "x": 1}}),
                    "[]"):
            with self.assertRaises((egress.EgressConfigError, ValueError), msg=bad):
                egress.parse_egress_config(bad, BUSINESSES)

    def test_build_reads_it_and_an_old_layout_without_it_has_no_grant(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            config = os.path.join(d, "config.json")
            with open(config, "w") as handle:
                json.dump(test_broker.CONFIG, handle)
            built = broker.build(config, d, fetch=lambda: b"{}", egress_config=os.path.join(d, "missing.json"))
            self.assertEqual(built.egress.purposes_by_business(), {})
            path = os.path.join(d, "egress.json")
            with open(path, "w") as handle:
                json.dump(EGRESS, handle)
            built = broker.build(config, d, fetch=lambda: b"{}", egress_config=path, egress_dir=d, egress_app_dir=d)
            self.assertEqual(built.egress.purposes_by_business(), {"example": ("author",)})
            with open(path, "w") as handle:
                json.dump({**EGRESS, "extra": 1}, handle)
            with self.assertRaises(broker.ConfigError):
                broker.build(config, d, fetch=lambda: b"{}", egress_config=path)


class TicketRequest(EgressCase):
    def test_the_repository_and_issue_ride_on_the_ticket(self):
        answer = self.grant(repository="example-org/app", issue=12)
        self.assertEqual(answer["egress"]["proxy"], "http://egress-proxy:3129")
        status, resolved = self.resolve(answer["egress"]["grant"])
        self.assertEqual(status, 200)
        self.assertEqual((resolved["repository"], resolved["branches"], resolved["push"]), ("example-org/app", ["agent/issue-12"], False))

    def test_a_repository_of_another_organisation_gets_no_ticket(self):
        status, _ = self.ask_with(repository="someone-else/app", issue=1)
        self.assertEqual(status, 403)
        self.assertEqual(self.last()["reason"], "bad_repository")

    def test_malformed_repository_or_issue_gets_no_ticket(self):
        for extra in ({"repository": "no-slash"}, {"repository": "a/b/c"}, {"repository": 5}, {"issue": 3},
                      {"repository": "example-org/app", "issue": -1}, {"repository": "example-org/app", "issue": True},
                      {"repository": "example-org/app", "issue": "7"}, {"something": 1}):
            with self.subTest(extra=extra):
                status, _ = self.ask_with(**extra)
                self.assertEqual(status, 403)

    def test_without_them_a_ticket_is_as_before(self):
        answer = self.grant()
        status, resolved = self.resolve(answer["egress"]["grant"])
        self.assertEqual(status, 200)
        self.assertEqual((resolved["repository"], resolved["branches"]), ("", []))
        self.assertNotIn("github_token", resolved)
        self.assertEqual(self.github.calls, [])

    def test_a_purpose_without_egress_gets_no_grant(self):
        answer = self.grant("second-review")
        self.assertNotIn("egress", answer)

    def test_no_configuration_no_grant(self):
        self.broker.egress = egress.EgressDesk()
        self.assertNotIn("egress", self.grant(repository="example-org/app", issue=1))


class Resolve(EgressCase):
    def test_the_run_token_is_minted_for_its_one_repository_with_reads(self):
        grant = self.grant(repository="example-org/app", issue=4)["egress"]["grant"]
        status, resolved = self.resolve(grant)
        self.assertEqual(status, 200)
        self.assertTrue(resolved["github_token"].startswith("ghs_minted"))
        [call] = self.github.calls
        self.assertEqual(call["url"], "https://api.github.com/app/installations/987654321/access_tokens")
        self.assertEqual(call["body"], {"repositories": ["app"], "permissions": {"contents": "read", "metadata": "read"}})
        # The App's JWT, signed with its key, issued by its id.
        jwt = call["headers"]["Authorization"].split(" ", 1)[1]
        head, body, signature = jwt.split(".")
        pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))  # noqa: E731
        APP_KEY.public_key().verify(pad(signature), f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
        self.assertEqual(json.loads(pad(body))["iss"], "123456")
        # Kept for its hour: the next resolve asks GitHub nothing.
        self.resolve(grant)
        self.assertEqual(len(self.github.calls), 1)
        # Near its end it is minted again.
        self.now = resolved["token_expires_at"] - 60
        self.broker.egress.grants._grants = {k: g for k, g in self.broker.egress.grants._grants.items()}
        for g in self.broker.egress.grants._grants.values():
            g.expires_at = self.now + 3600
        self.resolve(grant)
        self.assertEqual(len(self.github.calls), 2)

    def test_the_control_repository_only_when_it_is_a_work_repository_too(self):
        """Every token is for its ticket's one repository, read-only. The control
        repository is a shell's when the company's project list (the status feed's
        `repos`) includes it, as a company whose ghosts work in it has; when it
        doesn't, no shell gets a token for it, whatever the installation covers."""
        from test_github_app_reads import Feeds
        self.broker.egress.held_back = self.broker.control_held_back
        self.broker.feeds = Feeds(repos=("app",), control="example-org/agents")
        grant = self.grant(repository="example-org/agents", issue=4)["egress"]["grant"]
        status, resolved = self.resolve(grant)
        self.assertEqual(status, 200)
        self.assertNotIn("github_token", resolved)
        self.assertEqual(self.github.calls, [], "nothing is asked of GitHub for it")
        self.assertEqual(self.egress_line()["reason"], "control_repository")
        self.assertFalse(self.broker.control_held_back("example", "example-org/app"), "a work repository still gets its token")
        # A company whose ghosts work in its control repository: it is on the list, and it gets one.
        self.broker.feeds = Feeds(repos=("app", "agents"), control="example-org/agents")
        self.assertIn("github_token", self.resolve(grant)[1])
        # No feed yet: nothing is known, and nothing is held back (as before).
        self.broker.feeds = Feeds(repos=None)
        self.assertFalse(self.broker.control_held_back("example", "example-org/agents"))
        self.assertFalse(self.broker.control_held_back("example", "example-org/app"))

    def test_nothing_secret_in_the_log(self):
        grant = self.grant(repository="example-org/app", issue=4)["egress"]["grant"]
        _, resolved = self.resolve(grant)
        text = json.dumps(self.lines)
        for secret in (grant, resolved["github_token"], PROXY_TOKEN):
            self.assertNotIn(secret, text)
        self.assertEqual(self.egress_line()["decision"], "resolved")

    def test_without_the_app_no_token(self):
        for name in egress.APP_FILES:
            os.remove(os.path.join(self.apps, "example", name))
        grant = self.grant(repository="example-org/app", issue=4)["egress"]["grant"]
        status, resolved = self.resolve(grant)
        self.assertEqual(status, 200)
        self.assertNotIn("github_token", resolved)
        self.assertEqual(self.egress_line()["reason"], "no_app")

    def test_github_refusing_or_another_account_gives_no_token(self):
        self.github.status = 422
        grant = self.grant(repository="example-org/app", issue=4)["egress"]["grant"]
        self.assertNotIn("github_token", self.resolve(grant)[1])
        self.assertEqual(self.egress_line()["reason"], "github_422")
        self.github.status, self.github.account = 201, "someone-else"
        self.assertNotIn("github_token", self.resolve(grant)[1])
        self.assertEqual(self.egress_line()["reason"], "other_account")

    def test_refusals(self):
        grant = self.grant(repository="example-org/app", issue=4)["egress"]["grant"]
        cases = {
            "no token": (lambda: self.port.handle("POST", "/v1/egress/resolve", {}, "x", json.dumps({"grant": grant}).encode()), "no_proxy_token"),
            "a wrong token": (lambda: self.resolve(grant, token="q" * 64), "unknown_proxy_token"),
            "an unknown grant": (lambda: self.resolve("A" * 43), "unknown_grant"),
            "a bad body": (lambda: self.resolve(grant, body=b'{"grant": 1}'), "bad_request"),
            "extra keys": (lambda: self.resolve(grant, body=json.dumps({"grant": grant, "x": 1}).encode()), "bad_request"),
        }
        for what, (call, reason) in cases.items():
            with self.subTest(what):
                self.assertEqual(call(), egress.FORBIDDEN)
                self.assertEqual(self.egress_line()["reason"], reason)
        self.assertEqual(self.port.handle("GET", "/v1/egress/resolve", {}, "x", b"")[0], 405)
        self.assertEqual(self.port.handle("POST", "/v1/redeem", {}, "x", b"")[0], 404)

    def test_another_businesss_proxy_cannot_resolve_it(self):
        other = os.path.join(self.dir.name, "egress", "empty")
        os.makedirs(other)
        with open(os.path.join(other, "proxy_token"), "w") as handle:
            handle.write("e" * 64)
        self.broker.egress.config = egress.parse_egress_config(json.dumps({**EGRESS, "businesses": {
            "example": {"purposes": ["author"]}, "empty": {"purposes": ["author"]}}}), BUSINESSES)
        grant = self.grant(repository="example-org/app", issue=4)["egress"]["grant"]
        self.assertEqual(self.resolve(grant, token="e" * 64), egress.FORBIDDEN)
        self.assertEqual(self.egress_line()["reason"], "other_business")

    def test_an_expired_grant_resolves_to_nothing(self):
        grant = self.grant(repository="example-org/app", issue=4)["egress"]["grant"]
        self.now += EGRESS["grant_seconds"] + 1
        self.assertEqual(self.resolve(grant), egress.FORBIDDEN)

    def test_a_restart_forgets_every_grant(self):
        grant = self.grant(repository="example-org/app", issue=4)["egress"]["grant"]
        self.broker.egress.grants = egress.EgressGrants()
        self.assertEqual(self.resolve(grant), egress.FORBIDDEN)


if __name__ == "__main__":
    unittest.main()
