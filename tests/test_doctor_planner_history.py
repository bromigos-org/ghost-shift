"""A manual shift doctor run's `planner_stopped` over the histories it can
read (ticket 1239, control#3268; docs/shift-doctor.md, "When the planner
stops").

`doctor.py local` reads, besides the day's runs, each part's whole success
history, so its report gives the planner's last completed cycle and the
wake-up job's last success even from before the day, shows a paused company
as paused with no recent runs, names each stale part in one finding at the
company's limit, keeps the stop while both histories are past the day, and
clears it only when both are fresh. The scheduled doctor and the planner
watch read none of that history. The error line stays the day's newest
failed run's, as the scheduled doctor reads it: the lead's narrowing of the
ticket (2026-12-15) deferred a deeper search."""

import io
import json
import re
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import doctor
from agentlib.github import GitHub, GitHubError

TAKEN = datetime(2026, 12, 15, 17, 0, tzinfo=timezone.utc)
TICK_ERROR = "KeyError: 'groom' (scripts/plan.py)"
BEAT_ERROR = "example-events[bot] may not start this workflow (allowed_actors in business.yml)."


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def gh_run(number, minutes_ago, conclusion="success", length=1, status="completed", event="workflow_dispatch"):
    """A run as GitHub's run list gives it (the fields the doctor reads)."""
    start = TAKEN - timedelta(minutes=minutes_ago)
    return {"id": number, "created_at": iso(start), "updated_at": iso(start + timedelta(minutes=length)), "event": event,
            "html_url": f"https://github.com/acme/control/actions/runs/{number}", "status": status, "conclusion": conclusion,
            "triggering_actor": {"login": "github-actions[bot]", "type": "Bot"}}


# GitHub's "List workflow runs for a workflow", REST API version 2022-11-28,
# read 2026-12-15 at https://docs.github.com/en/rest/actions/workflow-runs#list-workflow-runs-for-a-workflow:
# runs newest created first, `per_page` at most 100, `status` one of the
# values below (a status or a conclusion), and "up to 1,000 results for each
# search when using the following parameters: actor, branch,
# check_suite_id, created, event, head_sha, status". An unknown workflow or
# run is a 404; a bad `status` a 422.
STATUSES = {"completed", "action_required", "cancelled", "failure", "neutral", "skipped", "stale", "success", "timed_out", "in_progress",
            "queued", "requested", "waiting", "pending"}
CONCLUSIONS = {"action_required", "cancelled", "failure", "neutral", "skipped", "stale", "success", "timed_out", "startup_failure"}
SEARCH_CAP = 1000
# GitHub's "List jobs for a workflow run" (REST API version 2022-11-28, read
# 2026-12-15 at https://docs.github.com/en/rest/actions/workflow-jobs#list-jobs-for-a-workflow-run):
# `{total_count, jobs}`, `per_page` at most 100, `page` from 1; an unknown
# run is a 404. "List check run annotations" (same version and date,
# https://docs.github.com/en/rest/checks/runs#list-check-run-annotations):
# a plain array, `per_page` at most 100, `page` from 1; an unknown check run
# is a 404. Every list is served one page at a time: the client
# (agentlib/github.py `paginate`) follows `Link: rel=next` for at most
# `max_pages` pages from the `page` it asks for.


