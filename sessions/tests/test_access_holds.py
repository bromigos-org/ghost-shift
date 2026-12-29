"""Page-source access holds and owners-only overrides are the store's own
state (migration 101; docs/pages.md, "When someone joins"): a
pending hold is one row per company, membership and source, an owner's
"owners only" one row per company and source, and both hold across a store
restart and the broker's next registry. Every test needs a Postgres
(SESSIONS_TEST_DSN). The people and sources are
made up."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import audience_review as A  # noqa: E402
import test_audience_review as R  # noqa: E402
from test_sessions import DSN, MEMBER, OUTSIDER, OWNER  # noqa: E402

OWNERS_ONLY = "this source is for the company's owners only"
EXAMPLE_NEWCOMER = "uid-example-newcomer-0201"
STRANGER = "uid-stranger-0301"
# A members' source the broker lists after the questions were asked: nobody's
# answer made it owners-only, so it shows whether a pending hold is enforced.
TRIALS = {"name": "admin.trials", "about": "Trials per day", "params": {"days": [7]}, "keys": ["days", "date", "trials"], "every": 300,
          "audience": "members", "min_group": 0}
TRIALS_READING = {"source": "admin.trials", "params": {"days": 7}, "state": "ok", "data": {"days": [{"date": "2026-12-10", "trials": 2}]},
                  "as_of": "2026-12-10T12:00:00Z"}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class SchemaTest(R.ReviewCase):
    """What the migrated tables refuse, tried on the real database as the
    request role the store runs as (`sessions_app`, row-level security on):
    a hold is one row per company, membership and source, an override one
    row per company and source, and each company sees and writes only its own.
    Every write is rolled back."""
    after = R.BEFORE + [(R.NEWCOMER, "member")]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.example = cls.config.tenants["example-co"]

    def write(self, sql, params, tenant=None):
        """One statement as the request role for `tenant` (ours by default), committed, then undone."""
        with self.pool.connection() as conn:
            try:
                with conn.transaction():
                    S.as_tenant(conn, (tenant or self.bromigos).id)
                    conn.execute(sql, params)
                    # The membership check is deferred to commit: run it now, then roll back.
                    conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
                    raise _Undo()
            except _Undo:
                pass

    def hold(self, sub=None, source="admin.signups", tenant=None, request_id=None):
        return self.write("INSERT INTO access_hold (tenant_id, sub, source, request_id, held_since) VALUES (%s, %s, %s, %s, now())",
                          ((tenant or self.bromigos).id, sub or R.NEWCOMER, source, request_id or self.review_of(R.NEWCOMER)["id"]), tenant=tenant)

    def override(self, source="admin.signups", audience="owners", tenant=None):
        return self.write("INSERT INTO access_override (tenant_id, source, audience, request_id, decided_by, decided_at) VALUES (%s, %s, %s, %s, %s, now())",
                          ((tenant or self.bromigos).id, source, audience, self.review_of(R.NEWCOMER)["id"], OWNER), tenant=tenant)

    def test_holds_are_keyed_by_membership_and_source(self):
        import psycopg

        self.hold(source="admin.money")   # another source for the same membership: a row of its own
        with self.assertRaises(psycopg.errors.UniqueViolation, msg="the same membership and source twice"):
            self.hold(source="admin.signups")
        # A hold naming no source (a question from before migration 101 that named none readable): one per membership.
        self.write("INSERT INTO access_hold (tenant_id, sub, source, request_id, held_since) VALUES (%s, %s, NULL, %s, now())",
                   (self.bromigos.id, R.NEWCOMER, self.review_of(R.NEWCOMER)["id"]))
        with self.assertRaises(psycopg.errors.UniqueViolation, msg="two holds naming no source for one membership"):
            self.write("INSERT INTO access_hold (tenant_id, sub, source, request_id, held_since) VALUES (%s, %s, NULL, %s, now()), (%s, %s, NULL, %s, now())",
                       (self.bromigos.id, R.NEWCOMER, self.review_of(R.NEWCOMER)["id"]) * 2)
        with self.assertRaises(psycopg.errors.ForeignKeyViolation, msg="a hold for someone who is not a member"):
            self.hold(sub=STRANGER, source="admin.money")
        with self.assertRaises(psycopg.errors.ForeignKeyViolation, msg="a hold for a question that does not exist"):
            self.hold(source="admin.money", request_id="req_" + "0" * 26)

    def test_the_request_role_can_write_a_hold_as_the_store_writes_it(self):
        """The store's own hold write (audience_review.HOLD_SQL), run as the
        request role: a new row, and a row already held for that membership
        and source, both go through. An upsert would not: PostgreSQL checks
        UPDATE on an ON CONFLICT DO UPDATE even when nothing conflicts, and
        the role has none on access_hold."""
        import datetime as dt

        import psycopg

        now = dt.datetime.now(dt.timezone.utc)
        rid = self.review_of(R.NEWCOMER)["id"]
        self.write(A.HOLD_SQL, (self.bromigos.id, R.NEWCOMER, "admin.money", rid, now))
        self.write(A.HOLD_SQL, (self.bromigos.id, R.NEWCOMER, "admin.signups", rid, now))   # already held: kept as it is
        self.write(A.HOLD_SQL, (self.bromigos.id, R.NEWCOMER, None, rid, now))
        with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg="the request role may not update a hold"):
            self.write("INSERT INTO access_hold (tenant_id, sub, source, request_id, held_since) VALUES (%s, %s, %s, %s, %s) "
                       "ON CONFLICT (tenant_id, sub, source) DO UPDATE SET request_id = EXCLUDED.request_id",
                       (self.bromigos.id, R.NEWCOMER, "admin.money", rid, now))

    def test_overrides_are_keyed_by_source(self):
        import psycopg

        self.override(source="admin.signups")
        status, answered = self.answer(self.review_of(R.NEWCOMER)["id"], "owners")
        self.assertEqual(status, 200, answered)
        with self.assertRaises(psycopg.errors.UniqueViolation, msg="one override per company and source"):
            self.override(source="admin.signups")
        with self.assertRaises(psycopg.errors.CheckViolation, msg="an override only ever narrows"):
            self.override(source="admin.other", audience="members")

    def test_both_are_tenant_scoped(self):
        import psycopg

        # Seen as the other company: none of our rows.
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.example.id)
            self.assertEqual(conn.execute("SELECT count(*) FROM access_hold").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM access_override").fetchone()[0], 0)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            self.assertGreater(conn.execute("SELECT count(*) FROM access_hold").fetchone()[0], 0, "while ours sees its own")
        # Written as the other company with our company's id: refused by row-level security.
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            self.write("INSERT INTO access_hold (tenant_id, sub, source, request_id, held_since) VALUES (%s, %s, %s, %s, now())",
                       (self.bromigos.id, R.NEWCOMER, "admin.money", self.review_of(R.NEWCOMER)["id"]), tenant=self.example)
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            self.write("INSERT INTO access_override (tenant_id, source, audience, request_id, decided_by, decided_at) VALUES (%s, %s, 'owners', %s, %s, now())",
                       (self.bromigos.id, "admin.money", self.review_of(R.NEWCOMER)["id"], OWNER), tenant=self.example)


class _Undo(Exception):
    """Rolls a test's write back once its checks have run."""


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class AccessHoldsTest(R.ReviewCase):
    """Two people made members; one question answered "owners only", one
    left waiting; then the store starts again and the broker syncs."""
    after = R.BEFORE + [(R.NEWCOMER, "member"), (R.SECOND, "member")]

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # The other company has a members' source and a newcomer of its own.
        body = {"schema": 1, "readings": [], "registry": R.REGISTRY}
        status, answer, *_ = cls.writer.handle("POST", "/v1/pages/readings", {"authorization": f"Bearer {cls.tokens['writer_broker']}",
                                                                              "session-tenant": "example-co"}, "192.0.2.5", json.dumps(body).encode())
        assert status == 200, answer
        cls.config.tenants["example-co"] = dataclasses.replace(cls.config.tenants["example-co"],
                                                               members=((OUTSIDER, "member"), (EXAMPLE_NEWCOMER, "member")))
        conn = cls.connect()
        try:
            S.seed(conn, cls.config, log=lambda **f: cls.logs.append(f), store=cls.store)
        finally:
            conn.close()

    def rows(self, slug="bromigos"):
        """Each table as the request role sees it for one company."""
        tid = self.config.tenants[slug].id
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, tid)
            holds = conn.execute("SELECT tenant_id, sub, source FROM access_hold ORDER BY sub, source").fetchall()
            overrides = conn.execute("SELECT tenant_id, source, audience FROM access_override ORDER BY source").fetchall()
        return holds, overrides

    def restart(self):
        """The store starting again as main() starts it (sessions.py, "migrate and
        seed"): new connections and a new Store, migrate, seed with that Store,
        and new ports on them."""
        cls = type(self)
        cls.notifier.stop.set()
        cls.pool.close()
        cls.pool = S.Pool(cls.connect)
        cls.store = S.Store(cls.config, cls.pool, log=lambda **f: cls.logs.append(f))
        conn = cls.connect()
        try:
            S.check_roles(conn)
            S.migrate(conn, log=lambda **f: cls.logs.append(f))
            S.seed(conn, cls.config, log=lambda **f: cls.logs.append(f), store=cls.store)
        finally:
            conn.close()
        cls.notifier = S.Notifier(cls.connect, log=lambda **f: cls.logs.append(f))
        cls.writer = S.WriterPort(cls.store, cls.config, log=lambda **f: cls.logs.append(f))
        cls.writer.sleep = lambda _s: None
        cls.reader = S.ReaderPort(cls.store, cls.config, cls.jwks, cls.notifier, log=lambda **f: cls.logs.append(f), sleep=lambda _s: None)

    def trials_page(self, n):
        body = {"schema": 1, "key": f"{n:032x}", "name": f"trials-{n}", "title": "Trials", "audience": "members", "widgets": [
            {"id": "trials", "kind": "series", "title": "Trials", "source": {"name": "admin.trials", "params": {"days": 7}},
             "map": {"select": "days", "x": "date", "y": "trials"}}]}
        status, made = self.send("POST", "/v1/t/bromigos/pages", body)
        self.assertEqual(status, 200, made)
        return made["page_id"]

    def trials(self, pid, sub):
        status, live = self.send("GET", f"/v1/t/bromigos/pages/{pid}/live", sub=sub, scp=R.READ)
        self.assertEqual(status, 200, live)
        reading = next(w for w in live["widgets"] if w["id"] == "trials")["reading"]
        return reading["state"], reading.get("why")

    def test_holds_and_overrides_survive_restart_and_registry_sync(self):
        tid, other = self.config.tenants["bromigos"].id, self.config.tenants["example-co"].id
        listed = ["admin.signups", "admin.visits"]
        holds, overrides = self.rows()
        self.assertEqual(holds, [(tid, sub, source) for sub in sorted([R.NEWCOMER, R.SECOND]) for source in listed],
                         "one hold per new membership and members' source, never the owners' source")
        self.assertEqual(overrides, [])

        pid, owners_page = self.page(11), self.page(12, audience="owners")
        status, answered = self.answer(self.review_of(R.SECOND)["id"], "owners")
        self.assertEqual(status, 200, answered)
        holds, overrides = self.rows()
        self.assertEqual(holds, [(tid, R.NEWCOMER, source) for source in listed], "the answer lifts only its own person's holds")
        self.assertEqual(overrides, [(tid, source, "owners") for source in listed], "one override per source")
        # The broker then lists a members' source nobody was asked about, with a reading.
        self.assertEqual(self.readings(R.REGISTRY + [TRIALS], [TRIALS_READING])[0], 200)
        trials = self.trials_page(13)

        # The store starts again: nothing is lost, nothing is asked again.
        self.restart()
        self.assertEqual(self.rows(), (holds, overrides))
        self.assertEqual(len(self.reviews()), 2)
        self.assertEqual(self.signups(pid, R.SECOND), ("not_allowed", OWNERS_ONLY))
        self.assertEqual(self.signups(pid, MEMBER), ("not_allowed", OWNERS_ONLY))
        self.assertEqual(self.signups(owners_page, OWNER)[0], "ok", "owners still read it, on their own page")
        self.assertEqual(self.trials(trials, R.NEWCOMER), ("not_allowed", A.HELD_WHY), "the pending hold still holds the newcomer")
        self.assertEqual(self.trials(trials, MEMBER)[0], "ok", "a member who was never held reads it")
        self.assertEqual(self.trials(trials, R.SECOND)[0], "ok", "the answered newcomer is held no more")

        # The broker sends its registry again, still saying `members` for all three.
        self.assertEqual(self.readings(R.REGISTRY + [TRIALS], [])[0], 200)
        self.assertEqual(self.rows(), (holds, overrides))
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, tid)
            registry = conn.execute("SELECT registry FROM page_source WHERE tenant_id = %s", (tid,)).fetchone()[0]
            self.assertEqual(A.holds(conn, tid, R.NEWCOMER), listed)
            self.assertTrue(A.held(conn, tid, R.NEWCOMER))
            self.assertFalse(A.held(conn, tid, R.SECOND))
        self.assertEqual({e["name"]: e["audience"] for e in registry}, {"admin.signups": "owners", "admin.visits": "owners", "admin.money": "owners",
                                                                 "admin.trials": "members"})
        self.assertEqual(self.signups(pid, MEMBER), ("not_allowed", OWNERS_ONLY))
        self.assertEqual(self.trials(trials, R.NEWCOMER), ("not_allowed", A.HELD_WHY))
        self.assertEqual(self.trials(trials, MEMBER)[0], "ok")

        # The other company keeps its own: its newcomer's holds, and no override of ours.
        other_holds, other_overrides = self.rows("example-co")
        self.assertEqual(other_holds, [(other, EXAMPLE_NEWCOMER, source) for source in listed])
        self.assertEqual(other_overrides, [])
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, other)
            registry = conn.execute("SELECT registry FROM page_source WHERE tenant_id = %s", (other,)).fetchone()[0]
        self.assertEqual({e["name"]: e["audience"] for e in registry}["admin.signups"], "members", "our owners' answer is ours alone")

    def test_zz_a_person_who_leaves_takes_their_holds(self):
        # Runs last (the names sort): it changes the company's people.
        self.reseed([m for m in self.after if m[0] != R.NEWCOMER])
        self.assertEqual([h for h in self.rows()[0] if h[1] == R.NEWCOMER], [])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class BackfillTest(R.ReviewCase):
    """A store that asked its questions before migration 101: applying it
    writes the holds still pending and the overrides already answered."""
    after = R.BEFORE + [(R.NEWCOMER, "member"), (R.SECOND, "member")]

    def test_migration_keeps_what_the_questions_decided(self):
        tid = self.bromigos.id
        status, answered = self.answer(self.review_of(R.SECOND)["id"], "owners")
        self.assertEqual(status, 200, answered)
        conn = self.connect()
        try:
            with conn.transaction():
                # A listed entry that is not a string names no source: the old reader skipped it, so must the backfill.
                conn.execute("UPDATE request SET requester = jsonb_set(requester, '{sources}', requester->'sources' || '[42, {\"name\": \"admin.x\"}]'::jsonb) "
                             "WHERE tenant_id = %s AND source_adapter = 'audience'", (tid,))
                conn.execute("DROP TABLE access_hold, access_override")
                conn.execute("DELETE FROM schema_migrations WHERE version = 101")
            S.migrate(conn, log=lambda **f: self.logs.append(f))
            holds = conn.execute("SELECT sub, source, request_id FROM access_hold WHERE tenant_id = %s ORDER BY sub, source", (tid,)).fetchall()
            overrides = conn.execute("SELECT source, decided_by FROM access_override WHERE tenant_id = %s ORDER BY source", (tid,)).fetchall()
        finally:
            conn.close()
        newcomer = self.review_of(R.NEWCOMER)["id"]
        self.assertEqual(holds, [(R.NEWCOMER, "admin.signups", newcomer), (R.NEWCOMER, "admin.visits", newcomer)])
        self.assertEqual(overrides, [("admin.signups", OWNER), ("admin.visits", OWNER)])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class UnnamedSourcesBackfillTest(R.ReviewCase):
    """Two questions still waiting when migration 101 is applied, whose
    listed sources name nothing the store can read."""
    after = R.BEFORE + [(R.NEWCOMER, "member"), (R.SECOND, "member")]

    def test_a_pending_question_naming_no_readable_source_still_holds(self):
        """Before migration 101 a waiting question held its person whatever it
        listed. One whose sources hold no name (only a number and an object,
        or none at all) keeps the person held after it: one row with no
        source, never a name the question did not list."""
        tid = self.bromigos.id
        newcomer, second = self.review_of(R.NEWCOMER)["id"], self.review_of(R.SECOND)["id"]
        conn = self.connect()
        try:
            with conn.transaction():
                conn.execute("UPDATE request SET requester = jsonb_set(requester, '{sources}', '[42, {\"name\": \"admin.x\"}]'::jsonb) "
                             "WHERE tenant_id = %s AND id = %s", (tid, newcomer))
                conn.execute("UPDATE request SET requester = requester - 'sources' WHERE tenant_id = %s AND id = %s", (tid, second))
                conn.execute("DROP TABLE access_hold, access_override")
                conn.execute("DELETE FROM schema_migrations WHERE version = 101")
            S.migrate(conn, log=lambda **f: self.logs.append(f))
            rows = conn.execute("SELECT sub, source, request_id FROM access_hold WHERE tenant_id = %s ORDER BY sub", (tid,)).fetchall()
            self.assertEqual(sorted(rows), sorted([(R.NEWCOMER, None, newcomer), (R.SECOND, None, second)]))
            for sub in (R.NEWCOMER, R.SECOND):
                self.assertTrue(A.held(conn, tid, sub), f"{sub} is still waiting on an owner")
                self.assertEqual(A.holds(conn, tid, sub), [], "no source name is made up")
            self.assertFalse(A.held(conn, tid, MEMBER))
        finally:
            conn.close()
        # Seen through the store: the newcomer's members' page shows the source held.
        pid = self.page(21)
        self.assertEqual(self.signups(pid, R.NEWCOMER), ("not_allowed", A.HELD_WHY))
        self.assertEqual(self.signups(pid, MEMBER)[0], "ok")
        # An owner's answer lifts it, as for any hold.
        status, answered = self.answer(newcomer, "members")
        self.assertEqual(status, 200, answered)
        self.assertEqual(self.signups(pid, R.NEWCOMER)[0], "ok")
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, tid)
            self.assertFalse(A.held(conn, tid, R.NEWCOMER))
            self.assertTrue(A.held(conn, tid, R.SECOND))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class TwoQuestionsTest(R.ReviewCase):
    """Two people each asked about twice (made a viewer, then a member
    again) with both questions waiting: answering one question never
    releases someone another question still holds, in either order."""
    after = R.BEFORE + [(R.NEWCOMER, "member"), (R.SECOND, "member")]

    def questions(self, sub):
        found = [r["id"] for r in self.reviews() if r["requester"]["for"] == sub and r["state"] == "open"]
        self.assertEqual(len(found), 2, f"two questions waiting for {sub}")
        return found   # by short id: the older first

    def held(self, sub):
        tid = self.bromigos.id
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, tid)
            return A.held(conn, tid, sub), A.holds(conn, tid, sub)

    def test_answering_one_question_keeps_the_other_ones_hold(self):
        listed = ["admin.signups", "admin.visits"]
        self.reseed(R.BEFORE + [(R.NEWCOMER, "viewer"), (R.SECOND, "viewer")])
        self.reseed(self.after)
        pid = self.page(31)
        # The newer question answered first.
        older, newer = self.questions(R.NEWCOMER)
        self.assertEqual(self.answer(newer, "members")[0], 200)
        self.assertEqual(self.held(R.NEWCOMER), (True, listed), "the older question still waits")
        self.assertEqual(self.signups(pid, R.NEWCOMER), ("not_allowed", A.HELD_WHY))
        self.assertEqual(self.answer(older, "members")[0], 200)
        self.assertEqual(self.held(R.NEWCOMER), (False, []))
        self.assertEqual(self.signups(pid, R.NEWCOMER)[0], "ok")
        # The older question answered first.
        older, newer = self.questions(R.SECOND)
        self.assertEqual(self.answer(older, "members")[0], 200)
        self.assertEqual(self.held(R.SECOND), (True, listed), "the newer question still waits")
        self.assertEqual(self.signups(pid, R.SECOND), ("not_allowed", A.HELD_WHY))
        tid = self.bromigos.id
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, tid)
            claims = {r for (r,) in conn.execute("SELECT DISTINCT request_id FROM access_hold WHERE tenant_id = %s AND sub = %s", (tid, R.SECOND))}
        self.assertEqual(claims, {newer}, "the hold is now the waiting question's")
        self.assertEqual(self.answer(newer, "members")[0], 200)
        self.assertEqual(self.held(R.SECOND), (False, []))
        self.assertEqual(self.signups(pid, R.SECOND)[0], "ok")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class MalformedSourcesBackfillTest(R.ReviewCase):
    """Migration 101 applied over questions whose `sources` is not a list at
    all: it runs to the end and holds the waiting person, each time."""
    after = R.BEFORE + [(R.NEWCOMER, "member"), (R.SECOND, "member")]

    def test_sources_that_are_not_a_list_never_stop_the_migration(self):
        tid = self.bromigos.id
        newcomer, second = self.review_of(R.NEWCOMER)["id"], self.review_of(R.SECOND)["id"]
        status, answered = self.answer(second, "owners")
        self.assertEqual(status, 200, answered)
        for shape in ("null", '{"name": "admin.signups"}', "42", '"admin.signups"'):
            with self.subTest(sources=shape):
                conn = self.connect()
                try:
                    with conn.transaction():
                        conn.execute("UPDATE request SET requester = jsonb_set(requester, '{sources}', %s::jsonb) "
                                     "WHERE tenant_id = %s AND source_adapter = 'audience'", (shape, tid))
                        conn.execute("DROP TABLE access_hold, access_override")
                        conn.execute("DELETE FROM schema_migrations WHERE version = 101")
                    S.migrate(conn, log=lambda **f: self.logs.append(f))
                    holds = conn.execute("SELECT sub, source, request_id FROM access_hold WHERE tenant_id = %s", (tid,)).fetchall()
                    overrides = conn.execute("SELECT source FROM access_override WHERE tenant_id = %s", (tid,)).fetchall()
                finally:
                    conn.close()
                self.assertEqual(holds, [(R.NEWCOMER, None, newcomer)], "the waiting newcomer is held, by no made-up name")
                self.assertEqual(overrides, [], "an answer naming no listed source makes nothing owners-only")


if __name__ == "__main__":
    unittest.main()
