"""Slice 2a of the session store: ghosts on sessions, reserved requests and
their signed answers, read places, presence, preferences, notices, the
clock, the service readers' port and the new writers. docs/sessions.md.

Like test_sessions.py: the first part needs only the store's dependencies,
the second a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import (COFOUNDER, DSN, GHOST_IDS, KEYS, MEMBER, OUTSIDER, OWNER, STRANGER, VIEWER, DatabaseCase, config,  # noqa: E402
                           fleet_event, write_key)

ANSWER = ("openid", "lab:read", "ghosts:answer")
ANCHOR = "github:42#4242"


def tenant_of(cfg, slug="bromigos"):
    return cfg.tenants[slug]


def ask(key="q1", anchor=ANCHOR, category="direction", options=None, expires_in=3600, **payload) -> dict:
    """A ghost's request.opened, as the account broker relays it."""
    body = {
        "category": category, "question": "Which soundtrack for the launch video?", "scope": "pick one of two licensed tracks",
        "options": options or [{"id": "house", "label": "House track", "effect": "use the house track", "kind": "choose"},
                               {"id": "none", "label": "No music", "effect": "ship without music", "kind": "decline"}],
        "recommendation": None, "expires_at": S.iso((datetime.now(timezone.utc) + timedelta(seconds=expires_in)).replace(microsecond=0)),
        "continue": True, **payload,
    }
    return {"type": "request.opened", "session": {"anchor": anchor, "kind": "fleet_task"}, "occurred_at": S.iso(datetime.now(timezone.utc).replace(microsecond=0)),
            "actor": {"kind": "ghost", "id": "builder"}, "source": {"adapter": "ghost", "key": f"run/555.1/{key}"}, "class": "work", "payload": body}


RESERVED_OPTIONS = [{"id": "owner", "label": "I'll buy it myself", "effect": "the owner buys the licence", "kind": "owner_does_it"},
                    {"id": "skip", "label": "Skip it", "effect": "no licence", "kind": "decline"}]


# ------------------------------------------------------------------ no database

class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.dir.cleanup()

    def base(self):
        return json.loads(json.dumps({
            "tenants": {"bromigos": {"members": [{"sub": OWNER, "role": "owner"}, {"sub": MEMBER, "role": "member"}]}},
            "writers": {"bridge": {"profile": "bridge", "token_file": "/w/bridge", "tenants": ["bromigos"], "subs": [OWNER]},
                        "ghosts": {"profile": "ghost", "token_file": "/w/ghosts", "tenants": ["bromigos"]}},
            "readers": {"board": {"profile": "board", "token_file": "/r/board", "tenants": ["bromigos"]},
                        "bridge": {"profile": "bridge", "token_file": "/r/bridge", "tenants": ["bromigos"], "subs": [OWNER]}},
            "ghost_ids": ["builder"], "resolution_key_file": "/k/resolution_key",
        }))

    def test_parses(self):
        cfg = S.parse_config(json.dumps(self.base()))
        self.assertEqual([(r.name, r.profile, r.subs) for r in cfg.readers], [("board", "board", ()), ("bridge", "bridge", (OWNER,))])
        self.assertEqual(next(w for w in cfg.writers if w.profile == "bridge").subs, (OWNER,))
        self.assertEqual((cfg.ghost_ids, cfg.answer_scope, cfg.resolution_key_file), (frozenset({"builder"}), "ghosts:answer", "/k/resolution_key"))
        self.assertEqual(S.parse_config(json.dumps({"tenants": self.base()["tenants"], "writers": {}})).readers, ())

    def test_refuses(self):
        def bad(change):
            data = self.base()
            change(data)
            with self.assertRaises(S.ConfigError):
                S.parse_config(json.dumps(data))
        bad(lambda d: d["readers"]["board"].update(profile="writer"))
        bad(lambda d: d["readers"]["board"].update(subs=[OWNER]))
        bad(lambda d: d["readers"]["bridge"].update(subs=[STRANGER]))
        bad(lambda d: d["readers"]["bridge"].pop("subs"))
        bad(lambda d: d["writers"]["bridge"].update(subs=[]))
        bad(lambda d: d["writers"]["ghosts"].update(subs=[OWNER]))
        bad(lambda d: d["readers"]["board"].update(token_file="/w/ghosts"))
        bad(lambda d: d.update(ghost_ids=["Not An Id"]))
        bad(lambda d: d.update(resolution_key_file="relative"))
        bad(lambda d: d.update(readers=[]))


class EventShapeTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cfg = config(self.dir.name)
        self.tenant = tenant_of(self.cfg)
        self.writers = {w.name: w for w in self.cfg.writers}

    def tearDown(self):
        self.dir.cleanup()

    def check(self, event, writer="broker-ghosts"):
        return S.check_event(event, self.tenant, self.writers[writer])

    def refused(self, event, reason, writer="broker-ghosts"):
        with self.assertRaises(S.Invalid) as caught:
            self.check(event, writer)
        self.assertEqual(caught.exception.reason, reason)

    def test_each_writer_sends_only_its_own_types(self):
        self.check(ask())
        self.refused(fleet_event(), "type_not_for_this_writer")
        relayed = ask()
        relayed["source"] = {"adapter": "gh-ledger", "key": "1/2"}
        self.refused(relayed, "type_not_for_this_writer", writer="broker")
        for store_only in ("request.answered", "request.expired", "session.opened"):
            event = fleet_event(type_=store_only, payload={})
            self.refused(event, "type_not_known", writer="broker")
        ghost = fleet_event(type_="ghost.assigned", payload={"id": "builder", "roster": "public", "assigned_by": "registry", "identity_version": "a" * 40})
        self.check(ghost, writer="broker")
        self.refused(fleet_event(type_="ghost.assigned", payload={"roster": "public"}), "ghost_needs_id_and_assigned_by", writer="broker")

    def test_a_scheduled_jobs_ghost_reports_on_its_schedules_session(self):
        """The shift doctor (agents docs/shift-doctor.md): the broker's grant
        for a `schedule` ticket writes to a `schedule` session."""
        report = {"type": "ghost.report", "session": {"anchor": "github:1475073738#900", "kind": "schedule"},
                  "occurred_at": S.iso(datetime.now(timezone.utc).replace(microsecond=0)), "actor": {"kind": "ghost", "id": "run-5.1"},
                  "source": {"adapter": "ghost", "key": "run/5.1/doctor-5"}, "class": "work", "payload": {"text": "New: a lane keeps jobs waiting.", "run_id": 5}}
        self.assertEqual(self.check(report).kind, "schedule")
        report["session"]["kind"] = "review"
        self.refused(report, "session_kind_not_for_this_writer")

    def test_a_reserved_request_never_has_an_approving_option(self):
        self.refused(ask(category="money"), "reserved_refuses_choose")
        for category in S.RESERVED:
            event = self.check(ask(category=category, options=RESERVED_OPTIONS, eligible={"roles": ["member"], "subs": [MEMBER]}))
            self.assertEqual(event.payload["eligible"], {"roles": ["owner"], "subs": []}, "forced to the owner alone")

    def test_request_shapes(self):
        self.assertEqual(self.check(ask()).payload["eligible"], {"roles": ["owner", "member"], "subs": []})
        self.refused(ask(options=[RESERVED_OPTIONS[0]]), "request_needs_2_to_5_options")
        self.refused(ask(options=RESERVED_OPTIONS * 3), "payload.options_not_a_list")
        self.refused(ask(options=[RESERVED_OPTIONS[0], RESERVED_OPTIONS[0]]), "request_option_id_not_valid")
        self.refused(ask(recommendation="other"), "request_recommendation_not_an_option")
        self.refused(ask(request_id="req_" + "0" * 26), "request_id_is_the_stores")
        self.refused(ask(category="purchase"), "payload.category_not_known")
        self.refused(ask(eligible={"roles": [], "subs": []}), "request_eligible_names_nobody")
        self.refused(ask(eligible={"roles": ["viewer"]}), "payload.eligible.roles_not_known")
        revised = ask()
        revised["type"] = "request.revised"
        revised["payload"] = {"question": "Which one, now?"}
        self.refused(revised, "request_id_not_valid")
        revised["payload"]["request_id"] = "req_" + "0" * 26
        self.check(revised)


