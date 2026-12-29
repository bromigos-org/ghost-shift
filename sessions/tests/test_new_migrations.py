"""A new migration, tried on tables as full as the lab's (docs/sessions.md, "A new migration").

The store migrates while it starts: it answers nobody meanwhile, and each statement is cancelled after the store's own
STATEMENT_TIMEOUT_MS, which stops the store at every start. On a test's empty tables every migration is instant, so nothing
showed that until the lab did (control#6855, 26 Dec 2026: an index over the transcripts, 0 s here, cancelled there).

Only for a change that adds a migration: the tables are filled once, then its migrations are applied as the store applies them.
`SESSIONS_NEW_MIGRATIONS` names files to try as if they were new (`129_meeting_requests.sql,130_founder_items.sql`).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
from test_sessions import DSN, DatabaseCase  # noqa: E402

LONGEST_SECONDS = 10
# The lab's largest tables, 26 Dec 2026, from the store's own answers: 39 sessions of 4,770 looked at for their transcripts (96 lines
# and 83 KB each), 11 for their events, and a whole read of the ledgers. Raise them when the lab has twice as many.
SESSIONS, LINES, EVENTS, LEDGER_LINES = 5_000, 460_000, 250_000, 70_000
ID = "lpad(to_hex({n}), 26, '0')"
FILL = (
    ("work", SESSIONS, "INSERT INTO work (tenant_id, id, title, origin) SELECT %(t)s, 'wrk_' || " + ID.format(n="g") + ", 'Work ' || g, 'plane' "
     "FROM generate_series(1, %(n)s) g"),
    ("session", SESSIONS, "INSERT INTO session (tenant_id, id, work_id, kind, anchor, short_id, snapshot, last_seq, opened_at, updated_at) "
     "SELECT %(t)s, 'ses_' || " + ID.format(n="g") + ", 'wrk_' || " + ID.format(n="g") + ", 'fleet_task', 'github:42#' || g, 1000000 + g, "
     "jsonb_build_object('title', 'Work ' || g, 'lane', 'done', 'phrase', left(p.words, 200)), 50, now() - g * interval '7 minutes', now() - g * interval '5 minutes' "
     "FROM generate_series(1, %(n)s) g JOIN piece p ON p.i = g %% %(p)s"),
    ("transcript_line", LINES, "INSERT INTO transcript_line (tenant_id, session_id, n, key, run, at, recorded_at, kind, tool, path, text, bytes) "
     "SELECT %(t)s, 'ses_' || " + ID.format(n="1 + g / 92") + ", 1 + g %% 92, '5000' || g / 92 || '.1/' || g %% 92, '5000' || g / 92 || '.1', "
     "now() - (%(n)s - g) * interval '5 seconds', now(), CASE g %% 3 WHEN 0 THEN 'output' WHEN 1 THEN 'run' ELSE 'say' END, 'Bash', "
     "CASE WHEN g %% 7 = 0 THEN 'scripts/agentlib/' || md5(g::text) || '.py' END, "
     "md5(g::text) || ' ' || substr(p.words, 1 + g %% 5000, CASE g %% 3 WHEN 0 THEN 1900 ELSE 300 END), 870 "
     "FROM generate_series(0, %(n)s - 1) g JOIN piece p ON p.i = g %% %(p)s"),
    ("event", EVENTS, "INSERT INTO event (tenant_id, session_id, seq, event_id, tenant_seq, type, occurred_at, actor, source_adapter, source_key, class, "
     "expires_at, payload, digest) SELECT %(t)s, 'ses_' || " + ID.format(n="1 + g / 50") + ", 1 + g %% 50, 'evt_' || " + ID.format(n="g") + ", 1000000 + g, "
     "CASE g %% 3 WHEN 0 THEN 'state.changed' WHEN 1 THEN 'attempt.started' ELSE 'attempt.finished' END, now() - (%(n)s - g) * interval '9 seconds', "
     "'{\"kind\": \"planner\", \"id\": \"tick\"}', 'feed', 'full/' || g, 'work', now() + interval '700 days', "
     "jsonb_build_object('issue', g, 'repo', 'app', 'phrase', substr(p.words, 1 + g %% 5000, 300)), md5(g::text) || md5(g::text) "
     "FROM generate_series(0, %(n)s - 1) g JOIN piece p ON p.i = g %% %(p)s"),
    ("ledger_line", LEDGER_LINES, "INSERT INTO ledger_line (tenant_id, ledger, line_key, month, marker, fields, repo, issue, run_id, body, body_sha256, author, "
     "written_at, writer_workflow, writer_run, kept_at) SELECT %(t)s, CASE g %% 4 WHEN 0 THEN 'runs' WHEN 1 THEN 'reviews' WHEN 2 THEN 'plane' ELSE 'lead' END, "
     "'gh-' || 1000000 + g, '2026-12', 'agent-run', jsonb_build_object('run', g, 'state', 'done', 'why', substr(p.words, 1 + g %% 5000, 120)), 'app', g %% 7000, "
     "50000000000 + g, substr(p.words, 1 + g %% 5000, 600), md5(g::text) || md5(g::text), 'bromigos-agent[bot]', now() - g * interval '40 seconds', 'tick.yml', "
     "50000000000 + g, now() FROM generate_series(0, %(n)s - 1) g JOIN piece p ON p.i = g %% %(p)s"),
)


# Main as its own Git server has it, fetched beside the change by .forgejo/workflows/lab-candidate.yml; then a clone's own.
MAINS = ("refs/lab/main", "refs/remotes/origin/main")


def on_main(repository: str) -> set | None:
    """The migrations main has, or None when it isn't to be had here. Main itself, never the commit before this one: a merge line
    stacks the queued changes and tests the last, so what is before it may be another change nobody has tried."""
    main = os.environ.get("SESSIONS_MAIN")          # a checkout of main beside this one (.github/workflows/sessions.yml)
    if main:
        return set(os.listdir(os.path.join(main, "sessions", "migrations")))
    for ref in MAINS:
        try:
            done = subprocess.run(["git", "-C", repository, "ls-tree", "--name-only", "--full-tree", f"{ref}:sessions/migrations"],
                                  capture_output=True, text=True, timeout=60)
        except OSError:                             # no git here
            return None
        if done.returncode == 0:
            return set(done.stdout.split("\n"))
    return None


def added(repository: str = ROOT) -> list:
    """The migrations here that main has not, in order. Main not to be had: the newest one, and it says so."""
    folder = os.path.join(repository, "sessions", "migrations")
    here = {name for name in os.listdir(folder) if name[:3].isdigit() and name.endswith(".sql")}
    named = os.environ.get("SESSIONS_NEW_MIGRATIONS")
    if named:
        names = set(named.split(","))
        if names - here:
            raise ValueError(f"SESSIONS_NEW_MIGRATIONS names no migration here: {sorted(names - here)}")
        return sorted(names)
    main = on_main(repository)
    if main is None:
        print(f"which migrations are new is not known here (no main to compare with): trying the newest, {max(here)}", flush=True)
        return [max(here)]
    return sorted(here - main)


NEW = added() if DSN else []


class Added(unittest.TestCase):
    """Which migrations a change adds: only then does anyone wait for the full tables. Asked of real repositories."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repository = os.path.join(self.dir.name, "work")
        os.makedirs(os.path.join(self.repository, "sessions", "migrations"))
        self.git("init", "-q", "-b", "main")
        self.commit("main as it is", "001_first.sql", "002_second.sql")
        self.main = self.git("rev-parse", "HEAD")

    def git(self, *args) -> str:
        env = {"PATH": os.environ["PATH"], "HOME": self.dir.name, "GIT_CONFIG_NOSYSTEM": "1", **{f"GIT_{who}_{what}": "t@example.org"
                                                                                               for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}}
        return subprocess.run(["git", "-C", self.repository, *args], check=True, capture_output=True, text=True, env=env, timeout=60).stdout.strip()

    def commit(self, subject, *migrations):
        for name in (*migrations, subject.replace(" ", "-")):
            with open(os.path.join(self.repository, *(("sessions", "migrations", name) if name in migrations else (name,))), "w", encoding="utf-8") as handle:
                handle.write("SELECT 1;\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", subject)

    def line(self, *members, ref="refs/lab/main"):
        """The merge line's candidate: a commit for each queued change, one on the other, on main."""
        self.git("checkout", "-q", "--detach", self.main)
        for number, migrations in enumerate(members, 1):
            self.commit(f"merge queue: #{number}", *migrations)
        self.git("update-ref", ref, self.main)

    def ask(self, **env):
        with mock.patch.dict(os.environ, env):
            for name in {"SESSIONS_MAIN", "SESSIONS_NEW_MIGRATIONS"} - set(env):
                os.environ.pop(name, None)
            return added(self.repository)

    def test_every_member_of_the_merge_line_counts_wherever_it_stands(self):
        new = ("003_new.sql",)
        for ref in MAINS:
            for where, members in (("first", (new, (), ())), ("middle", ((), new, ())), ("last", ((), (), new))):
                with self.subTest(where, ref=ref):
                    self.line(*members, ref=ref)
                    self.assertEqual(self.ask(), ["003_new.sql"])
            self.line((), (), (), ref=ref)
            self.assertEqual(self.ask(), [], "none adds one: nobody waits")
            self.git("update-ref", "-d", ref)
        self.line(("004_b.sql",), ("003_a.sql",), ())
        self.assertEqual(self.ask(), ["003_a.sql", "004_b.sql"], "two members' own, in the store's order")

    def test_against_a_checkout_of_main_beside_it(self):
        """As on GitHub, where the change's own checkout has neither main nor what is before it."""
        beside = os.path.join(self.dir.name, "beside")
        self.git("worktree", "add", "-q", "--detach", beside, self.main)
        self.line((), ("003_new.sql",), ())
        self.git("update-ref", "-d", "refs/lab/main")
        self.assertEqual(self.ask(SESSIONS_MAIN=beside), ["003_new.sql"])
        self.line((), (), ())
        self.assertEqual(self.ask(SESSIONS_MAIN=beside), [])
        with self.assertRaises(OSError, msg="named and not there: never taken for nothing new"):
            self.ask(SESSIONS_MAIN=self.dir.name)

    def test_one_that_landed_meanwhile_is_not_new(self):
        self.line(("003_new.sql",), ())
        self.git("update-ref", "refs/lab/main", "HEAD~1")
        self.assertEqual(self.ask(), [])

    def test_without_main_the_newest_and_it_says_so(self):
        self.line((), ("003_new.sql",), ())
        self.git("update-ref", "-d", "refs/lab/main")
        with mock.patch("builtins.print") as said:
            self.assertEqual(self.ask(), ["003_new.sql"])
        self.assertIn("no main to compare with", said.call_args.args[0])

    def test_named_by_hand(self):
        self.assertEqual(self.ask(SESSIONS_NEW_MIGRATIONS="002_second.sql,001_first.sql"), ["001_first.sql", "002_second.sql"])
        with self.assertRaises(ValueError):
            self.ask(SESSIONS_NEW_MIGRATIONS="999_not_here.sql")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
