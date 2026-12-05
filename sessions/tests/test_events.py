"""The event bus in the store (docs/events.md): `event.received`, adapter
`events`, standing session `events:<source>`. The shape checks need no
database; the appends need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
import sources  # noqa: E402
from test_sessions import DSN, DatabaseCase  # noqa: E402


def event(source="github", delivery="5f0c6e1a-0b6e-11f1-8a1e-1c2b3d4e5f60", kind="check_suite.completed", subject="app#12", facts=None, refs=None,
          anchor=None, key=None, at="2026-12-02T18:04:11Z"):
    payload = {"source": source, "type": kind, "subject": subject, "delivery": delivery, "at": at}
    if facts is not None:
        payload["facts"] = facts
    if refs is not None:
        payload["refs"] = refs
    return {"type": "event.received", "session": {"anchor": anchor or f"events:{source}", "kind": "events", "title": f"{source} events"},
            "occurred_at": at, "actor": {"kind": "system", "id": "broker"},
            "source": {"adapter": "events", "key": key or f"events/{source}/{delivery}"}, "class": "index", "payload": payload}


class Shape(unittest.TestCase):
    def check(self, ev):
        return sources.check_event(ev["payload"], ev["session"]["anchor"], ev["source"]["key"])

    def test_a_good_event(self):
        self.assertIsNone(self.check(event(facts=[{"name": "conclusion", "value": "success"}], refs=["app#14"])))

    def test_key_anchor_and_payload_name_one_delivery(self):
        self.assertEqual(self.check(event(anchor="events:plane")), "event_key_names_another_source")
        self.assertEqual(self.check(event(key="events/github/another")), "event_payload_names_another_delivery")
        self.assertEqual(self.check(event(key="events/GitHub/x")), "event_key_names_another_source")

    def test_type_subject_facts_refs(self):
        self.assertEqual(self.check(event(kind="Check Suite")), "event_type_not_valid")
        self.assertEqual(self.check(event(subject="app #12")), "event_subject_not_valid")
        self.assertEqual(self.check(event(facts=[{"name": "a", "value": "1"}, {"name": "a", "value": "2"}])), "event_facts_not_valid")
        self.assertEqual(self.check(event(facts=[{"name": f"f{n}", "value": "x"} for n in range(9)])), "event_facts_not_valid")
        self.assertEqual(self.check(event(refs=["two words"])), "event_refs_not_valid")
        self.assertEqual(self.check(event(at=None)), "event_needs_a_time")

    def test_the_bus_is_the_relays_alone(self):
        self.assertIn("events", S.PROFILES["relay"]["adapters"])
        for name, profile in S.PROFILES.items():
            if name != "relay":
                self.assertNotIn("events", profile["adapters"], name)
        self.assertIn("event.received", S.PROFILES["relay"]["types"])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Appends(DatabaseCase):
    def receipt(self, events, writer="writer_broker"):
        status, answer = self.post(events, writer=writer)
        self.assertEqual(status, 200, answer)
        return answer["receipts"]

    def test_appended_once_however_often_it_comes(self):
        ev = event(delivery="d-once")
        self.assertEqual(self.receipt([ev])[0]["status"], "appended")
        self.assertEqual(self.receipt([ev])[0]["status"], "duplicate")
        conn = self.connect()
        try:
            rows = conn.execute("SELECT s.kind, s.anchor, w.origin FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                                "WHERE s.anchor = 'events:github'").fetchall()
        finally:
            conn.close()
        self.assertEqual(rows, [("events", "events:github", "events")])

    def test_one_standing_session_per_source(self):
        receipts = self.receipt([event(delivery="d-a"), event(delivery="d-b", subject="app#13"), event(source="gcp-alerts", delivery="9001",
                                                                                                         kind="incident.opened", subject="incident/0.abc")])
        self.assertEqual([r["status"] for r in receipts], ["appended"] * 3)
        self.assertEqual(receipts[0]["session_id"], receipts[1]["session_id"])
        self.assertNotEqual(receipts[0]["session_id"], receipts[2]["session_id"])

    def test_refused_for_another_writer_or_a_wrong_shape(self):
        status, answer = self.post([event(delivery="d-lead")], writer="writer_lead_bromigos")
        self.assertIn(answer["receipts"][0]["status"], ("refused",), answer)
        bad = event(delivery="d-bad")
        bad["payload"]["body"] = "what the sender said"
        self.assertEqual(self.receipt([bad])[0]["status"], "refused")
        wrong = event(delivery="d-wrong", anchor="events:plane")
        self.assertEqual(self.receipt([wrong])[0]["status"], "refused")

    def test_never_listed_as_work(self):
        self.receipt([event(delivery="d-list")])
        status, answer = self.get("/v1/t/bromigos/sessions?limit=100")
        self.assertEqual(status, 200, answer)
        self.assertFalse([s for s in answer.get("sessions", []) if s.get("kind") == "events"])


if __name__ == "__main__":
    unittest.main()
