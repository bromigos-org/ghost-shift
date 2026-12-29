"""A page saved through the store's name screen keeps our ghosts as the cast
names them ("Builder · Max", "Writer · Paige") and still takes a real
person's name out (control#6316, ticket 6092; sessions/screen.py, docs/pages.md
"Names are not kept").

On 2026-12-24 the screen took the cast's character names (Max, Paige, Otto)
for people's names and stripped them from the visualizer research pages: the
store passes it ghost ids ("builder"), never the cast's names.

No database: `pages.cleaner` reads the names an owner allowed through the
store's pool. The stand-in below answers exactly the three statements the
real `pages.allowed_list` sends, as a real PostgreSQL answered them
(tests/fixtures/page-name-allow-recorded.json, recorded 2026-12-25 and held to
by test_the_stand_in_answers_as_the_recorded_database) (sessions/pages.py, `_as_tenant` and
`allowed_list`), against the table of sessions/migrations/036_page_name_allow.sql
(row-level security on `app.tenant`, read as role sessions_app), and refuses
any other statement, a read outside a transaction, or a read before the role
and tenant are set, as that table's policy would.
"""

from __future__ import annotations

import contextlib
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sessions"))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import pages  # noqa: E402

# allowed_at is timestamptz (036_page_name_allow.sql): psycopg returns an aware datetime.
AT = datetime(2026, 12, 1, tzinfo=timezone.utc)
ROLE = "SET LOCAL ROLE sessions_app"
TENANT = "SELECT set_config('app.tenant', %s, true)"
ALLOWED = "SELECT name, allowed_by, allowed_at FROM page_name_allow WHERE tenant_id = %s ORDER BY allowed_at, name"


RECORDED = json.loads((Path(__file__).resolve().parent / "fixtures" / "page-name-allow-recorded.json").read_text(encoding="utf-8"))


class NoRecords(Exception):
    """psycopg.ProgrammingError on fetchall() after a statement that produced no records (SET)."""


class Rows:
    def __init__(self, rows, columns=None):
        self.rows, self.columns = rows, columns

    def fetchall(self):
        if self.rows is None:
            raise NoRecords("the last operation didn't produce records (command status: SET)")
        return list(self.rows)


class Conn:
    """One pooled connection: page_name_allow's rows, seen only as sessions_app for the tenant set."""

    def __init__(self, table):
        self.table, self.in_tx, self.role, self.tenant = table, False, None, None

    @contextlib.contextmanager
    def transaction(self):
        if self.in_tx:
            raise AssertionError("nested transaction: allowed_list opens one")
        self.in_tx = True
        try:
            yield
        finally:
            # SET LOCAL and set_config(..., true) end with the transaction.
            self.in_tx, self.role, self.tenant = False, None, None

    def execute(self, sql, params=()):
        if not self.in_tx:
            raise AssertionError("SET LOCAL outside a transaction has no effect; allowed_list reads inside one")
        if sql == ROLE and params == ():
            self.role = "sessions_app"
            return Rows(None)
        if sql == TENANT and len(params) == 1 and isinstance(params[0], str):
            self.tenant = params[0]
            # One row, one text column named set_config: the new value.
            return Rows([(params[0],)], ["set_config"])
        if sql == ALLOWED and len(params) == 1:
            if self.role != "sessions_app":
                raise AssertionError("page_name_allow is granted to sessions_app only (REVOKE ALL FROM PUBLIC)")
            # The policy: only the rows of current_setting('app.tenant').
            rows = [r for r in self.table if r[0] == params[0] == self.tenant]
            return Rows(sorted((r[1:] for r in rows), key=lambda r: (r[2], r[0])))
        raise AssertionError(f"statement the real store is never sent here: {sql!r}")


class Pool:
    def __init__(self, table):
        self.table = table

    @contextlib.contextmanager
    def connection(self):
        yield Conn(self.table)


class Store:
    def __init__(self, table=()):
        self.pool = Pool(list(table))


def tenant():
    return S.Tenant(slug="example", id="t-example", members=(), retention={}, name="Example Co")


