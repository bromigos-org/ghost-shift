"""The shift doctor's `status_stale` check (docs/shift-doctor.md).

On 2026-12-14 no tick updated the Status issue or mirrored its feed from 15:16Z:
"Update the Status issue" warned `KeyError: 'repo'` or `RateLimited` on every
tick, a warning by design, so the ticks stayed green while the board showed
cards hours old. A feed older than 45 minutes with two or more good ticks after
it now files a ticket."""

import unittest
from datetime import datetime, timedelta, timezone

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import doctor, schedules

TAKEN = datetime(2026, 12, 14, 17, 25, tzinfo=timezone.utc)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def tick(number, minutes_ago, conclusion="success", status="completed"):
    return {"id": number, "created_at": iso(TAKEN - timedelta(minutes=minutes_ago)), "status": status, "conclusion": conclusion,
            "url": f"https://github.com/acme/agents/actions/runs/{number}"}


def check(made_minutes_ago, ticks):
    return doctor.check_status_stale({"org": "acme", "control_repo": "agents", "taken_at": iso(TAKEN),
                                      "status_generated_at": iso(TAKEN - timedelta(minutes=made_minutes_ago)) if made_minutes_ago is not None else None,
                                      "tick_runs": {"tick": list(ticks), "heartbeat": []}})


class StatusStale(unittest.TestCase):
    def test_a_fresh_feed_says_nothing(self):
        self.assertEqual(check(12, [tick(n, 10 * n) for n in range(1, 6)]), [])

    def test_the_morning_of_2026_12_14(self):
        """The feed of 15:16Z; good ticks at 15:30, 15:44, 16:00, 16:12, 16:26, 16:30 and 16:59."""
        ticks = [tick(1, 135), tick(2, 121), tick(3, 105), tick(4, 93), tick(5, 79), tick(6, 75), tick(7, 26),
                 tick(8, 0, conclusion=None, status="in_progress"), tick(9, 60, conclusion="cancelled")]
        (finding,) = check(129, ticks)
        self.assertEqual((finding.check, finding.severity, finding.action, finding.repo, finding.lane), ("status_stale", "block", "ticket", "agents", "coordinator"))
        self.assertIn("129 min before 2026-12-14T17:25:00Z; 6 tick runs finished successfully since", finding.summary)
        self.assertIn("https://github.com/acme/agents/actions/runs/7", finding.ticket_body)
        self.assertIn("## Done when", finding.ticket_body)
        self.assertEqual(finding.key, "status_stale:2026-12-14T15:16:00Z", "one stale spell, one ticket")

    def test_no_ticks_since_is_not_this_check(self):
        self.assertEqual(check(129, [tick(1, 140), tick(2, 20, conclusion="failure")]), [], "tick_gaps and heartbeat_failing say that")

    def test_nothing_read_says_nothing(self):
        self.assertEqual(check(None, [tick(1, 5), tick(2, 10)]), [])
        self.assertEqual(doctor.check_status_stale({"control_repo": "agents", "taken_at": iso(TAKEN), "status_generated_at": iso(TAKEN - timedelta(hours=3))}), [])

    def test_no_feed_read_while_ticks_run_is_said(self):
        """Nothing goes quiet: a feed that cannot be read is the same finding."""
        github = {"control_repo": "agents", "taken_at": iso(TAKEN), "status_generated_at": None, "status_unread": "none of the newest 8 ticks kept its status feed",
                  "tick_runs": {"tick": [tick(1, 5), tick(2, 20)]}}
        (finding,) = doctor.check_status_stale(github)
        self.assertEqual((finding.key, finding.severity), ("status_stale:unread-2026-12-14", "block"))
        self.assertIn("none of the newest 8 ticks kept its status feed", finding.summary)
        self.assertEqual(doctor.check_status_stale(dict(github, tick_runs={"tick": []})), [])

    def test_an_issue_github_no_longer_takes_is_said_by_itself(self):
        github = {"control_repo": "agents", "taken_at": iso(TAKEN), "status_generated_at": iso(TAKEN - timedelta(minutes=8)),
                  "status_issue_at": iso(TAKEN - timedelta(minutes=180)), "tick_runs": {"tick": [tick(n, 12 * n) for n in range(1, 10)]}}
        (finding,) = doctor.check_status_stale(github)
        self.assertEqual((finding.severity, finding.title), ("slow", "The Status issue is no longer updated"))
        self.assertIn("180 min before", finding.summary)
        self.assertEqual(doctor.check_status_stale(dict(github, status_issue_at=iso(TAKEN - timedelta(minutes=70)))), [], "once an hour is enough")
        self.assertEqual(doctor.check_status_stale(dict(github, status_issue_at=None)), [], "an issue of before this says no time")

    def test_it_is_registered(self):
        self.assertIn("status_stale", dict(doctor.CHECKS))
        self.assertIn("status_stale", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("status_stale", schedules.DOCTOR_CHECKS)


if __name__ == "__main__":
    unittest.main()
