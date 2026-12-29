"""The shift doctor's `lost_runs` check: starts in the Runs ledger that no
work run followed (a dispatch GitHub took no run for). No network."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # (puts scripts/ on the path)
import doctor as doctor_steps
from agentlib import doctor, markers, schedules

TAKEN = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


class LostRuns(unittest.TestCase):
    LOST = [{"repo": "brodec", "issue": 740, "kind": "start", "run": 48270000001, "at": "2026-12-09T09:26:45Z"},
            {"repo": "agents", "issue": 1141, "kind": "handover", "run": 47876416710, "at": "2026-12-09T08:14:51Z"}]

    def test_one_ticket_a_day_in_the_control_repository(self):
        (found,) = doctor.check_lost_runs({"lost_starts": self.LOST, "org": "acme", "control_repo": "agents", "taken_at": "2026-12-09T12:00:00Z"})
        self.assertEqual((found.key, found.check, found.action, found.repo, found.facts), ("lost_runs:2026-12-09", "lost_runs", "ticket", "agents", {"day": "2026-12-09"}))
        self.assertIn("2 start(s)", found.summary)
        self.assertIn("first at 2026-12-09T08:14:51Z", found.summary)
        self.assertIn("control#1141: handover at 2026-12-09T08:14:51Z by [run 47876416710](https://github.com/acme/agents/actions/runs/47876416710)", found.ticket_body)

    def test_nothing_when_every_start_got_a_run(self):
        self.assertEqual(doctor.check_lost_runs({"lost_starts": []}), [])
        self.assertEqual(doctor.check_lost_runs({}), [])
        self.assertEqual(doctor.check_lost_runs({"lost_starts": ["junk", {"repo": "", "at": "x"}]}), [])

    def test_it_is_a_check_the_doctor_runs_and_files_in_the_control_repository(self):
        self.assertIn("lost_runs", dict(doctor.CHECKS))
        self.assertIn("lost_runs", schedules.DOCTOR_CHECKS)
        self.assertIn("lost_runs", doctor.CONTROL_REPO_CHECKS)


class TheCollector(unittest.TestCase):
    def collect(self, lines, runs):
        collector = doctor_steps.Collector(mock.Mock(), "acme", [], TAKEN, control_repo="agents")
        with mock.patch.object(collector, "ledger", lambda *a, **k: lines), mock.patch.object(collector, "window_runs", lambda repo: runs):
            return collector.lost_starts()

    def line(self, kind, repo, issue, at, epoch=fx.EPOCH):
        return fx.started(repo, issue, epoch=epoch, kind=kind, at=markers.iso(at))

    def work_run(self, name, at):
        return {"id": 9, "display_title": name, "created_at": markers.iso(at), "status": "completed"}

    def test_a_start_with_no_work_run_after_it_is_lost(self):
        at = TAKEN - timedelta(hours=3)
        lines = [self.line("start", "app", 7, at), self.line("start", "app", 8, at), self.line("handover", "app", 9, at),
                 # Taken back by a cancel line: its dispatch failed and said so.
                 self.line("start", "app", 10, at, epoch="20261209T080000Z"), self.line("cancel", "app", 10, at + timedelta(minutes=1), epoch="20261209T080000Z"),
                 # Too recent to judge.
                 self.line("start", "app", 11, TAKEN - timedelta(minutes=5)),
                 # Older than the oldest run read: not judged.
                 self.line("start", "app", 12, TAKEN - timedelta(hours=10))]
        runs = [self.work_run("work app#7 new a1", at + timedelta(seconds=20)), self.work_run("work app#9 new a2", at + timedelta(minutes=12)),
                self.work_run("tick", TAKEN - timedelta(hours=6)),
                # app#8's run came hours later: that is another start's.
                self.work_run("work app#8 new a1", at + timedelta(hours=2))]
        found = self.collect(lines, runs)
        self.assertEqual([(l["repo"], l["issue"], l["kind"]) for l in found], [("app", 8, "start")])
        self.assertEqual(found[0]["at"], markers.iso(at))
        self.assertEqual(self.collect(lines, []), [], "no runs read: nothing is judged")


if __name__ == "__main__":
    unittest.main()
