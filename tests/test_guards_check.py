"""tests/guards_check.py: the guards over all files for a ghost's change before the gate, never a new stop (2026-12-24)."""
import contextlib
import io
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import guards_check  # noqa: E402

ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "HOME": "/nonexistent",
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
GUARD = "import pathlib, unittest\nclass G(unittest.TestCase):\n    def test_all_files(self):\n        files = list(pathlib.Path('.').glob('*.txt'))\n{body}"


class Check(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name) / "repo"
        (self.root / "tests").mkdir(parents=True)
        shutil.copy(HERE / "run_suite.py", self.root / "tests" / "run_suite.py")
        self.write("tests/test_guard_ok.py", GUARD.format(body="        self.assertTrue(True)\n"))
        self.write("tests/test_near.py", "import unittest\nclass N(unittest.TestCase):\n    def test_n(self):\n        self.fail('not a guard: never run here')\n")
        self.write("state.txt", "good\n")
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def write(self, path, text):
        (self.root / path).write_text(text)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], env=ENV, capture_output=True, text=True, check=True).stdout.strip()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "change")

    def check(self, limit=120.0):
        with contextlib.redirect_stdout(io.StringIO()) as said:
            code = guards_check.main([], root=self.root, limit=limit)
        return code, said.getvalue()

    def test_green_guards_pass_and_a_test_that_is_no_guard_is_not_run(self):
        code, said = self.check()
        self.assertEqual(code, 0, said)
        self.assertIn("the guards are green (1 module(s))", said)

    def test_a_guard_the_change_breaks_goes_back_with_its_message(self):
        self.write("tests/test_guard_state.py", GUARD.format(body="        self.assertEqual(open('state.txt').read(), 'good\\n', 'name it in CALLERS')\n"))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "the guard, green")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.write("state.txt", "bad\n")
        self.commit()
        code, said = self.check()
        self.assertEqual(code, 1, said)
        self.assertIn("name it in CALLERS", said)
        self.assertIn("red on this change and green on its base", said)
        self.assertIn("test_guard_state", said)

    def test_a_guard_red_on_the_default_branch_too_is_no_stop(self):
        self.write("tests/test_guard_red.py", GUARD.format(body="        self.fail('red on main already')\n"))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "main is red")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.write("other.txt", "the change\n")
        self.commit()
        code, said = self.check()
        self.assertEqual(code, 0, said)
        self.assertIn("red on the default branch too, so not the change's (CI decides): test_guard_red", said)

    def test_guards_that_do_not_finish_on_a_crowded_machine_are_no_stop(self):
        self.write("tests/test_guard_slow.py", GUARD.format(body="        import time\n        time.sleep(30)\n"))
        self.commit()
        code, said = self.check(limit=3)
        self.assertEqual(code, 0, said)
        self.assertIn("did not finish within 3s on this machine: not held against the change, CI decides", said)

    def test_a_guard_whose_children_hold_the_pipe_is_still_stopped_in_time(self):
        """2026-12-25, control#6254, #6313, #6357: only the runner was killed past the limit, its workers kept the output's
        pipe open, and the check waited past the tests job's 15 minutes. Now the runner's whole group is stopped."""
        import time
        self.write("tests/test_guard_holds.py", GUARD.format(body="        import subprocess, sys, time\n"
                                                                   "        subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
                                                                   "        time.sleep(120)\n"))
        self.commit()
        began = time.monotonic()
        code, said = self.check(limit=3)
        self.assertLess(time.monotonic() - began, 60, said)
        self.assertEqual(code, 0, said)
        self.assertIn("did not finish within 3s on this machine", said)

    def test_a_guard_needs_every_one_of_its_packages(self):
        from unittest import mock
        with mock.patch.object(guards_check, "missing", lambda package: package == "jsonschema"):
            self.assertIn("needs jsonschema", guards_check.left_out()["test_desk"])
        with mock.patch.object(guards_check, "missing", lambda package: False):
            self.assertNotIn("test_desk", guards_check.left_out())

    def test_a_guard_whose_worker_was_killed_for_memory_is_no_stop(self):
        # control#5823, 2026-12-24: test_label_names' worker was killed on a full machine, and read as the change's red.
        self.write("tests/test_guard_two.py", GUARD.format(body="        pass\n"))
        self.commit()
        killed = ("ERROR: test_guard_two: its worker ended with exit 137 (killed: this machine ran out of memory; run fewer things beside "
                  "it, or fewer workers with SUITE_WORKERS) after 286s, before the module finished.\n")
        from unittest import mock
        with mock.patch.object(guards_check, "run", lambda root, modules, limit: (1, killed)):
            code, said = self.check()
        self.assertEqual(code, 0, said)
        self.assertIn("ran out of memory while these ran: test_guard_two. Not held against the change", said)
        with mock.patch.object(guards_check, "run", lambda root, modules, limit: (1, killed.replace(" (killed: this machine ran out of memory;", " (")) if root == self.root else (0, "")):
            code, said = self.check()
        self.assertEqual(code, 1, "a worker that ended for another reason still counts")

    def test_the_guards_are_copy_selects_and_the_left_out_ones_are_named(self):
        real = HERE.parent
        modules = guards_check.guards(real)
        self.assertEqual(set(modules), set(guards_check.copy_select.guard_modules(real)) - set(guards_check.left_out()))
        for name in (*guards_check.LEFT_OUT, *guards_check.NEEDS):
            self.assertTrue((HERE / f"{name}.py").exists(), name)
        from unittest import mock
        with mock.patch.object(guards_check, "missing", lambda package: False):
            self.assertIn("test_batched_reads", guards_check.guards(real), "it tripped 4 of the 25: where its package is, it runs")
        with mock.patch.object(guards_check, "missing", lambda package: package == "cryptography"):
            self.assertNotIn("test_batched_reads", guards_check.guards(real))
            self.assertIn("needs cryptography", guards_check.left_out()["test_batched_reads"])


if __name__ == "__main__":
    unittest.main()
