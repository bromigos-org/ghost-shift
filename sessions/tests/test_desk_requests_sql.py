"""The desk request store's SQL is written out whole (control#4430).

The nightly scan (scripts/security_scan.py, semgrep's p/default) reported
python.sqlalchemy.security.sqlalchemy-execute-raw-query on
sessions/deskrequests.py: a `.execute` whose SQL is put together at run time,
from an f-string, `+`, `%` or `.format`, passed straight in or through a name
assigned that way. The finding's id has no line in it (scripts/agentlib/
security.py `finding`), so one finding stands for every such call in the
file, and every call must change for the next scan to stop reporting it.

The rule is semgrep-rules' python/sqlalchemy/security/
sqlalchemy-execute-raw-query.yaml. Its file could not be fetched where this
was written (2026-12-22): its registry page, https://semgrep.dev/r/
python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query,
was seen only as a search extract ("Avoiding SQL string concatenation"), and
the four forms above are its patterns as remembered, not as read. So the
check here is this repository's own rule, stricter than those forms, not a
copy of semgrep's: an `.execute` passes only a plain string literal, or a
module name bound to a plain literal and nowhere else, in no scope. Its own
cases below show it refuses each of the four forms. No database and no
scanner needed.

With each read's column list written out, the reads must still put each
column where the module's `_row` looks for it. EachReadOnARealRow runs every
read on a real Postgres row (SESSIONS_TEST_DSN, as the store's other database
tests) and compares what the module answers with the row as Postgres holds
it, column by column, by name, and runs each read's own SQL on that row to
compare every column it selects. It also keeps each SQL text the module
hands Postgres on the way: every one must equal a string literal written in
deskrequests.py. That checks the text, not how it was made (a query put
together at run time that spelled out a literal's text would pass it);
telling a literal from a construction is the static check's.
"""

from __future__ import annotations

import ast
import os
import secrets
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import deskrequests as D  # noqa: E402
import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, MEMBER, OWNER, REQUIRE_DB  # noqa: E402

SOURCE = os.path.join(os.path.dirname(HERE), "deskrequests.py")


def _plain(node) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _bindings(tree) -> dict[str, int]:
    """How often each name is bound anywhere in the module, in any scope: an
    assignment, `del`, a loop or `with` target, a walrus, a function's or a
    lambda's parameter, a function or class name, an import, an `except`
    name, a `match` capture."""
    bound: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names = [node.id]
        elif isinstance(node, ast.arg):
            names = [node.arg]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names = [node.name]
        elif isinstance(node, ast.alias):
            names = [(node.asname or node.name).split(".")[0]]
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            names = [node.name] if node.name else []
        elif isinstance(node, ast.MatchMapping):
            names = [node.rest] if node.rest else []
        else:
            names = []
        for name in names:
            bound[name] = bound.get(name, 0) + 1
    return bound


def built_sql(source: str) -> list[str]:
    """Each `.execute` in `source` whose SQL is not written out whole, as
    `line: call`; empty when every one passes a plain literal or a module
    name bound to a plain literal and nowhere else, in no scope (so the name
    can only mean that literal where it is used)."""
    tree = ast.parse(source)
    bound = _bindings(tree)
    whole = {node.targets[0].id for node in tree.body
             if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and _plain(node.value)}
    refused = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "execute"):
            continue
        sql = node.args[0] if node.args else None
        if _plain(sql) or (isinstance(sql, ast.Name) and sql.id in whole and bound.get(sql.id) == 1):
            continue
        refused.append(f"{node.lineno}: {ast.unparse(node)[:120]}")
    return refused


