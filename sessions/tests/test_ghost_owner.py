"""The owner's own ghost asks for a builder (docs/sessions.md, "From the owner's ghost"; ghostowner.py; migration 107).

`ghost login` registers its computer's key for the signed-in owner (`own/ghost-owner-keys`, in person). ghost's own
code signs its Lead's builder calls with it, and VECTOR's seat carries the signature (`Ghost-Owner`). The store
takes such a call as the owner's ask (`by` and `via`: `ghost-owner`): only with a live key of the builders' owner,
exactly this ask, within its two minutes, once, and at most `builders.ghost_starts_per_hour` starts an hour. The
shapes need no database; the routes need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import base64
import json
import threading
import os
import sys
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
from test_sessions import COFOUNDER, DSN, MEMBER, OWNER  # noqa: E402

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402

KEYS_PATH = "/v1/t/bromigos/own/ghost-owner-keys"
SEND = ("openid", "lab:read", "ghosts:send")


class Machine:
    """One computer's ghost: its key, as `ghost login` makes it."""

    def __init__(self):
        self.private = Ed25519PrivateKey.generate()
        raw = self.private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.key = "ed25519:" + base64.b64encode(raw).decode("ascii")

    def sign(self, body: dict, sub=OWNER, company="bromigos", jti=None, iat=None, life=120, **over) -> str:
        iat = int(time.time()) if iat is None else iat
        payload = {"v": 1, "sub": sub, "company": company, "op": body["op"], "key": body["key"], "machine": self.key,
                   "session": "ses_ghost_lead_1", "turn": "msg_turn_1", "iat": iat, "exp": iat + life,
                   "jti": jti or base64.urlsafe_b64encode(os.urandom(18)).decode("ascii").rstrip("=")}
        payload.update({name: body[name] for name in G.ASK_FIELDS if name in body})
        payload.update(over)
        signed = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        sig = self.private.sign(G.DOMAIN + signed)
        b64 = lambda raw: base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")  # noqa: E731
        return f"{b64(signed)}.{b64(sig)}"


