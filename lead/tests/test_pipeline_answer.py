"""The pipeline in a founder's chat (docs/lead.md; decision 20261203-000916):
a question about the sales pipeline, in a founder's own chat with VECTOR, is
answered from the broker's counts read in a line code writes
(agentlib/pipeline.py); anyone else is told where it is answered and nothing
is read; the numbers never reach the log or the session store.

    python3 -m unittest discover -s lead/tests -v
"""

import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import lead  # noqa: E402
from test_lead import Base, reading  # noqa: E402

SALES = {"open": {"stages": [{"stage": "researched", "now": 41, "weekAgo": 35, "change": 6}, {"stage": "replied", "now": "<3", "weekAgo": 4, "change": None}],
                  "total": {"now": 60, "weekAgo": 59, "change": 1}},
         "closed": {"won": {"last7Days": "<3", "previous7Days": 0, "change": None}, "lost": {"last7Days": 4, "previous7Days": 3, "change": 1}},
         "asOf": "2026-12-02T15:04:00Z"}
QUESTION = "How's the sales pipeline looking this week?"


class PipelineAnswer(Base):
    def setUp(self):
        super().setUp()
        self.local = lambda body: (200, json.dumps(reading(intent="question")))
        self.frontier = lambda model, body: (200, json.dumps(reading(intent="question")))
        self.admin_status, self.asked = 200, []
        self.admin_results = {"sales_counts": {"status": "ok", "data": SALES}, "reply_counts": {"status": "ok", "data": {"total": 14, "byKind": {"positive": 5}}},
                        "send_health": {"status": "failed", "why": "timeout"}}

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/admin/read" and method == "POST":
            self.asked.append(json.loads(body))
            if self.admin_status != 200:
                return self.admin_status, b'{"error":"x","reason":"no_admin_system"}', "application/json"
            return 200, json.dumps({"schema": 1, "taken_at": "2026-12-02T15:05:00Z", "results": self.admin_results}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    def test_a_founders_own_chat_gets_the_counts_in_a_line_code_wrote(self):
        with patch.object(lead.secrets, "token_hex", side_effect=lambda size: "41" * size):
            answer = self.process(QUESTION)
        self.assertEqual(answer["outcome"], "answered")
        self.assertIn("60 open (+1 on a week ago): researched 41 (+6), replied <3.", answer["line"])
        self.assertIn("Last 7 days: won <3, lost 4 (+1).", answer["line"])
        self.assertIn("Replies: 14 (5 positive).", answer["line"])
        self.assertNotIn("Sending", answer["line"], "a read that did not answer is left out, never filled in")
        self.assertLessEqual(len(answer["line"]), 600)
        self.assertEqual(self.asked, [{"schema": 1, "queries": ["sales_counts", "reply_counts", "send_health"],
                                       "asked": {"provenance": "owner_verified", "intake_id": "c" * 32}}])
        self.assertEqual(self.taken, [], "nothing is filed")
        # The numbers are the founder's alone: the log keeps a line without them.
        entries = self.log_entries()
        kept = [e for e in entries if e.get("event") == "outcome"]
        self.assertEqual(kept[-1]["line"], lead.PIPELINE_KEPT)
        for entry in entries:
            self.assertRegex(entry["time"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
            if entry.get("event") == "model_response":
                self.assertRegex(entry["call_id"], r"^[0-9a-f]{32}$")
        content = [{key: value for key, value in entry.items() if key not in {"time", "call_id"}} for entry in entries]
        self.assertNotIn("41", json.dumps(content))

    def test_anyone_else_is_told_where_and_nothing_is_read(self):
        # A message in a channel or the direction bar, a member's, a guest's.
        for provenance in ("owner_direction", "member_message", "guest"):
            answer = self.process(QUESTION, provenance=provenance)
            self.assertEqual(answer["outcome"], "noted", provenance)
            self.assertIn("in their own chat with VECTOR", answer["line"])
        self.assertEqual(self.asked, [])

    def test_only_a_question_about_the_pipeline(self):
        self.assertEqual(self.process("How's the weather?")["outcome"], "noted")
        self.local = lambda body: (200, json.dumps(reading(intent="statement")))
        self.frontier = lambda model, body: (200, json.dumps(reading(intent="statement")))
        self.assertEqual(self.process("The sales page looks fine.")["outcome"], "noted")
        # One reading says it is a question, the other not: no answer from the counts.
        self.frontier = lambda model, body: (200, json.dumps(reading(intent="question")))
        self.assertEqual(self.process("Sales, hm.")["outcome"], "noted")
        self.assertEqual(self.asked, [])

    def test_what_did_not_answer_is_said(self):
        self.admin_results = {"sales_counts": {"status": "not_for_the_lead", "why": "x"}}
        self.assertIn("the lab has not opened sales_counts to me", self.process(QUESTION)["line"])
        self.admin_results = {"sales_counts": {"status": "failed", "why": "token_timeout"}}
        self.assertIn("couldn't read the pipeline just now (sales_counts: failed)", self.process(QUESTION)["line"])
        self.admin_status = 502
        self.assertIn("the broker answered 502", self.process(QUESTION)["line"])
        self.admin_status = 404
        answer = self.process(QUESTION)
        self.assertEqual((answer["outcome"], answer["line"]), ("noted", "Noted, nothing to start: this company has no sales pipeline I can read."))


if __name__ == "__main__":
    unittest.main()
