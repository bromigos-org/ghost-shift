"""Fewer job reads on the two budgets (EXAMPLE-1276).

  * Status asks no jobs of a first attempt GitHub still lists as queued: it
    has started none (`StatusJobs`). A running run, or a re-run, is read as
    before.
  * The shift doctor's snapshot reads at most MAX_JOB_LISTS runs' jobs,
    newest first (`DoctorCap`): on 3 Dec 2026 one snapshot read 697 runs'
    jobs on the App's budget. It stays the cap on GitHub's reads once the
    finished runs' jobs come from the session store (test_doctor_kept_jobs.py).

No network."""

from __future__ import annotations

import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import feed  # noqa: E402


class StatusJobs(unittest.TestCase):
    def setUp(self):
        self.asked = []
        gh = types.SimpleNamespace(run_jobs=lambda org, repo, run: self.asked.append(run) or [{"name": "Prepare", "status": "in_progress"}])
        self.feed = types.SimpleNamespace(gh=gh, org="acme", control="control")

    def test_a_run_that_started_no_job_is_queued_without_a_read(self):
        for status in feed.QUEUED_RUN:
            self.assertEqual(feed._Feed.step(self.feed, {"id": 1, "status": status, "run_attempt": 1}), "queued")
        self.assertEqual(self.asked, [])

    def test_a_running_or_rerun_run_reads_its_jobs(self):
        feed._Feed.step(self.feed, {"id": 2, "status": "in_progress"})
        feed._Feed.step(self.feed, {"id": 3, "status": "queued", "run_attempt": 2})
        feed._Feed.step(self.feed, {"id": 4, "status": "waiting"})
        self.assertEqual(self.asked, [2, 3, 4])


class DoctorCap(unittest.TestCase):
    def test_the_shift_doctor_reads_at_most_200_runs_jobs(self):
        import doctor as doctor_steps
        self.assertLessEqual(doctor_steps.MAX_JOB_LISTS, 200)


if __name__ == "__main__":
    unittest.main()
