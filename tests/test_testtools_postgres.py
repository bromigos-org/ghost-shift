"""The session store's documented prerequisites in the tests job
(agentlib/testtools.py): Python with the requirements of the
folder a line names, a bare `python`, and a throwaway Postgres where a
line's SESSIONS_TEST_DSN says. Before, a contract line such as

    SESSIONS_TEST_DSN="host=127.0.0.1 port=55432 user=postgres dbname=postgres" \\
        python -m unittest discover -s sessions/tests -p test_progress.py

(docs/sessions.md, "Tests") passed on the writer's machine and exited 127
(`python: command not found`) here, before any test ran (control#931).

`RealPostgres` runs the real apt, initdb and pg_ctl (the stand-in below is
held to what they refuse). It needs Postgres's server programs, or
TESTTOOLS_REAL=1 on a clean Debian or Ubuntu, where it installs them itself
and nothing may be skipped: sessions.yml runs that (tests/real_postgres.sh)."""

import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
import test_rounds
from agentlib import testtools as T

LOCAL_PASSWORD = os.urandom(12).hex()
LINE = (f'SESSIONS_TEST_DSN="host=127.0.0.1 port=55432 user=postgres password={LOCAL_PASSWORD} dbname=postgres" '
        "python -m unittest discover -s sessions/tests -p test_progress.py")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL = os.environ.get("TESTTOOLS_REAL") == "1"   # the real programs must run here: nothing is skipped
needs_postgres = unittest.skipUnless(REAL or T.postgres_bin(), "the runner has no Postgres server programs (initdb, pg_ctl)")


def setUpModule():
    if REAL and not T.postgres_bin():
        T._install_postgres(dict(os.environ), T._run)


class FakePostgres:
    """A stand-in for initdb, pg_ctl, createdb, apt-get, python3 -m venv and
    pip. It refuses what the real programs refuse (RealPostgres below runs
    them): initdb a data folder that is not empty or a password file it
    cannot read, pg_ctl a folder initdb did not make or a port already
    taken, createdb a server that is not running, a login without its
    password or a database that exists, and pip an interpreter that is not
    there."""

    def __init__(self, fail=(), taken=()):
        self.fail, self.taken, self.calls, self.running = fail, set(taken), [], {}

    def __call__(self, argv, env, cwd, timeout):
        self.calls.append(list(argv))
        name = os.path.basename(argv[0])
        if any(word in (name, *argv) for word in self.fail):     # whole words: a temporary folder's name may hold "pip"
            return 1, "failed"
        if name == "initdb":
            data = argv[argv.index("-D") + 1]
            pwfile = next(a for a in argv if a.startswith("--pwfile=")).partition("=")[2]
            if os.path.isdir(data) and os.listdir(data):
                return 1, f'initdb: error: directory "{data}" exists but is not empty'
            if not os.path.isfile(pwfile):
                return 1, "initdb: error: could not open file for reading"
            os.makedirs(data, exist_ok=True)
            with open(os.path.join(data, "PG_VERSION"), "w") as handle:
                handle.write("16\n")
            with open(pwfile) as handle:
                self.password = handle.read().strip()
        elif name == "pg_ctl":
            data = argv[argv.index("-D") + 1]
            if argv[-1] == "start":
                port = argv[argv.index("-o") + 1].split()[1]
                if not os.path.isfile(os.path.join(data, "PG_VERSION")):
                    return 1, "pg_ctl: directory is not a database cluster directory"
                if port in self.taken:
                    return 1, "could not bind IPv4 address: Address already in use"
                self.taken.add(port)
                self.running[data] = port
                open(os.path.join(data, "postmaster.pid"), "w").close()
            elif argv[-1] == "stop":
                if data not in self.running:
                    return 1, "pg_ctl: PID file does not exist"
                self.taken.discard(self.running.pop(data))
                os.remove(os.path.join(data, "postmaster.pid"))
        elif name == "createdb":
            if argv[argv.index("-p") + 1] not in self.running.values():
                return 1, "createdb: error: connection to server failed"
            if env.get("PGPASSWORD") != self.password:
                return 1, "createdb: error: fe_sendauth: no password supplied"
            if argv[-1] in ("postgres", "template0", "template1"):
                return 1, f'createdb: error: database "{argv[-1]}" already exists'
        elif argv[1:3] == ["-m", "venv"]:
            os.makedirs(os.path.join(argv[3], "bin"))
            os.symlink(sys.executable, os.path.join(argv[3], "bin", "python"))
        elif argv[1:3] == ["-m", "pip"] and not os.path.exists(argv[0]):
            return None, "FileNotFoundError"
        return 0, ""