class SignerTest(unittest.TestCase):
    def test_sign_verify_rotate(self):
        with tempfile.TemporaryDirectory() as d:
            signer = S.Signer(os.path.join(d, "key"))
            with self.assertRaises(S.NoKey):
                signer.sign({"v": 1})
            write_key(os.path.join(d, "key"))
            resolution = {"v": 1, "request_id": "req_x", "choice": "house"}
            sig = signer.sign(resolution)
            keys = signer.public_keys()
            self.assertEqual(len(keys), 1)
            self.assertTrue(S.verify_resolution(resolution, sig, keys))
            self.assertFalse(S.verify_resolution({**resolution, "choice": "none"}, sig, keys))
            old_public = keys[0]
            # Rotation: a new key, and the old public key published beside it.
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            import base64
            with open(os.path.join(d, "previous.pem"), "wb") as handle:
                handle.write(Ed25519PublicKey.from_public_bytes(base64.b64decode(old_public[8:])).public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
            os.utime(os.path.join(d, "key"), (1, 1))
            write_key(os.path.join(d, "key"))
            rotated = S.Signer(os.path.join(d, "key"), os.path.join(d, "previous.pem"))
            self.assertEqual(rotated.public_keys()[1], old_public)
            self.assertTrue(S.verify_resolution(resolution, sig, rotated.public_keys()), "an old resolution still checks during the rotation")
            self.assertFalse(S.verify_resolution(resolution, sig, rotated.public_keys()[:1]))


class NoticeWordsTest(unittest.TestCase):
    def test_quiet_hours(self):
        prefs = {"quiet": {"from": "22:00", "to": "07:00", "tz": "America/Los_Angeles"}}
        late = datetime(2026, 11, 28, 7, 30, tzinfo=timezone.utc)      # 23:30 the day before in Los Angeles
        until = S.quiet_until(prefs, late)
        self.assertEqual(until, datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc))
        self.assertIsNone(S.quiet_until(prefs, datetime(2026, 11, 28, 20, 0, tzinfo=timezone.utc)))
        self.assertIsNone(S.quiet_until({"quiet": None}, late))

    def test_because_lines_are_fixed_templates(self):
        prefs = {"quiet": {"from": "22:00", "to": "07:00", "tz": "America/Los_Angeles"}}
        line = S.because_line("request", prefs, short_id="Q-41", category="money", cost={"amount_minor": 2400, "currency": "usd"},
                              expires_at=datetime(2026, 11, 28, 17, 0, tzinfo=timezone.utc))
        self.assertEqual(line, "Q-41 needs you: money, $24.00 · expires 09:00 PST")
        self.assertEqual(S.because_line("result", {}, short_session="GS-214", how="merged"), "GS-214 finished: merged")
        self.assertLessEqual(len(S.because_line("request", {}, short_id="Q-1", category="x" * 500, cost=None, expires_at=datetime.now(timezone.utc))), 160)

    def test_prefs_shape(self):
        S.check_prefs({"quiet": {"from": "22:00", "to": "07:00", "tz": "America/Los_Angeles"}, "completions": "digest", "digest_at": "08:00"})
        for bad in ({"quiet": {"from": "22:00", "to": "07:00", "tz": "Mars/Base"}}, {"completions": "loud"}, {"lock_screen": "full"},
                    {"digest_at": "8am"}, {"extra": 1}, {"quiet": {"from": "22:00", "to": "22:00", "tz": "UTC"}}):
            with self.assertRaises(S.Invalid, msg=bad):
                S.check_prefs(bad)


class ScopeTest(unittest.TestCase):
    def test_either_scope_makes_a_reader_and_neither_does_not(self):
        cfg = S.parse_config(json.dumps({"tenants": {"bromigos": {"members": []}}, "writers": {}}))
        jwks = S.Jwks(lambda: KEYS.jwks, 3600, 86400, 30)
        import time
        for scopes in (("lab:read",), ("ghosts:answer",), ANSWER):
            claims = S.verify_reader(KEYS.token(scp=scopes), jwks, cfg, time.time())
            self.assertEqual(S.scopes_of(claims), frozenset(scopes))
        with self.assertRaises(S.Refused):
            S.verify_reader(KEYS.token(scp=("openid",)), jwks, cfg, time.time())


# ------------------------------------------------------------------ with a database

