"""The shift doctor's `ghost_runs` check, for runs GitHub lost before any job
(control#5448). On 2026-12-23 three merge-queue runs had waited 4 to
13 hours on "no job yet" (51139528308, 51062197568, 51021639770), long after the
queue had built their entries again, and every hour the doctor only listed them
in one ticket, past the first 40 as "and N more". A run with no job is
cancelled now; every run left in the ticket is named."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import doctor as doctor_script  # noqa: E402
from agentlib import doctor  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

NOW = datetime(2026, 12, 23, 23, 0, tzinfo=timezone.utc)
TAKEN = doctor.iso(NOW)


def run(id_, hours=2.0, jobs=0, waits_on="no job yet", title="merge queue: #5099 at 0d53e1a8f347 onto 9a1782edf94a", group=""):
    return {"id": id_, "status": "queued", "path": ".github/workflows/ci.yml", "title": title,
            "created": doctor.iso(NOW - timedelta(hours=hours)), "waits_on": waits_on, "jobs": jobs, "group": group}


def data(runs):
    return {"control_repo": "agents", "taken_at": TAKEN, "stuck_runs": runs}


class Check(unittest.TestCase):
    def test_a_run_with_no_job_is_cancelled_and_not_ticketed(self):
        (found,) = doctor.check_ghost_runs(data([run(51139528308)]))
        self.assertEqual((found.key, found.action, found.rerun), ("ghost_runs:lost:51139528308", "cancel",
                                                                   {"repo": "agents", "run_id": 51139528308, "cancel": True}))
        self.assertIn("run 51139528308", found.summary)
        self.assertEqual(doctor.correction_target(found), "agents run 51139528308")

    def test_a_cancel_refused_as_completed_is_named_a_ghost_in_the_report(self):
        (found,) = doctor.check_ghost_runs(data([run(51139528308)]))
        self.assertTrue(any("KNOWN_GHOST_RUNS" in line and "completed" in line for line in found.evidence))
        # What the report carries next to the outcome the file job writes (scripts/schedule.py `cancel_stranded`).
        report = doctor._finding_md(found, "Cancelling it was refused: 409.")
        self.assertIn("run 51139528308", report)
        self.assertIn("KNOWN_GHOST_RUNS", report)

    def test_one_that_outlived_the_cancels_gets_a_ticket_to_name_it_a_ghost(self):
        found = doctor.check_ghost_runs(data([run(51021639770, hours=13.5)]))
        self.assertEqual([f.key for f in found], ["ghost_runs:lost:51021639770", "ghost_runs:refused"])
        self.assertEqual(found[1].action, "ticket")
        self.assertIn("run 51021639770", found[1].ticket_body)
        self.assertIn("Add each to `KNOWN_GHOST_RUNS`", found[1].ticket_body)

    def test_no_ticket_asks_to_cancel_a_run(self):
        """2026-12-24: 18 runs on 13 tickets in a day were spent on cancelling a run, which no work run can."""
        found = doctor.check_ghost_runs(data([run(1, hours=13), run(2, jobs=1, group="agents-tick"), run(3, jobs=1), run(47899783263)]))
        tickets = [f for f in found if f.action == "ticket"]
        self.assertEqual({f.key for f in tickets}, {"ghost_runs:known", "ghost_runs:refused", "ghost_runs:2"})
        for finding in tickets:
            self.assertNotIn("gh run cancel", finding.ticket_body)
            self.assertNotIn("Cancel it", finding.ticket_body)

    def test_runs_that_wait_on_a_runner_are_not_cancelled(self):
        found = doctor.check_ghost_runs(data([run(51187676062, jobs=1, waits_on="a runner labelled lab-infra-ci-any")]))
        self.assertEqual([(f.key, f.action) for f in found], [("ghost_runs:waiting", "none")])
        self.assertIn("run 51187676062", found[0].evidence[0])

    def test_unread_jobs_are_never_a_lost_run(self):
        for jobs in (None, "0", False):
            found = doctor.check_ghost_runs(data([run(7, jobs=jobs, waits_on="jobs that could not be read")]))
            self.assertEqual([f.action for f in found], ["none"], jobs)

    def test_waiting_runs_are_never_cancelled(self):
        found = doctor.check_ghost_runs(data([{**run(8), "status": "waiting", "waits_on": "the environment agents"}]))
        self.assertEqual([f.action for f in found], ["none"])

    def test_at_most_a_few_cancels_a_run_and_the_rest_are_named(self):
        found = doctor.check_ghost_runs(data([run(n, hours=1.5) for n in range(1, doctor.LOST_RUN_CANCELS + 3)]))
        cancels = [f for f in found if f.action == "cancel"]
        self.assertEqual(len(cancels), doctor.LOST_RUN_CANCELS)
        (rest,) = [f for f in found if f.action == "none"]
        for n in (doctor.LOST_RUN_CANCELS + 1, doctor.LOST_RUN_CANCELS + 2):
            self.assertIn(f"run {n} ", " ".join(rest.evidence))
        self.assertIn("the next run of the doctor cancels it", rest.evidence[0])

    def test_every_run_is_named_past_the_first_forty(self):
        (found,) = doctor.check_ghost_runs(data([run(n, jobs=1, waits_on="a runner labelled lab-infra-ci-any") for n in range(1000, 1095)]))
        self.assertIn("and 55 more", found.evidence[-1])
        for n in range(1000, 1095):
            self.assertIn(f"run {n}", " ".join(found.evidence))

    def test_known_ghosts_are_not_cancelled(self):
        found = doctor.check_ghost_runs(data([run(47899783263)]))
        self.assertEqual([f.key for f in found], ["ghost_runs:known"])


class RunsOnGitHub:
    """Serves only the reads `stuck_runs` makes, in the shapes GitHub's REST API
    documents (docs.github.com/en/rest/actions/workflow-runs "List workflow runs
    for a repository" and /actions/workflow-jobs "List jobs for a workflow run",
    API version 2022-11-28, read 2026-12-23): `{"total_count", "jobs": [...]}`.
    Any other route is refused as GitHub refuses one it does not serve (404)."""

    def __init__(self, runs, jobs):
        self.runs, self.jobs = runs, jobs

    def paginate(self, path, params=None, key=None, max_pages=None):
        if path != "repos/example-org/agents/actions/runs" or key != "workflow_runs":
            raise GitHubError(404, "GET", path, "Not Found")
        return [r for r in self.runs if r["status"] == (params or {}).get("status")]

    def get(self, path):
        for run_id, answer in self.jobs.items():
            if path == f"repos/example-org/agents/actions/runs/{run_id}/jobs":
                if isinstance(answer, GitHubError):
                    raise answer
                return answer
        raise GitHubError(404, "GET", path, "Not Found")


def collector(gh):
    one = doctor_script.Collector.__new__(doctor_script.Collector)
    one.gh, one.org, one.control_repo, one.now, one.repos, one.problems = gh, "example-org", "agents", NOW, [{"name": "agents"}], []
    one.engine = one.left = gh
    one.workflow_text = lambda path: ""
    return one


class Probe(unittest.TestCase):
    def runs(self):
        made = doctor.iso(NOW - timedelta(hours=3))
        return [{"id": 1, "status": "queued", "path": ".github/workflows/ci.yml", "display_title": "merge queue: #4907", "created_at": made},
                {"id": 2, "status": "queued", "path": ".github/workflows/ci.yml", "display_title": "work app#1", "created_at": made},
                {"id": 3, "status": "queued", "path": ".github/workflows/ci.yml", "display_title": "work app#2", "created_at": made}]

    def test_the_job_count_is_what_github_answered_and_unread_is_none(self):
        gh = RunsOnGitHub(self.runs(), {
            1: {"total_count": 0, "jobs": []},
            2: {"total_count": 1, "jobs": [{"id": 9, "status": "queued", "labels": ["lab-infra-ci-any"]}]},
            3: GitHubError(502, "GET", "repos/example-org/agents/actions/runs/3/jobs", "Bad Gateway")})
        found = {r["id"]: r for r in collector(gh).stuck_runs()}
        self.assertEqual((found[1]["jobs"], found[1]["waits_on"]), (0, "no job yet"))
        self.assertEqual((found[2]["jobs"], found[2]["waits_on"]), (1, "a runner labelled lab-infra-ci-any"))
        self.assertEqual((found[3]["jobs"], found[3]["waits_on"]), (None, "jobs that could not be read"))
        actions = {f.key: f.action for f in doctor.check_ghost_runs({"control_repo": "agents", "taken_at": TAKEN, "stuck_runs": list(found.values())})}
        self.assertEqual(actions, {"ghost_runs:lost:1": "cancel", "ghost_runs:refused": "ticket", "ghost_runs:waiting": "none"}, "only the run GitHub listed no job for")


if __name__ == "__main__":
    unittest.main()
