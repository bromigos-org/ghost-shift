"""Who edited what on the lab forge (docs/sessions.md; forgetexts.py;
migration 112): what is kept, in which order it is read, and that nothing
kept is ever changed.

Run: SESSIONS_TEST_DSN=... python3 -m unittest discover -s sessions/tests -p test_forge_texts.py -v
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import forgetexts  # noqa: E402
import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN  # noqa: E402

A, B, C = (letter * 32 for letter in "abc")
WHO = {"id": 4, "login": "writer"}


def row(n, before=None, after=A, **more) -> dict:
    return {"schema": 1, "repo": "app", "number": 100007, "comment": 0, "at": "2026-12-22T07:00:00Z", "editor": WHO, "before": before, "after": after,
            "delivery": f"forge-{n:032x}", **more}


def told(n, text, before=None, **more) -> dict:
    """One the broker sends with its words."""
    return row(n, before, hashlib.sha256(text.encode()).hexdigest()[:32], text=text, **more)


class Checks(unittest.TestCase):
    def test_the_words_are_of_that_digest_and_a_tickets_own(self):
        self.assertEqual(forgetexts.check_keep(told(1, "first\r\n\u00e9"))["text"], "first\r\n\u00e9")
        for bad in ({"text": "other"}, {"text": None}, {"comment": 9}, told(1, "x" * (forgetexts.MOST_TEXT + 1)), told(1, "a\0b")):
            self.assertIsNone(forgetexts.check_keep({**told(1, "first"), **bad}), str(bad)[:60])
        good = {"schema": 1, "repo": "app", "number": 7, "digest": A}
        self.assertEqual(forgetexts.check_words(good), {"repo": "app", "number": 7, "digest": A})
        for bad in ({"digest": "x"}, {"number": 0}, {"comment": 1}, {"schema": 2}):
            self.assertIsNone(forgetexts.check_words({**good, **bad}), bad)

    def test_a_row(self):
        self.assertEqual(forgetexts.check_keep(row(1))["at"], datetime(2026, 12, 22, 7, tzinfo=timezone.utc))
        ahead = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for bad in ({"schema": 2}, {"repo": "a/b"}, {"number": 0}, {"number": True}, {"comment": None}, {"editor": None}, {"editor": {"login": "x"}},
                    {"editor": {"id": 0, "login": "x"}}, {"editor": {"id": 1, "login": "a b"}}, {"before": "x"}, {"after": None}, {"after": A + "\n"},
                    {"delivery": None}, {"at": "today"}, {"at": "2026-13-22T07:00:00Z"}, {"at": ahead}, {"more": 1}):
            self.assertIsNone(forgetexts.check_keep({**row(1), **bad}), bad)

    def test_a_read_and_an_unseen(self):
        self.assertEqual(forgetexts.check_read({"schema": 1, "repo": "app", "numbers": [2, 1, 2]}), {"repo": "app", "numbers": [1, 2], "after": 0})
        for bad in ({"numbers": []}, {"numbers": list(range(1, 52))}, {"numbers": ["1"]}, {"repo": ""}, {"schema": None}, {"since": 1}, {"after": -1}):
            self.assertIsNone(forgetexts.check_read({"schema": 1, "repo": "app", "numbers": [1], **bad}), bad)
        good = {"schema": 1, "repo": "app", "number": 1, "comment": 0, "now": A}
        self.assertEqual(forgetexts.check_unseen(good), good)
        for bad in ({"now": None}, {"comment": -1}, {"at": "2020-01-01T00:00:00Z"}):
            self.assertIsNone(forgetexts.check_unseen({**good, **bad}), bad)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ForgeTexts(T.DatabaseCase):
    def ask(self, path, body, token="writer_broker", tenant="bromigos"):
        return self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": tenant}, "192.0.2.1", json.dumps(body).encode())[:2]

    def keep(self, body, **more):
        return self.ask("/v1/forge/text", body, **more)

    def texts(self, *numbers, **more):
        status, answer = self.ask("/v1/forge/texts", {"schema": 1, "repo": "app", "numbers": list(numbers)}, **more)
        self.assertEqual(status, 200, answer)
        return answer["texts"]

    def unseen(self, number, now, comment=0):
        return self.ask("/v1/forge/texts/unseen", {"schema": 1, "repo": "app", "number": number, "comment": comment, "now": now})

    def test_kept_once_and_read_in_order(self):
        self.assertEqual(self.keep(row(1)), (200, {"schema": 1, "result": "kept"}))
        self.assertEqual(self.keep(row(2, A, B, at="2026-12-22T06:59:00Z")), (200, {"schema": 1, "result": "kept"}))
        self.assertEqual(self.keep(row(1)), (200, {"schema": 1, "result": "same"}))
        self.keep(row(3, comment=9))
        self.keep(row(4, number=100008))
        self.assertEqual(self.texts(100007), [
            {"number": 100007, "comment": None, "at": "2026-12-22T07:00:00Z", "editor": WHO, "before": None, "after": A},
            {"number": 100007, "comment": None, "at": "2026-12-22T06:59:00Z", "editor": WHO, "before": A, "after": B},
            {"number": 100007, "comment": 9, "at": "2026-12-22T07:00:00Z", "editor": WHO, "before": None, "after": A}])
        self.assertEqual([t["number"] for t in self.texts(100008, 100009)], [100008])
        with mock.patch.object(forgetexts, "PAGE", 2):
            ask = {"schema": 1, "repo": "app", "numbers": [100007]}
            first = self.ask("/v1/forge/texts", ask)[1]
            last = self.ask("/v1/forge/texts", {**ask, "after": first["next"]})[1]
        self.assertEqual((first["texts"] + last["texts"], last["next"]), (self.texts(100007), None))

    def test_a_text_nobody_saw_changed(self):
        self.keep(row(11, number=100011))
        before = datetime.now(timezone.utc).replace(microsecond=0)
        self.assertEqual(self.unseen(100011, B)[1]["result"], "kept")
        self.assertEqual(self.unseen(100011, B)[1]["result"], "same", "the first time stands")
        gap = self.texts(100011)[-1]
        self.assertEqual({k: v for k, v in gap.items() if k != "at"}, {"number": 100011, "comment": None, "editor": None, "before": None, "after": B})
        self.assertGreater(gap["at"], before.strftime("%Y-%m-%dT%H:%M:%SZ"), "never in the second it was found in")
        self.keep(row(12, B, C, number=100011))
        self.assertEqual([self.unseen(100011, B)[1]["result"], self.unseen(100011, B, comment=5)[1]["result"]], ["kept", "kept"])

    def words(self, number, digest, **more):
        status, answer = self.ask("/v1/forge/texts/words", {"schema": 1, "repo": "app", "number": number, "digest": digest}, **more)
        self.assertEqual(status, 200, answer)
        return answer["text"]

    def test_how_a_ticket_read_by_each_digest(self):
        one, two = told(41, "do this", number=100041), told(42, "do that", number=100041, at="2026-12-22T07:01:00Z")
        for body in (one, two, told(43, "do this", one["after"], number=100041, at="2026-12-22T07:02:00Z"), row(44, number=100041)):
            self.assertEqual(self.keep(body)[0], 200)
        self.assertEqual([self.words(100041, digest) for digest in (one["after"], two["after"], A)], ["do this", "do that", None], "a later text is never given for another")
        self.assertIsNone(self.words(100041, one["after"], tenant="example-co"))
        with mock.patch.object(forgetexts, "KEPT", 1):
            self.keep(told(45, "newest", number=100041, at="2026-12-22T07:03:00Z"))
        self.assertEqual([self.words(100041, digest) for digest in (one["after"], two["after"])], [None, None])
        with self.store.pool.connection() as conn, conn.transaction():
            tenant = self.config.tenants["bromigos"].id
            S.as_tenant(conn, tenant)
            forgetexts.expire(conn, tenant, datetime(2026, 12, 23, tzinfo=timezone.utc))
        self.assertIsNone(self.words(100041, told(45, "newest")["after"]), "and none past the company's days for such words")

    def test_a_ticket_that_is_no_longer_open_leaves_no_words(self):
        for n, number in enumerate((100051, 100052, 100053)):
            self.keep(told(51 + n, "words", number=number))
        self.keep(told(55, "words", repo="web", number=100051))
        self.keep(told(56, "words", number=100054, at="2026-12-22T09:00:00Z"))
        ask = {"schema": 1, "repo": "app", "open": [100052], "before": "2026-12-22T08:00:00Z"}
        forget = lambda **more: self.ask("/v1/forge/texts/forget", {**ask, **more})[1]  # noqa: E731
        self.assertEqual(self.ask("/v1/forge/texts/forget", ask, tenant="example-co")[1]["count"], 0, "another company's stay")
        self.assertIn("web", forget(repo=None)["repos"])
        self.assertGreaterEqual(forget()["count"], 2)
        digest = told(51, "words")["after"]
        self.assertEqual([self.words(n, digest) for n in (100051, 100052, 100053, 100054)], [None, "words", None, "words"], "kept: the open one, and one told of since")
        self.assertEqual(forget(repo="web", open=[])["repos"], ["app"])
        self.assertEqual(len(self.texts(100051)), 1, "who changed it stays, which has no words")
        for off in ({"before": "now"}, {"open": ["1"]}, {"repo": 5}, {"more": 1}):
            self.assertEqual(self.ask("/v1/forge/texts/forget", {**ask, **off})[0], 400, off)

    def test_each_companys_own_and_only_the_relay(self):
        self.keep(row(21, number=100021))
        self.assertEqual(self.texts(100021, tenant="example-co"), [])
        for path in ("/v1/forge/text", "/v1/forge/texts", "/v1/forge/texts/words", "/v1/forge/texts/forget", "/v1/forge/texts/unseen"):
            self.assertEqual(self.ask(path, row(22), token="writer_lead_bromigos")[0], 403, path)
            self.assertEqual(self.ask(path, {"schema": 1})[0], 400, path)

    def test_what_is_kept_is_never_changed(self):
        import psycopg
        self.keep(row(31, number=100031))
        for change in ("UPDATE forge_text SET after = before", "DELETE FROM forge_text", "TRUNCATE forge_text"):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.store.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, "bromigos")
                conn.execute(change)


if __name__ == "__main__":
    unittest.main()
