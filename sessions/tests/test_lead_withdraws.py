"""A founder question the lead withdraws, in the exact shape lead/asking.py
sends it (`decide` and `settle_open`): the store takes it and the question
leaves Needs you (2026-12-14: Q-145 and Q-116 stayed open after VECTOR
decided them on 2026-12-11; no withdrawal ever reached their sessions)."""

import json
import os
import unittest
from datetime import datetime, timezone

import test_founder_questions as FQ
import test_requests as R

S = FQ.S
DSN = FQ.DSN


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LeadWithdraws(R.RequestCase):
    lead_post = FQ.FounderQuestions.lead_post
    lead_get = FQ.FounderQuestions.lead_get

    def test_the_leads_withdrawal_as_asking_sends_it(self):
        token = os.urandom(16).hex()
        anchor, key = "lead:" + token, "ask/" + token
        status, answer = self.lead_post([FQ.lead_question(anchor=anchor, key=key)])
        receipt = answer["receipts"][0]
        self.assertEqual(receipt["status"], "appended", answer)
        withdraw = {"type": "request.withdrawn", "session": {"anchor": anchor, "kind": "fleet_task", "origin": "owner"},
                    "occurred_at": S.iso(datetime.now(timezone.utc).replace(microsecond=0)), "actor": {"kind": "lead", "id": "lead-bromigos"},
                    "source": {"adapter": "lead", "key": f"withdraw/{receipt['request_id']}"}, "class": "work",
                    "payload": {"request_id": receipt["request_id"], "why": "VECTOR decided it: not a founder's to answer"}}
        status, answer = self.lead_post([withdraw])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        status, page = self.lead_get("/v1/founder-questions")
        self.assertNotIn(receipt["request_id"], [q.get("request_id") for q in page.get("questions") or []])
        status, again = self.lead_post([withdraw])
        self.assertIn(again["receipts"][0]["status"], ("duplicate", "appended", "known"), again)


if __name__ == "__main__":
    unittest.main()
