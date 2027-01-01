"""A work run reads "Writing" only once its sandbox has started (ticket 5698, part of ticket 455).

On 2026-12-01 two runs showed as "Writing" on the board for over an
hour while their model jobs had not been placed on any machine: the feed
called a run's step `agent` as soon as its `Agent` job was listed, queued or
not. Until the model job itself is in progress, the feed says "Waiting for
sandbox" and how long it has waited; past feed.SANDBOX_STRANDED_MINUTES it is
marked stranded.

The jobs below are shaped as GitHub's "List jobs for a workflow run" answers
(REST API version 2022-11-28, docs.github.com/en/rest/actions/workflow-jobs,
read 2026-12-25): `status` is one of queued, in_progress, completed, waiting,
requested, pending; `created_at` is when the job was queued; `started_at` is
set by GitHub even for a queued job, so it does not say the job started;
`runner_name` is null until a runner picks the job up. The shift doctor
reads the same fields the same way (scripts/agentlib/doctor.py, the queued
job checks: status queued, waiting or pending, timed from `created_at`).

Every job handed to the fake is checked against real answers recorded from
GitHub (tests/fixtures/github-run-jobs-recorded.json, 2026-12-25, a public
repository's run with two queued jobs and one with two finished jobs):
`real_job` refuses a key the recorded jobs do not have or lack, a status
outside the documented set, a conclusion or completion time before the job
completed, and a runner before the job started, as GitHub never answers so.
No in-progress job could be recorded; its shape is the documented one, the
same keys with a runner and no conclusion.
"""

import json
import os
import unittest
from datetime import timedelta

import fake_github as fx
from agentlib import feed, markers
import test_status as status_tests

RUN = 7001
RECORDED = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "github-run-jobs-recorded.json")))
JOB_KEYS = frozenset(RECORDED["queued"][0])
# The job statuses GitHub documents for this call (REST API 2022-11-28, read 2026-12-25).
JOB_STATUSES = ("queued", "in_progress", "completed", "waiting", "requested", "pending")
CONCLUSIONS = ("success", "failure", "neutral", "cancelled", "skipped", "timed_out", "action_required")


def real_job(found: dict) -> dict:
    """The job if GitHub could answer it so, else AssertionError: the fake's jobs are held to the recorded ones."""
    if set(found) != JOB_KEYS:
        raise AssertionError(f"not a job's keys: extra {sorted(set(found) - JOB_KEYS)}, missing {sorted(JOB_KEYS - set(found))}")
    if found["status"] not in JOB_STATUSES:
        raise AssertionError(f"not a job status: {found['status']!r}")
    done, running = found["status"] == "completed", found["status"] in ("in_progress", "completed")
    if done != (found["conclusion"] in CONCLUSIONS) or (found["conclusion"] is not None and found["conclusion"] not in CONCLUSIONS):
        raise AssertionError(f"a {found['status']} job with conclusion {found['conclusion']!r}")
    if done != (found["completed_at"] is not None):
        raise AssertionError(f"a {found['status']} job with completed_at {found['completed_at']!r}")
    if not running and (found["runner_name"] is not None or found["runner_id"] is not None):
        raise AssertionError(f"a {found['status']} job on a runner")
    if not (isinstance(found["created_at"], str) and isinstance(found["started_at"], str)):
        raise AssertionError("created_at and started_at are always set, a queued job's too")
    return found


def job(job_id, name, status, created_minutes_ago, conclusion=None, runner=None):
    """A job of this run, made from a recorded one: its keys, its nulls, its `started_at` equal to `created_at` while queued."""
    created = markers.iso(fx.NOW - timedelta(minutes=created_minutes_ago))
    base = RECORDED["completed" if status == "completed" else "queued"][0]
    running = status in ("in_progress", "completed")
    return real_job(dict(base, id=job_id, run_id=RUN, workflow_name="Work", name=name, status=status, conclusion=conclusion,
                         created_at=created, started_at=created, completed_at=created if status == "completed" else None,
                         runner_name=runner if running else None, runner_id=1 if running and runner else None,
                         runner_group_id=1 if running and runner else None, runner_group_name="Default" if running and runner else None,
                         labels=["acme-lab-shell"] if name == "Agent" else ["acme-lab"], steps=[]))


def prepared(minutes_ago):
    """Prepare and the ticket job are done: the run is past preparing."""
    return [job(1, "Fetch the ledgers from the lab", "completed", minutes_ago + 6, "success", "lab-1"),
            job(2, "Prepare", "completed", minutes_ago + 5, "success", "lab-1"),
            job(3, "Ticket (author)", "completed", minutes_ago + 1, "success", "lab-2")]