class Shape(unittest.TestCase):
    def test_the_header_is_one_signed_call(self):
        machine = Machine()
        body = {"schema": 1, "key": "ghost-key-0001", "op": "start", "card": "ACME-12"}
        proof = G.parse(machine.sign(body))
        self.assertEqual((proof["payload"]["card"], proof["payload"]["machine"]), ("ACME-12", machine.key))
        self.assertTrue(G.verifies(machine.key, proof["signed"], proof["sig"]))
        self.assertFalse(G.verifies(Machine().key, proof["signed"], proof["sig"]), "another computer's key")
        good = machine.sign(body)
        for bad in (None, "", "a.b.c", good.split(".")[0], good + "x", "." + good.split(".")[1], "!!.??", "x" * 5000):
            self.assertIsNone(G.parse(bad), bad)
        for over in ({"v": 2}, {"v": True}, {"exp": "later"}, {"life": 121}, {"life": 0}, {"machine": "ed25519:short"}, {"jti": "short"},
                     {"session": "a b"}, {"extra": 1}, {"sub": ""}, {"card": 12}, {"sub": "\ud800"}, {"sub": "a b"}, {"sub": "x" * 129},
                     {"key": "k\ud800ey-0001"}, {"card": "ACME-\u00e9"}, {"company": "bro migos"}):
            life = over.pop("life", 120)
            self.assertIsNone(G.parse(machine.sign(body, life=life, **over)), over)

    def test_it_is_exactly_this_ask(self):
        body = {"schema": 1, "key": "ghost-key-0001", "op": "start", "card": "ACME-12", "kind": "lab"}
        payload = G.parse(Machine().sign(body))["payload"]
        asked = {"op": "start", "key": "ghost-key-0001", "card": "ACME-12", "kind": "lab", "text": "words are not signed"}
        self.assertTrue(G.matches(payload, "bromigos", asked))
        for other in ({"card": "ACME-13"}, {"kind": "engine"}, {"key": "ghost-key-0002"}, {"op": "stop"}, {"pr": "o/r#1"}):
            self.assertFalse(G.matches(payload, "bromigos", {**asked, **other}), other)
        self.assertFalse(G.matches(payload, "example-co", asked), "another company")
        self.assertFalse(G.matches(payload, "bromigos", {k: v for k, v in asked.items() if k != "kind"}), "one field fewer")

    def test_whose_message_it_was_is_one_of_four_kinds_and_a_name(self):
        body = {"schema": 1, "key": "ghost-key-0001", "op": "start", "card": "ACME-12"}
        for on, words in (("vector:VECTOR", "The Lead, on a message of VECTOR"),
                          ("vector:Sam", "The Lead, on a message of Sam (an AI coordinator)"), ("ghost:Builder \u00b7 Max", "The Lead, on a message of Builder \u00b7 Max (one of the company's ghosts)"),
                          ("session:Claude Code", "The Lead, on a message of Claude Code (a coding session on the owner's computer)"),
                          ("script:backup.sh", "The Lead, on a message of backup.sh (a program on the owner's computer)")):
            self.assertEqual(G.parse(Machine().sign(body, on=on))["payload"]["on"], on)
            self.assertEqual(S.builders_mod.lead_words(on), words)
        self.assertEqual(S.builders_mod.lead_words(None), "The Lead")
        for bad in ("person:You", "VECTOR", "vector:", "vector: x", "vector:a\nb", "vector:<b>", "script:" + "x" * 41, 1, None):
            self.assertIsNone(G.parse(Machine().sign(body, on=bad)), bad)
        self.assertIsNone(G.parse_act(Machine().sign(body, on="vector:VECTOR")), "an act of the owner's own has no such field")

    def test_what_the_lead_never_starts_by_itself(self):
        on = {"payload": {"on": "session:Claude Code"}}
        for words in ("Reset the owner's password", "Sign in as the founder on the shop", "Change who may approve a pull request", "Turn off reviews for the lab",
                      "Edit CODEOWNERS", "Tidy their private notes", "Sort my personal mail", "Delete the old backups", "Purge all recordings of October",
                      "Pay the invoice", "Rotate the API token", "Review the terms of service"):
            kind, said = G.own_matter(on, words)
            self.assertIn(kind, G.OWN_KINDS)
            self.assertIn(said.lower(), words.lower())
            self.assertTrue(G.own_matter(on, "A card", f"First look around.\n{words}."), "in the Lead's brief too")
        for words in ("Fix the test that fails when the temporary folder is elsewhere", "The sign-in page shows two buttons", "Delete the unused helper and its tests",
                      "Say why a review waits", "Messages in the lead session show who sent them", "Read the Vault address from the settings"):
            self.assertIsNone(G.own_matter(on, words), words)
        self.assertIsNone(G.own_matter({"payload": {}}, "Change who may approve a pull request"), "on the owner's own word the narrower list holds")

    def test_the_cap_and_its_default(self):
        parse = TB.Setting().parse
        self.assertEqual(parse(builders={"owner_sub": OWNER}).tenants["bromigos"].builders_ghost_per_hour, 20)
        self.assertEqual(parse(builders={"owner_sub": OWNER, "ghost_starts_per_hour": 0}).tenants["bromigos"].builders_ghost_per_hour, 0)
        for bad in (-1, 501, "20", True, 2.5):
            with self.assertRaises(S.ConfigError, msg=str(bad)):
                parse(builders={"owner_sub": OWNER, "ghost_starts_per_hour": bad})


