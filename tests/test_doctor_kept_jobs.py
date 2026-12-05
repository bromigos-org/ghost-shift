"""The shift doctor reads finished runs' jobs from the session store
(EXAMPLE-1276; control#1270, docs/sessions.md "Runs kept once").

What these tests hold:

  * Every check the doctor makes on a run's jobs (the lanes' waits, the
    stuck queues, the paid runners, the arch check) gives the same result
    from the jobs the store keeps as from GitHub's answer: the job list the
    checks read is the same, field for field (`Same`).
  * A finished run of the control repository whose jobs the store keeps
    costs no `actions/runs/N/jobs` read; a run it does not keep (one in
    progress, a re-run, another repository's, a record from before the store
    kept `created_at`) is read from GitHub; with the store down every run is
    GitHub's, under MAX_JOB_LISTS (`Reads`).
  * A run's jobs are read from GitHub at most once a snapshot, whichever
    checks ask (`Once`).

No network: GitHub is a fake, the store's record is made the way the store's
run and the store make it (session_tick.JOB_FIELDS, sessions.check_run_jobs)."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "sessions"))

import doctor as doctor_steps  # noqa: E402  (scripts/doctor.py)
import session_tick  # noqa: E402
import sessions as store  # noqa: E402  (sessions/sessions.py)
from agentlib import doctor, github, markers  # noqa: E402

CONTROL = "control"
LANE = {"label": "acme-lab", "namespace": "runners", "max_runners": 2, "file": "helm/arc-runners/values.yaml", "line": 5}


def at(minutes: float) -> str:
    return markers.iso(fg.NOW - timedelta(minutes=minutes))


def run(run_id: int, repo: str = CONTROL, minutes: float = 60, status: str = "completed", conclusion: str | None = "success", attempt: int = 1,
        path: str = ".github/workflows/work.yml") -> dict:
    return {"id": run_id, "name": "Work", "display_title": f"work app#{run_id} new a1", "path": path, "event": "workflow_dispatch", "status": status,
            "conclusion": conclusion, "created_at": at(minutes), "updated_at": at(minutes - 30), "run_attempt": attempt, "head_branch": "main",
            "html_url": f"https://github.com/acme/{repo}/actions/runs/{run_id}"}


def github_jobs(item: dict, repo: str = CONTROL) -> list:
    """GitHub's answer for a run's jobs: every field, steps and all. Waits of 25 minutes on the lab's lane, and one paid job."""
    created = markers.parse_time(item["created_at"])
    done = item["status"] == "completed"
    out = []
    for n, (name, label) in enumerate((("Prepare", "acme-lab"), ("Agent", "acme-lab"), ("Build", "blacksmith-4vcpu-ubuntu-2404"))):
        job_id = item["id"] * 10 + n
        made = created + timedelta(minutes=n)
        out.append({"id": job_id, "run_id": item["id"], "run_attempt": item["run_attempt"], "name": name, "labels": [label],
                    "status": "completed" if done else "queued", "conclusion": item["conclusion"] if done else None,
                    "created_at": markers.iso(made), "started_at": markers.iso(made + timedelta(minutes=25)) if done else None,
                    "completed_at": markers.iso(made + timedelta(minutes=29)) if done else None,
                    "runner_name": f"acme-lab-{n}" if done else None, "runner_group_name": "Default", "head_sha": "a" * 40,
                    "html_url": f"https://github.com/acme/{repo}/actions/runs/{item['id']}/job/{job_id}",
                    "steps": [{"name": "Set up job", "status": "completed", "conclusion": "success", "number": 1}]})
    return out


def kept(item: dict) -> dict:
    """The store's record of a run's jobs: what the store's run sends (JOB_FIELDS) and the store keeps (check_run_jobs)."""
    sent = [{key: job.get(key) for key in session_tick.JOB_FIELDS if job.get(key) is not None} for job in github_jobs(item)]
    return {"run_attempt": item["run_attempt"], "jobs": store.check_run_jobs(sent)}


class Fixture(unittest.TestCase):
    def setUp(self):
        self.addCleanup(github.KEPT_JOBS.clear)
        github.KEPT_JOBS.clear()
        self.runs = {CONTROL: [], "app": []}
        self.asked = []

    def paginate(self, path, params=None, key=None, max_pages=50):
        parts = path.split("/")
        repo = parts[2]
        if path.endswith("/jobs"):
            self.asked.append((repo, int(parts[5])))
            found = next(r for r in self.runs[repo] if r["id"] == int(parts[5]))
            return github_jobs(found, repo)
        if (params or {}).get("status") == "queued":
            return [r for r in self.runs[repo] if r["status"] == "queued"]
        return list(self.runs[repo])

    def collector(self):
        gh = mock.Mock()
        gh.paginate.side_effect = self.paginate
        repos = [{"name": CONTROL, "private": True}, {"name": "app", "private": True}]
        collector = doctor_steps.Collector(gh, "acme", repos, fg.NOW, control_repo=CONTROL)
        collector.window_runs = lambda name: list(self.runs[name])
        collector.lane_settings = mock.Mock(amd64="acme-amd64", lane="acme-lab", any=set(), unread=False)
        return collector

    def keep(self, *items):
        for item in items:
            github.KEPT_JOBS[(CONTROL, item["id"])] = kept(item)


