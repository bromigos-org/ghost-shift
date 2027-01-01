"""The owner's messages that wait for a plan (docs/lead.md, "One reading is
not two"), as the Command Center counts them for VECTOR's `flow`.

The lead keeps a message whose decision would rest on one reading (its
frontier answer came from the local model's family) and reads it again when
a plan is back. Its `intake.outcome` says `kept` on `one-reading`; a later
pass writes a newer outcome under its own key. The count is the messages
whose newest outcome is still that.

Needs a Postgres (SESSIONS_TEST_DSN), like the other store tests."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
from test_sessions import DSN, DatabaseCase  # noqa: E402

UTC = timezone.utc
# The lead's own session shape for an outcome with no request (lead.py Sessions.intake_events).
VECTOR = {"anchor": "assistant:vector", "kind": "assistant", "origin": "vector",
          "capabilities": {"events": {"state": "available", "say": "What you said and what the lead made of it.", "open": None},
                           "control": {"state": "elsewhere", "say": "Talk to VECTOR in your private chat.", "open": None},
                           "message": {"state": "not_enabled", "say": "Messages to a session come later.", "open": None}}}


def outcome(intake_id: str, what: str, agreement, again: int = 0, minutes_ago: int = 5) -> dict:
    """An `intake.outcome` exactly as the lead writes it."""
    at = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).replace(microsecond=0)
    return {"type": "intake.outcome", "session": VECTOR, "occurred_at": S.iso(at), "actor": {"kind": "lead", "id": "lead-bromigos"},
            "source": {"adapter": "lead", "key": f"outcome/{intake_id}" + (f"/again-{again}" if again else "")}, "class": "work",
            "payload": {"intake_id": intake_id, "outcome": what, "request_id": None, "line": f"{what}: a line", "repo": None, "kind": None,
                        "agreement": agreement}}


def received(intake_id: str, again: int = 0) -> dict:
    """An `intake.received` exactly as the lead writes it; a pass read again keys it by the intake id."""
    at = S.iso(datetime.now(UTC).replace(microsecond=0))
    return {"type": "intake.received", "session": VECTOR, "occurred_at": at, "actor": {"kind": "person", "id": "owner"},
            "source": {"adapter": "lead", "key": f"intake/again/{intake_id}/{again}" if again else f"intake/$ev{intake_id[:8]}"}, "class": "sensitive",
            "payload": {"intake_id": intake_id, "ref": f"$ev{intake_id[:8]}", "channel": "matrix", "provenance": "owner_verified",
                        "received_at": at, "quote": "fix the parser"}}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class PlanWaits(DatabaseCase):
    def lead_post(self, events):
        status, answer = self.post(events, writer="writer_lead_bromigos", tenant=None)
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended"] * len(events), answer)

    def waiting(self, view=""):
        status, answer = self.get("/v1/command?companies=bromigos" + view)
        self.assertEqual(status, 200, answer)
        return answer

    def test_the_command_center_counts_the_messages_that_wait_for_a_plan(self):
        before = self.waiting()["counts"]["waits_for_plan"]
        ids = [os.urandom(16).hex() for _ in range(4)]
        self.lead_post([
            outcome(ids[0], "kept", "one-reading", minutes_ago=30),       # waits
            outcome(ids[1], "kept", "one-reading", minutes_ago=30),       # waited, then read again and filed
            outcome(ids[1], "proposing", "agreed", again=1, minutes_ago=2),
            outcome(ids[2], "kept", "split", minutes_ago=10),             # kept for another reason
            outcome(ids[3], "kept", None, minutes_ago=10),                # no frontier at all
        ])
        answer = self.waiting()
        self.assertEqual(answer["counts"]["waits_for_plan"], before + 1)
        self.assertEqual([w for w in answer["waits_for_plan"] if w["company"] == "bromigos"], [{"company": "bromigos", "count": before + 1}])
        self.assertEqual(self.waiting("&view=counts")["counts"]["waits_for_plan"], before + 1, "the bar's counts carry it too")
        # Read again and still one reading: still one message waiting, not two. The pass's own keys are taken.
        self.lead_post([received(ids[0], again=1), outcome(ids[0], "kept", "one-reading", again=1, minutes_ago=1)])
        self.assertEqual(self.waiting()["counts"]["waits_for_plan"], before + 1)


if __name__ == "__main__":
    unittest.main()
