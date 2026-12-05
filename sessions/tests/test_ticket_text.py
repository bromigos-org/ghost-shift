"""The ticket a ghost was given (docs/sessions.md, "The ticket a ghost was
given"): sent once per run by the run's own grant, kept on its row (class
sensitive), never in the event; a second for the same run refused; read by
the company's owners and members; emptied by the clock after the tenant's
sensitive_days.

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
from test_requests import RequestCase, tenant_of  # noqa: E402
from test_sessions import KEYS, MEMBER, OWNER, VIEWER  # noqa: E402

ANCHOR = "github:42#5201"
TEXT = "Make the launch video use the house track.\n\nDone when: the video's audio is the house track."


def given(run=901, text=TEXT, attempt=1, title="Launch video soundtrack", contract=None):
    payload = {"run_id": run, "title": title, "text": text, **({"contract": contract} if contract else {})}
    return {"type": "ticket.given", "session": {"anchor": ANCHOR, "kind": "fleet_task"}, "occurred_at": S.iso(datetime.now(timezone.utc).replace(microsecond=0)),
            "actor": {"kind": "ghost", "id": f"run-{run}.{attempt}"}, "source": {"adapter": "ghost", "key": f"run/{run}.{attempt}/ticket"},
            "class": "work", "payload": payload}


class TicketText(RequestCase):
    def read(self, session, sub=OWNER):
        answer = self.reader.handle("GET", f"/v1/t/bromigos/sessions/{session}/ticket", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=('openid', 'lab:read'))}"},
                                    "192.0.2.2", b"")
        return answer[0], answer[1]

    def test_once_per_run_on_its_row_never_in_the_event(self):
        status, answer = self.ghost_post([given()], anchor=ANCHOR)
        receipt = answer["receipts"][0]
        self.assertEqual(receipt["status"], "appended", receipt)
        session = receipt["session_id"]
        (event,) = self.events_of(session, "ticket.given")
        self.assertEqual(sorted(event["payload"]), ["chars", "run_id", "sha256"], "the run, the size and the hash: never the text")
        self.assertNotIn("house track", json.dumps(self.events_of(session)))
        status, found = self.read(session)
        self.assertEqual((status, found["title"], found["body"], found["run_id"]), (200, "Launch video soundtrack", TEXT, 901))
        self.assertEqual(self.read(session, sub=MEMBER)[0], 200, "members read it")
        self.assertEqual(self.read(session, sub=VIEWER)[0], 404, "a viewer does not")
        # A second for the same run (a retried attempt, or anything later) is refused.
        again = self.ghost_post([given(text="Something else entirely.", attempt=2)], anchor=ANCHOR)[1]["receipts"][0]
        self.assertEqual((again["status"], again.get("reason")), ("refused", "ticket_given_already"))
        self.assertEqual(self.read(session)[1]["body"], TEXT, "the first stays")
        # Another run of the same work sends its own.
        self.assertEqual(self.ghost_post([given(run=902, text="Round two's text.")], anchor=ANCHOR)[1]["receipts"][0]["status"], "appended")
        self.assertEqual(self.read(session)[1]["run_id"], 902, "the newest run's")

    def test_the_lead_reads_it_with_an_open_question_of_that_session(self):
        anchor = "github:42#5203"
        event = given(run=905)
        event["session"]["anchor"] = anchor
        self.assertEqual(self.ghost_post([event], anchor=anchor)[1]["receipts"][0]["status"], "appended")
        asked = self.open_request("lead-ticket", anchor=anchor, **{"continue": False})
        headers = {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}", "session-tenant": "bromigos"}
        page = self.writer.handle("GET", "/v1/questions", headers, "x", b"")[1]
        (question,) = [q for q in page["questions"] if q["request_id"] == asked["request_id"]]
        self.assertEqual((question["ticket"]["title"], question["ticket"]["body"], question["ticket"]["run_id"]), ("Launch video soundtrack", TEXT, 905))

    def test_the_clock_empties_it_after_sensitive_days(self):
        receipt = self.ghost_post([given(run=903)], anchor="github:42#5202" if False else ANCHOR)[1]["receipts"][0]
        session = receipt["session_id"]
        conn = self.connect()
        try:
            with conn.transaction():
                S.as_tenant(conn, tenant_of(self.config).id)
                conn.execute("UPDATE ticket_text SET created_at = created_at - interval '400 days' WHERE session_id = %s AND run_id = 903", (session,))
        finally:
            conn.close()
        S.Clock(self.store, self.connect, log=lambda **f: None).tick()
        conn = self.connect()
        try:
            with conn.transaction():
                S.as_tenant(conn, tenant_of(self.config).id)
                row = conn.execute("SELECT title, body, sha256 FROM ticket_text WHERE session_id = %s AND run_id = 903", (session,)).fetchone()
        finally:
            conn.close()
        self.assertEqual((row[0], row[1]), (None, None))
        self.assertRegex(row[2], r"^[0-9a-f]{64}$", "the hash stays")

    def test_shapes_refused(self):
        for bad in (given(run=0), {**given(run=904), "payload": {"run_id": 904}}):
            self.assertEqual(self.ghost_post([bad], anchor=ANCHOR)[1]["receipts"][0]["status"], "refused", bad["payload"])


if __name__ == "__main__":
    import unittest
    unittest.main()
