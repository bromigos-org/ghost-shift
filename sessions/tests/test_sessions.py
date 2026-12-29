"""The session store's tests.

The first part needs nothing but the store's dependencies (psycopg,
cryptography): ids, configuration, what a writer may send, the readers'
tokens. The second needs a Postgres it may make databases and roles in:
SESSIONS_TEST_DSN, a superuser's connection string (in CI, the workflow's
service container; on a workstation, a throwaway container). Without it
those tests are skipped, and CI fails if they were (`SESSIONS_REQUIRE_DB`).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402

from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402,F401
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature  # noqa: E402

DSN = os.environ.get("SESSIONS_TEST_DSN", "")
REQUIRE_DB = os.environ.get("SESSIONS_REQUIRE_DB") == "1"
REQUEST_ID = "0123456789abcdef0123456789abcdef"
OTHER_REQUEST = "fedcba9876543210fedcba9876543210"
OWNER, STRANGER, OUTSIDER = "uid-owner-0001", "uid-stranger-0002", "uid-example-co-0003"
COFOUNDER, MEMBER, VIEWER = "uid-cofounder-0004", "uid-member-0005", "uid-viewer-0006"
# As the lab's chart lists them during the move (lab-infra session-store ghostIds): the cast's ids and the old roster ids it maps.
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "ghosts", "cast.json"), encoding="utf-8") as _cast:
    _CAST = json.load(_cast)
GHOST_IDS = sorted({g["id"] for g in _CAST["ghosts"]} | {"fandroid", "koschei", "tsarina", "revolver_lynx"})
TOKEN_FILES = ("writer_broker", "writer_broker_one", "writer_lead_bromigos", "writer_broker_ghosts", "writer_bridge", "reader_board", "reader_bridge",
               "writer_publisher", "writer_connect", "writer_rounds_bromigos", "writer_rounds_example_co", "introspect_key")


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


class Keys:
    """An RSA and a P-256 key, their JWKS, and tokens signed with them."""

    def __init__(self):
        self.rsa = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.ec = ec.generate_private_key(ec.SECP256R1())
        numbers = self.rsa.public_key().public_numbers()
        point = self.ec.public_key().public_numbers()
        self.jwks = json.dumps({"keys": [
            {"kty": "RSA", "kid": "r1", "use": "sig", "alg": "RS256", "n": b64url(numbers.n.to_bytes(256, "big")), "e": b64url(numbers.e.to_bytes(3, "big"))},
            {"kty": "EC", "kid": "e1", "use": "sig", "alg": "ES256", "crv": "P-256", "x": b64url(point.x.to_bytes(32, "big")),
             "y": b64url(point.y.to_bytes(32, "big"))},
        ]}).encode()

    def token(self, sub=OWNER, scp=("openid", "lab:read"), iss=S.ISSUER, exp_in=600, alg="RS256", kid=None, **extra) -> str:
        now = int(time.time())
        header = {"alg": alg, "kid": kid or ("r1" if alg == "RS256" else "e1"), "typ": "JWT"}
        claims = {"iss": iss, "sub": sub, "exp": now + exp_in, "iat": now - 5, "scp": list(scp), "client_id": "bromigos-cli", **extra}
        signed = f"{b64url(json.dumps(header).encode())}.{b64url(json.dumps(claims).encode())}".encode()
        if alg == "RS256":
            signature = self.rsa.sign(signed, padding.PKCS1v15(), hashes.SHA256())
        else:
            r, s = decode_dss_signature(self.ec.sign(signed, ec.ECDSA(hashes.SHA256())))
            signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        return f"{signed.decode()}.{b64url(signature)}"


KEYS = Keys()


def config(token_dir: str) -> S.Config:
    return S.parse_config(json.dumps({
        "tenants": {
            "bromigos": {"members": [{"sub": OWNER, "role": "owner"}, {"sub": COFOUNDER, "role": "owner"}, {"sub": MEMBER, "role": "member"},
                                     {"sub": VIEWER, "role": "viewer"}]},
            "example-co": {"members": [{"sub": OUTSIDER, "role": "member"}]},
        },
        "writers": {
            "broker": {"profile": "relay", "token_file": f"{token_dir}/writer_broker", "tenants": ["bromigos", "example-co"]},
            "broker-one": {"profile": "relay", "token_file": f"{token_dir}/writer_broker_one", "tenants": ["bromigos"]},
            "lead-bromigos": {"profile": "lead", "token_file": f"{token_dir}/writer_lead_bromigos", "tenants": ["bromigos"]},
            "broker-ghosts": {"profile": "ghost", "token_file": f"{token_dir}/writer_broker_ghosts", "tenants": ["bromigos", "example-co"]},
            "bridge": {"profile": "bridge", "token_file": f"{token_dir}/writer_bridge", "tenants": ["bromigos"], "subs": [OWNER]},
            "publisher": {"profile": "publisher", "token_file": f"{token_dir}/writer_publisher", "tenants": ["bromigos", "example-co"]},
            "connect": {"profile": "connect", "token_file": f"{token_dir}/writer_connect", "tenants": ["bromigos"]},
        },
        "readers": {
            "board": {"profile": "board", "token_file": f"{token_dir}/reader_board", "tenants": ["bromigos"]},
            "bridge": {"profile": "bridge", "token_file": f"{token_dir}/reader_bridge", "tenants": ["bromigos"], "subs": [OWNER]},
        },
        "ghost_ids": GHOST_IDS,
        "resolution_key_file": f"{token_dir}/resolution_key",
        "introspect": {"key_file": f"{token_dir}/introspect_key"},
        "publish": {"public_base": "https://proof.example.org"},
    }))


def write_key(path: str):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    with open(path, "wb") as handle:
        handle.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return key


def fleet_event(type_="attempt.started", key="1001/2001", anchor=f"github:42#7", kind="fleet_task", payload=None, **more) -> dict:
    event = {
        "type": type_,
        "session": {"anchor": anchor, "kind": kind, "title": "Fix the parser on empty input", "display": "bromigos-org/app#7",
                    "url": "https://github.com/bromigos-org/app/issues/7"},
        "occurred_at": "2026-11-28T10:00:00Z",
        "actor": {"kind": "planner", "id": "tick"},
        "source": {"adapter": "gh-ledger", "key": key},
        "class": "index",
        "payload": payload if payload is not None else {"repo": "app", "issue": 7, "mode": "new", "run_id": 555},
    }
    event.update(more)
    return event


# ------------------------------------------------------------------ no database

class IdsTest(unittest.TestCase):
    def test_shapes_and_determinism(self):
        tenant = ids.tenant_id("bromigos")
        self.assertRegex(tenant, r"^tnt_[0-9a-hjkmnp-tv-z]{26}$")
        self.assertEqual(tenant, ids.tenant_id("bromigos"))
        self.assertNotEqual(tenant, ids.tenant_id("example-co"))
        session = ids.session_id(tenant, "github:42#7")
        self.assertTrue(ids.ID_RE.fullmatch(session) and session.startswith("ses_"))
        # Another tenant, the same anchor: another session.
        self.assertNotEqual(session, ids.session_id(ids.tenant_id("example-co"), "github:42#7"))
        self.assertTrue(ids.random_id("ses").startswith("ses_"))
        self.assertNotEqual(ids.random_id("ses"), ids.random_id("ses"))

    def test_the_derivation_is_the_documented_one(self):
        # base32(SHA-256("<type>.v1|" + tenant + "|" + anchor))[:26], Crockford, lower case.
        digest = hashlib.sha256(b"ses.v1|tnt_x|lead:" + REQUEST_ID.encode()).digest()
        bits = "".join(f"{byte:08b}" for byte in digest)[:130]
        expected = "ses_" + "".join(ids.ALPHABET[int(bits[i:i + 5], 2)] for i in range(0, 130, 5))
        self.assertEqual(ids.session_id("tnt_x", f"lead:{REQUEST_ID}"), expected)

    def test_anchors(self):
        for good in (f"lead:{REQUEST_ID}", "plane:0d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e", "github:1475073738#12", "assistant:vector",
                     "brodec:desk-1/0192f0a1-2b3c-7d4e-8f90-a1b2c3d4e5f6", "claude:desk-1/0d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e"):
            self.assertTrue(ids.valid_anchor(good), good)
        for bad in ("lead:XYZ", "github:app#12", "github:0#1", "plane:PROJ-1", "", None, "assistant:other", "github:1#2 "):
            self.assertFalse(ids.valid_anchor(bad), bad)


class ConfigTest(unittest.TestCase):
    def test_coordination_binds_a_lead_to_exactly_one_owner(self):
        data = {"tenants": {"bromigos": {"members": [{"sub": OWNER, "role": "owner"}, {"sub": MEMBER, "role": "member"}]}},
                "writers": {"lead": {"profile": "lead", "token_file": "/writer", "tenants": ["bromigos"], "subs": [OWNER]}}}
        self.assertEqual(S.parse_config(json.dumps(data)).writers[0].subs, (OWNER,))
        for subs in ([], [MEMBER], [OWNER, MEMBER], [OUTSIDER]):
            data["writers"]["lead"]["subs"] = subs
            with self.assertRaises(S.ConfigError):
                S.parse_config(json.dumps(data))
        del data["writers"]["lead"]["subs"]
        self.assertEqual(S.parse_config(json.dumps(data)).writers[0].subs, ())

    def test_parses(self):
        with tempfile.TemporaryDirectory() as d:
            c = config(d)
        self.assertEqual(sorted(c.tenants), ["bromigos", "example-co"])
        self.assertEqual(c.tenants["bromigos"].id, ids.tenant_id("bromigos"))
        self.assertEqual(c.tenants["bromigos"].retention["sensitive_days"], 90)

    def test_refuses(self):
        def bad(data):
            with self.assertRaises(S.ConfigError):
                S.parse_config(json.dumps(data))
        bad({"tenants": {}, "writers": {}})
        bad({"tenants": {"Bad Slug": {}}, "writers": {}})
        bad({"tenants": {"a": {}}, "writers": {}, "extra": 1})
        bad({"tenants": {"a": {"members": [{"sub": "x", "role": "admin"}]}}, "writers": {}})
        bad({"tenants": {"a": {}}, "writers": {"w": {"profile": "relay", "token_file": "rel/path", "tenants": ["a"]}}})
        bad({"tenants": {"a": {}}, "writers": {"w": {"profile": "relay", "token_file": "/t", "tenants": ["b"]}}})
        bad({"tenants": {"a": {}, "b": {}}, "writers": {"w": {"profile": "lead", "token_file": "/t", "tenants": ["a", "b"]}}})
        bad({"tenants": {"a": {"retention": {"index_days": 0}}}, "writers": {}})


    def test_the_gateway_for_ones_own_computers(self):
        data = {"tenants": {"a": {"members": [{"sub": OWNER, "role": "owner"}]}}, "writers": {}}
        self.assertIsNone(S.parse_config(json.dumps(data)).own_gateway, "nobody is given it unless it is set")
        good = {"url": "https://lab.example/gateway/v1", "key_file": "/own/gateway_key", "subs": [OWNER]}
        kept = S.parse_config(json.dumps({**data, "own_gateway": good})).own_gateway
        self.assertEqual((kept.url, kept.key_file, kept.subs), (good["url"], good["key_file"], frozenset([OWNER])))
        for change in ({"url": "http://lab.example/v1"}, {"url": "https://lab.example/v1/"}, {"key_file": "rel/path"}, {"subs": []}, {"subs": "everyone"}, {"more": 1}):
            with self.assertRaises(S.ConfigError, msg=str(change)):
                S.parse_config(json.dumps({**data, "own_gateway": {**good, **change}}))


class CheckEventTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.config = config(self.dir.name)
        self.tenant = self.config.tenants["bromigos"]
        self.relay = next(w for w in self.config.writers if w.name == "broker")
        self.lead = next(w for w in self.config.writers if w.name == "lead-bromigos")

    def tearDown(self):
        self.dir.cleanup()

    def refused(self, event, writer=None, reason=None):
        with self.assertRaises(S.Invalid) as caught:
            S.check_event(event, self.tenant, writer or self.relay)
        if reason:
            self.assertIn(reason, caught.exception.reason)

    def test_a_good_event(self):
        event = S.check_event(fleet_event(), self.tenant, self.relay)
        self.assertEqual(event.session_id, ids.session_id(self.tenant.id, "github:42#7"))
        self.assertEqual(event.event_id, ids.event_id(self.tenant.id, "gh-ledger", "1001/2001"))
        self.assertRegex(event.digest, r"^[0-9a-f]{64}$")

    def test_a_linear_tickets_reference_is_a_ref_the_store_takes(self):
        base = fleet_event()
        ref = dict(base, type="ref.added", source={"adapter": "gh-ledger", "key": "1001/2001/item"},
                   payload={"provider": "linear", "native_kind": "ref", "native_id": "ENG-1911", "display": "ENG-1911",
                            "url": "https://linear.app/acme/issue/ENG-1911", "confidence": "exact"})
        self.assertEqual(S.check_event(ref, self.tenant, self.relay).payload["provider"], "linear")
        self.refused(dict(ref, payload={**ref["payload"], "provider": "jira"}), reason="ref_provider_not_known")

    def test_the_lead_s_goals_card_is_a_request_the_store_takes(self):
        # lead/goaling.py builds the card that asks the owner's yes to a goals
        # draft; it must pass the store's own checks for the lead's writer.
        import importlib.util
        spec = importlib.util.spec_from_file_location("goaling", os.path.join(os.path.dirname(os.path.dirname(HERE)), "lead", "goaling.py"))
        goaling = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(goaling)
        preview = {"kind": "goals", "summary": "add an objective: A weekly retro of the engine.", "company": "bromigos"}
        card = goaling.card_event("bromigos", "0" * 32, preview, {"repo": "agents", "number": 14}, "2026-11-29T18:00:00Z", "2026-12-06T18:00:00Z")
        event = S.check_event(card, self.tenant, self.lead)
        self.assertEqual((event.payload["category"], event.payload["eligible"]["roles"]), ("direction", ["owner"]))

    def test_every_class_the_tick_holds_a_ticket_in_is_a_held_class_the_store_takes(self):
        """A state.changed event's `held.class` is one of the tick's classes
        (agentlib/held.py CLASSES). `needs-lane` was missing here, so every
        card held for a lane its ticket needs was refused (2026-12-11)."""
        from agentlib import held as heldmod
        self.assertEqual(sorted(set(heldmod.CLASSES) - set(S.HELD_CLASSES)), [])
        sid = ids.session_id(self.tenant.id, "github:42#7")
        for n, cls in enumerate(("needs-lane", "queued-slots")):
            event = fleet_event(type_="state.changed", source={"adapter": "feed", "key": f"state/{sid}/{str(n) * 64}"}, actor={"kind": "system", "id": "tick"},
                                payload={"repo": "app", "issue": 7, "lane": "waiting", "phrase": "Not started", "plain": "Not started.",
                                         "held": {"class": cls, "words": "its lane lacks what it needs", "who": "builder"}})
            self.assertEqual(S.check_event(event, self.tenant, self.relay).payload["held"]["class"], cls)
        self.refused(fleet_event(type_="state.changed", source={"adapter": "feed", "key": f"state/{sid}/{'f' * 64}"}, actor={"kind": "system", "id": "tick"},
                                 payload={"repo": "app", "issue": 7, "lane": "waiting", "held": {"class": "no-such-class", "who": "system"}}))

    def test_the_digest_ignores_key_order(self):
        one = fleet_event(payload={"repo": "app", "issue": 7})
        two = fleet_event(payload={"issue": 7, "repo": "app"})
        self.assertEqual(S.check_event(one, self.tenant, self.relay).digest, S.check_event(two, self.tenant, self.relay).digest)

    def test_closed_vocabulary(self):
        self.refused(fleet_event(type_="message.sent"), reason="type_not_known")
        self.refused(fleet_event(type_="session.opened"), reason="type_not_known")
        self.refused(fleet_event(payload={"body": "the whole issue body"}), reason="payload_key_not_allowed")
        self.refused(fleet_event(extra=1), reason="event_key_not_allowed")

    def test_profiles(self):
        # The relay cannot open the assistant session or use the lead's keys.
        self.refused(fleet_event(anchor="assistant:vector", kind="assistant"), reason="anchor_not_for_this_writer")
        self.refused(fleet_event(source={"adapter": "lead", "key": "intake/x"}), reason="source_not_for_this_writer")
        # The lead cannot write fleet ledgers or GitHub anchors.
        lead_event = fleet_event(anchor=f"lead:{REQUEST_ID}", type_="intake.received", payload={"quote": "fix it"}, source={"adapter": "gh-ledger", "key": "1/2"})
        self.refused(lead_event, writer=self.lead, reason="source_not_for_this_writer")
        self.refused(fleet_event(), writer=self.lead, reason="anchor_not_for_this_writer")
        ok = fleet_event(anchor=f"lead:{REQUEST_ID}", type_="intake.received", payload={"quote": "fix it"}, source={"adapter": "lead", "key": "intake/$evt:1"})
        ok["class"] = "sensitive"
        S.check_event(ok, self.tenant, self.lead)

    def test_shapes(self):
        self.refused(fleet_event(session={"anchor": "github:42#7", "kind": "fleet_task", "id": ids.session_id("tnt_other", "github:42#7")}),
                     reason="session_id_does_not_match_anchor")
        self.refused(fleet_event(occurred_at="yesterday"), reason="occurred_at_not_a_time")
        self.refused(fleet_event(source={"adapter": "gh-ledger", "key": "not/a/key"}), reason="source_not_for_this_writer")
        S.check_event(fleet_event(type_="ref.added", key="11/22/ref", payload={"provider": "github", "native_kind": "issue", "native_id": "42#7"}),
                      self.tenant, self.relay)
        self.refused(fleet_event(source={"adapter": "gh-ledger", "key": "11/22/Ref"}), reason="source_not_for_this_writer")
        self.refused(fleet_event(type_="correction", payload={"reason": "fixed upstream"}), reason="correction_needs_parent_seq")
        self.refused(fleet_event(payload={"repo": "x" * 101}), reason="too_long")
        self.refused(fleet_event(**{"class": "secret"}), reason="class_not_known")
        feed = fleet_event(type_="state.changed", payload={"lane": "working"},
                           source={"adapter": "feed", "key": f"state/{ids.session_id(self.tenant.id, 'github:1#1')}/{'a' * 64}"})
        self.refused(feed, reason="feed_key_names_another_session")

    def test_cleaning(self):
        token = "ghp_" + "a" * 36
        event = S.check_event(fleet_event(type_="attempt.finished", payload={"summary": f"done\x07 with {token}\nnext line", "repo": "app\nx"}),
                              self.tenant, self.relay)
        self.assertNotIn(token, event.payload["summary"])
        self.assertIn("[REDACTED_GITHUB_TOKEN]", event.payload["summary"])
        self.assertNotIn("\x07", event.payload["summary"])
        self.assertEqual(event.payload["repo"], "app x")

    def test_the_shift_shapes(self):
        """What the phone and the watch read (brodec docs/ARCHITECTURE.md, "The shift")."""
        quota = fleet_event(type_="state.changed", payload={"lane": "waiting", "phrase": "Held for account 2's window", "next_actor": "quota",
                                                            "until": "2026-11-28T15:00:00Z"},
                            source={"adapter": "feed", "key": f"state/{ids.session_id(self.tenant.id, 'github:42#7')}/{'b' * 64}"})
        self.assertEqual(S.check_event(quota, self.tenant, self.relay).payload["until"], "2026-11-28T15:00:00Z")
        quota["payload"]["next_actor"] = "someone"
        self.refused(quota, reason="next_actor_not_known")
        quota["payload"].update(next_actor="quota", until="soon")
        self.refused(quota, reason="until_not_a_time")
        receipt = fleet_event(type_="receipt.published", payload={
            "delivered": "The parser takes empty input.", "release": "pending",
            "verification": [{"key": "gate", "outcome": "passed", "words": "The gate reviewer approved with low risk", "detail": None}],
            "not_verified": [{"what": "Windows paths", "why": "no runner", "by": "system"}],
            "found_not_fixed": [{"what": "a flaky test"}], "decisions": [{"what": "kept the API", "why": "callers", "undo": "revert"}],
            "measurement": {"state": "pending", "metric": "p95 parse time"}})
        self.assertEqual(S.check_event(receipt, self.tenant, self.relay).payload["verification"][0]["outcome"], "passed")
        receipt["payload"]["verification"][0]["outcome"] = "probably"
        self.refused(receipt, reason="outcome_not_known")
        receipt["payload"]["verification"] = [{"key": "gate", "outcome": "passed", "body": "x"}]
        self.refused(receipt, reason="key_not_allowed")
        verdict = fleet_event(type_="review.verdict", payload={"reviewer": "gate", "round": 2, "verdict": "approve", "risk": "low", "note": "fine"})
        self.assertEqual(S.check_event(verdict, self.tenant, self.relay).payload["round"], 2)

    def test_capabilities(self):
        good = {"screen": {"state": "unavailable", "say": "Screen isn't recorded for fleet runs.", "open": None},
                "diff": {"state": "elsewhere", "say": "In the pull request.", "open": "https://github.com/bromigos-org/app/pull/9"}}
        event = fleet_event()
        event["session"]["capabilities"] = good
        self.assertEqual(S.check_event(event, self.tenant, self.relay).capabilities["screen"]["state"], "unavailable")
        event["session"]["capabilities"] = {"screen": {"state": "maybe", "say": "", "open": None}}
        self.refused(event, reason="capability_state_not_known")


class ReaderTokenTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.config = config(self.dir.name)
        self.jwks = S.Jwks(lambda: KEYS.jwks, 3600, 86400, 30)

    def tearDown(self):
        self.dir.cleanup()

    def verify(self, token):
        return S.verify_reader(token, self.jwks, self.config, time.time())

    def test_good_tokens(self):
        self.assertEqual(self.verify(KEYS.token())["sub"], OWNER)
        self.assertEqual(self.verify(KEYS.token(alg="ES256"))["sub"], OWNER)

    def test_refused(self):
        cases = {
            "wrong_issuer": KEYS.token(iss="https://evil.example/"),
            "expired": KEYS.token(exp_in=-3600),
            "scope_missing": KEYS.token(scp=("openid",)),
            "unknown_key": KEYS.token(kid="nope"),
            "alg_mismatch": KEYS.token(kid="e1"),
        }
        for reason, token in cases.items():
            with self.assertRaises(S.Refused) as caught:
                self.verify(token)
            self.assertEqual(caught.exception.reason, reason)
        head, body, _sig = KEYS.token().split(".")
        none = f"{b64url(json.dumps({'alg': 'none', 'kid': 'r1'}).encode())}.{body}."
        with self.assertRaises(S.Refused):
            self.verify(none)
        tampered_claims = json.loads(base64.urlsafe_b64decode(body + "=="))
        tampered_claims["sub"] = "someone-else"
        with self.assertRaises(S.Refused) as caught:
            self.verify(f"{head}.{b64url(json.dumps(tampered_claims).encode())}.{_sig}")
        self.assertEqual(caught.exception.reason, "bad_signature")

    def test_stale_keys_stop_after_max_stale(self):
        now = [0.0]
        calls = []

        def fetch():
            calls.append(1)
            if len(calls) > 1:
                raise OSError("down")
            return KEYS.jwks

        jwks = S.Jwks(fetch, ttl=60, max_stale=100, refetch=5, clock=lambda: now[0])
        self.assertIsNotNone(jwks.key("r1"))
        now[0] = 120          # stale, refresh fails, still within max_stale
        self.assertIsNotNone(jwks.key("r1"))
        now[0] = 200          # past ttl + max_stale
        with self.assertRaises(S.Unavailable):
            jwks.key("r1")


class QueryTest(unittest.TestCase):
    def test_query(self):
        self.assertEqual(S._query("after=3&limit=10", {"after", "limit"}), {"after": "3", "limit": "10"})
        self.assertIsNone(S._query("after=3&after=4", {"after"}))
        self.assertIsNone(S._query("other=1", {"after"}))
        self.assertEqual(S._number("12", 0, 100, 5), 12)
        self.assertIsNone(S._number("012", 0, 100, 5))
        self.assertIsNone(S._number("1000", 0, 100, 5))


# ------------------------------------------------------------------ with a database

def _superuser():
    import psycopg

    return psycopg.connect(DSN, autocommit=True)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class DatabaseCase(unittest.TestCase):
    """A fresh database per test class, owned by the login role `sessions`,
    with `sessions_app` as the chart's first-start script makes them."""

    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        cls.dbname = f"sessions_test_{uuid.uuid4().hex[:12]}"
        cls.password = uuid.uuid4().hex
        with _superuser() as su:
            if not su.execute("SELECT 1 FROM pg_roles WHERE rolname = 'sessions_app'").fetchone():
                su.execute("CREATE ROLE sessions_app NOLOGIN")
            if su.execute("SELECT 1 FROM pg_roles WHERE rolname = 'sessions'").fetchone():
                su.execute(psycopg.sql.SQL("ALTER ROLE sessions LOGIN PASSWORD {}").format(psycopg.sql.Literal(cls.password)))
            else:
                su.execute(psycopg.sql.SQL("CREATE ROLE sessions LOGIN PASSWORD {}").format(psycopg.sql.Literal(cls.password)))
            su.execute("GRANT sessions_app TO sessions")
            su.execute(psycopg.sql.SQL("CREATE DATABASE {} OWNER sessions").format(psycopg.sql.Identifier(cls.dbname)))
        parts = conninfo_to_dict(DSN)
        parts.update(dbname=cls.dbname, user="sessions", password=cls.password)
        cls.conninfo = make_conninfo(**parts)
        cls.dir = tempfile.TemporaryDirectory()
        cls.tokens = {}
        for name in TOKEN_FILES:
            cls.tokens[name] = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
            with open(os.path.join(cls.dir.name, name), "w") as handle:
                handle.write(cls.tokens[name] + "\n")
        write_key(os.path.join(cls.dir.name, "resolution_key"))
        cls.config = config(cls.dir.name)
        cls.logs = []
        cls.connect = staticmethod(S.connect_factory(cls.conninfo))
        conn = cls.connect()
        try:
            S.check_roles(conn)
            cls.version = S.migrate(conn, log=lambda **f: cls.logs.append(f))
            S.seed(conn, cls.config, log=lambda **f: cls.logs.append(f))
        finally:
            conn.close()
        cls.pool = S.Pool(cls.connect)
        cls.store = S.Store(cls.config, cls.pool, log=lambda **f: cls.logs.append(f))
        cls.store.screens.keep = 0      # a test reads right after it wrote, often past the ports (test_shared_screens.py tests the keeping)
        cls.notifier = S.Notifier(cls.connect, log=lambda **f: cls.logs.append(f), changed=cls.store.screens.changed)
        threading.Thread(target=cls.notifier.run, daemon=True).start()
        cls.jwks = S.Jwks(lambda: KEYS.jwks, 3600, 86400, 30)
        cls.writer = S.WriterPort(cls.store, cls.config, log=lambda **f: cls.logs.append(f))
        cls.reader = S.ReaderPort(cls.store, cls.config, cls.jwks, cls.notifier, log=lambda **f: cls.logs.append(f), sleep=lambda _s: None)
        cls.service = S.ServicePort(cls.store, cls.config, cls.notifier, log=lambda **f: cls.logs.append(f), sleep=lambda _s: None)
        cls.writer.sleep = lambda _s: None

    @classmethod
    def tearDownClass(cls):
        import psycopg

        cls.notifier.stop.set()
        cls.pool.close()
        time.sleep(0.2)
        with _superuser() as su:
            su.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (cls.dbname,))
            su.execute(psycopg.sql.SQL("DROP DATABASE IF EXISTS {}").format(psycopg.sql.Identifier(cls.dbname)))
        cls.dir.cleanup()

    def post(self, events, writer="writer_broker", tenant="bromigos", raw=None):
        headers = {"authorization": f"Bearer {self.tokens[writer]}"}
        if tenant is not None:
            headers["session-tenant"] = tenant
        body = raw if raw is not None else json.dumps({"schema": 1, "events": events}).encode()
        status, answer, *_ = self.writer.handle("POST", "/v1/append", headers, "192.0.2.1", body)
        return status, answer

    def get(self, path, token=None, headers=None):
        answer = self.reader.handle("GET", path, {"authorization": f"Bearer {token or KEYS.token()}", **(headers or {})}, "192.0.2.2")
        if isinstance(answer, S.Stream):
            return 200, answer
        return answer[0], answer[1]