class TheCheck(unittest.TestCase):
    """It refuses each form the rule's patterns name, and lets plain SQL by."""

    def test_it_refuses_what_the_rule_refuses(self):
        for source in (
            'def f(conn, c):\n    conn.execute(f"SELECT {c} FROM t WHERE a = %s", (1,))\n',
            'def f(conn, c):\n    conn.execute("SELECT " + c + " FROM t", ())\n',
            'def f(conn, c):\n    conn.execute("SELECT %s FROM t" % (c,), ())\n',
            'def f(conn, c):\n    conn.execute("SELECT {} FROM t".format(c), ())\n',
            'def f(conn, c):\n    q = f"SELECT {c} FROM t"\n    conn.execute(q, ())\n',
            'def f(conn, c):\n    q = "SELECT " + c\n    conn.execute(q, ())\n',
            'def f(conn, c):\n    q = "SELECT %s" % (c,)\n    conn.execute(q, ())\n',
            'def f(conn, c):\n    q = "SELECT {}".format(c)\n    conn.execute(q, ())\n',
            'C = "id"\nQ = f"SELECT {C} FROM t"\ndef f(conn):\n    conn.execute(Q, ())\n',
            'Q = "SELECT id FROM t"\ndef f(conn, c):\n    Q = c\n    conn.execute(Q, ())\n',
            'def f(conn, c):\n    conn.execute(c)\n',
            # a module constant's name bound again in another scope: there the name is not the literal
            'Q = "SELECT id FROM t"\ndef f(conn, Q):\n    conn.execute(Q, ())\n',
            'Q = "SELECT id FROM t"\nf = lambda conn, Q: conn.execute(Q, ())\n',
            'Q = "SELECT id FROM t"\ndef f(conn, c):\n    for Q in c:\n        conn.execute(Q, ())\n',
            'from x import y as Q\nQ = "SELECT id FROM t"\ndef f(conn):\n    conn.execute(Q, ())\n',
        ):
            self.assertTrue(built_sql(source), source)

    def test_it_lets_plain_sql_by(self):
        for source in (
            'def f(conn, a):\n    conn.execute("SELECT id FROM t WHERE a = %s", (a,))\n',
            'def f(conn, a):\n    conn.execute("SELECT id FROM t "\n                 "WHERE a = %s", (a,))\n',
            'Q = ("SELECT id FROM t "\n     "WHERE a = %s")\ndef f(conn, a):\n    conn.execute(Q, (a,))\n',
        ):
            self.assertEqual(built_sql(source), [], source)


class DeskRequestsSQL(unittest.TestCase):
    def test_every_execute_runs_sql_written_out_whole(self):
        with open(SOURCE, encoding="utf-8") as handle:
            source = handle.read()
        self.assertEqual(built_sql(source), [])


def _written(source: str) -> set:
    """Every string literal written in `source` (pieces Python joins, as one)."""
    return {node.value for node in ast.walk(ast.parse(source)) if _plain(node)}


class _Kept:
    """The real connection, each SQL text it is given kept: every call goes on to Postgres as it is, and nothing
    is answered here."""

    def __init__(self, conn):
        self.conn, self.sql = conn, []

    def execute(self, query, params=None):
        self.sql.append(query)
        return self.conn.execute(query, params)


