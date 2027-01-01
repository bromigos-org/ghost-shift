"""The shift doctor's `idle_fleet` check (agentlib/doctor.py): work waits
while slots stand free. 2026-12-21: 108 waiting, 6 of 24 slots in use, held on
GitHub's allowance, and the check of 2026-12-14 (over 5 ready, under a quarter
of the slots in use) said nothing."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)
import doctor as doctor_steps
import schedule
from agentlib import doctor, policy, schedroute, schedules

NOW = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)

# A business whose coordinator's lane takes the kind `ops`, and whose lead triages.
POLICY = policy.parse("""
lead:
  owner: alice
  review_by: "2027-02-27"
triage:
  roles:
    coordinator:
      kinds: [ops]
  lead:
    enabled: true
""")

HELD = "GitHub's API allowance ran out, 71 time(s) since 06:49 UTC, on every start"


def tick(minutes_ago, ready=108, free=18, queued=None):
    return {"at": doctor.iso(NOW - timedelta(minutes=minutes_ago)), "ready": ready, "ready_all": 165, "free": free, "started": 2,
            "held": {"queued_infra": 108, "stuck": 7}, "queued": {"infra": 106, "other": 2} if queued is None else queued}


def data(ticks, capacity=24, **more):
    return {"taken_at": doctor.iso(NOW), "control_repo": "agents", "work_capacity": capacity, "watch_ticks": ticks, **more}


LONG = (2, 12, 22, 33)


class IdleFleet(unittest.TestCase):
    def test_free_slots_and_waiting_work_file_one_ticket_a_day_with_the_planners_own_reason(self):
        (found,) = doctor.check_idle_fleet(data([tick(m) for m in LONG], queued_why=[[HELD, 106], ["another", 2]],
                                                infra_holds=[{"cause": "github_allowance", "path": "*", "fix": "fewer reads a tick"},
                                                             {"cause": "disk_full", "path": "shell:big", "fix": "a bigger disk"}]))
        self.assertEqual((found.key, found.severity, found.action, found.lane), ("idle_fleet:2026-12-14", "block", "ticket", "lead"))
        self.assertEqual(found.facts, {"what": "idle_fleet", "day": "2026-12-14"})
        self.assertIn("108 tickets wait to start while 18 of 24 work slots are free, for 31 minutes over 4 ticks", found.summary)
        self.assertIn(f"106: {HELD}", found.summary)
        self.assertIn("github allowance: fewer reads a tick", found.ticket_body)
        self.assertNotIn("a bigger disk", found.ticket_body, "a hold on one shell isn't what holds every start")

    def test_one_free_slot_and_one_ticket_are_enough(self):
        (found,) = doctor.check_idle_fleet(data([tick(m, ready=1, free=1) for m in LONG]))
        self.assertIn("a path the infrastructure broke is held", found.summary, "without the feed, the tick's own code in words")
        (found,) = doctor.check_idle_fleet(data([tick(m, queued={}) for m in LONG]))
        self.assertIn("the tick gave no reason", found.summary)

    def test_not_yet_half_an_hour_or_no_slot_or_nothing_waiting_says_nothing(self):
        self.assertEqual(doctor.check_idle_fleet(data([tick(m) for m in (2, 12, 22)])), [], "22 minutes")
        self.assertEqual(doctor.check_idle_fleet(data([tick(33)])), [], "one tick is no run")
        self.assertEqual(doctor.check_idle_fleet(data([tick(21), tick(31)])), [], "ten minutes were seen, whenever the doctor looks")
        self.assertEqual(doctor.check_idle_fleet(data([tick(2, free=0)] + [tick(m) for m in (12, 22, 33)])), [], "every slot in use now")
        self.assertEqual(doctor.check_idle_fleet(data([tick(m, ready=0) for m in LONG])), [], "nothing only waits to start")
        self.assertEqual(doctor.check_idle_fleet(data([tick(2), tick(12), tick(22, free=0), tick(33)])), [],
                         "a tick in between that filled the slots breaks the run")
        self.assertEqual(doctor.check_idle_fleet(data([tick(m) for m in LONG], capacity=0)), [], "no capacity known")

    def test_the_reasons_come_from_the_newest_feeds_waiting_cards(self):
        steps = doctor_steps.Collector.__new__(doctor_steps.Collector)
        steps.control_repo = "agents"
        queued = [{"kind": "queued", "why": f"held: {HELD}"}] * 3 + [{"kind": "queued", "why": "ready; no free work slot (24)"}]
        steps._status_feed = ({"waiting": queued + [{"kind": "parked", "why": "waits on: x"}, {"kind": "queued", "why": None}]
                               + [{"kind": "queued", "why": "a trial waits", "trial": True}] * 9}, "")
        self.assertEqual(steps.queued_why(), [[HELD, 3], ["ready; no free work slot (24)", 1]])
        steps._status_feed = (None, "unread")
        self.assertEqual(steps.queued_why(), [])

    def test_the_ticket_really_lands_on_the_leads_lane(self):
        # 2026-12-21: kind `ops` sent it to the coordinator's whatever `lane` said (schedule.py `doctor_lane`).
        flow = {"middle": {step: [{"repo": "app", "issue": 1, "pr": 2, "since": "2026-12-01T00:00:00Z"}] for step in doctor.SHIPPING_STUCK_STEPS}}
        found = doctor.check_idle_fleet(data([tick(m) for m in LONG])) + doctor.check_shipping_stuck(data([], flow=flow))
        self.assertEqual(len(found), 1 + len(doctor.SHIPPING_STUCK_STEPS))
        for f in found:
            body, lane = schedule.doctor_lane(POLICY, f, f.ticket_title or f.title)
            self.assertEqual(lane, "lead", f.key)
            self.assertNotIn("for:coordinator", schedroute.route(f.repo, body, "agents", lane)[1])

    def test_registered(self):
        self.assertIn("idle_fleet", dict(doctor.CHECKS))
        self.assertIn("idle_fleet", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("idle_fleet", schedules.DOCTOR_CHECKS)


if __name__ == "__main__":
    unittest.main()