class StandIn(unittest.TestCase):
    def test_the_stand_in_answers_as_the_recorded_database(self):
        store = Store([("t-example", "otto", {"kind": "person"}, AT), ("t-other", "jennifer", {"kind": "person"}, AT)])
        with store.pool.connection() as conn:
            with self.assertRaises(AssertionError):
                conn.execute(ROLE)  # outside a transaction
            with conn.transaction():
                role = conn.execute(ROLE)
                self.assertFalse(RECORDED["set_local_role"]["produces_records"])
                with self.assertRaises(NoRecords):
                    role.fetchall()
                # Row-level security with no tenant set: no rows.
                self.assertEqual(conn.execute(ALLOWED, ("t-example",)).fetchall(), RECORDED["allowed_no_tenant_set"]["rows"])
                rec = RECORDED["set_config"]
                got = conn.execute(TENANT, tuple(rec["params"]))
                self.assertEqual((got.columns, [list(r) for r in got.fetchall()]), (rec["columns"], rec["rows"]))
                rec = RECORDED["allowed_same_tenant"]
                rows = conn.execute(ALLOWED, tuple(rec["params"])).fetchall()
                self.assertEqual([[type(v).__name__ for v in r] for r in rows], [r["types"] for r in rec["rows"]])
                self.assertEqual([(r[0], r[2].isoformat()) for r in rows], [(r["name"], r["allowed_at"]) for r in rec["rows"]])
                rec = RECORDED["allowed_other_tenant"]
                self.assertEqual(conn.execute(ALLOWED, tuple(rec["params"])).fetchall(), rec["rows"])
                with self.assertRaises(AssertionError):
                    conn.execute("SELECT name FROM page_name_allow")


class GhostRoleNames(unittest.TestCase):
    def save(self, text, ghost_ids=("builder", "scribe", "ops")):
        clean = pages.cleaner(Store(), tenant(), S.redact, ghost_ids)
        return clean(text), clean.taken

    def test_ghost_role_names_kept_person_taken_out(self):
        out, taken = self.save("Builder · Max and Writer · Paige drafted it. Call Jennifer Walsh")
        self.assertIn("Builder · Max", out)
        self.assertIn("Writer · Paige", out)
        self.assertNotIn("Jennifer", out)
        self.assertNotIn("Walsh", out)
        self.assertEqual([t["word"] for t in taken], ["Jennifer Walsh"])

    def test_a_persons_full_name_after_a_job_is_taken_out(self):
        out, taken = self.save("Builder · Jennifer Walsh drafted it with Builder · Max")
        self.assertEqual(out, "Builder · [name taken out] drafted it with Builder · Max")
        self.assertEqual([t["word"] for t in taken], ["Jennifer Walsh"])

    def test_a_full_name_with_an_unlisted_surname_after_a_job_is_taken_out(self):
        out, taken = self.save("Writer · Jennifer Zyzzkowski asked Writer · Paige")
        self.assertEqual(out, "Writer · [name taken out] asked Writer · Paige")
        self.assertEqual([t["word"] for t in taken], ["Jennifer Zyzzkowski"])

    def test_every_job_of_the_cast_keeps_its_name(self):
        for text in ("Ops · Otto restarted the keeper", "Researcher · Ian read three papers", "Designer · Diego and Tester · Tess",
                     "CI Doctor · Cole found it", "Gatekeeper · Grant approved", "Plan Reviewer · Lena asks", "Builder · Max · #2"):
            out, taken = self.save(text)
            self.assertEqual((out, taken), (text, []), text)

    def test_a_character_name_anywhere_else_is_still_a_person(self):
        for text, want in (
            ("ask Max about the refund", "ask [name taken out] about the refund"),
            ("Paige Turner called", "[name taken out] called"),
            ("Customer · Max wants a demo", "Customer · [name taken out] wants a demo"),
            ("Max · Builder", "[name taken out] · Builder"),
            ("Builder Max wrote it", "Builder [name taken out] wrote it"),
        ):
            self.assertEqual(self.save(text)[0], want, text)

    def test_an_owners_allowed_name_still_counts(self):
        store = Store([("t-example", "otto", {"kind": "person"}, AT),
                       ("t-other", "jennifer", {"kind": "person"}, AT)])
        clean = pages.cleaner(store, tenant(), S.redact, ())
        # This company's own allowed name stays bare; another company's is not this one's.
        self.assertEqual(clean("Otto asked Writer · Paige to call Jennifer"), "Otto asked Writer · Paige to call [name taken out]")

if __name__ == "__main__":
    unittest.main()
