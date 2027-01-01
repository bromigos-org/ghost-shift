"""Scheduled jobs a tick on the lab forge can't start yet (docs/schedules.md,
"Held on the lab forge"; agentlib/forgejobs.py)."""

import contextlib
import dataclasses
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import doctor as doctor_steps  # noqa: E402
import fake_github as fx  # noqa: E402
from agentlib import config, doctor, feed, forgejobs, planner, schedules, security, starts  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402
from test_planner import NOW, SCHEDULE, FakeGitHub, actions, plan  # noqa: E402

ROOT = os.path.dirname(HERE)
FORGE = mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"})


def line(job, at, nonce="a" * 32, cancel=False):
    body = starts.stamped(starts.schedule_start_marker(job, 1, 9, cancel=cancel), "schedule", nonce, {"schedule": job}, "words", cancel=cancel)
    return {"user": {"login": ACTIONS_BOT}, "body": body, "created_at": at.strftime("%Y-%m-%dT%H:%M:%SZ")}


def ready(*jobs):
    return dataclasses.replace(fx.cfg(), forge_schedules=jobs)


class NoRuns(FakeGitHub):
    """The forge has no run of schedule.yml, and asking for one is a mistake."""

    def workflow_runs_since(self, *args, **kwargs):
        raise AssertionError("asked for a workflow's runs")


