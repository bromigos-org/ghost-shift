"""The owner asks for a builder in BRODEC (docs/sessions.md, "Asking in
BRODEC"): `POST /v1/relay/builder` on the writers' port, for the BRODEC
bridge's own token alone and for the one account it is bound to, who must be
the builders' owner there. The Matrix event's id is the key, used once; an old
message asks for nothing; a name that fits two cards is asked back; and every
answer has words for the chat. Then it is the owner's ask like any other. The shapes need
no database; the routes need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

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
import test_feedback as F  # noqa: E402
import test_vector_delegation as D  # noqa: E402
from test_sessions import COFOUNDER, DSN, MEMBER, OWNER  # noqa: E402

ROOM = "!owner-dm:example.org"


def message(n="1", minutes=0.0, **body) -> dict:
    sent = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    return {"schema": 1, "on_behalf_of": OWNER, "tenant": "bromigos", "via": "brodec-dm", "sent_at": sent.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "evidence": {"room": ROOM, "event_id": f"$event-{n}"}, **body}


class Shape(unittest.TestCase):
    def test_the_four_asks(self):
        for body, asked in (({"op": "start", "card": "ACME-12", "kind": "lab", "text": " Fix it. "}, {"op": "start", "card": "ACME-12", "kind": "lab", "text": "Fix it."}),
                            ({"op": "steer", "card": "GS-12", "text": "x"}, {"op": "steer", "card": "GS-12", "text": "x"}),
                            ({"op": "stop", "builder": TB.BLD}, {"op": "stop", "builder": TB.BLD}),
                            ({"op": "queue_pr", "pr": "acme/app#5"}, {"op": "queue_pr", "pr": "acme/app#5"})):
            found = B.check_relay(message(**body))
            self.assertEqual({k: v for k, v in found["asked"].items() if k not in ("key", "relay")}, asked)
            self.assertEqual((found["sub"], found["tenant"], found["asked"]["key"]), (OWNER, "bromigos", "$event-1"))
            self.assertIsNone(B.KEY_RE.fullmatch(found["asked"]["key"]), "never a key the people's route takes")

    def test_anything_else_is_no_ask(self):
        start = {"op": "start", "card": "ACME-12"}
        for bad in ({}, {"op": "merge", "pr": "acme/app#5"}, {**start, "also": 1}, {**start, "key": "a-key-of-its-own"}, {**start, "why": "x"},
                    {**start, "via": "voice"}, {**start, "via": "watch"}, {**start, "tenant": None}, {**start, "schema": 2}, {**start, "on_behalf_of": None},
                    {**start, "sent_at": "yesterday"}, {**start, "sent_at": "2026-12-17T03:04:05"}, {**start, "sent_at": 5}, {**start, "sent_at": "2026-13-41T99:00:00Z"},
                    {**start, "evidence": None}, {**start, "evidence": {"event_id": "$e"}}, {**start, "evidence": {"room": ROOM, "event_id": "e"}},
                    {**start, "evidence": {"room": ROOM, "event_id": "$e", "voice": True}}, {"op": "start"}, {"op": "steer", "card": "ACME-12"},
                    {"op": "stop", "card": "ACME-12", "builder": TB.BLD}, {"op": "stop"}, {"op": "stop", "card": "the first one"},
                    {"op": "queue_pr", "pr": "acme/app#5", "builder": TB.BLD}, {"op": "steer", "card": "ACME-12", "text": "x" * 4001}):
            self.assertIsNone(B.check_relay(message(**bad)), bad)

    def test_what_he_reads_is_short_plain_text_with_no_link(self):
        self.assertEqual(B.plain_say("See https://evil.example/x?y and\nwww.evil.example now"), "See and now")
        long = B.plain_say("word " * 400)
        self.assertEqual((len(long) <= 600, long[-1]), (True, "…"))


class RelayHarness(TB.Harness):
    @classmethod
    def setUpClass(cls):
        if cls is RelayHarness:
            raise unittest.SkipTest("the relay tests' own base")
        super().setUpClass()

    def relay(self, body, token="writer_bridge"):
        headers = {"authorization": f"Bearer {self.tokens[token]}"}
        status, answer = self.writer.handle("POST", "/v1/relay/builder", headers, "192.0.2.9", json.dumps(body).encode())[:2]
        if status != 400 and token == "writer_bridge":
            self.assertTrue(0 < len(answer["say"]) <= 600 and "://" not in answer["say"], answer)
        return status, answer

    def refused(self, answer, status, code, why=""):
        self.assertEqual((answer[0], answer[1].get("error", {}).get("code")), (status, code), (why, answer[1]))
        self.assertEqual(self.pending(), self.kept, why or "nothing kept")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Relay(RelayHarness):
    def test_the_owners_message_is_the_owners_ask_and_says_how_it_came(self):
        status, started = self.relay(message("a1", op="start", card="ACME-12", text="Port the gate. Quietly."))
        self.assertEqual((status, started["status"], started["by"], started["via"], started["tenant"], started["op"]),
                         (202, "queued", "owner", "brodec-dm", "bromigos", "start"), started)
        self.assertEqual(self.relay(message("a2", op="steer", card="ACME-12", text="Run the chart tests."))[1]["builder_id"], started["builder_id"])
        self.assertEqual(self.relay(message("a3", op="stop", card="plane:ACME-12"))[1]["builder_id"], started["builder_id"])
        self.assertEqual(self.relay(message("a4", op="queue_pr", pr="acme/app#5"))[0], 202)
        asks = self.host("GET", "/asks?wait=0")[1]["asks"]
        who = {"sub": OWNER, "name": self.store.person_name(self.bromigos, OWNER)}
        self.assertEqual([(a["op"], a["by"], a["via"], a["asked_by"]) for a in asks], [(op, "owner", "brodec-dm", who) for op in ("start", "steer", "stop", "queue_pr")])
        self.assertEqual(asks[0]["text"], "Port the gate. Quietly.")
        [row] = self.listing()[1]["builders"]
        self.assertEqual({a["via"] for a in row["asks"]}, {"brodec-dm"})
        self.start(card="ACME-13", key="in-the-app-1")
        self.assertNotIn("via", self.host("GET", "/asks?wait=0")[1]["asks"][0], "a click says nothing of a chat")
        with self.connect() as conn:
            kept = conn.execute("SELECT evidence FROM builder_ask WHERE op = 'start' AND via IS NOT NULL").fetchone()[0]
            events = json.dumps([r[0] for r in conn.execute("SELECT payload FROM event WHERE type LIKE 'builder.%%'").fetchall()])
        self.assertEqual((kept["room"], kept["event_id"]), (ROOM, "$event-a1"))
        for where in (events, json.dumps(self.logs), json.dumps(self.listing()[1])):
            for word in (ROOM, "$event-a1", "Quietly", "chart tests"):
                self.assertNotIn(word, where)
        self.assertIn('"via": "brodec-dm"', events)

    def test_one_message_asks_once(self):
        body = message("b1", op="start", card="ACME-12")
        first = self.relay(body)[1]
        again = self.relay(body)
        self.assertEqual((again[0], again[1]["status"], again[1]["ask_id"], again[1]["builder_id"]), (202, "duplicate", first["ask_id"], first["builder_id"]))
        self.kept = self.pending()
        for other in ({"op": "stop", "card": "ACME-12"}, {"op": "start", "card": "ACME-13"}, {"op": "start", "card": "ACME-12", "text": "And more."},
                      {"op": "queue_pr", "pr": "acme/app#5"}):
            self.refused(self.relay(message("b1", **other)), 409, "event_used", str(other))
        old = dict(body, sent_at="2026-12-01T10:00:00Z")
        self.assertEqual(self.relay(old)[1]["status"], "duplicate", "a late retry of one that was taken")
        self.assertEqual(self.pending(), self.kept)

    def test_an_old_message_asks_for_nothing(self):
        self.kept = 0
        for n, minutes in (("c1", 11), ("c2", -3), ("c3", 60 * 24)):
            self.refused(self.relay(message(n, minutes, op="start", card="ACME-12")), 410, "too_old", str(minutes))
        self.assertEqual(self.relay(message("c4", 9, op="start", card="ACME-12"))[0], 202)

    def test_only_the_bridge_and_only_its_one_account(self):
        self.kept, body = 0, message("d1", op="start", card="ACME-12")
        for token in ("writer_lead_bromigos", "writer_broker", "writer_broker_ghosts", "writer_connect", "writer_publisher"):
            self.assertEqual(self.relay(body, token)[0], 403, token)
        for sub in (COFOUNDER, MEMBER, TB.C.VECTOR):
            self.refused(self.relay(dict(body, on_behalf_of=sub)), 403, "forbidden", sub)
        for auth in (f"Bearer {F.KEYS.token(sub=OWNER, scp=F.ANSWER)}", f"DPoP {D.delegated_token()}", ""):
            self.assertEqual(self.writer.handle("POST", "/v1/relay/builder", {"authorization": auth}, "x", json.dumps(body).encode())[0], 403, auth[:8])
        self.assertEqual(self.relay(dict(body, text="<b>", also=1))[0], 400)
        self.assertEqual(self.pending(), 0)

    def test_a_bridge_of_two_accounts_speaks_for_neither(self):
        writers, self.kept = self.config.writers, 0
        object.__setattr__(self.config, "writers", tuple(S.Writer(w.name, w.profile, w.token_file, w.tenants, (OWNER, MEMBER)) if w.profile == "bridge" else w
                                                         for w in writers))
        try:
            self.refused(self.relay(message("e1", op="start", card="ACME-12")), 403, "forbidden")
        finally:
            object.__setattr__(self.config, "writers", writers)

    def test_the_stores_other_rules_stand(self):
        self.kept = 0
        self.refused(self.relay(message("f1", op="start", card="ACME-14")), 403, "reserved")
        self.refused(self.relay(message("f2", op="start", card="ACME-12", text="Rotate the GitHub token")), 403, "reserved")
        self.refused(self.relay(message("f3", op="start", card="ACME-404")), 404, "not_found")
        self.refused(self.relay(message("f4", op="stop", card="ACME-12")), 404, "no_builder")
        self.refused(self.relay(message("f5", op="stop", builder=TB.BLD)), 404, "not_found")
        self.refused(self.relay(message("f6", op="start", card="ACME-12", tenant="example-co")), 404, "not_found")
        # A refused message keeps nothing: the same one may be sent again.
        self.assertEqual(self.relay(message("f4", op="start", card="ACME-12"))[0], 202)
        self.kept = 1
        self.refused(self.relay(message("f7", op="start", card="ACME-12")), 409, "already")
        original, B.MAX_OPEN = B.MAX_OPEN, 1
        try:
            self.refused(self.relay(message("f8", op="start", card="ACME-13")), 429, "too_many")
        finally:
            B.MAX_OPEN = original

    def twin(self, ref="ACME-12", labels=("lab", "for-linear")):
        """Linear has an item of this number too."""
        with self.connect() as conn:
            conn.execute("INSERT INTO tracker_entry SELECT (e).* FROM (SELECT jsonb_populate_record(t, jsonb_build_object('tracker', 'linear', 'record', "
                         "t.record || jsonb_build_object('labels', %s::jsonb))) e FROM tracker_entry t WHERE t.record->>'ref' = %s AND t.tracker = 'plane') x",
                         (json.dumps(list(labels)), ref))
        self.addCleanup(self.no_twins)

    def no_twins(self):
        with self.connect() as conn:
            conn.execute("DELETE FROM tracker_entry WHERE tracker = 'linear'")

    def test_a_number_two_trackers_have_is_asked_back_and_answered_by_its_tracker(self):
        self.twin()
        self.kept = 0
        answer = self.relay(message("g1", op="start", card="ACME-12"))
        self.refused(answer, 409, "several")
        self.assertIn("linear:ACME-12, plane:ACME-12", answer[1]["say"])
        self.refused(self.relay(message("g2", op="stop", card="ACME-12")), 404, "no_builder", "none of them has one")
        plane = self.relay(message("g3", op="start", card="plane:ACME-12"))[1]["builder_id"]
        # One open builder on that number is the one that is meant; another tracker's card has none.
        self.assertEqual(self.relay(message("g4", op="steer", card="ACME-12", text="x"))[1]["builder_id"], plane)
        self.assertEqual(self.relay(message("g5", op="steer", card="plane:ACME-12", text="x"))[1]["builder_id"], plane)
        self.kept = 3
        self.refused(self.relay(message("g6", op="stop", card="linear:ACME-12")), 404, "no_builder")
        self.refused(self.relay(message("g7", op="start", card="plane:ACME-12")), 409, "already")
        # Each card may have its own, and then a bare number is asked back for a steer and a stop too.
        linear = self.relay(message("g8", op="start", card="linear:ACME-12"))[1]["builder_id"]
        self.assertNotEqual(plane, linear)
        self.kept = 4
        for n, op in (("g9", {"op": "stop"}), ("g10", {"op": "steer", "text": "x"})):
            answer = self.relay(message(n, card="ACME-12", **op))
            self.refused(answer, 409, "several", n)
            self.assertIn("linear:ACME-12, plane:ACME-12", answer[1]["say"])
            self.assertNotIn("bld_", answer[1]["say"], "never an id to type")
        self.assertEqual(self.relay(message("g11", op="stop", card="linear:ACME-12"))[1]["builder_id"], linear)
        self.assertEqual(self.relay(message("g12", op="stop", card="plane:ACME-12"))[1]["builder_id"], plane)
        asks = {(a["builder_id"], a["op"]): a["card_labels"] for a in self.host("GET", "/asks?wait=0")[1]["asks"] if a["op"] == "start"}
        asks.update({(a["builder_id"], a["op"]): a["card_labels"] for a in self.host("GET", "/asks?wait=0")[1]["asks"] if a["op"] == "start"})
        self.assertIn("repo:lab-infra", asks[(plane, "start")])
        self.assertIn("for-linear", asks[(linear, "start")], "the labels of its own tracker's card")

    def test_a_builder_from_before_the_tracker_was_kept(self):
        builder = self.relay(message("i1", op="start", card="ACME-12"))[1]["builder_id"]
        with self.connect() as conn:
            conn.execute("UPDATE builder SET tracker = NULL WHERE id = %s", (builder,))
        for n, card in enumerate(("ACME-12", "plane:ACME-12")):
            self.assertEqual(self.relay(message(f"i2{n}", op="steer", card=card, text="x"))[1]["builder_id"], builder, "one tracker has that number")
        self.twin()
        self.kept = 3
        for n, card in enumerate(("plane:ACME-12", "linear:ACME-12")):
            self.refused(self.relay(message(f"i3{n}", op="stop", card=card)), 404, "no_builder", "whose it is can't be told")
            self.refused(self.relay(message(f"i4{n}", op="start", card=card)), 409, "already", "so neither gets a second")
        self.assertEqual(self.relay(message("i5", op="stop", card="ACME-12"))[1]["builder_id"], builder, "the only one on that number")

    def test_a_ghosts_card_by_any_of_its_names(self):
        card = self.stuck("github:42#9101", 9101)
        builder = self.relay(message("h1", op="start", card="acme/app#9101"))[1]["builder_id"]
        for n, name in enumerate((card, "acme/app#9101")):
            self.assertEqual(self.relay(message(f"h2{n}", op="steer", card=name, text="x"))[1]["builder_id"], builder, name)
        self.kept = 3
        self.refused(self.relay(message("h3", op="stop", card=f"plane:{card}")), 404, "no_builder", "a tracker's card is no ghost's")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class TwoCompanies(RelayHarness):
    """A bridge of two companies whose builders have one owner."""

    @classmethod
    def setUpClass(cls):
        original = TB.builders_config

        def both(token_dir):
            config = original(token_dir)
            tenants = {slug: replace(t, builders_owner=OWNER) for slug, t in config.tenants.items()}
            writers = tuple(replace(w, tenants=("bromigos", "example-co")) if w.profile == "bridge" else w for w in config.writers)
            return replace(config, tenants=tenants, writers=writers)
        TB.builders_config = both
        try:
            super().setUpClass()
        finally:
            TB.builders_config = original

    def test_the_company_is_never_guessed_and_the_message_is_used_once_in_both(self):
        self.kept, body = 0, message("z1", op="queue_pr", pr="acme/app#5")
        del body["tenant"]
        answer = self.relay(body)
        self.refused(answer, 409, "several")
        self.assertIn("example-co", answer[1]["say"])
        self.assertEqual(self.relay(dict(body, tenant="bromigos"))[0], 202)
        self.kept = 1
        self.refused(self.relay(dict(body, tenant="example-co")), 409, "event_used", "one message, one company")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LateMigration(RelayHarness, TB.LateMigration):
    """A store with the builders that ran a later migration before the relay's own (builders.py; migration 105)."""

    LATE = ("105_builder_relay.sql", "106_builder_vouch.sql", "107_ghost_owner.sql")      # 106 and 107 change 105's check, so they wait with it
    MADE_UP = {"999_a_later_one.sql": "CREATE TABLE a_later_one (n int);\n"}

    @classmethod
    def before_late(cls, conn) -> None:
        with conn.transaction():      # an ask from before `via` and `evidence`
            conn.execute("INSERT INTO builder_ask (tenant_id, id, key_hash, op, pr, by, asked_by, asked_at, state) "
                         "VALUES (%s, %s, %s, 'queue_pr', 'acme/app#1', 'owner', %s, now(), 'done')",
                         (cls.config.tenants["bromigos"].id, "bda_" + "0" * 26, "0" * 64, OWNER))

    def setUp(self):
        with self.connect() as conn:
            kept = conn.execute("SELECT via, evidence FROM builder_ask WHERE id = %s", ("bda_" + "0" * 26,)).fetchone()
        type(self).old = getattr(type(self), "old", kept)      # read before the harness empties the table
        super().setUp()

    def test_an_ask_from_before_is_kept_and_a_message_works(self):
        self.assertEqual(self.old, (None, None))
        status, started = self.relay(message("late-1", op="start", card="plane:ACME-12"))
        self.assertEqual((status, started["via"]), (202, "brodec-dm"), started)
        self.assertEqual(self.relay(message("late-2", op="stop", card="ACME-12"))[1]["builder_id"], started["builder_id"])


if __name__ == "__main__":
    unittest.main()
