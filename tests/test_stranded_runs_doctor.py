"""A run stranded in the queue (a job queued with no runner for hours) is
cancelled when its commit is superseded on its branch, and cancelled and
re-run once at its branch's head when its lane moved on past the job; the
shift doctor's `stranded_runs` check. brodec's run 47979470964
(main f20c305f, 2026-12-08) had a job queued 11 h, and main's next CI waited
behind it in the `ci-push` concurrency group for 1 h 40 m."""

import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
import doctor as doctor_steps
import schedule
from agentlib import doctor, schedules
from agentlib.github import GitHubError

import test_doctor_schedule

NOW = doctor.parse_time("2026-12-08T14:30:00Z")
OLD, NEW = "f20c305f" + "0" * 32, "b" * 40


def at(hours: float) -> str:
    return doctor.iso(NOW - timedelta(hours=hours))


def stranded(**over) -> dict:
    """brodec's run of 2026-12-08, as the collector records it."""
    run = {"repo": "brodec", "run_id": 47979470964, "attempt": 1, "workflow": "CI", "event": "push", "head_branch": "main", "head_sha": OLD,
           "branch_sha": NEW, "created_at": at(11), "url": "https://github.com/acme/brodec/actions/runs/47979470964", "same_repo": True,
           "stuck": [{"job_id": 9, "name": "Flutter — tests 2/2", "labels": ["lab-infra-amd64-ci-general"], "created_at": at(11), "url": "u9"}],
           "jobs": [{"job_id": 9, "labels": ["lab-infra-amd64-ci-general"], "created_at": at(11), "started_at": None, "runner_name": ""},
                    {"job_id": 8, "labels": ["lab-infra-amd64-ci-general"], "created_at": at(11), "started_at": at(10.7), "runner_name": "ci-general-runner-svf57"}],
           "pending": [{"run_id": 47990000000, "head_sha": NEW, "head_branch": "main", "created_at": at(1.7), "url": "u2"}]}
    run.update(over)
    return run


def check(*runs, jobs=()):
    return doctor.check_stranded_runs({"taken_at": doctor.iso(NOW), "stranded_runs": list(runs), "jobs": list(jobs)})