class Held(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.jobs = [schedules.parse("weekly", SCHEDULE.format(when="wed 06:00")), schedules.parse("morning", SCHEDULE.format(when="weekdays 10:00"))]

    def test_github_doesnt_read_the_list(self):
        self.assertEqual([a["id"] for a in actions(plan(self.gh, schedule_list=self.jobs), "schedule")], ["morning"])

    def test_a_job_with_no_version_is_held_and_says_so(self):
        with FORGE:
            p = plan(NoRuns(), schedule_list=self.jobs)
        self.assertEqual(p["actions"], [], "no start line, no event line, no start")
        self.assertEqual({s["why"] for s in p["schedules"]}, {forgejobs.HELD})
        self.assertEqual(feed.held_note(forgejobs.HELD), forgejobs.HELD, "the Schedules screen gets it")

    def release(self, *lines, now=NOW, when="wed 06:00", gh=None):
        gh = gh or FakeGitHub()
        gh.state_issue("Runs", 1, list(lines))
        with FORGE:
            return actions(plan(gh, cfg=ready("weekly"), schedule_list=[schedules.parse("weekly", SCHEDULE.format(when=when))], now=now), "schedule")

    def test_two_missed_weeks_are_one_run_and_never_a_second(self):
        # NOW is Friday 27 Nov 2026, noon. Its Wednesdays: the 25th, the 18th and the 11th; it last ran on the 11th.
        ran = line("weekly", datetime(2026, 11, 11, 14, 2, tzinfo=timezone.utc))
        (run,) = self.release(ran)
        self.assertEqual((run["id"], run["late"]), ("weekly", "2026-11-25T14:00:00Z"), "the latest slot alone")
        started = line("weekly", NOW, "b" * 32)
        for later in (timedelta(minutes=10), timedelta(days=3)):
            self.assertEqual(self.release(ran, started, now=NOW + later), [], f"{later} later")

    def test_a_start_by_githubs_tick_counts_and_one_taken_back_doesnt(self):
        at = datetime(2026, 11, 25, 14, 2, tzinfo=timezone.utc)
        self.assertEqual(self.release(line("weekly", at)), [])
        self.assertEqual(len(self.release(line("weekly", at), line("weekly", at, cancel=True))), 1)

    def test_a_monthly_job_too(self):
        (run,) = self.release(when="monthly 1 05:00")
        self.assertEqual(run["late"], "2026-11-01T13:00:00Z")

    def test_a_calls_wrap_up_isnt_made_twice(self):
        """The desk's last call ended two days ago: GitHub's tick may have started its wrap-up, and only the ledger says so."""
        ended = NOW - timedelta(days=2)
        job = schedules.parse("weekly", SCHEDULE.format(when="wed 06:00"))
        for lines, said in (((), True), ((line("weekly", ended + timedelta(hours=2)),), False)):
            work = planner._Planner.__new__(planner._Planner)
            work.cfg, work.now, work.run_comments, work._job_starts = fx.cfg(), NOW, list(lines), None
            work._desk_calls = [("2026-11-25", ended)]
            with FORGE:
                self.assertEqual(bool(work.call_ended(job)), said)

    def test_a_model_trial_is_no_run_of_its_job(self):
        trial = line("weekly", datetime(2026, 11, 26, 14, 2, tzinfo=timezone.utc))
        trial["body"] += forgejobs.TRIAL
        self.assertEqual(len(self.release(trial)), 1)

    def test_the_setting(self):
        self.assertEqual(fx.cfg().forge_schedules, ())
        for wrong in ("shift-doctor", "[a, a]", '["../x"]', "[1]"):
            with self.assertRaises(config.ConfigError, msg=wrong):
                config.parse(fx.BUSINESS + f"\nforge_schedules: {wrong}\n")
        self.assertEqual(config.parse(fx.BUSINESS + "\nforge_schedules: [a, b-2]\n").forge_schedules, ("a", "b-2"))

    def test_the_list_names_real_jobs(self):
        named = config.load(os.path.join(ROOT, "business.yml")).forge_schedules
        self.assertLessEqual(set(named), {job.id for job in schedules.load_all(os.path.join(ROOT, "schedules"))})


class TheDoctor(unittest.TestCase):
    NOW = datetime(2026, 12, 27, 3, 0, tzinfo=timezone.utc)

    def health(self, now, seen=None, ready=(), client=None, chains=None):
        class Away:
            def paginate(self, path, *args, **kwargs):
                raise GitHubError(404, "GET", path, "no such workflow")
        with tempfile.TemporaryDirectory() as folder:
            for name in ("nightly", "ready"):
                with open(os.path.join(folder, name + ".md"), "w", encoding="utf-8") as handle:
                    handle.write(SCHEDULE.format(when="daily 06:00"))
            with FORGE:
                collector = doctor_steps.Collector(client or Away(), "acme", [], now, control_repo="control", schedules_dir=folder, schedules_seen=seen, forge_schedules=ready, chains=chains)
                collector.scheduled_workflows = lambda: []
                return collector.schedule_health(), collector.schedules_seen

    def found(self, health, now):
        return doctor.check_silent_schedules({"org": "acme", "control_repo": "control", "taken_at": doctor.iso(now), "schedule_health": health})

    def test_held_is_not_silent_until_ten_days_and_then_one_finding(self):
        health, seen = self.health(self.NOW, ready=("ready",))
        self.assertEqual(self.found(health, self.NOW), [])
        for days, count in ((9, 0), (11, 1), (30, 1)):
            now = self.NOW + timedelta(days=days)
            health, seen = self.health(now, seen, ready=("ready",))
            found = self.found(health, now)
            self.assertEqual(len(found), count, days)
        self.assertIn("`nightly` (daily 06:00) has been held since 2026-12-27T03:00:00Z.", found[0].evidence)
        self.assertNotIn("ready", str(found[0].evidence[1:]))
        # The other one waits as long now: still the same finding, so no second ticket.
        old = {"held:nightly": seen["held:nightly"], "held:ready": seen["held:nightly"]}
        both, _seen = self.health(now, old)
        (other,) = self.found(both, now)
        self.assertEqual(len(other.evidence), 3)
        self.assertEqual((other.key, other.fingerprint), (found[0].key, found[0].fingerprint))
        _state, changes = doctor.update_state({"findings": doctor.update_state({}, found, now)[0]["findings"]}, [other], now)
        self.assertEqual((changes["new"], changes["changed"]), ([], []))

    def test_a_held_security_job_says_since_when_nobody_looked_and_files_a_ticket_when_it_is_late(self):
        """From GitHub's last scan, through the switch and the hold, to the first scan on the forge."""
        scans = []

        class Digests:
            def paginate(self, path, params=None, **kwargs):
                return [{"number": n, "created_at": at, "title": "Security nightly: a day", "user": {"login": "github-actions[bot]"}, "body": body} for n, (at, body) in enumerate(scans, 1)] if path.endswith("/issues") else []

        def look(now, seen, ready=None, when="daily 02:40"):
            with tempfile.TemporaryDirectory() as folder:
                with open(os.path.join(folder, "security-nightly.md"), "w", encoding="utf-8") as handle:
                    handle.write(SCHEDULE.format(when=when).replace("---\n", "---\nkind: security\nscan: nightly\nmodel: local\nfile_to: tracker\nmay_file: 5\naudience: owners\nno_public: true\n", 1))
                with FORGE if ready is not None else contextlib.nullcontext():
                    collector = doctor_steps.Collector(Digests(), "acme", [], now, control_repo="control", schedules_dir=folder, schedules_seen=seen, forge_schedules=ready or (), chains=lambda hours: ([], ""))
                    collector.scheduled_workflows = lambda: []
                    health = collector.schedule_health()
            self.assertEqual([h["kind"] for h in health["schedules"]], ["security"])
            return [f for f in self.found(health, now) if ":scan:" in f.key], collector.schedules_seen
        last = self.NOW - timedelta(hours=4)
        scans += [(doctor.iso(last + timedelta(hours=1)), "the scanners did not run"), (doctor.iso(last), f"a stub\n{security.SCANNED}")]
        found, seen = look(self.NOW, {})
        self.assertEqual((found, seen["scan:security-nightly"]), ([], doctor.iso(last)), "at GitHub: a digest without a scan is none")
        self.assertEqual(look(self.NOW + timedelta(hours=1), seen, ready=("other",))[0], [], "held on the forge, and scanned at GitHub in time")
        first = None
        for hours, action in ((42, "none"), (67, "none"), (69, "ticket"), (24 * 20, "ticket")):
            (finding,), seen = look(self.NOW + timedelta(hours=hours), seen, ready=("other",))
            self.assertEqual((finding.action, finding.title), (action, "No security scan since 2026-12-26 (`security-nightly`)"), hours)
            self.assertIn("did not run, or its scanners did not look. It is held on the lab's forge, so only a tick at GitHub starts it", finding.evidence[0])
            first = first or (finding if action == "ticket" else None)
        self.assertEqual((finding.key, finding.fingerprint), (first.key, first.fingerprint), "one gap, one ticket")
        # Let go, and it has scanned.
        now = self.NOW + timedelta(days=21)
        scans[:] = [(doctor.iso(now - timedelta(minutes=10)), security.SCANNED)]     # ten minutes after its time
        found, seen = look(now, seen, ready=("security-nightly",))
        self.assertEqual((found, seen["scan:security-nightly"]), ([], doctor.iso(now - timedelta(minutes=10))))
        # It runs, and its scanners don't look: late, whatever its digests say. A weekly job has its week first.
        scans[:] = [(doctor.iso(now + timedelta(hours=70)), "the scanners did not run")]
        for when, days, said in (("daily 02:40", 1, []), ("daily 02:40", 2, ["none"]), ("daily 02:40", 3, ["ticket"]), ("sun 02:40", 7, []), ("sun 02:40", 9, ["none"]), ("sun 02:40", 10, ["ticket"])):
            found, _seen = look(now + timedelta(days=days), dict(seen), ready=("security-nightly",), when=when)
            self.assertEqual([f.action for f in found], said, (when, days))
        # Nobody knows of any scan: counted from the hold.
        self.assertEqual(look(now, {}, ready=("other",))[0], [])
        (finding,), seen = look(now + timedelta(days=2), {"held:security-nightly": doctor.iso(now)}, ready=("other",))
        self.assertEqual((finding.action, finding.title), ("none", "No security scan is known (`security-nightly`)"))
        self.assertEqual(look(now + timedelta(days=4), seen, ready=("other",))[0][0].action, "ticket")

    def test_a_scan_at_github_is_read_there_and_a_github_that_says_nothing_is_no_missed_night(self):
        asked = []

        class Side:
            def __init__(self, name, issues):
                self.name, self.issues = name, issues

            def paginate(self, path, params=None, **kwargs):
                asked.append((self.name, path, (params or {}).get("labels")))
                if self.issues is None:
                    raise GitHubError(502, "GET", path, "no answer")
                return self.issues
        night = {"number": 7, "created_at": doctor.iso(self.NOW - timedelta(hours=9)), "user": {"login": "github-actions[bot]"}, "body": security.SCANNED}
        before = {"scan:security-nightly": doctor.iso(self.NOW - timedelta(hours=60))}
        for issues, said, problems in (([night], [], 0), ([{**night, "user": {"login": "somebody"}}], ["none"], 0), ([], ["none"], 0), (None, [], 1)):
            asked.clear()
            with tempfile.TemporaryDirectory() as folder, FORGE:
                with open(os.path.join(folder, "security-nightly.md"), "w", encoding="utf-8") as handle:
                    handle.write(SCHEDULE.format(when="daily 02:40").replace("---\n", "---\nkind: security\nscan: nightly\nmodel: local\nfile_to: tracker\nmay_file: 5\naudience: owners\nno_public: true\n", 1))
                collector = doctor_steps.Collector(Side("forge", []), "acme", [], self.NOW, control_repo="control", schedules_dir=folder, schedules_seen=dict(before),
                                                   left=Side("github", issues), chains=lambda hours: ([], ""))
                collector.scheduled_workflows = lambda: []
                health = collector.schedule_health()
            self.assertEqual([f.action for f in self.found(health, self.NOW) if ":scan:" in f.key], said, issues)
            self.assertEqual(asked, [("github", "repos/acme/control/issues", "schedule:security-nightly")], "it is held here: nothing else is asked")
            self.assertEqual(len(collector.problems), problems)

    def test_what_a_security_scan_left_out_is_a_ticket_and_what_it_cant_parse_is_said(self):
        left = [{"path": "broker/broker.py", "why": "too large for it"}, {"path": "web/odd.ts", "why": security.PARTLY}]
        marker = security.unread_marker([{"tool": "semgrep", "target": "app", "status": "ok", "left": 2, "left_out": left}, {"tool": "trivy", "target": "img", "status": "timed out"}])
        digests = [(1, security.SCANNED + "\n" + marker), (30, security.SCANNED)]

        class Digests:
            def paginate(self, path, params=None, **kwargs):
                return [{"number": n, "created_at": doctor.iso(now - timedelta(hours=age)), "title": "Security nightly: a day", "user": {"login": "github-actions[bot]"},
                         "body": body} for n, (age, body) in enumerate(digests, 1)] if path.endswith("/issues") else []
        now, me = self.NOW, self

        def look():
            with tempfile.TemporaryDirectory() as folder:
                with open(os.path.join(folder, "security-nightly.md"), "w", encoding="utf-8") as handle:
                    handle.write(SCHEDULE.format(when="daily 02:40").replace("---\n", "---\nkind: security\nscan: nightly\nmodel: local\nfile_to: tracker\nmay_file: 5\naudience: owners\nno_public: true\n", 1))
                collector = doctor_steps.Collector(Digests(), "acme", [], now, control_repo="control", schedules_dir=folder)
                collector.scheduled_workflows = lambda: []
                return [f for f in me.found(collector.schedule_health(), now) if ":unread:" in f.key]
        act, said = look()
        self.assertEqual((act.action, act.repo, act.severity), ("ticket", "control", "slow"))
        self.assertEqual(act.evidence, ["trivy on img: timed out", "app: broker/broker.py (too large for it)"])
        self.assertIn("broker/broker.py", act.ticket_body)
        self.assertEqual((said.action, said.evidence), ("none", ["app: web/odd.ts (it can't parse all of it)"]))
        first = act.fingerprint
        digests[0] = (1, security.SCANNED + "\n" + marker.replace("broker/broker.py", "other.py"))
        self.assertEqual(look()[0].fingerprint, first, "one ticket while there is a gap")
        digests[0] = (1, security.SCANNED)
        digests[1] = (30, security.SCANNED + "\n" + marker)
        self.assertEqual(look(), [], "the newest scan read them")
        # A scan that broke has not looked, and is said at the next run of the doctor, not three days later.
        digests[0] = (1, "a stub\n" + security.unread_marker([], "the scan job did not finish (failure)"))
        self.assertEqual([(f.action, f.evidence) for f in look()], [("ticket", ["the scan is not finished: the scan job did not finish (failure)"])])

    def test_a_released_jobs_clock_starts_again(self):
        later = self.NOW + timedelta(days=12)
        _health, seen = self.health(self.NOW)
        _health, seen = self.health(later, seen)
        self.assertEqual(seen["nightly"], doctor.iso(later))
        _health, seen = self.health(later + timedelta(hours=1), seen, ready=("nightly", "ready"))
        self.assertEqual(seen["nightly"], doctor.iso(later))
        self.assertNotIn("held:nightly", seen)

    def test_a_released_jobs_old_records_dont_make_it_silent(self):
        """Its last run was GitHub's, twelve days ago: it is judged from its release, and is silent when nothing came after that."""
        old = (self.NOW - timedelta(hours=9)).strftime("%Y-%m-%dT%H:%M:%SZ")

        class Records:
            def paginate(self, path, *args, **kwargs):
                return []
        runs = [{"id": 1, "display_title": "schedule nightly", "created_at": old, "updated_at": old, "status": "completed", "conclusion": "success"}]
        released = self.NOW + timedelta(days=12)
        _health, seen = self.health(released, ready=("ready",))
        for hours, silent in ((1, False), (47, False), (49, True)):
            now = released + timedelta(hours=hours)
            health, seen = self.health(now, seen, ready=("nightly", "ready"), client=Records(), chains=lambda hours: (runs, ""))
            self.assertEqual("silent_schedules:nightly" in [f.key for f in self.found(health, now)], silent, hours)

    def test_an_hourly_doctor_let_go_has_its_two_days_for_a_digest(self):
        for hours, problems in ((3, []), (50, ["no_digest"])):
            now = self.NOW + timedelta(hours=hours)
            ran = {"id": 1, "created_at": doctor.iso(now - timedelta(minutes=30)), "updated_at": doctor.iso(now), "status": "completed", "conclusion": "success"}
            item = {"id": "shift-doctor", "kind": "doctor", "when": "hourly :20", "hourly": True, "interval_hours": 1.0, "first_seen": doctor.iso(self.NOW),
                    "runs": [ran], "digests": [], "digests_from": doctor.iso(now - timedelta(hours=72))}
            found = self.found({"forge": True, "runs_from": doctor.iso(now - timedelta(days=15)), "schedules": [item]}, now)
            self.assertEqual([p for f in found for p in f.facts.get("problems", ())], problems, hours)


if __name__ == "__main__":
    unittest.main()
