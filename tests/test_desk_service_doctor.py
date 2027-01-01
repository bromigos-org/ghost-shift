"""The shift doctor's `desk_service` check (docs/desk-always-on.md): VECTOR's
always-on desk not up, not well, or not reachable by its broker."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "broker"))

from agentlib import doctor, schedules  # noqa: E402
import deskservice  # noqa: E402

GITHUB = {"control_repo": "example/agents", "taken_at": "2026-12-16T11:30:00Z"}
NS = "business-bromigos"


def answer(rows=(), block=None):
    out = {"results": {"desk_service": {"status": "ok", "series": [{"labels": {"namespace": NS, "what": what}, "value": value}
                                                                    for what, value in rows]}}}
    if block is not None:
        out["desk_service"] = block
    return out


def block(lease=True, state=None):
    return {"schema": 1, "service": True, "namespace": NS, "lease": lease, "call": False, "calls": 2, "state": state}


WELL = {"seat": "signed_in", "health": "ready", "degraded": [], "restarts": {"chrome": 1}, "age_s": 40}


class DeskService(unittest.TestCase):
    def test_a_desk_not_ready_is_a_ticket_for_the_lead(self):
        (found,) = doctor.check_desk_service(GITHUB, answer([("unready_minutes_1h", 25), ("restarts_24h", 0)]))
        self.assertEqual((found.check, found.severity, found.action, found.repo, found.lane),
                         ("desk_service", "block", "ticket", "example/agents", "lead"))
        self.assertEqual(found.key, "desk_service:business-bromigos:2026-12-16")
        self.assertIn("not ready for 25 minutes", found.summary)
        self.assertIn("## Done when", found.ticket_body)
        self.assertIn("--context default", found.ticket_body)

    def test_deskd_itself_restarting(self):
        (found,) = doctor.check_desk_service(GITHUB, answer([("unready_minutes_1h", 0), ("restarts_24h", 4)]))
        self.assertIn("restarted 4 times", found.summary)

    def test_no_lease_a_stale_word_a_part_given_up_and_a_signed_out_seat(self):
        (found,) = doctor.check_desk_service(GITHUB, answer(block=block(lease=False)))
        self.assertIn("holds no lease", found.summary)
        state = dict(WELL, age_s=1800, degraded=["chrome"], seat="signed_out")
        (found,) = doctor.check_desk_service(GITHUB, answer(block=block(state=state)))
        text = " ".join(found.evidence)
        self.assertIn("30 minutes ago", text)
        self.assertIn("`chrome`", text)
        self.assertIn("Signing the seat in", text)

    def test_one_finding_a_namespace_from_both_sources(self):
        found = doctor.check_desk_service(GITHUB, answer([("unready_minutes_1h", 30)], block(lease=False)))
        self.assertEqual(len(found), 1)
        self.assertEqual(len(found[0].evidence), 2)

    def test_nothing_when_well_off_or_unanswered(self):
        self.assertEqual(doctor.check_desk_service(GITHUB, answer([("unready_minutes_1h", 1), ("restarts_24h", 0)], block(state=WELL))), [])
        self.assertEqual(doctor.check_desk_service(GITHUB, None), [])
        self.assertEqual(doctor.check_desk_service(GITHUB, {"results": {"desk_service": {"status": "error", "reason": "x"}}}), [])
        self.assertEqual(doctor.check_desk_service(GITHUB, answer(block={"schema": 1, "service": False})), [])

    def test_the_brokers_block_reads_its_leases(self):
        leases = deskservice.Leases()
        self.assertEqual(leases.observed("bromigos", 1000.0, NS),
                         {"schema": 1, "service": True, "namespace": NS, "lease": False, "call": False, "calls": 0, "state": None})
        _value, lease = leases.issue("bromigos", "0d9f2c1e-0000-4000-8000-000000000000", "desk-0", 1000.0)
        leases.say("bromigos", {"seat": "signed_in", "health": "ready", "degraded": [], "restarts": {"chrome": 1}}, 1000.0)
        leases.start_call(lease, {"id": "dsj_x"})
        seen = leases.observed("bromigos", 1060.0, NS)
        self.assertEqual((seen["lease"], seen["call"], seen["calls"]), (True, True, 1))
        self.assertEqual(seen["state"], dict(WELL, age_s=60))
        self.assertEqual(doctor.check_desk_service(GITHUB, answer(block=seen)), [])

    def test_registered(self):
        self.assertIn("desk_service", dict(doctor.CHECKS))
        self.assertIn("desk_service", schedules.DOCTOR_CHECKS)
        self.assertIn("desk_service", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("desk_service", doctor.LAB_CHECKS)
        self.assertEqual(doctor.OPTIONAL_LAB_QUERIES["desk_service"], ("namespace", "what"))


if __name__ == "__main__":
    unittest.main()
