"""A person's VECTOR, by delegation (docs/sessions.md, "A person's VECTOR
(delegation)"): the `vector` client's access token is DPoP-bound (RFC 9449)
and checked live at the account system on every call; then it is the
person, with their own role, and every log line says `via: vector`.

The first part needs only the store's dependencies, the second a Postgres
(SESSIONS_TEST_DSN)."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
from test_sessions import COFOUNDER, KEYS, MEMBER, OWNER, VIEWER, DatabaseCase, b64url, config  # noqa: E402

HOST = "sessions.example.org"
DELEGATED = ("openid", "offline_access", "lab:read", "ghosts:answer", "ghosts:send")


class DpopKey:
    """VECTOR's proof-of-possession key: a P-256 key, its public JWK and thumbprint, and proofs signed with it."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        point = self.key.public_key().public_numbers()
        self.jwk = {"kty": "EC", "crv": "P-256", "x": b64url(point.x.to_bytes(32, "big")), "y": b64url(point.y.to_bytes(32, "big"))}
        self.jkt = S.jwk_thumbprint(self.jwk)

    def proof(self, token, method="GET", url=f"https://{HOST}/v1/me", iat=None, jti=None, jwk=None, typ="dpop+jwt", alg="ES256",
              ath=None, signer=None, **header_more) -> str:
        header = {"typ": typ, "alg": alg, "jwk": jwk or self.jwk, **header_more}
        claims = {"jti": jti or os.urandom(16).hex(), "htm": method, "htu": url, "iat": int(time.time()) if iat is None else iat,
                  "ath": ath if ath is not None else b64url(hashlib.sha256(token.encode()).digest())}
        signed = f"{b64url(json.dumps(header).encode())}.{b64url(json.dumps(claims).encode())}".encode()
        r, s = decode_dss_signature((signer or self.key).sign(signed, ec.ECDSA(hashes.SHA256())))
        return f"{signed.decode()}.{b64url(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


VECTOR_KEY = DpopKey()


def delegated_token(sub=OWNER, jkt=None, client="vector", scp=DELEGATED, bound=True, **more) -> str:
    extra = {"cnf": {"jkt": jkt or VECTOR_KEY.jkt}} if bound else {}
    return KEYS.token(sub=sub, scp=scp, client_id=client, jti=os.urandom(8).hex(), **extra, **more)


def live(token_claims_sub=OWNER, client="vector", jkt=None):
    return {"active": True, "sub": token_claims_sub, "client_id": client, "token_type": "access_token", "scopes": list(DELEGATED),
            "cnf": {"jkt": jkt or VECTOR_KEY.jkt}}


class FakeStore:
    """Just enough of a store for /v1/me: whose companies, with which role."""

    def __init__(self, roles):
        self.roles = roles
        self.screens = S.Shared(S.FairGate(1, 1))

    def tenants_of(self, sub):
        return [{"slug": slug, "role": role} for slug, role in self.roles.get(sub, {}).items()]


class DpopProofTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.config = config(self.dir.name)
        self.replay = S.DpopReplay()
        self.token = delegated_token()

    def tearDown(self):
        self.dir.cleanup()

    def check(self, proof, method="GET", path="/v1/me", host=HOST, token=None, jkt=None):
        S.verify_dpop(proof, token or self.token, method, path, host, jkt or VECTOR_KEY.jkt, self.config, time.time(), self.replay)

    def refused(self, reason, proof, **kw):
        with self.assertRaises(S.Refused) as caught:
            self.check(proof, **kw)
        self.assertEqual(caught.exception.reason, reason)

    def test_thumbprint_is_rfc_7638(self):
        # RFC 7638 section 3.1's own example is RSA; for EC the members are crv, kty, x, y in that order, no spaces.
        jwk = {"kty": "EC", "crv": "P-256", "x": "f83OJ3D2xF1Bg8vub9tLe1gHMzV76e8Tus9uPHvRVEU", "y": "x_FEzRu9m36HLN_tue659LNpXW6pCyStikYjKIWI5a0"}
        canonical = '{"crv":"P-256","kty":"EC","x":"f83OJ3D2xF1Bg8vub9tLe1gHMzV76e8Tus9uPHvRVEU","y":"x_FEzRu9m36HLN_tue659LNpXW6pCyStikYjKIWI5a0"}'
        self.assertEqual(S.jwk_thumbprint(jwk), b64url(hashlib.sha256(canonical.encode()).digest()))
        self.assertEqual(len(VECTOR_KEY.jkt), 43)

    def test_a_good_proof(self):
        self.check(VECTOR_KEY.proof(self.token))
        # The default port, the host's case, and a query on the proof's address are not differences.
        self.check(VECTOR_KEY.proof(self.token, url=f"https://{HOST.upper()}:443/v1/me?x=1"))
        self.check(VECTOR_KEY.proof(self.token, url=f"http://{HOST}/v1/me"))
        # Behind no proxy that sets Host, the path alone is compared.
        self.check(VECTOR_KEY.proof(self.token, url="https://anything.example/v1/me"), host=None)

    def test_refused_proofs(self):
        other = DpopKey()
        self.refused("dpop_missing", "")
        self.refused("dpop_malformed", "not.a-proof")
        self.refused("dpop_malformed", VECTOR_KEY.proof(self.token, typ="JWT"))
        self.refused("dpop_malformed", VECTOR_KEY.proof(self.token, crit=["exp"]))
        self.refused("dpop_alg_not_allowed", VECTOR_KEY.proof(self.token, alg="RS256"))
        self.refused("dpop_bad_key", VECTOR_KEY.proof(self.token, jwk={**VECTOR_KEY.jwk, "d": "AAAA"}))
        self.refused("dpop_bad_key", VECTOR_KEY.proof(self.token, jwk={**VECTOR_KEY.jwk, "crv": "P-384"}))
        # Another key, though its proof is good for itself: not the key the token is bound to.
        self.refused("dpop_wrong_key", other.proof(self.token))
        # The header names the bound key, but another key signed.
        self.refused("dpop_bad_signature", VECTOR_KEY.proof(self.token, signer=other.key))
        self.refused("dpop_wrong_method", VECTOR_KEY.proof(self.token, method="POST"))
        self.refused("dpop_wrong_uri", VECTOR_KEY.proof(self.token, url=f"https://{HOST}/v1/t/bromigos/inbox"))
        self.refused("dpop_wrong_uri", VECTOR_KEY.proof(self.token, url=f"https://evil.example/v1/me"))
        self.refused("dpop_wrong_uri", VECTOR_KEY.proof(self.token, url=f"ftp://{HOST}/v1/me"))
        self.refused("dpop_stale", VECTOR_KEY.proof(self.token, iat=int(time.time()) - 600))
        self.refused("dpop_stale", VECTOR_KEY.proof(self.token, iat=int(time.time()) + 600))
        self.refused("dpop_wrong_token", VECTOR_KEY.proof(self.token, ath=b64url(hashlib.sha256(b"another token").digest())))

    def test_a_proof_is_used_once(self):
        proof = VECTOR_KEY.proof(self.token, jti="once")
        self.check(proof)
        self.refused("dpop_replayed", proof)
        # The same id from another key is another proof.
        other = DpopKey()
        self.check(other.proof(self.token, jti="once"), jkt=other.jkt)

    def test_the_replay_list_forgets_after_five_minutes_and_stays_bounded(self):
        now = [0.0]
        replay = S.DpopReplay(seconds=300, limit=10, clock=lambda: now[0])
        self.assertTrue(replay.first_use("k", "a"))
        self.assertFalse(replay.first_use("k", "a"))
        now[0] = 301
        self.assertTrue(replay.first_use("k", "a"))
        for n in range(50):
            self.assertTrue(replay.first_use("k", f"n{n}"))
        self.assertLessEqual(len(replay._seen), 10)

    def test_cnf(self):
        self.assertIsNone(S.cnf_jkt({"sub": OWNER}))
        self.assertEqual(S.cnf_jkt({"cnf": {"jkt": VECTOR_KEY.jkt}}), VECTOR_KEY.jkt)
        for bad in ({"jkt": "short"}, {"jkt": VECTOR_KEY.jkt, "x5t#S256": "x"}, "jkt", {"jwk": {}}):
            with self.assertRaises(S.Refused):
                S.cnf_jkt({"cnf": bad})


class IntrospectDelegationTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.config = config(self.dir.name)
        with open(os.path.join(self.dir.name, "introspect_key"), "w") as handle:
            handle.write("k" * 40)
        self.claims = {"sub": OWNER, "client_id": "vector"}

    def tearDown(self):
        self.dir.cleanup()

    def test_live_and_never_cached(self):
        calls = []
        checker = S.Introspector(self.config, fetch=lambda _u, _k, token: calls.append(token) or live())
        checker.delegated("t", self.claims, VECTOR_KEY.jkt)
        checker.delegated("t", self.claims, VECTOR_KEY.jkt)
        self.assertEqual(len(calls), 2)

    def test_refused(self):
        for answer, why in (({"active": False}, "inactive"), ({**live(), "sub": MEMBER}, "sub"), ({**live(), "client_id": "bromigos-cli"}, "client"),
                            ({**live(), "token_type": "personal_access_token"}, "type"), (live(jkt="A" * 43), "jkt")):
            logs = []
            with self.assertRaises(S.Refused) as caught:
                S.Introspector(self.config, fetch=lambda _u, _k, _t, a=answer: a, log=lambda **f: logs.append(f)).delegated(
                    "secret-token", self.claims, VECTOR_KEY.jkt)
            self.assertEqual(caught.exception.reason, "delegation_revoked", answer)
            # Which check failed is in the log, never the token (2026-12-14).
            self.assertEqual(logs, [{"event": "introspect", "result": "refused", "kind": "delegation", "why": why, "sub": OWNER,
                                     "client_id": "vector"}], answer)
            self.assertNotIn("secret-token", repr(logs))

    def test_unreachable_is_unavailable_never_a_pass(self):
        def down(*_args):
            raise OSError("down")
        with self.assertRaises(S.Unavailable):
            S.Introspector(self.config, fetch=down).delegated("t", self.claims, VECTOR_KEY.jkt)

    def test_off_without_a_key(self):
        import dataclasses

        with self.assertRaises(S.Refused) as caught:
            S.Introspector(dataclasses.replace(self.config, introspect_key_file=""), fetch=lambda *_a: live()).delegated("t", self.claims, VECTOR_KEY.jkt)
        self.assertEqual(caught.exception.reason, "delegation_off")


