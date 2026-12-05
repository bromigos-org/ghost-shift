"""A key or token pasted into a channel or chat message (EXAMPLE-915): it is
never kept, and the person who pasted it is told to rotate it, in the
answer and on a notice card. The values below are built at run time, never
written whole, so this file holds nothing credential-shaped. The database
tests need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_sessions as T  # noqa: E402
from test_sessions import KEYS, MEMBER, OWNER, fleet_event  # noqa: E402

SEND = ("openid", "lab:read", "ghosts:send", "ghosts:answer")
READ = ("openid", "lab:read")


def github_token() -> str:
    return "gh" + "p_" + "Ab3" * 12


def aws_key() -> str:
    return "AK" + "IA" + "Q7" * 8


def password_line() -> str:
    return "pass" + "word: " + "hunter2-" * 2


class Shapes(unittest.TestCase):
    def test_each_shape_is_named_once_and_nothing_for_plain_words(self):
        found = S.secrets_in(f"mine is {github_token()} and {github_token()}, also {aws_key()}")
        self.assertEqual(len(found), 2, found)
        self.assertIn("GitHub", found[0])
        self.assertIn("AWS", found[1])
        self.assertEqual(len(S.secrets_in(password_line())), 1)
        self.assertEqual(S.secrets_in("Can we ship the symbols with the release? token budget is fine"), [])
        self.assertEqual(S.secrets_in(None), [])

    def test_what_the_poster_is_told(self):
        words = S.rotate_words(S.secrets_in(github_token()))
        self.assertIn("GitHub", words)
        self.assertIn("rotate", words)
        self.assertNotIn(github_token(), words)
        self.assertLessEqual(len(S.rotate_words(S.secrets_in(f"{github_token()} {aws_key()} {password_line()}"))), 300)


class PastesTest(T.DatabaseCase):
    def call(self, method, path, body=None, sub=OWNER, scp=SEND):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def message(self, text, target=None, sub=OWNER):
        body = {"schema": 1, "key": os.urandom(16).hex(), "text": text, "device": {"id": "d1", "surface": "desktop"}}
        if target is not None:
            body["target"] = target
        return self.call("POST", "/v1/t/bromigos/direction", body, sub=sub)

    def notices(self, sub):
        status, page = self.call("GET", "/v1/me/notices?after=0", sub=sub, scp=READ)
        self.assertEqual(status, 200, page)
        return [n for n in page["notices"] if n["collapse_key"].startswith("secret-pasted:")]

    def kept_words(self, table, column, row_id):
        bromigos = self.config.tenants["bromigos"]
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, bromigos.id)
            return conn.execute(f"SELECT {column} FROM {table} WHERE tenant_id = %s AND id = %s", (bromigos.id, row_id)).fetchone()[0]

    def test_a_channel_message_with_a_key_is_scrubbed_and_the_poster_told(self):
        before = len(self.notices(MEMBER))
        status, sent = self.message(f"Here is the deploy key {github_token()} for the release", {"kind": "company"}, sub=MEMBER)
        self.assertEqual((status, sent["status"]), (202, "queued"), sent)
        self.assertTrue(sent["screened"] and "GitHub" in sent["screened"][0], sent)
        self.assertIn("rotate", sent["say"])
        # Not kept: neither in the row nor in what the channel reads back.
        kept = self.kept_words("direction", "text", sent["direction_id"])
        self.assertNotIn(github_token(), kept)
        self.assertIn("for the release", kept, "the rest of the words stay")
        status, read = self.call("GET", "/v1/t/bromigos/directions?company=general", sub=MEMBER, scp=READ)
        self.assertEqual(status, 200, read)
        self.assertNotIn(github_token(), json.dumps(read))
        # The poster, and only the poster, gets a card telling them to rotate it, opening the channel.
        told = self.notices(MEMBER)
        self.assertEqual(len(told), before + 1, told)
        self.assertIn("rotate", told[-1]["because"])
        self.assertNotIn(github_token(), told[-1]["because"])
        self.assertTrue(told[-1]["open"].startswith("/c/bromigos/s/ses_"), told[-1])
        self.assertFalse([n for n in self.notices(OWNER) if n["collapse_key"] == told[-1]["collapse_key"]], "nobody else is told")

    def test_the_owners_direction_bar_too(self):
        before = len(self.notices(OWNER))
        status, sent = self.message(f"use {aws_key()} for the bucket")
        self.assertEqual(status, 202, sent)
        self.assertTrue(sent["screened"] and "AWS" in sent["screened"][0], sent)
        self.assertNotIn(aws_key(), self.kept_words("direction", "text", sent["direction_id"]))
        self.assertEqual(len(self.notices(OWNER)), before + 1)

    def test_plain_words_tell_nothing(self):
        before = len(self.notices(OWNER))
        status, sent = self.message("Can we ship the symbols with the release?", {"kind": "company"})
        self.assertEqual(status, 202, sent)
        self.assertNotIn("screened", sent)
        self.assertNotIn("say", sent)
        self.assertEqual(len(self.notices(OWNER)), before)

    def test_the_same_message_again_is_told_once(self):
        body = {"schema": 1, "key": os.urandom(16).hex(), "text": f"key {github_token()}", "target": {"kind": "company"},
                "device": {"id": "d1", "surface": "desktop"}}
        before = len(self.notices(OWNER))
        self.assertEqual(self.call("POST", "/v1/t/bromigos/direction", body)[0], 202)
        status, again = self.call("POST", "/v1/t/bromigos/direction", body)
        self.assertEqual((status, again["status"]), (202, "duplicate"), again)
        self.assertEqual(len(self.notices(OWNER)), before + 1)

    def test_a_note_to_a_session_with_a_key_is_scrubbed_and_the_poster_told(self):
        status, answer = self.post([fleet_event(key="9400/1", anchor="github:42#9400")])
        self.assertEqual(status, 200, answer)
        session = answer["receipts"][0]["session_id"]
        before = len(self.notices(OWNER))
        status, sent = self.call("POST", f"/v1/t/bromigos/sessions/{session}/messages",
                                 {"schema": 1, "key": os.urandom(16).hex(), "kind": "note", "text": f"try with {password_line()} please"})
        self.assertEqual(status, 200, sent)
        self.assertEqual(len(sent["screened"]), 1, sent)
        self.assertIn("rotate", sent["say"])
        self.assertNotIn("hunter2", self.kept_words("message", "text", sent["message_id"]))
        told = self.notices(OWNER)
        self.assertEqual(len(told), before + 1, told)
        self.assertEqual(told[-1]["open"], f"/c/bromigos/s/{session}")
        # Plain words: nothing said, no card.
        status, plain = self.call("POST", f"/v1/t/bromigos/sessions/{session}/messages",
                                  {"schema": 1, "key": os.urandom(16).hex(), "kind": "note", "text": "the build is green"})
        self.assertEqual(status, 200, plain)
        self.assertNotIn("screened", plain)
        self.assertEqual(len(self.notices(OWNER)), before + 1)


if __name__ == "__main__":
    unittest.main()
