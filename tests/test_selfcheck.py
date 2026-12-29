"""The writer checks itself before it hands in (agentlib/selfcheck.py;
scripts/work.py `tests_on_base`; agentlib/continuation.py `fix_once`).

Yield audit, week to 2026-12-14: 117 of 460 rejections were tests that
could not fail (64 from the gate, 53 from the stand-in check). Behind
`limits.selfcheck_percent`, the run step reverts the change's code files to
the base on a fresh clone, keeps its tests and runs the test command; when
they still pass, the session goes on once.

No CLI and no network: a stand-in for the CLI call, and real git and bash."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
import work
from agentlib import config, continuation as C, selfcheck


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}).stdout.strip()


def write(root, path, text):
    os.makedirs(os.path.dirname(os.path.join(root, path)) or root, exist_ok=True)
    with open(os.path.join(root, path), "w") as handle:
        handle.write(text)


TEST_COMMAND = "python3 -m unittest discover -s tests -q"
TIGHT = "from calc import add\nimport unittest\n\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertEqual(add(2, 2), 4)\n"
LOOSE = "from calc import add\nimport unittest\n\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertTrue(callable(add))\n"


class Arm(unittest.TestCase):
    def test_none_all_and_a_stable_share(self):
        self.assertFalse(selfcheck.on(0, "app", 7))
        self.assertTrue(selfcheck.on(100, "app", 7))
        picks = [selfcheck.on(50, "app", n) for n in range(1, 401)]
        self.assertTrue(150 < sum(picks) < 250, sum(picks))
        self.assertEqual(picks, [selfcheck.on(50, "App", n) for n in range(1, 401)], "the same ticket, the same arm, every round")
        self.assertFalse(selfcheck.on("x", "app", 7))

    def test_off_by_default_and_bounded(self):
        self.assertEqual(config.LIMIT_DEFAULTS["selfcheck_percent"], 0)
        self.assertEqual(config.LIMIT_RANGES["selfcheck_percent"], (0, 100))

    def test_split_and_the_prompt(self):
        self.assertEqual(selfcheck.split(["src/calc.py", "tests/test_calc.py", "docs/x.md"]),
                         (["tests/test_calc.py"], ["src/calc.py", "docs/x.md"]))
        words = selfcheck.playbook()
        for reason in ("report matches the diff", "tests fail without your change", "render", "Done-when"):
            self.assertIn(reason, words)


class OnTheBase(unittest.TestCase):
    """A Python project: `add` is broken on the base, and the change fixes it."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.area = os.path.join(self.dir.name, "area")
        self.repo = os.path.join(self.area, "repo")
        os.makedirs(self.repo)
        git("init", "-q", "-b", "main", cwd=self.repo)
        write(self.repo, "calc.py", "def add(a, b):\n    return a - b\n")
        write(self.repo, "tests/__init__.py", "")
        write(self.repo, "tests/test_other.py", "import unittest\n\nclass O(unittest.TestCase):\n    def test(self):\n        pass\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "base", cwd=self.repo)
        self.base = git("rev-parse", "HEAD", cwd=self.repo)
        with open(os.path.join(self.area, work.TEST_FILE), "w") as handle:
            json.dump({"command": TEST_COMMAND, "minutes": 2, "checks": []}, handle)
        for patcher in (mock.patch.object(work, "temp", lambda *parts: os.path.join(self.dir.name, "tmp", *parts)),
                        mock.patch.dict(os.environ, {"BASE_SHA": self.base}),
                        mock.patch.object(work.runtime, "summary", lambda *_a: None)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def change(self, test_text, fix=True, extra=None):
        if fix:
            write(self.repo, "calc.py", "def add(a, b):\n    return a + b\n")
        write(self.repo, "tests/test_calc.py", test_text)
        for path, text in (extra or {}).items():
            write(self.repo, path, text)
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", "change", cwd=self.repo)

    def check(self, deadline=None):
        with mock.patch("builtins.print"):
            return work.tests_on_base(self.repo, self.area, deadline or time.time() + 3600)

    def test_a_test_that_passes_without_the_fix_is_found(self):
        self.change(LOOSE)
        found = self.check()
        self.assertEqual((found["command"], found["reverted"]), (TEST_COMMAND, ["calc.py"]))
        self.assertIn("OK", found["output"])
        text = selfcheck.message(found)
        for words in ("files put back: calc.py", "it passed", "make a test fail without your change"):
            self.assertIn(words, text)

    def test_a_test_that_fails_without_the_fix_is_fine(self):
        self.change(TIGHT)
        self.assertIsNone(self.check())

    def test_a_file_the_change_added_is_taken_away(self):
        self.change("from helper import double\nimport unittest\n\nclass T(unittest.TestCase):\n    def test(self):\n        self.assertEqual(double(2), 4)\n",
                    fix=False, extra={"helper.py": "def double(x):\n    return 2 * x\n"})
        self.assertIsNone(self.check(), "without helper.py the test cannot even import: it fails, as it should")

    def test_only_tests_or_only_code_or_no_command_is_not_checked(self):
        self.change(LOOSE, fix=False)
        self.assertIsNone(self.check(), "only tests changed: nothing to put back")
        write(self.repo, "calc.py", "def add(a, b):\n    return a + b\n")
        git("commit", "-qam", "code only", cwd=self.repo)
        with mock.patch.dict(os.environ, {"BASE_SHA": git("rev-parse", "HEAD~1", cwd=self.repo)}):
            self.assertIsNone(self.check(), "only code changed: no test of it")
        os.remove(os.path.join(self.area, work.TEST_FILE))
        self.assertIsNone(self.check())

    def test_no_time_left_is_not_checked(self):
        self.change(LOOSE)
        self.assertIsNone(self.check(deadline=time.time() + C.MIN_SECONDS_LEFT + 30))

    def test_the_writers_checkout_is_left_as_it_was(self):
        self.change(LOOSE)
        head = git("rev-parse", "HEAD", cwd=self.repo)
        self.check()
        self.assertEqual((git("rev-parse", "HEAD", cwd=self.repo), git("status", "--porcelain", cwd=self.repo)), (head, ""))
        with open(os.path.join(self.repo, "calc.py")) as handle:
            self.assertIn("a + b", handle.read())


class Session(unittest.TestCase):
    """session_writer runs it after the contract's checks, only in the arm."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name, value in (("restore_session", lambda inputs, home, checkout, harness, importer: ("", "first_round")),
                            ("save_session", lambda inputs, home, checkout, session_id, token, harness, exporter: "yes"),
                            ("contract_precheck", lambda checkout, out_dir, deadline, **_: None)):
            patcher = mock.patch.object(work, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_writer(self, base_check):
        texts = []

        def call(text, resume="", timeout_s=None):
            texts.append((text, resume))
            return {"ok": True, "turns": 2, "session_id": f"id{len(texts)}", "subtype": "success"}
        keep = (C.Todos(), self.dir.name, time.time() + 3600, lambda: False) + ((base_check,) if base_check is not None else ())
        result, _writer = work.session_writer({"round": 1}, "claude", call, "prompt", "/checkout", "t", keep=keep)
        return texts, result["continuation"]

    def test_tests_that_pass_on_the_base_go_back_once(self):
        found = {"command": TEST_COMMAND, "output": "OK\n", "reverted": ["calc.py"]}
        texts, record = self.run_writer(lambda: found)
        self.assertEqual([resume for _t, resume in texts], ["", "id1"])
        self.assertIn("they do not test the change", texts[1][0])
        self.assertEqual((record["selfcheck"], record["selfcheck_turns"]), ("resumed", 2))

    def test_tests_that_fail_on_the_base_end_the_run(self):
        texts, record = self.run_writer(lambda: None)
        self.assertEqual(len(texts), 1)
        self.assertEqual(record["selfcheck"], "tests_fail")

    def test_outside_the_arm_nothing_runs(self):
        texts, record = self.run_writer(None)
        self.assertEqual(len(texts), 1)
        self.assertNotIn("selfcheck", record)


if __name__ == "__main__":
    unittest.main()
