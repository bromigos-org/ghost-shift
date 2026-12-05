"""The founders' stop takes effect in seconds, end to end (docs/connections.md,
"Tokens and the stop"): the real connections receiver
(sessions/connect.py) writes the stop's entry in Vault (a stand-in here)
and rings the real broker's stop port (broker/broker.py StopPort), and the
broker's own acts desk refuses the next act with `stopped` within 10 s of the
founder's request, before the lab's copy of the entry (the mounted file)
could have landed. A lift likewise, while the file is still there. A broker
that restarts in between still holds the stop. The receiver's answer says
"in effect" with the seconds it measured. No network: the receiver's sends
go straight to the broker's handler."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for where in (os.path.join(ROOT, "broker"), os.path.join(ROOT, "broker", "tests"), os.path.join(ROOT, "sessions"),
              os.path.join(ROOT, "sessions", "tests")):
    sys.path.insert(0, where)

import acts  # noqa: E402
import admin  # noqa: E402
import broker  # noqa: E402
import connect as C  # noqa: E402
import sessions as S  # noqa: E402
import test_broker  # noqa: E402
from test_sessions import KEYS, config  # noqa: E402

BELL = "b" * 48
BROKER_URL = "http://agent-broker.agent-broker.svc.cluster.local:8088"
ACT = {"token_url": "http://127.0.0.1:18090/oauth/token", "mcp_url": "http://127.0.0.1:18090/mcp", "auth": "basic", "scopes": [], "queries": [],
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


class FoundersStopInSeconds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        self.stop_dir = os.path.join(d, "admin")
        os.makedirs(os.path.join(self.stop_dir, "bromigos@stop"))
        os.makedirs(os.path.join(d, "state"))
        for name, value in (("stop_bell", BELL), ("writer_connect", "c" * 40), ("vault_token", "t" * 40)):
            with open(os.path.join(d, name), "w", encoding="ascii") as handle:
                handle.write(value)
        self.vault = {}
        self.now = float(test_broker.NOW)
        self.broker = self.make_broker()
        settings = C.parse_settings(json.dumps({
            "public_base": "https://sessions.lab.example",
            "vault": {"addr": "http://vault.test:8200", "mount": "secret", "auth": {"token_file": os.path.join(d, "vault_token")}},
            "writer": {"url": "http://store.test:8091/v1/append", "token_file": os.path.join(d, "writer_connect")},
            "stop_bell": {"token_file": os.path.join(d, "stop_bell"), "brokers": {"bromigos": BROKER_URL}},
            "businesses": {"bromigos": {"tools": {"stop": True}}}}), config(d))
        self.receiver = C.Receiver(settings, S.Jwks(lambda: KEYS.jwks, 3600, 86400, 30), C.Vault(settings, send=self.send), send=self.send,
                                   log=lambda **f: None)

    def make_broker(self):
        cfg = json.loads(json.dumps(test_broker.CONFIG))
        cfg["businesses"] = {"bromigos": cfg["businesses"]["example"]}
        made = broker.Broker(settings=broker.parse_config(json.dumps(cfg)), accounts_dir=self.tmp.name, jwks=None, clock=lambda: self.now,
                             log=lambda **f: None)
        sites = admin.parse_admin_config(json.dumps({"businesses": {"bromigos": ACT}}), {"bromigos"})
        made.admin = admin.AdminDesk(sites, self.stop_dir, monotonic=time.monotonic)
        made.acts = acts.ActDesk(made.admin, None, self.stop_dir, clock=lambda: self.now)
        state = broker.state_file(made, os.path.join(self.tmp.name, "state"))
        state.load()
        made.state_store = state
        self.port = broker.StopPort(broker=made, token_file=os.path.join(self.tmp.name, "stop_bell"))
        return made

    def send(self, method, url, headers, body, timeout=15.0):
        if url.startswith("http://vault.test:8200/v1/secret/data/"):
            path = url.split("/v1/secret/data/", 1)[1]
            if method == "DELETE":
                self.vault.pop(path, None)
            else:
                self.vault[path] = json.loads(body)["data"]
            return 204, b""
        if url.startswith("http://store.test"):
            self.recorded = getattr(self, "recorded", 0) + 1
            return 200, json.dumps({"receipts": [{"status": "appended"}]}).encode()
        if url == f"{BROKER_URL}/v1/stop":
            status, doc = self.port.handle(method, "/v1/stop", {"authorization": headers["Authorization"]}, "192.0.2.7", body)
            return status, json.dumps(doc).encode()
        raise AssertionError(url)

    def founder(self, stopped: bool) -> dict:
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:answer"))
        status, doc, *_ = self.receiver.handle("POST", "/v1/connect/acts/stop", {"authorization": f"Bearer {token}"}, "192.0.2.5",
                                               json.dumps({"company": "bromigos", "stopped": stopped, "surface": "cli"}).encode())
        self.assertEqual(status, 200, doc)
        return doc

    def act(self) -> dict:
        n = int(time.monotonic() * 1000)
        return self.broker.acts.act("bromigos", [{"key": f"schedule/stop-proof/{n}/1", "act": "proof_note", "arguments": {"text": "x"}}],
                                    f"schedule/stop-proof/{n}")[0]

    def file(self, there: bool):
        path = os.path.join(self.stop_dir, "bromigos@stop", "acts_stop")
        if there:
            with open(path, "w", encoding="ascii") as handle:
                handle.write("x")
        elif os.path.exists(path):
            os.remove(path)

    def test_a_pull_is_in_effect_within_ten_seconds(self):
        self.assertNotEqual(self.act().get("why"), "stopped")
        started = time.monotonic()
        doc = self.founder(True)
        refused = self.act()
        took = time.monotonic() - started
        self.assertEqual((refused["result"], refused["why"]), ("refused", "stopped"), "before the lab's copy of the entry landed")
        self.assertLess(took, 10.0)
        self.assertEqual((doc["status"], doc["in_effect"]), ("stored", True))
        self.assertLess(doc["in_effect_s"], 10.0)
        self.assertIn("refused now", doc["words"])
        self.assertIn("bromigos-stop", " ".join(self.vault), "the entry was written first: the file still follows")
        self.assertFalse(os.path.exists(os.path.join(self.stop_dir, "bromigos@stop", "acts_stop")), "no file yet: the bell alone stopped it")

    def test_a_lift_is_in_effect_within_ten_seconds_while_the_file_is_still_there(self):
        self.founder(True)
        self.file(True)          # the lab's copy landed
        started = time.monotonic()
        doc = self.founder(False)
        result = self.act()
        took = time.monotonic() - started
        self.assertNotEqual(result.get("why"), "stopped", "the lift is in effect before the file goes")
        self.assertLess(took, 10.0)
        self.assertEqual((doc["status"], doc["in_effect"]), ("lifted", True))
        self.assertIn("acts go on now", doc["words"])

    def test_a_broker_restarting_in_between_still_holds_the_stop(self):
        self.founder(True)
        self.broker = self.make_broker()          # a new process: memory gone, the state file read back; no file yet
        self.assertEqual(self.act().get("why"), "stopped")
        self.founder(False)
        self.file(True)                            # the old stop's file still there, the lift rung
        self.broker = self.make_broker()
        self.assertNotEqual(self.act().get("why"), "stopped", "the lift survived the restart too")
        self.now += acts.BELL_HOLD_SECONDS + 1
        self.assertEqual(self.act().get("why"), "stopped", "after the hold the file is the truth again (here: still there)")

    # `bromigos ghosts acts stop --check`: the same refusals as a stop, and whether the broker
    # would be rung at once, with nothing written, rung or recorded

    def ask(self, body: dict) -> tuple:
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:answer"))
        status, doc, *_ = self.receiver.handle("POST", "/v1/connect/acts/stop", {"authorization": f"Bearer {token}"}, "192.0.2.5",
                                               json.dumps(body).encode())
        return status, doc

    def test_a_check_says_what_would_happen_and_writes_nothing(self):
        rung = []
        self.port.handle, real = (lambda *a, **k: rung.append(a) or (200, {})), self.port.handle
        status, doc = self.ask({"company": "bromigos", "stopped": True, "check": True, "surface": "cli"})
        self.port.handle = real
        self.assertEqual(status, 200, doc)
        self.assertEqual((doc["check"], doc["status"], doc["bell"]), (True, "would_stop", True))
        self.assertIn("Nothing was changed", doc["words"])
        self.assertIn("in seconds", doc["words"])
        self.assertEqual((self.vault, rung, getattr(self, "recorded", 0)), ({}, [], 0))
        self.assertNotEqual(self.act().get("why"), "stopped", "acts go on")
        status, doc = self.ask({"company": "bromigos", "stopped": False, "check": True})
        self.assertEqual((status, doc["status"]), (200, "would_lift"))

    def test_a_check_meets_the_same_refusals(self):
        status, doc = self.ask({"company": "bromigos", "stopped": True, "check": "yes"})
        self.assertEqual(status, 400, doc)
        status, doc = self.ask({"company": "nobody", "stopped": True, "check": True})
        self.assertNotEqual(status, 200, doc)
        self.assertEqual(self.vault, {})


if __name__ == "__main__":
    unittest.main()
