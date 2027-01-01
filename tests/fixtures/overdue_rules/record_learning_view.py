"""Records learning_view.json: the session store's real owners' learning view
(`GET /v1/t/{t}/learning`, sessions.py `learning_view`) on PostgreSQL, with
lessons at fixed dates, for tests/test_overdue_rules_report.py.

Where the real shape is defined: each lesson is built by sessions/learning.py
`lessons_for` (sessions/learning.py:278-293): renew_by and fire_count only
for a lesson with a renewal date, none for one written before tracking; a
lesson's renewal date is set 30 days after it is written by `add_lesson`
(sessions/learning.py:272-275) and its count is raised by `fire_lessons`
(sessions/learning.py:296-300). Words and renewal fields are for owners only
(sessions/sessions.py:10890 `learning_view`). The test
`test_the_recorded_view_has_the_shape_the_store_writes` runs `lessons_for`
itself and checks this file against it.

Recorded 2026-12-22 on PostgreSQL 16.16 with the store's own code, the
lessons added by `learning.add_lesson`, one written
with the insert used before renewal tracking (as
sessions/tests/test_lesson_renewal.py does) and fired through the lead's real
`POST /v1/learn/predictions`. To record it again, from sessions/tests with the
store's requirements installed:

    SESSIONS_TEST_DSN=... SESSIONS_REQUIRE_DB=1 OUT_JSON=../../tests/fixtures/overdue_rules/learning_view.json \
        python3 ../../tests/fixtures/overdue_rules/record_learning_view.py
"""
import json, os, sys
from datetime import datetime, timezone, timedelta
sys.path[:0] = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "sessions", sub) for sub in ("tests", "")]
import test_learning
from test_requests import tenant_of

OLD = datetime(2026, 11, 1, 9, tzinfo=timezone.utc)
EDGE = datetime(2026, 11, 22, 9, tzinfo=timezone.utc)
FRESH = datetime(2026, 12, 10, 9, tzinfo=timezone.utc)

class Record(test_learning.LearningCase):
    def test_record(self):
        tenant = tenant_of(self.config)
        L = test_learning.S.learning
        a, b, c, d = (test_learning.ids.random_id("lsn") for _ in range(4))
        with self.pool.connection() as conn, conn.transaction():
            test_learning.S.as_tenant(conn, tenant.id)
            L.add_lesson(conn, tenant.id, a, "request.direction", None, "Use the house track.", OLD)
            L.add_lesson(conn, tenant.id, b, "request.direction", None, "Prefer the smaller change.", EDGE)
            conn.execute("INSERT INTO lesson (tenant_id, id, card_kind, words, created_at) VALUES (%s, %s, %s, %s, %s)",
                         (tenant.id, c, "request.direction", "Keep the title short.", OLD - timedelta(days=60)))
            L.add_lesson(conn, tenant.id, d, "request.design", None, "Icons over words.", FRESH)
        plan = [("request.direction", None, [a])] * 3 + [("request.design", "design", [d])]
        for n, (kind, category, fire) in enumerate(plan):
            extra = {"category": category} if category else {}
            request = self.open_request(f"rec-{n}", anchor=f"github:42#{9001 + n}", **extra)
            key = f"request:{request['request_id']}"
            card = next(card for card in self.cards() if card["card_key"] == key)
            payload = {"card_key": key, "choice": "house", "why": "Recorded for the overdue-rules report test.", "lesson_ids": fire}
            status, body = self.lead("POST", "/v1/learn/predictions", payload)
            assert body.get("status") == "recorded", (status, body, card.get("lesson_ids"))
        view = self.store.learning_view(tenant, "owner")
        with open(os.environ["OUT_JSON"], "w") as f:
            json.dump(view, f, indent=1, sort_keys=True)

if __name__ == "__main__":
    import unittest; unittest.main()