class RunsGitHub:
    """The control repository's Actions API as far as the doctor reads it."""

    def __init__(self, ticks, beats, flows=None, jobs=None, notes=None):
        self.runs = {"tick.yml": list(ticks), "heartbeat.yml": list(beats)}
        self.flows = flows if flows is not None else [{"id": 1, "path": ".github/workflows/tick.yml", "state": "active"},
                                                       {"id": 2, "path": ".github/workflows/heartbeat.yml", "state": "active"}]
        self.jobs, self.notes, self.asked = jobs or {}, notes or {}, []

    # What each list may be asked by, of what GitHub takes there: a parameter it would only pass over here is refused.
    PAGE = {"per_page": r"[1-9][0-9]?|100", "page": r"[1-9][0-9]*"}
    RUNS = {**PAGE, "status": "|".join(sorted(STATUSES)), "created": r">=\d{4}-\d\d-\d\d(T\d\d:\d\d:\d\dZ)?"}

    def paginate(self, path, params=None, key=None, max_pages=50):
        params = {name: value for name, value in (params or {}).items() if value is not None}
        for name, value in params.items():
            if not re.fullmatch((self.RUNS if path.endswith("/runs") else self.PAGE).get(name, "(?!)"), str(value)):
                raise GitHubError(422, "GET", path, name)
        per_page = int(params.get("per_page", 100))
        self.asked.append((path, params))
        prefix = "repos/acme/control/actions/workflows/"
        if path == "repos/acme/control/actions/workflows":
            return list(self.flows)
        if path.startswith(prefix) and path.endswith("/runs"):
            flow = path[len(prefix):-len("/runs")]
            if flow not in self.runs:
                raise GitHubError(404, "GET", path, "Not Found")
            if key != "workflow_runs":
                raise AssertionError("the run list is wrapped in `workflow_runs`")
            listed = sorted(self.runs[flow], key=lambda r: r["created_at"], reverse=True)
            status = params.get("status")
            if status is not None:
                listed = [r for r in listed if (r["status"] == status if status in ("completed", "in_progress", "queued", "requested", "waiting", "pending")
                                                else r.get("conclusion") == status)]
            if "created" in params:
                since = params["created"].removeprefix(">=")
                listed = [r for r in listed if r["created_at"] >= since]
            if status is not None or "created" in params:
                listed = listed[:SEARCH_CAP]
            return self.pages(listed, params, per_page, max_pages)
        for run_id, found in self.jobs.items():
            if path == f"repos/acme/control/actions/runs/{run_id}/jobs":
                if key != "jobs":
                    raise AssertionError("the job list is wrapped in `jobs`")
                return self.pages(found, params, per_page, max_pages)
        for job_id, found in self.notes.items():
            if path == f"repos/acme/control/check-runs/{job_id}/annotations":
                if key is not None:
                    raise AssertionError("annotations are a plain array")
                return self.pages(found, params, per_page, max_pages)
        raise GitHubError(404, "GET", path, "Not Found")

    @staticmethod
    def pages(items, params, per_page, max_pages):
        """The pages from `page` on, at most `max_pages` of them."""
        start = (int(params.get("page", 1)) - 1) * per_page
        return list(items)[start:start + per_page * max_pages]


def failed_job(job_id, step, name="Tick"):
    return [{"id": job_id, "name": name, "conclusion": "failure", "steps": [{"name": step, "conclusion": "failure"}]}]


def report(gh, manual=True, enabled="true", at=TAKEN):
    """What a doctor run says: the collection it makes, then the check."""
    collector = doctor_steps.Collector(gh, "acme", [], at, control_repo="control", tick_minutes=10, planner_cycles=3, enabled=enabled,
                                       whole_history=manual)
    runs = collector.tick_runs()
    data = {"org": "acme", "control_repo": "control", "taken_at": iso(at), "tick_runs": runs, "planner": collector.planner(runs)}
    return data, doctor.check_planner_stopped(data)