def fake_bin(folder):
    os.makedirs(folder, exist_ok=True)
    for name in ("initdb", "pg_ctl", "createdb"):
        open(os.path.join(folder, name), "w").close()
        os.chmod(os.path.join(folder, name), 0o755)
    return folder


class Detection(unittest.TestCase):
    def test_a_line_that_runs_the_stores_database_tests_wants_postgres(self):
        self.assertTrue(T.postgres_wanted([LINE]))
        self.assertTrue(T.postgres_wanted(["python3 -m unittest discover -s sessions/tests"]))
        self.assertTrue(T.postgres_wanted(["pg_isready -h 127.0.0.1"]))
        self.assertFalse(T.postgres_wanted(["python3 -m unittest discover -s tests -p test_sessions_feed.py", "cat docs/sessions.md"]))

    def test_the_dsn_is_the_lines_own(self):
        self.assertEqual(T.line_dsn([LINE]), {"host": "127.0.0.1", "port": "55432", "user": "postgres", "password": LOCAL_PASSWORD, "dbname": "postgres"})
        self.assertEqual(T.line_dsn(["SESSIONS_TEST_DSN='host=localhost port=5433 dbname=store' python3 x.py"])["port"], "5433")
        self.assertEqual(T.line_dsn(["export SESSIONS_TEST_DSN=postgresql://app@127.0.0.1:6543/store; python x.py"]),
                         {"host": "127.0.0.1", "port": "6543", "user": "app", "password": "", "dbname": "store"})
        self.assertIsNone(T.line_dsn(["python3 -m unittest discover -s sessions/tests"]), "none set: the job chooses one")

    def test_a_dsn_the_job_cannot_serve_is_refused(self):
        for line in ('SESSIONS_TEST_DSN="host=db.example.org port=5432" python x.py', 'SESSIONS_TEST_DSN="host=127.0.0.1 port=99999" python x.py',
                     'SESSIONS_TEST_DSN="host=127.0.0.1 user=a;drop" python x.py',
                     # A socket folder the line chose: whatever else can reach the folder could reach the server.
                     "SESSIONS_TEST_DSN=host=/tmp/pgsock python x.py"):
            with self.assertRaises(T.Unavailable, msg=line):
                T.line_dsn([line])

    def test_the_folders_requirements_are_those_a_python_line_names(self):
        self.assertEqual(T.folder_requirements(ROOT, [LINE]), ["sessions/requirements.txt"])
        self.assertEqual(T.folder_requirements(ROOT, ["cat sessions/requirements.txt"]), [], "not a Python line")
        self.assertEqual(T.folder_requirements(ROOT, ["python3 -m unittest discover -s tests"]), [], "tests/ has none")
        self.assertEqual(T.folder_requirements(ROOT, ["python3 -m unittest discover -s broker/tests"]), [], "not the store's: as it was")


