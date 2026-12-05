"""The credential state the broker keeps for the shift doctor
(credentials.py; docs/shift-doctor.md, "Credentials"): returned as a
`credentials` block in POST /v1/observe, for the asking business only, and
never a value."""

import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import credentials  # noqa: E402
import linear  # noqa: E402
import test_broker  # noqa: E402
import test_observe  # noqa: E402
from test_broker import ACCOUNT_ONE, ACCOUNT_TWO, NOW, PLANE_TOKEN, PLANE_URL, FakePlane, claims, sign, tick_claims  # noqa: E402
from test_linear import CLIENT_ID, CLIENT_SECRET, LINEAR_TOKEN, LINEAR_URL, TOKEN_URL, FakeLinear, FakeTokenEndpoint  # noqa: E402
from test_observe import observe_claims  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


# What a value could look like in the answer: any of the test tokens, or
# anything shaped like a token at all.
SECRET_SHAPES = re.compile(r"sk-ant-|lin_api_|lin_oauth_|plane_api_|account-(one|two)-|s3cr3t|ghosts-app-|[A-Za-z0-9_-]{32,}")


class Credentials(test_broker.Case):
    def setUp(self):
        super().setUp()
        self.prom = test_observe.FakePrometheus()
        config = broker.parse_observe_config(json.dumps({"prometheus": "http://prometheus.monitoring:9090", "businesses": ["example"],
                                                         "queries": test_observe.QUERIES}), {"example"})
        self.broker.observe_desk = broker.ObserveDesk(config, get=self.prom, clock=lambda: self.mono)
        self.plane_dir = os.path.join(self.dir.name, "plane")
        os.makedirs(os.path.join(self.plane_dir, "example"))
        self.write(self.plane_dir, broker.PLANE_TOKEN_FILE, PLANE_TOKEN)
        self.plane = FakePlane(self.now)
        sites = broker.parse_plane_config(json.dumps({"businesses": {"example": {"url": PLANE_URL, "workspace": "acme"}}}), {"example", "empty"})
        self.broker.plane = broker.PlaneDesk(sites, self.plane_dir, send=self.plane, clock=lambda: self.now, monotonic=lambda: self.mono)
        self.linear_dir = os.path.join(self.dir.name, "linear")
        os.makedirs(os.path.join(self.linear_dir, "example"))
        self.write(self.linear_dir, linear.LINEAR_TOKEN_FILE, LINEAR_TOKEN)
        self.graphql = FakeLinear(self.now)
        self.tokens = FakeTokenEndpoint()
        linear_sites = linear.parse_linear_config(json.dumps({"businesses": {"example": {"url": LINEAR_URL, "workspace": "acme"}}}), {"example", "empty"})

        def send(url, headers, body, timeout):
            return self.tokens(url, headers, body, timeout) if url == TOKEN_URL else self.graphql(url, headers, body, timeout)

        self.broker.linear = linear.LinearDesk(linear_sites, self.linear_dir, send=send, clock=lambda: self.now, monotonic=lambda: self.mono)
        self.broker.book = credentials.CredentialBook(lambda: self.now)

    def ask(self, token):
        return self.broker.handle("POST", "/v1/observe", {"authorization": f"Bearer {token}"}, "192.0.2.50", b'{"schema": 1}')

    def last_line(self) -> dict:
        return [line for line in self.lines if line.get("event") == "observe"][-1]

    def write(self, directory, name, value, business="example"):
        with open(os.path.join(directory, business, name), "w", encoding="ascii") as handle:
            handle.write(value + "\n")

    def block(self) -> dict:
        self.now += broker.OBSERVE_MIN_INTERVAL_SECONDS + 1
        status, answer = self.ask(sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))
        self.assertEqual(status, 200, self.lines[-1])
        self.answer = answer
        block = answer["credentials"]
        self.assertEqual(block["schema"], 1)
        return {item["name"]: item for item in block["items"]}

    def tick(self, route, body):
        return self.broker.handle("POST", route, {"authorization": f"Bearer {sign(tick_claims())}"}, "192.0.2.11", json.dumps(body).encode())

    def test_the_block_is_present_and_holds_no_value(self):
        self.write(self.dir.name, "claude_1_issued", "2026-11-29")
        self.write(self.linear_dir, "linear_token_expires", "2027-02-01T00:00:00Z")
        items = self.block()
        self.assertEqual(sorted(items), ["claude_1", "claude_2", "linear", "plane"])
        one = items["claude_1"]
        self.assertEqual((one["service"], one["kind"], one["present"], one["expiry"]), ("claude", "setup_token", True, "metadata"))
        self.assertEqual(one["issued_at"], "2026-11-29T00:00:00Z")
        self.assertEqual(one["expires_at"], "2027-11-29T00:00:00Z", "a setup token lives a year")
        self.assertEqual((items["claude_2"]["expires_at"], items["claude_2"]["expiry"]), (None, "unknown"))
        self.assertEqual((items["linear"]["kind"], items["linear"]["expires_at"], items["linear"]["expiry"]), ("api_key", "2027-02-01T00:00:00Z", "metadata"))
        self.assertEqual((items["plane"]["kind"], items["plane"]["present"], items["plane"]["last_ok"]), ("api_key", True, None))
        text = json.dumps(self.answer["credentials"])
        self.assertIsNone(SECRET_SHAPES.search(text), text)
        for value in (ACCOUNT_ONE, ACCOUNT_TWO, PLANE_TOKEN, LINEAR_TOKEN):
            self.assertNotIn(value, json.dumps(self.answer))
            self.assertNotIn(value, json.dumps(self.lines))

    def test_the_log_line_is_unchanged(self):
        self.block()
        line = self.last_line()
        self.assertEqual(set(line) - {"time", "remote", "repository", "run_id", "run_attempt", "workflow", "environment"},
                         {"event", "decision", "reason", "business", "queries", "answered"})
        self.assertNotIn("credential", json.dumps(self.lines))

    def test_a_redeemed_token_is_ok_and_a_missing_one_refused(self):
        self.now += 10
        ticket = self.ask_ticket(account=1)
        self.assertEqual(self.redeem(ticket)[0], 200)
        # No ticket for an account without a token: refused at the ticket.
        self.assertEqual(self.ask_ticket(account=3, status=404), None)
        # A token removed after its ticket was made: refused at the redeem.
        ticket = self.ask_ticket(account=2)
        os.remove(os.path.join(self.dir.name, "example", "claude_2"))
        self.assertEqual(self.redeem(ticket)[0], 404)
        items = self.block()
        self.assertIsNotNone(items["claude_1"]["last_ok"])
        self.assertIsNone(items["claude_1"]["last_refused"])
        three = items["claude_3"]
        self.assertEqual((three["present"], three["refused_reason"], three["refusals_24h"]), (False, "no_such_account", 1))
        self.assertEqual((items["claude_2"]["present"], items["claude_2"]["refusals_24h"]), (False, 1))
        # A day later the refusal is no longer recent; its time stays.
        self.now += credentials.REFUSAL_WINDOW_SECONDS + 1
        three = self.block()["claude_3"]
        self.assertEqual(three["refusals_24h"], 0)
        self.assertIsNotNone(three["last_refused"])

    def ask_ticket(self, account: int, status: int = 200):
        token = sign(claims(environment=f"agent-account-{account}", sub=f"repo:{test_broker.REPO}:environment:agent-account-{account}",
                            run_id=f"77700{account}", iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        got, body = self.broker.handle("POST", "/v1/ticket", {"authorization": f"Bearer {token}"}, "192.0.2.9", json.dumps({"purpose": "author"}).encode())
        self.assertEqual(got, status, self.lines[-1])
        return body.get("ticket")

    def redeem(self, ticket):
        return self.broker.handle("POST", "/v1/redeem", {"authorization": f"Bearer {ticket}"}, "192.0.2.10")

    def test_plane_ok_and_refused(self):
        self.write(self.plane_dir, "plane_token_expires", "2026-12-05")
        self.assertEqual(self.tick("/v1/plane/items", {"projects": ["ACME"], "label": "ghost-ready"})[0], 200)
        plane = self.block()["plane"]
        self.assertIsNotNone(plane["last_ok"])
        self.assertEqual((plane["last_refused"], plane["expires_at"], plane["expiry"]), (None, "2026-12-05T00:00:00Z", "metadata"))
        self.plane.fail["projects/"] = 401
        self.broker.plane._cache.clear()
        self.assertEqual(self.tick("/v1/plane/items", {"projects": ["ACME"], "label": "ghost-ready"})[0], 502)
        plane = self.block()["plane"]
        self.assertEqual((plane["refused_reason"], plane["refusals_24h"]), ("http_401", 1))

    def test_the_linear_app_expiry_comes_from_the_oauth_answer_and_renews_itself(self):
        self.write(self.linear_dir, linear.CLIENT_ID_FILE, CLIENT_ID)
        self.write(self.linear_dir, linear.CLIENT_SECRET_FILE, CLIENT_SECRET)
        before = self.block()["linear"]
        self.assertEqual((before["kind"], before["renews"], before["expires_at"]), ("oauth_app", "auto", None))
        self.assertEqual(self.tick("/v1/linear/items", {"projects": ["ENG"], "label": "ghost-ready"})[0], 200)
        minted_at = self.now
        after = self.block()["linear"]
        self.assertEqual((after["expiry"], after["renews"]), ("oauth", "auto"))
        self.assertEqual(after["expires_at"], credentials.iso(minted_at + self.tokens.expires_in))
        self.assertEqual(after["renews_at"], credentials.iso(minted_at + self.tokens.expires_in * linear.OAUTH_RENEW_SHARE))
        self.assertIsNotNone(after["last_ok"])
        # The operator's date for the secret, when there is one, is the expiry that counts.
        self.write(self.linear_dir, "client_secret_expires", "2027-06-01")
        dated = self.block()["linear"]
        self.assertEqual((dated["expires_at"], dated["expiry"], dated["renews"]), ("2027-06-01T00:00:00Z", "metadata", "no"))

    def test_a_refused_app_is_seen(self):
        self.write(self.linear_dir, linear.CLIENT_ID_FILE, CLIENT_ID)
        self.write(self.linear_dir, linear.CLIENT_SECRET_FILE, CLIENT_SECRET)
        self.tokens.refuse = 401
        self.assertEqual(self.tick("/v1/linear/items", {"projects": ["ENG"], "label": "ghost-ready"})[0], 502)
        item = self.block()["linear"]
        self.assertEqual((item["refused_reason"], item["refusals_24h"], item["last_ok"]), ("oauth_token_401", 1, None))

    def test_another_business_sees_only_its_own(self):
        os.makedirs(os.path.join(self.dir.name, "empty"))
        self.write(self.dir.name, "claude_1", "x" * 50, business="empty")
        self.assertEqual(sorted(self.block()), ["claude_1", "claude_2", "linear", "plane"])
        self.assertEqual([i["name"] for i in self.broker.credentials("empty")], ["claude_1"])

    def test_metadata_is_strict(self):
        for text in ("2026-13-01", "2026-02-30", "tomorrow", "2026-11-29 10:00", "2026-11-29T10:00:00+01:00", ""):
            self.assertIsNone(credentials.parse_moment(text), text)
        self.assertEqual(credentials.parse_moment("2026-11-29T10:00:00Z"), 1795946400.0)
        # A file larger than a date is not metadata, whatever it begins with.
        self.write(self.dir.name, "claude_1_issued", "2026-11-29" + " " * 80)
        self.write(self.dir.name, "claude_2_issued", ACCOUNT_TWO)
        items = self.block()
        self.assertEqual((items["claude_1"]["expiry"], items["claude_2"]["expiry"]), ("unknown", "unknown"))

    def test_the_start_line(self):
        self.write(self.dir.name, "claude_1_issued", "2026-11-29")
        self.write(self.linear_dir, linear.CLIENT_ID_FILE, CLIENT_ID)
        self.write(self.linear_dir, linear.CLIENT_SECRET_FILE, CLIENT_SECRET)
        line = self.broker.credentials_line()
        self.assertEqual(line["example"], {"claude_1": "2027-11-29", "claude_2": "unknown", "plane": "unknown", "linear": "auto"})
        self.assertEqual(line["empty"], {})
        self.assertIsNone(SECRET_SHAPES.search(json.dumps(line)))


class Book(unittest.TestCase):
    def test_names_and_reasons_are_shaped_and_entries_capped(self):
        now = [float(NOW)]
        book = credentials.CredentialBook(lambda: now[0])
        book.refused("example", "plane", "api_key", "Bearer abc.def")
        self.assertEqual(book.held("example", "plane")["reason"], "refused")
        book.ok("example", "Not A Name", "api_key")
        self.assertEqual(book.names("example"), ["plane"])
        for n in range(credentials.MAX_ENTRIES + 5):
            now[0] += 1
            book.ok("b", f"claude_{n % 99 + 1}" if n < 99 else f"x{n}", "setup_token")
        self.assertLessEqual(len(book._entries), credentials.MAX_ENTRIES)
        for _ in range(credentials.MAX_REFUSALS_KEPT + 10):
            book.refused("example", "plane", "api_key", "http_401")
        self.assertEqual(len(book.held("example", "plane")["refusals"]), credentials.MAX_REFUSALS_KEPT)


if __name__ == "__main__":
    unittest.main()