class TheStandIn(unittest.TestCase):
    def test_it_refuses_what_github_refuses(self):
        gh = RunsGitHub([gh_run(n, n) for n in range(1, 1201)], [])
        self.assertEqual(len(gh.paginate("repos/acme/control/actions/workflows/tick.yml/runs", {"status": "success"}, key="workflow_runs", max_pages=50)),
                         SEARCH_CAP, "a filtered list stops at 1,000 runs")
        with self.assertRaises(GitHubError):
            gh.paginate("repos/acme/control/actions/workflows/tick.yml/runs", {"status": "done"}, key="workflow_runs")
        with self.assertRaises(GitHubError):
            gh.paginate("repos/acme/control/actions/workflows/other.yml/runs", {}, key="workflow_runs")
        for wrong in ({"per_page": 101}, {"per_page": 0}, {"page": 0}, {"per_page": "ten"}, {"created": "yesterday"}, {"status": ""}, {"event": "push"}, {"since": "2026-12-15T00:00:00Z"}):
            with self.assertRaises(GitHubError, msg=wrong) as said:
                gh.paginate("repos/acme/control/actions/workflows/tick.yml/runs", wrong, key="workflow_runs")
            self.assertEqual(said.exception.status, 422)
        with self.assertRaises(GitHubError):
            gh.paginate("repos/acme/control/actions/runs/999/jobs", {}, key="jobs")


class LastSuccess(unittest.TestCase):
    def test_both_times_from_before_the_day(self):
        """Nothing in the day: the last cycle and the last beat are days old, and said."""
        gh = RunsGitHub([gh_run(1, 3 * 1440)], [gh_run(101, 2 * 1440, length=10)])
        _data, (finding,) = report(gh)
        self.assertEqual(finding.key, "planner_stopped:stopped")
        self.assertIn("its last success was [at 2026-12-12T17:01:00Z]", finding.summary + " ".join(finding.evidence))
        self.assertTrue(any("The wake-up job (the heartbeat) (`heartbeat.yml`) has not succeeded for 2870 min" in line
                            and "2026-12-13T17:10:00Z" in line for line in finding.evidence), finding.evidence)

    def test_the_latest_completion_wins_not_the_latest_start(self):
        """A long tick created before a short one finished after it."""
        ticks = [gh_run(1, 2000, length=1990), gh_run(2, 1990, length=1)]
        gh = RunsGitHub(ticks, [gh_run(101, 5)])
        data, (finding,) = report(gh)
        self.assertEqual(data["planner"]["history"]["tick"]["last_ok"]["at"], "2026-12-15T16:50:00Z")
        self.assertEqual(finding.key, "planner_stopped:status", "the long run finished 10 min ago: running")
        self.assertIn("The planner (the tick) last finished a cycle at 2026-12-15T16:50:00Z (10 min ago)", finding.summary)

    def test_a_paused_workflow_uses_the_same_comparison(self):
        """Paused: a run created before the day's success finished after it."""
        flows = [{"id": 1, "path": ".github/workflows/tick.yml", "state": "disabled_manually"},
                 {"id": 2, "path": ".github/workflows/heartbeat.yml", "state": "active"}]
        ticks = [gh_run(1, 1500, length=1440), gh_run(2, 300, length=1)]
        gh = RunsGitHub(ticks, [gh_run(101, 5)], flows=flows)
        data, (finding,) = report(gh)
        self.assertEqual(finding.title, "The planner is paused")
        self.assertEqual(data["planner"]["history"]["tick"]["last_ok"]["at"], "2026-12-15T16:00:00Z")
        self.assertIn("The planner (the tick) is paused: `tick.yml` is switched off by a person; it last finished a cycle at "
                      "2026-12-15T16:00:00Z (60 min ago).", finding.summary)

    def test_a_part_that_never_succeeded(self):
        gh = RunsGitHub([gh_run(1, 50, "failure")], [gh_run(101, 5)], jobs={1: failed_job(10, "Plan")},
                        notes={10: [{"annotation_level": "failure", "message": TICK_ERROR}]})
        _data, (finding,) = report(gh)
        self.assertEqual(finding.facts["stopped"], ["planner"], "the wake-up job is fresh: the planner alone")
        self.assertTrue(any("it has never succeeded, as far back as GitHub lists its runs" in line for line in finding.evidence))
        self.assertTrue(any("The wake-up job (the heartbeat) last succeeded" in line for line in finding.evidence))


