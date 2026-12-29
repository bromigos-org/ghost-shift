"""A ledger read without the lines of its quiet tickets, and a ticket's lines by its number (docs/sessions.md, "What the file leaves out"). The readers' half: tests/test_ledger_left.py.

What these tests hold:

  * The three words of such a read are held to their shape, and none goes with another it can't (`Shape`).
  * A ticket's lines are left out only when it has none since the time asked for; every one left out is of a ticket the same read
    names, whatever is written while its pages are read; another repository's lines are no word of the company's (`Kept`).

Run: SESSIONS_TEST_DSN=... python3 -m unittest discover -s sessions/tests -p test_ledger_quiet.py -v
"""

from __future__ import annotations

import contextlib
import os
import sys
import unittest
import unittest.mock
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
for folder in (os.path.dirname(HERE), HERE, os.path.join(ROOT, "scripts"), os.path.join(ROOT, "tests")):
    sys.path.insert(0, folder)

import sessions as S  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402
from test_ledger_repository import TRIAL, StoreCase, now, stamp  # noqa: E402
from test_sessions import DSN  # noqa: E402


class Shape(unittest.TestCase):
    ASK = {"schema": 1, "ledger": "reviews", "months": ["2026-12"]}

    def test_each_word_is_held_to_its_shape(self):
        said = S.check_ledger_read({**self.ASK, "quiet": "2026-12-11T00:00:00Z", "keep": ["agent-ghost-tickets"], "left": True})
        self.assertEqual((stamp(said["quiet"]), said["keep"], said["left"]), ("2026-12-11T00:00:00Z", ["agent-ghost-tickets"], True))
        self.assertEqual(S.check_ledger_read({**self.ASK, "tickets": ["app#7", "a.b-c_d#12"]})["tickets"], [("app", 7), ("a.b-c_d", 12)])
        plain = S.check_ledger_read(self.ASK)
        self.assertFalse({"quiet", "keep", "left", "tickets"} & set(plain))
        for bad in ({"quiet": "yesterday"}, {"quiet": None}, {"quiet": "2026-12-11T00:00:00Z", "keep": "agent-x"}, {"quiet": "2026-12-11T00:00:00Z", "keep": ["%"]},
                    {"quiet": "2026-12-11T00:00:00Z", "left": False}, {"left": True}, {"tickets": []}, {"tickets": ["app#0"]}, {"tickets": ["app"]}, {"tickets": [["app", 7]]},
                    {"tickets": ["app#7\n"]}, {"tickets": ["app#7"] * (S.MAX_LEDGER_TICKETS + 1)}, {"tickets": ["app#7"], "quiet": "2026-12-11T00:00:00Z"}, {"tickets": None}):
            self.assertIsNone(S.check_ledger_read({**self.ASK, **bad}), bad)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Kept(StoreCase):
    def keep(self, number: int, days: float, repo=None, issue=None, marker="agent-review", other=None, **fields):
        at = now() - timedelta(days=days)
        self.months = sorted({*getattr(self, "months", ()), at.strftime("%Y-%m")})
        self.sql("INSERT INTO ledger_line (tenant_id, ledger, line_key, month, marker, fields, repo, issue, body, body_sha256, author, written_at, writer_workflow, writer_run, writer_place, writer_repo, kept_at) "
                 "VALUES (%s, 'reviews', %s, %s, %s, %s, %s, %s, 'x', repeat('a', 64), 'x', %s, 'work.yml', 9, %s, %s, now())",
                 f"gh-{number}", at.strftime("%Y-%m"), marker, Jsonb(fields), repo, issue, at, "forge" if other else "github", other)

    def lines(self, **more):
        return [line["comment_id"] for line in self.read("reviews", months=self.months, **more)["lines"]]

    def test_only_a_quiet_ticket_s_lines_are_left_out_and_it_is_named(self):
        self.keep(1, 20, "app", 7, pr="70")
        self.keep(2, 19, "app", 7, pr="71")
        self.keep(3, 20, "app", 8, pr="80")
        self.keep(4, 1, "app", 8, pr="80")
        self.keep(5, 20, "web", 7, pr="nonsense")
        self.keep(6, 20, "app", 9, marker="agent-ghost-tickets")
        self.keep(7, 20, "app", 7, marker="agent-ghost-tickets")
        self.keep(8, 20, "app", 0, pr="70")
        self.keep(9, 20, marker=None)
        self.keep(10, 1, "web", 7, other=TRIAL)
        quiet = {"quiet": stamp(now() - timedelta(days=14)), "keep": ["agent-ghost-tickets"]}
        said = self.read("reviews", months=self.months, left=True, **quiet)
        self.assertEqual((said["left"], said["lines"]), ({"app#7": [70, 71], "web#7": []}, []))
        self.assertEqual(self.lines(**quiet), [3, 4, 6, 7, 8, 9], "a line that names no ticket, one of a ticket at work and what was asked for stay")
        self.assertEqual(self.lines(limit=2, **quiet), [3, 4])
        self.assertEqual(self.lines(), list(range(1, 10)))
        self.assertEqual(self.lines(tickets=["app#7", "web#7", "app#99"]), [1, 2, 5, 7], "and by its number all of it, from before too")
        # Worked on after the names were read: its lines are given and it stays named; none is ever left out unnamed.
        self.keep(11, 0, "app", 7)
        self.assertEqual(self.lines(**quiet), [1, 2, 3, 4, 6, 7, 8, 9, 11])
        # More tickets than it can name is no answer: a reader takes one that is not named for one it has whole.
        ask = {"schema": 1, "ledger": "reviews", "months": self.months, "left": True, **quiet}
        for most, status in ((1, 200), (0, 503)):
            with unittest.mock.patch.object(S, "MAX_LEDGER_LEFT", most):
                self.assertEqual(self.ask("/v1/ledger/read", ask)[0], status, most)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Planned(StoreCase):
    keep, lines = Kept.keep, Kept.lines

    def test_no_plan_is_kept_for_such_a_read(self):
        """The plan kept for one that is asked often reads every month the ledger has: past the statement's time once that is a year's."""
        self.keep(1, 20, "app", 7, pr="70")
        quiet = {"quiet": stamp(now() - timedelta(days=14)), "keep": ["agent-ghost-tickets"]}
        for _ in range(8):
            self.read("reviews", months=self.months, left=True, **quiet)
            self.lines(**quiet), self.lines(tickets=["app#7"]), self.lines()
        with self.pool.connection() as conn:
            kept = [row[0] for row in conn.execute("SELECT statement FROM pg_prepared_statements").fetchall() if "ledger_line" in row[0]]
        self.assertTrue([text for text in kept if "l.seq > " in text], "a plain page's is: this looks where the reads were")
        self.assertEqual([text for text in kept if "max(written_at)" in text or "FROM ledger_line n" in text or "SELECT * FROM unnest(" in text], [])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Cost(StoreCase):
    def test_a_page_reads_no_further_than_itself(self):
        """Every page read and sorted the lines still to come, while a ledger's months were asked for together (2026-12-27)."""
        self.sql("INSERT INTO ledger_line (tenant_id, ledger, line_key, month, marker, fields, repo, issue, body, body_sha256, author, written_at, writer_workflow, writer_run, writer_place, kept_at) "
                 "SELECT %s, 'reviews', 'gh-' || n, CASE WHEN n % 2 = 0 THEN '2026-11' ELSE '2026-12' END, 'agent-review', '{}', 'app', n % 40 + 1, 'x', repeat('a', 64), 'x', "
                 "now() - (4000 - n) * interval '10 minutes', 'work.yml', n, CASE WHEN n % 3 = 0 THEN 'forge' ELSE 'github' END, now() FROM generate_series(1, 4000) n".replace("% 3", "%% 3").replace("% 2", "%% 2").replace("% 40", "%% 40"))
        self.sql("INSERT INTO run_chain_run (tenant_id, run_id, repository, workflow, start_key, step, try, name, about, proved, at) SELECT %s, n::text, 'example-org/control', 'work.yml', "
                 "'st-' || md5(n::text), 'start', 1, 'work app#7 new a1', '{}', 'answer', now() FROM generate_series(1, 3000) n")
        ask = {"schema": 1, "ledger": "reviews", "months": ["2026-11", "2026-12"], "limit": 20, "direct": "include"}
        for more, most in (({}, 60), ({"quiet": stamp(now() - timedelta(days=14)), "keep": ["agent-ghost-tickets"]}, 2000)):
            with self.subTest(more=sorted(more)), self.pool.connection() as conn, conn.transaction(force_rollback=True):
                tenant = unittest.mock.Mock(id=conn.execute("SELECT id FROM tenant WHERE slug = %s", (self.TENANT,)).fetchone()[0])
                pool = unittest.mock.Mock()
                pool.connection.side_effect = lambda conn=conn: contextlib.nullcontext(conn)
                store = S.Store.__new__(S.Store)
                store.pool = pool
                said = store.read_ledger(tenant, S.check_ledger_read({**ask, **more}))
                self.assertEqual([line["comment_id"] for line in said["lines"]], list(range(1, 21)))
                read = conn.execute("SELECT seq_tup_read + idx_tup_fetch FROM pg_stat_xact_user_tables WHERE relname = 'ledger_line'").fetchone()[0]
                runs = conn.execute("SELECT coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0) FROM pg_stat_xact_user_tables WHERE relname = 'run_chain_run'").fetchone()[0]
                self.assertEqual([line["writer"].get("place", "github") for line in said["lines"][:3]], ["github", "github", "forge"])
                self.assertLess(runs, 100, "of 3,000: each line's own run looked up, never every run for each line")
                self.assertLess(read, most, "of 4,000: a page of each month; with `quiet`, for each older line its own ticket's until a newer one (10,017 before)")


if __name__ == "__main__":
    unittest.main()