# The schema version the store migrates to: the newest migration's number,
# read from the files. It was a pinned number here and in sessions.yml, so
# every new migration needed an edit to two files no ghost may change
#. AppendTest checks that migrate() really reaches it.
SCHEMA_VERSION = max(int(n[:3]) for n in os.listdir(S.MIGRATIONS) if re.fullmatch(r"[0-9]{3}_[a-z0-9_]{1,60}\.sql", n))


class MigrationFiles(unittest.TestCase):
    """Two migrations with one number clash in the merge queue, not here:
    each file has its own number, and the image's smoke step (sessions.yml)
    reads the newest from the files instead of pinning one. No database."""

    def test_each_number_once_and_the_newest_pinned(self):
        names = sorted(n for n in os.listdir(S.MIGRATIONS) if n.endswith(".sql"))
        for name in names:
            self.assertRegex(name, r"^[0-9]{3}_[a-z0-9_]{1,60}\.sql$", "a name migrate() reads")
        numbers = [int(n[:3]) for n in names]
        shared = sorted({n for n in numbers if numbers.count(n) > 1})
        self.assertEqual(shared, [], "migrations sharing a number: renumber the newer one, after reserving in the team's list of reserved migration numbers")
        self.assertEqual(max(numbers), SCHEMA_VERSION, "the newest migration is the schema version")
        workflow = os.path.join(os.path.dirname(S.__file__), "..", ".github", "workflows", "sessions.yml")
        if os.path.exists(workflow):
            with open(workflow, encoding="utf-8") as handle:
                text = handle.read()
            pins = re.findall(r'"status":"ok",(?:"database":"ok",)?"schema":([0-9]+)', text)
            self.assertEqual(pins, [], "the image smoke step pins no schema number: it reads the newest migration's")
            self.assertIn("ls sessions/migrations", text, "the image smoke step reads the schema from the migration files")
            self.assertIn('\\"schema\\":$schema,', text, "the readiness check compares against that schema")


