"""The shift doctor's checks on the delivery pipeline's own health
(docs/shift-doctor.md): checks that run after a merge but not on the pull
request before it (`ci_gap`), scheduled jobs that stopped without saying so
(`silent_schedules`), and when the model writes the hour's opening
(`write_up_due`)."""

import unittest
from datetime import datetime, timedelta, timezone

from fake_github import NOW  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import doctor, schedules, ticketstyle

TAKEN = datetime(2026, 11, 30, 21, 0, tzinfo=timezone.utc)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(**kwargs):
    return iso(TAKEN - timedelta(**kwargs))


# The shape of 2026-11-30's break, with made-up names: the tests ran on a
# push to main and never on the pull request.
PUSH_ONLY = """name: Core
on:
  push:
    branches: [main]
    paths:
      - "core/**"   # the engine
  workflow_dispatch:

jobs:
  test:
    name: Core tests
    runs-on: ubuntu-latest
    steps:
      - run: |
          cargo test
          echo "on: pull_request"
  publish:
    needs: test
    runs-on: ubuntu-latest
    steps:
      - run: echo publish
"""

BOTH = """name: CI
on:
  push:
    branches:
      - main
  pull_request:
jobs:
  test:
    runs-on: ubuntu-latest
"""

DEPLOY = """name: Deploy
"on":
  push:
    branches: ["main"]
jobs:
  deploy-site:
    runs-on: ubuntu-latest
  push-image:
    name: Push the image to the registry
    runs-on: ubuntu-latest
"""


class Triggers(unittest.TestCase):
    def test_the_forms_github_takes(self):
        self.assertEqual(doctor.workflow_triggers("on: push\njobs: {}\n"), {"push": {}})
        self.assertEqual(doctor.workflow_triggers("on: [push, pull_request]\n"), {"push": {}, "pull_request": {}})
        self.assertEqual(doctor.workflow_triggers("true:\n  - push\n  - workflow_dispatch\n"), {"push": {}, "workflow_dispatch": {}})
        found = doctor.workflow_triggers(PUSH_ONLY)
        self.assertEqual(found["push"], {"branches": ["main"], "paths": ["core/**"]})
        self.assertIn("workflow_dispatch", found)
        self.assertNotIn("pull_request", found, "text inside a run block is not a trigger")
        self.assertEqual(doctor.workflow_triggers("on:\n  push: {branches: [main, 'release/*'], tags: [v*]}\n"),
                         {"push": {"branches": ["main", "release/*"], "tags": ["v*"]}})
        self.assertEqual(doctor.workflow_triggers("on:\n  push:\n    branches:\n    - main\n    tags-ignore:\n    - 'v*'\n"),
                         {"push": {"branches": ["main"], "tags-ignore": ["v*"]}})
        self.assertIsNone(doctor.workflow_triggers("on: {push: {}}\n"), "a flow mapping for the whole of on: is not read")
        self.assertEqual(doctor.workflow_triggers("name: x\n"), {})

    def test_push_and_pull_request_filters(self):
        main = "main"
        self.assertTrue(doctor.runs_on_push({"push": {}}, main))
        self.assertFalse(doctor.runs_on_push({"push": {"tags": ["v*"]}}, main), "tags only: never a branch")
        self.assertTrue(doctor.runs_on_push({"push": {"tags": ["v*"], "branches": ["main"]}}, main))
        self.assertFalse(doctor.runs_on_push({"push": {"branches": ["release/**"]}}, main))
        self.assertFalse(doctor.runs_on_push({"push": {"branches-ignore": ["ma*"]}}, main))
        self.assertFalse(doctor.runs_on_push({"push": {"branches": ["*", "!main"]}}, main), "a later ! pattern excludes")
        self.assertTrue(doctor.runs_on_push({"push": {"branches": ["feature/*", "main"]}}, main))
        self.assertTrue(doctor.runs_on_pull_requests({"pull_request": {}}, main))
        self.assertTrue(doctor.runs_on_pull_requests({"merge_group": {}}, main))
        self.assertFalse(doctor.runs_on_pull_requests({"pull_request": {"branches": ["release"]}}, main), "only pull requests into another branch")

    def test_jobs_and_their_names(self):
        self.assertEqual(doctor.workflow_jobs(PUSH_ONLY), [("test", "Core tests"), ("publish", "")])
        self.assertEqual(doctor.workflow_jobs(DEPLOY), [("deploy-site", ""), ("push-image", "Push the image to the registry")])

    def test_a_job_that_builds_and_publishes_is_a_check(self):
        self.assertFalse(doctor.publishes("publish", "Build, sign and publish"), "a package that builds only after the merge")
        self.assertTrue(doctor.publishes("publish", "Tag both platforms"))
        self.assertTrue(doctor.publishes("deploy-trading-engine", ""))
        self.assertFalse(doctor.publishes("test", "Core tests"))

    def test_what_one_file_tells_the_check(self):
        gap = doctor.ci_gaps(PUSH_ONLY, "main")
        self.assertEqual([(j["id"], j["publishes"]) for j in gap["jobs"]], [("test", False), ("publish", True)])
        self.assertTrue(gap["paths"])
        self.assertIsNone(doctor.ci_gaps(BOTH, "main"))
        self.assertIsNone(doctor.ci_gaps("on:\n  push:\n    tags: [v*]\njobs:\n  build:\n    runs-on: x\n", "main"), "a release on a tag is no gap")
        self.assertIsNone(doctor.ci_gaps("on:\n  schedule:\n    - cron: '0 3 * * *'\n", "main"))


