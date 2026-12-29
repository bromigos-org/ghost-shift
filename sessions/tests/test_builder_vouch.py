"""The owner's VECTOR asks for a builder from a verified device (docs/sessions.md, "From a verified device";
builders.py; migration 106): the BRODEC bridge vouches for a message the owner sent from a device their identity
cross-signed (`POST /v1/relay/vouch`), and a builder ask made with the owner's delegated token that names it
(`Vector-Evidence`) is the owner's own, once, for ten minutes. Every other delegated builder ask stays
`needs_person`, saying what is missing, and so does every one with `builders.delegation: never`. The shapes need no
database; the routes need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import builders as B  # noqa: E402
import test_builders as TB  # noqa: E402
import test_choices as C  # noqa: E402
import test_feedback as F  # noqa: E402
import test_vector_delegation as D  # noqa: E402
from test_sessions import COFOUNDER, DSN, MEMBER, OWNER  # noqa: E402

ROOM = "!owner-dm:example.org"
PATH = "/v1/t/bromigos/builders"


def vouch(n="1", minutes=0.0, sub=OWNER, **over) -> dict:
    sent = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return {"schema": 1, "on_behalf_of": sub, "via": "brodec-dm", "sent_at": sent.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "evidence": {"room": ROOM, "event_id": f"$vouched-{n}"}, **over}


def evidence(n="1", room=ROOM) -> str:
    return f"{room} $vouched-{n}"


class Shape(unittest.TestCase):
    def test_a_vouch_is_exactly_these_fields(self):
        found = B.check_vouch(vouch("a"))
        self.assertEqual((found["sub"], found["room"], found["event_id"]), (OWNER, ROOM, "$vouched-a"))
        good = vouch("a")
        for bad in ({**good, "tenant": "bromigos"}, {**good, "via": "brodec-group"}, {**good, "schema": True}, {**good, "schema": 2},
                    {**good, "evidence": {"room": ROOM}}, {**good, "evidence": {"room": "room", "event_id": "$x"}},
                    {**good, "evidence": {"room": ROOM, "event_id": "x"}}, {**good, "sent_at": "yesterday"}, {**good, "on_behalf_of": ""},
                    {k: v for k, v in good.items() if k != "sent_at"}, [good], None):
            self.assertIsNone(B.check_vouch(bad), bad)

    def test_the_header_is_a_room_and_an_event(self):
        self.assertEqual(B.evidence_header(evidence("b")), {"room": ROOM, "event_id": "$vouched-b"})
        for bad in (None, "", "$vouched-b", f"{ROOM}  $vouched-b", f"$vouched-b {ROOM}", f"{ROOM} $a b", f"{ROOM} vouched"):
            self.assertIsNone(B.evidence_header(bad), bad)

    def test_the_switch_and_its_default(self):
        parse = TB.Setting().parse
        self.assertEqual(parse(builders={"owner_sub": OWNER}).tenants["bromigos"].builders_delegation, "verified_device")
        self.assertEqual(parse(builders={"owner_sub": OWNER, "delegation": "never"}).tenants["bromigos"].builders_delegation, "never")
        for bad in ("always", "", None, True, "Never"):
            with self.assertRaises(S.ConfigError, msg=str(bad)):
                parse(builders={"owner_sub": OWNER, "delegation": bad})

    def test_every_refusal_is_needs_person_and_names_what_is_missing(self):
        for refusal in (B.NO_EVIDENCE, B.DELEGATION_OFF, B.NO_VOUCH, B.VOUCH_TOO_OLD, B.VOUCH_USED):
            status, answer = refusal
            self.assertEqual((status, answer["error"]["code"]), (403, "needs_person"))
            self.assertTrue(answer["say"].startswith("Not done: ") and answer["step"], answer)
        self.assertIn("Send it from a device you've verified", B.NO_EVIDENCE[1]["say"])


class VouchHarness(TB.Harness):
    @classmethod
    def setUpClass(cls):
        if cls is VouchHarness:
            raise unittest.SkipTest("the vouch tests' own base")
        super().setUpClass()

    def setUp(self):
        super().setUp()
        with self.connect() as conn:
            conn.execute("DELETE FROM builder_vouch")
        self.kept = self.pending()

    def vouch(self, body, token="writer_bridge"):
        headers = {"authorization": f"Bearer {self.tokens[token]}"}
        return self.writer.handle("POST", "/v1/relay/vouch", headers, "192.0.2.9", json.dumps(body).encode())[:2]

    def by_vector(self, body, n="1", header=None, path=PATH, sub=OWNER):
        """The owner's (or `sub`'s) own VECTOR, by delegation, naming message `n` (`header`: as given; "" for none)."""
        token, headers = D.delegated_token(sub=sub), {}
        before, self.reader.introspector = self.reader.introspector, S.Introspector(self.config, fetch=lambda _u, _k, _t: D.live(token_claims_sub=sub))
        said = evidence(n) if header is None else header
        if said:
            headers["vector-evidence"] = said
        try:
            answer = self.reader.handle("POST", path, {"authorization": f"DPoP {token}", "host": D.HOST, **headers,
                                        "dpop": D.VECTOR_KEY.proof(token, method="POST", url=f"https://{D.HOST}{path}")}, "192.0.2.8",
                                        json.dumps(body).encode())
        finally:
            self.reader.introspector = before
        return answer[0], answer[1]

    def held(self, n="1", sub=OWNER):
        with self.connect() as conn:
            return conn.execute("SELECT used_op, used_ask FROM builder_vouch WHERE sub = %s AND event_id = %s", (sub, f"$vouched-{n}")).fetchone()

    def put(self, n, sub=OWNER, minutes=0.0):
        """A vouch the bridge's route would not take now (another account's, an old one), written as the store keeps it."""
        with self.connect() as conn:
            conn.execute("INSERT INTO builder_vouch (tenant_id, sub, room, event_id, sent_at, kept_at) VALUES (%s, %s, %s, %s, %s, now())",
                         (self.bromigos.id, sub, ROOM, f"$vouched-{n}", datetime.now(timezone.utc) - timedelta(minutes=minutes)))

    def needs_person(self, answer, say, why=""):
        self.assertEqual((answer[0], answer[1].get("error", {}).get("code")), (403, "needs_person"), (why, answer[1]))
        self.assertIn(say, answer[1]["say"], why)
        self.assertEqual(self.pending(), self.kept, why or "nothing kept")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Carried(VouchHarness):
    """docs/sessions.md, "The owner's own words, carried"."""
    TO = "/v1/t/bromigos/direction"

    def carry(self, n, header=None, sub=OWNER, key=None, **over):
        body = {"schema": 1, "key": key or hashlib.sha256(f"{n}/{header}/{sub}".encode()).hexdigest()[:32], "text": "File this: keep the parser's last line.",
                "voice": False, "device": {"surface": "cli"}, "target": {"kind": "company"}, **over}
        return self.by_vector(body, n, header, path=self.TO, sub=sub)

    @staticmethod
    def key_of(n):
        return hashlib.sha256(f"{n}/None/{OWNER}".encode()).hexdigest()[:32]

    def receipt(self, answer):
        with self.connect() as conn:
            return conn.execute("SELECT receipt FROM direction WHERE id = %s", (answer["direction_id"],)).fetchone()[0]

    def test_what_vector_carries_names_the_owners_message_it_comes_from(self):
        self.vouch(vouch("c1"))
        status, answer = self.carry("c1")
        self.assertEqual((status, answer.get("owners_message")), (202, True), answer)
        receipt = self.receipt(answer)
        self.assertEqual((receipt["through"], receipt["owners_message"], receipt["role"]), ("vector", True, "owner"))
        self.assertNotIn("vouched-c1", json.dumps(receipt), "which message stays out of the record")
        self.assertEqual(self.held("c1"), (None, None), "it may still start one builder")
        self.assertTrue(self.carry("c1", key="d" * 32)[1]["owners_message"], "one message, several proposals")

    def test_a_message_sent_again_says_what_its_record_says(self):
        self.vouch(vouch("again"))
        self.assertTrue(self.carry("again")[1]["owners_message"])
        for header in (None, "", evidence("not-that-one")):
            status, answer = self.carry("again", header, key=self.key_of("again"))
            self.assertEqual((status, answer["status"], answer["owners_message"]), (202, "duplicate", True), header)
        again = self.by_vector({"schema": 1, "key": self.key_of("again"), "text": "File this: keep the parser's last line.", "voice": False,
                                "device": {"id": "x", "surface": "cli"}}, "again", "", path=self.TO)
        self.assertEqual((again[0], again[1]["owners_message"]), (202, True), "sent again without its channel: still what the record says")
        self.assertFalse(self.carry("late")[1]["owners_message"])
        self.vouch(vouch("late"))
        self.assertEqual({k: self.carry("late")[1][k] for k in ("status", "owners_message")}, {"status": "duplicate", "owners_message": False},
                         "proof that comes later changes no record")

    def test_only_their_own_vector_and_only_in_that_company(self):
        other = next(t for t in self.config.tenants.values() if t.id != self.bromigos.id)
        with self.connect() as conn:
            conn.execute("INSERT INTO builder_vouch (tenant_id, sub, room, event_id, sent_at, kept_at) VALUES (%s, %s, %s, '$vouched-else', now(), now())",
                         (other.id, OWNER, ROOM))
        status, answer = self.carry("else")
        self.assertEqual((status, answer["owners_message"]), (202, False), "another company's vouch counts for nothing here")
        self.vouch(vouch("own"))
        for sub in (OWNER, C.VECTOR):
            body = {"schema": 1, "key": hashlib.sha256(sub.encode()).hexdigest()[:32], "text": "File this.", "voice": False,
                    "device": {"surface": "cli"}, "target": {"kind": "company"}}
            headers = {"authorization": f"Bearer {F.KEYS.token(sub=sub, scp=F.ANSWER)}", "vector-evidence": evidence("own")}
            status, answer = self.reader.handle("POST", self.TO, headers, "192.0.2.4", json.dumps(body).encode())[:2]
            self.assertEqual((status, "owners_message" in answer, "owners_message" in self.receipt(answer)), (202, False, False), sub)

    def test_without_the_proof_it_goes_as_before_and_is_no_ones(self):
        self.put("old", minutes=11)
        self.put("theirs", sub=COFOUNDER)
        for n, header in (("none", None), ("none", ""), ("old", None), ("theirs", None), ("none", "not a header at all")):
            status, answer = self.carry(n, header)
            self.assertEqual((status, answer["owners_message"]), (202, False), (n, header))
            self.assertNotIn("owners_message", self.receipt(answer), (n, header))
        self.put("member", sub=MEMBER)
        status, answer = self.carry("member", sub=MEMBER)
        self.assertEqual((status, "owners_message" in answer, "owners_message" in self.receipt(answer)), (202, False, False), "a member's stays a member's")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Vouch(VouchHarness):
    def test_the_bridge_vouches_for_its_one_account(self):
        said = vouch("v1")          # made once: a second one a clock second later is another message
        self.assertEqual(self.vouch(said), (202, {"schema": 1, "status": "kept"}))
        self.assertEqual(self.vouch(said)[1]["status"], "duplicate", "the same message again")
        moved = {**said, "evidence": {**said["evidence"], "room": "!another:example.org"}}
        self.assertEqual((self.vouch(moved)[0], self.vouch(moved)[1]["error"]["code"]), (409, "event_used"))
        self.assertEqual(self.vouch(vouch("v2", sub=MEMBER))[0], 403, "an account this bridge isn't bound to")
        self.assertEqual(self.vouch(vouch("v3"), token="writer_lead_bromigos")[0], 403, "only the bridge's token")
        self.assertEqual(self.vouch(vouch("v4", minutes=11))[0], 410, "over ten minutes old")
        self.assertEqual(self.vouch(vouch("v5", minutes=-2))[0], 410, "more than a minute ahead")
        self.assertEqual(self.vouch({**vouch("v6"), "op": "start"})[0], 400, "exactly these fields")
        self.assertEqual(self.writer.body_limit("POST", "/v1/relay/vouch"), 4096, "at most 4 KiB")
        with self.connect() as conn:
            self.assertEqual([r[0] for r in conn.execute("SELECT event_id FROM builder_vouch ORDER BY event_id")], ["$vouched-v1"])

    def test_a_vouch_is_gone_after_ten_minutes(self):
        self.put("old", minutes=12)
        self.assertEqual(self.vouch(vouch("new"))[0], 202)
        with self.connect() as conn:
            self.assertEqual([r[0] for r in conn.execute("SELECT event_id FROM builder_vouch")], ["$vouched-new"])

    def test_accepted_for_a_vouched_message_as_the_owners_own(self):
        self.assertEqual(self.vouch(vouch("ok"))[0], 202)
        status, started = self.by_vector({"schema": 1, "key": "vouched-start", "op": "start", "card": "ACME-12"}, "ok")
        self.assertEqual((status, started["status"], started["by"], started["via"]), (202, "queued", "owner", "vector-verified"), started)
        self.assertEqual(self.held("ok"), ("start", started["ask_id"]))
        again = self.by_vector({"schema": 1, "key": "vouched-start-retry", "op": "start", "card": "ACME-12"}, "ok")
        self.assertEqual((again[0], again[1]["status"], again[1]["ask_id"], again[1]["builder_id"]),
                         (202, "duplicate", started["ask_id"], started["builder_id"]), "one message, one op: the same op again is that ask")
        [ask] = self.host("GET", "/asks?wait=0")[1]["asks"]
        self.assertEqual((ask["by"], ask["via"], ask["asked_by"]["sub"]), ("owner", "vector-verified", OWNER))
        self.assertNotIn("vouched-ok", json.dumps(ask), "the room and the event id stay on the ask")
        builder = self.listing()[1]["builders"][0]
        self.assertEqual((builder["by"], builder["asks"][0].get("via")), ("owner", "vector-verified"))
        self.assertNotIn("vouched-ok", json.dumps(self.listing()[1]) + json.dumps(self.logs))
        with self.connect() as conn:
            payloads = [r[0] for r in conn.execute("SELECT payload FROM event WHERE type = 'builder.asked'")]
            kept = conn.execute("SELECT via, evidence FROM builder_ask WHERE id = %s", (started["ask_id"],)).fetchone()
        self.assertEqual([p.get("via") for p in payloads], ["vector-verified"])
        self.assertNotIn("vouched-ok", json.dumps(payloads))
        self.assertEqual(kept, ("vector-verified", {"room": ROOM, "event_id": "$vouched-ok"}))
        self.assertEqual(self.vouch(vouch("ok2"))[0], 202)
        status, stopped = self.by_vector({"schema": 1, "key": "vouched-stop", "op": "stop", "builder": started["builder_id"]}, "ok2")
        self.assertEqual((status, stopped["by"], stopped["via"]), (202, "owner", "vector-verified"), stopped)

    def test_refused_without_a_fresh_unused_vouch_of_that_account(self):
        body = {"schema": 1, "key": "refused-1", "op": "start", "card": "ACME-12"}
        self.needs_person(self.by_vector(body, header=""), "Send it from a device you've verified", "no Vector-Evidence")
        self.needs_person(self.by_vector(body, header="$vouched-1"), "Send it from a device you've verified", "a header that names no message")
        self.needs_person(self.by_vector(body, "never-vouched"), "can't find that message", "a message the bridge didn't vouch for")
        self.put("cofounders", sub=COFOUNDER)
        self.needs_person(self.by_vector(body, "cofounders"), "can't find that message", "another account's vouch")
        self.put("stale", minutes=11)
        self.needs_person(self.by_vector(body, "stale"), "more than ten minutes old", "a vouch over ten minutes old")
        self.assertEqual(self.vouch(vouch("once"))[0], 202)
        self.assertEqual(self.vouch({**vouch("once"), "evidence": {"room": "!another:example.org", "event_id": "$vouched-once"}})[0], 409)
        self.needs_person(self.by_vector(body, header=evidence("once", room="!another:example.org")), "can't find that message", "another room")
        status, started = self.by_vector(body, "once")
        self.assertEqual(status, 202, started)
        self.kept = self.pending()
        self.needs_person(self.by_vector({"schema": 1, "key": "refused-2", "op": "stop", "builder": started["builder_id"]}, "once"),
                          "already used", "a used vouch, for another op")
        self.needs_person(self.by_vector({"schema": 1, "key": "refused-3", "op": "queue_pr", "pr": "acme/app#5"}, "once"), "already used")

    def test_another_owner_and_the_hosts_routes_stay_refused(self):
        builder = self.start()[1]["builder_id"]
        ask = self.host("GET", "/asks?wait=0")[1]["asks"][0]["ask_id"]
        self.kept = self.pending()
        self.assertEqual(self.vouch(vouch("host"))[0], 202)
        for where, body in ((f"{PATH}/asks/{ask}/result", {"schema": 1, "state": "done", "line": "x"}),
                            (f"{PATH}/{builder}/state", {"schema": 1, "key": "vouched-state", "state": "working"})):
            answer = self.by_vector(body, "host", path=where)
            self.assertEqual((answer[0], answer[1]["error"]["code"]), (403, "needs_person"), where)
        self.assertIsNone(self.held("host")[0], "not used")
        status, answer = self.by_vector({"schema": 1, "key": "cofounder-1", "op": "start", "card": "ACME-13"}, "host", sub=COFOUNDER)
        self.assertEqual((status, answer["error"]["code"]), (403, "not_the_owner"), "a second owner's VECTOR, with the owner's message")
        self.assertIsNone(self.held("host")[0])

    def test_vector_seat_takes_no_evidence(self):
        self.assertEqual(self.vouch(vouch("seat"))[0], 202)
        headers = {"authorization": f"Bearer {F.KEYS.token(sub=C.VECTOR, scp=F.ANSWER)}", "vector-evidence": evidence("seat")}
        status, answer = self.reader.handle("POST", PATH, headers, "192.0.2.4",
                                            json.dumps({"schema": 1, "key": "seat-test-1", "op": "start", "card": "ACME-12"}).encode())[:2]
        self.assertEqual((status, answer["error"]["code"]), (403, "asker_not_named"), "the seat is never the owner by a vouch")
        self.assertIsNone(self.held("seat")[0])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Never(VouchHarness):
    """`builders.delegation: never`: every delegated builder ask is needs_person, as before 17 December."""

    @classmethod
    def setUpClass(cls):
        original = TB.builders_config

        def never(token_dir, builders=OWNER):
            config = original(token_dir, builders)
            tenants = dict(config.tenants)
            tenants["bromigos"] = replace(tenants["bromigos"], builders_delegation="never")
            return replace(config, tenants=tenants)
        TB.builders_config = never
        try:
            super().setUpClass()
        finally:
            TB.builders_config = original

    def test_the_switch_back(self):
        self.assertEqual(self.bromigos.builders_delegation, "never")
        self.assertEqual(self.vouch(vouch("off"))[1]["status"], "kept", "vouches are still taken")
        self.needs_person(self.by_vector({"schema": 1, "key": "never-1", "op": "start", "card": "ACME-12"}, "off"), "turned off")
        self.assertIsNone(self.held("off")[0])
        self.assertEqual(self.start()[0], 202, "the owner, signed in")


if __name__ == "__main__":
    unittest.main()