def _iso(at) -> str:
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class EachReadOnARealRow(T.DatabaseCase):
    """Every read of deskrequests.py on a real row, every column it answers
    compared with that row as Postgres returns it by name: a read whose
    columns are out of `_row`'s order answers one column's value under
    another's name, or meets a request it should not, and fails here. Every
    SQL text the module hands Postgres on the way must equal a literal written
    in its source (a check of the text; the static check tells a literal from
    a construction)."""

    def setUp(self):
        super().setUp()
        self.tenant = self.config.tenants["bromigos"]
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("UPDATE desk_request SET state = 'refused', line = 'cleared' WHERE tenant_id = %s AND state IN ('queued', 'carried')",
                         (self.tenant.id,))

    def stored(self, conn, request_id: str) -> dict:
        from psycopg.rows import dict_row

        with conn.cursor(row_factory=dict_row) as cur:
            return cur.execute("SELECT * FROM desk_request WHERE tenant_id = %s AND id = %s", (self.tenant.id, request_id)).fetchone()

    def ask(self, conn, now, key, action="start", sub=OWNER, **extra):
        return D.ask(conn, self.tenant.id, self.tenant.slug, sub, "owner", {"schema": 1, "key": key, "action": action, **extra}, now,
                     self.store.signer.sign)

    def assert_answer_is_the_row(self, answer: dict, row: dict):
        self.assertEqual((answer["request_id"], answer["action"], answer["state"], answer["line"], answer["record"], answer["sig"], answer["at"]),
                         (row["id"], row["action"], row["state"], row["line"], row["record"], row["sig"], _iso(row["given_at"])))

    def test_each_read_answers_each_column_as_postgres_holds_it(self):
        now = datetime.now(timezone.utc)
        key = secrets.token_hex(16)
        with self.store.pool.connection() as real, real.transaction():
            S.as_tenant(real, self.tenant.id)
            conn = _Kept(real)
            status, asked = self.ask(conn, now, key, date="2026-12-04")
            self.assertEqual((status, asked["status"]), (202, "queued"), asked)
            rid = asked["request_id"]

            # each read's own SQL on the row, every column it selects compared with the row by name; the row first
            # gets a line and a later updated_at, still queued, so no two of its columns hold the same value
            touched = now + timedelta(seconds=10)
            real.execute("UPDATE desk_request SET line = %s, updated_at = %s WHERE tenant_id = %s AND id = %s",
                         ("Kept for the broker.", touched, self.tenant.id, rid))
            row = self.stored(real, rid)
            self.assertEqual(len({repr(value) for value in row.values()}), len(row), row)
            since = now - timedelta(seconds=D.LIVE_SECONDS)
            for name, params in (("_BY_KEY", (key,)), ("_OPEN", (since,)), ("_BY_ID", (rid,)), ("_QUEUED", (since,))):
                cur = real.execute(getattr(D, name), (self.tenant.id, *params))
                (selected,) = cur.fetchall()
                got = D._row(selected)
                column = {k: "call_date" if k == "date" else k for k in got}   # `_row` calls the call's date `date`
                self.assertEqual(set(column.values()), set(row) - {"tenant_id"}, name)
                # every column the read selects is one `_row` reads, in its place: `_row` reads by position and never
                # sees a column past its last, so one added at the end would otherwise go unnoticed
                self.assertEqual([c.name for c in cur.description], [column[k] for k in got], name)
                self.assertEqual(got, {k: row[column[k]] for k in got}, name)

            # pending: the queued read
            row = self.stored(real, rid)
            (one,) = D.pending(conn, self.tenant.id, now)
            self.assertEqual(one, {"request_id": row["id"], "action": row["action"], "date": row["call_date"], "record": row["record"],
                                   "sig": row["sig"]})

            # carried later, with a line: every column now holds a value of its own
            later = now + timedelta(seconds=30)
            self.assertEqual(D.set_state(conn, self.tenant.id, rid, {"state": "carried", "line": "Its run is queued."}, later)[0], 200)
            row = self.stored(real, rid)
            self.assertNotEqual(row["given_at"], row["updated_at"])

            # get: the read by id
            seen = D.get(conn, self.tenant.id, rid, later)
            self.assert_answer_is_the_row(seen, row)
            self.assertEqual((seen["status"], seen["updated_at"]), (row["state"], _iso(row["updated_at"])))

            # the same key again: the read by key (its action, asker and mode decide)
            status, again = self.ask(conn, later, key, date="2026-12-04")
            self.assertEqual((status, again["status"]), (202, "duplicate"), again)
            self.assert_answer_is_the_row(again, row)
            self.assertEqual(self.ask(conn, later, key, sub=MEMBER, date="2026-12-04")[0], 409, "another asker's key")
            self.assertEqual(self.ask(conn, later, key, action="stop")[0], 409, "another action's key")

            # a new key, the same ask: the open read (its asker, action, mode and date decide)
            status, open_ = self.ask(conn, later, secrets.token_hex(16), date="2026-12-04")
            self.assertEqual((status, open_["status"]), (202, "open"), open_)
            self.assert_answer_is_the_row(open_, row)
            status, busy = self.ask(conn, later, secrets.token_hex(16), date="2026-12-05")
            self.assertEqual((status, busy["error"]["code"]), (409, "desk_request_pending"), busy)
            self.assertEqual(busy["until"], _iso(row["given_at"] + timedelta(seconds=D.LIVE_SECONDS)))

        # what reached Postgres: each SQL text equal to a literal of deskrequests.py (the text only; the static
        # check above is what tells a literal from one put together at run time)
        with open(SOURCE, encoding="utf-8") as handle:
            written = _written(handle.read())
        self.assertEqual([sql for sql in conn.sql if not (isinstance(sql, str) and sql in written)], [])


@unittest.skipUnless(REQUIRE_DB and not DSN, "only when a database is required")
class EachReadNeedsADatabase(unittest.TestCase):
    """Where CI requires the database (SESSIONS_REQUIRE_DB=1), the real-row test runs, never skips."""

    def test_the_database_test_ran(self):
        self.fail("SESSIONS_REQUIRE_DB=1 but SESSIONS_TEST_DSN is not set: the desk requests' reads were not run on a real row")


if __name__ == "__main__":
    unittest.main()