def repo_files(repo, *gaps, branch="main"):
    return {"repo": repo, "default_branch": branch, "gaps": [{"path": path, **doctor.ci_gaps(text, branch)} for path, text in gaps]}


class CiGap(unittest.TestCase):
    def check(self, *items):
        return doctor.check_ci_gap({"org": "acme", "workflow_files": list(items)})

    def test_one_decision_ready_ticket_per_repository_for_the_coordinator(self):
        (finding,) = self.check(repo_files("engine", (".github/workflows/core.yml", PUSH_ONLY), (".github/workflows/deploy.yml", DEPLOY)))
        self.assertEqual((finding.key, finding.check, finding.action, finding.repo, finding.lane, finding.kind),
                         ("ci_gap:engine", "ci_gap", "ticket", "engine", "coordinator", "ci-fix"))
        self.assertEqual(finding.paths, [".github/workflows/core.yml"], "a deploy-only workflow is listed, not asked to change")
        text = "\n".join(finding.evidence)
        self.assertIn("`.github/workflows/core.yml`", text)
        self.assertIn("(filtered by paths)", text)
        self.assertIn("`test` (Core tests)", text)
        self.assertIn("`push-image` (Push the image to the registry) [publishes]", text)
        # The ticket meets the ticket standard as the engine checks it.
        self.assertEqual(ticketstyle.title_problems(finding.ticket_title), [])
        for heading in ("What this is", "Why it matters", "If you accept", "If you decline", "Size and risk", "Who raised it",
                        ticketstyle.DETAILS_HEADING):
            self.assertIn(f"### {heading}", finding.ticket_body)
        self.assertIn("For the system: key doctor/ci_gap/engine", finding.ticket_body)
        self.assertNotIn("Shift doctor:", finding.ticket_title)

    def test_filed_once_until_the_set_of_workflows_changes(self):
        (first,) = self.check(repo_files("engine", (".github/workflows/core.yml", PUSH_ONLY)))
        more_jobs = PUSH_ONLY.replace("  publish:\n", "  lint:\n    runs-on: x\n  publish:\n")
        (same,) = self.check(repo_files("engine", (".github/workflows/core.yml", more_jobs)))
        self.assertEqual(first.fingerprint, same.fingerprint, "a job added to the same file is the same ticket")
        (other,) = self.check(repo_files("engine", (".github/workflows/core.yml", PUSH_ONLY), (".github/workflows/lint.yml", PUSH_ONLY)))
        self.assertNotEqual(first.fingerprint, other.fingerprint)

    def test_only_publishing_or_covered_is_no_finding(self):
        self.assertEqual(self.check(repo_files("site", (".github/workflows/deploy.yml", DEPLOY))), [])
        self.assertEqual(self.check({"repo": "app", "default_branch": "main", "gaps": []}), [])

    def test_a_workflow_meant_to_run_after_a_merge_says_so(self):
        """the lab repository's lab-running and lab-verify check what the lab runs once
        master moved: nothing to check on a pull request (lab-infra#486)."""
        marked = "# after-merge-only: checks what the lab runs once master moved\n" + PUSH_ONLY
        gap = doctor.ci_gaps(marked, "main")
        self.assertEqual(gap["after_merge"], "checks what the lab runs once master moved")
        self.assertEqual(doctor.ci_gaps(PUSH_ONLY, "main")["after_merge"], "")
        self.assertEqual(doctor.after_merge_only("# after-merge-only:   \n"), "", "a marker with no why does not count")
        self.assertEqual(doctor.after_merge_only("    run: echo '# after-merge-only: x'\n"), "", "only a whole-line comment")
        self.assertEqual(self.check(repo_files("lab", (".github/workflows/lab-running.yml", marked))), [])
        (finding,) = self.check(repo_files("lab", (".github/workflows/lab-running.yml", marked), (".github/workflows/core.yml", PUSH_ONLY)))
        self.assertEqual(finding.paths, [".github/workflows/core.yml"], "listed, not asked to change")
        self.assertIn("runs only after a merge on purpose (checks what the lab runs once master moved)", "\n".join(finding.evidence))

    def test_a_public_repository_may_get_it(self):
        self.assertIn("ci_gap", doctor.PUBLIC_SAFE, "workflow names are the repository's own, no lab facts")


