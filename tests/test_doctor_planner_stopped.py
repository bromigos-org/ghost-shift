"""The shift doctor's `planner_stopped` check and the planner watch
(docs/shift-doctor.md, "When the planner stops"; ticket 428, control#2301).

On 2026-12-01 the sandbox company's planner had not finished a cycle since
22:37 Pacific the night before, and its wake-up job had failed three times in
a row; nothing said so. The doctor now says, for its company, when the planner
last finished a cycle and when its wake-up job last succeeded; one finding
when either is older than the company's limit (three missed cycles unless
business.yml says otherwise), naming which stopped and its last error line;
it clears when the planner runs again; a company paused on purpose shows as
paused. The planner watch runs the same check on its own schedule (the doctor
is started by the planner) and files and closes the stop's one ticket."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
import planner_watch
from agentlib import config, doctor, schedules
from agentlib.github import GitHubError

# 2026-12-01 09:00 Pacific: the morning it was found.
TAKEN = datetime(2026, 12, 1, 17, 0, tzinfo=timezone.utc)
TICK_ERROR = "KeyError: 'groom' (scripts/plan.py)"
BEAT_ERROR = "example-events[bot] may not start this workflow (allowed_actors in business.yml)."


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def run(number, minutes_ago, conclusion="success", status="completed", length=1, event="workflow_dispatch"):
    start = TAKEN - timedelta(minutes=minutes_ago)
    return {"id": number, "created_at": iso(start), "updated_at": iso(start + timedelta(minutes=length)), "event": event,
            "url": f"https://github.com/acme/control/actions/runs/{number}", "by": "github-actions[bot]", "by_type": "Bot",
            "status": status, "conclusion": conclusion}


def ticking(n=6):
    """A planner that runs: a tick and a beat every ten minutes."""
    return [run(n_, 10 * n_ - 5) for n_ in range(1, n + 1)], [run(100 + n_, 10 * n_, length=10) for n_ in range(1, n + 1)]


def failure(part, number, minutes_ago, error, step):
    return {"id": number, "url": f"https://github.com/acme/control/actions/runs/{number}", "at": iso(TAKEN - timedelta(minutes=minutes_ago)),
            "conclusion": "failure", "job": "Tick" if part == "tick" else "Beat", "step": step, "error": error}


def data(ticks, beats, failed=None, workflows=None, enabled="true", cycle=10, cycles=3):
    return {"org": "acme", "control_repo": "control", "taken_at": iso(TAKEN),
            "tick_runs": {"from": iso(TAKEN - timedelta(hours=24)), "tick": list(ticks), "heartbeat": list(beats)},
            "planner": {"cycle_minutes": cycle, "limit_cycles": cycles, "enabled": enabled,
                        "workflows": workflows if workflows is not None else {"tick": {"state": "active"}, "heartbeat": {"state": "active"}},
                        "failed": failed or {}}}


def check(*args, **kwargs):
    return doctor.check_planner_stopped(data(*args, **kwargs))


class PlannerStopped(unittest.TestCase):
    def test_a_running_planner_is_reported_with_both_times(self):
        ticks, beats = ticking()
        (finding,) = check(ticks, beats)
        self.assertEqual((finding.key, finding.check, finding.severity, finding.action), ("planner_stopped:status", "planner_stopped", "info", "none"))
        self.assertEqual(finding.title, "The planner runs")
        self.assertIn("The planner (the tick) last finished a cycle at 2026-12-01T16:56:00Z (4 min ago)", finding.summary)
        self.assertIn("The wake-up job (the heartbeat) last succeeded at 2026-12-01T17:00:00Z (0 min ago)", finding.summary)
        self.assertIn("the limit is 30 min: 3 missed cycles of 10 min", finding.summary)
        # The same facts every hour while it runs: no new write-up for the times alone.
        later = check([run(1, 3)] + ticks, beats)[0]
        self.assertEqual(later.fingerprint, finding.fingerprint)

    def test_the_planner_alone_stopped(self):
        """Ticks fail in Plan from 50 minutes ago; the heartbeat still beats."""
        _ticks, beats = ticking()
        ticks = [run(1, 5, "failure"), run(2, 15, "failure"), run(3, 25, "failure"), run(4, 35, "failure"), run(5, 52)]
        failed = {"tick": failure("tick", 1, 5, TICK_ERROR, "Plan"), "heartbeat": None}
        (finding,) = check(ticks, beats, failed)
        self.assertEqual((finding.key, finding.severity, finding.action, finding.repo), ("planner_stopped:stopped", "block", "none", "control"))
        self.assertEqual(finding.title, "The planner has stopped")
        self.assertEqual(finding.facts["stopped"], ["planner"], "says which of the two stopped")
        self.assertIn("The planner (the tick) stopped: 51 min, over the limit of 30 min (3 missed cycles of 10 min)", finding.summary)
        self.assertIn(f"failed in Tick / Plan: {TICK_ERROR}", finding.summary, "the last error line")
        self.assertTrue(any("The wake-up job (the heartbeat) last succeeded" in line for line in finding.evidence), "the other part's time too")
        self.assertIn(TICK_ERROR, finding.ticket_body)
        self.assertIn("## Done when", finding.ticket_body)
        self.assertTrue(finding.ticket_title.startswith("The planner has stopped: nothing for 51 min"))

    def test_the_wake_up_job_alone_stopped(self):
        """The heartbeat failed three times in a row; ticks still run from tick.yml's own schedule."""
        ticks = [run(n, 10 * n - 3, event="schedule") for n in range(1, 6)]
        beats = [run(201, 20, "failure"), run(202, 35, "failure"), run(203, 50, "failure"), run(204, 70, length=10)]
        failed = {"tick": None, "heartbeat": failure("heartbeat", 201, 20, BEAT_ERROR, "Start the tick, wait, start the next beat")}
        (finding,) = check(ticks, beats, failed)
        self.assertEqual(finding.title, "The planner's wake-up job has stopped")
        self.assertEqual(finding.facts["stopped"], ["wakeup"])
        self.assertIn("The wake-up job (the heartbeat) stopped: 60 min", finding.summary)
        self.assertIn(f"failed in Beat / Start the tick, wait, start the next beat: {BEAT_ERROR}", finding.summary)
        self.assertTrue(any(line.startswith("The planner (the tick) last finished a cycle at") for line in finding.evidence))

    def test_the_morning_of_2026_12_01_both_stopped(self):
        """No cycle since 06:37Z (22:37 Pacific); the wake-up job failed three times."""
        ticks = [run(1, 623)]
        beats = [run(301, 120, "failure"), run(302, 240, "failure"), run(303, 400, "failure"), run(304, 630, length=10)]
        failed = {"tick": None, "heartbeat": failure("heartbeat", 301, 120, BEAT_ERROR, "Beat")}
        (finding,) = check(ticks, beats, failed)
        self.assertEqual(finding.title, "The planner and its wake-up job have stopped")
        self.assertEqual(finding.facts["stopped"], ["planner", "wakeup"])
        self.assertIn("No run of it failed in the runs read", finding.summary, "the planner's runs stopped starting: no error to quote")
        self.assertIn(BEAT_ERROR, finding.summary)
        # Still stopped an hour later, with nothing new: the same facts, so no second ticket.
        again = doctor.check_planner_stopped({**data(ticks, beats, failed), "taken_at": iso(TAKEN + timedelta(hours=1))})[0]
        self.assertEqual(again.fingerprint, finding.fingerprint)

    def test_the_limit_is_the_companys_own(self):
        ticks = [run(1, 41), run(2, 51)]
        _t, beats = ticking()
        self.assertEqual(check(ticks, beats)[0].key, "planner_stopped:stopped", "3 cycles of 10 min: 40 min is a stop")
        self.assertEqual(check(ticks, beats, cycles=5)[0].key, "planner_stopped:status", "5 cycles of 10 min: not yet")
        self.assertEqual(check(ticks, beats, cycle=15)[0].key, "planner_stopped:status", "3 cycles of 15 min: not yet")
        self.assertIn("the limit is 50 min: 5 missed cycles of 10 min", check(ticks, beats, cycles=5)[0].summary)

    def test_it_clears_itself_when_the_planner_runs_again(self):
        ticks = [run(1, 52)]
        _t, beats = ticking()
        findings = check(ticks, beats)
        self.assertEqual([f.key for f in findings], ["planner_stopped:stopped"])
        after = check([run(2, 1)] + ticks, beats)
        self.assertEqual([f.key for f in after], ["planner_stopped:status"], "the stop is gone: the doctor's report says cleared")
        # And the doctor counts its silence as a pass (no lab needed): a run that saw it running.
        self.assertIn("planner_stopped", doctor.checks_that_ran(data([run(2, 1)] + ticks, beats), None, []))

    def test_the_kill_switch_is_a_pause_not_a_stop(self):
        (finding,) = check([run(1, 600)], [run(2, 600)], enabled="false")
        self.assertEqual((finding.key, finding.title, finding.severity), ("planner_stopped:status", "The planner is paused", "info"))
        self.assertTrue(finding.summary.startswith("The company is paused, not broken: the kill switch is off"))
        self.assertEqual(finding.facts["state"], "paused")

    def test_a_tick_switched_off_by_a_person_is_a_pause_even_with_the_runs_unread(self):
        flows = {"tick": {"state": "disabled_manually"}, "heartbeat": {"state": "active"}}
        beats = [run(n, 10 * n, "failure") for n in range(1, 8)]
        (finding,) = check([run(1, 600)], beats, workflows=flows)
        self.assertEqual(finding.title, "The planner is paused")
        self.assertIn("`tick.yml` is switched off by a person", finding.summary)
        unread = data([], [], workflows=flows)
        unread["tick_runs"] = {}
        (finding,) = doctor.check_planner_stopped(unread)
        self.assertEqual(finding.facts["state"], "paused", "a pause is known from the workflow's state alone")
        # GitHub's own switch-off for inactivity is no pause: that is a stop (and `silent_schedules` switches it back on).
        flows = {"tick": {"state": "disabled_inactivity"}, "heartbeat": {"state": "active"}}
        self.assertEqual(check([run(1, 600)], ticking()[1], workflows=flows)[0].key, "planner_stopped:stopped")

    def test_the_wake_up_job_switched_off_alone_leaves_the_planner_judged(self):
        flows = {"tick": {"state": "active"}, "heartbeat": {"state": "disabled_manually"}}
        ticks = [run(n, 10 * n - 3, event="schedule") for n in range(1, 4)]
        (finding,) = check(ticks, [], workflows=flows)
        self.assertEqual(finding.key, "planner_stopped:status")
        self.assertIn("The wake-up job (the heartbeat) is paused", finding.summary)
        self.assertEqual(check([run(1, 90, event="schedule")], [], workflows=flows)[0].facts["stopped"], ["planner"])

    def test_switched_on_again_the_clock_counts_from_the_pause(self):
        """The kill switch was off for hours: every beat and dispatched tick
        skipped. Switched on ten minutes ago, the clock starts there."""
        ticks = [run(1, 12, "skipped"), run(2, 300)]
        beats = [run(10, 15, "skipped"), run(11, 75, "skipped"), run(12, 310, length=10)]
        (finding,) = check(ticks, beats)
        self.assertEqual(finding.key, "planner_stopped:status")
        self.assertIn("its newest run was skipped at", finding.summary)
        # Still nothing 40 minutes after the switch: a stop.
        later = doctor.check_planner_stopped({**data(ticks, beats), "taken_at": iso(TAKEN + timedelta(minutes=30))})
        self.assertEqual(later[0].key, "planner_stopped:stopped")

    def test_a_skipped_scheduled_tick_is_no_pause(self):
        """`AGENT_TICK_CRON` off skips tick.yml's own scheduled runs every ten
        minutes: that must not keep resetting the planner's clock."""
        ticks = [run(n, 10 * n - 5, "skipped", event="schedule") for n in range(1, 7)] + [run(50, 80)]
        (finding,) = check(ticks, ticking()[1])
        self.assertEqual(finding.facts["stopped"], ["planner"])

    def test_no_timer_pool_judges_the_planner_alone(self):
        ticks = [run(n, 10 * n - 3, event="schedule") for n in range(1, 4)]
        beats = [run(n, 60 * n, "skipped", event="schedule") for n in range(1, 6)]
        (finding,) = check(ticks, beats)
        self.assertEqual(finding.key, "planner_stopped:status")
        self.assertIn("does not run here", finding.summary)

    def test_a_run_github_refused_to_start(self):
        _t, beats = ticking()
        failed = {"tick": {"id": 9, "url": "u9", "at": iso(TAKEN), "conclusion": "startup_failure", "job": "", "step": "", "error": ""}}
        (finding,) = check([run(9, 1, "startup_failure"), run(1, 60)], beats, failed)
        self.assertIn("never started (`startup_failure`)", finding.summary)

    def test_nothing_read_is_no_finding(self):
        self.assertEqual(doctor.check_planner_stopped({"control_repo": "control", "taken_at": iso(TAKEN)}), [])
        unread = data([], [])
        unread["tick_runs"] = {}
        self.assertEqual(doctor.check_planner_stopped(unread), [], "the runs unread and nothing paused: the problem line says so")

    def test_it_is_a_check_a_schedule_may_list(self):
        self.assertIn("planner_stopped", dict(doctor.CHECKS))
        self.assertIn("planner_stopped", schedules.DOCTOR_CHECKS)


