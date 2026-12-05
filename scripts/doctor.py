#!/usr/bin/env python3
"""The shift doctor's collection and its steps (docs/shift-doctor.md).

    collect(...)          prepare job (organisation read token, no model):
                          GitHub's records the checks need, as one JSON file
    doctor.py observe     observe job (an identity token for the broker, no
                          GitHub token, no model): the lab's numbers through
                          the account broker's POST /v1/observe
    findings_from(...)    model job and file job: the checks over both files
    act(...)              file job: reruns and tickets (act mode only)
    doctor.py local       a person's terminal: collect with `gh`'s token, read
                          Prometheus directly, run the checks, print the
                          receipt. Observes only; files and reruns nothing.

The checks themselves are agentlib/doctor.py.
"""

from __future__ import annotations

import base64
import fnmatch
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import doctor, media, quiet, runtime  # noqa: E402
from agentlib import github as github_mod  # noqa: E402
from agentlib import ghstatus  # noqa: E402
from agentlib.github import GitHub, GitHubError  # noqa: E402

WINDOW_HOURS = 24
MAX_CITED_PATHS = 20       # the decision records' cited paths whose last change is read, a run
STACK_DAYS = 14
TAG_DAYS = 14
# The runs whose jobs the lanes' checks read: the newest this many across the
# private repositories. A finished run of the control repository whose jobs
# the session store keeps (the related change, docs/sessions.md "Runs kept once";
# this run's `ledgers` job hands them over) costs no call; every other one is
# a read of GitHub's `actions/runs/N/jobs` on the App's allowance, so this is
# also the cap on those reads, and it stays one: the store keeps only the
# control repository's work and review runs, once finished and once its
# half-hourly copy has passed, so a run in progress, a newer attempt, another
# repository's run, and every run when the store cannot be read (no ledgers
# file) is still GitHub's. 600 cost about 600 calls each hourly run (3 Dec
# 2026: 697 job reads of 1,576 calls in one shift doctor's snapshot,
# the related change); the newest 200 still hold every queued job and the last
# hours' waits.
MAX_JOB_LISTS = 200
# The jobs the session store keeps of a run come from one page of GitHub's
# (session_tick.py `copy_runs`): a list this long may be cut short, so such a
# run is GitHub's.
KEPT_JOBS_MOST = 100
# What the lanes' checks read of a job that the store's first records
# (before the related change) lack: a record without it is GitHub's.
KEPT_JOB_NEEDS = ("created_at",)
MAX_RUN_PAGES = 4
MAX_FAILED_RUNS = 30
MAX_FAILED_JOBS = 6
MAX_ANNOTATIONS = 20
LOG_TAIL = 64 * 1024
PUBLISH_LOG_TAIL = 512 * 1024
MAX_CONTENT_FILES = 15
MAX_CONTENT_LINES = 300
MAX_PINS = 25
MAX_TEMPLATES = 30
LANES_FILE = "helm/arc-runners/values.yaml"
OBSERVE_FILE = "lab.json"
# A job output, read back as an environment variable: well under the
# 128 KiB a single variable may hold, once in base64.
MAX_LAB_BYTES = 64 * 1024
ISSUE_TITLE = "Shift doctor"
# The control repository's work and review runs whose jobs the `arch` check
# reads (newest first), and how their run names begin (agentlib/markers.py).
MAX_ARCH_RUNS = 60
# The `lane_needs` check: the agents' stops on their machine read back this
# far, from at most this many issues GitHub's search finds.
LANE_STOP_HOURS = 48
MAX_LANE_STOPS = 20
ARCH_WORKFLOWS = (".github/workflows/work.yml", ".github/workflows/review.yml")
_ARCH_RUN_NAME = re.compile(r"^(?:work|review) ([A-Za-z0-9._-]{1,100})#[0-9]+\b")
FLAKE_EVENTS = ("push", "schedule", "workflow_dispatch", "pull_request", "release", "merge_group")


# The same_family check: merged pull requests of the last this many days,
# from at most this many work items of the run ledger.
SAME_FAMILY_DAYS = 14
# The watchdog reads the ticks of this many hours back (agentlib/watchdog.py).
WATCH_HOURS = 3
# Stalled pull requests (agentlib/doctor.py `check_stalled_pulls`): at most
# this many open pull requests' own records read a run, across the
# repositories (each is one call; a conflicting one costs one more).
MAX_STALL_READS = 80
SAME_FAMILY_ITEMS = 80
ACTIONS_BOT = "github-actions[bot]"

# The ci_gap check: at most this many workflow files a repository.
MAX_WORKFLOW_FILES = 40
# Silent schedules: schedule.yml's runs of this many days (a weekly job is
# silent after 14), at most this many pages of 100.
RUN_DAYS = 15
MAX_SCHEDULE_RUN_PAGES = 10
# `tick_gaps`: tick.yml's and heartbeat.yml's runs of the last day, at most
# this many pages of 100 each.
MAX_TICK_RUN_PAGES = 5
_CRON = re.compile(r"""^\s*-?\s*cron:\s*["']?([^"'#]+?)["']?\s*(?:#.*)?$""", re.M)


def cron_minutes(text: str) -> int:
    """The longest wait between two firings of a workflow's crons, in
    minutes, roughly (minute lists and steps, hours, days); 0 for a workflow
    with no cron. Several crons: the longest of them."""
    longest = 0
    for spec in _CRON.findall(text or ""):
        fields = spec.split()
        if len(fields) != 5:
            continue
        minute, hour, day, _month, weekday = fields
        if day != "*" or weekday != "*":
            wait = 7 * 24 * 60
        elif hour != "*" and not hour.startswith("*/"):
            wait = 24 * 60
        elif hour.startswith("*/") and hour[2:].isdigit():
            wait = int(hour[2:]) * 60
        elif minute == "*":
            wait = 1
        elif minute.startswith("*/") and minute[2:].isdigit():
            wait = int(minute[2:])
        elif re.fullmatch(r"[0-9]+(?:,[0-9]+)*", minute):
            marks = sorted({int(m) for m in minute.split(",")})
            wait = max(((marks[(i + 1) % len(marks)] - m) % 60) or 60 for i, m in enumerate(marks))
        else:
            wait = 60
        longest = max(longest, wait)
    return longest


def _job(repo: str, run: dict, job: dict) -> dict:
    return {
        "repo": repo, "run_id": run.get("id"), "workflow": run.get("name"), "event": run.get("event"), "job_id": job.get("id"), "name": job.get("name"),
        "labels": list(job.get("labels") or []), "created_at": job.get("created_at"), "started_at": job.get("started_at"),
        "completed_at": job.get("completed_at"), "status": job.get("status"), "conclusion": job.get("conclusion"), "runner_name": job.get("runner_name") or "",
        "url": job.get("html_url"),
    }


def _kept_job(run: dict, job: dict) -> dict:
    """A job the session store keeps, as GitHub's jobs list says it: the
    store keeps no link, and GitHub's is the run's own with `/job/<id>`."""
    if job.get("html_url") or not run.get("html_url") or job.get("id") is None:
        return job
    return dict(job, html_url=f"{run['html_url']}/job/{job['id']}")


def _since(now: datetime, hours: float) -> str:
    return doctor.iso(now - timedelta(hours=hours))


def _raw_file(gh: GitHub, org: str, repo: str, path: str, ref: str | None = None) -> str | None:
    try:
        data = gh.get(f"repos/{org}/{repo}/contents/{urllib.parse.quote(path)}", **({"ref": ref} if ref else {}))
    except GitHubError as error:
        if error.status == 404:
            return None
        raise
    if not isinstance(data, dict) or data.get("encoding") != "base64":
        return None
    return base64.b64decode(data.get("content") or "").decode("utf-8", "replace")