class Check(unittest.TestCase):
    def test_a_superseded_commit_is_cancelled(self):
        (found,) = check(stranded())
        self.assertEqual((found.check, found.action, found.repo, found.severity), ("stranded_runs", "cancel", "brodec", "block"))
        self.assertEqual(found.rerun, {"repo": "brodec", "run_id": 47979470964, "cancel": True})
        self.assertIn("queued with no runner, the oldest for 11.0 h", found.summary)
        self.assertTrue(any("1 later run(s) of CI wait behind it" in line for line in found.evidence))
        self.assertTrue(any("superseded: `main` is at `bbbbbbbbbbbb` now" in line for line in found.evidence))

    def test_a_dispatched_run_is_not_superseded_when_its_branch_moved(self):
        """2026-12-11: six bench-case dispatches on main waited over 2 h in the
        busy shell lane, main moved, and the doctor cancelled them as
        superseded. A dispatch is a deliberate one-off: reported, not cancelled."""
        (found,) = check(stranded(event="workflow_dispatch", created_at=at(2.5),
                                  stuck=[dict(stranded()["stuck"][0], created_at=at(2.5))]))
        self.assertEqual((found.action, found.severity), ("none", "info"))
        self.assertEqual(found.rerun, {})
        self.assertFalse(found.facts["superseded"])
        self.assertIn("dispatched by hand", found.evidence[-1])
        self.assertNotIn("superseded:", " ".join(found.evidence[:-1]))

    def test_a_push_run_superseded_by_a_newer_push_is_still_cancelled(self):
        (found,) = check(stranded(event="push", created_at=at(2.5), stuck=[dict(stranded()["stuck"][0], created_at=at(2.5))]))
        self.assertEqual(found.action, "cancel")
        self.assertEqual(found.rerun, {"repo": "brodec", "run_id": 47979470964, "cancel": True})
        self.assertTrue(found.facts["superseded"])

    def test_younger_than_two_hours_is_left(self):
        run = stranded(stuck=[dict(stranded()["stuck"][0], created_at=at(1.5))])
        self.assertEqual(check(run), [])

    def test_at_the_head_it_is_cancelled_and_rerun_once_when_the_lane_moved_on(self):
        (found,) = check(stranded(branch_sha=OLD))
        self.assertEqual(found.action, "cancel")
        self.assertEqual(found.rerun, {"repo": "brodec", "run_id": 47979470964, "cancel": True, "rerun_after": True})
        self.assertTrue(any("started 1 later job(s) with the same labels" in line for line in found.evidence))

    def test_at_the_head_a_lane_that_started_nothing_since_is_not_touched(self):
        """A busy or drained lane: re-running would only lose the job its place."""
        run = stranded(branch_sha=OLD, jobs=[stranded()["jobs"][0]])
        lane = [{"job_id": 3, "labels": ["lab-infra-amd64-ci-general"], "created_at": at(12), "started_at": at(11.5), "runner_name": "r"},
                {"job_id": 4, "labels": ["lab-infra-amd64-ci-kvm"], "created_at": at(5), "started_at": at(4), "runner_name": "r"}]
        (found,) = check(run, jobs=lane)
        self.assertEqual((found.action, found.severity), ("none", "info"))
        self.assertIn("the lane is busy or down", found.evidence[-1])
        # A later job on the same lane, from another run, that started: the lane moved on.
        (found,) = check(run, jobs=lane + [{"job_id": 5, "labels": ["lab-infra-amd64-ci-general"], "created_at": at(3), "started_at": at(2.9), "runner_name": "r"}])
        self.assertEqual(found.action, "cancel")

    def test_stranded_again_after_a_rerun_is_a_ticket(self):
        (found,) = check(stranded(branch_sha=OLD, attempt=2))
        self.assertEqual((found.action, found.repo), ("ticket", "brodec"))
        self.assertIn("## Done when", found.ticket_body)

    def test_a_run_from_elsewhere_is_not_rerun_and_an_unread_head_is_not_cancelled(self):
        (found,) = check(stranded(branch_sha=OLD, same_repo=False))
        self.assertEqual(found.action, "none")
        (found,) = check(stranded(branch_sha=""))
        self.assertEqual(found.action, "none")
        self.assertIn("could not be read", found.evidence[-1])

    def test_at_most_five_a_run(self):
        found = check(*[stranded(run_id=100 + n) for n in range(7)])
        self.assertEqual([f.action for f in found].count("cancel"), doctor.MAX_CANCELS)
        self.assertEqual(len(found), 7)

    def test_it_is_a_check_of_the_doctor(self):
        self.assertIn("stranded_runs", schedules.DOCTOR_CHECKS)
        self.assertIn("stranded_runs", [name for name, _ in doctor.CHECKS])
        self.assertNotIn("stranded_runs", doctor.CONTROL_REPO_CHECKS)


PINS = """on:
  workflow_dispatch:
  repository_dispatch:
    types: [x]
jobs:
  pins:
    runs-on: ${{ vars.PINS_RUNNER || 'lab-infra-amd64-rollout' }}
"""


def held(**over) -> dict:
    """The lab's pin bot of 2026-12-17: its run asks for the old set, the next waits."""
    job = {"job_id": 9, "name": "Lab follows main", "labels": ["lab-infra-amd64-w1"], "created_at": at(0.5), "url": "u9"}
    run = stranded(repo="lab-infra", run_id=49975617008, workflow="lab-follows-main", event="workflow_dispatch", created_at=at(0.52), branch_sha=NEW,
                   stuck=[job], jobs=[dict(job, started_at=at(0.5), runner_name="")], file=doctor.asks_for(PINS),
                   pending=[{"run_id": 49978836373, "head_sha": NEW, "head_branch": "main", "created_at": at(0.1), "url": "u2"}])
    run.update(over)
    return run


