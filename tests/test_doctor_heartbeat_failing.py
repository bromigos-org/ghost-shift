"""The shift doctor's `heartbeat_failing` check (docs/shift-doctor.md).

On 2026-12-10 a beat's own dispatch of the next one met five 500s at 17:02Z,
and every restart by the tick keeper failed in "Beat" ("the events App
may not start this workflow"): no tick for five hours, and 65 such failures on
12-08 and 12-09, with nothing in the doctor's report but gaps. Two or more
failed beats in a row, or no tick completed for 30 minutes, now file a ticket
with the failing step and its error line."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fake_github import NOW  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import doctor, schedules, standards

TAKEN = datetime(2026, 12, 10, 22, 30, tzinfo=timezone.utc)
ERROR = "example-lab-events[bot] may not start this workflow (allowed_actors in business.yml)."
FAILED = {"id": 48601978792, "url": "https://github.com/acme/agents/actions/runs/48601978792", "job": "Beat",
          "step": "Start the tick, wait, start the next beat", "error": ERROR}


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def run(number, minutes_ago, conclusion="success", status="completed", length=1):
    start = TAKEN - timedelta(minutes=minutes_ago)
    return {"id": number, "created_at": iso(start), "updated_at": iso(start + timedelta(minutes=length)), "event": "workflow_dispatch",
            "url": f"https://github.com/acme/agents/actions/runs/{number}", "by": "github-actions[bot]", "by_type": "Bot",
            "status": status, "conclusion": conclusion}


def check(ticks, beats, failed=None):
    return doctor.check_heartbeat_failing({"org": "acme", "control_repo": "agents", "taken_at": iso(TAKEN),
                                           "tick_runs": {"tick": list(ticks), "heartbeat": list(beats), "heartbeat_failed": failed}})


class HeartbeatFailing(unittest.TestCase):
    def test_a_ticking_chain_says_nothing(self):
        ticks = [run(n, 10 * n) for n in range(1, 6)]
        beats = [run(100 + n, 10 * n + 1, length=10) for n in range(1, 6)] + [run(99, 3, conclusion="cancelled")]
        self.assertEqual(check(ticks, beats), [])

    def test_the_afternoon_of_2026_12_10(self):
        """The last tick at 17:02Z; beats every 15 minutes since, each failed."""
        ticks = [run(1, 330), run(2, 340)]
        beats = [run(200 + n, 15 * n + 5, conclusion="failure") for n in range(21)] + [run(150, 328, conclusion="failure", length=13)]
        (finding,) = check(ticks, beats, FAILED)
        self.assertEqual((finding.check, finding.severity, finding.action, finding.repo), ("heartbeat_failing", "block", "ticket", "agents"))
        self.assertIn("22 heartbeat runs failed in a row since", finding.summary)
        self.assertIn("no tick completed for 329 min", finding.summary)
        self.assertIn(f"Failing step: Beat / Start the tick, wait, start the next beat: {ERROR}", finding.summary)
        self.assertIn(ERROR, finding.ticket_body)
        self.assertIn("gh workflow run heartbeat.yml", finding.ticket_body)
        self.assertIn("## Done when", finding.ticket_body)
        self.assertTrue(finding.ticket_title.startswith("The heartbeat fails, so the tick has stopped: example-lab-events[bot]"))
        self.assertEqual(finding.key, "heartbeat_failing:150", "keyed by the streak's first failure: one outage, one ticket")
        # The next run of the doctor, one more failure later: the same finding, the same ticket.
        again = check(ticks, beats + [run(300, 1, conclusion="failure")], FAILED)[0]
        self.assertEqual(again.key, finding.key)

    def test_two_failed_beats_in_a_row_while_ticks_still_run(self):
        ticks = [run(n, 5 * n) for n in range(1, 4)]
        (finding,) = check(ticks, [run(10, 4, conclusion="failure"), run(11, 20, conclusion="timed_out"), run(12, 40)])
        self.assertIn("2 heartbeat runs failed in a row", finding.summary)
        self.assertNotIn("no tick completed", finding.summary)
        self.assertEqual(check(ticks, [run(10, 4, conclusion="failure"), run(12, 40)]), [], "one failure is not a streak")
        # A restart cancelled behind a live chain neither breaks nor makes a streak.
        (finding,) = check(ticks, [run(10, 4, conclusion="failure"), run(13, 10, conclusion="cancelled"), run(11, 20, conclusion="failure")])
        self.assertIn("2 heartbeat runs failed in a row", finding.summary)

    def test_no_tick_completed_for_half_an_hour(self):
        beats = [run(10, 40, length=60, status="in_progress", conclusion=None)]
        (finding,) = check([run(1, 45), run(2, 35, conclusion="failure")], beats)
        self.assertIn("no tick completed for 44 min", finding.summary)
        self.assertEqual(check([run(1, 25)], beats), [], "within 30 minutes")

    def test_nothing_to_read_is_no_finding(self):
        self.assertEqual(doctor.check_heartbeat_failing({"control_repo": "agents", "taken_at": iso(TAKEN)}), [])
        self.assertEqual(doctor.check_heartbeat_failing({"control_repo": "agents", "taken_at": iso(TAKEN), "tick_runs": {}}), [])
        self.assertEqual(check([], []), [], "a lab with no runs in the day is not this finding")

    def test_it_is_a_check_a_schedule_may_list_and_a_fleet_check(self):
        self.assertIn("heartbeat_failing", dict(doctor.CHECKS))
        self.assertIn("heartbeat_failing", schedules.DOCTOR_CHECKS)
        self.assertIn("heartbeat_failing", standards.FLEET_CHECKS)

    def test_the_error_line_skips_the_runners_exit_code(self):
        notes = [{"annotation_level": "failure", "message": "Process completed with exit code 1."},
                 {"annotation_level": "warning", "message": "a warning"}, {"annotation_level": "failure", "message": ERROR + "\n  more"}]
        self.assertEqual(doctor.beat_error_line(notes), ERROR + " more")
        self.assertEqual(doctor.beat_error_line(notes[:1]), "Process completed with exit code 1.")
        self.assertEqual(doctor.beat_error_line([]), "")


class TheCollector(unittest.TestCase):
    def test_the_newest_failed_beat_is_read_with_its_step_and_error(self):
        gh = mock.Mock()

        def paginate(path, params=None, key=None, max_pages=50):
            if path.endswith("/tick.yml/runs"):
                return [{"id": 1, "created_at": "2026-12-10T17:02:00Z", "status": "completed", "conclusion": "success"}]
            if path.endswith("/heartbeat.yml/runs"):
                return [{"id": 7, "created_at": "2026-12-10T22:19:15Z", "status": "completed", "conclusion": "failure", "html_url": "u7"},
                        {"id": 8, "created_at": "2026-12-10T22:25:00Z", "status": "completed", "conclusion": "cancelled", "html_url": "u8"}]
            if path.endswith("/runs/7/jobs"):
                return [{"id": 70, "name": "Beat", "conclusion": "failure",
                         "steps": [{"name": "Check out", "conclusion": "success"}, {"name": "Start the tick, wait, start the next beat", "conclusion": "failure"}]}]
            if path.endswith("/check-runs/70/annotations"):
                return [{"annotation_level": "failure", "message": ERROR}, {"annotation_level": "failure", "message": "Process completed with exit code 1."}]
            raise AssertionError(path)
        gh.paginate.side_effect = paginate
        found = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="agents").tick_runs()
        self.assertEqual(found["heartbeat_failed"], {"id": 7, "url": "u7", "job": "Beat", "step": "Start the tick, wait, start the next beat", "error": ERROR})


if __name__ == "__main__":
    unittest.main()
