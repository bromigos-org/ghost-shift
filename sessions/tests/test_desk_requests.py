"""VECTOR's desk started and stopped from the app (docs/desk.md, "Start and
stop from the app"; sessions/deskrequests.py): an owner's request, signed
under its own context, kept for the broker to carry out and say how it went;
a member is told it is an owner's; one open request a company at a time; a
request nobody carried out lapses. The shape checks need no database; the
rest need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import secrets
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import deskrequests as D  # noqa: E402
import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, STRANGER  # noqa: E402

ANSWER = ("openid", "lab:read", "ghosts:answer")
KEY = "0123456789abcdef0123456789abcdef"


class Shapes(unittest.TestCase):
    def test_an_ask(self):
        self.assertIsNone(D.check_ask({"schema": 1, "key": KEY, "action": "start", "date": "2026-12-04"}))
        self.assertIsNone(D.check_ask({"schema": 1, "key": KEY, "action": "stop"}))
        for bad in ({"schema": 1, "key": KEY, "action": "restart"}, {"schema": 1, "key": "x", "action": "stop"},
                    {"schema": 1, "key": KEY, "action": "stop", "date": "2026-12-04"}, {"schema": 1, "key": KEY, "action": "start", "date": "soon"},
                    {"schema": 1, "key": KEY, "action": "start", "meet": "https://meet.example.test"}, {"key": KEY, "action": "start"}):
            self.assertIsNotNone(D.check_ask(bad), bad)

    def test_a_sign_in_start(self):
        """`bromigos desk sign-in`: a start with no call, for the seat's sign-in."""
        self.assertIsNone(D.check_ask({"schema": 1, "key": KEY, "action": "start", "mode": "sign_in"}))
        self.assertIsNone(D.check_ask({"schema": 1, "key": KEY, "action": "start", "mode": "call", "date": "2026-12-04"}))
        for bad in ({"schema": 1, "key": KEY, "action": "stop", "mode": "sign_in"}, {"schema": 1, "key": KEY, "action": "start", "mode": "seat"},
                    {"schema": 1, "key": KEY, "action": "start", "mode": "sign_in", "date": "2026-12-04"},
                    {"schema": 1, "key": KEY, "action": "start", "mode": 1}):
            self.assertIsNotNone(D.check_ask(bad), bad)

    def test_its_own_signing_context(self):
        others = {S.RESOLUTION_DOMAIN, S.ORDER_DOMAIN, S.DESK_GRANT_DOMAIN}
        self.assertNotIn(D.DESK_REQUEST_DOMAIN, others)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class DeskRequests(T.DatabaseCase):
    def ask(self, action, sub=None, key=None, scp=ANSWER, **extra):
        key = key or self.key
        token = KEYS.token(sub=sub, scp=scp) if sub else KEYS.token(scp=scp)
        return self.reader.handle("POST", "/v1/t/bromigos/desk/requests", {"authorization": f"Bearer {token}"}, "192.0.2.4",
                                  json.dumps({"schema": 1, "key": key, "action": action, **extra}).encode())[:2]

    def read(self, request_id, sub=None):
        token = KEYS.token(sub=sub) if sub else KEYS.token()
        return self.reader.handle("GET", f"/v1/t/bromigos/desk/requests/{request_id}", {"authorization": f"Bearer {token}"}, "192.0.2.4", b"")[:2]

    def broker(self, method, path, body=None):
        return self.writer.handle(method, path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}, "192.0.2.1",
                                  json.dumps(body).encode() if body is not None else b"")[:2]

    def keys(self):
        return self.reader.handle("GET", "/v1/keys", {}, "192.0.2.9")[1]["resolution"]

    def setUp(self):
        super().setUp()
        # each test starts with no open request (the database is shared by the class)
        tenant = self.config.tenants["bromigos"]
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, tenant.id)
            conn.execute("UPDATE desk_request SET state = 'refused', line = 'cleared' WHERE tenant_id = %s AND state IN ('queued', 'carried')",
                         (tenant.id,))
        self.key = secrets.token_hex(16)

    def test_an_owners_start_is_signed_kept_and_carried_by_the_broker(self):
        status, asked = self.ask("start", date="2026-12-04")
        self.assertEqual((status, asked["status"], asked["state"]), (202, "queued", "queued"), asked)
        record = asked["record"]
        self.assertEqual((record["action"], record["tenant"], record["given_by"], record["role"], record["date"]),
                         ("start", "bromigos", OWNER, "owner", "2026-12-04"))
        # signed under its own context: it checks as a desk request, never as an order or a resolution
        self.assertTrue(S.verify_resolution(record, asked["sig"], self.keys(), domain=D.DESK_REQUEST_DOMAIN))
        self.assertFalse(S.verify_resolution(record, asked["sig"], self.keys(), domain=S.ORDER_DOMAIN))
        self.assertFalse(S.verify_resolution(record, asked["sig"], self.keys()))
        # the same key again is the same request
        again = self.ask("start", date="2026-12-04")[1]
        self.assertEqual((again["status"], again["request_id"]), ("duplicate", asked["request_id"]))
        # one open request a company at a time
        status, busy = self.ask("stop", key=secrets.token_hex(16))
        self.assertEqual((status, busy["error"]["code"]), (409, "desk_request_pending"), busy)
        # the broker lists it, carries it out and says so
        status, pending = self.broker("GET", "/v1/desk/requests")
        self.assertEqual(status, 200, pending)
        (one,) = pending["requests"]
        self.assertEqual((one["request_id"], one["action"], one["date"], one["sig"]), (asked["request_id"], "start", "2026-12-04", asked["sig"]))
        rid = one["request_id"]
        self.assertEqual(self.broker("POST", f"/v1/desk/requests/{rid}/state", {"state": "carried", "line": "Its run is queued."})[0], 200)
        self.assertEqual(self.broker("GET", "/v1/desk/requests")[1]["requests"], [], "carried: no longer pending")
        self.assertEqual(self.broker("POST", f"/v1/desk/requests/{rid}/state", {"state": "done", "line": "The desk is up."})[0], 200)
        self.assertEqual(self.broker("POST", f"/v1/desk/requests/{rid}/state", {"state": "refused", "line": "late"})[0], 409, "done is done")
        self.assertEqual(self.broker("POST", f"/v1/desk/requests/{rid}/state", {"state": "done", "line": ""})[0], 400)
        # the owner, and a member, read where it stands
        status, seen = self.read(rid, sub=MEMBER)
        self.assertEqual((status, seen["state"], seen["line"]), (200, "done", "The desk is up."), seen)
        self.assertEqual(self.read(rid, sub=STRANGER)[0], 404)
        # now a stop may be asked
        self.assertEqual(self.ask("stop", key=secrets.token_hex(16))[0], 202)

    def test_a_sign_in_start_carries_its_mode_in_the_signed_record(self):
        status, asked = self.ask("start", mode="sign_in")
        self.assertEqual((status, asked["state"], asked["record"]["mode"]), (202, "queued", "sign_in"), asked)
        self.assertIn("for its seat's sign-in", asked["say"])
        self.assertNotIn("date", asked["record"])
        self.assertTrue(S.verify_resolution(asked["record"], asked["sig"], self.keys(), domain=D.DESK_REQUEST_DOMAIN))
        # the same key for a call's start is another request
        self.assertEqual(self.ask("start")[0], 409)
        (one,) = self.broker("GET", "/v1/desk/requests")[1]["requests"]
        self.assertEqual(one["record"]["mode"], "sign_in")
        # a call's start has no mode in its record, as before
        self.broker("POST", f"/v1/desk/requests/{one['request_id']}/state", {"state": "refused", "line": "test"})
        status, call = self.ask("start", key=secrets.token_hex(16))
        self.assertEqual((status, "mode" in call["record"]), (202, False), call)

    def test_the_same_owner_asking_again_follows_their_open_request(self):
        """2026-12-10: `bromigos desk sign-in` stopped with Ctrl-C and run again
        a minute later was refused, "another start or stop is being carried
        out", by its own first start. The same owner's same ask now gets that
        open request back to follow; anything else still meets the lock, told
        when it lapses by itself."""
        status, first = self.ask("start", mode="sign_in")
        self.assertEqual(status, 202)
        status, again = self.ask("start", key=secrets.token_hex(16), mode="sign_in")
        self.assertEqual((status, again["status"], again["request_id"], again["state"]), (202, "open", first["request_id"], "queued"), again)
        self.assertEqual(len(self.broker("GET", "/v1/desk/requests")[1]["requests"]), 1, "one request, not two")
        # carried by the broker: still the same one to follow
        self.broker("POST", f"/v1/desk/requests/{first['request_id']}/state", {"state": "carried", "line": "Asked GitHub."})
        status, again = self.ask("start", key=secrets.token_hex(16), mode="sign_in")
        self.assertEqual((status, again["request_id"], again["state"], again["line"]), (202, first["request_id"], "carried", "Asked GitHub."))
        # another action, mode or date: the lock, with when it lapses
        given = datetime.strptime(first["at"], "%Y-%m-%dT%H:%M:%SZ")
        for action, extra, sub in (("stop", {}, None), ("start", {}, None), ("start", {"date": "2026-12-04"}, None)):
            status, busy = self.ask(action, key=secrets.token_hex(16), sub=sub, **extra)
            self.assertEqual((status, busy["error"]["code"]), (409, "desk_request_pending"), (action, extra))
            self.assertEqual(busy["until"], (given + timedelta(seconds=D.LIVE_SECONDS)).strftime("%Y-%m-%dT%H:%M:%SZ"))
        # refused by the broker (its run failed): the lock is gone and a new ask is a new request
        self.broker("POST", f"/v1/desk/requests/{first['request_id']}/state", {"state": "refused", "line": "its run failed"})
        status, fresh = self.ask("start", key=secrets.token_hex(16), mode="sign_in")
        self.assertEqual((status, fresh["status"]), (202, "queued"))
        self.assertNotEqual(fresh["request_id"], first["request_id"])

    def test_a_member_is_told_it_is_an_owners_and_others_get_nothing(self):
        status, refused = self.ask("start", sub=MEMBER)
        self.assertEqual((status, refused["error"]["code"]), (403, "owners_only"), refused)
        self.assertIn("Only an owner", refused["say"])
        self.assertEqual(self.ask("start", sub=STRANGER)[0], 404)
        # a sign-in without ghosts:answer (a personal access token) asks nothing
        self.assertEqual(self.ask("start", scp=("openid", "lab:read"))[0], 403)
        self.assertEqual(self.broker("GET", "/v1/desk/requests")[1]["requests"], [])

    def test_a_request_nobody_carried_out_lapses(self):
        status, asked = self.ask("start")
        self.assertEqual(status, 202)
        tenant = self.config.tenants["bromigos"]
        old = datetime.now(timezone.utc) - timedelta(seconds=D.LIVE_SECONDS + 5)
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, tenant.id)
            conn.execute("UPDATE desk_request SET given_at = %s WHERE tenant_id = %s", (old, tenant.id))
        self.assertEqual(self.broker("GET", "/v1/desk/requests")[1]["requests"], [], "a lapsed request is never carried out")
        seen = self.read(asked["request_id"])[1]
        self.assertEqual(seen["state"], "refused")
        self.assertEqual(self.ask("stop", key=secrets.token_hex(16))[0], 202, "a lapsed request holds nothing up")

    def test_only_the_relay_reads_and_answers(self):
        self.ask("start")
        relays = {w.token_file.rsplit("/", 1)[-1] for w in self.config.writers if w.profile == "relay"}
        for name in self.tokens:
            if name in relays or not name.startswith("writer_"):
                continue
            status = self.writer.handle("GET", "/v1/desk/requests", {"authorization": f"Bearer {self.tokens[name]}", "session-tenant": "bromigos"},
                                        "192.0.2.1", b"")[0]
            self.assertEqual(status, 403, name)


if __name__ == "__main__":
    unittest.main()
