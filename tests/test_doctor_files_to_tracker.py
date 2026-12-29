"""A doctor job may file its findings into the company's tracker, like a
digest (ticket 418, control#6137): `file_to: tracker` loads for `kind: doctor`,
its findings become tracker request entries, at most `may_file` of them, and
one already open in the tracker is never filed twice. A doctor that would
start work by itself (`auto_start`) stays refused. No network.

The plan runs through `schedule.plan_doctor` as tests/test_copilot_notice_planner.py
drives it: the copilot check's two notices (50% and 80% of the plan's
credits) are the findings."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch, seal

from test_copilot_shared_notices import lab_reading

import schedule
import fake_github
from agentlib import config, doctor, jobcatalogue, schedroute, schedules

JOB = """---
name: Media doctor
category: doctor
when: hourly :20
kind: doctor
tools: [github-read, lab-read]
may_file: {may_file}
{extra}repos: any
visibility: any
---
Write the opening of this hour's media doctor digest from `findings.md`.
"""

# A Plane tracker as business.yml's `tickets.plane` parses into (agentlib/config.py PlaneTickets).
PLANE = config.PlaneTickets(workspace="acme", url="https://plane.example.org", ready_label="agent-ready",
                            projects=(config.PlaneProject("ACME"),))


def job(may_file=4, extra="file_to: tracker\n"):
    return schedules.parse("media-doctor", JOB.format(may_file=may_file, extra=extra))


class TheJobLoads(unittest.TestCase):
    def test_a_doctor_may_file_to_the_tracker(self):
        # What a run writes, as the job catalogue tells people (agentlib/jobcatalogue.py
        # outputs_of): the same doctor files tracker items with `file_to: tracker`,
        # and GitHub tickets without it, as before.
        self.assertEqual(jobcatalogue.outputs_of(job()), ("digest", "tracker-items"))
        self.assertEqual(jobcatalogue.outputs_of(job(may_file="all")), ("digest", "tracker-items"))
        self.assertEqual(jobcatalogue.outputs_of(job(extra="")), ("digest", "tickets"))

    def test_refused_a_doctor_that_starts_work_by_itself(self):
        for extra in ("file_to: tracker\nauto_start: true\n", "auto_start: true\n"):
            with self.subTest(extra=extra), self.assertRaisesRegex(schedules.ScheduleError, "auto_start"):
                job(extra=extra)

    def test_refused_a_doctor_filing_to_the_tracker_with_nothing_to_file(self):
        with self.assertRaisesRegex(schedules.ScheduleError, "may_file` above 0"):
            job(may_file=0)


class ItsFindingsGoToTheTracker(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.inputs = self.root / "prepared" / "doctor"
        self.inputs.mkdir(parents=True)
        self.archive = self.root / "doctor-tar" / "schedule-in.tar"
        self.archive.parent.mkdir()
        self.output = self.root / "schedule-file" / "doctor.json"

    def plan(self, made, plane=PLANE, state=None, github=None, taken_at="2026-12-03T12:00:00Z", repos=()):
        cfg = replace(fake_github.cfg(), org="northwind", control_repo="northwind-control", control_repo_mode="gated", plane=plane, linear=None)
        schedule.write_json(str(self.inputs / "github.json"), {
            "checks": ["copilot"], "control_repo": "northwind-control", "taken_at": taken_at,
            "copilot": {"on": True, "month": "2026-12", "plan_credits": 20000, "engine_keys": ["northwind-"]},
        } if github is None else {"taken_at": taken_at, "control_repo": "northwind-control", **github})
        schedule.write_json(str(self.inputs / "state.json"), {"state": state or {}})
        schedule.handoff.pack(str(self.inputs.parent), str(self.archive))
        env = {"RUNNER_TEMP": str(self.root), "IN_SHA256": schedule.handoff.sha256(str(self.archive)),
               "GITHUB_OUTPUT": str(self.root / "outputs"), "DOCTOR_MODE": "act",
               "LAB_NUMBERS": schedule.doctor_steps.pack_lab(lab_reading(8000))}
        self.listed = []
        with (
            patch.dict("os.environ", env, clear=True),
            patch.object(schedule.runtime, "now", return_value=doctor.parse_time(taken_at)),
            patch.object(schedule.runtime, "github_from_env", autospec=True) as client,
            patch.object(schedule.runtime, "labelled_issues", autospec=True) as issues,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            gh = client.return_value
            # GitHub.org_repos' shape (GET /orgs/{org}/repos).
            gh.org_repos.side_effect = lambda org: [{"name": "northwind-control", "private": True, "visibility": "private", "owner": {"login": org}}] + list(repos)
            seal(gh)
            # The open issues of a repository, as runtime.labelled_issues returns them; none here.
            issues.side_effect = lambda github, org, name, labels, status: self.listed.append(name) or []
            self.assertEqual(schedule.plan_doctor(cfg, made), 0)
        return schedule.read_json(str(self.output))

    def test_each_finding_is_a_tracker_entry_and_no_github_issue(self):
        plan = self.plan(job())
        self.assertEqual(plan["tickets"], [])
        self.assertEqual(self.listed, [], "with a tracker, no GitHub issue list is read: the tick dedupes against the tracker")
        self.assertCountEqual([t["finding"] for t in plan["tracker"]], ["copilot:2026-12:share50", "copilot:2026-12:share80"])
        for item in plan["tracker"]:
            self.assertRegex(item["entry"]["identity"], schedroute.IDENTITY_RE)

    RED = {"repo": "app", "branch": "main", "workflow": ".github/workflows/ci.yml", "name": "CI", "since": "2026-12-03T07:00:00Z", "runs": 3, "url": "https://git.example/9",
           "at_least": False, "run_id": 9, "failed_at": "2026-12-03T10:00:00Z", "again": False, "moved": False, "broken": True, "jobs": ["`test`, step `Run tests`"]}

    def red_plan(self, github, repos=(), **more):
        return self.plan(job(), github={"checks": ["red_default"], "org": "northwind", "lab_red": [], "red_default": [], **github}, repos=repos, **more)

    def test_a_red_branch_goes_to_the_ghosts_of_the_repository_that_is_red(self):
        def repo(name, public=False):
            return {"name": name, "private": not public, "visibility": "public" if public else "private", "owner": {"login": "northwind"}}
        lab = [{"context": "lab/running/api", "state": "failure", "sha": "a" * 40, "since": "2026-12-03T07:00:00Z", "at_least": False}]
        ghosts = ["queued", "board:todo"]
        for what, github, repos, labels in (
                ("a private product", {"red_default": [self.RED]}, [repo("app")], [*ghosts, "repo:app"]),
                ("a public one", {"red_default": [self.RED]}, [repo("app", public=True)], [*ghosts, "repo:app"]),
                ("the control repository's own", {"red_default": [{**self.RED, "repo": "northwind-control"}]}, [], [*ghosts, "repo:northwind-control"]),
                ("one this job does not file in: the lead's, and no ghost starts", {"red_default": [self.RED]}, [], ["for:lead", "repo:northwind-control"]),
                ("the lab's running check", {"lab_red": lab, "lab_repo": "lab-infra"}, [repo("lab-infra")], [*ghosts, "repo:lab-infra", schedroute.LAB_LABEL])):
            with self.subTest(what):
                (item,) = self.red_plan(github, repos)["tracker"]
                self.assertEqual([label for label in item["entry"]["labels"] if not label.startswith("suggested:")], labels)

    def test_a_run_two_checks_start_again_is_started_once(self):
        def finding(check, run_id):
            return doctor.Finding(f"{check}:app:{run_id}", check, "slow", "t", "s", action="rerun", repo="app", rerun={"repo": "app", "run_id": run_id})
        with patch.object(schedule.checks, "run_checks", return_value=([finding("flakes", 9), finding("red_default", 9), finding("red_default", 10)], [])):
            plan = self.red_plan({}, [{"name": "app", "private": True, "visibility": "private", "owner": {"login": "northwind"}}])
        self.assertEqual([r["key"] for r in plan["reruns"]], ["flakes:app:9", "red_default:app:10"])

    def test_an_ended_ticket_comes_back_only_after_a_newer_run_failed(self):
        """A weekly workflow's red run says nothing of a repair merged after it: without this a ghost would start again every day."""
        finding = doctor.Finding("red_default:app:x", "red_default", "block", "t", "s", action="pr", newer="2026-12-03T10:00:00Z")
        key = schedroute.identity(schedroute.finding_fp("shift-doctor", finding.key), "2026-12-01")
        now = doctor.parse_time("2026-12-03T20:00:00Z")
        for ended, again in (("2026-12-03T12:00:00Z", ""), ("2026-12-03T09:00:00Z", "OPS-7"), ("2026-12-03T19:00:00Z", "")):
            with self.subTest(ended=ended):
                held = {"ticket": f"tracker:{key}", "ended_seen": ended}
                self.assertEqual(schedule.filed_again(None, None, None, finding, held, key, {key: "OPS-7"}, {}, now), again)

    def test_at_most_its_cap(self):
        plan = self.plan(job(may_file=1))
        self.assertEqual(len(plan["tracker"]), 1)
        self.assertEqual(plan["tickets"], [])

    def test_a_finding_already_open_in_the_tracker_is_not_filed_again(self):
        first = self.plan(job())
        state = first["state"]
        # What file_doctor records once the tick took the request (schedule.py: `tracker:<identity>`).
        for item in first["tracker"]:
            state["findings"][item["finding"]]["ticket"] = f"tracker:{item['entry']['identity']}"
        again = self.plan(job(), state=state)
        self.assertEqual((again["tracker"], again["tickets"]), ([], []))
        self.assertTrue(any("already" in note and "in the tracker" in note for note in again["notes"]), again["notes"])

    def test_with_no_tracker_its_findings_stay_github_issues(self):
        plan = self.plan(job(), plane=None)
        self.assertEqual(plan["tracker"], [])
        self.assertEqual(len(plan["tickets"]), 2)