class HeldPlace(unittest.TestCase):
    """A run that never started, and the later ones of its workflow behind it."""

    def test_one_waiting_for_runners_its_workflow_left_is_cancelled(self):
        (found,) = check(held())
        self.assertEqual((found.action, found.severity), ("cancel", "block"))
        self.assertEqual(found.rerun, {"repo": "lab-infra", "run_id": 49975617008, "cancel": True})
        self.assertIn("held its workflow's one place for 30 minutes without starting", found.summary)
        self.assertIn("no longer asks for `lab-infra-amd64-w1`", found.evidence[-1])

    def test_one_whose_workflow_still_asks_for_them_is_told_not_cancelled(self):
        later = {"job_id": 3, "labels": ["lab-infra-amd64-w1"], "created_at": at(0.3), "started_at": at(0.2), "runner_name": "r"}
        same = held(file=doctor.asks_for(PINS.replace("rollout", "w1")))
        (found,) = check(same, jobs=[later])
        self.assertEqual((found.action, found.severity, found.rerun), ("none", "slow", {}))
        self.assertIn("give this workflow runners of its own", found.evidence[-1])
        self.assertEqual(check(same), [], "nothing passed it over: the lane is only busy")
        # a label is a whole word: `lab-infra-amd64-w1-large` is another set
        (found,) = check(held(file=doctor.asks_for(PINS.replace("rollout", "w1-large"))))
        self.assertEqual(found.action, "cancel")

    def test_a_dispatch_with_inputs_and_an_unread_file_are_not_cancelled(self):
        text = PINS.replace("workflow_dispatch:", "workflow_dispatch:\n    inputs:\n      case: {type: string}")
        self.assertIs(doctor.asks_for(text)["inputs"], True)
        for file in (doctor.asks_for(text), {}):
            (found,) = check(held(file=file))
            self.assertEqual((found.action, found.rerun), ("none", {}))

    def test_one_that_started_or_holds_nothing_up_or_is_young_is_left(self):
        started = held()["jobs"] + [{"job_id": 8, "labels": ["x"], "created_at": at(0.5), "started_at": at(0.4), "runner_name": "r"}]
        elsewhere = [dict(held()["pending"][0], head_branch="topic")]
        young = [dict(held()["stuck"][0], created_at=at(0.2))]
        for over in ({"jobs": started}, {"pending": []}, {"pending": elsewhere}, {"stuck": young}):
            self.assertEqual(check(held(**over)), [], over)