@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
def pass_on(case, request, kind="for_a_person", version=1, **more) -> dict:
    """The lead's word on a ghost's question: passed on to a person, unless `kind` says otherwise."""
    headers = {"authorization": f"Bearer {case.tokens['writer_lead_bromigos']}", "session-tenant": "bromigos"}
    body = {"schema": 1, "request_id": request["request_id"], "version": version, "kind": kind, "why": "A line of why.", **more}
    status, answer, *_ = case.writer.handle("POST", "/v1/questions/answer", headers, "192.0.2.5", json.dumps(body).encode())
    case.assertEqual(status, 200, answer)
    return answer


class RequestCase(DatabaseCase):
    def ghost_post(self, events, anchor=ANCHOR, tenant="bromigos"):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": tenant, "session-anchor": anchor}
        status, answer, *_ = self.writer.handle("POST", "/v1/append", headers, "192.0.2.3", json.dumps({"schema": 1, "events": events}).encode())
        return status, answer

    def open_request(self, key, anchor=ANCHOR, **kwargs) -> dict:
        status, answer = self.ghost_post([ask(key=key, anchor=anchor, **kwargs)], anchor=anchor)
        self.assertEqual(status, 200, answer)
        receipt = answer["receipts"][0]
        self.assertEqual(receipt["status"], "appended", receipt)
        return receipt

    def answer(self, ref, choice="house", version=1, sub=OWNER, key=None, scopes=ANSWER, surface="phone", tenant="bromigos"):
        body = json.dumps({"schema": 1, "version": version, "choice": choice, "note": None, "answer_key": key or os.urandom(16).hex(),
                           "device": {"id": "pixel-1", "surface": surface}}).encode()
        answer = self.reader.handle("POST", f"/v1/t/{tenant}/requests/{ref}/answer", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scopes)}"},
                                    "192.0.2.2", body)
        return answer[0], answer[1]

    def put(self, path, data, sub=OWNER, scopes=ANSWER, method="PUT"):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scopes)}"}, "192.0.2.2", json.dumps(data).encode())
        return answer[0], answer[1]

    def get_as(self, path, sub=OWNER, scopes=("openid", "lab:read")):
        return self.get(path, token=KEYS.token(sub=sub, scp=scopes))

    def events_of(self, session_id, kind=None):
        page = self.store.events(tenant_of(self.config), session_id, 0, 500)
        return [e for e in page["events"] if kind is None or e["type"] == kind]


class GhostTest(RequestCase):
    def test_kept_for_life_seats_unknown_and_correction(self):
        anchor = "github:42#5001"
        session_id = ids.session_id(ids.tenant_id("bromigos"), anchor)

        def assigned(key, ghost, seat=None, version="a" * 40):
            payload = {"id": ghost, "roster": "public", "assigned_by": "registry", "identity_version": version, **({"seat": seat} if seat else {})}
            return fleet_event(type_="ghost.assigned", key=key, anchor=anchor, payload=payload)

        status, answer = self.post([assigned("5001/1", "builder")])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        self.assertEqual(self.store.session(tenant_of(self.config), session_id)["ghost"],
                         {"id": "builder", "roster": "public", "assigned_by": "registry", "identity_version": "a" * 40})
        # The same key again: a repeat. Another value: kept, not written.
        self.assertEqual(self.post([assigned("5001/1", "builder")])[1]["receipts"][0]["status"], "duplicate")
        kept = self.post([assigned("5001/2", "designer")])[1]["receipts"][0]
        self.assertEqual((kept["status"], kept["ghost"]), ("kept", "builder"))
        # A review seat: an event, never the session's ghost.
        self.assertEqual(self.post([assigned("5001/3", "gatekeeper", seat="gate")])[1]["receipts"][0]["status"], "appended")
        self.assertEqual(self.store.session(tenant_of(self.config), session_id)["ghost"]["id"], "builder")
        # Not in the public index: refused, at every layer that sees it.
        refused = self.post([assigned("5001/4", "not_a_public_ghost")])[1]["receipts"][0]
        self.assertEqual((refused["status"], refused["reason"]), ("refused", "unknown_ghost"))
        # A correction with a newer identity version is the one way to change it.
        newer = {"id": "designer", "roster": "public", "assigned_by": "pin", "identity_version": "b" * 40}
        same_version = dict(newer, identity_version="a" * 40)
        bad = fleet_event(type_="correction", key="5001/5", anchor=anchor, parent_seq=2,
                          payload={"field": "ghost", "value": json.dumps(same_version), "why": "the roster changed"})
        self.assertEqual(self.post([bad])[1]["receipts"][0]["reason"], "ghost_correction_not_valid")
        good = fleet_event(type_="correction", key="5001/6", anchor=anchor, parent_seq=2,
                           payload={"field": "ghost", "value": json.dumps(newer), "why": "the roster changed"})
        self.assertEqual(self.post([good])[1]["receipts"][0]["status"], "appended")
        status, row = self.get(f"/v1/t/bromigos/sessions/{session_id}")
        self.assertEqual(row["ghost"], newer)

    def test_an_old_roster_id_is_written_as_its_cast_ghost(self):
        """During the move (docs/ghosts.md, "Moving to the cast") a writer still
        sending an old roster id gets the cast ghost of its old role."""
        anchor = "github:42#5002"
        session_id = ids.session_id(ids.tenant_id("bromigos"), anchor)
        payload = {"id": "fandroid", "roster": "public", "assigned_by": "registry", "identity_version": "a" * 40}
        status, answer = self.post([fleet_event(type_="ghost.assigned", key="5002/1", anchor=anchor, payload=payload)])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        self.assertEqual(self.store.session(tenant_of(self.config), session_id)["ghost"]["id"], "builder")


