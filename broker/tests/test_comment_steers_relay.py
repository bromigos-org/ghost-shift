"""Comments that steer through the broker (docs/sessions.md, "Comments that
steer"): `POST /v1/sessions/steers` takes the tick's identity only and a
strict body, and relays it to the store's `/v1/steers` with the relay's
writer token and the business the identity names, as the tick's events go.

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
from test_session_grant import ANCHOR, APPEND, RELAY_TOKEN, SessionCase  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Steers(SessionCase):
    STEER = {"key": "gh/42/901/" + "a" * 12, "anchor": ANCHOR, "author": "nick", "text": "Only CSV for this ticket."}

    def setUp(self):
        super().setUp()
        self.calls = []

        def send(url, headers, body, timeout):
            self.calls.append({"url": url, "headers": dict(headers), "body": body})
            steers = json.loads(body)["steers"]
            return 200, json.dumps({"schema": 1, "results": [{"key": s["key"], "result": "sent", "kind": "steer"} for s in steers]}).encode()

        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, send)

    def steers(self, steers, token=None):
        body = steers if isinstance(steers, bytes) else json.dumps({"steers": steers}).encode()
        return self.broker.handle("POST", "/v1/sessions/steers", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", body)

    def test_relayed_with_the_relays_token_for_the_ticks_business(self):
        status, raw = self.steers([self.STEER])
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["results"][0]["result"], "sent")
        (call,) = self.calls
        self.assertTrue(call["url"].endswith("/v1/steers"))
        self.assertEqual((call["headers"]["Authorization"], call["headers"]["Session-Tenant"]), (f"Bearer {RELAY_TOKEN}", "example"))
        self.assertEqual(json.loads(call["body"]), {"steers": [self.STEER]})

    def test_only_the_ticks_identity_and_a_strict_body(self):
        self.assertEqual(self.steers([self.STEER], token=sign(claims()))[0], 403)
        for bad in ([], [dict(self.STEER, key="gh/42/901")], [dict(self.STEER, author="two words")], [dict(self.STEER, anchor="claude:x")],
                    [dict(self.STEER, text="")], [dict(self.STEER, text="x" * 2001)], [dict(self.STEER, extra=1)], [self.STEER, self.STEER],
                    [dict(self.STEER, key=f"gh/42/{n}/" + "a" * 12) for n in range(1, 22)]):
            self.assertEqual(self.steers(bad)[0], 400, bad)
        self.assertEqual(self.calls, [], "nothing reached the store")
        self.assertIsNotNone(broker.parse_steers(json.dumps({"steers": [dict(self.STEER, text="line one\nline two")]}).encode()))


if __name__ == "__main__":
    unittest.main()
