"""The shift doctor's `git_mirror` check (the lab's docs/git-mirror.md;
#2834): the company's lab git mirror behind GitHub, or its sweep stalled."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import doctor, schedules  # noqa: E402


def answer(**series):
    return {"results": {name: {"status": "ok", "series": [{"labels": labels, "value": value} for labels, value in rows]}
                        for name, rows in series.items()}}


GITHUB = {"control_repo": "example/agents", "taken_at": "2026-12-12T11:30:00Z"}
NS = "git-mirror-bromigos"


class GitMirror(unittest.TestCase):
    def test_a_copy_behind_past_half_an_hour_is_a_ticket_for_the_lead(self):
        (found,) = doctor.check_git_mirror(GITHUB, answer(git_mirror_behind_s=[({"namespace": NS, "repo": "example-org/control"}, 3600),
                                                                              ({"namespace": NS, "repo": "bromigos-org/brodec"}, 600)]))
        self.assertEqual((found.check, found.severity, found.action, found.repo, found.lane), ("git_mirror", "slow", "ticket", "example/agents", "lead"))
        self.assertEqual(found.key, f"git_mirror:{NS}:2026-12-12")
        self.assertIn("`example-org/control` 60 min", found.summary)
        self.assertNotIn("brodec", found.summary, "ten minutes behind is the sweep's normal")
        self.assertIn("## Done when", found.ticket_body)

    def test_a_stalled_sweep_alone_is_one(self):
        (found,) = doctor.check_git_mirror(GITHUB, answer(git_mirror_sweep_age_s=[({"namespace": NS}, 3 * 3600)]))
        self.assertIn("180 min", found.summary)

    def test_current_or_unread_is_nothing(self):
        self.assertEqual(doctor.check_git_mirror(GITHUB, answer(git_mirror_behind_s=[({"namespace": NS, "repo": "bromigos-org/a"}, 900)],
                                                                git_mirror_sweep_age_s=[({"namespace": NS}, 600)])), [])
        self.assertEqual(doctor.check_git_mirror(GITHUB, None), [])
        self.assertEqual(doctor.check_git_mirror(GITHUB, {"results": {"git_mirror_behind_s": {"status": "error", "reason": "x"}}}), [])

    def test_it_is_registered_everywhere_a_check_must_be(self):
        self.assertIn("git_mirror", dict(doctor.CHECKS))
        self.assertIn("git_mirror", schedules.DOCTOR_CHECKS)
        self.assertIn("git_mirror", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("git_mirror", doctor.LAB_CHECKS)
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["git_mirror_behind_s"], ("namespace", "repo"))
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["git_mirror_sweep_age_s"], ("namespace",))


if __name__ == "__main__":
    unittest.main()