class AppendTest(DatabaseCase):
    def test_migrations_and_seed(self):
        self.assertEqual(self.version, SCHEMA_VERSION)
        conn = self.connect()
        try:
            # Again: nothing to do, and the same version.
            self.assertEqual(S.migrate(conn, log=lambda **f: None), SCHEMA_VERSION)
        finally:
            conn.close()

    def test_a_changed_migration_stops_the_store(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(S.MIGRATIONS, "001_init.sql"), "rb") as handle:
                text = handle.read()
            with open(os.path.join(d, "001_init.sql"), "wb") as handle:
                handle.write(text + b"\n-- edited\n")
            conn = self.connect()
            try:
                with self.assertRaises(RuntimeError):
                    S.migrate(conn, d, log=lambda **f: None)
            finally:
                conn.close()

    def test_open_append_duplicate_conflict(self):
        anchor = "github:42#100"
        first = fleet_event(key="1001/100", anchor=anchor)
        status, answer = self.post([first])
        self.assertEqual(status, 200, answer)
        receipt = answer["receipts"][0]
        self.assertEqual((receipt["status"], receipt["seq"]), ("appended", 2))   # seq 1 is session.opened
        session_id = receipt["session_id"]
        self.assertEqual(session_id, ids.session_id(ids.tenant_id("bromigos"), anchor))
        # The same delivery again: the original receipt, marked duplicate.
        status, again = self.post([first])
        self.assertEqual(status, 200)
        self.assertEqual(again["receipts"][0], {**receipt, "status": "duplicate", "duplicate": True})
        # The same key, other content: refused, 409, logged.
        changed = fleet_event(key="1001/100", anchor=anchor, payload={"repo": "app", "issue": 100, "mode": "fix"})
        status, conflict = self.post([changed])
        self.assertEqual(status, 409)
        self.assertEqual(conflict["receipts"][0]["status"], "conflict")
        self.assertTrue(any(line.get("decision") == "conflict" for line in self.logs))
        page = self.store.events(self.config.tenants["bromigos"], session_id, 0, 50)
        self.assertEqual([e["type"] for e in page["events"]], ["session.opened", "attempt.started"])

    def test_gapless_under_concurrency(self):
        anchor = "github:42#200"
        events = [fleet_event(type_="decision.recorded", key=f"1002/{n + 1}", anchor=anchor, payload={"text": f"decision {n}"}) for n in range(40)]
        threads = [threading.Thread(target=self.post, args=([event],)) for event in events]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        session_id = ids.session_id(ids.tenant_id("bromigos"), anchor)
        page = self.store.events(self.config.tenants["bromigos"], session_id, 0, 500)
        self.assertEqual([e["seq"] for e in page["events"]], list(range(1, 42)))
        tenant_seqs = [e["tenant_seq"] for e in page["events"]]
        self.assertEqual(tenant_seqs, sorted(tenant_seqs))

    def test_state_changed_only_when_it_changed(self):
        anchor = "github:42#300"
        session_id = ids.session_id(ids.tenant_id("bromigos"), anchor)

        def state(lane, phrase):
            digest = hashlib.sha256(f"{lane}|{phrase}|1".encode()).hexdigest()
            return fleet_event(type_="state.changed", anchor=anchor, payload={"lane": lane, "phrase": phrase, "attempt": 1},
                               source={"adapter": "feed", "key": f"state/{session_id}/{digest}"})

        self.assertEqual(self.post([state("working", "Writing the fix")])[1]["receipts"][0]["status"], "appended")
        again = state("working", "Writing the fix")
        again["source"]["key"] = again["source"]["key"][:-1] + ("0" if again["source"]["key"][-1] != "0" else "1")
        self.assertEqual(self.post([again])[1]["receipts"][0]["status"], "unchanged")
        self.assertEqual(self.post([state("review", "Waiting for the reviewer")])[1]["receipts"][0]["status"], "appended")
        found = self.store.session(self.config.tenants["bromigos"], session_id)
        self.assertEqual(found["snapshot"]["lane"], "review")
        # The same state at a later tick (a new time, the same key): unchanged, never a conflict.
        later = state("review", "Waiting for the reviewer")
        later["occurred_at"] = "2026-11-28T10:10:00Z"
        self.assertEqual(self.post([later])[1]["receipts"][0]["status"], "unchanged")
        # Back to a state it was in before, twice: a new event each time, not a conflict.
        for minute in ("20", "40"):
            back = state("working", "Writing the fix")
            back["occurred_at"] = f"2026-11-28T10:{minute}:00Z"
            status, answer = self.post([back])
            self.assertEqual((status, answer["receipts"][0]["status"]), (200, "appended"), answer)
            away = state("review", "Waiting for the reviewer")
            away["occurred_at"] = f"2026-11-28T10:{minute}:30Z"
            self.assertEqual(self.post([away])[1]["receipts"][0]["status"], "appended")
        page = self.store.events(self.config.tenants["bromigos"], session_id, 0, 50)
        lanes = [e["payload"]["lane"] for e in page["events"] if e["type"] == "state.changed"]
        self.assertEqual(lanes, ["working", "review", "working", "review", "working", "review"])
        # How fresh the feed is, for "the feed stopped" against "a read failed".
        sources = {s["adapter"]: s for s in self.store.sessions(self.config.tenants["bromigos"])["sources"]}
        self.assertIsNotNone(sources["feed"]["last_ok_at"])
        self.assertIsNotNone(sources["feed"]["stale_after"])

    def test_the_plain_words_and_the_choices_land_in_the_snapshot(self):
        """docs/ticket-style.md, "Beyond tickets": the feed's everyday sentence,
        what a wait is for and, when a person must choose, the question and
        the choices, kept in the snapshot; a change of words alone is a new
        state."""
        anchor = "github:42#301"
        session_id = ids.session_id(ids.tenant_id("bromigos"), anchor)
        ask = {"question": "What should happen with this ticket?",
               "choices": [{"id": "retry_narrow", "label": "Try again, narrower", "does": "A ghost starts over on the smaller change.", "kind": "retry_narrow"},
                           {"id": "drop", "label": "Drop it", "does": "Nothing more is tried.", "kind": "drop"}]}

        def state(plain, key):
            return fleet_event(type_="state.changed", anchor=anchor, payload={"lane": "needs_you", "phrase": "Stuck", "attempt": 1, "plain": plain, "ask": ask},
                               source={"adapter": "feed", "key": f"state/{session_id}/{key}"})

        self.assertEqual(self.post([state("Reviewed and sent back 2 times, so it stopped for a decision.", "a" * 64)])[1]["receipts"][0]["status"], "appended")
        snap = self.store.session(self.config.tenants["bromigos"], session_id)["snapshot"]
        self.assertEqual((snap["plain"], snap["ask"]), ("Reviewed and sent back 2 times, so it stopped for a decision.", ask))
        self.assertEqual(self.post([state("Reviewed and sent back 3 times, so it stopped for a decision.", "b" * 64)])[1]["receipts"][0]["status"], "appended")
        bad = state("x", "c" * 64)
        bad["payload"]["ask"] = {"question": "q", "choices": [{"id": "x", "label": "x", "does": "x", "kind": "launch"}]}
        self.assertNotEqual(self.post([bad])[1]["receipts"][0]["status"], "appended", "a choice kind no surface knows is refused")

    def test_a_verdicts_readable_points(self):
        point = {"status": "new", "severity": "blocking", "plain": "The lock screen skips a folder with a $ in its path.", "where": "src/lock.rs:41",
                 "detail": "`src/lock.rs:41` skips it."}
        good = fleet_event(type_="review.verdict", key="1001/9001", payload={"repo": "app", "issue": 7, "verdict": "request_changes", "points": [point]})
        self.assertEqual(self.post([good])[1]["receipts"][0]["status"], "appended")
        bad = fleet_event(type_="review.verdict", key="1001/9002", payload={"repo": "app", "issue": 7, "verdict": "request_changes",
                                                                            "points": [dict(point, severity="catastrophic")]})
        self.assertNotEqual(self.post([bad])[1]["receipts"][0]["status"], "appended")
        scored = fleet_event(type_="review.verdict", key="1001/9003", payload={"repo": "app", "issue": 7, "verdict": "request_changes",
                                                                               "points": [dict(point, how_often=4, how_bad=7)]})
        self.assertEqual(self.post([scored])[1]["receipts"][0]["status"], "appended", "a scored point: how often and how bad, 1 to 10")
        wrong = fleet_event(type_="review.verdict", key="1001/9004", payload={"repo": "app", "issue": 7, "verdict": "request_changes",
                                                                              "points": [dict(point, how_often="often")]})
        self.assertNotEqual(self.post([wrong])[1]["receipts"][0]["status"], "appended")

    def test_a_trackers_index_is_no_session_on_a_screen_and_nothing_is_untitled(self):
        tenant = self.config.tenants["bromigos"]
        index = fleet_event(type_="state.changed", anchor="github:42#302", payload={"lane": "working", "phrase": "Writing"},
                            source={"adapter": "feed", "key": "state/x/" + "d" * 64})
        index["session"]["title"] = ""
        self.post([index])
        listed = self.store.sessions(tenant)["sessions"]
        self.assertTrue(all(row["title"] for row in listed), "never an empty title")
        self.assertTrue(all(row["kind"] != "tracker" for row in listed))
        self.assertEqual(S.overview.untitled("interactive", 12), "A working session, GS-12")

    def test_attempts_refs_and_close(self):
        anchor = f"lead:{REQUEST_ID}"
        tenant = self.config.tenants["bromigos"]
        session_id = ids.session_id(tenant.id, anchor)
        intake = fleet_event(type_="intake.received", anchor=anchor, payload={"quote": "fix the parser", "intake_id": "a" * 32},
                             source={"adapter": "lead", "key": "intake/$abc:example.org"})
        intake["class"] = "sensitive"
        intake["session"]["origin"] = "owner"
        intake["session"]["goal_quote"] = "fix the parser"
        intake["actor"] = {"kind": "lead", "id": "lead-bromigos"}
        self.assertEqual(self.post([intake], writer="writer_lead_bromigos", tenant=None)[1]["receipts"][0]["status"], "appended")
        batch = [
            fleet_event(type_="ticket.filed", anchor=anchor, key="1003/1", payload={"source": "lead", "request_id": REQUEST_ID, "repo": "app", "issue": 9}),
            fleet_event(type_="ref.added", anchor=anchor, key="1003/2", payload={"provider": "github", "native_kind": "issue", "native_id": "42#9",
                                                                                 "display": "bromigos-org/app#9", "confidence": "exact"}),
            fleet_event(type_="attempt.started", anchor=anchor, key="1004/1", attempt={"native": "ghrun:777", "mode": "new", "account": "2"},
                        payload={"run_id": 777, "repo": "app", "issue": 9}),
            fleet_event(type_="attempt.finished", anchor=anchor, key="1004/2", attempt={"native": "ghrun:777", "outcome": "pr_opened"},
                        payload={"run_id": 777, "outcome": "pr_opened", "pr": 10}),
            fleet_event(type_="pr.merged", anchor=anchor, payload={"repo": "app", "pr": 10}, source={"adapter": "gh-pr", "key": "pr/42/10/merged"}),
        ]
        status, answer = self.post(batch)
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended"] * 5)
        self.assertEqual({r["session_id"] for r in answer["receipts"]}, {session_id})
        found = self.store.session(tenant, session_id)
        self.assertEqual(found["work"]["origin"], "owner")
        self.assertEqual(found["work"]["goal_quote"], "fix the parser")
        self.assertEqual(len(found["attempts"]), 1)
        self.assertEqual(found["attempts"][0]["outcome"], "pr_opened")
        self.assertIsNotNone(found["closed_at"])
        kinds = {(r["provider"], r["native_kind"]) for r in found["provider_refs"]}
        self.assertEqual(kinds, {("lead", "request"), ("github", "issue"), ("github", "run")})
        for ref in (f"lead:{REQUEST_ID}", "bromigos-org/app#9", found["short_id"], session_id):
            self.assertEqual(self.store.resolve(tenant, ref), session_id, ref)
        # A second session cannot take the same issue: the first mapping stands.
        stolen = fleet_event(type_="ref.added", anchor="github:42#999", key="1003/3",
                             payload={"provider": "github", "native_kind": "issue", "native_id": "42#9"})
        self.assertTrue(self.post([stolen])[1]["receipts"][0].get("ref_conflict"))
        self.assertEqual(self.store.resolve(tenant, "bromigos-org/app#9"), session_id)

    def test_writers_and_tenants(self):
        event = fleet_event(key="1005/1", anchor="github:42#500")
        # A relay writer may write only for its tenants, and must name one.
        self.assertEqual(self.post([event], writer="writer_broker_one", tenant="example-co")[0], 403)
        self.assertEqual(self.post([event], writer="writer_broker_one", tenant=None)[0], 403)
        # A lead may not name another tenant.
        self.assertEqual(self.post([event], writer="writer_lead_bromigos", tenant="example-co")[0], 403)
        # No token, an unknown token.
        self.assertEqual(self.writer.handle("POST", "/v1/append", {}, "x", b"{}")[0], 403)
        self.assertEqual(self.writer.handle("POST", "/v1/append", {"authorization": "Bearer " + "x" * 43}, "x", b"{}")[0], 403)
        # A malformed batch.
        self.assertEqual(self.post([], raw=b'{"schema":1,"events":[],"x":1}')[0], 400)
        self.assertEqual(self.post([], raw=b'{"schema":1,"events":[]}')[0], 400)
        self.assertEqual(self.post([], raw=b'{"schema":1,"schema":1,"events":[{}]}')[0], 400)
        self.assertEqual(self.post([event] * 201)[0], 400)
        # Nothing else on this port.
        self.assertEqual(self.writer.handle("GET", "/v1/append", {}, "x")[0], 405)
        self.assertEqual(self.writer.handle("GET", "/v1/me", {}, "x")[0], 404)
        # The same anchor in two tenants is two sessions.
        a = self.post([event], tenant="bromigos")[1]["receipts"][0]["session_id"]
        b = self.post([event], tenant="example-co")[1]["receipts"][0]["session_id"]
        self.assertNotEqual(a, b)

    def test_row_level_security(self):
        import psycopg

        self.post([fleet_event(key="1006/1", anchor="github:42#600")])
        conn = self.connect()
        try:
            with conn.transaction():
                conn.execute("SET LOCAL ROLE sessions_app")
                # No tenant set: nothing is visible and nothing can be written.
                for table in ("tenant", "member", "work", "session", "attempt", "provider_ref", "event"):
                    self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)
            with self.assertRaises(psycopg.Error):
                with conn.transaction():
                    conn.execute("SET LOCAL ROLE sessions_app")
                    conn.execute("INSERT INTO work (tenant_id, id, origin) VALUES (%s, %s, 'owner')", (ids.tenant_id("bromigos"), ids.random_id("wrk")))
            with self.assertRaises(psycopg.Error):
                with conn.transaction():
                    S.as_tenant(conn, ids.tenant_id("bromigos"))
                    conn.execute("DELETE FROM event")
            with conn.transaction():
                S.as_tenant(conn, ids.tenant_id("example-co"))
                visible = conn.execute("SELECT DISTINCT tenant_id FROM event").fetchall()
                self.assertTrue(all(row[0] == ids.tenant_id("example-co") for row in visible))
        finally:
            conn.close()


