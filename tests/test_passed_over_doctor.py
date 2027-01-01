"""A required check that waits for a runner while its runner set starts newer
jobs (the shift doctor's `passed_over` check). The jobs are those of
2026-12-17, 01:30 to 02:20 UTC, on the lab's light pool."""

import base64
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
import doctor as doctor_steps
from agentlib import doctor, schedules

POOL = "lab-infra-amd64-w1"
BUILD = "Public build holds nothing private"
REQUIRED = [{"repo": "agents", "names": ["Unit tests", BUILD]}, {"repo": "lab-infra", "names": ["validate"]}]
VALUES = """image: x
required:
  agents: [Unit tests, Unit tests (as a copy), Public build holds nothing private]
  lab-infra: [validate]   # ten minutes
  brodec: ["CI ok"]

# The organisation
org: acme
other:
  site: [not this]
"""


def at(clock: str) -> str:
    return f"2026-12-17T{clock}:00Z"


def job(repo, name, made, started=None, labels=(POOL,), **over):
    return {"repo": repo, "name": name, "labels": list(labels), "created_at": at(made), "url": f"https://github.com/acme/{repo}/x", "head_branch": "main",
            "status": "completed" if started else "queued", "started_at": at(started or made), "runner_name": f"{POOL}-vzdzm-runner-cxglb" if started else "", **over}


def check(*jobs, now="02:10", required=REQUIRED):
    return doctor.check_passed_over({"taken_at": at(now), "lab_repo": "lab-infra", "required_checks": required, "jobs": list(jobs)})


# Newer validates that got the pool's runners that night.
NEWER = (job("lab-infra", "validate", "01:33", "01:46"), job("lab-infra", "validate", "01:49", "01:54"), job("lab-infra", "validate", "01:56", "02:05"))


class Check(unittest.TestCase):
    def test_the_night_the_public_build_waited(self):
        (found,) = check(job("agents", BUILD, "01:30"), *NEWER)
        self.assertEqual((found.check, found.severity, found.action, found.repo), ("passed_over", "block", "ticket", "lab-infra"))
        self.assertIn("still waiting after 40 minutes; 3 newer job(s) started first", "\n".join(found.evidence))
        self.assertIn("lab-infra: validate (3)", found.evidence[-1])
        self.assertIn("does not move it up", found.ticket_body)
        self.assertEqual(found.rerun, {}, "a re-run enters the same draw")

    def test_one_that_got_its_runner_since_the_last_look_is_still_told(self):
        waited = job("agents", BUILD, "01:30", "02:19")
        (found,) = check(waited, *NEWER, now="02:30")
        self.assertEqual(found.severity, "slow")
        self.assertIn("started after 49 minutes", "\n".join(found.evidence))
        self.assertEqual(check(waited, *NEWER, now="03:40"), [], "an older one was told before")

    def test_under_fifteen_minutes_is_a_queue(self):
        self.assertEqual(check(job("agents", BUILD, "01:30"), *NEWER, now="01:44"), [])

    def test_a_set_that_starts_nothing_newer_is_not_this_check(self):
        older = job("lab-infra", "validate", "01:20", "01:50")
        self.assertEqual(check(job("agents", BUILD, "01:30"), older), [])
        elsewhere = job("lab-infra", "validate", "01:49", "01:54", labels=("lab-infra-ci-any",))
        self.assertEqual(check(job("agents", BUILD, "01:30"), elsewhere), [])

    def test_a_newer_job_that_started_after_it_did_passed_nothing(self):
        self.assertEqual(check(job("agents", BUILD, "01:30", "01:50"), job("lab-infra", "validate", "01:49", "01:54")), [])

    def test_only_required_checks_on_our_own_runners(self):
        self.assertEqual(check(job("agents", "Pick a runner", "01:30"), *NEWER), [])
        hosted = ("ubuntu-latest",)
        self.assertEqual(check(job("agents", BUILD, "01:30", labels=hosted), job("lab-infra", "validate", "01:49", "01:54", labels=hosted)), [])

    def test_a_job_cancelled_in_the_queue_and_a_kept_result_are_no_wait(self):
        self.assertEqual(check(job("agents", BUILD, "01:30", status="completed"), *NEWER), [])
        kept = job("agents", BUILD, "01:55", "01:37")        # attempt 2, its first attempt's result
        self.assertEqual(check(job("agents", "Unit tests", "01:30"), kept), [])

    def test_one_finding_a_set(self):
        found = check(job("agents", BUILD, "01:30"), job("agents", "Unit tests", "01:31"), *NEWER)
        self.assertEqual([f.key for f in found], [f"passed_over:{POOL}"])

    def test_nothing_required_known_is_silence_that_proves_nothing(self):
        self.assertEqual(check(job("agents", BUILD, "01:30"), *NEWER, required=None), [])
        self.assertNotIn("passed_over", doctor.checks_that_ran({"required_checks": None}, None, []))
        self.assertIn("passed_over", doctor.checks_that_ran({"required_checks": REQUIRED}, None, []))

    def test_it_is_a_check_of_the_doctor(self):
        self.assertIn("passed_over", schedules.DOCTOR_CHECKS)
        self.assertIn("passed_over", [name for name, _ in doctor.CHECKS])
        self.assertNotIn("passed_over", doctor.PUBLIC_SAFE)