class Providing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = fake_bin(os.path.join(self.tmp, "pgbin"))
        self.env = {"PATH": "/usr/bin:/bin"}

    def test_the_cluster_listens_where_the_lines_dsn_says_with_its_user_and_password(self):
        run = FakePostgres()
        served = T.provide_postgres(self.tmp, self.env, [LINE], run=run, bindir=self.bin)
        self.assertEqual(served[T.DSN_NAME], f"host=127.0.0.1 port=55432 user=postgres password={LOCAL_PASSWORD} dbname=postgres")
        initdb, start = run.calls[0], run.calls[1]
        self.assertEqual(initdb[initdb.index("-U") + 1], "postgres")
        self.assertIn("--auth=scram-sha-256", initdb, "the line's password is checked, as on the writer's machine")
        self.assertFalse([a for call in run.calls for a in call if "trust" in a], "no login without a password")
        self.assertEqual(served["PGPASSWORD"], LOCAL_PASSWORD)
        options = start[start.index("-o") + 1]
        self.assertTrue(options.startswith("-p 55432 "), options)
        self.assertIn("listen_addresses='127.0.0.1'", options)
        self.assertIn("unix_socket_directories=''", options, "no socket for anything else on the machine")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "postgres", "pwfile")), "the password file is gone once initdb read it")
        T.stop_postgres(served["data"], served["PATH"], self.env, run=run)
        self.assertEqual(run.calls[-1][-1], "stop")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "postgres")), "stopped and removed")

    def test_with_no_dsn_in_the_lines_the_job_chooses_one_and_another_database_is_made(self):
        run = FakePostgres()
        served = T.provide_postgres(self.tmp, self.env, ["python3 -m unittest discover -s sessions/tests"], run=run, bindir=self.bin)
        self.assertRegex(served[T.DSN_NAME], r"^host=127\.0\.0\.1 port=[0-9]+ user=postgres password=[0-9a-f]{24} dbname=postgres$")
        run = FakePostgres()
        T.provide_postgres(self.tmp, self.env, ['SESSIONS_TEST_DSN="host=127.0.0.1 port=5544 user=postgres dbname=store" python3 x.py'], run=run, bindir=self.bin)
        self.assertEqual(os.path.basename(run.calls[-1][0]), "createdb")
        self.assertEqual(run.calls[-1][-1], "store")
        self.assertIn("--auth=scram-sha-256", run.calls[0], "no password in the DSN: the job's own, never none")

    def test_a_dsn_with_no_password_gets_the_jobs_own(self):
        line = 'SESSIONS_TEST_DSN="host=127.0.0.1 port=5544 user=postgres dbname=postgres" python3 x.py'
        served = T.provide_postgres(self.tmp, self.env, [line], run=FakePostgres(), bindir=self.bin)
        self.assertRegex(served["PGPASSWORD"], "^[0-9a-f]{24}$")

    def test_a_database_named_after_the_login_is_made_too(self):
        """initdb makes `postgres` and the templates, whatever the login's name is."""
        run = FakePostgres()
        T.provide_postgres(self.tmp, self.env, ['SESSIONS_TEST_DSN="host=127.0.0.1 port=5544 user=app dbname=app" python3 x.py'], run=run, bindir=self.bin)
        self.assertEqual((os.path.basename(run.calls[-1][0]), run.calls[-1][-1]), ("createdb", "app"))

    def test_a_server_that_does_not_stop_keeps_its_files_and_is_said(self):
        run = FakePostgres()
        served = T.provide_postgres(self.tmp, self.env, [LINE], run=run, bindir=self.bin)
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            self.assertFalse(T.stop_postgres(served["data"], served["PATH"], self.env, run=FakePostgres(fail=("stop",))))
        self.assertIn("could not stop its Postgres", said.getvalue())
        self.assertTrue(os.path.isdir(served["data"]), "a running server's files are never deleted")
        self.assertTrue(T.stop_postgres(served["data"], served["PATH"], self.env, run=run))
        self.assertFalse(os.path.exists(served["data"]))

    def test_a_port_already_taken_or_a_failed_initdb_is_unavailable_and_leaves_nothing(self):
        with self.assertRaisesRegex(T.Unavailable, "port 55432"):
            T.provide_postgres(self.tmp, self.env, [LINE], run=FakePostgres(taken={"55432"}), bindir=self.bin)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "postgres")))
        with self.assertRaisesRegex(T.Unavailable, "initdb exited 1"):
            T.provide_postgres(self.tmp, self.env, [LINE], run=FakePostgres(fail=("initdb",)), bindir=self.bin)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "postgres")))

    def test_no_postgres_on_the_runner_is_installed_from_apt_with_the_proxy_kept_off_the_command_line(self):
        run = FakePostgres()
        env = {"PATH": self.tmp, "https_proxy": "http://proxy.lane:3128"}
        with mock.patch.object(T, "postgres_bin", return_value=""):
            with self.assertRaisesRegex(T.Unavailable, "no initdb and pg_ctl after installing"):
                T.provide_postgres(self.tmp, env, [LINE], run=run)
            with self.assertRaisesRegex(T.Unavailable, "apt-get could not install postgresql-common"):
                T.provide_postgres(self.tmp, env, [LINE], run=FakePostgres(fail=("install",)))
        update, common, no_cluster, install = run.calls
        self.assertEqual(update[:3], ["sudo", "-n", "--preserve-env=https_proxy"])
        self.assertEqual((common[-1], install[-1]), ("postgresql-common", "postgresql"))
        self.assertIn("create_main_cluster = false", no_cluster[-2], "Debian's own cluster never starts (it would take port 5432)")
        self.assertFalse(any("proxy.lane" in arg for call in run.calls for arg in call), "the proxy (it may carry a grant) is in no argv")

    def test_python_with_the_named_folders_requirements_first_on_the_path(self):
        run = FakePostgres()
        extra = T.provide_python(ROOT, self.tmp, self.env, [LINE], run=run)
        self.assertEqual(extra["PATH"], os.path.join(self.tmp, "python", "bin"))
        pip = run.calls[1]
        self.assertEqual(pip[0], os.path.join(extra["PATH"], "python"))
        self.assertEqual(pip[-2:], ["-r", "sessions/requirements.txt"])
        self.assertIn("--require-hashes", pip, "installed as sessions.yml installs it")
        self.assertIn("--only-binary=:all:", pip)
        with self.assertRaisesRegex(T.Unavailable, "pip install -r sessions/requirements.txt exited 1"):
            T.provide_python(ROOT, self.tmp, self.env, [LINE], run=FakePostgres(fail=("pip",)))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "python")))

    def test_requirements_without_hashes_are_never_installed(self):
        """The checkout is the writer's: taking the hashes out of it does not take the check away."""
        os.makedirs(os.path.join(self.tmp, "sessions", "tests"))
        with open(os.path.join(self.tmp, "sessions", "requirements.txt"), "w") as handle:
            handle.write("psycopg==3.2.1\n")
        run = FakePostgres()
        with self.assertRaisesRegex(T.Unavailable, "pins no hashes"):
            T.provide_python(self.tmp, self.tmp, self.env, [LINE], run=run)
        self.assertEqual(run.calls, [])

    def test_a_bare_python_is_the_runners_python3_when_nothing_is_to_be_installed(self):
        folder = os.path.join(self.tmp, "only3")
        os.makedirs(folder)
        os.symlink(sys.executable, os.path.join(folder, "python3"))
        extra = T.provide_python(self.tmp, self.tmp, {"PATH": folder}, ["python -c 'print(1)'"])
        shim = os.path.join(extra["PATH"], "python")
        self.assertEqual(subprocess.run([shim, "-c", "print(6 * 7)"], capture_output=True, text=True).stdout.strip(), "42")
        self.assertEqual(T.provide_python(self.tmp, self.tmp, {"PATH": folder}, ["python3 -c 'print(1)'"]), {}, "python3 is there")
        os.symlink(sys.executable, os.path.join(folder, "python"))
        self.assertEqual(T.provide_python(self.tmp, self.tmp, {"PATH": folder}, ["python -c 'print(1)'"]), {}, "python is there")


