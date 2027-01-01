"""Changes a later merge once undid without saying so, pinned where they are
wired in. #2525 (a unit-test runner change) was squashed from a tree that
predated #2463, #2472, #2475 and part of #2489, and dropped them all from main
on 2026-12-10 with every check green: each change's own tests went with it.
This module checks each change is still wired in. A change that drops one
on purpose updates this module and says so. No network."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

NOW = datetime(2026, 12, 10, 21, 0, tzinfo=timezone.utc)


def text(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


class TickKeepsEachCyclesPlan(unittest.TestCase):
    """#2463 (GS-393): the tick keeps each cycle's plan a day."""

    def test_the_tick_keeps_and_uploads_the_plan_for_a_day(self):
        tick = text(".github/workflows/tick.yml")
        self.assertIn('python3 scripts/cycle_plan.py "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/cycle-plan.json"', tick)
        upload = tick[tick.index("name: cycle-plan"):][:200]
        self.assertIn("retention-days: 1", upload)

    def test_the_kept_plan_never_holds_the_steps_token(self):
        import cycle_plan
        plan, _replaced, why = cycle_plan.checked('{"a": "tok-123456789"}', ("tok-123456789",))
        self.assertIsNone(plan)
        self.assertIn("own token", why)
        self.assertEqual(cycle_plan.checked('{"a": 1}')[0], {"a": 1})


class UiReviewFollowsItsOwnTickets(unittest.TestCase):
    """#2472 (GS-301): the UI review judges its done tickets,
    raises old open ones to the lead and never proposes a declined one again."""

    def test_the_schedule_job_reads_its_own_tickets(self):
        self.assertIn("from agentlib import ownfollow", text("scripts/schedule.py"))

    def test_follow_sorts_done_old_and_declined(self):
        from agentlib import ownfollow
        items = [
            {"ref": "ticket 1", "group": "completed", "updated_at": (NOW - timedelta(days=1)).isoformat(), "title": "done"},
            {"ref": "ticket 2", "group": "cancelled", "updated_at": (NOW - timedelta(days=1)).isoformat(), "title": "declined"},
            {"ref": "ticket 3", "group": "unstarted", "created_at": (NOW - timedelta(days=60)).isoformat(), "title": "old"},
        ]
        got = ownfollow.follow(items, NOW)
        self.assertEqual([r["ref"] for r in got["judge"]], ["ticket 1"])
        self.assertEqual([r["ref"] for r in got["declined"]], ["ticket 2"])
        self.assertEqual([r["ref"] for r in got["to_lead"]], ["ticket 3"])


class AlertNoticesFromEverySource(unittest.TestCase):
    """#2475: money and alert notices reach Slack from every
    source: the GitHub allowance, the shift doctor and the lab's alarms."""

    def test_plan_doctor_and_session_step_send_them(self):
        self.assertIn("alertevents.write_allowance", text("scripts/plan.py"))
        self.assertIn("from agentlib import alertevents", text("scripts/session_tick.py"))
        self.assertIn("from agentlib import alertevents", text("scripts/schedule.py"))

    def test_the_allowance_is_one_notice_a_window(self):
        from agentlib import alertevents
        reset = NOW + timedelta(minutes=40)
        record = alertevents.allowance_record(120, reset, "reserve")
        with tempfile.TemporaryDirectory() as folder:
            plan = os.path.join(folder, "plan.json")
            alertevents.write_allowance(plan, record)
            self.assertEqual(alertevents.read_allowance(plan), record)
        first = alertevents.allowance_events("acme", record, NOW)
        again = alertevents.allowance_events("acme", record, NOW + timedelta(minutes=10))
        self.assertTrue(first)
        self.assertEqual(first, again)


class SayWhenQueuedWorkResumes(unittest.TestCase):
    """#2489, the part #2525 dropped: the plan names the accounts
    whose rest ends at their own reading (`until_named`), and the feed says
    when queued work resumes from those only."""

    def test_the_plan_says_which_rests_a_reading_named(self):
        self.assertIn('"until_named"', text("scripts/agentlib/planner.py"))

    def test_the_feed_says_a_named_time_and_never_a_guess(self):
        from agentlib import feed
        at = NOW + timedelta(hours=2)
        stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(feed.resume_at({"1": stamp}, {"1"}, NOW), at)
        self.assertIsNone(feed.resume_at({"1": stamp}, set(), NOW))
        words = feed.plain_words("waiting", "queued", phrase="no Claude account is free for it", resumes="3:40 PM")
        self.assertIn("resumes at 3:40 PM", str(words))


if __name__ == "__main__":
    unittest.main()
