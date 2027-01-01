"""Run a session store test file against a throwaway Postgres of its own.

    python3 sessions/tests/with_postgres.py test_reaction_signals.py [-k NAME ...]

For a machine with no SESSIONS_TEST_DSN (a clean runner, a writer's sandbox):
the cluster comes from the ghosts' tests job's own code
(scripts/agentlib/testtools.py `provide_postgres`: the runner's initdb and
pg_ctl, else Postgres from apt), listens on loopback only, and is stopped and
removed afterwards. The tests run with SESSIONS_REQUIRE_DB=1, so none of the
database tests may be skipped. With SESSIONS_TEST_DSN already set, that
database is used as it is. Exits with the tests' own code, or 2 when no
Postgres could be provided."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from agentlib import testtools  # noqa: E402


def main(argv: list) -> int:
    if not argv or argv[0].startswith("-"):
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    command = [sys.executable, "-m", "unittest", "discover", "-s", HERE, "-p", argv[0], "-v", *argv[1:]]
    env = dict(os.environ, SESSIONS_REQUIRE_DB="1")
    if env.get(testtools.DSN_NAME):
        return subprocess.call(command, cwd=ROOT, env=env)
    tools = tempfile.mkdtemp(prefix="sessions-pg-")
    try:
        cluster = testtools.provide_postgres(tools, env, [])
    except testtools.Unavailable as why:
        print(f"no Postgres for the database tests: {why}", file=sys.stderr)
        shutil.rmtree(tools, ignore_errors=True)
        return 2
    try:
        env.update({testtools.DSN_NAME: cluster[testtools.DSN_NAME], "PGPASSWORD": cluster["PGPASSWORD"]})
        return subprocess.call(command, cwd=ROOT, env=env)
    finally:
        if testtools.stop_postgres(cluster["data"], cluster["PATH"], env):
            shutil.rmtree(tools, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
