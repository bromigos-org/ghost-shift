"""A tracker item the lead accepted for filing reaches the tracker, or the
shift doctor says so (docs/shift-doctor.md, `unfiled_tickets`).

On 2026-12-14 every proposal past the 20th in 24 hours was answered `never`
(`tracker-items.proposals_per_day`) and lost, after the lead had told its
sender "Filing it as a proposal in the tracker within a tick": four of the
coordinator's from 16:06Z, nine of a builder's, a release builder's at 22:05Z.
Nothing noticed. Now such an item waits for room (tests/test_lead_tickets.py),
and the doctor files a ticket on the coordinator's lane when one waits past
two ticks or was refused.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import doctor, schedroute, schedules  # noqa: E402


def github(unfiled):
    return {"taken_at": "2026-12-14T23:00:00Z", "control_repo": "agents",
            "schedule_filing": {"tracker": "plane", "issues": [], "report_work": None, "unfiled_tickets": unfiled}}


class UnfiledTickets(unittest.TestCase):
    def test_one_waiting_past_two_ticks_is_a_ticket_for_the_coordinator(self):
        unfiled = {"waiting": [{"request_id": "02616479" + "0" * 24, "title": "BRODEC phone: one-tap Stop and Pause", "since": "2026-12-14T16:06:13Z",
                                "why": "tracker-items.proposals_per_day"},
                               {"request_id": "9489cc7b" + "0" * 24, "title": "Wake every ready ticket", "since": "2026-12-14T22:50:00Z",
                                "why": "tracker-items.proposals_per_day"}],
                   "refused": []}
        [f] = doctor.check_unfiled_tickets(github(unfiled))
        self.assertEqual((f.check, f.lane, f.action, f.repo, f.facts), ("unfiled_tickets", "coordinator", "ticket", "agents", {"day": "2026-12-14"}))
        self.assertIn("BRODEC phone: one-tap Stop and Pause", f.ticket_body)
        self.assertIn("waits 413 min", f.ticket_body)
        self.assertNotIn("Wake every ready ticket", f.ticket_body, "ten minutes old: within two ticks")
        self.assertIn("1 tracker item(s) the lead accepted wait more than two ticks", f.summary)

    def test_one_refused_in_the_last_day_is_named(self):
        [f] = doctor.check_unfiled_tickets(github({"waiting": [], "refused": [{"request": "b88ca1ba", "rule": "review-by-passed",
                                                                                  "at": "2026-12-14T22:09:41Z"}]}))
        self.assertIn("request b88ca1ba refused at 2026-12-14T22:09:41Z: review-by-passed", f.ticket_body)

    def test_a_request_that_expired_at_the_broker_is_named(self):
        """Nothing vanishes silently: a request the broker let expire undecided
        (24 hours, never served or never decided) is a finding too."""
        [f] = doctor.check_unfiled_tickets(github({"waiting": [], "refused": [], "expired": [
            {"request_id": "c80e8e6f" + "0" * 24, "kind": "ticket", "title": "Ghost-written skills follow the Agent Skills rules", "at": "2026-12-15T22:04:00Z"}]}))
        self.assertIn("\"Ghost-written skills follow the Agent Skills rules\" (ticket c80e8e6f) expired undecided at the broker", f.ticket_body)
        self.assertIn("1 request(s) of the lead expired undecided", f.summary)
        self.assertIn("For an expired request", f.ticket_body)

    def test_the_tick_carries_the_brokers_expired_requests(self):
        import lead_tick
        good = {"request_id": "c" * 32, "kind": "ticket", "title": "  A   title ", "at": "2026-12-15T22:04:00Z"}
        self.assertEqual(lead_tick.lead_expired([good, {"request_id": "nope", "at": "x"}, "x", dict(good, at="yesterday")]),
                         [{"request_id": "c" * 32, "kind": "ticket", "title": "A title", "at": "2026-12-15T22:04:00Z"}])
        self.assertEqual(lead_tick.lead_expired(None), [], "an older broker says none")

    def test_the_plan_lists_them(self):
        import fake_github as fx
        from agentlib import planner
        plan = planner.build_plan(fx.cfg(), fx.FakeGitHub(), fx.NOW, 2, (),
                                  lead_expired=[{"request_id": "c" * 32, "kind": "ticket", "title": "A title", "at": "2026-12-15T22:04:00Z"}])
        self.assertEqual(plan["unfiled_tickets"]["expired"], [{"request_id": "c" * 32, "kind": "ticket", "title": "A title", "at": "2026-12-15T22:04:00Z"}])

    def test_quiet_when_everything_is_filed(self):
        self.assertEqual(doctor.check_unfiled_tickets(github({"waiting": [], "refused": []})), [])
        self.assertEqual(doctor.check_unfiled_tickets(github(None)), [])
        self.assertEqual(doctor.check_unfiled_tickets({"taken_at": "2026-12-14T23:00:00Z", "schedule_filing": {"tracker": ""}}), [])

    def test_never_on_a_founders_lane_and_registered(self):
        [f] = doctor.check_unfiled_tickets(github({"waiting": [], "refused": [{"request": "x", "rule": "no-tracker", "at": "t"}]}))
        _where, labels = schedroute.route(f.repo, f.ticket_body, "agents", lane=f.lane)
        self.assertFalse({"needs-owner", "needs-founder"} & set(labels))
        self.assertIn("unfiled_tickets", [name for name, _check in doctor.CHECKS])
        self.assertIn("unfiled_tickets", schedules.DOCTOR_CHECKS)
        self.assertIn("unfiled_tickets", doctor.CONTROL_REPO_CHECKS)


if __name__ == "__main__":
    unittest.main()
