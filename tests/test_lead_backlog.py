"""The lead's requests do not back up at the broker unseen (2026-12-15: 40
waited and the tick saw 10 a pass, so each waited about an hour). The broker
and the planner take 30 a tick; the tick says how many wait and how long the
oldest has waited, and the shift doctor flags a backlog."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import fake_github as fx  # noqa: E402
import lead_tick  # noqa: E402
import plan as plan_script  # noqa: E402
from agentlib import doctor, planner, schedroute, schedules  # noqa: E402


def github(backlog):
    return {"taken_at": "2026-12-15T04:00:00Z", "control_repo": "agents",
            "schedule_filing": {"tracker": "plane", "issues": [], "report_work": None, "lead_backlog": backlog}}


class Throughput(unittest.TestCase):
    def test_the_tick_reads_the_brokers_queue(self):
        self.assertEqual(lead_tick.lead_queue({"pending": 40, "served": 30, "oldest_age_seconds": 3700}),
                         {"pending": 40, "served": 30, "oldest_age_seconds": 3700})
        for bad in (None, {"pending": 40}, {"pending": "40", "served": 1, "oldest_age_seconds": 1}, {"pending": True, "served": 1, "oldest_age_seconds": 1}):
            self.assertIsNone(lead_tick.lead_queue(bad), bad)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "lead.json")
            with open(path, "w") as handle:
                json.dump({"requests": [], "queue": {"pending": 40, "served": 30, "oldest_age_seconds": 3700}}, handle)
            self.assertEqual(plan_script.lead_backlog(path), {"pending": 40, "served": 30, "oldest_age_seconds": 3700})
        p = planner.build_plan(fx.cfg(), fx.FakeGitHub(), fx.NOW, 2, (), lead_backlog={"pending": 40, "served": 30, "oldest_age_seconds": 3700})
        self.assertEqual(p["lead_backlog"], {"pending": 40, "served": 30, "oldest_age_seconds": 3700})


class DoctorCheck(unittest.TestCase):
    def test_an_old_request_is_a_ticket_for_the_coordinator(self):
        [f] = doctor.check_lead_backlog(github({"pending": 40, "served": 10, "oldest_age_seconds": 3700}))
        self.assertEqual((f.check, f.lane, f.action, f.repo, f.facts), ("lead_backlog", "coordinator", "ticket", "agents", {"day": "2026-12-15"}))
        self.assertIn("40 request(s) of the lead wait at the broker, 10 served a tick; the oldest has waited 61 min", f.summary)
        _where, labels = schedroute.route(f.repo, f.ticket_body, "agents", lane=f.lane)
        self.assertFalse({"needs-owner", "needs-founder"} & set(labels))

    def test_quiet_within_two_ticks(self):
        self.assertEqual(doctor.check_lead_backlog(github({"pending": 40, "served": 30, "oldest_age_seconds": 1500})), [])
        self.assertEqual(doctor.check_lead_backlog(github(None)), [])

    def test_registered(self):
        self.assertIn("lead_backlog", [name for name, _check in doctor.CHECKS])
        self.assertIn("lead_backlog", schedules.DOCTOR_CHECKS)
        self.assertIn("lead_backlog", doctor.CONTROL_REPO_CHECKS)



class SeenIds(unittest.TestCase):
    """2026-12-19: the broker's memory of the lead's request ids reached its most (5,000) at 23:00 UTC and every new
    request was refused as full, VECTOR's moves on stopped tickets with them. It says how full it is; the doctor warns."""

    def test_the_most_is_raised(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker"))
        import broker as B

        self.assertEqual(B.MAX_LEAD_SEEN, 50000)
        self.assertGreaterEqual(B.LEAD_SEEN_SECONDS, B.LEAD_PENDING_SECONDS, "a request sent twice is taken once while its id is remembered")

    def test_the_tick_carries_the_count_and_an_older_broker_says_nothing(self):
        queue = {"pending": 2, "served": 30, "oldest_age_seconds": 60, "seen": 4100, "seen_most": 5000}
        self.assertEqual(lead_tick.lead_queue(queue), queue)
        self.assertEqual(lead_tick.lead_queue({"pending": 2, "served": 30, "oldest_age_seconds": 60}), {"pending": 2, "served": 30, "oldest_age_seconds": 60})
        self.assertEqual(lead_tick.lead_queue(dict(queue, seen="x", seen_most=True)), {"pending": 2, "served": 30, "oldest_age_seconds": 60})
        p = planner.build_plan(fx.cfg(), fx.FakeGitHub(), fx.NOW, 2, (), lead_backlog=queue)
        self.assertEqual(p["lead_backlog"], queue)

    def test_the_doctor_warns_at_eighty_percent_and_blocks_when_full(self):
        quiet = {"pending": 0, "served": 30, "oldest_age_seconds": 0, "seen": 3999, "seen_most": 5000}
        self.assertEqual(doctor.check_lead_seen(github(quiet)), [])
        [warn] = doctor.check_lead_seen(github(dict(quiet, seen=4000)))
        self.assertEqual((warn.check, warn.lane, warn.action, warn.severity), ("lead_seen", "coordinator", "ticket", "slow"))
        self.assertIn("4,000 of the lead's request ids, 80% of its most (5,000)", warn.summary)
        [full] = doctor.check_lead_seen(github(dict(quiet, seen=5000)))
        self.assertEqual(full.severity, "block")
        self.assertIn("refuses every new request", full.summary)
        for missing in (None, {"pending": 0}, dict(quiet, seen_most=0), dict(quiet, seen=True)):
            self.assertEqual(doctor.check_lead_seen(github(missing)), [], missing)

    def test_registered(self):
        self.assertIn("lead_seen", [name for name, _check in doctor.CHECKS])
        self.assertIn("lead_seen", schedules.DOCTOR_CHECKS)
        self.assertIn("lead_seen", doctor.CONTROL_REPO_CHECKS)


if __name__ == "__main__":
    unittest.main()