class RequestLifecycleTest(RequestCase):
    def test_open_repeat_and_the_reserved_line(self):
        # The same event twice (built once: its times are to the second, so
        # building it again could make another event with the same key).
        event = ask(key="open-1")
        first = self.ghost_post([event])[1]["receipts"][0]
        self.assertEqual(first["status"], "appended", first)
        self.assertRegex(first["short_id"], r"^Q-[0-9]+$")
        self.assertEqual(first["request_id"], ids.request_id(ids.tenant_id("bromigos"), first["session_id"], "ghost|run/555.1/open-1"))
        again = self.ghost_post([event])[1]["receipts"][0]
        self.assertEqual((again["status"], again["request_id"], again["short_id"]), ("duplicate", first["request_id"], first["short_id"]))
        refused = self.ghost_post([ask(key="money-1", category="money")])[1]["receipts"][0]
        self.assertEqual((refused["status"], refused["reason"]), ("refused", "reserved_refuses_choose"))
        reserved = self.open_request("money-2", category="money", options=RESERVED_OPTIONS, cost={"amount_minor": 2400, "currency": "USD"})
        status, record = self.get(f"/v1/t/bromigos/requests/{reserved['short_id']}")
        self.assertEqual((record["reserved"], record["eligible"], record["eligible_me"]), (True, {"roles": ["owner"], "subs": []}, True))
        self.assertNotIn("choose", [o["kind"] for o in record["options"]])
        self.assertEqual(self.get_as(f"/v1/t/bromigos/requests/{reserved['short_id']}", sub=MEMBER)[1]["eligible_me"], False)
        # The database holds the same line, whatever the code above says.
        import psycopg
        conn = self.connect()
        try:
            with self.assertRaises(psycopg.Error):
                with conn.transaction():
                    S.as_tenant(conn, ids.tenant_id("bromigos"))
                    conn.execute("UPDATE request SET options = %s WHERE tenant_id = %s AND id = %s",
                                 (json.dumps([{"id": "buy", "kind": "choose", "label": "Buy"}, RESERVED_OPTIONS[1]]), ids.tenant_id("bromigos"),
                                  reserved["request_id"]))
        finally:
            conn.close()

    def test_a_grant_writes_only_its_own_anchor_as_a_ghost(self):
        status, answer = self.ghost_post([ask(key="other", anchor="github:42#4343")], anchor=ANCHOR)
        self.assertEqual(answer["receipts"][0]["reason"], "anchor_not_for_this_grant")
        not_ghost = ask(key="actor")
        not_ghost["actor"] = {"kind": "planner", "id": "tick"}
        self.assertEqual(self.ghost_post([not_ghost])[1]["receipts"][0]["reason"], "actor_not_for_this_writer")
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos"}
        self.assertEqual(self.writer.handle("POST", "/v1/append", headers, "x", json.dumps({"schema": 1, "events": [ask()]}).encode())[0], 403)
        headers["session-tenant"] = "nobody"
        headers["session-anchor"] = ANCHOR
        self.assertEqual(self.writer.handle("POST", "/v1/append", headers, "x", json.dumps({"schema": 1, "events": [ask()]}).encode())[0], 403)
        # The relay and the lead may not use the ghost's routes, nor it theirs.
        relay = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        self.assertEqual(self.writer.handle("GET", "/v1/ghost/inbox", relay, "x")[0], 403)
        self.assertEqual(self.writer.handle("GET", "/v1/resolutions", {**headers, "session-tenant": "bromigos"}, "x")[0], 403)

    def test_a_note_is_at_most_what_the_tool_says_and_a_longer_one_is_told_so(self):
        """2026-12-17: `answer_request` takes 500 characters; the store refused about 470 with a bare 400."""
        ref = self.open_request("note-length", anchor="github:42#4811")["request_id"]

        def send(note):
            body = {"schema": 1, "version": 1, "choice": "house", "note": note, "answer_key": os.urandom(16).hex(), "device": {"id": "x", "surface": "cli"}}
            return self.reader.handle("POST", f"/v1/t/bromigos/requests/{ref}/answer", {"authorization": f"Bearer {KEYS.token(sub=OWNER, scp=ANSWER)}"},
                                      "192.0.2.2", json.dumps(body).encode())[:2]
        status, answer = send("word " * 101 + "end")
        self.assertEqual((status, answer["error"]["code"]), (400, "note_too_long"))
        self.assertEqual(answer["error"]["message"], "a note is at most 500 characters; this one is 508")
        note = ("word " * 100)[:499] + "s"
        self.assertEqual(send(note)[0], 200)
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, tenant_of(self.config).id)
            (kept,) = conn.execute("SELECT payload->>'note' FROM event WHERE tenant_id = %s AND type = 'request.answered' ORDER BY tenant_seq DESC LIMIT 1",
                                   (tenant_of(self.config).id,)).fetchone()
        self.assertEqual(kept, note, "whole, to the lead")

    def test_every_refusal_of_an_answer_says_why(self):
        ref = self.open_request("refusals", anchor="github:42#4812")["request_id"]
        good = {"schema": 1, "version": 1, "choice": "house", "note": None, "answer_key": "a" * 32, "device": {"id": "x", "surface": "cli"}}

        def send(body, sub=OWNER, at=ref):
            return self.reader.handle("POST", f"/v1/t/bromigos/requests/{at}/answer", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=ANSWER)}"},
                                      "192.0.2.2", json.dumps(body).encode())[:2]
        for body, field in ((dict(good, version=0), "version"), (dict(good, choice="No such!"), "choice"), (dict(good, note=7), "note"), (dict(good, note="x" * 501), "note"),
                            (dict(good, answer_key="k"), "answer_key"), (dict(good, device={"id": "a b", "surface": "cli"}), "device"), (dict(good, choices=[]), "choices"),
                            (dict(good, more=1), "more")):
            status, answer = send(body)
            self.assertEqual((status, answer["field"]), (400, field), answer)
            self.assertGreater(len(answer["say"]), 15)
        self.assertEqual(send(dict(good, note="x" * 501))[1]["limit"], 500)
        for status, body, sub, at in ((400, dict(good, choice="nothing"), OWNER, ref), (409, dict(good, version=9), OWNER, ref), (404, good, OWNER, "Q-99999")):
            got, answer = send(body, sub, at)
            self.assertEqual((got, answer["say"].endswith(".")), (status, True), answer)
        self.assertEqual(send(good)[0], 200, "and a good one is taken")

    def test_answer_signed_repeated_raced_and_refused(self):
        req = self.open_request("answer-1")
        ref = req["short_id"]
        self.assertEqual(self.answer(ref, scopes=("openid", "lab:read"))[1]["error"]["code"], "scope_missing")
        self.assertEqual(self.answer(ref, sub=STRANGER)[0], 404)
        self.assertEqual(self.answer(ref, sub=OUTSIDER, tenant="example-co")[0], 404, "another tenant: no oracle")
        self.assertEqual(self.answer(ref, sub=VIEWER)[1]["error"]["code"], "not_eligible")
        self.assertEqual(self.answer(ref, choice="nope")[0], 400)
        self.assertEqual(self.answer(ref, version=2)[1]["current_version"], 1)
        key = os.urandom(16).hex()
        status, applied = self.answer(ref, key=key)
        self.assertEqual((status, applied["status"]), (200, "applied"), applied)
        resolution, sig = applied["resolution"], applied["sig"]
        self.assertEqual((resolution["choice"], resolution["option_kind"], resolution["answered_by"], resolution["role"], resolution["via"]),
                         ("house", "choose", OWNER, "owner", "phone"))
        status, keys = self.reader.handle("GET", "/v1/keys", {}, "x")[:2]
        self.assertTrue(S.verify_resolution(resolution, sig, keys["resolution"]))
        # A retry after a timeout: the first receipt, and still one event.
        status, again = self.answer(ref, key=key)
        self.assertEqual((again["status"], again["resolution"], again["sig"]), ("duplicate", resolution, sig))
        status, late = self.answer(ref, sub=COFOUNDER)
        self.assertEqual((status, late["error"]["code"], late["resolution"]["choice_label"], late["resolution"]["via"]), (409, "already_answered", "House track", "phone"))
        answered = self.events_of(req["session_id"], "request.answered")
        self.assertEqual(len(answered), 1)
        self.assertEqual(answered[0]["seq"], resolution["event"]["seq"])
        status, record = self.get(f"/v1/t/bromigos/requests/{req['request_id']}")
        self.assertEqual((record["state"], record["resolution"], record["sig"]), ("answered", resolution, sig))

    def test_two_answers_at_once_exactly_one_wins(self):
        for round_ in range(3):
            req = self.open_request(f"race-{round_}", anchor=f"github:42#{4500 + round_}")
            results, barrier = [], threading.Barrier(2)

            def go(sub, choice):
                barrier.wait()
                results.append(self.answer(req["short_id"], sub=sub, choice=choice))

            threads = [threading.Thread(target=go, args=(OWNER, "house")), threading.Thread(target=go, args=(COFOUNDER, "none"))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(sorted(status for status, _ in results), [200, 409], results)
            loser = next(body for status, body in results if status == 409)
            winner = next(body for status, body in results if status == 200)
            self.assertEqual(loser["resolution"]["choice"], winner["resolution"]["choice"])
            self.assertEqual(len(self.events_of(req["session_id"], "request.answered")), 1)

    def test_a_revision_takes_a_fresh_expiry_even_once_its_first_one_has_passed(self):
        # Asked six days ago with its expiry already past (the clock has not run): a revision sets a new expiry
        # by the rule for a new request, up to 7 days from now, not from when it was first asked.
        req = self.open_request("fresh-1")
        conn = self.connect()
        try:
            with conn.transaction():
                S.as_tenant(conn, ids.tenant_id("bromigos"))
                conn.execute("UPDATE request SET created_at = now() - interval '6 days', expires_at = now() - interval '1 second' "
                             "WHERE tenant_id = %s AND id = %s", (ids.tenant_id("bromigos"), req["request_id"]))
        finally:
            conn.close()
        fresh = S.iso((datetime.now(timezone.utc) + timedelta(seconds=S.MAX_REQUEST_SECONDS - 3600)).replace(microsecond=0))
        revised = ask(key="fresh-1-v2")
        revised["type"] = "request.revised"
        revised["payload"] = {"request_id": req["request_id"], "question": "Which track, now that the cut is shorter?", "expires_at": fresh}
        receipt = self.ghost_post([revised])[1]["receipts"][0]
        self.assertEqual(receipt["status"], "appended", receipt)
        shown = self.get(f"/v1/t/bromigos/requests/{req['short_id']}")[1]
        self.assertEqual((shown["version"], shown["state"]), (2, "open"))
        self.assertEqual(S.parse_time(shown["expires_at"]), S.parse_time(fresh))
        self.assertEqual(S.Clock(self.store, self.connect, log=lambda **f: None).tick()["expired"], 0, "not expired: its new time is ahead")
        # Still no further ahead than a new request may be.
        beyond = ask(key="fresh-1-v3")
        beyond["type"] = "request.revised"
        beyond["payload"] = {"request_id": req["request_id"], "question": "Which track, now?",
                             "expires_at": S.iso((datetime.now(timezone.utc) + timedelta(seconds=S.MAX_REQUEST_SECONDS + 3600)).replace(microsecond=0))}
        self.assertEqual(self.ghost_post([beyond])[1]["receipts"][0]["reason"], "request_expiry_not_valid")

    def test_revision_withdrawal_and_expiry(self):
        req = self.open_request("rev-1")
        revised = ask(key="rev-1-v2")
        revised["type"] = "request.revised"
        revised["payload"] = {"request_id": req["request_id"], "question": "Which track, now that the cut is shorter?"}
        receipt = self.ghost_post([revised])[1]["receipts"][0]
        self.assertEqual(receipt["status"], "appended", receipt)
        self.assertEqual(self.answer(req["short_id"], version=1)[1]["error"]["code"], "stale_version")
        self.assertEqual(self.get(f"/v1/t/bromigos/requests/{req['short_id']}")[1]["version"], 2)
        # A revision may not make a reserved request approvable.
        to_money = ask(key="rev-1-v3")
        to_money["type"] = "request.revised"
        to_money["payload"] = {"request_id": req["request_id"], "category": "money"}
        self.assertEqual(self.ghost_post([to_money])[1]["receipts"][0]["reason"], "reserved_refuses_choose")
        # Withdrawn by its ghost; nobody can answer it then.
        gone = self.open_request("wd-1")
        withdraw = ask(key="wd-1-x")
        withdraw["type"] = "request.withdrawn"
        withdraw["payload"] = {"request_id": gone["request_id"], "why": "found the answer in the brief"}
        self.assertEqual(self.ghost_post([withdraw])[1]["receipts"][0]["status"], "appended")
        self.assertEqual(self.answer(gone["short_id"])[1]["error"]["code"], "withdrawn")
        # Expiry only ever holds: the clock writes request.expired, a late answer is refused.
        late = self.open_request("exp-1")
        conn = self.connect()
        try:
            with conn.transaction():
                S.as_tenant(conn, ids.tenant_id("bromigos"))
                conn.execute("UPDATE request SET expires_at = now() - interval '1 second' WHERE tenant_id = %s AND id = %s",
                             (ids.tenant_id("bromigos"), late["request_id"]))
        finally:
            conn.close()
        self.assertEqual(self.answer(late["short_id"])[1]["error"]["code"], "expired", "past its time even before the clock ran")
        done = S.Clock(self.store, self.connect, log=lambda **f: None).tick()
        self.assertGreaterEqual(done["expired"], 1)
        self.assertEqual(self.get(f"/v1/t/bromigos/requests/{late['short_id']}")[1]["state"], "expired")
        self.assertEqual(len(self.events_of(late["session_id"], "request.expired")), 1)
        self.assertEqual(S.Clock(self.store, self.connect, log=lambda **f: None).tick()["expired"], 0, "once")
        self.assertEqual(self.answer(late["short_id"])[1]["error"]["code"], "expired")

    def test_the_ghost_reads_its_answer_and_the_lead_reads_resolutions(self):
        anchor = "github:42#4600"
        req = self.open_request("inbox-1", anchor=anchor)
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": anchor}
        status, page = self.writer.handle("GET", "/v1/ghost/inbox?after=0&wait=0", headers, "x")[:2]
        self.assertEqual((status, page["resolutions"]), (200, []))
        applied = self.answer(req["short_id"])[1]
        status, page = self.writer.handle("GET", "/v1/ghost/inbox?after=0&wait=3", headers, "x")[:2]
        (mine,) = page["resolutions"]
        self.assertEqual((mine["state"], mine["choice"], mine["resolution"], mine["sig"]), ("answered", "house", applied["resolution"], applied["sig"]))
        other = dict(headers, **{"session-anchor": "github:42#4601"})
        self.assertEqual(self.writer.handle("GET", "/v1/ghost/inbox?after=0", other, "x")[1]["resolutions"], [], "another anchor sees nothing of it")
        lead = {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}"}
        status, page = self.writer.handle("GET", "/v1/resolutions?after=0", lead, "x")[:2]
        found = [r for r in page["resolutions"] if r["request"]["request_id"] == req["request_id"]]
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["request"]["anchor"], found[0]["request"]["continue"], found[0]["request"]["category"], found[0]["request"]["choice_label"]),
                         (anchor, True, "direction", "House track"))
        self.assertRegex(found[0]["request"]["short_session"], r"^GS-[0-9]+$")
        self.assertTrue(S.verify_resolution(found[0]["resolution"], found[0]["sig"], self.store.signer.public_keys()))
        self.assertEqual(self.writer.handle("GET", f"/v1/resolutions?after={page['next']}", lead, "x")[1]["resolutions"], [])

    def test_the_lead_may_ask(self):
        event = ask(key="lead")
        event["session"] = {"anchor": "lead:" + "c" * 32, "kind": "fleet_task"}
        event["actor"] = {"kind": "lead", "id": "lead"}
        event["source"] = {"adapter": "lead", "key": "ask/" + "d" * 32}
        status, answer = self.post([event], writer="writer_lead_bromigos", tenant=None)
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)

    def test_the_bridge_relays_only_its_owners_eligible_answers(self):
        req = self.open_request("bridge-1", category="money", options=RESERVED_OPTIONS)
        headers = {"authorization": f"Bearer {self.tokens['writer_bridge']}"}

        def relay(**body):
            data = {"schema": 1, "on_behalf_of": OWNER, "request_id": req["request_id"], "version": 1, "choice": "owner", "answer_key": os.urandom(16).hex(),
                    "via": "watch", "device": {"id": "watch-1"}, "evidence": {"room": "!lab:example.org", "event_id": "$abc"}, **body}
            return self.writer.handle("POST", "/v1/relay/answer", headers, "x", json.dumps(data).encode())[:2]

        self.assertEqual(relay(on_behalf_of=COFOUNDER)[0], 403, "not the configured owner")
        self.assertEqual(relay(via="sms")[0], 400)
        status, applied = relay()
        self.assertEqual((status, applied["resolution"]["via"], applied["resolution"]["relayed_by"], applied["resolution"]["option_kind"]),
                         (200, "watch", "bridge", "owner_does_it"), applied)
        (event,) = [e for e in self.events_of(req["session_id"], "request.answered") if e["payload"]["request_id"] == req["request_id"]]
        self.assertEqual(event["payload"]["evidence"], {"room": "!lab:example.org", "event_id": "$abc"})
        member_ask = self.open_request("bridge-2", eligible={"roles": ["member"], "subs": []})
        status, refused = relay(request_id=member_ask["request_id"], choice="house")
        self.assertEqual((status, refused["error"]["code"]), (403, "not_eligible"))
        relay_token = {"authorization": f"Bearer {self.tokens['writer_bridge']}", "session-tenant": "bromigos"}
        self.assertEqual(self.writer.handle("POST", "/v1/append", relay_token, "x", json.dumps({"schema": 1, "events": [ask()]}).encode())[0], 403)