class Same(Fixture):
    def test_every_check_on_a_runs_jobs_gives_the_same_from_the_store_as_from_github(self):
        finished = [run(100 + i, minutes=40 + 10 * i) for i in range(6)]
        self.runs[CONTROL] = finished
        from_github = self.collector()
        jobs_github, counted_github = from_github.jobs()
        arch_github = from_github.arch()
        self.assertEqual(len(self.asked), 6, "the store down: every run's jobs from GitHub")

        self.keep(*finished)
        self.asked.clear()
        from_store = self.collector()
        jobs_store, counted_store = from_store.jobs()
        arch_store = from_store.arch()
        self.assertEqual(self.asked, [], "every finished run from the store")
        self.assertEqual(from_store.job_reads, {"store": 6, "github": 0})

        # The job list every check reads is the same, field for field (the link is the run's own with /job/<id>).
        self.assertEqual(jobs_store, jobs_github)
        self.assertEqual(counted_store, counted_github)
        self.assertEqual(arch_store, arch_github)
        # And so is each check's result.
        github_data, store_data = ({"jobs": jobs_github}, {"jobs": jobs_store})
        for data in (github_data, store_data):
            data.update(taken_at=markers.iso(fg.NOW), window_hours=24, lab_repo="lab", control_repo=CONTROL, lanes=[LANE], job_runs=counted_github)
        stats = doctor.lane_stats(jobs_store, "acme-lab")
        self.assertEqual(stats, doctor.lane_stats(jobs_github, "acme-lab"))
        self.assertEqual((stats["jobs"], stats["p50"]), (12, 25.0), "the waits are read: created_at is kept")
        for check in (doctor.check_lanes, doctor.check_stuck, doctor.check_paid_runners):
            with self.subTest(check=check.__name__):
                self.assertEqual(check(store_data, None), check(github_data, None))
        self.assertTrue(doctor.check_lanes(store_data, None), "the lane's waits are found from the store's jobs")
        self.assertTrue(doctor.check_paid_runners(store_data, None))

    def test_the_store_keeps_every_field_the_doctor_reads_of_a_job(self):
        read = {"id", "name", "labels", "created_at", "started_at", "completed_at", "status", "conclusion", "runner_name"}
        self.assertLessEqual(read, set(session_tick.JOB_FIELDS))
        (job,) = kept(run(7))["jobs"][:1]
        self.assertEqual(read, set(job), "and the store keeps each of them")
        self.assertIsNone(store.check_run_jobs([{"id": 1, "created_at": "yesterday"}]), "a time that is not one is refused")


class Reads(Fixture):
    def test_finished_runs_in_the_store_cost_no_github_read(self):
        finished = [run(1, minutes=30), run(2, minutes=50, conclusion="failure")]
        self.runs[CONTROL] = finished
        self.keep(*finished)
        self.collector().jobs()
        self.assertEqual(self.asked, [])

    def test_a_run_the_store_does_not_keep_is_read_from_github(self):
        kept_run, missing = run(1, minutes=30), run(2, minutes=40)
        running = run(3, minutes=5, status="in_progress", conclusion=None)
        rerun = run(4, minutes=70, attempt=2)
        other = run(5, repo="app", minutes=20, path=".github/workflows/ci.yml")
        old = run(6, minutes=90)
        self.runs[CONTROL] = [kept_run, missing, running, rerun, old]
        self.runs["app"] = [other]
        self.keep(kept_run)
        # The store kept attempt 1 of the re-run; the list shows attempt 2.
        github.KEPT_JOBS[(CONTROL, 4)] = kept(dict(rerun, run_attempt=1))
        # A record the store kept before it kept created_at.
        github.KEPT_JOBS[(CONTROL, 6)] = {"run_attempt": 1, "jobs": [{k: v for k, v in job.items() if k != "created_at"} for job in kept(old)["jobs"]]}
        collector = self.collector()
        collector.jobs()
        self.assertEqual(sorted(self.asked), [("app", 5), (CONTROL, 2), (CONTROL, 3), (CONTROL, 4), (CONTROL, 6)])
        self.assertEqual(collector.job_reads, {"store": 1, "github": 5})

    def test_the_store_down_means_github_reads_under_the_cap(self):
        self.runs[CONTROL] = [run(i, minutes=10 * i) for i in range(1, 6)]
        with mock.patch.object(doctor_steps, "MAX_JOB_LISTS", 3):
            collector = self.collector()
            _jobs, counted = collector.jobs()
        self.assertEqual(sorted(self.asked), [(CONTROL, 1), (CONTROL, 2), (CONTROL, 3)], "the newest three, no more")
        self.assertEqual(counted, {"runs": 5, "read": 3})
        self.assertEqual(collector.job_reads, {"store": 0, "github": 3})


class Once(Fixture):
    def test_a_runs_jobs_are_read_once_a_snapshot(self):
        failed = run(1, minutes=30, conclusion="failure", path=".github/workflows/ci.yml")
        running = run(2, minutes=5, status="in_progress", conclusion=None)
        self.runs[CONTROL] = [failed, running]
        collector = self.collector()
        collector.gh.job_log_tail.return_value = "boom"
        collector.jobs()
        collector.arch()
        collector.failed_runs()
        self.assertEqual(sorted(self.asked), [(CONTROL, 1), (CONTROL, 2)])


if __name__ == "__main__":
    unittest.main()
