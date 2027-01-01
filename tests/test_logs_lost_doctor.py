"""The shift doctor's `logs_lost` check: the lab's log store takes nothing, read from the lab's alarm
LokiStoresNothing through the existing `lab_alarms` query. From 2026-12-06 to 12-12 the store refused every line and
nothing was filed. (The alarm's own expression was run on that week's metrics: lab-infra #1404.)"""

from __future__ import annotations

import unittest

from agentlib import doctor, schedules

GITHUB = {"control_repo": "example/agents", "taken_at": "2026-12-07T11:30:00Z"}


def answer(*names, value=1):
    return {"results": {"lab_alarms": {"status": "ok", "series": [{"labels": {"alertname": n}, "value": value} for n in names]}}}


class LogsLost(unittest.TestCase):
    def test_the_alarm_is_one_ticket_a_day_for_the_lead(self):
        (found,) = doctor.check_logs_lost(GITHUB, answer("KubeJobFailed", "LokiStoresNothing"))
        self.assertEqual((found.key, found.check, found.severity, found.action, found.repo, found.lane),
                         ("logs_lost:2026-12-07", "logs_lost", "block", "ticket", "example/agents", "lead"))
        for said in ("accepted no log line", "takes-writes", "--context default", "made anew", "## Done when"):
            self.assertIn(said, found.ticket_body)
        self.assertEqual(doctor.check_logs_lost({**GITHUB, "taken_at": "2026-12-07T15:30:00Z"}, answer("LokiStoresNothing"))[0].key, found.key)

    def test_nothing_when_fine_or_unanswered(self):
        for lab in (answer("LokiCannotStoreChunks"), answer("LokiStoresNothing", value=0), answer(), None,
                    {"results": {"lab_alarms": {"status": "error", "reason": "x"}}}):
            self.assertEqual(doctor.check_logs_lost(GITHUB, lab), [])

    def test_registered(self):
        self.assertIn("logs_lost", dict(doctor.CHECKS))
        self.assertIn("logs_lost", schedules.DOCTOR_CHECKS)
        self.assertIn("logs_lost", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("logs_lost", doctor.LAB_CHECKS)


if __name__ == "__main__":
    unittest.main()