class ReaderTest(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.anchor = f"lead:{OTHER_REQUEST}"
        cls.tenant = cls.config.tenants["bromigos"]
        cls.session_id = ids.session_id(cls.tenant.id, cls.anchor)
        events = [fleet_event(type_="decision.recorded", key=f"2001/{n + 1}", anchor=cls.anchor, payload={"text": f"d{n}"}) for n in range(5)]
        events[0]["session"]["display"] = None
        status, answer = DatabaseCase.post(cls, events)
        assert status == 200, answer
        other = fleet_event(key="2002/1", anchor="github:42#1")
        cls.other_session = DatabaseCase.post(cls, [other], tenant="example-co")[1]["receipts"][0]["session_id"]

    def test_auth(self):
        self.assertEqual(self.reader.handle("GET", "/v1/me", {}, "x")[0], 401)
        self.assertEqual(self.get("/v1/me", token=KEYS.token(scp=("openid",)))[0], 401)
        self.assertEqual(self.get("/v1/me", token=KEYS.token(exp_in=-900))[0], 401)
        self.assertEqual(self.reader.handle("POST", "/v1/me", {}, "x")[0], 405)
        self.assertEqual(self.reader.handle("POST", "/v1/append", {}, "x")[0], 404)

    def test_me(self):
        status, answer = self.get("/v1/me")
        self.assertEqual((status, answer["tenants"]), (200, [{"slug": "bromigos", "role": "owner"}]))
        self.assertEqual(self.get("/v1/me", token=KEYS.token(sub=STRANGER))[1]["tenants"], [])

    def test_list_detail_events(self):
        status, answer = self.get("/v1/t/bromigos/sessions")
        self.assertEqual(status, 200)
        row = next(r for r in answer["sessions"] if r["session_id"] == self.session_id)
        self.assertEqual(row["address"], f"bromigos/{self.session_id}")
        self.assertRegex(row["short_id"], r"^GS-[0-9]+$")
        status, detail = self.get(f"/v1/t/bromigos/sessions/{self.session_id}")
        self.assertEqual((status, detail["work"]["title"]), (200, "Fix the parser on empty input"))
        status, page = self.get(f"/v1/t/bromigos/sessions/{self.session_id}/events?after=2&limit=2")
        self.assertEqual([e["seq"] for e in page["events"]], [3, 4])
        self.assertEqual(page["next"], 4)
        status, page = self.get(f"/v1/t/bromigos/sessions/{self.session_id}/events?after=4")
        self.assertEqual(([e["seq"] for e in page["events"]], page["next"]), ([5, 6], None))
        status, resolved = self.get(f"/v1/t/bromigos/resolve?ref=lead:{OTHER_REQUEST}")
        self.assertEqual(resolved["session_id"], self.session_id)
        status, changes = self.get("/v1/t/bromigos/changes?after=0")
        self.assertTrue(any(c["session_id"] == self.session_id for c in changes["changes"]))
        self.assertEqual(self.get("/v1/t/bromigos/sessions?limit=0")[0], 400)
        self.assertEqual(self.get("/v1/t/bromigos/sessions?bogus=1")[0], 400)
        self.assertEqual(self.get("/v1/t/bromigos/sessions/not-an-id")[0], 400)

    def test_cursor(self):
        for n in range(3):
            DatabaseCase.post(self, [fleet_event(key=f"2003/{n + 1}", anchor=f"github:42#{700 + n}")])
        seen, cursor = [], None
        while True:
            status, page = self.get("/v1/t/bromigos/sessions?limit=2" + (f"&cursor={cursor}" if cursor else ""))
            self.assertEqual(status, 200)
            seen += [r["session_id"] for r in page["sessions"]]
            cursor = page["next"]
            if not cursor:
                break
        self.assertEqual(len(seen), len(set(seen)))
        self.assertGreaterEqual(len(seen), 4)

    def test_isolation(self):
        # Not a member, an unknown tenant: both 404.
        self.assertEqual(self.get("/v1/t/example-co/sessions")[0], 404)
        self.assertEqual(self.get("/v1/t/nobody/sessions")[0], 404)
        self.assertEqual(self.get("/v1/t/bromigos/sessions", token=KEYS.token(sub=STRANGER))[0], 404)
        # Another tenant's session id, asked of one's own tenant: 404.
        self.assertEqual(self.get(f"/v1/t/bromigos/sessions/{self.other_session}")[0], 404)
        self.assertEqual(self.get(f"/v1/t/bromigos/sessions/{self.other_session}/events")[0], 404)
        self.assertEqual(self.get(f"/v1/t/bromigos/resolve?ref={self.other_session}")[0], 404)
        # The outsider sees its own and not ours.
        token = KEYS.token(sub=OUTSIDER)
        self.assertEqual(self.get(f"/v1/t/example-co/sessions/{self.other_session}", token=token)[0], 200)
        self.assertEqual(self.get(f"/v1/t/example-co/sessions/{self.session_id}", token=token)[0], 404)

    def test_stream_replays_then_follows(self):
        status, stream = self.get(f"/v1/t/bromigos/sessions/{self.session_id}/stream", headers={"last-event-id": "3"})
        self.assertEqual(status, 200)
        chunks = stream.chunks
        try:
            self.assertEqual(next(chunks), b"retry: 5000\n\n")
            seqs = []
            while len(seqs) < 3:
                chunk = next(chunks).decode()
                seqs.append(int(chunk.split("\n")[0].split(": ")[1]))
            self.assertEqual(seqs, [4, 5, 6])
            later = fleet_event(type_="decision.recorded", key="2001/99", anchor=self.anchor, payload={"text": "later"})
            threading.Timer(0.3, lambda: DatabaseCase.post(self, [later])).start()
            started = time.monotonic()
            chunk = next(chunks).decode()
            self.assertTrue(chunk.startswith("id: 7\nevent: decision.recorded\n"), chunk)
            self.assertLess(time.monotonic() - started, 10)
        finally:
            stream.close()


class SocketTest(DatabaseCase):
    """The listeners over real sockets: the request reader's limits and a
    live stream that is cut and resumed."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.servers = []
        for app, limits in ((cls.writer, S.WRITER_LIMITS), (cls.reader, S.READER_LIMITS)):
            server = S.Server(("127.0.0.1", 0), app, **limits)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            cls.servers.append(server)
        cls.writer_port, cls.reader_port = (s.server_address[1] for s in cls.servers)

    @classmethod
    def tearDownClass(cls):
        for server in cls.servers:
            server.shutdown()
            server.server_close()
        super().tearDownClass()

    def raw(self, port, data: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
            sock.sendall(data)
            out = b""
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    return out
                out += chunk

    def test_limits(self):
        self.assertIn(b" 413 ", self.raw(self.writer_port, b"POST /v1/append HTTP/1.1\r\nContent-Length: 999999\r\n\r\n")[:20])
        self.assertIn(b" 400 ", self.raw(self.writer_port, b"POST /v1/append HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n")[:20])
        self.assertIn(b" 400 ", self.raw(self.writer_port, b"POST /v1/append HTTP/1.1\r\nA: 1\r\nA: 2\r\n\r\n")[:20])
        self.assertIn(b" 404 ", self.raw(self.reader_port, b"GET /healthz HTTP/1.1\r\n\r\n")[:20])
        body = json.dumps({"schema": 1, "events": [fleet_event(key="3001/1", anchor="github:42#900")]}).encode()
        request = (f"POST /v1/append HTTP/1.1\r\nAuthorization: Bearer {self.tokens['writer_broker']}\r\nSession-Tenant: bromigos\r\n"
                   f"Content-Length: {len(body)}\r\n\r\n").encode() + body
        answer = self.raw(self.writer_port, request)
        self.assertIn(b" 200 ", answer[:20])
        self.assertIn(b'"status":"appended"', answer)

    def test_stream_cut_and_resumed(self):
        anchor = "github:42#901"
        session_id = ids.session_id(ids.tenant_id("bromigos"), anchor)
        DatabaseCase.post(self, [fleet_event(type_="decision.recorded", key=f"3002/{n + 1}", anchor=anchor, payload={"text": str(n)}) for n in range(3)])

        def read_events(sock, count):
            data, seqs = b"", []
            while len(seqs) < count:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
                seqs = [int(line[4:]) for line in data.decode().split("\n") if line.startswith("id: ")]
            return seqs

        request = (f"GET /v1/t/bromigos/sessions/{session_id}/stream HTTP/1.1\r\nAuthorization: Bearer {KEYS.token()}\r\n\r\n").encode()
        with socket.create_connection(("127.0.0.1", self.reader_port), timeout=20) as sock:
            sock.sendall(request)
            first = read_events(sock, 4)
        self.assertEqual(first, [1, 2, 3, 4])
        # Cut. Two more arrive while nobody listens.
        DatabaseCase.post(self, [fleet_event(type_="decision.recorded", key=f"3002/{n + 10}", anchor=anchor, payload={"text": str(n)}) for n in range(2)])
        request = (f"GET /v1/t/bromigos/sessions/{session_id}/stream?after={first[-1]} HTTP/1.1\r\nAuthorization: Bearer {KEYS.token()}\r\n\r\n").encode()
        with socket.create_connection(("127.0.0.1", self.reader_port), timeout=20) as sock:
            sock.sendall(request)
            second = read_events(sock, 2)
        self.assertEqual(first + second, list(range(1, 7)))


@unittest.skipUnless(REQUIRE_DB and not DSN, "only when a database is required")
class DatabaseRequired(unittest.TestCase):
    def test_database_was_given(self):
        self.fail("SESSIONS_REQUIRE_DB=1 but SESSIONS_TEST_DSN is not set: the database tests did not run")


if __name__ == "__main__":
    unittest.main()
