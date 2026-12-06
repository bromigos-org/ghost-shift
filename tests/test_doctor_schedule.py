"""A doctor's run in schedule.yml (docs/shift-doctor.md): the file job works
the checks out again from what the prepare job collected (opened only when
its hash matches) and the observe job's numbers, acts only in act mode, keeps
its own issue, and files a digest only when something changed."""

import base64
import json
import os
import shutil
import tempfile
import unittest
import urllib.parse
from unittest import mock

import fake_github as fx
from fake_github import CONTROL, FakeGitHub
from test_review_and_schedule import Base

import doctor as doctor_steps
import schedule
from agentlib import doctor, handoff, markers, schedules

HERE = os.path.dirname(os.path.abspath(__file__))

DOCTOR = """---
name: Shift doctor
when: hourly :20
kind: doctor
tools: [github-read, lab-read]
lab_repo: lab
may_file: 3
---
Write the opening paragraph from findings.md, bluntly.
"""


def fixture(name):
    with open(os.path.join(HERE, "fixtures", "doctor", name), encoding="utf-8") as handle:
        return json.load(handle)


class DoctorRun(Base):
    module = schedule

    def setUp(self):
        Base.setUp(self)  # PipelineHealth shares this set-up
        self.gh.add_repo("lab")
        self.env(IN_SCHEDULE="shift-doctor", IN_ACCOUNT="1")
        patcher = mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, DOCTOR))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.writer = FakeGitHub()
        patcher = mock.patch.object(schedule, "GitHub", lambda token, api=None: self.writer)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.github = fixture("lane-github.json")
        self.lab = fixture("lane-lab.json")
        self.state = {}

    def hand_over(self, tamper=False, answer="The docker lane keeps 38 jobs waiting while its node idles.", skipped=False):
        """What the earlier jobs left: the prepare job's archive (by its
        hash), the observe job's numbers, the model job's answer."""
        area = os.path.join(self.tmp.name, "made")
        shutil.rmtree(area, ignore_errors=True)
        os.makedirs(os.path.join(area, "doctor"))
        with open(os.path.join(area, "doctor", "github.json"), "w", encoding="utf-8") as handle:
            json.dump(self.github, handle)
        with open(os.path.join(area, "doctor", "state.json"), "w", encoding="utf-8") as handle:
            json.dump({"state": self.state, "issue": None, "mode": "observe"}, handle)
        os.makedirs(os.path.join(self.tmp.name, "doctor-tar"), exist_ok=True)
        tar = os.path.join(self.tmp.name, "doctor-tar", "schedule-in.tar")
        handoff.pack(area, tar)
        digest = handoff.sha256(tar)
        out = os.path.join(self.tmp.name, "result")
        shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out)
        with open(os.path.join(out, "answer.md"), "w", encoding="utf-8") as handle:
            handle.write("" if skipped else answer)
        with open(os.path.join(out, "run.json"), "w", encoding="utf-8") as handle:
            json.dump({"ok": True, "skipped": skipped, "turns": 0 if skipped else 3}, handle)
        os.makedirs(os.path.join(self.tmp.name, "out"), exist_ok=True)
        handoff.pack(out, os.path.join(self.tmp.name, "out", "schedule-out.tar"))
        os.environ.update({"IN_SHA256": ("0" * 64) if tamper else digest, "LAB_NUMBERS": doctor_steps.pack_lab(self.lab), "MODEL_RESULT": "success",
                           "HANDOFF_TAR": os.path.join(self.tmp.name, "out", "schedule-out.tar")})

    def run_file_job(self, mode="observe", write=True):
        os.environ["DOCTOR_MODE"] = mode
        self.assertEqual(schedule.plan_tickets(), 0)
        if write and self.outputs.get("repos"):
            os.environ["WRITE_TOKEN"] = "w"
        return schedule.file()

    def digests(self):
        return [e for e in self.control.log if e[0] == "create_issue" and "digest" in e[4]]

    def own_issue(self):
        return next(i for i in self.control.control_issues if i["title"] == "Shift doctor")

    def test_observe_mode_reports_and_files_nothing(self):
        self.hand_over()
        self.assertEqual(self.run_file_job("observe"), 0)
        self.assertEqual(self.outputs["repos"], "")
        self.assertEqual([e for e in self.writer.log if e[0] == "create_issue"], [], "no ticket in observe mode")
        (digest,) = self.digests()
        body = digest[3]
        self.assertTrue(body.startswith("The docker lane keeps 38 jobs waiting"), "the model's opening first")
        self.assertIn("Observe mode: would file \"Shift doctor: grow `lab-ci-docker` from 1 to 3 runners", body)
        self.assertIn("38 jobs waited median 10.7 min", body)
        self.assertEqual(digest[4], ("digest", "schedule:shift-doctor"))
        state = doctor.read_state(self.own_issue()["body"])
        self.assertEqual(list(state["findings"]), ["lanes:lab-ci-docker"])

    def test_nothing_new_files_no_digest(self):
        self.hand_over()
        self.run_file_job()
        self.state = doctor.read_state(self.own_issue()["body"])
        before = len(self.digests())
        self.hand_over(skipped=True)
        self.assertEqual(self.run_file_job(), 0)
        self.assertEqual(len(self.digests()), before, "a repeat is not reported again")
        # The issue is still rewritten with the open findings.
        self.assertIn("grow `lab-ci-docker`", self.own_issue()["body"])

    def test_act_mode_files_a_ticket_that_starts_a_ghost(self):
        self.hand_over()
        self.assertEqual(self.run_file_job("act"), 0)
        self.assertEqual(self.outputs["repos"], "lab")
        (ticket,) = [e for e in self.writer.log if e[0] == "create_issue"]
        self.assertEqual((ticket[1], ticket[4]), ("lab", ("agent-filed", "agent-ready")))
        self.assertIn("raise `lab-ci-docker`'s `maxRunners` from 1 to 3", ticket[3])
        (digest,) = self.digests()
        # The marker is how the planner knows the bot's start label is the system's.
        self.assertEqual(markers.ticket_markers(digest[3]), {("lab", 500): 5})
        self.assertIn("ticket acme/lab#500", self.own_issue()["body"])

    def test_a_finding_once_ticketed_is_not_filed_again_until_its_facts_change(self):
        self.hand_over()
        self.run_file_job("act")
        self.state = doctor.read_state(self.own_issue()["body"])
        self.gh.items["lab"] = []  # the ticket was closed
        self.writer.log.clear()
        self.hand_over(skipped=True)
        self.run_file_job("act")
        self.assertEqual([e for e in self.writer.log if e[0] == "create_issue"], [])
        # The facts change (less memory: one slot, not two): a new ticket.
        self.lab["results"]["node_mem_available_min_7d"]["series"][0]["value"] = 22 * 1024 ** 3
        self.hand_over()
        self.run_file_job("act")
        (ticket,) = [e for e in self.writer.log if e[0] == "create_issue"]
        self.assertIn("from 1 to 2", ticket[2])

    def test_an_open_ticket_with_the_same_title_is_not_filed_again(self):
        self.gh.items["lab"].append(dict(fx.issue(9, ("agent-filed",)), title="Shift doctor: grow `lab-ci-docker` from 1 to 3 runners (jobs wait, node idle)"))
        self.hand_over()
        self.run_file_job("act")
        self.assertEqual([e for e in self.writer.log if e[0] == "create_issue"], [])

    def test_a_flake_is_rerun_once_in_act_mode(self):
        self.github["failed_runs"] = [{"repo": "app", "run_id": 77, "attempt": 1, "workflow": "Release", "head_branch": "main", "url": "u", "superseded": False,
                                       "same_repo": True, "jobs": [{"job_id": 1, "name": "bundle", "failed_step": "Sign", "url": "u",
                                                                    "log_tail": "java.lang.IllegalArgumentException: Self-suppression not permitted\n"}]}]
        self.hand_over()
        os.environ["DOCTOR_MODE"] = "act"
        schedule.plan_tickets()
        self.assertEqual(self.outputs["rerun_repos"], "app")
        calls = []
        self.writer.request = lambda method, path, params=None, body=None: calls.append((method, path))
        os.environ["RERUN_TOKEN"] = "r"
        self.assertEqual(schedule.file(), 0)
        self.assertEqual(calls, [("POST", "repos/acme/app/actions/runs/77/rerun-failed-jobs")])

    def test_a_job_whose_lab_runner_was_stopped_is_rerun_alone_and_noted_once(self):
        # brodec run 46492017777 (2026-11-30): the Desktop job's lab runner was
        # stopped for ghost work; "CI ok" failed only because of it.
        shutdown = "2026-11-30T19:32:51.08Z ##[error]The runner has received a shutdown signal. This can happen when the runner service is stopped.\n"
        self.github["failed_runs"] = [{"repo": "app", "run_id": 88, "attempt": 1, "workflow": "CI", "head_branch": "feature", "url": "u", "superseded": False,
                                       "same_repo": True, "pulls": [442], "jobs": [
                                           {"job_id": 5, "name": "Desktop", "failed_step": "Run", "url": "u", "log_tail": shutdown, "attempt": 1,
                                            "runner_name": "lab-ci-docker-8qh92-runner-xrgc9", "annotations": ["The operation was canceled."]},
                                           {"job_id": 6, "name": "CI ok", "failed_step": "Check", "url": "u", "log_tail": "##[error]Process completed with exit code 1.\n",
                                            "attempt": 1, "runner_name": "lab-ci-general-vzdzm-runner-cxglb", "annotations": ["not green: desktop"]}]}]
        self.hand_over()
        os.environ["DOCTOR_MODE"] = "act"
        schedule.plan_tickets()
        self.assertEqual(self.outputs["rerun_repos"], "app")
        calls = []
        self.writer.request = lambda method, path, params=None, body=None: calls.append((method, path))
        os.environ["RERUN_TOKEN"] = "r"
        self.assertEqual(schedule.file(), 0)
        self.assertEqual(calls, [("POST", "repos/acme/app/actions/jobs/5/rerun")], "that job alone, never CI ok's run")
        (note,) = [e for e in self.writer.log if e[0] == "comment"]
        self.assertEqual(note[1:3], ("app", 442))
        self.assertIn("a lab runner was taken for ghost work", note[3])
        state = doctor.read_state(self.own_issue()["body"])
        self.assertEqual([e["job"] for e in state["preempted_reruns"]], ["5"], "counted for the next 24 h")

    def test_without_the_rerun_permission_the_digest_says_so(self):
        self.github["failed_runs"] = [{"repo": "app", "run_id": 77, "attempt": 1, "workflow": "Release", "head_branch": "main", "url": "u", "superseded": False,
                                       "same_repo": True, "jobs": [{"job_id": 1, "name": "bundle", "failed_step": "Sign", "url": "u",
                                                                    "log_tail": "Self-suppression not permitted\n"}]}]
        self.hand_over()
        self.run_file_job("act")
        self.assertIn("the App needs `Actions: Read and write`", self.digests()[0][3])

    def test_a_collection_whose_hash_does_not_match_is_never_read(self):
        self.hand_over(tamper=True)
        self.assertEqual(self.run_file_job("act"), 1)
        self.assertEqual(self.digests(), [])
        self.assertEqual([e for e in self.writer.log if e[0] == "create_issue"], [])

    def test_the_prepare_job_collects_with_the_schedules_lab_ignore(self):
        seen = {}

        class Recorder:
            def __init__(self, *args, **kwargs):
                seen.update(kwargs)

            def collect(self):
                return {"schema": 1, "jobs": [], "failed_runs": [], "stacked_pulls": [], "pins": [], "could_not_fetch": []}

        text = DOCTOR.replace("lab_repo: lab\n", "lab_repo: lab\nlab_ignore: [\"*other-co*\"]\n")
        with mock.patch.object(schedule.doctor_steps, "Collector", Recorder):
            self.assertEqual(schedule.prepare_doctor(fx.cfg(), schedules.parse("shift-doctor", text), self.gh, fx.NOW, []), 0)
        self.assertEqual((seen["lab_repo"], seen["lab_ignore"]), ("lab", ("*other-co*",)))

    def test_a_public_repository_gets_no_lab_facts(self):
        self.gh.repos = [r for r in self.gh.repos if r["name"] != "lab"]
        self.gh.add_repo("lab", public=True)
        self.hand_over()
        self.run_file_job("act")
        self.assertEqual([e for e in self.writer.log if e[0] == "create_issue"], [])
        self.assertIn("is public and this finding carries lab facts", self.digests()[0][3])