class TheLimitSetting(unittest.TestCase):
    def change(self, new):
        old = "  timeout_minutes: 90\n"
        self.assertIn(old, fx.BUSINESS)
        return fx.BUSINESS.replace(old, old + new)

    def test_three_missed_cycles_unless_the_company_says(self):
        self.assertEqual(config.parse(fx.BUSINESS).limit("planner_stopped_cycles"), 3)
        self.assertEqual((config.LIMIT_DEFAULTS["planner_stopped_cycles"], config.LIMIT_RANGES["planner_stopped_cycles"]), (3, (2, 24)))
        for cycles in (2, 6, 24):
            self.assertEqual(config.parse(self.change(f"  planner_stopped_cycles: {cycles}\n")).limit("planner_stopped_cycles"), cycles)
        for bad in ("0", "1", "25", "three", "2.5", '"3"', "true"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(self.change(f"  planner_stopped_cycles: {bad}\n"))
        self.assertTrue(2 <= fx.own_business().limit("planner_stopped_cycles") <= 24)


def paginated(ticks, beats, flows=None, jobs=None, notes=None):
    def paginate(path, params=None, key=None, max_pages=50):
        if path.endswith("/actions/workflows/tick.yml/runs"):
            return [dict(r, html_url=r["url"]) for r in ticks]
        if path.endswith("/actions/workflows/heartbeat.yml/runs"):
            return [dict(r, html_url=r["url"]) for r in beats]
        if path.endswith("/actions/workflows"):
            return flows if flows is not None else [{"id": 1, "path": ".github/workflows/tick.yml", "state": "active"},
                                                    {"id": 2, "path": ".github/workflows/heartbeat.yml", "state": "active"}]
        for run_id, found in (jobs or {}).items():
            if path.endswith(f"/runs/{run_id}/jobs"):
                return found
        for job_id, found in (notes or {}).items():
            if path.endswith(f"/check-runs/{job_id}/annotations"):
                return found
        raise AssertionError(path)
    return paginate


class TheCollector(unittest.TestCase):
    def test_states_limit_and_each_parts_last_error(self):
        gh = mock.Mock()
        ticks = [run(1, 5, "failure"), run(2, 45)]
        gh.paginate.side_effect = paginated(ticks, ticking()[1], jobs={1: [{"id": 10, "name": "Tick", "conclusion": "failure",
                                                                           "steps": [{"name": "Plan", "conclusion": "failure"}]}]},
                                            notes={10: [{"annotation_level": "failure", "message": "Process completed with exit code 1."},
                                                        {"annotation_level": "failure", "message": TICK_ERROR}]})
        collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="control", tick_minutes=10, planner_cycles=4, enabled="true")
        runs = collector.tick_runs()
        found = collector.planner(runs)
        self.assertEqual((found["cycle_minutes"], found["limit_cycles"], found["enabled"]), (10, 4, "true"))
        self.assertEqual(found["workflows"]["tick"]["state"], "active")
        self.assertEqual({k: found["failed"]["tick"][k] for k in ("id", "job", "step", "error", "conclusion")},
                         {"id": 1, "job": "Tick", "step": "Plan", "error": TICK_ERROR, "conclusion": "failure"})
        self.assertIsNone(found["failed"]["heartbeat"])
        (finding,) = doctor.check_planner_stopped({"org": "acme", "control_repo": "control", "taken_at": iso(TAKEN), "tick_runs": runs, "planner": found})
        self.assertEqual(finding.key, "planner_stopped:stopped")
        self.assertIn(TICK_ERROR, finding.summary)

    def test_the_workflows_are_read_once_and_a_pause_even_when_runs_are_not(self):
        gh = mock.Mock()

        def paginate(path, params=None, key=None, max_pages=50):
            if path.endswith("/actions/workflows"):
                return [{"id": 1, "path": ".github/workflows/tick.yml", "state": "disabled_manually"}]
            raise GitHubError(502, "GET", "runs", "bad gateway")
        gh.paginate.side_effect = paginate
        collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="control")
        runs = collector.tick_runs()
        self.assertEqual(runs, {})
        found = collector.planner(runs)
        collector.planner(runs)
        self.assertEqual(found["workflows"], {"tick": {"state": "disabled_manually", "id": 1, "url": None}})
        self.assertEqual(sum(1 for c in gh.paginate.call_args_list if c.args[0].endswith("/actions/workflows")), 1)
        (finding,) = doctor.check_planner_stopped({"control_repo": "control", "taken_at": iso(TAKEN), "tick_runs": runs, "planner": found})
        self.assertEqual(finding.facts["state"], "paused")