class SandboxWait(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = fx.cfg()
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.plan = {
            "generated_at": markers.iso(fx.NOW), "actions": [], "waiting": [], "warnings": [],
            "active_runs": {"work": ["app#7"], "review": []}, "accounts": {"count": 2, "limited": {}},
            "fleet": {"slots": {"in_use": 1, "capacity": 3}},
            "status": {"items": [status_tests.ThisTick().item(7)], "merged": [], "merged_complete": True, "warnings": []},
        }
        self.gh.runs = [dict(fx.run("work app#7 new a2", created=fx.ago(minutes=60)), id=RUN, run_started_at=fx.ago(minutes=60))]

    def entry(self, jobs) -> dict:
        self.gh.jobs = {RUN: [real_job(dict(j)) for j in jobs]}
        document = feed.build(self.cfg, self.gh, self.plan, [], fx.NOW, run_id=fx.TICK_RUN)
        (working,) = document["working"]
        self.assertEqual(document["waiting"], [])
        return working

    def test_queued_model_job_waits_for_a_sandbox_with_its_time(self) -> None:
        found = self.entry(prepared(12) + [job(4, "Agent", "queued", 12)])

        self.assertEqual(found["phrase"], "Waiting for sandbox · 12 min")
        self.assertNotIn("Writing", found["phrase"])
        self.assertEqual(found["lane"], "working")
        self.assertEqual(found["sandbox_wait"], {"since": fx.ago(minutes=12), "minutes": 12, "stranded": False})
        self.assertIn("sandbox", found["plain"])

    def test_every_status_before_the_start_is_a_wait(self) -> None:
        for status in ("queued", "waiting", "pending", "requested"):
            with self.subTest(status=status):
                found = self.entry(prepared(3) + [job(4, "Agent", status, 3)])
                self.assertEqual(found["phrase"], "Waiting for sandbox · 3 min")

    def test_queued_waits_while_the_ticket_job_runs_before_the_model_job_is_listed(self) -> None:
        jobs = prepared(4)[:2] + [job(3, "Ticket (author)", "in_progress", 4, runner="lab-2")]
        found = self.entry(jobs)

        self.assertEqual(found["phrase"], "Waiting for sandbox · 4 min")
        self.assertEqual(found["sandbox_wait"]["since"], fx.ago(minutes=4))

    def test_started_sandbox_is_writing(self) -> None:
        found = self.entry(prepared(20) + [job(4, "Agent", "in_progress", 20, runner="acme-lab-shell-x1")])

        self.assertEqual(found["phrase"], "Writing")
        self.assertIsNone(found["sandbox_wait"])

    def test_started_after_waiting_switches_to_writing(self) -> None:
        jobs = prepared(40) + [job(4, "Agent", "queued", 40)]
        self.assertTrue(self.entry(jobs)["phrase"].startswith("Waiting for sandbox"))
        jobs[-1] = job(4, "Agent", "in_progress", 40, runner="acme-lab-shell-x1")
        self.assertEqual(self.entry(jobs)["phrase"], "Writing")

    def test_stranded_past_the_limit(self) -> None:
        waited = feed.SANDBOX_STRANDED_MINUTES + 35
        found = self.entry(prepared(waited) + [job(4, "Agent", "queued", waited)])

        self.assertEqual(found["phrase"], "Waiting for sandbox · 1 h 5 min · stranded")
        self.assertEqual(found["sandbox_wait"], {"since": fx.ago(minutes=waited), "minutes": waited, "stranded": True})
        self.assertIn("stranded", found["plain"].lower())

    def test_just_under_the_limit_is_not_stranded(self) -> None:
        waited = feed.SANDBOX_STRANDED_MINUTES - 1
        found = self.entry(prepared(waited) + [job(4, "Agent", "queued", waited)])
        self.assertFalse(found["sandbox_wait"]["stranded"])
        self.assertNotIn("stranded", found["phrase"])

    def test_fix_run_waiting_for_its_sandbox_says_so_with_its_round(self) -> None:
        self.gh.runs = [dict(fx.run("work app#7 fix a2", created=fx.ago(minutes=60)), id=RUN)]
        found = self.entry(prepared(8) + [job(4, "Agent", "queued", 8)])

        self.assertTrue(found["phrase"].startswith("Waiting for sandbox · 8 min"), found["phrase"])
        self.assertIsNotNone(found["sandbox_wait"])

    def test_the_words(self) -> None:
        self.assertEqual(feed.working_words("agent", "agent"), "Writing")
        self.assertEqual(feed.working_words("agent", "agent", sandbox={"minutes": 0, "stranded": False}), "Waiting for sandbox · 0 min")
        self.assertEqual(feed.working_words("agent", "agent", sandbox={"minutes": 125, "stranded": True}),
                         "Waiting for sandbox · 2 h 5 min · stranded")
        self.assertEqual(feed.working_words("agent", "agent", review_round=(1, 2), sandbox={"minutes": 5, "stranded": False}),
                         "Waiting for sandbox · 5 min · fix round 1 of 2")


class RecordedJobs(unittest.TestCase):
    """The stand-in's jobs against GitHub's own answers."""

    def test_the_recorded_answers_pass_the_check(self) -> None:
        for found in RECORDED["queued"] + RECORDED["completed"]:
            copy = dict(found)
            self.assertIs(real_job(copy), copy)
        queued = RECORDED["queued"][0]
        self.assertEqual((queued["status"], queued["conclusion"], queued["runner_name"]), ("queued", None, None))
        self.assertEqual(queued["started_at"], queued["created_at"], "GitHub sets started_at on a job no runner took")

    def test_the_check_refuses_what_github_never_answers(self) -> None:
        queued, done = RECORDED["queued"][0], RECORDED["completed"][0]
        for bad in (dict(queued, status="running"), dict(queued, conclusion="success"), dict(queued, runner_name="lab-1"),
                    dict(queued, completed_at=queued["created_at"]), dict(done, conclusion=None), dict(done, conclusion="passed"),
                    {k: v for k, v in queued.items() if k != "created_at"}, dict(queued, sandbox=True), dict(queued, started_at=None)):
            with self.subTest(bad=bad):
                with self.assertRaises(AssertionError):
                    real_job(bad)

    def test_a_recorded_queued_job_as_the_model_job_waits_for_a_sandbox(self) -> None:
        wait = SandboxWait("test_the_words")
        wait.setUp()
        recorded = dict(RECORDED["queued"][0], name="Agent", run_id=RUN, created_at=fx.ago(minutes=7), started_at=fx.ago(minutes=7))
        found = wait.entry(prepared(7) + [recorded])
        self.assertEqual(found["phrase"], "Waiting for sandbox · 7 min")


if __name__ == "__main__":
    unittest.main()
