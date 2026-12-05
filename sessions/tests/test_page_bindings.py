"""When a binding breaks (docs/pages.md, "When a binding breaks"; EXAMPLE-949):
a widget whose broker source stops answering what it reads (`broken`), is no
longer listed (`not_listed`) or no longer allowed (`not_allowed`), after it
worked, tells the page's owner once, without anyone opening the page; the
notice is taken back when it works again. Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, OWNER  # noqa: E402

ENTRY = {"name": "admin.signups", "about": "Signups a day", "params": {"days": [7, 30]}, "keys": ["days", "date", "signups"], "every": 300,
         "audience": "members", "min_group": 0}
WIDGET = {"id": "signups", "kind": "series", "title": "Signups", "source": {"name": "admin.signups", "params": {"days": 7}},
          "map": {"select": "days", "x": "date", "y": "signups"}}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Bindings(T.DatabaseCase):
    def readings(self, data, registry=(ENTRY,), at=0):
        stamp = (datetime.now(timezone.utc) + timedelta(seconds=at)).strftime("%Y-%m-%dT%H:%M:%SZ")
        body = {"schema": 1, "registry": list(registry), "readings": [] if data is None else
                [{"source": "admin.signups", "params": {"days": 7}, "state": "ok", "data": data, "as_of": stamp}]}
        answer = self.writer.handle("POST", "/v1/pages/readings", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                    "192.0.2.5", json.dumps(body).encode())
        self.assertEqual(answer[0], 200, answer[1])

    def told(self, sub=OWNER):
        tenant = self.config.tenants["bromigos"]
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, tenant.id)
            return [n for n in S.notices_live(conn, tenant, sub=sub) if n["collapse_key"].startswith("page-binding:")]

    def test_a_break_tells_the_maker_once_and_is_taken_back(self):
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
        body = {"schema": 1, "key": "4" * 32, "name": "signups-binding", "title": "Signups", "widgets": [WIDGET]}
        status, made = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())[:2]
        self.assertEqual(status, 200, made)
        self.readings({"days": [{"date": "2026-12-01", "signups": 4}]})
        self.assertEqual(self.told(), [], "it works: nothing to say")
        # The source starts answering another shape: broken.
        self.readings({"weeks": [{"week": "48", "signups": 30}]}, at=2)
        told = self.told()
        self.assertEqual(len(told), 1, told)
        self.assertEqual((told[0]["open"], told[0]["because"]), (f"/pages/{made['page_id']}", "Signups on Signups no longer answers what it reads"))
        self.readings({"weeks": [{"week": "48", "signups": 31}]}, at=4)
        self.assertEqual(len(self.told()), 1, "told once, not on every reading")
        # It answers what the widget reads again: taken back.
        self.readings({"days": [{"date": "2026-12-02", "signups": 5}]}, at=6)
        self.assertEqual(self.told(), [])
        # The broker stops listing it: not listed.
        self.readings(None, registry=())
        self.assertEqual([n["because"] for n in self.told()], ["Signups on Signups is no longer listed by the company's broker"])


if __name__ == "__main__":
    unittest.main()