class DelegatedReaderTest(unittest.TestCase):
    """The reader port with a stand-in store: who the token is, and every refusal's status."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.config = config(self.dir.name)
        with open(os.path.join(self.dir.name, "introspect_key"), "w") as handle:
            handle.write("k" * 40)
        self.logs = []
        self.answers = {}
        self.calls = []

        def fetch(_url, _key, token):
            self.calls.append(token)
            answer = self.answers.get(token, {"active": False})
            if isinstance(answer, Exception):
                raise answer
            return answer

        store = FakeStore({OWNER: {"bromigos": "owner", "northwind": "owner"}, MEMBER: {"bromigos": "member"}})
        self.reader = S.ReaderPort(store, self.config, S.Jwks(lambda: KEYS.jwks, 3600, 86400, 30), None, log=lambda **f: self.logs.append(f))
        self.reader.introspector = S.Introspector(self.config, fetch=fetch)

    def tearDown(self):
        self.dir.cleanup()

    def me(self, authorization, proof=None, host=HOST):
        headers = {"authorization": authorization, **({"dpop": proof} if proof is not None else {}), **({"host": host} if host else {})}
        answer = self.reader.handle("GET", "/v1/me", headers, "192.0.2.9")
        return answer[0], answer[1]

    def delegated(self, sub=OWNER, **kw):
        token = delegated_token(sub=sub, **kw)
        self.answers[token] = live(sub)
        return token

    def last_line(self):
        return [line for line in self.logs if line.get("event") == "read"][-1]

    def test_served_as_the_person_with_their_own_roles(self):
        token = self.delegated()
        status, answer = self.me(f"DPoP {token}", VECTOR_KEY.proof(token))
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["sub"], OWNER)
        self.assertEqual(sorted((t["slug"], t["role"]) for t in answer["tenants"]), [("bromigos", "owner"), ("northwind", "owner")])
        self.assertEqual(self.last_line()["via"], "vector")
        # A member's VECTOR is a member: nothing added.
        token = self.delegated(sub=MEMBER)
        status, answer = self.me(f"DPoP {token}", VECTOR_KEY.proof(token))
        self.assertEqual(answer["tenants"], [{"slug": "bromigos", "role": "member"}])

    def test_the_gateways_key_is_one_accounts_own_and_everyone_else_gets_the_same_404(self):
        """The owner's rule (2026-12-17): nobody else uses his accounts or his models. Real tokens through the port."""
        import dataclasses

        with open(os.path.join(self.dir.name, "gateway_key"), "w") as handle:
            handle.write("the-gateways-own-words-for-this-test")
        seat, elsewhere = "acct-vectors-seat", "acct-owner-elsewhere"
        tenants = {slug: dataclasses.replace(t, coordinators=(seat,)) if slug == "bromigos" else t for slug, t in self.config.tenants.items()}
        configured = dataclasses.replace(self.config, tenants=tenants, own_gateway=S.owndevices.OwnGateway(
            "https://lab.example/v1", os.path.join(self.dir.name, "gateway_key"), frozenset([OWNER])))
        self.reader.config = configured
        self.reader.store = FakeStore({OWNER: {"bromigos": "owner", "northwind": "owner"}, COFOUNDER: {"bromigos": "owner"}, MEMBER: {"bromigos": "member"},
                                       VIEWER: {"bromigos": "viewer"}, elsewhere: {"northwind": "owner"}, seat: {"bromigos": "member"}})
        every = ("openid", "lab:read", "ghosts:send", "ghosts:answer", "ghosts:share")

        def ask(authorization, **headers):
            return self.reader.handle("POST", "/v1/me/gateway", {"authorization": authorization, "host": HOST, **headers}, "192.0.2.9", b"{}")[:2]

        status, answer = ask(f"Bearer {KEYS.token(sub=OWNER, scp=every)}")
        self.assertEqual((status, answer["gateway"]["key"]), (200, "the-gateways-own-words-for-this-test"))
        pat = "bmg_pat_" + "a" * 43
        self.answers[pat] = {"active": True, "sub": OWNER, "token_type": "personal_access_token", "scopes": ["lab:read", "ghosts:send"], "exp": time.time() + 600}
        delegated = self.delegated()
        refused = {"another founder": ask(f"Bearer {KEYS.token(sub=COFOUNDER, scp=every)}"),
                   "a member": ask(f"Bearer {KEYS.token(sub=MEMBER, scp=every)}"),
                   "a guest (a viewer)": ask(f"Bearer {KEYS.token(sub=VIEWER, scp=every)}"),
                   "another company's owner": ask(f"Bearer {KEYS.token(sub=elsewhere, scp=every)}"),
                   "an account of no company": ask(f"Bearer {KEYS.token(sub='acct-nobody', scp=every)}"),
                   "VECTOR's seat": ask(f"Bearer {KEYS.token(sub=seat, scp=every)}"),
                   "his own personal access token": ask(f"Bearer {pat}"),
                   "his VECTOR by delegation": ask(f"DPoP {delegated}", dpop=VECTOR_KEY.proof(delegated, method="POST", url=f"https://{HOST}/v1/me/gateway")),
                   "his sign-in without ghosts:send": ask(f"Bearer {KEYS.token(sub=OWNER)}")}
        self.reader.config = dataclasses.replace(configured, own_gateway=None)
        nothing_here = ask(f"Bearer {KEYS.token(sub=OWNER, scp=every)}")
        self.assertEqual(nothing_here[0], 404)
        for who, got in refused.items():
            self.assertEqual(got, nothing_here, who)
        # VECTOR's seat is refused even if the setting were ever to name it.
        self.reader.config = dataclasses.replace(configured, own_gateway=dataclasses.replace(configured.own_gateway, subs=frozenset([seat])))
        self.assertEqual(ask(f"Bearer {KEYS.token(sub=seat, scp=every)}"), nothing_here)
        self.assertNotIn("the-gateways-own-words", repr(self.logs), "never in the log")

    def test_every_call_is_checked_live(self):
        token = self.delegated()
        self.assertEqual(self.me(f"DPoP {token}", VECTOR_KEY.proof(token))[0], 200)
        self.answers[token] = {"active": False}   # `bromigos vector disconnect`
        status, answer = self.me(f"DPoP {token}", VECTOR_KEY.proof(token))
        self.assertEqual((status, answer["error"]["code"] if isinstance(answer.get("error"), dict) else answer.get("error")),
                         (401, "delegation_ended"), answer)
        self.assertEqual(self.last_line()["reason"], "delegation_revoked")
        self.assertEqual(len(self.calls), 2)

    def test_introspection_down_is_503(self):
        token = self.delegated()
        self.answers[token] = OSError("down")
        self.assertEqual(self.me(f"DPoP {token}", VECTOR_KEY.proof(token))[0], 503)
        self.assertEqual(self.last_line()["reason"], "introspection_unavailable")

    def test_refusals(self):
        token = self.delegated()
        cases = {
            "dpop_missing": (f"DPoP {token}", None),
            "dpop_required": (f"Bearer {token}", VECTOR_KEY.proof(token)),
            "dpop_wrong_key": (f"DPoP {token}", DpopKey().proof(token)),
            "dpop_wrong_method": (f"DPoP {token}", VECTOR_KEY.proof(token, method="POST")),
            "dpop_wrong_uri": (f"DPoP {token}", VECTOR_KEY.proof(token, url=f"https://{HOST}/v1/t/bromigos/inbox")),
            "dpop_wrong_token": (f"DPoP {token}", VECTOR_KEY.proof(self.delegated())),
            "dpop_stale": (f"DPoP {token}", VECTOR_KEY.proof(token, iat=int(time.time()) - 3600)),
        }
        for reason, (authorization, proof) in cases.items():
            status, _answer = self.me(authorization, proof)
            self.assertEqual((status, self.last_line()["reason"]), (401, reason), reason)
        # Unbound: a `vector` token without cnf is never taken, by either scheme.
        unbound = delegated_token(bound=False)
        self.answers[unbound] = live()
        for authorization in (f"Bearer {unbound}", f"DPoP {unbound}"):
            self.assertEqual(self.me(authorization, VECTOR_KEY.proof(unbound))[0], 401)
            self.assertEqual(self.last_line()["reason"], "delegation_unbound")
        # The DPoP scheme for a bearer token.
        bearer = KEYS.token()
        self.assertEqual(self.me(f"DPoP {bearer}", VECTOR_KEY.proof(bearer))[0], 401)
        self.assertEqual(self.last_line()["reason"], "dpop_unbound_token")
        # Nothing reached the account system for a refused proof.
        self.assertEqual(self.calls, [])

    def test_a_replayed_request_is_refused(self):
        token = self.delegated()
        proof = VECTOR_KEY.proof(token)
        self.assertEqual(self.me(f"DPoP {token}", proof)[0], 200)
        self.assertEqual(self.me(f"DPoP {token}", proof)[0], 401)
        self.assertEqual(self.last_line()["reason"], "dpop_replayed")

    def test_another_bound_client_needs_its_proof_but_no_introspection(self):
        token = KEYS.token(client_id="bromigos-cli", cnf={"jkt": VECTOR_KEY.jkt})
        self.assertEqual(self.me(f"Bearer {token}")[0], 401)
        status, answer = self.me(f"DPoP {token}", VECTOR_KEY.proof(token))
        self.assertEqual((status, answer["sub"]), (200, OWNER))
        self.assertNotIn("via", self.last_line())
        self.assertEqual(self.calls, [])

    def test_a_persons_own_token_is_unchanged(self):
        status, answer = self.me(f"Bearer {KEYS.token()}", host=None)
        self.assertEqual((status, answer["sub"]), (200, OWNER))
        self.assertNotIn("via", self.last_line())
        self.assertEqual(self.calls, [])
        # The next request on the same thread after a delegated one says nothing of VECTOR.
        token = self.delegated()
        self.me(f"DPoP {token}", VECTOR_KEY.proof(token))
        self.me(f"Bearer {KEYS.token()}")
        self.assertNotIn("via", self.last_line())

    def test_delegation_off_without_introspection(self):
        self.reader.introspector = None
        token = self.delegated()
        self.assertEqual(self.me(f"DPoP {token}", VECTOR_KEY.proof(token))[0], 401)
        self.assertEqual(self.last_line()["reason"], "delegation_off")


