"""Where a schedule's findings go once repositories live in two places
(docs/schedules.md, "Where a job's output goes"): in a company
with a tracker, to the tracker for every repository, so nothing is filed at
GitHub for one whose tickets moved to the lab forge."""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
sys.path.insert(0, HERE)

import test_copilot_notice_planner as planner  # noqa: E402  (as a module: its own tests run once)
from agentlib import config, schedroute, schedules, trackeritems  # noqa: E402

ROOT = os.path.dirname(HERE)


class Filing(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load(os.path.join(ROOT, "business.yml"))
        if schedroute.tracker(self.cfg) is None:
            self.skipTest("this business has no tracker: its tickets are its repositories'")

    def test_every_schedule_that_is_on_hands_its_findings_to_the_tracker(self):
        jobs = [job for job in schedules.load_all(os.path.join(ROOT, "schedules")) if job.enabled]
        self.assertTrue(jobs)
        self.assertEqual([job.id for job in jobs if not schedroute.to_tracker(self.cfg, job)], [])

    def test_a_finding_becomes_a_request_to_the_tracker_and_no_repositorys_token_is_asked_for(self):
        """The doctor's real plan: the workflow mints a token to write tickets only for what `repos` names."""
        case = planner.CopilotNoticePlanner("test_shared_thresholds")
        case.setUp()
        self.addCleanup(case.doCleanups)
        for company, repo in planner.COMPANIES:
            with self.subTest(company=company):
                outputs = case.root / "outputs"
                outputs.write_text("")
                there = case.plan(company, repo, "2026-12-03", 5000, tracker=self.cfg)
                self.assertEqual((there["tickets"], len(there["tracker"])), ([], 1))
                self.assertIn(repo, there["tracker"][0]["entry"]["text"], "the tick files its ticket in this repository, at its home")
                self.assertEqual([line for line in outputs.read_text().splitlines() if line.startswith("repos=")], ["repos="])
                # Without a tracker the same finding is a ticket in the repository, and its token is asked for.
                outputs.write_text("")
                here = case.plan(company, repo, "2026-12-03", 5000)
                self.assertEqual((len(here["tickets"]), here["tracker"]), (1, []))
                self.assertIn(f"repos={repo}", outputs.read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
