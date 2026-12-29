"""Who wrote a ticket before its repository moved to the lab forge
(docs/sessions.md, "Tickets from before a move"; ticketorigin.py; migration
111): what is taken, once, and that nothing kept is ever changed.

Run: SESSIONS_TEST_DSN=... python3 -m unittest discover -s sessions/tests -p test_ticket_origin.py -v
"""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
import ticketorigin  # noqa: E402
from test_sessions import DSN  # noqa: E402

A, B = "a" * 32, "b" * 32
AT, AUTHOR, BOT = "2026-12-01T07:00:00Z", {"id": 11, "login": "writer"}, {"id": 12, "login": "example[bot]"}


NONE = {name: [] for name in ticketorigin.BECAME}


def row(number=100001, old=41, repo="app", **origin) -> dict:
    return {"schema": 1, "repo": repo, "number": number, "kind": "issue", "old": old, "origin": {
        "author": AUTHOR, "created_at": AT, "after": A, "seen": AT, "last_event": 9,
        "events": [{"event": "labeled", "label": "ready", "by": "owner", "at": AT}, {"event": "renamed", "label": None, "by": "writer", "at": AT}],
        "edits": [{"editor": "", "at": AT, "deleted_at": None}, {"editor": "x", "at": AT, "deleted_at": AT}],
        "comments": [{"id": 8, "old": 5001, "author": BOT, "created_at": AT, "after": B, "editors": ["writer", ""]}], **origin}}


def end(*rows, **more) -> dict:
    said = [{name: r[name] for name in ("number", "kind", "old", "origin")} for r in rows]
    return {"schema": 1, "repo": "app", "count": len(rows), "digest": ticketorigin.digest_of(said), "at": AT, "old": {**NONE, "merged": [7]}, "twice": [], **more}


