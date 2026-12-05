"""The founders' stop, told at once (broker StopPort, acts.StopBells;
docs/connections.md, "Tokens and the stop"): the connections receiver rings
the broker after it changed the stop's entry in Vault, and the next act
meets the new word at once instead of after the lab's copy of the entry
(about five minutes). The ring stands ahead of the mounted file for a hold,
is kept in the state file so a restart in between still holds it, and the
file is the truth again after the hold. Only the receiver's bell token
rings; a business without acts is not here. No network."""

import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import acts  # noqa: E402
import admin  # noqa: E402
import broker  # noqa: E402
import state  # noqa: E402
import test_broker  # noqa: E402

BELL = "s" * 48
CONFIG = {"token_url": "http://127.0.0.1:18090/oauth/token", "mcp_url": "http://127.0.0.1:18090/mcp", "auth": "basic", "scopes": [], "queries": [],
          "connections": {"standin": {"auth": "token", "api_url": "http://127.0.0.1:18090/"}},
          "acts": [{"name": "proof_note", "tool": "make_proof_note", "connection": "standin", "via": "http", "path": "/v1/notes",
                    "fields": {"text": {"type": "string", "max": 120, "required": True}},
                    "answer": {"keys": ["id", "state"], "dimensions": {"state": ["made"]}, "types": {"id": {"type": "id"}}},
                    "result": {"id": "id", "status": "state"}, "cost": {"per_call": 0}}],
          "budgets": {"standin": {"unit": "credits", "period": "day", "amount": 1}},
          "acts_switch": "on", "outward_switch": "off", "time_zone": "America/Los_Angeles"}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class StopBell(test_broker.Case):
    def setUp(self):
        super().setUp()
        self.stop_dir = os.path.join(self.dir.name, "admin")
        os.makedirs(os.path.join(self.stop_dir, "example@stop"))
        self.token_file = os.path.join(self.dir.name, "stop_bell")
        with open(self.token_file, "w", encoding="ascii") as handle:
            handle.write(BELL + "\n")
        self.make_desk()
        self.port = broker.StopPort(broker=self.broker, token_file=self.token_file)

    def make_desk(self):
        sites = admin.parse_admin_config(json.dumps({"businesses": {"example": CONFIG}}), {"example"})
        self.broker.admin = admin.AdminDesk(sites, self.stop_dir, monotonic=time.monotonic)
        self.broker.acts = acts.ActDesk(self.broker.admin, None, self.stop_dir, clock=lambda: self.now)

    def ring(self, stopped, token=BELL, business="example"):
        return self.port.handle("POST", "/v1/stop", {"authorization": f"Bearer {token}"}, "192.0.2.9",
                                json.dumps({"business": business, "stopped": stopped}).encode())

    def file(self, there: bool):
        path = os.path.join(self.stop_dir, "example@stop", "acts_stop")
        if there:
            with open(path, "w", encoding="ascii") as handle:
                handle.write("2026-12-01T04:34:20Z")
        elif os.path.exists(path):
            os.remove(path)

    def act(self):
        return self.broker.acts.act("example", [{"key": f"schedule/stop-proof/{int(self.now)}/1", "act": "proof_note",
                                                 "arguments": {"text": "x"}}], f"schedule/stop-proof/{int(self.now)}")[0]

    def test_a_pull_takes_effect_at_once(self):
        self.assertFalse(self.broker.acts.stopped("example"))
        started = time.monotonic()
        status, answer = self.ring(True)
        self.assertEqual((status, answer), (200, {"business": "example", "stopped": True, "file": False}))
        result = self.act()
        self.assertLess(time.monotonic() - started, 10.0)
        self.assertEqual((result["result"], result.get("why")), ("refused", "stopped"), "before the lab's copy of the entry")

    def test_a_lift_takes_effect_at_once_while_the_file_is_still_there(self):
        self.file(True)
        self.assertTrue(self.broker.acts.stopped("example"))
        started = time.monotonic()
        status, answer = self.ring(False)
        self.assertEqual((status, answer["stopped"], answer["file"]), (200, False, True))
        result = self.act()
        self.assertLess(time.monotonic() - started, 10.0)
        self.assertNotEqual(result.get("why"), "stopped", "the lift is in effect before the file goes")

    def test_after_the_hold_the_file_is_the_truth(self):
        self.file(True)
        self.ring(False)
        self.assertFalse(self.broker.acts.stopped("example"))
        self.now += acts.BELL_HOLD_SECONDS + 1
        self.assertTrue(self.broker.acts.stopped("example"), "the file, still there, decides again")
        self.file(False)
        self.ring(True)
        self.now += acts.BELL_HOLD_SECONDS + 1
        self.assertFalse(self.broker.acts.stopped("example"), "a stop whose entry never landed does not stand for ever")

    def test_a_restart_in_between_still_holds_the_ring(self):
        store = broker.state_file(self.broker, os.path.join(self.dir.name, "state"))
        self.assertTrue(store.acquire())
        self.broker.state_store = store
        self.assertEqual(self.ring(True)[0], 200)   # written at once: no wait for the state loop
        # A new broker, as after a restart: the file has not landed yet.
        self.setUp_restarted()
        self.assertTrue(self.broker.acts.stopped("example"), "the ring survived the restart")
        self.assertEqual(self.act().get("why"), "stopped")

    def setUp_restarted(self):
        keys = self.broker.jwks
        self.broker = broker.Broker(settings=self.settings, accounts_dir=self.dir.name, jwks=keys, clock=lambda: self.now,
                                    log=lambda **f: self.lines.append(f))
        self.make_desk()
        again = broker.state_file(self.broker, os.path.join(self.dir.name, "state"))
        again.load()
        self.port = broker.StopPort(broker=self.broker, token_file=self.token_file)

    def test_only_the_bell_token_and_only_a_business_with_acts(self):
        self.assertEqual(self.ring(True, token="x" * 48)[0], 403)
        self.assertEqual(self.ring(True, business="empty")[0], 404)
        self.assertEqual(self.ring(True, business="other")[0], 404)
        for bad in (b"{}", b'{"business": "example"}', b'{"business": "example", "stopped": "yes"}', b'{"business": "example", "stopped": true, "x": 1}'):
            self.assertEqual(self.port.handle("POST", "/v1/stop", {"authorization": f"Bearer {BELL}"}, "x", bad)[0], 400, bad)
        self.assertEqual(self.port.handle("GET", "/v1/stop", {}, "x", b"")[0], 405)
        self.assertEqual(self.port.handle("POST", "/v1/other", {}, "x", b"")[0], 404)
        os.remove(self.token_file)
        self.assertEqual(self.ring(True)[0], 503, "no bell token mounted: nobody rings, the file decides")
        self.assertFalse(self.broker.acts.stopped("example"))
        self.assertNotIn(BELL, json.dumps(self.lines), "never the token in the log")
