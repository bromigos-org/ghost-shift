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
import unittest.mock
from unittest import mock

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
        self.raw = None                  # a test's own answer body

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": json.loads(body)})
        if self.raw is not None:
            return self.status, self.raw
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

    def ask_with(self, purpose="author", run_id=None, **extra):
        body = json.dumps({"purpose": purpose, **extra}).encode()
        return self.ask(sign(claims(**({"run_id": run_id} if run_id else {}))), purpose, body)

    def grant(self, purpose="author", run_id=None, **extra):
        status, body = self.ask_with(purpose, run_id, **extra)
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
        self.now += egress.GITHUB_RETRY_SECONDS
        self.assertNotIn("github_token", self.resolve(grant)[1])
        self.assertEqual(self.egress_line()["reason"], "other_account")

    def test_a_stateless_token_is_taken(self):
        """GitHub's `ghs_<app id>_<JWT>` installation tokens, about 520 characters since 2026."""
        stateless = "ghs_123456_eyJhbGciOiJFUzI1NiJ9." + "eyJpbnN0YWxsYXRpb24i" * 18 + "." + "s1g-N_a" * 20
        self.github.raw = json.dumps({"token": stateless, "expires_at": "2027-01-15T09:00:00Z", "account": {"login": "example-org"}}).encode()
        grant = self.grant(repository="example-org/app", issue=4)["egress"]["grant"]
        status, resolved = self.resolve(grant)
        self.assertEqual((status, resolved["github_token"]), (200, stateless))
        self.assertEqual(self.egress_line()["reason"], "minted")
        self.assertNotIn("check", self.egress_line())

    def test_each_check_on_githubs_answer_is_named_with_safe_facts_only(self):
        odd = "ghs_" + "b" * 30 + "/ x"
        cases = [
            (b"not json", "github_answer_json", {}),
            (json.dumps({"expires_at": "2027-01-15T09:00:00Z"}).encode(), "github_answer_fields",
             {"fields": {"token": "missing", "expires_at": "str"}}),
            (json.dumps({"token": odd, "expires_at": "2027-01-15T09:00:00Z"}).encode(), "github_answer_token_shape",
             {"token_length": len(odd), "token_prefix": "ghs_", "token_outside": ["slash", "space"]}),
            (json.dumps({"token": "ghs_" + "b" * 30, "expires_at": 1800000000}).encode(), "github_answer_fields",
             {"fields": {"token": "str", "expires_at": "int"}}),
            (json.dumps({"token": "ghs_" + "b" * 30, "expires_at": "2027-01-15 09:00:00"}).encode(), "github_answer_expires",
             {"expires_shape": "9999-99-99 99:99:99"}),
            (json.dumps({"token": "ghs_" + "b" * 30, "expires_at": "2027-01-15T09:00:00Z", "account": "example-org"}).encode(),
             "github_answer_fields", {"fields": {"account": "not_an_object"}}),
        ]
        grant = self.grant(repository="example-org/app", issue=4)["egress"]["grant"]
        for raw, check, facts in cases:
            with self.subTest(check=check, facts=facts):
                self.github.raw = raw
                self.now += egress.GITHUB_RETRY_SECONDS
                status, resolved = self.resolve(grant)
                self.assertEqual(status, 200)
                self.assertNotIn("github_token", resolved)
                line = self.egress_line()
                self.assertEqual((line["reason"], line["check"]), ("github_answer", check))
                for name, value in facts.items():
                    self.assertEqual(line[name], value)
                self.assertNotIn("b" * 30, json.dumps(self.lines))

    def test_the_shapes_are_safe(self):
        self.assertEqual(egress.token_shape("abcdefghij_" + "z" * 20 + "!")["token_prefix"], "", "a prefix past 8 characters is token")
        self.assertEqual(egress.token_shape("ghs_x\tz"), {"token_length": 7, "token_prefix": "ghs_", "token_outside": ["space"]})
        self.assertEqual(egress.expires_shape("2027-01-15T09:00:00\u00e9" + "1" * 60), "9999-99-99T99:99:99?" + "9" * 20)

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


class Push(EgressCase):
    """ticket 48: a grant never allows a push, and names the run's own branch
    and no other (the proxy refuses a push to anything it does not name)."""

    def test_a_push_is_never_granted_and_only_the_runs_own_branch_is_named(self):
        first = self.grant(repository="example-org/app", issue=4)["egress"]["grant"]
        other = self.grant(run_id="777009", repository="example-org/app", issue=9)["egress"]["grant"]
        for grant, branch in ((first, "agent/issue-4"), (other, "agent/issue-9")):
            status, resolved = self.resolve(grant)
            self.assertEqual(status, 200)
            self.assertIs(resolved["push"], False)
            self.assertEqual(resolved["branches"], [branch])

    def test_the_configuration_cannot_open_a_push_or_a_write(self):
        for bad in ({**EGRESS, "push": True}, {**EGRESS, "github_permissions": {"contents": "write"}},
                    {**EGRESS, "businesses": {"example": {"purposes": ["author"], "push": True}}},
                    {**EGRESS, "businesses": {"example": {"purposes": ["author"], "branches": ["main"]}}}):
            with self.subTest(bad=bad), self.assertRaises(egress.EgressConfigError):
                egress.parse_egress_config(json.dumps(bad), BUSINESSES)


HELD = {**EGRESS, "businesses": {"example": {"purposes": ["author"], "held": {"token": "api.anthropic.com", "scout_key": "scout.ai.svc:4000"}}}}
SCOUT = "sk-scout-" + "f" * 32