SCHEDULES = Path(__file__).resolve().parent.parent / "schedules"


def shipped():
    """Every job the business ships in schedules/, as it loads. Here that is the
    media doctor, the shift doctor and both CI doctors; a business's copy
    (tests/make_copy.py, tests/fixtures/copy) ships its own jobs and is held to
    the same rule for each of them."""
    return schedules.load_all(str(SCHEDULES))


class TheRepositorysOwnDoctors(unittest.TestCase):
    """The shipped jobs, read from schedules/: each doctor that does not start
    work by itself may ask for the tracker, and each job that starts ghosts by
    itself (`auto_start: true`, the CI doctors here) stays as it is. Never
    skipped: every job a business ships is read, whichever it ships."""

    def with_tracker(self, name):
        text = (SCHEDULES / f"{name}.md").read_text()
        head, sep, body = text.partition("\n---\n")
        self.assertTrue(sep, f"{name}.md has front matter")
        return schedules.parse(name, f"{head}\nfile_to: tracker{sep}{body}")

    def test_the_media_doctor_loads_filing_to_the_tracker(self):
        doctors = [job for job in shipped() if job.kind == "doctor" and not job.auto_start]
        for job in doctors:
            with self.subTest(name=job.id):
                made = self.with_tracker(job.id)
                self.assertEqual((made.kind, made.file_to, made.auto_start), ("doctor", "tracker", False))
                self.assertEqual(jobcatalogue.outputs_of(made), ("digest", "tracker-items"))

    def test_a_ci_doctor_that_starts_ghosts_stays_as_it_is(self):
        for as_shipped in (job for job in shipped() if job.auto_start):
            with self.subTest(name=as_shipped.id):
                self.assertEqual(as_shipped.file_to, "github")
                with self.assertRaisesRegex(schedules.ScheduleError, "auto_start"):
                    self.with_tracker(as_shipped.id)


if __name__ == "__main__":
    unittest.main()
