"""Which ledger lines the store holds already (POST /v1/held, the relay's,
docs/sessions.md "Held lines"): the tick asks before it sends, and sends
only the lines the store does not hold, so a line whose mapping grew since
it was first sent is not refused every tick. The store keeps its first
version. Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_feedback as F  # noqa: E402
from test_sessions import DSN, fleet_event  # noqa: E402


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class HeldTest(F.T.DatabaseCase):
    def ask(self, body, token="writer_broker", tenant="bromigos"):
        headers = {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": tenant}
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.writer.handle("POST", "/v1/held", headers, "x", raw)[:2]

    def test_it_names_the_lines_it_holds_and_no_others(self):
        status, answer = self.post([fleet_event(key="8/7001"), fleet_event(key="8/7002", anchor="github:42#8")])
        self.assertEqual(status, 200, answer)
        status, answer = self.ask({"adapter": "gh-ledger", "keys": ["8/7001", "8/7002", "8/7999"]})
        self.assertEqual((status, answer["held"]), (200, ["8/7001", "8/7002"]))
        self.assertEqual(self.ask({"adapter": "gh-ledger", "keys": ["8/7001"]}, tenant="example-co")[1]["held"], [], "another company's log")
        # A line whose mapping grew since: still held, first version kept.
        grown = fleet_event(key="8/7001", payload={"repo": "app", "issue": 7, "mode": "new", "run_id": 556})
        self.assertEqual(self.post([grown])[1]["receipts"][0]["reason"], "same_key_other_content")
        self.assertEqual(self.ask({"adapter": "gh-ledger", "keys": ["8/7001"]})[1]["held"], ["8/7001"])

    def test_only_the_relay_and_only_the_ledgers_keys(self):
        self.assertEqual(self.ask({"adapter": "gh-ledger", "keys": []}, token="writer_lead_bromigos")[0], 403)
        for bad in ({"adapter": "feed", "keys": ["x"]}, {"keys": ["x"]}, {"adapter": "gh-ledger", "keys": "x"},
                    {"adapter": "gh-ledger", "keys": [1]}, {"adapter": "gh-ledger", "keys": ["x" * 201]},
                    {"adapter": "gh-ledger", "keys": ["x"] * (S.MAX_HELD_KEYS + 1)}, {"adapter": "gh-ledger", "keys": [], "more": 1}):
            self.assertEqual(self.ask(bad)[0], 400, bad)


if __name__ == "__main__":
    unittest.main()