class Collector(unittest.TestCase):
    """What the prepare job reads: the queued and in-progress runs (one list
    each a private repository), and only for an old one its jobs, its
    branch's head and the runs pending behind it."""

    def gh(self, runs: dict, jobs: dict, heads: dict):
        asked = []
        gh = mock.Mock()

        def paginate(path, params=None, key=None, max_pages=50):
            asked.append((path, dict(params or {})))
            if path.endswith("/jobs"):
                return jobs.get(int(path.split("/")[-2]), [])
            return runs.get((path.split("/")[2], (params or {}).get("status")), [])
        gh.paginate.side_effect = paginate
        gh.branch_sha.side_effect = lambda org, repo, branch: heads.get((repo, branch))
        return gh, asked

    def test_an_old_run_with_a_job_queued_and_no_runner(self):
        run = {"id": 1, "run_attempt": 1, "name": "CI", "event": "push", "head_branch": "main", "head_sha": OLD, "created_at": at(11), "workflow_id": 5,
               "html_url": "u", "head_repository": {"full_name": "acme/brodec"}}
        young = dict(run, id=2, created_at=at(1))
        waiting = dict(run, id=3, head_sha=NEW, created_at=at(1.7))
        jobs = {1: [{"id": 9, "name": "Flutter — tests 2/2", "status": "queued", "runner_name": None, "labels": ["l"], "created_at": at(11), "html_url": "u9"},
                    {"id": 8, "name": "Engine", "status": "completed", "runner_name": "r", "labels": ["l"], "created_at": at(11), "started_at": at(10.9)}]}
        gh, asked = self.gh({("brodec", "in_progress"): [run, young], ("brodec", "pending"): [waiting], ("site", "in_progress"): [run]},
                            jobs, {("brodec", "main"): NEW})
        repos = [{"name": "brodec", "private": True}, {"name": "site", "private": False}]
        (found,) = doctor_steps.Collector(gh, "acme", repos, NOW).stranded_runs()
        self.assertEqual((found["repo"], found["run_id"], found["head_sha"], found["branch_sha"], found["same_repo"]), ("brodec", 1, OLD, NEW, True))
        self.assertEqual([j["job_id"] for j in found["stuck"]], [9])
        self.assertEqual([p["run_id"] for p in found["pending"]], [3])
        self.assertEqual(len(found["jobs"]), 2)
        self.assertFalse(any("/site/" in path for path, _ in asked), "a public repository is not read: the lab's lanes run only private ones")
        self.assertEqual(sum(1 for path, _ in asked if path.endswith("/jobs")), 1, "only the old run's jobs are read")
        self.assertEqual(found["file"], {}, "it started, so its workflow file is not read")
        # And `jobs` shares the queued list.
        collector = doctor_steps.Collector(gh, "acme", repos, NOW)
        collector.stranded_runs()
        before = len(asked)
        collector.status_runs("brodec", "queued")
        self.assertEqual(len(asked), before)

    def test_a_run_github_calls_pending_that_has_the_place(self):
        """2026-12-17: both runs of the pin bot were listed as pending; only the
        one with the place had a job."""
        first = {"id": 1, "run_attempt": 1, "name": "pins", "event": "workflow_dispatch", "head_branch": "main", "head_sha": OLD, "created_at": at(0.5),
                 "workflow_id": 5, "html_url": "u", "path": ".github/workflows/pins.yml", "head_repository": {"full_name": "acme/lab-infra"}}
        second = dict(first, id=2, created_at=at(0.1))
        jobs = {1: [{"id": 9, "name": "Pins", "status": "queued", "runner_name": "", "labels": ["lab-infra-amd64-w1"], "created_at": at(0.5), "html_url": "u9"}]}
        gh, asked = self.gh({("lab-infra", "pending"): [second, first]}, jobs, {("lab-infra", "main"): NEW})
        with mock.patch.object(doctor_steps, "_raw_file", return_value=PINS) as read:
            (found,) = doctor_steps.Collector(gh, "acme", [{"name": "lab-infra", "private": True, "default_branch": "main"}], NOW).stranded_runs()
        self.assertEqual((found["run_id"], [p["run_id"] for p in found["pending"]]), (1, [2]))
        self.assertEqual(found["file"], {"runs_on": "${{ vars.PINS_RUNNER || 'lab-infra-amd64-rollout' }}", "inputs": False})
        self.assertEqual(read.call_args.args[-2:], (".github/workflows/pins.yml", "main"))
        self.assertEqual(sum(1 for path, _ in asked if path.endswith("/jobs")), 1, "the run at the end of the line is not read")
        (told,) = check(found)
        self.assertEqual(told.action, "cancel")