class Issues:
    """The watch's GitHub, as far as its ticket goes."""

    def __init__(self, ticks, beats, flows=None):
        self.paginate = paginated(ticks, beats, flows)
        self.open, self.made, self.comments, self.closed, self.updated = [], [], [], [], []

    def create_issue(self, owner, repo, title, body, labels):
        issue = {"number": 40 + len(self.made), "title": title, "body": body, "labels": labels, "state": "open",
                 "user": {"login": "github-actions[bot]"}, "html_url": f"https://github.com/{owner}/{repo}/issues/{40 + len(self.made)}"}
        self.made.append((repo, title, body, labels))
        self.open.append(issue)
        return issue

    def comment(self, owner, repo, number, body):
        self.comments.append((number, body))

    def update_issue(self, owner, repo, number, body):
        self.updated.append(number)
        next(i for i in self.open if i["number"] == number)["body"] = body

    def close_issue(self, owner, repo, number, reason="completed"):
        self.closed.append(number)
        self.open = [i for i in self.open if i["number"] != number]


class ThePlannerWatch(unittest.TestCase):
    def setUp(self):
        self.cfg = config.parse(fx.BUSINESS)
        summary = os.path.join(self.enterContext(fx_tempdir()), "summary.md")
        self.enterContext(mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": summary}))
        self.summary = summary

    def watch(self, gh, at=TAKEN, enabled="true"):
        with mock.patch.object(planner_watch.runtime, "labelled_issues", lambda _gh, owner, repo, label, state: list(gh.open)):
            return planner_watch.watch(gh, self.cfg, at, enabled)

    def test_files_one_ticket_keeps_it_and_closes_it_when_the_planner_runs_again(self):
        _t, beats = ticking()
        gh = Issues([run(1, 52)], beats)
        self.assertEqual(self.watch(gh), 0)
        ((repo, title, body, labels),) = gh.made
        self.assertEqual((repo, labels), ("control", ["agent-filed", "for:coordinator"]))
        self.assertTrue(title.startswith("The planner has stopped: nothing for 51 min"))
        self.assertIn("<!-- planner-watch fp=", body)
        with open(self.summary, encoding="utf-8") as handle:
            said = handle.read()
        self.assertIn("### Planner watch: The planner has stopped", said)
        self.assertIn("The wake-up job (the heartbeat) last succeeded", said, "both times, every run")
        # Half an hour on, the same stop: no second ticket, no comment.
        self.assertEqual(self.watch(gh, TAKEN + timedelta(minutes=30)), 0)
        self.assertEqual((len(gh.made), gh.comments), (1, []))
        # The wake-up job stops too: new facts, a comment on the same ticket.
        gh.paginate = paginated([run(1, 52)], [run(5, 100, length=10)])
        self.watch(gh, TAKEN + timedelta(minutes=60))
        self.assertEqual(len(gh.made), 1)
        ((number, comment),) = gh.comments
        self.assertEqual(number, 40)
        self.assertIn("Still stopped, with new facts", comment)
        self.assertIn("The planner (the tick) and the wake-up job (the heartbeat) stopped", comment)
        self.assertEqual(gh.updated, [40], "the ticket's mark now holds the new facts")
        # The planner runs again: the ticket closes itself.
        gh.paginate = paginated([run(2, -59), run(1, 52)], [run(6, -60, length=1)])
        self.watch(gh, TAKEN + timedelta(minutes=61))
        self.assertEqual(gh.closed, [40])
        self.assertIn("The planner runs again, so this ticket closes", gh.comments[-1][1])
        self.assertEqual(gh.open, [])

    def test_a_pause_closes_the_ticket_as_a_pause(self):
        gh = Issues([run(1, 52)], ticking()[1])
        self.watch(gh)
        gh.paginate = paginated([run(1, 52)], ticking()[1], flows=[{"id": 1, "path": ".github/workflows/tick.yml", "state": "disabled_manually"}])
        self.watch(gh, TAKEN + timedelta(minutes=30))
        self.assertEqual(gh.closed, [40])
        self.assertIn("The company is paused on purpose, not broken", gh.comments[-1][1])
        # Paused, nothing is filed.
        self.watch(gh, TAKEN + timedelta(minutes=60))
        self.assertEqual(len(gh.made), 1)

    def test_a_running_planner_files_nothing(self):
        ticks, beats = ticking()
        gh = Issues(ticks, beats)
        self.assertEqual(self.watch(gh), 0)
        self.assertEqual((gh.made, gh.comments, gh.closed), ([], [], []))
        with open(self.summary, encoding="utf-8") as handle:
            self.assertIn("### Planner watch: The planner runs", handle.read())

    def test_a_ticket_it_cannot_write_fails_the_step_after_the_report(self):
        gh = Issues([run(1, 52)], ticking()[1])

        def refused(*args, **kwargs):
            raise GitHubError(403, "POST", "issues", "Resource not accessible by integration")
        gh.create_issue = refused
        self.assertEqual(self.watch(gh), 1)
        with open(self.summary, encoding="utf-8") as handle:
            said = handle.read()
        self.assertIn("### Planner watch: The planner has stopped", said)
        self.assertIn("The ticket could not be written: 403", said)

    def test_runs_it_cannot_read_fail_the_step(self):
        gh = Issues([], [])

        def paginate(path, params=None, key=None, max_pages=50):
            if path.endswith("/actions/workflows"):
                return []
            raise GitHubError(502, "GET", "runs", "bad gateway")
        gh.paginate = paginate
        self.assertEqual(self.watch(gh), 1)
        self.assertEqual(gh.made, [])


class BrokerForm:
    """The business with the account broker (`accounts.source: broker`)."""

    def __init__(self, cfg):
        self._cfg = cfg
        self.accounts_source = "broker"

    def __getattr__(self, name):
        return getattr(self._cfg, name)


def kept(number, minutes_ago, path, conclusion="success", length=1, event="workflow_dispatch"):
    """A run as the session store keeps it (scripts/session_tick.py RUN_FIELDS)."""
    start = TAKEN - timedelta(minutes=minutes_ago)
    return {"id": number, "name": path, "path": f".github/workflows/{path}", "event": event, "status": "completed", "conclusion": conclusion,
            "created_at": iso(start), "updated_at": iso(start + timedelta(minutes=length)), "run_attempt": 1}


class TheStore(unittest.TestCase):
    """With the broker, the watch reads the kept runs from the session store
    and asks GitHub nothing while the planner runs."""

    def setUp(self):
        self.cfg = BrokerForm(config.parse(fx.BUSINESS))
        summary = os.path.join(self.enterContext(fx_tempdir()), "summary.md")
        self.enterContext(mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": summary, "AGENT_BROKER_URL": "http://broker.example:8080"}))
        self.summary, self.asked, self.listed = summary, [], 0

    def store(self, runs, newest=None):
        def read(broker, repo, since, after):
            self.asked.append((broker, repo, since, after))
            return {"schema": 1, "repo": repo, "runs": runs, "next": len(runs), "more": False,
                    "newest": newest or max(r["created_at"] for r in runs)}
        return read

    def watch(self, gh, runs, at=TAKEN, newest=None):
        def listed(_gh, owner, repo, label, state):
            self.listed += 1
            return list(gh.open)
        with mock.patch.object(planner_watch.runtime, "labelled_issues", listed):
            return planner_watch.watch(gh, self.cfg, at, "true", self.store(runs, newest))

    def said(self):
        with open(self.summary, encoding="utf-8") as handle:
            return handle.read()

    def running(self):
        return ([kept(n, 10 * n - 5, "tick.yml") for n in range(1, 6)] + [kept(100 + n, 10 * n, "heartbeat.yml", length=10) for n in range(1, 6)]
                + [kept(900, 30, "planner-watch.yml")])

    def test_a_running_planner_costs_no_github_call(self):
        gh = Issues([], [])
        gh.paginate = mock.Mock(side_effect=AssertionError("no GitHub read while the planner runs"))
        self.assertEqual(self.watch(gh, self.running()), 0)
        self.assertEqual((self.listed, gh.made, gh.closed), (0, [], []))
        ((_broker, repo, since, _after),) = self.asked
        self.assertEqual((repo, since), ("control", iso(TAKEN - timedelta(hours=24))))
        self.assertIn("### Planner watch: The planner runs", self.said())
        self.assertIn("Read from the session store's kept runs", self.said())
        self.assertIn("Its ticket was not looked at: the planner ran at the last watch run too.", self.said())

    def test_the_six_hourly_look_is_the_first_run_of_the_six_hours_however_late(self):
        runs = {"tick": [], "heartbeat": [], "watch": [{"created_at": "2026-12-01T17:40:00Z", "conclusion": "success"}]}
        look = lambda *at: planner_watch.look_at_ticket("running", runs, self.cfg, datetime(2026, 12, 1, *at, tzinfo=timezone.utc))  # noqa: E731
        with mock.patch.object(planner_watch.doctor, "planner_status", return_value=None):
            self.assertFalse(look(17, 59)[0])
            self.assertEqual(look(18, 45), (True, "its 6-hourly look"), "GitHub started it after the half hour")
            runs["watch"].append({"created_at": "2026-12-01T18:45:00Z", "conclusion": "success"})
            self.assertFalse(look(19, 15)[0], "once in six hours")

    def test_a_stop_reads_the_states_once_files_with_the_error_line_and_then_closes(self):
        runs = [kept(1, 5, "tick.yml", "failure"), kept(2, 52, "tick.yml")] + [kept(100 + n, 10 * n, "heartbeat.yml", length=10) for n in range(1, 6)]
        gh = Issues([], [])
        gh.paginate = paginated([], [], jobs={1: [{"id": 10, "name": "Tick", "conclusion": "failure", "steps": [{"name": "Plan", "conclusion": "failure"}]}]},
                                notes={10: [{"annotation_level": "failure", "message": TICK_ERROR}]})
        calls = mock.Mock(side_effect=gh.paginate)
        gh.paginate = calls
        self.assertEqual(self.watch(gh, runs), 0)
        ((_repo, title, body, _labels),) = gh.made
        self.assertTrue(title.startswith("The planner has stopped"))
        self.assertIn(TICK_ERROR, body, "the last error line, read when the ticket is written")
        paths = [c.args[0] for c in calls.call_args_list]
        self.assertEqual(sum(p.endswith("/actions/workflows") for p in paths), 1, "the workflows' states, once")
        self.assertFalse([p for p in paths if p.endswith("/runs")], "no run list from GitHub: the store's")
        # The next watch run, the same stop: one look at the ticket, nothing written, no error line read again.
        calls.reset_mock()
        self.assertEqual(self.watch(gh, runs + [kept(901, -1, "planner-watch.yml")], TAKEN + timedelta(minutes=2)), 0)
        self.assertEqual(len(gh.made), 1)
        self.assertFalse([c for c in calls.call_args_list if "/jobs" in c.args[0] or "annotations" in c.args[0]])
        # The planner runs again: the last watch run saw it stopped, so the ticket is looked at and closed.
        again = runs + [kept(3, -20, "tick.yml"), kept(200, -22, "heartbeat.yml", length=1), kept(902, -10, "planner-watch.yml")]
        self.assertEqual(self.watch(gh, again, TAKEN + timedelta(minutes=25)), 0)
        self.assertEqual(gh.closed, [40])

    def test_a_tick_switched_off_reads_as_a_pause_from_the_states(self):
        runs = [kept(2, 300, "tick.yml")] + [kept(100 + n, 10 * n, "heartbeat.yml", "failure") for n in range(1, 4)]
        gh = Issues([], [], flows=[{"id": 1, "path": ".github/workflows/tick.yml", "state": "disabled_manually"}])
        self.assertEqual(self.watch(gh, runs), 0)
        self.assertEqual(gh.made, [])
        self.assertIn("### Planner watch: The planner is paused", self.said())

    def test_ages_count_from_the_stores_newest_run_so_its_lag_is_no_stop(self):
        """The store copied half an hour ago: the tick 40 minutes before now
        finished 10 minutes before the copy."""
        runs = [kept(2, 40, "tick.yml"), kept(101, 41, "heartbeat.yml", length=10), kept(900, 31, "planner-watch.yml")]
        gh = Issues([], [])
        gh.paginate = mock.Mock(side_effect=AssertionError("no GitHub read"))
        self.assertEqual(self.watch(gh, runs, newest=iso(TAKEN - timedelta(minutes=30))), 0)
        self.assertIn("The planner runs", self.said())

    def test_a_store_not_current_falls_back_to_github_and_says_why(self):
        runs = [kept(2, 200, "tick.yml")]
        ticks, beats = ticking()
        gh = Issues(ticks, beats)
        self.assertEqual(self.watch(gh, runs, newest=iso(TAKEN - timedelta(minutes=200))), 0)
        self.assertIn("The planner runs", self.said())
        self.assertIn("the session store's kept runs: the store's copy of the runs is 200 min old", self.said())
        self.assertIn("Read from GitHub's run lists", self.said())

    def test_a_tick_that_is_not_the_one_that_acts_is_no_stop(self):
        for switch, reason in (("forge", "githubs_tick_is_off"), ("github", "the_other_sides_tick_may_still_act")):
            gh = mock.Mock(side_effect=AssertionError("GitHub was asked"))
            with mock.patch.object(planner_watch.brokerclient, "identity_token", return_value="x"), \
                    mock.patch.object(planner_watch.brokerclient, "answer", return_value=(403, {"error": "forbidden", "reason": reason, "side": "github", "switch": switch})):
                self.assertEqual(planner_watch.watch(gh, self.cfg, TAKEN, "true"), 0)
            self.assertEqual(gh.mock_calls, [])
            self.assertIn("isn't the one that acts now", self.said())
        with mock.patch.object(planner_watch.brokerclient, "identity_token", return_value="x"), \
                mock.patch.object(planner_watch.brokerclient, "answer", return_value=(403, {"error": "forbidden", "side": "github", "switch": "github"})):
            with self.assertRaises(planner_watch.StoreUnread):
                planner_watch._store_page("http://broker.example:8080", "agents", "x", 0)

    def test_the_store_is_read_only_in_the_broker_form(self):
        self.assertEqual(planner_watch.store_broker(self.cfg), "http://broker.example:8080")
        other = BrokerForm(config.parse(fx.BUSINESS))
        other.accounts_source = "github-secrets"
        self.assertEqual(planner_watch.store_broker(other), "", "no broker in that form: GitHub's lists")
        with mock.patch.dict(os.environ, {"AGENT_BROKER_URL": ""}):
            self.assertEqual(planner_watch.store_broker(self.cfg), "", "no broker named: GitHub's lists")


class OneTicketPerStop(unittest.TestCase):
    """One planner stop is one ticket, whichever check files it first: the
    planner watch's `planner_stopped`, or the shift doctor's
    `heartbeat_failing`. Each closes only its own."""

    def setUp(self):
        self.cfg = config.parse(fx.BUSINESS)
        summary = os.path.join(self.enterContext(fx_tempdir()), "summary.md")
        self.enterContext(mock.patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": summary}))
        # The heartbeat fails, and no tick has finished for 52 minutes: both checks fire.
        self.ticks = [run(1, 52)]
        self.beats = [run(201, 5, "failure"), run(202, 15, "failure"), run(203, 25, "failure"), run(204, 60, length=10)]
        self.state_issues = []

    def labelled(self, gh):
        def listed(_gh, owner, repo, label, state):
            return list(self.state_issues) if label == self.cfg.label("state") else list(gh.open)
        return listed

    def watch(self, gh, at=TAKEN):
        with mock.patch.object(planner_watch.runtime, "labelled_issues", self.labelled(gh)):
            return planner_watch.watch(gh, self.cfg, at, "true")

    def doctor(self, gh, held_checks=()):
        """The doctor's collection and its `heartbeat_failing` finding, as its
        prepare and file jobs see them (the issue list is the same GitHub's)."""
        collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="control", filed_label=self.cfg.label("filed"), held_checks=held_checks)
        data = {"org": "acme", "control_repo": "control", "taken_at": iso(TAKEN), "tick_runs": collector.tick_runs()}
        data["planner"] = collector.planner(data["tick_runs"])
        with mock.patch.object(doctor_steps.runtime, "labelled_issues", self.labelled(gh)):
            data["planner_watch_tickets"] = collector.planner_watch_tickets(data)
        return data, doctor.check_heartbeat_failing(data)

    def test_the_watch_first_then_the_doctor_files_nothing(self):
        gh = Issues(self.ticks, self.beats)
        gh.paginate = paginated(self.ticks, self.beats, jobs={201: []})
        self.assertEqual(self.watch(gh), 0)
        self.assertEqual(len(gh.made), 1)
        data, (finding,) = self.doctor(gh)
        self.assertEqual(data["planner_watch_tickets"], [{"number": 40, "url": "https://github.com/acme/control/issues/40"}])
        self.assertEqual((finding.action, finding.repo), ("none", ""), "the doctor files no second ticket")
        self.assertIn("The planner watch holds this stop's ticket, [#40]", finding.evidence[-1])
        self.assertEqual(len(gh.made) + len([f for f in (finding,) if f.action == "ticket"]), 1, "one ticket in all")
        # The planner runs again: the watch closes its own ticket.
        gh.paginate = paginated([run(2, -59)] + self.ticks, [run(6, -60, length=1)] + self.beats)
        self.watch(gh, TAKEN + timedelta(minutes=61))
        self.assertEqual(gh.closed, [40])

    def test_the_doctor_first_then_the_watch_files_nothing_and_notes_it_once(self):
        gh = Issues(self.ticks, self.beats)
        gh.paginate = paginated(self.ticks, self.beats, jobs={201: []})
        data, (finding,) = self.doctor(gh)
        self.assertEqual(finding.action, "ticket", "nothing of the watch's yet: the doctor files")
        # Its file job filed it, and its state holds the ticket.
        state = {"schema": 1, "findings": {finding.key: {"check": "heartbeat_failing", "action": "ticket", "fingerprint": finding.fingerprint,
                                                         "ticket": "acme/control#77"}}}
        self.state_issues = [{"number": 5, "title": "Shift doctor", "user": {"login": "github-actions[bot]"}, "state": "open",
                              "body": f"{doctor.STATE_START}{json.dumps(state)}{doctor.STATE_END}"}]
        notes = []
        gh.comments = lambda owner, repo, number: [{"body": body} for n, body in gh.comments_made if n == number]
        gh.comments_made = notes

        def comment(owner, repo, number, body):
            notes.append((number, body))
        gh.comment = comment
        self.assertEqual(self.watch(gh), 0)
        self.assertEqual(gh.made, [], "the watch files no second ticket")
        ((number, body),) = notes
        self.assertEqual(number, 77)
        self.assertIn("The planner watch sees the same stop", body)
        # Half an hour on, the same stop: no second note either.
        self.watch(gh, TAKEN + timedelta(minutes=30))
        self.assertEqual((len(notes), gh.made), (1, []))
        # The doctor's next run: its state holds the ticket, so it reads no watch ticket and keeps its own.
        _data, (again,) = self.doctor(gh, held_checks={"heartbeat_failing"})
        self.assertEqual(again.action, "ticket")
        self.assertEqual(again.fingerprint, finding.fingerprint, "the same facts: the file job files nothing new (`plan_doctor`)")
        # The planner runs again: the watch has no ticket of its own and closes none; the doctor's closes by its own clearing.
        gh.paginate = paginated([run(2, -59)] + self.ticks, [run(6, -60, length=1)] + self.beats)
        self.watch(gh, TAKEN + timedelta(minutes=61))
        self.assertEqual(gh.closed, [])

    def test_a_tracker_ticket_of_the_doctors_holds_the_stop_too(self):
        state = {"schema": 1, "findings": {"heartbeat_failing:201": {"check": "heartbeat_failing", "action": "ticket", "ticket": "tracker:acme-1234abcd"}}}
        self.state_issues = [{"number": 5, "title": "Shift doctor", "user": {"login": "github-actions[bot]"}, "state": "open",
                              "body": f"{doctor.STATE_START}{json.dumps(state)}{doctor.STATE_END}"}]
        gh = Issues(self.ticks, self.beats)
        gh.paginate = paginated(self.ticks, self.beats, jobs={201: []})
        self.assertEqual(self.watch(gh), 0)
        self.assertEqual((gh.made, gh.comments), ([], []))

    def test_the_doctor_reads_no_issue_list_unless_it_would_file(self):
        ticks, beats = ticking()
        gh = Issues(ticks, beats)
        with mock.patch.object(doctor_steps.runtime, "labelled_issues", side_effect=AssertionError("no read")):
            collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="control")
            data = {"org": "acme", "control_repo": "control", "taken_at": iso(TAKEN), "tick_runs": collector.tick_runs()}
            self.assertEqual(collector.planner_watch_tickets(data), [], "the heartbeat beats: nothing to file")
            failing = Issues(self.ticks, self.beats)
            failing.paginate = paginated(self.ticks, self.beats, jobs={201: []})
            stopped = doctor_steps.Collector(failing, "acme", [], TAKEN, control_repo="control", held_checks={"heartbeat_failing"})
            self.assertEqual(stopped.planner_watch_tickets({**data, "tick_runs": stopped.tick_runs()}), [], "its own ticket already: nothing to read")


def fx_tempdir():
    import tempfile
    return tempfile.TemporaryDirectory()


if __name__ == "__main__":
    unittest.main()
