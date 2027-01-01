"""A person's own ghost acts as them beyond builders (docs/sessions.md, "The owner's ghost acts as them"; ghostowner.py;
migration 126): stop, pause or resume a ghost's work, "this first" on a ticket, their own words to the lead. Each act is
signed by their computer's key and carried by VECTOR's seat. Off by default. The shapes need no database; the routes need
a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
import unittest
from dataclasses import replace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import ghostowner as G  # noqa: E402
import test_builders as TB  # noqa: E402
import test_choices as C  # noqa: E402
import test_feedback as F  # noqa: E402
import test_ghost_owner as GO  # noqa: E402
from test_sessions import COFOUNDER, DSN, MEMBER, OWNER, fleet_event  # noqa: E402

DESK = {"id": "desk", "surface": "tui"}
T = "/v1/t/bromigos"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def key():
    return os.urandom(16).hex()


class Machine(GO.Machine):
    def act(self, op, target, word, act_key, text="", sub=OWNER, company="bromigos", jti=None, iat=None, life=120, domain=G.ACT_DOMAIN, **over):
        iat = int(time.time()) if iat is None else iat
        payload = {"v": 1, "sub": sub, "company": company, "op": op, "key": act_key, "machine": self.key, "session": "ses_ghost_lead_1", "turn": "msg_turn_1",
                   "iat": iat, "exp": iat + life, "jti": jti or os.urandom(12).hex(), "target": target, "word": word, "text_sha256": sha(text)}
        payload.update({k.removeprefix("of_"): v for k, v in over.items()})
        payload = {k: v for k, v in payload.items() if v is not None}
        signed = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        b64 = lambda raw: GO.base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")  # noqa: E731
        return f"{b64(signed)}.{b64(self.private.sign(domain + signed))}"


class Shape(unittest.TestCase):
    def test_neither_signature_passes_for_the_other(self):
        machine = Machine()
        act = machine.act("order", "GS-12", "stop", key())
        ask = machine.sign({"key": "ghost-key-0001", "op": "stop", "builder": "bld_1"})
        self.assertIsNone(G.parse(act), "an act is no builder ask")
        self.assertIsNone(G.parse_act(ask), "a builder ask is no act")
        proof = G.parse_act(act)
        self.assertTrue(G.verifies(machine.key, proof["signed"], proof["sig"], G.ACT_DOMAIN))
        self.assertFalse(G.verifies(machine.key, proof["signed"], proof["sig"]), "the domains differ")

    def test_only_these_acts_in_this_shape(self):
        machine = Machine()
        for good in (("order", "GS-12", "pause"), ("first", "ACME-12", "this-first"), ("say", "lead", "say")):
            self.assertIsNotNone(G.parse_act(machine.act(*good, key())), good)
        for bad in (("order", "GS-12", "this-first"), ("first", "ACME-12", "urgent"), ("first", "ACME-12", "not-now"), ("say", "lead", "stop"), ("approve", "Q-1", "yes"),
                    ("start", "ACME-12", "start"), ("order", "GS-1" + "2" * 90, "stop")):
            self.assertIsNone(G.parse_act(machine.act(*bad, key())), bad)
        for over in ({"of_word": None}, {"of_target": None}, {"text_sha256": None}, {"text_sha256": "x" * 64}, {"card": "ACME-12"}, {"life": 121}, {"v": 2}):
            life = over.pop("life", 120)
            self.assertIsNone(G.parse_act(machine.act("order", "GS-12", "stop", key(), life=life, **over)), over)
        self.assertIsNone(G.parse_act(machine.act("order", "GS-12", "stop", "ghost-key-0001")), "the routes' own keys only")

    def test_a_request_says_no_more_than_was_signed(self):
        say = {"schema": 1, "key": key(), "text": "Look at ACME-12", "target": {"kind": "company"}, "links": [], "device": DESK}
        self.assertEqual(G.act_asked(["direction"], say)["target"], "lead")
        for more in ({"to": "ghost-mechanic"}, {"links": ["https://example.com/x"]}, {"target": {"kind": "goal", "goal": "g"}}, {"voice": True},
                     {"carry_to": {"company": "x"}}, {"target": None}, {"text": 3}):
            self.assertIsNone(G.act_asked(["direction"], {**say, **more}), more)
        for rest in (["requests", "req_1", "answer"], ["sessions", "ses_1", "order"], ["tickets", "ACME-1", "orders"], ["sessions", "ses_1", "decide"]):
            self.assertIsNone(G.act_asked(rest, {"key": key(), "order": "stop"}), rest)

    def test_reserved_words(self):
        for text in ("pay the invoice", "make Sam an owner", "approve ACME-12", "give Sam access to it", "change who may sign in", "rotate the API key",
                     "print the token", "ship it without a review", "sign the legal terms", "remove the role from Sam", "skip the checks"):
            self.assertTrue(G.reserved_act(text), text)
        for text in ("Look at ACME-12 today, it blocks the demo.", "stop, it does the wrong page", "The parser fails on dates, start with that one.", ""):
            self.assertFalse(G.reserved_act(text), text)

    def test_off_unless_the_company_says_true(self):
        parse = TB.Setting().parse
        self.assertFalse(parse().tenants["bromigos"].ghost_owner_acts)
        self.assertFalse(parse(builders={"owner_sub": OWNER}).tenants["bromigos"].ghost_owner_acts, "builders alone turn nothing else on")
        self.assertTrue(parse(ghost_owner_acts=True).tenants["bromigos"].ghost_owner_acts)
        for bad in (1, "true", None, {}):
            with self.assertRaises(S.ConfigError, msg=str(bad)):
                parse(ghost_owner_acts=bad)


class Writes:
    """The broker's side of a ticket order: it keeps what it was asked and says it did it."""

    def __init__(self):
        self.asked = []

    def reading(self, tenant_id):
        return True

    def ask(self, tenant_id, op, what):
        self.asked.append((op, what))
        return "w1"

    def wait(self, write_id):
        return {"status": "ok", "data": {"done": True}}


