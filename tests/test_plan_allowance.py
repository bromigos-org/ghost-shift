"""The shift doctor's `plan_allowance` check (agentlib/doctor.py): ticks whose Plan found no
GitHub allowance left. 2026-12-20 16:00 UTC to 2026-12-21: the ticks planned once or twice an
hour and found none 6 to 21 times an hour, for more than a day before anyone looked."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import doctor, schedules  # noqa: E402

NOW = datetime(2026, 12, 21, 20, 45, tzinfo=timezone.utc)


def github(*outcomes, minutes_apart=4):
    plans = [{"at": doctor.iso(NOW - timedelta(minutes=minutes_apart * n)), "outcome": outcome} for n, outcome in enumerate(outcomes)]
    return {"taken_at": doctor.iso(NOW), "control_repo": "agents", "plan_outcomes": plans}


class PlanAllowance(unittest.TestCase):
    def test_two_cuts_in_an_hour_is_a_ticket_for_the_coordinator(self):
        [found] = doctor.check_plan_allowance(github("no_allowance", "ok", "no_allowance"))
        self.assertEqual((found.check, found.lane, found.action, found.severity), ("plan_allowance", "coordinator", "ticket", "slow"))
        self.assertIn("2 of 3 ticks found no GitHub allowance", found.summary)
        self.assertIn("GitHub spend", found.ticket_body)

    def test_an_hour_with_no_plan_through_is_block(self):
        [found] = doctor.check_plan_allowance(github(*["no_allowance"] * 12))
        self.assertEqual(found.severity, "block")
        self.assertIn("none planned", found.summary)

    def test_a_failed_or_out_of_time_plan_is_not_one_that_planned(self):
        [found] = doctor.check_plan_allowance(github("no_allowance", "failed", "no_allowance", "out_of_time", "crashed"))
        self.assertEqual(found.severity, "block")
        [found] = doctor.check_plan_allowance(github("no_allowance", "failed", "no_allowance", "ok"))
        self.assertEqual(found.severity, "slow")
        self.assertIn("1 planned", found.summary)

    def test_the_collector_reads_last_months_ledger_too(self):
        """In a month's first hour, the hour before is in last month's Plan cost ledger."""
        import doctor as doctor_script
        asked = []

        class Fake:
            control_repo = "agents"
            now = datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc)

            def ledger(self, title, since, months=1):
                asked.append(months)
                return []

        self.assertEqual(doctor_script.Collector.plan_outcomes(Fake()), [])
        self.assertEqual(asked, [2])

    def test_one_cut_or_older_cuts_are_quiet(self):
        self.assertEqual(doctor.check_plan_allowance(github("no_allowance", "ok", "ok")), [])
        self.assertEqual(doctor.check_plan_allowance(github("ok", "no_allowance", "no_allowance", minutes_apart=40)), [], "outside the hour")
        self.assertEqual(doctor.check_plan_allowance({"taken_at": doctor.iso(NOW)}), [], "nothing read")

    def test_registered(self):
        self.assertIn("plan_allowance", [name for name, _check in doctor.CHECKS])
        self.assertIn("plan_allowance", schedules.DOCTOR_CHECKS)
        self.assertIn("plan_allowance", doctor.CONTROL_REPO_CHECKS)


if __name__ == "__main__":
    unittest.main()
