"""The Command Center API says when a company's findings feed is unavailable
(control#4478, ticket 4143, part 2 of ticket 3084).

The scheduler's findings reach `GET /v1/command`'s `done` only through the
tick's job catalog (`schedule.changed`, adapter `catalog`; control#4459). A
company the catalog never reported for has an empty `done` because nothing
was heard, not because nothing was found, so the answer's `findings` says
"Findings feed unavailable" for it.

Every check reads the real route, so it needs a Postgres
(SESSIONS_TEST_DSN), like the other store tests. The catalog events go
through the store's own append route, as the tick's do, so a record the real
store refuses is refused here too."""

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
from test_sessions import DSN, DatabaseCase, fleet_event  # noqa: E402

UTC = timezone.utc
STALE = S.STALE_AFTER_SECONDS["catalog"]


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class CommandFindingsFeedTest(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = overview_config
        try:
            super().setUpClass()
        finally:
            T.config = original

    def test_a_company_with_no_feed_says_findings_feed_unavailable(self):
        now = datetime.now(UTC).replace(microsecond=0)
        # Bromigos's other sources are heard (a merged pull request from the
        # GitHub adapter), but no catalog yet: an answer, not a findings feed.
        merged = fleet_event("pr.merged", key="pr/42/9201/merged", anchor="github:42#9201",
                             payload={"repo": "app", "pr": 9201, "title": "Parser: empty input", "url": "https://github.com/example-org/app/pull/9201"})
        merged["source"]["adapter"] = "gh-pr"
        merged["occurred_at"] = iso(now - timedelta(hours=2))
        status, answer = self.post([merged])
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended"], answer)
        # Before any catalog arrives, neither company has a feed.
        status, cc = self.get("/v1/command")
        self.assertEqual(status, 200, cc)
        self.assertIn("gh-pr", [s["adapter"] for s in cc["sources"]["bromigos"]])
        self.assertEqual(cc["findings"], {"bromigos": {"state": "unavailable", "line": "Findings feed unavailable", "last_ok_at": None},
                                          "example-co": {"state": "unavailable", "line": "Findings feed unavailable", "last_ok_at": None}})
        # The tick's catalog reaches Bromigos only, with a doctor's run that filed findings.
        status, answer = self.post([job("cff-doctor", "daily 06:00", kind="doctor", title="Shift doctor", at=now - timedelta(hours=1), result="filed",
                                        occurred=iso(now - timedelta(hours=1)))])
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended"], answer)
        status, cc = self.get("/v1/command")
        self.assertEqual(status, 200, cc)
        self.assertEqual((cc["findings"]["bromigos"]["state"], cc["findings"]["bromigos"]["line"]), ("live", None))
        self.assertIsNotNone(cc["findings"]["bromigos"]["last_ok_at"])
        self.assertIn("cff-doctor", [d.get("schedule_id") for d in cc["done"]])
        self.assertEqual(cc["findings"]["example-co"], {"state": "unavailable", "line": "Findings feed unavailable", "last_ok_at": None})
        self.assertFalse([d for d in cc["done"] if d["company"] == "example-co" and d.get("schedule_id")])
        # Narrowed to one company, only that company's state.
        self.assertEqual(self.get("/v1/command?companies=example-co")[1]["findings"],
                         {"example-co": {"state": "unavailable", "line": "Findings feed unavailable", "last_ok_at": None}})
        # The Lab board's read, with no person in it, says the same.
        status, board = self.service.handle("GET", "/v1/svc/command", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "192.0.2.3")[:2]
        self.assertEqual(status, 200, board)
        self.assertEqual(set(board["findings"]), {c["slug"] for c in board["companies"]})
        self.assertEqual(board["findings"]["bromigos"]["state"], "live")
        # The tick stops: Bromigos's catalog was last heard past its stale line,
        # so its feed reads as unavailable again, and says when it was last heard.
        with self.pool.connection() as conn, conn.transaction():
            moved = conn.execute("UPDATE source_seen SET last_ok_at = now() - make_interval(secs => %s) "
                         "WHERE adapter = 'catalog' AND tenant_id = (SELECT id FROM tenant WHERE slug = 'bromigos')", (STALE + 60,)).rowcount
        self.assertEqual(moved, 1)
        status, cc = self.get("/v1/command")
        self.assertEqual(status, 200, cc)
        self.assertEqual((cc["findings"]["bromigos"]["state"], cc["findings"]["bromigos"]["line"]), ("stale", "Findings feed unavailable"))
        self.assertIsNotNone(cc["findings"]["bromigos"]["last_ok_at"])
        # Example Co's catalog arrives with a job that has not run yet: its
        # feed is live and simply empty, so its answer does not say unavailable.
        status, answer = self.post([job("cff-quiet", "daily 06:00", kind="doctor", title="Quiet doctor", occurred=iso(now - timedelta(minutes=5)))],
                                   tenant="example-co")
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended"], answer)
        status, cc = self.get("/v1/command")
        self.assertEqual(status, 200, cc)
        self.assertFalse([d for d in cc["done"] if d["company"] == "example-co" and d.get("schedule_id")])
        self.assertEqual((cc["findings"]["example-co"]["state"], cc["findings"]["example-co"]["line"]), ("live", None))


if __name__ == "__main__":
    unittest.main()
