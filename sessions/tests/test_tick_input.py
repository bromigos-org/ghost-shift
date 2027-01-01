"""What the forge's tick hands its session run (migration 117; docs/sessions.md, "What the forge's tick hands over").

Run: python3 -m unittest discover -s sessions/tests -p 'test_tick_input.py' -v
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN  # noqa: E402


def given(run=7, body=b"a file", attempt=1, side="forge"):
    return {"side": side, "run": run, "attempt": attempt, "sha256": hashlib.sha256(body).hexdigest(), "gz": base64.b64encode(body).decode()}


class Checks(unittest.TestCase):
    def test_a_keep(self):
        self.assertEqual(S.check_tick_input_keep({"schema": 1, **given()})["body"], b"a file")
        for bad in ({"side": "gitlab"}, {"run": 0}, {"run": True}, {"attempt": 0}, {"sha256": "0" * 64}, {"gz": "a file"}, {"gz": ""}, {"schema": 2}, {"more": 1}):
            self.assertIsNone(S.check_tick_input_keep({"schema": 1, **given(), **bad}), bad)
        with mock.patch.object(S, "MAX_TICK_INPUT_BYTES", 5):
            self.assertIsNone(S.check_tick_input_keep({"schema": 1, **given()}))
        most = {"schema": 1, **given(run=2 ** 61, attempt=99999), "gz": "A" * (S.MAX_TICK_INPUT_BYTES // 3 * 4)}
        self.assertLessEqual(len(json.dumps(most)), S.MAX_TICK_INPUT_BODY_BYTES, "the largest file fits its body")

    def test_a_read(self):
        self.assertEqual(S.check_tick_input_read({"schema": 1, "side": "forge"}), {"side": "forge", "run": None, "from": 0})
        self.assertEqual(S.check_tick_input_read({"schema": 1, "side": "forge", "run": 7, "from": 0}), {"side": "forge", "run": 7, "from": 0})
        for bad in ({}, {"side": "x"}, {"side": "forge", "run": 7}, {"side": "forge", "run": 7, "from": -1}, {"side": "forge", "run": 0, "from": 0}):
            self.assertIsNone(S.check_tick_input_read({"schema": 1, **bad}), bad)

    def test_the_routes_and_the_migration(self):
        for route in ("/v1/tick-input/keep", "/v1/tick-input/read"):
            self.assertEqual(S.WRITER_ROUTES[route], "POST")
            self.assertIn(route, S.WRITER_BODY_LIMITS)
        with open(os.path.join(S.MIGRATIONS, "117_session_input.sql"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("ENABLE ROW LEVEL SECURITY", text)
        self.assertIn(f"BETWEEN 1 AND {S.MAX_TICK_INPUT_BYTES})", text)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class TickInput(T.DatabaseCase):
    def setUp(self):
        with self.store.pool.connection() as conn:
            conn.execute("DELETE FROM tick_input")

    def post(self, what, body, token="writer_broker"):
        return self.writer.handle("POST", f"/v1/tick-input/{what}", {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": "bromigos"}, "192.0.2.1",
                                  json.dumps({"schema": 1, **body}).encode())[:2]

    def whole(self, run, side="forge"):
        out, at = b"", 0
        while True:
            _status, part = self.post("read", {"side": side, "run": run, "from": at})
            if part.get("missing"):
                return None
            out += base64.b64decode(part["gz"])
            at = len(out)
            if at >= part["bytes"]:
                self.assertEqual(hashlib.sha256(out).hexdigest(), part["sha256"])
                return out

    def test_kept_listed_and_read_back_in_parts(self):
        big = random.Random(1).randbytes(S.TICK_INPUT_PART * 2 + 5)
        self.assertEqual(self.post("keep", given(9, big))[1]["result"], "kept")
        self.assertEqual(self.post("keep", given(7))[1]["result"], "kept")
        self.assertEqual(self.post("keep", given(8, b"other", side="github"))[1]["result"], "kept")
        runs = self.post("read", {"side": "forge"})[1]["runs"]
        self.assertEqual([(r["run"], r["bytes"]) for r in runs], [(7, 6), (9, len(big))], "one side's, oldest first")
        self.assertEqual((self.whole(9), self.whole(7), self.whole(8), self.whole(8, "github")), (big, b"a file", None, b"other"))
        self.assertLess(len(json.dumps(self.post("read", {"side": "forge", "run": 9, "from": 0})[1])), 1024 * 1024)

    def test_a_later_attempt_stands(self):
        self.post("keep", given(7, b"second", attempt=2))
        self.assertEqual(self.post("keep", given(7, b"first"))[1]["result"], "older")
        self.assertEqual(self.whole(7), b"second")

    def test_gone_after_a_day(self):
        self.post("keep", given(7))
        with mock.patch.object(S, "TICK_INPUT_HOURS", -1):
            self.assertEqual((self.post("read", {"side": "forge"})[1]["runs"], self.whole(7)), ([], None))
            self.assertEqual(self.post("keep", given(8))[1]["removed"], 2)

    def test_only_the_relay(self):
        self.assertEqual(self.post("keep", given(), token="writer_lead_bromigos")[0], 403)


if __name__ == "__main__":
    unittest.main()
