"""A step's diff through the broker (docs/sessions.md, "A step's diff"):
`POST /v1/sessions/diffs` takes the tick's identity only and
relays the diffs as they came to the store's `/v1/diffs` with the relay's
writer token and the business the identity names; the store checks and
screens them. A pull request's opening is a held adapter, so the tick asks
which ones the store has before it reads a diff.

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


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


DIFF = {"source": {"adapter": "gh-pr", "key": "pr/42/474/opened"},
        "record": {"schema": 1, "repo": "example-co/app", "base": "a1b2c3d", "head": "e4f5a6b", "pr": None,
                   "totals": {"files": 0, "added": 0, "removed": 0}, "truncated": False, "files": []}}


class Diffs(SessionCase):
    def setUp(self):
        super().setUp()
        self.calls = []

        def send(url, headers, body, timeout):
            self.calls.append({"url": url, "headers": dict(headers), "body": body})
            diffs = json.loads(body)["diffs"]
            return 200, json.dumps({"schema": 1, "results": [{"source": d["source"], "result": "kept"} for d in diffs]}).encode()

        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, send)

    def diffs(self, body, token=None):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", "/v1/sessions/diffs", {"authorization": f"Bearer {token or sign(tick_claims())}"}, "192.0.2.11", raw)

    def test_relayed_as_they_came_with_the_relays_token(self):
        status, raw = self.diffs({"schema": 1, "diffs": [DIFF]})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["results"][0]["result"], "kept")
        (call,) = self.calls
        self.assertTrue(call["url"].endswith("/v1/diffs"))
        self.assertEqual((call["headers"]["Authorization"], call["headers"]["Session-Tenant"]), (f"Bearer {RELAY_TOKEN}", "example"))
        self.assertEqual(json.loads(call["body"])["diffs"], [DIFF])
        line = [entry for entry in self.lines if entry.get("event") == "sessions_diffs"][-1]
        self.assertEqual((line["decision"], line["diffs"], line["kept"]), ("relayed", 1, 1))
        self.assertNotIn("record", json.dumps(line))

    def test_only_the_ticks_identity_and_an_object_with_diffs(self):
        self.assertEqual(self.diffs({"schema": 1, "diffs": [DIFF]}, token=sign(claims()))[0], 403)
        for bad in (b"[1]", {"diffs": [DIFF]}, {"schema": 1, "diffs": "x"}):
            self.assertEqual(self.diffs(bad)[0], 400, bad)
        self.assertEqual(self.calls, [], "nothing reached the store")

    def test_its_limit_and_its_held_adapter(self):
        self.assertEqual(self.broker.body_limit("POST", "/v1/sessions/diffs"), broker.MAX_DIFFS_BYTES)
        self.assertIn("/v1/sessions/diffs", broker.SESSIONS_ROUTES)
        self.assertTrue(broker.HELD_ADAPTERS["gh-pr"].fullmatch("pr/42/474/opened"))
        self.assertFalse(broker.HELD_ADAPTERS["gh-pr"].fullmatch("pr/42/474/merged"))


if __name__ == "__main__":
    unittest.main()