class TestsJob(test_rounds.TestsBeforeTheGate):
    """`work.py tests` provides them before any line runs, runs the line as
    written, and stops the cluster at the end."""

    # The harness's own tests run once, in test_rounds.
    locals().update({name: None for name in dir(test_rounds.TestsBeforeTheGate) if name.startswith("test_")})

    def test_qa_cannot_report_pass_when_postgres_provisioning_fails(self):
        line = 'python -c "print(42)" # sessions/tests'
        qa = json.dumps([{"n": 1, "check": line, "pass": "exit 0"}])
        with mock.patch.object(T, "provide_postgres", side_effect=T.Unavailable("initdb exited 1")):
            _nxt, _kept, code = self.run_with_tests(663, self.first_inputs(), "true", qa=qa)
        result = test_rounds.work.read_json_file(
            os.path.join(self.tmp.name, "663", "tests", "tests-out", "tests.json")
        )
        self.assertEqual((code, result["state"], result["exit"], result["what"]), (1, "failed", 127, "tools"))
        self.assertIn("initdb exited 1", result["tail"])

    @needs_postgres
    def test_the_line_runs_unchanged_with_the_dsn_postgres_and_python_it_needs(self):
        path = os.path.join(self.tmp.name, "python3-only")
        os.mkdir(path)
        os.symlink(sys.executable, os.path.join(path, "python3"))
        os.symlink(shutil.which("bash"), os.path.join(path, "bash"))

        port = T._free_port()
        line = (
            f'SESSIONS_TEST_DSN="host=127.0.0.1 port={port} user=postgres dbname=progress_qa" '
            "python -c 'import os, subprocess; "
            'subprocess.run(["psql", "-X", "-tAc", "select current_database()", '
            '"-d", os.environ["SESSIONS_TEST_DSN"]], check=True)\''
        )
        qa = json.dumps([{"n": 1, "check": line, "pass": 'prints "progress_qa"'}])
        work = test_rounds.work
        original_tools_env = work.claude_cli.tools_env

        def python3_only(*args):
            return dict(original_tools_env(*args), PATH=path)

        with mock.patch.object(work.claude_cli, "tools_env", side_effect=python3_only):
            _nxt, _kept, code = self.run_with_tests(661, self.first_inputs(), "true", qa=qa)
        (row,) = work.read_json_file(os.path.join(self.tmp.name, "661", "tests", "tests-out", "qa.json"))["rows"]
        self.assertEqual((code, row["check"], row["state"], row["exit"]), (0, line, "passed", 0), row["tail"])
        self.assertEqual(row["tail"].strip(), "progress_qa")
        with socket.socket() as client:
            self.assertNotEqual(client.connect_ex(("127.0.0.1", port)), 0, "the cluster stopped after QA")

    def test_a_failing_test_stays_a_failure(self):
        line = 'SESSIONS_TEST_DSN="host=127.0.0.1 port=5998 user=postgres dbname=postgres" python -c "raise SystemExit(\'FAIL: test_rolls_up (test_progress.Pieces)\')"'
        with mock.patch.object(T, "provide_postgres", lambda tools, env, lines, run=None, bindir="": {"PATH": tools, T.DSN_NAME: "", "PGPASSWORD": "x", "data": ""}), \
                mock.patch.object(T, "stop_postgres", lambda *a, **k: None):
            _nxt, _kept, code = self.run_with_tests(662, self.first_inputs(), line)
        self.assertEqual(code, 1)
        (row,) = self.reviews()
        self.assertEqual(row.error, "tests")
        self.assertIn("FAIL: test_rolls_up", row.reasons[0])
        self.assertNotIn("command not found", row.reasons[0])