class Cancel(unittest.TestCase):
    """The file job's step (act mode, the rerun token)."""

    def gh(self, statuses=("in_progress", "completed"), refuse=""):
        calls, seen = [], list(statuses)
        gh = mock.Mock()

        def request(method, path, params=None, body=None):
            calls.append((method, path))
            if refuse and path.endswith(refuse):
                raise GitHubError(403, method, path, "Resource not accessible by integration")
        gh.request.side_effect = request
        gh.get.side_effect = lambda path, **params: {"status": seen.pop(0) if seen else "completed"}
        return gh, calls

    def test_a_superseded_run_is_cancelled_only(self):
        gh, calls = self.gh()
        said = schedule.cancel_stranded(gh, "acme", {"repo": "brodec", "run_id": 47979470964, "cancel": True}, sleep=lambda s: None)
        self.assertEqual(calls, [("POST", "repos/acme/brodec/actions/runs/47979470964/cancel")])
        self.assertIn("Cancelled it", said)

    def test_at_the_head_it_is_rerun_once_it_finished_cancelling(self):
        gh, calls = self.gh()
        slept = []
        said = schedule.cancel_stranded(gh, "acme", {"repo": "brodec", "run_id": 1, "cancel": True, "rerun_after": True}, sleep=slept.append)
        self.assertEqual(calls, [("POST", "repos/acme/brodec/actions/runs/1/cancel"), ("POST", "repos/acme/brodec/actions/runs/1/rerun-failed-jobs")])
        self.assertEqual(len(slept), 2)
        self.assertIn("re-ran its cancelled jobs (once)", said)

    def test_still_cancelling_or_refused_says_so(self):
        gh, calls = self.gh(statuses=["in_progress"] * 20)
        said = schedule.cancel_stranded(gh, "acme", {"repo": "brodec", "run_id": 1, "cancel": True, "rerun_after": True}, sleep=lambda s: None)
        self.assertEqual(len(calls), 1)
        self.assertIn("re-run its failed jobs by hand", said)
        gh, calls = self.gh(refuse="/cancel")
        self.assertEqual(schedule.cancel_stranded(gh, "acme", {"repo": "brodec", "run_id": 1, "cancel": True, "rerun_after": True}, sleep=lambda s: None),
                         "Cancelling it was refused: 403.")
        self.assertEqual(len(calls), 1)


class InTheScheduledRun(test_doctor_schedule.DoctorRun):
    """The schedule's file job: observe mode says what it would do; act mode
    cancels with the rerun token, in the business's own repositories only."""

    def setUp(self):
        super().setUp()
        self.github["taken_at"] = doctor.iso(NOW)
        self.github["stranded_runs"] = [stranded(repo="app")]
        patcher = mock.patch.object(schedule, "CANCEL_LOOK_SECONDS", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_observe_mode_says_it_would_cancel(self):
        self.hand_over()
        self.assertEqual(self.run_file_job("observe"), 0)
        (digest,) = self.digests()
        self.assertIn("Observe mode: would cancel app run 47979470964.", digest[3])

    def test_act_mode_cancels(self):
        self.hand_over()
        os.environ["DOCTOR_MODE"] = "act"
        schedule.plan_tickets()
        self.assertEqual(self.outputs["rerun_repos"], "app")
        calls = []
        self.writer.request = lambda method, path, params=None, body=None: calls.append((method, path))
        os.environ["RERUN_TOKEN"] = "r"
        self.assertEqual(schedule.file(), 0)
        self.assertEqual(calls, [("POST", "repos/acme/app/actions/runs/47979470964/cancel")])
        (digest,) = self.digests()
        self.assertIn("Cancelled it, so the runs behind it in its concurrency group can start.", digest[3])

    def test_a_repository_not_the_business_is_never_touched(self):
        self.github["stranded_runs"] = [stranded(repo="elsewhere")]
        self.hand_over()
        os.environ["DOCTOR_MODE"] = "act"
        schedule.plan_tickets()
        self.assertEqual(self.outputs["rerun_repos"], "")


# The doctor's own tests run in test_doctor_schedule; this class runs only its own.
for _name in [n for n in dir(test_doctor_schedule.DoctorRun) if n.startswith("test_")]:
    if _name not in InTheScheduledRun.__dict__:
        setattr(InTheScheduledRun, _name, None)


if __name__ == "__main__":
    unittest.main()
