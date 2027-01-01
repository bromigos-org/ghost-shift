"""work.git stops a git command that gives no answer (2026-12-12): on a starved
lab runner, agents' unit tests sat in `communicate()` on git until the 600 s
module limit, with nothing that named the command. Now a command past
AGENT_GIT_TIMEOUT seconds is stopped with its children and fails with
GIT_TIMED_OUT and a line that names it."""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import work

# A stand-in `git` that answers nothing, as a starved or stuck one: it starts
# a child that holds the pipes too, which only a stop of the group ends.
STUCK = "#!/bin/sh\nsleep 60 &\nsleep 60\n"


class GitTimeout(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        bin_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "git"), "w") as handle:
            handle.write(STUCK)
        os.chmod(os.path.join(bin_dir, "git"), 0o755)
        self.stuck_path = f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"

    def env(self, **values):
        patcher = mock.patch.dict(os.environ, dict(RUNNER_TEMP=self.tmp.name, **values))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_git_that_gives_no_answer_is_stopped_and_named(self):
        self.env(PATH=self.stuck_path, AGENT_GIT_TIMEOUT="1")
        started = time.monotonic()
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            work.git(["fetch", "-q", "origin", "main"], cwd=self.tmp.name)
        self.assertLess(time.monotonic() - started, 20, "stopped, children and all, not waited on")
        self.assertEqual(caught.exception.returncode, work.GIT_TIMED_OUT)
        self.assertIn("git fetch -q: no answer in 1 s; stopped (AGENT_GIT_TIMEOUT)", caught.exception.stderr)

    def test_unchecked_it_is_a_failed_result(self):
        self.env(PATH=self.stuck_path, AGENT_GIT_TIMEOUT="1")
        done = work.git(["ls-remote", "origin"], cwd=self.tmp.name, check=False)
        self.assertEqual(done.returncode, work.GIT_TIMED_OUT)
        self.assertIn("no answer in 1 s", done.stderr)

    def test_a_real_git_answers_as_before(self):
        self.env()
        repo = os.path.join(self.tmp.name, "repo")
        work.git(["init", "-q", repo])
        done = work.git(["rev-parse", "--is-inside-work-tree"], cwd=repo)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "true"))
        self.assertEqual(work.git(["rev-parse", "--verify", "-q", "HEAD"], cwd=repo, check=False).returncode, 1)

    def test_the_limit_and_what_an_unusable_value_gives(self):
        for value, expected in (("", 600), ("90", 90), ("0", 600), ("-5", 600), ("soon", 600)):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"AGENT_GIT_TIMEOUT": value}):
                self.assertEqual(work.git_timeout(), expected)


if __name__ == "__main__":
    unittest.main()
