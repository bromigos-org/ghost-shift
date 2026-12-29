"""VECTOR counts every start it still waits for (control#5519):
GET /v1/rounds lists the newest 100 asks, and also says how many start asks
are open in the company, all of them counted. The routes need a Postgres
(SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import secrets
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import rounds as R  # noqa: E402
import test_rounds as TR  # noqa: E402
from test_sessions import DSN  # noqa: E402


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class OpenStarts(TR.Rounds):
    """The store's rounds routes as test_rounds.py sets them up; only this class's own tests run here."""

    def newer_answered(self, count: int) -> None:
        """`count` asks the Lead answered, each newer than any ask made so far."""
        later = datetime.now(timezone.utc) + timedelta(seconds=1)
        with self.pool.connection() as conn, conn.transaction():
            for n in range(count):
                conn.execute("INSERT INTO vector_ask (tenant_id, id, move, ref, place, before, asked_at, state, line, closed_by, closed_at) "
                             "VALUES (%s, %s, 'unstick', %s, 0, %s, %s, 'done', 'Asked again.', 'lead', %s)",
                             (self.bromigos.id, "vra_" + secrets.token_hex(12), f"ACME-{900 + n}", "0" * 64, later + timedelta(seconds=n),
                              later + timedelta(seconds=n)))

    def test_every_open_start_is_counted_also_behind_100_newer_asks(self):
        self.assertEqual(self.vector("GET", "/v1/rounds")[1]["open_starts"], 0)
        self.assertEqual(self.ask("start", TR.READY)[1]["status"], "asked")
        self.assertEqual(self.ask("unstick", TR.MERGED)[1]["status"], "asked")
        self.assertEqual(self.vector("GET", "/v1/rounds")[1]["open_starts"], 1, "only starts are counted")
        self.newer_answered(R.MAX_SHOWN + 20)
        status, seen = self.vector("GET", "/v1/rounds")
        self.assertEqual(status, 200)
        self.assertEqual(len(seen["asks"]), R.MAX_SHOWN)
        self.assertNotIn(TR.READY, {a["ref"] for a in seen["asks"]}, "the open start is behind the newest 100")
        self.assertEqual(seen["open_starts"], 1, "and still counted")

    def test_a_start_that_closed_is_not_counted(self):
        self.ask("start", TR.READY)
        self.items(ready=["queued", "not-now"])
        seen = self.vector("GET", "/v1/rounds")[1]
        self.assertEqual((seen["asks"][0]["state"], seen["open_starts"]), ("expired", 0), "a founder said not now")
        self.items()
        self.assertEqual(self.ask("start", TR.READY)[1]["status"], "asked")
        with self.pool.connection() as conn, conn.transaction():
            conn.execute("UPDATE vector_ask SET asked_at = %s", (datetime.now(timezone.utc) - timedelta(hours=25),))
        self.assertEqual(self.vector("GET", "/v1/rounds")[1]["open_starts"], 0, "one nobody took expired")

    def test_off_says_nothing_of_it(self):
        other = self.call_as("writer_rounds_example_co", "GET", "/v1/rounds", company="example-co")[1]
        self.assertEqual(other["mode"], "off")
        self.assertNotIn("open_starts", other)


def load_tests(loader, tests, pattern):
    """Only this class's own tests: the base class's run in test_rounds.py."""
    suite = unittest.TestSuite()
    for name in loader.getTestCaseNames(OpenStarts):
        if name in OpenStarts.__dict__:
            suite.addTest(OpenStarts(name))
    return suite


if __name__ == "__main__":
    unittest.main()