class FiledWhereItsFixIs(unittest.TestCase):
    """2026-12-25: three of the 16 tickets handed over to another repository were this finding (lab-infra#2371, #2376,
    #2378), filed in the lab's repository for required checks of agents. Its ticket now goes to the waiting checks'
    own repository when they are all of one, and the filing job files there; else to the lab's, as before."""

    def test_the_waiting_checks_repository(self):
        (found,) = check(job("agents", BUILD, "01:30"), job("agents", "Unit tests", "01:31"), *NEWER)
        self.assertEqual((found.repo, found.file_in), ("lab-infra", "agents"))
        before = found.fingerprint
        self.assertEqual(doctor.Finding(**{**found.__dict__, "file_in": ""}).fingerprint, before, "where it is filed is not in its fingerprint")

    def test_checks_of_several_repositories_or_of_the_lab_stay_with_the_lab(self):
        required = REQUIRED + [{"repo": "brodec", "names": ["CI ok"]}]
        (found,) = check(job("agents", BUILD, "01:30"), job("brodec", "CI ok", "01:31"), *NEWER, required=required)
        self.assertEqual(found.file_in, "")
        newer = (job("agents", BUILD, "01:33", "01:46"), job("agents", BUILD, "01:49", "01:54"), job("agents", BUILD, "01:56", "02:05"))
        (found,) = check(job("lab-infra", "validate", "01:30"), *newer)
        self.assertEqual(found.file_in, "", "the lab's own check: its repository already")