def schedule_item(sid="news", kind="digest", when="daily 07:00", interval=24.0, runs=(), digests=(), first_seen=None, hourly=False):
    return {"id": sid, "name": sid.title(), "kind": kind, "when": when, "hourly": hourly, "interval_hours": interval,
            "first_seen": first_seen or ago(days=30), "runs": list(runs), "digests": list(digests), "digests_from": ago(days=10)}


def run(run_id, created, minutes=5, conclusion="success", status="completed"):
    start = datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return {"id": run_id, "created_at": created, "updated_at": iso(start + timedelta(minutes=minutes)), "status": status, "conclusion": conclusion,
            "url": f"https://github.com/acme/agents/actions/runs/{run_id}"}


def digest(number, created, title="News: 2026-11-30"):
    return {"number": number, "created_at": created, "title": title, "url": f"https://github.com/acme/agents/issues/{number}"}


class SilentSchedules(unittest.TestCase):
    def check(self, *items, workflows=()):
        return doctor.check_silent_schedules({"org": "acme", "control_repo": "agents", "taken_at": iso(TAKEN),
                                              "schedule_health": {"runs_from": ago(days=15), "schedules": list(items), "workflows": list(workflows)}})

    def test_a_healthy_job_says_nothing(self):
        created = ago(hours=14)
        self.assertEqual(self.check(schedule_item(runs=[run(1, created)], digests=[digest(5, ago(hours=13, minutes=57))])), [])

    def test_no_run_for_twice_its_interval(self):
        (finding,) = self.check(schedule_item(runs=[run(1, ago(days=3))], digests=[digest(5, ago(days=3))]))
        self.assertEqual((finding.key, finding.action, finding.repo, finding.lane), ("silent_schedules:news", "ticket", "agents", "coordinator"))
        self.assertEqual(finding.facts["problems"], ["no_run"])
        self.assertIn("more than twice its interval of 24.0 h", finding.evidence[0])

    def test_a_green_run_that_filed_nothing_is_the_dead_loop(self):
        (finding,) = self.check(schedule_item(runs=[run(2, ago(hours=3))], digests=[digest(5, ago(hours=27))]))
        self.assertEqual(finding.facts["problems"], ["success_without_digest"])
        self.assertIn("the workflow is green while the job did nothing", finding.evidence[0])

    def test_a_green_run_whose_digest_says_it_failed(self):
        (finding,) = self.check(schedule_item(runs=[run(2, ago(hours=3))], digests=[digest(6, ago(hours=2, minutes=58), "News: 2026-11-30 (failed)")]))
        self.assertEqual(finding.facts["problems"], ["success_but_failed"])

    def test_green_runs_that_lacked_ledgers_are_said(self):
        def lacked(number, hours, names=("grants", "runs")):
            return dict(digest(number, ago(hours=hours)), lost=list(names))
        few = self.check(schedule_item(runs=[run(1, ago(hours=3))], digests=[lacked(5, 2.95)]),
                         schedule_item("morning", runs=[run(2, ago(hours=30))], digests=[lacked(6, 29.95)]))
        self.assertEqual([(f.key, f.severity, f.action) for f in few], [("silent_schedules:ledgers", "info", "none")], "one run of the last day")
        self.assertIn("`news`", few[0].evidence[0])
        self.assertIn("2 missing (grants, runs)", few[0].evidence[0])
        many = self.check(schedule_item(runs=[run(n, ago(hours=n)) for n in (1, 5, 9)], digests=[lacked(20 + n, n - 0.05) for n in (1, 5, 9)]))
        self.assertEqual([(f.key, f.severity, f.action, f.repo, f.lane) for f in many], [("silent_schedules:ledgers", "slow", "ticket", "agents", "coordinator")])
        self.assertIn("3 scheduled runs worked without some of the ledgers", many[0].title)
        self.assertEqual(self.check(schedule_item(runs=[run(1, ago(hours=3))], digests=[digest(5, ago(hours=2.95))])), [])

    def test_the_same_silence_is_the_same_finding(self):
        one = self.check(schedule_item(runs=[run(1, ago(days=3))]))[0].fingerprint
        later = doctor.check_silent_schedules({"org": "acme", "control_repo": "agents", "taken_at": iso(TAKEN + timedelta(hours=5)),
                                               "schedule_health": {"runs_from": ago(days=15), "schedules": [schedule_item(runs=[run(1, ago(days=3))])]}})
        self.assertEqual(one, later[0].fingerprint, "filed once while it stays silent")

    def test_a_new_job_is_not_silent(self):
        self.assertEqual(self.check(schedule_item(first_seen=ago(hours=30))), [])
        (finding,) = self.check(schedule_item(first_seen=ago(hours=50)))
        self.assertEqual(finding.facts["problems"], ["no_run"])

    def test_a_weekly_job_and_a_wrapup(self):
        self.assertEqual(self.check(schedule_item(when="mon 08:00", interval=168.0, runs=[run(1, ago(days=8))], digests=[digest(5, ago(days=8))])), [])
        self.assertEqual(self.check(schedule_item(kind="wrapup", runs=[run(1, ago(hours=2))], digests=[])), [], "a wrap-up files only for a new call")

    def test_an_hourly_doctor_that_went_quiet_and_came_back(self):
        runs = [run(10 + i, ago(hours=h)) for i, h in enumerate((1, 2, 3, 9, 10))]
        found = self.check(schedule_item("shift-doctor", kind="doctor", when="hourly :20", interval=1.0, hourly=True, runs=runs,
                                         digests=[digest(7, ago(hours=1))]))
        (gap,) = found
        self.assertEqual((gap.action, gap.severity), ("none", "info"))
        self.assertIn("6.0 h with no run", gap.summary)

    def test_a_doctor_must_write_once_a_day(self):
        runs = [run(10 + h, ago(hours=h)) for h in range(1, 60)]
        (finding,) = self.check(schedule_item("shift-doctor", kind="doctor", when="hourly :20", interval=1.0, hourly=True, runs=runs,
                                              digests=[digest(7, ago(hours=50))]))
        self.assertEqual(finding.facts["problems"], ["no_digest"])

    def test_the_control_repositorys_crons(self):
        found = {f.key: f for f in self.check(workflows=[
            {"id": 11, "path": ".github/workflows/heartbeat.yml", "state": "disabled_inactivity", "interval_minutes": 60},
            {"id": 12, "path": ".github/workflows/nightly.yml", "state": "disabled_manually", "interval_minutes": 1440},
            {"id": 13, "path": ".github/workflows/tick.yml", "state": "active", "interval_minutes": 10, "last_run_at": ago(minutes=55), "last_run_url": "u"},
            {"id": 14, "path": ".github/workflows/ok.yml", "state": "active", "interval_minutes": 10, "last_run_at": ago(minutes=12)},
        ])}
        rearm = found["silent_schedules:workflow:.github/workflows/heartbeat.yml"]
        self.assertEqual((rearm.action, rearm.rearm), ("rearm", {"workflow_id": 11, "path": ".github/workflows/heartbeat.yml"}))
        self.assertEqual(found["silent_schedules:workflow:.github/workflows/nightly.yml"].action, "none", "never switch on what a person switched off")
        self.assertEqual(found["silent_schedules:workflow:.github/workflows/tick.yml"].action, "ticket")
        self.assertNotIn("silent_schedules:workflow:.github/workflows/ok.yml", found)

    def test_the_longest_wait_between_slots(self):
        def interval(when):
            return schedules.interval_hours(schedules.parse("x", f"---\nname: X\nwhen: {when}\ntools: [github-read{', lab-read' if 'hourly' in when else ''}]\nmay_file: 0\nrepos: any\n{'kind: doctor' if 'hourly' in when else ''}\n---\nWrite the opening from what you read today.\n"))
        self.assertEqual(interval("hourly :20"), 1.0)
        self.assertEqual(interval("daily 07:00"), 24.0)
        self.assertEqual(interval("weekdays 07:00"), 72.0)
        self.assertEqual(interval("mon 07:00"), 168.0)
        self.assertEqual(interval("mon,wed,fri 07:10"), 72.0)
        self.assertEqual(interval("monthly 1 10:00"), 744.0)

    def test_cron_waits(self):
        self.assertEqual(doctor_steps.cron_minutes('    - cron: "7,17,27,37,47,57 * * * *"\n'), 10)
        self.assertEqual(doctor_steps.cron_minutes("  - cron: '43 * * * *'  # hourly\n"), 60)
        self.assertEqual(doctor_steps.cron_minutes("- cron: '*/15 * * * *'\n- cron: '0 3 * * *'\n"), 1440)
        self.assertEqual(doctor_steps.cron_minutes("on: push\n"), 0)


