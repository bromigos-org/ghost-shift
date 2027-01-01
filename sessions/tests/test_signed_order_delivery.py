"""An owner's signed order reaches both of its consumers unchanged
(ticket 1197, from control#886; docs/sessions.md, "Orders"): over real
sockets, the store's writers' port, the account broker's real code on both
of its paths, and each consumer's own client.

- The tick: the broker's main port (`POST /v1/sessions/choices`, the tick's
  identity token) relays the store's `/v1/choices`, and the tick's reader
  (scripts/tickets_tick.py `fetch_choices`) keeps the answer in
  `choices.json` for the plan.
- The run's supervisor: the broker's grant port (`GET /v1/session/orders`,
  the run's grant) relays the store's `/v1/ghost/orders`, read with the
  supervisor's own client (scripts/agentlib/orders.py).

Each must hand over the order's record and signature exactly as the store
kept them (`GET /v1/t/{t}/orders/{id}`), and they must check against the
keys the store publishes on `GET /v1/keys`, the current key and, during a
rotation, the one before.

The broker's side here is broker/broker.py itself, not a stand-in, and its
caller's identity token is checked against the same test keys the broker's
own tests use (broker/tests/test_broker.py `sign`, `tick_claims`).

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
from test_orders import CONTROL_ON, OrderCase  # noqa: E402
from test_sessions import OWNER, fleet_event, write_key  # noqa: E402
# SESSIONS_REQUIRE_DB=1 without a database fails here too, never only skips (test_sessions.py).
from test_sessions import DatabaseRequired  # noqa: E402,F401
from agentlib import orders  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402

TENANT = ids.tenant_id("bromigos")


class Delivery(OrderCase):
    """The store's writers' port and the broker's two listeners, real."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from cryptography.hazmat.primitives import serialization

        # A rotation in progress: the store signs with a new key and still
        # publishes the one before (Signer's previous_public_file).
        previous = write_key(os.path.join(cls.dir.name, "previous_key"))
        with open(os.path.join(cls.dir.name, "previous.pem"), "wb") as handle:
            handle.write(previous.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        cls.store.signer = S.Signer(os.path.join(cls.dir.name, "resolution_key"), os.path.join(cls.dir.name, "previous.pem"))

        sys.path.insert(0, os.path.join(ROOT, "broker"))
        sys.path.insert(0, os.path.join(ROOT, "broker", "tests"))
        import broker  # noqa: E402
        import test_broker as TB  # noqa: E402
        TB.setUpModule()                     # its RSA keys: GitHub's, as the broker's own tests sign with them
        cls.broker, cls.TB = broker, TB
        cls.servers = []
        writer = S.Server(("127.0.0.1", 0), cls.writer, **S.WRITER_LIMITS)
        cls.serve(writer)
        writer_url = f"http://127.0.0.1:{writer.server_address[1]}"

        # The main port, as the tick's job reaches it: the broker's own config
        # shape, its business named as the store's tenant.
        settings = broker.parse_config(json.dumps(dict(TB.CONFIG, businesses={"bromigos": TB.CONFIG["businesses"]["example"]})))
        jwks = broker.Jwks(TB.Source(TB.jwks(("key-1", TB.KEYS["github"]))), settings.jwks_ttl_seconds, settings.jwks_max_stale_seconds,
                           settings.jwks_refetch_seconds, clock=lambda: 1000.0, log=lambda **f: None)
        accounts = tempfile.TemporaryDirectory()
        cls.accounts = accounts
        main = broker.Broker(settings=settings, accounts_dir=accounts.name, jwks=jwks, clock=lambda: float(TB.NOW), log=lambda **f: None)
        main.sessions = broker.SessionsRelay(f"{writer_url}/v1/append", os.path.join(cls.dir.name, "writer_broker"))
        server = broker.Server(("127.0.0.1", 0), main)
        cls.serve(server)
        cls.main_url = f"http://127.0.0.1:{server.server_address[1]}"

        # The grant port, as a run's supervisor reaches it.
        config = broker.SessionsConfig("http://127.0.0.1:1", os.path.join(cls.dir.name, "writer_broker_ghosts"), 3600, {"bromigos": ("author",)},
                                       ("bromigos",), ("bromigos",))
        cls.desk = broker.SessionDesk(config, f"{writer_url}/v1/append")
        media = type("Media", (), {"log": staticmethod(lambda **f: None), "body_limit": staticmethod(lambda m, t: 1024),
                                   "handle": staticmethod(lambda *a, **k: (404, {"error": "not_found"}))})()
        grants = broker.Server(("127.0.0.1", 0), broker.GrantPort(media, broker.SessionPort(desk=cls.desk, log=lambda **f: None)), **broker.MEDIA_LIMITS)
        cls.serve(grants)
        cls.grant_url = f"http://127.0.0.1:{grants.server_address[1]}"

    @classmethod
    def serve(cls, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.servers.append(server)

    @classmethod
    def tearDownClass(cls):
        for server in cls.servers:
            server.shutdown()
            server.server_close()
        cls.accounts.cleanup()
        super().tearDownClass()

    def published(self) -> list:
        return self.reader.handle("GET", "/v1/keys", {}, "x")[1]["resolution"]

    def kept(self, order_id) -> tuple:
        state = self.call("GET", f"/v1/t/bromigos/orders/{order_id}")[1]
        return state["record"], state["sig"]

    def supervisor(self, anchor, n):
        now = time.time()
        grant = self.desk.grants.issue("bromigos", str(n), "1", anchor, now + 3600, now)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return orders.Supervisor({"grant": grant, "url": self.grant_url}, tmp.name, tmp.name, now + 3000)

    def tick_reads(self) -> dict:
        """The tick's own reader, against the broker's main port, with the
        tick job's identity token."""
        import tickets_tick
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(tickets_tick, "_choice_broker", return_value=self.main_url), \
                mock.patch.object(tickets_tick.brokerclient, "identity_token", side_effect=lambda audience: self.TB.sign(self.TB.tick_claims())):
            said = tickets_tick.fetch_choices(tmp.name)
        self.assertIn("choice(s) on cards to carry out", said)
        with open(os.path.join(tmp.name, "choices.json"), encoding="ascii") as handle:
            return json.load(handle)


class TheTicksPath(Delivery):
    def test_the_tick_gets_the_signed_record_unchanged_and_the_keys(self):
        _anchor, session = self.work(9301)
        order = self.order(session, "stop", reason="it is rewriting the billing tables")[1]
        record, sig = self.kept(order["order_id"])
        self.assertIsNotNone(record)
        document = self.tick_reads()
        mine = [c for c in document["choices"] if c["choice_id"] == order["order_id"]]
        self.assertEqual(len(mine), 1, document)
        self.assertEqual((mine[0]["record"], mine[0]["sig"]), (record, sig), "the record and signature exactly as the store kept them")
        keys = self.published()
        self.assertEqual(len(keys), 2, "the current key and the one before it, during a rotation")
        self.assertEqual(document["keys"], keys, "the store's current and previous keys, as GET /v1/keys lists them")
        self.assertTrue(S.verify_resolution(mine[0]["record"], mine[0]["sig"], document["keys"], S.ORDER_DOMAIN))
        self.assertFalse(S.verify_resolution({**mine[0]["record"], "order": "pause"}, mine[0]["sig"], document["keys"], S.ORDER_DOMAIN),
                         "a changed record does not check")
        self.settle(order["order_id"])

    def test_a_choice_that_is_not_an_order_carries_no_record(self):
        _anchor, session = self.work(9302)
        # A card's choice (a hand-off), kept by the store's own code as the decide route keeps one.
        status, kept = self.store._queue_choice(self.tenant(), OWNER, os.urandom(16).hex(), "handoff", None, "board",
                                                lambda _conn: (session, True), None, {})
        self.assertEqual((status, kept["status"]), (202, "queued"), kept)
        document = self.tick_reads()
        (mine,) = [c for c in document["choices"] if c["choice_id"] == kept["choice_id"]]
        self.assertEqual(mine["choice"], "handoff")
        self.assertNotIn("record", mine)
        self.assertNotIn("sig", mine)
        self.settle(kept["choice_id"])

    def tenant(self):
        from test_requests import tenant_of
        return tenant_of(self.config)


class TheSupervisorsPath(Delivery):
    def test_the_run_gets_the_signed_record_unchanged(self):
        anchor, session = self.work(9311)
        supervisor = self.supervisor(anchor, 9311)
        order = self.order(session, "pause")[1]
        record, sig = self.kept(order["order_id"])
        status, page = supervisor.call("GET", "/v1/session/orders?wait=0")
        self.assertEqual(status, 200, page)
        self.assertEqual([o["order_id"] for o in page["orders"]], [order["order_id"]])
        got = page["orders"][0]
        self.assertEqual((got["record"], got["sig"]), (record, sig), "the record and signature exactly as the store kept them")
        self.assertTrue(S.verify_resolution(got["record"], got["sig"], self.published(), S.ORDER_DOMAIN))
        self.assertFalse(S.verify_resolution({**got["record"], "order": "stop"}, got["sig"], self.published(), S.ORDER_DOMAIN),
                         "a changed record does not check")
        self.assertEqual((got["record"]["order"], got["record"]["session_id"]), ("pause", session))

    def test_the_store_hands_the_run_its_keys(self):
        """The store's own answer on /v1/ghost/orders, before the broker."""
        anchor, session = self.work(9312)
        self.order(session, "pause")
        page = self.ghost(anchor, "GET", "/v1/ghost/orders?wait=0")[1]
        self.assertEqual(page["keys"], self.published())
        self.assertTrue(S.verify_resolution(page["orders"][0]["record"], page["orders"][0]["sig"], page["keys"], S.ORDER_DOMAIN))


class AFullPage(Delivery):
    """A page of signed orders larger than the tick's reader takes
    (tickets_tick.MAX_LIST_BYTES) is cut to fit, through the real broker and
    the real tick client, and the rest come once those are carried out. Each
    page also fits a tick from before 26 December 2026, which read this list
    with brokerclient.MAX_ANSWER_BYTES: one store serves companies whose ticks
    are not of one age."""

    def test_a_full_page_fits_the_tick_and_the_rest_follow(self):
        import tickets_tick
        from agentlib import brokerclient, tickwords
        made = []
        for n in range(45):      # the largest orders there are (ALargestOrder): 45 of them pass the limit within the 50 of one page
            anchor = f"github:42#{9400 + n}"
            event = fleet_event(key=f"{9400 + n}/1", anchor=anchor)
            event["session"].update(capabilities=CONTROL_ON, display=WIDE * 200)
            made.append(self.order(self.post([event])[1]["receipts"][0]["session_id"], "stop", reason=f"{n:02d} " + WIDE * 297)[1]["order_id"])
        with mock.patch.object(S, "TICK_CHOICES_BYTES", 10 ** 9):
            uncut = self.store.tick_choices(self.tenant(), 0, 50)
        self.assertEqual([c["choice_id"] for c in uncut["choices"]], made)
        self.assertGreater(len(json.dumps(uncut, separators=(",", ":"))), tickets_tick.MAX_LIST_BYTES, "uncut, the page is over the tick's cap")
        with mock.patch.object(S, "TICK_CHOICES_BYTES", 10 ** 9), self.assertRaises(tickets_tick.NotDone, msg="the tick cannot read an uncut page") as unread:
            self.tick_reads()
        self.assertEqual(str(unread.exception), f"{tickwords.LIST_UNREAD} the choices people made on cards from the session store: the answer is over the "
                                                f"{tickets_tick.MAX_LIST_BYTES // 1024} kB this reader takes. None of them is known this tick.", "and says so")
        with mock.patch.object(S, "TICK_CHOICES_BYTES", 10 ** 9), mock.patch.object(tickets_tick, "MAX_LIST_BYTES", brokerclient.MAX_ANSWER_BYTES), \
                self.assertRaises(tickets_tick.NotDone, msg="nor an older one"):
            self.tick_reads()
        self.assertLess(S.TICK_CHOICES_BYTES, min(brokerclient.MAX_ANSWER_BYTES, tickets_tick.MAX_LIST_BYTES), "a page fits the running tick and an older one")
        # Every page, read by the tick through the broker until none is left: each fits, none is empty while
        # orders wait, and every order comes exactly once, oldest first, its record as kept.
        got, pages = [], 0
        while len(got) < len(made):
            self.assertLessEqual(len(json.dumps(self.store.tick_choices(self.tenant(), 0, 50), separators=(",", ":"))), S.TICK_CHOICES_BYTES)
            with mock.patch.object(tickets_tick, "MAX_LIST_BYTES", brokerclient.MAX_ANSWER_BYTES if pages % 2 else tickets_tick.MAX_LIST_BYTES):
                document = self.tick_reads()      # an older tick and the running one, turn about
            page = [c["choice_id"] for c in document["choices"]]
            self.assertTrue(page, f"an empty page while {len(made) - len(got)} orders wait")
            pages += 1
            for choice in document["choices"]:
                self.assertEqual((choice["record"], choice["sig"]), self.kept(choice["choice_id"]))
                self.assertTrue(S.verify_resolution(choice["record"], choice["sig"], document["keys"], S.ORDER_DOMAIN))
                self.settle(choice["choice_id"])
            got += page
        self.assertEqual(got, made, "every order exactly once, in the order given")
        self.assertGreater(pages, 1, "the orders came on more than one page")
        self.assertEqual(self.tick_reads()["choices"], [], "nothing after the last page")

    def tenant(self):
        from test_requests import tenant_of
        return tenant_of(self.config)


# The largest a valid order's parts can be (docs/sessions.md, "Orders"): a
# reason of 300 characters (the order route's limit), an issue's display of
# 200 (an event's `session.display`), the longest GitHub anchor
# (sessionids.ANCHOR_RE), each character outside the Basic Multilingual
# Plane, which the broker writes as 12 bytes ("\ud83d\ude00").
WIDE = "\U0001F600"


class ALargestOrder(Delivery):
    def test_the_largest_order_comes_whole_on_its_own_page(self):
        anchor = "github:" + "9" * 19 + "#" + "9" * 10
        event = fleet_event(key="9500/1", anchor=anchor)
        event["session"]["capabilities"] = CONTROL_ON
        event["session"]["display"] = WIDE * 200
        receipt = self.post([event])[1]["receipts"][0]
        self.assertEqual(receipt["status"], "appended", receipt)
        status, order = self.order(receipt["session_id"], "stop", reason=WIDE * 300)
        self.assertEqual(status, 202, order)
        record, sig = self.kept(order["order_id"])
        entry, = (c for c in self.store.tick_choices(self.tenant(), 0, 50)["choices"] if c["choice_id"] == order["order_id"])
        self.assertEqual((entry["brief"], entry["issue"], entry["anchor"]), (WIDE * 300, WIDE * 200, anchor), "nothing cut short")
        size = len(json.dumps(entry, separators=(",", ":")))
        self.assertLessEqual(size, S.TICK_CHOICE_BYTES)
        # A page of nothing but entries this large: each fits, the first one too, through the broker and the tick.
        got = []
        while True:
            document = self.tick_reads()
            if not document["choices"]:
                break
            for choice in document["choices"]:
                self.settle(choice["choice_id"])
            got += document["choices"]
        mine, = (c for c in got if c["choice_id"] == order["order_id"])
        self.assertEqual(mine, entry, "the whole entry, as the store lists it")
        self.assertEqual((mine["record"], mine["sig"]), (record, sig))
        self.assertTrue(S.verify_resolution(mine["record"], mine["sig"], self.published(), S.ORDER_DOMAIN))

    def test_the_head_always_fits_beside_the_envelope_and_keys(self):
        keys = self.published()
        self.assertEqual(len(keys), 2)
        self.assertLessEqual(len(json.dumps(keys, separators=(",", ":"))), S.TICK_KEYS_BYTES)
        envelope = len(json.dumps({"schema": S.SCHEMA, "choices": [], "next": 2 ** 62, "keys": []}, separators=(",", ":")))
        # A kept entry may later name a longer issue display (200 characters at 12 bytes) than when it was measured.
        self.assertLessEqual(envelope + S.TICK_KEYS_BYTES + S.TICK_CHOICE_BYTES + 200 * 12 + 1, S.TICK_CHOICES_BYTES)

    def test_a_choice_too_large_for_any_page_is_resolved_and_later_orders_still_come(self):
        """A choice kept before the per-entry limit held, too large for any
        page, is at the head of the queue: it is refused with a line its card
        shows, its row and signed record kept as they are, and a later signed
        order still reaches the tick, read from the start as the tick reads."""
        _a, big_session = self.work(9502)
        _b, later_session = self.work(9503)
        with mock.patch.object(S, "TICK_CHOICE_BYTES", 10 ** 9):          # kept as before this limit
            big = self.order(big_session, "stop", reason=WIDE * 300)[1]
        later = self.order(later_session, "pause", reason="short")[1]
        big_record = self.kept(big["order_id"])
        logged, was = [], self.store.log
        self.store.log = lambda **f: logged.append(f)
        try:
            # A page limit the big entry (about 4,700 bytes) can never fit in, and the later order (about 1,100) can.
            with self.store.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, self.tenant().id)
                (entry,) = self.store._tick_entries(conn, self.tenant(), "c.id = %s", (big["order_id"],), 1)
            self.assertGreater(len(json.dumps(entry, separators=(",", ":"))), 3000)
            with mock.patch.object(S, "TICK_CHOICES_BYTES", 3000):
                first = self.tick_reads()
                again = self.tick_reads()
        finally:
            self.store.log = was
        self.assertEqual([c["choice_id"] for c in first["choices"]], [later["order_id"]], "the later order is not held back")
        got = first["choices"][0]
        self.assertEqual((got["record"], got["sig"]), self.kept(later["order_id"]))
        self.assertTrue(S.verify_resolution(got["record"], got["sig"], first["keys"], S.ORDER_DOMAIN))
        self.assertEqual([c["choice_id"] for c in again["choices"]], [later["order_id"]], "read again from the start: the same, nothing stuck")
        state = self.call("GET", f"/v1/t/bromigos/orders/{big['order_id']}")[1]
        self.assertEqual((state["state"], state["line"]), ("refused", S.TOO_LARGE_LINE), "resolved, and its card says why")
        self.assertEqual((state["record"], state["sig"]), big_record, "not discarded: the row and its signed record are kept")
        self.assertEqual(len([f for f in logged if f.get("event") == "tick_choices" and f.get("decision") == "too_large"]), 1, logged)
        self.settle(later["order_id"])

    def test_a_fetch_full_of_choices_too_large_still_reaches_the_order_after_them(self):
        """More such choices than one fetch takes (the page's `limit`) stand
        ahead of a valid order: each is refused, and the page reads on past
        them to the order, rather than coming back empty."""
        big = []
        for n in range(3):
            _a, session = self.work(9510 + n)
            with mock.patch.object(S, "TICK_CHOICE_BYTES", 10 ** 9):      # kept as before this limit
                big.append(self.order(session, "stop", reason=WIDE * 300)[1]["order_id"])
        _b, later_session = self.work(9513)
        later = self.order(later_session, "pause", reason="short")[1]
        with mock.patch.object(S, "TICK_CHOICES_BYTES", 3000):
            page = self.store.tick_choices(self.tenant(), 0, 2)
        self.assertEqual([c["choice_id"] for c in page["choices"]], [later["order_id"]], "the order beyond the first fetch window")
        self.assertEqual(page["next"], page["choices"][0]["tenant_seq"])
        self.assertEqual((page["choices"][0]["record"], page["choices"][0]["sig"]), self.kept(later["order_id"]))
        for order_id in big:
            state = self.call("GET", f"/v1/t/bromigos/orders/{order_id}")[1]
            self.assertEqual((state["state"], state["line"]), ("refused", S.TOO_LARGE_LINE))
        self.settle(later["order_id"])

    def test_a_choice_over_the_limit_is_refused_and_nothing_is_kept(self):
        _anchor, session = self.work(9501)
        before = self.store.tick_choices(self.tenant(), 0, 500)["choices"]
        logged, was = [], self.store.log
        self.store.log = lambda **f: logged.append(f)
        try:
            with mock.patch.object(S, "TICK_CHOICE_BYTES", 600):
                status, answer = self.order(session, "stop", reason="r" * 300)
        finally:
            self.store.log = was
        self.assertEqual((status, answer["error"]["code"]), (409, "choice_too_large"), answer)
        self.assertIn("too long", answer["say"])
        self.assertEqual(self.store.tick_choices(self.tenant(), 0, 500)["choices"], before, "no choice kept")
        self.assertEqual(len([f for f in logged if f.get("reason") == "too_large"]), 1, logged)
        # Nothing of it was kept, so the same order, shorter, is given as usual.
        status, answer = self.order(session, "stop", reason="short")
        self.assertEqual(status, 202, answer)
        self.settle(answer["order_id"])

    def tenant(self):
        from test_requests import tenant_of
        return tenant_of(self.config)


class NoKey(OrderCase):
    def test_no_key_no_keys(self):
        """A store that cannot read its key lists none (and keeps no new order)."""
        kept, self.store.signer = self.store.signer, S.Signer("")
        logged, before = [], self.store.log
        self.store.log = lambda **f: logged.append(f)
        try:
            page = self.store.tick_choices(self.tenant(), 0, 10)
            self.assertNotIn("keys", page)
        finally:
            self.store.signer = kept
            self.store.log = before
        self.assertIn({"event": "order_keys", "decision": "unavailable", "reason": "no_signing_key", "tenant": "bromigos", "read": "tick_choices"},
                      logged, "a lost key is logged, never only left out")

    def tenant(self):
        from test_requests import tenant_of
        return tenant_of(self.config)


if __name__ == "__main__":
    unittest.main()
