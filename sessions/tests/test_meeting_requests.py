"""A founder's new meeting from the app (docs/google.md, "A new meeting from the
app"; sessions/meetingrequests.py): an owner, signed in themselves, asks for a
meeting on a Google account they connected for the company; the ask is kept
once, signed under its own context, carried out by the broker, and a meeting
made is one event on the company's calendar session. The shape checks need no
database; the rest need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import ast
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
import meetingrequests as M  # noqa: E402
import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, STRANGER  # noqa: E402

ANSWER = ("openid", "lab:read", "ghosts:answer")
NOW = datetime(2026, 12, 7, 18, 0, tzinfo=timezone.utc)
KEY = "0123456789abcdef0123456789abcdef"
MINE, SHARED, SEAT, THEIRS = "one@bromigos.example", "office@bromigos.example", "vector@bromigos.example", "two@bromigos.example"


def meeting(**more):
    return {"schema": 1, "key": KEY, "kind": "meeting", "account": MINE, "title": "Plan the week", "start": "2026-12-08T10:00:00-08:00", "minutes": 30,
            "guests": [], **more}


def lab(**more):
    return {"accounts": [{"connection": "google", "address": SHARED, "marked": True}, {"connection": "google.one", "address": MINE, "marked": True},
                         {"connection": "google.vector", "address": SEAT, "marked": True}, {"connection": "google.two", "address": THEIRS, "marked": True}],
            "act": True, "outside": False, "seat": SEAT, "time_zone": "America/Los_Angeles", "own_domains": ["bromigos.example"], "own_addresses": [],
            "people": [{"name": "Two", "address": THEIRS}], **more}


MADE = {"url": "https://www.google.com/calendar/event?eid=abc", "meet": "https://meet.google.com/abc-defg-hij", "people": 2, "seat": True, "guests_waiting": 0}


class Shapes(unittest.TestCase):
    def test_a_meeting(self):
        self.assertIsNone(M.check_ask(meeting(), NOW))
        self.assertIsNone(M.check_ask(meeting(guests=[THEIRS, "someone@elsewhere.example"], minutes=480), NOW))
        for field, bad in (("title", ""), ("title", " Plan"), ("title", "a\nb"), ("title", "x" * 201), ("title", 1), ("start", "2026-12-08T10:00:00"), ("start", "2026-12-07T10:00:00Z"),
                           ("start", "2029-01-01T10:00:00Z"), ("start", "2026-13-08T10:00:00Z"), ("minutes", 5), ("minutes", 481), ("minutes", True), ("minutes", "30"),
                           ("guests", ["Two <two@bromigos.example>"]), ("guests", [THEIRS] * 21), ("guests", THEIRS), ("account", "Me"), ("key", "x"), ("schema", 2),
                           ("schema", True), ("kind", "event")):
            self.assertEqual(M.check_ask(meeting(**{field: bad}), NOW), field, (field, bad))
        for extra in ("notify", "description", "calendar", "given_by", "connection", "day"):
            self.assertEqual(M.check_ask(meeting(**{extra: "x"}), NOW), "fields", extra)

    def test_free_times(self):
        ask = {"schema": 1, "key": KEY, "kind": "times", "account": MINE, "day": "2026-12-08", "days": 1, "minutes": 30}
        self.assertIsNone(M.check_ask(ask, NOW))
        for field, bad in (("day", "2026-02-30"), ("day", "soon"), ("days", 15), ("days", 0), ("minutes", 300)):
            self.assertEqual(M.check_ask({**ask, field: bad}, NOW), field)
        self.assertEqual(M.check_ask({**ask, "title": "x"}, NOW), "fields")

    def test_what_a_broker_says(self):
        self.assertTrue(M.check_lab(lab()))
        for bad in ({"seat": None}, {"act": 1}, {"accounts": [{"connection": "github", "address": MINE, "marked": True}]}, {"time_zone": ""},
                    {"accounts": [{"connection": "google", "address": MINE, "marked": True, "token": "x"}]}, {"people": [{"name": "", "address": MINE}]}):
            self.assertFalse(M.check_lab(lab(**bad)), bad)
        self.assertFalse(M.check_lab({**lab(), "more": 1}))

    def test_its_own_signing_context(self):
        self.assertNotIn(M.MEETING_REQUEST_DOMAIN, {S.RESOLUTION_DOMAIN, S.ORDER_DOMAIN, S.DESK_GRANT_DOMAIN, D.DESK_REQUEST_DOMAIN})

    def test_every_query_is_written_out_whole(self):
        """control#4430: an `execute` gets a literal, or a module name bound to one."""
        with open(M.__file__, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        plain = {t.id for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str) for t in n.targets}
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "execute"]
        self.assertGreater(len(calls), 8)
        for call in calls:
            first = call.args[0]
            self.assertTrue((isinstance(first, ast.Constant) and isinstance(first.value, str)) or (isinstance(first, ast.Name) and first.id in plain), ast.dump(first)[:80])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Meetings(T.DatabaseCase):
    minute = 0          # the class shares one database: each connect is later than the ones before it

    def setUp(self):
        super().setUp()
        self.tenant = self.config.tenants["bromigos"]
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("DELETE FROM meeting_request WHERE tenant_id = %s", (self.tenant.id,))
        for connection, address, who in (("google", SHARED, OWNER), ("google.one", MINE, OWNER), ("google.vector", SEAT, OWNER), ("google.two", THEIRS, MEMBER)):
            self.connected(connection, address, who)
        self.start = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0)

    # ---- the doors

    def connected(self, connection, address, who, action="connected"):
        """The connections receiver's own event, as connect.py writes it."""
        Meetings.minute += 1
        event = {"type": "connection.changed", "session": {"anchor": "connections:lab", "kind": "connections", "title": "Connections"},
                 "occurred_at": (datetime.now(timezone.utc) - timedelta(days=1) + timedelta(minutes=self.minute)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "actor": {"kind": "person", "id": who}, "source": {"adapter": "connect", "key": f"connect/{connection}/{secrets.token_hex(16)}"}, "class": "index",
                 "payload": {"connection": connection, "action": action, "as_whom": address if action == "connected" else None, "words": "test", "surface": "desktop"}}
        answer = self.writer.handle("POST", "/v1/append", {"authorization": f"Bearer {self.tokens['writer_connect']}", "session-tenant": "bromigos"}, "192.0.2.1",
                                    json.dumps({"schema": 1, "events": [event]}).encode())
        self.assertEqual((answer[0], answer[1]["receipts"][0]["status"]), (200, "appended"), answer)

    def person(self, method, path, body=None, sub=None, scp=ANSWER, **claims):
        token = KEYS.token(**({"sub": sub} if sub else {}), scp=scp, **claims)
        return self.reader.handle(method, "/v1/t/bromigos/calendar/" + path, {"authorization": f"Bearer {token}"}, "192.0.2.4",
                                  json.dumps(body).encode() if body is not None else b"")[:2]

    def ask(self, sub=None, key=None, **more):
        body = {**meeting(start=self.start.isoformat()), "key": key or secrets.token_hex(16), **more}
        return self.person("POST", "requests", body, sub=sub)

    def broker(self, path, body, tenant="bromigos"):
        return self.writer.handle("POST", "/v1/calendar/requests/" + path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": tenant},
                                  "192.0.2.1", json.dumps(body).encode())[:2]

    def take(self, **more):
        status, answer = self.broker("take", {"schema": 1, "lab": lab(**more)})
        self.assertEqual(status, 200, answer)
        return answer["requests"]

    def said(self, rid, state, result=None, line="It's on your calendar."):
        return self.broker(f"{rid}/state", {"schema": 1, "state": state, "line": line, **({"result": result} if result is not None else {})})

    def heard(self, seconds_ago):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("UPDATE meeting_lab SET heard_at = %s WHERE tenant_id = %s", (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago), self.tenant.id))

    def age(self, rid, seconds):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("UPDATE meeting_request SET given_at = given_at - make_interval(secs => %s) WHERE tenant_id = %s AND id = %s", (seconds, self.tenant.id, rid))

    def made_events(self):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            return conn.execute("SELECT e.payload, e.actor, s.anchor FROM event e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
                                "WHERE e.tenant_id = %s AND e.type = 'meeting.made' ORDER BY e.tenant_seq", (self.tenant.id,)).fetchall()

    # ---- what the sheet may offer

    def test_the_sheet_offers_nothing_the_lab_cannot_do(self):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("UPDATE meeting_lab SET heard_at = '2026-01-01T00:00:00Z' WHERE tenant_id = %s", (self.tenant.id,))
        status, seen = self.person("GET", "new")
        self.assertEqual((status, seen["can"]), (200, False), seen)
        self.assertIn(seen["why"], ("no_lab", "lab_quiet"))
        self.assertEqual(self.ask()[0], 409, "and an ask is not kept for later")
        self.take()
        status, seen = self.person("GET", "new")
        self.assertEqual((status, seen["can"], seen["accounts"]), (200, True, [MINE, SHARED]), seen)
        self.assertEqual((seen["seat"], seen["outside"], seen["time_zone"]), (True, False, "America/Los_Angeles"))
        self.assertEqual(seen["people"], [{"name": "Two", "address": THEIRS}])
        self.assertNotIn(SEAT, json.dumps(seen), "VECTOR's seat is nobody's own account, and no guest to pick")
        for more, why in (({"act": False}, "act_off"), ({"accounts": []}, "not_connected"),
                          ({"accounts": [{"connection": "google.one", "address": MINE, "marked": False}]}, "not_marked")):
            self.take(**more)
            seen = self.person("GET", "new")[1]
            self.assertEqual((seen["can"], seen["why"], bool(seen["say"]), "accounts" in seen), (False, why, True, False), seen)
            self.assertIn(self.ask()[0], (403, 409))
        self.take()
        self.heard(M.LAB_QUIET_SECONDS + 5)
        self.assertEqual(self.person("GET", "new")[1]["why"], "lab_quiet")

    def test_only_an_owner_in_person_and_only_their_own_account(self):
        self.take()
        status, seen = self.person("GET", "new", sub=MEMBER)
        self.assertEqual((status, seen["can"], seen["why"]), (200, False, "owners_only"))
        self.assertEqual(self.ask(sub=MEMBER, account=THEIRS)[0], 403, "a member, even with an account they connected")
        self.assertEqual(self.ask(sub=STRANGER)[0], 404)
        for account in (THEIRS, SEAT, "nobody@bromigos.example"):
            status, answer = self.ask(account=account)
            self.assertEqual((status, answer["error"]["code"]), (403, "not_your_account"), account)
        # a script's token, and a sign-in without the right to answer
        self.assertEqual(self.person("POST", "requests", meeting(start=self.start.isoformat()), token_type="pat")[0], 403)
        self.assertEqual(self.person("GET", "new", token_type="pat")[0], 403)
        self.assertIn(self.person("POST", "requests", meeting(start=self.start.isoformat()), scp=("openid", "lab:read"))[0], (403, 404))
        self.assertEqual(self.take(), [], "nothing of it was kept")

    def test_an_account_is_theirs_only_while_the_connection_is(self):
        # another founder signed the same connection in again: it is no longer the first one's
        self.take()
        self.connected("google.one", THEIRS, MEMBER)
        self.assertEqual(self.ask()[1]["error"]["code"], "not_your_account", "the record says another person's")
        self.connected("google.one", MINE, OWNER)
        self.assertEqual(self.ask()[0], 202)
        # the broker still (or already) holds another address there
        self.take(accounts=[{"connection": "google.one", "address": THEIRS, "marked": True}])
        self.assertEqual(self.ask(title="Another")[1]["error"]["code"], "not_your_account")
        self.take()
        self.connected("google.one", None, OWNER, action="disconnected")
        self.assertEqual(self.ask(title="A third")[1]["error"]["code"], "not_your_account")

    # ---- one ask, one meeting

    def test_one_meeting_signed_carried_and_on_the_companys_session(self):
        self.take()
        before, key = len(self.made_events()), secrets.token_hex(16)
        status, asked = self.ask(key=key, guests=[THEIRS, SEAT, MINE, "someone@elsewhere.example"])
        self.assertEqual((status, asked["status"], asked["state"], asked["account"]), (202, "queued", "queued", MINE), asked)
        self.assertNotIn("sig", asked)
        (one,) = self.take()
        record = one["record"]
        self.assertEqual({k: record[k] for k in ("v", "tenant", "request_id", "kind", "given_by", "role", "connection", "account")},
                         {"v": 1, "tenant": "bromigos", "request_id": asked["request_id"], "kind": "meeting", "given_by": OWNER, "role": "owner",
                          "connection": "google.one", "account": MINE})
        self.assertEqual(record["ask"], {"title": "Plan the week", "start": self.start.isoformat(), "end": (self.start + timedelta(minutes=30)).isoformat(),
                                         "guests": ["someone@elsewhere.example", THEIRS]}, "the asker and the seat are no guests to name")
        keys = self.reader.handle("GET", "/v1/keys", {}, "192.0.2.9")[1]["resolution"]
        self.assertTrue(S.verify_resolution(record, one["sig"], keys, domain=M.MEETING_REQUEST_DOMAIN))
        self.assertFalse(S.verify_resolution(record, one["sig"], keys, domain=D.DESK_REQUEST_DOMAIN))
        rid = asked["request_id"]
        # the same key, and the same meeting under a new key: that ask
        self.assertEqual(self.ask(key=key, guests=[MINE, SEAT, THEIRS, "someone@elsewhere.example"])[1]["request_id"], rid)
        status, twice = self.ask(guests=[THEIRS, SEAT, MINE, "someone@elsewhere.example"])
        self.assertEqual((status, twice["status"], twice["request_id"]), (202, "open", rid))
        self.assertEqual(self.ask(key=key, title="Other")[0], 409, "a key names one ask")
        # taken and not finished: the broker gets it again, to ask Google what became of it
        self.assertEqual(self.said(rid, "carried", line="Asking Google.")[0], 200)
        self.assertEqual([(r["request_id"], r["state"]) for r in self.take()], [(rid, "carried")])
        self.assertEqual(len(self.made_events()), before, "nothing is recorded before it is made")
        for bad in (None, {}, {**MADE, "guests": [THEIRS]}, {**MADE, "url": "https://elsewhere.example/x"}, {**MADE, "meet": "https://elsewhere.example/x"}):
            self.assertEqual(self.said(rid, "done", bad)[0], 400, bad)
        self.assertEqual(self.said(rid, "done", {**MADE, "guests_waiting": 1})[0], 200)
        self.assertEqual(self.said(rid, "done", MADE)[0], 409, "done is done")
        self.assertEqual(self.take(), [])
        status, seen = self.person("GET", f"requests/{rid}")
        self.assertEqual((status, seen["state"], seen["result"]["meet"], seen["result"]["guests_waiting"]), (200, "done", MADE["meet"], 1), seen)
        self.assertEqual(self.ask(guests=[THEIRS, "someone@elsewhere.example", SEAT, MINE])[1]["request_id"], rid, "asked again a minute later: still that meeting")
        events = self.made_events()[before:]
        self.assertEqual(len(events), 1)
        payload, actor, anchor = events[0]
        self.assertEqual((anchor, actor, payload["title"], payload["account"], payload["people"], payload["guests_waiting"]),
                         ("calendar:google", {"kind": "person", "id": OWNER}, "Plan the week", MINE, 2, 1))
        self.assertNotIn("elsewhere", json.dumps(payload))
        self.assertNotIn("meet.google.com", json.dumps(payload))
        # nobody else reads the ask: it names its guests
        self.assertEqual(self.person("GET", f"requests/{rid}", sub=MEMBER)[0], 404)

    def test_a_refused_meeting_may_be_asked_again(self):
        self.take()
        first = self.ask()[1]["request_id"]
        self.assertEqual(self.said(first, "refused", line="Google asks you to sign in again.")[0], 200)
        status, again = self.ask()
        self.assertEqual((status, again["status"]), (202, "queued"))
        self.assertNotEqual(again["request_id"], first)

    def test_an_ask_nobody_finished_says_what_may_have_happened(self):
        self.take()
        rid = self.ask()[1]["request_id"]
        self.age(rid, M.LIVE_SECONDS["meeting"] + 5)
        seen = self.person("GET", f"requests/{rid}")[1]
        self.assertEqual((seen["state"], seen["line"], self.take()), ("refused", M.LAPSED, []))
        rid = self.ask(title="Second")[1]["request_id"]
        self.said(rid, "carried", line="Asking Google.")
        self.age(rid, M.LIVE_SECONDS["meeting"] + 5)
        self.assertEqual(self.person("GET", f"requests/{rid}")[1]["line"], M.UNSAID)
        self.assertEqual(self.said(rid, "done", MADE)[0], 200, "a late word still counts")
        self.assertEqual(self.person("GET", f"requests/{rid}")[1]["state"], "done")

    def test_free_times_are_read_and_not_recorded(self):
        self.take()
        before = len(self.made_events())
        ask = {"schema": 1, "key": secrets.token_hex(16), "kind": "times", "account": MINE, "day": self.start.date().isoformat(), "days": 1, "minutes": 30}
        status, asked = self.person("POST", "requests", ask)
        self.assertEqual(status, 202, asked)
        rid = asked["request_id"]
        slots = {"slots": [{"start": "2026-12-08T10:00:00-08:00", "end": "2026-12-08T10:30:00-08:00"}], "time_zone": "America/Los_Angeles"}
        self.assertEqual(self.said(rid, "done", MADE)[0], 400, "a meeting's result is no free times'")
        self.assertEqual(self.said(rid, "done", slots, line="Free times read.")[0], 200)
        self.assertEqual(self.person("GET", f"requests/{rid}")[1]["result"], slots)
        self.assertEqual(len(self.made_events()), before)
        again = self.person("POST", "requests", {**ask, "key": secrets.token_hex(16)})[1]
        self.assertNotEqual(again["request_id"], rid, "read again when asked again")

    def test_no_more_than_a_few_at_once(self):
        self.take()
        for n in range(M.MAX_OPEN):
            self.assertEqual(self.ask(title=f"Meeting {n}")[0], 202)
        self.assertEqual(self.ask(title="One more")[0], 429)

    def test_only_the_broker_takes_and_says(self):
        for name in ("writer_connect", "writer_lead_bromigos", "writer_broker_ghosts"):
            answer = self.writer.handle("POST", "/v1/calendar/requests/take", {"authorization": f"Bearer {self.tokens[name]}", "session-tenant": "bromigos"},
                                        "192.0.2.1", json.dumps({"schema": 1, "lab": lab()}).encode())
            self.assertIn(answer[0], (401, 403), name)
        self.assertEqual(self.broker("take", {"schema": 1, "lab": {**lab(), "refresh_token": "x"}})[0], 400)
        self.assertEqual(self.said("mtr_" + "0" * 24, "done", MADE)[0], 404)


if __name__ == "__main__":
    unittest.main()
