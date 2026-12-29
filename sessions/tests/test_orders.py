"""Stop, pause and resume as orders (docs/sessions.md, "Orders"): an
owner's order on a ghost's work, refused with a plain reason when it cannot
be done, in words that say what truly happens (a run working now or not),
handed to the working run (the newest; older ones superseded) and to the
tick (as a choice), and followed by every owner's screen.

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
from test_requests import tenant_of  # noqa: E402
from test_sessions import COFOUNDER, MEMBER, OWNER, VIEWER, fleet_event  # noqa: E402
from test_talk import TalkCase  # noqa: E402

CONTROL_ON = {"control": {"state": "available", "say": "Stop, pause, resume.", "open": None}}


class OrderCase(TalkCase):
    def work(self, n, orders=True):
        anchor = f"github:42#{n}"
        event = fleet_event(key=f"{n}/1", anchor=anchor)
        if orders:
            event["session"]["capabilities"] = CONTROL_ON
        status, answer = self.post([event])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        return anchor, answer["receipts"][0]["session_id"]

    def order(self, session, kind, sub=None, key=None, reason=None, **kw):
        body = {"schema": 1, "key": key or os.urandom(16).hex(), "order": kind, "device": {"id": "pixel", "surface": "phone"}}
        if reason is not None:
            body["reason"] = reason
        return self.call("POST", f"/v1/t/bromigos/sessions/{session}/orders", body, **({"sub": sub} if sub else {}), **kw)

    def settle(self, order_id, state="done", line="ok"):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        return self.writer.handle("POST", f"/v1/choices/{order_id}/outcome", headers, "x", json.dumps({"state": state, "line": line}).encode())[:2]


class Words(OrderCase):
    def test_stop_says_what_it_does(self):
        anchor, session = self.work(8901)
        status, answer = self.order(session, "stop")
        self.assertEqual((status, answer["live"]), (202, False))
        self.assertIn("will not start again until someone starts it. No ghost is working on it now", answer["say"])
        self.settle(answer["order_id"])
        anchor, session = self.work(8902)
        self.ghost(anchor, "GET", "/v1/ghost/orders?wait=0")                     # a run calls in: working now
        status, answer = self.order(session, "stop")
        self.assertTrue(answer["live"])
        self.assertIn("the ghost ends before its next step", answer["say"])
        self.assertIn("kept as a pull request", answer["say"])
        self.assertIn("a handoff note says what it did", answer["say"])

    def test_pause_and_resume(self):
        anchor, session = self.work(8903)
        self.ghost(anchor, "GET", "/v1/ghost/orders?wait=0")
        paused = self.order(session, "pause")[1]
        self.assertIn("holds before its next step until you resume it", paused["say"])
        self.assertIn("The run's clock keeps running", paused["say"])
        self.settle(paused["order_id"])
        status, answer = self.order(session, "pause")
        self.assertEqual((status, answer["error"]["code"]), (409, "already_paused"))
        resumed = self.order(session, "resume")[1]
        self.assertIn("goes on from where it held", resumed["say"])
        self.settle(resumed["order_id"])
        status, answer = self.order(session, "resume")
        self.assertEqual((status, answer["error"]["code"], answer["say"][-13:]), (409, "not_paused", "isn't paused."))


class Refusals(OrderCase):
    def test_plain_reasons(self):
        _a, off = self.work(8911, orders=False)
        status, answer = self.order(off, "stop")
        self.assertEqual((status, answer["error"]["code"]), (409, "not_enabled"))
        self.assertIn("aren't turned on", answer["say"])
        anchor, session = self.work(8912)
        # Changed on purpose (the coordinator's decision
        # in that ticket): a member's stop is no longer refused; it is an ask
        # that waits for an owner and stops nothing by itself (MemberAsks).
        status, answer = self.order(session, "stop", sub=MEMBER)
        self.assertEqual((status, answer["status"]), (202, "asked"))
        status, answer = self.order(session, "stop", sub=VIEWER)
        self.assertEqual(status, 403, "a viewer gives no orders and asks for none")
        first = self.order(session, "pause")[1]
        status, answer = self.order(session, "stop", sub=COFOUNDER)
        self.assertEqual((status, answer["error"]["code"]), (409, "order_pending"))
        self.assertIn("still being carried out", answer["say"])
        self.settle(first["order_id"])
        self.post([fleet_event(type_="pr.merged", anchor=anchor, payload={"repo": "app", "pr": 9}, source={"adapter": "gh-pr", "key": "pr/42/8912/merged"})])
        status, answer = self.order(session, "stop")
        self.assertEqual((status, answer["error"]["code"]), (409, "ended"))
        self.assertIn("has already ended; there is nothing to stop", answer["say"])

    def test_the_same_key_is_one_order(self):
        _a, session = self.work(8913)
        key = os.urandom(16).hex()
        one, two = self.order(session, "stop", key=key)[1], self.order(session, "stop", key=key)[1]
        self.assertEqual((one["order_id"], two["status"]), (two["order_id"], "duplicate"))


class TheRun(OrderCase):
    def test_the_newest_order_and_what_the_run_did(self):
        anchor, session = self.work(8921)
        self.ghost(anchor, "GET", "/v1/ghost/orders?wait=0")
        pause = self.order(session, "pause")[1]
        self.settle(pause["order_id"])
        resume = self.order(session, "resume")[1]
        page = self.ghost(anchor, "GET", "/v1/ghost/orders?wait=0")[1]
        self.assertEqual([o["order_id"] for o in page["orders"]], [resume["order_id"]], "the newest only")
        state = self.call("GET", f"/v1/t/bromigos/orders/{pause['order_id']}")[1]
        self.assertEqual(state["run_state"], "superseded")
        status, answer = self.ghost(anchor, "POST", f"/v1/ghost/orders/{resume['order_id']}/done", {"line": "Resumed at 14:03 UTC: the ghost goes on."})
        self.assertEqual((status, answer["status"]), (200, "applied"))
        self.assertEqual(self.ghost(anchor, "POST", f"/v1/ghost/orders/{resume['order_id']}/done", {"line": "again"})[1]["status"], "unchanged")
        other, _o = self.work(8922)
        self.assertEqual(self.ghost(other, "POST", f"/v1/ghost/orders/{resume['order_id']}/done", {"line": "x"})[0], 404, "only its own session's")
        state = self.call("GET", f"/v1/t/bromigos/orders/{resume['order_id']}", sub=MEMBER)[1]
        self.assertEqual((state["run_state"], state["run_line"], state["order"]), ("done", "Resumed at 14:03 UTC: the ghost goes on.", "resume"))
        self.assertIn("Resumed at 14:03 UTC", [line["text"] for line in self.lines(session) if line["kind"] == "order"][-1])
        self.assertEqual(self.ghost(anchor, "GET", "/v1/ghost/orders?wait=0")[1]["orders"], [])

    def test_the_tick_reads_orders_as_choices(self):
        _a, session = self.work(8923)
        order = self.order(session, "stop")[1]
        page = self.store.tick_choices(tenant_of(self.config), 0, 100)
        mine = [c for c in page["choices"] if c["choice_id"] == order["order_id"]]
        self.assertEqual([c["choice"] for c in mine], ["stop"])
        self.settle(order["order_id"], line="Stopped: it will not start again until someone starts it (agent-ready is off the issue).")
        state = self.call("GET", f"/v1/t/bromigos/orders/{order['order_id']}")[1]
        self.assertEqual((state["state"], state["line"][:8]), ("done", "Stopped:"))


class Signed(OrderCase):
    def keys(self):
        return self.reader.handle("GET", "/v1/keys", {}, "x")[1]["resolution"]

    def test_every_order_carries_a_signed_record(self):
        anchor, session = self.work(8931)
        reason = "it is rewriting the billing tables"
        status, answer = self.order(session, "stop", reason=reason)
        self.assertEqual(status, 202, answer)
        record, sig = answer["record"], answer["sig"]
        self.assertEqual((record["order_id"], record["order"], record["session_id"], record["given_by"], record["role"], record["via"]),
                         (answer["order_id"], "stop", session, OWNER, "owner", "phone"))
        self.assertEqual(record["reason_sha256"], hashlib.sha256(reason.encode()).hexdigest(), "the reason's digest, never its words")
        self.assertTrue(S.verify_resolution(record, sig, self.keys(), S.ORDER_DOMAIN), "checked against the store's published keys")
        self.assertFalse(S.verify_resolution({**record, "order": "pause"}, sig, self.keys(), S.ORDER_DOMAIN), "a changed record does not check")
        self.assertFalse(S.verify_resolution(record, sig, self.keys()), "not a resolution's signature")
        self.assertFalse(S.verify_resolution(record, sig, self.keys(), S.DIRECTION_DOMAIN), "nor a direction's")
        state = self.call("GET", f"/v1/t/bromigos/orders/{answer['order_id']}", sub=MEMBER)[1]
        self.assertEqual((state["record"], state["sig"]), (record, sig), "the same record, as the store kept it")
        again = self.order(session, "stop", key=None)[1]
        self.assertEqual(again["error"]["code"], "order_pending")
        # The order's words are on its row only: no event of the session holds them.
        events = self.store.events(tenant_of(self.config), session, 0, 500)["events"]
        self.assertNotIn("billing tables", json.dumps(events))
        import psycopg
        conn = self.connect()
        try:
            with self.assertRaises(psycopg.Error, msg="a signed order does not change, whatever the code says"):
                with conn.transaction():
                    S.as_tenant(conn, tenant_of(self.config).id)
                    conn.execute("UPDATE choice SET record = record || '{\"order\": \"pause\"}' WHERE id = %s", (answer["order_id"],))
        finally:
            conn.close()

    def test_no_key_no_order_and_no_answer(self):
        anchor, session = self.work(8933)
        asked = self.order(session, "stop", sub=MEMBER)[1]
        kept, self.store.signer = self.store.signer, S.Signer("")
        try:
            status, answer = self.order(session, "pause")
            self.assertEqual((status, answer["error"]["code"]), (503, "unavailable"), "the same words as an answer without the key")
            status, answer = self.call("POST", f"/v1/t/bromigos/requests/{asked['request_id']}/answer",
                                       {"schema": 1, "version": 1, "choice": "yes", "note": None, "answer_key": "a" * 32,
                                        "device": {"id": "pixel", "surface": "phone"}})
            self.assertEqual((status, answer["error"]["code"]), (503, "unavailable"))
        finally:
            self.store.signer = kept
        self.assertEqual(self.ghost(anchor, "GET", "/v1/ghost/orders?wait=0")[1]["orders"], [], "nothing kept unsigned")
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/requests/{asked['request_id']}")[1]["state"], "open")

    def test_a_personal_access_token_is_refused(self):
        _a, session = self.work(8932)
        token = "bmg_pat_" + "o" * 40
        self.pats[token] = {"active": True, "sub": OWNER, "scopes": ["lab:read", "ghosts:send", "ghosts:answer"], "exp": 9999999999,
                            "token_type": "personal_access_token"}
        status, answer = self.order(session, "stop", token=token)
        self.assertEqual((status, answer["error"]["code"]), (403, "scope_missing"), "whatever the account system says the token carries")
        self.assertEqual(self.ghost(f"github:42#8932", "GET", "/v1/ghost/orders?wait=0")[1]["orders"], [])


class MemberAsks(OrderCase):
    """A member's stop, pause or resume is a request card for an owner: only
    an owner answers it, an owner's yes is that owner's signed order, and the
    ask itself never stops anything."""

    def nothing_given(self, anchor, session):
        self.assertEqual(self.ghost(anchor, "GET", "/v1/ghost/orders?wait=0")[1]["orders"], [], "the run is handed nothing")
        page = self.store.tick_choices(tenant_of(self.config), 0, 1000)
        self.assertEqual([c for c in page["choices"] if c["session_id"] == session], [], "the tick is handed nothing")

    def answer(self, request_id, choice, sub=OWNER):
        return self.call("POST", f"/v1/t/bromigos/requests/{request_id}/answer",
                         {"schema": 1, "version": 1, "choice": choice, "note": None, "answer_key": os.urandom(16).hex(), "device": {"id": "pixel", "surface": "phone"}},
                         sub=sub)

    def test_an_ask_stops_nothing_by_itself(self):
        anchor, session = self.work(8941)
        self.ghost(anchor, "GET", "/v1/ghost/orders?wait=0")                     # a run is working
        status, asked = self.order(session, "stop", sub=MEMBER, reason="it is touching the production config")
        self.assertEqual((status, asked["status"], asked["order"]), (202, "asked", "stop"), asked)
        self.assertIn("an owner decides whether to stop", asked["say"])
        self.assertIn("Nothing changes until an owner says yes", asked["say"])
        self.nothing_given(anchor, session)
        found = self.call("GET", f"/v1/t/bromigos/requests/{asked['request_id']}")[1]
        self.assertEqual((found["state"], found["eligible"], found["order"]), ("open", {"roles": ["owner"], "subs": []}, {"kind": "stop", "order_id": None}))
        card = found["card"]
        self.assertTrue(card["what"].startswith("Stop GS-"), card)
        self.assertIn("nothing changes unless an owner says yes", card["why_you"])
        self.assertEqual(card["checked"], "A ghost is working on it now.")
        self.assertEqual([c["id"] for c in card["choices"]], ["yes", "no"])
        self.assertEqual(found["detail"], "it is touching the production config", "the member's words, on the request only")
        self.assertEqual(found["requester"], {"kind": "person", "id": MEMBER})
        events = self.store.events(tenant_of(self.config), session, 0, 500)["events"]
        self.assertIn("request.opened", [e["type"] for e in events])
        self.assertNotIn("production config", json.dumps(events), "no event holds the order's words")
        # The same key again is the same ask; another ask while one waits is refused.
        key = os.urandom(16).hex()
        _a, other = self.work(8942)
        first = self.order(other, "pause", sub=MEMBER, key=key)[1]
        self.assertEqual(self.order(other, "pause", sub=MEMBER, key=key)[1]["status"], "duplicate")
        self.assertEqual(self.order(other, "stop", sub=MEMBER, key=key)[0], 409, "the same key for another order")
        status, again = self.order(other, "stop", sub=MEMBER)
        self.assertEqual((status, again["status"], again["request_id"], again["order"]), (202, "already_asked", first["request_id"], "pause"),
                         "a second press is told where the first ask is, never refused as a failure")
        self.assertIn("Already asked: your ask to pause", again["say"])
        self.assertEqual(again["open"], first["open"])
        # It expires as every request does, and expiry places nothing.
        S.Clock(self.store, self.connect, log=lambda **f: None, clock=lambda: datetime.now(timezone.utc) + timedelta(days=2)).tick()
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/requests/{first['request_id']}")[1]["state"], "expired")
        self.nothing_given(anchor, session)

    def test_the_owners_own_order_settles_the_ask(self):
        state = lambda asked: self.call("GET", f"/v1/t/bromigos/requests/{asked['request_id']}")[1]["state"]
        _a, session = self.work(8957)
        asked = self.order(session, "pause", sub=MEMBER)[1]
        self.assertEqual(self.order(session, "pause")[1]["status"], "queued")
        self.assertEqual(state(asked), "withdrawn")
        told = [e for e in self.store.events(tenant_of(self.config), session, 0, 500)["events"] if e["type"] == "request.withdrawn"]
        self.assertEqual([(e["payload"]["request_id"], e["payload"]["why"]) for e in told], [(asked["request_id"], "An owner gave the order themselves: pause.")])
        status, late = self.answer(asked["request_id"], "yes")
        self.assertEqual(status, 409, late)
        # Another order leaves an ask for a stop open; a stop settles every ask.
        _a, other = self.work(8958)
        stop = self.order(other, "stop", sub=MEMBER)[1]
        self.assertEqual(self.order(other, "pause")[1]["status"], "queued")
        self.assertEqual(state(stop), "open")
        _a, third = self.work(8959)
        pause = self.order(third, "pause", sub=MEMBER)[1]
        self.assertEqual(self.order(third, "stop")[1]["status"], "queued")
        self.assertEqual(state(pause), "withdrawn")

    def test_who_may_answer_it(self):
        anchor, session = self.work(8943)
        asked = self.order(session, "pause", sub=MEMBER)[1]
        status, answer = self.answer(asked["request_id"], "yes", sub=MEMBER)
        self.assertEqual((status, answer["error"]["code"]), (403, "not_eligible"), "the member who asked never answers it")
        self.assertIn(self.answer(asked["request_id"], "yes", sub=VIEWER)[0], (403, 404), "nor a viewer")
        status, answer = self.store.answer(tenant_of(self.config), asked["request_id"], "lead", None, 1, "yes", None, "f" * 32, None, "lead", as_lead=True)
        self.assertEqual((status, answer["error"]["code"]), (403, "not_eligible"), "nor the lead, whatever its learning says")
        self.nothing_given(anchor, session)
        status, answer = self.answer(asked["request_id"], "yes", sub=COFOUNDER)
        self.assertEqual((status, answer["status"]), (200, "applied"), answer)
        order = answer["order"]
        self.assertEqual(order["order"], "pause")
        self.assertTrue(order["live"], "the run asked for orders above, so it is working")
        self.assertIn("the ghost holds before its next step", order["say"])
        record = order["record"]
        self.assertEqual((record["given_by"], record["role"], record["asked_by"], record["request_id"]),
                         (COFOUNDER, "owner", MEMBER, asked["request_id"]), "the owner's order, saying who asked")
        keys = self.reader.handle("GET", "/v1/keys", {}, "x")[1]["resolution"]
        self.assertTrue(S.verify_resolution(record, order["sig"], keys, S.ORDER_DOMAIN))
        self.assertTrue(S.verify_resolution(answer["resolution"], answer["sig"], keys), "and the answer is signed as every answer is")
        page = self.store.tick_choices(tenant_of(self.config), 0, 1000)
        self.assertEqual([c["choice"] for c in page["choices"] if c["session_id"] == session], ["pause"])
        state = self.call("GET", f"/v1/t/bromigos/orders/{order['order_id']}", sub=MEMBER)[1]
        self.assertEqual((state["by"], state["request_id"]), (COFOUNDER, asked["request_id"]))
        found = self.call("GET", f"/v1/t/bromigos/requests/{asked['request_id']}", sub=MEMBER)[1]
        self.assertEqual((found["state"], found["order"]["order_id"]), ("answered", order["order_id"]), "the member sees what came of it")
        self.assertEqual(self.answer(asked["request_id"], "no")[0], 409, "the first answer wins")

    def test_what_a_refusal_looks_like(self):
        anchor, session = self.work(8944)
        asked = self.order(session, "stop", sub=MEMBER)[1]
        status, answer = self.answer(asked["request_id"], "no")
        self.assertEqual((status, answer["resolution"]["option_kind"]), (200, "decline"))
        self.assertNotIn("order", answer)
        self.nothing_given(anchor, session)
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/requests/{asked['request_id']}", sub=MEMBER)[1]["order"], {"kind": "stop", "order_id": None})
        # A yes that can no longer be carried out answers nothing: the card stays
        # open with the reason, and the owner can still say no.
        anchor, session = self.work(8945)
        asked = self.order(session, "stop", sub=MEMBER)[1]
        self.post([fleet_event(type_="pr.merged", anchor=anchor, payload={"repo": "app", "pr": 9}, source={"adapter": "gh-pr", "key": "pr/42/8945/merged"})])
        status, answer = self.answer(asked["request_id"], "yes")
        self.assertEqual((status, answer["error"]["code"]), (409, "ended"))
        self.assertIn("has already ended", answer["say"])
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/requests/{asked['request_id']}")[1]["state"], "open")
        self.nothing_given(anchor, session)
        self.assertEqual(self.answer(asked["request_id"], "no")[0], 200)


if __name__ == "__main__":
    unittest.main()