class DelegatedStoreTest(DatabaseCase):
    """Against a real store: the delegation reads exactly what the person reads, under the same row-level security."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.answers = {}
        cls.reader.introspector = S.Introspector(cls.config, fetch=lambda _u, _k, token: cls.answers.get(token, {"active": False}))

    def as_vector(self, path, sub, method="GET"):
        token = delegated_token(sub=sub)
        self.answers[token] = live(sub)
        answer = self.reader.handle(method, path, {"authorization": f"DPoP {token}", "dpop": VECTOR_KEY.proof(token, method=method, url=f"https://{HOST}{path}"),
                                                   "host": HOST}, "192.0.2.9")
        return answer[0], answer[1]

    def as_person(self, path, sub):
        answer = self.reader.handle("GET", path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=DELEGATED)}"}, "192.0.2.9")
        return answer[0], answer[1]

    def test_the_same_answers_as_the_person(self):
        for sub in (OWNER, MEMBER):
            for path in ("/v1/me", "/v1/t/bromigos/sessions", "/v1/t/bromigos/inbox"):
                self.assertEqual(self.as_vector(path, sub), self.as_person(path, sub), (sub, path))
        # A company the person isn't in is as unknown through VECTOR as it is to them.
        self.assertEqual(self.as_vector("/v1/t/example-co/sessions", MEMBER)[0], 404)
        reads = [line for line in self.logs if line.get("event") == "read" and line.get("via") == "vector"]
        self.assertTrue(reads)
        self.assertTrue(all(line.get("sub") in (OWNER, MEMBER, None) for line in reads))


# ---------------------------------------------------- P1-2: "VECTOR for <person>"

import test_choices as CC  # noqa: E402
import test_feedback as F  # noqa: E402


class DelegationWordsTest(unittest.TestCase):
    def test_words(self):
        self.assertEqual(S.via_words("vector", "Nick"), "VECTOR for Nick")
        self.assertEqual(S.via_words("vector", None), "VECTOR for a person")
        self.assertIsNone(S.via_words(None, "Nick"))
        self.assertEqual(S.by_words({"via": "vector", "for_name": "Nick"}), "VECTOR for Nick")
        self.assertEqual(S.by_words({"by": "vector", "asked_by_name": "Nick"}), "VECTOR, asked by Nick", "the seat's records read as before")
        self.assertIsNone(S.by_words({}))
        import schedact

        self.assertEqual(schedact.seat_words({"via": "vector", "for_name": "Nick"}), "VECTOR for Nick")

    def test_delegated_by_only_inside_a_delegated_request(self):
        outside = S._VIA.set(None)   # as a request on this thread starts (ReaderPort.handle)
        self.addCleanup(S._VIA.reset, outside)
        self.assertEqual(S.delegated_by("Nick"), {})
        token = S._VIA.set("vector")
        try:
            self.assertEqual(S.delegated_by("Nick"), {"via": "vector", "for_name": "Nick"})
            self.assertEqual(S.Store.through({"kind": "person", "id": OWNER}), {"kind": "person", "id": OWNER, "via": "vector"})
            self.assertEqual(S.Store.through({"kind": "vector", "id": "vector"}), {"kind": "vector", "id": "vector"})
        finally:
            S._VIA.reset(token)

    def test_reserved_and_config_kinds(self):
        cases = {("POST", "mail/send"): "send", ("POST", "notify/company"): "switch", ("PUT", "learning/model"): "switch",
                 ("POST", "page-shares/x/invite"): "outside", ("POST", "desk/grant"): "grant", ("POST", "schedules/job-1/edit"): "config",
                 ("POST", "schedules/add"): "config", ("POST", "lines/l1/audience"): "config", ("POST", "icon"): "config",
                 ("POST", "lines/l1/changes/c1/undo"): "config", ("POST", "schedules/job-1/run"): None, ("POST", "direction"): None,
                 ("GET", "mail"): None, ("POST", "pages"): None}
        for (method, path), kind in cases.items():
            self.assertEqual(S.delegate_refusal(method, path.split("/")), kind, path)
        # The seat keeps its own list: a company's configuration is refused it by its member role, not here.
        self.assertIsNone(S.vector_refusal("POST", ["schedules", "job-1", "edit"]))
        self.assertEqual(S.vector_refusal("PUT", ["learning", "model"]), "switch", "a learning switch is a PUT")


class DelegatedActsTest(F.T.DatabaseCase):
    """Against a real store: a person's acts through their own VECTOR are recorded "VECTOR for <person>", and reserved
    acts stay the person's (docs/sessions.md, "A person's VECTOR (delegation)")."""

    @classmethod
    def setUpClass(cls):
        original = F.T.config
        F.T.config = CC.coordinator_config
        try:
            super().setUpClass()
        finally:
            F.T.config = original
        cls.bromigos = cls.config.tenants["bromigos"]
        cls.answers = {}
        cls.reader.introspector = S.Introspector(cls.config, fetch=lambda _u, _k, token: cls.answers.get(token, {"active": False}))

    receipts = CC.TT.TrackerTest.receipts
    roadmap = CC.TT.TrackerTest.roadmap

    def as_vector(self, method, path, body=None, sub=F.OWNER, headers=None):
        token = delegated_token(sub=sub)
        self.answers[token] = live(sub)
        target = path.partition("?")[0]
        answer = self.reader.handle(method, path, {"authorization": f"DPoP {token}", "dpop": VECTOR_KEY.proof(token, method=method, url=f"https://{HOST}{target}"),
                                                   "host": HOST, **(headers or {})}, "192.0.2.9", json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def as_person(self, method, path, body=None, sub=F.OWNER):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=DELEGATED)}"}, "192.0.2.9",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def test_a_card_moved_through_vector_says_vector_for_the_person(self):
        self.post([CC.TO2.job("dl-run"), CC.TO2.job("dl-own")])
        run = {"schema": 1, "key": F.key(901), "device": {"id": "x", "surface": "phone"}}
        status, answer = self.as_vector("POST", "/v1/t/bromigos/schedules/dl-run/run", run)
        self.assertEqual(status, 202, (answer, [line for line in self.logs if line.get("event") == "read"][-1:]))
        self.assertEqual(answer["status"], "queued", answer)
        made = [e for e in self.store.events(self.bromigos, answer["session_id"], 0, 500)["events"] if e["type"] == "choice.made"][-1]
        self.assertEqual((made["payload"]["via"], made["payload"]["for_name"], made["actor"]), ("vector", "Nick", {"kind": "person", "id": F.OWNER, "via": "vector"}))
        self.assertNotIn("by", made["payload"], "the person's own act, not the seat's")
        status, page = self.as_person("GET", "/v1/t/bromigos/schedules/dl-run")
        self.assertEqual(page["job"]["changes"][0]["by"], "VECTOR for you")
        relay = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        mine = next(c for c in self.writer.handle("POST", "/v1/choices", relay, "x", json.dumps({"after": 0}).encode())[1]["choices"]
                    if c["choice_id"] == answer["choice_id"])
        self.assertEqual(mine["detail"], {"via": "vector", "for_name": "Nick"})
        # The person's own act right after: nothing of VECTOR.
        status, answer = self.as_person("POST", "/v1/t/bromigos/schedules/dl-own/pause", {"schema": 1, "key": F.key(902), "paused": True,
                                                                                          "device": {"id": "x", "surface": "cli"}})
        self.assertEqual(status, 202, answer)
        made = [e for e in self.store.events(self.bromigos, answer["session_id"], 0, 500)["events"] if e["type"] == "choice.made"][-1]
        self.assertNotIn("via", made["payload"])
        self.assertEqual(made["actor"], {"kind": "person", "id": F.OWNER})

    def test_a_message_through_vector_is_signed_and_shown_as_vector_for_the_person(self):
        body = {"schema": 1, "key": F.key(911), "text": "NORTHWIND: the trial email says freee", "target": {"kind": "company"},
                "device": {"id": "bridge", "surface": "phone"}}
        status, sent = self.as_vector("POST", "/v1/t/bromigos/direction", body)
        self.assertEqual(status, 202, (sent, [line for line in self.logs if line.get("event") == "read"][-1:]))
        self.assertEqual(sent["status"], "queued", sent)
        lead = {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}", "session-tenant": "bromigos"}
        page = self.writer.handle("GET", "/v1/directions?after=0&limit=500", lead, "x", b"")[1]
        mine = next(d for d in page["directions"] if d["direction_id"] == sent["direction_id"])
        self.assertEqual((mine["receipt"]["through"], mine["receipt"]["given_by"], mine["via"], mine["from_words"]),
                         ("vector", F.OWNER, "vector", "VECTOR for Nick"))
        status, read = self.as_person("GET", "/v1/t/bromigos/directions?company=general")
        item = next(i for i in read["items"] if i["id"] == sent["direction_id"])
        self.assertEqual(item["author"], {"kind": "person", "name": "Nick", "via": "vector", "words": "VECTOR for Nick"})
        given = [e for e in self.store.events(self.bromigos, mine["receipt"]["event"]["session_id"], 0, 500)["events"] if e["type"] == "direction.given"]
        self.assertEqual(given[-1]["actor"], {"kind": "person", "id": F.OWNER, "via": "vector"})

    def test_reserved_acts_need_the_person(self):
        for method, path, body in (("POST", "/v1/t/bromigos/mail/send", {"schema": 1}), ("POST", "/v1/t/bromigos/mail/decide", {"schema": 1}),
                                   ("POST", "/v1/t/bromigos/notify/company", {"schema": 1}), ("POST", "/v1/t/bromigos/imports/claude", {"schema": 1}),
                                   ("POST", "/v1/t/bromigos/people/policy", {"schema": 1}), ("POST", "/v1/t/bromigos/page-shares/policy", {"schema": 1}),
                                   ("PUT", "/v1/t/bromigos/learning/model", {"schema": 1}), ("POST", "/v1/t/bromigos/desk/grant", {"kind": "view"}),
                                   ("POST", "/v1/t/bromigos/schedules/dl-run/edit", {"schema": 1}), ("POST", "/v1/t/bromigos/schedules/add", {"schema": 1}),
                                   ("POST", "/v1/t/bromigos/icon", {"schema": 1}), ("POST", "/v1/t/bromigos/yeses", {"what": "act:publish", "for": "mail"})):
            status, answer = self.as_vector(method, path, body)
            self.assertEqual((status, answer["error"]["code"]), (403, "needs_person"), path)
            self.assertTrue(answer["step"], path)
        # The person themselves is not refused for being the person (whatever the route then says).
        self.assertNotEqual(self.as_person("POST", "/v1/t/bromigos/desk/grant", {"kind": "view"})[0], 403)
        lines = [line for line in self.logs if line.get("reason") == "needs_person" and line.get("via") == "vector"]
        self.assertTrue(lines)
        self.assertTrue(all("by" not in line for line in lines), "not the seat's")

    def test_a_yes_for_what_goes_outside_is_never_said_through_vector(self):
        """The broker's own request (sessions/yeses.py): his VECTOR has his role, and still cannot answer it for him."""
        import test_requests
        anchor = test_requests.ANCHOR
        event = test_requests.ask(key="approve-" + os.urandom(20).hex(), anchor=anchor, scope="act:publish", eligible={"roles": ["owner"], "subs": []},
                                  options=[{"id": "always", "label": "Yes, until I take it back", "effect": "Every call.", "kind": "choose"},
                                           {"id": "decline", "label": "No", "effect": "Nothing.", "kind": "decline"}])
        ghost = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": anchor}
        answer = self.writer.handle("POST", "/v1/append", ghost, "192.0.2.3", json.dumps({"schema": 1, "events": [event]}).encode())[1]
        request = answer["receipts"][0]["request_id"]
        said = {"schema": 1, "version": 1, "choice": "always", "note": None, "answer_key": os.urandom(16).hex(), "device": {"id": "x", "surface": "phone"}}
        status, refused = self.as_vector("POST", f"/v1/t/bromigos/requests/{request}/answer", said)
        self.assertEqual((status, refused["error"]["code"]), (403, "needs_person"), refused)
        self.assertIsNone(self.store.yes_standing(self.bromigos, "act:publish", "ghost", anchor))
        self.assertEqual(self.as_person("POST", f"/v1/t/bromigos/requests/{request}/answer", said)[0], 200)
        mine = self.store.yes_standing(self.bromigos, "act:publish", "ghost", anchor)
        self.assertIsNotNone(mine)
        # Taking one back only holds more: his VECTOR may.
        self.assertEqual(self.as_vector("POST", f"/v1/t/bromigos/yeses/{mine['id']}/revoke")[1].get("status"), "taken_back")

    def test_who_asked_stays_the_seats(self):
        run = {"schema": 1, "key": F.key(921), "device": {"id": "x", "surface": "cli"}}
        status, answer = self.as_vector("POST", "/v1/t/bromigos/schedules/dl-run/run", run, headers={"session-asked-by": F.OWNER})
        self.assertEqual((status, answer["error"]["message"]), (400, "only VECTOR's account says who asked it"))



