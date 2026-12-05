"""The tick's links through the broker (docs/sessions.md, "Links"):
`POST /v1/sessions/links` takes the tick's identity only and
relays to the store's `/v1/links` with the relay's writer token and the
business the identity names, like the job posts.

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
from test_broker import claims, sign, tick_claims  # noqa: E402
from test_session_grant import APPEND, RELAY_TOKEN, SessionCase  # noqa: E402

LINK = {"from": "pr:app#12", "to": "ticket:app#7", "kind": "implements"}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Relayed(SessionCase):
    def setUp(self):
        super().setUp()
        self.calls = []

        def send(url, headers, body, timeout):
            self.calls.append({"url": url, "headers": dict(headers), "body": body})
            items = json.loads(body).get("links") or []
            return 200, json.dumps({"schema": 1, "results": [{**i, "result": "linked"} for i in items]}).encode()

        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, send)

    def relay(self, body, token=None):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", "/v1/sessions/links", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", raw)

    def test_links_go_on_with_the_relays_token(self):
        status, raw = self.relay({"schema": 1, "links": [LINK]})
        self.assertEqual(status, 200, raw)
        call = self.calls[-1]
        self.assertTrue(call["url"].endswith("/v1/links"))
        self.assertEqual((call["headers"]["Authorization"], call["headers"]["Session-Tenant"]), (f"Bearer {RELAY_TOKEN}", "example"))
        self.assertEqual(json.loads(call["body"])["links"], [LINK])

    def test_only_the_ticks_identity_and_a_batch(self):
        self.assertEqual(self.relay({"schema": 1, "links": [LINK]}, token=sign(claims()))[0], 403)
        for bad in ({"schema": 1, "links": "x"}, {"schema": 2, "links": []}, b"not json"):
            self.assertEqual(self.relay(bad)[0], 400, bad)
        self.assertEqual(self.broker.body_limit("POST", "/v1/sessions/links"), broker.MAX_LINKS_BYTES)
        self.assertEqual(self.relay(b"{" + b" " * broker.MAX_LINKS_BYTES + b"}")[0], 413)
        self.assertIn("/v1/sessions/links", broker.SESSIONS_ROUTES)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
