"""Asking a builder again after a refusal (ticket 4656; builders.py `asked_before`, `free_key`; docs/sessions.md,
"VECTOR's builders").

The same key is the same ask while that ask is pending, taken by the host or done: the store answers `duplicate`
with it. Once the host refused or failed it, the same key asks again: a new ask, with a new ask_id, which the host
takes; the old row keeps its history under a freed key, so the key stays unique. A ghost-owner signature is single
use whatever became of its ask. The routes need a Postgres (SESSIONS_TEST_DSN); the host's answers go through its
real route (`POST .../builders/asks/{id}/result`), whose states are builders.RESULTS."""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import builders as B  # noqa: E402
import test_builders as TB  # noqa: E402
import test_ghost_owner as TG  # noqa: E402
from test_sessions import DSN  # noqa: E402


class AgainHelpers:
    def take_one(self):
        status, taken = self.host("GET", "/asks?wait=0")
        self.assertEqual(status, 200, taken)
        self.assertEqual(len(taken["asks"]), 1, taken)
        return taken["asks"][0]

    def answer(self, ask_id, state, line="The host's answer"):
        status, answer = self.host("POST", f"/asks/{ask_id}/result", {"schema": 1, "state": state, "line": line})
        self.assertEqual(status, 200, answer)
        return answer

    def rows(self):
        with self.connect() as conn:
            return conn.execute("SELECT id, key_hash, state FROM builder_ask ORDER BY asked_at").fetchall()


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class AskAgain(AgainHelpers, TB.Harness):
    def test_a_repeat_while_pending_taken_or_done_is_the_same_ask(self):
        status, first = self.start()
        self.assertEqual((status, first["status"]), (202, "queued"), first)
        again = self.start()
        self.assertEqual((again[0], again[1]["status"], again[1]["ask_id"]), (202, "duplicate", first["ask_id"]), "pending")
        ask = self.take_one()
        self.assertEqual(ask["ask_id"], first["ask_id"])
        again = self.start()
        self.assertEqual((again[0], again[1]["status"], again[1]["ask_id"]), (202, "duplicate", first["ask_id"]), "taken: started")
        self.answer(ask["ask_id"], "done", "Started in ghost")
        again = self.start()
        self.assertEqual((again[0], again[1]["status"], again[1]["ask_id"]), (202, "duplicate", first["ask_id"]), "done")
        self.assertEqual(len(self.rows()), 1, "no second ask")
        self.assertEqual(self.host("GET", "/asks?wait=0")[1]["asks"], [], "nothing new for the host")

    def test_a_repeat_after_the_host_refused_or_failed_is_a_new_ask(self):
        for state in ("refused", "failed"):
            with self.subTest(state=state):
                self.setUp()
                key = f"vector-again-{state}"
                status, first = self.start(key=key)
                self.assertEqual((status, first["status"]), (202, "queued"), first)
                ask = self.take_one()
                self.answer(ask["ask_id"], state, "The builder host ran old code")
                [(_, stored, _)] = self.rows()    # the key as the store wrote it for the first ask
                status, again = self.start(key=key)
                self.assertEqual((status, again["status"], again["op"]), (202, "queued", "start"), again)
                self.assertRegex(again["ask_id"], B.ASK_ID_RE.pattern)
                self.assertNotEqual(again["ask_id"], first["ask_id"], "a new ask")
                self.assertNotEqual(again["builder_id"], first["builder_id"], "the refused start's builder ended; a new one")
                self.assertIn("asked again after a refusal", again["say"].lower())
                taken = self.take_one()
                self.assertEqual((taken["ask_id"], taken["op"], taken["builder_id"]), (again["ask_id"], "start", again["builder_id"]),
                                 "the host takes the new ask")
                rows = {row[0]: row for row in self.rows()}
                self.assertEqual(set(rows), {first["ask_id"], again["ask_id"]})
                self.assertEqual(rows[first["ask_id"]][2], state, "the old ask keeps what became of it")
                self.assertEqual(rows[again["ask_id"]][1], stored, "the new ask holds the key the first one was stored under")
                self.assertNotEqual(rows[first["ask_id"]][1], stored, "the old row's key was freed")
                self.assertRegex(rows[first["ask_id"]][1], r"^[0-9a-f]{64}$", "still a key the column takes")
                # And now the new ask is the one a repeat finds.
                status, third = self.start(key=key)
                self.assertEqual((status, third["status"], third["ask_id"]), (202, "duplicate", again["ask_id"]))

    def test_a_refused_steer_asked_again_reaches_the_builder(self):
        builder = self.start()[1]["builder_id"]
        self.answer(self.take_one()["ask_id"], "done", "Started in ghost")
        steer = {"schema": 1, "key": "vector-steer-again", "op": "steer", "builder": builder, "text": "Run the chart tests first."}
        status, first = self.ask(steer)
        self.assertEqual(status, 202, first)
        self.answer(self.take_one()["ask_id"], "refused", "The ghost session was not reachable")
        status, again = self.ask(steer)
        self.assertEqual((status, again["status"]), (202, "queued"), again)
        self.assertNotEqual(again["ask_id"], first["ask_id"])
        self.assertIn("asked again after a refusal", again["say"].lower())
        taken = self.take_one()
        self.assertEqual((taken["ask_id"], taken["op"], taken.get("text")), (again["ask_id"], "steer", "Run the chart tests first."))

    def test_a_refused_key_is_still_never_another_op(self):
        builder = self.start()[1]["builder_id"]
        self.answer(self.take_one()["ask_id"], "done", "Started in ghost")
        stop = {"schema": 1, "key": "vector-stop-again", "op": "stop", "builder": builder}
        self.assertEqual(self.ask(stop)[0], 202)
        self.answer(self.take_one()["ask_id"], "refused", "Not stopped")
        status, answer = self.ask({"schema": 1, "key": "vector-stop-again", "op": "steer", "builder": builder, "text": "x"})
        self.assertEqual((status, answer["error"]["code"]), (409, "conflict"), answer)

    def test_a_repeat_the_store_refuses_keeps_the_old_key(self):
        """Asked again while the card has a builder of another ask: refused, and the refused ask still holds its key."""
        status, first = self.start(key="vector-again-busy")
        self.answer(self.take_one()["ask_id"], "refused", "Not now")
        other = self.start(key="vector-again-other")[1]
        self.assertEqual(other["status"], "queued", other)
        before = self.rows()
        status, again = self.start(key="vector-again-busy")
        self.assertEqual((status, again["error"]["code"]), (409, "already"), again)
        self.assertEqual(self.rows(), before, "nothing freed, nothing added")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class GhostAskAgain(AgainHelpers, TG.GhostHarness):
    def body(self, key="ghost-again-0001"):
        return {"schema": 1, "key": key, "op": "start", "card": "ACME-12"}

    def test_a_refused_ghost_signature_is_still_used(self):
        proof = self.machine.sign(self.body(), jti="jti-refused-call-0001")
        status, first = self.by_ghost(self.body(), proof=proof)
        self.assertEqual((status, first["status"]), (202, "queued"), first)
        self.answer(self.take_one()["ask_id"], "refused", "The builder host ran old code")
        status, again = self.by_ghost(self.body(), proof=proof)
        self.assertEqual((status, again["status"], again["ask_id"]), (202, "duplicate", first["ask_id"]), "the same signed call is the ask it made")
        stop = {"schema": 1, "key": "ghost-again-0002", "op": "stop", "builder": first["builder_id"]}
        self.refused(self.by_ghost(stop, jti="jti-refused-call-0001"), 409, "ghost_owner_used", "one call, one op")
        self.assertEqual(len(self.rows()), 1, "no new ask from a used signature")
        self.assertEqual(self.host("GET", "/asks?wait=0")[1]["asks"], [])

    def test_a_new_ghost_signature_on_a_refused_key_asks_again(self):
        status, first = self.by_ghost(self.body(), jti="jti-refused-call-0002")
        self.answer(self.take_one()["ask_id"], "refused", "The builder host ran old code")
        status, again = self.by_ghost(self.body(), jti="jti-new-call-0003")
        self.assertEqual((status, again["status"], again["via"]), (202, "queued", "ghost-owner"), again)
        self.assertNotEqual(again["ask_id"], first["ask_id"])
        self.assertEqual(self.take_one()["ask_id"], again["ask_id"])


if __name__ == "__main__":
    unittest.main()
