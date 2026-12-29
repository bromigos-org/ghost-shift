"""The run's progress check: when a writer's token count first
passes half its limit (claude_cli.PROGRESS_CHECK_SHARE), the engine asks once
whether the run has changed anything in its checkout; nothing, and the run
ends there with the limit's own subtype and `stalled`. Fake CLIs and a real
throwaway git repository; no network."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import time
import unittest

import fake_github  # noqa: F401 - puts scripts/ on the path
from agentlib import claude_cli
import work


def call(msg_id, cache_read):
    return {"type": "assistant", "message": {"id": msg_id, "usage": {"input_tokens": 0, "cache_creation_input_tokens": 0,
                                                                     "cache_read_input_tokens": cache_read, "output_tokens": 0}}}


class Asked:
    """A progress answer that remembers how often it was asked."""

    def __init__(self, answer):
        self.answer, self.asked = answer, 0

    def __call__(self):
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Meter(unittest.TestCase):
    def test_no_change_by_half_the_limit_ends_the_run_there(self):
        progress = Asked(False)
        meter = claude_cli.TokenMeter(1_000_000, progress=progress)
        meter.see(call("m1", 400_000))
        self.assertEqual((progress.asked, meter.hit), (0, False), "not asked below half")
        meter.see(call("m2", 200_000))
        self.assertEqual((progress.asked, meter.hit, meter.stalled), (1, True, True))
        self.assertIn("progress check", meter.ended())
        self.assertIn("nothing changed in its checkout", meter.ended())
        self.assertIn("of 1,000,000", meter.ended())

    def test_a_run_with_a_change_goes_on_and_is_asked_only_once(self):
        progress = Asked(True)
        meter = claude_cli.TokenMeter(1_000_000, progress=progress)
        for n in range(1, 6):
            meter.see(call(f"m{n}", 150_000))
        self.assertEqual((progress.asked, meter.hit), (1, False))
        meter.see(call("m6", 400_000))
        self.assertEqual((progress.asked, meter.hit, meter.stalled), (1, True, False), "ended at the limit itself, as before")
        self.assertIn("the limit is 1,000,000", meter.ended())

    def test_a_checkout_that_cannot_be_read_is_progress(self):
        meter = claude_cli.TokenMeter(1_000_000, progress=Asked(OSError("gone")))
        meter.see(call("m1", 600_000))
        self.assertEqual((meter.hit, meter.stalled), (False, False))

    def test_one_call_past_the_limit_is_the_limits_stop(self):
        progress = Asked(False)
        meter = claude_cli.TokenMeter(1_000_000, progress=progress)
        meter.see(call("m1", 1_200_000))
        self.assertEqual((progress.asked, meter.hit, meter.stalled), (0, True, False))

    def test_without_a_progress_answer_nothing_changes(self):
        meter = claude_cli.TokenMeter(1_000_000)
        meter.see(call("m1", 900_000))
        self.assertEqual((meter.hit, meter.stalled), (False, False))

    def test_a_weighed_count_says_counted(self):
        meter = claude_cli.TokenMeter(1_000_000, read=lambda message: None, fields=("input", "cache_read"), weights={"cache_read": 0.1},
                                      progress=Asked(False))
        meter.count("r1", {"input": 100_000, "cache_read": 5_000_000})
        self.assertTrue(meter.stalled)
        self.assertIn("tokens counted", meter.ended())


class Enforced(unittest.TestCase):
    def fake_cli(self, folder):
        """A CLI that reports a model call of 1 million tokens a second and never ends by itself."""
        path = os.path.join(folder, "claude")
        lines = [json.dumps(call(f"m{n}", 1_000_000)) for n in range(1, 30)]
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\ncat > /dev/null\n" + "".join(f"echo '{line}'\nsleep 0.3\n" for line in lines))
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        return path

    def test_the_run_ends_at_the_check_with_the_limits_subtype(self):
        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            result = claude_cli.run_print(self.fake_cli(tmp), "p", token="t", workdir=os.path.join(tmp, "w"), home=os.path.join(tmp, "h"),
                                          max_turns=5, timeout=60, token_limit=7_000_000, progress=lambda: False)
            self.assertLess(time.monotonic() - started, 20, "ended by the engine, not the timeout")
        self.assertEqual((result["ok"], result["subtype"], result["stalled"]), (False, "token_limit", True))
        self.assertIn("progress check", result["error"])
        self.assertLess(result["tokens"]["cache_read_input_tokens"], 7_000_000, "stopped before the limit")

    def test_a_run_that_changed_something_goes_to_the_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = claude_cli.run_print(self.fake_cli(tmp), "p", token="t", workdir=os.path.join(tmp, "w"), home=os.path.join(tmp, "h"),
                                          max_turns=5, timeout=60, token_limit=4_000_000, progress=lambda: True)
        self.assertEqual((result["subtype"], result["stalled"]), ("token_limit", False))
        self.assertIn("the limit is 4,000,000", result["error"])


class Checkout(unittest.TestCase):
    """work.progress_of on a real repository: a commit, an edit or a new file is progress."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        self.git = lambda *args: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args], cwd=self.repo, env=env,
                                                check=True, capture_output=True)
        self.git("init", "-q")
        with open(os.path.join(self.repo, "a.txt"), "w", encoding="utf-8") as handle:
            handle.write("one\n")
        self.git("add", "a.txt")
        self.git("commit", "-q", "-m", "start")

    def tearDown(self):
        self.tmp.cleanup()

    def test_nothing_changed_is_no_progress(self):
        self.assertFalse(work.progress_of(self.repo)())

    def test_an_edit_is_progress(self):
        moved = work.progress_of(self.repo)
        with open(os.path.join(self.repo, "a.txt"), "a", encoding="utf-8") as handle:
            handle.write("two\n")
        self.assertTrue(moved())

    def test_a_new_file_is_progress(self):
        moved = work.progress_of(self.repo)
        with open(os.path.join(self.repo, "b.txt"), "w", encoding="utf-8") as handle:
            handle.write("new\n")
        self.assertTrue(moved())

    def test_a_commit_is_progress(self):
        moved = work.progress_of(self.repo)
        self.git("commit", "-q", "--allow-empty", "-m", "more")
        self.assertTrue(moved())

    def test_no_repository_is_progress(self):
        with tempfile.TemporaryDirectory() as empty:
            self.assertTrue(work.progress_of(empty)())


if __name__ == "__main__":
    unittest.main()
