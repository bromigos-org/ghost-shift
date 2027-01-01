"""The shift doctor's `plane_webhooks` check (docs/plane.md, "The early
tick"): Plane's webhook to the broker off or not delivering, read from the
lab's alarm PlaneWebhookNotDelivering through the existing `lab_alarms`
query (the broker takes at most 40 queries, lab-infra #935)."""

from __future__ import annotations

import unittest

from agentlib import doctor, schedules


def answer(**series):
    return {"results": {name: {"status": "ok", "series": [{"labels": labels, "value": value} for labels, value in rows]}
                        for name, rows in series.items()}}


GITHUB = {"control_repo": "example/agents", "taken_at": "2026-12-12T11:30:00Z"}
ALARM = {"alertname": "PlaneWebhookNotDelivering"}


class PlaneWebhooks(unittest.TestCase):
    def test_the_alarm_is_a_ticket_for_the_lead(self):
        (found,) = doctor.check_plane_webhooks(GITHUB, answer(lab_alarms=[(ALARM, 1), ({"alertname": "PlaneDown"}, 1)]))
        self.assertEqual((found.check, found.severity, found.action, found.repo, found.lane), ("plane_webhooks", "block", "ticket", "example/agents", "lead"))
        self.assertEqual(found.key, "plane_webhooks:plane:2026-12-12")
        self.assertIn("PlaneWebhookNotDelivering is firing", found.summary)
        self.assertIn("after 5 failed deliveries", found.ticket_body)
        self.assertIn("create job --from=cronjob/plane-webhook-keeper", found.ticket_body)
        self.assertIn("--context default", found.ticket_body)
        self.assertIn("## Done when", found.ticket_body)

    def test_one_ticket_a_day(self):
        a = doctor.check_plane_webhooks(GITHUB, answer(lab_alarms=[(ALARM, 1)]))[0]
        b = doctor.check_plane_webhooks(GITHUB, answer(lab_alarms=[(ALARM, 2)]))[0]
        c = doctor.check_plane_webhooks({**GITHUB, "taken_at": "2026-12-13T11:30:00Z"}, answer(lab_alarms=[(ALARM, 1)]))[0]
        self.assertEqual((a.key, a.facts), (b.key, b.facts))
        self.assertNotEqual(a.key, c.key)

    def test_nothing_when_fine_or_unanswered(self):
        self.assertEqual(doctor.check_plane_webhooks(GITHUB, answer(lab_alarms=[({"alertname": "PlaneDown"}, 1)])), [])
        self.assertEqual(doctor.check_plane_webhooks(GITHUB, answer(lab_alarms=[])), [])
        self.assertEqual(doctor.check_plane_webhooks(GITHUB, None), [])
        self.assertEqual(doctor.check_plane_webhooks(GITHUB, {"results": {"lab_alarms": {"status": "error", "reason": "x"}}}), [])

    def test_registered_and_no_query_of_its_own(self):
        self.assertIn("plane_webhooks", dict(doctor.CHECKS))
        self.assertIn("plane_webhooks", schedules.DOCTOR_CHECKS)
        self.assertIn("plane_webhooks", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("plane_webhooks", doctor.LAB_CHECKS)
        for name in ("plane_webhook_failed_24h", "plane_webhook_last_success_s"):
            self.assertNotIn(name, doctor.LAB_QUERIES)
            self.assertNotIn(name, getattr(doctor, "OPTIONAL_LAB_QUERIES", {}))


if __name__ == "__main__":
    unittest.main()
