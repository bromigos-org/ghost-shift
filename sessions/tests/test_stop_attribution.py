"""Stop attribution on finished attempts."""

import json
import unittest
from datetime import datetime, timezone

import test_sessions as T

S = T.S
STOP_REASONS = {
    "person": "Interrupted by the operator",
    "rule": "Turn limit reached",
    "model": "Ended the turn",
}


class StopPayloadTest(unittest.TestCase):
    def read_payload(self, payload):
        checked = S._payload("attempt.finished", payload)
        # Exercise the reader's event serializer with decoded JSONB data.
        now = datetime.now(timezone.utc)
        row = ("event", 2, 2, "attempt.finished", now, now, {}, None, None,
               "gh-ledger", "1001/2001", None, "index", None, json.loads(S.dumps(checked)), [], "session")
        return S.Store._event(row)["payload"]

    def test_explicit_attribution(self):
        for source, reason in STOP_REASONS.items():
            with self.subTest(source=source):
                payload = {"outcome": "stopped", "stop_source": source, "stop_reason": reason}
                self.assertEqual(self.read_payload(payload), payload)

    def test_legacy_payload(self):
        payload = {"outcome": "stopped", "summary": "Turn stopped"}
        self.assertEqual(self.read_payload(payload), payload)

    def test_invalid_attribution(self):
        for payload, error in (
            ({"stop_source": "unknown"}, "payload.stop_source_not_known"),
            ({"stop_reason": 7}, "payload.stop_reason_not_text"),
            ({"stop_reason": "x" * 201}, "payload.stop_reason_too_long"),
        ):
            with self.subTest(error=error), self.assertRaises(S.Invalid) as raised:
                self.read_payload(payload)
            self.assertEqual(str(raised.exception), error)


class StopStoreTest(T.DatabaseCase):
    def test_round_trip_on_live_database(self):
        payloads = [{"outcome": "stopped", "summary": "Turn stopped"}]
        payloads.extend({"outcome": "stopped", "stop_source": source, "stop_reason": reason}
                        for source, reason in STOP_REASONS.items())
        events = [T.fleet_event(type_="attempt.finished", key=f"1714/{n}", payload=payload)
                  for n, payload in enumerate(payloads, 1)]
        status, answer = self.post(events)
        self.assertEqual(status, 200, answer)
        receipts = answer["receipts"]
        self.assertEqual([r["status"] for r in receipts], ["appended"] * len(events), receipts)
        session_id = receipts[0]["session_id"]
        status, answer = self.get(f"/v1/t/bromigos/sessions/{session_id}/events")
        self.assertEqual(status, 200, answer)
        self.assertEqual([e["payload"] for e in answer["events"] if e["type"] == "attempt.finished"], payloads)
