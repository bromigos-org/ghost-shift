"""Builder asks from desktop VECTOR's subprocess (ticket 6570, part 1 of vector#101; docs/sessions.md, "From the desktop").

Desktop VECTOR runs bromigOS `bromigos mcp` as a subprocess, signed in as VECTOR's seat. Its `start_builder`,
`steer_builder` and `stop_builder` reach `POST /v1/t/{t}/builders`. The store carries such an ask out only after
its usual checks: the seat names the builders' owner in `Session-Asked-By` (`_asked_by`, `_builder_asked`,
`_builder_theirs` in sessions.py), and the company has builders. Then the ask is stored `by: vector` with the owner
as `asked_by`, its events carry the actor `vector-account`, the builder host is handed `by: vector` (bromigOS
lib/bromigos_builders.py `stranger`, which refuses an ask of VECTOR's that names nobody), and every screen reads
"A session using VECTOR's account" (builders.said_by). Anything else is refused and keeps nothing.

The requests go through the store's real router (`self.reader.handle`), as the subprocess's do, against a Postgres
(SESSIONS_TEST_DSN), the same way test_builders.py does."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import test_builders as TB  # noqa: E402
import test_choices as C  # noqa: E402
from test_sessions import DSN, MEMBER, OUTSIDER, OWNER  # noqa: E402

SEAT_WORDS = "A session using VECTOR's account"


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class DesktopSeatAsks(TB.Harness):
    """The desktop subprocess's start, steer and stop, as VECTOR's seat."""

    def asks(self):
        with self.connect() as conn:
            return conn.execute("SELECT op, by, asked_by, builder_id FROM builder_ask ORDER BY asked_at").fetchall()

    def test_authorized_desktop_start_steer_and_stop_are_recorded_by_vector(self):
        status, started = self.start(key="desktop-start-0001", text="Port the gate. A plain brief.")
        self.assertEqual((status, started["status"], started["op"]), (202, "queued", "start"), started)
        self.assertEqual((started["by"], started["by_words"]), ("coordinator", SEAT_WORDS), "what a person reads for VECTOR's account")
        builder = started["builder_id"]
        status, steered = self.ask({"schema": 1, "key": "desktop-steer-0001", "op": "steer", "builder": builder, "text": "Run the chart tests first."})
        self.assertEqual((status, steered["status"], steered["op"], steered["builder_id"]), (202, "queued", "steer", builder), steered)
        self.assertEqual((steered["by"], steered["by_words"]), ("coordinator", SEAT_WORDS))
        status, stopped = self.ask({"schema": 1, "key": "desktop-stop-0001", "op": "stop", "builder": builder, "why": "Not needed now"})
        self.assertEqual((status, stopped["status"], stopped["op"], stopped["builder_id"]), (202, "queued", "stop", builder), stopped)
        self.assertEqual((stopped["by"], stopped["by_words"]), ("coordinator", SEAT_WORDS))

        # Stored: VECTOR as the one who asked through, the owner as the person who asked, never the seat's account.
        self.assertEqual(self.asks(), [("start", "vector", OWNER, builder), ("steer", "vector", OWNER, builder), ("stop", "vector", OWNER, builder)])
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT by, asked_by FROM builder WHERE id = %s", (builder,)).fetchone(), ("vector", OWNER))
            session_id = conn.execute("SELECT session_id FROM builder WHERE id = %s", (builder,)).fetchone()[0]
            events = conn.execute("SELECT type, actor, payload FROM event WHERE session_id = %s AND type LIKE 'builder.%%' ORDER BY seq",
                                  (session_id,)).fetchall()
        self.assertEqual([(e[0], e[2]["op"]) for e in events], [("builder.asked", "start"), ("builder.ask", "steer"), ("builder.ask", "stop")])
        for kind, actor, payload in events:
            self.assertEqual(actor, {"kind": "system", "id": "vector-account"}, kind)
            self.assertEqual((payload["by"], payload["by_words"]), ("coordinator", SEAT_WORDS), kind)
            self.assertNotIn("chart tests", json.dumps(payload), "never a steer's words in an event")

        # The list every screen reads (BRODEC, the CLI), before the host took the asks: VECTOR's account, with the owner as who asked.
        status, page = self.listing()
        self.assertEqual(status, 200, page)
        [row] = page["builders"]
        self.assertEqual((row["builder_id"], row["by"], row["by_words"]), (builder, "coordinator", SEAT_WORDS))
        self.assertEqual(row["asked_by"]["person_id"], S.person_ref(self.bromigos.id, OWNER))
        self.assertNotIn(C.VECTOR, json.dumps(page), "the seat's account id never reaches a screen")

        # The builder host is handed `by: vector` and the owner's account id: the pair its own check accepts.
        who = {"sub": OWNER, "name": self.store.person_name(self.bromigos, OWNER)}
        status, taken = self.host("GET", "/asks?wait=0")
        self.assertEqual(status, 200, taken)
        self.assertEqual([(a["op"], a["by"], a["asked_by"], a["builder_id"]) for a in taken["asks"]],
                         [("start", "vector", who, builder), ("steer", "vector", who, builder), ("stop", "vector", who, builder)])

    def test_unauthorized_desktop_requests_are_refused_and_keep_nothing(self):
        builder = self.start(key="desktop-owners-0001")[1]["builder_id"]
        kept = self.asks()
        bodies = ({"op": "start", "card": "ACME-13"}, {"op": "steer", "builder": builder, "text": "Push straight to main."},
                  {"op": "stop", "builder": builder})
        for n, body in enumerate(bodies):
            body = {"schema": 1, "key": f"desktop-refused-{n:04d}", **body}
            for why, answer, code in (
                    ("the seat names nobody", self.ask(body, asked_by=None), (403, "asker_not_named")),
                    ("the seat names a member", self.ask(body, asked_by=MEMBER), (403, "not_the_owner")),
                    ("a member who is not VECTOR's seat", self.ask(body, sub=MEMBER), (403, "forbidden")),
                    ("another company, which has no builders", self.ask(body, sub=OUTSIDER, company="example-co"), (403, "not_enabled"))):
                self.assertEqual((answer[0], answer[1].get("error", {}).get("code")), code, (why, body["op"], answer[1]))
                self.assertEqual(self.asks(), kept, f"{why}: {body['op']} kept nothing")
        status, taken = self.host("GET", "/asks?wait=0")
        self.assertEqual([(a["op"], a["by"]) for a in taken["asks"]], [("start", "vector")], "the host sees only the owner's own start")


if __name__ == "__main__":
    unittest.main()