class PeopleTest(RequestCase):
    def test_read_place_presence_and_preferences(self):
        anchor = "github:42#4700"
        session_id = self.open_request("people-1", anchor=anchor)["session_id"]
        self.assertEqual(self.put(f"/v1/t/bromigos/sessions/{session_id}/seen", {"seq": 1, "device": "pixel-1"})[1]["seen_seq"], 1)
        self.assertEqual(self.put(f"/v1/t/bromigos/sessions/{session_id}/seen", {"seq": 999})[1]["seen_seq"], 2, "never past the end")
        self.assertEqual(self.put(f"/v1/t/bromigos/sessions/{session_id}/seen", {"seq": 1})[1]["seen_seq"], 2, "never back")
        self.assertEqual(self.put(f"/v1/t/bromigos/sessions/{session_id}/seen", {"seq": 1}, sub=VIEWER)[0], 403)
        self.assertEqual(self.put(f"/v1/t/bromigos/sessions/{session_id}/seen", {"seq": 1}, scopes=("lab:read",))[0], 403)
        self.assertEqual(self.put("/v1/t/bromigos/sessions/ses_" + "0" * 26 + "/seen", {"seq": 1})[0], 404)
        rows = {r["session_id"]: r for r in self.get("/v1/t/bromigos/sessions?limit=200")[1]["sessions"]}
        self.assertEqual((rows[session_id]["seen_seq"], rows[session_id]["open_requests"]), (2, 1))
        self.assertEqual(self.get_as(f"/v1/t/bromigos/sessions/{session_id}", sub=COFOUNDER)[1]["seen_seq"], 0, "my place is mine")
        self.assertEqual(len(self.events_of(session_id)), 2, "a read place is never an event")
        status, presence = self.put("/v1/me/presence", {"device": "pixel-1", "surface": "phone", "active": True}, method="POST")
        self.assertEqual(status, 200)
        self.assertEqual(self.put("/v1/me/presence", {"device": "x", "surface": "phone"}, sub=VIEWER, method="POST")[0], 403)
        self.assertEqual(self.put("/v1/me/presence", {"device": "x", "surface": "fax"}, method="POST")[0], 400)
        prefs = {"quiet": {"from": "22:00", "to": "07:00", "tz": "America/Los_Angeles"}, "completions": "digest", "critical_through_quiet": False,
                 "digest_at": "08:00"}
        status, got = self.put("/v1/me/notify", {"tenants": {"bromigos": prefs}})
        self.assertEqual((status, got["tenants"]["bromigos"]["completions"]), (200, "digest"))
        self.assertEqual(self.get("/v1/me/notify")[1]["tenants"]["bromigos"]["quiet"], prefs["quiet"])
        self.assertEqual(self.put("/v1/me/notify", {"tenants": {"example-co": prefs}})[0], 404)
        self.assertEqual(self.put("/v1/me/notify", {"tenants": {"bromigos": {"completions": "loud"}}})[0], 400)
        self.assertEqual(self.put("/v1/me/notify", {"tenants": {"bromigos": prefs}}, sub=VIEWER)[0], 403)
        self.put("/v1/me/notify", {"tenants": {"bromigos": {}}})


