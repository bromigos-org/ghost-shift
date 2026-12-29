"""The kubelet's probes and the brokers' bulk reads (docs/sessions.md,
"Health"): liveness never waits on the database or the pool; readiness waits
briefly for a pooled connection and then asks the database on one of its
own, so a busy pool is a busy store, not a dead one; one company's bulk
reads take at most BULK_READS_PER_TENANT pooled connections at once.

2026-12-12: both probes waited up to five seconds on the shared pool with a
one-second timeout; the brokers' burst of ledger reads after each restart
made them miss, and the kubelet killed the store in a loop.

Run: python3 -m unittest discover -s sessions/tests -v
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN  # noqa: E402


def _idle():
    from psycopg import pq

    return pq.TransactionStatus.IDLE


class FakeConn:
    def __init__(self, schema=86, fail=False):
        self.schema, self.fail, self.closed = schema, fail, False
        # What the pool looks at to keep a connection (idle, outside a transaction).
        self.info = mock.Mock(transaction_status=_idle())

    def execute(self, _query, *_args):
        if self.fail:
            raise RuntimeError("down")
        return mock.Mock(fetchone=lambda: (self.schema,))

    def transaction(self):
        return contextlib.nullcontext()

    def close(self):
        self.closed = True


class FakePool:
    """`full`: every pooled connection is taken; `alone`: what a connection
    of its own does ("ok", "refused", "fails")."""

    def __init__(self, full=False, alone="ok", pooled_fails=False):
        self.full, self.alone, self.pooled_fails = full, alone, pooled_fails
        self.waits, self.opened = [], []

    @contextlib.contextmanager
    def connection(self, wait=S.POOL_WAIT_SECONDS):
        self.waits.append(wait)
        if self.full:
            raise S.PoolFull()
        yield FakeConn(fail=self.pooled_fails)

    def connect_alone(self):
        if self.alone == "refused":
            raise OSError("no route")
        conn = FakeConn(fail=self.alone == "fails")
        self.opened.append(conn)
        return conn


def store_with(pool) -> S.Store:
    store = S.Store.__new__(S.Store)
    store.pool = pool
    store._bulk, store._bulk_lock = {}, threading.Lock()
    return store


class Probes(unittest.TestCase):
    def health(self, pool, alive=True):
        return S.HealthPort(alive=lambda: alive, store=store_with(pool))

    def test_liveness_never_touches_the_database_or_the_pool(self):
        pool = FakePool(full=True, alone="refused")
        self.assertEqual(self.health(pool).handle("GET", "/healthz", {}), (200, {"status": "ok"}))
        self.assertEqual(pool.waits, [], "liveness waited on the pool")
        self.assertEqual(self.health(FakePool(), alive=False).handle("GET", "/healthz", {})[0], 503)

    def test_readiness_waits_briefly_then_asks_on_its_own_connection(self):
        pool = FakePool(full=True)
        status, body = self.health(pool).handle("GET", "/readyz", {})
        self.assertEqual((status, body), (200, {"status": "ok", "schema": 86, "pool": "busy"}))
        self.assertEqual(pool.waits, [S.PING_POOL_WAIT_SECONDS])
        self.assertLessEqual(S.PING_POOL_WAIT_SECONDS, 0.5)
        self.assertTrue(pool.opened[0].closed, "the probe's own connection is closed")

    def test_readiness_with_a_free_pool(self):
        pool = FakePool()
        self.assertEqual(self.health(pool).handle("GET", "/readyz", {}), (200, {"status": "ok", "schema": 86, "pool": "ok"}))
        self.assertEqual(pool.opened, [])

    def test_not_ready_only_when_the_database_does_not_answer(self):
        for pool in (FakePool(full=True, alone="refused"), FakePool(full=True, alone="fails"), FakePool(pooled_fails=True)):
            with self.subTest(full=pool.full, alone=pool.alone):
                self.assertEqual(self.health(pool).handle("GET", "/readyz", {})[0], 503)
        self.assertIsNone(store_with(FakePool(full=True, alone="refused")).ping())
        self.assertEqual(store_with(FakePool(full=True)).ping(), 86)

    def test_a_full_pool_is_busy(self):
        self.assertTrue(issubclass(S.PoolFull, S.Busy), "every `except Busy` still takes a full pool")
        pool = S.Pool(lambda: FakeConn(), size=1)
        with pool.connection():
            started = time.monotonic()
            with self.assertRaises(S.PoolFull), pool.connection(wait=0.05):
                pass
            self.assertLess(time.monotonic() - started, 1.0)
        self.assertIsInstance(S.Pool(lambda: FakeConn()).connect_alone(), FakeConn)

    def test_a_closed_pool_opens_none_and_keeps_none(self):
        opened = []
        pool = S.Pool(lambda: opened.append(FakeConn()) or opened[-1], size=2)
        with pool.connection() as held:
            pool.close()  # the server stopped while a stream still read
        self.assertTrue(held.closed, "a connection back after close is closed, not kept")
        with self.assertRaises(S.Busy), pool.connection():
            pass
        self.assertEqual(len(opened), 1, "nothing opened after close")


class LedgerReads(unittest.TestCase):
    """Whole-ledger page reads, store-wide and in order (FairGate, LEDGER_READS_AT_ONCE). 2026-12-19: the
    fleet's runs read every ledger at once and the store was OOMKilled at 1Gi three times in 142 minutes."""

    def burst(self, gate, n=50):
        """n reads, each asking only once the one before is in line or served: arrival order is known."""
        at_once, most, admitted, refused, lock = [0], [0], [], [], threading.Lock()
        release = threading.Event()

        def read(k):
            try:
                with gate.turn(30):
                    with lock:
                        admitted.append(k)
                        at_once[0] += 1
                        most[0] = max(most[0], at_once[0])
                    release.wait(10)
                    with lock:
                        at_once[0] -= 1
            except S.Busy:
                with lock:
                    refused.append(k)

        threads = []
        for k in range(n):
            thread = threading.Thread(target=read, args=(k,))
            thread.start()
            threads.append(thread)
            deadline = time.monotonic() + 5
            while True:
                with lock:
                    seen = len(admitted) + len(refused)
                if gate.waiting() + seen >= k + 1 or time.monotonic() > deadline:
                    break
                time.sleep(0.0005)
        release.set()
        for thread in threads:
            thread.join(10)
        return admitted, refused, most[0]

    def test_a_burst_of_50_is_served_in_order_never_more_than_the_cap_at_once(self):
        admitted, refused, most = self.burst(S.FairGate(S.LEDGER_READS_AT_ONCE))
        self.assertEqual(sorted(admitted), list(range(50)), "every read served, none refused")
        self.assertEqual(refused, [])
        self.assertLessEqual(most, S.LEDGER_READS_AT_ONCE)
        self.assertEqual(admitted, list(range(50)), "first come, first served")
        self.assertLess(S.LEDGER_READS_AT_ONCE, S.POOL_SIZE)

    def test_the_stores_own_gate_with_a_burst_of_50(self):
        # As the store makes it: six at once, sixteen in line; the rest answered 503 at once (the brokers ask again).
        admitted, refused, most = self.burst(S.FairGate(S.LEDGER_READS_AT_ONCE, S.LEDGER_QUEUE_MOST))
        held = S.LEDGER_READS_AT_ONCE + S.LEDGER_QUEUE_MOST
        self.assertEqual(admitted, list(range(held)), "the first in, in order")
        self.assertEqual(refused, list(range(held, 50)), "the rest refused at once, never queued")
        self.assertLessEqual(most, S.LEDGER_READS_AT_ONCE)

    def test_past_its_deadline_a_waiter_never_enters_even_when_room_comes(self):
        clock = [0.0]
        gate = S.FairGate(1)
        with mock.patch.object(S.time, "monotonic", lambda: clock[0]):
            holder = gate.turn(1)
            holder.__enter__()
            outcome = []

            def late():
                try:
                    with gate.turn(5):
                        outcome.append("entered")
                except S.Busy:
                    outcome.append("busy")

            thread = threading.Thread(target=late)
            thread.start()
            deadline = time.time() + 2
            while gate.waiting() < 1 and time.time() < deadline:
                time.sleep(0.001)
            clock[0] = 6.0          # its wait is over
            holder.__exit__(None, None, None)   # and only now is there room
            thread.join(5)
        self.assertEqual(outcome, ["busy"])

    def test_past_the_wait_busy_and_the_place_is_given_up(self):
        gate = S.FairGate(1)
        with gate.turn(1):
            with self.assertRaises(S.Busy), gate.turn(0.05):
                pass
            self.assertEqual(gate.waiting(), 0)
        with gate.turn(0.05):
            pass  # the turn came back, and nobody stale is ahead

    def test_a_full_line_is_answered_at_once(self):
        gate = S.FairGate(1, most_waiting=2)
        release, waiting = threading.Event(), []

        def wait_in_line():
            try:
                with gate.turn(5):
                    pass
            except S.Busy:
                pass

        with gate.turn(1):
            for _ in range(2):
                thread = threading.Thread(target=wait_in_line)
                thread.start()
                waiting.append(thread)
            deadline = time.monotonic() + 2
            while gate.waiting() < 2 and time.monotonic() < deadline:
                time.sleep(0.001)
            started = time.monotonic()
            with self.assertRaises(S.Busy), gate.turn(5):
                pass
            self.assertLess(time.monotonic() - started, 0.5, "no wait in a full line")
        for thread in waiting:
            thread.join(5)

    def test_the_wait_leaves_the_read_time_inside_the_brokers_own(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
        import broker as B

        # The line, the pool's own wait and the longest statement, end to end, with room to spare.
        longest = S.LEDGER_READ_WAIT_SECONDS + S.POOL_WAIT_SECONDS + S.LEDGER_READ_STATEMENTS * S.LEDGER_READ_STATEMENT_MS / 1000
        self.assertLessEqual(longest + 2, B.SESSIONS_SECONDS)
        self.assertLessEqual(longest + 2, S.WRITER_LIMITS["request_seconds"])
        self.assertLess(S.LEDGER_QUEUE_MOST + S.LEDGER_READS_AT_ONCE, S.WRITER_LIMITS["max_per_source"])


    def test_the_ledger_read_sets_its_own_statement_limit_and_a_cancelled_one_is_busy(self):
        import psycopg

        conn = FakeConn()
        conn.execute = mock.Mock(return_value=mock.Mock(fetchall=lambda: [], fetchone=lambda: None))
        pool = mock.Mock()
        pool.connection.return_value = contextlib.nullcontext(conn)
        store = store_with(pool)
        tenant = mock.Mock(id="t_acme")
        ask = {"ledger": "runs", "months": ["2026-12"], "after": 0, "limit": 10, "keys_only": False}
        with mock.patch.object(S, "as_tenant"):
            store.read_ledger(tenant, ask)
            first = conn.execute.call_args_list[0]
            self.assertIn("set_config('statement_timeout'", first.args[0])
            self.assertEqual(first.args[1], (str(S.LEDGER_READ_STATEMENT_MS), "off", "off"), "and a whole read is never sorted")
            self.assertEqual(sum(1 for c in conn.execute.call_args_list[1:]
                                 if "SELECT p.seq" in c.args[0] or "FROM ledger_check" in c.args[0] or "FROM ledger_source" in c.args[0]),
                             S.LEDGER_READ_STATEMENTS, "the statements the budget counts")
            with mock.patch.object(S.Store, "_ledger_rows", side_effect=psycopg.errors.QueryCanceled("over")), self.assertRaises(S.Busy):
                store.read_ledger(tenant, ask)

    def test_the_route_takes_a_store_wide_turn(self):
        source = open(S.__file__, encoding="utf-8").read()
        route = source.split('if path == "/v1/ledger/read":', 1)[1].split("if path == ", 1)[0]
        self.assertIn("self.store.ledger_read_turn()", route)
        self.assertIn('"pod": os.environ.get("HOSTNAME", "")', route, "a busy pod says which it is (broker.py `store_away`)")


class BulkReads(unittest.TestCase):
    def test_one_company_takes_at_most_its_turns(self):
        store = store_with(FakePool())
        acme, other = mock.Mock(id="t_acme"), mock.Mock(id="t_other")
        with mock.patch.object(S, "BULK_READ_WAIT_SECONDS", 0.05), contextlib.ExitStack() as held:
            for _ in range(S.BULK_READS_PER_TENANT):
                held.enter_context(store.bulk_read(acme))
            with self.assertRaises(S.Busy), store.bulk_read(acme):
                pass
            with store.bulk_read(other):
                pass  # another company's reads go on
        with store.bulk_read(acme):
            pass  # the turns came back
        self.assertLess(S.BULK_READS_PER_TENANT, S.POOL_SIZE)

    def test_the_pool_is_sized_for_a_busy_minute(self):
        """2026-12-19 10:09 PT: ten connections, all held, and 33 reads refused in 14 seconds."""
        self.assertEqual(S.pool_size({}), 24)
        self.assertEqual(S.pool_size({"SESSIONS_POOL_SIZE": "32"}), 32)
        self.assertEqual(S.pool_size({"SESSIONS_POOL_SIZE": "40"}), 40)
        for bad in ("", "x", "2", "41", "64", "500", "-1"):
            self.assertEqual(S.pool_size({"SESSIONS_POOL_SIZE": bad}), 24, bad)
        self.assertLess(2 * S.POOL_SIZE_RANGE[1], 100, "two stores at their most (a rollout's overlap) under Postgres's own max_connections")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ProbesOnTheDatabase(T.DatabaseCase):
    def test_ready_while_every_pooled_connection_is_held(self):
        pool = S.Pool(self.connect, size=2, alone=S.connect_factory(self.conninfo, S.PING_CONNECT_SECONDS, S.PING_STATEMENT_MS))
        store = store_with(pool)
        health = S.HealthPort(alive=lambda: True, store=store)
        try:
            self.assertEqual(health.handle("GET", "/readyz", {})[1]["pool"], "ok")
            with pool.connection(), pool.connection():
                started = time.monotonic()
                status, body = health.handle("GET", "/readyz", {})
                self.assertLess(time.monotonic() - started, 3.0)
                self.assertEqual((status, body["pool"], body["schema"]), (200, "busy", self.version))
                self.assertEqual(health.handle("GET", "/healthz", {}), (200, {"status": "ok"}))
        finally:
            pool.close()

    def test_a_busy_bulk_read_is_503_not_a_dropped_connection(self):
        tenant = self.config.tenants["bromigos"]
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        body = json.dumps({"schema": 1, "repo": "control", "ids": [1]}).encode()
        with mock.patch.object(S, "BULK_READ_WAIT_SECONDS", 0.05), contextlib.ExitStack() as held:
            for _ in range(S.BULK_READS_PER_TENANT):
                held.enter_context(self.store.bulk_read(tenant))
            status = self.writer.handle("POST", "/v1/runs/read", headers, "192.0.2.1", body)[0]
            self.assertEqual(status, 503)
        self.assertEqual(self.writer.handle("POST", "/v1/runs/read", headers, "192.0.2.1", body)[0], 200)


if __name__ == "__main__":
    unittest.main()
