"""The shift doctor's `stalled_pulls` and `silent_waits` checks
(docs/shift-doctor.md), and the run's quiet watch that feeds the second
(agentlib/quietwatch.py). 2026-12-03: pull requests that conflicted or got
no checks were rebased by hand, and two ghost runs sat silent behind a
hidden prompt and a hung test."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from fake_github import NOW  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import doctor, quietwatch, schedules

TAKEN = datetime(2026, 12, 3, 6, 0, tzinfo=timezone.utc)
SHA = "a" * 40


def conflicting(number=12, ghost=True, stuck=False, behind=4, repo="app"):
    return {"repo": repo, "number": number, "title": "Fix the thing", "url": f"https://github.com/acme/{repo}/pull/{number}", "head_sha": SHA,
            "base": "main", "behind_by": behind, "ghost": ghost, "author": "acme-bot[bot]" if ghost else "alice", "stuck": stuck}


def no_checks(number=20, minutes=45.0, head_ref="agent/issue-9", same_repo=True, behind=2):
    return {"repo": "app", "number": number, "title": "Docs", "url": f"https://github.com/acme/app/pull/{number}", "head_sha": SHA,
            "minutes": minutes, "same_repo": same_repo, "auto_merge": False, "draft": False, "base": "main", "head_ref": head_ref,
            "author": "acme-bot[bot]", "behind_by": behind}


class StalledPulls(unittest.TestCase):
    def test_a_conflicting_ghost_pull_request_is_one_finding_naming_why_and_its_fix_path(self):
        (f,) = doctor.check_stalled_pulls({"stalled_pulls": [conflicting()]})
        self.assertEqual((f.key, f.check, f.action, f.repo), ("stalled:app#12", "stalled_pulls", "none", "app"))
        self.assertIn("conflicting with `main`, behind `main` by 4 commit(s)", f.title)
        self.assertIn("`conflict` fix round", f.evidence[1])
        self.assertEqual(f.facts["whose"], "ghost")

    def test_someone_elses_goes_to_the_report_and_a_stuck_ghosts_is_the_leads(self):
        other, stuck = doctor.check_stalled_pulls({"stalled_pulls": [conflicting(13, ghost=False), conflicting(14, stuck=True)]})
        self.assertEqual(other.facts["whose"], "other")
        self.assertIn("not a ghost: in the shift report", other.evidence[1])
        self.assertIn("the lead's to move", stuck.evidence[1])

    def test_no_checks_for_over_thirty_minutes_counts_and_a_fresher_one_does_not(self):
        found = doctor.check_stalled_pulls({"no_checks": [no_checks(20, 45.0), no_checks(21, 12.0), no_checks(22, 50.0, head_ref="feature/x")]})
        self.assertEqual([f.key for f in found], ["stalled:app#20", "stalled:app#22"])
        self.assertIn("no check run for its head for 45 min, behind `main` by 2 commit(s)", found[0].title)
        self.assertEqual([f.facts["whose"] for f in found], ["ghost", "other"])

    def test_one_finding_per_pull_request_even_when_both_lists_name_it(self):
        found = doctor.check_stalled_pulls({"stalled_pulls": [conflicting(20)], "no_checks": [no_checks(20)]})
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].facts["kind"], "conflict")

    def test_the_summary_counts_them(self):
        found = doctor.check_stalled_pulls({"stalled_pulls": [conflicting(12), conflicting(13, ghost=False)], "no_checks": [no_checks(20)]})
        self.assertEqual(doctor.stalled_count(found), "Stalled pull requests: 3 (2 ghosts', 1 others').")
        self.assertIn("Stalled pull requests: 3", doctor.render_receipt(found, "act", {}, []))
        self.assertIn("Stalled pull requests: 3", doctor.render_issue({}, found, "act", "", []))
        self.assertIn("Stalled pull requests: 3", doctor.render_report({"new": found, "changed": [], "cleared": []}, found, "act")[0])
        self.assertEqual(doctor.stalled_count([]), "")

    def test_it_is_a_known_check(self):
        self.assertIn("stalled_pulls", [name for name, _ in doctor.CHECKS])
        self.assertIn("stalled_pulls", schedules.DOCTOR_CHECKS)
        self.assertIn("silent_waits", schedules.DOCTOR_CHECKS)


class TheCollector(unittest.TestCase):
    def test_conflicting_pull_requests_with_their_behind_count_and_whose(self):
        gh = mock.Mock()
        gh.open_pulls.return_value = [{"number": 12, "updated_at": "2026-12-03T05:00:00Z"}, {"number": 13, "updated_at": "2026-12-03T04:00:00Z"}]

        def pull(org, repo, number):
            head = {"sha": SHA, "ref": "agent/issue-7" if number == 12 else "feature/x", "repo": {"full_name": "acme/app"}}
            return {"number": number, "mergeable": number == 13, "title": "t", "html_url": "u", "head": head, "base": {"ref": "main"},
                    "user": {"login": "acme-bot[bot]"}, "labels": [{"name": "agent-stuck"}], "draft": False}
        gh.pull.side_effect = pull
        gh.get.return_value = {"behind_by": 6, "ahead_by": 1}
        collector = doctor_steps.Collector(gh, "acme", [{"name": "app"}], TAKEN, stuck_label="agent-stuck")
        (found,) = collector.stalled_pulls()
        self.assertEqual((found["number"], found["behind_by"], found["ghost"], found["stuck"]), (12, 6, True, True))
        self.assertEqual(gh.get.call_args[0][0], f"repos/acme/app/compare/main...{SHA}")
        # The open list is read once a run, whoever asks for it.
        collector.open_pulls("app")
        self.assertEqual(gh.open_pulls.call_count, 1)

    def test_reads_are_capped_and_say_so(self):
        gh = mock.Mock()
        gh.open_pulls.return_value = [{"number": n, "updated_at": f"2026-12-0{1 + n % 3}T00:00:00Z"} for n in range(1, doctor_steps.MAX_STALL_READS + 10)]
        gh.pull.return_value = {"mergeable": True}
        collector = doctor_steps.Collector(gh, "acme", [{"name": "app"}], TAKEN)
        self.assertEqual(collector.stalled_pulls(), [])
        self.assertEqual(gh.pull.call_count, doctor_steps.MAX_STALL_READS)
        self.assertTrue(any("stalled pull requests" in p for p in collector.problems))


class SilentWaits(unittest.TestCase):
    def lab(self, *items):
        return {"quiet_runs": {"schema": 1, "limit_minutes": 15, "items": list(items)}}

    def test_a_quiet_run_is_a_finding_with_its_step(self):
        item = {"run": "4702.1", "kind": "fleet_task", "purpose": "author", "phase": "author", "step": "shell: npm test -- --watch",
                "quiet_minutes": 22, "reported_at": "2026-12-03T05:59:30Z"}
        (f,) = doctor.check_silent_waits({"org": "acme", "control_repo": "agents"}, self.lab(item))
        self.assertEqual((f.key, f.check, f.severity, f.repo), ("silent:4702.1", "silent_waits", "slow", "agents"))
        self.assertIn("printed nothing for 22 min", f.evidence[0])
        self.assertIn("`shell: npm test -- --watch`", f.evidence[0])
        self.assertIn("https://github.com/acme/agents/actions/runs/4702", f.evidence[0])
        self.assertIn("silent_waits", doctor.CONTROL_REPO_CHECKS)

    def test_a_scheduled_job_and_odd_records(self):
        found = doctor.check_silent_waits({}, self.lab({"run": "9.2", "kind": "schedule", "step": "", "quiet_minutes": 16},
                                                       {"run": "x", "quiet_minutes": 30}, {"run": "1.1", "quiet_minutes": "30"}))
        self.assertEqual([f.key for f in found], ["silent:9.2"])
        self.assertIn("a scheduled job", found[0].title)
        self.assertIn("no step seen yet", found[0].evidence[0])
        self.assertEqual(doctor.check_silent_waits({}, None), [])
        self.assertEqual(doctor.check_silent_waits({}, {"quiet_runs": {"schema": 2}}), [])


class FakeProcess:
    def __init__(self):
        self.running = True

    def poll(self):
        return None if self.running else 0


class QuietWatch(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.sent = []
        self.watch = quietwatch.QuietWatch({"url": "http://broker:8083", "grant": "g" * 43}, "author", post=self.sent.append,
                                           clock=lambda: self.now)

    def test_quiet_past_the_limit_while_alive_is_reported_with_the_step_and_output_clears_it(self):
        process = FakeProcess()
        self.watch.attach(process)
        self.watch.see({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash",
                                                                      "input": {"command": "pytest -x", "description": "Run the tests"}}]}})
        self.now += 14 * 60
        self.watch.tick()
        self.assertEqual(self.sent, [], "under the limit")
        self.now += 2 * 60
        self.watch.tick()
        self.assertEqual(self.sent, [{"quiet_seconds": 16 * 60, "step": "Bash: Run the tests", "phase": "author"}])
        self.watch.see({"type": "user"})
        self.assertEqual(self.sent[-1]["quiet_seconds"], 0, "output again is said once")
        self.now += 20 * 60
        process.running = False
        self.watch.tick()
        self.assertEqual(len(self.sent), 2, "an ended process is not quiet")

    def test_transcript_lines_feed_it_without_a_process(self):
        self.watch.start()
        try:
            self.watch.add({"kind": "run", "tool": "shell", "text": "npm test -- --watch"})
            self.now += 16 * 60
            self.watch.tick()
            self.assertEqual(self.sent[-1]["step"], "shell: npm test -- --watch")
        finally:
            self.watch.close()
        self.now += 16 * 60
        self.watch.tick()
        self.assertEqual(len(self.sent), 1, "closed: the engine is over")

    def test_steps_of_each_engine_and_no_grant_no_watch(self):
        self.assertEqual(quietwatch.step_of({"type": "item.started", "item": {"type": "command_execution", "command": "cargo test"}}), "command: cargo test")
        self.assertEqual(quietwatch.step_of({"type": "tool_use", "part": {"tool": "bash", "state": {"input": {"command": "make"}}}}), "bash: make")
        self.assertEqual(quietwatch.step_of({"type": "result"}), "")
        idle = quietwatch.QuietWatch(None, "author")
        self.assertIsNone(idle._thread)
        idle.start().close()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "grant.json")
            with open(path, "w") as handle:
                json.dump({"url": "http://broker.agent-broker:8083", "grant": "A" * 43, "expires_at": 1}, handle)
            self.assertEqual(quietwatch.load_grant(path), {"url": "http://broker.agent-broker:8083", "grant": "A" * 43})
            with open(path, "w") as handle:
                json.dump({"url": "file:///etc", "grant": "A" * 43}, handle)
            self.assertIsNone(quietwatch.load_grant(path))
        self.assertIsNone(quietwatch.load_grant("/nonexistent"))

    def test_a_secret_in_the_step_is_scrubbed(self):
        self.watch.attach(FakeProcess())
        self.watch.see({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash",
                                                                      "input": {"command": "curl -H 'Authorization: Bearer ghp_" + "x" * 36 + "' api"}}]}})
        self.assertNotIn("ghp_" + "x" * 36, self.watch.step)


if __name__ == "__main__":
    unittest.main()
