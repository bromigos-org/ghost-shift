"""The end of a failed job's log is its last step, never GitHub's post-job
lines (agentlib/github.py `before_post_job`). A job with service containers
ended in hundreds of lines of their logs: on 2026-12-09 the fix round of
control#2146 read only Vault's start-up log, never the failing test, and its
approved pull request was closed for a clean restart."""

import types
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)

from agentlib import github, nextstep

STEP = """\
2026-12-09T10:46:35.8202649Z FAIL: test_one_question_per_ticket (test_founder_questions.FounderQuestions.test_one_question_per_ticket)
2026-12-09T10:46:35.8203000Z Traceback (most recent call last):
2026-12-09T10:46:35.8203100Z AssertionError: 2 != 1
2026-12-09T10:46:35.8207619Z Ran 1045 tests in 262.495s
2026-12-09T10:46:35.8207857Z FAILED (failures=1, skipped=1)
2026-12-09T10:46:35.9371117Z ##[error]Process completed with exit code 1.
"""
POST = "2026-12-09T10:46:35.9556919Z Post job cleanup.\n" + "".join(
    f"2026-12-09T10:46:36.43{n:05d}Z  Vault server started! Unseal Key: ci-only {n}\n" for n in range(600)) + (
    "2026-12-09T10:46:36.4385592Z Stop and remove container: f2067b6c_hashicorpvault\n"
    "2026-12-09T10:46:36.7691813Z Cleaning up orphan processes\n")
LOG = ("2026-12-09T10:42:07.1841109Z ##[group]Run set -euo pipefail\n" + "x" * 50 + "\n" + STEP + POST).encode()


class _Answer:
    status = 200
    headers: dict = {}

    def __init__(self, body: bytes):
        self.body = body

    def read(self, n: int) -> bytes:
        return self.body[:n]


class BeforePostJob(unittest.TestCase):
    def test_the_post_job_lines_are_cut(self):
        kept = github.before_post_job(LOG)
        self.assertTrue(kept.endswith(STEP.encode()))
        self.assertNotIn(b"Vault server started", kept)

    def test_a_log_without_them_is_kept_whole(self):
        self.assertEqual(github.before_post_job(STEP.encode()), STEP.encode())

    def test_a_log_that_is_only_them_is_kept_whole(self):
        self.assertEqual(github.before_post_job(POST.encode()), POST.encode())

    def test_the_tail_a_fix_round_reads_holds_the_failing_test(self):
        gh = github.GitHub("t")
        gh._open = lambda *a, **k: _Answer(LOG)
        tail = gh.job_log_tail("o", "r", 1, 12000)
        self.assertIn("FAIL: test_one_question_per_ticket", tail)
        self.assertNotIn("Unseal Key", tail)
        # Before, the same 12,000 bytes were Vault's log alone.
        self.assertNotIn("FAIL:", LOG[-12000:].decode())

    def test_its_signature_names_the_failing_test(self):
        gh = github.GitHub("t")
        gh._open = lambda *a, **k: _Answer(LOG)
        self.assertEqual(nextstep.signature(gh.job_log_tail("o", "r", 1, 8192)), nextstep.signature(STEP))


if __name__ == "__main__":
    unittest.main()
