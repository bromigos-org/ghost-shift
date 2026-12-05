"""Talk and steer through the session grant (docs/sessions.md, "A note to a
running ghost"): the hook says a note was read, the ghost answers one, and
every call to the store names the run the grant is for (`Session-Run`), so
the store gives a note to one run.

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
from test_session_grant import NOTES, SessionCase  # noqa: E402

NOTE = "msg_" + "a" * 26


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Notes(SessionCase):
    def test_read_and_reply_go_to_the_store_with_the_run(self):
        grant = self.grant()
        status, answer = self.call("POST", f"/v1/session/notes/{NOTE}/read", grant)
        self.assertEqual(status, 200, answer)
        call = self.store.calls[-1]
        self.assertEqual(call["url"], f"{NOTES}{NOTE}/read")
        self.assertRegex(call["headers"]["Session-Run"], r"^[0-9]+\.[0-9]+$", "the run comes from the grant")
        status, answer = self.call("POST", f"/v1/session/notes/{NOTE}/reply", grant, {"changes": "API first", "conflicts": False})
        self.assertEqual(status, 200, answer)
        self.assertEqual(json.loads(self.store.calls[-1]["body"]), {"changes": "API first", "conflicts": False})
        self.call("POST", f"/v1/session/notes/{NOTE}/delivered", grant)
        self.assertIn("Session-Run", self.store.calls[-1]["headers"])
        self.call("GET", "/v1/session/inbox?after=0&wait=0", grant)
        self.assertIn("Session-Run", self.store.calls[-1]["headers"])
        self.assertIn("reply", self.call("GET", "/v1/session/grant", grant)[1]["routes"])

    def test_a_reply_names_nothing_else_and_has_a_limit(self):
        grant = self.grant()
        self.assertEqual(self.call("POST", f"/v1/session/notes/{NOTE}/reply", grant, {"text": "x", "to": "GS-1"})[0], 400)
        self.assertEqual(self.call("POST", f"/v1/session/notes/{NOTE}/reply", None, {"text": "x"})[0], 403)
        old = broker.MAX_SESSION_REPLIES
        broker.MAX_SESSION_REPLIES = 1
        try:
            self.assertEqual(self.call("POST", f"/v1/session/notes/{NOTE}/reply", grant, {"text": "x"})[0], 200)
            self.assertEqual(self.call("POST", f"/v1/session/notes/{NOTE}/reply", grant, {"text": "y"})[0], 429)
        finally:
            broker.MAX_SESSION_REPLIES = old


if __name__ == "__main__":
    unittest.main()


class Orders(SessionCase):
    """The run's supervisor asks for its session's orders and says what it
    did; the store double holds the store's shape for both."""

    def setUp(self):
        super().setUp()
        self.seen = []
        order = "cho_" + "q" * 26

        def store(method, url, headers, body, timeout):
            self.seen.append((method, url, dict(headers), body, timeout))
            if method == "GET":
                return 200, json.dumps({"schema": 1, "orders": [{"order_id": order, "order": "pause", "at": "2026-11-30T22:00:00Z"}]}).encode()
            data = json.loads(body)
            if set(data) != {"line"}:
                return 400, json.dumps({"error": {"code": "bad_request", "message": "x"}}).encode()
            return 200, json.dumps({"schema": 1, "order_id": order, "run_state": "done", "status": "applied"}).encode()

        self.broker.ghost_sessions.send = store
        self.order = order

    def test_orders_and_what_the_run_did(self):
        grant = self.grant()
        status, answer = self.call("GET", "/v1/session/orders?wait=25", grant)
        self.assertEqual((status, answer["orders"][0]["order"]), (200, "pause"))
        method, url, headers, _body, timeout = self.seen[-1]
        self.assertTrue(url.endswith("/v1/ghost/orders?wait=25"))
        self.assertIn("Session-Run", headers)
        self.assertGreaterEqual(timeout, 25)
        self.assertEqual(self.call("GET", "/v1/session/orders?wait=26", grant)[0], 400)
        self.assertEqual(self.call("GET", "/v1/session/orders?x=1", grant)[0], 400)
        status, answer = self.call("POST", f"/v1/session/orders/{self.order}/done", grant, {"line": "Paused at 14:03 UTC."})
        self.assertEqual((status, answer["run_state"]), (200, "done"))
        self.assertEqual(self.call("POST", f"/v1/session/orders/{self.order}/done", grant, {"line": "x", "order": "stop"})[0], 400)
        self.assertEqual(self.call("GET", "/v1/session/orders", None)[0], 403)
