"""The engine branches' pull request events from the bus through the broker
(docs/sessions.md, "Pull requests from the bus"): `POST
/v1/sessions/bus/pull-requests` takes the tick's identity alone and relays
to the store's `/v1/bus/pull-requests` with the relay's writer token.

Run: python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import test_broker  # noqa: E402
import test_ledger_relay  # noqa: E402
from test_broker import claims, sessions_claims, sign, tick_claims  # noqa: E402
from test_session_grant import APPEND, RELAY_TOKEN, SessionCase  # noqa: E402

ROUTE = "/v1/sessions/bus/pull-requests"


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class BusPullRequests(SessionCase):
    def setUp(self):
        super().setUp()
        self.calls = []

        def send(url, headers, body, timeout):
            self.calls.append({"url": url, "headers": dict(headers), "body": body})
            return 200, json.dumps({"schema": 1, "events": [{"seq": 4, "repo": "acme/app", "number": 12, "head": "agent/issue-7", "state": "closed",
                                                             "merged": True}], "next": 4, "more": False}).encode()

        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, send)

    def post(self, body, token):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", ROUTE, {"authorization": f"Bearer {token}"}, "192.0.2.12", raw)

    def test_the_tick_reads_them(self):
        status, raw = self.post({"schema": 1, "after": 3}, sign(tick_claims()))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["events"][0]["head"], "agent/issue-7")
        call = self.calls[-1]
        self.assertTrue(call["url"].endswith("/v1/bus/pull-requests"))
        self.assertEqual((call["headers"]["Authorization"], call["headers"]["Session-Tenant"]), (f"Bearer {RELAY_TOKEN}", "example"))
        self.assertEqual(json.loads(call["body"]), {"schema": 1, "after": 3}, "relayed as it came")

    def test_no_other_identity(self):
        for why, token in {"an account's job": sign(claims()), "the session store's run": sign(sessions_claims()),
                           "a ledgers job": test_ledger_relay.LedgersJob.ledgers_claims(test_ledger_relay.LedgersJob)}.items():
            self.assertEqual(self.post({"schema": 1}, token)[0], 403, why)
        self.assertEqual(self.calls, [])
        self.assertNotIn(ROUTE, broker.SESSIONS_ROUTES)

    def test_the_shape_the_limit_and_an_older_store(self):
        for bad in (b"[1]", {"after": 1}):
            self.assertEqual(self.post(bad, sign(tick_claims()))[0], 400, bad)
        self.assertEqual(self.broker.body_limit("POST", ROUTE), broker.MAX_BUS_PULL_REQUESTS_BYTES)
        self.assertEqual(self.broker.handle("GET", ROUTE, {"authorization": f"Bearer {sign(tick_claims())}"}, "x")[0], 405)
        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, lambda url, headers, body, timeout: (404, b"{}"))
        status, answer = self.post({"schema": 1}, sign(tick_claims()))
        self.assertEqual(status, 502)
        self.assertIn("older", answer["error"])



class BusChecks(BusPullRequests):
    """`POST /v1/sessions/bus/checks` (docs/sessions.md, "Checks from the bus"): the same, to the store's /v1/bus/checks."""

    def post(self, body, token):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", "/v1/sessions/bus/checks", {"authorization": f"Bearer {token}"}, "192.0.2.12", raw)

    def test_the_tick_reads_them(self):
        status, _raw = self.post({"schema": 1, "since": "2026-12-14T08:00:00Z"}, sign(tick_claims()))
        self.assertEqual(status, 200)
        call = self.calls[-1]
        self.assertTrue(call["url"].endswith("/v1/bus/checks"))
        self.assertEqual(call["headers"]["Session-Tenant"], "example")
        self.assertEqual(json.loads(call["body"]), {"schema": 1, "since": "2026-12-14T08:00:00Z"})

    def test_no_other_identity(self):
        self.assertEqual(self.post({"schema": 1}, sign(sessions_claims()))[0], 403)
        self.assertEqual(self.calls, [])
        self.assertNotIn("/v1/sessions/bus/checks", broker.SESSIONS_ROUTES)

    def test_the_shape_the_limit_and_an_older_store(self):
        self.assertEqual(self.post({"after": 1}, sign(tick_claims()))[0], 400)
        self.assertEqual(self.broker.body_limit("POST", "/v1/sessions/bus/checks"), broker.MAX_BUS_PULL_REQUESTS_BYTES)
        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, lambda url, headers, body, timeout: (404, b"{}"))
        status, answer = self.post({"schema": 1}, sign(tick_claims()))
        self.assertEqual(status, 502)
        self.assertIn("/v1/bus/checks", answer["error"])


class BusLabPulls(BusChecks):
    """`POST /v1/sessions/bus/lab-pulls` (docs/sessions.md, "Lab pull requests from the bus"): the same, to the store's
    /v1/bus/lab-pulls, logged as its own event."""
    ROUTE, STORE = "/v1/sessions/bus/lab-pulls", "/v1/bus/lab-pulls"

    def post(self, body, token):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", self.ROUTE, {"authorization": f"Bearer {token}"}, "192.0.2.12", raw)

    def test_the_tick_reads_them(self):
        status, _raw = self.post({"schema": 1, "since": "2026-12-14T08:00:00Z"}, sign(tick_claims()))
        self.assertEqual(status, 200)
        self.assertTrue(self.calls[-1]["url"].endswith(self.STORE))
        self.assertEqual(self.calls[-1]["headers"]["Session-Tenant"], "example")

    def test_no_other_identity(self):
        self.assertEqual(self.post({"schema": 1}, sign(sessions_claims()))[0], 403)
        self.assertEqual(self.calls, [])
        self.assertNotIn(self.ROUTE, broker.SESSIONS_ROUTES)

    def test_the_shape_the_limit_and_an_older_store(self):
        self.assertEqual(self.post({"after": 1}, sign(tick_claims()))[0], 400)
        self.assertEqual(self.broker.body_limit("POST", self.ROUTE), broker.BUS_LIMITS.get(self.ROUTE, broker.MAX_BUS_PULL_REQUESTS_BYTES))
        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, lambda url, headers, body, timeout: (404, b"{}"))
        status, answer = self.post({"schema": 1}, sign(tick_claims()))
        self.assertEqual(status, 502)
        self.assertIn(self.STORE, answer["error"])


class ForgeTexts(BusLabPulls):
    """`POST /v1/sessions/forge/texts` (docs/sessions.md, "Who edited what on the lab forge"): the same again."""
    ROUTE, STORE = "/v1/sessions/forge/texts", "/v1/forge/texts"


class ForgeTextsUnseen(BusLabPulls):
    ROUTE, STORE = "/v1/sessions/forge/texts/unseen", "/v1/forge/texts/unseen"


class ForgeTextsWords(BusLabPulls):
    ROUTE, STORE = "/v1/sessions/forge/texts/words", "/v1/forge/texts/words"


class ForgeOrigins(BusLabPulls):
    """`POST /v1/sessions/forge/origins/read` (docs/sessions.md, "Tickets from before a move"): the same again."""
    ROUTE, STORE = "/v1/sessions/forge/origins/read", "/v1/forge/origins/read"


class ForgeOriginsKeep(BusLabPulls):
    ROUTE, STORE = "/v1/sessions/forge/origins/keep", "/v1/forge/origins/keep"


class ForgeOriginsEnd(BusLabPulls):
    ROUTE, STORE = "/v1/sessions/forge/origins/end", "/v1/forge/origins/end"


if __name__ == "__main__":
    unittest.main()
