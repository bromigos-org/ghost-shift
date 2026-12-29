"""A forge job's log read for its steps, errors and outcome
(scripts/agentlib/forgejoblog.py), from logs a real Forgejo 15.0.13 with
runner 13.3.0 wrote (tests/forgejo_logs, from the lab repository's layout proof)."""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import forgejoblog  # noqa: E402


def log(name):
    with open(os.path.join(HERE, "forgejo_logs", name), encoding="utf-8") as handle:
        return handle.read()


class Read(unittest.TestCase):
    def test_a_failed_job(self):
        found = forgejoblog.read(log("failed.log"))
        self.assertTrue(found.known)
        self.assertEqual(found.outcome, "failed")
        self.assertEqual(found.steps, ['echo "::error::a raw error line"\\nexit 3'])
        self.assertEqual(found.failed_step, 'echo "::error::a raw error line"\\nexit 3')
        self.assertEqual(found.errors, ["a raw error line"])

    def test_a_job_that_passed(self):
        found = forgejoblog.read(log("succeeded.log"))
        self.assertEqual((found.known, found.outcome, found.failed_step, found.errors), (True, "succeeded", "", []))

    def test_cut_empty_or_not_a_forge_log_is_not_known(self):
        for text, cut in ((log("failed.log"), True), ("", False), (None, False), ("plain words\nno stamps\n", False)):
            self.assertFalse(forgejoblog.read(text, cut=cut).known, (text, cut))

    def test_a_job_that_died_has_no_outcome(self):
        died = "\n".join(log("failed.log").splitlines()[:4])
        found = forgejoblog.read(died)
        self.assertEqual((found.known, found.outcome, found.failed_step), (True, "", ""))

    def test_notices_and_the_runners_exit_line(self):
        text = ("2026-12-22T09:00:00.1Z ⭐ Run Main Clock ahead\n"
                '2026-12-22T09:00:01.1Z ::notice title=clock-ahead::{"days": 30}\n'
                "2026-12-22T09:00:02.1Z ⭐ Run Main Unit tests\n"
                "2026-12-22T09:00:03.1Z   ❗  ::error file=x.py::Process completed with exit code 1.\n"
                "2026-12-22T09:00:03.2Z   ❗  ::error file=x.py,line=3::assert 1 == 2\n"
                "2026-12-22T09:00:04.1Z ⚙️ [runner]: RUN exit status 1\n"
                "2026-12-22T09:00:05.1Z ⭐ Run Main Clean up\n"
                "2026-12-22T09:00:06.1Z 🏁  Job failed\n")
        found = forgejoblog.read(text)
        self.assertEqual(found.notices, {"clock-ahead": '{"days": 30}'})
        self.assertEqual(found.failed_step, "Unit tests", "the step that exited, not the last one")
        self.assertEqual(found.errors, ["assert 1 == 2"], "never the exit code line")


if __name__ == "__main__":
    unittest.main()
