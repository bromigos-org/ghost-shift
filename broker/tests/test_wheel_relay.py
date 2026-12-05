"""The wheel through the session grant (docs/sessions.md, "The wheel"): the
lab's own switch (`sessions.wheel`) beside business.yml's; the orders poll
passes a run's "I can hand over my terminal until" on only for a business it
lists, never past the grant's end; the run's three wheel routes go to the
store for the grant's own session and run, and to nothing for a business
the switch leaves out.

Run: python3 -m unittest discover -s broker/tests -v
"""

import dataclasses
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402
import test_broker  # noqa: E402
from test_session_grant import SESSIONS, SessionCase, config_with  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Switch(unittest.TestCase):
    def test_the_lab_lists_the_businesses(self):
        on = broker.parse_config(json.dumps(config_with({**SESSIONS, "wheel": ["example"]}))).sessions
        self.assertEqual(on.wheel, ("example",))
        self.assertEqual(broker.parse_config(json.dumps(config_with())).sessions.wheel, (), "off unless listed")
        with self.assertRaises(broker.ConfigError):
            broker.parse_config(json.dumps(config_with({**SESSIONS, "wheel": ["nobody"]})))


class Relay(SessionCase):
    def setUp(self):
        super().setUp()
        self.seen = []

        def store(method, url, headers, body, timeout):
            self.seen.append((method, url, dict(headers), body, timeout))
            if "/v1/ghost/orders" in url:
                return 200, json.dumps({"schema": 1, "orders": [], "wheel": {"epoch": 1, "state": "requested", "act": True}}).encode()
            if "/v1/ghost/wheel/in" in url:
                return 200, json.dumps({"schema": 1, "epoch": 1, "state": "held", "frames": []}).encode()
            if url.endswith("/v1/ghost/wheel/out"):
                return 409, json.dumps({"error": {"code": "wheel_gone", "message": "x"}, "state": "expired"}).encode()
            return 200, json.dumps({"schema": 1, "epoch": 1, "state": "held"}).encode()

        self.broker.ghost_sessions.send = store

    def switch(self, on: bool):
        desk = self.broker.ghost_sessions
        desk.config = dataclasses.replace(desk.config, wheel=("example",) if on else ())

    def test_off_the_routes_reach_nothing_and_the_poll_says_nothing(self):
        self.switch(False)
        grant = self.grant()
        self.assertEqual(self.call("GET", "/v1/session/wheel/in?epoch=1&after=0&wait=0", grant)[0], 404)
        self.assertEqual(self.call("POST", "/v1/session/wheel/state", grant, {"epoch": 1, "state": "held"})[0], 404)
        self.assertEqual(self.seen, [], "nothing reached the store")
        status, answer = self.call("GET", "/v1/session/orders?wait=0&wheel=9999999999", grant)
        self.assertEqual(status, 200)
        self.assertNotIn("wheel", answer)
        self.assertTrue(self.seen[-1][1].endswith("/v1/ghost/orders?wait=0"), "the run's offer is not passed on")
        self.assertNotIn("wheel", self.call("GET", "/v1/session/grant", grant)[1]["routes"])

    def test_on_the_runs_side_goes_to_its_own_session_and_run(self):
        self.switch(True)
        grant = self.grant()
        status, answer = self.call("GET", "/v1/session/orders?wait=0&wheel=9999999999", grant)
        self.assertEqual((status, answer["wheel"]["state"]), (200, "requested"))
        url = self.seen[-1][1]
        until = int(url.split("wheel=")[1])
        self.assertLess(until, 9999999999, "never past the grant's own end")
        status, answer = self.call("GET", "/v1/session/wheel/in?epoch=1&after=0&wait=25", grant)
        self.assertEqual((status, json.loads(answer)["state"]), (200, "held"))
        method, url, headers, _body, timeout = self.seen[-1]
        self.assertTrue(url.endswith("/v1/ghost/wheel/in?epoch=1&after=0&wait=25"))
        self.assertGreaterEqual(timeout, 25)
        self.assertEqual((headers["Session-Tenant"], headers["Session-Anchor"]), ("example", the_anchor()))
        self.assertRegex(headers["Session-Run"], r"^[0-9]+\.[0-9]+$")
        self.assertEqual(self.call("GET", "/v1/session/wheel/in?epoch=1&after=0&wait=26", grant)[0], 400)
        self.assertEqual(self.call("GET", "/v1/session/wheel/in?wait=1&epoch=1&after=0", grant)[0], 400)
        status, answer = self.call("POST", "/v1/session/wheel/out", grant, {"epoch": 1, "frames": [{"seq": 1, "data": "aGk="}]})
        self.assertEqual((status, answer["error"]["code"]), (409, "wheel_gone"), "the store's word comes back as it is")
        self.assertEqual(self.call("POST", "/v1/session/wheel/out", grant, b"x" * (broker.MAX_WHEEL_BODY_BYTES + 1))[0], 400)
        self.assertEqual(self.call("POST", "/v1/session/wheel/state", None, {"epoch": 1, "state": "held"})[0], 403)
        self.assertIn("wheel", self.call("GET", "/v1/session/grant", grant)[1]["routes"])
        self.assertLessEqual(broker.MAX_WHEEL_BODY_BYTES, broker.MEDIA_LIMITS["heavy_bytes"], "a frame never needs a heavy slot")


def the_anchor():
    from test_session_grant import ANCHOR
    return ANCHOR


if __name__ == "__main__":
    unittest.main()
