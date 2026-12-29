"""The shift doctor's `forge` check (the lab's docs/forgejo.md; #2860): the
company's lab forge down, its nightly dump old, or its mirrors stopped."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import doctor, schedules  # noqa: E402


def answer(**series):
    return {"results": {name: {"status": "ok", "series": [{"labels": labels, "value": value} for labels, value in rows]}
                        for name, rows in series.items()}}


GITHUB = {"control_repo": "example/agents", "taken_at": "2026-12-12T12:30:00Z"}
NS = "forgejo-bromigos"


TAKEN = 1797078600  # 2026-12-12T12:30:00Z


class Forge(unittest.TestCase):
    def test_a_forge_with_no_ready_pod_is_a_slow_ticket_for_the_lead(self):
        (found,) = doctor.check_forge(GITHUB, answer(deploy_unavailable_minutes_15m=[({"namespace": NS, "deployment": "forgejo"}, 15),
                                                                                     ({"namespace": NS, "deployment": "forgejo-postgres"}, 3),
                                                                                     ({"namespace": "plane", "deployment": "forgejo"}, 15)]))
        self.assertEqual((found.check, found.severity, found.action, found.repo, found.lane), ("forge", "slow", "ticket", "example/agents", "lead"))
        self.assertEqual(found.key, f"forge:{NS}:2026-12-12")
        self.assertIn("`forgejo` has had no ready pod for the last 15 minutes", found.summary)
        self.assertNotIn("forgejo-postgres", " ".join(found.evidence))
        self.assertIn("## Done when", found.ticket_body)

    def test_old_jobs_past_their_own_limits(self):
        (found,) = doctor.check_forge(GITHUB, answer(cronjob_last_success=[({"namespace": NS, "cronjob": "forgejo-backup"}, TAKEN - 31 * 3600),
                                                                           ({"namespace": NS, "cronjob": "forgejo-mirrors"}, TAKEN - 3 * 3600)]))
        self.assertIn("nightly database dump (`forgejo-backup`) last succeeded 31.0 h ago", found.summary)
        self.assertIn("mirrors Job (`forgejo-mirrors`) last succeeded 3.0 h ago", " ".join(found.evidence))

    def test_healthy_unknown_or_unread_is_nothing(self):
        healthy = answer(deploy_unavailable_minutes_15m=[({"namespace": NS, "deployment": "forgejo"}, 14)],
                         cronjob_last_success=[({"namespace": NS, "cronjob": "forgejo-backup"}, TAKEN - 20 * 3600),
                                               ({"namespace": NS, "cronjob": "forgejo-mirrors"}, TAKEN - 900),
                                               ({"namespace": NS, "cronjob": "something-else"}, 0),
                                               ({"namespace": "backups", "cronjob": "forgejo-backup"}, 0)])
        self.assertEqual(doctor.check_forge(GITHUB, healthy), [])
        self.assertEqual(doctor.check_forge(GITHUB, None), [])
        self.assertEqual(doctor.check_forge(GITHUB, {"results": {"cronjob_last_success": {"status": "error", "reason": "x"}}}), [])
        self.assertEqual(doctor.check_forge({"control_repo": "example/agents"}, answer(cronjob_last_success=[({"namespace": NS, "cronjob": "forgejo-backup"}, 0)])), [])

    def test_it_is_registered_everywhere_a_check_must_be_and_needs_no_query_of_its_own(self):
        self.assertIn("forge", dict(doctor.CHECKS))
        self.assertIn("forge", schedules.DOCTOR_CHECKS)
        self.assertIn("forge", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("forge", doctor.LAB_CHECKS)
        self.assertIn("deploy_unavailable_minutes_15m", doctor.LAB_QUERIES)
        self.assertIn("cronjob_last_success", doctor.LAB_QUERIES)
        self.assertFalse({"forge_available", "forge_job_age_s"} & set(doctor.OPTIONAL_LAB_QUERIES))


if __name__ == "__main__":
    unittest.main()