# ---------------------------------------------------- P2-9: carrying a fact between companies

from test_sessions import COFOUNDER, OUTSIDER  # noqa: E402


def carry_config(token_dir: str) -> S.Config:
    """VECTOR's tests' configuration, with the co-founder also a member of example-co (Nick is an owner there)."""
    source = CC.TO2._config_source(token_dir)
    source["tenants"]["bromigos"]["members"][0]["tracker_names"] = ["Nick"]
    source["tenants"]["bromigos"]["members"].append({"sub": CC.COORDINATOR, "role": "member", "seat": "vector"})
    source["tenants"]["example-co"]["members"].append({"sub": F.OWNER, "role": "owner", "tracker_names": ["Nick"]})
    source["tenants"]["example-co"]["members"].append({"sub": COFOUNDER, "role": "member", "tracker_names": ["Sam"]})
    source["tenants"]["example-co"]["name"] = "Example Co"
    source["tenants"]["bromigos"]["name"] = "Bromigos"
    return S.parse_config(json.dumps(source))


class CarryWordsTest(unittest.TestCase):
    def test_check_carry(self):
        good = {"company": "example-co", "target": {"kind": "company"}}
        self.assertEqual(S.check_carry(good, "bromigos"), {"company": "example-co", "target": {"kind": "company", "ref": "general"}})
        self.assertEqual(S.check_carry({"company": "example-co", "target": {"kind": "line", "line": "billing"}}, "bromigos")["target"],
                         {"kind": "line", "ref": "billing"})
        for bad in (None, "example-co", {"company": "example-co"}, {**good, "more": 1}, {"company": "bromigos", "target": {"kind": "company"}},
                    {"company": "Example Co!", "target": {"kind": "company"}}, {"company": "example-co", "target": {"kind": "goal", "goal": "O1"}},
                    {"company": "example-co", "target": {"kind": "company", "channel": "jobs"}}):
            self.assertIsNone(S.check_carry(bad, "bromigos"), bad)

    def test_nothing_of_the_answering_company_goes_along(self):
        session = "ses_" + "0" * 26
        text = S.carried_text("Bromigos", "Is the trial 14 days?\n\n(VECTOR for Nick will pass your answer to Example Co.)",
                              f"Yes, 14 days; see https://app.bromigos.org/c/bromigos/sessions/{session} and GS-12 (run {session}).")
        self.assertTrue(text.startswith("From Bromigos's agent, asked \u201cIs the trial 14 days?"), text)
        for kept_out in (session, "app.bromigos.org", "/c/bromigos", "GS-12"):
            self.assertNotIn(kept_out, text)
        self.assertIn("Yes, 14 days", text)
        self.assertLessEqual(len(S.carried_text("A", "q" * 2000, "a" * 4000)), S.MAX_POST_CHARS)