class Held(EgressCase):
    """ticket 48: with `held`, the shell gets stand-ins and the proxy, through
    the grant, the real token and key, each for its one host."""

    def setUp(self):
        super().setUp()
        self.broker.egress.config = egress.parse_egress_config(json.dumps(HELD), BUSINESSES)
        # The fixture gave the broker its desk after it was made; the broker
        # wires its reader of held values into the desk it is made with.
        self.assertIsNone(self.broker.egress.held_value)
        self.broker.__post_init__()
        self.assertEqual(self.broker.egress.held_value, self.broker.held_credential)
        with open(os.path.join(self.dir.name, "example", "scout_key"), "w", encoding="ascii") as handle:
            handle.write(SCOUT + "\n")

    def test_the_configuration(self):
        self.assertEqual(self.broker.egress.config.held, {"example": {"token": "api.anthropic.com", "scout_key": "scout.ai.svc:4000"}})
        for held in ({}, {"github_token": "api.github.com"}, {"token": "https://api.anthropic.com"}, {"token": "a b"}, {"token": 5}, []):
            entry = {"purposes": ["author"], "held": held}
            with self.subTest(held=held), self.assertRaises(egress.EgressConfigError):
                egress.parse_egress_config(json.dumps({**EGRESS, "businesses": {"example": entry}}), BUSINESSES)

    def test_the_shell_holds_stand_ins_and_the_proxy_gets_the_real_values(self):
        answer = self.grant(repository="example-org/app", issue=4)
        for name, real in (("token", test_broker.ACCOUNT_ONE), ("scout_key", SCOUT)):
            self.assertNotEqual(answer[name], real)
            self.assertGreaterEqual(len(answer[name]), egress.STAND_IN_MIN)
        self.assertTrue(answer["scout_key"].startswith("sk-"))
        self.assertEqual(answer["egress"]["held"], ["token", "scout_key"])
        # Nothing the job is handed holds a real value.
        handed = json.dumps(answer)
        self.assertNotIn(test_broker.ACCOUNT_ONE, handed)
        self.assertNotIn(SCOUT, handed)
        status, resolved = self.resolve(answer["egress"]["grant"])
        self.assertEqual(status, 200)
        self.assertEqual(resolved["credentials"], [
            {"field": "token", "host": "api.anthropic.com", "stand_in": answer["token"], "value": test_broker.ACCOUNT_ONE},
            {"field": "scout_key", "host": "scout.ai.svc:4000", "stand_in": answer["scout_key"], "value": SCOUT}])
        # The log and the state file never hold one.
        logged = json.dumps(self.lines)
        kept = json.dumps(self.broker.egress.grants.snapshot(self.now))
        for real in (test_broker.ACCOUNT_ONE, SCOUT):
            self.assertNotIn(real, logged)
            self.assertNotIn(real, kept)
        self.assertEqual(self.egress_line()["held"], ["token", "scout_key"])

    def test_each_run_gets_its_own_stand_in(self):
        one = self.grant(repository="example-org/app", issue=4)
        two = self.grant(run_id="777005", repository="example-org/app", issue=5)
        self.assertNotEqual(one["token"], two["token"])

    def test_a_known_prefix_is_kept_and_nothing_of_the_secret(self):
        real = "sk-ant-oat01-" + "Zq9-" * 20
        stand_in = egress.stand_in_for(real)
        self.assertTrue(stand_in.startswith("sk-ant-oat01-"))
        self.assertNotEqual(stand_in[13:21], real[13:21])
        self.assertEqual(len(stand_in), len(real))
        self.assertNotEqual(stand_in, real)
        self.assertFalse(egress.stand_in_for("account-one-" + "a" * 40).startswith("account"))

    def test_a_purpose_without_a_grant_keeps_its_token(self):
        self.assertEqual(self.grant("second-review")["token"], test_broker.ACCOUNT_ONE)

    def test_without_held_the_token_is_handed_as_before(self):
        self.broker.egress.config = egress.parse_egress_config(json.dumps(EGRESS), BUSINESSES)
        answer = self.grant(repository="example-org/app", issue=4)
        self.assertEqual(answer["token"], test_broker.ACCOUNT_ONE)
        self.assertNotIn("held", answer["egress"])
        self.assertNotIn("credentials", self.resolve(answer["egress"]["grant"])[1])

    def test_a_grant_the_store_cannot_take_hands_out_no_real_value(self):
        self.broker.egress.grants = egress.EgressGrants(max_entries=0)
        status, body = self.ask_with(repository="example-org/app", issue=4)
        self.assertEqual(status, 200)
        status, answer = self.redeem(body["ticket"])
        self.assertNotIn("egress", answer)
        self.assertNotIn(test_broker.ACCOUNT_ONE, json.dumps(answer))
        self.assertNotIn(SCOUT, json.dumps(answer))

    def restart(self, snapshot=None):
        """The broker's restart as state.py does it: a fresh store, restored
        from the JSON the state file holds."""
        kept = json.loads(json.dumps(self.broker.egress.grants.snapshot(self.now) if snapshot is None else snapshot))
        grants = egress.EgressGrants()
        grants.restore(kept, self.now)
        self.broker.egress.grants = grants
        return kept

    def test_a_restart_keeps_no_held_value_and_reads_each_again(self):
        """2026-12-13 02:36-03:57 UTC: eight runs on all four accounts ended
        "401 OAuth access token is invalid", each after one of the broker's
        restarts (02:17, 03:04, 03:25, 03:49): the restored grant held no
        value, so the proxy passed the stand-in on to Anthropic. Now the
        state file keeps each one's field, host and stand-in and the grant's
        account, never a value, and the resolve reads the value again."""
        answer = self.grant(repository="example-org/app", issue=4)
        kept = self.restart()
        dumped = json.dumps(kept)
        for real in (test_broker.ACCOUNT_ONE, SCOUT):
            self.assertNotIn(real, dumped)
        status, resolved = self.resolve(answer["egress"]["grant"])
        self.assertEqual(status, 200)
        self.assertEqual(resolved["credentials"], [
            {"field": "token", "host": "api.anthropic.com", "stand_in": answer["token"], "value": test_broker.ACCOUNT_ONE},
            {"field": "scout_key", "host": "scout.ai.svc:4000", "stand_in": answer["scout_key"], "value": SCOUT}])
        self.assertEqual(self.egress_line()["refilled"], ["token", "scout_key"])
        self.assertNotIn(test_broker.ACCOUNT_ONE, json.dumps(self.lines))
        # Read once: the next resolve says nothing was read again.
        self.resolve(answer["egress"]["grant"])
        self.assertNotIn("refilled", self.egress_line())

    def test_after_a_restart_the_token_is_the_accounts_own(self):
        """The grant keeps the account its ticket named, so the token read
        again is that account's, not another's."""
        two = claims(environment="agent-account-2", sub=f"repo:{test_broker.REPO}:environment:agent-account-2")
        status, body = self.ask(sign(two), "author",
                                json.dumps({"purpose": "author", "repository": "example-org/app", "issue": 4}).encode())
        self.assertEqual(status, 200, self.last())
        status, answer = self.redeem(body["ticket"])
        self.assertEqual(status, 200)
        self.assertEqual(self.restart()[next(iter(self.broker.egress.grants.snapshot(self.now)))]["account"], 2)
        resolved = self.resolve(answer["egress"]["grant"])[1]
        self.assertEqual(resolved["credentials"][0]["value"], test_broker.ACCOUNT_TWO)

    def test_a_rotated_token_is_the_one_read_again(self):
        answer = self.grant(repository="example-org/app", issue=4)
        self.restart()
        rotated = "sk-ant-oat01-" + "r" * 90
        with open(os.path.join(self.dir.name, "example", "claude_1"), "w", encoding="ascii") as handle:
            handle.write(rotated + "\n")
        self.assertEqual(self.resolve(answer["egress"]["grant"])[1]["credentials"][0]["value"], rotated)

    def test_a_value_that_cannot_be_read_again_is_left_out(self):
        answer = self.grant(repository="example-org/app", issue=4)
        self.restart()
        os.remove(os.path.join(self.dir.name, "example", "scout_key"))
        status, resolved = self.resolve(answer["egress"]["grant"])
        self.assertEqual(status, 200)
        self.assertEqual([c["field"] for c in resolved["credentials"]], ["token"])
        self.assertEqual(self.egress_line()["held_lost"], ["scout_key"])
        self.assertEqual(self.egress_line()["held"], ["token"])

    def test_without_a_reader_nothing_is_read_again(self):
        answer = self.grant(repository="example-org/app", issue=4)
        self.restart()
        self.broker.egress.held_value = None
        status, resolved = self.resolve(answer["egress"]["grant"])
        self.assertEqual(status, 200)
        self.assertNotIn("credentials", resolved)

    def test_a_state_file_from_before_restores_with_nothing_held(self):
        answer = self.grant(repository="example-org/app", issue=4)
        old = {key: {k: v for k, v in entry.items() if k not in ("held", "account")}
               for key, entry in self.broker.egress.grants.snapshot(self.now).items()}
        self.restart(old)
        status, resolved = self.resolve(answer["egress"]["grant"])
        self.assertEqual(status, 200)
        self.assertNotIn("credentials", resolved)

    def test_a_bad_held_entry_in_the_state_file_is_refused(self):
        self.grant(repository="example-org/app", issue=4)
        kept = json.loads(json.dumps(self.broker.egress.grants.snapshot(self.now)))
        key = next(iter(kept))
        for bad in ([["github_token", "api.github.com", "x" * 40]], [["token", "https://api.anthropic.com", "x" * 40]], [["token", "api.anthropic.com"]],
                    [["token", "api.anthropic.com", ""]], "token"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                egress.EgressGrants().restore({key: {**kept[key], "held": bad}}, self.now)
        for account in (-1, 100, True, "1"):
            with self.subTest(account=account), self.assertRaises(ValueError):
                egress.EgressGrants().restore({key: {**kept[key], "account": account}}, self.now)

    def test_a_lab_purpose_never_reads_a_claude_token_again(self):
        self.assertIsNone(self.broker.held_credential("example", 1, "schedule-local", "token"))
        self.assertEqual(self.broker.held_credential("example", 1, "author", "token"), test_broker.ACCOUNT_ONE)
        self.assertEqual(self.broker.held_credential("example", 1, "author", "scout_key"), SCOUT)
        self.assertIsNone(self.broker.held_credential("example", 1, "author", "github_token"))


class OpenWeb(EgressCase):
    """The open web's count (lab-infra docs/open-web.md): a writer's run whose ticket job said `web`, in a business
    that has it on, may send out so many bytes in addresses for its whole life. The broker hands them to the
    proxies in slices, each once."""

    def setUp(self):
        super().setUp()
        data = json.loads(json.dumps(EGRESS))
        data["businesses"]["example"]["web"] = {"bytes": 10000, "requests": 250}
        self.on(data)
        self.broker.egress.save = lambda: True

    def on(self, data):
        self.broker.egress.config = egress.parse_egress_config(json.dumps(data), BUSINESSES)

    def web(self, grant, need=4096, token=PROXY_TOKEN, body=None):
        body = json.dumps({"grant": grant, "bytes": need}).encode() if body is None else body
        return self.port.handle("POST", "/v1/egress/web", {"authorization": f"Bearer {token}"}, "192.0.2.30", body)

    def run_with(self, web=True, **extra):
        return self.grant(repository="example-org/app", issue=4, web=web, **extra)["egress"]

    def test_the_word_goes_from_the_ticket_to_the_proxy(self):
        said = self.run_with()
        self.assertIs(said["web"], True)
        self.assertIs(self.resolve(said["grant"])[1]["web"], True)
        for off in (self.run_with(web=False, run_id="777003"), self.grant(run_id="777002", repository="example-org/app", issue=4)["egress"]):
            self.assertNotIn("web", off)
            self.assertNotIn("web", self.resolve(off["grant"])[1])
            self.assertEqual(self.web(off["grant"]), egress.FORBIDDEN)
            self.assertEqual(self.egress_line()["reason"], "no_open_web")

    def test_a_business_that_has_it_off_gives_nothing(self):
        self.on(EGRESS)
        said = self.run_with()
        self.assertNotIn("web", said)
        self.assertEqual(self.web(said["grant"]), egress.FORBIDDEN)

    def test_switched_off_while_a_run_goes_on(self):
        said = self.run_with()
        self.on(EGRESS)
        self.assertEqual(self.web(said["grant"]), egress.FORBIDDEN)
        self.assertNotIn("web", self.resolve(said["grant"])[1])

    def test_who_may_not_ask_for_it(self):
        for purpose, extra in (("author", {"web": "yes"}), ("author", {"web": 1}), ("author", {"web": True}), ("reviewer", {"web": True, "repository": "example-org/app"})):
            with self.subTest((purpose, extra)):
                self.assertNotEqual(self.ask_with(purpose, "7780%02d" % len(self.lines), **extra)[0], 200)

    def test_slices_until_the_cap(self):
        grant = self.run_with()["grant"]
        self.assertEqual(self.web(grant), (200, {"bytes": 4096, "requests": 100, "more": True}))
        self.assertEqual(self.web(grant, 5000), (200, {"bytes": 5000, "requests": 100, "more": True}))
        self.assertEqual(self.web(grant), (200, {"bytes": 904, "requests": 50, "more": False}))
        self.assertEqual(self.web(grant), (200, {"bytes": 0, "requests": 0, "more": False}))
        self.assertEqual((self.egress_line()["decision"], self.egress_line()["spent"]), ("used_up", 10000))
        self.assertEqual(self.broker.egress.web_count.spent(self.broker.egress.grants.find(grant, self.now)), (10000, 250))

    def test_one_run_has_one_cap_whatever_its_grants(self):
        first = self.run_with()["grant"]
        kept = self.broker.egress.grants.find(first, self.now)
        second = self.broker.egress.grants.issue(egress.EgressGrant("example", kept.run_id, "2", "author", "example-org/app", 4, self.now + 60, web=True), self.now)
        other = self.run_with(run_id="777005")["grant"]
        self.web(first, 6000)
        self.assertEqual(self.web(second, 6000)[1]["bytes"], 4000)
        self.assertEqual(self.web(other, 6000)[1]["bytes"], 6000)

    def test_what_a_request_may_not_be(self):
        grant = self.run_with()["grant"]
        for body in ({"grant": grant}, {"grant": grant, "bytes": 0}, {"grant": grant, "bytes": -1}, {"grant": grant, "bytes": True}, {"grant": grant, "bytes": "9"},
                     {"grant": grant, "bytes": 72 * 1024 + 1}, {"grant": grant, "bytes": 1, "more": 1}, {"grant": "x" * 43, "bytes": 1}):
            with self.subTest(body):
                self.assertEqual(self.web(grant, body=json.dumps(body).encode()), egress.FORBIDDEN)
        self.assertEqual(self.web(grant, token="q" * 64), egress.FORBIDDEN)
        self.assertEqual(self.broker.egress.web_count.spent(self.broker.egress.grants.find(grant, self.now)), (0, 0))

    def test_a_restart_gives_nothing_back(self):
        """On disk before it is answered: a broker started from the file at any moment knows every slice handed out."""
        from state import StateFile
        folder, desk = os.path.join(self.dir.name, "state"), self.broker.egress
        kept = StateFile(folder, {"egress": desk.grants, "egress_web": desk.web_count}, clock=lambda: self.now)
        self.assertTrue(kept.acquire())
        desk.save = kept.save
        grant = self.run_with()["grant"]
        for need, left in ((4096, 5904), (4096, 1808)):
            self.assertEqual(self.web(grant, need)[0], 200)
            grants, count = egress.EgressGrants(), egress.WebCount()
            StateFile(folder, {"egress": grants, "egress_web": count}, clock=lambda: self.now).load()
            self.assertIs(grants.find(grant, self.now).web, True)
            self.assertEqual(count.take(grants.find(grant, self.now), 72 * 1024, (10000, 250), self.now)[0], left)

    def test_the_count_outlives_the_runs_grants(self):
        """GitHub starts a run again for 30 days, under the same number."""
        self.web(self.run_with()["grant"], 6000)
        self.now += 20 * 86400
        self.broker.egress.grants = egress.EgressGrants()
        again = self.broker.egress.grants.issue(egress.EgressGrant("example", "777001", "2", "author", "example-org/app", 4, self.now + 60, web=True), self.now)
        self.assertEqual(self.web(again, 6000)[1]["bytes"], 4000)

    def test_a_used_up_run_writes_nothing_and_a_hung_disk_holds_few_workers(self):
        import threading
        grant, saves, hang = self.run_with()["grant"], [], threading.Event()
        self.broker.egress.save = lambda: saves.append(1) or True
        self.web(grant, 10000)
        for _ in range(5):
            self.assertEqual(self.web(grant)[1]["bytes"], 0)
        self.assertEqual(len(saves), 1)
        self.broker.egress.config.web["example"] = (10000, 5000)
        other = self.run_with(run_id="777006")["grant"]
        inside = threading.Semaphore(0)
        self.broker.egress.save = lambda: inside.release() or hang.wait(60)
        stuck = [threading.Thread(target=self.web, args=(other, 100)) for _ in range(4)]
        [t.start() for t in stuck]
        try:
            self.assertTrue(all(inside.acquire(timeout=30) for _ in stuck))
            self.assertEqual(self.web(other, 100)[0], 503)
            self.assertEqual(self.egress_line()["reason"], "disk_busy")
            self.assertEqual(self.resolve(other)[0], 200, "a resolve waits for no disk")
        finally:
            hang.set()
            [t.join() for t in stuck]

    def test_no_disk_no_slice(self):
        grant = self.run_with()["grant"]
        for save in (lambda: False, lambda: (_ for _ in ()).throw(OSError("full"))):
            self.broker.egress.save = save
            self.assertEqual(self.web(grant)[0], 503)
        self.broker.egress.save = None
        self.assertEqual((self.web(grant)[0], self.egress_line()["reason"]), (503, "no_state"))
        self.broker.egress.save = lambda: True
        self.assertEqual(self.web(grant)[1]["bytes"], 10000 - 2 * 4096, "what was taken stays taken")

    def test_two_proxies_at_once_never_get_more_than_the_cap(self):
        import threading
        grant, got = self.run_with()["grant"], []
        threads = [threading.Thread(target=lambda: got.extend(self.web(grant, 700)[1]["bytes"] for _ in range(10))) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        # 250 requests are three slices: 100, 100 and 50. Then nothing, whoever asks.
        self.assertEqual(sorted(got, reverse=True)[:4], [700, 700, 700, 0])

    def test_the_configuration(self):
        for bad in (True, {}, {"bytes": 4096}, {"bytes": 100, "requests": 5}, {"bytes": 4096, "requests": 0}, {"bytes": "4096", "requests": 5}, {"bytes": 4096, "requests": 5, "x": 1}):
            data = json.loads(json.dumps(EGRESS))
            data["businesses"]["example"]["web"] = bad
            with self.subTest(bad), self.assertRaises(egress.EgressConfigError):
                egress.parse_egress_config(json.dumps(data), BUSINESSES)

    def test_a_waiting_ticket_keeps_the_word_over_a_restart(self):
        status, body = self.ask_with(repository="example-org/app", issue=4, web=True)
        self.assertEqual(status, 200, self.last())
        kept = json.loads(json.dumps(self.broker.memory.snapshot(self.now)))
        self.broker.memory = type(self.broker.memory)()
        self.broker.memory.restore(kept, self.now)
        self.assertIs(self.redeem(body["ticket"])[1]["egress"]["web"], True)


class Closed(EgressCase):
    """A run's first lab read closes the open web for the rest of the run (docs/lab-reads.md): on disk, and only once no
    proxy may use what it holds any more."""

    def setUp(self):
        super().setUp()
        data = json.loads(json.dumps(EGRESS))
        data["businesses"]["example"]["web"] = {"bytes": 10000, "requests": 250, "small": {"bytes": 2000, "requests": 60}}
        self.on(data)
        self.desk, self.tick, self.slept = self.broker.egress, 1000.0, []
        self.desk.save, self.desk.sleep = lambda: True, self.sleep
        self.fresh(self.desk.web_count)

    on, web, run_with = OpenWeb.on, OpenWeb.web, OpenWeb.run_with

    def fresh(self, count):
        """A count whose broker has been up for longer than a slice is good."""
        count.monotonic, count._before = (lambda: self.tick), 0.0
        return count

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.tick += seconds

    def timed(self, grant, need=4096):
        return self.web(grant, body=json.dumps({"grant": grant, "bytes": need, "timed": True}).encode())

    CLOSED = {"bytes": 0, "requests": 0, "more": False, "why": "lab", "seconds": 0}

    def test_a_slice_is_good_for_seconds_and_asking_on_costs_nothing(self):
        grant, saves = self.run_with()["grant"], []
        self.assertEqual(self.timed(grant), (200, {"bytes": 4096, "requests": 100, "more": True, "seconds": 5.0}))
        self.desk.save = lambda: saves.append(1) or True
        for _ in range(3):
            self.assertEqual(self.timed(grant, 0), (200, {"bytes": 0, "requests": 0, "more": True, "seconds": 5.0}))
        self.assertEqual((saves, self.desk.web_count.spent(self.desk.grants.find(grant, self.now))), ([], (4096, 100)))
        for bad in ({"bytes": 0}, {"bytes": 0, "timed": False}, {"bytes": 1, "timed": 1}, {"bytes": -1, "timed": True}):
            self.assertEqual(self.web(grant, body=json.dumps({"grant": grant, **bad}).encode()), egress.FORBIDDEN)

    def test_closed_waits_for_what_a_proxy_holds_and_then_nothing_more(self):
        grant = self.run_with()["grant"]
        self.timed(grant)
        self.tick += 3
        self.timed(grant, 0)            # the other copy of the proxy, say
        self.tick += 1
        self.assertEqual(self.desk.close_web("example", "777001"), "")
        self.assertEqual(self.slept, [4.0], "until the last of them has run out, and no longer")
        for ask in (0, 1, 4096):
            self.assertEqual(self.timed(grant, ask), (200, self.CLOSED))
        self.assertEqual((self.egress_line()["decision"], self.egress_line()["reason"]), ("closed", "lab"))
        self.assertEqual(self.web(grant), (200, {k: v for k, v in self.CLOSED.items() if k != "seconds"}))
        self.assertEqual(self.desk.close_web("example", "777001"), "")
        self.assertEqual(self.slept, [4.0], "a closed web gives out nothing to wait for")

    def test_on_disk_before_the_wait_and_a_disk_that_fails_lets_nothing_through(self):
        order = []
        self.timed(self.run_with()["grant"])
        self.desk.save = lambda: order.append(self.desk.web_count.ends.closed("example/777001", self.now)) or True
        self.desk.sleep = lambda s: order.append("wait") or self.sleep(s)
        self.assertEqual((self.desk.close_web("example", "777001"), order), ("", [True, "wait"]))
        for save in (lambda: False, lambda: (_ for _ in ()).throw(OSError("full")), None):
            self.desk.save = save
            self.assertEqual(self.desk.close_web("example", "777001"), "web_not_closed")

    def test_a_proxy_from_before_slices_had_an_end(self):
        grant = self.run_with()["grant"]
        self.web(grant)
        self.assertEqual((self.desk.close_web("example", "777001"), self.slept), ("web_held", []))
        self.assertEqual(self.desk.close_web("example", "777002"), "", "another run's is no matter")

    def test_a_slice_and_the_closing_at_once(self):
        """Whichever comes first: a slice handed out is waited for, or none is handed out."""
        import threading
        self.fresh(self.desk.web_count).monotonic = __import__("time").monotonic
        self.desk.sleep = __import__("time").sleep
        with unittest.mock.patch.object(egress, "WEB_SLICE_SECONDS", 0.2):
            for n in range(12):
                run = f"7791{n:02d}"
                grant, good, clock = self.run_with(run_id=run)["grant"], [], self.desk.web_count.monotonic
                start = threading.Barrier(2)

                def proxy():
                    start.wait()
                    for _ in range(40):
                        asked = clock()
                        if self.timed(grant, 1)[1]["seconds"]:
                            good.append(asked + 0.2)
                thread = threading.Thread(target=proxy)
                thread.start()
                start.wait()
                self.assertEqual(self.desk.close_web("example", run), "")
                done = clock()
                thread.join()
                self.assertLessEqual(max(good, default=0.0), done, "no proxy held anything when the lab was asked")
                self.assertEqual(self.timed(grant, 1)[1], self.CLOSED)

    def test_a_restart_keeps_it_closed_and_waits_for_the_old_brokers_slices(self):
        from state import StateFile
        folder, count = os.path.join(self.dir.name, "closed"), self.desk.web_count
        kept = StateFile(folder, {"egress": self.desk.grants, "egress_web": count, "egress_web_ends": count.ends}, clock=lambda: self.now)
        self.assertTrue(kept.acquire())
        self.desk.save = kept.save
        closed, other = self.run_with()["grant"], self.run_with(run_id="777005")["grant"]
        self.timed(other)
        self.assertEqual(self.desk.close_web("example", "777001"), "")
        self.desk.web_count = again = self.fresh(egress.WebCount())
        self.desk.grants = egress.EgressGrants()
        StateFile(folder, {"egress": self.desk.grants, "egress_web": again, "egress_web_ends": again.ends}, clock=lambda: self.now).load()
        self.assertEqual(self.timed(closed)[1], self.CLOSED)
        self.slept.clear()
        self.assertEqual((self.desk.close_web("example", "777005"), self.slept), ("", [5.0]))

    def test_the_lab_closes_it_whatever_was_lowered_before_or_after(self):
        for n, order in enumerate((("company", "lab"), ("lab", "company"))):
            run = f"77701{n}"
            grant = self.run_with(run_id=run)["grant"]
            self.timed(grant, 4096)
            self.desk.lower_web("example", run, (0, 0), "company", self.now)      # nothing left: the number does not change again
            for why in order:
                self.desk.lower_web("example", run, (0, 0) if why == "lab" else (2000, 60), why, self.now)
            self.assertEqual(self.timed(grant)[1], self.CLOSED)
            self.desk.web_count._runs.clear()                                     # and with a count that was lost
            self.assertEqual(self.timed(grant)[1], self.CLOSED)

    def test_every_attempt_of_the_run_and_no_other(self):
        self.run_with()
        other = self.run_with(run_id="777005")["grant"]
        self.desk.close_web("example", "777001")
        self.assertEqual(self.timed(other)[1]["bytes"], 4096)
        self.now += 20 * 86400
        again = self.desk.grants.issue(egress.EgressGrant("example", "777001", "2", "author", "example-org/app", 4, self.now + 60, web=True), self.now)
        self.assertEqual(self.timed(again)[1], self.CLOSED)

    def test_closings_that_cannot_be_read_back_open_nothing(self):
        """One row nobody can read loses the store while the runs' grants live on."""
        from state import StateFile
        folder, count = os.path.join(self.dir.name, "lost"), self.desk.web_count
        stores = lambda c: {"egress_web": c, "egress_web_ends": c.ends}
        kept = StateFile(folder, stores(count), clock=lambda: self.now)
        self.assertTrue(kept.acquire())
        self.desk.save = kept.save
        before = self.run_with()["grant"]
        self.desk.close_web("example", "777001")
        with open(kept.path, encoding="utf-8") as handle:
            data = json.load(handle)
        data["stores"]["egress_web_ends"]["example/777001"][0] = "x"
        with open(kept.path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        for _ in range(2):              # and it is still known at the start after that
            self.desk.web_count = self.fresh(egress.WebCount())
            store = StateFile(folder, stores(self.desk.web_count), clock=lambda: self.now)
            store.load()
            self.assertEqual(self.timed(before)[1], {**self.CLOSED, "why": "lost"})
            self.assertTrue(store.save())
        self.now += 60
        self.assertEqual(self.timed(self.run_with(run_id="777005")["grant"])[1]["bytes"], 4096, "a run from after it has its web")


class SmallCap(EgressCase):
    """After a run cloned another private repository, a small cap counts for what it still sends out (docs/security.md)."""

    def setUp(self):
        super().setUp()
        self.small(2000, 60)
        self.broker.egress.save = lambda: True
        self.broker.egress.homes = self.broker.homes
        self.broker.homes.replace("example", {"app": "github", "site": "github", "code": "github"}, 5, self.now, public=("site",))

    on, web = OpenWeb.on, OpenWeb.web

    def small(self, size, requests):
        data = json.loads(json.dumps(EGRESS))
        data["businesses"]["example"]["web"] = {"bytes": 10000, "requests": 250, "small": {"bytes": size, "requests": requests}}
        self.on(data)

    def run_with(self, web=True, **extra):
        return self.grant(repository="example-org/app", issue=4, web=web, **{"reads": "company", **extra})["egress"]

    def read(self, grant, repository="example-org/code", token=PROXY_TOKEN, body=None):
        body = json.dumps({"grant": grant, "repository": repository}).encode() if body is None else body
        return self.port.handle("POST", "/v1/egress/read", {"authorization": f"Bearer {token}"}, "192.0.2.30", body)

    def test_the_clone_comes_first(self):
        grant = self.run_with()["grant"]
        self.assertEqual(self.read(grant), (200, {"private": True}))
        self.assertEqual((self.egress_line()["reason"], self.egress_line()["read"], self.egress_line()["small"]), ("private", "example-org/code", 2000))
        self.assertEqual(self.web(grant, 1500), (200, {"bytes": 1500, "requests": 20, "more": True, "why": "company"}))
        self.assertEqual(self.web(grant, 1500), (200, {"bytes": 500, "requests": 20, "more": False, "why": "company"}))
        self.assertEqual(self.web(grant, 1500), (200, {"bytes": 0, "requests": 0, "more": False, "why": "company"}))
        self.assertEqual(self.egress_line()["spent"], 2000)

    def test_what_the_session_port_asks_for_a_run_is_the_same_cap(self):
        first, second = self.run_with()["grant"], self.run_with(run_id="777011")["grant"]
        ask = self.broker.egress.may_have_words
        self.assertIs(ask("example", "777001"), True)
        self.assertEqual(self.web(first, 4096)[1], {"bytes": 2000, "requests": 20, "more": False, "why": "company"})
        self.broker.egress.save = lambda: False
        self.assertIs(ask("example", "777011"), False)
        self.run_with(web=False, run_id="777012")
        self.assertIs(ask("example", "777012"), True, "a run without the open web, a call of VECTOR's: a disk that fails stops neither")
        self.assertEqual(self.web(second, 4096)[0], 503)
        self.assertIs(ask("other", "1"), True, "no small cap, nothing to lower")

    def test_the_tick_is_told_which_runs_were_given_private_words(self):
        """For their tickets, whatever became of their web (docs/security.md, "What may reach a public repository")."""
        count, told = self.broker.egress.web_count, lambda: self.broker.egress.web_count.ends.told("example", self.now)
        self.assertEqual(told(), {"company": [], "lab": []})
        self.run_with(run_id="777011")
        grant = self.run_with()["grant"]
        self.assertEqual(self.read(grant, "example-org/site"), (200, {"private": False}))
        self.assertEqual(told(), {"company": [], "lab": []}, "a public repository")
        self.read(grant)
        self.broker.egress.lower_web("example", "777011", (0, 0), "lab", self.now)
        self.assertEqual(told(), {"company": ["777001"], "lab": ["777011"]})
        self.assertEqual(count.ends.told("other", self.now), {"company": [], "lab": []}, "another company's are its own")
        self.now += 15 * 86400
        self.assertEqual(told()["lab"], ["777011"], "as long as the tick decides a run's tickets")
        count.ends.lost(self.now)
        self.assertEqual(told()["lost_at"], int(self.now))
        self.now += 2 * 86400
        self.assertEqual((told()["company"], told()["lab"]), ([], []))

    def test_with_no_small_cap_the_run_is_remembered_and_its_web_stays_whole(self):
        data = json.loads(json.dumps(EGRESS))
        data["businesses"]["example"]["web"] = {"bytes": 10000, "requests": 250}
        self.on(data)
        self.broker.egress.save = lambda: False
        grant = self.run_with()["grant"]
        self.assertEqual(self.read(grant), (200, {"private": True}), "nothing is lowered, so nothing waits for the disk")
        self.assertIs(self.broker.egress.may_have_words("example", "777012"), True)
        self.broker.egress.save = lambda: True
        self.assertEqual(self.web(grant, 5000)[1], {"bytes": 5000, "requests": egress.WEB_SLICE_REQUESTS, "more": True})
        ends = self.broker.egress.web_count.ends
        self.assertEqual(ends.told("example", self.now)["company"], ["777001", "777012"])
        again = egress.WebEnds()
        self.assertEqual(again.restore(json.loads(json.dumps(ends.snapshot(self.now))), self.now), 2, "over a restart")
        self.assertEqual(again.told("example", self.now)["company"], ["777001", "777012"])
        self.broker.egress.lower_web("example", "777001", (0, 0), "lab", self.now)
        self.assertEqual((self.web(grant, 10)[1]["bytes"], ends.told("example", self.now)["lab"]), (0, ["777001"]), "the lab closes it all the same")

    def test_its_requests_run_out_too(self):
        grant = self.run_with()["grant"]
        self.read(grant)
        self.assertEqual([self.web(grant, 10)[1]["requests"] for _ in range(4)], [20, 20, 20, 0])
        self.assertEqual(self.egress_line()["spent"], 30, "the count stays what was handed out")

    def test_the_web_comes_first(self):
        grant = self.run_with()["grant"]
        self.web(grant, 5000)
        self.read(grant)
        self.assertEqual(self.web(grant, 4096)[1]["bytes"], 2000)
        self.assertEqual(self.web(grant, 4096)[1]["bytes"], 0)

    def test_little_was_left_already(self):
        grant = self.run_with()["grant"]
        self.web(grant, 9500)
        self.read(grant)
        self.assertEqual(self.web(grant, 4096)[1]["bytes"], 500, "never more than there was")

    def test_a_second_clone_gives_nothing_back(self):
        grant = self.run_with()["grant"]
        self.read(grant)
        self.web(grant, 1800)
        for again in ("example-org/code", "example-org/other"):
            self.assertEqual(self.read(grant, again), (200, {"private": True}))
        self.assertEqual(self.web(grant, 4096)[1]["bytes"], 200)

    def test_a_public_one_costs_nothing_and_an_unknown_one_counts_as_private(self):
        grant = self.run_with()["grant"]
        for repository in ("example-org/Site", "example-org/app"):
            self.assertEqual(self.read(grant, repository), (200, {"private": False}), repository)
        self.assertEqual(self.web(grant, 9000)[1]["bytes"], 9000)
        self.broker.homes.replace("example", {"site": "github"}, 6, self.now - 7 * 3600, public=("site",))      # no tick has said it for hours
        other = self.run_with(run_id="777009")["grant"]
        self.assertEqual(self.read(other, "example-org/site"), (200, {"private": True}))

    def test_every_grant_of_the_run_and_no_other_run(self):
        first, other = self.run_with()["grant"], self.run_with(run_id="777005")["grant"]
        self.read(first)
        second = self.broker.egress.grants.issue(egress.EgressGrant("example", "777001", "2", "author", "example-org/app", 4, self.now + 60, web=True, reads="company"), self.now)
        self.assertEqual(self.web(second, 6000)[1]["bytes"], 2000)
        self.assertEqual(self.web(other, 6000)[1]["bytes"], 6000)

    def test_on_disk_before_the_answer(self):
        from state import StateFile
        folder, desk = os.path.join(self.dir.name, "small"), self.broker.egress
        kept = StateFile(folder, {"egress_web": desk.web_count, "egress_web_ends": desk.web_count.ends}, clock=lambda: self.now)
        self.assertTrue(kept.acquire())
        desk.save = kept.save
        grant = self.run_with()["grant"]
        self.web(grant, 1000)
        self.assertEqual(self.read(grant)[0], 200)
        count, found = egress.WebCount(), desk.grants.find(grant, self.now)
        StateFile(folder, {"egress_web": count, "egress_web_ends": count.ends}, clock=lambda: self.now).load()
        self.assertEqual(count.take(found, 72 * 1024, (10000, 250), self.now)[0], 2000)
        older = egress.WebCount()     # a broker from before this reads the count alone
        StateFile(folder, {"egress_web": older}, clock=lambda: self.now).load()
        self.assertEqual(older.spent(found), (1000, 100))

    def test_a_disk_that_fails_is_said_and_the_cap_is_lowered_all_the_same(self):
        grant = self.run_with()["grant"]
        for save in (lambda: False, mock.Mock(side_effect=OSError), None):
            self.broker.egress.save = save
            self.assertEqual(self.read(grant)[0], 503)
        self.broker.egress.save = lambda: True
        self.assertEqual(self.web(grant, 4096)[1]["bytes"], 2000)

    def test_who_may_not_ask(self):
        grant, public = self.run_with()["grant"], self.run_with(run_id="777006", reads="public")["grant"]
        self.assertEqual(self.read(public), egress.FORBIDDEN)
        self.assertEqual(self.egress_line()["reason"], "no_company_reads")
        self.assertEqual(self.read(grant, token="q" * 64), egress.FORBIDDEN)
        for body in ({"grant": grant}, {"grant": grant, "repository": 1}, {"grant": grant, "repository": "code"}, {"grant": grant, "repository": "a/b/c"},
                     {"grant": grant, "repository": "example-org/code", "bytes": 1}):
            with self.subTest(body):
                self.assertEqual(self.read(grant, body=json.dumps(body).encode()), egress.FORBIDDEN)
        self.assertEqual(self.web(grant, 9000)[1]["bytes"], 9000)

    def test_the_proxy_is_told_when_to_ask(self):
        self.assertIs(self.resolve(self.run_with()["grant"])[1]["tell_reads"], True)
        self.assertIs(self.resolve(self.run_with(web=False, run_id="777007")["grant"])[1]["tell_reads"], True, "a run without the open web says it too")
        self.assertNotIn("tell_reads", self.resolve(self.run_with(run_id="777008", reads="public")["grant"])[1])

    def test_a_lab_with_no_small_cap_lowers_nothing(self):
        data = json.loads(json.dumps(EGRESS))
        data["businesses"]["example"]["web"] = {"bytes": 10000, "requests": 250}
        self.on(data)
        grant = self.run_with()["grant"]
        self.assertEqual(self.read(grant), (200, {"private": True}))
        self.assertEqual(self.web(grant, 9000), (200, {"bytes": 9000, "requests": 100, "more": True}))

    def test_closed_for_good_by_the_same_call(self):
        grant = self.run_with()["grant"]
        self.web(grant, 1000)
        self.assertTrue(self.broker.egress.lower_web("example", "777001", (0, 0), "company", self.now))
        self.read(grant)
        self.assertEqual(self.web(grant, 100)[1]["bytes"], 0)
        with self.assertRaises(ValueError):
            self.broker.egress.lower_web("example", "777001", (0, 0), "a reason nobody knows", self.now)

    def test_the_small_cap_in_the_configuration(self):
        whole = {"bytes": 10000, "requests": 250}
        for bad in (1, {}, {"bytes": 2000}, {"bytes": 2000, "requests": 0}, {"bytes": 20000, "requests": 5}, {"bytes": 2000, "requests": 251}, {"bytes": 2000, "requests": 5, "x": 1}):
            data = json.loads(json.dumps(EGRESS))
            data["businesses"]["example"]["web"] = {**whole, "small": bad}
            with self.subTest(bad), self.assertRaises(egress.EgressConfigError):
                egress.parse_egress_config(json.dumps(data), BUSINESSES)

    def test_a_file_that_is_not_one(self):
        for bad in ([1, 2, 3], [1, 2, 3, "x"], [1, -2, 3, "company"], [True, 2, 3, "company"], "x"):
            with self.subTest(bad), self.assertRaises(ValueError):
                egress.WebEnds().restore({"example/1": bad}, self.now)


if __name__ == "__main__":
    unittest.main()


class GoesOn(EgressCase):
    """A run that goes on from an earlier one can hold what that one read: a cap of its own would be a second one for the
    same words (docs/security.md, "A run that goes on from an earlier one")."""

    on, web, small, run_with, read = OpenWeb.on, OpenWeb.web, SmallCap.small, SmallCap.run_with, SmallCap.read

    def setUp(self):
        super().setUp()
        self.small(2000, 60)
        self.broker.egress.save = lambda: True
        self.broker.egress.homes = self.broker.homes
        self.broker.homes.replace("example", {"app": "github", "code": "github"}, 5, self.now)

    def told(self):
        return self.broker.egress.web_count.ends.told("example", self.now)

    def test_a_first_run_has_the_whole_cap(self):
        self.assertEqual(self.web(self.run_with()["grant"], 5000), (200, {"bytes": 5000, "requests": 100, "more": True}))

    def test_one_that_goes_on_has_the_small_one_from_its_start(self):
        self.run_with()
        for number, after in (("777050", ["777001"]), ("777051", ["12", "777001"]), ("777052", None)):
            with self.subTest(after=after):
                said = self.run_with({"after": after}, run_id=number)
                self.assertIs(said["web"], True)
                self.assertEqual(self.web(said["grant"], 5000), (200, {"bytes": 2000, "requests": 20, "more": False, "why": "after"}))
                self.assertEqual(self.web(said["grant"], 1)[1]["bytes"], 0)
                self.assertEqual([line["web_after"] for line in self.lines if line.get("web_after")][-1], after or "unknown")
        self.assertEqual(self.told(), {"company": [], "lab": []}, "nobody knows of a private word: its tickets go where they went")

    def test_the_lab_closed_it_for_those_after_too(self):
        self.run_with()
        self.broker.egress.lower_web("example", "777001", (0, 0), "lab", self.now)
        second = self.run_with({"after": ["777001"]}, run_id="777050")
        third = self.run_with({"after": ["777050"]}, run_id="777051")
        for said in (second, third):
            self.assertEqual(self.web(said["grant"], 1), (200, {"bytes": 0, "requests": 0, "more": False, "why": "lab"}))
        self.assertEqual(self.told()["lab"], ["777001", "777050", "777051"])

    def test_private_words_are_remembered_down_the_line(self):
        self.read(self.run_with()["grant"])
        self.run_with({"after": ["777001"]}, run_id="777050")
        later = self.run_with({"after": ["777050"]}, run_id="777051")
        self.assertEqual(self.told()["company"], ["777001", "777050", "777051"])
        self.assertEqual(self.web(later["grant"], 1)[1]["why"], "company")

    def test_what_it_reads_itself_is_remembered_though_the_cap_stays(self):
        grant = self.run_with({"after": None})["grant"]
        self.assertEqual(self.read(grant), (200, {"private": True}))
        self.assertEqual(self.told()["company"], ["777001"])
        self.assertEqual(self.web(grant, 5000)[1], {"bytes": 2000, "requests": 20, "more": False, "why": "company"})

    def test_a_ticket_again_gives_nothing_back(self):
        grant = self.run_with({"after": None})["grant"]
        self.web(grant, 1500)
        self.broker.egress.goes_on("example", "777001", None)
        self.assertEqual(self.web(grant, 1500)[1]["bytes"], 500)

    def test_not_on_disk_no_open_web(self):
        self.broker.egress.save = lambda: False
        said = self.run_with({"after": ["12"]})
        self.assertNotIn("web", said, "the run starts, without it")
        self.assertEqual(self.web(said["grant"]), egress.FORBIDDEN)
        self.assertIn("web_left_out", [line.get("decision") for line in self.lines])
        self.broker.egress.save = lambda: True
        self.assertIs(self.run_with(run_id="777050")["web"], True)

    def test_a_lab_with_no_small_cap(self):
        data = json.loads(json.dumps(EGRESS))
        data["businesses"]["example"]["web"] = {"bytes": 10000, "requests": 250}
        self.on(data)
        self.assertEqual(self.web(self.run_with({"after": ["12"]})["grant"], 5000)[1], {"bytes": 5000, "requests": 100, "more": True})
        self.broker.egress.lower_web("example", "777001", (0, 0), "lab", self.now)
        self.assertEqual(self.web(self.run_with({"after": ["777001"]}, run_id="777050")["grant"], 1)[1]["bytes"], 0, "closed is closed")

    def test_a_business_without_the_open_web_lowers_nothing(self):
        self.on(EGRESS)
        self.assertNotIn("web", self.run_with({"after": None}))
        self.assertEqual(self.broker.egress.web_count.ends.snapshot(self.now), {})

    def test_a_word_of_a_later_broker_counts_as_private_words(self):
        ends = egress.WebEnds()
        ends.restore({"example/1": [5, 5, int(self.now) + 60, "later"]}, self.now)
        self.assertEqual(ends.why(["example/1", "example/2"], self.now), "later")
        ends.lower("example/1", (3, 3), "after", self.now)
        self.assertEqual(ends.of("example/1", self.now), (3, 3, "later"))

    def test_what_no_ticket_job_says(self):
        for number, web in enumerate(({}, {"after": []}, {"after": "12"}, {"after": [12]}, {"after": ["12.1"]}, {"after": ["0"]}, {"after": ["12"], "more": 1},
                                      {"after": ["12"] * (broker.MAX_WEB_AFTER + 1)}, [], "after", None)):
            with self.subTest(web=web):
                self.assertEqual(self.ask_with("author", "7781%02d" % number, repository="example-org/app", issue=4, web=web)[0], 403)
        self.assertEqual(self.ask_with("reviewer", "778150", repository="example-org/app", web={"after": None})[0], 403)


class CompanyReads(EgressCase):
    """Which of its company's other repositories a run's git may read: the ticket job's word, told to the proxy."""

    def test_the_word_reaches_the_proxy_and_outlives_a_restart(self):
        for number, word in enumerate(("company", "public")):
            grant = self.grant(run_id=f"77710{number}", repository="example-org/app", issue=4, reads=word)["egress"]["grant"]
            self.assertEqual(self.resolve(grant)[1]["reads"], word)
            grants = egress.EgressGrants()
            grants.restore(json.loads(json.dumps(self.broker.egress.grants.snapshot(self.now))), self.now)
            self.assertEqual(grants.find(grant, self.now).reads, word)
        self.assertNotIn("reads", self.resolve(self.grant(run_id="777200", repository="example-org/app", issue=4)["egress"]["grant"])[1])

    def test_a_ticket_not_yet_redeemed_keeps_it(self):
        ticket = self.ask_with(run_id="777300", repository="example-org/app", issue=4, reads="company")[1]["ticket"]
        kept = json.loads(json.dumps(self.broker.memory.snapshot(self.now)))
        self.assertEqual([t["reads"] for t in kept["tickets"].values()], ["company"])
        for t in kept["tickets"].values():
            t["reads"] = "all"
        self.broker.memory.restore(kept, self.now)
        grant = self.redeem(ticket)[1]["egress"]["grant"]
        self.assertNotIn("reads", self.resolve(grant)[1], "a word it doesn't know is none")

    def test_who_may_not_ask_for_it(self):
        app = {"repository": "example-org/app"}
        for purpose, extra in (("author", {"reads": "all", **app}), ("author", {"reads": True, **app}), ("author", {"reads": ["company"], **app}), ("author", {"reads": None, **app}),
                               ("author", {"reads": "company"}), ("reviewer", {"reads": "public", **app})):
            with self.subTest((purpose, extra)):
                self.assertNotEqual(self.ask_with(purpose, "7790%02d" % len(self.lines), **extra)[0], 200)
