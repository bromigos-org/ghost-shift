"""Comments that steer, the store's side (docs/sessions.md, "Comments that
steer"): an allowed actor's comment on a ticket, sent by the tick through the
broker's relay, reaches the ghost the way a steer does: delivered once to its
next step or its next run, acknowledged with what it changes (or that it
conflicts with the ticket), shown in the transcript. The real case: the
issue's body asks for all three formats, and a later comment by an allowed
actor narrows it to one.

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
from test_talk import STEER_ON, TalkCase  # noqa: E402

NARROWED = "Only CSV for this ticket. Leave JSON and XML alone: they move to their own issue next week."


class CommentSteers(TalkCase):
    def relay(self, steers, token="writer_broker"):
        headers = {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": "bromigos"}
        return self.writer.handle("POST", "/v1/steers", headers, "x", json.dumps({"steers": steers}).encode())[:2]

    def steer(self, n, cid=901, text=NARROWED, author="nick"):
        return {"key": f"gh/42/{cid}/{'a' * 12}", "anchor": f"github:42#{n}", "author": author, "text": text}

    def test_the_body_says_x_and_an_allowed_actors_comment_narrows_it(self):
        anchor, session = self.work(8851)
        status, answer = self.relay([self.steer(8851)])
        self.assertEqual(status, 200, answer)
        (result,) = answer["results"]
        self.assertEqual((result["result"], result["kind"], result["state"]), ("sent", "steer", "queued"))
        # The tick sends it again every tick: one message.
        self.assertEqual(self.relay([self.steer(8851)])[1]["results"][0]["result"], "present")
        # The ghost's next step (or its next run) gets it, once, as a steer from that person.
        notes = self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"]
        (note,) = [n for n in notes if n["message_id"] == result["message_id"]]
        self.assertEqual((note["kind"], note["text"], note["from"]["sub"], note["from"]["session_id"]), ("steer", NARROWED, "github:nick", None))
        self.assertEqual(self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/delivered")[1]["state"], "delivered")
        self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/read")
        self.assertEqual(self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/delivered", run="900.2")[0], 409,
                         "read by one run: never shown to another")
        status, acked = self.ghost(anchor, "POST", f"/v1/ghost/notes/{note['message_id']}/reply",
                                   {"text": "Narrowed to CSV.", "changes": "I fix only the CSV reader and leave JSON and XML as they are.",
                                    "conflicts": False})
        self.assertEqual((status, acked["state"]), (200, "acknowledged"))
        row = self.message(session, note["message_id"])
        self.assertEqual(row["ack"], {"changes": "I fix only the CSV reader and leave JSON and XML as they are.", "conflicts": False})
        words = [line["text"] for line in self.lines(session) if line["kind"] in ("note", "reply")]
        self.assertTrue(any("from nick (a comment on the GitHub issue): Only CSV for this ticket." in w for w in words), words)
        self.assertTrue(any("I fix only the CSV reader" in w for w in words), words)

    def test_where_steering_is_off_it_still_reaches_the_ghost_as_a_note(self):
        anchor, session = self.work(8852, steer=False)
        result = self.relay([self.steer(8852, cid=902)])[1]["results"][0]
        self.assertEqual((result["result"], result["kind"]), ("sent", "note"))
        notes = self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"]
        self.assertEqual([n["from"]["sub"] for n in notes if n["message_id"] == result["message_id"]], ["github:nick"])

    def test_only_the_relay_and_only_its_shapes(self):
        self.work(8853)
        self.assertEqual(self.relay([self.steer(8853, cid=903)], token="writer_broker_ghosts")[0], 403, "a ghost never steers")
        for bad in ({**self.steer(8853), "key": "gh/42/903"}, {**self.steer(8853), "author": "two words"}, {**self.steer(8853), "text": " "},
                    {**self.steer(8853), "anchor": "claude:m/x"}, {**self.steer(8853), "extra": 1}, {**self.steer(8853), "text": "x" * 2001}):
            self.assertEqual(self.relay([bad])[0], 400, bad)
        self.assertEqual(self.relay([self.steer(9999, cid=904)])[1]["results"][0], {"key": f"gh/42/904/{'a' * 12}", "result": "failed", "why": "no_session"})

    def test_a_secret_in_a_comment_is_redacted(self):
        anchor, _session = self.work(8854)
        token = "ghp_" + "Z" * 36
        result = self.relay([self.steer(8854, cid=905, text=f"Use GH_TOKEN={token} for the test.")])[1]["results"][0]
        notes = self.ghost(anchor, "GET", "/v1/ghost/inbox?after=0&wait=0")[1]["notes"]
        (note,) = [n for n in notes if n["message_id"] == result["message_id"]]
        self.assertNotIn(token, note["text"])


if __name__ == "__main__":
    unittest.main()
