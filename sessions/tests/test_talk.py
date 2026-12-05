"""Talk and steer, complete (docs/sessions.md, "A note to a running ghost"):
a person's note to a ghost's work is delivered to one run and shown there
once (a lost answer is claimed again by the same run, never by another);
read when the ghost took another step; answered in the ghost's words; a
steer acknowledged with what it changes or that it conflicts with the
ticket; the transcript shows each arriving and the answer; the sender is
told plainly whether the ghost reads it now, at its next run, or not at
all because the work ended; a run that never read a note leaves it for the
next run.

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
from test_sessions import MEMBER, VIEWER, fleet_event  # noqa: E402
from test_slice2b import EVERYTHING, Slice2bCase, TENANT  # noqa: E402

STEER_ON = {"steer": {"state": "available", "say": "Steer it.", "open": None}}


class TalkCase(Slice2bCase):
    def work(self, n, steer=True):
        anchor = f"github:42#{n}"
        event = fleet_event(key=f"{n}/1", anchor=anchor)
        if steer:
            event["session"]["capabilities"] = STEER_ON
        status, answer = self.post([event])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        return anchor, answer["receipts"][0]["session_id"]

    def ghost(self, anchor, method, path, body=None, run="900.1"):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": anchor}
        if run is not None:
            headers["session-run"] = run
        raw = json.dumps(body).encode() if body is not None else b""
        return self.writer.handle(method, path, headers, "x", raw)[:2]

    def lines(self, session):
        return self.call("GET", f"/v1/t/bromigos/sessions/{session}/transcript")[1]["lines"]

    def message(self, session, message_id, sub=None):
        page = self.call("GET", f"/v1/t/bromigos/sessions/{session}/messages", **({"sub": sub} if sub else {}))[1]
        return next(m for m in page["messages"] if m["message_id"] == message_id)


class Delivery(TalkCase):
    def test_the_sender_is_told_when_it_is_read(self):
        anchor, session = self.work(8801)
        sent = self.send(session, text="Use the staging database.")[1]
        self.assertEqual(sent["delivery"]["when"], "next_run")
        self.assertIn("No ghost is working on GS-", sent["delivery"]["say"])
        self.assertIn("handed to its next run", sent["delivery"]["say"])
        self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")           # a run calls in
        now = self.send(session, text="And the new schema.")[1]
        self.assertEqual(now["delivery"]["when"], "now")
        self.assertIn("reads your note before its next step", now["delivery"]["say"])
        merged = self.post([fleet_event(type_="pr.merged", anchor=anchor, payload={"repo": "app", "pr": 3},
                                           source={"adapter": "gh-pr", "key": "pr/42/8801/merged"})])[1]
        self.assertEqual(merged["receipts"][0]["status"], "appended", merged)
        ended = self.send(session, text="Too late?")[1]
        self.assertEqual(ended["delivery"]["when"], "ended")
        self.assertIn("has ended (merged)", ended["delivery"]["say"])
        self.assertIn("unless the work starts again", ended["delivery"]["say"])

    def test_a_person_note_to_a_ghosts_work_waits_a_week_others_a_day(self):
        _anchor, session = self.work(8802)
        sent = self.send(session)[1]
        row = self.call("GET", f"/v1/t/bromigos/sessions/{session}/messages")[1]["messages"][-1]
        self.assertGreater(S.parse_time(row["expires_at"]), S.parse_time(row["created_at"]) + S.timedelta(days=6))
        self.assertEqual(self.send(session, expires_in=7 * 86400)[0], 200)
        self.assertEqual(self.send(session, expires_in=7 * 86400 + 1)[0], 400)
        self.assertIn("delivery", sent)


class OnceAndRead(TalkCase):
    def test_one_run_takes_a_note_shows_it_once_and_reads_it(self):
        anchor, session = self.work(8811)
        note = self.send(session, text="Skip the docs for now.")[1]
        page = self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]
        self.assertEqual([n["message_id"] for n in page["notes"]], [note["message_id"]])
        status, answer = self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/delivered")
        self.assertEqual((status, answer["state"], answer["status"]), (200, "delivered", "applied"))
        # The answer was lost: the same run asks again and may claim it again.
        page = self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]
        self.assertEqual([n["message_id"] for n in page["notes"]], [note["message_id"]], "delivered to this run, not read: listed for this run")
        self.assertEqual(self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/delivered")[1]["status"], "unchanged")
        # Another run of the same work: not listed, not claimable.
        self.assertEqual(self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0", run=None)[1]["notes"], [], "no run named: queued only")
        self.assertEqual(self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/read")[1]["state"], "read")
        self.assertEqual(self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"], [])
        row = self.message(session, note["message_id"])
        self.assertEqual((row["state"], row["delivered_to"]), ("read", "900.1"))
        arriving = [line for line in self.lines(session) if line["kind"] == "note"]
        self.assertEqual(len(arriving), 1, "the transcript shows it arriving once")
        self.assertIn("A note from an owner: Skip the docs for now.", arriving[0]["text"])

    def test_a_note_one_run_read_is_never_shown_to_another(self):
        anchor, session = self.work(8812)
        note = self.send(session)[1]
        self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/delivered", run="900.1")
        self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/read", run="900.1")
        self.assertEqual(self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0", run="901.1")[1]["notes"], [])
        status, answer = self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/delivered", run="901.1")
        self.assertEqual((status, answer["error"]["code"]), (409, "conflict"))

    def test_a_run_that_never_read_it_leaves_it_for_the_next(self):
        anchor, session = self.work(8813)
        note = self.send(session)[1]
        self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/delivered", run="910.1")
        # The machine went before the hook could say read. The next run calls in.
        page = self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0", run="911.1")[1]
        self.assertEqual([n["message_id"] for n in page["notes"]], [note["message_id"]])
        self.assertEqual(self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/delivered", run="911.1")[1]["state"], "delivered")
        self.assertEqual(self.message(session, note["message_id"])["delivered_to"], "911.1")
        events = [e for e in self.events_of(session, "message.state") if e["payload"]["message_id"] == note["message_id"]]
        self.assertIn("not_read_by_its_run", [e["payload"]["reason"] for e in events])


class Answers(TalkCase):
    def test_a_note_is_answered_once_in_the_ghosts_words(self):
        anchor, session = self.work(8821)
        note = self.send(session, text="Which database did you pick?")[1]
        self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/delivered")
        status, answer = self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/reply", {"text": "Staging, as the ticket says."})
        self.assertEqual((status, answer["state"]), (200, "answered"))
        self.assertEqual(self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/reply", {"text": "Staging, as the ticket says."})[1]["status"],
                         "unchanged")
        self.assertEqual(self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/reply", {"text": "Prod."})[0], 409)
        row = self.message(session, note["message_id"])
        self.assertEqual((row["state"], row["reply"]), ("answered", "Staging, as the ticket says."))
        self.assertIsNone(self.message(session, note["message_id"], sub=VIEWER)["reply"], "a viewer: not the words")
        reply = [line for line in self.lines(session) if line["kind"] == "reply"]
        self.assertEqual(reply[0]["text"], "Reply to an owner: Staging, as the ticket says.")
        self.assertNotIn("Staging", json.dumps(self.events_of(session)), "the words are never in an event")

    def test_not_before_it_reached_the_ghost_and_not_anothers(self):
        anchor, session = self.work(8822)
        note = self.send(session)[1]
        self.assertEqual(self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/reply", {"text": "x"})[0], 409)
        other, _ = self.work(8823)
        self.assertEqual(self.ghost(other, "POST", f"/v1/ghost/notes/{note['message_id']}/reply", {"text": "x"})[0], 404)
        for body in ({}, {"text": 3}, {"text": "x", "extra": 1}, {"conflicts": "yes", "text": "x"}):
            self.assertEqual(self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/reply", body)[0], 400, body)


class Steer(TalkCase):
    def steer(self, session, text="Do the API before the docs.", sub=None):
        return self.call("POST", f"/v1/t/bromigos/sessions/{session}/messages",
                         {"schema": 1, "key": os.urandom(16).hex(), "kind": "steer", "text": text}, **({"sub": sub} if sub else {}))

    def test_acknowledged_with_what_it_changes(self):
        anchor, session = self.work(8831)
        status, sent = self.steer(session, sub=MEMBER)
        self.assertEqual(status, 200, sent)
        self.ghost(anchor, "POST", f"/v1/ghost/notes/{sent['message_id']}/delivered")
        self.assertEqual(self.ghost(anchor, "POST", f"/v1/ghost/notes/{sent['message_id']}/reply", {"text": "OK"})[0], 400,
                         "a steer needs what it changes and whether it conflicts")
        status, answer = self.ghost(anchor, "POST", f"/v1/ghost/notes/{sent['message_id']}/reply",
                                    {"changes": "I write the API handlers first and the docs last.", "conflicts": False})
        self.assertEqual((status, answer["state"]), (200, "acknowledged"))
        row = self.message(session, sent["message_id"])
        self.assertEqual((row["kind"], row["ack"]), ("steer", {"changes": "I write the API handlers first and the docs last.", "conflicts": False}))
        line = [item for item in self.lines(session) if item["kind"] == "reply"][-1]
        self.assertIn("acknowledged. It changes: I write the API handlers first", line["text"])
        state = [e for e in self.events_of(session, "message.state") if e["payload"]["message_id"] == sent["message_id"]][-1]
        self.assertEqual((state["payload"]["state"], state["payload"]["conflicts"]), ("acknowledged", False))

    def test_a_conflict_is_said_not_obeyed(self):
        anchor, session = self.work(8832)
        sent = self.steer(session, text="Skip the tests.")[1]
        self.ghost(anchor, "POST", f"/v1/ghost/notes/{sent['message_id']}/delivered")
        self.ghost(anchor, "POST", f"/v1/ghost/notes/{sent['message_id']}/reply",
                   {"changes": "The acceptance contract requires the tests to pass; I keep them.", "conflicts": True})
        line = [item for item in self.lines(session) if item["kind"] == "reply"][-1]
        self.assertIn("conflicts with the ticket's acceptance, so the ghost did not follow it", line["text"])
        self.assertTrue(self.message(session, sent["message_id"])["ack"]["conflicts"])

    def test_only_where_the_company_turned_it_on_and_only_by_its_people(self):
        _anchor, session = self.work(8833, steer=False)
        status, answer = self.steer(session)
        self.assertEqual((status, answer["error"]["code"]), (409, "not_enabled"))
        self.assertIn("Send a note instead", answer["say"])
        _anchor, on = self.work(8834)
        self.assertEqual(self.steer(on, sub=VIEWER)[0], 403, "a viewer reads only")
        b_anchor, _b = self.work(8835)
        status, _ = self.ghost(b_anchor, "POST", "/v1/ghost/send", {"key": "run/900.1/s1", "to": on, "kind": "steer", "text": "x"})
        self.assertEqual(status, 400, "a ghost never steers another")


if __name__ == "__main__":
    unittest.main()