class HistoryBeyondThePage(unittest.TestCase):
    def test_the_latest_completion_on_the_second_page_of_successes(self):
        """120 successes before the day; the 101st newest by creation (on
        GitHub's second page of 100) is a long run that finished 10 min ago:
        the collector reads it, so the planner runs."""
        ticks = [gh_run(n, 1500 + 10 * n) for n in range(1, 121)]
        ticks[100] = gh_run(101, 1500 + 10 * 101, length=1500 + 10 * 101 - 10)
        gh = RunsGitHub(ticks, [gh_run(500, 5)])
        data, (finding,) = report(gh)
        self.assertEqual(data["planner"]["history"]["tick"]["read"], 120)
        self.assertEqual(data["planner"]["history"]["tick"]["last_ok"]["at"], "2026-12-15T16:50:00Z")
        self.assertEqual(finding.key, "planner_stopped:status")
        self.assertIn("The planner (the tick) last finished a cycle at 2026-12-15T16:50:00Z (10 min ago)", finding.summary)


API = "https://api.github.com"


class Page(io.BytesIO):
    """One answer of GitHub's: the body and its `Link` header."""

    status = 200

    def __init__(self, body, link=""):
        super().__init__(json.dumps(body).encode())
        self.headers = {"Link": link} if link else {}


def served(stand_in):
    """The real client (agentlib/github.py `GitHub`) over GitHub's REST API
    as it serves it, one page per request (REST API version 2022-11-28,
    read 2026-12-15):

    - pagination
      (https://docs.github.com/en/rest/using-the-rest-api/using-pagination-in-the-rest-api):
      `per_page` 1 to 100 (default 30), `page` from 1, a page past the end
      is empty, and `Link: <...page=N+1>; rel="next"` only while more are
      left;
    - "List workflow runs for a workflow" (link above `STATUSES`):
      `{total_count, workflow_runs}`;
    - "List jobs for a workflow run" and "List check run annotations"
      (links above `RunsGitHub`): `{total_count, jobs}` and a plain array;
    - "List repository workflows"
      (https://docs.github.com/en/rest/actions/workflows#list-repository-workflows):
      `{total_count, workflows}`;
    - "List workflow run artifacts"
      (https://docs.github.com/en/rest/actions/artifacts#list-workflow-run-artifacts):
      `{total_count, artifacts}`, a 404 for a run the repository does not
      have; the runs here keep none.

    What each list holds, and what it refuses (a 404 for an unknown
    workflow, run or check run, a 422 for a bad `status` or `per_page`),
    is the state of `RunsGitHub`, above: every route asks it, and anything
    else is a 404. Only GET is served: the doctor only reads, and a write
    fails the test."""
    gh = GitHub("unused")
    asked = []
    runs_of = "repos/acme/control/actions/runs/"

    def open_(method, url, body=None, accept=None, follow=True):
        if method != "GET" or body is not None:
            raise AssertionError(f"the doctor only reads: {method} {url}")
        parts = urllib.parse.urlsplit(url)
        if f"{parts.scheme}://{parts.netloc}" != API:
            raise AssertionError(f"not GitHub's API: {url}")
        path = parts.path.lstrip("/")
        params = dict(urllib.parse.parse_qsl(parts.query))
        asked.append((path, dict(params)))
        page, per_page = params.pop("page", "1"), params.get("per_page", "30")
        if not (page.isdigit() and per_page.isdigit()) or int(page) < 1 or not 1 <= int(per_page) <= 100:
            raise GitHubError(422, "GET", path, "page or per_page")
        page, per_page = int(page), int(per_page)
        if path.startswith(runs_of) and path.endswith("/artifacts"):
            run_id = path[len(runs_of):-len("/artifacts")]
            if not any(str(r["id"]) == run_id for listed in stand_in.runs.values() for r in listed):
                raise GitHubError(404, "GET", path, "Not Found")
            return Page({"total_count": 0, "artifacts": []})
        if path == "repos/acme/control/actions/workflows":
            key = "workflows"
        elif path.endswith("/runs"):
            key = "workflow_runs"
        elif path.startswith(runs_of) and path.endswith("/jobs"):
            key = "jobs"
        else:
            key = None      # annotations: a plain array; any other path is RunsGitHub's 404
        # Everything the list holds, in GitHub's order and under its cap (a 404 or 422 as RunsGitHub gives it); then the one page asked for.
        every = stand_in.paginate(path, {**params, "per_page": 100}, key=key, max_pages=SEARCH_CAP)
        shown = every[(page - 1) * per_page:page * per_page]
        link = ""
        if page * per_page < len(every):
            link = f'<{API}/{path}?{urllib.parse.urlencode({**params, "page": page + 1})}>; rel="next"'
        return Page(shown if key is None else {"total_count": len(every), key: shown}, link)
    gh._open = open_
    return gh, asked


