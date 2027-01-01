"""The shift doctor's `stalled_pulls` and `silent_waits` checks
(docs/shift-doctor.md), and the run's quiet watch that feeds the second
(agentlib/quietwatch.py). 2026-12-03: pull requests that conflicted or got
no checks were rebased by hand, and two ghost runs sat silent behind a
hidden prompt and a hung test."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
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


def idle(number=30, days=9, head_ref="feature/lore", same_repo=True, draft=False, repo="app"):
    return {"repo": repo, "number": number, "title": "Lore: proposed canon", "url": f"https://github.com/acme/{repo}/pull/{number}", "head_sha": SHA,
            "head_ref": head_ref, "same_repo": same_repo, "author": "alice", "draft": draft,
            "updated_at": (TAKEN - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")}


class IdlePulls(unittest.TestCase):
    """ticket 153: open pull requests nobody moved for days."""

    def test_one_idle_past_the_set_days_is_flagged_and_a_fresh_one_is_not(self):
        github = {"taken_at": TAKEN.isoformat(), "idle_pulls": [idle(30, days=doctor.IDLE_PULL_DAYS + 4), idle(31, days=1)]}
        (f,) = doctor.check_stalled_pulls(github)
        self.assertEqual((f.key, f.check, f.severity, f.facts["kind"], f.facts["whose"]), ("stalled:app#30", "stalled_pulls", "slow", "idle", "other"))
        self.assertIn(f"no update for {doctor.IDLE_PULL_DAYS + 4} days", f.title)
        self.assertIn("close it with a reason", " ".join(f.evidence))

    def test_a_ghosts_idle_pull_request_says_so_and_one_finding_per_pull_request(self):
        github = {"taken_at": TAKEN.isoformat(), "stalled_pulls": [conflicting(number=30)],
                  "idle_pulls": [idle(30), idle(32, head_ref="agent/issue-9", draft=True)]}
        found = {f.key: f for f in doctor.check_stalled_pulls(github)}
        self.assertEqual(set(found), {"stalled:app#30", "stalled:app#32"})
        self.assertEqual(found["stalled:app#30"].facts["kind"], "conflict")
        self.assertEqual((found["stalled:app#32"].facts["kind"], found["stalled:app#32"].facts["whose"]), ("idle", "ghost"))
        self.assertIn("(a draft)", found["stalled:app#32"].title)
        self.assertIn("Stalled pull requests: 2 (2 ghosts', 0 others').", doctor.stalled_count(list(found.values())))

    def test_no_time_of_the_run_no_finding(self):
        self.assertEqual(doctor.check_stalled_pulls({"idle_pulls": [idle()]}), [])


class TheCollector(unittest.TestCase):
    def test_conflicting_pull_requests_with_their_behind_count_and_whose(self):
        gh = mock.Mock()
        gh.open_pulls.return_value = [
            {"number": n, "title": "t", "html_url": "u", "head": {"sha": SHA, "ref": ref, "repo": {"full_name": "acme/app"}}, "base": {"ref": "main"},
             "user": {"login": "acme-bot[bot]"}, "labels": [{"name": "agent-stuck"}], "draft": False, "updated_at": f"2026-12-03T0{n - 9}:00:00Z"}
            for n, ref in ((12, "agent/issue-7"), (13, "feature/x"))]
        gh.pull_conflicts.return_value = {12: "CONFLICTING", 13: "MERGEABLE"}
        gh.behind_many.return_value = {("main", SHA): 6}
        collector = doctor_steps.Collector(gh, "acme", [{"name": "app"}], TAKEN, stuck_label="agent-stuck")
        (found,) = collector.stalled_pulls()
        self.assertEqual((found["number"], found["behind_by"], found["ghost"], found["stuck"]), (12, 6, True, True))
        gh.behind_many.assert_called_once_with("acme", "app", [("main", SHA)])
        self.assertEqual((gh.pull.call_count, gh.get.call_count), (0, 0), "no call of its own for a pull request")
        # The open list is read once a run, whoever asks for it.
        collector.open_pulls("app")
        self.assertEqual(gh.open_pulls.call_count, 1)

    def test_idle_pull_requests_come_from_the_open_lists_with_no_call_of_their_own(self):
        gh = mock.Mock()
        old = (TAKEN - timedelta(days=doctor.IDLE_PULL_DAYS + 1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        gh.open_pulls.return_value = [
            {"number": 40, "updated_at": old, "title": "Lore", "html_url": "u40", "user": {"login": "alice"}, "draft": False,
             "head": {"sha": SHA, "ref": "lore", "repo": {"full_name": "acme/app"}}},
            {"number": 41, "updated_at": "2026-12-03T05:00:00Z", "head": {"sha": SHA}}]
        collector = doctor_steps.Collector(gh, "acme", [{"name": "app"}], TAKEN)
        (found,) = collector.idle_pulls()
        self.assertEqual((found["repo"], found["number"], found["head_ref"], found["same_repo"], found["author"]), ("app", 40, "lore", True, "alice"))
        collector.idle_pulls()
        self.assertEqual((gh.open_pulls.call_count, gh.pull.call_count, gh.get.call_count), (1, 0, 0))

    def test_what_github_does_not_know_yet_is_asked_again_and_never_taken_for_no_conflict(self):
        gh, waited = mock.Mock(), []
        gh.open_pulls.side_effect = lambda _org, name: [{"number": n, "head": {"sha": SHA}, "base": {"ref": "main"}} for n in (1, 2)] if name != "none" else []
        answers = {"app": [{1: "UNKNOWN", 2: "MERGEABLE"}, {1: "CONFLICTING", 2: "MERGEABLE"}], "lib": [{1: "UNKNOWN", 2: "MERGEABLE"}] * 9}
        gh.pull_conflicts.side_effect = lambda _org, name: answers[name].pop(0)
        gh.behind_many.return_value = {}
        collector = doctor_steps.Collector(gh, "acme", [{"name": n} for n in ("app", "lib", "none")], TAKEN)
        collector.wait = waited.append
        (found,) = collector.stalled_pulls()
        self.assertEqual((found["repo"], found["number"], found["behind_by"]), ("app", 1, None))
        self.assertEqual([c.args[1] for c in gh.pull_conflicts.call_args_list], ["app", "lib", "app", "lib", "lib"])
        self.assertEqual(len(waited), doctor_steps.CONFLICT_ASKS - 1)
        self.assertEqual(collector.beyond["keys"], ["stalled:lib#1"])
        self.assertTrue(any("whether 1 open pull requests conflict isn't known" in p for p in collector.problems), collector.problems)

    def test_a_conflict_list_that_failed_says_so_and_holds_the_check(self):
        gh = mock.Mock()
        gh.open_pulls.return_value = [{"number": 1, "head": {"sha": SHA}, "base": {"ref": "main"}}]
        gh.pull_conflicts.side_effect = doctor_steps.GitHubError(502, "POST", "graphql", "Bad gateway")
        collector = doctor_steps.Collector(gh, "acme", [{"name": "app"}], TAKEN)
        self.assertEqual(collector.stalled_pulls(), [])
        self.assertEqual(collector.unread_checks, {"stalled_pulls"})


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
