"""The BRODEC bridge relays a note the owner wrote on his watch to a ghost's
session (control#2594; docs/sessions.md, "Notes from the watch"):
`POST /v1/relay/note` on the writers' port, for the `bridge` profile only,
for the accounts that bridge is configured for, filed exactly as the
people's `POST /v1/t/{t}/sessions/{id}/messages` (kind `note`) files it.

Needs the local Postgres the store's suite uses (SESSIONS_TEST_DSN).
"""

from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sessions as S  # noqa: E402
from test_sessions import COFOUNDER, OWNER  # noqa: E402
from test_slice2b import Slice2bCase  # noqa: E402

EVIDENCE = {"room": "!dm:brodec.example", "event_id": "$watch-note-1"}


class RelayNoteTest(Slice2bCase):
    def relay(self, to, text="Use the staging bucket, not prod", key=None, token="writer_bridge", raw=None, **more):
        body = {"schema": 1, "tenant": "bromigos", "on_behalf_of": OWNER, "session_id": to, "kind": "note", "text": text,
                "key": key or os.urandom(16).hex(), "via": "watch", "device": {"id": "WATCHDEVICE"}, "evidence": EVIDENCE, **more}
        headers = {"authorization": f"Bearer {self.tokens[token]}"}
        return self.writer.handle("POST", "/v1/relay/note", headers, "x", raw if raw is not None else json.dumps(body).encode())[:2]

    def test_a_watch_note_is_the_owners_note_on_the_session(self):
        _anchor, session = self.fleet_session(9701)
        key = os.urandom(16).hex()
        status, sent = self.relay(session, key=key)
        self.assertEqual((status, sent["status"], sent["state"]), (200, "sent", "queued"), sent)
        self.assertIsInstance(sent["number"], int)
        # It shows on the session as the owner's note, with its words, to members.
        page = self.call("GET", f"/v1/t/bromigos/sessions/{session}/messages")[1]
        (note,) = [m for m in page["messages"] if m["message_id"] == sent["message_id"]]
        self.assertEqual((note["kind"], note["text"], note["from"]["kind"], note["from"]["sub"]),
                         ("note", "Use the staging bucket, not prod", "person", OWNER))
        # Marked as relayed from the watch, with the bridge's evidence; never the words in the event.
        (event,) = self.events_of(session, "message.sent")
        self.assertEqual((event["payload"]["via"], event["payload"]["relayed_by"], event["payload"]["evidence"]), ("watch", "bridge", EVIDENCE))
        self.assertNotIn("text", event["payload"])
        # The same key again: the same message, once.
        status, again = self.relay(session, key=key)
        self.assertEqual((status, again["status"], again["message_id"], again["number"]), (200, "duplicate", sent["message_id"], sent["number"]))
        self.assertEqual(self.relay(session, key=key, text="something else")[0], 409, "a key is one message")
        self.assertEqual(len(self.events_of(session, "message.sent")), 1)

    def test_the_round_cap_holds_it_as_it_holds_the_phones(self):
        _anchor, session = self.fleet_session(9702)
        states = [self.relay(session, text=f"note {n}")[1]["state"] for n in range(9)]
        self.assertEqual(states, ["queued"] * 8 + ["held"], "8 an hour from one person to one session")
        held = self.relay(session, text="one more")[1]
        self.assertEqual(self.message_row(held["message_id"])[:2], ("held", "round_cap"))
        # The phone's notes count in the same pair.
        self.assertEqual(self.send(session, text="from the phone")[1]["state"], "held")

    def test_only_the_bridge_only_for_its_owner_only_a_note(self):
        _anchor, session = self.fleet_session(9703)
        self.assertEqual(self.relay(session, token="writer_lead_bromigos")[0], 403, "another profile")
        self.assertEqual(self.relay(session, token="writer_broker")[0], 403, "the broker's relay")
        status, refused = self.relay(session, on_behalf_of=COFOUNDER)
        self.assertEqual((status, refused["error"]["code"]), (403, "forbidden"), "an account the bridge isn't configured for")
        for bad in ({"kind": "steer"}, {"kind": "ask"}, {"via": "sms"}, {"text": ""}, {"text": "x" * 501}, {"key": "not-hex"},
                    {"session_id": "GS-12"}, {"evidence": {"room": "!r", "extra": "x"}}, {"device": {"id": ""}}, {"reply_to": None},
                    {"schema": 2}):
            self.assertEqual(self.relay(session, **bad)[0], 400, bad)
        self.assertEqual(self.relay(session, text="x" * 500)[0], 200, "500 characters is the most")
        self.assertEqual(self.relay("ses_" + "0" * 26)[0], 404, "no such session")
        # Over 4096 bytes is refused at the listener: test_body_limits.py sends its limit and one byte more.
        self.assertEqual(S.WRITER_BODY_LIMITS["/v1/relay/note"], 4096)
        self.assertEqual(len([e for e in self.events_of(session, "message.sent")]), 1, "only the one good note")


if __name__ == "__main__":
    unittest.main()