class HistoryOverGitHubsPages(unittest.TestCase):
    """The success history read through the real client, page by page as
    GitHub serves it: the latest completion is only on the second page of
    successes, so a read that stops at the first page misses it."""

    def test_the_latest_completion_on_the_second_page_is_read(self):
        # 120 successes before the day, newest created first; the 101st by
        # creation (the first run of page 2) is a long one that finished
        # 10 min ago. Every run on page 1 finished over a day ago.
        ticks = [gh_run(n, 1500 + 10 * n) for n in range(1, 121)]
        ticks[100] = gh_run(101, 1500 + 10 * 101, length=1500 + 10 * 101 - 10)
        stand_in = RunsGitHub(ticks, [gh_run(500, 5)])
        gh, asked = served(stand_in)
        data, (finding,) = report(gh)
        successes = [params for path, params in asked if path.endswith("tick.yml/runs") and params.get("status") == "success"]
        self.assertEqual([params.get("page", "1") for params in successes], ["1", "2"],
                         "the first page of successes, then the second its Link names, then no more")
        history = data["planner"]["history"]["tick"]
        self.assertEqual(history["read"], 120)
        self.assertEqual(history["last_ok"]["at"], "2026-12-15T16:50:00Z")
        self.assertEqual(history["last_ok"]["url"], "https://github.com/acme/control/actions/runs/101")
        self.assertEqual(finding.key, "planner_stopped:status")
        self.assertIn("The planner (the tick) last finished a cycle at 2026-12-15T16:50:00Z (10 min ago)", finding.summary)

    def test_on_the_first_page_alone_the_planner_looks_stopped(self):
        """The same history cut to its first page, as GitHub would give it
        to a read of one page: the planner is reported stopped. This is what
        the test above tells apart."""
        ticks = [gh_run(n, 1500 + 10 * n) for n in range(1, 101)]
        gh, _asked = served(RunsGitHub(ticks, [gh_run(500, 5)]))
        data, (finding,) = report(gh)
        self.assertEqual(data["planner"]["history"]["tick"]["read"], 100)
        self.assertEqual(finding.key, "planner_stopped:stopped")

    def test_the_pages_refuse_what_github_refuses(self):
        stand_in = RunsGitHub([gh_run(n, n) for n in range(1, 151)], [], jobs={7: failed_job(70, "Plan")},
                              notes={70: [{"annotation_level": "failure", "message": TICK_ERROR}]})
        gh, asked = served(stand_in)
        runs = "repos/acme/control/actions/workflows/tick.yml/runs"
        self.assertEqual(len(gh.paginate(runs, {"status": "success"}, key="workflow_runs", max_pages=1)), 100, "one page is 100 runs")
        self.assertEqual(len(gh.paginate(runs, {"status": "success"}, key="workflow_runs", max_pages=10)), 150)
        self.assertEqual(gh.paginate(runs, {"status": "success", "page": 3}, key="workflow_runs", max_pages=1), [], "past the end: empty")
        # What it serves: a known run's jobs and its check run's annotations, the workflows, a known run's artifacts.
        self.assertEqual([j["id"] for j in gh.paginate("repos/acme/control/actions/runs/7/jobs", key="jobs")], [70])
        self.assertEqual(gh.paginate("repos/acme/control/check-runs/70/annotations")[0]["message"], TICK_ERROR)
        self.assertEqual(len(gh.paginate("repos/acme/control/actions/workflows", key="workflows")), 2)
        self.assertEqual(gh.get("repos/acme/control/actions/runs/7/artifacts"), {"total_count": 0, "artifacts": []})
        # What it refuses, with GitHub's status.
        for path, params, key, status in (
                (runs, {"per_page": 101}, "workflow_runs", 422),
                (runs, {"per_page": 0}, "workflow_runs", 422),
                (runs, {"status": "done"}, "workflow_runs", 422),
                ("repos/acme/control/actions/workflows/other.yml/runs", {}, "workflow_runs", 404),
                ("repos/acme/control/actions/runs/999/jobs", {}, "jobs", 404),
                ("repos/acme/control/check-runs/999/annotations", {}, None, 404),
                ("repos/acme/control/pulls", {}, None, 404)):
            with self.assertRaises(GitHubError) as refused:
                gh.paginate(path, params, key=key)
            self.assertEqual(refused.exception.status, status, path)
        with self.assertRaises(GitHubError) as refused:
            gh.get("repos/acme/control/actions/runs/999/artifacts")
        self.assertEqual(refused.exception.status, 404, "the artifacts of a run the repository does not have")
        self.assertTrue(asked)

