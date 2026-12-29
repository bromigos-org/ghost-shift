"""CI's suite runner (tests/run_suite.sh): faulthandler on, and
the suite once more after a crash (exit 139) only, said in the summary; and
tests/run_suite.py, which spreads a suite's modules over worker processes and
must run exactly the tests `unittest discover` would."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "run_suite.sh")
RUNNER = os.path.join(HERE, "run_suite.py")
ROOT = os.path.dirname(HERE)


class RunSuite(unittest.TestCase):
    def run_with(self, codes: list[int]) -> tuple[int, str, list[str], str]:
        """The script with a stand-in python3 that exits with `codes` in turn."""
        with tempfile.TemporaryDirectory() as tmp:
            calls, summary = os.path.join(tmp, "calls"), os.path.join(tmp, "summary.md")
            fake = os.path.join(tmp, "python3")
            with open(fake, "w") as handle:
                handle.write("#!/usr/bin/env bash\n"
                             f'if [ "$1" = "-VV" ]; then echo "Python 3.x"; exit 0; fi\n'
                             f'echo "$*" >> "{calls}"\n'
                             f'n=$(wc -l < "{calls}")\n'
                             f'codes=({" ".join(str(c) for c in codes)})\n'
                             'exit "${codes[$((n-1))]}"\n')
            os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
            env = {"PATH": f"{tmp}:{os.environ['PATH']}", "GITHUB_STEP_SUMMARY": summary}
            done = subprocess.run(["bash", SCRIPT, "tests"], capture_output=True, text=True, env=env, timeout=60)
            with open(calls) as handle:
                ran = handle.read().splitlines()
            text = ""
            if os.path.exists(summary):
                with open(summary) as handle:
                    text = handle.read()
            return done.returncode, done.stdout, ran, text

    def test_a_crash_runs_the_suite_once_more_and_says_so(self):
        code, out, ran, summary = self.run_with([139, 0])
        self.assertEqual(code, 0)
        self.assertEqual(ran, [f"-X faulthandler {RUNNER} tests"] * 2)
        self.assertIn("::warning::The suite in tests crashed (exit 139", out)
        self.assertIn("crashed (exit 139, a segmentation fault) and was run once more", summary)
        self.assertIn("The second run ended with exit 0.", summary)

    def test_a_second_crash_fails(self):
        code, _out, ran, summary = self.run_with([139, 139])
        self.assertEqual((code, len(ran)), (139, 2))
        self.assertIn("The second run ended with exit 139.", summary)

    def test_a_failed_test_is_never_run_again(self):
        code, _out, ran, summary = self.run_with([1])
        self.assertEqual((code, len(ran), summary), (1, 1, ""))

    def test_no_test_sees_the_forge_of_the_runner_it_runs_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "python3")
            with open(fake, "w") as handle:
                handle.write('#!/usr/bin/env bash\necho "address: ${FORGE_INTERNAL_URL-none}"\n')
            os.chmod(fake, 0o755)
            env = {"PATH": f"{tmp}:{os.environ['PATH']}", "FORGE_INTERNAL_URL": "http://forgejo-http:3000"}
            done = subprocess.run(["bash", SCRIPT, "tests"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(done.stdout.splitlines(), ["address: none"] * 2)

    def test_every_suite_in_ci_goes_through_it(self):
        for name in ("ci.yml", "lead.yml"):
            with open(os.path.join(ROOT, ".github", "workflows", name)) as handle:
                text = handle.read()
            self.assertNotIn("-m unittest discover", text, name)
            self.assertIn("bash tests/run_suite.sh", text, name)



# A small suite: passes, a failure, a module that does not import, a skip,
# module and class fixtures, a module that prints, and a package below.
SUITE = {
    "test_alpha.py": """
        import unittest
        SEEN = []
        def setUpModule():
            SEEN.append("module")
        class A(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                SEEN.append("class")
            def test_one(self):
                self.assertEqual(SEEN, ["module", "class"])
            def test_two(self):
                print("printed by a test")
            @unittest.skip("not today")
            def test_skipped(self):
                pass
        """,
    "test_beta.py": """
        import unittest
        class B(unittest.TestCase):
            def test_fails(self):
                self.assertEqual(1, 2)
            def test_passes(self):
                pass
        """,
    "test_broken.py": "import no_such_module_anywhere\n",
    "test_gamma.py": """
        import os, unittest
        class G(unittest.TestCase):
            def test_cwd_first_on_path(self):
                import sys
                self.assertIn(os.getcwd(), sys.path)
        """,
    "pkg/__init__.py": "",
    "pkg/test_delta.py": """
        import unittest
        class D(unittest.TestCase):
            def test_in_a_package(self):
                pass
        """,
}


class GitQuiet(unittest.TestCase):
    """ticket 5473 (2026-12-23): a detached `git maintenance run --auto` held .git/objects/maintenance.lock while a
    test copied the repository with shutil.copytree, and a merge-line group went red."""

    def setUp(self):
        sys.path.insert(0, HERE)
        self.addCleanup(sys.path.remove, HERE)
        import run_suite
        self.rs = run_suite

    def test_the_switch_is_added_after_a_tests_own_entries(self):
        env = self.rs.git_quiet({"PATH": "/bin"})
        self.assertEqual((env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"], env["GIT_CONFIG_KEY_1"], env["GIT_CONFIG_VALUE_1"]),
                         ("2", "maintenance.auto", "false", "gc.auto", "0"))
        own = self.rs.git_quiet({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.postBuffer", "GIT_CONFIG_VALUE_0": "1"})
        self.assertEqual((own["GIT_CONFIG_COUNT"], own["GIT_CONFIG_KEY_0"], own["GIT_CONFIG_KEY_1"], own["GIT_CONFIG_KEY_2"]),
                         ("3", "http.postBuffer", "maintenance.auto", "gc.auto"))
        self.assertEqual(self.rs.git_quiet({"GIT_CONFIG_COUNT": "x"})["GIT_CONFIG_COUNT"], "2")

    def test_git_in_a_test_sees_it_whatever_config_files_the_test_chooses(self):
        root = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ["rm", "-rf", root])
        os.makedirs(os.path.join(root, "suite"))
        with open(os.path.join(root, "suite", "test_git_seen.py"), "w") as handle:
            handle.write(textwrap.dedent("""
                import os, subprocess, unittest
                class G(unittest.TestCase):
                    def test_it(self):
                        env = {**os.environ, "HOME": "/nonexistent", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
                        got = [subprocess.run(["git", "config", "--get", key], env=env, capture_output=True, text=True).stdout.strip()
                               for key in ("maintenance.auto", "gc.auto")]
                        self.assertEqual(got, ["false", "0"])
            """))
        done = subprocess.run([sys.executable, RUNNER, "suite"], cwd=root, capture_output=True, text=True, timeout=120,
                              env={**os.environ, "SUITE_WORKERS": "1"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


class ParallelRunner(unittest.TestCase):
    def make(self, files: dict) -> str:
        root = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ["rm", "-rf", root])
        for name, body in files.items():
            path = os.path.join(root, "suite", name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                handle.write(textwrap.dedent(body))
        return root

    def run_runner(self, root: str, workers: int) -> subprocess.CompletedProcess:
        env = {**os.environ, "SUITE_WORKERS": str(workers)}
        env.pop("GITHUB_STEP_SUMMARY", None)
        return subprocess.run([sys.executable, "-X", "faulthandler", RUNNER, "suite"], cwd=root, capture_output=True,
                              text=True, env=env, timeout=120)

    def ids(self, text: str) -> list:
        return sorted(line.split(" ... ")[0] for line in text.splitlines() if " ... " in line)

    def test_the_same_tests_and_results_as_unittest_discover(self):
        root = self.make(SUITE)
        plain = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "suite", "-v"], cwd=root,
                               capture_output=True, text=True, timeout=120)
        for workers in (1, 3):
            done = self.run_runner(root, workers)
            self.assertEqual(done.returncode, plain.returncode, done.stdout + done.stderr)
            self.assertEqual(done.returncode, 1)
            self.assertEqual(self.ids(done.stdout), self.ids(plain.stderr))
            self.assertEqual(len(self.ids(done.stdout)), 8)
            self.assertIn(f"8 tests in 5 modules in suite, over {self.module().workers_wanted({'SUITE_WORKERS': str(workers)})} worker(s) (", done.stdout)
            self.assertRegex(done.stdout, r"(?m)^Ran 8 tests in [0-9.]+s$")
            self.assertRegex(done.stdout, r"(?m)^FAILED \(failures=1, errors=1, skipped=1\)$")
            self.assertRegex(plain.stderr, r"(?m)^FAILED \(failures=1, errors=1, skipped=1\)$")
            # The failure as unittest prints it, which the CI doctor reads.
            self.assertRegex(done.stdout, r"(?m)^FAIL: test_fails \(test_beta\.B\.test_fails\)$")
            self.assertIn("AssertionError: 1 != 2", done.stdout)
            self.assertRegex(done.stdout, r"(?m)^ERROR: test_broken \(unittest\.loader\._FailedTest\.test_broken\)$")
            self.assertIn("no_such_module_anywhere", done.stdout)
            self.assertIn("printed by a test", done.stdout)
            self.assertIn("Slowest modules in suite", done.stdout)

    def test_suite_only_runs_the_named_modules_and_still_shows_one_that_did_not_load(self):
        """The short copy (tests/copy_select.py, 2026-12-23): SUITE_ONLY names the modules to run."""
        root = self.make(SUITE)
        only = os.path.join(root, "only.txt")
        with open(only, "w") as handle:
            handle.write("# chosen\ntest_beta.py\n")
        env = {**os.environ, "SUITE_WORKERS": "2", "SUITE_ONLY": only}
        env.pop("GITHUB_STEP_SUMMARY", None)
        done = subprocess.run([sys.executable, "-X", "faulthandler", RUNNER, "suite"], cwd=root, capture_output=True, text=True, env=env, timeout=120)
        self.assertIn("only 2 of 5 modules, as SUITE_ONLY names them.", done.stdout)
        ran = {i.split(" (")[1].split(".")[0] for i in self.ids(done.stdout) if " (" in i}
        self.assertEqual(ran, {"test_beta", "unittest"}, done.stdout)
        self.assertEqual(done.returncode, 1, "test_beta has a failure, and the module that did not load is an error")

    def test_all_passing_is_ok_and_exit_0(self):
        files = {k: v for k, v in SUITE.items() if k not in ("test_beta.py", "test_broken.py")}
        done = self.run_runner(self.make(files), 2)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"(?m)^OK \(skipped=1\)$")

    def test_a_module_that_leaves_temp_files_behind_is_an_error_and_they_go(self):
        # 2026-12-16: test runs had left about 17,800 folders in the workstation's /tmp.
        files = {"test_tidy.py": """
            import os, tempfile, unittest
            MADE = tempfile.mkdtemp(prefix="import-")
            class T(unittest.TestCase):
                def test_what_the_import_made_is_still_there(self):
                    self.assertTrue(os.path.isdir(MADE))
                def test_cleans_up(self):
                    with tempfile.TemporaryDirectory() as d:
                        open(os.path.join(d, "x"), "w").close()
            """,
                 "test_leaky.py": """
            import os, subprocess, tempfile, unittest
            class L(unittest.TestCase):
                def test_leaves_a_folder(self):
                    open(os.path.join(tempfile.mkdtemp(prefix="leaky-"), "calls"), "w").close()
                def test_a_child_process_leaves_one_too(self):
                    subprocess.run(["mktemp", "-d", "-t", "child-XXXXXX"], check=True, capture_output=True)
                def test_passes_itself(self):
                    self.assertTrue(os.environ["TMPDIR"].startswith(tempfile.gettempdir()))
            """}
        root = self.make(files)
        here = set(os.listdir(tempfile.gettempdir()))
        done = self.run_runner(root, 2)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"(?m)^ERROR: test_leaky \(temp files left behind\)$")
        self.assertRegex(done.stdout, r"The module left 2 entries in its temp dir when it ended: child-\w+, leaky-\w+\.")
        self.assertNotIn("test_tidy (temp files", done.stdout)
        self.assertRegex(done.stdout, r"(?m)^FAILED \(errors=1\)$", "each test passed; the module's leftovers are its one error")
        left = {n for n in set(os.listdir(tempfile.gettempdir())) - here if n.startswith(("suite-", "m-", "import-", "leaky-", "child-"))}
        self.assertEqual(left, set(), "the runner removes each module's temp dir, leftovers and all")

    def test_no_tests_is_exit_5(self):
        done = self.run_runner(self.make({"test_none.py": "x = 1\n"}), 2)
        self.assertEqual(done.returncode, 5, done.stdout + done.stderr)
        self.assertIn("NO TESTS RAN", done.stdout)

    def test_a_crash_is_139_and_the_other_modules_still_run(self):
        files = {f"test_m{i}.py": f"""
            import unittest
            class M(unittest.TestCase):
                def test_{i}(self):
                    pass
            """ for i in range(6)}
        files["test_crash.py"] = """
            import ctypes, unittest
            class C(unittest.TestCase):
                def test_a(self): pass
                def test_b(self): pass
                def test_c(self):
                    ctypes.string_at(0)
            """
        done = self.run_runner(self.make(files), 2)
        self.assertEqual(done.returncode, 139, done.stdout + done.stderr)
        self.assertIn("test_crash: its worker ended with exit 139 (a segmentation fault", done.stdout)
        self.assertIn("Fatal Python error: Segmentation fault", done.stderr)
        for i in range(6):
            self.assertIn(f"test_{i} (test_m{i}.M.test_{i}) ... ok", done.stdout)
        self.assertRegex(done.stdout, r"(?m)^Ran 6 tests in ")

    def test_lead_tests_do_not_see_tests_on_their_path(self):
        """lead/tests runs with the working directory first on sys.path, as
        `python3 -m unittest` puts it, never this script's own directory."""
        root = self.make({"test_path.py": f"""
            import sys, unittest
            class P(unittest.TestCase):
                def test_not_here(self):
                    self.assertNotIn({HERE!r}, sys.path)
            """})
        done = self.run_runner(root, 1)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def run_with_env(self, root: str, workers: int, **env) -> subprocess.CompletedProcess:
        # The limits a job set for its own suite (ci.yml) are not this small suite's.
        mine = {k: v for k, v in os.environ.items() if k not in ("SUITE_SHARE", "AGENTS_TEST_MODULE_TIMEOUT", "AGENTS_TEST_SUITE_TIMEOUT")}
        environ = {**mine, "SUITE_WORKERS": str(workers), **env}
        environ.pop("GITHUB_STEP_SUMMARY", None)
        return subprocess.run([sys.executable, "-X", "faulthandler", RUNNER, "suite"], cwd=root, capture_output=True,
                              text=True, env=environ, timeout=120)

    def quick(self, count: int) -> dict:
        return {f"test_q{i}.py": f"""
            import unittest
            class Q(unittest.TestCase):
                def test_{i}(self):
                    pass
            """ for i in range(count)}

    def test_a_module_past_its_time_is_stopped_named_and_the_rest_run(self):
        """2026-12-11: a module that never ended held the job until its limit
        cancelled it, with nothing in the log to say which."""
        files = self.quick(4)
        files["test_stuck.py"] = """
            import subprocess, sys, time, unittest
            class S(unittest.TestCase):
                def test_waits_forever(self):
                    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
                    time.sleep(600)
            """
        began = time.monotonic()
        done = self.run_with_env(self.make(files), 2, AGENTS_TEST_MODULE_TIMEOUT="3")
        self.assertLess(time.monotonic() - began, 60)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("::error::test_stuck: none of its tests finished for 3s", done.stdout)
        self.assertRegex(done.stdout, r"(?m)^ERROR: test_stuck: none of its tests finished for 3s \(\d+s in all\), and was stopped\.$")
        self.assertIn("test_waits_forever", done.stderr)   # the stacks, from faulthandler
        for i in range(4):
            self.assertIn(f"test_{i} (test_q{i}.Q.test_{i}) ... ok", done.stdout)
        self.assertRegex(done.stdout, r"(?m)^FAILED \(errors=1\)$")

    def test_a_slow_healthy_suite_is_never_cut_by_its_clock(self):
        """2026-12-24: the suite's limit was its whole time, and cut healthy suites on crowded runners. Six modules of
        2 s each, one worker, an 8 s window: 12 s in all, never 8 s without a finished test (6 s of slack, so a crowded
        runner that is slow to start a module does not fail it by chance)."""
        files = {f"test_slow{i}.py": f"""
            import time, unittest
            class W(unittest.TestCase):
                def test_{i}(self):
                    time.sleep(2)
            """ for i in range(6)}
        done = self.run_with_env(self.make(files), 1, AGENTS_TEST_SUITE_TIMEOUT="8", AGENTS_TEST_MODULE_TIMEOUT="60")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"(?m)^Ran 6 tests in ")

    def test_a_module_that_keeps_finishing_tests_runs_past_the_window(self):
        """Progress is a finished test: a module of seven 1.5 s tests (10.5 s) runs past an 8 s window, module and suite alike."""
        tests = "".join(f"    def test_{i}(self):\n        time.sleep(1.5)\n" for i in range(7))
        files = {"test_long.py": "import time, unittest\nclass L(unittest.TestCase):\n" + tests}
        done = self.run_with_env(self.make(files), 1, AGENTS_TEST_SUITE_TIMEOUT="8", AGENTS_TEST_MODULE_TIMEOUT="8")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"(?m)^Ran 7 tests in ")

    def test_a_stuck_suite_is_stopped_and_lists_what_never_ran(self):
        files = {f"test_q{i}.py": f"""
            import unittest
            class Q(unittest.TestCase):
                def test_{i}(self):
                    pass
            """ for i in range(3)}
        files["test_aaa_stuck.py"] = """
            import time, unittest
            SUITE_RUN_FIRST = True
            class S(unittest.TestCase):
                def test_waits(self):
                    time.sleep(600)
            """
        began = time.monotonic()
        done = self.run_with_env(self.make(files), 1, AGENTS_TEST_SUITE_TIMEOUT="3", AGENTS_TEST_MODULE_TIMEOUT="60")
        self.assertLess(time.monotonic() - began, 60)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("no test finished anywhere in the suite for 3s while it ran", done.stdout)
        self.assertRegex(done.stdout, r"(?m)^ERROR: \d module\(s\) never ran \(no test finished anywhere in the suite for 3s first\): test_q")

    def test_a_worker_that_dies_is_named_and_the_rest_run(self):
        files = self.quick(4)
        files["test_dies.py"] = """
            import os, unittest
            class D(unittest.TestCase):
                def test_exits(self):
                    os._exit(3)
            """
        done = self.run_with_env(self.make(files), 2)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"(?m)^ERROR: test_dies: its worker ended with exit 3 after \d+s, before the module finished\.$")
        self.assertRegex(done.stdout, r"(?m)^Ran 4 tests in ")

    def test_a_thread_a_test_left_running_does_not_hold_the_suite(self):
        files = self.quick(2)
        files["test_leaks.py"] = """
            import threading, time, unittest
            class L(unittest.TestCase):
                def test_leaves_a_thread(self):
                    threading.Thread(target=time.sleep, args=(600,)).start()
            """
        began = time.monotonic()
        done = self.run_with_env(self.make(files), 2)
        self.assertLess(time.monotonic() - began, 25)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertRegex(done.stdout, r"(?m)^OK$")

    def test_a_module_can_ask_to_start_first(self):
        files = self.quick(3)
        files["test_zlong.py"] = """
            import unittest
            SUITE_RUN_FIRST = True
            class Z(unittest.TestCase):
                def test_z(self):
                    pass
            """
        done = self.run_with_env(self.make(files), 1)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = [line for line in done.stdout.splitlines() if " ... ok" in line]
        self.assertTrue(lines[0].startswith("test_z (test_zlong.Z.test_z)"), lines)

    def module(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("run_suite_under_test", RUNNER)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_the_order_and_the_worker_count(self):
        module = self.module()
        self.assertEqual(module.order([["b", 2, False], ["a", 9, False], ["c", 2, False], ["z", 1, True]]), ["z", "a", "b", "c"])
        self.assertEqual(module.workers_wanted({"SUITE_WORKERS": "3"}, memory=lambda: 8192), 3)
        many, none = (lambda: 16), (lambda: None)
        # Memory: two under 3 GiB (a business's lane runner has 2.5), four from 4 GiB, one on a tiny one.
        self.assertEqual(module.workers_wanted({}, memory=lambda: 2560, quota=none, cpus=many), 2)
        self.assertEqual(module.workers_wanted({}, memory=lambda: 4096, quota=none, cpus=many), 4)
        self.assertEqual(module.workers_wanted({}, memory=lambda: 8192, quota=none, cpus=many), 4)
        self.assertEqual(module.workers_wanted({}, memory=lambda: 1024, quota=none, cpus=many), 1)
        # CPU: the cgroup's quota and the CPUs this process may use.
        self.assertEqual(module.workers_wanted({}, memory=none, quota=lambda: 2, cpus=many), 2)
        self.assertEqual(module.workers_wanted({}, memory=none, quota=none, cpus=lambda: 3), 3)
        self.assertEqual(module.workers_wanted({}, memory=none, quota=none, cpus=lambda: 1), 1)
        self.assertEqual(module.crash_code(-11), 139)

    def test_the_limits_are_the_business_s_and_scale_on_a_small_runner(self):
        """2026-12-11: another business's 2-CPU runners on a busy node took
        400 s for a module that takes 99 s here; the 600 s and 1200 s limits
        cut the suite. A small runner gets more time, and a business can set
        its own (ci.yml's AGENTS_TEST_* from its repository variables)."""
        module = self.module()
        four, two, one = (lambda: 4), (lambda: 2), (lambda: 1)
        self.assertEqual(module.limits({}, cpus=lambda: 16), (600, 1200))
        self.assertEqual(module.limits({}, cpus=four), (600, 1200))
        self.assertEqual(module.limits({}, cpus=two), (1200, 2400))
        self.assertEqual(module.limits({}, cpus=one), (2400, 4800))
        self.assertEqual(module.limits({}, cpus=lambda: 3), (800, 1600))
        # Many CPUs, memory for one worker (the sandbox's 1.5 GiB runner, 2026-12-17): the modules run one by one, so
        # the suite gets four times four workers' time; one module's is the same.
        many = lambda: 32
        self.assertEqual(module.limits({}, cpus=many, workers=4), (600, 1200))
        self.assertEqual(module.limits({}, cpus=many, workers=2), (600, 2400))
        self.assertEqual(module.limits({}, cpus=many, workers=1), (600, 4800))
        self.assertEqual(module.limits({}, cpus=two, workers=1), (1200, 4800))
        self.assertEqual(module.limits({}, cpus=many, workers=9), (600, 1200))
        self.assertEqual(module.limits({"AGENTS_TEST_SUITE_TIMEOUT": "900"}, cpus=many, workers=1), (600, 900))
        # Set (ci.yml passes an unset variable as empty): as set, never scaled.
        mine = {"AGENTS_TEST_MODULE_TIMEOUT": "900", "AGENTS_TEST_SUITE_TIMEOUT": "3000"}
        self.assertEqual(module.limits(mine, cpus=two), (900, 3000))
        self.assertEqual(module.limits({"AGENTS_TEST_MODULE_TIMEOUT": "", "AGENTS_TEST_SUITE_TIMEOUT": " "}, cpus=two), (1200, 2400))
        self.assertEqual(module.limits({"AGENTS_TEST_SUITE_TIMEOUT": "0"}, cpus=four), (600, 0))
        self.assertEqual(module.limits({"AGENTS_TEST_MODULE_TIMEOUT": "ten"}, cpus=four), (600, 1200))
        # The copy job's two suites share one job's time.
        self.assertEqual(module.limits({"SUITE_SHARE": "0.7"}, cpus=four), (600, 840))
        self.assertEqual(module.limits({"SUITE_SHARE": "0.4", **mine}, cpus=two), (900, 1200))
        # The CPUs: the affinity, and cpu.max's quota where there is one.
        self.assertEqual(module.runner_cpus(quota=lambda: 2, cpus=lambda: 16), 2)
        self.assertEqual(module.runner_cpus(quota=lambda: None, cpus=lambda: 3), 3)

    def test_the_job_s_limit_is_past_the_longest_a_suite_may_take(self):
        """The suite's own limit ends a slow run with the modules it never ran named; the job's only cancels."""
        module = self.module()
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml")) as handle:
            text = handle.read()
        (minutes,) = set(re.findall(r"AGENTS_TEST_JOB_MINUTES \|\| '(\d+)'", text))
        longest = sum(module.limits({"SUITE_SHARE": share}, cpus=lambda: 1, workers=1)[1]
                      for share in re.findall(r"SUITE_SHARE=(\S+) bash", text))
        self.assertGreaterEqual(int(minutes) * 60, longest + 600)

    def test_a_run_s_limit_follows_the_workers_it_has(self):
        cpus = self.module().runner_cpus()
        for workers in (1, 4):
            directory = self.make({"test_one.py": "import unittest\nclass T(unittest.TestCase):\n    def test(self): pass\n"})
            done = self.run_with_env(directory, workers)
            # Fewer than asked for where the memory holds fewer (a lab runner's 3.5 GiB: three).
            took = int(re.search(r"over (\d+) worker\(s\)", done.stdout)[1])
            self.assertLessEqual(took, workers)
            self.assertIn(f"the suite when no test finished anywhere for {1200 * 4 // min(took, cpus, 4)}s)", done.stdout)

    def test_ci_passes_the_business_s_limits(self):
        with open(os.path.join(ROOT, ".github", "workflows", "ci.yml")) as handle:
            text = handle.read()
        for name in ("AGENTS_TEST_MODULE_TIMEOUT", "AGENTS_TEST_SUITE_TIMEOUT"):
            self.assertEqual(text.count(f"      {name}: ${{{{ vars.{name} }}}}\n"), 2, name)
        self.assertEqual(text.count("    timeout-minutes: ${{ fromJSON(vars.AGENTS_TEST_JOB_MINUTES || '100') }}\n"), 2)
        self.assertIn("SUITE_SHARE=0.7 bash tests/run_suite.sh tests\n", text)
        self.assertIn("SUITE_SHARE=0.4 bash tests/run_suite.sh lead/tests\n", text)
        self.assertNotRegex(text, r"(?<!_)SUITE_TIMEOUT[=:]")

    def test_workers_asked_for_stay_within_the_memory(self):
        # 2026-12-24: ghosts ran the suite with one worker a CPU (20 and 24) on 6.3 GiB, and the kernel ended workers.
        module = self.module()
        self.assertEqual(module.workers_wanted({"SUITE_WORKERS": "24"}, memory=lambda: 6438), 7)
        self.assertEqual(module.workers_wanted({"SUITE_WORKERS": "4"}, memory=lambda: 6438), 4)
        self.assertEqual(module.workers_wanted({"SUITE_WORKERS": "4"}, memory=lambda: 1024), 1)
        self.assertEqual(module.workers_wanted({"SUITE_WORKERS": "24"}, memory=lambda: None), 24)

    def test_the_kernels_count_of_memory_kills(self):
        module = self.module()
        events = "low 0\nhigh 0\nmax 12\noom 3\noom_kill 2\noom_group_kill 0\n"
        self.assertEqual(module.memory_kills({"/sys/fs/cgroup/memory.events": events, "/proc/vmstat": "oom_kill 9\n"}.get), 2)
        self.assertEqual(module.memory_kills({"/proc/vmstat": "nr_free_pages 5\noom_kill 9\n"}.get), 9)
        self.assertIsNone(module.memory_kills({}.get))

    def test_a_worker_killed_for_memory_is_said_in_words_the_guards_check_reads(self):
        root = self.make({"test_big.py": """
            import os, signal, unittest
            class Big(unittest.TestCase):
                def test_big(self):
                    os.kill(os.getpid(), signal.SIGKILL)
            """})
        driver = ("import importlib.util, sys\n"
                  "spec = importlib.util.spec_from_file_location('run_suite_under_test', sys.argv[1])\n"
                  "module = importlib.util.module_from_spec(spec)\n"
                  "spec.loader.exec_module(module)\n"
                  "counts = iter([int(n) for n in sys.argv[2:]])\n"
                  "module.memory_kills = lambda *_: next(counts)\n"
                  "sys.exit(module.run('suite', 1))\n")
        import guards_check
        for kills, said in (("0 1", {"test_big"}), ("4 4", set())):    # the kernel's count rose; or it did not, so not for memory
            done = subprocess.run([sys.executable, "-c", driver, RUNNER, *kills.split()], cwd=root, capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn("test_big: its worker ended with exit 137", done.stdout)
            self.assertEqual(guards_check.out_of_memory(done.stdout), said, done.stdout)

    def test_the_cgroup_is_read_as_the_kernel_writes_it(self):
        module = self.module()
        files = {"/sys/fs/cgroup/cpu.max": "20000 100000", "/sys/fs/cgroup/memory.max": str(2560 << 20),
                 "/proc/meminfo": "MemTotal:       32000000 kB\n", "/sys/fs/cgroup/cpu.weight": "8"}
        read = files.get
        self.assertEqual(module.cpu_quota(read), 1)
        self.assertEqual(module.memory_mib(read), 2560)
        self.assertEqual(module.cpu_booked(read), 0.18)    # a 200m request
        self.assertIsNone(module.cpu_quota({"/sys/fs/cgroup/cpu.max": "max 100000"}.get))
        self.assertEqual(module.cpu_quota({"/sys/fs/cgroup/cpu.max": "250000 100000"}.get), 3)
        self.assertEqual(module.memory_mib({"/sys/fs/cgroup/memory.max": "max", "/proc/meminfo": "MemTotal: 4194304 kB"}.get), 4096)
        self.assertIsNone(module.cpu_booked({"/sys/fs/cgroup/cpu.weight": "100"}.get))
        self.assertEqual(module.cpu_booked({"/sys/fs/cgroup/cpu.weight": "79"}.get), 2.0)    # a 2-CPU request

if __name__ == "__main__":
    unittest.main()