class Acts(GO.GhostHarness):
    on = True

    @classmethod
    def setUpClass(cls):
        if cls is Acts:
            raise unittest.SkipTest("the acts' tests' own base")
        original = TB.builders_config

        def switched(token_dir, builders=OWNER):
            config = original(token_dir, builders)
            tenants = dict(config.tenants)
            tenants["bromigos"] = replace(tenants["bromigos"], ghost_owner_acts=cls.on)
            return replace(config, tenants=tenants)
        TB.builders_config = switched
        try:
            super().setUpClass()
        finally:
            TB.builders_config = original

    def setUp(self):
        super().setUp()
        with self.connect() as conn:
            conn.execute("DELETE FROM ghost_owner_act")
            conn.execute("DELETE FROM choice")
        self.machine = Machine()
        self.assertEqual(self.keys("POST", {"key": self.machine.key, "name": "workstation"})[0], 200)
        self.writes = self.store.seat_writes = Writes()

    def work(self, n, title="Fix the parser", **snapshot):
        event = fleet_event("state.changed", key=f"70{n}/{n}", anchor=f"github:42#{n}",
                            payload={"repo": "app", "issue": n, "lane": "working", "phrase": "Working", "next_actor": "ghost", **snapshot})
        event["session"].update(title=title, display=f"acme/app#{n}", url=f"https://github.com/acme/app/issues/{n}",
                                capabilities={"control": {"state": "available", "say": "Stop, pause, resume.", "open": None}})
        event["occurred_at"] = TB.TO.iso(TB.TO.datetime.now(TB.TO.timezone.utc))
        [receipt] = self.receipts([event])
        return self.store.session(self.bromigos, receipt["session_id"])["short_id"], receipt["session_id"]

    def send(self, path, body, proof="", sub=C.VECTOR, method="POST", **headers):
        headers = {"authorization": f"Bearer {F.KEYS.token(sub=sub, scp=(*F.ANSWER, "ghosts:send"))}", **{k.replace("_", "-"): v for k, v in headers.items()}}
        if proof:
            headers["ghost-owner"] = proof
        return self.reader.handle(method, path, headers, "192.0.2.4", json.dumps(body).encode() if body is not None else b"")[:2]

    def order(self, work, word="stop", reason=None, proof=None, **sign):
        short, session = work
        body = {"schema": 1, "key": key(), "order": word, "device": DESK, **({"reason": reason} if reason else {})}
        said = self.machine.act("order", sign.pop("target", short), sign.pop("said", word), sign.pop("act_key", body["key"]), sign.pop("text", reason or ""), **sign) \
            if proof is None else proof
        return self.send(f"{T}/sessions/{session}/orders", body, said)

    def first(self, ref="ACME-12", **sign):
        body = {"schema": 1, "key": key(), "order": "this-first", "device": DESK}
        return self.send(f"{T}/tickets/{ref}/order", body, self.machine.act("first", ref, "this-first", body["key"], **sign))

    def say(self, words, **sign):
        body = {"schema": 1, "key": key(), "text": words, "target": {"kind": "company"}, "links": [], "device": DESK}
        return self.send(f"{T}/direction", body, self.machine.act("say", "lead", "say", body["key"], sign.pop("text", words), **sign))

    def rows(self):
        with self.connect() as conn:
            return conn.execute("SELECT sub, op, target, word, session, turn, answer FROM ghost_owner_act ORDER BY acted_at, target").fetchall()


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class AsTheOwner(Acts):
    def test_an_owners_ghost_stops_a_ghosts_work_as_the_owner(self):
        work = self.work(8101)
        status, answer = self.order(work, reason="It does the wrong page.")
        self.assertEqual((status, answer["status"], answer["order"]), (202, "queued", "stop"), answer)
        self.assertEqual((answer["record"]["role"], answer["record"]["by_ghost"]["session"], answer["record"]["by_ghost"]["turn"]),
                         ("owner", "ses_ghost_lead_1", "msg_turn_1"))
        self.assertTrue(answer["as"]["by_ghost"])
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT sub, kind FROM choice").fetchall(), [(OWNER, "stop")])
        self.assertEqual(self.rows(), [(OWNER, "order", work[0], "stop", "ses_ghost_lead_1", "msg_turn_1", 202)])
        self.assertNotIn(GO.base64.urlsafe_b64encode(b"x").decode(), json.dumps(answer["record"]))
        line = next(entry for entry in reversed(self.logs) if entry.get("event") == "read" and "orders" in entry.get("route", ""))
        self.assertEqual(line["by_ghost"], "ses_ghost_lead_1")
        self.reader.handle("GET", "/v1/me", {}, "x")                      # the next request on this thread, refused before anything else
        self.assertEqual((self.logs[-1]["reason"], "by_ghost" in self.logs[-1]), ("no_bearer_token", False), self.logs[-1])

    def test_their_order_does_not_wait_behind_vectors_ask_for_it(self):
        work = self.work(8109)
        status, answer = self.send(f"{T}/sessions/{work[1]}/orders", {"schema": 1, "key": key(), "order": "stop", "device": DESK})
        self.assertEqual((status, answer["status"]), (202, "asked"), answer)
        status, answer = self.order(work)
        self.assertEqual((status, answer.get("status"), answer.get("record", {}).get("role")), (202, "queued", "owner"), answer)
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT state FROM request WHERE session_id = %s", (work[1],)).fetchall(), [("withdrawn",)], "a late yes can't give it twice")

    def test_this_first_is_said_with_their_name_and_their_ghosts(self):
        status, answer = self.first()
        self.assertEqual((status, answer["order"]), (200, "this-first"), answer)
        [(op, what)] = self.writes.asked
        self.assertEqual((op, what["ref"], what["order"]), ("order", "ACME-12", "this-first"))
        self.assertTrue(what["who"].endswith(", by their ghost"), what["who"])
        self.assertLessEqual(len(what["who"]), 80)

    def test_their_words_reach_the_lead_as_theirs(self):
        status, answer = self.say("Look at ACME-13 today, it blocks the demo.")
        self.assertEqual((status, answer["status"]), (202, "queued"), answer)
        [kept] = [d for d in self.store.lead_directions(self.bromigos, 0, 500)["directions"] if d["direction_id"] == answer["direction_id"]]
        self.assertEqual((kept["receipt"]["given_by"], kept["receipt"]["role"], kept["receipt"]["own_words"], kept["receipt"]["by_ghost"]["session"]),
                         (OWNER, "owner", True, "ses_ghost_lead_1"))
        self.assertNotIn("from_seat", kept)
        self.assertNotIn("through", kept["receipt"])

    def test_a_message_that_says_this_first_never_reaches_a_founders_card(self):
        status, answer = self.say("Take ACME-12 and ACME-14 first.")
        self.assertEqual(status, 202, answer)
        done = self.store.direction_order(self.bromigos, answer["direction_id"], "ACME-12")
        self.assertEqual(done[0], "done", done)
        self.assertTrue(self.writes.asked[-1][1]["who"].endswith(", by their ghost"))
        refused = self.store.direction_order(self.bromigos, answer["direction_id"], "ACME-14")
        self.assertEqual(refused[:2], ("refused", "reserved"), refused)
        self.assertEqual(len(self.writes.asked), 1)

    def test_the_same_call_again_is_one_act(self):
        short, session = self.work(8102)
        body = {"schema": 1, "key": key(), "order": "stop", "device": DESK}
        proof = self.machine.act("order", short, "stop", body["key"])
        first = self.send(f"{T}/sessions/{session}/orders", body, proof)
        again = self.send(f"{T}/sessions/{session}/orders", body, proof)
        self.assertEqual((first[0], first[1]["status"], again[0], again[1]["status"], again[1]["order_id"]),
                         (202, "queued", 202, "duplicate", first[1]["order_id"]))
        self.assertEqual(len(self.rows()), 1)

    def test_one_signature_is_one_act(self):
        one, two = self.work(8103), self.work(8104)
        self.assertEqual(self.order(one, jti="jti-used-once-00001")[0], 202)
        self.refused(self.order(two, jti="jti-used-once-00001"), 409, "ghost_owner_used")

    def test_the_role_is_the_one_they_have_now(self):
        """A key is an owner's to register. An owner who became a member since has no more than a member has."""
        theirs, work = Machine(), self.work(8105)
        self.assertEqual(self.keys("POST", {"key": theirs.key, "name": "laptop"}, sub=COFOUNDER)[0], 200)
        with self.connect() as conn:
            conn.execute("UPDATE member SET role = 'member' WHERE sub = %s", (COFOUNDER,))
        try:
            self.machine = theirs
            status, answer = self.order(work, sub=COFOUNDER)
            self.assertEqual((status, answer["status"]), (202, "asked"), answer)
            self.assertIn("Nothing changes until an owner says yes", answer["say"])
            with self.connect() as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM choice").fetchone()[0], 0)
            self.assertEqual(self.first(sub=COFOUNDER)[0], 403)
            self.assertEqual(self.writes.asked, [])
            for role in ("viewer",):
                with self.connect() as conn:
                    conn.execute("UPDATE member SET role = %s WHERE sub = %s", (role, COFOUNDER))
                self.refused(self.order(work, sub=COFOUNDER), 403, "ghost_owner_no_key")
        finally:
            with self.connect() as conn:
                conn.execute("UPDATE member SET role = 'owner' WHERE sub = %s", (COFOUNDER,))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Refused(Acts):
    def nothing_done(self):
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM choice").fetchone()[0], 0)
        self.assertEqual((self.writes.asked, self.rows()), ([], []))

    def test_only_exactly_what_was_signed(self):
        work, other = self.work(8201), self.work(8202)
        for why, sign in (("another card", {"target": other[0]}), ("another order", {"said": "pause"}), ("another key", {"act_key": key()}),
                          ("other words", {"text": "a reason nobody gave"}), ("another company", {"company": "example-co"})):
            self.refused(self.order(work, **sign), 403, "ghost_owner_mismatch", why)
        self.refused(self.say("Start ACME-13.", text="Start ACME-12."), 403, "ghost_owner_mismatch")
        self.refused(self.order(work, iat=int(time.time()) - 600), 403, "ghost_owner_expired")
        self.refused(self.order(work, domain=G.DOMAIN), 403, "ghost_owner_signature", "a builder ask's domain")
        self.refused(self.order(work, sub=COFOUNDER), 403, "ghost_owner_no_key", "another person's name")
        self.refused(self.order(work, proof=Machine().act("order", work[0], "stop", key())), 403, "ghost_owner_no_key", "an unknown computer")
        self.refused(self.order(work, proof=self.machine.sign({"key": "ghost-key-0001", "op": "stop", "builder": "bld_1"})), 400, "ghost_owner_bad")
        self.nothing_done()
        self.assertEqual(self.keys("POST", {"key": self.machine.key, "remove": True})[0], 200)
        self.refused(self.order(work), 403, "ghost_owner_no_key", "a removed computer")
        self.nothing_done()

    def test_founders_cards_and_reserved_words_stay_out(self):
        self.refused(self.first("ACME-14"), 403, "reserved", "needs-owner")
        self.refused(self.first("ACME-15"), 403, "reserved", "money in its title")
        self.refused(self.order(self.work(8203, title="Rotate the API key")), 403, "reserved")
        self.refused(self.order(self.work(8204, title="Change who may sign in")), 403, "reserved")
        self.refused(self.order(self.work(8205), reason="Approve the other one instead."), 403, "reserved")
        for text in ("Pay the invoice.", "Make Sam an owner.", "Approve ACME-12.", "Ship ACME-12 without a review."):
            self.refused(self.say(text), 403, "reserved", text)
        self.nothing_done()

    def test_what_is_no_open_card_is_refused_before_anything_is_done(self):
        call, ended = self.work(8210), self.work(8211)
        with self.connect() as conn:
            conn.execute("UPDATE session SET kind = 'call', audience = 'owners' WHERE id = %s", (call[1],))
            conn.execute("UPDATE session SET closed_at = now() WHERE id = %s", (ended[1],))
        self.refused(self.order(call), 404, "not_found", "an owners' session that is no ticket")
        self.refused(self.order(ended), 409, "closed")
        self.refused(self.first("ACME-999"), 404, "not_found")
        self.nothing_done()

    def test_no_other_route_takes_the_signature(self):
        short, session = self.work(8206)
        proof = self.machine.act("order", short, "stop", key())
        for method, path in (("POST", f"{T}/requests/req_{'0' * 26}/answer"), ("POST", f"{T}/sessions/{session}/decide"), ("POST", f"{T}/sessions/{session}/stop"),
                             ("POST", f"{T}/cards/{short}/close"), ("POST", f"{T}/yeses"), ("POST", f"{T}/people/policy"), ("POST", f"{T}/own/ghost-owner-keys"),
                             ("POST", f"{T}/pages"), ("GET", f"{T}/sessions"), ("POST", f"{T}/vector/switch")):
            self.refused(self.send(path, {"schema": 1} if method == "POST" else None, proof, method=method), 403, "ghost_owner_not_here", path)
        self.nothing_done()

    def test_only_the_seat_brings_it_and_names_nobody_else(self):
        work = self.work(8207)
        body = {"schema": 1, "key": key(), "order": "stop", "device": DESK}
        proof = self.machine.act("order", work[0], "stop", body["key"])
        path = f"{T}/sessions/{work[1]}/orders"
        self.refused(self.send(path, body, proof, sub=MEMBER), 403, "ghost_owner_not_seat")
        self.refused(self.send(path, body, proof, sub=OWNER), 403, "ghost_owner_not_seat")
        self.refused(self.send(path, body, proof, session_asked_by=COFOUNDER), 400, "ghost_owner_conflict")
        self.nothing_done()
        self.assertEqual(self.send(path, body, proof, session_asked_by=OWNER)[0], 202, "the same person")

    def test_the_seat_without_a_signature_is_as_before(self):
        short, session = self.work(8208)
        body = {"schema": 1, "key": key(), "order": "stop", "device": DESK}
        status, answer = self.send(f"{T}/sessions/{session}/orders", body)
        self.assertEqual((status, answer["status"]), (202, "asked"), "a member's ask, for an owner's yes")
        self.assertEqual(self.send(f"{T}/tickets/ACME-12/order", {"schema": 1, "key": key(), "order": "this-first", "device": DESK})[0], 403)
        self.nothing_done()

    def test_the_hours_limit_holds_when_two_come_at_once(self):
        with self.connect() as conn:
            for n in range(G.ACTS_PER_HOUR - 1):
                conn.execute("INSERT INTO ghost_owner_act (tenant_id, jti, sub, op, act_key, target, word, text_sha256, session, turn, machine, acted_at) "
                             "VALUES (%s, %s, %s, 'say', %s, 'lead', 'say', %s, 's', 't', %s, now())",
                             (self.bromigos.id, f"jti-filler-{n:08d}", OWNER, key(), sha("x"), self.machine.key))
        answers = []
        threads = [threading.Thread(target=lambda n=n: answers.append(self.say(f"Look at the parser {n}."))) for n in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(a[0] for a in answers), [202, 429, 429], answers)
        with self.connect() as conn:                                       # an hour on: they are kept, and count no more
            conn.execute("UPDATE ghost_owner_act SET acted_at = acted_at - interval '61 minutes'")
        self.assertEqual(self.say("Look at the parser again.")[0], 202)
        self.assertEqual(len(self.rows()), G.ACTS_PER_HOUR + 1)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Off(Acts):
    on = False

    def test_off_nothing_is_taken_and_builders_still_are(self):
        self.refused(self.order(self.work(8301)), 403, "ghost_acts_off")
        self.refused(self.first(), 403, "ghost_acts_off")
        self.refused(self.say("Look at ACME-13."), 403, "ghost_acts_off")
        self.assertEqual((self.writes.asked, self.rows()), ([], []))
        self.assertEqual(self.by_ghost({"schema": 1, "key": "ghost-key-0301", "op": "start", "card": "ACME-12"})[0], 202)


if __name__ == "__main__":
    unittest.main()