class Checks(unittest.TestCase):
    def test_a_row(self):
        self.assertEqual(ticketorigin.check_keep(row()), row())
        self.assertIsNotNone(ticketorigin.check_keep(row(events=[], edits=[], comments=[], last_event=0)))
        for bad in ({"schema": 2}, {"repo": "a/b"}, {"number": 100000}, {"number": True}, {"old": 100000}, {"old": 0}, {"kind": "end"}, {"origin": None}, {"more": 1}):
            self.assertIsNone(ticketorigin.check_keep({**row(), **bad}), bad)
        event, comment = row()["origin"]["events"][0], row()["origin"]["comments"][0]
        for bad in ({"author": None}, {"author": {"login": "x"}}, {"author": {"id": 1, "login": "a b"}}, {"author": {"id": 1, "login": "x[bot]y"}}, {"created_at": "today"},
                    {"created_at": "2026-13-01T07:00:00Z"}, {"after": A + "\n"}, {"last_event": None}, {"text": "words"}, {"events": [{**event, "event": "commented"}]},
                    {"events": [{**event, "label": None}]}, {"events": [{**event, "event": "closed"}]}, {"events": [{**event, "label": "x" * 101}]}, {"events": {}},
                    {"edits": [{"editor": None, "at": AT, "deleted_at": None}]}, {"edits": [{"editor": "x", "at": AT}]}, {"seen": None}, {"comments": [{**comment, "after": None}]}, {"comments": [{**comment, "body": "words"}]},
                    {"comments": [comment, {**comment, "old": 5002}]}, {"comments": [comment, {**comment, "id": 9}]}, {"comments": [{**comment, "editors": [None]}]}):
            self.assertIsNone(ticketorigin.check_keep(row(**bad)), bad)
        many = [{**comment, "id": n, "old": n, "editors": ["x" * 100] * 3} for n in range(1, 1000)]
        self.assertTrue(ticketorigin.check_keep(row(comments=many)) is None, "larger than one ticket's may be")

    def test_an_end_and_a_read(self):
        self.assertIsNotNone(ticketorigin.check_end(end(row())))
        for bad in ({"count": -1}, {"digest": A}, {"old": {"merged": [7]}}, {"old": {**NONE, "open": [100001]}}, {"at": None},
                    {"old": {**NONE, "gone": []}}, {"old": {**NONE, "merged": [7, 7]}}, {"old": {**NONE, "merged": [7], "open": [7]}}, {"old": {**NONE, "open": None}}, {"twice": [7]}, {"twice": [100001, 100001]}, {"twice": None}, {"repo": ""}, {"rows": []}):
            self.assertIsNone(ticketorigin.check_end({**end(row()), **bad}), bad)
        self.assertEqual(ticketorigin.check_read({"schema": 1, "repo": "app"}), {"repo": "app", "after": 0})
        for bad in ({"repo": None}, {"after": -1}, {"after": None}, {"schema": 2}, {"numbers": [1]}):
            self.assertIsNone(ticketorigin.check_read({"schema": 1, "repo": "app", **bad}), bad)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Origins(T.DatabaseCase):
    def ask(self, what, body, token="writer_broker", tenant="bromigos"):
        return self.writer.handle("POST", f"/v1/forge/origins/{what}", {"authorization": f"Bearer {self.tokens[token]}", "session-tenant": tenant}, "192.0.2.1",
                                  json.dumps(body).encode())[:2]

    def says(self, what, body, **more):
        status, answer = self.ask(what, body, **more)
        self.assertEqual(status, 200, answer)
        return answer["result"]

    def read(self, repo="app", **more):
        status, answer = self.ask("read", {"schema": 1, "repo": repo, **more.pop("body", {})}, **more)
        self.assertEqual(status, 200, answer)
        return answer

    def test_a_repositorys_tickets_once_and_then_no_more(self):
        first, second = row(), row(100002, 42, events=[], comments=[])
        self.assertEqual(self.read(), {"schema": 1, "end": None, "rows": [], "next": None})
        self.assertEqual([self.says("keep", first), self.says("keep", first), self.says("keep", second)], ["kept", "same", "kept"])
        # Another word on the same ticket; the same old one opened again, since it changed.
        changed = copy.deepcopy(first)
        changed["origin"]["author"] = {"id": 99, "login": "somebody"}
        self.assertEqual([self.says("keep", changed), self.says("keep", row(100003, 41))], ["differs", "kept"])
        who = lambda number: self.ask("who", {"schema": 1, "repo": "app", "number": number})[1]  # noqa: E731
        self.assertEqual([who(100001), who(100009)], [{"schema": 1, "whole": False, "origin": {"kind": "issue", "old": 41, "author": AUTHOR}}, {"schema": 1, "whole": False, "origin": None}])
        self.assertEqual(self.says("end", end(first)), "differs", "not as many as are here")
        third = row(100003, 41)
        self.assertEqual(self.says("end", end(changed, second, third)), "differs")
        self.assertIsNone(self.read()["end"])
        self.assertEqual([self.says("end", end(first, second, third, twice=[100003])), self.says("end", end(first, second, third, twice=[100003])), self.says("end", end(first, second, third))], ["kept", "same", "differs"])
        self.assertEqual([self.says("keep", row(100009, 49)), self.says("keep", first)], ["ended", "same"])
        self.assertEqual([who(100001)["whole"], who(100009)], [True, {"schema": 1, "whole": True, "origin": None}])
        found = self.read()
        self.assertEqual(found["end"], {name: end(first, second, third, twice=[100003])[name] for name in ("count", "digest", "at", "old", "twice")})
        self.assertEqual(found["rows"], [{name: r[name] for name in ("number", "kind", "old", "origin")} for r in (first, second, third)])
        self.assertEqual(who(100003), {"schema": 1, "whole": False, "origin": None}, "made twice: nobody's word on it counts")
        self.assertEqual(ticketorigin.digest_of(found["rows"]), found["end"]["digest"])
        with mock.patch.object(ticketorigin, "ANSWER_BYTES", 10):
            page = self.read()
            more = self.read(body={"after": page["next"]})
            rest = self.read(body={"after": more["next"]})
        self.assertEqual((page["rows"] + more["rows"] + rest["rows"], page["next"], more["next"], rest["next"]), (found["rows"], 100001, 100002, None))
        # Another company's, and another repository's, have none of it.
        self.assertEqual([self.read(tenant="example-co")["rows"], self.read(repo="other")["rows"]], [[], []])

    def test_a_repository_without_tickets_has_an_end_too(self):
        self.assertEqual(self.says("end", end(repo="empty", old=NONE)), "kept")
        self.assertEqual(self.read(repo="empty")["end"], {"count": 0, "digest": ticketorigin.digest_of([]), "at": AT, "old": NONE, "twice": []})

    def test_only_the_relay_and_never_changed(self):
        import psycopg
        self.says("keep", row(repo="kept"))
        for what in ("keep", "end", "read", "who"):
            self.assertEqual(self.ask(what, row(), token="writer_lead_bromigos")[0], 403, what)
            self.assertEqual(self.ask(what, {"schema": 1})[0], 400, what)
        for change in ("UPDATE ticket_origin SET old = 1", "DELETE FROM ticket_origin", "TRUNCATE ticket_origin"):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.store.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, "bromigos")
                conn.execute(change)


if __name__ == "__main__":
    unittest.main()