class NoticeTest(RequestCase):
    def make(self):
        return S.NoticeMaker(self.config, self.pool, log=lambda **f: None)

    def notices(self, sub=OWNER, after=0):
        return self.get_as(f"/v1/me/notices?after={after}", sub=sub)[1]["notices"]

    def test_requests_results_seen_quiet_and_presence(self):
        maker = self.make()
        maker.process(tenant_of(self.config))
        start = {sub: (self.notices(sub)[-1]["notice_seq"] if self.notices(sub) else 0) for sub in (OWNER, COFOUNDER, MEMBER, VIEWER)}
        self.put("/v1/me/notify", {"tenants": {"bromigos": {}}}, sub=OWNER)
        self.put("/v1/me/notify", {"tenants": {"bromigos": {"quiet": {"from": "00:00", "to": "23:59", "tz": "UTC"}}}}, sub=COFOUNDER)
        self.put("/v1/me/presence", {"device": "desk", "surface": "desktop"}, sub=MEMBER, method="POST")
        anchor = "github:42#4800"
        req = self.open_request("notice-1", anchor=anchor, category="money", options=RESERVED_OPTIONS, cost={"amount_minor": 2400, "currency": "USD"})
        maker.process(tenant_of(self.config))
        (shown,) = [n for n in self.notices(OWNER, start[OWNER]) if n["request_id"] == req["request_id"]]
        self.assertEqual((shown["action"], shown["priority"], shown["deliver"], shown["lock_text"]), ("show", "request", "banner", "A shift needs you"))
        self.assertTrue(shown["because"].startswith(f"{req['short_id']} needs you: money, $24.00 · expires "), shown["because"])
        self.assertNotIn("soundtrack", shown["because"], "the ghost's words never make the line")
        self.assertEqual(shown["open"], f"/c/bromigos/s/{req['session_id']}/request/{req['request_id']}")
        (held,) = [n for n in self.notices(COFOUNDER, start[COFOUNDER]) if n["request_id"] == req["request_id"]]
        self.assertEqual(held["deliver"], "held", "quiet hours hold even a request")
        self.assertEqual([n for n in self.notices(MEMBER, start[MEMBER]) if n["request_id"] == req["request_id"]], [], "reserved: owners only")
        # An answer retracts it for everyone.
        self.answer(req["short_id"], choice="owner")
        maker.process(tenant_of(self.config))
        for sub in (OWNER, COFOUNDER):
            last = [n for n in self.notices(sub, start[sub]) if n["request_id"] == req["request_id"]][-1]
            self.assertEqual(last["action"], "retract", sub)
        # A member looking at a screen gets a card, once the lead passed the question on.
        ordinary = self.open_request("notice-2", anchor=anchor)
        pass_on(self, ordinary)
        maker.process(tenant_of(self.config))
        (card,) = [n for n in self.notices(MEMBER, start[MEMBER]) if n["request_id"] == ordinary["request_id"]]
        self.assertEqual(card["deliver"], "card")
        # A finished session the owner asked for; read on one device, retracted on the others; the co-founder's stays.
        merged = fleet_event(type_="pr.merged", key="pr/42/77/merged", anchor=anchor, payload={"repo": "app", "issue": 4800, "pr": 77})
        merged["source"] = {"adapter": "gh-pr", "key": "pr/42/77/merged"}
        self.post([merged])
        maker.process(tenant_of(self.config))
        (result,) = [n for n in self.notices(OWNER, start[OWNER]) if n["priority"] == "digest" and n["session_id"] == req["session_id"]]
        self.assertTrue(result["because"].endswith("finished: merged"))
        self.assertEqual(result["deliver"], "held", "a result needs no answer: it waits for the digest, never a banner")
        self.assertIsNotNone(result["hold_until"])
        inbox = self.get(f"/v1/t/bromigos/inbox")[1]
        self.assertIn(req["session_id"], [u["session_id"] for u in inbox["unread"]])
        self.assertIn(ordinary["request_id"], [r["request_id"] for r in inbox["requests"]])
        session = self.store.session(tenant_of(self.config), req["session_id"])
        self.put(f"/v1/t/bromigos/sessions/{req['session_id']}/seen", {"seq": session["last_seq"], "device": "desk"})
        last = [n for n in self.notices(OWNER, start[OWNER]) if n["collapse_key"] == f"bromigos/{req['session_id']}"][-1]
        self.assertEqual(last["action"], "retract")
        self.assertNotIn(req["session_id"], [u["session_id"] for u in self.get("/v1/t/bromigos/inbox")[1]["unread"]])
        cofounder_inbox = self.get_as("/v1/t/bromigos/inbox", sub=COFOUNDER)[1]
        self.assertIn(req["session_id"], [u["session_id"] for u in cofounder_inbox["unread"]], "the other founder's unread stays")
        self.assertIn(ordinary["request_id"], [r["request_id"] for r in self.get_as("/v1/t/bromigos/inbox", sub=COFOUNDER)[1]["requests"]],
                      "and the open request stays")
        # A notice read already makes none.
        third = self.open_request("notice-3", anchor="github:42#4801")
        pass_on(self, third)
        self.put(f"/v1/t/bromigos/sessions/{third['session_id']}/seen", {"seq": 99}, sub=MEMBER)
        maker.process(tenant_of(self.config))
        self.assertEqual([n for n in self.notices(MEMBER, start[MEMBER]) if n["request_id"] == third["request_id"]], [])
        # The bridge's notices: its configured owner's only.
        status, page = self.service.handle("GET", "/v1/svc/notices?after=0", {"authorization": f"Bearer {self.tokens['reader_bridge']}"}, "x")[:2]
        self.assertEqual(status, 200)
        self.assertTrue(page["notices"])
        self.assertEqual({n["sub"] for n in page["notices"]}, {OWNER})

    def test_held_notices_are_delivered_when_the_hold_ends(self):
        maker = self.make()
        self.put("/v1/me/notify", {"tenants": {"bromigos": {"quiet": {"from": "00:00", "to": "23:59", "tz": "UTC"}}}}, sub=OWNER)
        req = self.open_request("hold-1", anchor="github:42#4900")
        pass_on(self, req)
        maker.process(tenant_of(self.config))
        (held,) = [n for n in self.notices() if n["request_id"] == req["request_id"]]
        self.assertEqual(held["deliver"], "held")
        clock = S.Clock(self.store, self.connect, log=lambda **f: None, clock=lambda: datetime.now(timezone.utc) + timedelta(days=1))
        self.assertGreaterEqual(clock.tick()["released"], 1)
        released = [n for n in self.notices(after=held["notice_seq"]) if n["request_id"] == req["request_id"]]
        self.assertEqual((released[0]["action"], released[0]["deliver"]), ("update", "banner"))
        self.put("/v1/me/notify", {"tenants": {"bromigos": {}}}, sub=OWNER)


