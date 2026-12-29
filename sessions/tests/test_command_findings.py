"""The scheduler's findings in the Command Center (control#4459):
a scheduled job's finished run reaches `GET /v1/command`'s `done` with its
words, its digest, its job and how many findings it filed as tickets.

The scheduler's feed is the tick's catalog event (`schedule.changed`, built
by scripts/agentlib/schedcatalog.py `_last_run`, whose `tickets` is the
number of tickets the run filed, or null when the tick does not know), kept
as a `schedule_run` row (sessions/overview.py `apply`). The events here go
through the store's own append route, as the tick's do, so a record the real
store refuses is refused here too.

Needs a Postgres (SESSIONS_TEST_DSN), like the other store tests."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import test_sessions as T  # noqa: E402
from test_overview import iso, job, overview_config  # noqa: E402
from test_sessions import DSN, DatabaseCase  # noqa: E402

UTC = timezone.utc


def run(at, result, words, tickets):
    """A job's last run, as schedcatalog.py `_last_run` writes it."""
    return {"at": iso(at), "result": result, "words": words, "url": "https://github.com/example-org/agents/actions/runs/7",
            "digest_url": "https://github.com/example-org/agents/issues/81", "tickets": tickets}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class CommandFindingsTest(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = overview_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.now = datetime.now(UTC).replace(microsecond=0)

    def receipts(self, events, tenant="bromigos"):
        status, answer = self.post(events, tenant=tenant)
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended"] * len(events), answer)
        return answer["receipts"]

    def done_of(self, answer):
        return {d["schedule_id"]: d for d in answer["done"] if d.get("schedule_id")}

    def test_a_jobs_findings_reach_done_with_their_count(self):
        now = self.now
        self.receipts([
            # The shift doctor: a doctor job whose run filed three findings.
            job("cf-doctor", "daily 06:00", kind="doctor", title="Shift doctor",
                last_run=run(now - timedelta(hours=2), "filed", "3 findings filed", 3), occurred=iso(now - timedelta(hours=2))),
            # A digest job that found nothing to file.
            job("cf-scout", "weekdays 07:00", title="Ideas scout",
                last_run=run(now - timedelta(hours=3), "filed", "digest only", 0), occurred=iso(now - timedelta(hours=3))),
            # A record from a tick that does not know the count.
            job("cf-older", "weekdays 08:00", title="Older digest",
                last_run={k: v for k, v in run(now - timedelta(hours=4), "filed", "digest only", None).items() if k != "tickets"},
                occurred=iso(now - timedelta(hours=4))),
            # A run that failed, its count unknown to the tick.
            job("cf-broken", "wed 08:00", title="Broken watch",
                last_run=run(now - timedelta(hours=5), "failed", "failed", None), occurred=iso(now - timedelta(hours=5))),
            # Running now, and a run from before the window: neither is done.
            job("cf-running", "daily 09:00", title="Running job",
                last_run=run(now - timedelta(minutes=5), "running", "running", None), occurred=iso(now - timedelta(minutes=5))),
            job("cf-stale", "monthly 1 10:00", title="Stale job",
                last_run=run(now - timedelta(days=9), "filed", "digest only", 2), occurred=iso(now - timedelta(days=9))),
        ])
        status, cc = self.get("/v1/command")
        self.assertEqual(status, 200, cc)
        done = self.done_of(cc)
        doctor = done["cf-doctor"]
        self.assertEqual((doctor["company"], doctor["kind"], doctor["title"], doctor["words"], doctor["url"], doctor["tickets"]),
                         ("bromigos", "finding", "Shift doctor", "3 findings filed", "https://github.com/example-org/agents/issues/81", 3))
        self.assertEqual((done["cf-scout"]["kind"], done["cf-scout"]["tickets"]), ("digest", 0))
        self.assertEqual((done["cf-older"]["kind"], done["cf-older"]["tickets"]), ("digest", None))
        self.assertEqual((done["cf-broken"]["kind"], done["cf-broken"]["tickets"]), ("failed", None))
        self.assertNotIn("cf-running", done)
        self.assertNotIn("cf-stale", done)
        # The Lab board's read, with no person in it, says the same.
        status, board = self.service.handle("GET", "/v1/svc/command", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "192.0.2.3")[:2]
        self.assertEqual(status, 200, board)
        self.assertEqual((self.done_of(board)["cf-doctor"]["kind"], self.done_of(board)["cf-doctor"]["tickets"]), ("finding", 3))
        # A merged change in Done is not a job's run: it has no findings count.
        self.assertTrue(all("tickets" not in d for d in cc["done"] if not d.get("schedule_id")))


if __name__ == "__main__":
    unittest.main()
