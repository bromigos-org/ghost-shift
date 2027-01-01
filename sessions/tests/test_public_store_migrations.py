"""A fresh store starts from the public template's own store migrations.

The public build (scripts/public_tree.py build, docs/public-tree.md)
publishes `sessions/migrations/` and scrubs it as it scrubs every engine
file: tracker keys and the control repository's name in the files'
comments are rewritten. So the files a public install's store applies are
not byte for byte the ones applied here. These tests take the build's own
output for that folder (its selection, scrub and privacy check, unchanged)
and prove three things:

- the privacy check finds nothing in it and no check of the build failed;
- every migration file of this checkout is published, under its own name,
  and nothing else is;
- a fresh database, made as the chart's first-start script makes it,
  migrates from those published files with the store's own `migrate`, to
  the same schema version as this checkout's files, and the store's role
  check passes on it.

The private files themselves are only read (from the commit with `git
archive`, as the build does, or from the checkout without .git), never
written.

Like the other store tests they need a Postgres (SESSIONS_TEST_DSN). With
SESSIONS_REQUIRE_DB=1 (as the sessions workflow runs them) and no database,
this file fails instead of skipping. The build reads this business's
data/ folder (its private words and replacements): a copy of the engine for
another business (tests/make_copy.py) has none and publishes no template of
ours, so there the database class is skipped, as tests/test_public_vector_webp.py
does."""

from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import uuid
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)

sys.path.insert(0, os.path.join(ROOT, "scripts"))
import public_tree  # noqa: E402

DSN = os.environ.get("SESSIONS_TEST_DSN", "")
REQUIRE_DB = os.environ.get("SESSIONS_REQUIRE_DB") == "1"
FOLDER = "sessions/migrations"
NARROW = (FOLDER, "data", "business.yml")
OURS = os.path.isfile(os.path.join(ROOT, public_tree.WORDS))


def committed(repo):
    """True when `repo` is itself a Git checkout whose commits can be read."""
    probe = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", "HEAD"], capture_output=True)
    return probe.returncode == 0 and os.path.exists(os.path.join(repo, ".git"))


def narrow_export(ref, into, repo=public_tree.ROOT):
    """public_tree.export, limited to the migrations and what the build's
    scrub and privacy check read (data/, business.yml). In a Git checkout it
    is the build's own `git archive` of `ref`; without .git, the checkout's
    files."""
    if committed(repo):
        names = [name for name in NARROW if os.path.exists(os.path.join(repo, name))]
        data = subprocess.run(["git", "-C", repo, "archive", "--format=tar", ref, "--", *names],
                              check=True, capture_output=True).stdout
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            tar.extractall(into, filter="data")
        return
    for name in NARROW:
        src = os.path.join(repo, name)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(into, name), ignore=shutil.ignore_patterns("__pycache__"))
        elif os.path.isfile(src):
            shutil.copy2(src, os.path.join(into, name))


def private_names():
    """The migration files this checkout's store applies, as `migrate` picks them."""
    return sorted(name for name in os.listdir(S.MIGRATIONS) if re.fullmatch(r"[0-9]{3}_[a-z0-9_]{1,60}\.sql", name))


def published():
    """The build's output: the published migrations (name -> bytes), its
    privacy findings and failed checks."""
    with tempfile.TemporaryDirectory() as public, mock.patch.object(public_tree, "export", narrow_export):
        out = public_tree.build("HEAD", public, repo=ROOT, check_load=False)
    files = {path[len(FOLDER) + 1:]: data for path, data in out["tree"].items() if path.startswith(FOLDER + "/")}
    return files, out["found"], out["failed"]


@unittest.skipUnless(REQUIRE_DB and not DSN, "only when a database is required")
class PublicMigrationsNeedADatabaseTest(unittest.TestCase):
    """These tests must run where a database is required, never be skipped."""

    def test_the_database_tests_ran(self):
        self.fail("SESSIONS_REQUIRE_DB=1 but SESSIONS_TEST_DSN is not set: the public template's migration tests did not run")