class CarryBetweenCompaniesTest(F.T.DatabaseCase):
    """Against a real store (docs/sessions.md, "Carrying a fact between companies"): a person in two companies asks
    one through their own VECTOR, and the answer reaches the other as information, once, recorded in both."""

    @classmethod
    def setUpClass(cls):
        original = F.T.config
        F.T.config = carry_config
        try:
            super().setUpClass()
        finally:
            F.T.config = original
        cls.bromigos = cls.config.tenants["bromigos"]
        cls.example = cls.config.tenants["example-co"]
        cls.answers = {}
        cls.reader.introspector = S.Introspector(cls.config, fetch=lambda _u, _k, token: cls.answers.get(token, {"active": False}))

    as_vector, as_person = DelegatedActsTest.as_vector, DelegatedActsTest.as_person
    LEAD = property(lambda self: {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}", "session-tenant": "bromigos"})

    def ask(self, n, sub=F.OWNER, carry=None, person=False, text="Is the trial 14 days or 7?"):
        body = {"schema": 1, "key": F.key(n), "text": text, "target": {"kind": "company"}, "device": {"id": "x", "surface": "phone"},
                "carry_to": carry if carry is not None else {"company": "example-co", "target": {"kind": "company"}}}
        return (self.as_person if person else self.as_vector)("POST", "/v1/t/bromigos/direction", body, sub=sub)

    def answer(self, direction_id, key="a1", text="14 days, from the first sign-in."):
        return self.writer.handle("POST", f"/v1/directions/{direction_id}/answer", self.LEAD, "192.0.2.5",
                                  json.dumps({"key": key, "text": text}).encode())[:2]

    def example_items(self, sub=F.OWNER):
        token = KEYS.token(sub=sub, scp=DELEGATED)
        status, read = self.reader.handle("GET", "/v1/t/example-co/directions?company=general", {"authorization": f"Bearer {token}"}, "192.0.2.9")[:2]
        self.assertEqual(status, 200, read)
        return read["items"]

    def carried_events(self, direction_id):
        rows = self.store.lead_directions(self.bromigos, 0, 500)["directions"]
        session = next(d for d in rows if d["direction_id"] == direction_id)["receipt"]["event"]["session_id"]
        return [e for e in self.store.events(self.bromigos, session, 0, 500)["events"] if e["type"] == "direction.carried" and e["payload"]["direction_id"] == direction_id]

    def posts_from(self, sub):
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.example.id)
            return conn.execute("SELECT id, by_kind, via, carried, text FROM line_post WHERE tenant_id = %s AND by_kind = 'person' AND by_id = %s",
                                (self.example.id, sub)).fetchall()

    def test_the_answer_reaches_the_other_company_once_as_information(self):
        before = self.store.lead_directions(self.example, 0, 500)["directions"]
        status, sent = self.ask(931)
        self.assertEqual(status, 202, (sent, [line for line in self.logs if line.get("event") == "read"][-1:]))
        # Bromigos's lead reads an ordinary message, told that its answer goes on.
        mine = next(d for d in self.store.lead_directions(self.bromigos, 0, 500)["directions"] if d["direction_id"] == sent["direction_id"])
        self.assertTrue(mine["text"].endswith("\n\n(VECTOR for Nick will pass your answer to Example Co.)"), mine["text"])
        self.assertEqual(mine["receipt"]["carry_to"], {"company": "example-co", "target": {"kind": "company", "ref": "general"}})
        self.assertEqual(self.answer(sent["direction_id"], text="14 days; it is in https://app.bromigos.org/c/bromigos/pages/pg_x."),
                         (200, {"schema": S.SCHEMA, "status": "answered"}))
        # Example Co's General: a post by Nick through VECTOR, from Bromigos's agent, nothing of Bromigos's own.
        carried = [i for i in self.example_items() if i.get("carried")]
        self.assertEqual(len(carried), 1, carried)
        item = carried[0]
        self.assertEqual((item["kind"], item["author"], item["carried"]), ("post", {"kind": "person", "name": "Nick", "via": "vector", "words": "VECTOR for Nick"},
                                                                           {"from": "Bromigos"}))
        self.assertTrue(item["text"].startswith("From Bromigos's agent, asked \u201cIs the trial 14 days or 7?\u201d: 14 days"), item["text"])
        for kept_out in ("/c/bromigos", "app.bromigos.org", sent["direction_id"], "VECTOR for Nick will pass"):
            self.assertNotIn(kept_out, json.dumps(item))
        self.assertEqual(item["answers"], [])
        # Information, never work: Example Co's lead has no new direction, and a post takes no answer.
        self.assertEqual(self.store.lead_directions(self.example, 0, 500)["directions"], before)
        self.assertEqual(self.store.answer_direction(self.example, {"kind": "vector", "id": "vector"}, item["id"], {"key": "a1", "text": "x"})[0], 404)
        # Both companies record it, each in its own space.
        mark = self.carried_events(sent["direction_id"])
        self.assertEqual([(e["payload"]["state"], e["payload"]["to"], e["actor"]) for e in mark],
                         [("delivered", "Example Co", {"kind": "person", "id": F.OWNER, "via": "vector"})])
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.example.id)
            posted = conn.execute("SELECT actor, payload FROM event WHERE tenant_id = %s AND type = 'line.posted' AND payload->>'carried' = 'true'",
                                  (self.example.id,)).fetchall()
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0][0], {"kind": "person", "id": F.OWNER, "via": "vector"})
        self.assertNotIn("bromigos", json.dumps(posted[0][1]).lower())
        # Told again (the lead's retry, another answer to it): still delivered once.
        self.assertEqual(self.answer(sent["direction_id"])[1]["status"], "duplicate")
        self.assertEqual(self.answer(sent["direction_id"], key="a2", text="Also: no card needed.")[1]["status"], "answered")
        self.assertEqual(len(self.carried_events(sent["direction_id"])), 2, "each answer is carried once")
        self.assertEqual(len([i for i in self.example_items() if i.get("carried")]), 2)
        self.assertEqual(self.answer(sent["direction_id"], key="a2", text="Also: no card needed.")[1]["status"], "duplicate")
        self.assertEqual(len([i for i in self.example_items() if i.get("carried")]), 2)

    def test_a_person_in_one_company_only_is_refused_at_the_ask(self):
        status, answer = self.ask(941, sub=MEMBER)
        self.assertEqual((status, answer["error"]["code"]), (403, "forbidden"), answer)
        self.assertEqual([line["reason"] for line in self.logs if line.get("event") == "read" and line.get("sub") == MEMBER][-1], "carry_not_in_both")
        # Nor to a company that is not there.
        status, answer = self.ask(942, carry={"company": "northwind", "target": {"kind": "company"}})
        self.assertEqual(status, 403, answer)

    def test_only_the_persons_own_vector_carries(self):
        status, answer = self.ask(951, person=True)
        self.assertEqual((status, answer["error"]["code"]), (403, "forbidden"), answer)
        self.assertIn("bromigos vector connect", answer["error"]["message"])
        self.assertEqual([line["reason"] for line in self.logs if line.get("event") == "read"][-1], "carry_not_delegated")
        # Without carry_to, the person's own message is as before.
        body = {"schema": 1, "key": F.key(952), "text": "Plain words.", "target": {"kind": "company"}, "device": {"id": "x", "surface": "cli"}}
        self.assertEqual(self.as_person("POST", "/v1/t/bromigos/direction", body)[0], 202)

    def test_removed_from_the_other_company_before_the_answer_delivers_nothing(self):
        status, sent = self.ask(961, sub=COFOUNDER)
        self.assertEqual(status, 202, sent)
        with self.connect() as conn:
            conn.execute("DELETE FROM member WHERE tenant_id = %s AND sub = %s", (self.example.id, COFOUNDER))
        self.addCleanup(self._rejoin)
        self.assertEqual(self.answer(sent["direction_id"])[1]["status"], "answered")
        self.assertEqual(self.posts_from(COFOUNDER), [])
        mark = self.carried_events(sent["direction_id"])
        self.assertEqual([(e["payload"]["state"], e["payload"]["reason"]) for e in mark], [("refused", "not_a_member_there")])
        # Back in Example Co, a retry of that answer still carries nothing: its record says it is done.
        self._rejoin()
        self.assertEqual(self.answer(sent["direction_id"])[1]["status"], "duplicate")
        self.assertEqual(self.posts_from(COFOUNDER), [])
        # And a removed person's new ask is refused at once.
        with self.connect() as conn:
            conn.execute("DELETE FROM member WHERE tenant_id = %s AND sub = %s", (self.example.id, COFOUNDER))
        status, answer = self.ask(962, sub=COFOUNDER)
        self.assertEqual(status, 403, answer)

    def _rejoin(self):
        with self.connect() as conn:
            conn.execute("INSERT INTO member (tenant_id, sub, role) VALUES (%s, %s, 'member') ON CONFLICT DO NOTHING", (self.example.id, COFOUNDER))

    def test_a_company_without_vector_is_unchanged(self):
        # Example Co (no seat, a lead of its own: NORTHWIND's shape): a message there and its answer carry nothing anywhere.
        token = KEYS.token(sub=OUTSIDER, scp=DELEGATED)
        body = {"schema": 1, "key": F.key(971), "text": "Ours alone.", "target": {"kind": "company"}, "device": {"id": "x", "surface": "cli"}}
        status, sent = self.reader.handle("POST", "/v1/t/example-co/direction", {"authorization": f"Bearer {token}"}, "192.0.2.9", json.dumps(body).encode())[:2]
        self.assertEqual(status, 202, sent)
        self.assertEqual(self.store.answer_direction(self.example, {"kind": "vector", "id": "vector"}, sent["direction_id"], {"key": "a1", "text": "Noted."}),
                         (200, {"schema": S.SCHEMA, "status": "answered"}))
        self.assertFalse([line for line in self.logs if line.get("event") == "carry" and line.get("tenant") == "example-co"])
        self.assertEqual(self.example.coordinators, ())
        # The carry changed no company's configuration.
        self.assertEqual(carry_config(self.dir.name).tenants["example-co"].members, self.example.members)


if __name__ == "__main__":
    unittest.main()
