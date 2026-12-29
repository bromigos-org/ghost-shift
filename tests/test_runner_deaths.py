"""The shift doctor's `runner_deaths` check: runner pods killed under a job by
their VM's memory limit (exit 255 or 137). 2026-12-15: brodec#812 lost three
runs so, with no log; the EphemeralRunner's repository is always the control
repository, so the tickets come from the dead runs' titles and start lines."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor, schedules


def lab(*pairs):
    return {"results": {"ci_runner_died_with_job_24h": {"status": "ok", "series": [
        {"labels": {"namespace": "business-bromigos", "set": s}, "value": float(n)} for s, n in pairs]}}}


GITHUB = {"taken_at": "2026-12-15T16:00:00Z", "control_repo": "agents", "failed_work_runs": [
    {"run": 1, "repo": "brodec", "issue": 812, "conclusion": "failure", "shell": "example-shell"},
    {"run": 2, "repo": "brodec", "issue": 812, "conclusion": "cancelled", "shell": "example-shell"},
    {"run": 3, "repo": "lab-infra", "issue": 922, "conclusion": "failure", "shell": "example-shell"},
    {"run": 4, "repo": "agents", "issue": 2794, "conclusion": "failure", "shell": "example-shell-large"}]}


class RunnerDeaths(unittest.TestCase):
    def test_more_than_three_in_a_day_files_one_ticket_naming_the_tickets(self):
        (found,) = doctor.check_runner_deaths(GITHUB, lab(("example-shell", 4), ("example-shell-large", 3)))
        self.assertEqual((found.key, found.lane, found.action, found.facts),
                         ("runner_deaths:example-shell:2026-12-15", "coordinator", "ticket",
                          {"what": "runner_deaths", "set": "example-shell", "day": "2026-12-15"}))
        self.assertIn("4 runner pods of `example-shell`", found.summary)
        self.assertIn("brodec#812, lab-infra#922", found.summary)
        self.assertNotIn("control#2794", found.summary, "another set's run")

    def test_three_or_fewer_or_no_answer_says_nothing(self):
        self.assertEqual(doctor.check_runner_deaths(GITHUB, lab(("example-shell", 3))), [])
        self.assertEqual(doctor.check_runner_deaths(GITHUB, None), [])
        self.assertEqual(doctor.check_runner_deaths(GITHUB, {"results": {}}), [])

    def test_no_failed_run_on_the_set_still_files_and_says_so(self):
        (found,) = doctor.check_runner_deaths({**GITHUB, "failed_work_runs": []}, lab(("example-shell", 5)))
        self.assertIn("no failed work run there names its ticket", found.summary)

    def test_registered_and_asked_of_the_lab(self):
        self.assertIn("runner_deaths", dict(doctor.CHECKS))
        self.assertIn("runner_deaths", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("runner_deaths", schedules.DOCTOR_CHECKS)
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["ci_runner_died_with_job_24h"], ("namespace", "set"))


if __name__ == "__main__":
    unittest.main()
