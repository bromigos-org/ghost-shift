"""The shift doctor's `merge_queue_workflows` check (agentlib/doctor.py): when the lab merge queue took out an entry
this week because its queue commit would have merged workflow files its App may not push, one decision-ready ticket
per repository on the coordinator's lane, with the owner's one step that would end it."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401 - puts scripts/ on the path

from agentlib import doctor, schedules
from test_merge_queue_next import week


def check(lab):
    return doctor.check_merge_queue_workflows({"control_repo": "control", "org": "acme"}, lab)


class Check(unittest.TestCase):
    def test_one_ticket_a_repository_with_the_owners_step(self):
        found = check(week(agents={"workflow_refused_7d": 2, "merged_7d": 40}, lab-infra={"workflow_refused_7d": 0}))
        self.assertEqual([(f.key, f.check, f.action, f.repo, f.lane, f.facts) for f in found],
                         [("merge_queue_workflows:agents", "merge_queue_workflows", "ticket", "control", "coordinator", {"repo": "agents", "times": 2})])
        body = found[0].ticket_body
        for heading in ("## What this is", "## Why it matters", "## If you accept", "## If you decline", "## Size and risk", "## Who raised it",
                        "## Details for whoever does the work", "## Done when"):
            self.assertIn(heading, body)
        self.assertIn("Repository permissions, Workflows, Read and write", body)
        self.assertIn("`workflows: app`", body)

    def test_nothing_without_a_refusal_or_an_answer(self):
        self.assertEqual(check(week(agents={"merged_7d": 40})), [])
        self.assertEqual(check(None), [])

    def test_it_is_registered(self):
        self.assertIn("merge_queue_workflows", [name for name, _ in doctor.CHECKS])
        self.assertIn("merge_queue_workflows", schedules.DOCTOR_CHECKS)
        self.assertIn("merge_queue_workflows", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("merge_queue_workflows", doctor.LAB_CHECKS)


if __name__ == "__main__":
    unittest.main()