class DayUnread(unittest.TestCase):
    def test_the_day_unread_still_says_the_last_success_from_the_history(self):
        """The day's run lists fail; the success history reads: the failure
        stays a problem line and the report still gives each last success."""
        gh = RunsGitHub([gh_run(1, 2000)], [gh_run(101, 1600, length=10)])
        real = gh.paginate

        def paginate(path, params=None, key=None, max_pages=50):
            if "created" in (params or {}):
                raise GitHubError(502, "GET", path, "bad gateway")
            return real(path, params, key, max_pages)
        gh.paginate = paginate
        collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="control", tick_minutes=10, planner_cycles=3,
                                           enabled="true", whole_history=True)
        runs = collector.tick_runs()
        self.assertEqual(runs, {})
        self.assertTrue(any("tick runs: 502" in p for p in collector.problems), collector.problems)
        data = {"control_repo": "control", "taken_at": iso(TAKEN), "tick_runs": runs, "planner": collector.planner(runs)}
        (finding,) = doctor.check_planner_stopped(data)
        self.assertEqual((finding.key, finding.severity), ("planner_stopped:unread", "info"))
        self.assertIn("The planner (the tick): its runs of the last day could not be read; it last finished a cycle at "
                      "2026-12-14T07:41:00Z", finding.summary)
        self.assertIn("The wake-up job (the heartbeat): its runs of the last day could not be read; it last succeeded at "
                      "2026-12-14T14:30:00Z", finding.summary)

    def test_the_day_unread_and_no_history_says_nothing_new(self):
        """A scheduled run that cannot read the day: no finding, as before."""
        data = {"control_repo": "control", "taken_at": iso(TAKEN), "tick_runs": {},
                "planner": {"cycle_minutes": 10, "limit_cycles": 3, "enabled": "true", "workflows": {}, "failed": {}}}
        self.assertEqual(doctor.check_planner_stopped(data), [])


class NoTimerPool(unittest.TestCase):
    def test_every_beat_skipped_still_says_its_last_success(self):
        ticks = [gh_run(n, 10 * n - 3, event="schedule") for n in range(1, 4)]
        beats = [gh_run(200 + n, 60 * n, "skipped", event="schedule") for n in range(1, 6)] + [gh_run(100, 3000, length=10)]
        _data, (finding,) = report(RunsGitHub(ticks, beats))
        self.assertEqual(finding.key, "planner_stopped:status")
        self.assertIn("does not run here: every run of `heartbeat.yml` in the last day was skipped (no timer pool, `AGENT_TIMER`); "
                      "it last succeeded at 2026-12-13T15:10:00Z (2990 min ago).", finding.summary)


