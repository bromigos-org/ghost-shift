"""When the reads run short (docs/pages.md, "When the reads run short";
EXAMPLE-948): the store's wanted list marks how much each broker source
matters (`live` for a live call's page, `open`, `pinned`) and orders the due
reads so; the broker keeps its day's last reads for `live`. The ordering
needs no database; the wanted list needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS  # noqa: E402


class Order(unittest.TestCase):
    def test_a_live_calls_reads_come_first(self):
        now = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
        wanted = [{"source": "admin.a", "params": {}, "every": 300, "priority": "pinned"},
                  {"source": "admin.b", "params": {}, "every": 300, "priority": "live"},
                  {"source": "admin.c", "params": {}, "every": 300, "priority": "open"}]
        due = P.due_readings(wanted, {}, now)
        self.assertEqual([d["source"] for d in due], ["admin.b", "admin.c", "admin.a"])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Wanted(T.DatabaseCase):
    def test_the_wanted_list_says_which_reads_matter_most(self):
        registry = [{"name": "admin.live_one", "about": "x", "params": {}, "keys": ["n"], "every": 300, "audience": "members", "min_group": 0},
                    {"name": "admin.pinned_one", "about": "y", "params": {}, "keys": ["n"], "every": 300, "audience": "members", "min_group": 0}]
        self.writer.handle("POST", "/v1/pages/readings", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                           "192.0.2.5", json.dumps({"schema": 1, "registry": registry, "readings": []}).encode())
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))

        def make(n, name, source, **more):
            body = {"schema": 1, "key": f"{n:032x}", "name": name, "title": name.title(), **more,
                    "widgets": [{"id": "n", "kind": "number", "title": "N", "source": {"name": source}, "map": {"value": "n"}}]}
            answer = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())
            self.assertEqual(answer[0], 200, answer[1])

        make(901, "being-made", "admin.live_one", state="making")
        make(902, "pinned-one", "admin.pinned_one", pinned=True)
        answer = self.writer.handle("POST", "/v1/pages/wanted", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                    "192.0.2.5", b"{}")
        self.assertEqual(answer[0], 200, answer[1])
        due = {d["source"]: d["priority"] for d in answer[1]["due"]}
        self.assertEqual(due.get("admin.live_one"), "live", due)
        self.assertIn(due.get("admin.pinned_one"), ("open", "pinned"), "a pinned page just made is open until it ages")
        self.assertEqual(answer[1]["due"][0]["source"], "admin.live_one")


if __name__ == "__main__":
    unittest.main()