@unittest.skipUnless(OURS, "a copy of the engine without this business's data/")
class PublicMigrationsArePublished(unittest.TestCase):
    """No database: what the build publishes of the folder."""

    @classmethod
    def setUpClass(cls):
        cls.files, cls.found, cls.failed = published()

    def test_the_privacy_check_finds_nothing(self):
        self.assertEqual(self.found, [])
        self.assertEqual(self.failed, [])

    def test_every_migration_is_published_under_its_own_name(self):
        names = sorted(name for name in self.files if name.endswith(".sql"))
        self.assertEqual(names, private_names())
        self.assertGreater(len(names), 100)


@unittest.skipUnless(OURS, "a copy of the engine without this business's data/")
@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class FreshStoreFromPublicMigrations(unittest.TestCase):
    """A fresh database, owned by the login role `sessions`, with
    `sessions_app` as the chart's first-start script makes them (as
    test_sessions.DatabaseCase does), migrated from the published files."""

    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict, make_conninfo

        cls.files, _found, _failed = published()
        cls.dir = tempfile.TemporaryDirectory()
        for name, data in cls.files.items():
            with open(os.path.join(cls.dir.name, name), "wb") as handle:
                handle.write(data)
        cls.dbname = f"sessions_public_{uuid.uuid4().hex[:12]}"
        password = uuid.uuid4().hex
        with psycopg.connect(DSN, autocommit=True) as su:
            if not su.execute("SELECT 1 FROM pg_roles WHERE rolname = 'sessions_app'").fetchone():
                su.execute("CREATE ROLE sessions_app NOLOGIN")
            if su.execute("SELECT 1 FROM pg_roles WHERE rolname = 'sessions'").fetchone():
                su.execute(psycopg.sql.SQL("ALTER ROLE sessions LOGIN PASSWORD {}").format(psycopg.sql.Literal(password)))
            else:
                su.execute(psycopg.sql.SQL("CREATE ROLE sessions LOGIN PASSWORD {}").format(psycopg.sql.Literal(password)))
            su.execute("GRANT sessions_app TO sessions")
            su.execute(psycopg.sql.SQL("CREATE DATABASE {} OWNER sessions").format(psycopg.sql.Identifier(cls.dbname)))
        parts = conninfo_to_dict(DSN)
        parts.update(dbname=cls.dbname, user="sessions", password=password)
        cls.connect = staticmethod(S.connect_factory(make_conninfo(**parts)))
        cls.logs = []
        conn = cls.connect()
        try:
            S.check_roles(conn)
            cls.version = S.migrate(conn, cls.dir.name, log=lambda **f: cls.logs.append(f))
            cls.applied = [tuple(row) for row in conn.execute("SELECT version, name FROM schema_migrations ORDER BY version")]
            cls.tables = conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'").fetchone()[0]
        finally:
            conn.close()

    @classmethod
    def tearDownClass(cls):
        import psycopg

        with psycopg.connect(DSN, autocommit=True) as su:
            su.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s", (cls.dbname,))
            su.execute(psycopg.sql.SQL("DROP DATABASE IF EXISTS {}").format(psycopg.sql.Identifier(cls.dbname)))
        cls.dir.cleanup()

    def test_it_reaches_the_checkouts_schema_version(self):
        self.assertEqual(self.version, int(private_names()[-1][:3]))

    def test_every_published_migration_was_applied(self):
        self.assertEqual([name for _version, name in self.applied], private_names())
        self.assertEqual(len([f for f in self.logs if f.get("event") == "migration" and f.get("result") == "applied"]),
                         len(private_names()))

    def test_the_store_has_its_tables(self):
        self.assertGreater(self.tables, 10)

    def test_migrating_again_changes_nothing(self):
        conn = self.connect()
        try:
            again = []
            self.assertEqual(S.migrate(conn, self.dir.name, log=lambda **f: again.append(f)), self.version)
        finally:
            conn.close()
        self.assertEqual(again, [])


if __name__ == "__main__":
    unittest.main()