class Paused(unittest.TestCase):
    def test_the_kill_switch_with_no_recent_runs(self):
        gh = RunsGitHub([gh_run(1, 4000)], [gh_run(101, 4000)])
        _data, (finding,) = report(gh, enabled="false")
        self.assertEqual((finding.key, finding.title), ("planner_stopped:status", "The planner is paused"))
        self.assertEqual(finding.facts["state"], "paused")
        self.assertIn("The planner (the tick) last finished a cycle at 2026-12-12T22:21:00Z", finding.summary)

    def test_tick_switched_off_with_no_run_ever(self):
        flows = [{"id": 1, "path": ".github/workflows/tick.yml", "state": "disabled_manually"}]
        _data, (finding,) = report(RunsGitHub([], [], flows=flows))
        self.assertEqual(finding.facts["state"], "paused")
        self.assertIn("is switched off by a person; it has never finished a cycle, as far back as GitHub lists its runs.", finding.summary)


class OneFinding(unittest.TestCase):
    def test_both_stale_in_one_finding_naming_each(self):
        """Both parts' last successes are from before the day: one stop,
        naming each with its last success; the day's newest failed tick
        gives its error line as the scheduled doctor reads it."""
        ticks = [gh_run(1, 40, "failure"), gh_run(3, 2000)]
        beats = [gh_run(102, 1600)]
        gh = RunsGitHub(ticks, beats, jobs={1: failed_job(10, "Plan")}, notes={10: [{"annotation_level": "failure", "message": TICK_ERROR}]})
        _data, findings = report(gh)
        self.assertEqual(len(findings), 1, "one finding")
        (finding,) = findings
        self.assertEqual((finding.key, finding.severity), ("planner_stopped:stopped", "block"))
        self.assertEqual(finding.facts["stopped"], ["planner", "wakeup"])
        text = finding.summary + " " + " ".join(finding.evidence)
        self.assertIn("The planner (the tick) (`tick.yml`) has not finished a cycle for", text)
        self.assertIn("its last success was [at 2026-12-14T07:41:00Z]", text)
        self.assertIn("The wake-up job (the heartbeat) (`heartbeat.yml`) has not succeeded for", text)
        self.assertIn("its last success was [at 2026-12-14T14:21:00Z]", text)
        self.assertIn(f"failed in Tick / Plan: {TICK_ERROR}", text)
        self.assertIn("over the limit of 30 min (3 missed cycles of 10 min)", text)

    def test_no_failed_run_is_read_from_before_the_day(self):
        """The error-line search stays the day's (ticket 1239 narrowed): only
        the successes are read from the history."""
        gh = RunsGitHub([gh_run(1, 40, "failure"), gh_run(2, 60)], [gh_run(101, 5)], jobs={1: failed_job(10, "Plan")},
                        notes={10: [{"annotation_level": "failure", "message": TICK_ERROR}]})
        _data, (finding,) = report(gh)
        self.assertIn("Its newest failed run at 2026-12-15T16:20:00Z", finding.summary)
        self.assertIn(TICK_ERROR, finding.summary)
        history = [params for path, params in gh.asked if path.endswith("/runs") and "created" not in params]
        self.assertTrue(history, "the success history is read")
        self.assertTrue(all(params == {"status": "success"} for params in history), history)

    def test_at_the_companys_limit(self):
        def stopped(minutes_ago, cycles):
            gh = RunsGitHub([gh_run(1, minutes_ago, length=0)], [gh_run(101, 1)])
            collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="control", tick_minutes=10, planner_cycles=cycles,
                                               enabled="true", whole_history=True)
            runs = collector.tick_runs()
            return doctor.check_planner_stopped({"control_repo": "control", "taken_at": iso(TAKEN), "tick_runs": runs,
                                                 "planner": collector.planner(runs)})[0].key
        self.assertEqual(stopped(29, 3), "planner_stopped:status")
        self.assertEqual(stopped(31, 3), "planner_stopped:stopped", "default: three missed cycles")
        self.assertEqual(stopped(31, 4), "planner_stopped:status")