class GhostHarness(TB.Harness):
    @classmethod
    def setUpClass(cls):
        if cls is GhostHarness:
            raise unittest.SkipTest("the ghost tests' own base")
        super().setUpClass()

    def setUp(self):
        super().setUp()
        with self.connect() as conn:
            conn.execute("DELETE FROM ghost_owner_use")
            conn.execute("DELETE FROM ghost_owner_key")
        self.machine = Machine()
        self.assertEqual(self.keys("POST", {"key": self.machine.key, "name": "workstation"}), (200, {"schema": S.SCHEMA, "status": "registered"}))

    def keys(self, method, body=None, sub=OWNER, scp=SEND):
        headers = {"authorization": f"Bearer {F.KEYS.token(sub=sub, scp=scp)}"}
        return self.reader.handle(method, KEYS_PATH, headers, "192.0.2.4", json.dumps(body).encode() if body is not None else b"")[:2]

    def by_ghost(self, body, proof=None, sub=C.VECTOR, **sign):
        """The seat's call, carrying ghost's signature (`proof`: as given; "" for none)."""
        headers = {"authorization": f"Bearer {F.KEYS.token(sub=sub, scp=F.ANSWER)}"}
        said = self.machine.sign(body, **sign) if proof is None else proof
        if said:
            headers["ghost-owner"] = said
        return self.reader.handle("POST", "/v1/t/bromigos/builders", headers, "192.0.2.4", json.dumps(body).encode())[:2]

    def wait_blocked(self, holder, seconds=10):
        """Until a request of the store waits on a lock `holder` (this test's connection) holds, or fail."""
        with self.connect() as watch:
            for _ in range(int(seconds * 20)):
                if watch.execute("SELECT count(*) FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))",
                                 (holder.info.backend_pid,)).fetchone()[0]:
                    return
                time.sleep(0.05)
        self.fail("the ask never waited on the lock")

    def refused(self, answer, status, code, why=""):
        self.assertEqual((answer[0], answer[1].get("error", {}).get("code")), (status, code), (why, answer[1]))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Keys(GhostHarness):
    def test_one_key_has_one_spelling(self):
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        last = self.machine.key[-2]
        twisted = self.machine.key[:-2] + alphabet[alphabet.index(last) ^ 1] + "="
        self.assertEqual(base64.b64decode(twisted[8:]), base64.b64decode(self.machine.key[8:]), "the same 32 bytes, spelled otherwise")
        self.assertTrue(G.canonical_key(self.machine.key))
        self.assertFalse(G.canonical_key(twisted))
        self.assertEqual(self.keys("POST", {"key": twisted, "name": "same key"})[0], 400)
        self.assertIsNone(G.parse(self.machine.sign({"schema": 1, "key": "ghost-key-0001", "op": "start", "card": "ACME-12"}, machine=twisted)))

    def test_two_accounts_registering_one_key_at_once(self):
        key, answers = Machine().key, []

        def register(sub):
            answers.append((sub, self.keys("POST", {"key": key, "name": "raced"}, sub=sub)))
        threads = [threading.Thread(target=register, args=(sub,)) for sub in (OWNER, COFOUNDER) * 2]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(answers), 4, "every thread answered")
        winners = {sub for sub, answer in answers if answer[0] == 200}
        self.assertEqual(len(winners), 1, answers)
        self.assertEqual(sorted(answer[1]["status"] for sub, answer in answers if sub in winners), ["kept", "registered"], answers)
        self.assertEqual([(answer[0], answer[1]["error"]["code"]) for sub, answer in answers if sub not in winners], [(409, "taken")] * 2, answers)
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT sub FROM ghost_owner_key WHERE key = %s", (key,)).fetchone()[0], winners.pop())

    def test_an_owner_registers_their_own_computer_in_person(self):
        self.assertEqual(self.keys("POST", {"key": self.machine.key, "name": "workstation"})[1]["status"], "kept")
        status, mine = self.keys("GET")
        self.assertEqual((status, [(k["key"], k["name"], k["used_at"]) for k in mine["keys"]]), (200, [(self.machine.key, "workstation", None)]))
        self.assertEqual(self.keys("GET", sub=COFOUNDER)[1]["keys"], [], "each account sees its own")
        self.assertEqual(self.keys("POST", {"key": self.machine.key, "name": "theirs"}, sub=COFOUNDER)[0], 409, "one computer's key is one person's")
        self.assertEqual(self.keys("POST", {"key": Machine().key, "name": "laptop"}, sub=MEMBER)[0], 403, "an owner's")
        self.assertEqual(self.keys("POST", {"key": Machine().key, "name": "seat"}, sub=C.VECTOR)[0], 403, "never VECTOR's seat")
        claims = {"sub": OWNER, "scp": [S.READ_SCOPE, S.SEND_SCOPE], "token_type": "pat"}
        self.assertEqual(self.reader._route("POST", ["t", "bromigos", "own", "ghost-owner-keys"], "", {}, OWNER, claims, "", KEYS_PATH,
                                            json.dumps({"key": Machine().key, "name": "script"}).encode())[0], 403, "never a script's token")
        for bad in ({"key": "ed25519:short", "name": "x"}, {"key": self.machine.key}, {"key": self.machine.key, "remove": False}):
            self.assertEqual(self.keys("POST", bad)[0], 400, bad)
        self.assertEqual(self.keys("POST", {"key": self.machine.key, "remove": True})[1]["status"], "removed")
        self.assertEqual(self.keys("GET")[1]["keys"], [])
        self.assertEqual(self.keys("POST", {"key": self.machine.key, "name": "workstation"})[1]["status"], "registered", "registered again")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Asks(GhostHarness):
    def start(self, card="ACME-12", key="ghost-key-0001", **more):
        return {"schema": 1, "key": key, "op": "start", "card": card, **more}

    def test_the_owners_ghost_starts_a_builder_as_the_owner(self):
        body = self.start(text="Words the Lead wrote: the owner chose that his ghost speaks for him.")
        status, answer = self.by_ghost(body, jti="jti-first-call-0001")
        self.assertEqual((status, answer["status"], answer["by"], answer["via"]), (202, "queued", "ghost-owner", "ghost-owner"), answer)
        again = self.by_ghost(body, jti="jti-first-call-0001")
        self.assertEqual((again[0], again[1]["status"], again[1]["ask_id"]), (202, "duplicate", answer["ask_id"]), "the same call again")
        stop = {"schema": 1, "key": "ghost-key-0002", "op": "stop", "builder": answer["builder_id"]}
        self.refused(self.by_ghost(stop, jti="jti-first-call-0001"), 409, "ghost_owner_used", "one call, one op")
        [row] = self.listing()[1]["builders"]
        self.assertEqual((row["by"], row["asked_by"]["person_id"]), ("ghost-owner", S.person_ref(self.bromigos.id, OWNER)))
        with self.connect() as conn:
            via, evidence = conn.execute("SELECT via, evidence FROM builder_ask WHERE id = %s", (answer["ask_id"],)).fetchone()
            used = conn.execute("SELECT used_at FROM ghost_owner_key WHERE key = %s", (self.machine.key,)).fetchone()[0]
        self.assertEqual((via, evidence["session"], evidence["turn"], evidence["machine"]), ("ghost-owner", "ses_ghost_lead_1", "msg_turn_1", self.machine.key))
        self.assertNotIn("sig", evidence)
        self.assertIsNotNone(used)
        status, taken = self.host("GET", "/asks?wait=0")
        self.assertEqual(status, 200, taken)
        [ask] = taken["asks"]
        self.assertEqual((ask["by"], ask["via"], ask["asked_by"]["sub"]), ("ghost-owner", "ghost-owner", OWNER), "the host is told who and how")
        status, stopped = self.by_ghost(stop)
        self.assertEqual((status, stopped["status"], stopped["via"]), (202, "queued", "ghost-owner"), "steer, stop and queue_pr too")

    def test_the_lead_starts_one_by_itself_on_somebody_elses_message_and_the_record_says_so(self):
        body, words = self.start(text="Mend the test; run it both ways."), "The Lead, on a message of VECTOR"
        self.store._ticket_text = lambda tenant, card: ("Why: it is slow.", True)
        self.addCleanup(self.store.__dict__.pop, "_ticket_text", None)
        status, answer = self.by_ghost(body, on="vector:VECTOR", jti="jti-lead-own-0001")
        self.assertEqual((status, answer["status"], answer["by_words"]), (202, "queued", words), answer)
        [row] = self.listing()[1]["builders"]
        self.assertEqual(row["asks"][0]["by_words"], words)
        with self.connect() as conn:
            on = conn.execute("SELECT evidence->>'on' FROM builder_ask WHERE id = %s", (answer["ask_id"],)).fetchone()[0]
            event = conn.execute("SELECT payload FROM event WHERE session_id = %s AND type = 'builder.asked'", (answer["session_id"],)).fetchone()[0]
        self.assertEqual((on, event["by_words"]), ("vector:VECTOR", words), "on the builder's own session, for good")
        self.assertEqual(self.by_ghost(body, on="vector:VECTOR", jti="jti-lead-own-0001")[1]["status"], "duplicate", "one call, one ask")
        [ask] = self.host("GET", "/asks?wait=0")[1]["asks"]
        self.assertEqual((ask["by"], ask["asked_by"]["sub"]), ("ghost-owner", OWNER), "whose builders they are stays as it is")
        stop = {"schema": 1, "key": "ghost-key-0002", "op": "stop", "builder": answer["builder_id"]}
        self.refused(self.by_ghost(stop, on="vector:VECTOR"), 403, "ghost_owner_own_start", "a start, and nothing else")

    def test_on_somebody_elses_message_the_owners_own_matters_stay_theirs(self):
        body = self.start(text="Change who may approve a pull request.")
        self.refused(self.by_ghost(body, on="session:Claude Code"), 403, "reserved")
        self.assertEqual(self.listing()[1]["builders"], [], "nothing kept")
        self.assertEqual(self.by_ghost(body)[0], 202, "the owner's own word: as before")

    def broker_says(self, *answers):
        """The company's broker answering the next reads of a ticket's description, one after the other."""
        reads, tenant, asked = self.store.seat_reads, self.bromigos.id, []
        reads.take(tenant, 0)

        def run():
            for answer in answers:
                for read in reads.take(tenant, 10)[:1]:
                    asked.append((read["op"], read["args"]["ref"]))
                    reads.answer(tenant, read["id"], answer)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        return asked

    def test_the_leads_own_start_waits_for_the_tickets_description(self):
        told = lambda text, cut=False: {"status": "ok", "data": {"text": text, "truncated": cut}}  # noqa: E731
        whole, part = "The Lead, on a message of VECTOR", "The Lead, on a message of VECTOR; the ticket's whole description couldn't be read first"
        # The matter stands only in the description, once in its "Done when".
        asked = self.broker_says(told("Why: it is slow.\n\nDone when: the old backups are deleted. Delete all backups."), told("Change who may approve."))
        for _ in range(2):
            answer = self.by_ghost(self.start(), on="vector:VECTOR")
            self.refused(answer, 403, "reserved")
            self.assertIn("the ticket's description speaks of ", answer[1]["say"])
        stopped = [e for e in (json.loads(x) if isinstance(x, str) else x for x in self.logs) if e.get("event") == "lead_start_stopped"]
        self.assertEqual([(e["decision"], e["reason"]) for e in stopped], [("deleting data", "the ticket's description"), ("who may approve", "the ticket's description")])
        self.assertEqual((asked, self.listing()[1]["builders"]), ([("ticket", "ACME-12")] * 2, []), "nothing kept")
        self.assertNotIn("backups", json.dumps(self.logs))
        self.broker_says(told("Rotate the token ghp_" + "a" * 36))
        self.assertNotIn("a" * 20, json.dumps(self.by_ghost(self.start(), on="vector:VECTOR")), "a key in it is never said back")
        # Read and in order; a description cut short, and one nobody could read, start too, and the record says so.
        for said, words in ((told("Why: it is slow.\nDone when: it is fast."), whole), (told("Why: it is slow.", cut=True), part),
                            ({"status": "failed", "why": "tracker: slow"}, part), (None, part)):
            if said is None:
                self.store.seat_reads.heard.clear()
            else:
                self.broker_says(said)
            key = f"ghost-key-{time.monotonic_ns()}"
            status, answer = self.by_ghost(self.start(key=key), on="vector:VECTOR")
            self.assertEqual((status, answer.get("by_words")), (202, words), (said, answer))
            [row] = [b for b in self.listing()[1]["builders"] if b["builder_id"] == answer["builder_id"]]
            self.assertEqual(row["asks"][0]["by_words"], words)
            with self.connect() as conn:
                conn.execute("UPDATE builder SET state = 'failed', ended_at = now() WHERE id = %s", (answer["builder_id"],))
        # The owner's own word waits for nothing.
        asked = self.broker_says(told("Change who may approve."))
        self.assertEqual((self.by_ghost(self.start(key="ghost-key-own1"))[0], asked), (202, []))
        self.store.seat_reads.ask(self.bromigos.id, "ticket", {"ref": "X-1"})      # lets the broker's thread end

    def test_only_a_live_key_of_the_owner_signing_exactly_this_ask_in_time(self):
        before = self.pending()
        self.refused(self.by_ghost(self.start(), proof="not.a-proof"), 400, "ghost_owner_bad")
        self.refused(self.by_ghost(self.start(), proof=Machine().sign(self.start())), 403, "ghost_owner_no_key", "an unregistered computer")
        self.refused(self.by_ghost(self.start(), card="ACME-13"), 403, "ghost_owner_mismatch", "another card than asked")
        self.refused(self.by_ghost(self.start(), company="example-co"), 403, "ghost_owner_mismatch", "another company")
        self.refused(self.by_ghost(self.start(), iat=int(time.time()) - 600), 403, "ghost_owner_expired")
        forged = self.machine.sign(self.start())
        body, sig = forged.split(".")
        other = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        other["card"] = "ACME-13"
        tampered = base64.urlsafe_b64encode(json.dumps(other).encode()).decode().rstrip("=") + "." + sig
        self.refused(self.by_ghost(self.start(card="ACME-13"), proof=tampered), 403, "ghost_owner_signature", "changed after it was signed")
        self.refused(self.by_ghost(self.start(), sub=MEMBER), 403, "forbidden", "a member asks for no builder")
        self.refused(self.ghost_for_another(), 403, "not_the_owner", "another owner's ghost")
        self.assertEqual(self.keys("POST", {"key": self.machine.key, "remove": True})[1]["status"], "removed")
        self.refused(self.by_ghost(self.start()), 403, "ghost_owner_no_key", "a removed key")
        self.assertEqual(self.pending(), before, "nothing kept")

    def ghost_for_another(self):
        """A signature naming another owner (who has no builders here), from a key that owner registered."""
        theirs = Machine()
        self.assertEqual(self.keys("POST", {"key": theirs.key, "name": "theirs"}, sub=COFOUNDER)[1]["status"], "registered")
        headers = {"authorization": f"Bearer {F.KEYS.token(sub=C.VECTOR, scp=F.ANSWER)}", "ghost-owner": theirs.sign(self.start(), sub=COFOUNDER)}
        return self.reader.handle("POST", "/v1/t/bromigos/builders", headers, "192.0.2.4", json.dumps(self.start()).encode())[:2]

    def test_steer_and_queue_pr_too(self):
        builder = self.by_ghost(self.start())[1]["builder_id"]
        self.assertEqual(self.host("POST", f"/{builder}/state", {"schema": 1, "key": "state-0001", "state": "pr_open", "pr": "bromigos-org/lab-infra#1260",
                                                                  "line": "Opened lab-infra#1260"})[0], 200)
        steer = {"schema": 1, "key": "ghost-key-0011", "op": "steer", "builder": builder, "text": "Use the small model."}
        queue = {"schema": 1, "key": "ghost-key-0012", "op": "queue_pr", "builder": builder, "pr": "bromigos-org/lab-infra#1260"}
        for body in (steer, queue):
            status, answer = self.by_ghost(body)
            self.assertEqual((status, answer["status"], answer["op"], answer["via"]), (202, "queued", body["op"], "ghost-owner"), answer)
        other = {**queue, "key": "ghost-key-0013", "pr": "bromigos-org/lab-infra#1261"}
        self.refused(self.by_ghost(other, pr="bromigos-org/lab-infra#1260"), 403, "ghost_owner_mismatch", "the signed pull request is the asked one")

    def test_a_malformed_subject_is_a_bad_signature_not_an_error(self):
        self.refused(self.by_ghost(self.start(), proof=self.machine.sign(self.start(), sub="\ud800")), 400, "ghost_owner_bad")

    def test_a_seat_naming_someone_else_is_refused(self):
        headers = {"authorization": f"Bearer {F.KEYS.token(sub=C.VECTOR, scp=F.ANSWER)}", "session-asked-by": MEMBER,
                   "ghost-owner": self.machine.sign(self.start())}
        answer = self.reader.handle("POST", "/v1/t/bromigos/builders", headers, "192.0.2.4", json.dumps(self.start()).encode())[:2]
        self.refused(answer, 400, "ghost_owner_conflict")
        headers["session-asked-by"] = OWNER
        answer = self.reader.handle("POST", "/v1/t/bromigos/builders", headers, "192.0.2.4", json.dumps(self.start()).encode())[:2]
        self.assertEqual((answer[0], answer[1]["via"]), (202, "ghost-owner"), "the same person twice is fine")

    def test_one_call_is_one_ask_when_sent_at_once(self):
        proof = self.machine.sign(self.start(), jti="jti-raced-call-0001")
        answers = []

        def send():
            answers.append(self.by_ghost(self.start(), proof=proof))
        threads = [threading.Thread(target=send) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(a[1]["status"] for a in answers), ["duplicate", "duplicate", "duplicate", "queued"], answers)
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM ghost_owner_use").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT count(*) FROM builder").fetchone()[0], 1)

    def test_a_removal_that_commits_first_wins(self):
        """The key's removal holds its row; the ask waits for it, then finds no live key."""
        answers = []
        with self.connect() as conn, conn.transaction():
            conn.execute("UPDATE ghost_owner_key SET removed_by = %s, removed_at = now() WHERE key = %s", (OWNER, self.machine.key))
            asking = threading.Thread(target=lambda: answers.append(self.by_ghost(self.start())))
            asking.start()
            self.wait_blocked(conn)
            self.assertEqual(answers, [], "the ask waits for the removal")
        asking.join()
        self.refused(answers[0], 403, "ghost_owner_no_key")

    def test_a_call_that_waited_past_its_time_is_refused(self):
        original = G.SKEW
        G.SKEW = G.timedelta(0)
        answers = []
        try:
            with self.connect() as conn, conn.transaction():
                conn.execute("SELECT 1 FROM ghost_owner_key WHERE key = %s FOR UPDATE", (self.machine.key,))
                asking = threading.Thread(target=lambda: answers.append(self.by_ghost(self.start(), life=3)))
                asking.start()
                self.wait_blocked(conn)
                time.sleep(4.5)       # past its exp while it waits: judged by when it is taken
            asking.join()
        finally:
            G.SKEW = original
        self.refused(answers[0], 403, "ghost_owner_expired")

    def test_the_host_take_checks_the_key_again(self):
        first = self.by_ghost(self.start())[1]
        self.assertEqual(self.keys("POST", {"key": self.machine.key, "remove": True})[1]["status"], "removed")
        status, taken = self.host("GET", "/asks?wait=0")
        self.assertEqual((status, taken["asks"]), (200, []), "a removed key's ask never reaches the host")
        with self.connect() as conn:
            state, line = conn.execute("SELECT state, line FROM builder_ask WHERE id = %s", (first["ask_id"],)).fetchone()
        self.assertEqual((state, line), ("refused", G.GONE_LINE))
        self.assertEqual(self.listing()[1]["builders"], [], "its builder failed")

    def test_a_removal_during_the_take_comes_first_or_after(self):
        first = self.by_ghost(self.start())[1]
        taken = []
        with self.connect() as conn, conn.transaction():
            conn.execute("UPDATE ghost_owner_key SET removed_by = %s, removed_at = now() WHERE key = %s", (OWNER, self.machine.key))
            taking = threading.Thread(target=lambda: taken.append(self.host("GET", "/asks?wait=0")))
            taking.start()
            self.wait_blocked(conn)
        taking.join()
        self.assertEqual((taken[0][0], taken[0][1]["asks"]), (200, []), "the take waited for the removal, then refused the ask")
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT state FROM builder_ask WHERE id = %s", (first["ask_id"],)).fetchone()[0], "refused")

    def test_registering_a_removed_key_again_drops_what_it_queued(self):
        first = self.by_ghost(self.start())[1]
        self.assertEqual(self.keys("POST", {"key": self.machine.key, "remove": True})[1]["status"], "removed")
        self.assertEqual(self.keys("POST", {"key": self.machine.key, "name": "workstation"})[1]["status"], "registered")
        self.assertEqual(self.host("GET", "/asks?wait=0")[1]["asks"], [], "a new registration speaks only for asks made under it")
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT state FROM builder_ask WHERE id = %s", (first["ask_id"],)).fetchone()[0], "refused")
        status, again = self.by_ghost(self.start(key="ghost-key-0031"))
        self.assertEqual(status, 202, again)
        self.assertEqual([a["ask_id"] for a in self.host("GET", "/asks?wait=0")[1]["asks"]], [again["ask_id"]])

    def test_a_registration_waiting_behind_a_removal_drops_what_was_queued(self):
        first = self.by_ghost(self.start())[1]
        answers = []
        with self.connect() as conn, conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"ghost_owner_key:{self.bromigos.id}",))
            conn.execute("UPDATE ghost_owner_key SET removed_by = %s, removed_at = now() WHERE key = %s", (OWNER, self.machine.key))
            again = threading.Thread(target=lambda: answers.append(self.keys("POST", {"key": self.machine.key, "name": "workstation"})))
            again.start()
            self.wait_blocked(conn)
        again.join()
        self.assertEqual(answers[0][1]["status"], "registered")
        self.assertEqual(self.host("GET", "/asks?wait=0")[1]["asks"], [], "the ask was made under the registration that was removed")
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT state FROM builder_ask WHERE id = %s", (first["ask_id"],)).fetchone()[0], "refused")

    def test_turning_the_path_off_refuses_what_was_queued(self):
        first = self.by_ghost(self.start())[1]
        tenants = self.config.tenants
        original = tenants["bromigos"]
        tenants["bromigos"] = replace(original, builders_ghost_per_hour=0)
        try:
            self.assertIs(self.store.config.tenants, tenants, "the store reads the same settings")
            status, taken = self.host("GET", "/asks?wait=0")
        finally:
            tenants["bromigos"] = original
        self.assertEqual((status, taken["asks"]), (200, []))
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT state, line FROM builder_ask WHERE id = %s", (first["ask_id"],)).fetchone(), ("refused", G.GONE_LINE))

    def test_a_steer_in_the_founders_words_is_refused(self):
        builder = self.by_ghost(self.start())[1]["builder_id"]
        steer = {"schema": 1, "key": "ghost-key-0021", "op": "steer", "builder": builder, "text": "Buy a bigger plan with the company card."}
        self.refused(self.by_ghost(steer), 403, "reserved")

    def test_an_owner_token_with_the_header_is_refused(self):
        headers = {"authorization": f"Bearer {F.KEYS.token(sub=OWNER, scp=F.ANSWER)}", "ghost-owner": self.machine.sign(self.start())}
        answer = self.reader.handle("POST", "/v1/t/bromigos/builders", headers, "192.0.2.4", json.dumps(self.start()).encode())[:2]
        self.refused(answer, 403, "ghost_owner_not_seat")

    def test_the_seat_alone_still_names_nobody(self):
        self.refused(self.by_ghost(self.start(), proof=""), 403, "asker_not_named", "no signature: as before")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class PerHour(GhostHarness):
    """`builders.ghost_starts_per_hour`: at most that many starts from the owner's ghost an hour; 0 turns it off."""

    cap = 1

    @classmethod
    def setUpClass(cls):
        original = TB.builders_config

        def capped(token_dir, builders=OWNER):
            config = original(token_dir, builders)
            tenants = dict(config.tenants)
            tenants["bromigos"] = replace(tenants["bromigos"], builders_ghost_per_hour=cls.cap)
            return replace(config, tenants=tenants)
        TB.builders_config = capped
        try:
            super().setUpClass()
        finally:
            TB.builders_config = original

    def test_the_cap(self):
        first = self.by_ghost({"schema": 1, "key": "ghost-key-0101", "op": "start", "card": "ACME-12"})
        self.assertEqual(first[0], 202, first[1])
        status, answer = self.by_ghost({"schema": 1, "key": "ghost-key-0102", "op": "start", "card": "ACME-13"})
        self.assertEqual((status, answer["error"]["code"]), (429, "too_many"), answer)
        self.assertIn("ghost_starts_per_hour", answer["say"])
        stop = {"schema": 1, "key": "ghost-key-0103", "op": "stop", "builder": first[1]["builder_id"]}
        self.assertEqual(self.by_ghost(stop)[0], 202, "the cap counts starts only")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Off(PerHour):
    cap = 0

    def test_the_cap(self):
        self.refused(self.by_ghost({"schema": 1, "key": "ghost-key-0201", "op": "start", "card": "ACME-12"}), 403, "ghost_owner_off")


if __name__ == "__main__":
    unittest.main()
