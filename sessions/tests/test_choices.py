"""A person's choice on a card (docs/sessions.md, "Choices"): try again, try
again narrower, hand to the coordinator, drop. One route for every surface,
only for a choice the card offers now, `drop` only when confirmed, one at a
time; the tick reads them through the broker's relay and writes back one
plain line. Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import test_feedback as F  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, MEMBER, fleet_event  # noqa: E402

ASK = {"question": "What should happen with this ticket?",
       "choices": [{"id": k, "label": k, "does": "does it", "kind": k} for k in ("retry_narrow", "handoff", "drop")]}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ChoiceTest(F.T.DatabaseCase):
    send = F.OwnerInputTest.send
    events = F.OwnerInputTest.events

    @classmethod
    def setUpClass(cls):
        original = F.T.config
        F.T.config = F.TO.overview_config
        try:
            super().setUpClass()
        finally:
            F.T.config = original
        cls.bromigos = cls.config.tenants["bromigos"]

    def stuck(self, anchor):
        session_id = ids.session_id(self.bromigos.id, anchor)
        event = fleet_event(type_="state.changed", anchor=anchor, payload={"lane": "needs_you", "phrase": "Stuck", "attempt": 1,
                                                                          "plain": "Reviewed and sent back 2 times, so it stopped for a decision.", "ask": ASK},
                            source={"adapter": "feed", "key": f"state/{session_id}/" + "e" * 64})
        status, answer = self.post([event])
        assert status == 200 and answer["receipts"][0]["status"] == "appended", answer
        return session_id

    def decide(self, session_id, n, choice, sub=F.OWNER, surface="board", **extra):
        body = {"schema": 1, "key": F.key(n), "choice": choice, "device": {"id": "x", "surface": surface}, **extra}
        return self.send("POST", f"/v1/t/bromigos/sessions/{session_id}/decide", body, sub=sub)

    def relay(self, method, path, body=None):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        return self.writer.handle(method, path, headers, "x", json.dumps(body).encode() if body is not None else b"")[:2]

    def test_a_choice_the_card_offers_is_queued_carried_out_and_told(self):
        session_id = self.stuck("github:42#7101")
        status, answer = self.decide(session_id, 1, "retry_narrow", brief="Only the $ path and the direct launch.")
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        choice_id = answer["choice_id"]
        self.assertEqual(self.decide(session_id, 1, "retry_narrow", brief="Only the $ path and the direct launch.")[1]["status"], "duplicate")
        self.assertEqual(self.decide(session_id, 2, "handoff")[1]["error"]["code"], "choice_pending", "one at a time")
        (made,) = self.events(session_id, "choice.made")
        self.assertEqual(made["payload"], {"choice_id": choice_id, "choice": "retry_narrow", "surface": "board"})
        self.assertNotIn("direct launch", json.dumps(made), "the brief never in an event")
        status, page = self.relay("POST", "/v1/choices", {"after": 0})
        mine = next(c for c in page["choices"] if c["choice_id"] == choice_id)
        self.assertEqual((mine["choice"], mine["brief"], mine["anchor"]), ("retry_narrow", "Only the $ path and the direct launch.", "github:42#7101"))
        self.assertIn("issue", mine)
        status, said = self.relay("POST", f"/v1/choices/{choice_id}/outcome", {"state": "done", "line": "Started again, narrower: REDLINE is on it."})
        self.assertEqual((status, said["status"]), (200, "recorded"))
        self.assertEqual(self.relay("POST", f"/v1/choices/{choice_id}/outcome", {"state": "refused", "line": "x"})[1]["status"], "kept", "final")
        (outcome,) = self.events(session_id, "choice.outcome")
        self.assertEqual(outcome["payload"]["line"], "Started again, narrower: REDLINE is on it.")
        status, state = self.send("GET", f"/v1/t/bromigos/choices/{choice_id}", None)
        self.assertEqual((status, state["state"], state["line"]), (200, "done", "Started again, narrower: REDLINE is on it."))
        self.assertNotIn(choice_id, [c["choice_id"] for c in self.relay("POST", "/v1/choices", {"after": 0})[1]["choices"]], "done: no longer queued")

    def test_refusals(self):
        session_id = self.stuck("github:42#7102")
        self.assertEqual(self.decide(session_id, 10, "retry")[1]["error"]["code"], "choice_not_offered", "this card offers retry_narrow, not retry")
        self.assertEqual(self.decide(session_id, 11, "drop")[1]["error"]["code"], "confirm_needed")
        self.assertEqual(self.decide(session_id, 12, "retry_narrow")[1]["error"]["code"], "brief_needed")
        self.assertEqual(self.decide(session_id, 13, "handoff", sub=MEMBER)[0], 403, "the owners'")
        self.assertEqual(self.decide(session_id, 14, "launch")[0], 400)
        self.assertEqual(self.decide(session_id, 15, "handoff", surface="fax")[0], 400)
        self.assertEqual(self.decide(session_id, 16, "drop", confirm=True)[0], 202, "the same route from every surface")
        self.assertEqual(self.relay("POST", "/v1/choices", {"after": 0})[0], 200)
        self.assertEqual(self.writer.handle("POST", "/v1/choices", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"}, "x")[0], 403,
                         "the relay's alone")


if __name__ == "__main__":
    unittest.main()


import test_tracker as TT  # noqa: E402
import test_overview as TO2  # noqa: E402


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class MoreChoicesTest(F.T.DatabaseCase):
    """Accept or decline a proposal in intake, run a job now, pause or resume
    it: the same rules as a session's choice (FIELDS.md §7)."""

    @classmethod
    def setUpClass(cls):
        original = F.T.config
        F.T.config = TT.tracker_config
        try:
            super().setUpClass()
        finally:
            F.T.config = original
        cls.bromigos = cls.config.tenants["bromigos"]

    receipts = TT.TrackerTest.receipts
    roadmap = TT.TrackerTest.roadmap

    def send(self, method, path, body, sub=F.OWNER):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {F.KEYS.token(sub=sub, scp=F.ANSWER)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def test_accept_or_decline_a_proposal_in_intake(self):
        self.receipts(self.roadmap())
        body = {"schema": 1, "key": F.key(201), "choice": "decline", "reason": "Not now: after the release.", "device": {"id": "x", "surface": "board"}}
        status, answer = self.send("POST", "/v1/t/bromigos/intake/ACME-40/decide", body)
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        self.assertTrue(answer["session_id"].startswith("ses_"))
        events = [e for e in self.store.events(self.bromigos, answer["session_id"], 0, 500)["events"] if e["type"] == "choice.made"]
        self.assertEqual((events[-1]["payload"]["choice"], events[-1]["payload"]["ref"]), ("decline", "ACME-40"))
        self.assertNotIn("after the release", json.dumps(events), "the reason never in an event")
        self.assertEqual(self.send("POST", "/v1/t/bromigos/intake/ACME-40/decide", dict(body, key=F.key(202)))[1]["error"]["code"], "choice_pending")
        self.assertEqual(self.send("POST", "/v1/t/bromigos/intake/ACME-7/decide", dict(body, key=F.key(203)))[1]["error"]["code"],
                         "choice_not_offered", "not in intake")
        self.assertEqual(self.send("POST", "/v1/t/bromigos/intake/ACME-99/decide", dict(body, key=F.key(204)))[0], 404)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/intake/ACME-40/decide", dict(body, key=F.key(205), choice="accept"))[0], 400,
                         "a reason only with a decline")
        self.assertEqual(self.send("POST", "/v1/t/bromigos/intake/ACME-40/decide", dict(body, key=F.key(206)), sub=MEMBER)[0], 403)
        status, command = self.send("GET", "/v1/command", None)
        card = next(n for n in command["needs_you"] if n.get("kind") == "intake" and n.get("short_id") == "ACME-40")
        self.assertEqual([c["kind"] for c in card["ask"]["choices"]], ["accept", "decline"])
        self.assertEqual(card["outcome"]["state"], "queued", "a reload shows the choice is in, not the buttons")
        relay = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        page = self.writer.handle("POST", "/v1/choices", relay, "x", json.dumps({"after": 0}).encode())[1]
        mine = next(c for c in page["choices"] if c["choice_id"] == answer["choice_id"])
        self.assertEqual((mine["choice"], mine["target"], mine["brief"]), ("decline", "ACME-40", "Not now: after the release."))

    def test_run_pause_and_resume_a_job(self):
        self.post([TO2.job("fb-run")])
        run = {"schema": 1, "key": F.key(301), "device": {"id": "x", "surface": "phone"}}
        status, answer = self.send("POST", "/v1/t/bromigos/schedules/fb-run/run", run)
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        pause = {"schema": 1, "key": F.key(302), "paused": True, "device": {"id": "x", "surface": "phone"}}
        self.assertEqual(self.send("POST", "/v1/t/bromigos/schedules/fb-run/pause", pause)[1]["error"]["code"], "choice_pending", "one at a time per job")
        resume = dict(pause, key=F.key(303), paused=False)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/schedules/fb-run/pause", resume)[1]["error"]["code"], "choice_not_offered", "it isn't paused")
        self.assertEqual(self.send("POST", "/v1/t/bromigos/schedules/nope/run", dict(run, key=F.key(304)))[0], 404)
        self.assertEqual(self.send("POST", "/v1/t/bromigos/schedules/fb-run/pause", {**pause, "key": F.key(305), "paused": "yes"})[0], 400)