class TheFilingJobTakesIt(unittest.TestCase):
    """schedule.plan_doctor files the ticket in `file_in` when it files in that repository and may; else in `repo`.
    The finding's one ticket stays one: a ticket already filed for these facts (in the lab's repository too) is kept."""

    def setUp(self):
        import tempfile
        from pathlib import Path
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.inputs = self.root / "prepared" / "doctor"
        self.inputs.mkdir(parents=True)
        self.archive = self.root / "doctor-tar" / "schedule-in.tar"
        self.archive.parent.mkdir()
        self.output = self.root / "schedule-file" / "doctor.json"
        (self.found,) = check(job("agents", BUILD, "01:30"), *NEWER)

    def plan(self, repos=("lab-infra", "agents"), state=None, public=()):
        import contextlib
        import io
        from dataclasses import replace
        from unittest.mock import patch, seal
        import fake_github as fx
        import schedule
        made = schedules.parse("shift-doctor", "---\nname: Shift doctor\ncategory: doctor\nwhen: hourly :20\nkind: doctor\ntools: [github-read]\n"
                                                "may_file: 4\nrepos: any\nvisibility: any\n---\nWrite the digest from `findings.md`.\n")
        taken_at = at("02:10")
        cfg = replace(fx.cfg(), org="acme", plane=None, linear=None)
        schedule.write_json(str(self.inputs / "github.json"), {"checks": ["passed_over"], "control_repo": cfg.control_repo, "taken_at": taken_at})
        schedule.write_json(str(self.inputs / "state.json"), {"state": state or {}})
        schedule.handoff.pack(str(self.inputs.parent), str(self.archive))
        env = {"RUNNER_TEMP": str(self.root), "IN_SHA256": schedule.handoff.sha256(str(self.archive)), "GITHUB_OUTPUT": str(self.root / "outputs"),
               "DOCTOR_MODE": "act"}
        with (
            patch.dict("os.environ", env, clear=True),
            patch.object(schedule.runtime, "now", return_value=doctor.parse_time(taken_at)),
            patch.object(schedule.doctor_steps, "findings_from", return_value=([self.found], [])),
            patch.object(schedule.runtime, "github_from_env", autospec=True) as client,
            patch.object(schedule.runtime, "labelled_issues", autospec=True) as issues,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            gh = client.return_value
            gh.org_repos.side_effect = lambda org: [{"name": name, "private": name not in public, "visibility": "public" if name in public else "private",
                                                     "owner": {"login": org}} for name in (*repos, cfg.control_repo)]
            seal(gh)
            issues.side_effect = lambda github, org, name, labels, status: []
            self.assertEqual(schedule.plan_doctor(cfg, made), 0)
        return schedule.read_json(str(self.output))

    def test_filed_in_the_waiting_checks_repository(self):
        plan = self.plan()
        self.assertEqual([t["repo"] for t in plan["tickets"]], ["agents"])

    def test_one_it_does_not_file_in_or_a_public_one_goes_to_the_lab_as_before(self):
        self.assertEqual([t["repo"] for t in self.plan(repos=("lab-infra",))["tickets"]], ["lab-infra"])
        self.assertEqual([t["repo"] for t in self.plan(public=("agents",))["tickets"]], ["lab-infra"], "the finding carries lab facts")

    def test_an_open_ticket_in_the_lab_for_the_same_finding_keeps_it_one(self):
        held = {"findings": {self.found.key: {"ticket": "lab-infra#2371", "fingerprint": self.found.fingerprint, "first_seen": at("01:00")}}}
        plan = self.plan(state=held)
        self.assertEqual(plan["tickets"], [])
        self.assertTrue(any("already lab-infra#2371" in note for note in plan["notes"]), plan["notes"])


class Required(unittest.TestCase):
    def test_the_merge_queues_list(self):
        self.assertEqual(doctor.parse_required_checks(VALUES), [
            {"repo": "agents", "names": ["Unit tests", "Unit tests (as a copy)", BUILD]},
            {"repo": "lab-infra", "names": ["validate"]}, {"repo": "brodec", "names": ["CI ok"]}])

    def collector(self, lab_repo, content):
        gh = mock.Mock()
        gh.get.return_value = content
        return gh, doctor_steps.Collector(gh, "acme", [], doctor.parse_time(at("02:10")), lab_repo=lab_repo)

    def test_the_collector_reads_it_from_the_lab_repository(self):
        gh, collector = self.collector("lab", {"encoding": "base64", "content": base64.b64encode(VALUES.encode()).decode()})
        self.assertEqual([r["repo"] for r in collector.required_checks()], ["agents", "lab-infra", "brodec"])
        self.assertEqual(gh.get.call_args.args[0], "repos/acme/lab/contents/helm/merge-queue/values.yaml")

    def test_no_lab_or_no_file_is_none(self):
        self.assertIsNone(self.collector("", None)[1].required_checks())
        self.assertIsNone(self.collector("lab", None)[1].required_checks())


if __name__ == "__main__":
    unittest.main()
