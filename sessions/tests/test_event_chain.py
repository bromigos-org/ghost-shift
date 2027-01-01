"""A key a session comes back to: its events, found from the first to the newest by the key's index (sessions.py `CHAIN_SQL`).

2026-12-24: each step of that walk read the whole event table, because row-level security keeps an index from a comparison that
computes the key. At the store's size it passed the time limit, every try again did too, and no tick was stored for hours.

Run: SESSIONS_TEST_DSN=... python3 -m unittest discover -s sessions/tests -p test_event_chain.py -v
"""

import hashlib
import json
import unittest

from test_sessions import DatabaseCase, S

# The walk as it was, for the same rows: slow, never wrong.
BEFORE = """WITH RECURSIVE chain AS (
    SELECT 1 AS hop, session_id, seq, event_id, digest, source_key FROM event
    WHERE tenant_id = %(tenant)s AND source_adapter = %(adapter)s AND source_key = %(key)s
  UNION ALL
    SELECT c.hop + 1, e.session_id, e.seq, e.event_id, e.digest, e.source_key FROM chain c JOIN event e
      ON e.tenant_id = %(tenant)s AND e.source_adapter = %(adapter)s AND e.source_key = %(key)s || '#' || c.seq
    WHERE c.digest <> %(digest)s
) SELECT session_id, seq, event_id, digest, source_key FROM chain ORDER BY hop DESC LIMIT 1"""


def digest(words) -> str:
    return hashlib.sha256(words.encode()).hexdigest()


class EventChain(DatabaseCase):
    def setUp(self):
        self.tenant = S.ids.tenant_id("bromigos")

    def chain(self, name: str, length: int, adapter: str = "feed") -> str:
        """A session's events under one key: each return keyed after the one before, two other events between them."""
        key, session = f"state/{name}", S.ids.session_id(self.tenant, f"test:{name}")
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant)
            conn.execute("INSERT INTO work (tenant_id, id, title, origin) VALUES (%s, %s, %s, 'owner')", (self.tenant, S.ids.work_id(self.tenant, f"test:{name}"), name))
            conn.execute("INSERT INTO session (tenant_id, id, work_id, kind, anchor, short_id, capabilities, opened_at, updated_at) "
                         "SELECT %s, %s, %s, 'fleet_task', %s, COALESCE(max(short_id), 0) + 1, '{}', now(), now() FROM session WHERE tenant_id = %s",
                         (self.tenant, session, S.ids.work_id(self.tenant, f"test:{name}"), f"test:{name}", self.tenant))
            top = conn.execute("SELECT COALESCE(max(tenant_seq), 0) FROM event WHERE tenant_id = %s", (self.tenant,)).fetchone()[0]
            for n in range(1, length + 1):
                at = key if n == 1 else f"{key}#{3 * (n - 1)}"
                conn.execute("INSERT INTO event (tenant_id, session_id, seq, event_id, tenant_seq, type, occurred_at, actor, source_adapter, source_key, class, "
                             "expires_at, payload, digest) VALUES (%s, %s, %s, %s, %s, 'state.changed', now(), %s, %s, %s, 'index', now() + interval '9 days', '{}', %s)",
                             (self.tenant, session, 3 * n, S.ids.event_id(self.tenant, adapter, at), top + n, json.dumps({"kind": "tick", "id": "tick"}), adapter, at, digest(f"{name} {n}")))
        return key

    def walk(self, sql: str, key: str, found: str, adapter: str = "feed"):
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant)
            return conn.execute(sql, {"tenant": self.tenant, "adapter": adapter, "key": key, "digest": found}).fetchone()

    def test_it_finds_the_event_the_walk_found_before(self):
        key, one = self.chain("same-rows", 12), self.chain("only-one", 1)
        self.chain("same-rows-of-another", 5, "tracker")
        for name, at, words, seq in (("a resend of the first", key, "same-rows 1", 3), ("of one in the middle", key, "same-rows 7", 21), ("of the newest", key, "same-rows 12", 36),
                                     ("new words: the newest", key, "never said", 36), ("one event, new words", one, "never said", 3), ("one event, resent", one, "only-one 1", 3)):
            with self.subTest(name):
                now = self.walk(S.CHAIN_SQL, at, digest(words))
                self.assertEqual(now, self.walk(BEFORE, at, digest(words)))
                self.assertEqual(now[1], seq)
        self.assertIsNone(self.walk(S.CHAIN_SQL, "state/nobody", digest("x")))
        self.assertIsNone(self.walk(S.CHAIN_SQL, key, digest("x"), "tracker"), "another adapter's key is another key")

    def test_each_step_uses_the_keys_index(self):
        """On a table with enough in it to matter, as the database itself chooses."""
        key, session = self.chain("indexed", 3), S.ids.session_id(self.tenant, "test:indexed")
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant)
            conn.execute("INSERT INTO event (tenant_id, session_id, seq, event_id, tenant_seq, type, occurred_at, actor, source_adapter, source_key, class, expires_at, payload, digest) "
                         "SELECT %s, %s, 1000 + n, 'evt_' || translate(substr(md5(n::text), 1, 26), 'ilou', 'abcd'), 1000000 + n, 'state.changed', now(), '{}', 'feed', 'many/' || n, 'index', "
                         "now() + interval '9 days', '{}', md5(n::text) || md5(n::text) FROM generate_series(1, 20000) n", (self.tenant, session))
        with self.pool.connection() as conn:
            conn.execute("ANALYZE event")
        for mode in ("force_custom_plan", "force_generic_plan"):
            for name, sql in (("now", S.CHAIN_SQL), ("before", BEFORE)):
                with self.subTest(mode, sql=name), self.pool.connection() as conn, conn.transaction():
                    S.as_tenant(conn, self.tenant)
                    conn.execute(f"SET LOCAL plan_cache_mode = {mode}")
                    said = "\n".join(r[0] for r in conn.execute("EXPLAIN " + sql, {"tenant": self.tenant, "adapter": "feed", "key": key, "digest": digest("x")}))
                    if name == "now":
                        self.assertIn("(source_key = c.next)", said)
                        self.assertNotIn("Seq Scan", said)
                    else:
                        self.assertNotRegex(said, r"Index Cond: .*c\.seq", "why `next` is a column: without it no step may use the key")


if __name__ == "__main__":
    unittest.main()