def finding(key, value):
    return doctor.Finding(key, "lanes", "slow", key, key, [], "ticket", "lab", {"v": value})


class WriteUp(unittest.TestCase):
    def state(self, findings, written):
        state, _ = doctor.update_state({}, findings, TAKEN - timedelta(hours=1))
        if written:
            state["written_at"] = iso(written)
        return state

    def test_identical_findings_within_a_day_skip_the_model(self):
        now = [finding("a", 1), finding("b", 2)]
        due, why = doctor.write_up_due(self.state(now, TAKEN - timedelta(hours=3)), now, TAKEN)
        self.assertEqual((due, why), (False, "the same findings as the last run"))

    def test_any_change_writes(self):
        before = self.state([finding("a", 1), finding("b", 2)], TAKEN - timedelta(hours=1))
        self.assertTrue(doctor.write_up_due(before, [finding("a", 1), finding("b", 3)], TAKEN)[0], "changed")
        self.assertTrue(doctor.write_up_due(before, [finding("a", 1)], TAKEN)[0], "cleared")
        self.assertTrue(doctor.write_up_due(before, [finding("a", 1), finding("b", 2), finding("c", 1)], TAKEN)[0], "new")

    def test_once_a_day_regardless(self):
        now = [finding("a", 1)]
        self.assertEqual(doctor.write_up_due(self.state(now, TAKEN - timedelta(hours=25)), now, TAKEN), (True, "no write-up in 24 h"))
        self.assertTrue(doctor.write_up_due(self.state(now, None), now, TAKEN)[0], "never written: write")

    def test_a_state_from_before_the_digest_compares_finding_by_finding(self):
        now = [finding("a", 1)]
        state = self.state(now, TAKEN - timedelta(hours=2))
        del state["findings_digest"]
        self.assertFalse(doctor.write_up_due(state, now, TAKEN)[0])

    def test_the_state_keeps_what_the_next_run_needs(self):
        state, _ = doctor.update_state({"written_at": "2026-11-30T10:00:00Z", "schedules_seen": {"news": "x"}, "workflow_cache": {"app": {}}},
                                       [finding("a", 1)], TAKEN)
        self.assertEqual((state["written_at"], state["schedules_seen"]), ("2026-11-30T10:00:00Z", {"news": "x"}))
        self.assertEqual(state["findings_digest"], doctor.findings_digest([finding("a", 1)]))


if __name__ == "__main__":
    unittest.main()