@needs_postgres
class RealPostgres(unittest.TestCase):
    """The real initdb and pg_ctl: what the stand-in above is held to."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = dict(os.environ)

    def psql(self, served, dsn, **env):
        return subprocess.run([os.path.join(served["PATH"], "psql"), "-w", dsn, "-tAc", "select current_user, current_database()"],
                              capture_output=True, text=True, env={**self.env, **env}, timeout=60)

    def test_the_lines_login_works_and_a_wrong_password_is_refused(self):
        line = LINE.replace("55432", str(T._free_port()))
        served = T.provide_postgres(self.tmp, self.env, [line], bindir=T.postgres_bin())
        self.addCleanup(T.stop_postgres, served["data"], served["PATH"], self.env)
        dsn = T.line_dsn([line])
        good = self.psql(served, T.dsn_text(dsn))
        self.assertEqual((good.returncode, good.stdout.strip()), (0, "postgres|postgres"), good.stderr)
        bad = self.psql(served, T.dsn_text(dict(dsn, password="wrong")))
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("password authentication failed", bad.stderr)
        with self.assertRaises(T.Unavailable, msg="the port is taken now"):
            T.provide_postgres(os.path.join(self.tmp, "second"), self.env, [line], bindir=T.postgres_bin())

    def test_no_login_without_a_password_and_no_socket_to_try_one_on(self):
        """What held this change back: a DSN without a password once meant a server that asked for none."""
        port = T._free_port()
        line = f'SESSIONS_TEST_DSN="host=127.0.0.1 port={port} user=postgres dbname=store" python3 x.py'
        served = T.provide_postgres(self.tmp, self.env, [line], bindir=T.postgres_bin())
        self.addCleanup(T.stop_postgres, served["data"], served["PATH"], self.env)
        dsn = T.dsn_text(T.line_dsn([line]))
        for where in (dsn, dsn.replace("127.0.0.1", "localhost")):
            refused = self.psql(served, where)
            self.assertNotEqual(refused.returncode, 0, "no password, no login")
            self.assertIn("no password supplied", refused.stderr)
        good = self.psql(served, dsn, PGPASSWORD=served["PGPASSWORD"])
        self.assertEqual((good.returncode, good.stdout.strip()), (0, "postgres|store"), good.stderr)
        with open(os.path.join(served["data"], "postmaster.pid")) as handle:
            self.assertEqual(handle.read().splitlines()[4], "", "its socket folder: none")
        with open(os.path.join(served["data"], "pg_hba.conf")) as handle:
            methods = {line.split()[-1] for line in handle if line.strip() and not line.startswith("#")}
        self.assertEqual(methods, {"scram-sha-256"})

    def test_a_database_named_after_its_login_and_the_cluster_is_gone_after_stop(self):
        port = T._free_port()
        line = f'SESSIONS_TEST_DSN="host=127.0.0.1 port={port} user=app dbname=app" python3 x.py'
        served = T.provide_postgres(self.tmp, self.env, [line], bindir=T.postgres_bin())
        found = self.psql(served, served[T.DSN_NAME])
        self.assertTrue(T.stop_postgres(served["data"], served["PATH"], self.env))
        self.assertEqual((found.returncode, found.stdout.strip()), (0, "app|app"), found.stderr)
        self.assertFalse(os.path.exists(served["data"]))
        self.assertNotEqual(self.psql(served, served[T.DSN_NAME]).returncode, 0, "nothing listens after the stop")

    @unittest.skipUnless(REAL, "only where this run installed Postgres itself")
    def test_installing_postgres_started_no_cluster_of_debians_own(self):
        self.assertEqual(subprocess.run(["pg_lsclusters", "-h"], capture_output=True, text=True, check=True).stdout, "")


if __name__ == "__main__":
    unittest.main()