class Collector:
    """Everything the checks read from GitHub, gathered once. Every fetch
    that fails is a line in `could_not_fetch`, never a crash."""

    def __init__(self, gh: GitHub, org: str, repos: list[dict], now: datetime, lab_repo: str = "", control_repo: str = "", is_public=None,
                 pin_sources: dict | None = None, exclude_patterns=(), lab_ignore=(), schedules_dir: str = "",
                 checks=(), media_read: bool = False, lab_read: bool = True, lanes=None, workflow_cache: dict | None = None,
                 schedules_seen: dict | None = None, skill_cache: dict | None = None, cards_seen: dict | None = None,
                 stuck_label: str = "agent-stuck"):
        self.gh, self.org, self.repos, self.now = gh, org, repos, now
        # The business's stuck label (config `labels.stuck`), for `stalled_pulls`.
        self.stuck_label = stuck_label
        # Each repository's skill and knowledge files as last read, by its
        # default branch's head and each file's blob (`skill_blocks`).
        self.skill_cache = dict(skill_cache or {}) if isinstance(skill_cache, dict) else {}
        # From the doctor's issue: each repository's workflow files as last
        # read (by the tree's hash, so an unchanged directory costs one call),
        # and when each schedule was first seen.
        self.workflow_cache = dict(workflow_cache or {}) if isinstance(workflow_cache, dict) else {}
        self.schedules_seen = dict(schedules_seen or {}) if isinstance(schedules_seen, dict) else {}
        # And when each card waiting on nobody was first seen so (`cards_waiting_on_nobody`).
        self.cards_seen = dict(cards_seen or {}) if isinstance(cards_seen, dict) else {}
        # agentlib/lanes.py `Lanes`, for the `arch` check; None: not checked.
        self.lane_settings = lanes
        # This business's schedules/, whose `mirrors` the doctor checks; ''
        # checks none.
        self.schedules_dir = schedules_dir
        self.exclude_patterns = [str(p) for p in exclude_patterns if str(p) != control_repo]
        self.lab_ignore = [str(p) for p in lab_ignore]
        self.lab_repo, self.control_repo = lab_repo, control_repo
        self.is_public = is_public or (lambda repo: not repo.get("private", True))
        self.problems: list[str] = []
        self.pin_sources = dict(pin_sources or {})
        self._runs: dict[str, list] = {}
        # Each run's jobs as GitHub listed them this snapshot, by (repository,
        # run id): the lanes', the flakes' and the arch check's reads of one
        # run are one call. And how many runs' jobs `jobs` took from the
        # session store and how many it asked GitHub for.
        self._job_lists: dict[tuple, list] = {}
        self.job_reads = {"store": 0, "github": 0}
        # The schedule's `checks` (none: every check but the opt-in ones),
        # whether it reads the media manifests, and the lab's numbers.
        self.checks = [str(c) for c in checks]
        self.media_read = media_read
        self.lab_read = lab_read

    def attempt(self, what: str, fetch, default=None):
        try:
            return fetch()
        except (GitHubError, OSError, ValueError) as error:
            status = getattr(error, "status", type(error).__name__)
            self.problems.append(f"{what}: {status} {str(getattr(error, 'message', '') or '')[:100]}".strip())
            return default

    def window_runs(self, repo: str) -> list:
        if repo not in self._runs:
            self._runs[repo] = self.attempt(f"{repo}: runs", lambda: self.gh.paginate(
                f"repos/{self.org}/{repo}/actions/runs", {"created": f">={_since(self.now, WINDOW_HOURS)}"}, key="workflow_runs", max_pages=MAX_RUN_PAGES), [])
        return self._runs[repo]

    # -- each run's jobs, once a snapshot
    def kept_jobs(self, repo: str, run: dict, needs: tuple = ()) -> list | None:
        """The jobs the session store keeps of a finished run of the control
        repository (github.KEPT_JOBS, seeded from this run's ledgers file),
        only for the attempt the run list shows now: a re-run's jobs are not
        the first attempt's. None when the store has none, or none whole: a
        list that may be cut short, or a job without a field in `needs`."""
        if not self.control_repo or str(repo).lower() != self.control_repo.lower() or run.get("status") != "completed":
            return None
        kept = github_mod.KEPT_JOBS.get((self.control_repo.lower(), run.get("id")))
        if not isinstance(kept, dict) or kept.get("run_attempt") != (run.get("run_attempt") or 1):
            return None
        jobs = kept.get("jobs")
        if not isinstance(jobs, list) or len(jobs) >= KEPT_JOBS_MOST:
            return None
        if any(not isinstance(job, dict) or any(job.get(field) is None for field in needs) for job in jobs):
            return None
        return [_kept_job(run, job) for job in jobs]

    def run_jobs(self, repo: str, run: dict, what: str = "jobs of run", max_pages: int = 2) -> list:
        """A run's jobs from GitHub, read at most once a snapshot (a read
        that failed is a problem line, and asked again by the next check)."""
        key = (repo, run.get("id"))
        if key not in self._job_lists:
            jobs = self.attempt(f"{repo}: {what} {run.get('id')}", lambda: self.gh.paginate(
                f"repos/{self.org}/{repo}/actions/runs/{run['id']}/jobs", key="jobs", max_pages=max_pages), None)
            if jobs is None:
                return []
            self._job_lists[key] = jobs
        return self._job_lists[key]

    # -- jobs, for the lanes and the queues
    def jobs(self) -> tuple[list, dict]:
        """Job records of the private repositories' runs (the lab lanes run
        only theirs), newest run first across all of them, so that a busy
        repository can never crowd another out; at most MAX_JOB_LISTS runs,
        each finished one the session store keeps from there, every other
        one from GitHub. Returns (jobs, {"runs": all, "read": read})."""
        candidates = []
        for repo in [r for r in self.repos if not self.is_public(r)]:
            name = repo["name"]
            runs = list(self.window_runs(name))
            queued = self.attempt(f"{name}: queued runs", lambda name=name: self.gh.paginate(
                f"repos/{self.org}/{name}/actions/runs", {"status": "queued"}, key="workflow_runs", max_pages=1), [])
            seen = {r.get("id") for r in runs}
            runs += [r for r in queued if r.get("id") not in seen]
            candidates += [(name, run) for run in runs if run.get("conclusion") != "skipped"]
        candidates.sort(key=lambda item: item[1].get("created_at") or "", reverse=True)
        out = []
        for name, run in candidates[:MAX_JOB_LISTS]:
            jobs = self.kept_jobs(name, run, KEPT_JOB_NEEDS)
            if jobs is not None:
                self.job_reads["store"] += 1
            else:
                self.job_reads["github"] += 1
                jobs = self.run_jobs(name, run)
            out += [_job(name, run, job) for job in jobs]
        return out, {"runs": len(candidates), "read": min(len(candidates), MAX_JOB_LISTS)}

    # -- the control repository's work and review runs, for the arch check
    def arch(self) -> tuple[dict, list]:
        """The lanes as this job sees them, and the newest work and review
        runs of the control repository with each job's requested labels.
        Read only while AGENT_LANE_AMD64 is set: without it there is nothing
        to compare, and no call is made."""
        lanes = self.lane_settings
        if lanes is None or not lanes.amd64 or not self.control_repo:
            return {"lane": getattr(lanes, "lane", ""), "amd64": ""}, []
        settings = {"lane": lanes.lane, "amd64": lanes.amd64, "any": sorted(lanes.any), "unread": lanes.unread}
        runs = [r for r in self.window_runs(self.control_repo) if r.get("path") in ARCH_WORKFLOWS and r.get("conclusion") != "skipped"]
        runs.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        out = []
        for run in runs[:MAX_ARCH_RUNS]:
            named = _ARCH_RUN_NAME.match(str(run.get("display_title") or ""))
            if not named:
                continue
            # A finished run's jobs the session store keeps (its `ledgers` job handed them to this job),
            # else GitHub's, read once a snapshot (`jobs` read the newest already).
            jobs = self.kept_jobs(self.control_repo, run)
            if jobs is None:
                jobs = self.run_jobs(self.control_repo, run, max_pages=1)
            out.append({"repo": named.group(1), "run_id": run.get("id"), "workflow": run.get("name"), "url": run.get("html_url"), "created_at": run.get("created_at"),
                        "jobs": [{"name": job.get("name"), "labels": list(job.get("labels") or []), "runner_name": job.get("runner_name") or ""} for job in jobs]})
        if len(runs) > MAX_ARCH_RUNS:
            self.problems.append(f"arch: the newest {MAX_ARCH_RUNS} of the {len(runs)} work and review runs in the last {WINDOW_HOURS} h were read")
        return settings, out

    # -- failed runs, for the flakes
    def failed_runs(self) -> list:
        out = []
        for repo in self.repos:
            name = repo["name"]
            runs = self.window_runs(name)
            newer_of = lambda run: any(o.get("workflow_id") == run.get("workflow_id") and o.get("head_branch") == run.get("head_branch")
                                       and (o.get("created_at") or "") > (run.get("created_at") or "") for o in runs)
            failed = [r for r in runs if r.get("status") == "completed" and r.get("conclusion") in ("failure", "timed_out") and r.get("event") in FLAKE_EVENTS]
            # A run that ended cancelled because a lab runner was stopped under one of
            # its jobs (the related change: GitHub calls such a job cancelled, and with no job
            # failed, the run too). Only one no newer run of its workflow and branch
            # followed: a run cancelled because a newer one superseded it is not read.
            failed += [r for r in runs if r.get("status") == "completed" and r.get("conclusion") == "cancelled" and r.get("event") in FLAKE_EVENTS
                       and not newer_of(r)]
            for run in failed:
                if len(out) >= MAX_FAILED_RUNS:
                    self.problems.append(f"more than {MAX_FAILED_RUNS} failed runs; the rest were not read")
                    return out
                newer = newer_of(run)
                same = ((run.get("head_repository") or {}).get("full_name") or "").lower() == f"{self.org}/{name}".lower()
                # GitHub's: the steps and each job's attempt are not kept in the store (read once a snapshot).
                jobs = self.run_jobs(name, run, "jobs of failed run")
                # failed jobs, and jobs cancelled on a lab runner (kept below only when
                # the runner's own line says it was stopped under them)
                bad = [j for j in jobs if j.get("conclusion") in ("failure", "timed_out")
                       or (j.get("conclusion") == "cancelled" and doctor.ARC_RUNNER_SHAPE.match(j.get("runner_name") or ""))]
                if not bad or len(bad) > MAX_FAILED_JOBS:
                    continue
                shown = []
                for job in bad:
                    step = next((s.get("name") for s in job.get("steps") or [] if s.get("conclusion") == "failure"), None)
                    tail = self.attempt(f"{name}: log of job {job.get('id')}", lambda job=job, name=name: self.gh.job_log_tail(self.org, name, job["id"], LOG_TAIL), "")
                    item = {"job_id": job.get("id"), "name": job.get("name"), "failed_step": step, "log_tail": tail or "", "url": job.get("html_url"),
                            "runner_name": job.get("runner_name") or "", "attempt": job.get("run_attempt")}
                    if doctor.ARC_RUNNER_SHAPE.match(item["runner_name"]):
                        # An ARC runner's job: what GitHub said about it (a runner
                        # stopped under it says so here, never in a test's output).
                        notes = self.attempt(f"{name}: annotations of job {job.get('id')}", lambda job=job, name=name: self.gh.paginate(
                            f"repos/{self.org}/{name}/check-runs/{job['id']}/annotations", max_pages=1), []) or []
                        item["annotations"] = [str((a or {}).get("message") or "")[:300] for a in notes[:MAX_ANNOTATIONS] if isinstance(a, dict)]
                    if job.get("conclusion") == "cancelled" and not doctor.stopped_words(item):
                        continue
                    shown.append(item)
                if not shown:
                    continue
                pulls = [p.get("number") for p in run.get("pull_requests") or [] if isinstance(p, dict) and isinstance(p.get("number"), int)][:3]
                out.append({"repo": name, "run_id": run.get("id"), "attempt": run.get("run_attempt"), "workflow": run.get("name"), "event": run.get("event"),
                            "head_branch": run.get("head_branch"), "head_sha": run.get("head_sha"), "created_at": run.get("created_at"),
                            "url": run.get("html_url"), "superseded": newer, "same_repo": same, "pulls": pulls, "jobs": shown})
        return out

    # -- workflow files GitHub refused, on the default branch
    published: list

    def unpublished(self) -> list:
        """Publishing workflows (doctor.PUBLISHING: a package, an image, a
        deploy, a release) whose newest finished run from a push to the default
        branch did not succeed, with no newer run of it under way: what that
        branch has is not out. One per workflow."""
        out = []
        self.published = []
        for repo in self.repos:
            name, default = repo["name"], repo.get("default_branch") or "main"
            runs = [r for r in self.window_runs(name) if r.get("head_branch") == default and r.get("event") == "push"
                    and doctor.publishing(r.get("name") or "", r.get("path") or "")]
            by_workflow: dict = {}
            for run in runs:
                by_workflow.setdefault(run.get("workflow_id") or run.get("path"), []).append(run)
            for items in by_workflow.values():
                items.sort(key=lambda r: r.get("created_at") or "")
                done = [r for r in items if r.get("status") == "completed" and r.get("conclusion") == "success"]
                if done:
                    # the doctor's number: from the merge (the commit's time) to what it
                    # publishes being out (the run's end), for the newest one that went out
                    good = done[-1]
                    self.published.append({"repo": name, "workflow": good.get("name"), "path": good.get("path"), "run_id": good.get("id"),
                                           "url": good.get("html_url"), "head_sha": good.get("head_sha"),
                                           "merged_at": (good.get("head_commit") or {}).get("timestamp") or good.get("created_at"),
                                           "done_at": good.get("updated_at")})
                if any(r.get("status") != "completed" for r in items):
                    continue          # a newer run (or a re-run) is under way
                last = items[-1]
                if last.get("conclusion") in ("success", "skipped", "neutral"):
                    continue
                out.append({"repo": name, "workflow": last.get("name"), "path": last.get("path"), "branch": default, "run_id": last.get("id"),
                            "url": last.get("html_url"), "head_sha": last.get("head_sha"), "conclusion": last.get("conclusion"),
                            "attempt": last.get("run_attempt"), "updated_at": last.get("updated_at"),
                            "published_sha": next((r.get("head_sha") for r in reversed(items[:-1]) if r.get("conclusion") == "success"), None)})
        return out

    def refused_workflows(self) -> list:
        """A workflow file GitHub could not read (a duplicate env key, a bad
        expression): every push then makes a run named after the file's path
        that fails with no jobs. Per file, the newest such run on the default
        branch, unless a later push there made none for that file (it parses
        again; a dispatch-only workflow makes no run at all once it does)."""
        out = []
        for repo in self.repos:
            name, default = repo["name"], repo.get("default_branch") or "main"
            runs = [r for r in self.window_runs(name) if r.get("head_branch") == default]
            refused = [r for r in runs if r.get("path") and r.get("name") == r.get("path") and r.get("status") == "completed"
                       and r.get("conclusion") in ("failure", "startup_failure")]
            by_path: dict = {}
            for run in refused:
                by_path.setdefault(run["path"], []).append(run)
            for path, items in sorted(by_path.items()):
                items.sort(key=lambda r: r.get("created_at") or "")
                last = items[-1]
                refused_shas = {r.get("head_sha") for r in items}
                if any(r.get("event") == "push" and (r.get("created_at") or "") > (last.get("created_at") or "") and r.get("head_sha") not in refused_shas
                       for r in runs):
                    continue
                jobs = self.attempt(f"{name}: jobs of refused run {last.get('id')}", lambda last=last, name=name: self.gh.paginate(
                    f"repos/{self.org}/{name}/actions/runs/{last['id']}/jobs", key="jobs", max_pages=1), None)
                if jobs is None or jobs:
                    continue
                out.append({"repo": name, "path": path, "branch": default, "run_id": last.get("id"), "url": last.get("html_url"),
                            "head_sha": last.get("head_sha"), "created_at": last.get("created_at"), "first_at": items[0].get("created_at"),
                            "count": len(items)})
        return out

    # -- workflows that run after a merge but not on the pull request
    def workflow_files(self) -> tuple[list, dict]:
        """Per repository, its workflow files on the default branch that run
        on a push there and not on pull requests (agentlib/doctor.py
        `ci_gaps`), and the cache for the next run. One call per repository
        when its `.github/workflows` tree is unchanged; a repository that
        cannot be read keeps what was read before."""
        out, cache = [], {}
        for repo in self.repos:
            name, branch = repo["name"], repo.get("default_branch") or "main"
            before = self.workflow_cache.get(name) if isinstance(self.workflow_cache.get(name), dict) else None
            try:
                listing = self.gh.get(f"repos/{self.org}/{name}/contents/.github", ref=branch)
            except GitHubError as error:
                if error.status != 404:
                    self.problems.append(f"{name}: workflow files: {error.status}")
                    if before:
                        cache[name] = before
                        out.append({"repo": name, "default_branch": branch, "gaps": before.get("gaps") or []})
                    continue
                listing = []
            tree = next((e.get("sha") for e in listing or [] if isinstance(e, dict) and e.get("name") == "workflows" and e.get("type") == "dir"), None)
            if not tree:
                cache[name] = {"tree": "", "branch": branch, "gaps": []}
                continue
            if before and before.get("tree") == tree and before.get("branch") == branch:
                cache[name] = before
                out.append({"repo": name, "default_branch": branch, "gaps": before.get("gaps") or []})
                continue
            files = self.attempt(f"{name}: workflow files", lambda name=name, branch=branch: self.gh.get(
                f"repos/{self.org}/{name}/contents/.github/workflows", ref=branch), None)
            if files is None:
                continue
            gaps, failed = [], False
            for entry in sorted((e for e in files if isinstance(e, dict) and e.get("type") == "file" and re.search(r"\.ya?ml$", e.get("name") or "")),
                                key=lambda e: e["name"])[:MAX_WORKFLOW_FILES]:
                path = f".github/workflows/{entry['name']}"
                text = self.attempt(f"{name}: {path}", lambda name=name, path=path, branch=branch: _raw_file(self.gh, self.org, name, path, branch), None)
                if text is None:
                    failed = True
                    continue
                gap = doctor.ci_gaps(text, branch)
                if gap:
                    gaps.append({"path": path, **gap})
            if not failed:
                cache[name] = {"tree": tree, "branch": branch, "gaps": gaps}
            out.append({"repo": name, "default_branch": branch, "gaps": gaps})
        return out, cache

    # -- ghost-written skills: repeated suspicious blocks (the related change)
    def skill_use(self, skill_files: list) -> dict:
        """For the `skill_use` check (agentlib/skilluse.py): the Runs
        ledger's skills lines of the last skilluse.DAYS (this month's and the
        one before), each ticket's first gate verdict from the Reviews
        ledger, and the record of each skill on the default branches. Paths
        and counts only. `history_days`: how far back the skills lines go."""
        from agentlib import markers, skilluse
        control = self.control_repo
        if not control:
            return {}
        since = self.now - timedelta(days=skilluse.DAYS)
        issues = self.attempt(f"{control}: ledger issues", lambda: self.gh.paginate(
            f"repos/{self.org}/{control}/issues", {"labels": "agent-state", "state": "all", "per_page": 100}, max_pages=3), []) or []
        months = {self.now.strftime("%Y-%m"), (self.now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")}
        reads, verdicts, oldest = [], {}, None
        for issue in issues:
            title = str(issue.get("title") or "")
            if title not in {f"{name} {month}" for name in ("Runs", "Reviews") for month in months}:
                continue
            comments = self.attempt(f"{control}: {title}", lambda issue=issue: self.gh.comments(
                self.org, control, issue["number"], since=since.strftime("%Y-%m-%dT%H:%M:%SZ")), []) or []
            if title.startswith("Runs"):
                found = [e for e in markers.skills_entries(comments, ACTIONS_BOT) if e["at"] and e["at"] >= since]
                reads += found
                oldest = min([e["at"] for e in found] + ([oldest] if oldest else []), default=oldest)
            else:
                for entry in markers.ledger_entries(comments, ACTIONS_BOT):
                    if entry.engine in ("gate", "") and entry.verdict in ("approve", "request_changes"):
                        verdicts.setdefault((entry.repo, entry.issue), entry.verdict == "approve" and not entry.by)
        skills = [{"repo": f["repo"], "path": f["path"]} for f in skill_files or [] if isinstance(f, dict) and f.get("repo") and f.get("path")]
        found = skilluse.usage(skills, reads, verdicts)
        return {"rows": found["rows"][:60], "unused": found["unused"][:40], "reads": len(reads),
                "history_days": (self.now - oldest).days if oldest else 0}

    def house_rules(self) -> dict:
        """For the `house_rules` check (agentlib/houserules.py): each rule of
        this checkout's prompts/house-rules.md, and over houserules.DAYS of
        the Reviews ledger (this month's and the one before) the findings
        that cite it and the first reviews passed. Ids, headings and counts
        only, never a finding's text."""
        from agentlib import config as config_mod, houserules, markers, repeats
        control = self.control_repo
        try:
            with open(os.path.join(config_mod.repo_root(), "prompts", "house-rules.md"), encoding="utf-8") as handle:
                rules = houserules.parse(handle.read())
        except OSError:
            return {}
        if not control or not rules:
            return {}
        since = self.now - timedelta(days=houserules.DAYS)
        issues = self.attempt(f"{control}: ledger issues", lambda: self.gh.paginate(
            f"repos/{self.org}/{control}/issues", {"labels": "agent-state", "state": "all", "per_page": 100}, max_pages=3), []) or []
        months = {self.now.strftime("%Y-%m"), (self.now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")}
        entries = []
        for issue in issues:
            if str(issue.get("title") or "") in {f"Reviews {month}" for month in months}:
                comments = self.attempt(f"{control}: {issue.get('title')}", lambda issue=issue: self.gh.comments(
                    self.org, control, issue["number"], since=since.strftime("%Y-%m-%dT%H:%M:%SZ")), []) or []
                entries += markers.ledger_entries(comments, ACTIONS_BOT)
        verdicts, seen = [], set()
        for entry in sorted((e for e in entries if e.at and e.at >= since and e.engine in ("gate", "") and e.verdict in ("approve", "request_changes")),
                            key=lambda e: e.at):
            ticket = (entry.repo, entry.issue)
            verdicts.append({"repo": entry.repo, "issue": entry.issue, "first": ticket not in seen, "approved": entry.verdict == "approve" and not entry.by,
                             "reasons": [(repeats.heading(r), r) for r in entry.reasons if repeats.heading(r)]})
            seen.add(ticket)
        return {"rows": houserules.record(rules, verdicts), "verdicts": len(verdicts)}

    def skill_files(self) -> tuple[list, dict]:
        """Every skill and knowledge file on each repository's default
        branch with its suspicious blocks (agentlib/skillscan.py `marks`),
        and the cache for the next run. One call per repository while its
        default branch has not moved; then its tree, and only the files
        whose content changed, at most `skillscan.MAX_READS` a run. A
        repository read only in part keeps its old head, so the rest is
        read next run."""
        from agentlib import skillscan

        out, cache, reads = [], {}, 0
        for repo in self.repos:
            name, branch = repo["name"], repo.get("default_branch") or "main"
            before = self.skill_cache.get(name) if isinstance(self.skill_cache.get(name), dict) else {}
            known = before.get("files") if isinstance(before.get("files"), dict) else {}
            head = self.attempt(f"{name}: skills", lambda name=name, branch=branch: (self.gh.get(f"repos/{self.org}/{name}/branches/{branch}") or {}),
                                None)
            sha = ((head or {}).get("commit") or {}).get("sha") if isinstance(head, dict) else None
            if not sha:
                if before:
                    cache[name] = before
                continue
            if before.get("head") == sha:
                files = known
            else:
                tree = self.attempt(f"{name}: skills tree", lambda name=name, sha=sha: self.gh.get(f"repos/{self.org}/{name}/git/trees/{sha}", recursive=1),
                                    None)
                if not isinstance(tree, dict):
                    if before:
                        cache[name] = before
                    continue
                entries = [e for e in tree.get("tree") or [] if isinstance(e, dict) and e.get("type") == "blob" and skillscan.is_knowledge(e.get("path") or "")
                           and isinstance(e.get("size"), int) and e["size"] <= skillscan.MAX_BYTES][:skillscan.MAX_FILES]
                files, whole = {}, True
                for entry in entries:
                    path, blob = entry["path"], entry.get("sha") or ""
                    old = known.get(path)
                    if isinstance(old, dict) and old.get("blob") == blob:
                        files[path] = old
                        continue
                    if reads >= skillscan.MAX_READS:
                        whole = False
                        continue
                    reads += 1
                    text = self.attempt(f"{name}: {path}", lambda name=name, path=path, sha=sha: _raw_file(self.gh, self.org, name, path, sha), None)
                    if text is None:
                        whole = False
                        continue
                    files[path] = {"blob": blob, "marks": skillscan.marks(text)}
                sha = sha if whole else before.get("head", "")
            if files or sha:
                cache[name] = {"head": sha, "files": files}
            out += [{"repo": name, "path": path, "marks": item.get("marks") or []} for path, item in sorted(files.items()) if isinstance(item, dict)]
        return out, cache

    # -- schedules that stopped without saying so
    def schedule_health(self) -> dict:
        """What `check_silent_schedules` reads: each enabled schedule's runs
        of schedule.yml (newest first, the last RUN_DAYS days) and its
        digests, and the control repository's scheduled workflows with their
        state and newest run."""
        from agentlib import markers, schedules

        if not self.schedules_dir or not self.control_repo:
            return {}
        try:
            jobs = [job for job in schedules.load_all(self.schedules_dir) if job.enabled]
        except (schedules.ScheduleError, OSError) as error:
            self.problems.append(f"schedules: {error}")
            return {}
        control = self.control_repo
        since = _since(self.now, RUN_DAYS * 24)
        runs = self.attempt(f"{control}: schedule runs", lambda: self.gh.paginate(
            f"repos/{self.org}/{control}/actions/workflows/schedule.yml/runs", {"created": f">={since}"}, key="workflow_runs", max_pages=MAX_SCHEDULE_RUN_PAGES), None)
        if runs is None:
            return {}
        runs_from = since
        if len(runs) >= MAX_SCHEDULE_RUN_PAGES * 100:
            runs_from = min((r.get("created_at") or since) for r in runs)
        by_id: dict = {}
        for run in runs:
            named = markers.parse_run_name(run.get("display_title") or run.get("name") or "") or {}
            if named.get("kind") == "schedule":
                by_id.setdefault(named["id"], []).append(
                    {"id": run.get("id"), "created_at": run.get("created_at"), "updated_at": run.get("updated_at"), "status": run.get("status"),
                     "conclusion": run.get("conclusion"), "url": run.get("html_url")})
        seen = {}
        out = []
        for job in jobs:
            seen[job.id] = self.schedules_seen.get(job.id) or doctor.iso(self.now)
            interval = schedules.interval_hours(job)
            span = max(2.0, 2 * max(interval, 24.0 if job.kind == "doctor" else interval)) + 24
            digests_from = _since(self.now, span)
            issues = self.attempt(f"{control}: digests of {job.id}", lambda job=job, digests_from=digests_from: self.gh.paginate(
                f"repos/{self.org}/{control}/issues", {"labels": f"schedule:{job.id}", "state": "all", "since": digests_from}, max_pages=3), None)
            if issues is None:
                continue
            # A run of a `skip_unchanged` job that found nothing new files no
            # digest; the newest digest names it ("checked, nothing new").
            checked = sorted({quiet.read_checked(i.get("body") or "")[0] for i in issues if isinstance(i, dict) and quiet.read_checked(i.get("body") or "")})
            digests = sorted(({"number": i.get("number"), "created_at": i.get("created_at"), "title": i.get("title"), "url": i.get("html_url")}
                              for i in issues if isinstance(i, dict) and "pull_request" not in i and (i.get("user") or {}).get("login") == "github-actions[bot]"
                              and (i.get("created_at") or "") >= digests_from), key=lambda d: d["created_at"] or "", reverse=True)[:20]
            out.append({"id": job.id, "name": job.name, "kind": job.kind, "when": job.when, "hourly": job.hourly, "interval_hours": interval,
                        "first_seen": seen[job.id], "runs": sorted(by_id.get(job.id, []), key=lambda r: r["created_at"] or "", reverse=True)[:60],
                        "digests": digests, "digests_from": digests_from, "checked_runs": checked[-20:],
                        "quiet_hours": job.quiet_hours if getattr(job, "skip_unchanged", False) else None})
        self.schedules_seen = seen
        return {"runs_from": runs_from, "schedules": out, "workflows": self.scheduled_workflows()}

    def scheduled_workflows(self) -> list:
        """The control repository's workflows that run on a cron (read from
        this checkout's files), with GitHub's state for each and its newest
        run."""
        root = os.path.join(os.path.dirname(os.path.abspath(self.schedules_dir)), ".github", "workflows")
        crons = {}
        for name in sorted(os.listdir(root)) if os.path.isdir(root) else []:
            if name.endswith((".yml", ".yaml")):
                with open(os.path.join(root, name), encoding="utf-8") as handle:
                    found = cron_minutes(handle.read())
                if found:
                    crons[f".github/workflows/{name}"] = found
        if not crons:
            return []
        listed = self.attempt(f"{self.control_repo}: workflows", lambda: self.gh.paginate(
            f"repos/{self.org}/{self.control_repo}/actions/workflows", key="workflows", max_pages=1), None) or []
        out = []
        for flow in listed:
            path = flow.get("path") if isinstance(flow, dict) else None
            if path not in crons:
                continue
            item = {"id": flow.get("id"), "path": path, "name": flow.get("name"), "state": flow.get("state"), "interval_minutes": crons[path]}
            if flow.get("state") == "active":
                newest = self.attempt(f"{self.control_repo}: runs of {path}", lambda flow=flow: self.gh.paginate(
                    f"repos/{self.org}/{self.control_repo}/actions/workflows/{flow['id']}/runs", {"per_page": 1}, key="workflow_runs", max_pages=1), []) or []
                if newest:
                    item.update({"last_run_at": newest[0].get("created_at"), "last_run_url": newest[0].get("html_url")})
            out.append(item)
        return out

    def cards_unowned(self) -> dict:
        """What `check_cards_waiting_on_nobody` reads (the related change): the cards of
        the tick's status feed (the Status issue) that wait on nobody, their
        `held` as the feed has it or as agentlib/held.py classes its kind and
        reason, each with when the doctor first saw it so (its state's
        `cards_seen`, kept while it stays so). {} without a control repository."""
        from agentlib import held
        if not self.control_repo:
            return {}
        status, unread = self.status_feed()
        if unread:
            return {"items": [], "unread": unread}
        if status is None:
            return {}                    # no feed yet: nothing waits on anyone
        seen, items = {}, []
        for name in ("needs_person", "waiting"):
            for entry in status.get(name) or []:
                if not isinstance(entry, dict) or not entry.get("lane") or not isinstance(entry.get("issue"), int) or not entry.get("repo"):
                    continue
                said = entry.get("held") if isinstance(entry.get("held"), dict) else held.for_entry(name, entry)
                if not said or said.get("who") != "nobody":
                    continue
                card = f"{entry['repo']}#{entry['issue']}"
                seen[card] = self.cards_seen.get(card) or doctor.iso(self.now)
                items.append({"repo": str(entry["repo"])[:100], "issue": entry["issue"], "title": str(entry.get("title") or "")[:200],
                              "url": str(entry.get("url") or "")[:300], "class": said.get("class"), "words": said.get("words"), "first_seen": seen[card]})
        self.cards_seen = seen
        return {"items": items, "unread": "", "generated_at": status.get("generated_at")}

    def status_feed(self) -> tuple:
        """(the tick's status feed from the Status issue, or None when there is
        none yet; why it could not be read, or ''), read once a run."""
        from agentlib import feed as feed_mod, feedtext
        if hasattr(self, "_status_feed"):
            return self._status_feed
        issues = self.attempt(f"{self.control_repo}: the Status issue", lambda: self.gh.paginate(
            f"repos/{self.org}/{self.control_repo}/issues", {"labels": "agent-state", "state": "all", "per_page": 100}, max_pages=3), None)
        issue = next((i for i in issues or [] if isinstance(i, dict) and i.get("title") == feed_mod.STATUS_TITLE
                      and (i.get("user") or {}).get("login") == ACTIONS_BOT), None)
        if issues is None:
            self._status_feed = (None, "the Status issue could not be read")
        elif not issue:
            self._status_feed = (None, "")
        else:
            try:
                self._status_feed = (feedtext.parse_body(issue.get("body") or ""), "")
            except feedtext.FeedError as error:
                self._status_feed = (None, f"the Status issue holds no feed: {error}")
        return self._status_feed

    def flow(self) -> dict | None:
        """The status feed's "worked on -> fully done" (the related change), for the
        report (agentlib/doctor.py `flow_lines`): None without a control
        repository or a feed that carries it."""
        if not self.control_repo:
            return None
        status, _unread = self.status_feed()
        found = (status or {}).get("flow")
        return dict(found, generated_at=status.get("generated_at")) if isinstance(found, dict) else None

    def tick_runs(self) -> dict:
        """What `check_tick_gaps` reads: the control repository's runs of
        tick.yml and heartbeat.yml created in the last day, each its start,
        event and who started it (login and kind only). A list that cannot
        be read leaves the whole check out."""
        if not self.control_repo:
            return {}
        since = _since(self.now, doctor.TICK_GAP_HOURS)
        out: dict = {"from": since}
        for name in ("tick", "heartbeat"):
            runs = self.attempt(f"{self.control_repo}: {name} runs", lambda name=name: self.gh.paginate(
                f"repos/{self.org}/{self.control_repo}/actions/workflows/{name}.yml/runs", {"created": f">={since}"}, key="workflow_runs",
                max_pages=MAX_TICK_RUN_PAGES), None)
            if runs is None:
                return {}
            out[name] = [{"id": r.get("id"), "created_at": r.get("created_at"), "event": r.get("event"), "url": r.get("html_url"),
                          "by": (r.get("triggering_actor") or r.get("actor") or {}).get("login"),
                          "by_type": (r.get("triggering_actor") or r.get("actor") or {}).get("type")}
                         for r in runs if isinstance(r, dict)]
        return out

    # -- stacked pull requests, for stranded merges
    def stacked_pulls(self) -> list:
        out = []
        since = _since(self.now, STACK_DAYS * 24)
        for repo in self.repos:
            name, default = repo["name"], repo.get("default_branch") or "main"
            pulls = self.attempt(f"{name}: closed pull requests", lambda name=name: self.gh.closed_pulls(self.org, name), [])
            for pull in pulls:
                base = (pull.get("base") or {}).get("ref")
                if not pull.get("merged_at") or pull["merged_at"] < since or not base or base == default:
                    continue
                item = {"repo": name, "number": pull.get("number"), "title": pull.get("title"), "base": base, "head": (pull.get("head") or {}).get("ref"),
                        "merged_at": pull.get("merged_at"), "merge_commit_sha": pull.get("merge_commit_sha"), "url": pull.get("html_url"),
                        "default_branch": default, "base_pull": None, "base_open_pull": False, "content": {}}
                fronts = self.attempt(f"{name}: pull requests from {base}", lambda name=name, base=base: self.gh.paginate(
                    f"repos/{self.org}/{name}/pulls", {"head": f"{self.org}:{base}", "state": "all"}, max_pages=1), [])
                merged = sorted([f for f in fronts if f.get("merged_at") and (f.get("base") or {}).get("ref") == default], key=lambda f: f["merged_at"])
                item["base_open_pull"] = any(f.get("state") == "open" for f in fronts)
                if merged:
                    front = merged[0]
                    item["base_pull"] = {"number": front.get("number"), "merged_at": front.get("merged_at"), "url": front.get("html_url")}
                    if front["merged_at"] > pull["merged_at"]:
                        continue  # the base landed after this merge: its change went with it
                elif item["base_open_pull"]:
                    continue  # the base is still on its way
                item["content"] = self.content(name, default, pull.get("number"))
                out.append(item)
        return out

    def no_checks(self) -> list:
        """Open pull requests whose head commit has no workflow run, check run
        or status (agentlib/doctor.py `check_no_checks`), in repositories whose
        pull requests got a workflow run in the last 14 days: each with its
        minutes since the push (the head commit's committer time), whether it
        is from this repository, and whether auto-merge is on."""
        out = []
        since = _since(self.now, 14 * 24)
        for repo in self.repos:
            name = repo["name"]
            pulls = self.open_pulls(name)
            if not pulls:
                continue
            recent = self.attempt(f"{name}: pull request runs", lambda name=name: self.gh.get(
                f"repos/{self.org}/{name}/actions/runs", event="pull_request", created=f">={since[:10]}", per_page=1), {}) or {}
            if not (recent.get("total_count") or recent.get("workflow_runs")):
                continue  # this repository's pull requests get no checks: nothing is missing
            for pull in pulls[:30]:
                head = pull.get("head") or {}
                sha = str(head.get("sha") or "")
                if not re.fullmatch(r"[0-9a-f]{40}", sha):
                    continue
                runs = self.attempt(f"{name}#{pull.get('number')}: runs", lambda sha=sha, name=name: self.gh.runs_for_sha(self.org, name, sha), None)
                if runs is None or runs:
                    continue
                checks = self.attempt(f"{name}#{pull.get('number')}: checks", lambda sha=sha, name=name: self.gh.check_runs(self.org, name, sha), None)
                statuses = self.attempt(f"{name}#{pull.get('number')}: statuses", lambda sha=sha, name=name: self.gh.statuses(self.org, name, sha), None)
                if checks is None or statuses is None or checks or statuses:
                    continue
                commit = self.attempt(f"{name}#{pull.get('number')}: head commit", lambda sha=sha, name=name: self.gh.commit(self.org, name, sha), {}) or {}
                pushed = doctor.parse_time(((commit.get("commit") or {}).get("committer") or {}).get("date"))
                if pushed is None:
                    continue
                out.append({"repo": name, "number": pull.get("number"), "title": pull.get("title"), "url": pull.get("html_url"), "head_sha": sha,
                            "minutes": round(doctor.minutes(pushed, self.now), 1), "base": (pull.get("base") or {}).get("ref"),
                            "head_ref": head.get("ref"), "author": str((pull.get("user") or {}).get("login") or "")[:60],
                            "same_repo": ((head.get("repo") or {}).get("full_name") or "").lower() == f"{self.org}/{name}".lower(),
                            "auto_merge": bool(pull.get("auto_merge")), "draft": bool(pull.get("draft"))})
        return out

    def open_pulls(self, name: str) -> list:
        """A repository's open pull requests, read once a run."""
        cache = self.__dict__.setdefault("_open_pulls", {})
        if name not in cache:
            cache[name] = self.attempt(f"{name}: open pull requests", lambda: self.gh.open_pulls(self.org, name), []) or []
        return cache[name]

    def behind_by(self, name: str, base: str, sha: str) -> int | None:
        """How many commits `base` has that the pull request's head lacks."""
        found = self.attempt(f"{name}: compare {base} with {sha[:12]}", lambda: self.gh.get(
            f"repos/{self.org}/{name}/compare/{urllib.parse.quote(base, safe='')}...{sha}", per_page=1), None)
        value = (found or {}).get("behind_by") if isinstance(found, dict) else None
        return value if isinstance(value, int) and value >= 0 else None

    def stalled_pulls(self) -> list:
        """For the `stalled_pulls` check: open pull requests GitHub says
        conflict with their base (`mergeable: false`), each with how far it
        is behind its base, whose head it is (an agent branch of the same
        repository is a ghost's) and whether it is labelled stuck. The ones
        with no checks for their head come from `no_checks`, with their
        behind count added here. At most MAX_STALL_READS pull requests'
        records a run, the oldest update first so none is never read."""
        from agentlib import markers
        out, reads = [], 0
        for repo in self.repos:
            name = repo["name"]
            for pull in sorted(self.open_pulls(name), key=lambda p: str(p.get("updated_at") or "")):
                if reads >= MAX_STALL_READS:
                    self.problems.append(f"stalled pull requests: the first {MAX_STALL_READS} open pull requests were read, by oldest update")
                    return out
                number = pull.get("number")
                if not isinstance(number, int):
                    continue
                reads += 1
                full = self.attempt(f"{name}#{number}: pull request", lambda number=number, name=name: self.gh.pull(self.org, name, number), None)
                if not isinstance(full, dict) or full.get("mergeable") is not False:
                    continue
                head, base = full.get("head") or {}, full.get("base") or {}
                sha = str(head.get("sha") or "")
                if not re.fullmatch(r"[0-9a-f]{40}", sha):
                    continue
                same = ((head.get("repo") or {}).get("full_name") or "").lower() == f"{self.org}/{name}".lower()
                out.append({"repo": name, "number": number, "title": str(full.get("title") or "")[:200], "url": full.get("html_url"), "head_sha": sha,
                            "base": base.get("ref"), "behind_by": self.behind_by(name, str(base.get("ref") or ""), sha),
                            "ghost": bool(same and markers.issue_from_branch(str(head.get("ref") or "")) is not None),
                            "author": str((full.get("user") or {}).get("login") or "")[:60],
                            "stuck": any((label.get("name") or "") == self.stuck_label for label in full.get("labels") or []),
                            "draft": bool(full.get("draft")), "updated_at": full.get("updated_at")})
        return out

    def content(self, repo: str, default: str, number: int) -> dict:
        """How many of a pull request's added lines the default branch has."""
        files = self.attempt(f"{repo}: files of #{number}", lambda: self.gh.pull_files(self.org, repo, number, max_pages=2), [])
        checked = found = used = 0
        missing = []
        for item in files:
            if used >= MAX_CONTENT_FILES or checked >= MAX_CONTENT_LINES:
                break
            patch = item.get("patch") or ""
            added = [line[1:].strip() for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++")]
            added = [line for line in added if len(line) >= 8 and re.search(r"[A-Za-z0-9]{3}", line)]
            if not added:
                continue
            used += 1
            text = "" if item.get("status") == "removed" else (self.attempt(f"{repo}: {item.get('filename')} on {default}",
                                                                           lambda item=item: _raw_file(self.gh, self.org, repo, item["filename"], default), "") or "")
            present = {line.strip() for line in text.splitlines()}
            sample = added[: max(1, MAX_CONTENT_LINES - checked)]
            hits = sum(1 for line in sample if line in present)
            checked += len(sample)
            found += hits
            if hits < len(sample) * doctor.STRANDED_FOUND_SHARE:
                missing.append(item.get("filename"))
        return {"checked": checked, "found": found, "files": used, "missing_files": missing[:20]}

    # -- the lab repository: lanes and pins
    def lanes(self) -> tuple[list, str | None]:
        if not self.lab_repo:
            return [], None
        text = self.attempt(f"{self.lab_repo}: {LANES_FILE}", lambda: _raw_file(self.gh, self.org, self.lab_repo, LANES_FILE), None)
        if not text:
            return [], None
        commits = self.attempt(f"{self.lab_repo}: history of {LANES_FILE}", lambda: self.gh.request(
            "GET", f"repos/{self.org}/{self.lab_repo}/commits", {"path": LANES_FILE, "per_page": 1}), []) or []
        changed = ((commits[0].get("commit") or {}).get("committer") or {}).get("date") if commits else None
        return doctor.parse_lanes(text, LANES_FILE) + self.business_lanes(), changed

    def business_lanes(self) -> list:
        """The business pools (`helm/business/businesses/*.yaml` of the lab
        repository, agentlib/doctor.py `parse_business_lanes`), each with
        when its own file last changed. A business the schedule's
        `lab_ignore` names is left out, as the lab's queries leave it out."""
        listing = self.attempt(f"{self.lab_repo}: {doctor.BUSINESS_DIR}", lambda: self.gh.get(f"repos/{self.org}/{self.lab_repo}/contents/{doctor.BUSINESS_DIR}"), None)
        if not isinstance(listing, list):
            return []
        out = []
        for entry in sorted(listing, key=lambda e: str(e.get("name") or "")):
            name = str(entry.get("name") or "")
            if entry.get("type") != "file" or not name.endswith(".yaml") or any(fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(name[:-5], pattern) for pattern in self.lab_ignore):
                continue
            path = f"{doctor.BUSINESS_DIR}/{name}"
            text = self.attempt(f"{self.lab_repo}: {path}", lambda path=path: _raw_file(self.gh, self.org, self.lab_repo, path), None)
            if not text:
                continue
            lanes = [lane for lane in doctor.parse_business_lanes(text, path)
                     if not any(fnmatch.fnmatch(lane["namespace"], pattern) for pattern in self.lab_ignore)]
            if not lanes:
                continue
            commits = self.attempt(f"{self.lab_repo}: history of {path}", lambda path=path: self.gh.request(
                "GET", f"repos/{self.org}/{self.lab_repo}/commits", {"path": path, "per_page": 1}), []) or []
            changed = ((commits[0].get("commit") or {}).get("committer") or {}).get("date") if commits else None
            out += [{**lane, "changed_at": changed} for lane in lanes]
        return out

    def pins(self) -> list:
        if not self.lab_repo:
            return []
        repo = next((r for r in self.repos if r["name"] == self.lab_repo), None)
        ref = (repo or {}).get("default_branch") or "master"
        tree = self.attempt(f"{self.lab_repo}: tree", lambda: self.gh.get(f"repos/{self.org}/{self.lab_repo}/git/trees/{ref}", recursive=1), {}) or {}
        paths = [t.get("path") for t in tree.get("tree") or [] if re.fullmatch(r"helm/[A-Za-z0-9_.-]+/values[A-Za-z0-9_.-]*\.ya?ml", t.get("path") or "")]
        templates_of = {}
        for entry in tree.get("tree") or []:
            found = re.fullmatch(r"(helm/[A-Za-z0-9_.-]+)/templates/[A-Za-z0-9_./-]+\.(?:ya?ml|tpl)", entry.get("path") or "")
            if found:
                templates_of.setdefault(found.group(1), []).append(entry["path"])
        pins, values_text = [], {}
        for path in sorted(paths):
            text = self.attempt(f"{self.lab_repo}: {path}", lambda path=path: _raw_file(self.gh, self.org, self.lab_repo, path, ref), "") or ""
            values_text[path] = text
            pins += doctor.parse_pins(text, path, self.org)
        chart_templates: dict = {}

        def templates(chart: str) -> dict:
            if chart not in chart_templates:
                chart_templates[chart] = {t: self.attempt(f"{self.lab_repo}: {t}", lambda t=t: _raw_file(self.gh, self.org, self.lab_repo, t, ref), "") or ""
                                          for t in sorted(templates_of.get(chart, []))[:MAX_TEMPLATES]}
            return chart_templates[chart]
        known = {r["name"] for r in self.repos} | ({self.control_repo} if self.control_repo else set())
        out = []
        for pin in pins[:MAX_PINS]:
            source = self.source(pin, known)
            if not source:
                continue
            pin.update(source_repo=source["repo"], latest=self.latest_build(source, pin))
            latest = pin["latest"] or {}
            if latest.get("sha") and not latest["sha"].startswith(pin["sha"]):
                compare = self.attempt(f"{source['repo']}: compare {pin['sha'][:12]}...{latest['sha'][:12]}", lambda source=source, pin=pin, latest=latest: self.gh.get(
                    f"repos/{self.org}/{source['repo']}/compare/{pin['sha']}...{latest['sha']}"), {}) or {}
                pin["commits_behind"] = compare.get("ahead_by") if compare.get("status") in ("ahead", "diverged") else (0 if compare.get("status") in ("behind", "identical") else None)
                # Pin safety: where the new image can run, and where the chart
                # may schedule it (agentlib/doctor.py pin_safety).
                pin["platforms"] = self.platforms(source, pin["image"], latest)
                chart = os.path.dirname(pin["file"])
                pin["scheduling"] = doctor.scheduling_hints(values_text.get(pin["file"], ""), templates(chart), pin["line"])
            out.append(pin)
        return out

    def source(self, pin: dict, known: set) -> dict | None:
        """Which repository and workflow build an image: remembered from an
        earlier run (the state), else the commit's repository by search and
        the workflow file there that names the image."""
        cached = self.pin_sources.get(pin["image"])
        if isinstance(cached, dict) and cached.get("repo") in known and isinstance(cached.get("workflow"), int) and len(pin["sha"]) == 40:
            return cached
        found = self.attempt(f"search for commit {pin['sha'][:12]}", lambda: self.gh.get("search/commits", q=f"hash:{pin['sha']} org:{self.org}"), {}) or {}
        items = [item for item in found.get("items") or [] if (item.get("repository") or {}).get("name") in known
                 and str(item.get("sha") or "").startswith(pin["sha"])]
        if not items:
            return None
        repo = items[0]["repository"]["name"]
        pin["sha"] = items[0]["sha"]  # a `git describe` tag names a short one
        workflows = self.attempt(f"{repo}: workflows", lambda: self.gh.get(f"repos/{self.org}/{repo}/actions/workflows", per_page=100), {}) or {}
        for workflow in workflows.get("workflows") or []:
            text = self.attempt(f"{repo}: {workflow.get('path')}", lambda workflow=workflow: _raw_file(self.gh, self.org, repo, workflow["path"]), "") or ""
            if "ghcr.io" in text and re.search(rf"/{re.escape(pin['image'])}\b", text):
                source = {"repo": repo, "workflow": int(workflow["id"]), "name": workflow.get("name"), "path": workflow.get("path")}
                self.pin_sources[pin["image"]] = source
                return source
        return None

    def platforms(self, source: dict, image: str, latest: dict) -> list | None:
        """The platforms a build pushes the image for: its workflow's
        `platforms:` (buildx); else, for a plain build that pushed one
        manifest, the publishing runner's architecture; else None."""
        path = source.get("path")
        if not path:
            found = self.attempt(f"{source['repo']}: workflow {source['workflow']}", lambda: self.gh.get(
                f"repos/{self.org}/{source['repo']}/actions/workflows/{source['workflow']}"), {}) or {}
            path = found.get("path")
        text = self.attempt(f"{source['repo']}: {path}", lambda: _raw_file(self.gh, self.org, source["repo"], path), "") if path else ""
        named = doctor.parse_platforms(text or "", image)
        if named:
            return named
        if latest.get("manifest_list") or latest.get("job_labels") is None:
            return None
        labels = " ".join(latest.get("job_labels") or []).lower()
        return ["linux/arm64"] if "arm" in labels or "aarch64" in labels else ["linux/amd64"]

    def latest_build(self, source: dict, pin: dict) -> dict | None:
        """The newest green push build on the default branch whose log names
        the digest it pushed for this image; with `newer_since`, when the
        oldest green build after the pinned commit finished."""
        repo, image = source["repo"], pin["image"]
        default = next((r.get("default_branch") for r in self.repos if r["name"] == repo), None) or "main"
        runs = self.attempt(f"{repo}: runs of {source.get('name')}", lambda: self.gh.get(
            f"repos/{self.org}/{repo}/actions/workflows/{source['workflow']}/runs", branch=default, status="success", event="push", per_page=20), {}) or {}
        listed = runs.get("workflow_runs") or []
        pinned = self.attempt(f"{repo}: commit {pin['sha'][:12]}", lambda: self.gh.commit(self.org, repo, pin["sha"]), {}) or {}
        pinned_at = ((pinned.get("commit") or {}).get("committer") or {}).get("date") or ""
        newer = [r for r in listed if not (r.get("head_sha") or "").startswith(pin["sha"]) and pinned_at and (r.get("created_at") or "") > pinned_at]
        found = None
        for run in listed[:3]:
            jobs = self.attempt(f"{repo}: jobs of run {run.get('id')}", lambda run=run: self.gh.paginate(
                f"repos/{self.org}/{repo}/actions/runs/{run['id']}/jobs", key="jobs", max_pages=1), []) or []
            for job in jobs:
                if job.get("conclusion") != "success":
                    continue
                log = self.attempt(f"{repo}: log of job {job.get('id')}", lambda job=job: self.gh.job_log_tail(self.org, repo, job["id"], PUBLISH_LOG_TAIL), "") or ""
                digest = doctor.extract_digest(log, self.org, image, run.get("head_sha") or "")
                if digest:
                    found = {"sha": run.get("head_sha"), "run_id": run.get("id"), "url": run.get("html_url"), "completed_at": run.get("updated_at"),
                             "workflow": run.get("name"), "digest": digest, "job_labels": list(job.get("labels") or []),
                             "manifest_list": "manifest list" in log}
                    break
            if found:
                break
        if found is None and listed:
            run = listed[0]
            found = {"sha": run.get("head_sha"), "run_id": run.get("id"), "url": run.get("html_url"), "completed_at": run.get("updated_at"),
                     "workflow": run.get("name"), "digest": ""}
        if found is not None and newer:
            pin["newer_since"] = min(r.get("updated_at") or "" for r in newer) or None
        return found

    # -- releases and tags
    def tags_and_releases(self) -> tuple[list, list]:
        tag_runs, releases = [], []
        since = _since(self.now, TAG_DAYS * 24)
        for repo in self.repos:
            name = repo["name"]
            listed = self.attempt(f"{name}: releases", lambda name=name: self.gh.get(f"repos/{self.org}/{name}/releases", per_page=20), []) or []
            if not listed:
                continue
            runs = self.attempt(f"{name}: tag runs", lambda name=name: self.gh.paginate(
                f"repos/{self.org}/{name}/actions/runs", {"event": "push", "created": f">={since}"}, key="workflow_runs", max_pages=2), []) or []
            tags = {r.get("tag_name") for r in listed}
            by_key: dict = {}
            for run in runs:
                if run.get("head_branch") not in tags or run.get("status") != "completed":
                    continue
                by_key.setdefault((run["head_branch"], run.get("workflow_id")), []).append(run)
            green = {}
            for (tag, _workflow), items in by_key.items():
                items.sort(key=lambda r: (r.get("created_at") or "", r.get("run_attempt") or 0))
                last = items[-1]
                green[tag] = green.get(tag, True) and last.get("conclusion") == "success"
                if last.get("conclusion") != "success":
                    tag_runs.append({"repo": name, "tag": tag, "workflow": last.get("name"), "run_id": last.get("id"), "attempt": last.get("run_attempt"),
                                     "conclusion": last.get("conclusion"), "url": last.get("html_url"), "created_at": last.get("created_at"),
                                     "later_success": any(r.get("conclusion") == "success" for r in items[:-1] if (r.get("created_at") or "") > (last.get("created_at") or ""))})
            releases.append({"repo": name, "list": [
                {"tag": r.get("tag_name"), "prerelease": bool(r.get("prerelease")), "published_at": r.get("published_at"), "green": green.get(r.get("tag_name"), False)}
                for r in listed if not r.get("draft")]})
        return tag_runs, releases

    def mirrors(self, schedules_dir: str = "") -> list[dict]:
        """For each of this business's schedules with `mirrors`: the
        section it restates, as its source says it now (agentlib/doctor.py
        check_mirrors). A source that cannot be read is a problem line."""
        from agentlib import schedules

        directory = schedules_dir or self.schedules_dir
        if not directory:
            return []
        try:
            jobs = schedules.load_all(directory)
        except (schedules.ScheduleError, OSError) as error:
            self.problems.append(f"schedules: {error}")
            return []
        out = []
        for job in jobs:
            if not job.mirrors:
                continue
            spec, _, heading = job.mirrors.partition("#")
            repo, _, path = spec.partition(":")
            text = self.attempt(f"{repo}: {path}", lambda repo=repo, path=path: _raw_file(self.gh, self.org, repo, path), None)
            section = schedules.markdown_section(text, heading) if text is not None else None
            out.append({"schedule": job.id, "source": job.mirrors, "expected": job.mirrors_sha256,
                        "actual": schedules.section_sha256(section) if section is not None else None,
                        "url": f"https://github.com/{self.org}/{repo}/blob/HEAD/{path}", "found": section is not None})
        return out

    def media(self) -> list:
        """Each repository's media manifest, assessed at its default branch
        (agentlib/media.py); the repositories without one are left out."""
        out = []
        for repo in self.repos:
            result = self.attempt(f"{repo['name']}: media", lambda repo=repo: media.fetch_repo(self.gh, self.org, repo), None)
            if result and result.get("manifest") is not False:
                out.append(result)
        return out

    def collect(self) -> dict:
        if self.checks and set(self.checks) <= set(doctor.OPT_IN):
            return self.collect_opt_in()
        data = self.collect_all()
        if self.checks:
            data["checks"] = self.checks
        if self.media_read:
            data["media"] = self.media()
            data["could_not_fetch"] = self.problems[:60]
        data["lab_read"] = self.lab_read
        return data

    def sandbox_lines(self) -> list:
        """For the `sandbox` check: the Runs ledger's `agent-sandbox` lines of
        the last 7 days (a run killed for memory, or one that used 80% or more
        of its sandbox), this month's and the last."""
        from agentlib import markers
        control, since = self.control_repo, self.now - timedelta(days=7)
        if not control:
            return []
        issues = self.attempt(f"{control}: ledger issues", lambda: self.gh.paginate(
            f"repos/{self.org}/{control}/issues", {"labels": "agent-state", "state": "all", "per_page": 100}, max_pages=3), []) or []
        months = {self.now.strftime("%Y-%m"), (self.now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")}
        comments = []
        for issue in issues:
            if str(issue.get("title") or "") in {f"Runs {month}" for month in months}:
                comments += self.attempt(f"{control}: {issue.get('title')}", lambda issue=issue: self.gh.comments(self.org, control, issue["number"]), []) or []
        return [{**line, "at": doctor.iso(line["at"])} for line in markers.sandbox_entries(comments, ACTIONS_BOT) if line["at"] and line["at"] >= since]

    def broker_restarts(self) -> dict:
        """For the `broker_restarts` check (the related change): the Runs ledger's start
        lines and restart refund lines (`restart=`, `cause=`) of the last 7
        days, this month's and the last: {"starts": n, "refunds": [{"restart",
        "cause", "day"}]}."""
        from agentlib import markers
        control, since = self.control_repo, self.now - timedelta(days=7)
        if not control:
            return {}
        issues = self.attempt(f"{control}: ledger issues", lambda: self.gh.paginate(
            f"repos/{self.org}/{control}/issues", {"labels": "agent-state", "state": "all", "per_page": 100}, max_pages=3), []) or []
        months = {self.now.strftime("%Y-%m"), (self.now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")}
        comments = []
        for issue in issues:
            if str(issue.get("title") or "") in {f"Runs {month}" for month in months}:
                comments += self.attempt(f"{control}: {issue.get('title')}", lambda issue=issue: self.gh.comments(self.org, control, issue["number"]), []) or []
        entries = [e for e in markers.run_entries(comments, ACTIONS_BOT) if e["at"] and e["at"] >= since]
        refunds = []
        for e in entries:
            if e["kind"] == "refund" and e.get("restart"):
                started = markers.parse_epoch(e["restart"])
                refunds.append({"restart": e["restart"], "cause": e.get("cause") or "unknown",
                                "day": doctor.iso(started)[:10] if started else doctor.iso(e["at"])[:10]})
        return {"starts": len([e for e in entries if e["kind"] == "start"]), "refunds": refunds}

    def watch_ticks(self) -> list:
        """For the `watchdog` check (agentlib/watchdog.py): the watch numbers
        of the full ticks of the last WATCH_HOURS, newest first, from this
        month's `Plan cost` ledger (its comments since then)."""
        from agentlib import plancost
        control = self.control_repo
        if not control:
            return []
        since = self.now - timedelta(hours=WATCH_HOURS)
        issues = self.attempt(f"{control}: ledger issues", lambda: self.gh.paginate(
            f"repos/{self.org}/{control}/issues", {"labels": "agent-state", "state": "all", "per_page": 100}, max_pages=3), []) or []
        title = f"{plancost.PLAN_COST_TITLE} {self.now.strftime('%Y-%m')}"
        comments = []
        for issue in issues:
            if str(issue.get("title") or "") == title:
                comments += self.attempt(f"{control}: {title}", lambda issue=issue: self.gh.comments(
                    self.org, control, issue["number"], since=since.strftime("%Y-%m-%dT%H:%M:%SZ")), []) or []
        lines = [e for e in plancost.entries(comments, ACTIONS_BOT) if e.get("watch") and e["at"] and e["at"] >= since]
        return [e["watch"] for e in sorted(lines, key=lambda e: e["at"], reverse=True)]

    def decision_records(self) -> dict:
        """For the `decision_records` check (agentlib/decisions.py; the related change):
        what the linter finds in the control repository's records (this
        checkout, the default branch it runs on), and the records in force
        whose cited code changed after they were written, by the day GitHub
        gives for each cited path's last commit (at most MAX_CITED_PATHS)."""
        from agentlib import config as config_mod, decisions
        root = config_mod.repo_root()
        folder = os.path.join(root, decisions.FOLDER)
        try:
            names = sorted(n for n in os.listdir(folder) if n.endswith(".md"))
        except OSError:
            return {}
        files = {}
        for name in names[:decisions.MAX_RECORDS]:
            try:
                with open(os.path.join(folder, name), encoding="utf-8") as handle:
                    files[name] = handle.read()
            except (OSError, UnicodeDecodeError):
                continue
        found = decisions.read_files({n: t for n, t in files.items() if n != "README.md"})
        problems = decisions.lint(found, files, root=root, repo=self.control_repo)
        days: dict = {}

        def changed_on(path: str):
            if path not in days:
                if len(days) >= MAX_CITED_PATHS:
                    return None
                commits = self.attempt(f"{self.control_repo}: last change of {path}", lambda: self.gh.request(
                    "GET", f"repos/{self.org}/{self.control_repo}/commits", {"path": path, "per_page": 1}), []) or []
                stamp = ((((commits[0] if isinstance(commits, list) and commits else {}).get("commit") or {}).get("committer") or {}).get("date") or "")
                days[path] = stamp[:10] if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T.*", stamp) else None
            return days[path]

        # The records in force, title and the start of each, for the lab model's read of which contradict each other (agentlib/labreads.py).
        texts = [{"id": r["id"], "title": r["title"], "body": r["body"][:600]} for r in decisions.in_force(found)[:40]]
        return {"problems": problems[:40], "stale": decisions.stale(found, changed_on)[:40], "records": len(found), "texts": texts}

    def review_rules(self) -> dict:
        """For the `review_rules` check (agentlib/reviewrules.py): each
        learned rule's record over findingrecord.DAYS of the Reviews ledger
        (this month's and the one before), from the rules in this checkout,
        and the proposals: promote, retire, a new candidate. Headings and
        counts only, never a finding's body."""
        from agentlib import findingrecord, markers, reviewrules
        control = self.control_repo
        if not control:
            return {}
        try:
            rules = reviewrules.load()
        except (reviewrules.RulesError, OSError) as error:
            self.problems.append(f"review-rules.yml: {error}")
            return {}
        since = self.now - timedelta(days=findingrecord.DAYS)
        issues = self.attempt(f"{control}: ledger issues", lambda: self.gh.paginate(
            f"repos/{self.org}/{control}/issues", {"labels": "agent-state", "state": "all", "per_page": 100}, max_pages=3), []) or []
        months = {self.now.strftime("%Y-%m"), (self.now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")}
        entries = []
        for issue in issues:
            if str(issue.get("title") or "") not in {f"Reviews {month}" for month in months}:
                continue
            comments = self.attempt(f"{control}: {issue.get('title')}", lambda issue=issue: self.gh.comments(
                self.org, control, issue["number"], since=since.strftime("%Y-%m-%dT%H:%M:%SZ")), []) or []
            entries += markers.ledger_entries(comments, ACTIONS_BOT)
        found = reviewrules.report(rules, findingrecord.record(entries, self.now))
        return {"rules": [dict(r, rule=next((x["rule"] for x in rules if x["id"] == r["id"]), "")) for r in found["rules"] if r["proposal"]],
                "new": found["new"], "day": self.now.strftime("%Y-%m-%d")}

    def friction(self) -> dict:
        """For the `friction` check (agentlib/friction.py): the Reviews
        ledger's verdicts that found something and the Unstick ledger's
        lines of the last FRICTION_HOURS, this month's and the one before:
        headings and classes only, never a finding's body."""
        from agentlib import friction, markers, unstick
        control = self.control_repo
        if not control:
            return {}
        since = self.now - timedelta(hours=friction.FRICTION_HOURS)
        issues = self.attempt(f"{control}: ledger issues", lambda: self.gh.paginate(
            f"repos/{self.org}/{control}/issues", {"labels": "agent-state", "state": "all", "per_page": 100}, max_pages=3), []) or []
        months = {self.now.strftime("%Y-%m"), (self.now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")}
        reviews, stops = [], []
        for issue in issues:
            title = str(issue.get("title") or "")
            if title not in {f"{name} {month}" for name in ("Reviews", unstick.TITLE) for month in months}:
                continue
            comments = self.attempt(f"{control}: {title}", lambda issue=issue: self.gh.comments(
                self.org, control, issue["number"], since=since.strftime("%Y-%m-%dT%H:%M:%SZ")), []) or []
            if title.startswith("Reviews"):
                reviews += friction.reviews_of([e for e in markers.ledger_entries(comments, ACTIONS_BOT) if e.at and e.at >= since])
            else:
                stops += friction.stops_of([line for line in unstick.lines(comments, ACTIONS_BOT) if line["at"] >= since])
        return {"reviews": [dict(r, at=doctor.iso(r["at"])) for r in reviews], "stops": [dict(s, at=doctor.iso(s["at"])) for s in stops]}

    def same_family(self) -> dict:
        """For the `same_family` check: every pull request merged in the last
        SAME_FAMILY_DAYS days from a work item the control repository's run
        ledger names a writer for, with that writer's family and the passing
        verdicts the Reviews ledger holds for its merged commit (engine and,
        when the line names it, the gate's model). Both ledgers: this month's
        and the one before."""
        from agentlib import markers
        control, since = self.control_repo, self.now - timedelta(days=SAME_FAMILY_DAYS)
        if not control:
            return {"merged": [], "unread": "no control repository"}
        issues = self.attempt(f"{control}: ledger issues", lambda: self.gh.paginate(
            f"repos/{self.org}/{control}/issues", {"labels": "agent-state", "state": "all", "per_page": 100}, max_pages=3), []) or []
        months = {self.now.strftime("%Y-%m"), (self.now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")}

        def ledger(base: str) -> list:
            if runtime.STORE_LEDGERS is not None:
                # Store-first, from this run's own `ledgers` job's file (the related change, slice 4).
                from agentlib import config as config_mod
                return self.attempt(f"{control}: {base}", lambda: runtime.ledger_comments(self.gh, config_mod.load(need_timezone=False), base, self.now), []) or []
            out = []
            for issue in issues:
                if str(issue.get("title") or "") in {f"{base} {month}" for month in months}:
                    out += self.attempt(f"{control}: {issue.get('title')}", lambda issue=issue: self.gh.comments(self.org, control, issue["number"]), []) or []
            return out

        runs = markers.run_entries(ledger("Runs"), ACTIONS_BOT)
        reviews = markers.ledger_entries(ledger("Reviews"), ACTIONS_BOT)
        writers = {}
        for line in runs:
            if line["kind"] in ("start", "handover", "round") and line["at"] and line["at"] >= since:
                writers[(line["repo"], line["issue"])] = line.get("family", "claude")
        merged = []
        for (repo, issue), family in sorted(writers.items())[:SAME_FAMILY_ITEMS]:
            pulls = self.attempt(f"{repo}: pull requests of issue {issue}", lambda repo=repo, issue=issue: self.gh.pulls_for_branch(
                self.org, repo, markers.branch_for(issue), state="closed"), []) or []
            for pull in pulls:
                if not pull.get("merged_at") or pull["merged_at"] < doctor.iso(since):
                    continue
                sha = ((pull.get("head") or {}).get("sha")) or ""
                passing = [{"engine": e.engine, "model": e.model, "gate_model": e.gate_model} for e in reviews
                           if e.repo == repo and e.issue == issue and e.sha == sha and e.mergeable]
                merged.append({"repo": repo, "issue": issue, "pr": pull.get("number"), "sha": sha, "merged_at": pull["merged_at"], "writer": family,
                               "passing": passing, "url": pull.get("html_url") or ""})
        # The business's map of gateway models to families (business.yml
        # `review.model_families`): the lab's model names say nothing.
        try:
            from agentlib import config as config_mod
            families = dict(config_mod.load().review_model_families)
        except Exception:  # noqa: BLE001 - a doctor without it fails closed: unknown models count as the writer's
            families = {}
        return {"merged": merged, "unread": "", "model_families": families}

    def copilot(self) -> dict:
        """For the `copilot` check: the plan's settings (business.yml
        `copilot`), this calendar month (UTC), and the gateway keys that are
        the engine's (the business's own aliases)."""
        try:
            from agentlib import config as config_mod
            cfg = config_mod.load()
        except Exception:  # noqa: BLE001 - no settings: the check says nothing
            return {}
        return {"on": cfg.copilot_on, "plan_credits": cfg.copilot_plan_credits, "engine_monthly_credits": cfg.copilot_engine_monthly_credits,
                "month": self.now.strftime("%Y-%m"), "engine_keys": [f"{cfg.business.lower()}-"]}

    def lead_lane(self) -> dict:
        """For the `lead_lane` check: the organisation's open issues on the
        lead's lane (label `for:lead`), one search, at most 100."""
        found = self.attempt("issues on the lead's lane", lambda: self.gh.get(
            "search/issues", q=f"org:{self.org} is:issue is:open label:for:lead", per_page=100), None)
        if not isinstance(found, dict):
            return {"items": [], "unread": "the search for the lead's lane failed"}
        items = []
        for issue in found.get("items") or []:
            repo = str(issue.get("repository_url") or "").rsplit("/", 1)[-1]
            if repo and isinstance(issue.get("number"), int):
                items.append({"repo": repo, "number": issue["number"], "title": str(issue.get("title") or "")[:200],
                              "updated_at": issue.get("updated_at"), "url": issue.get("html_url") or ""})
        return {"items": items, "unread": ""}

    def github_cost(self) -> dict:
        """For the `github_cost` check (agentlib/ghcost.py, the related change): this
        ISO week's records of what GitHub cost us. githubstatus.com's
        incident history; this repository's runs created during a watched
        incident and the Waits ledger's ticks then; this week's Plan cost
        and Runs lines; ledger issues and once-a-day digests made twice.
        Whatever cannot be read is a line in `unread`, never a crash."""
        from agentlib import ghcost, markers, plancost, schedules

        control = self.control_repo
        if not control:
            return {}
        week, since = ghcost.week_of(self.now)
        stamp = doctor.iso(since)
        out: dict = {"week": week, "since": stamp, "unread": []}
        try:
            from agentlib import config as config_mod
            cfg = config_mod.load()
            state_label, digest_label = cfg.label("state"), cfg.label("digest")
        except Exception:  # noqa: BLE001 - the shipped defaults
            state_label, digest_label = "agent-state", "digest"
        if os.environ.get("AGENTS_STATUS_PAGE") == "on":
            incidents, why = ghstatus.incidents()
        else:
            incidents, why = None, "githubstatus.com's incident history (read only where AGENTS_STATUS_PAGE is on)"
        out["incidents"] = incidents
        if why:
            out["unread"].append(why)

        issues = self.attempt(f"{control}: ledger issues", lambda: self.gh.paginate(
            f"repos/{self.org}/{control}/issues", {"labels": state_label, "state": "all", "per_page": 100}, max_pages=5), None)
        if issues is None:
            out["unread"].append("this repository's ledger issues")
        ours = sorted((i for i in issues or [] if isinstance(i, dict) and "pull_request" not in i
                       and (i.get("user") or {}).get("login") == ACTIONS_BOT), key=lambda i: (i.get("created_at") or "", i.get("number") or 0))
        by_title: dict = {}
        for issue in ours:
            by_title.setdefault(str(issue.get("title") or ""), []).append(issue)
        # A ledger made again while GitHub's list hid the first (runtime.titled_issue keeps the oldest).
        out["duplicate_ledgers"] = [{"title": title[:120], "number": i.get("number"), "created_at": i.get("created_at")}
                                    for title, same in by_title.items() for i in same[1:] if (i.get("created_at") or "") >= stamp]
        months = {since.strftime("%Y-%m"), self.now.strftime("%Y-%m")}

        def lines(base: str, after: str) -> list:
            got = []
            for issue in ours:
                if str(issue.get("title") or "") in {f"{base} {month}" for month in months}:
                    found = self.attempt(f"{control}: {issue.get('title')}", lambda issue=issue: self.gh.comments(
                        self.org, control, issue["number"], since=after), None)
                    if found is None:
                        out["unread"].append(f"the {base} ledger")
                    got += found or []
            return got

        plans = [e for e in plancost.entries(lines(plancost.PLAN_COST_TITLE, stamp), ACTIONS_BOT) if e["at"] and e["at"] >= since]
        out["plans"] = [{"at": doctor.iso(e["at"]), "outcome": e["outcome"], "yielded": e.get("yielded") or "", "lagged": e.get("lagged") or 0}
                        for e in plans]
        first: dict = {}
        for entry in markers.run_entries(lines("Runs", stamp), ACTIONS_BOT):
            if entry["kind"] == "start" and entry["at"] and entry["at"] >= since and entry["epoch"] != "0":
                first.setdefault((entry["repo"], entry["issue"], entry["epoch"]), entry)
        out["starts"] = [{"repo": e["repo"], "issue": e["issue"], "epoch": e["epoch"], "at": doctor.iso(e["at"])} for e in first.values()]

        spans = ghcost.outage_spans(incidents or [], since, self.now)
        runs, waits = [], []
        for span in spans:
            window = f"{doctor.iso(span['start'])}..{doctor.iso(span['end'])}"
            found = self.attempt(f"{control}: runs during an outage", lambda window=window: self.gh.paginate(
                f"repos/{self.org}/{control}/actions/runs", {"created": window}, key="workflow_runs", max_pages=3), None)
            if found is None:
                out["unread"].append("this repository's runs during an outage")
            runs += [{"id": r.get("id"), "created_at": r.get("created_at"), "run_started_at": r.get("run_started_at"), "status": r.get("status"),
                      "conclusion": r.get("conclusion")} for r in found or [] if isinstance(r, dict)]
        if spans:
            for entry in markers.waits_entries(lines(markers.WAITS_TITLE, doctor.iso(spans[0]["start"])), ACTIONS_BOT):
                if entry["at"] and entry["kinds"].get("checks") and any(s["start"] <= entry["at"] <= s["end"] for s in spans):
                    waits.append({"at": doctor.iso(entry["at"]), "count": entry["kinds"]["checks"]})
        out["our_runs"] = list({r["id"]: r for r in runs}.values())
        out["check_waits"] = waits

        # A once-a-day job's digest filed twice (the same title): the job ran
        # again because GitHub's list hid its first digest of the day.
        try:
            daily = {job.id for job in schedules.load_all(self.schedules_dir) if job.enabled and not job.hourly and not job.on
                     and job.kind != "doctor" and schedules.interval_hours(job) >= 24} if self.schedules_dir else set()
        except (schedules.ScheduleError, OSError):
            daily = set()
        digests = self.attempt(f"{control}: this week's digests", lambda: self.gh.paginate(
            f"repos/{self.org}/{control}/issues", {"labels": digest_label, "state": "all", "since": stamp, "per_page": 100}, max_pages=5), None)
        if digests is None:
            out["unread"].append("this week's digests")
        seen: dict = {}
        for issue in sorted((i for i in digests or [] if isinstance(i, dict) and (i.get("user") or {}).get("login") == ACTIONS_BOT
                             and (i.get("created_at") or "") >= stamp), key=lambda i: (i.get("created_at") or "", i.get("number") or 0)):
            job = next((str(label.get("name") if isinstance(label, dict) else label)[9:] for label in issue.get("labels") or []
                        if str(label.get("name") if isinstance(label, dict) else label).startswith("schedule:")), "")
            title = str(issue.get("title") or "")
            if job in daily and not title.rstrip().endswith("(failed)"):
                seen.setdefault((job, title), []).append(issue)
        out["duplicate_digests"] = [{"title": title[:120], "schedule": job, "number": i.get("number"), "created_at": i.get("created_at")}
                                    for (job, title), same in seen.items() for i in same[1:]]
        return out

    def collect_opt_in(self) -> dict:
        """Only what the opt-in checks read (a media doctor): none of the
        runs, jobs, lanes, pins or releases the shift doctor gathers."""
        data = {
            "schema": 1, "taken_at": doctor.iso(self.now), "org": self.org, "window_hours": WINDOW_HOURS, "exclude_patterns": self.exclude_patterns,
            "lab_repo": self.lab_repo, "lab_ignore": self.lab_ignore, "checks": self.checks, "lab_read": self.lab_read,
            "repos": [{"name": r["name"], "visibility": "public" if self.is_public(r) else "private", "default_branch": r.get("default_branch")} for r in self.repos],
            "jobs": [], "failed_runs": [], "stacked_pulls": [], "pins": [],
        }
        if self.media_read:
            data["media"] = self.media()
        data["could_not_fetch"] = self.problems[:60]
        data["api_calls"] = getattr(self.gh, "calls", None)
        data["pin_sources"] = self.pin_sources
        return data

    def agent_stops(self) -> list:
        """For the `lane_needs` check: the agents' reasons for stopping
        without a pull request (work.py's comment) in the last LANE_STOP_HOURS,
        found by GitHub's search and read from each issue's comments, at most
        MAX_LANE_STOPS issues. Only the reasons that name the machine
        (agentlib/envfit.py `stop_need`) are kept: {repo, issue, need, why, at}."""
        from agentlib import envfit
        since = self.now - timedelta(hours=LANE_STOP_HOURS)
        names = {r["name"] for r in self.repos}
        query = f'org:{self.org} is:issue "{envfit.STOP_HEADING.split(".")[0]}" in:comments updated:>={since.strftime("%Y-%m-%d")}'
        found = self.attempt("agents' stops: search", lambda: self.gh.get("/search/issues", q=query, per_page=MAX_LANE_STOPS), {}) or {}
        out = []
        for item in (found.get("items") or [])[:MAX_LANE_STOPS]:
            repo = str(item.get("repository_url") or "").rsplit("/", 1)[-1]
            number = item.get("number")
            if repo not in names or not isinstance(number, int):
                continue
            comments = self.attempt(f"{repo}#{number}: comments", lambda repo=repo, number=number: self.gh.comments(self.org, repo, number), []) or []
            for comment in comments:
                body = str(comment.get("body") or "")
                at = doctor.parse_time(comment.get("created_at"))
                if not body.startswith(envfit.STOP_HEADING) or not at or at < since or ((comment.get("user") or {}).get("type") != "Bot"):
                    continue
                need = envfit.stop_need(body)
                if need:
                    out.append({"repo": repo, "issue": number, "need": need[0], "why": need[1], "at": doctor.iso(at),
                                "title": str(item.get("title") or "")[:200]})
        return out

    def collect_all(self) -> dict:
        jobs, counted = self.jobs()
        truncated = counted["read"] < counted["runs"]
        lanes, changed = self.lanes()
        tag_runs, releases = self.tags_and_releases()
        arch, arch_runs = self.arch()
        data = {
            "schema": 1, "taken_at": doctor.iso(self.now), "org": self.org, "window_hours": WINDOW_HOURS, "exclude_patterns": self.exclude_patterns,
            "lab_repo": self.lab_repo, "lab_ignore": self.lab_ignore,
            "repos": [{"name": r["name"], "visibility": "public" if self.is_public(r) else "private", "default_branch": r.get("default_branch")} for r in self.repos],
            "jobs": jobs, "jobs_truncated": truncated, "job_runs": counted, "job_reads": dict(self.job_reads), "lanes": lanes, "lanes_changed_at": changed, "failed_runs": self.failed_runs(), "refused_workflows": self.refused_workflows(),
            "unpublished": self.unpublished(), "published": self.published,
            "stacked_pulls": self.stacked_pulls(), "pins": self.pins(), "tag_runs": tag_runs, "releases": releases,
            "control_repo": self.control_repo, "mirrors": self.mirrors(), "arch": arch, "arch_runs": arch_runs,
        }
        data["workflow_files"], data["workflow_cache"] = self.workflow_files()
        data["skill_files"], data["skill_cache"] = self.skill_files()
        # Which skills the writers read, and whether those runs passed their first review (agentlib/skilluse.py).
        data["skill_use"] = self.skill_use(data["skill_files"])
        # Each house rule's record: findings that cite it, and first reviews passed (agentlib/houserules.py).
        data["house_rules"] = self.house_rules()
        data["schedule_health"] = self.schedule_health()
        data["same_family"] = self.same_family()
        data["sandbox"] = self.sandbox_lines()
        # Starts the broker's restarts voided this week, with each restart's cause (the related change).
        data["broker_restarts"] = self.broker_restarts()
        data["lead_lane"] = self.lead_lane()
        data["copilot"] = self.copilot()
        # What each tick saw and did, for the watchdog (agentlib/watchdog.py).
        data["watch_ticks"] = self.watch_ticks()
        # The day's friction (agentlib/friction.py; the related change): the Reviews and Unstick ledgers' last hours.
        data["friction"] = self.friction()
        # The decision records' lint and the records whose cited code changed since (the related change).
        data["decision_records"] = self.decision_records()
        # The learned review rules' records and what the retro would propose .
        data["review_rules"] = self.review_rules()
        # Open pull requests GitHub ran no checks for, and whether GitHub reports an outage now (the related change).
        data["no_checks"] = self.no_checks()
        # Open pull requests that conflict, and how far behind those and the ones with no checks are (`stalled_pulls`).
        data["stalled_pulls"] = self.stalled_pulls()
        for pull in data["no_checks"]:
            if pull.get("minutes", 0) >= doctor.STALL_NO_CHECKS_MINUTES and pull.get("base"):
                pull["behind_by"] = self.behind_by(pull["repo"], str(pull["base"]), pull["head_sha"])
        data["outage"] = ghstatus.read() if os.environ.get("AGENTS_STATUS_PAGE") == "on" else ""
        data["agent_stops"] = self.agent_stops()
        # What GitHub cost us this week (agentlib/ghcost.py, the related change).
        data["github_cost"] = self.github_cost()
        # Gaps between the ticks' starts, and who started them again (the related change).
        data["tick_runs"] = self.tick_runs()
        # The cards that wait on nobody, and since when the doctor saw each so (the related change).
        data["cards_unowned"] = self.cards_unowned()
        # Worked on -> fully done, and the stuck middle by step, as the tick's feed has it (the related change).
        data["flow"] = self.flow()
        data["schedules_seen"] = self.schedules_seen
        data["cards_seen"] = self.cards_seen
        if truncated:
            self.problems.append(f"job records: the newest {counted['read']} of the {counted['runs']} runs in the private repositories in the last "
                                 f"{WINDOW_HOURS} h were read, so lane waits leave out the oldest {counted['runs'] - counted['read']} runs of that window")
        data["could_not_fetch"] = self.problems[:60]
        data["api_calls"] = getattr(self.gh, "calls", None)
        data["pin_sources"] = self.pin_sources
        return data


# ----------------------------------------------------------------- the issue

def find_issue(gh: GitHub, org: str, control: str, state_label: str, title: str = ISSUE_TITLE) -> dict | None:
    """A doctor's own issue (titled with its name), opened by a workflow
    (agentlib/runtime.titled_issue's rule)."""
    for issue in runtime.labelled_issues(gh, org, control, state_label, "all"):
        if issue.get("title") == title and (issue.get("user") or {}).get("login") == "github-actions[bot]":
            return issue
    return None


# --------------------------------------------------------------- findings

def findings_from(github: dict, lab: dict | None) -> tuple[list, list[str]]:
    findings, problems = doctor.run_checks(github, lab)
    problems = list(github.get("could_not_fetch") or [])[:20] + problems
    if github.get("lab_read") is False:
        # A doctor that does not read the lab (`lab-read` not in its tools).
        return findings, problems
    if lab is None:
        problems.insert(0, "the lab's numbers (the observe job handed over nothing): lane findings have no hardware evidence, Argo is not checked")
    else:
        failed = [name for name, result in (lab.get("results") or {}).items() if not isinstance(result, dict) or result.get("status") != "ok"]
        missing = [name for name in doctor.LAB_QUERIES if name not in (lab.get("results") or {})]
        if failed or missing:
            problems.insert(0, "lab queries " + ", ".join(sorted(set(failed + missing))[:12]) + " gave no answer")
        if not isinstance(lab.get("credentials"), dict):
            problems.append("the broker's credential state (its answer has no `credentials` block): expiring or refused credentials are not checked")
    return findings, problems


# ------------------------------------------------------------------ observe

def observe() -> int:
    """The observe job: this job's identity token, made out to the broker,
    for the lab's numbers. They leave the job as its output `lab` (compact
    JSON, base64): this job touches no artifact, like every job that may ask
    for an identity token."""
    from agentlib import brokerclient, runtime

    broker = os.environ.get("AGENT_BROKER_URL", "").rstrip("/")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        print("::warning::AGENT_BROKER_URL is not set or not an address: no lab numbers this run.")
        return 0
    # A `tracker-read` schedule's snapshot of the company's tracker
    # (agentlib/trackerread.py), by this job's identity too.
    if os.environ.get("TRACKER_READ") == "true":
        tracker_snapshot(broker)
    # An `admin-read` schedule's numbers from the business's admin system
    # (docs/admin.md), aggregates only, by this job's identity too.
    if os.environ.get("ADMIN_READ") == "true":
        admin_numbers(broker, brokerclient.identity_token)
    # A `meeting-read` schedule's call record (docs/meetings.md), read only,
    # by this job's identity too.
    if os.environ.get("MEETING_READ") == "true":
        meeting_record(broker, brokerclient.identity_token)
    # A `calendar-read` or `drive-read` schedule's reads of the business's
    # Google Workspace (docs/google.md), by this job's identity too.
    if os.environ.get("GOOGLE_READS", ""):
        google_reads(broker, brokerclient.identity_token, os.environ["GOOGLE_READS"])
    # A `traces-read` schedule's model usage from the lab's trace store
    # (agentlib/costs.py), counts only, by this job's identity too.
    if os.environ.get("TRACES_READ") == "true":
        # The work runs' quality scores first (agentlib/attemptscores.py), so
        # the read after them shows quality beside cost.
        trace_scores(broker, brokerclient.identity_token, os.environ.get("TRACE_SCORES", ""))
        traces_costs(broker, brokerclient.identity_token)
    # Only a doctor that reads the lab asks for its numbers (a schedule that
    # reads only the tracker is not in the broker's observe configuration).
    if os.environ.get("LAB_READ", "true") != "true":
        return 0
    try:
        token = brokerclient.identity_token(broker)
        status, data = brokerclient.post(broker, "/v1/observe", token, {"schema": 1})
    except brokerclient.NoToken as error:
        print(f"::warning::no lab numbers this run: {error}")
        return 0
    if status != 200 or data.get("schema") != 1 or not isinstance(data.get("results"), dict):
        print(f"::warning::the broker answered {status} to /v1/observe: no lab numbers this run.")
        return 0
    text = pack_lab(data)
    if not text:
        print("::warning::the lab's numbers are larger than a job output may carry: none this run.")
        return 0
    runtime.set_output("lab", text)
    ok = sum(1 for r in data["results"].values() if isinstance(r, dict) and r.get("status") == "ok")
    print(f"Lab numbers: {ok} of {len(data['results'])} queries answered ({len(text)} characters).")
    return 0


MAX_ADMIN_OUTPUT = 600 * 1024
# How long the observe job waits for the broker's admin read: its whole read
# (broker/admin.py READ_SECONDS, 150) and a margin.
ADMIN_READ_WAIT = 180
# The largest admin answer read: up to 24 queries, each at most what its
# shape allows. Larger is said, never cut (the client's own default is 32 KB,
# which a few answers passed: the run then had no numbers at all).
MAX_ADMIN_ANSWER = 8 * 1024 * 1024


def admin_reads() -> tuple | None:
    """The admin queries the schedule names (`admin_reads`, the prepare
    job's output in ADMIN_READS): () for a job that names none; None when
    the value is not a list of query names (then nothing is read)."""
    try:
        value = json.loads(os.environ.get("ADMIN_READS", "") or "[]")
    except ValueError:
        return None
    if not isinstance(value, list) or len(value) > 24 or not all(isinstance(n, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,47}", n) for n in value):
        return None
    return tuple(dict.fromkeys(value))


def admin_numbers(broker: str, identity) -> None:
    """The admin system's answers, as this job's output `admin` (compact JSON,
    base64). A warning, never a failure: the model is told they are missing."""
    import base64

    from agentlib import brokerclient, runtime

    names = admin_reads()

    def none(why: str) -> None:
        # Said to the run (the tickets job puts it at the top of the digest).
        runtime.set_output("admin_why", why[:200])

    if names is None:
        print("::warning::ADMIN_READS is not a list of query names: no admin numbers this run (never every query instead).")
        none("this job's admin_reads is not a list of query names")
        return
    try:
        token = identity(broker)
        # The broker answers when its whole read is done (each query within
        # its own limit, all within its READ_SECONDS): wait past that.
        # An owners-only job says so: only then does the broker read the reads the lab marks for owners.
        owners = {"audience": "owners"} if os.environ.get("SCHEDULE_AUDIENCE") == "owners" else {}
        status, data = brokerclient.post(broker, "/v1/admin/read", token, {"schema": 1, **({"queries": list(names)} if names else {}), **owners},
                                         timeout=ADMIN_READ_WAIT, max_bytes=MAX_ADMIN_ANSWER)
    except brokerclient.NoToken as error:
        print(f"::warning::no admin numbers this run: {error}")
        none("the account broker did not answer")
        return
    if status == 400 and (names or owners):
        # A broker from before named reads refuses `queries`. Never asked
        # again without them: that would read every query, more than named.
        print("::warning::the account broker is older than named admin reads (`admin_reads`): no admin numbers this run.")
        none("the account broker is older than named admin reads")
        return
    if status == 200 and not data:
        # A 200 with nothing readable: an answer larger than MAX_ADMIN_ANSWER, or not JSON. Said as that.
        print(f"::warning::the broker's answer to /v1/admin/read was larger than {MAX_ADMIN_ANSWER // (1024 * 1024)} MB or not JSON: "
              "no admin numbers this run. Name fewer reads in `admin_reads`.")
        none("the broker's answer was too large or not JSON")
        return
    if status != 200 or data.get("schema") != 1 or not isinstance(data.get("results"), dict):
        print(f"::warning::the broker answered {status} to /v1/admin/read: no admin numbers this run.")
        reason = data.get("reason") if isinstance(data, dict) and isinstance(data.get("reason"), str) and re.fullmatch(r"[a-z_0-9]{1,60}", data["reason"]) else ""
        none(f"the broker answered {status}" + (f" ({reason})" if reason else ""))
        return
    results = data["results"]
    if names:
        # Only what the job named, whatever came back.
        results = {name: results[name] for name in names if name in results}
    elif not results:
        print("::notice::this job names no admin reads (`admin_reads`) and the business marks none for every job (`any_job`): no admin numbers.")
    held = {"schema": 1, "taken_at": data.get("taken_at"), "results": results}
    if isinstance(data.get("acts"), dict):
        # What the job may make and what is left of each budget (docs/tools.md).
        held["acts"] = data["acts"]
    text = base64.b64encode(json.dumps(held, separators=(",", ":"),
                                       sort_keys=True).encode("utf-8")).decode("ascii")
    if len(text) > MAX_ADMIN_OUTPUT:
        print("::warning::the admin numbers are larger than a job output may carry: none this run.")
        none("the admin numbers were larger than a job output may carry")
        return
    runtime.set_output("admin", text)
    ok = sum(1 for r in results.values() if isinstance(r, dict) and r.get("status") == "ok")
    print(f"Admin numbers: {ok} of {len(results)} queries answered within their shapes.")


def google_reads(broker: str, identity, wanted: str) -> None:
    """The Google reads the prepare job named, as this job's output `google`,
    compressed (agentlib/googleread.py). A warning, never a failure: the
    model is told what is missing, and why (`consent_needed` first)."""
    from agentlib import brokerclient, googleread, runtime

    try:
        reads = json.loads(wanted)
    except ValueError:
        reads = None
    if not isinstance(reads, list) or not reads:
        print("::warning::the Google reads are not a list: none this run.")
        return
    accounts = google_accounts()
    try:
        token = identity(broker)
        body = {"schema": 1, "reads": reads, **({"accounts": list(accounts)} if accounts else {})}
        status, data = brokerclient.post(broker, "/v1/google/read", token, body)
        if status == 400 and accounts:
            # A broker from before several accounts refuses `accounts`: once
            # more without it, which reads its one account (less, never more).
            print("::notice::the account broker is older than several Google accounts: this run reads the default account only.")
            status, data = brokerclient.post(broker, "/v1/google/read", identity(broker), {"schema": 1, "reads": reads})
    except brokerclient.NoToken as error:
        print(f"::warning::no Google reads this run: {error}")
        return
    if status != 200 or data.get("schema") != 1 or not isinstance(data.get("results"), list):
        print(f"::warning::the broker answered {status} to /v1/google/read: no Google reads this run.")
        return
    for result in data["results"]:
        if isinstance(result, dict) and result.get("why") == "consent_needed":
            print("::warning::the Google connection needs signing in again (docs/google.md, \"Signing in\").")
            break
    text = googleread.pack({"schema": 1, "taken_at": data.get("taken_at"), "results": data["results"]})
    if not text:
        print("::warning::the Google reads are larger than a job output may carry: none this run.")
        return
    runtime.set_output("google", text)
    ok = sum(1 for r in data["results"] if isinstance(r, dict) and r.get("status") == "ok")
    print(f"Google: {ok} of {len(data['results'])} reads answered ({len(text)} characters packed).")


def google_accounts() -> tuple:
    """The schedule's narrowing of its Google accounts (`google:`, the
    prepare job's output in GOOGLE_ACCOUNTS): () for every account the
    business connected for its agents."""
    try:
        value = json.loads(os.environ.get("GOOGLE_ACCOUNTS", "") or "[]")
    except ValueError:
        value = None
    if not isinstance(value, list) or not all(isinstance(a, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,30}", a) for a in value) or len(value) > 8:
        print("::warning::GOOGLE_ACCOUNTS is not a list of account names: every account the business connected is read.")
        return ()
    return tuple(value)


def meeting_record(broker: str, identity) -> None:
    """The call's record (agentlib/meetingread.py), as this job's output
    `meeting`, compressed. A warning, never a failure: the model is told
    there is none. The date is the dispatch's `meeting_date`, or the newest."""
    from agentlib import brokerclient, config, meetingread, runtime

    try:
        cfg = config.load()
    except config.ConfigError as error:
        print(f"::warning::no call record this run: {error}")
        return
    date = os.environ.get("MEETING_DATE", "")
    date = date if re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", date) else ""
    seen: dict = {}
    record, problems = meetingread.fetch(cfg, broker, identity, brokerclient.answer, date, seen, accounts=google_accounts())
    for problem in problems:
        print(f"::warning::the call record could not be read from one tracker: {problem}")
    # VECTOR's desk's notes, when Meet and the tracker have none for the call
    # (docs/meetings.md): read from its call page by the prepare job, which
    # holds this run's read token; this job holds none.
    from_desk = meetingread.unpack(os.environ.get("DESK_NOTES", ""))
    record, why = meetingread.choose(record, from_desk if from_desk and from_desk.get("ended") else None, seen.get("google", True), runtime.now(), date)
    if why:
        print(why)
    if record is None:
        print("No call record was found in Meet, the business's tracker or the desk's notes.")
        return
    text = meetingread.pack(record)
    if text:
        runtime.set_output("meeting", text)
        print(f"Call record: {record['date']}, {len(record['text'])} characters ({len(text)} packed).")


MAX_TRACES_BYTES = 700 * 1024
TRACES_DAYS = 7


def trace_scores(broker: str, identity, text: str) -> None:
    """The prepare job's scores to the broker (`POST /v1/traces/scores`),
    which writes them on the runs' traces. A warning, never a failure."""
    from agentlib import attemptscores, brokerclient

    scores = attemptscores.unpack(text)
    if not scores:
        return
    for at in range(0, len(scores), 500):
        try:
            status, data = brokerclient.post(broker, "/v1/traces/scores", identity(broker), {"scores": scores[at:at + 500]}, timeout=120)
        except brokerclient.NoToken as error:
            print(f"::warning::no quality scores written this run: {error}")
            return
        if status != 200:
            print(f"::warning::the broker answered {status} to /v1/traces/scores: those scores are not written this run.")
            return
        print(f"Quality scores: {data.get('written', 0)} written, {data.get('refused', 0)} refused.")


def traces_costs(broker: str, identity) -> None:
    """The business's model usage over the last week (the broker's
    `POST /v1/traces/costs`), as this job's output `traces`: base64 JSON.
    A warning, never a failure: the job's page says it could not be read."""
    from agentlib import brokerclient, runtime

    try:
        token = identity(broker)
        # The broker pages the store (up to 200 pages): a longer wait than a read of its own.
        status, data = brokerclient.post(broker, "/v1/traces/costs", token, {"days": TRACES_DAYS}, timeout=180, max_bytes=4 * 1024 * 1024)
    except brokerclient.NoToken as error:
        print(f"::warning::no model usage this run: {error}")
        return
    if status != 200 or not isinstance(data, dict) or data.get("schema") != 1:
        print(f"::warning::the broker answered {status} to /v1/traces/costs: no model usage this run.")
        return
    raw = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(raw) > MAX_TRACES_BYTES:
        print("::warning::the model usage is larger than a job output may carry: none this run.")
        return
    runtime.set_output("traces", base64.b64encode(raw).decode("ascii"))
    print(f"Model usage: {(data.get('coverage') or {}).get('generations', 0)} model calls over {TRACES_DAYS} days ({len(raw)} bytes).")


def tracker_snapshot(broker: str) -> None:
    """The tracker's snapshot, as this job's output `tracker`. A warning,
    never a failure: the model is told it could not be fetched."""
    from agentlib import brokerclient, config, runtime, trackerread

    try:
        cfg = config.load()
    except config.ConfigError as error:
        print(f"::warning::no tracker snapshot this run: {error}")
        return
    if not cfg.trackers:
        print("::warning::`tracker-read`, but business.yml names no tracker (tickets.plane, tickets.linear): no tracker snapshot.")
        return
    data, problems = trackerread.fetch(cfg, broker, brokerclient.identity_token, brokerclient.answer)
    for problem in problems:
        print(f"::warning::the tracker snapshot is missing a part: {problem}")
    text = trackerread.pack(data) if data else ""
    if text:
        runtime.set_output("tracker", text)
        count = sum(len(p["items"]) for t in data["trackers"] for p in t["projects"])
        print(f"Tracker snapshot: {count} open item(s) from {len(data['trackers'])} tracker(s) ({len(text)} characters).")


def pack_lab(data: dict) -> str:
    raw = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.b64encode(raw).decode("ascii") if len(raw) <= MAX_LAB_BYTES else ""


def unpack_lab(text: str) -> dict | None:
    """The observe job's output, as the model job and the file job get it
    (environment variable LAB_NUMBERS). Anything odd is no numbers."""
    if not text or len(text) > MAX_LAB_BYTES * 2:
        return None
    try:
        data = json.loads(base64.b64decode(text.encode("ascii"), validate=True).decode("utf-8"))
    except (ValueError, UnicodeError):
        return None
    return data if isinstance(data, dict) and data.get("schema") == 1 and isinstance(data.get("results"), dict) else None


# -------------------------------------------------------------------- local

def prometheus(url: str, queries: dict) -> dict:
    """The broker's answer, made here: each named query against Prometheus."""
    results = {}
    for name, query in queries.items():
        try:
            with urllib.request.urlopen(f"{url.rstrip('/')}/api/v1/query?query={urllib.parse.quote(query)}", timeout=60) as response:
                data = json.loads(response.read())
            series = [{"labels": {k: v for k, v in (item.get("metric") or {}).items() if k != "__name__"}, "value": float(item["value"][1])}
                      for item in (data.get("data") or {}).get("result") or []]
            results[name] = {"status": "ok", "series": series}
        except (OSError, ValueError, KeyError) as error:
            results[name] = {"status": "error", "reason": type(error).__name__}
    return {"schema": 1, "taken_at": doctor.iso(datetime.now(timezone.utc)), "results": results}


def local(argv: list[str]) -> int:
    """`doctor.py local [--prometheus URL --queries FILE] [--save DIR] [--schedule ID] [--lab-repo NAME]`:
    GH_TOKEN from the environment (for example `GH_TOKEN=$(gh auth token)`).
    The lab repository and `lab_ignore` come from the doctor's schedule
    (`schedules/shift-doctor.md` unless `--schedule` names another), if
    there is one; `--lab-repo` overrides the repository."""
    from agentlib import config, lanes as lanes_mod, schedules

    args = dict(zip(argv[::2], argv[1::2]))
    cfg = config.load()
    directory = os.path.join(config.repo_root(), "schedules")
    schedule_id = args.get("--schedule", "shift-doctor")
    schedule = schedules.load_one(directory, schedule_id) if os.path.isfile(os.path.join(directory, schedule_id + ".md")) else None
    gh = GitHub(os.environ["GH_TOKEN"])
    now = datetime.now(timezone.utc)
    repos = sorted((r for r in gh.org_repos(cfg.org) if cfg.excluded_reason(r) is None), key=lambda r: r["name"].lower())
    github = Collector(gh, cfg.org, repos, now, lab_repo=args.get("--lab-repo", schedule.lab_repo if schedule else ""), control_repo=cfg.control_repo, schedules_dir=os.path.join(config.repo_root(), "schedules"),
                       is_public=cfg.is_public, exclude_patterns=cfg.exclude_repos, lab_ignore=schedule.lab_ignore if schedule else (),
                       lanes=lanes_mod.load(cfg), stuck_label=cfg.label("stuck")).collect()
    lab = None
    if args.get("--prometheus") and args.get("--queries"):
        with open(args["--queries"], encoding="utf-8") as handle:
            lab = prometheus(args["--prometheus"], json.load(handle))
    if args.get("--save"):
        os.makedirs(args["--save"], exist_ok=True)
        for name, data in (("github.json", github), (OBSERVE_FILE, lab)):
            with open(os.path.join(args["--save"], name), "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=1)
    findings, problems = findings_from(github, lab)
    print(doctor.render_receipt(findings, "observe", {f.key: f"would: {f.action}" for f in findings if f.action != "none"}, problems))
    print(f"(GitHub API calls: {github.get('api_calls')})", file=sys.stderr)
    return 0


def keep() -> int:
    """An owners-only schedule's `keep` job (docs/schedules.md, "Owners
    only"): the file job's `owners_digest` into the session store, through
    the account broker, by this job's identity. It runs no model."""
    from agentlib import brokerclient

    return keep_digest(os.environ.get("AGENT_BROKER_URL", "").rstrip("/"), brokerclient.identity_token, os.environ.get("IN_SCHEDULE", ""),
                       os.environ.get("OWNERS_DIGEST", ""))


def keep_digest(broker: str, identity, schedule_id: str, packed: str) -> int:
    """POST /v1/schedule/digest with the digest's title, text and the stub
    issue's address. A digest the store did not take fails the job, so the
    run shows it; the text is never printed."""
    from agentlib import brokerclient, ownersdigest

    data = ownersdigest.unpack(packed)
    if data is None:
        print("::warning::no owners-only digest came from the file job: nothing to keep this run.")
        return 0
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,48}", schedule_id or ""):
        print("::error::IN_SCHEDULE is not a schedule id: this owners-only digest was not kept.")
        return 1
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        print("::error::AGENT_BROKER_URL is not set: this owners-only digest was not kept.")
        return 1
    try:
        token = identity(broker)
        status, answer = brokerclient.post(broker, "/v1/schedule/digest", token, {"schema": 1, "schedule": schedule_id, **data}, timeout=60)
    except brokerclient.NoToken as error:
        print(f"::error::this owners-only digest was not kept: {error}")
        return 1
    if status != 200:
        why = (answer or {}).get("error")
        why = why.get("code") if isinstance(why, dict) else why
        print(f"::error::the account broker answered {status} ({str(why or '')[:80]}): this owners-only digest was not kept.")
        return 1
    print(f"Kept this owners-only digest in the session store ({len(data['body'])} characters): {answer.get('status')}.")
    return 0


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["observe"]:
        return observe()
    if argv[:1] == ["keep"]:
        return keep()
    if argv[:1] == ["local"]:
        return local(argv[1:])
    print("usage: doctor.py observe | keep | local [--prometheus URL --queries FILE] [--save DIR] [--schedule ID] [--lab-repo NAME]")
    return 2


if __name__ == "__main__":
    sys.exit(main())