class ServicePortTest(RequestCase):
    def svc(self, path, token="reader_board"):
        return self.service.handle("GET", path, {"authorization": f"Bearer {self.tokens[token]}"}, "x")[:2]

    def test_board_and_bridge_read_and_nothing_else(self):
        req = self.open_request("svc-1", anchor="github:42#5100", detail="internal pricing notes")
        status, page = self.svc("/v1/t/bromigos/sessions")
        self.assertEqual(status, 200)
        row = next(r for r in page["sessions"] if r["session_id"] == req["session_id"])
        self.assertEqual((row["open_requests"], row["seen_seq"]), (1, None))
        self.assertIn("sources", page)
        status, record = self.svc(f"/v1/t/bromigos/requests/{req['short_id']}")
        self.assertEqual((status, record["detail"], record["eligible_me"]), (200, None, False), "no detail, never eligible")
        self.assertEqual(self.get(f"/v1/t/bromigos/requests/{req['short_id']}")[1]["detail"], "internal pricing notes", "a member sees it")
        self.assertEqual(self.svc(f"/v1/t/bromigos/sessions/{req['session_id']}/events")[0], 200)
        self.assertEqual(self.svc("/v1/t/bromigos/changes?after=0")[0], 200)
        self.assertEqual(self.svc("/v1/t/bromigos/requests")[0], 200)
        self.assertEqual(self.svc("/v1/svc/notices?after=0")[0], 404, "the board reads no notices")
        self.assertEqual(self.svc("/v1/t/bromigos/inbox")[0], 404)
        self.assertEqual(self.svc("/v1/t/example-co/sessions")[0], 404)
        self.assertEqual(self.svc("/v1/t/bromigos/sessions", token="writer_broker")[0], 401, "a writer's token reads nothing here")
        bad = self.service.handle("GET", "/v1/t/bromigos/sessions", {"authorization": f"Bearer {KEYS.token()}"}, "x")
        self.assertEqual(bad[0], 401, "a person's token is not a service reader's")
        self.assertEqual(self.service.handle("POST", f"/v1/t/bromigos/requests/{req['short_id']}/answer", {}, "x", b"{}")[0], 405)
        self.assertEqual(self.service.handle("PUT", f"/v1/t/bromigos/sessions/{req['session_id']}/seen", {}, "x", b"{}")[0], 405)
        # The board's token on the people's port: 401.
        people = self.reader.handle("GET", "/v1/t/bromigos/sessions", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "x")
        self.assertEqual(people[0], 401)
        # A rotated token file stops the old token at once.
        old = self.tokens["reader_board"]
        path = os.path.join(self.dir.name, "reader_board")
        with open(path, "w") as handle:
            handle.write("r" * 43 + "\n")
        try:
            self.assertEqual(self.service.handle("GET", "/v1/t/bromigos/sessions", {"authorization": f"Bearer {old}"}, "x")[0], 401)
        finally:
            with open(path, "w") as handle:
                handle.write(old + "\n")


