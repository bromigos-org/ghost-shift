"""What the forge's tick hands its session run, through the broker (docs/sessions.md, "What the forge's tick hands over").

    python3 -m unittest discover -s broker/tests -p 'test_tick_input.py' -v
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]

import broker  # noqa: E402
import test_tick_clock as clock  # noqa: E402
import test_tick_switch as switch  # noqa: E402
import ticks  # noqa: E402

KEEP = {"schema": 1, "sha256": "0" * 64, "gz": "AAAA"}


def setUpModule():
    switch.setUpModule()


class TickInput(clock.Turning):
    def setUp(self):
        super().setUp()
        self.sent = []

        def send(url, headers, body, timeout):
            self.sent.append((url.split("/v1/")[1], headers["Session-Tenant"], json.loads(body)))
            return 200, b'{"schema": 1}'
        relay = self.broker.sessions
        self.broker.sessions = type("Relay", (), {"url": "http://sessions.example/v1/append", "token": staticmethod(lambda: "relay"), "send": staticmethod(send)})()
        self.addCleanup(setattr, self.broker, "sessions", relay)
        self.change("forge")
        self.later(ticks.HANDOVER_SECONDS)

    def session(self, side="forge", run="9"):
        if side == "github":
            return switch.sessions_claims(iat=self.now - 1, nbf=self.now - 1, exp=self.now + 500)
        return dict(self.who("forge", run), **{k: v for k, v in switch.forged(switch.SESSIONS).items() if "workflow" in k})

    def keep(self, who, **more):
        return self.ask("POST", broker.TICK_INPUT_ROUTE, who, {**KEEP, **more})[0]

    def read(self, who, **more):
        return self.ask("POST", broker.TICK_INPUT_READ_ROUTE, who, {"schema": 1, **more})[0]

    def test_the_tick_keeps_under_its_own_run_and_the_session_run_reads(self):
        self.assertEqual(self.keep(self.who("forge", "41")), 200, self.lines[-1])
        self.assertEqual(self.sent[-1], ("tick-input/keep", "example", {**KEEP, "side": "forge", "run": 41, "attempt": 1}))
        self.assertEqual((self.read(self.session()), self.read(self.session(), run=41, **{"from": 0})), (200, 200), self.lines[-1])
        self.assertEqual([body for _r, _t, body in self.sent[1:]], [{"schema": 1, "side": "forge"}, {"schema": 1, "side": "forge", "run": 41, "from": 0}])
        self.assertNotIn("AAAA", json.dumps(self.lines))

    def test_nobody_says_whose_it_is(self):
        for more in ({"run": 40}, {"side": "github"}, {"attempt": 2}, {"schema": 2}):
            self.assertEqual(self.keep(self.who("forge"), **more), 400, more)
        self.assertEqual((self.read(self.session(), side="github"), self.read(self.session(), run=41)), (400, 400))
        self.assertEqual(self.sent, [])

    def test_each_its_own_route_and_nothing_for_github(self):
        self.assertEqual(self.keep(self.session()), 403)
        self.change("github")
        self.later(ticks.HANDOVER_SECONDS)
        self.assertEqual((self.keep(self.who("github")), self.read(self.session("github")), self.read(self.who("github"))), (403, 403, 403), "its own are artifacts of the run")
        self.assertEqual((self.keep(self.who("forge")), self.read(self.session()), self.read(self.who("forge"))), (403, 403, 403))
        self.assertEqual(self.sent, [])

    def test_the_forges_next_tick_reads_what_the_last_one_left(self):
        self.assertEqual((self.read(self.who("forge", "42")), self.read(self.who("forge", "42"), run=41, **{"from": 0})), (200, 200), self.lines[-1])
        self.assertEqual([(route, body) for route, _t, body in self.sent],
                         [("tick-input/read", {"schema": 1, "side": "forge"}), ("tick-input/read", {"schema": 1, "side": "forge", "run": 41, "from": 0})])
        self.change("shadow")
        self.later(ticks.HANDOVER_SECONDS)
        self.sent.clear()
        self.assertEqual((self.read(self.who("forge", "43")), self.sent), (403, []), "a tick that does not count takes nothing over")

    def test_a_tick_that_had_its_yes_still_hands_over_in_the_pause(self):
        self.assertEqual(self.turn(self.who("forge", "41"))[0], 200)
        self.change("github")
        self.assertEqual((self.keep(self.who("forge", "41")), self.keep(self.who("forge", "42"))), (200, 403))

    def test_the_store_s_no(self):
        for status, said in ((404, 502), (503, 503), (400, 400), (500, 502)):
            self.broker.sessions.send = lambda *_a, status=status: (status, b"{}")
            self.assertEqual(self.keep(self.who("forge")), said)
        self.assertEqual(self.broker.body_limit("POST", broker.TICK_INPUT_ROUTE), broker.MAX_TICK_INPUT_BYTES)


if __name__ == "__main__":
    unittest.main()