class NextTime(unittest.TestCase):
    def test_the_status_feed_says_when_an_hourly_doctor_runs_next(self):
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo
        from agentlib import feed
        s = schedules.parse("shift-doctor", DOCTOR)
        la = ZoneInfo("America/Los_Angeles")
        self.assertEqual(feed.next_time(s, datetime(2026, 11, 27, 20, 5, tzinfo=timezone.utc), la), datetime(2026, 11, 27, 20, 20, tzinfo=timezone.utc))
        self.assertEqual(feed.next_time(s, datetime(2026, 11, 27, 20, 25, tzinfo=timezone.utc), la), datetime(2026, 11, 27, 21, 20, tzinfo=timezone.utc))


class Observe(unittest.TestCase):
    def test_numbers_travel_as_a_job_output_and_back(self):
        lab = fixture("lane-lab.json")
        text = doctor_steps.pack_lab(lab)
        self.assertRegex(text, r"^[A-Za-z0-9+/=]+$")
        self.assertEqual(doctor_steps.unpack_lab(text), lab)
        for bad in ("", "not base64!", doctor_steps.pack_lab({"schema": 2, "results": {}}), "eyJ4IjogMX0="):
            self.assertIsNone(doctor_steps.unpack_lab(bad), bad)
        self.assertEqual(doctor_steps.pack_lab({"schema": 1, "results": {"x": "y" * (doctor_steps.MAX_LAB_BYTES + 1)}}), "")