class Clears(unittest.TestCase):
    def test_kept_while_both_histories_age_out_and_cleared_only_when_both_are_fresh(self):
        ticks, beats = [gh_run(1, 1500)], [gh_run(101, 1500)]
        _d, (finding,) = report(RunsGitHub(ticks, beats))
        self.assertEqual(finding.facts["stopped"], ["planner", "wakeup"])
        # A day later, with still nothing: the same stop, the same facts.
        _d, (later,) = report(RunsGitHub(ticks, beats), at=TAKEN + timedelta(days=1))
        self.assertEqual((later.key, later.fingerprint), (finding.key, finding.fingerprint))
        # Without the history read (a scheduled run), still a stop.
        _d, (scheduled,) = report(RunsGitHub(ticks, beats), manual=False)
        self.assertEqual(scheduled.key, "planner_stopped:stopped")
        # The planner runs again, the wake-up job not: still a stop, of the wake-up job.
        _d, (half,) = report(RunsGitHub([gh_run(2, 3)] + ticks, beats))
        self.assertEqual((half.key, half.facts["stopped"]), ("planner_stopped:stopped", ["wakeup"]))
        # Both fresh: cleared.
        _d, (fresh,) = report(RunsGitHub([gh_run(2, 3)] + ticks, [gh_run(102, 5)] + beats))
        self.assertEqual(fresh.key, "planner_stopped:status")


class OnlyManualRunsReadHistory(unittest.TestCase):
    def test_a_scheduled_run_reads_the_day_only(self):
        gh = RunsGitHub([gh_run(1, 5, "failure"), gh_run(2, 3 * 1440)], [gh_run(101, 5)], jobs={1: failed_job(10, "Plan")},
                        notes={10: [{"annotation_level": "failure", "message": TICK_ERROR}]})
        data, (finding,) = report(gh, manual=False)
        self.assertNotIn("history", data["planner"])
        run_lists = [params for path, params in gh.asked if path.endswith("/runs")]
        self.assertTrue(run_lists and all("created" in params for params in run_lists), run_lists)
        self.assertIn("no success in the runs read", " ".join(finding.evidence))

    def test_doctor_local_asks_for_the_history(self):
        seen = {}

        class Stop(Exception):
            pass

        def collector(*args, **kwargs):
            seen.update(kwargs)
            raise Stop
        with mock.patch.object(doctor_steps, "Collector", collector), mock.patch.object(doctor_steps, "GitHub", mock.MagicMock()), \
                mock.patch.dict("os.environ", {"GH_TOKEN": "unused"}):
            with self.assertRaises(Stop):
                doctor_steps.local([])
        self.assertIs(seen.get("whole_history"), True)

    def test_history_it_cannot_read_is_a_problem_line_not_a_crash(self):
        gh = RunsGitHub([gh_run(1, 5)], [gh_run(101, 5)])
        real = gh.paginate

        def paginate(path, params=None, key=None, max_pages=50):
            if (params or {}).get("status") == "success":
                raise GitHubError(502, "GET", path, "bad gateway")
            return real(path, params, key, max_pages)
        gh.paginate = paginate
        collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="control", whole_history=True)
        runs = collector.tick_runs()
        found = collector.planner(runs)
        self.assertEqual(found["history"], {"tick": None, "heartbeat": None})
        self.assertTrue(any("successes before the day: 502" in p for p in collector.problems), collector.problems)
        (finding,) = doctor.check_planner_stopped({"control_repo": "control", "taken_at": iso(TAKEN), "tick_runs": runs, "planner": found})
        self.assertEqual(finding.key, "planner_stopped:status")


if __name__ == "__main__":
    unittest.main()