@unittest.skipUnless(NEW, "this change adds no migration")
class NewMigrations(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        """The database as the lab has it: every migration but the new ones, and the largest tables full."""
        cls.tried = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tried.cleanup)
        for name in os.listdir(S.MIGRATIONS):
            if name not in NEW:
                shutil.copy(os.path.join(S.MIGRATIONS, name), cls.tried.name)
        started, whole, seed = time.monotonic(), S.migrate, S.seed
        S.migrate = lambda conn, *_args, **_more: whole(conn, cls.tried.name, lambda **_: None)
        S.seed = lambda *_args, **_more: None                 # it may need the new migrations; one company is enough here
        try:
            super().setUpClass()
        finally:
            S.migrate, S.seed = whole, seed
        with cls.superuser() as conn, conn.transaction():
            conn.execute("SET LOCAL session_replication_role = replica")        # no foreign key is looked up for each of the rows
            conn.execute("SET LOCAL synchronous_commit = off")
            tenant = "tnt_" + "0" * 26
            conn.execute("INSERT INTO tenant (id, slug) VALUES (%s, 'full')", (tenant,))
            pieces = cls.words()
            conn.execute("CREATE TEMP TABLE piece (i int PRIMARY KEY, words text STORAGE PLAIN)")
            conn.cursor().executemany("INSERT INTO piece VALUES (%s, %s)", list(enumerate(pieces)))
            for _table, count, statement in FILL:
                conn.execute(statement, {"t": tenant, "n": count, "p": len(pieces)})
        with cls.superuser() as conn:
            for table, count, _statement in FILL:
                conn.execute(f"VACUUM ANALYZE {table}")
                assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == count, table
        print(f"tables filled in {time.monotonic() - started:.0f} s, for {', '.join(NEW)}", flush=True)

    @classmethod
    def superuser(cls):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        return psycopg.connect(make_conninfo(**{**conninfo_to_dict(DSN), "dbname": cls.dbname}), autocommit=True)

    @staticmethod
    def words() -> list:
        """Pieces of our own manual and code, 7,000 characters each: words as varied as a run's."""
        text = []
        for name in ("docs/sessions.md", "sessions/sessions.py"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as handle:
                text.append(handle.read(1_500_000))
        text = "".join(text).encode("ascii", "replace").decode()
        return [text[at:at + 7000] for at in range(0, len(text) - 7000, 7000)]

    def test_each_is_quick_on_full_tables(self):
        import psycopg

        conn = S.connect_factory(self.conninfo)()             # as the store starts: its own login, its own time for a statement
        self.addCleanup(conn.close)
        for name in NEW:
            shutil.copy(os.path.join(S.MIGRATIONS, name), self.tried.name)
            started = time.monotonic()
            try:
                S.migrate(conn, self.tried.name, lambda **_: None)
                said = None
            except psycopg.errors.QueryCanceled:
                said = f"a statement of it was cancelled after the store's {S.STATEMENT_TIMEOUT_MS // 1000} s, so the store would not start"
            seconds = time.monotonic() - started
            if said is None and seconds > LONGEST_SECONDS:
                said = f"it took {seconds:.0f} s, and the store answers nobody meanwhile ({LONGEST_SECONDS} s at most)"
            if said:
                self.fail(f"{name} on tables as full as the lab's: {said}. Leave the long part out of the migration and let the running store do it beside "
                          "its work: an index CONCURRENTLY, rows a few at a time (docs/sessions.md, \"A new migration\").")


if __name__ == "__main__":
    unittest.main()