class RowSecurityTest(RequestCase):
    def test_the_new_tables_keep_tenants_apart(self):
        import psycopg

        self.open_request("rls-1", anchor="github:42#5200")
        status, answer = self.ghost_post([ask(key="rls-x", anchor="github:42#5202")], anchor="github:42#5202", tenant="example-co")
        self.assertEqual(answer["receipts"][0]["status"], "appended")
        S.NoticeMaker(self.config, self.pool, log=lambda **f: None).process(tenant_of(self.config))
        tables = ("request", "answer_key", "reader_cursor", "presence", "notify_pref", "notice", "notice_cursor")
        conn = self.connect()
        try:
            with conn.transaction():
                conn.execute("SET LOCAL ROLE sessions_app")
                for table in tables:
                    self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
            with conn.transaction():
                S.as_tenant(conn, ids.tenant_id("example-co"))
                for table in tables:
                    rows = conn.execute(f"SELECT DISTINCT tenant_id FROM {table}").fetchall()
                    self.assertTrue(all(row[0] == ids.tenant_id("example-co") for row in rows), table)
                self.assertEqual(conn.execute("SELECT count(*) FROM request").fetchone()[0], 1)
            for table in tables:
                with self.assertRaises(psycopg.Error, msg=table):
                    with conn.transaction():
                        S.as_tenant(conn, ids.tenant_id("bromigos"))
                        conn.execute(f"DELETE FROM {table}")
            with self.assertRaises(psycopg.Error):
                with conn.transaction():
                    S.as_tenant(conn, ids.tenant_id("bromigos"))
                    conn.execute("INSERT INTO notice (tenant_id, sub, collapse_key, action, priority, deliver, because, open_path, lock_text, source_seq) "
                                 "VALUES (%s, 'x', 'k', 'show', 'request', 'banner', 'b', '/', 'A shift needs you', 1)", (ids.tenant_id("example-co"),))
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