class Collector(unittest.TestCase):
    """The collection over a stand-in for GitHub's API: what goes into the
    checks' input, and that a failing call is a problem line."""

    def setUp(self):
        self.now = fx.NOW
        self.api = FakeApi()

    def collect(self, repos):
        return doctor_steps.Collector(self.api, "acme", repos, self.now, lab_repo="lab", control_repo=CONTROL).collect()

    def test_open_pull_requests_with_no_checks(self):
        """EXAMPLE-1115: an open pull request whose head has no run, check or
        status, in a repository whose pull requests get runs."""
        api = self.api
        api.open_prs = {"app": [{"number": 12, "title": "A change", "html_url": "u", "head": {"sha": "a" * 40, "repo": {"full_name": "acme/app"}},
                                 "auto_merge": None},
                                {"number": 13, "title": "Ran", "html_url": "v", "head": {"sha": "b" * 40, "repo": {"full_name": "acme/app"}}}]}
        api.sha_runs = {"b" * 40: [{"id": 1}]}
        pushed = fx.ago(minutes=25)
        api.commit = lambda owner, name, sha: {"commit": {"committer": {"date": pushed}}}
        plain_get = api.get
        api.get = lambda path, **params: {"total_count": 3} if params.get("event") == "pull_request" else plain_get(path, **params)
        data = self.collect([{"name": "app", "private": True, "default_branch": "main"}])
        (found,) = data["no_checks"]
        self.assertEqual((found["number"], found["head_sha"], found["same_repo"], found["auto_merge"]), (12, "a" * 40, True, False))
        self.assertEqual(found["minutes"], 25.0)
        self.assertEqual(data["outage"], "", "the status page is read only where the workflow asks for it")
        api.get = lambda path, **params: {"total_count": 0} if params.get("event") == "pull_request" else plain_get(path, **params)
        self.assertEqual(self.collect([{"name": "app", "private": True, "default_branch": "main"}])["no_checks"], [],
                         "a repository whose pull requests get no runs misses nothing")

    def test_jobs_failed_runs_and_stacked_pulls(self):
        self.api.pages["repos/acme/app/actions/runs"] = [
            {"id": 1, "name": "CI", "event": "push", "status": "completed", "conclusion": "failure", "workflow_id": 9, "head_branch": "main", "run_attempt": 1,
             "created_at": "2026-11-27T19:00:00Z", "head_repository": {"full_name": "acme/app"}, "html_url": "u1"}]
        self.api.pages["repos/acme/app/actions/runs/1/jobs"] = [
            {"id": 11, "name": "build", "labels": ["lab-ci"], "created_at": "2026-11-27T19:00:00Z", "started_at": "2026-11-27T19:12:00Z", "status": "completed",
             "conclusion": "failure", "runner_name": "r1", "html_url": "j11", "steps": [{"name": "Gradle", "conclusion": "failure"}]}]
        self.api.logs[11] = "> Failed to transform x.jar (org.robolectric:nativeruntime-dist-compat:1.0) to match attributes\n"
        self.api.closed["app"] = [{"number": 190, "title": "board", "base": {"ref": "s2a"}, "head": {"ref": "s2a-board"}, "merged_at": "2026-11-27T12:52:23Z",
                                   "merge_commit_sha": "b" * 40, "html_url": "p190"}]
        self.api.pages["repos/acme/app/pulls"] = [{"number": 189, "state": "closed", "merged_at": "2026-11-27T12:52:11Z", "base": {"ref": "main"}, "html_url": "p189"}]
        self.api.files[("app", 190)] = [{"filename": "board/requests.py", "status": "added", "patch": "@@\n+def open_requests(store):\n+    return store.requests()\n"}]
        data = self.collect([{"name": "app", "private": True, "default_branch": "main"}])
        self.assertEqual([j["job_id"] for j in data["jobs"]], [11])
        self.assertEqual(data["failed_runs"][0]["jobs"][0]["failed_step"], "Gradle")
        (pull,) = data["stacked_pulls"]
        self.assertEqual((pull["number"], pull["base_pull"]["number"], pull["content"]["checked"], pull["content"]["found"]), (190, 189, 2, 0))
        findings, _ = doctor.run_checks(data, None)
        # The week's GitHub cost line is there every run (agentlib/ghcost.py), report only.
        self.assertEqual(sorted(f.key for f in findings if f.check != "github_cost"), ["flakes:app:1", "stranded:app#190"])
        self.assertEqual([(f.severity, f.action) for f in findings if f.check == "github_cost"], [("info", "none")])

    def test_the_newest_finished_publish_on_the_default_branch_is_what_counts(self):
        def run(id_, name, path, conclusion, at, sha, status="completed", event="push", branch="main"):
            return {"id": id_, "name": name, "path": path, "workflow_id": hash(path) % 1000, "event": event, "status": status, "conclusion": conclusion,
                    "head_branch": branch, "created_at": at, "updated_at": at, "head_sha": sha * 40, "run_attempt": 1, "html_url": f"u{id_}"}
        self.api.pages["repos/acme/app/actions/runs"] = [
            run(1, "Desktop package", ".github/workflows/desktop-package.yml", "success", "2026-11-27T18:00:00Z", "a"),
            run(2, "Desktop package", ".github/workflows/desktop-package.yml", "failure", "2026-11-27T19:00:00Z", "b"),
            run(3, "Deploy", ".github/workflows/deploy-web.yml", "failure", "2026-11-27T18:00:00Z", "c"),
            run(4, "Deploy", ".github/workflows/deploy-web.yml", "success", "2026-11-27T19:00:00Z", "d"),     # fixed by a later run
            run(5, "Lab image", ".github/workflows/lab-image.yml", "failure", "2026-11-27T18:00:00Z", "e"),
            run(6, "Lab image", ".github/workflows/lab-image.yml", None, "2026-11-27T19:00:00Z", "f", status="in_progress"),
            run(7, "CI", ".github/workflows/ci.yml", "failure", "2026-11-27T19:00:00Z", "g"),                 # not a publish
            run(8, "Desktop package", ".github/workflows/desktop-package.yml", "failure", "2026-11-27T19:30:00Z", "h", event="pull_request", branch="x")]
        data = self.collect([{"name": "app", "private": True, "default_branch": "main"}])
        (item,) = data["unpublished"]
        self.assertEqual((item["workflow"], item["run_id"], item["head_sha"][:1], item["published_sha"][:1]), ("Desktop package", 2, "b", "a"))
        self.assertEqual(sorted((p["workflow"], p["run_id"]) for p in data["published"]), [("Deploy", 4), ("Desktop package", 1)])

    def test_a_lab_runners_job_comes_with_its_annotations_and_the_runs_pull_requests(self):
        self.api.pages["repos/acme/app/actions/runs"] = [
            {"id": 2, "name": "CI", "event": "pull_request", "status": "completed", "conclusion": "failure", "workflow_id": 9, "head_branch": "f",
             "run_attempt": 1, "created_at": "2026-11-27T19:00:00Z", "head_repository": {"full_name": "acme/app"}, "html_url": "u2",
             "pull_requests": [{"number": 442}]}]
        self.api.pages["repos/acme/app/actions/runs/2/jobs"] = [
            {"id": 21, "name": "Desktop", "status": "completed", "conclusion": "failure", "runner_name": "lab-ci-docker-8qh92-runner-xrgc9", "run_attempt": 1,
             "html_url": "j21", "steps": []},
            {"id": 22, "name": "lint", "status": "completed", "conclusion": "failure", "runner_name": "GitHub Actions 3", "run_attempt": 1,
             "html_url": "j22", "steps": []}]
        self.api.pages["repos/acme/app/check-runs/21/annotations"] = [{"message": "The operation was canceled."}]
        data = self.collect([{"name": "app", "private": True, "default_branch": "main"}])
        (run,) = data["failed_runs"]
        self.assertEqual(run["pulls"], [442])
        desktop, lint = run["jobs"]
        self.assertEqual((desktop["annotations"], desktop["attempt"], desktop["runner_name"]), (["The operation was canceled."], 1, "lab-ci-docker-8qh92-runner-xrgc9"))
        self.assertNotIn("annotations", lint, "GitHub's own runner: not asked")
        self.assertNotIn("repos/acme/app/check-runs/22/annotations", self.api.asked)

    def test_a_job_cancelled_because_its_lab_runner_was_stopped_is_read(self):
        """EXAMPLE-1244: brodec run 47043775271's shape. GitHub calls the job whose
        runner was stopped cancelled, and a run with no failed job ends cancelled
        too; the doctor read only failures, so the stop went unseen. A cancelled
        run is read unless a newer run of its workflow and branch superseded it,
        and a cancelled job is kept only with the runner's own stopped line."""
        run = lambda id_, at, branch="f": {"id": id_, "name": "CI", "event": "pull_request", "status": "completed", "conclusion": "cancelled",
                                          "workflow_id": 9, "head_branch": branch, "run_attempt": 1, "created_at": at,
                                          "head_repository": {"full_name": "acme/app"}, "html_url": f"u{id_}", "pull_requests": [{"number": 619}]}
        self.api.pages["repos/acme/app/actions/runs"] = [run(5, "2026-11-27T19:00:00Z"), run(6, "2026-11-27T18:00:00Z", "g"),
                                                         run(7, "2026-11-27T18:30:00Z", "g")]
        self.api.pages["repos/acme/app/actions/runs/5/jobs"] = [
            {"id": 51, "name": "Watch — UI tests on a Wear OS emulator", "status": "completed", "conclusion": "cancelled",
             "runner_name": "lab-ci-kvm-vdts4-runner-frp9b", "run_attempt": 1, "html_url": "j51", "steps": [{"name": "Set up job", "conclusion": "cancelled"}]},
            {"id": 52, "name": "Engine", "status": "completed", "conclusion": "cancelled", "runner_name": "lab-ci-general-vzdzm-runner-cxglb",
             "run_attempt": 1, "html_url": "j52", "steps": []},
            {"id": 53, "name": "lint", "status": "completed", "conclusion": "success", "runner_name": "GitHub Actions 3", "run_attempt": 1,
             "html_url": "j53", "steps": []}]
        self.api.logs[51] = ("2026-12-03T05:55:53.5026143Z ##[error]The runner has received a shutdown signal. This can happen when the runner "
                             "service is stopped, or a manually started runner is canceled.\n2026-12-03T05:55:53.5191303Z ##[error]The operation was canceled.\n")
        self.api.logs[52] = "2026-12-03T05:55:53Z ##[error]The operation was canceled.\n"
        # run 6 had its runner stopped too, but run 7 superseded it on its branch: not read
        self.api.pages["repos/acme/app/actions/runs/6/jobs"] = [dict(self.api.pages["repos/acme/app/actions/runs/5/jobs"][0], id=61, html_url="j61")]
        self.api.logs[61] = self.api.logs[51]
        data = self.collect([{"name": "app", "private": True, "default_branch": "main"}])
        (found,) = data["failed_runs"]          # neither run 6 (superseded) nor run 7 (no stopped job)
        self.assertEqual((found["run_id"], found["pulls"]), (5, [619]))
        self.assertEqual([j["job_id"] for j in found["jobs"]], [51], "a job cancelled for any other reason is not kept")
        lanes = [{"label": "lab-ci-kvm"}, {"label": "lab-ci-general"}]
        (finding,) = doctor.check_flakes(dict(data, lanes=lanes))
        self.assertEqual((finding.check, finding.action, finding.rerun["job_id"]), ("preempted", "rerun", 51))

    def test_a_workflow_file_github_refused_on_the_default_branch(self):
        """GitHub names a run of a file it cannot read after the file, fails it
        and gives it no jobs. The newest such run counts unless a later push
        on the default branch made none for that file."""
        refused = lambda i, sha, at, branch="main": {"id": i, "name": ".github/workflows/lane.yml", "path": ".github/workflows/lane.yml", "event": "push",
                                                     "status": "completed", "conclusion": "failure", "head_branch": branch, "head_sha": sha,
                                                     "created_at": at, "html_url": f"u{i}", "workflow_id": 5}
        ok = lambda i, sha, at: {"id": i, "name": "validate", "path": ".github/workflows/validate.yml", "event": "push", "status": "completed",
                                 "conclusion": "success", "head_branch": "main", "head_sha": sha, "created_at": at, "html_url": f"u{i}", "workflow_id": 6}
        repo = [{"name": "lab", "private": True, "default_branch": "main"}]
        # Broken: two pushes, each refused; another workflow ran on the same commits.
        self.api.pages["repos/acme/lab/actions/runs"] = [refused(2, "b", "2026-11-27T19:00:00Z"), ok(3, "b", "2026-11-27T19:00:01Z"),
                                                        refused(1, "a", "2026-11-27T18:00:00Z"), ok(4, "a", "2026-11-27T18:00:01Z"),
                                                        refused(9, "z", "2026-11-27T19:30:00Z", branch="feature")]
        (item,) = self.collect(repo)["refused_workflows"]
        self.assertEqual((item["path"], item["run_id"], item["count"], item["first_at"]), (".github/workflows/lane.yml", 2, 2, "2026-11-27T18:00:00Z"))
        findings, _ = doctor.run_checks(self.collect(repo), None)
        self.assertIn("workflows:lab:.github/workflows/lane.yml", [f.key for f in findings])
        # Fixed: a later push ran validate and made no refused run of the file.
        self.api.pages["repos/acme/lab/actions/runs"].insert(0, ok(5, "c", "2026-11-27T19:40:00Z"))
        self.assertEqual(self.collect(repo)["refused_workflows"], [])
        # A failed run that had jobs is an ordinary failure, not a refusal.
        self.api.pages["repos/acme/lab/actions/runs"] = [refused(2, "b", "2026-11-27T19:00:00Z")]
        self.api.pages["repos/acme/lab/actions/runs/2/jobs"] = [{"id": 21, "name": "x", "conclusion": "failure"}]
        self.assertEqual(self.collect(repo)["refused_workflows"], [])

    def test_platforms_come_from_the_workflow_else_the_publishing_runner(self):
        import base64
        collector = doctor_steps.Collector(self.api, "acme", [], self.now)
        workflow = "jobs:\n  publish:\n    steps:\n      - with:\n          images: ghcr.io/acme/warden\n          platforms: linux/amd64\n"
        self.api.get = lambda path, **params: ({"encoding": "base64", "content": base64.b64encode(workflow.encode()).decode()} if "contents/" in path else {})
        source = {"repo": "app", "workflow": 9, "path": ".github/workflows/warden.yml"}
        self.assertEqual(collector.platforms(source, "warden", {"job_labels": ["infrastructure-amd64-docker"]}), ["linux/amd64"])
        workflow = "jobs:\n  publish:\n    steps:\n      - run: docker build -t ghcr.io/acme/broker . && docker push ghcr.io/acme/broker\n"
        self.assertEqual(collector.platforms(source, "broker", {"job_labels": ["ubuntu-latest"], "manifest_list": False}), ["linux/amd64"])
        self.assertEqual(collector.platforms(source, "broker", {"job_labels": ["ubuntu-24.04-arm"], "manifest_list": False}), ["linux/arm64"])
        self.assertIsNone(collector.platforms(source, "broker", {"job_labels": ["ubuntu-latest"], "manifest_list": True}), "several, but which")

    def test_runs_are_read_newest_first_across_repositories(self):
        for name, hours in (("aaa", (1, 30, 50)), ("zzz", (2,))):
            self.api.pages[f"repos/acme/{name}/actions/runs"] = [{"id": hash((name, h)) % 10 ** 6, "created_at": f"2026-11-27T{20 - h // 10:02d}:{59 - h:02d}:00Z",
                                                                  "conclusion": "success"} for h in hours]
        with mock.patch.object(doctor_steps, "MAX_JOB_LISTS", 2):
            collector = doctor_steps.Collector(self.api, "acme", [{"name": "aaa", "private": True}, {"name": "zzz", "private": True}], self.now)
            jobs, counted = collector.jobs()
        self.assertEqual(counted, {"runs": 4, "read": 2})
        asked = [path for path in self.api.asked if path.endswith("/jobs")]
        self.assertEqual(sorted(p.split("/")[2] for p in asked), ["aaa", "zzz"], "the busy repository does not crowd the other out")

    def test_business_pools_come_from_the_lab_repositorys_business_files(self):
        import base64
        from test_doctor import BUSINESS_FILE
        files = {"helm/arc-runners/values.yaml": "lab-ci:\n  runnerScaleSetName: lab-ci\n  maxRunners: 2\n",
                 "helm/business/businesses/acme.yaml": BUSINESS_FILE,
                 "helm/business/businesses/other-co.yaml": BUSINESS_FILE.replace("name: acme", "name: other-co")}

        def get(path, **params):
            self.api._check(path)
            if path.endswith("contents/helm/business/businesses"):
                return [{"name": "acme.yaml", "type": "file"}, {"name": "other-co.yaml", "type": "file"}, {"name": "README.md", "type": "file"}]
            for name, text in files.items():
                if path.endswith("contents/" + urllib.parse.quote(name)):
                    return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
            return {}

        def request(method, path, params=None, body=None):
            self.api._check(path)
            day = "2026-11-30T05:00:00Z" if "acme" in (params or {}).get("path", "") else "2026-11-20T05:00:00Z"
            return [{"commit": {"committer": {"date": day}}}]

        self.api.get, self.api.request = get, request
        data = doctor_steps.Collector(self.api, "acme", [], self.now, lab_repo="lab", control_repo=CONTROL, lab_ignore=("*other-co*",)).collect()
        self.assertEqual([(l["label"], l["namespace"], l.get("pool"), l.get("changed_at")) for l in data["lanes"]],
                         [("lab-ci", "arc-runners", None, None), ("acme-agents", "business-acme", "acme-agents", "2026-11-30T05:00:00Z"),
                          ("acme-agents-timer", "business-acme", "acme-agents-timer", "2026-11-30T05:00:00Z"),
                          ("acme-agents-shell", "business-acme", "acme-agents-shell", "2026-11-30T05:00:00Z")])
        self.assertEqual(data["lanes_changed_at"], "2026-11-20T05:00:00Z", "the CI lanes' file keeps its own history")
        self.assertFalse(any("other-co" in path for path in self.api.asked), "a business lab_ignore names is not even read")

    def test_the_schedules_lab_ignore_travels_with_the_collection(self):
        self.assertEqual(self.collect([])["lab_ignore"], [])
        data = doctor_steps.Collector(self.api, "acme", [], self.now, lab_repo="lab", control_repo=CONTROL, lab_ignore=("*other-co*",)).collect()
        self.assertEqual(data["lab_ignore"], ["*other-co*"])

    def test_workflow_files_are_read_once_per_tree(self):
        base = "repos/acme/app/contents/.github"
        self.api.contents[base] = [{"name": "workflows", "type": "dir", "sha": "t1"}]
        self.api.contents[base + "/workflows"] = [{"name": "core.yml", "type": "file"}, {"name": "ci.yml", "type": "file"}, {"name": "README.md", "type": "file"}]
        self.api.contents[base + "/workflows/core.yml"] = PUSH_ONLY
        self.api.contents[base + "/workflows/ci.yml"] = COVERED
        repos = [{"name": "app", "private": True, "default_branch": "main"}, {"name": "bare", "private": True, "default_branch": "main"}]
        data = self.collect(repos)
        (item,) = data["workflow_files"]
        self.assertEqual([g["path"] for g in item["gaps"]], [".github/workflows/core.yml"])
        self.assertEqual(data["workflow_cache"]["bare"], {"tree": "", "branch": "main", "gaps": []}, "no .github: a 404, nothing to read")
        findings, _ = doctor.run_checks(data, None)
        self.assertIn("ci_gap:app", [f.key for f in findings])
        # The next run, with the tree unchanged: one call for the repository.
        self.api.asked.clear()
        again = doctor_steps.Collector(self.api, "acme", repos, self.now, lab_repo="lab", control_repo=CONTROL,
                                       workflow_cache=data["workflow_cache"]).workflow_files()
        self.assertEqual(again[0], data["workflow_files"])
        self.assertEqual([p for p in self.api.asked if "/contents/.github" in p], [base, "repos/acme/bare/contents/.github"])
        # A repository that cannot be read keeps what was read before.
        self.api.fail.add(base)
        kept, cache = doctor_steps.Collector(self.api, "acme", repos[:1], self.now, workflow_cache=data["workflow_cache"]).workflow_files()
        self.assertEqual((kept, cache["app"]), (data["workflow_files"], data["workflow_cache"]["app"]))

    def test_schedule_runs_and_digests(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = os.path.join(tmp.name, "schedules")
        os.makedirs(directory)
        with open(os.path.join(directory, "shift-doctor.md"), "w", encoding="utf-8") as handle:
            handle.write(DOCTOR)
        self.api.pages[f"repos/acme/{CONTROL}/actions/workflows/schedule.yml/runs"] = [
            {"id": 5, "display_title": "schedule shift-doctor", "created_at": "2026-11-27T19:20:00Z", "updated_at": "2026-11-27T19:30:00Z",
             "status": "completed", "conclusion": "success", "html_url": "r5"},
            {"id": 6, "display_title": "work app#3 new 1", "created_at": "2026-11-27T19:21:00Z"}]
        self.api.pages[f"repos/acme/{CONTROL}/issues"] = [
            {"number": 9, "title": "Shift doctor: 2026-11-27 11:30", "created_at": "2026-11-27T19:29:00Z", "user": {"login": "github-actions[bot]"}, "html_url": "i9"},
            {"number": 10, "title": "planted", "created_at": "2026-11-27T19:29:00Z", "user": {"login": "someone"}}]
        collector = doctor_steps.Collector(self.api, "acme", [], self.now, control_repo=CONTROL, schedules_dir=directory, schedules_seen={"gone": "x"})
        health = collector.schedule_health()
        doctor_item = next(s for s in health["schedules"] if s["id"] == "shift-doctor")
        self.assertEqual(([r["id"] for r in doctor_item["runs"]], [d["number"] for d in doctor_item["digests"]]), ([5], [9]), "only the bot's digests")
        self.assertEqual(doctor_item["interval_hours"], 1.0)
        self.assertNotIn("gone", collector.schedules_seen, "a schedule that is gone is forgotten")
        self.assertIn("shift-doctor", collector.schedules_seen)

    def test_a_failing_call_is_a_problem_line(self):
        self.api.fail.add("repos/acme/app/actions/runs")
        data = self.collect([{"name": "app", "private": True, "default_branch": "main"}])
        self.assertTrue(any("app: runs" in p for p in data["could_not_fetch"]))


PUSH_ONLY = "name: Core\non:\n  push:\n    branches: [main]\njobs:\n  test:\n    name: Core tests\n    runs-on: ubuntu-latest\n"
COVERED = "name: CI\non: [push, pull_request]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"


class PipelineHealth(Base):
    """The file job for the checks on the pipeline's own health
    (docs/shift-doctor.md): the coordinator's ci_gap ticket, re-arming a
    workflow GitHub switched off, and when the doctor writes."""
    module = schedule

    setUp = DoctorRun.setUp
    hand_over = DoctorRun.hand_over
    run_file_job = DoctorRun.run_file_job
    digests = DoctorRun.digests
    own_issue = DoctorRun.own_issue

    def gap(self, repo="app"):
        self.gh.add_repo(repo)
        self.github = {"schema": 1, "taken_at": "2026-11-27T20:00:00Z", "org": "acme", "repos": [],
                       "jobs": [], "failed_runs": [], "stacked_pulls": [], "pins": [], "control_repo": CONTROL,
                       "workflow_files": [{"repo": repo, "default_branch": "main",
                                           "gaps": [{"path": ".github/workflows/core.yml", **doctor.ci_gaps(PUSH_ONLY, "main")}]}]}

    def test_the_ci_gap_ticket_lands_on_the_coordinators_desk(self):
        import test_triage
        patcher = mock.patch.object(schedule.policies, "load", return_value=test_triage.policy())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gap()
        self.hand_over()
        self.assertEqual(self.run_file_job("act"), 0)
        (ticket,) = [e for e in self.writer.log if e[0] == "create_issue"]
        _, repo, title, body, labels, _ = ticket
        self.assertEqual(repo, "app")
        self.assertEqual(title, "Run the checks of app on pull requests, not only after merge", "the decision-ready title, no prefix")
        self.assertIn("for:coordinator", labels)
        self.assertNotIn("agent-ready", labels, "a person decides")
        self.assertTrue(body.startswith("### For the coordinator\n\nThis is the coordinator's to decide"), body[:200])
        self.assertIn("ci-fix", body)

    def test_filed_once(self):
        self.gap()
        self.hand_over()
        self.run_file_job("act")
        self.state = doctor.read_state(self.own_issue()["body"])
        self.gh.items["app"] = []  # the coordinator closed it
        self.writer.log.clear()
        self.hand_over(skipped=True)
        self.run_file_job("act")
        self.assertEqual([e for e in self.writer.log if e[0] == "create_issue"], [])

    def health(self, state):
        self.gh.add_repo(CONTROL)
        self.github = {"schema": 1, "taken_at": "2026-11-27T20:00:00Z", "org": "acme", "repos": [], "jobs": [], "failed_runs": [], "stacked_pulls": [],
                       "pins": [], "control_repo": CONTROL,
                       "schedule_health": {"runs_from": "2026-11-12T20:00:00Z", "schedules": [], "workflows": [
                           {"id": 41, "path": ".github/workflows/heartbeat.yml", "state": state, "interval_minutes": 60}]}}

    def test_a_workflow_github_switched_off_is_switched_back_on_in_act_mode_only(self):
        self.health("disabled_inactivity")
        calls = []
        self.control.request = lambda method, path, params=None, body=None: calls.append((method, path))
        self.hand_over()
        self.run_file_job("observe")
        self.assertEqual(calls, [])
        self.assertIn("Observe mode: would switch `.github/workflows/heartbeat.yml` back on", self.digests()[-1][3])
        self.hand_over()
        self.run_file_job("act")
        self.assertEqual(calls, [("PUT", f"repos/acme/{CONTROL}/actions/workflows/41/enable")])
        self.assertIn("Switched `.github/workflows/heartbeat.yml` back on", self.digests()[-1][3])

    def test_one_a_person_switched_off_stays_off(self):
        self.health("disabled_manually")
        calls = []
        self.control.request = lambda method, path, params=None, body=None: calls.append((method, path))
        self.hand_over()
        self.run_file_job("act")
        self.assertEqual(calls, [])

    def test_a_day_without_a_write_up_writes_one_though_nothing_changed(self):
        self.hand_over()
        self.run_file_job()
        self.state = doctor.read_state(self.own_issue()["body"])
        self.assertEqual(self.state["written_at"], self.github["taken_at"], "the collection's time, which both jobs read")
        before = len(self.digests())
        self.state["written_at"] = "2026-11-20T00:00:00Z"
        self.hand_over()
        self.run_file_job()
        self.assertEqual(len(self.digests()), before + 1, "the daily write-up")
        self.state = doctor.read_state(self.own_issue()["body"])
        self.hand_over(skipped=True)
        self.run_file_job()
        self.assertEqual(len(self.digests()), before + 1, "and then not again within the day")

    def model_job(self):
        area = os.path.join(self.tmp.name, "model-area")
        shutil.rmtree(area, ignore_errors=True)
        os.makedirs(os.path.join(area, "doctor"))
        os.makedirs(os.path.join(area, "data"))
        with open(os.path.join(area, "doctor", "github.json"), "w", encoding="utf-8") as handle:
            json.dump(self.github, handle)
        with open(os.path.join(area, "doctor", "state.json"), "w", encoding="utf-8") as handle:
            json.dump({"state": self.state, "issue": None, "mode": "observe"}, handle)
        os.environ["LAB_NUMBERS"] = doctor_steps.pack_lab(self.lab)
        called = []
        result = schedule.run_doctor_model(None, area, lambda result, answer="": result, lambda: called.append(1) or ({"ok": True, "turns": 2}, "text"))
        findings = ""
        if os.path.exists(os.path.join(area, "data", "findings.md")):
            with open(os.path.join(area, "data", "findings.md"), encoding="utf-8") as handle:
                findings = handle.read()
        return result, called, findings

    def test_the_model_runs_only_when_the_findings_changed_or_a_day_passed(self):
        self.hand_over()
        self.run_file_job()
        self.state = doctor.read_state(self.own_issue()["body"])
        result, called, _ = self.model_job()
        self.assertEqual((result.get("skipped"), called), (True, []), "identical findings: no model")
        self.state["written_at"] = "2026-11-20T00:00:00Z"
        result, called, findings = self.model_job()
        self.assertEqual(called, [1])
        self.assertIn("This is the daily write-up", findings)
        self.state = {}
        _result, called, findings = self.model_job()
        self.assertEqual(called, [1], "new findings")
        self.assertNotIn("daily write-up", findings)


class FakeApi:
    def __init__(self):
        self.pages, self.logs, self.closed, self.files, self.fail = {}, {}, {}, {}, set()
        # Files and directories under a repository's `.github`, by contents
        # path: anything else there is a 404, as GitHub answers it.
        self.contents = {}
        self.calls = 0
        self.asked = []

    def _check(self, path):
        self.calls += 1
        self.asked.append(path)
        if path in self.fail:
            raise doctor_steps.GitHubError(502, "GET", path, "bad gateway")

    def paginate(self, path, params=None, key=None, max_pages=50):
        self._check(path)
        return list(self.pages.get(path, []))

    def get(self, path, **params):
        self._check(path)
        if path.endswith("/releases"):
            return []
        if "/contents/.github" in path:
            if path not in self.contents:
                raise doctor_steps.GitHubError(404, "GET", path, "Not Found")
            value = self.contents[path]
            if isinstance(value, str):
                return {"encoding": "base64", "content": base64.b64encode(value.encode()).decode(), "type": "file"}
            return list(value)
        return {}

    def request(self, method, path, params=None, body=None):
        self._check(path)
        return []

    def closed_pulls(self, owner, name):
        return list(self.closed.get(name, []))

    # Open pull requests and what ran on their head (the `no_checks` check, EXAMPLE-1115):
    # nothing unless a test sets `open_prs`, and then counted like any call.
    open_prs: dict = {}
    sha_runs: dict = {}

    def open_pulls(self, owner, name):
        if name in self.open_prs:
            self._check(f"repos/{owner}/{name}/pulls")
        return list(self.open_prs.get(name, []))

    def pull(self, owner, name, number):
        """One open pull request's own record: mergeable unless the test says otherwise."""
        found = next((p for p in self.open_prs.get(name, []) if p.get("number") == number), None)
        if found is None:
            raise doctor_steps.GitHubError(404, "GET", f"repos/{owner}/{name}/pulls/{number}", "not found")
        return {"mergeable": True, **found}

    def runs_for_sha(self, owner, name, sha):
        self._check(f"repos/{owner}/{name}/actions/runs?head_sha={sha}")
        return list(self.sha_runs.get(sha, []))

    def check_runs(self, owner, name, sha):
        self._check(f"repos/{owner}/{name}/commits/{sha}/check-runs")
        return []

    def statuses(self, owner, name, sha):
        self._check(f"repos/{owner}/{name}/commits/{sha}/status")
        return []


    def pull_files(self, owner, name, number, max_pages=40):
        return list(self.files.get((name, number), []))

    def job_log_tail(self, owner, name, job_id, tail_bytes):
        return self.logs.get(job_id, "")

    def commit(self, owner, name, sha):
        return {}


if __name__ == "__main__":
    unittest.main()
