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
import contextlib
import fnmatch
import hashlib
import heapq
import http.client
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import zlib
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import controlpaths, doctor, forgewrite, homeaddress, homes, media, paidbudget, projects, quiet, repotools, runtime, sealed, tickwords  # noqa: E402
from agentlib import github as github_mod  # noqa: E402
from agentlib import forgejobs, ghstatus, spentplans  # noqa: E402
from agentlib import closings, copyruns  # noqa: E402
from agentlib.forgeread import WORK_SUFFIX, ForgeError  # noqa: E402
from agentlib.github import GitHub, GitHubError  # noqa: E402

WINDOW_HOURS = 24
MAX_CITED_PATHS = 20       # the decision records' cited paths whose last change is read, a run
STACK_DAYS = 14
TAG_DAYS = 14
WAITS_SLACK = timedelta(minutes=30)   # friction: Waits lines read from this long before the window (control#6062)
RELEASE_COMPARE_PAGES = 3   # release_schedule: a comparison's pages of 100 commits read
# The runs whose jobs the lanes' checks read: the newest this many across the
# private repositories. A finished run of the control repository whose jobs
# the session store keeps (control#1270, docs/sessions.md "Runs kept once";
# this run's `ledgers` job hands them over) costs no call; every other one is
# a read of GitHub's `actions/runs/N/jobs` on the App's allowance, so this is
# also the cap on those reads, and it stays one: the store keeps only the
# control repository's work and review runs, once finished and once its
# half-hourly copy has passed, so a run in progress, a newer attempt, another
# repository's run, and every run when the store cannot be read (no ledgers
# file) is still GitHub's. 600 cost about 600 calls each hourly run (3 Dec
# 2026: 697 job reads of 1,576 calls in one shift doctor's snapshot,
# ticket 1276); 200 are enough when half of
# them may go to the runs that have not finished, oldest first: only an old one
# can be stuck. (2026-12-22: 253 unfinished at once, 159 of them not among the
# newest 200.) The rest are the newest, for the last hours' waits.
MAX_JOB_LISTS = 200
# The jobs the session store keeps of a run come from one page of GitHub's
# (session_tick.py `copy_runs`): a list this long may be cut short, so such a
# run is GitHub's.
KEPT_JOBS_MOST = 100
# What the lanes' checks read of a job that the store's first records
# (before ticket 1276) lack: a record without it is GitHub's.
KEPT_JOB_NEEDS = ("created_at",)
MAX_TIMED_PAGES = 10               # GitHub lists 1,000 runs of one search, no more
TIMED_DAYS = 32                    # a monthly publish that failed counts until the next one
MAX_RUN_PAGES = 10          # GitHub lists at most 1,000 runs of a filtered list; 4 pages were an hour of the busiest repository's day
# `failed_runs`: the runs looked at, newest first across the repositories, and how many of them are kept for cancelled
# ones (a runner stopped under its job), which are far more and mostly nothing.
MAX_FAILED_RUNS = 60
KEPT_FOR_CANCELLED = 20
FAILED_FIRST = 3            # each repository's newest failed runs, before anybody's fourth
# `stranded_runs`: at most this many long-running runs' jobs read a snapshot.
MAX_STRANDED_READS = 20
# Runs whose jobs the paid runners' month reads, a doctor run (`paid_ledger`): an hour of brodec is about 15.
MAX_PAID_RUN_READS = 200
MAX_FAILED_JOBS = 6
MAX_ANNOTATIONS = 20
LOG_TAIL = 64 * 1024
PUBLISH_LOG_TAIL = 512 * 1024
MAX_CONTENT_FILES = 15
MAX_CONTENT_LINES = 300
MAX_PINS = 25
MAX_STORE_RUNS = 40     # of the lab forge's publishing runs, those looked at for a newer build than a pin
MAX_DRIFT_PINS = 15     # pins whose image's sources are compared with the default branch, a run
MAX_DRIFT_FILES = 3     # of their changed files, those whose commits are read for when the change landed
MAX_TEMPLATES = 30
LANES_FILE = "helm/arc-runners/values.yaml"
OBSERVE_FILE = "lab.json"
# Read back as an environment variable, which holds 128 KiB at most: the text
# handed on, compressed and in base64, stays well under it. Uncompressed until
# 2026-12-17, when the numbers passed 64 KB and each run left a few queries out,
# the Copilot plan's month and the lab's own alarms among them.
MAX_LAB_TEXT = 96 * 1024
MAX_LAB_BYTES = 512 * 1024   # and what it unpacks to
_LAB_ZIP = "z:"              # marks a compressed text; one without it is as before
# The broker's /v1/observe answer is read up to this (brokerclient's default is 32 KB),
# and waited on this long: it asks Prometheus every query in turn.
MAX_OBSERVE_ANSWER = 4 * 1024 * 1024
OBSERVE_WAIT = 120
ISSUE_TITLE = "Shift doctor"
# The control repository's work and review runs whose jobs the `arch` check
# reads (newest first), and how their run names begin (agentlib/markers.py).
MAX_ARCH_RUNS = 200
MAX_ARCH_READS = 60         # of them, those whose jobs GitHub is asked for: the session store has the most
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
# Stalled pull requests (agentlib/doctor.py `check_stalled_pulls`): how often GitHub is asked again which open pull
# requests conflict, while it says of some that it doesn't know yet, and how long each time.
CONFLICT_ASKS = 3
CONFLICT_WAIT_SECONDS = 10
SAME_FAMILY_ITEMS = 80
ACTIONS_BOT = "github-actions[bot]"

# The ci_gap check: at most this many workflow files a repository.
MAX_WORKFLOW_FILES = 40
# The ghosts' shell's tool list in the lab repository (`shell_tools`).
SHELL_TOOLS_FILE = repotools.SHELL_TOOLS_FILE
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
        # The run's branch and name: which branch a job stopped under it was working on
        # (agentlib/doctor.py check_stopped_pods; a work run's own branch is in its name).
        "head_branch": run.get("head_branch"), "title": run.get("display_title"),
    }


def _kept_job(run: dict, job: dict) -> dict:
    """A job the session store keeps, as GitHub's jobs list says it: the
    store keeps no link, and GitHub's is the run's own with `/job/<id>`."""
    if job.get("html_url") or not run.get("html_url") or job.get("id") is None:
        return job
    return dict(job, html_url=f"{run['html_url']}/job/{job['id']}")


def _since(now: datetime, hours: float) -> str:
    return doctor.iso(now - timedelta(hours=hours))


def _months_back(now: datetime, months: int) -> list[str]:
    """This month and the `months` - 1 before it, as YYYY-MM (a ledger's titles)."""
    out, day = [], now.replace(day=1)
    for _ in range(max(1, months)):
        out.append(day.strftime("%Y-%m"))
        day = (day - timedelta(days=1)).replace(day=1)
    return out


def _raw_file(gh: GitHub, org: str, repo: str, path: str, ref: str | None = None) -> str | None:
    try:
        data = gh.get(f"repos/{org}/{repo}/contents/{urllib.parse.quote(path)}", **({"ref": ref} if ref else {}))
    except GitHubError as error:
        if error.status == 404 and not isinstance(error, ForgeError):        # (the forge's own 404 is the repository's: not read)
            return None
        raise
    if not isinstance(data, dict) or data.get("encoding") != "base64":
        return None
    return base64.b64decode(data.get("content") or "").decode("utf-8", "replace")


def _file_id(gh: GitHub, org: str, repo: str, path: str, ref: str) -> str | None:
    """git's id of a file's content, from its folder's list (so a large file isn't downloaded); None when it isn't in it."""
    folder, _, name = path.rpartition("/")
    rows = homeaddress.folder(gh, org, repo, folder, ref)
    if not isinstance(rows, list):
        raise ValueError(f"{folder} was not listed")
    return next((str(row.get("sha")) for row in rows if isinstance(row, dict) and row.get("name") == name and row.get("sha")), None)


# The lab's default-branch commits whose `lab/running` statuses the `red_default` check reads (`Collector.lab_red`), and how far back.
LAB_RED_COMMITS = 10
LAB_RED_DAYS = 4

# A manual run's read before the day (`Collector.last_success`,
# ticket 1239): GitHub lists at most 1,000 runs of a filtered run list (10
# pages of 100), so that is as far back as it reads.
HISTORY_PAGES = 10
# How far back `session_starts` compares the Runs ledger's starts with what the session store took.
STARTS_WRITTEN_HOURS = 24

# A manual run's search for a stopped part's latest available error line
# (`Collector.latest_error`, control#6468): its failed runs, newest first, in
# pages of ERROR_PAGE_RUNS, each read for its error line (its jobs and its
# failed job's annotations: two calls a run) until one has one, at most
# ERROR_LOOKUPS runs. GitHub lists at most 1,000 runs of a filtered list.
ERROR_STATUSES = ("failure", "timed_out")
ERROR_PAGE_RUNS = 10
ERROR_LOOKUPS = 20
ERROR_SEARCH_CAP = 1000

# A job's log that GitHub never got (its runner died) or keeps no longer: there is none to read.
LOG_GONE = (404, 410)

# Which checks each collecting method feeds, for a read that got no answer (`Collector.unproven`).
# A method that isn't here feeds them all: those in FEEDS_ALL because somebody decided so, a new one until somebody does.
JOBS_FEED = ("lanes", "stuck", "stranded_runs", "passed_over", "paid_runners")       # `Collector.jobs`, which the lists of runs and their jobs both make
FEEDS = {
    "window_runs": ("flakes", "stopped_pods", "unpublished", "workflows", "arch", "runner_deaths", "lost_runs", "infra_holds", "idle_fleet", "red_default", "work_failures", "same_error", *JOBS_FEED),
    "run_jobs": ("flakes", "stopped_pods", "unpublished", "red_default", "workflows", "arch", "heartbeat_failing", "planner_stopped", "same_error", *JOBS_FEED), "said": (),        # (`said` names its own)
    "timed_runs": ("unpublished", "red_default"), "workflow_files": ("ci_gap", "shell_tools"), "skill_files": ("skill_blocks", "skill_use"), "closed_pulls": ("stranded", "friction"), "friction": ("friction",),
    "stacked_pulls": ("stranded",), "content": ("stranded",), "unproven_main": ("unproven_main",), "unproven_there": ("unproven_main",), "no_checks": ("no_checks", "stalled_pulls"),
    "open_pulls": ("stalled_pulls", "no_checks", "gated_waiting", "queued_again", "release_stalled", "shipping_stuck"), "behind_many": ("stalled_pulls",), "conflicts": ("stalled_pulls",),
    "queued_again": ("queued_again",), "release_schedule": ("release_stalled",), "mirrors": ("mirrors",), "media": ("media",), "decision_records": ("decision_records",),
    "same_family": ("same_family",), "jobs_of_schedule": ("failing_schedules",), "lead_lane": ("lead_lane",), "schedule_filing": ("schedule_filing", "report_work"), "agent_stops": ("lane_needs",),
    "searched": ("lead_lane", "schedule_filing", "report_work"),
    "closings_before": ("orders_unheard",), "scans_at_github": ("silent_schedules",),
    "latest_there": ("pins",), "forge_branches": ("forge_branches",),
    "planner_watch_tickets": ("planner_stopped",), "failed_pages": ("planner_stopped",), "stuck_runs": ("ghost_runs",),
    "status_runs": ("lanes", "stuck", "stopped_pods", "stranded_runs", "passed_over", "paid_runners"), "tags_and_releases": ("tags", "channel", "release_stalled"),
    "writers_silent": ("writers_silent",),
    "ledger_fetches": ("ledger_left_out",), "starts_written": ("session_starts",), "red_default": ("red_default",), "scheduled_runs": ("red_default",), "mended": ("red_default",), "lab_red": ("red_default",), "work_runs_ended": ("work_failures",),
    "left_on_branch": ("left_on_branch",), "red_at_github": ("red_at_github",),
    "paid_ledger": ("paid_runner_budget",), "router_names": ("router_names",), "node_settings": ("node_settings",), "starts_refused": (),        # (a number in the report; no check reads it)
}
# The methods whose unread answer keeps every check's tickets open: the settings and lists many checks start from, and those nobody has narrowed.
# A test (tests/test_doctor_unread.py) asks that each collecting method is in one of the two.
FEEDS_ALL = frozenset({
    "_store_alone", "business_lanes", "clock_ahead", "collect_all", "control_workflows", "drift", "early_deaths", "failed_runs", "failed_work_runs", "github_cost",
    "lab_running", "lanes", "last_success", "latest_build", "ledger", "ledger_issues", "pin_pull", "pin_sources_text", "pins", "plan_outcomes", "plane_direct_switch", "platforms",
    "publish_waits", "refused_workflows", "required_checks", "schedule_health", "scheduled_workflows", "shell_tools", "source", "status_feed", "stranded_runs", "texts",
    "tick_runs", "yield_day",
})


# Two of the branches the forge's lane tests a pull request on (`candidate/pr-<n>`): a workflow that names one of them alone covers no other.
CANDIDATES = ("candidate/pr-1", "candidate/pr-98765")


class Collector:
    """Everything the checks read from GitHub, gathered once. Every fetch
    that fails is a line in `could_not_fetch`, never a crash."""

    def __init__(self, gh: GitHub, org: str, repos: list[dict], now: datetime, lab_repo: str = "", control_repo: str = "", is_public=None,
                 pin_sources: dict | None = None, exclude_patterns=(), lab_ignore=(), schedules_dir: str = "", merge_queue_order=(), required_checks=(), proven_main=None,
                 checks=(), media_read: bool = False, lab_read: bool = True, lanes=None, workflow_cache: dict | None = None,
                 schedules_seen: dict | None = None, skill_cache: dict | None = None, cards_seen: dict | None = None,
                 stuck_label: str = "agent-stuck", held_seen: dict | None = None, lead_lane_seen: dict | None = None, tick_minutes: int = 10, planner_cycles: int = 3,
                 enabled: str = "", filed_label: str = "agent-filed", held_checks=(), paid_ledger: dict | None = None,
                 whole_history: bool = False, queue_logins=(), doc_sizes: dict | None = None, improving_seen: dict | None = None, forge_schedules=(), forge_trials=(), left=None, chains=None,
                 forge_branches_seen: dict | None = None, closings_seen: dict | None = None, job: str = "", bot_login: str = "", tz=timezone.utc):
        # Who writes the engine's own comments on a ticket (config `bot_login`, and the Actions bot), for `friction`.
        self.engine_logins = frozenset(login for login in (ACTIONS_BOT, str(bot_login or "")) if login)
        # The closings this doctor ordered that are not known to be carried out (agentlib/closings.py), and its schedule's id.
        self.closings_seen, self.job = closings_seen, str(job or "")
        # The company's time zone, which the schedules' times are in.
        self.tz = tz
        # Whose merge queue records count (config `queue_record_logins`), for `queued_again`.
        self.queue_logins = frozenset(str(login) for login in queue_logins if login)
        # Each repository where it lives (agentlib/homes.py), asked by address (agentlib/homeaddress.py): `gh`
        # itself while none has moved. `engine`: the control repository's runs and records, which stay on GitHub
        # while its jobs run there. `left`: what is GitHub's for good (releases, the runs behind them, searches of
        # the whole organisation, the months on paid runners), whatever has moved since.
        self.gh, self.org, self.repos, self.now = homeaddress.by_address(homes.code_side(gh)), org, repos, now
        self.engine, self.left = homeaddress.by_address(homes.engine_side(gh)), gh if left is None else left
        self.by_home = callable(getattr(type(gh), "lives_on_forge", None))      # can this job read what moved?
        # A manual run (`doctor.py local`) also reads the planner's and the
        # wake-up job's history before the day (`planner`); the
        # scheduled doctor and the planner watch never do.
        self.whole_history = bool(whole_history)
        # The company's cycle and its limit for a stopped planner (business.yml
        # `limits.tick_minutes`, `limits.planner_stopped_cycles`), and the kill
        # switch as this job saw it ('' unknown), for `planner_stopped`.
        self.tick_minutes, self.planner_cycles, self.enabled = int(tick_minutes), int(planner_cycles), str(enabled or "")
        # The business's `filed` label, and the checks whose finding holds a
        # ticket in the doctor's state now: one planner stop, one ticket
        # (`planner_watch_tickets`).
        self.filed_label, self.held_checks = filed_label, {str(c) for c in held_checks}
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
        # On the lab forge: the schedules it may start (business.yml `forge_schedules`); the others are held. None elsewhere.
        self.forge_schedules = set(forge_schedules) if forgejobs.on_forge() else None
        # At GitHub: the jobs its tick starts there (`forge_trials`), whose runs are in no list here.
        self.forge_trials = frozenset() if forgejobs.on_forge() else frozenset(forge_trials)
        # And its scheduled runs there, for `schedule_health` (agentlib/chainreads.py `scheduled`, given the hours); None: this job can't ask.
        self.chains = chains
        # And when each card waiting on nobody was first seen so (`cards_waiting_on_nobody`).
        self.cards_seen = dict(cards_seen or {}) if isinstance(cards_seen, dict) else {}
        # And each card's state and since when the doctor saw it there (`held_too_long`).
        self.held_seen = dict(held_seen or {}) if isinstance(held_seen, dict) else {}
        self.lead_lane_seen = dict(lead_lane_seen or {}) if isinstance(lead_lane_seen, dict) else {}
        # And each branch on the lab forge with a workflow file of its own, and whose it is (`forge_branches`).
        self.forge_branches_seen = dict(forge_branches_seen or {}) if isinstance(forge_branches_seen, dict) else {}
        # And the bottlenecks the weekly improvement check named, each with its number before and its target (`improving`).
        self.improving_seen = dict(improving_seen or {}) if isinstance(improving_seen, dict) else {}
        # The Reviews ledger's handoff notes, as `yield_day` read them for `writers_silent`; None until read.
        self.handoff_notes = None
        # And each kept document's size by day (`github_documents`).
        self.doc_sizes = dict(doc_sizes or {}) if isinstance(doc_sizes, dict) else {}
        # The paid runners' month as last counted (agentlib/paidbudget.py, `paid_runner_budget`).
        self.paid_ledger_before = paid_ledger if isinstance(paid_ledger, dict) else None
        # agentlib/lanes.py `Lanes`, for the `arch` check; None: not checked.
        self.lane_settings = lanes
        # This business's schedules/, whose `mirrors` the doctor checks; ''
        # checks none.
        self.schedules_dir = schedules_dir
        self.exclude_patterns = [str(p) for p in exclude_patterns if str(p) != control_repo]
        self.lab_ignore = [str(p) for p in lab_ignore]
        self.merge_queue_order = [str(r) for r in merge_queue_order]
        self.proof_checks: dict = {}              # (`required_checks()` is the merge queue's own list, read from the lab)
        for line in required_checks:
            repo, _, check = str(line).partition(":")
            self.proof_checks.setdefault(repo.strip(), []).append(check.strip())
        # Commits of default branches proven in an earlier run: never read again.
        kept = proven_main.get("shas") if isinstance(proven_main, dict) else None
        self.proven_main = [str(s) for s in kept if re.fullmatch(r"[0-9a-f]{40}", str(s))] if isinstance(kept, list) else []
        # When each landed (`proven_state`), so an old one goes once it is out of the window, read or not.
        landed = proven_main.get("landed") if isinstance(proven_main, dict) else None
        self.proven_landed = {s: doctor.iso(doctor.parse_time(landed.get(s))) for s in self.proven_main
                              if isinstance(landed, dict) and isinstance(landed.get(s), str) and doctor.parse_time(landed.get(s)) is not None}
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
        self._ledger_issues: list | None = None
        self._ledger_reads: dict[int, tuple] = {}
        # Ledgers some check of this snapshot reads whole (`collect` sets it:
        # `same_family` reads the Runs and Reviews ledgers of two months). A
        # reader with a window is then served from that one whole read, in
        # any order: 2026-12-07, with skill_use and house_rules reading a
        # window first and same_family the whole after, the comments went
        # from 177 page reads to 228.
        self.whole_ledgers: set = set()
        self._ledger_config = None
        self.job_reads = {"store": 0, "github": 0}
        # What the lists this run cut short may still hold (`left_unread`; agentlib/doctor.py `beyond_cut`).
        self.beyond: dict = {}
        self.timed: dict = {}              # each repository's scheduled publishes (`timed_runs`), as `unpublished` read them
        self.timed_failures: dict = {}     # and the newest failure of its other scheduled workflows, by the workflow's id
        self.default_green: list = []      # `red_default`: what passes on a default branch
        self.wait = time.sleep
        # The schedule's `checks` (none: every check but the opt-in ones),
        # whether it reads the media manifests, and the lab's numbers.
        self.checks = [str(c) for c in checks]
        self.media_read = media_read
        self.lab_read = lab_read

    def attempt(self, what: str, fetch, default=None, gone: tuple = ()):
        """What `fetch` reads, or `default` when it failed. The checks it feeds then saw less than there is, so
        they close no ticket in this run (`unproven`). `gone`: the statuses that are an answer here, that there is none."""
        try:
            return fetch()
        except (GitHubError, OSError, ValueError) as error:
            status = getattr(error, "status", type(error).__name__)
            self.problems.append(f"{what}: {status} {str(getattr(error, 'message', '') or '')[:100]}".strip())
            if status not in gone:
                self.unproven(getattr(fetch, "__qualname__", ""))
            return default

    def from_left(self, what: str, fetch, reader: str) -> list:
        """A list GitHub keeps whatever has moved. No answer, or one that is no list, proves nothing."""
        found = self.attempt(what, fetch, None)
        if isinstance(found, list):
            return found
        self.unproven(f"Collector.{reader}")
        return []

    def unproven(self, asker: str) -> None:
        """`asker`: the read's own name, `Collector.<method>.<locals>...`; one FEEDS doesn't know counts against every check."""
        method = asker.split(".")[1] if asker.startswith("Collector.") else ""
        self.unread_checks = getattr(self, "unread_checks", set()) | set(FEEDS[method] if method in FEEDS else [name for name, _ in doctor.CHECKS])

    def left_unread(self, *keys: str) -> None:
        """The findings a list cut short may still hold: about these, silence is no answer (agentlib/doctor.py `beyond_cut`)."""
        self.beyond.setdefault("keys", []).extend(keys)

    # -- the paid runners' month, for the spend guard (`paid_runner_budget`)
    def paid_ledger(self) -> dict:
        """The month's minutes on paid runners for each budget of
        agentlib/paidbudget.py, counted on from the doctor's last ledger: the
        runs of the budget's workflows updated since its `through`, each one's
        jobs (every attempt) read once, each paid job that finished since then
        counted. A read that fails leaves the ledger as it was, to count again
        next run; more than MAX_PAID_RUN_READS runs to read counts those and
        marks the ledger a floor."""
        ledger = paidbudget.start(self.paid_ledger_before, self.now)
        after = paidbudget.parse_time(ledger["through"])
        names = {r.get("name") for r in self.repos}
        reads = 0
        for budget in paidbudget.BUDGETS:
            repo = budget["repo"]
            if repo not in names:
                continue
            since = doctor.iso(after - timedelta(hours=paidbudget.LOOKBACK_HOURS))
            runs = self.attempt(f"{repo}: runs for the paid runners' month", lambda repo=repo, since=since: self.left.paginate(
                f"repos/{self.org}/{repo}/actions/runs", {"created": f">={since}"}, key="workflow_runs", max_pages=10), None)
            if runs is None:
                return self.paid_ledger_before or ledger
            for run in paidbudget.wanted_runs(runs, budget, after):
                if reads >= MAX_PAID_RUN_READS:
                    ledger["floor"] = doctor.iso(self.now)
                    self.problems.append(f"more than {MAX_PAID_RUN_READS} runs to count for the paid runners' month; the rest were not read, so it is a floor")
                    break
                reads += 1
                jobs = self.attempt(f"{repo}: jobs of run {run.get('id')} for the paid runners' month", lambda repo=repo, run=run: self.left.paginate(
                    f"repos/{self.org}/{repo}/actions/runs/{int(run['id'])}/jobs", {"filter": "all"}, key="jobs", max_pages=3), None)
                if jobs is None:
                    return self.paid_ledger_before or ledger
                paidbudget.add(ledger, repo, jobs, after, self.now)
        return paidbudget.close(ledger, self.now)

    def window_runs(self, repo: str) -> list:
        if repo not in self._runs:
            self._runs[repo] = self.attempt(f"{repo}: runs", lambda: self.gh.paginate(
                f"repos/{self.org}/{repo}/actions/runs", {"created": f">={_since(self.now, WINDOW_HOURS)}"}, key="workflow_runs", max_pages=MAX_RUN_PAGES), [])
            self.cut_runs(repo, self._runs[repo])
            if repo == self.control_repo and self.there(repo) and not self.there(repo, self.engine):
                # Its code moved and its jobs have not: the checks of its code are the forge's, its own runs GitHub's.
                engines = self.attempt(f"{repo}: the engine's own runs", lambda: self.engine.paginate(
                    f"repos/{self.org}/{repo}/actions/runs", {"created": f">={_since(self.now, WINDOW_HOURS)}"}, key="workflow_runs", max_pages=MAX_RUN_PAGES), [])
                self.cut_runs(repo, engines)
                self._runs[repo] = [{**run, "place": "forge"} for run in self._runs[repo]] + engines
        return self._runs[repo]

    def cut_runs(self, repo: str, runs: list) -> None:
        """Whether this list of a repository's runs ends before the window does (agentlib/doctor.py `beyond_cut`). One with two
        lists, GitHub's and the forge's, keeps the higher number of the two: what may be in either is then no answer."""
        ids = [r["id"] for r in runs if isinstance(r, dict) and isinstance(r.get("id"), int)]
        if ids and len(runs) >= MAX_RUN_PAGES * 100:
            kept = self.beyond.setdefault("runs", {})
            kept[repo] = max(kept.get(repo, 0), min(ids))
            self.problems.append(f"{repo}: the newest {len(runs)} runs of the last {WINDOW_HOURS} h were read, which is as far as they are listed")

    # -- where a repository is read
    def there(self, repo: str, client=None) -> bool:
        """Is it read from the lab forge here? `client`: self.gh, or the engine's side."""
        try:
            return homes.on_forge(self.gh if client is None else client, repo)
        except ForgeError:
            return False            # nobody knows where it lives: each read of it says so

    def at_copy(self, repo: str, run: dict | None = None) -> bool:
        """Did this run (or do the engine's own) go at GitHub for a repository whose code lives on the lab forge? The control
        repository's, between its own move and the engine's."""
        return repo == self.control_repo and (run or {}).get("place") != "forge" and self.there(repo) and not self.there(repo, self.engine)

    def side(self, repo: str, run: dict | None = None):
        """The client that has this repository's runs, or this run of it."""
        return self.engine if repo == self.control_repo and (run or {}).get("place") != "forge" else self.gh

    def said(self, repo: str, run: dict, job: dict, what: str, unknown: str, checks: tuple, bad: tuple = ("failure",)) -> dict:
        """What a finished job said of itself: the `step` that failed, and its
        `notes` (annotations), None when they could not be read. On the forge
        both are read from its log (agentlib/forgechecks.py `job_said`), with
        the log's `text`; a log that can't be read whole is noted as not
        known there (`unknown`, `checks`)."""
        client = self.side(repo, run)
        if self.there(repo, client):
            found = self.attempt(what, lambda: client.job_said(self.org, repo, int(job["id"])), None)
            if found is None:
                self.not_known(unknown, repo, checks)
                return {"step": "", "notes": None, "text": ""}
            return found
        step = next((st.get("name") for st in job.get("steps") or [] if isinstance(st, dict) and st.get("conclusion") in bad), "")
        return {"step": str(step or ""), "text": "", "notes": self.attempt(what, lambda: client.paginate(
            f"repos/{self.org}/{repo}/check-runs/{int(job['id'])}/annotations", max_pages=1), None)}

    # -- the control repository's ledgers, once a snapshot
    def stopped_cards(self) -> list | None:
        """For the `stopped_cards` check: the new tracker items of each of the
        last eight days, the newest first, {all, refiled, rests}: how many the
        engine wrote down, and how many of them a stopped ticket made (filed
        again, or the rest of a narrowed one). None when none could be read."""
        from agentlib import trackeritems
        lines = trackeritems.lines(self.ledger(trackeritems.TITLE, self.now - timedelta(days=8)), ACTIONS_BOT)
        days = [{"all": 0, "refiled": 0, "rests": 0} for _day in range(8)]
        for line in lines:
            back = int((self.now - line["at"]).total_seconds() // 86400)
            if not 0 <= back < 8:
                continue
            days[back]["all"] += 1
            if line["key"].startswith("unstick/"):
                days[back]["rests" if line["key"].count("/") > 2 else "refiled"] += 1
        return days if lines else None

    def ledger_issues(self, what: str = "ledger issues") -> list | None:
        """The control repository's state issues (the configuration's own
        name for the label `agent-state`), read once a snapshot; None when
        GitHub could not list them (asked again by the next reader)."""
        if self._ledger_issues is None:
            cfg = self._configuration()
            self._ledger_issues = self.attempt(f"{self.control_repo}: {what}", lambda: self.engine.paginate(
                f"repos/{self.org}/{self.control_repo}/issues", {"labels": cfg.label("state") if cfg else "agent-state", "state": "all", "per_page": 100}, max_pages=3), None)
        return self._ledger_issues

    def _configuration(self):
        """business.yml as this checkout has it, read once; None when it can't be read."""
        from agentlib import config as config_mod
        if self._ledger_config is None:
            with contextlib.suppress(config_mod.ConfigError, OSError):
                self._ledger_config = config_mod.load(need_timezone=False)
        return self._ledger_config

    def _store_alone(self, base: str, since, months: int) -> bool:
        """Whether this ledger has lines in the store alone (ledgerread.only_github) while this job has no copy of any
        ledger: a problem said, never GitHub's part of it taken for the whole."""
        from agentlib import ledgerread, ledgerstore
        name = ledgerstore.BY_TITLE.get(base)
        if name not in ledgerstore.MOVABLE or (cfg := self._configuration()) is None:
            return False
        return self.attempt(f"{self.control_repo}: {base}", lambda: ledgerread.only_github(cfg, name, None, self.now, months, since) or False, True)

    def ledger(self, base: str, since: datetime | None = None, months: int = 2) -> list:
        """A ledger's comments (this month's issue and the last's; `months`=1:
        this month's only), those written or edited since `since` (all with
        None). Store-first from this run's own `ledgers` job's file when the
        job has one (runtime.STORE_LEDGERS, ticket 732: the mirror's tail from
        GitHub); else GitHub's, where checks share each issue's cached
        comments within the snapshot when the cached read covers the requested
        time range. A later check that asks for older comments or the whole
        issue after a partial read triggers another read.
        Before ticket 1581 every check listed the issues
        and read the comments itself, and two read the whole Runs ledger of
        two months (about 60 pages each)."""
        control = self.control_repo
        if not control:
            return []
        after = since.strftime("%Y-%m-%dT%H:%M:%SZ") if since is not None else None
        if runtime.STORE_LEDGERS is not None:
            from agentlib import config as config_mod
            if self._ledger_config is None:
                self._ledger_config = config_mod.load(need_timezone=False)
            return self.attempt(f"{control}: {base}", lambda: runtime.ledger_comments(
                self.engine, self._ledger_config, base, self.now, months=months, **({"since": since} if since is not None else {})), []) or []
        if self._store_alone(base, since, months):
            return []
        wanted = {f"{base} {month}" for month in _months_back(self.now, months)}
        # A ledger some check reads whole is read whole the first time.
        reading = None if base in self.whole_ledgers else after
        out = []
        for issue in self.ledger_issues() or []:
            if str(issue.get("title") or "") not in wanted or not isinstance(issue.get("number"), int):
                continue
            key = issue["number"]
            read = self._ledger_reads.get(key)
            if read is not None and (read[0] is None or (after is not None and after >= read[0])):
                out += [c for c in read[1] if after is None or str(c.get("updated_at") or c.get("created_at") or "") >= after]
                continue
            found = self.attempt(f"{control}: {issue.get('title')}", lambda key=key: self.engine.comments(self.org, control, key, since=reading), None)
            if found is None:
                continue
            self._ledger_reads[key] = (reading, found)
            out += [c for c in found if after is None or str(c.get("updated_at") or c.get("created_at") or "") >= after]
        return out

    # -- each run's jobs, once a snapshot
    def kept_jobs(self, repo: str, run: dict, needs: tuple = ()) -> list | None:
        """The jobs the session store keeps of a finished run of the control
        repository (github.KEPT_JOBS, seeded from this run's ledgers file),
        only for the attempt the run list shows now: a re-run's jobs are not
        the first attempt's. None when the store has none, or none whole: a
        list that may be cut short, or a job without a field in `needs`."""
        if not self.control_repo or str(repo).lower() != self.control_repo.lower() or run.get("status") != "completed" or run.get("place") == "forge":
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
        key = (repo, run.get("place"), run.get("id"))
        if key not in self._job_lists:
            jobs = self.attempt(f"{repo}: {what} {run.get('id')}", lambda: self.side(repo, run).paginate(
                f"repos/{self.org}/{repo}/actions/runs/{run['id']}/jobs", key="jobs", max_pages=max_pages), None)
            if jobs is None:
                return []
            if not jobs and run.get("conclusion") == "failure" and self.there(repo, self.side(repo, run)):
                self.unproven("Collector.run_jobs")       # a failed run has one at least
            self._job_lists[key] = jobs
        return self._job_lists[key]

    # -- jobs, for the lanes and the queues
    def jobs(self) -> tuple[list, dict]:
        """Job records of the private repositories' runs (the lab lanes run
        only theirs), newest run first across all of them, so that a busy
        repository can never crowd another out; at most MAX_JOB_LISTS runs,
        up to half of them the oldest that have not finished,
        each finished one the session store keeps from there, every other
        one from GitHub. Returns (jobs, {"runs": all, "read": read})."""
        candidates = []
        for repo in [r for r in self.repos if not self.is_public(r) and not self.there(r["name"], self.side(r["name"]))]:
            # (A run on the lab forge takes none of these lanes: its own runners are `forge_runners`.)
            name = repo["name"]
            runs = [r for r in self.window_runs(name) if r.get("place") != "forge"]
            queued = self.status_runs(name, "queued")
            seen = {r.get("id") for r in runs}
            runs += [r for r in queued if r.get("id") not in seen]
            candidates += [(name, run) for run in runs if run.get("conclusion") != "skipped"]
        candidates.sort(key=lambda item: item[1].get("created_at") or "", reverse=True)
        unfinished = [item for item in candidates if item[1].get("status") in ("queued", "in_progress")]
        picked = {id(run) for _name, run in unfinished[-(MAX_JOB_LISTS // 2):]} if len(candidates) > MAX_JOB_LISTS else set()
        for _name, run in candidates:
            if len(picked) >= MAX_JOB_LISTS:
                break
            picked.add(id(run))
        if len(candidates) > MAX_JOB_LISTS:
            waiting = [str(run.get("created_at") or "") for _name, run in unfinished if id(run) not in picked]
            self.beyond["jobs"] = {"unfinished_since": min(waiting) if waiting else None}
        out = []
        for name, run in [item for item in candidates if id(item[1]) in picked]:
            jobs = self.kept_jobs(name, run, KEPT_JOB_NEEDS)
            if jobs is not None:
                self.job_reads["store"] += 1
            else:
                self.job_reads["github"] += 1
                jobs = self.run_jobs(name, run)
            out += [_job(name, run, job) for job in jobs]
        return out, {"runs": len(candidates), "read": min(len(candidates), MAX_JOB_LISTS)}

    def status_runs(self, name: str, status: str) -> list:
        """A repository's runs GitHub lists with `status` now (queued,
        in_progress, pending), at most 300, read once a snapshot."""
        cache = self.__dict__.setdefault("_status_runs", {})
        if (name, status) not in cache:
            cache[(name, status)] = self.attempt(f"{name}: {status.replace('_', ' ')} runs", lambda: self.side(name).paginate(
                f"repos/{self.org}/{name}/actions/runs", {"status": status}, key="workflow_runs", max_pages=3), []) or []
        return cache[(name, status)]

    def stranded_runs(self) -> list:
        """For the `stranded_runs` check: runs queued or in
        progress now, made doctor.STRANDED_HOURS or more ago, with a job
        queued that long and no runner. Each with the head of its branch now,
        whether it came from the repository itself, its own jobs (did the
        lane start later ones), and the runs of its workflow pending behind
        it. From doctor.HELD_PLACE_MINUTES on, also a run that a later one of
        its workflow and branch waits behind, with what its workflow file asks
        for now (GitHub may list the run that has the place as pending too;
        only that one has jobs). One list of in-progress runs a repository (the queued ones are
        `jobs`' read); a candidate's jobs, its branch's head and the pending
        runs only for a candidate, at most MAX_STRANDED_READS runs' jobs.
        The private repositories only, as `jobs`: the lab's lanes, where a
        job is lost this way, run only theirs, and none of the lab forge's."""
        out, reads, tips = [], 0, {}
        stranded = self.now - timedelta(hours=doctor.STRANDED_HOURS)
        for repo in [r for r in self.repos if not self.is_public(r) and not self.there(r["name"], self.side(r["name"]))]:
            name = repo["name"]
            seen = set()
            waiting = self.status_runs(name, "pending")
            for run in self.status_runs(name, "queued") + self.status_runs(name, "in_progress") + waiting:
                made = doctor.parse_time(run.get("created_at"))
                if not isinstance(run.get("id"), int) or run["id"] in seen or not made:
                    continue
                behind = [r for r in waiting if r.get("workflow_id") == run.get("workflow_id") and r.get("head_branch") == run.get("head_branch")
                          and str(r.get("created_at") or "") > str(run.get("created_at") or "")]
                cutoff = self.now - timedelta(minutes=doctor.HELD_PLACE_MINUTES) if behind else stranded
                if made > cutoff or (run in waiting and not behind):
                    continue
                seen.add(run["id"])
                reads += 1
                if reads > MAX_STRANDED_READS:
                    self.left_unread(f"stranded_runs:{name}:{run['id']}")
                    continue
                jobs = self.run_jobs(name, run, "jobs of a long-running run")
                stuck = [j for j in jobs if j.get("status") == "queued" and not j.get("runner_name")
                         and (doctor.parse_time(j.get("created_at")) or self.now) <= cutoff]
                if not stuck:
                    continue
                branch = str(run.get("head_branch") or "")
                if (name, branch) not in tips:
                    tips[(name, branch)] = self.attempt(f"{name}: head of {branch}", lambda name=name, branch=branch: self.gh.branch_sha(self.org, name, branch), None) if branch else None
                pending = [r for r in waiting if r.get("workflow_id") == run.get("workflow_id") and r.get("id") != run["id"]]
                # What its workflow asks for now, only for a run that holds others up and has started nothing.
                path = str(run.get("path") or "").split("@", 1)[0]
                text = self.attempt(f"{name}: {path}", lambda name=name, path=path, repo=repo: _raw_file(
                    self.gh, self.org, name, path, repo.get("default_branch") or "main"), None) if behind and path and not any(j.get("runner_name") for j in jobs) else None
                out.append({"repo": name, "run_id": run["id"], "attempt": run.get("run_attempt"), "workflow": run.get("name"), "event": run.get("event"),
                            "head_branch": branch, "head_sha": run.get("head_sha"), "branch_sha": tips[(name, branch)] or "", "created_at": run.get("created_at"),
                            "url": run.get("html_url"), "file": doctor.asks_for(text) if text else {},
                            "same_repo": ((run.get("head_repository") or {}).get("full_name") or "").lower() == f"{self.org}/{name}".lower(),
                            "stuck": [{"job_id": j.get("id"), "name": j.get("name"), "labels": list(j.get("labels") or []), "created_at": j.get("created_at"),
                                       "url": j.get("html_url")} for j in stuck],
                            "jobs": [{"job_id": j.get("id"), "labels": list(j.get("labels") or []), "created_at": j.get("created_at"),
                                      "started_at": j.get("started_at"), "runner_name": j.get("runner_name") or ""} for j in jobs],
                            "pending": [{"run_id": r.get("id"), "head_sha": r.get("head_sha"), "head_branch": r.get("head_branch"), "created_at": r.get("created_at"),
                                         "url": r.get("html_url")} for r in pending[:10]]})
        if reads > MAX_STRANDED_READS:
            self.problems.append(f"{MAX_STRANDED_READS} of the {reads} runs queued or in progress for over {doctor.STRANDED_HOURS} h were read")
        return out

    # -- the control repository's work and review runs, for the arch check
    def required_checks(self) -> list | None:
        """The checks a commit must have passed to land, by repository, as the
        lab's merge queue has them (doctor.REQUIRED_CHECKS_FILE). None when
        there is no lab repository or the file could not be read."""
        if not self.lab_repo or self.unread("the checks its merge queue asks for", self.lab_repo, ("passed_over",)):
            return None
        path = doctor.REQUIRED_CHECKS_FILE
        text = self.attempt(f"{self.lab_repo}: {path}", lambda: _raw_file(self.gh, self.org, self.lab_repo, path), None)
        return doctor.parse_required_checks(text) if text else None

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
        out, asked, unread = [], 0, 0
        for n, run in enumerate(runs):
            named = _ARCH_RUN_NAME.match(str(run.get("display_title") or ""))
            if not named:
                continue
            # A finished run's jobs the session store keeps (its `ledgers` job handed them to this job),
            # else GitHub's, read once a snapshot (`jobs` read the newest already).
            jobs = self.kept_jobs(self.control_repo, run) if n < MAX_ARCH_RUNS else None
            if jobs is None:
                asked += (self.control_repo, run.get("id")) not in self._job_lists
                if n >= MAX_ARCH_RUNS or asked > MAX_ARCH_READS:
                    unread += 1
                    self.left_unread(f"arch:{named.group(1).lower()}")
                    continue
                jobs = self.run_jobs(self.control_repo, run, max_pages=1)
            out.append({"repo": named.group(1), "run_id": run.get("id"), "workflow": run.get("name"), "url": run.get("html_url"), "created_at": run.get("created_at"),
                        "jobs": [{"name": job.get("name"), "labels": list(job.get("labels") or []), "runner_name": job.get("runner_name") or ""} for job in jobs]})
        if unread:
            self.problems.append(f"arch: {len(runs) - unread} of the {len(runs)} work and review runs in the last {WINDOW_HOURS} h were read")
        return settings, out

    # -- failed runs, for the flakes
    # -- what can't be read yet for a repository that moved to the lab forge
    def on_forge(self, repo: str) -> bool:
        """The repository's home is not GitHub, or nobody can tell: as the client has it, or by projects.yml `home` for a job that can read only GitHub."""
        if getattr(self, "by_home", False):
            try:
                return homes.on_forge(self.gh, repo)
            except ForgeError:
                return True
        if not hasattr(self, "_homes"):
            try:
                self._homes = projects.load_homes()
            except (projects.ProjectsError, OSError, UnicodeDecodeError, ValueError):
                self._homes = None      # unread: nobody can tell, so not known
        return projects.home(self._homes, repo) != projects.DEFAULT_HOME

    def unread(self, what: str, repo: str, checks: tuple = ()) -> bool:
        """`not_known`, for a repository that moved in a job with nothing to read it there by."""
        return not getattr(self, "by_home", False) and self.not_known(what, repo, checks)

    def not_known(self, what: str, repo: str, checks: tuple = ()) -> bool:
        """Note `what` as not known on the forge for `repo` when it moved (and say
        True: the caller reads nothing of it). `checks`: whose silence this run
        then proves nothing (agentlib/doctor.py `checks_that_ran`)."""
        if not repo or not self.on_forge(repo):
            return False
        if not hasattr(self, "forge_unknown"):
            self.forge_unknown = {}
        self.forge_unknown.setdefault(what, set()).add(repo)
        self.unread_checks = getattr(self, "unread_checks", set()) | set(checks)
        return True

    def failed_runs(self) -> list:
        """The newest failed runs of every repository together, so that a
        repository with hundreds of them doesn't hide the others', and the
        newest cancelled ones a stopped runner may be behind (KEPT_FOR_CANCELLED).
        Each repository's newest few come first (FAILED_FIRST)."""
        failed, cancelled = [], []
        for repo in self.repos:
            name = repo["name"]
            if self.unread("failed runs' causes", name, ("flakes", "stopped_pods")):
                continue
            runs = self.window_runs(name)
            newest: dict = {}
            for run in runs:
                line = (run.get("workflow_id"), run.get("head_branch"))
                newest[line] = max(newest.get(line, ""), run.get("created_at") or "")
            for run in runs:
                if run.get("status") != "completed" or run.get("event") not in FLAKE_EVENTS:
                    continue
                newer = newest[(run.get("workflow_id"), run.get("head_branch"))] > (run.get("created_at") or "")
                if run.get("conclusion") in ("failure", "timed_out"):
                    failed.append((name, run, newer))
                # A run that ended cancelled because a lab runner was stopped under one of
                # its jobs (ticket 1244: GitHub calls such a job cancelled, and with no job
                # failed, the run too). Only one no newer run of its workflow and branch
                # followed: a run cancelled because a newer one superseded it is not read.
                elif run.get("conclusion") == "cancelled" and not newer:
                    cancelled.append((name, run, newer))
        for found in (failed, cancelled):
            found.sort(key=lambda item: item[1].get("created_at") or "", reverse=True)
        places: Counter = Counter()
        for n, (name, _run, _newer) in enumerate(failed):
            places[name] += 1
            failed[n] += (places[name] > FAILED_FIRST,)
        failed = [item[:3] for item in sorted(failed, key=lambda item: item[3])]
        first = failed[:MAX_FAILED_RUNS - min(len(cancelled), KEPT_FOR_CANCELLED)]
        looked = first + cancelled[:MAX_FAILED_RUNS - len(first)]
        rest = failed[len(first):] + cancelled[len(looked) - len(first):]
        if rest:
            self.problems.append(f"failed runs: {len(looked)} of {len(looked) + len(rest)} were read, newest first ({len(failed) - len(first)} failed and "
                                 f"{len(rest) - len(failed) + len(first)} cancelled ones were not)")
            self.left_unread(*(f"{kind}:{name}:{run.get('id')}" for name, run, _newer in rest for kind in ("flakes", "preempted")))
        out = []
        for name, run, newer in looked:
            there = self.there(name, self.side(name, run))
            same = ((run.get("head_repository") or {}).get("full_name") or "").lower() == f"{self.org}/{name}".lower()
            # GitHub's: the steps and each job's attempt are not kept in the store (read once a snapshot).
            jobs = self.run_jobs(name, run, "jobs of failed run")
            if there and self.unread_file(run, jobs):
                continue            # `refused_workflows` says it
            # failed jobs, and jobs cancelled on a lab runner (kept below only when
            # the runner's own line says it was stopped under them, or when the
            # job was cancelled while it ran: ticket 1724, a Kata runner killed
            # before it could say so; agentlib/doctor.py runner_stopped decides,
            # by the lab's record, else the run's cancel words)
            if there:
                self.not_known("jobs whose runner was stopped under them", name, ("stopped_pods",))      # it doesn't say which runner had one
            bad = [j for j in jobs if j.get("conclusion") in ("failure", "timed_out")
                   or (j.get("conclusion") == "cancelled" and doctor.ARC_RUNNER_SHAPE.match(j.get("runner_name") or ""))]
            if not bad or len(bad) > MAX_FAILED_JOBS:
                continue
            # Someone cancelled the run (a person, a newer run's concurrency
            # group, a matrix's fail-fast): GitHub says so on its cancelled
            # jobs. None: a cancelled job's annotations could not be read.
            shown, cancelled_by_someone, cause_unread = [], False, False
            for job in bad:
                if there:
                    said = self.said(name, run, job, f"{name}: log of job {job.get('id')}", "failed runs' causes", ("flakes", "stopped_pods"))
                    if said["notes"] is None:
                        cause_unread = True
                        continue
                    shown.append({"job_id": job.get("id"), "name": job.get("name"), "failed_step": said["step"], "log_tail": said["text"][-LOG_TAIL:],
                                  "url": job.get("html_url") or run.get("html_url"), "runner_name": "", "attempt": job.get("run_attempt"),
                                  "conclusion": job.get("conclusion"), "cut": False})
                    continue
                step = next((s.get("name") for s in job.get("steps") or [] if s.get("conclusion") == "failure"), None)
                tail = self.attempt(f"{name}: log of job {job.get('id')}", lambda job=job, name=name: self.gh.job_log_tail(self.org, name, job["id"], LOG_TAIL), "", gone=LOG_GONE)
                item = {"job_id": job.get("id"), "name": job.get("name"), "failed_step": step, "log_tail": tail or "", "url": job.get("html_url"),
                        "runner_name": job.get("runner_name") or "", "attempt": job.get("run_attempt"), "conclusion": job.get("conclusion"),
                        # cancelled while it ran (a job that never started had no runner to stop)
                        "cut": bool(job.get("started_at")) and doctor.cancelled_while_running(job.get("steps"))}
                if doctor.ARC_RUNNER_SHAPE.match(item["runner_name"]):
                    # An ARC runner's job: what GitHub said about it (a runner
                    # stopped under it says so here, never in a test's output).
                    notes = self.attempt(f"{name}: annotations of job {job.get('id')}", lambda job=job, name=name: self.gh.paginate(
                        f"repos/{self.org}/{name}/check-runs/{job['id']}/annotations", max_pages=1), None)
                    item["annotations"] = [str((a or {}).get("message") or "")[:300] for a in (notes or [])[:MAX_ANNOTATIONS] if isinstance(a, dict)]
                    if job.get("conclusion") == "cancelled":
                        if any(doctor.CANCELLED_BY.search(a) for a in item["annotations"]):
                            cancelled_by_someone = True
                        elif notes is None and cancelled_by_someone is False:
                            cancelled_by_someone = None
                if job.get("conclusion") == "cancelled" and not doctor.stopped_words(item) and not item["cut"]:
                    continue
                shown.append(item)
            if not shown or cause_unread:
                continue            # (a failed job nobody could read may be a real failure beside the flake)
            pulls = [p.get("number") for p in run.get("pull_requests") or [] if isinstance(p, dict) and isinstance(p.get("number"), int)][:3]
            out.append({"repo": name, "run_id": run.get("id"), "workflow": run.get("name"), "event": run.get("event"),
                        "attempt": max(j.get("run_attempt") or 1 for j in jobs) if there else run.get("run_attempt"), **({"place": "forge"} if there else {}),
                        "head_branch": run.get("head_branch"), "head_sha": run.get("head_sha"), "created_at": run.get("created_at"),
                        "url": run.get("html_url"), "superseded": newer, "same_repo": same, "pulls": pulls, "cancelled_by_someone": cancelled_by_someone,
                        "jobs": shown})
        return out

    # -- workflow files GitHub refused, on the default branch
    published: list

    def unpublished(self) -> list:
        """Publishing workflows (doctor.PUBLISHING: a package, an image, a
        deploy, a release) whose newest finished run from a push to the default
        branch did not succeed, with no newer run of it under way: what that
        branch has is not out. One per workflow. And one whose newest scheduled
        run there failed, with no later scheduled run or run by hand that
        passed (`event`: a later push doesn't count, for it
        may only build)."""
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
                if any(r.get("status") != "completed" for r in items) or self.at_copy(name, items[-1]):
                    continue          # a newer run (or a re-run) is under way; `red_at_github` says what GitHub's copy didn't publish
                last = items[-1]
                if last.get("conclusion") in ("success", "skipped", "neutral"):
                    continue
                if last.get("conclusion") == "failure" and self.there(name, self.side(name, last)):
                    jobs = self.run_jobs(name, last, "jobs of failed run")
                    if not jobs:
                        self.unproven("Collector.run_jobs")       # a failed run has one at least: not read
                        continue
                    if self.unread_file(last, jobs):
                        continue          # `refused_workflows` says it
                out.append({"repo": name, "workflow": last.get("name"), "path": last.get("path"), "branch": default, "run_id": last.get("id"),
                            "url": last.get("html_url"), "head_sha": last.get("head_sha"), "conclusion": last.get("conclusion"),
                            "attempt": last.get("run_attempt"), "updated_at": last.get("updated_at"),
                            "published_sha": next((r.get("head_sha") for r in reversed(items[:-1]) if r.get("conclusion") == "success"), None)})
            timed: dict = {}
            self.timed[name] = [] if self.at_copy(name) else self.timed_runs(name, default)
            for run in self.timed[name]:
                if (run.get("head_branch") == default and run.get("event") in ("schedule", "workflow_dispatch")
                        and doctor.publishing(run.get("name") or "", run.get("path") or "")):
                    timed.setdefault(run.get("workflow_id") or run.get("path"), []).append(run)
            for items in timed.values():
                items.sort(key=lambda r: r.get("created_at") or "")
                last = next((r for r in reversed(items) if r.get("event") == "schedule" and r.get("status") == "completed"
                             and r.get("conclusion") not in ("cancelled", "skipped", "neutral")), None)
                if last is None or last.get("conclusion") == "success":
                    continue
                # A run under way is no pass yet: left out for it, the ticket would close while it runs.
                if any(r.get("conclusion") == "success" for r in items[items.index(last) + 1:]):
                    continue
                out.append({"repo": name, "workflow": last.get("name"), "path": last.get("path"), "branch": default, "run_id": last.get("id"), "event": "schedule",
                            "url": last.get("html_url"), "head_sha": last.get("head_sha"), "conclusion": last.get("conclusion"),
                            "attempt": last.get("run_attempt"), "updated_at": last.get("updated_at"),
                            "published_sha": next((r.get("head_sha") for r in reversed(items) if r.get("conclusion") == "success"), None)})
        return out

    def timed_runs(self, name: str, default: str) -> list:
        """For each publishing workflow one of whose scheduled runs failed in
        the last TIMED_DAYS: that failure, its newest scheduled pass and its
        newest pass by hand, and its newest runs of both (one may be under
        way). A weekly publish that failed counts until the next one, not for a
        day. Each is asked for by what it is, so no number of other runs hides
        one. A workflow that is no longer there, switched off, or without its
        schedule counts no more; one not read in full is a problem to say, never a finding."""
        def get(path: str, **query) -> dict:
            return self.side(name).get(f"repos/{self.org}/{name}/actions/{path}", **query) or {}

        def some(path: str, **query) -> list:
            return get(path, branch=default, **query).get("workflow_runs") or []

        others = self.timed_failures.setdefault(name, {})        # those of the workflows that publish nothing, for `scheduled_runs`

        def failures() -> dict:
            found = {}
            for status in ("failure", "timed_out", "startup_failure"):
                for page in range(1, MAX_TIMED_PAGES + 1):
                    runs = some("runs", event="schedule", status=status, created=f">={_since(self.now, 24 * TIMED_DAYS)}", per_page=100, page=page)
                    for run in runs:
                        kept = found if doctor.publishing(run.get("name") or "", run.get("path") or "") else others
                        kept[run.get("workflow_id")] = max(kept.get(run.get("workflow_id"), run), run, key=lambda r: r.get("created_at") or "")
                    if len(runs) < 100:
                        break
                else:
                    self.problems.append(f"{name}: scheduled publishes: over {100 * MAX_TIMED_PAGES} scheduled runs ended in {status}; the older ones were not read")
            return found

        def around(which: int, failed: dict) -> list:
            if get(f"workflows/{which}").get("state") not in ("active", "unknown"):       # (the lab forge doesn't say)
                return []
            # One whose file no longer has a schedule can never make it good.
            path = str(failed.get("path") or "").split("@")[0]
            text = self.gh.file_text(self.org, name, path, default)[0] if controlpaths.workflow_file(path) else None
            triggers = doctor.workflow_triggers(text) if text is not None else None
            if triggers is not None and "schedule" not in triggers:
                return []
            path = f"workflows/{which}/runs"
            return [failed, *(run for event in ("schedule", "workflow_dispatch") for query in ({"status": "success", "per_page": 1}, {"per_page": 30})
                              for run in some(path, event=event, **query))]
        def again() -> list:
            # A run started again and not over, or cancelled, with no pass after it. The lab forge doesn't say which attempt a run is
            # in a list, nor whether a workflow is switched off: there each run that isn't over, or was cancelled, may be one.
            found = []
            for flow in get("workflows", per_page=100).get("workflows") or []:
                if flow.get("state") not in ("active", "unknown") or not doctor.publishing(flow.get("name") or "", flow.get("path") or ""):
                    continue
                path = f"workflows/{flow.get('id')}/runs"
                timed = some(path, event="schedule", created=f">={_since(self.now, 24 * TIMED_DAYS)}", per_page=100)
                late = next((n for n, run in enumerate(timed) if (there or (run.get("run_attempt") or 1) > 1) and run.get("conclusion") in (None, "cancelled")), None)
                if late is None or any(run.get("conclusion") == "success" for run in timed[:late]):
                    continue
                by_hand = some(path, event="workflow_dispatch", status="success", per_page=1)
                if not by_hand or (by_hand[0].get("created_at") or "") <= (timed[late].get("created_at") or ""):
                    found.append(timed[late])
            return found
        out, before, there = [], len(self.problems), self.there(name, self.side(name))
        for run in self.attempt(f"{name}: scheduled publishes run again", again) or []:
            # The failed run itself, started again: it is in no list of failures meanwhile, and no pass.
            self.problems.append(f"{name}: {run.get('name')}: its scheduled publish " + ("isn't over or was cancelled, perhaps started again," if there else "was started again")
                                 + " and has not passed")
        for which, failed in sorted((self.attempt(f"{name}: scheduled publishes", failures) or {}).items()):
            runs = self.attempt(f"{name}: {failed.get('name')}: its scheduled publishes", lambda which=which, failed=failed: around(which, failed)) or []
            out += {run.get("id"): run for run in runs}.values()
        if len(self.problems) > before:
            # In the words agentlib/doctor.py `checks_that_ran` reads: this run's silence closes no ticket.
            self.problems.append(f"check `unpublished` failed for {name}: its scheduled publishes were not all read")
        return out

    def publish_waits(self) -> list:
        """What default branches merged over doctor.PUBLISH_SLOW_MINUTES ago and is still not out, while its run waits
        or goes: one per workflow. A newer push takes a waiting run's place in its group, so the time counts from the
        first push after the last one that went out, not from the newest run (2026-12-22: the control repository's
        store image, an hour behind pull requests' jobs, was four runs of twenty minutes)."""
        out = []
        for repo in self.repos:
            name, default = repo["name"], repo.get("default_branch") or "main"
            by_workflow: dict = {}
            for run in self.window_runs(name):
                if run.get("head_branch") == default and run.get("event") == "push":
                    by_workflow.setdefault(run.get("workflow_id") or run.get("path"), []).append(run)
            for items in by_workflow.values():
                items.sort(key=lambda r: r.get("created_at") or "")
                went = max((i for i, r in enumerate(items) if r.get("status") == "completed" and r.get("conclusion") == "success"), default=None)
                behind = items if went is None else items[went + 1:]
                going = [r for r in behind if r.get("status") != "completed"]
                since = doctor.parse_time(behind[0].get("created_at")) if going else None
                if since is None or doctor.minutes(since, self.now) < doctor.PUBLISH_SLOW_MINUTES:
                    continue
                def jobs(run: dict) -> list:
                    found = self.attempt(f"{name}: jobs of run {run.get('id')}", lambda: self.gh.paginate(f"repos/{self.org}/{name}/actions/runs/{run.get('id')}/jobs", key="jobs", max_pages=1), [])
                    return [j for j in found or [] if isinstance(j, dict)]
                last = items[went] if went is not None else None
                if last is None and not doctor.publishing(going[0].get("name") or "", going[0].get("path") or ""):
                    # Nothing went out in the days read here: the last time it did (a workflow quiet for a week publishes too).
                    last = next(iter(self.attempt(f"{name}: last good run of {going[0].get('path')}", lambda: self.gh.paginate(
                        f"repos/{self.org}/{name}/actions/workflows/{going[0].get('workflow_id')}/runs",
                        {"branch": default, "event": "push", "status": "success"}, key="workflow_runs", max_pages=1), []) or []), None)
                # Named for what it builds, not for publishing (the control repository's own): the last one that went out shows its publish job.
                if not doctor.publishing(going[0].get("name") or "", going[0].get("path") or "") and not (
                        last and any(doctor.publishing(j.get("name") or "", "") and j.get("conclusion") == "success" for j in jobs(last))):
                    continue
                out.append({"repo": name, "workflow": going[-1].get("name"), "path": going[-1].get("path"), "branch": default, "url": going[0].get("html_url"),
                            "head_sha": going[-1].get("head_sha"), "since": behind[0].get("created_at"), "pushes": len(behind),
                            "published_sha": last.get("head_sha") if last else None,
                            "waiting": [{"name": j.get("name"), "labels": [str(l) for l in j.get("labels") or []][:3]} for j in jobs(going[0])
                                        if j.get("status") in ("queued", "waiting", "pending")][:5]})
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
            if self.there(name):
                out += self.refused_there(name, default)
            runs = [r for r in self.window_runs(name) if r.get("head_branch") == default and r.get("place") != "forge"]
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
                jobs = self.attempt(f"{name}: jobs of refused run {last.get('id')}", lambda last=last, name=name: self.side(name).paginate(
                    f"repos/{self.org}/{name}/actions/runs/{last['id']}/jobs", key="jobs", max_pages=1), None)
                if jobs is None or jobs:
                    continue
                out.append({"repo": name, "path": path, "branch": default, "run_id": last.get("id"), "url": last.get("html_url"),
                            "head_sha": last.get("head_sha"), "created_at": last.get("created_at"), "first_at": items[0].get("created_at"),
                            "count": len(items)})
        return out

    def refused_there(self, name: str, default: str) -> list:
        """The same on the lab forge, which fails such a run at once with one made-up job (`unread_file`). It makes one at every
        push until the file parses, so the newest run of each file tells."""
        out, by_path = [], {}
        for run in self.window_runs(name):
            if run.get("head_branch") == default and self.there(name, self.side(name, run)):
                by_path.setdefault(str(run.get("path")), []).append(run)
        for path, runs in sorted(by_path.items()):
            runs.sort(key=lambda r: str(r.get("created_at") or ""))
            last = runs[-1]
            if last.get("status") != "completed" or last.get("conclusion") != "failure" or not self.unread_file(last, self.run_jobs(name, last, "jobs of failed run")):
                continue
            out.append({"repo": name, "path": path, "branch": default, "run_id": last.get("id"), "url": last.get("html_url"), "head_sha": last.get("head_sha"),
                        "created_at": last.get("created_at"), "place": "forge"})
        return out

    @staticmethod
    def unread_file(run: dict, jobs: list) -> bool:
        """A run the lab forge failed because it could not read its workflow file (Forgejo 15.0.13): its one job is named after
        the commit, and no runner ever took it, so it has no number of its own."""
        return len(jobs) == 1 and jobs[0].get("conclusion") == "failure" and (jobs[0].get("id") or 0) < 0 and jobs[0].get("name") == run.get("display_title")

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
            folder, files, there = ".github/workflows", None, self.there(name)
            try:
                listing = [] if there else self.gh.get(f"repos/{self.org}/{name}/contents/.github", ref=branch)
                if there:
                    folder, files = self.forge_workflows(name, branch)
            except GitHubError as error:
                if error.status != 404 or isinstance(error, ForgeError):            # (none there is an empty list on the forge)
                    self.problems.append(f"{name}: workflow files: {error.status}")
                    self.unproven("Collector.workflow_files")
                    if isinstance(error, ForgeError):
                        if before:
                            cache[name] = before            # kept for the next time; as a finding it could be one that is fixed
                        continue
                    if before:
                        cache[name] = before
                        out.append({"repo": name, "default_branch": branch, "gaps": before.get("gaps") or [], "tools": before.get("tools") or {}})
                    continue
                listing = []
            tree = next((e.get("sha") for e in listing or [] if isinstance(e, dict) and e.get("name") == "workflows" and e.get("type") == "dir"), None)
            if files:
                tree = "forge:" + hashlib.sha256(json.dumps([folder, sorted([e["name"], e["sha"]] for e in files)]).encode()).hexdigest()[:40]
            if not tree:
                cache[name] = {"tree": "", "branch": branch, "gaps": []}
                continue
            # An entry from before the tools were kept (2026-12-12) is read once more.
            if before and before.get("tree") == tree and before.get("branch") == branch and isinstance(before.get("tools"), dict):
                cache[name] = before
                out.append({"repo": name, "default_branch": branch, "gaps": before.get("gaps") or [], "tools": before["tools"]})
                continue
            if not there:
                files = self.attempt(f"{name}: workflow files", lambda name=name, branch=branch: self.gh.get(
                    f"repos/{self.org}/{name}/contents/.github/workflows", ref=branch), None)
            if files is None:
                continue
            gaps, failed, tools = [], False, {}
            for entry in sorted((e for e in files if isinstance(e, dict) and e.get("type") == "file" and re.search(r"\.ya?ml$", e.get("name") or "")),
                                key=lambda e: e["name"])[:MAX_WORKFLOW_FILES]:
                path = f"{folder}/{entry['name']}"
                text = self.attempt(f"{name}: {path}", lambda name=name, path=path, branch=branch: _raw_file(self.gh, self.org, name, path, branch), None)
                if text is None:
                    failed = True
                    if there:
                        self.unproven("Collector.workflow_files")       # it was in the list
                    continue
                gap = doctor.ci_gaps(text, branch, before=CANDIDATES if there else ())
                if gap:
                    gaps.append({"path": path, **gap})
                # The tools its CI sets up or calls (agentlib/repotools.py), for `shell_tools`.
                for tool, where in repotools.needed(text).items():
                    tools.setdefault(tool, f"{path}: {where}")
            if not failed:
                cache[name] = {"tree": tree, "branch": branch, "gaps": gaps, "tools": tools}
            out.append({"repo": name, "default_branch": branch, "gaps": gaps, "tools": tools})
        return out, cache

    def forge_workflows(self, name: str, branch: str) -> tuple:
        """(the one folder the lab forge takes this repository's workflows from, what is in it)."""
        paths = self.gh.workflow_paths(self.org, name, branch)
        folder = os.path.dirname(paths[0]) if paths else ""
        return folder, self.gh.dir_list(self.org, name, folder, branch) if folder else []

    def shell_tools(self) -> list | None:
        """For the `shell_tools` check: the tools the ghosts' shell has on
        amd64, from the lab repository's SHELL_TOOLS_FILE (lab-infra
        images/agent-shell/tools.json), sorted; None when there is no lab
        repository or the file cannot be read (then the check proves nothing)."""
        if not self.lab_repo or self.unread("the tools of the ghosts' shell", self.lab_repo, ("shell_tools",)):
            return None
        text = self.attempt(f"{self.lab_repo}: {SHELL_TOOLS_FILE}", lambda: _raw_file(self.gh, self.org, self.lab_repo, SHELL_TOOLS_FILE), None)
        have = repotools.shell_list(text)
        return sorted(have) if have is not None else None

    def router_names(self) -> tuple:
        """For the `router_names` check (control#6066): the lab names the lab
        repository gives the router's reverse proxy (agentlib/doctor.py
        `parse_router_names` over doctor.ROUTER_NAMES_FILE) and when that file
        last changed. (None, None) when there is no lab repository or the file
        or its list cannot be read: then the check proves nothing that run."""
        path = doctor.ROUTER_NAMES_FILE
        if not self.lab_repo or self.unread("the router's names", self.lab_repo, ("router_names",)):
            return None, None
        names = doctor.parse_router_names(self.attempt(f"{self.lab_repo}: {path}", lambda: _raw_file(self.gh, self.org, self.lab_repo, path), None))
        if names is None:
            return None, None
        commits = self.attempt(f"{self.lab_repo}: history of {path}", lambda: self.gh.request(
            "GET", f"repos/{self.org}/{self.lab_repo}/commits", {"path": path, "per_page": 1}), None)
        if not isinstance(commits, list):
            return None, None          # (not knowing when it changed, a change minutes old would read as drift)
        changed = ((commits[0].get("commit") or {}).get("committer") or {}).get("date") if commits and isinstance(commits[0], dict) else None
        return names, changed

    def node_settings(self) -> tuple:
        """For the `node_settings` check (control#7168): what the lab repository gives each machine of the cluster, the
        differences it says wait, and when that file last changed (agentlib/doctor.py `parse_node_settings`). All None
        when there is no lab repository, or one of them cannot be read, the time of the last change included: then the
        check proves nothing that run."""
        nothing, path = (None, None, None), doctor.NODE_SETTINGS_FILE
        if not self.lab_repo or self.unread("what the machines run with", self.lab_repo, ("node_settings",)):
            return nothing
        texts = [self.attempt(f"{self.lab_repo}: {name}", lambda name=name: _raw_file(self.gh, self.org, self.lab_repo, name), None)
                 for name in (path, doctor.NODE_RUNTIME_FILE)]
        rows, waiting = doctor.parse_node_settings(*texts)
        commits = self.attempt(f"{self.lab_repo}: history of {path}", lambda: self.gh.request(
            "GET", f"repos/{self.org}/{self.lab_repo}/commits", {"path": path, "per_page": 1}), None) if rows else None
        if not isinstance(commits, list):
            return nothing
        changed = ((commits[0].get("commit") or {}).get("committer") or {}).get("date") if commits and isinstance(commits[0], dict) else None
        return (rows, waiting, changed) if doctor.parse_time(changed) else nothing      # (not known is not "long ago")

    # -- ghost-written skills: repeated suspicious blocks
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
        reads, verdicts = [e for e in markers.skills_entries(self.ledger("Runs", since), ACTIONS_BOT) if e["at"] and e["at"] >= since], {}
        oldest = min((e["at"] for e in reads), default=None)
        for entry in markers.ledger_entries(self.ledger("Reviews", since), ACTIONS_BOT):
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
        entries = markers.ledger_entries(self.ledger("Reviews", since), ACTIONS_BOT)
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
        state and newest run. On the lab forge the runs are the scheduled
        chains (agentlib/chainreads.py): its list of schedule.yml says
        neither which job ran nor how it ended."""
        from agentlib import markers, schedules, security

        if not self.schedules_dir or not self.control_repo:
            return {}
        try:
            jobs = [job for job in schedules.load_all(self.schedules_dir) if job.enabled]
        except (schedules.ScheduleError, OSError) as error:
            self.problems.append(f"schedules: {error}")
            return {}
        control = self.control_repo
        since = _since(self.now, RUN_DAYS * 24)
        there_from = ""
        if self.forge_schedules is None:
            runs = self.attempt(f"{control}: schedule runs", lambda: self.engine.paginate(
                f"repos/{self.org}/{control}/actions/workflows/schedule.yml/runs", {"created": f">={since}"}, key="workflow_runs", max_pages=MAX_SCHEDULE_RUN_PAGES), None)
        else:
            runs, there_from = self.attempt(f"{control}: scheduled runs on the lab's forge", lambda: self.chains_there(RUN_DAYS * 24), (None, ""))
        unread = runs is None
        if unread and self.forge_schedules is None:
            return {}
        runs = runs or []           # on the forge, what is held is said even so
        runs_from = there_from or since
        if self.forge_schedules is None and len(runs) >= MAX_SCHEDULE_RUN_PAGES * 100:
            runs_from = min((r.get("created_at") or since) for r in runs)
        by_id: dict = {}
        for run in runs:
            named = markers.parse_run_name(run.get("display_title") or run.get("name") or "") or {}
            if named.get("kind") == "schedule":
                by_id.setdefault(named["id"], []).append(
                    {"id": run.get("id"), "created_at": run.get("created_at"), "updated_at": run.get("updated_at"), "status": run.get("status"),
                     "conclusion": run.get("conclusion"), "url": run.get("html_url"), **{k: run[k] for k in ("chain", "failed", "why") if run.get(k)}})
        seen = {}
        out = []
        for job in jobs:
            # When a security job's scanners last looked, as its digests said while it ran: kept while it is held or none is in reach.
            last = f"scan:{job.id}"
            if job.kind == "security" and self.schedules_seen.get(last):
                seen[last] = self.schedules_seen[last]
            scan = {"scanned_at": seen.get(last), "interval_hours": schedules.interval_hours(job)} if job.kind == "security" else {}
            if self.forge_schedules is not None and job.id not in self.forge_schedules:
                # Held on the lab forge (agentlib/forgejobs.py): not silent. Its clock starts again when it is let go.
                key = f"held:{job.id}"
                seen[job.id], seen[key] = doctor.iso(self.now), self.schedules_seen.get(key) or doctor.iso(self.now)
                if job.kind == "security":
                    scan.update(self.scans_at_github(job, seen, last))
                out.append({"id": job.id, "name": job.name, "kind": job.kind, "when": job.when, "held_since": seen[key], **scan})
                continue
            seen[job.id] = since_when = self.schedules_seen.get(job.id) or doctor.iso(self.now)
            if self.forge_schedules is not None:
                # Its runs at GitHub are in no list here: its clock starts with its first look on the forge, or when it was let go.
                key = f"forge:{job.id}"
                since_when = seen[key] = self.schedules_seen.get(key) or (since_when if f"held:{job.id}" in self.schedules_seen else doctor.iso(self.now))
            if unread:
                continue
            interval = schedules.interval_hours(job)
            span = max(2.0, 2 * max(interval, 24.0 if job.kind == "doctor" else interval)) + 24
            digests_from = _since(self.now, span)
            issues = self.attempt(f"{control}: digests of {job.id}", lambda job=job, digests_from=digests_from: self.engine.paginate(
                f"repos/{self.org}/{control}/issues", {"labels": f"schedule:{job.id}", "state": "all", "since": digests_from}, max_pages=3), None)
            if issues is None:
                continue
            # A run of a `skip_unchanged` job that found nothing new files no
            # digest; the newest digest names it ("checked, nothing new").
            checked = sorted({quiet.read_checked(i.get("body") or "")[0] for i in issues if isinstance(i, dict) and quiet.read_checked(i.get("body") or "")})
            digests = sorted(({"number": i.get("number"), "created_at": i.get("created_at"), "title": i.get("title"), "url": i.get("html_url"),
                               **({"lost": lost} if (lost := quiet.read_lost(i.get("body") or "")) else {}),
                               **({"scanned": security.SCANNED in (i.get("body") or ""), "unread": security.read_unread(i.get("body") or "")}
                                  if job.kind == "security" else {})}
                              for i in issues if isinstance(i, dict) and "pull_request" not in i and (i.get("user") or {}).get("login") == "github-actions[bot]"
                              and (i.get("created_at") or "") >= digests_from), key=lambda d: d["created_at"] or "", reverse=True)[:20]
            if job.kind == "security":
                scan.update(self.scans_said(job, digests, seen, last))
            out.append({"id": job.id, "name": job.name, "kind": job.kind, "when": job.when, "hourly": job.hourly, "interval_hours": interval,
                        "first_seen": since_when, "runs": sorted(by_id.get(job.id, []), key=lambda r: r["created_at"] or "", reverse=True)[:60],
                        "digests": digests, "digests_from": digests_from, "checked_runs": checked[-20:],
                        "quiet_hours": job.quiet_hours if getattr(job, "skip_unchanged", False) else None,
                        **({"on_trial": True} if job.id in self.forge_trials else {}), **scan})
        self.schedules_seen = seen
        if self.forge_schedules is None:
            self.failing_causes(control, out)
        else:
            self.causes_there(out)
        return {"runs_from": runs_from, "schedules": out, "workflows": self.scheduled_workflows(), **({"forge": True} if self.forge_schedules is not None else {})}

    def scans_said(self, job, digests: list[dict], seen: dict, last: str) -> dict:
        """What a security job's digests (newest first) say of its scans: when its scanners last looked, what the newest scan left out,
        and the newest time it had to run that is over for longer than doctor.SCAN_MISSED_HOURS. Takes its two words out of them."""
        from agentlib import schedules

        out = {}
        # The newest scan's word alone, finished or not: an older gap may be closed.
        told = [d["unread"] for d in digests if d["scanned"] or d["unread"]]
        if told and told[0]:
            out["unread"] = told[0]
        looked = [d["created_at"] for d in digests if d.pop("scanned")]
        for digest in digests:
            digest.pop("unread")
        if looked:
            seen[last] = max(looked[0], seen.get(last) or "")
        due = schedules.slots_between(job, self.now - timedelta(days=9), self.now - timedelta(hours=doctor.SCAN_MISSED_HOURS), self.tz)
        return {**out, "scanned_at": seen.get(last), **({"scan_due": doctor.iso(due[-1])} if due else {})}

    def scans_at_github(self, job, seen: dict, last: str) -> dict:
        """The same for a scan that is held here and goes on at GitHub: its digests lie there. {} when GitHub didn't say, which is
        a problem of this run: what was known before stands."""
        from agentlib import schedules, security

        since = _since(self.now, schedules.interval_hours(job) + 96)
        issues = self.attempt(f"{self.control_repo}: digests of {job.id} at GitHub", lambda: self.left.paginate(
            f"repos/{self.org}/{self.control_repo}/issues", {"labels": f"schedule:{job.id}", "state": "all", "since": since}, max_pages=3), None)
        if issues is None:
            return {}
        digests = [{"created_at": i["created_at"], "scanned": security.SCANNED in (i.get("body") or ""), "unread": security.read_unread(i.get("body") or "")}
                   for i in issues if isinstance(i, dict) and "pull_request" not in i and (i.get("user") or {}).get("login") == "github-actions[bot]" and i.get("created_at")]
        return self.scans_said(job, sorted(digests, key=lambda d: d["created_at"], reverse=True), seen, last)

    def chains_there(self, hours: int) -> tuple:
        if self.chains is None:
            raise ForgeError(0, "/v1/chain/show", "this job can't ask for them")
        return self.chains(hours)

    def causes_there(self, schedules_: list) -> None:
        """The same on the lab forge, where the chain says its cause itself and
        nothing more is read: it fails only when its last step did, which is
        the one that files."""
        for item in schedules_:
            newest = next((r for r in item.get("runs") or [] if r.get("status") == "completed"), {})
            if newest.get("conclusion") == "failure":
                item["cause"] = {"run": f"`{newest.get('chain')}` on the lab's forge (it is in the name of each of its runs)", "job": newest.get("failed", ""), "step": "",
                                 "errors": [newest["why"]] if newest.get("why") else [], "filing": True, "chain": True}

    def failing_causes(self, control: str, schedules_: list) -> None:
        """For the `failing_schedules` check: a job whose newest
        FAILING_SCHEDULE_RUNS finished runs all failed gets its newest failed
        run's cause (`cause`: the failed job and step, and its error lines,
        from the run's jobs and their annotations), at most
        FAILING_SCHEDULE_READS jobs a run. On 2026-12-16 two jobs had failed
        8 and 11 times in a row while their cards said the shift doctor finds
        the cause, and no check read one. One whose newest run alone failed is
        read for whether it failed to file (`filing`), after those.

        A run GitHub stopped at a job's time limit is one of the failed ones,
        though GitHub calls it cancelled (`cut`, read here); any other
        cancelled run (one that never started, or a person's) says nothing
        of the job and is passed over (doctor.schedule_judged)."""
        left, cuts = doctor.FAILING_SCHEDULE_READS, 2 * doctor.FAILING_SCHEDULE_READS
        if self.unread("failing schedules' causes", control, ("failing_schedules",)):
            return
        due = []
        for item in schedules_:
            done = []
            for run in item.get("runs") or []:
                if run.get("status") == "completed" and run.get("conclusion") == "cancelled" and cuts > 0:
                    cuts -= 1
                    self.note_cut(control, run)
                if doctor.schedule_judged(run):
                    done.append(run)
                    if not doctor.schedule_failed(run) or len(done) == doctor.FAILING_SCHEDULE_RUNS:
                        break
            if done and doctor.schedule_failed(done[0]):
                due.append((len(done) == doctor.FAILING_SCHEDULE_RUNS and all(doctor.schedule_failed(r) for r in done), item, done))
        for again, item, done in sorted(due, key=lambda one: not one[0])[:left]:
            run = done[0]
            if run.get("cut"):
                if again:
                    item["cause"] = {"run": run.get("url"), **run["cut"]}
                continue
            jobs = self.jobs_of_schedule(control, run)
            broken = [j for j in jobs or [] if isinstance(j, dict) and j.get("conclusion") == "failure"]
            unposted = any(j.get("name") == doctor.UNFILED_JOB for j in broken)
            filing = [j for j in (jobs if unposted else broken) if isinstance(j, dict) and j.get("name") == doctor.FILING_JOB]
            failed = next(iter(filing or broken), None)
            if not again and not filing:
                continue
            if failed is None:
                item["cause"] = {"run": run.get("url"), "job": "", "step": "", "errors": []}
                continue
            said = self.said(control, run, failed, f"{control}: annotations of job {failed.get('id')}", "failing schedules' causes", ("failing_schedules",))
            step = said["step"]
            errors = [str((a or {}).get("message") or "")[:300] for a in said["notes"] or [] if isinstance(a, dict)
                      and (a or {}).get("annotation_level") == "failure"]
            # The filing job itself also fails when the model did not answer and all there was is filed (schedule.py `file`).
            unfiled = unposted or bool(filing) and said["notes"] is not None and not any(e.startswith("The run's model did not answer") for e in errors)
            if not again and not unfiled:
                continue
            item["cause"] = {"run": run.get("url"), "job": str(failed.get("name") or "")[:100], "step": str(step or "")[:100], "errors": errors[:3],
                             **({"filing": True} if unfiled else {})}

    def jobs_of_schedule(self, control: str, run: dict) -> list | None:
        return self.attempt(f"{control}: jobs of schedule run {run.get('id')}", lambda: self.engine.paginate(
            f"repos/{self.org}/{control}/actions/runs/{int(run['id'])}/jobs", {"filter": "latest"}, key="jobs", max_pages=1), None)

    def note_cut(self, control: str, run: dict) -> None:
        """`cut` on a cancelled run that GitHub stopped at a job's time limit: that job, its step and GitHub's own words."""
        for job in self.jobs_of_schedule(control, run) or []:
            if not isinstance(job, dict) or job.get("conclusion") != "cancelled":
                continue
            said = self.said(control, run, job, f"{control}: annotations of job {job.get('id')}", "failing schedules' causes", ("failing_schedules",),
                             bad=("failure", "cancelled"))
            words = [str(a.get("message") or "")[:300] for a in said["notes"] or [] if isinstance(a, dict) and doctor.CUT_WORDS in str(a.get("message") or "")]
            if words:
                run["cut"] = {"job": str(job.get("name") or "")[:100], "step": str(said["step"] or "")[:100], "errors": words[:1]}
                return

    def early_deaths(self) -> list | None:
        """For the `early_deaths` check: the work runs of the last day that
        failed in their prepare job, so no model ran, each with the error that
        job printed: {run, title, at, error}. The newest EARLY_DEATH_READS
        failed runs (two reads each); None when the list could not be read."""
        if not self.control_repo or self.unread("work runs that died in prepare", self.control_repo, ("early_deaths",)):
            return None
        where, since = f"repos/{self.org}/{self.control_repo}/actions", doctor.iso(self.now - timedelta(hours=24))
        runs = self.attempt(f"{self.control_repo}: failed work runs", lambda: self.engine.paginate(
            f"{where}/workflows/work.yml/runs", {"status": "failure", "created": f">={since}", "per_page": 100}, key="workflow_runs", max_pages=1), None)
        if runs is None:
            return None
        out = []
        for run in [r for r in runs if isinstance(r, dict) and isinstance(r.get("id"), int)][:doctor.EARLY_DEATH_READS]:
            jobs = self.attempt(f"{self.control_repo}: jobs of work run {run['id']}", lambda run=run: self.engine.paginate(
                f"{where}/runs/{run['id']}/jobs", {"filter": "latest"}, key="jobs", max_pages=1), None)
            failed = next((j for j in jobs or [] if isinstance(j, dict) and j.get("conclusion") == "failure" and str(j.get("name") or "").startswith("Prepare")), None)
            if failed is None:
                continue
            notes = self.said(self.control_repo, run, failed, f"{self.control_repo}: annotations of job {failed.get('id')}",
                              "work runs that died in prepare", ("early_deaths",))["notes"]
            errors = [str(a.get("message") or "")[:300] for a in notes or [] if isinstance(a, dict) and a.get("annotation_level") == "failure"
                      and not str(a.get("message") or "").startswith("Process completed with exit code")]
            out.append({"run": run.get("html_url"), "title": str(run.get("display_title") or "")[:120], "at": run.get("created_at"),
                        "error": errors[0] if errors else "its log could not be read" if notes is None and self.there(self.control_repo, self.engine) else "no error line was printed"})
        return out

    def same_errors(self) -> list | None:
        """For the `same_error` check: the control repository's own runs (started by a dispatch or a clock, so never a pull
        request's checks) that failed in the last SAME_ERROR_HOURS, each with the last error line its failed jobs printed:
        {run, workflow, title, at, error}. The newest SAME_ERROR_READS; None when none of them could be read."""
        if not self.control_repo or self.unread("the engine's failed runs", self.control_repo, ("same_error",)):
            return None
        since = doctor.iso(self.now - timedelta(hours=doctor.SAME_ERROR_HOURS))
        failed = [r for r in self.window_runs(self.control_repo) if isinstance(r, dict) and r.get("conclusion") in ("failure", "timed_out")
                  and r.get("event") in ("workflow_dispatch", "schedule") and str(r.get("updated_at") or "") >= since]
        failed.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        out = []
        for run in failed[:doctor.SAME_ERROR_READS]:
            errors = []
            for job in [j for j in self.run_jobs(self.control_repo, run, max_pages=1) if isinstance(j, dict) and j.get("conclusion") in ("failure", "timed_out")][:3]:
                notes = self.said(self.control_repo, run, job, f"{self.control_repo}: annotations of job {job.get('id')}", "the engine's failed runs", ("same_error",))["notes"]
                errors += [str(a.get("message") or "")[:300] for a in notes or [] if isinstance(a, dict) and a.get("annotation_level") == "failure"
                           and not str(a.get("message") or "").startswith("Process completed with exit code")]
            if errors:
                out.append({"run": run.get("html_url"), "workflow": str(run.get("path") or run.get("name") or "").split("/")[-1][:60],
                            "title": str(run.get("display_title") or "")[:120], "at": run.get("created_at"), "error": errors[-1]})
        return out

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
        listed = self.control_workflows() or []
        out = []
        for flow in listed:
            path = flow.get("path") if isinstance(flow, dict) else None
            if path not in crons:
                continue
            item = {"id": flow.get("id"), "path": path, "name": flow.get("name"), "state": flow.get("state"), "interval_minutes": crons[path]}
            if flow.get("state") in ("active", "unknown"):          # (the lab forge doesn't say)
                newest = self.attempt(f"{self.control_repo}: runs of {path}", lambda flow=flow: self.engine.paginate(
                    f"repos/{self.org}/{self.control_repo}/actions/workflows/{flow['id']}/runs", {"per_page": 1}, key="workflow_runs", max_pages=1), []) or []
                if newest:
                    item.update({"last_run_at": newest[0].get("created_at"), "last_run_url": newest[0].get("html_url")})
            out.append(item)
        return out

    def control_workflows(self) -> list | None:
        """The control repository's workflows as GitHub lists them (one page),
        each with its state; read once a snapshot. None when unread."""
        if not hasattr(self, "_control_workflows"):
            self._control_workflows = self.attempt(f"{self.control_repo}: workflows", lambda: self.engine.paginate(
                f"repos/{self.org}/{self.control_repo}/actions/workflows", key="workflows", max_pages=1), None)
        return self._control_workflows

    def cards_unowned(self) -> dict:
        """What `check_cards_waiting_on_nobody` reads: the cards of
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

    def held_cards(self) -> dict:
        """What `check_held_too_long` reads (agentlib/statetable.py): every
        card of the tick's status feed that waits (Needs you, Waiting,
        Working), its class as agentlib/held.py gives it, and since when the
        doctor has seen it in that class (its state's `held_seen`: {card:
        {class, since}}, the time kept while the class stays, forgotten when
        the card leaves the feed). {} without a control repository."""
        from agentlib import held
        if not self.control_repo:
            return {}
        status, unread = self.status_feed()
        if unread:
            return {"items": [], "unread": unread}
        if status is None:
            return {}
        seen, items = {}, []
        # `proposed` too, for its split parents (feed.py: `not_yet`): until
        # 2026-12-16 they were never held to a timeout, and parents whose parts
        # had all been closed without being done waited ten days and more.
        for name in ("needs_person", "waiting", "working", "proposed"):
            for entry in status.get(name) or []:
                if not isinstance(entry, dict) or not entry.get("lane") or not isinstance(entry.get("issue"), int) or not entry.get("repo"):
                    continue
                if name == "proposed" and not entry.get("not_yet"):
                    continue                    # a proposal waits for a yes: `tracker_lanes` and the lead's triage hold those
                if entry.get("kind") == "review" and spentplans.waits(entry.get("why")):
                    continue                    # held until its reviewers' plans reset, a time the round keeps itself: never overdue here
                said = entry.get("held") if isinstance(entry.get("held"), dict) else held.for_entry(name, entry)
                if not said or not said.get("class"):
                    continue
                card, cls = f"{entry['repo']}#{entry['issue']}", str(said["class"])
                before = self.held_seen.get(card) if isinstance(self.held_seen.get(card), dict) else {}
                since = before.get("since") if before.get("class") == cls and isinstance(before.get("since"), str) else doctor.iso(self.now)
                seen[card] = {"class": cls, "since": since}
                items.append({"repo": str(entry["repo"])[:100], "issue": entry["issue"], "title": str(entry.get("title") or "")[:200],
                              "url": str(entry.get("url") or "")[:300], "class": cls, "since": since,
                              **({"vector": True} if cls == "not-told" and entry["lane"] == "lead" else {})})
        self.held_seen = seen
        return {"items": items, "unread": "", "generated_at": status.get("generated_at")}

    def lead_lane_since(self, lanes) -> dict:
        """{ref: since when} of each tracker item on the lead's lane (the
        feed's `tracker_lanes`), counted from the first run that saw it
        there (the state's `lead_lane_seen`), forgotten when it leaves. An
        item's own last change is no clock: any edit restarts it, and on
        2026-12-22, 57 items had waited since the morning with nothing said.
        A tick that could not list every item forgets none."""
        lane = ((lanes or {}).get("lanes") or {}).get("for:lead") if isinstance(lanes, dict) else None
        if not isinstance(lanes, dict) or not isinstance(lanes.get("lanes"), dict):
            return self.lead_lane_seen
        refs = [ref for ref in (lane or {}).get("refs") or [] if isinstance(ref, str)]
        seen = {ref: self.lead_lane_seen.get(ref) or doctor.iso(self.now) for ref in refs}
        self.lead_lane_seen = seen if lanes.get("every_listed") is True else {**self.lead_lane_seen, **seen}
        return seen

    def forge_branches(self) -> dict:
        """Whose each branch is that the lab named last run (the state's
        `forge_branches_seen`; agentlib/doctor.py `check_forge_branches`):
        `ticket` or `open` while its ticket or pull request is open, `merged`
        when one was merged at this very commit, which is asked once, `item`
        for a tracker item's, `nobody: why` otherwise. One GitHub or the forge
        doesn't answer for keeps no word, and closes no ticket."""
        out = {}
        for name, entry in self.forge_branches_seen.items():
            repo, _, branch = str(name).partition(" ")
            owner, _, repo = repo.partition("/")
            if not isinstance(entry, dict) or owner.lower() != f"{self.org}{WORK_SUFFIX}".lower() or not repo or not branch:
                continue
            whose = entry.get("whose") if entry.get("whose") == "merged" else self.attempt(
                f"{repo}: whose the forge's branch {branch[:80]} is", lambda repo=repo, branch=branch, entry=entry: self.whose_branch(repo, branch, str(entry.get("commit") or "")), "")
            out[name] = {**entry, "whose": whose}
        return out

    def whose_branch(self, repo: str, branch: str, commit: str) -> str:
        engines = re.fullmatch(r"(?:agent|candidate|wip)/issue-([1-9][0-9]{0,8})(?:/.*)?", branch)
        tested = re.fullmatch(r"(?:candidate|merge-queue/.+)/pr-([1-9][0-9]{0,8})(?:[-/].*)?", branch)
        if engines and self.gh.issue(self.org, repo, int(engines[1])).get("state") == "open":
            return "ticket"
        of = f"agent/issue-{engines[1]}" if engines else branch
        pulls = [self.gh.pull(self.org, repo, int(tested[1]))] if tested else self.gh.pulls_for_branch(self.org, repo, of)
        if any(pull.get("state") == "open" for pull in pulls):
            return "open"
        if any(pull.get("merged_at") and (tested or (pull.get("head") or {}).get("sha") == commit) for pull in pulls):
            return "merged"
        if not pulls and re.fullmatch(r"agent/[A-Z0-9]{1,12}-[1-9][0-9]{0,8}", branch):
            return "item"
        last = max(pulls, key=lambda pull: pull["number"], default=None)
        return "nobody: " + ("no pull request" if last is None else f"its pull request #{last['number']} was " + ("merged at another commit" if last.get("merged_at") else "closed"))

    def failed_work_runs(self) -> list:
        """For the `runner_deaths` check: the control repository's work runs
        of the last 24 hours that ended failed or cancelled, each with its
        target (from its title, `work <repo>#<n> new a<k>`: the EphemeralRunner's
        repository is always this one) and the shell set its start asked for
        (the Runs ledger's latest start line of that ticket, `shell=`). From
        the runs and the ledger this run reads anyway: no call of its own."""
        from agentlib import markers
        if not self.control_repo:
            return []
        shells = {}
        for line in markers.run_entries(self.ledger("Runs", self.now - timedelta(days=2)), ACTIONS_BOT):
            if line["kind"] == "start" and line.get("shell"):
                shells[(str(line["repo"]).lower(), line["issue"])] = line["shell"]
        out = []
        for run in self.window_runs(self.control_repo):
            parsed = markers.parse_run_name(str(run.get("display_title") or run.get("name") or "")) or {}
            created = doctor.parse_time(run.get("created_at"))
            if (parsed.get("kind") != "work" or run.get("status") != "completed" or run.get("conclusion") not in ("failure", "cancelled")
                    or created is None or self.now - created > timedelta(hours=24)):
                continue
            out.append({"run": run.get("id"), "repo": parsed["repo"], "issue": parsed["issue"], "conclusion": run.get("conclusion"),
                        "shell": shells.get((str(parsed["repo"]).lower(), parsed["issue"]), "")})
        return out

    def yield_day(self) -> dict:
        """For the `yield_day` check (agentlib/yieldwatch.py): starts, merges
        and why the rest were thrown away, over the last day and week, from
        the Runs and Reviews ledgers this run reads whole anyway."""
        from agentlib import caprequeue, handoffnote, markers, yieldwatch
        if not self.control_repo:
            return {}
        since = self.now - timedelta(days=7)
        runs = self.ledger("Runs", since)
        # A merge in the window can follow a requeue from an earlier week.
        reviews = self.ledger("Reviews")
        notes = handoffnote.entries(reviews, ACTIONS_BOT)
        # The same handoff notes feed `writers_silent`, read once here (the Reviews ledger's, as tests/test_ledger_classes.py classifies this reader).
        self.handoff_notes = notes
        return yieldwatch.measure(markers.run_entries(runs, ACTIONS_BOT), markers.merged_entries(runs, ACTIONS_BOT),
                                  markers.ledger_entries(reviews, ACTIONS_BOT), notes, self.now,
                                  requeues=caprequeue.requeues(reviews, ACTIONS_BOT))

    def writers_silent(self) -> dict:
        """For the `writers_silent` check (agentlib/writersilence.py): each
        writer model and plan's starts, runs that reached the model and
        tokens a day over the last WORKED_DAYS + 1 days, how its last day's
        runs ended and the status feed's cards that wait for it, from the
        Runs and Accounts ledgers, the feed this run reads anyway, and the
        Reviews ledger's handoff notes `yield_day` read just before
        (`self.handoff_notes`; None when it could not read them, and then
        no ending is counted)."""
        from agentlib import markers, writersilence
        if not self.control_repo:
            return {}
        since = self.now - timedelta(days=writersilence.WORKED_DAYS + 1)
        status, _unread = self.status_feed()
        waiting = [(c["repo"], c["issue"]) for c in ((status or {}).get("waiting") or []) if isinstance(c, dict)
                   and isinstance(c.get("repo"), str) and isinstance(c.get("issue"), int) and c.get("issue")]
        found = writersilence.measure(markers.run_entries(self.ledger("Runs", since), ACTIONS_BOT),
                                      markers.spent_entries(self.ledger("Accounts", since), ACTIONS_BOT),
                                      list(self.handoff_notes or []), waiting, self.now)
        # The plans resting at their limit, as the same tick kept them beside its feed (its plan's `accounts`): the
        # ChatGPT plan until `gpt_until`, a Claude account while the broker holds it. Silent then by its plan's own reset.
        accounts = (self._kept_plan or {}).get("accounts") if isinstance((self._kept_plan or {}).get("accounts"), dict) else {}
        resting = {"chatgpt-plan": accounts["gpt_until"]} if isinstance(accounts.get("gpt_until"), str) else {}
        resting.update({f"claude-account-{n}": until for n, until in (accounts.get("held") or {}).items()
                        if str(n).isdigit() and isinstance(until, str)} if isinstance(accounts.get("held"), dict) else {})
        if resting:
            found["resting"] = resting
        return found

    def cards_sweep(self) -> dict:
        """What `check_cards_sweep` reads: the tick's status feed's `omitted`,
        how many proposals it lists, how many tickets its `proposed_refs`
        names (None without one), how many tickets it names in all of how
        many one tick's list holds (`room`), and what its issue left out for length
        (`mirror_only`). {} without a control repository or a feed."""
        if not self.control_repo:
            return {}
        status, _unread = self.status_feed()
        if not isinstance(status, dict):
            return {}
        from agentlib import sessions
        refs = status.get("proposed_refs")
        named = {(e.get("repo"), e.get("issue")) for name in ("needs_person", "proposed", "working", "waiting", "recent", "proposed_refs")
                 for e in status.get(name) or [] if isinstance(e, dict) and e.get("issue")}
        return {"omitted": status.get("omitted") if isinstance(status.get("omitted"), dict) else {},
                "proposed": len(status.get("proposed") or []), "refs": len(refs) if isinstance(refs, list) and refs else None, "named": len(named), "room": sessions.MAX_CARRIED * sessions.MAX_CARRIED_PARTS,
                "mirror_only": [k for k in status.get("mirror_only") or [] if isinstance(k, str)][:20], "generated_at": status.get("generated_at")}

    def cards_read(self) -> dict:
        """What `check_cards_read` reads: the tick's status feed's
        `keeper_readings` (docs/lead.md, "Every reading is written down")."""
        status, _unread = self.status_feed() if self.control_repo else (None, "")
        found = status.get("keeper_readings") if isinstance(status, dict) else None
        return found if isinstance(found, dict) else {}

    def work_flow(self) -> dict | None:
        """The "work flowing" numbers (agentlib/doctor.py `work_flowing`) from
        the tick's status feed; None without one."""
        if not self.control_repo:
            return None
        status, _unread = self.status_feed()
        return doctor.work_flowing(status)

    _kept_plan: dict | None = None         # what that tick kept of its plan beside the feed (session_tick.PLAN_KEYS)

    def status_feed(self) -> tuple:
        """(the tick's whole status feed, from the file the newest tick kept,
        or None when there is none yet; why it could not be read, or ''),
        read once a run. Never from the Status issue: until 2026-12-17 the
        doctor read the feed in its body, which had been cut to one card a
        list to fit there, so these checks saw 6 of 125 cards."""
        import session_tick
        if hasattr(self, "_status_feed"):
            return self._status_feed
        found = self.attempt(f"{self.control_repo}: the tick's status feed", lambda: session_tick.newest_kept(
            self.engine, SimpleNamespace(org=self.org, control_repo=self.control_repo)), None)
        document, why = found if found is not None else (None, "the tick's status feed could not be read")
        self._status_feed, self._kept_plan = ((document or {}).get("feed"), why), document["plan"] if document and isinstance(document.get("plan"), dict) else None
        if found is not None and found[1]:
            self.problems.append(found[1])
        return self._status_feed

    def status_issue_written(self) -> str | None:
        """When the feed the Status issue shows was made (the last line of
        its body), None without an issue or that line: `status_stale` says
        when GitHub no longer takes the issue."""
        from agentlib import feed as feed_mod, feedtext
        issue = next((i for i in self.ledger_issues("the Status issue") or [] if isinstance(i, dict) and i.get("title") == feed_mod.STATUS_TITLE
                      and (i.get("user") or {}).get("login") == ACTIONS_BOT), None)
        return (feedtext.summary_times((issue or {}).get("body") or "") or {}).get("generated_at")

    def status_summary(self) -> dict | None:
        """For `github_documents`: how the Status issue's summary of the
        tick's feed fits feed.STATUS_BODY_LIMIT (feed.status_fit, without the
        body), None without a feed. Made from the feed, so it says what the
        tick writes, whether or not GitHub took it."""
        from agentlib import feed as feed_mod
        status = self.status_feed()[0]
        if not isinstance(status, dict):
            return None
        fit = feed_mod.status_fit(status)
        return {key: fit[key] for key in ("limit", "chars", "share", "cut", "dropped", "lost")}

    def kept_documents(self) -> list:
        """For the `github_documents` check: every document the system keeps
        on GitHub (the control repository's state issues: the Status issue,
        the doctors' own, each ledger's shards) with its body's characters
        and its comments, and the tick's status feed with its bytes. From
        the one listing this run reads anyway."""
        out = []
        for issue in self.ledger_issues("the state issues") or []:
            if not isinstance(issue, dict) or not isinstance(issue.get("number"), int) or "pull_request" in issue:
                continue
            out.append({"number": issue["number"], "title": str(issue.get("title") or "")[:100], "url": str(issue.get("html_url") or "")[:300],
                        "created_at": issue.get("created_at"), "body_chars": len(issue.get("body") or ""),
                        "comments": issue["comments"] if isinstance(issue.get("comments"), int) else 0})
        feed = self.status_feed()[0]
        if isinstance(feed, dict):
            def size(value) -> int:
                return len(json.dumps(value, ensure_ascii=True, separators=(",", ":")))
            out.append({"number": 0, "title": "The tick's status feed", "url": str(feed.get("tick_url") or "")[:300], "created_at": None, "feed_bytes": size(feed),
                        # The lab's copy leaves `proposed_more` out (scripts/feed_mirror.py).
                        "mirror_bytes": size({k: v for k, v in feed.items() if k != "proposed_more"}),
                        "parts": sorted(((name, size(value)) for name, value in feed.items()), key=lambda part: -part[1])[:3]})
        return out

    def flow(self) -> dict | None:
        """The status feed's "worked on -> fully done", for the
        report (agentlib/doctor.py `flow_lines`): None without a control
        repository or a feed that carries it."""
        if not self.control_repo:
            return None
        status, _unread = self.status_feed()
        found = (status or {}).get("flow")
        waiting = status.get("review_waiting") if isinstance(status, dict) else None
        return dict(found, generated_at=status.get("generated_at"), **({"review_waiting": waiting} if waiting else {})) if isinstance(found, dict) else None

    def starts_refused(self) -> list:
        """The starts the ticks planned and Act refused (agentlib/refusedstarts.py), today and yesterday in the company's own
        days: [{day, causes: {reason: count}}], a day with none left out; [] when the ledger can't be read."""
        from agentlib import plancost, refusedstarts
        try:
            zone = getattr(self._configuration(), "tz", None) or timezone.utc
        except (OSError, ValueError, KeyError):
            zone = timezone.utc            # (no time zone data on this machine)
        today = self.now.astimezone(zone).date()
        comments = self.attempt("the Plan cost ledger", lambda: self.ledger(plancost.PLAN_COST_TITLE, self.now - timedelta(days=2), months=2), []) or []
        days: dict = {}
        for entry in refusedstarts.entries(comments, ACTIONS_BOT):
            day = entry["at"].astimezone(zone).date()
            if 0 <= (today - day).days <= 1:
                found = days.setdefault(day.isoformat(), {})
                for cause, count in entry["causes"].items():
                    found[cause] = found.get(cause, 0) + count
        return [{"day": day, "causes": days[day]} for day in sorted(days)]

    def improving(self) -> dict:
        """The weekly improvement check's input (agentlib/improvecheck.py):
        the store's `/v1/improving` for this business, from the file this
        run's `ledgers` job left (LEDGERS_FILE), the bottlenecks to hold a
        ticket for, and the state to keep (`improving_seen`). Without the
        file nothing new is named and what was named is kept."""
        from agentlib import improvecheck, ledgerread
        answer = ledgerread.improving(runtime.env("LEDGERS_FILE"), runtime.run_id())
        entries, self.improving_seen = improvecheck.plan(answer, self.improving_seen, self.now)
        return {"answer": answer, "entries": entries, "read": answer is not None}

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
            runs = self.attempt(f"{self.control_repo}: {name} runs", lambda name=name: self.engine.paginate(
                f"repos/{self.org}/{self.control_repo}/actions/workflows/{name}.yml/runs", {"created": f">={since}"}, key="workflow_runs",
                max_pages=MAX_TICK_RUN_PAGES), None)
            if runs is None:
                return {}
            out[name] = [{"id": r.get("id"), "created_at": r.get("created_at"), "event": r.get("event"), "url": r.get("html_url"),
                          "by": (r.get("triggering_actor") or r.get("actor") or {}).get("login"),
                          "by_type": (r.get("triggering_actor") or r.get("actor") or {}).get("type"),
                          "status": r.get("status"), "conclusion": r.get("conclusion"), "updated_at": r.get("updated_at")}
                         for r in runs if isinstance(r, dict)]
        out["heartbeat_failed"] = self.failed_beat(out["heartbeat"])
        # For `tick_duration`: whether the newest successful tick left its
        # answers for the next (the artifact `plan-kept`; one call). None when
        # it could not be read.
        newest = next((r for r in sorted(out["tick"], key=lambda r: str(r.get("created_at") or ""), reverse=True)
                       if r.get("status") == "completed" and r.get("conclusion") == "success" and isinstance(r.get("id"), int)), None)
        if newest is not None and callable(getattr(self.engine, "get", None)):
            found = self.attempt(f"{self.control_repo}: artifacts of tick {newest['id']}", lambda: self.engine.get(
                f"repos/{self.org}/{self.control_repo}/actions/runs/{int(newest['id'])}/artifacts"), None)
            names = [a.get("name") for a in (found or {}).get("artifacts") or [] if isinstance(a, dict)] if isinstance(found, dict) else None
            out["kept_answers"] = {"run": newest["id"], "url": newest.get("url"), "kept": None if names is None else "plan-kept" in names}
        return out

    def updates_refused(self, ticks: list) -> dict | None:
        """For the check of that name: what the account broker refused of the trackers' updates in the newest tick that told
        them, and in the newest one at least doctor.REFUSED_HOURS before it: {now, before}, each {url, at, count, rows}
        (scripts/tickets_tick.py writes the note). Not every tick tells: at most doctor.REFUSED_LOOK are asked for each. None
        when nothing was refused, or a note was not found or read."""
        done = sorted((r for r in ticks if r.get("status") == "completed" and r.get("conclusion") == "success" and isinstance(r.get("id"), int)
                       and doctor.parse_time(r.get("created_at"))), key=lambda r: r["created_at"], reverse=True)

        def note(runs: list) -> dict | None:
            for run in runs[:doctor.REFUSED_LOOK]:
                for job in [j for j in self.run_jobs(self.control_repo, run, what="jobs of tick", max_pages=1) if isinstance(j, dict) and isinstance(j.get("id"), int)][:2]:
                    notes = self.said(self.control_repo, run, job, f"{self.control_repo}: annotations of tick {run['id']}", "what the broker refused", ("updates_refused",))["notes"]
                    found = []
                    for each in [a for a in notes or [] if isinstance(a, dict) and a.get("title") == doctor.REFUSED_NOTE]:
                        try:
                            found.append(json.loads(str(each.get("message") or "")))
                        except ValueError:
                            continue
                    found = [f for f in found if isinstance(f, dict) and isinstance(f.get("rows"), list)]
                    if found:
                        return {"url": run.get("url"), "at": run["created_at"], "count": sum(f["count"] for f in found if type(f.get("count")) is int),
                                "rows": [row for f in found for row in f["rows"] if isinstance(row, dict)]}
            return None

        now = note(done)
        if now is None or not now["rows"]:
            return None
        edge = doctor.parse_time(now["at"]) - timedelta(hours=doctor.REFUSED_HOURS)
        before = note([r for r in done if doctor.parse_time(r["created_at"]) <= edge])
        if before is None:
            self.not_known("whether what the broker refuses now it refused before", self.control_repo, ("updates_refused",))
            return None
        return {"now": now, "before": before}

    def clock_ahead(self) -> dict | None:
        """What the newest finished run of clock-ahead.yml said (its note
        titled `clock-ahead`, tests/clock_ahead/say.py), for the check of
        that name: {url, at, days, whole, tests, more}. None when there is no
        run, no note, or it could not be read."""
        if not self.control_repo or self.unread("the clock-ahead run's result", self.control_repo, ("clock_ahead",)):
            return None
        where = f"repos/{self.org}/{self.control_repo}"
        runs = self.attempt(f"{self.control_repo}: the last run with the clock ahead", lambda: self.engine.paginate(
            f"{where}/actions/workflows/clock-ahead.yml/runs", {"status": "completed", "per_page": 1}, key="workflow_runs", max_pages=1), None)
        run = next((r for r in runs or [] if isinstance(r, dict) and isinstance(r.get("id"), int)), None)
        if run is None:
            return None
        jobs = self.attempt(f"{self.control_repo}: jobs of run {run['id']}", lambda: self.engine.paginate(
            f"{where}/actions/runs/{run['id']}/jobs", {"filter": "latest"}, key="jobs", max_pages=1), None)
        for job in [j for j in jobs or [] if isinstance(j, dict) and isinstance(j.get("id"), int)][:3]:
            notes = self.said(self.control_repo, run, job, f"{self.control_repo}: annotations of job {job['id']}", "the clock-ahead run's result", ("clock_ahead",))["notes"]
            said = next((str(a.get("message") or "") for a in notes or [] if isinstance(a, dict) and a.get("title") == "clock-ahead"), "")
            try:
                found = json.loads(said) if said else None
            except ValueError:
                found = None
            if isinstance(found, dict):
                return {**found, "url": run.get("html_url"), "at": run.get("created_at")}
        return None

    def failed_beat(self, beats: list) -> dict | None:
        """`heartbeat_failing`'s evidence: the newest finished heartbeat run,
        when it failed, with its failed job, step and error line (the job's
        first failure annotation that is not the runner's exit code line).
        None when the newest finished beat did not fail; best effort."""
        done = sorted((b for b in beats if b.get("status") == "completed" and b.get("conclusion") not in doctor.BEAT_IGNORED
                       and isinstance(b.get("id"), int) and b.get("created_at")), key=lambda b: b["created_at"], reverse=True)
        if not done or done[0].get("conclusion") not in doctor.BEAT_FAILED:
            return None
        run = done[0]
        found = {"id": run["id"], "url": run.get("url"), "job": "", "step": "", "error": ""}
        if self.unread("the failed heartbeat's cause", self.control_repo, ("heartbeat_failing",)):
            return {**found, "not_known": True}
        jobs = self.run_jobs(self.control_repo, run, what="jobs of the failed heartbeat", max_pages=1)
        job = next((j for j in jobs or [] if isinstance(j, dict) and j.get("conclusion") in doctor.BEAT_FAILED), None)
        if job is None:
            return found
        found["job"] = str(job.get("name") or "")[:80]
        found["step"] = next((str(s.get("name") or "")[:80] for s in job.get("steps") or [] if isinstance(s, dict) and s.get("conclusion") in doctor.BEAT_FAILED), "")
        if isinstance(job.get("id"), int):
            said = self.said(self.control_repo, run, job, f"{self.control_repo}: annotations of the failed heartbeat", "the failed heartbeat's cause", ("heartbeat_failing",))
            if said["notes"] is None and self.there(self.control_repo, self.engine):
                return {**found, "not_known": True}
            found["step"] = found["step"] or said["step"][:80]
            found["error"] = doctor.beat_error_line([n for n in said["notes"] or [] if isinstance(n, dict)])
        return found

    def last_failure(self, runs: list, what: str) -> dict | None:
        """The newest failed run of `runs` (a `tick_runs` list), with its
        failed job, step and error line, as `failed_beat` reads them; None
        when none failed. Best effort: what could not be read stays empty."""
        failed = sorted((r for r in runs if isinstance(r, dict) and r.get("status") == "completed" and r.get("conclusion") in doctor.BEAT_FAILED
                         and isinstance(r.get("id"), int) and r.get("created_at")), key=lambda r: r["created_at"], reverse=True)
        if not failed:
            return None
        return self.run_failure(failed[0], what)

    def run_failure(self, run: dict, what: str) -> dict:
        """One failed run's failed job, step and error line (`run`: a
        `tick_runs` entry, its `url` the run's page). What could not be read
        stays empty; `not_known` when the forge could not say why."""
        found = {"id": run["id"], "url": run.get("url"), "at": run.get("created_at"), "conclusion": run.get("conclusion"), "job": "", "step": "", "error": ""}
        if self.unread(f"the failed {what}'s cause", self.control_repo, ("planner_stopped",)):
            return {**found, "not_known": True}
        if run.get("conclusion") == "startup_failure":
            return found                 # it never started: no job, no annotation
        jobs = self.run_jobs(self.control_repo, run, what=f"jobs of the failed {what}", max_pages=1)
        job = next((j for j in jobs or [] if isinstance(j, dict) and j.get("conclusion") in doctor.BEAT_FAILED), None)
        if job is None:
            return found
        found["job"] = str(job.get("name") or "")[:80]
        found["step"] = next((str(s.get("name") or "")[:80] for s in job.get("steps") or [] if isinstance(s, dict) and s.get("conclusion") in doctor.BEAT_FAILED), "")
        if isinstance(job.get("id"), int):
            said = self.said(self.control_repo, run, job, f"{self.control_repo}: annotations of the failed {what}", f"the failed {what}'s cause", ("planner_stopped",))
            if said["notes"] is None and self.there(self.control_repo, self.engine):
                return {**found, "not_known": True}
            found["step"] = found["step"] or said["step"][:80]
            found["error"] = doctor.beat_error_line([n for n in said["notes"] or [] if isinstance(n, dict)])
        return found

    def failed_pages(self, name: str, status: str):
        """One part's runs that ended in `status`, newest created first, one
        page of ERROR_PAGE_RUNS at a time (`page` 1, 2, ...), read only as
        far as the caller takes them: a page shorter than asked for is the
        last, and GitHub lists at most 1,000 runs of a filtered list. A page
        that cannot be read ends the stream (a problem line says why)."""
        flow = doctor.PLANNER_PARTS[name][0]
        for page in range(1, ERROR_SEARCH_CAP // ERROR_PAGE_RUNS + 1):
            runs = self.attempt(f"{self.control_repo}: {name} runs that ended in {status}, page {page}", lambda page=page: self.engine.paginate(
                f"repos/{self.org}/{self.control_repo}/actions/workflows/{flow}/runs", {"status": status, "per_page": ERROR_PAGE_RUNS, "page": page},
                key="workflow_runs", max_pages=1), None)
            if runs is None:
                return
            for run in runs:
                if isinstance(run, dict) and isinstance(run.get("id"), int) and run.get("created_at") and run.get("conclusion") == status:
                    yield {"id": run["id"], "created_at": run["created_at"], "url": run.get("html_url"), "status": run.get("status"),
                           "conclusion": run.get("conclusion")}
            if len(runs) < ERROR_PAGE_RUNS:
                return

    def latest_error(self, name: str, skip=()) -> dict:
        """A manual run's search for a stopped part's latest available error
        line (control#6468): its failed runs from its whole history, newest
        created first, page by page (`failed_pages`, `failure` and
        `timed_out` merged by creation; a `startup_failure` never ran, so it
        has none), each read as `run_failure` reads one, until one has an
        error line that says something (`doctor.explains`: not only the
        runner's exit code line) or ERROR_LOOKUPS runs were read. `skip`: run ids already
        read. {found: the run's failure | None, read: runs read, why: '' |
        `not_known` | `budget`}."""
        streams = [self.failed_pages(name, status) for status in ERROR_STATUSES]
        merged = heapq.merge(*streams, key=lambda r: r["created_at"], reverse=True)
        read = 0
        for run in merged:
            if run["id"] in skip:
                continue
            if read >= ERROR_LOOKUPS:
                return {"found": None, "read": read, "why": "budget"}
            read += 1
            found = self.run_failure(run, name)
            if found.get("not_known"):
                return {"found": None, "read": read, "why": "not_known"}
            if doctor.explains(found.get("error")):
                return {"found": found, "read": read, "why": ""}
        return {"found": None, "read": read, "why": ""}

    def stale(self, name: str, runs: list | None, history: dict | None) -> bool:
        """Is this part's last success (the day's runs and its whole
        history) older than the company's limit, or is there none? Only
        then is its error line looked for before the day."""
        limit = timedelta(minutes=self.tick_minutes * self.planner_cycles)
        times = [doctor.parse_time(r.get("updated_at") or r.get("created_at")) for r in runs or []
                 if isinstance(r, dict) and r.get("status") == "completed" and r.get("conclusion") == "success"]
        last = ((history or {}).get("last_ok") or {}) if isinstance(history, dict) else {}
        times.append(doctor.parse_time(last.get("at")))
        newest = max((t for t in times if t), default=None)
        return newest is None or self.now - newest > limit

    def last_success(self, name: str) -> dict | None:
        """A manual run's last success of one part, from its
        whole success history: GitHub lists a filtered run list newest
        created first and at most 1,000 of them, so every page is read and
        the latest completion wins (a long run created earlier can finish
        after a later one). {read, last_ok: {at, created_at, url} | None};
        None when it could not be read."""
        flow = doctor.PLANNER_PARTS[name][0]
        runs = self.attempt(f"{self.control_repo}: {name} successes before the day", lambda: self.engine.paginate(
            f"repos/{self.org}/{self.control_repo}/actions/workflows/{flow}/runs", {"status": "success"}, key="workflow_runs",
            max_pages=HISTORY_PAGES), None)
        if runs is None:
            return None
        done = [r for r in runs if isinstance(r, dict) and r.get("status") == "completed" and r.get("conclusion") == "success"
                and doctor.parse_time(r.get("updated_at") or r.get("created_at"))]
        best = max(done, default=None, key=lambda r: doctor.parse_time(r.get("updated_at") or r.get("created_at")))
        return {"read": len(runs), "last_ok": {"at": best.get("updated_at") or best.get("created_at"), "created_at": best.get("created_at"),
                                               "url": best.get("html_url")} if best else None}

    def planner(self, runs: dict | None = None) -> dict:
        """What `check_planner_stopped` reads besides `tick_runs`:
        the company's cycle and limit, the kill switch as this job saw it,
        GitHub's state of tick.yml and heartbeat.yml (one a person switched
        off is a pause; read even when the runs are not), and the newest
        failed run of each with its step and error line. {} without a
        control repository."""
        if not self.control_repo:
            return {}
        runs = self.tick_runs() if runs is None else runs
        out = {"cycle_minutes": self.tick_minutes, "limit_cycles": self.planner_cycles, "enabled": self.enabled, "workflows": {}, "failed": {}}
        for flow in self.control_workflows() or []:
            path = flow.get("path") if isinstance(flow, dict) else None
            for name in doctor.PLANNER_PARTS:
                if path == f".github/workflows/{doctor.PLANNER_PARTS[name][0]}":
                    out["workflows"][name] = {"state": str(flow.get("state") or ""), "id": flow.get("id"), "url": flow.get("html_url")}
        if self.whole_history:
            out["history"] = {name: self.last_success(name) for name in doctor.PLANNER_PARTS}
        for name in doctor.PLANNER_PARTS:
            if not isinstance((runs or {}).get(name), list):
                continue
            newest = self._newest_failed(runs[name])
            known = runs.get("heartbeat_failed") if name == "heartbeat" else None
            if newest is None:
                out["failed"][name] = None
            elif isinstance(known, dict) and known.get("id") == newest.get("id"):
                # The failed beat `tick_runs` read already: no second read.
                out["failed"][name] = {**known, "at": newest.get("created_at"), "conclusion": newest.get("conclusion")}
            else:
                out["failed"][name] = self.last_failure(runs[name], name)
        if self.whole_history:
            self.search_errors(out, runs)
        return out

    def search_errors(self, out: dict, runs: dict | None) -> None:
        """A manual run's latest available error line for each stopped part
        (control#6468; docs/shift-doctor.md, "A manual run reads further
        back"): when the day held no failed run of it, or its newest failed
        run left no error line, `latest_error` looks further back. The day's
        newest failed run stays the one named; an older run's line is added
        as `earlier`, or stands in its place when the day held none.
        `out["error_search"]` says, per part, how many runs it read and why
        it stopped."""
        out["error_search"] = {}
        for name in doctor.PLANNER_PARTS:
            day = (runs or {}).get(name) if isinstance((runs or {}).get(name), list) else None
            history = (out.get("history") or {}).get(name)
            newest = out["failed"].get(name)
            if isinstance(newest, dict) and (doctor.explains(newest.get("error")) or newest.get("not_known")):
                continue
            if not self.stale(name, day, history):
                continue
            skip = {newest["id"]} if isinstance(newest, dict) and newest.get("id") else set()
            search = self.latest_error(name, skip)
            out["error_search"][name] = {"read": search["read"], "why": search["why"]}
            found = search["found"]
            if found is None:
                continue
            found = {**found, "earlier": True}
            if isinstance(newest, dict):
                out["failed"][name] = {**newest, "earlier": found}
            else:
                out["failed"][name] = found

    def planner_watch_tickets(self, data: dict) -> list | None:
        """The planner watch's open tickets (agentlib/doctor.py
        `planner_watch_tickets`), read only when the doctor would file a
        `heartbeat_failing` ticket of its own (it fires and the state holds
        none): one planner stop is one ticket, whichever files it first.
        While the engine runs at GitHub for a control repository that moved,
        the watch's ticket is one of its records there (scripts/planner_watch.py
        `at_github`). [] when not read; None when it could not be read."""
        if not self.control_repo or "heartbeat_failing" in self.held_checks:
            return []
        probe = {**data, "planner_watch_tickets": []}
        if not [f for f in doctor.check_heartbeat_failing(probe) if f.action == "ticket"]:
            return []
        gh, label = self.gh, self.filed_label
        if self.at_copy(self.control_repo):
            cfg = self._configuration()
            gh, label = self.engine, cfg.label("state") if cfg else "agent-state"
        issues = self.attempt(f"{self.control_repo}: the planner watch's tickets", lambda: runtime.labelled_issues(
            gh, self.org, self.control_repo, label, "open"), None)
        return None if issues is None else doctor.planner_watch_tickets(issues)

    @staticmethod
    def _newest_failed(runs: list) -> dict | None:
        failed = [r for r in runs if isinstance(r, dict) and r.get("status") == "completed" and r.get("conclusion") in doctor.BEAT_FAILED and r.get("created_at")]
        return max(failed, key=lambda r: r["created_at"], default=None)

    def closed_pulls(self, name: str) -> list:
        """Share the recent closed-pull page between stacked pulls and friction."""
        cache = self.__dict__.setdefault("_closed_pulls", {})
        if name not in cache:
            cache[name] = self.attempt(f"{name}: closed pull requests", lambda: self.gh.closed_pulls(self.org, name), []) or []
        return cache[name]

    # -- stacked pull requests, for stranded merges
    def stacked_pulls(self) -> list:
        out = []
        since = _since(self.now, STACK_DAYS * 24)
        for repo in self.repos:
            name, default = repo["name"], repo.get("default_branch") or "main"
            pulls = self.closed_pulls(name)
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
                if self.there(name) and self.not_known("whether a stacked change reached the default branch", name, ("stranded",)):
                    continue            # its files come without their lines there
                item["content"] = self.content(name, default, pull.get("number"))
                out.append(item)
        return out

    MAIN_COMMITS = 40                 # a repository's newest commits of its default branch looked at, each until proven

    def unproven_main(self) -> list:
        """The last day's commits on each default branch that no green run of
        the required checks proves (agentlib/doctor.py `check_unproven_main`).
        A commit is proven by its own checks, by those of the head its pull
        request was merged at (a gate's squash), or by the merge queue's test of
        the same content: a commit of its pull request's `merge-queue/<base>/
        pr-<N>` runs with the very same tree. A squash merged moments before
        one so proven was in the same batch, under the same green test. What
        must be green is the doctor's `required_checks` for the repository;
        where it names none, some check succeeded and none failed. Proven
        commits are kept (`proven_main`) and not read again, for as long as
        this looks at them: until 2026-12-26 the last 1,000 were kept, and
        they were 40% of the doctor's own page. Each is kept with when it
        landed, and one out of the window goes even while a repository can't
        be read (control#6962: until then one unread repository kept them all,
        a day's more each day)."""
        out, since = [], _since(self.now, doctor.UNPROVEN_HOURS)
        known, met, unread, when = set(self.proven_main), [], [], {}
        for repo in self.repos:
            name, branch = repo["name"], repo.get("default_branch") or "main"
            if self.there(name):
                out += self.unproven_there(name, branch, since, known, met, unread, when)
                continue
            if doctor.parse_time(repo.get("pushed_at")) is not None and doctor.iso(doctor.parse_time(repo["pushed_at"])) < since:
                continue
            commits = self.attempt(f"{name}: {branch}'s commits", lambda name=name, branch=branch: self.gh.get(
                f"repos/{self.org}/{name}/commits", sha=branch, per_page=self.MAIN_COMMITS), None)
            if not commits:
                unread += [name] if commits is None else []
                continue
            paths = self.attempt(f"{name}: workflows", lambda name=name, branch=branch: self.gh.workflow_paths(self.org, name, branch), None)
            if not paths:
                unread += [name] if paths is None else []
                continue                                  # nothing checks this repository
            # When each landed: no earlier than any commit under it, whatever its own date says
            # (a fast-forwarded change keeps the time it was written).
            landed, latest = {}, None
            for commit in reversed(commits):
                own = doctor.parse_time((((commit.get("commit") or {}).get("committer")) or {}).get("date"))
                latest = max((t for t in (own, latest) if t is not None), default=None)
                landed[commit.get("sha")] = latest
            batch = None                                  # the landing time of a newer squash proven by the queue's test
            for commit in commits:                        # newest first
                sha, inner = str(commit.get("sha") or ""), commit.get("commit") or {}
                at = landed.get(sha)
                if at is not None and self.now - at > timedelta(hours=doctor.UNPROVEN_HOURS):
                    break
                squash = re.search(r"\(#([0-9]+)\)$", str(inner.get("message") or "").split("\n", 1)[0])
                if not re.fullmatch(r"[0-9a-f]{40}", sha) or at is None:
                    continue
                if sha in known:
                    met.append(sha)
                    when[sha] = doctor.iso(at)
                    batch = at if squash else None
                    continue
                try:
                    why, queued = self._proof(name, branch, sha, str((inner.get("tree") or {}).get("sha") or ""), int(squash.group(1)) if squash else 0)
                except (GitHubError, OSError, ValueError) as error:
                    self.problems.append(f"{name}@{sha[:12]}: checks: {getattr(error, 'status', type(error).__name__)}")
                    self.unproven("Collector.unproven_main")
                    continue
                if why and squash and batch is not None and timedelta(0) <= batch - at <= timedelta(minutes=3):
                    why, queued = "", True
                if not why:
                    met.append(sha)
                    when[sha] = doctor.iso(at)
                    batch = at if queued and squash else None
                    continue
                batch = None
                out.append({"repo": name, "branch": branch, "sha": sha, "title": str(inner.get("message") or "").split("\n", 1)[0][:120], "why": why,
                            "minutes": round(doctor.minutes(at, self.now), 1)})
        # A repository that was not read may still have some of the old ones in its day: those still in it are kept. One kept
        # before its landing was written down (a state from before control#6962) is kept only then, for this run alone: it counts
        # as landed at the window's start, so the next run drops it and the cap below drops it before any dated one.
        old = {sha: self.proven_landed.get(sha) or (since if unread else "") for sha in self.proven_main}
        kept = {sha: at for sha, at in old.items() if at >= since}
        kept.update({sha: when[sha] for sha in met})
        # Over the cap, this run's own proofs go last, then the newest landed.
        newest = set(sorted(kept, key=lambda sha: (sha in when, kept[sha]))[-1000:])
        self.proven_main = [sha for sha in kept if sha in newest]
        self.proven_landed = {sha: kept[sha] for sha in self.proven_main}
        return out

    def proven_state(self) -> dict:
        """The proven commits as the doctor's state keeps them: their shas, and when each landed."""
        return {"shas": list(self.proven_main), "landed": {sha: self.proven_landed[sha] for sha in self.proven_main if sha in self.proven_landed}}

    def unproven_there(self, name: str, branch: str, since: str, known: set, met: list, unread: list | None = None, when: dict | None = None) -> list:
        """The same on the lab forge. Main moves there to the very commit that was tested (its pull request's `candidate/pr-<n>`),
        so a commit's own checks are its proof: those main's rule asks for, else as `_green` has it. A status is no proof, for any
        job of the repository can write one: `check_runs` there are the workflows' jobs alone. `met` gets the proven commits
        of the day, `when` when each of them landed, `unread` the repository's name when it could not be read."""
        out, unread, when = [], [] if unread is None else unread, {} if when is None else when
        required = self.attempt(f"{name}: {branch}'s rule", lambda: self.gh.required_checks(self.org, name, branch), None)
        commits = self.attempt(f"{name}: {branch}'s commits", lambda: self.gh.commits_since(self.org, name, since, self.MAIN_COMMITS), None)
        if commits is None or required is None:
            unread.append(name)
        if commits and not required:
            paths = self.attempt(f"{name}: workflows", lambda: self.gh.workflow_paths(self.org, name, branch), None)
            if not paths:
                unread += [name] if paths is None else []
                return []                                 # nothing checks this repository
        for commit in (commits or []) if required is not None else ():
            sha, inner = commit["sha"], commit.get("commit") or {}
            at = doctor.parse_time((inner.get("committer") or {}).get("date"))
            if sha in known:
                met.append(sha)
                when[sha] = doctor.iso(at or self.now)
            if sha in known or at is None:
                continue
            why = self.attempt(f"{name}@{sha[:12]}: checks", lambda sha=sha: self._green(name, sha, sorted(required)), None)
            if why:
                out.append({"repo": name, "branch": branch, "sha": sha, "title": str(inner.get("message") or "").split("\n", 1)[0][:120], "why": why,
                            "minutes": round(doctor.minutes(at, self.now), 1)})
            elif why is not None:
                met.append(sha)
                when[sha] = doctor.iso(at)
        return out

    def _proof(self, name: str, branch: str, sha: str, tree: str, number: int) -> tuple:
        """(why nothing proves this commit, or ''; whether the queue's test of it did)."""
        why = self._green(name, sha)
        if not why or not number:
            return why, False
        # The head its pull request merged at: a gate's squash is another commit, with the same green change.
        pull = self.gh.get(f"repos/{self.org}/{name}/pulls/{number}") or {}
        head = str((pull.get("head") or {}).get("sha") or "")
        if pull.get("merge_commit_sha") == sha and re.fullmatch(r"[0-9a-f]{40}", head) and head != sha and not self._green(name, head):
            return "", False
        if not tree:
            return why, False
        runs = (self.gh.get(f"repos/{self.org}/{name}/actions/runs", branch=f"merge-queue/{branch}/pr-{number}", event="push", per_page=50) or {}).get("workflow_runs") or []
        for tested in list(dict.fromkeys(str(r.get("head_sha") or "") for r in runs))[:4]:
            if re.fullmatch(r"[0-9a-f]{40}", tested) and (self.gh.get(f"repos/{self.org}/{name}/git/commits/{tested}") or {}).get("tree", {}).get("sha") == tree:
                if not self._green(name, tested):
                    return "", True
        return why, False

    def _green(self, name: str, sha: str, required: list | None = None) -> str:
        """Why this commit's own checks are not green, or ''."""
        found: dict = {}
        for check in self.gh.check_runs(self.org, name, sha):
            found.setdefault(str(check.get("name")), []).append(str(check.get("conclusion") or check.get("status") or "missing"))
        required = (self.proof_checks.get(name) or []) if required is None else required
        for check in required:
            got = found.get(check)
            if not got or "success" not in got:
                return f"its required check `{check}` " + (f"is {got[0].replace('_', ' ')}" if got else "never ran")
        if not required and not any("success" in got for got in found.values()):
            return "no check succeeded on it" if found else "no check ran on it"
        bad = sorted(check for check, got in found.items() if (check in required or not required)
                     and any(c in ("failure", "timed_out", "startup_failure", "action_required") for c in got))
        return f"its check `{bad[0]}` failed" if bad else ""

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
            if self.there(name) and self.not_known("pull requests whose checks never began", name, ("no_checks", "stalled_pulls")):
                continue                # its checks run on a test branch, not on the pull request's own commit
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

    def behind_many(self, name: str, pulls: list) -> dict:
        """{(base branch, head commit): how many commits the base has that the
        head lacks} for `pulls` of a repository, a few queries for all."""
        pairs = [(str(p["base"]), p["head_sha"]) for p in pulls if p.get("base") and re.fullmatch(r"[0-9a-f]{40}", str(p.get("head_sha") or ""))]
        return self.attempt(f"{name}: how far behind its pull requests are", lambda: self.gh.behind_many(self.org, name, pairs), {}) if pairs else {}

    def conflicts(self) -> dict:
        """{repository: {number: CONFLICTING, MERGEABLE or UNKNOWN}} for every
        open pull request. GitHub works it out only once it is asked, so what
        it doesn't know yet is asked again after a moment."""
        out: dict = {}
        asking = [repo["name"] for repo in self.repos if self.open_pulls(repo["name"])]
        for n in range(CONFLICT_ASKS):
            if n:
                self.wait(CONFLICT_WAIT_SECONDS)
            for name in asking:
                found = self.attempt(f"{name}: which pull requests conflict", lambda name=name: self.gh.pull_conflicts(self.org, name), None)
                if found is not None:
                    out[name] = found
            asking = [name for name in asking if "UNKNOWN" in out.get(name, {}).values()]
            if not asking:
                break
        return out

    def stalled_pulls(self) -> list:
        """For the `stalled_pulls` check: every open pull request GitHub says
        conflicts with its base, each with how far it is behind its base,
        whose head it is (an agent branch of the same repository is a
        ghost's) and whether it is labelled stuck. The ones with no checks
        for their head come from `no_checks`. The open lists have all of it
        but the conflict and the count, which one query answers for many."""
        from agentlib import markers
        out, unknown = [], 0
        for name, states in self.conflicts().items():
            found = []
            for pull in self.open_pulls(name):
                number, state = pull.get("number"), states.get(pull.get("number"))
                if state in ("UNKNOWN", "DRAFT"):           # (of a draft the lab forge never says)
                    unknown += 1
                    self.left_unread(f"stalled:{name}#{number}")
                head, base = pull.get("head") or {}, pull.get("base") or {}
                sha = str(head.get("sha") or "")
                if state != "CONFLICTING" or not re.fullmatch(r"[0-9a-f]{40}", sha):
                    continue
                same = ((head.get("repo") or {}).get("full_name") or "").lower() == f"{self.org}/{name}".lower()
                found.append({"repo": name, "number": number, "title": str(pull.get("title") or "")[:200], "url": pull.get("html_url"), "head_sha": sha,
                              "base": base.get("ref"),
                              "ghost": bool(same and markers.issue_from_branch(str(head.get("ref") or "")) is not None),
                              "author": str((pull.get("user") or {}).get("login") or "")[:60],
                              "stuck": any((label.get("name") or "") == self.stuck_label for label in pull.get("labels") or []),
                              "draft": bool(pull.get("draft")), "updated_at": pull.get("updated_at")})
            behind = self.behind_many(name, found)
            out += [{**pull, "behind_by": behind.get((str(pull["base"]), pull["head_sha"]))} for pull in found]
        if unknown:
            self.problems.append(f"stalled pull requests: whether {unknown} open pull requests conflict isn't known")
        return out

    # The open pull requests whose queue records `queued_again` reads a run, the latest touched first.
    QUEUED_AGAIN_MOST = 40

    def queued_again(self) -> list:
        """For the `queued_again` check: each open pull request touched in the
        last day in a repository the merge queue serves (projects.yml
        `merge_queue`), how often its present head was queued, and why the
        queue last took it out. One read of its comments each."""
        from agentlib import mergequeue, projects
        try:
            registry = projects.load()
        except (projects.ProjectsError, OSError, UnicodeDecodeError):
            registry = None
        served = {p.name.lower() for p in registry.projects if p.merge_queue} if registry else set()
        since = (self.now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        pulls = [(str(pull.get("updated_at") or ""), repo["name"], pull) for repo in self.repos if repo["name"].lower() in served for pull in self.open_pulls(repo["name"])]
        out = []
        for _at, name, pull in sorted((p for p in pulls if p[0] >= since), key=lambda p: p[0], reverse=True)[:self.QUEUED_AGAIN_MOST]:
            number, sha = pull.get("number"), str((pull.get("head") or {}).get("sha") or "")
            comments = self.attempt(f"{name}#{number}: its merge queue records", lambda n=name, i=number: self.gh.comments(self.org, n, i), []) or []
            times, reason = mergequeue.times_queued(comments, sha, self.queue_logins)
            if times > 1:
                out.append({"repo": name, "number": number, "title": str(pull.get("title") or "")[:200], "url": pull.get("html_url"), "head_sha": sha,
                            "times": times, "reason": reason[:400]})
        return out

    def gated_waiting(self) -> list:
        """For the `gated_waiting` check: every open pull request the tick put
        on the coordinator's lane because only a person may merge it (its
        Stalls line, agentlib/stall.py), still at that head, with since when.
        From the ledger and the open lists other checks read; no call of its own."""
        from agentlib import stall
        from agentlib.github import ACTIONS_BOT
        since: dict = {}
        for line in stall.lines(self.ledger(stall.TITLE), ACTIONS_BOT):
            if line["shape"] == "gate" and line["step"] == "lane":
                since.setdefault((line["repo"], line["pr"], line["sha"]), line["at"])
        out, known = [], {repo["name"] for repo in self.repos}
        for (repo, number, sha), at in sorted(since.items()):
            for pull in self.open_pulls(repo) if repo in known else ():
                if pull.get("number") == number and (pull.get("head") or {}).get("sha") == sha:
                    out.append({"repo": repo, "number": number, "title": str(pull.get("title") or "")[:200], "url": pull.get("html_url"), "head_sha": sha,
                                "since": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                "queued": any((label.get("name") or "") == "merge-queue" for label in pull.get("labels") or [])})
        return out

    def pin_pull(self) -> dict:
        """For the `shipping_stuck` check: the lab's pin bot's open pull request ({} when there is
        none), from the open list already read; past doctor.PIN_PULL_MINUTES also how `validate`
        ended for each of its heads (one call)."""
        # The bot's own, by the broker's rules (broker/labpins.py `_pin_pull`). The lab forge doesn't say which account is a bot's, and
        # lands it without a label: there it goes by its branch and title, and whether it waits in the queue isn't said.
        there = self.there(self.lab_repo)
        base = next((r.get("default_branch") for r in self.repos if r["name"] == self.lab_repo), None) or "master"
        ours = (p for p in (self.open_pulls(self.lab_repo) if self.lab_repo else [])
                if (p.get("head") or {}).get("ref") == doctor.PIN_PULL_BRANCH and (there or (p.get("user") or {}).get("type") == "Bot") and not p.get("draft")
                and (p.get("base") or {}).get("ref") == base
                and (((p.get("head") or {}).get("repo") or {}).get("full_name") or "").lower() == f"{self.org}/{self.lab_repo}".lower()
                and str(p.get("title") or "").startswith("Lab follows main:"))
        pull = next(ours, None)
        since = doctor.parse_time((pull or {}).get("created_at"))
        if not since:
            return {}
        out = {"number": pull.get("number"), "title": pull.get("title"), "url": pull.get("html_url"), "created_at": pull.get("created_at"),
               "queued": any((label.get("name") or "") == "merge-queue" for label in pull.get("labels") or [])}
        if there:
            out["queued"] = None
        elif doctor.minutes(since, self.now) >= doctor.PIN_PULL_MINUTES:
            runs = self.attempt(f"{self.lab_repo}: the pin pull request's checks", lambda: self.gh.get(
                f"repos/{self.org}/{self.lab_repo}/actions/workflows/validate.yml/runs", branch=doctor.PIN_PULL_BRANCH, event="pull_request",
                created=f">={pull['created_at']}", per_page=100), {}) or {}
            heads: dict = {}
            for run in runs.get("workflow_runs") or []:         # newest first: a head's last run is its answer
                heads.setdefault(run.get("head_sha"), str(run.get("conclusion") or "not finished"))
            ends = list(heads.values())
            out["checks"] = {word: ends.count(word) for word in set(ends)}
        return out

    def idle_pulls(self) -> list:
        """For the `stalled_pulls` check's idle kind: open pull
        requests with no update for doctor.IDLE_PULL_DAYS, from the open
        lists already read for the stalls (no call of its own)."""
        cutoff = self.now - timedelta(days=doctor.IDLE_PULL_DAYS)
        out = []
        for repo in self.repos:
            name = repo["name"]
            for pull in self.open_pulls(name):
                updated = doctor.parse_time(pull.get("updated_at"))
                if not isinstance(pull.get("number"), int) or updated is None or updated > cutoff:
                    continue
                head = pull.get("head") or {}
                out.append({"repo": name, "number": pull["number"], "title": str(pull.get("title") or "")[:200], "url": pull.get("html_url"),
                            "head_sha": str(head.get("sha") or ""), "head_ref": str(head.get("ref") or ""),
                            "same_repo": ((head.get("repo") or {}).get("full_name") or "").lower() == f"{self.org}/{name}".lower(),
                            "author": str((pull.get("user") or {}).get("login") or "")[:60], "draft": bool(pull.get("draft")),
                            "updated_at": pull.get("updated_at")})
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
        if not self.lab_repo or self.unread("the lanes' settings", self.lab_repo, ("lanes", "stuck")):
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
        listing = self.attempt(f"{self.lab_repo}: {doctor.BUSINESS_DIR}", lambda: homeaddress.folder(self.gh, self.org, self.lab_repo, doctor.BUSINESS_DIR), None)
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

    def texts(self, repo: str, paths: list, ref: str) -> dict:
        """{path: its text at `ref`, "" for one that isn't there} for files of a repository, many to a query."""
        found = self.attempt(f"{repo}: {len(paths)} files", lambda: self.gh.files_many(self.org, repo, ref, paths), {}) if paths else {}
        return {path: found.get(path) or "" for path in paths}

    def lab_running(self) -> dict:
        """What the lab repository's pin bot knows of the services it pins (agentlib/doctor.py
        `check_outages`): every pinned workload from `pins/sources.yaml` ({source, namespace,
        deployment}), and its running check's last word from the open issue "Lab follows main:
        running vs pinned" (its `lab-running-state` block: each source's state and, for one that
        broke the lab, the pod and its last start's lines). {} without a lab repository."""
        if not self.lab_repo or self.unread("what its pins run", self.lab_repo, ("outages",)):
            return {}
        repo = next((r for r in self.repos if r["name"] == self.lab_repo), None)
        ref = (repo or {}).get("default_branch") or "master"
        text = self.pin_sources_text(ref)
        out = {"workloads": doctor.parse_pin_workloads(text or ""), "state": None, "state_at": None}
        # The running check ends with the move, and so does its issue. The lab's own numbers still find a pinned service that is down.
        if self.there(self.lab_repo):
            self.not_known("the last lines of a pinned service that broke", self.lab_repo)
            return out
        issues = self.attempt(f"{self.lab_repo}: the running check's issue", lambda: self.gh.get(
            f"repos/{self.org}/{self.lab_repo}/issues", state="open", creator="github-actions[bot]", per_page=100), []) or []
        issue = next((i for i in issues if isinstance(i, dict) and i.get("title") == doctor.LAB_RUNNING_ISSUE and "pull_request" not in i), None)
        if issue:
            out["state"] = doctor.parse_lab_running_state(str(issue.get("body") or ""))
            out["state_at"] = issue.get("updated_at")
        return out

    def pin_sources_text(self, ref: str) -> str | None:
        """The lab repository's pins/sources.yaml, read once a snapshot."""
        if not hasattr(self, "_pin_sources_text"):
            self._pin_sources_text = self.attempt(f"{self.lab_repo}: {doctor.PIN_SOURCES_FILE}", lambda: _raw_file(
                self.gh, self.org, self.lab_repo, doctor.PIN_SOURCES_FILE, ref), None)
        return self._pin_sources_text

    def pins(self) -> list:
        if not self.lab_repo or self.unread("the images it pins", self.lab_repo, ("pins",)):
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
        pins, values_text = [], self.texts(self.lab_repo, sorted(paths), ref)
        for path, text in values_text.items():
            pins += doctor.parse_pins(text, path, self.org)
        chart_templates: dict = {}

        def templates(chart: str) -> dict:
            if chart not in chart_templates:
                chart_templates[chart] = self.texts(self.lab_repo, sorted(templates_of.get(chart, []))[:MAX_TEMPLATES], ref)
            return chart_templates[chart]
        known = {r["name"] for r in self.repos} | ({self.control_repo} if self.control_repo else set())
        # An image built on the forge can't be told from one whose source wasn't found: while a
        # repository has moved that this job can't read, no run of `pins` is a clean pass (`checks_that_ran`).
        for name in sorted(known):
            self.unread("an image's pushed digest", name, ("pins",))
        self.built_there, store = {}, ""
        if any(self.there(name) for name in known) or any(pin.get("store") for pin in pins):
            sources, store = doctor.parse_pin_sources(self.pin_sources_text(ref) or "")
            self.built_there = {image: name for image, name in sources.items() if name in known and self.there(name)}
        out = []
        for pin in pins[:MAX_PINS]:
            source = self.source(pin, known)
            if not source:
                if pin.get("store"):
                    self.problems.append(f"pins: which repository builds `{pin['image']}` of the lab's own store isn't in {doctor.PIN_SOURCES_FILE}")
                    self.unread_checks = getattr(self, "unread_checks", set()) | {"pins"}
                continue
            if not source.get("store") and self.not_known("the newest build of an image that is in no list of the lab's own store", source["repo"], ("pins",)):
                continue                 # no build, drift or ticket from what can't be read on the forge
            if source.get("store") and not pin.get("store"):
                pin["moves_to"] = f"{store or '<the lab store>'}/engine/{pin['image']}"
            pin.update(source_repo=source["repo"], latest=self.latest_build(source, pin))
            if len(out) < MAX_DRIFT_PINS:
                pin["drift"] = self.drift(source, pin)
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

    def drift(self, source: dict, pin: dict) -> dict | None:
        """What the image copies (its Dockerfile's COPY lines on the default
        branch, the Dockerfile its workflow builds) that changed after the
        pinned commit: {files, oldest_at, dockerfile}, {} when nothing did,
        None when it could not be read. agentlib/doctor.py `check_pins`."""
        repo = source["repo"]
        default = next((r.get("default_branch") for r in self.repos if r["name"] == repo), None) or "main"
        built_by = doctor.STORE_BUILDER if source.get("store") else source.get("path")
        workflow = self.attempt(f"{repo}: {built_by}", lambda: _raw_file(self.gh, self.org, repo, built_by), "") if built_by else ""
        found = (doctor.store_dockerfile_of if source.get("store") else doctor.dockerfile_of)(workflow or "", pin["image"])
        if not found:
            return None
        path, context = found
        text = self.attempt(f"{repo}: {path}", lambda: _raw_file(self.gh, self.org, repo, path, default), "")
        if not text:
            return None
        sources = doctor.copy_sources(text, path, context)
        compare = self.attempt(f"{repo}: compare {pin['sha'][:12]}...{default}", lambda: self.gh.get(
            f"repos/{self.org}/{repo}/compare/{pin['sha']}...{default}"), None)
        if not isinstance(compare, dict) or compare.get("status") not in ("ahead", "diverged", "identical", "behind"):
            return None
        changed = sorted({f.get("filename") for f in compare.get("files") or [] if doctor.touches(str(f.get("filename") or ""), sources)})
        if not changed:
            return {}
        # When the oldest change to them landed: the first commit after the pin that touched one.
        # (GitHub's comparison lists at most 300 files and 250 commits: the dates are read per file, after the pinned commit's own.)
        base = compare.get("base_commit")
        if source.get("store"):             # the forge's comparison doesn't carry it
            base = self.attempt(f"{repo}: commit {pin['sha'][:12]}", lambda: self.gh.commit(self.org, repo, pin["sha"]), None)
            if base is None:
                return None
        pinned_at = (((base or {}).get("commit") or {}).get("committer") or {}).get("date")
        dates = []
        for name in changed[:MAX_DRIFT_FILES]:
            query = {"path": name, "per_page": 30} if source.get("store") else {
                "sha": default, "path": name, "per_page": 30, **({"since": pinned_at} if pinned_at else {})}
            commits = self.attempt(f"{repo}: commits to {name}", lambda query=query: self.gh.request(
                "GET", f"repos/{self.org}/{repo}/commits", query), []) or []
            dates += [((c.get("commit") or {}).get("committer") or {}).get("date") for c in commits if isinstance(c, dict)]
        dates = sorted(d for d in dates if isinstance(d, str) and (not pinned_at or d > pinned_at))
        return {"files": changed[:20], "oldest_at": dates[0] if dates else None, "dockerfile": path}

    def source(self, pin: dict, known: set) -> dict | None:
        """Which repository and workflow build an image: remembered from an
        earlier run (the state), else the commit's repository by search and
        the workflow file there that names the image."""
        there = getattr(self, "built_there", {}).get(pin["image"])
        if there:
            return {"repo": there, "store": True, "name": "Publish lab images", "path": f".forgejo/workflows/{doctor.STORE_PUBLISH_FILE}"}
        if pin.get("store"):
            return None
        cached = self.pin_sources.get(pin["image"])
        if isinstance(cached, dict) and cached.get("repo") in known and isinstance(cached.get("workflow"), int) and len(pin["sha"]) == 40:
            return cached
        found = self.attempt(f"search for commit {pin['sha'][:12]}", lambda: self.left.get("search/commits", q=f"hash:{pin['sha']} org:{self.org}"), {}) or {}
        items = [item for item in found.get("items") or [] if (item.get("repository") or {}).get("name") in known
                 and str(item.get("sha") or "").startswith(pin["sha"])]
        if not items:
            return None
        repo = items[0]["repository"]["name"]
        pin["sha"] = items[0]["sha"]  # a `git describe` tag names a short one
        if self.on_forge(repo):
            return {"repo": repo}       # `pins` says what isn't known of it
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
        if source.get("store"):
            text = self.attempt(f"{source['repo']}: {path}", lambda: _raw_file(self.gh, self.org, source["repo"], path), "") or ""
            words = set(re.split(r"[^a-z0-9_]+", " ".join(doctor.store_runner(text)).lower()))
            return [f"linux/{arch}" for arch in sorted({doctor.ARCHS[word] for word in words & set(doctor.ARCHS)})] or None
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
        if source.get("store") and self.there(repo):
            return self.latest_there(source, pin)
        if self.not_known("an image's pushed digest", repo, ("pins",)):
            return None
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
                log = self.attempt(f"{repo}: log of job {job.get('id')}", lambda job=job: self.gh.job_log_tail(self.org, repo, job["id"], PUBLISH_LOG_TAIL), "", gone=LOG_GONE) or ""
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

    def latest_there(self, source: dict, pin: dict) -> dict | None:
        """`latest_build` for an image the lab forge builds: from the newest run of the publishing workflow on the default branch back to
        the pinned commit's, the first whose job for this image succeeded (`newer_since`: when the oldest of them did). A run builds only
        the images that changed, and one that failed for another image counts for this one. A commit whose required checks aren't green has
        no build that counts: the lab's pin bot leaves it alone too. None: no newer build, or it isn't known."""
        repo, image = source["repo"], pin["image"]
        default = next((r.get("default_branch") for r in self.repos if r["name"] == repo), None) or "main"
        runs = self.attempt(f"{repo}: runs of {source['name']}", lambda: self.gh.get(
            f"repos/{self.org}/{repo}/actions/workflows/{doctor.STORE_PUBLISH_FILE}/runs", branch=default, event="push", per_page=MAX_STORE_RUNS), None)
        if not isinstance(runs, dict):
            return None
        required = self.attempt(f"{repo}: {default}'s rule", lambda: self.gh.required_checks(self.org, repo, default), None)
        if required is None:
            return None
        listed, newer, reached = runs.get("workflow_runs") or [], [], False
        for run in listed:
            if str(run.get("head_sha") or "").startswith(pin["sha"]):
                reached = True
                break
            jobs = self.run_jobs(repo, {**run, "place": "forge"})
            if not jobs:                # each run has one at least, so these were not read
                self.unread_checks = getattr(self, "unread_checks", set()) | {"pins"}
            job = next((j for j in jobs if j.get("name") == f"Publish ({image})" and j.get("conclusion") == "success"), None)
            sha = str(run.get("head_sha") or "")
            if job and (sha in self.proven_main or self.attempt(f"{repo}@{sha[:12]}: checks", lambda sha=sha: self._green(repo, sha, sorted(required)), None) == ""):
                newer.append((run, job))
        if not newer:
            if not reached and len(listed) >= MAX_STORE_RUNS:
                self.not_known(f"whether an image has a newer build than its pin, past the newest {MAX_STORE_RUNS} runs", repo, ("pins",))
            return None
        run, job = newer[0]
        done = [str(j.get("completed_at") or r.get("updated_at") or "") for r, j in newer]
        said = self.attempt(f"{repo}: log of job {job.get('id')}", lambda: self.gh.job_said(self.org, repo, job["id"]), None)
        pin["newer_since"] = min(done) or None
        return {"sha": run.get("head_sha"), "run_id": run.get("id"), "url": run.get("html_url"), "completed_at": done[0], "workflow": run.get("name") or source["name"],
                "digest": doctor.store_digest((said or {}).get("notes") or [], image, str(run.get("head_sha") or ""))}

    # -- releases and tags
    def tags_and_releases(self) -> tuple[list, list]:
        tag_runs, releases = [], []
        since = _since(self.now, TAG_DAYS * 24)
        for repo in self.repos:
            name = repo["name"]
            listed = self.from_left(f"{name}: releases", lambda name=name: self.left.get(f"repos/{self.org}/{name}/releases", per_page=20), "tags_and_releases")
            if not listed:
                continue
            runs = self.from_left(f"{name}: tag runs", lambda name=name: self.left.paginate(
                f"repos/{self.org}/{name}/actions/runs", {"event": "push", "created": f">={since}"}, key="workflow_runs", max_pages=2), "tags_and_releases")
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

    def release_schedule(self, releases: list) -> list[dict]:
        """For the `release_stalled` check: each repository on a release schedule (it keeps an
        open issue labelled `release-schedule`, as a repository's release-schedule.yml does)
        whose newest release is RELEASE_STALLED_WEEKDAYS weekdays old or older: that release,
        how many commits its default branch has since, what the schedule last said (the
        issue's section between `<!-- rc -->` or `<!-- release -->` markers), whether its
        workflow is on and when it last ran, and its open release pull requests. A repository
        whose newest release is younger costs no call; an older one an issue read, and when it
        keeps the issue, a comparison and two workflow reads. The pull requests are the open
        lists other checks read."""
        out = []
        now = self.now
        branches = {r["name"]: r.get("default_branch") or "main" for r in self.repos}
        for item in releases:
            name, listed = item.get("repo"), [r for r in item.get("list") or [] if r.get("published_at") and r.get("tag")]
            if not name or not listed:
                continue
            newest = max(listed, key=lambda r: r["published_at"])
            published = doctor.parse_time(newest["published_at"])
            if not published or doctor.weekdays_between(published, now) < doctor.RELEASE_STALLED_WEEKDAYS:
                continue
            found = self.attempt(f"{name}: release schedule issue", lambda name=name: self.gh.get(
                f"repos/{self.org}/{name}/issues", labels=doctor.RELEASE_STATUS_LABEL, state="open", per_page=100), []) or []
            issues = [i for i in found if isinstance(i, dict) and "pull_request" not in i] if isinstance(found, list) else []
            if not issues:
                continue
            issue = issues[0]
            branch, since = branches.get(name, "main"), newest["tag"]
            if self.on_forge(name):
                # The release and its tag are GitHub's; the forge compares from the commit it names.
                since = str((self.attempt(f"{name}: release {since}", lambda name=name, tag=since: self.left.commit(self.org, name, tag), None) or {}).get("sha") or "")
                if not since:
                    self.unproven("Collector.release_schedule")
                    continue
            compared, subjects = None, []
            for page in range(1, RELEASE_COMPARE_PAGES + 1):  # GitHub lists 250 at most; past that they count as waiting
                got = self.attempt(f"{name}: compare {newest['tag']} with {branch}", lambda name=name, tag=since, branch=branch, page=page: self.gh.get(
                    f"repos/{self.org}/{name}/compare/{urllib.parse.quote(tag, safe='')}...{urllib.parse.quote(branch, safe='')}", per_page=100, page=page), None)
                if not isinstance(got, dict):
                    break
                compared = compared or got
                commits = got.get("commits") or []
                subjects += [str(((c.get("commit") or {}).get("message") or "")).split("\n", 1)[0] for c in commits]
                if len(commits) < 100:
                    break
            if not isinstance(compared, dict):
                continue
            seen = sum(1 for s in subjects if not doctor.RELEASE_COMMIT.match(s))
            ahead = compared.get("ahead_by") if isinstance(compared.get("ahead_by"), int) else len(subjects)
            workflow = self.attempt(f"{name}: release-schedule workflow", lambda name=name: self.gh.get(
                f"repos/{self.org}/{name}/actions/workflows/release-schedule.yml"), None)
            runs = self.attempt(f"{name}: release-schedule runs", lambda name=name: self.gh.get(
                f"repos/{self.org}/{name}/actions/workflows/release-schedule.yml/runs", per_page=1), None)
            last = ((runs or {}).get("workflow_runs") or [None])[0] if isinstance(runs, dict) else None
            runs_read = isinstance(runs, dict)
            pulls = [{"number": p.get("number"), "title": str(p.get("title") or "")[:200], "url": p.get("html_url"), "created_at": p.get("created_at"),
                      "queued": any((label.get("name") or "") == "merge-queue" for label in p.get("labels") or [])}
                     for p in self.open_pulls(name) if doctor.RELEASE_BRANCH.match(str((p.get("head") or {}).get("ref") or "")) and not p.get("draft")]
            out.append({"repo": name, "tag": newest["tag"], "published_at": newest["published_at"], "prerelease": bool(newest.get("prerelease")),
                        # the commits past the comparison's page are counted too: release commits are one a release
                        "waiting": seen + max(0, ahead - len(subjects)), "status": doctor.release_status_text(str(issue.get("body") or "")),
                        "status_url": issue.get("html_url"),
                        "workflow_state": (workflow.get("state") if workflow.get("state") != "unknown" else None) if isinstance(workflow, dict) else None,
                        "last_run_at": (last or {}).get("created_at"), "last_run_url": (last or {}).get("html_url"), "runs_read": runs_read,
                        "release_pulls": pulls})
        return out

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
            text = self.attempt(f"{repo}: {path}", lambda repo=repo, path=path: _raw_file(self.gh, self.org, repo, path), False if self.on_forge(repo) else None)
            if text is False:
                continue            # not read, which doesn't make the copy an old one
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
            if result and (result.get("error") or (result.get("reshoot") or {}).get("error")) and self.on_forge(repo["name"]):
                self.unproven("Collector.media")
            if result and result.get("manifest") is not False:
                out.append(result)
        return out

    def forge_writes(self) -> dict | None:
        """The account broker's /healthz `forge_writes` (broker/forgewrites.py):
        {off, until, why} while a moved repository's ticket writes are off;
        None when it is on, when this place has no broker, or when the broker
        did not answer: then `forge_writes` and `forge_refused` say nothing
        this run and close nothing (`checks_that_ran`)."""
        broker = os.environ.get("AGENT_BROKER_URL", "").rstrip("/")
        if not broker:
            return None
        health = self._broker_health(broker)
        if health is None:
            self.unread_checks = getattr(self, "unread_checks", set()) | {"forge_writes", "forge_refused"}
            if any(self.on_forge(r["name"]) for r in self.repos):
                self.problems.insert(0, "the account broker's health page did not answer: whether a moved repository's ticket writes work is not known")
            return None
        # Writes and log reads a pass's scope refused since the broker started (forgewrites.py, forgelogs.py).
        refused = health.get("forge_refused")
        self.forge_refused = {str(k)[:40]: v for k, v in refused.items() if isinstance(v, int) and not isinstance(v, bool)} if isinstance(refused, dict) else {}
        said = health.get("forge_writes")
        return said if isinstance(said, dict) else None

    @staticmethod
    def _broker_health(broker: str) -> dict | None:
        """What the broker's /healthz says; None when it could not be read."""
        if not re.fullmatch(r"https?://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?", broker):
            return None
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"{broker}/healthz", timeout=10) as response:
                health = json.loads(response.read(65536))
        except (OSError, ValueError, AttributeError, http.client.HTTPException):
            return None
        return health if isinstance(health, dict) else None

    def collect(self) -> dict:
        data = self.collected()
        # Which repositories left GitHub, and what the checks could not read of them (`forge_unknown`).
        data["moved"] = sorted(r["name"] for r in self.repos if self.on_forge(r["name"]))
        data["forge_unknown"] = {what: sorted(repos) for what, repos in sorted(getattr(self, "forge_unknown", {}).items())}
        return data

    def collected(self) -> dict:
        if self.checks and set(self.checks) <= set(doctor.OPT_IN):
            return self.collect_opt_in()
        if self.checks and set(self.checks) <= set(doctor.JOBS_ONLY_CHECKS):
            data = self.collect_jobs_only()
            data["lab_read"] = self.lab_read
            return data
        data = self.collect_all()
        data["forge_writes"] = self.forge_writes()
        data["forge_refused"] = getattr(self, "forge_refused", {})
        data["could_not_fetch"] = self.problems[:60]
        data["unread_checks"] = sorted(getattr(self, "unread_checks", set()))
        if self.checks:
            data["checks"] = self.checks
        if self.media_read:
            data["media"] = self.media()
            data["could_not_fetch"] = self.problems[:60]
            data["unread_checks"] = sorted(getattr(self, "unread_checks", set()))
            data["beyond"] = self.beyond
        data["lab_read"] = self.lab_read
        return data

    def mcp_cache_lines(self) -> list:
        """For the `mcp_cache` check: the Runs ledger's
        `agent-mcp-cache` lines of the last 24 hours (a ghost's run that
        installed its MCP SDK from PyPI although the sandbox cache's kit was
        announced)."""
        from agentlib import markers
        control, since = self.control_repo, self.now - timedelta(hours=24)
        if not control:
            return []
        comments = self.ledger("Runs", since)
        return [{**line, "at": doctor.iso(line["at"])} for line in markers.mcp_cache_entries(comments, ACTIONS_BOT) if line["at"] and line["at"] >= since]

    def repo_cache_lines(self) -> list:
        """For the `repo_cache` check: the Runs ledger's
        `agent-repo-cache` lines of the last 24 hours (a ghost's run that
        downloaded its dependencies although its prepared caches were
        announced)."""
        from agentlib import markers
        control, since = self.control_repo, self.now - timedelta(hours=24)
        if not control:
            return []
        comments = self.ledger("Runs", since)
        return [{**line, "at": doctor.iso(line["at"])} for line in markers.repo_cache_entries(comments, ACTIONS_BOT) if line["at"] and line["at"] >= since]

    def act_unknown_lines(self) -> list:
        """For the `act_unknown` check: the Runs ledger's `agent-act-unknown`
        lines of the last 24 hours (a planned action Act had no handler for,
        skipped by the tick; 2026-12-12, `lapse_block`)."""
        from agentlib import markers
        control, since = self.control_repo, self.now - timedelta(hours=24)
        if not control:
            return []
        comments = self.ledger("Runs", since)
        return [{**line, "at": doctor.iso(line["at"])} for line in markers.act_unknown_entries(comments, ACTIONS_BOT) if line["at"] and line["at"] >= since]

    def desk_seat_lines(self) -> dict:
        """For the `desk_seat` check: the Runs ledger's
        `agent-desk-seat` lines of the last DESK_SEAT_DAYS (where VECTOR's
        seat stood when each desk run ended), and desk.yml's
        `sign_in_command`, the owner's one command the ticket carries."""
        from agentlib import config as config_mod, desk as desk_mod, markers
        if not self.control_repo:
            return {}
        try:
            with open(os.path.join(config_mod.repo_root(), desk_mod.SETTINGS_FILE), encoding="utf-8") as handle:
                command = desk_mod.parse(handle.read()).sign_in_command
        except (OSError, desk_mod.SettingsError):
            command = ""
        since = self.now - timedelta(days=doctor.DESK_SEAT_DAYS)
        lines = [{**line, "at": doctor.iso(line["at"])} for line in markers.desk_seat_entries(self.ledger("Runs", since), ACTIONS_BOT)
                 if line["at"] and line["at"] >= since]
        return {"command": command, "lines": lines}

    def sandbox_lines(self) -> list:
        """For the `sandbox` check: the Runs ledger's `agent-sandbox` lines of
        the last 7 days (a run killed for memory, or one that used 80% or more
        of its sandbox), this month's and the last."""
        from agentlib import markers
        control, since = self.control_repo, self.now - timedelta(days=7)
        if not control:
            return []
        comments = self.ledger("Runs", since)
        return [{**line, "at": doctor.iso(line["at"])} for line in markers.sandbox_entries(comments, ACTIONS_BOT) if line["at"] and line["at"] >= since]

    def loop_guard(self) -> dict | None:
        """For the `loop_guard` check (GS-886): the lab's runs before and after
        the switch to stop_first (agentlib/loopwatch.py), from the Accounts
        ledger's spent lines and the Runs ledger's merged lines. Mondays only
        (UTC): the measure is weekly, and the Accounts ledger is read for it
        alone. None on other days, before the switch, or with no control
        repository."""
        from agentlib import loopwatch, markers
        if not self.control_repo or self.now.weekday() != 0:
            return None
        since = self.now - timedelta(days=2 * loopwatch.WINDOW_DAYS + loopwatch.SETTLE_DAYS + 7)
        spent = [s for s in markers.spent_entries(self.ledger("Accounts", since, months=3), ACTIONS_BOT) if s["at"] and s["at"] >= since]
        merged = markers.merged_entries(self.ledger("Runs", since, months=3), ACTIONS_BOT)
        found = loopwatch.compare(loopwatch.lab_runs(spent, merged), self.now)
        return {**found, "switch_at": doctor.iso(found["switch_at"])} if found else None

    def routing_evidence(self) -> dict | None:
        """For the `routing_evidence` check (the Dossier "Which model for
        which job (16 Dec)"; agentlib/routingwatch.py): the last two weeks of
        the Runs and Reviews ledgers, measured by writer family, review seat,
        reviewer model and prompt cache. Mondays only (UTC): the measure is
        weekly. Both ledgers are read whole for `same_family` already; the
        Accounts ledger's last three weeks are read for what a specialist's
        run takes of the ChatGPT plan. None on other days or with no control
        repository."""
        from agentlib import defects, markers, modeltrial, planwatch, routingwatch, sizecheck
        if not self.control_repo or self.now.weekday() != 0:
            return None
        runs = markers.run_entries(self.ledger("Runs"), ACTIONS_BOT)
        merged = markers.merged_entries(self.ledger("Runs"), ACTIONS_BOT)
        reviews = markers.ledger_entries(self.ledger("Reviews"), ACTIONS_BOT)
        try:
            from agentlib import config as config_mod
            settings = config_mod.load()
            families = dict(settings.review_model_families)
            first = {ghost: entry.families[0] for ghost, entry in settings.writers_specialists.items()}
        except Exception:  # noqa: BLE001 - without it the lab's models are unknown, and counted as no one's
            families, first = {}, {}
        try:
            from agentlib import routingcost
            prices = routingcost.load(str(config_mod.repo_root())).get("chatgpt_credits_per_million") or {}
        except Exception:  # noqa: BLE001 - without the prices the effort is left out
            prices = {}
        planted = defects.lines(self.ledger(defects.TITLE, self.now - timedelta(days=modeltrial.DAYS)), ACTIONS_BOT)
        since = self.now - timedelta(days=planwatch.DAYS)
        comments = self.ledger(defects.TITLE, since, months=4)
        plans = planwatch.plans(sizecheck.lines(self.ledger(sizecheck.TITLE, since, months=4), ACTIONS_BOT))
        # The whole life of each planned ticket, longer than the writers' two weeks.
        long_runs = self.ledger("Runs", min([p["at"] for p in plans], default=self.now), months=4) if plans else []
        outcomes = planwatch.compare(plans, planwatch.seconds(comments, ACTIONS_BOT), markers.run_entries(long_runs, ACTIONS_BOT),
                                     markers.merged_entries(long_runs, ACTIONS_BOT), lambda model: routingwatch.family_of(model, families), self.now)
        return {**routingwatch.measure(runs, merged, reviews, families, self.now), "trials": modeltrial.verdicts(planted, self.now), "plans": outcomes,
                "specialists": routingwatch.specialists(runs, merged, reviews, first, self.now),
                "effort": routingwatch.effort_use(runs, markers.spent_entries(self.ledger("Accounts", self.now - timedelta(days=21), months=2), ACTIONS_BOT),
                                                  prices, first)}

    def routing_costs(self) -> dict | None:
        """For the `routing_evidence` check: what each routing choice was to
        cost (data/routing-costs.json; agentlib/routingcost.py). Mondays, as
        `routing_evidence` is."""
        from agentlib import config as config_mod, routingcost
        if not self.control_repo or self.now.weekday() != 0:
            return None
        try:
            return routingcost.load(str(config_mod.repo_root()))
        except (OSError, ValueError):
            return None

    def ghosts_tool_lines(self) -> list:
        """For the `ghosts_tool` check: the Runs ledger's `agent-mcp` lines of
        the last 24 hours (a run that went on without the ghosts tool)."""
        from agentlib import markers
        control, since = self.control_repo, self.now - timedelta(hours=24)
        if not control:
            return []
        comments = self.ledger("Runs", since)
        return [{**line, "at": doctor.iso(line["at"])} for line in markers.mcp_entries(comments, ACTIONS_BOT) if line["at"] and line["at"] >= since]

    def lost_starts(self) -> list:
        """For the `lost_runs` check: the Runs ledger's starts and hand-overs
        of the last 24 hours (older than doctor.LOST_AFTER_MINUTES) that no
        work run of the control repository followed: [{repo, issue, kind,
        run, at}]. A start a cancel line took back is not lost (its dispatch
        failed, and said so); a start older than the oldest run read is not
        judged (the run list may be cut short), and one asked of the lab's
        forge is the planner's to follow (agentlib/forgestarts.py): GitHub
        doesn't list its run."""
        from agentlib import forgestarts, markers
        if not self.control_repo:
            return []
        since, until = self.now - timedelta(hours=24), self.now - timedelta(minutes=doctor.LOST_AFTER_MINUTES)
        comments = self.ledger("Runs", since)
        lines = [e for e in markers.run_entries(comments, ACTIONS_BOT) if e["at"] and e["at"] >= since]
        cancelled = {(e["repo"], e["issue"], e["epoch"]) for e in lines if e["kind"] == "cancel"}
        elsewhere = {(e["words"]["repo"], int(e["words"]["issue"]), e["at"]) for e in forgestarts.lines(comments) if e["kind"] == "work"}
        lines = [e for e in lines if (e["repo"], e["issue"], e["at"]) not in elsewhere]
        if not any(e["kind"] in ("start", "handover") and e["at"] <= until for e in lines):
            return []  # nothing to judge: the runs are not read for it
        created: dict = {}
        oldest = None
        for run in self.window_runs(self.control_repo):
            at = markers.parse_time(run["created_at"]) if run.get("created_at") else None
            if at is None:
                continue
            oldest = at if oldest is None or at < oldest else oldest
            parsed = markers.parse_run_name(str(run.get("display_title") or run.get("name") or "")) or {}
            if parsed.get("kind") == "work":
                created.setdefault((parsed["repo"].lower(), parsed["issue"]), []).append(at)
        if oldest is None:
            return []
        out = []
        for e in lines:
            if e["kind"] not in ("start", "handover") or not oldest <= e["at"] <= until or (e["repo"], e["issue"], e["epoch"]) in cancelled:
                continue
            after = created.get((e["repo"].lower(), e["issue"]), [])
            if not any(e["at"] - timedelta(minutes=2) <= at <= e["at"] + timedelta(minutes=doctor.LOST_AFTER_MINUTES) for at in after):
                out.append({"repo": e["repo"], "issue": e["issue"], "kind": e["kind"], "run": e["run"], "at": doctor.iso(e["at"])})
        return out

    def carried_on(self) -> dict:
        """For the `carried_on` check (agentlib/stoppedwork.py): over the
        Reviews ledger's handoff notes of the last stoppedwork.COUNT_DAYS,
        how many repeat attempts carried on from the last attempt's work and
        how many started over from the default branch. Counts and tickets
        only, never a note's text."""
        from agentlib import handoffnote, stoppedwork
        control, since = self.control_repo, self.now - timedelta(days=stoppedwork.COUNT_DAYS)
        if not control:
            return {}
        found = [e for e in handoffnote.entries(self.ledger("Reviews", since), ACTIONS_BOT) if e["created_at"] >= doctor.iso(since)]
        counted = stoppedwork.carried_counts(found)
        return {"counts": counted["counts"], "lost": counted["lost"][:40], "notes": len(found)}

    def nameless_ghost_lines(self) -> list:
        """For the `nameless_ghosts` check: the Runs ledger's start and
        hand-over lines of the last 24 hours that name no ghost of the cast
        (ghosts/cast.json)."""
        from agentlib import config as config_mod, markers
        control, since = self.control_repo, self.now - timedelta(hours=24)
        cast = config_mod.roster_ids(config_mod.repo_root())
        if not control or not cast:
            return []
        comments = self.ledger("Runs", since)
        out = []
        for entry in markers.run_entries(comments, ACTIONS_BOT):
            if entry.get("kind") not in ("start", "handover") or not entry.get("at") or entry["at"] < since:
                continue
            ghost = (entry.get("ghost") or {}).get("id")
            if ghost not in cast:
                out.append({"repo": entry.get("repo"), "issue": entry.get("issue"), "run": entry.get("run"), "kind": entry["kind"],
                            "ghost": ghost or "", "at": doctor.iso(entry["at"])})
        return out

    def broker_restarts(self) -> dict:
        """For the `broker_restarts` check: the Runs ledger's start
        lines and restart refund lines (`restart=`, `cause=`) of the last 7
        days, this month's and the last, with marker counts and run details
        for the receipt."""
        from agentlib import markers
        control, since = self.control_repo, self.now - timedelta(days=7)
        if not control:
            return {}
        problems_before = len(self.problems)
        comments = self.ledger("Runs", since)
        entries = [e for e in markers.run_entries(comments, ACTIONS_BOT) if e["at"] and since <= e["at"] <= self.now]
        refunds = []
        for e in entries:
            if e["kind"] == "refund" and e.get("restart"):
                started = markers.parse_epoch(e["restart"])
                refunds.append({"restart": e["restart"], "cause": e.get("cause") or "unknown",
                                "day": doctor.iso(started)[:10] if started else doctor.iso(e["at"])[:10],
                                "repo": e["repo"], "issue": e["issue"], "run": e["run"]})
        data = {"starts": len([e for e in entries if e["kind"] == "start"]), "refunds": refunds}
        if len(self.problems) == problems_before:
            data["refund_counts"] = markers.restart_refunds(entries)
        return data

    def infra_holds(self) -> list:
        """For the `infra_holds` check: the paths the
        infrastructure broke, as the planner holds them (agentlib/
        infrahold.py), from the Runs ledger of the last 7 days (`ledger`:
        the same memoized read `broker_restarts` makes) and the control
        repository's work runs of the window that ended well with no refund,
        at GitHub and on the lab's forge."""
        from agentlib import infrahold, markers
        if not self.control_repo:
            return []
        lines = markers.run_entries(self.ledger("Runs", self.now - timedelta(days=7)), ACTIONS_BOT)
        if not lines:
            return []
        refunded = {line.get("run") for line in lines if line["kind"] == "refund"}
        shell_of = {}
        for line in lines:
            if line["kind"] == "start":
                shell_of[(line["repo"], line["issue"])] = line.get("shell") or ""
        successes = []
        for run in self.window_runs(self.control_repo):
            parsed = markers.parse_run_name(str(run.get("display_title") or run.get("name") or "")) or {}
            if parsed.get("kind") == "work" and run.get("conclusion") == "success" and run.get("id") not in refunded and run.get("updated_at"):
                successes.append({"repo": parsed["repo"], "shell": shell_of.get((parsed["repo"], parsed["issue"]), ""), "at": markers.parse_time(run["updated_at"])})
        # And those of the lab's forge, as the newest tick kept them (planner.py `forge_ended`): this job can't ask for them at GitHub.
        self.status_feed()
        for row in (self._kept_plan or {}).get("forge_ended") or []:
            with contextlib.suppress(AttributeError, KeyError, TypeError, ValueError):
                successes.append({"repo": str(row["repo"]), "shell": str(row.get("shell") or ""), "at": markers.parse_time(row["at"]), "forge": True})
        # GitHub's reading of the allowance now, from this collection's own answers (no call): with one,
        # a cut holds no start (infrahold.read_since), here as in the planner.
        core = (getattr(self.gh, "rate", None) or {}).get("core") or {}
        allowance = {"remaining": core.get("remaining"), "limit": core.get("limit"), "at": self.now} if core else None
        return [{"cause": h["cause"], "path": h["path"], "failures": h["failures"], "first": doctor.iso(h["first"]), "until": doctor.iso(h["until"]),
                 "tickets_until": doctor.iso(h["items_until"]), "tool": h["tool"], "fix": h["fix"], "waiting": len(h["items"])}
                for h in infrahold.holds(lines, successes, self.now, allowance=allowance) + infrahold.unkept(lines, self.now)]

    def signed_out_lines(self) -> list:
        """For the `signed_out` check: the Accounts ledger's signed-out lines
        of the last 24 hours (a run whose Claude account's sign-in the API
        refused; scripts/work.py)."""
        from agentlib import markers
        if not self.control_repo:
            return []
        since = self.now - timedelta(hours=24)
        return [{**line, "at": doctor.iso(line["at"])} for line in markers.signed_out_entries(self.ledger("Accounts", since), ACTIONS_BOT)
                if line["at"] >= since]

    def account_readings(self) -> list:
        """For the `plan_pace` check: each Claude account's week as the status
        feed has it, from the broker's own reading every half hour, whoever
        uses the account: [{account, used, resets, at}]."""
        status = self.status_feed()[0] if self.control_repo else None
        out = []
        for line in (status.get("accounts") if isinstance(status, dict) else None) or []:
            if (isinstance(line, dict) and isinstance(line.get("number"), int) and not isinstance(line["number"], bool) and line["number"] >= 1
                    and isinstance(line.get("utilization"), (int, float)) and not isinstance(line["utilization"], bool)
                    and str(line.get("window") or "").startswith("seven_day") and line.get("as_of") and line.get("resets_at")):
                out.append({"account": line["number"], "used": float(line["utilization"]), "resets": line["resets_at"], "at": line["as_of"]})
        return out

    def account_usage(self) -> list | None:
        """For the `account_usage` check: each Claude account's entry in the
        tick's status feed (`accounts[]`: its week's share and `five_hour`,
        with when each was read), as the feed has it; None when the feed
        could not be read, so the check's silence proves nothing."""
        status = self.status_feed()[0] if self.control_repo else None
        if not isinstance(status, dict) or not isinstance(status.get("accounts"), list):
            return None
        return [line for line in status["accounts"] if isinstance(line, dict)]

    def account_spent(self) -> list:
        """For the `plan_pace` check: what this company's own runs spent on
        each Claude account in the last hours, at Opus's list price (the
        Accounts ledger's spent lines): [{account, at, dollars}]."""
        from agentlib import markers, planpace
        if not self.control_repo:
            return []
        since = self.now - planpace.OUTSIDE_WINDOW - timedelta(hours=1)
        price = {"input": 4.0, "output": 20.0, "cache_read": 0.4, "cache_write": 5.0}
        return [{"account": line["account"], "at": doctor.iso(line["at"]),
                 "dollars": round(sum(int(line["tokens"].get(kind) or 0) * cost for kind, cost in price.items()) / 1e6, 4)}
                for line in markers.spent_entries(self.ledger("Accounts", since), ACTIONS_BOT)
                if line["account"] and line["at"] is not None and line["at"] >= since]

    def plan_weeks(self) -> list:
        """For the `plan_pace` check: the weekly window's readings of the last
        two days in the Accounts ledger, our Claude accounts' and the ChatGPT
        plan's (account 0): [{account, used, resets, at}], at most one an
        hour for each."""
        from agentlib import markers
        if not self.control_repo:
            return []
        since, kept = self.now - timedelta(hours=48), {}
        for line in markers.usage_reports(self.ledger("Accounts", since), ACTIONS_BOT, self.now, ("seven_day",)):
            at = line.get("written")
            if at is not None and at >= since:
                kept[(line["account"], at.strftime("%Y-%m-%dT%H"))] = {"account": line["account"], "used": line["utilization"],
                                                                     "resets": doctor.iso(line["resets_at"]), "at": doctor.iso(at)}
        return [kept[key] for key in sorted(kept)]

    def claude_sign_in_command(self) -> str:
        """For the `signed_out` check: business.yml's `accounts.sign_in_command`
        (`{n}`: the account), the owner's command the card carries; "" none."""
        try:
            from agentlib import config as config_mod
            return config_mod.load().accounts_sign_in_command
        except Exception:  # noqa: BLE001 - no settings: the card points to the docs
            return ""

    def accounts_answered(self) -> dict:
        """For the `signed_out` check: when each Claude account last answered
        a run (its latest usage line of the last 24 hours in the Accounts
        ledger, the same read as `signed_out_lines`): {"<n>": time}. An
        account refused and answering after it is not signed out."""
        from agentlib import markers
        if not self.control_repo:
            return {}
        since = self.now - timedelta(hours=24)
        out: dict = {}
        for line in markers.usage_reports(self.ledger("Accounts", since), ACTIONS_BOT, self.now):
            written = line.get("written")
            if line["account"] >= 1 and written is not None and written >= since:
                key = str(line["account"])
                out[key] = max(out.get(key) or "", doctor.iso(written))
        return out

    def watch_ticks(self) -> list:
        """For the `watchdog` check (agentlib/watchdog.py): the watch numbers
        of the full ticks of the last WATCH_HOURS, newest first, from this
        month's `Plan cost` ledger (its comments since then)."""
        from agentlib import plancost
        control = self.control_repo
        if not control:
            return []
        since = self.now - timedelta(hours=WATCH_HOURS)
        comments = self.ledger(plancost.PLAN_COST_TITLE, since, months=1)
        lines = [e for e in plancost.entries(comments, ACTIONS_BOT) if e.get("watch") and e["at"] and e["at"] >= since]
        # With its time, for `idle_fleet` (how long the fleet has stood idle).
        return [{**e["watch"], "at": doctor.iso(e["at"])} for e in sorted(lines, key=lambda e: e["at"], reverse=True)]

    def queued_why(self) -> list:
        """For the `idle_fleet` check: [[the planner's words, how many
        tickets]], the largest first, of the cards that only wait to start in
        the newest status feed (`waiting`, kind `queued`), a trial
        repository's left out as the tick's own count leaves it out."""
        status, _unread = self.status_feed() if self.control_repo else (None, "")
        found = Counter(str(e.get("why") or "").removeprefix("held: ")[:240] for e in (status or {}).get("waiting") or []
                        if isinstance(e, dict) and e.get("kind") == "queued" and e.get("why") and not e.get("trial"))
        return [[words, count] for words, count in found.most_common(5)]

    def stuck_runs(self) -> list:
        """For the `ghost_runs` check: the control repository's runs `waiting`
        or `queued` for over an hour, each with its workflow, what it waits on
        (the environment of a pending deployment, or its queued jobs' runner
        labels) and the concurrency group its workflow names (agentlib/
        doctor.py `concurrency_group`)."""
        from agentlib import doctor as doctor_mod
        if not self.control_repo:
            return []
        out, groups = [], {}
        for status in ("waiting", "queued"):
            runs = self.attempt(f"{self.control_repo}: {status} runs", lambda: self.engine.paginate(
                f"repos/{self.org}/{self.control_repo}/actions/runs", {"status": status}, key="workflow_runs", max_pages=2), []) or []
            for run in runs:
                if run.get("status") != status:
                    continue
                created = doctor.parse_time(run.get("created_at"))
                if created is None or (self.now - created).total_seconds() < doctor_mod.GHOST_RUN_MINUTES * 60:
                    continue
                path = str(run.get("path") or "")
                if path not in groups:
                    groups[path] = self.attempt(f"{path}: its concurrency", lambda: self.workflow_text(path), "") or ""
                waits_on, job_count = "", None
                if status == "waiting":
                    pending = self.attempt(f"run {run.get('id')}: pending deployments", lambda: self.engine.get(
                        f"repos/{self.org}/{self.control_repo}/actions/runs/{run['id']}/pending_deployments"), []) or []
                    names = sorted({str((p.get("environment") or {}).get("name") or "") for p in pending if isinstance(p, dict)} - {""})
                    waits_on = ("the environment " + ", ".join(names)) if names else "an environment"
                else:
                    jobs = self.attempt(f"run {run.get('id')}: jobs", lambda: self.engine.get(
                        f"repos/{self.org}/{self.control_repo}/actions/runs/{run['id']}/jobs"), None)
                    # The count only from an answer GitHub gave: an unread list is never "no job"
                    # (a run with none is cancelled by `ghost_runs`, so a guess here would end live work).
                    listed = jobs.get("jobs") if isinstance(jobs, dict) else None
                    if isinstance(listed, list):
                        job_count = len(listed)
                    labels = sorted({l for j in (listed or []) if isinstance(j, dict) and j.get("status") == "queued" for l in (j.get("labels") or [])})
                    waits_on = ("a runner labelled " + ", ".join(labels) if labels else "no job yet" if job_count == 0
                                else "jobs that could not be read" if job_count is None else "no queued job")
                out.append({"id": run.get("id"), "status": status, "path": path, "title": str(run.get("display_title") or run.get("name") or "")[:120],
                            "created": doctor.iso(created), "waits_on": waits_on, "jobs": job_count,
                            "group": doctor_mod.concurrency_group(groups[path], str(run.get("display_title") or ""))})
        return out

    def workflow_text(self, path: str) -> str:
        """A workflow file of the control repository as on its default branch, or ''."""
        if not path.startswith(".github/workflows/"):
            return ""
        import base64
        found = self.gh.get(f"repos/{self.org}/{self.control_repo}/contents/{path}")
        return base64.b64decode(found.get("content") or "").decode("utf-8", "replace") if isinstance(found, dict) else ""

    def incremental_ticks(self) -> list:
        """For the `plan_incremental` check: the incremental Plan's numbers
        of the full ticks of the last 24 hours in `shadow` or `on`, newest
        first, from this month's `Plan cost` ledger."""
        from agentlib import plancost
        if not self.control_repo:
            return []
        since = self.now - timedelta(hours=24)
        lines = [e for e in plancost.entries(self.ledger(plancost.PLAN_COST_TITLE, since, months=1), ACTIONS_BOT)
                 if e.get("incremental") and e["at"] and e["at"] >= since]
        def judged(found):  # a shadow's numbers (pull requests', checks'), its kinds as lists
            return {**found, "kinds": {k: list(v) for k, v in found["kinds"].items()}}
        return [{"run": e["run"], "at": doctor.iso(e["at"]), **e["incremental"], "kinds": {k: list(v) for k, v in e["incremental"]["kinds"].items()},
                 **({"prs": judged(e["incremental"]["prs"])} if isinstance(e["incremental"].get("prs"), dict) else {}),
                 **({"checks": judged(e["incremental"]["checks"])} if isinstance(e["incremental"].get("checks"), dict) else {})}
                for e in sorted(lines, key=lambda e: e["at"], reverse=True)]

    def plane_direct_ticks(self) -> list:
        """For the `plane_direct` check: the shadow of starting from the
        Plane item (planeitem `compare_copy`) of every tick of the last 24
        hours whose `Plan cost` line says it, newest first."""
        from agentlib import plancost
        if not self.control_repo:
            return []
        since = self.now - timedelta(hours=24)
        lines = [e for e in plancost.entries(self.ledger(plancost.PLAN_COST_TITLE, since, months=1), ACTIONS_BOT)
                 if e.get("plane_direct") and e["at"] and e["at"] >= since]
        return [{"run": e["run"], "at": doctor.iso(e["at"]), **e["plane_direct"]} for e in sorted(lines, key=lambda e: e["at"], reverse=True)]

    def ledger_copies(self) -> list:
        """For the `ledger_copies` check: how old the store's copies are of the ledgers a work run reads, by this run's own
        ledgers file: [{ledger, minutes}] (agentlib/ledgerread.py `behind`). [] with no file: then nobody knows."""
        from agentlib import ledgerread
        return [{"ledger": name, "minutes": minutes} for name, minutes in ledgerread.behind(runtime.STORE_LEDGERS, self.now)]

    def plan_outcomes(self) -> list:
        """For the `plan_allowance` and `forge_room` checks: every Plan of the last two hours as its
        `Plan cost` line says it ({at, outcome}, and what the lab said of its room's places), newest first."""
        from agentlib import plancost
        if not self.control_repo:
            return []
        since = self.now - timedelta(hours=2)
        # Two months: in a month's first hours the hour before is last month's ledger.
        lines = [e for e in plancost.entries(self.ledger(plancost.PLAN_COST_TITLE, since, months=2), ACTIONS_BOT) if e["at"] and e["at"] >= since]
        return [{"at": doctor.iso(e["at"]), "outcome": e["outcome"], **({} if e["forge_room"] is None else {"forge_room": e["forge_room"]})}
                for e in sorted(lines, key=lambda e: e["at"], reverse=True)]

    def starts_written(self) -> list | None:
        """For the `session_starts` check: the work starts of the last STARTS_WRITTEN_HOURS in the Runs ledger,
        [{"at", "ticket"}], oldest first; None when the ledger can't be read."""
        from agentlib import markers
        if not self.control_repo:
            return []
        since, problems = self.now - timedelta(hours=STARTS_WRITTEN_HOURS), len(self.problems)
        comments = self.ledger("Runs", since)
        if len(self.problems) > problems and not comments:
            return None
        return [{"at": doctor.iso(e["at"]), "ticket": f"{e['repo']}#{e['issue']}"} for e in markers.run_entries(comments, ACTIONS_BOT)
                if e["kind"] == "start" and e["at"] and since <= e["at"] <= self.now]

    # -- the silent failures of 20-22 Dec
    def ledger_fetches(self) -> list | None:
        """For the `ledger_left_out` check: each tick of the last LEDGER_FETCH_HOURS whose `Plan cost`
        line says where it read its ledgers (agentlib/plancost.py `with_ledgers`), newest first:
        {run, at, reads: {ledger: {from, why_code}}, store: how many ledgers the store gave it}.
        None when the ledger can't be read."""
        from agentlib import plancost
        if not self.control_repo:
            return []
        since = self.now - timedelta(hours=doctor.LEDGER_FETCH_HOURS)
        comments = self.attempt("the Plan cost ledger", lambda: self.ledger(plancost.PLAN_COST_TITLE, since, months=2), None)
        if comments is None:
            return None
        out = []
        for entry in plancost.entries(comments, ACTIONS_BOT):
            if not entry["at"] or entry["at"] < since:
                continue
            reads = {name: {"from": entry[name]["from"], "why_code": entry[name]["why_code"]} for name in plancost.LEDGER_READS if isinstance(entry.get(name), dict)}
            if not reads:
                continue                                  # a tick that read no ledger (it yielded) says nothing of the fetch
            other = entry.get("other_ledgers") if isinstance(entry.get("other_ledgers"), dict) else {}
            store = sum(1 for read in reads.values() if read["from"] == "store") + int(other.get("store") or 0)
            out.append({"run": entry["run"], "at": doctor.iso(entry["at"]), "reads": reads, "store": store})
        return sorted(out, key=lambda t: t["at"], reverse=True)

    def red_default(self) -> list:
        """For the `red_default` check: each workflow of a default branch whose newest finished run
        there failed: {repo, branch, workflow (its path), name, timed (its scheduled runs, not its pushes), since
        (the end of the oldest run of the failing stretch), runs, url, at_least (the stretch goes
        back past the runs read), run_id, failed_at (the newest run's start), again (one of them was
        started again and failed again), moved (its runs are the lab forge's, which starts none again),
        broken and jobs (`red_jobs`), passed (pushes that passed since, and what they say of it, for a timed one)}.

        What a workflow does on its schedule and on a push are two lines of runs, for a push may leave out what the
        schedule runs (brodec's engine, from 23 December 2026: red on each schedule, while 30 pushes that never ran it passed).
        A run by hand that passed ends both. A push ends a scheduled failure only as `mended` says. When the same jobs
        fail on both, the line that is red the longest tells it, and the other is in neither list.

        Pushes are the window's runs, which the doctor reads anyway. Scheduled ones come from further back (`scheduled_runs`), so a
        weekly one stays red until its next run and two nights in a row are seen. One call more for each that is red
        for over doctor.RED_RERUN_HOURS, its jobs; for a scheduled one also its pushes since, and the jobs of at most doctor.MAX_MENDS of them.

        `default_green`: the keys of those that pass. A key that is in neither list was not seen to pass
        (no run in the window, or one started again isn't over), and its ticket stays (doctor.beyond_cut)."""
        out, self.default_green = [], []
        for repo in self.repos:
            name, branch = repo["name"], repo.get("default_branch") or "main"
            older, ended = self.scheduled_runs(name, branch)
            lines, going = {}, {}
            for run in {run.get("id"): run for run in [*self.timed.get(name, []), *older, *self.window_runs(name)]}.values():
                path, made, event = str(run.get("path") or run.get("name") or ""), str(run.get("created_at") or ""), run.get("event")
                if run.get("head_branch") != branch or event not in ("push", "schedule", "workflow_dispatch") or event == "schedule" and path in ended:
                    continue
                if run.get("status") != "completed":
                    if (run.get("run_attempt") or 1) > 1 and event != "workflow_dispatch":
                        line = path, event == "schedule"
                        going[line] = max(going.get(line, ""), made)
                elif run.get("conclusion") not in (None, "cancelled", "skipped", "neutral", "stale"):
                    if event != "workflow_dispatch":
                        lines.setdefault((path, event == "schedule"), []).append(run)
                    elif run.get("conclusion") == "success":
                        for timed in (False, True):
                            lines.setdefault((path, timed), []).append(run)
            found = {}
            for (path, timed), runs in sorted(lines.items()):
                runs.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
                if not path or going.get((path, timed), "") >= str(runs[0].get("created_at") or "-"):
                    continue                              # the newest was started again and isn't over
                stretch = []
                for run in runs:
                    if run.get("conclusion") not in doctor._RED:
                        break
                    stretch.append(run)
                key = doctor.red_key(name, path, timed)
                if not stretch:
                    if any(run["event"] != "workflow_dispatch" for run in runs):
                        self.default_green.append(key)
                    continue
                newest, oldest = stretch[0], stretch[-1]
                if self.at_copy(name, newest):
                    continue                              # it ran on GitHub's copy: `red_at_github` says it
                tried = (oldest.get("run_attempt") or 1) > 1      # a run started again ends anew: it has been red since it first ran
                since = str((oldest.get("created_at") if tried else oldest.get("updated_at")) or oldest.get("created_at") or "")
                entry = {"repo": name, "branch": branch, "workflow": path, "name": str(newest.get("name") or path)[:120], "timed": timed, "since": since,
                         "runs": len(stretch), "url": str(newest.get("html_url") or ""), "at_least": len(stretch) == len(runs), "run_id": newest.get("id"),
                         "failed_at": str(newest.get("created_at") or ""), "again": any((run.get("run_attempt") or 1) > 1 for run in stretch),
                         "moved": self.there(name, self.side(name, newest)), "broken": None, "jobs": [], "passed": 0}
                started = doctor.parse_time(since)
                if started is not None and self.now - started > timedelta(hours=doctor.RED_RERUN_HOURS):
                    entry["broken"], entry["jobs"] = self.red_jobs(name, newest, entry["moved"])
                    if timed:
                        mended, entry["passed"] = self.mended(name, branch, stretch)
                        if mended is None:
                            continue                      # the pushes since could not be read: neither red nor green this time
                        if mended:
                            self.default_green.append(key)
                            continue
                found[path, timed] = entry, self.failed_names(name, newest) if entry["broken"] is not None else frozenset()
            for (path, timed), (entry, jobs) in found.items():
                other, others = found.get((path, not timed), (None, frozenset()))
                if other and jobs and others and (jobs <= others or others <= jobs) and (entry["since"], timed) > (other["since"], not timed):
                    continue                              # one fault on both: the older line tells it
                out.append(entry)
        return out

    def scheduled_runs(self, name: str, default: str) -> tuple[list, set]:
        """(the newest scheduled runs of each workflow one of whose scheduled runs failed in the last TIMED_DAYS, publishing
        ones left out: `timed_runs` has theirs; the paths that no longer count, being switched off or without a schedule).
        One call for each that failed, which is all when its newest run passed; three more for one that is red."""
        def read(which: int, failed: dict) -> list | None:
            flow, side = f"repos/{self.org}/{name}/actions/workflows/{which}", self.side(name)
            runs = (side.get(f"{flow}/runs", branch=default, event="schedule", per_page=30) or {}).get("workflow_runs") or []
            done = next((run for run in runs if run.get("conclusion") not in (None, "cancelled", "skipped", "neutral", "stale")), None)
            if done is None or done.get("conclusion") not in doctor._RED:
                return runs
            if (side.get(flow) or {}).get("state") not in ("active", "unknown"):       # (the lab forge doesn't say)
                return None
            path = str(failed.get("path") or "").split("@")[0]
            text = self.gh.file_text(self.org, name, path, default)[0] if controlpaths.workflow_file(path) else None
            triggers = doctor.workflow_triggers(text) if text is not None else None
            if triggers is not None and "schedule" not in triggers:
                return None
            return runs + ((side.get(f"{flow}/runs", branch=default, event="workflow_dispatch", status="success", per_page=1) or {}).get("workflow_runs") or [])
        out, ended = [], set()
        for which, failed in sorted(self.timed_failures.get(name, {}).items()):
            missed = object()
            runs = self.attempt(f"{name}: {failed.get('name')}: its scheduled runs", lambda which=which, failed=failed: read(which, failed), missed)
            if runs is None:
                ended.add(str(failed.get("path") or ""))
            elif runs is not missed:
                out += runs
        return out, ended

    def failed_names(self, repo: str, run: dict) -> frozenset:
        """The jobs that failed a run, by name (doctor.failed_families)."""
        return doctor.failed_families(self.run_jobs(repo, run, "jobs of red run"))

    def mended(self, repo: str, branch: str, stretch: list) -> tuple[bool | None, int]:
        """(does a push show that a scheduled failure is repaired, the pushes since that passed), as `doctor.mended` says it."""
        newest = stretch[0]
        since = str(stretch[min(1, len(stretch) - 1)].get("created_at") or "")
        pushes = self.attempt(f"{repo}: {newest.get('name')}: its pushes since it failed on its schedule", lambda: (self.side(repo, newest).get(
            f"repos/{self.org}/{repo}/actions/workflows/{newest.get('workflow_id')}/runs", branch=branch, event="push", created=f">={since}", per_page=100)
            or {}).get("workflow_runs") or [], None)
        return doctor.mended(stretch, pushes, lambda run: self.run_jobs(repo, run, "jobs of push"))

    def red_jobs(self, repo: str, run: dict, moved: bool) -> tuple[bool | None, list]:
        """(did the code or its workflow fail a red run, its failed jobs in words). True: a step of a job failed. False: jobs
        failed and none of their steps did, which is a machine that died, was never there, or was stopped. None: its
        jobs were not read. The lab forge's jobs name no steps, so there every failed job counts as the code's."""
        jobs = self.run_jobs(repo, run, "jobs of red run")
        failed = [job for job in jobs if isinstance(job, dict) and job.get("conclusion") in (*doctor._RED, "cancelled")]
        if not failed:
            # A run that failed before it had a job: its workflow file.
            return (True if run.get("conclusion") == "startup_failure" else None), []
        steps = [next((str(step.get("name") or "?") for step in job.get("steps") or [] if isinstance(step, dict) and step.get("conclusion") == "failure"), "")
                 for job in failed]
        said = [f"`{str(job.get('name') or '?')[:80]}`" + (f", step `{step[:80]}`" if step else "" if moved else ": none of its steps failed, so its machine did")
                for job, step in zip(failed, steps) if step or moved or not any(steps)]
        return moved or any(steps) or any(job.get("conclusion") == "timed_out" for job in failed), said[:4]

    def red_at_github(self) -> list:
        """For the `red_at_github` check: what is red, or didn't start, at GitHub on its copy of a repository that lives on the
        lab forge (agentlib/copyruns.py `look`): {repo, branch, ...}. GitHub alone knows; one that can't be reached is said
        once, is asked no more in this run, and its silence proves nothing. A workflow with nothing red there is green for
        `red_default` too: a ticket from before the move is about a run at GitHub, and the forge's list never shows its pass."""
        out = []
        for repo in self.repos:
            name, branch, green = repo["name"], repo.get("default_branch") or "main", []
            if not self.there(name) or self.there(name, self.left):
                continue
            try:
                out += [{"repo": name, "branch": branch, **item} for item in copyruns.look(
                    lambda address, name=name, **query: self.left.get(f"repos/{self.org}/{name}/{address}", **query), branch,
                    lambda path, name=name, branch=branch: self.gh.file_text(self.org, name, path, branch)[0], self.now, green)]
                self.default_green += [doctor.red_key(name, path, timed) for path, timed in green]
            except (GitHubError, OSError, ValueError) as error:
                self.unproven("Collector.red_at_github")
                status, said = getattr(error, "status", type(error).__name__), str(getattr(error, "message", "") or error)[:100]
                if status == 404 or isinstance(error, (ForgeError, ValueError)):
                    self.problems.append(f"{name}: what runs at GitHub on its copy: {status} {said}".strip())
                    continue
                self.problems.append(f"GitHub can't be asked what runs on its copies of the repositories on the lab forge ({status} {said}): nothing red is looked for there in this run")
                break
        return out

    def lab_red(self) -> list:
        """For the `red_default` check: each `lab/running` status the lab itself
        (agentlib/shipping.py `lab_wrote`) wrote that is red now on the lab's default branch:
        {context, state, description, sha, since (its oldest red status in the stretch), at_least
        (the stretch goes back past the commits read)}. The newest LAB_RED_COMMITS commits of the
        last LAB_RED_DAYS days, one call each."""
        from agentlib import shipping
        if not self.lab_repo:
            return []
        since, forge = _since(self.now, LAB_RED_DAYS * 24), self.there(self.lab_repo)
        branch = next((r.get("default_branch") for r in self.repos if r["name"] == self.lab_repo), None) or "master"
        if forge:
            commits = self.attempt(f"{self.lab_repo}: the default branch's commits", lambda: self.gh.commits_since(self.org, self.lab_repo, since, LAB_RED_COMMITS), [])
        else:                                              # GitHub's own list (GET /repos/{o}/{r}/commits), as agentlib/github.py `commits_since` asks it
            commits = self.attempt(f"{self.lab_repo}: the default branch's commits", lambda: self.gh.get(
                f"repos/{self.org}/{self.lab_repo}/commits", sha=branch, since=since, per_page=LAB_RED_COMMITS), [])
        commits = (commits if isinstance(commits, list) else [])[:LAB_RED_COMMITS]
        seen: dict = {}                                    # context -> what is red now, or None when its newest word is not red
        closed: set = set()                                # contexts whose red stretch (or green word) has been read to its start
        for commit in commits:                             # newest first
            sha = str((commit or {}).get("sha") or "")
            if not re.fullmatch(r"[0-9a-f]{40}", sha):
                continue
            statuses = self.attempt(f"{self.lab_repo}@{sha[:12]}: statuses", lambda sha=sha: self.gh.commit_statuses(self.org, self.lab_repo, sha) if forge else
                                    self.gh.paginate(f"repos/{self.org}/{self.lab_repo}/commits/{sha}/statuses", max_pages=1), []) or []
            for status in statuses:                        # newest first
                context, state = str((status or {}).get("context") or ""), status.get("state") if isinstance(status, dict) else None
                if not (context == shipping.RUNNING_CONTEXT or context.startswith(shipping.RUNNING_CONTEXT + "/")):
                    continue
                if not shipping.lab_wrote(status):
                    continue
                if context in closed or state == "pending":
                    continue
                red = state in ("failure", "error")
                if context not in seen:
                    seen[context] = {"context": context, "state": state, "description": " ".join(str(status.get("description") or "").split())[:200],
                                     "sha": sha, "since": str(status.get("created_at") or ""), "at_least": True} if red else None
                    if not red:
                        closed.add(context)
                elif red:
                    seen[context]["since"] = str(status.get("created_at") or seen[context]["since"])
                else:
                    seen[context]["at_least"] = False
                    closed.add(context)
        out = [found for found in seen.values() if found is not None]
        return sorted(out, key=lambda f: f["context"])

    def work_runs_ended(self) -> list:
        """For the `work_failures` check: the control repository's work runs that ended in the last
        WORK_FAILURE_MINUTES ({run, repo, issue, conclusion, ended}), from the window's runs: no call of its own."""
        from agentlib import markers
        if not self.control_repo:
            return []
        out = []
        for run in self.window_runs(self.control_repo):
            parsed = markers.parse_run_name(str(run.get("display_title") or run.get("name") or "")) or {}
            ended = doctor.parse_time(run.get("updated_at"))
            if (parsed.get("kind") != "work" or run.get("status") != "completed" or ended is None
                    or self.now - ended > timedelta(minutes=doctor.WORK_FAILURE_MINUTES)):
                continue
            out.append({"run": run.get("id"), "repo": parsed["repo"], "issue": parsed["issue"], "conclusion": run.get("conclusion"), "ended": doctor.iso(ended)})
        return out

    def plane_direct_switch(self) -> str:
        """business.yml `tickets.plane.direct`, for the `plane_direct` check:
        `on`, `off`, or '' when this business has no Plane (or its file
        cannot be read)."""
        def read():
            plane = __import__("agentlib.config", fromlist=["load"]).load().plane
            return "" if plane is None else ("on" if plane.direct else "off")
        return self.attempt("plane_direct", read, "") or ""

    def decision_records(self) -> dict:
        """For the `decision_records` check (agentlib/decisions.py):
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
        entries = markers.ledger_entries(self.ledger("Reviews", since), ACTIONS_BOT)
        found = reviewrules.report(rules, findingrecord.record(entries, self.now))
        return {"rules": [dict(r, rule=next((x["rule"] for x in rules if x["id"] == r["id"]), "")) for r in found["rules"] if r["proposal"]],
                "new": found["new"], "day": self.now.strftime("%Y-%m-%d")}

    def friction(self) -> dict:
        """For the `friction` check (agentlib/friction.py): the Reviews
        ledger's verdicts that found something and the Unstick ledger's
        lines of the last FRICTION_HOURS, this month's and the one before:
        headings and classes only, never a finding's body. Also keep refs
        and merge times of owner-authored default-branch revert PRs."""
        from agentlib import friction, markers, unstick
        control = self.control_repo
        if not control:
            return {}
        since = self.now - timedelta(hours=friction.FRICTION_HOURS)
        reviews = friction.reviews_of([e for e in markers.ledger_entries(self.ledger("Reviews", since), ACTIONS_BOT) if e.at and e.at >= since])
        # A move just before the reporting window can rule out an old stop comment.
        evidence_since = since - timedelta(hours=friction.FRICTION_HOURS)
        moves = [line for line in unstick.lines(self.ledger(unstick.TITLE, evidence_since), ACTIONS_BOT)
                 if line["at"] is not None and line["at"] >= evidence_since]
        stops = friction.stops_of([line for line in moves if line["at"] >= since])
        if friction.held_classes(stops):
            # Which planner step held each hold before a start (control#6062): the Waits ledger's rule, read only when
            # such a class has enough tickets to be a pattern. A tick writes every wait each time, so a line from
            # WAITS_SLACK before the window covers a hold the lead moved in its first minutes.
            waits = markers.waits_entries(self.ledger(markers.WAITS_TITLE, since - WAITS_SLACK), ACTIONS_BOT)
            stops = friction.held_rules(stops, waits)
        places = friction.blocked_cards(stops)
        if places:
            # Which engine step wrote each stop on a question, and the reason its run gave (control#6204): the engine's own
            # comments where it stopped, every place, in batched queries (`comments_many`) and one read each for what a
            # batch did not answer whole. What cannot be read is the friction pass's unknown, and a recorded problem.
            wanted = [(card.rpartition("#")[0], int(pr or card.rpartition("#")[2])) for card, pr in places]
            many = getattr(self.gh, "comments_many", None)
            batched = (self.attempt("the comments of stops on a question", lambda: many(self.org, wanted), {}) or {}) if callable(many) else {}
            said = {}
            for (card, pr), (repo, number) in zip(places, wanted):
                found = batched.get((repo, number)) if isinstance(batched, dict) else None
                if found is None:
                    found = self.attempt(f"{card}: the comments of its stop on a question", lambda repo=repo, number=number:
                                         self.gh.comments(self.org, repo, number), None)
                said[(card, pr)] = found
            # Every move read bounds the evidence of the stop after it on the same ticket, the window's and older.
            stops = friction.with_evidence(stops, said, self.engine_logins, moves, since=evidence_since)
        corrections = []
        for repo in self.repos:
            name = repo["name"]
            corrections.extend(friction.owner_reverts(name, repo.get("default_branch") or "main", self.closed_pulls(name), self.now))
        return {"reviews": [dict(r, at=doctor.iso(r["at"])) for r in reviews], "stops": [dict(s, at=doctor.iso(s["at"])) for s in stops],
                "corrections": [dict(c, at=doctor.iso(c["at"])) for c in corrections]}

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
        runs = markers.run_entries(self.ledger("Runs"), ACTIONS_BOT)
        reviews = markers.ledger_entries(self.ledger("Reviews"), ACTIONS_BOT)
        writers = {}
        for line in runs:
            if line["kind"] in ("start", "handover", "round") and line["at"] and line["at"] >= since:
                writers[(line["repo"], line["issue"])] = line.get("family", "claude")
        merged = []
        for (repo, issue), family in sorted(writers.items())[:SAME_FAMILY_ITEMS]:
            pulls = self.attempt(f"{repo}: pull requests of issue {issue}", lambda repo=repo, issue=issue: self.gh.pulls_for_branch(
                self.org, repo, markers.branch_for(issue), state="closed"), []) or []
            if self.there(repo) and not self.there(repo, self.left):        # and those from before it moved
                pulls = pulls + self.from_left(f"{repo}: pull requests of issue {issue} before it moved", lambda repo=repo, issue=issue: self.left.pulls_for_branch(
                    self.org, repo, markers.branch_for(issue), state="closed"), "same_family")
            for pull in pulls:
                if not pull.get("merged_at") or pull["merged_at"] < doctor.iso(since):
                    continue
                sha = ((pull.get("head") or {}).get("sha")) or ""
                # `at`: a gate line from before control#439 names no model (agentlib/doctor.py check_same_family).
                passing = [{"engine": e.engine, "model": e.model, "gate_model": e.gate_model, "at": doctor.iso(e.at) if e.at else ""} for e in reviews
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
                "month": self.now.strftime("%Y-%m"), "engine_keys": [f"{cfg.business.lower()}-"],
                "owner_credits": cfg.copilot_owner_credits,
                # The other companies on the plan (`copilot.shared_with`): each one's part and the size check.
                "business": cfg.business.lower(), "shared_with": dict(cfg.copilot_shared_with)}

    def gemini(self) -> dict:
        """For the `gemini_budget` check: the paid Gemini API's switch and cap
        (business.yml `gemini`), this calendar month (UTC), and the gateway
        keys that are the engine's (the business's own aliases)."""
        try:
            from agentlib import config as config_mod
            cfg = config_mod.load()
        except Exception:  # noqa: BLE001 - no settings: the check says nothing
            return {}
        return {"on": cfg.gemini_on, "monthly_cap_usd": cfg.gemini_monthly_cap_usd, "warn_pct": cfg.gemini_warn_pct,
                "fallback_pct": cfg.gemini_fallback_pct, "month": self.now.strftime("%Y-%m"), "engine_keys": [f"{cfg.business.lower()}-"]}

    def searched(self, query: str, most: int, there) -> dict:
        """GitHub's search over the organisation, and `there(repository)` of each one that moved in place of GitHub's hits in its copy."""
        names = dict.fromkeys([*(r["name"] for r in self.repos), *([self.control_repo] if self.control_repo else [])])
        moved = [name for name in names if self.on_forge(name)]        # and those nobody knows the home of: GitHub's word may be an old copy's
        if not moved:
            return self.left.get("search/issues", q=query, per_page=most)
        found = self.attempt("a search of the whole organisation", lambda: self.left.get("search/issues", q=query, per_page=most), None)
        if not isinstance(found, dict):
            found = {"unread": True}
            self.unproven("Collector.searched")
        rows = [i for i in found.get("items") or [] if not self.on_forge(str(i.get("repository_url") or "").rsplit("/", 1)[-1])]
        return {**found, "items": rows + [{**i, "repository_url": f"https://api.github.com/repos/{self.org}/{name}"} for name in moved
                                          for i in self.attempt(f"{name}: its part of a search", lambda name=name: there(name), []) or []]}

    def lead_lane(self) -> dict:
        """For the `lead_lane` check: the organisation's open issues on the
        lead's lane (label `for:lead`), one search, at most 100."""
        found = self.attempt("issues on the lead's lane", lambda: self.searched(
            f"org:{self.org} is:issue is:open label:for:lead", 100, lambda repo: self.gh.issues(self.org, repo, labels="for:lead")), None)
        failed = "the search for the lead's lane failed"
        if not isinstance(found, dict):
            return {"items": [], "unread": failed}
        items = []
        for issue in found.get("items") or []:
            repo = str(issue.get("repository_url") or "").rsplit("/", 1)[-1]
            if repo and isinstance(issue.get("number"), int):
                items.append({"repo": repo, "number": issue["number"], "title": str(issue.get("title") or "")[:200],
                              "updated_at": issue.get("updated_at"), "url": issue.get("html_url") or ""})
        return {"items": items, "unread": failed if found.get("unread") else ""}

    def schedule_filing(self) -> dict:
        """For the `schedule_filing` and `report_work` checks
        (agentlib/schedroute.py): the business's tracker (none: GitHub is
        the tracker and nothing here applies); the open GitHub issues a
        scheduled job filed itself in the last SCHEDULE_FILING_HOURS (its
        footer "Filed by the scheduled job"), one search; the open run
        records (`digest`) of that time in the control repository; and the
        tick's `report_work` and `owner_list` from its status feed."""
        from agentlib import config as config_mod, schedroute
        try:
            kind = (schedroute.tracker(config_mod.load()) or ("",))[0]
        except Exception:  # noqa: BLE001 - no business.yml here: nothing applies
            kind = ""
        if not kind or not self.control_repo:
            return {"tracker": ""}
        since = (self.now - timedelta(hours=doctor.SCHEDULE_FILING_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        found = self.attempt("issues the scheduled jobs filed", lambda: self.searched(
            f'org:{self.org} is:issue is:open "Filed by the scheduled job" created:>={since}', 50, lambda repo: [
                i for i in self.gh.issues(self.org, repo, since=since) if "filed by the scheduled job" in str(i.get("body") or "").lower() and str(i.get("created_at") or "") >= since]), None)
        items = []
        for issue in (found or {}).get("items") or [] if isinstance(found, dict) else []:
            repo = str(issue.get("repository_url") or "").rsplit("/", 1)[-1]
            if repo and isinstance(issue.get("number"), int):
                items.append({"repo": repo, "number": issue["number"], "title": str(issue.get("title") or "")[:200], "url": issue.get("html_url") or ""})
        if self.on_forge(self.control_repo):        # (a search that names a repository that moved is refused)
            records = {"items": [i for i in self.attempt("open run records", lambda: self.engine.issues(self.org, self.control_repo, labels="digest", since=since), []) or []
                                 if (i.get("user") or {}).get("login") == ACTIONS_BOT and str(i.get("created_at") or "") >= since]}
        else:
            records = self.attempt("open run records", lambda: self.left.get(
                "search/issues", q=f"repo:{self.org}/{self.control_repo} is:issue is:open label:digest author:app/github-actions created:>={since}",
                per_page=50), None)
        for issue in (records.get("items") or []) if isinstance(records, dict) else []:
            if isinstance(issue.get("number"), int):
                items.append({"repo": self.control_repo, "number": issue["number"], "title": str(issue.get("title") or "")[:200],
                              "url": issue.get("html_url") or "", "record": True})
        status, unread = self.status_feed()
        work = (status or {}).get("report_work")
        unfiled = (status or {}).get("unfiled_tickets")
        ended, open_ones = (status or {}).get("ended_findings"), (self._kept_plan or {}).get("open_findings")
        backlog = (status or {}).get("lead_backlog")
        owners = (status or {}).get("owner_list")
        lanes = (status or {}).get("tracker_lanes")
        idle = (status or {}).get("idle_ghosts")
        answers = (status or {}).get("owner_answers")
        unmoved = (status or {}).get("answers_unmoved")
        cuts = (status or {}).get("cuts")
        return {"ended_findings": ended if isinstance(ended, dict) else None, "open_findings": open_ones if isinstance(open_ones, dict) else None, "owner_answers": answers if isinstance(answers, list) else None,
                "answers_unmoved": unmoved if isinstance(unmoved, list) else None,
                "cuts": cuts if isinstance(cuts, list) else [] if isinstance(status, dict) else None,
                "idle_ghosts": idle if isinstance(idle, dict) and idle else None,
                "tracker_lanes": lanes if isinstance(lanes, dict) and lanes else None, "lead_lane_since": self.lead_lane_since(lanes), "tracker": kind, "issues": items[:40], "unread": "" if isinstance(found, dict) and not found.get("unread") else "the search for schedule-filed issues failed",
                "report_work": work if isinstance(work, dict) else None, "unfiled_tickets": unfiled if isinstance(unfiled, dict) else None, "lead_backlog": backlog if isinstance(backlog, dict) and backlog else None, "owner_list": owners if isinstance(owners, dict) and owners else None}

    def closings_before(self, listed) -> dict | None:
        """For a state from before the orders were kept (agentlib/closings.py): when each ticket of this doctor was last
        ordered closed, from its own run records of the last RECORD_DAYS. Read once, as the state then has it.
        None when the state has it, or the records or the feed were not read: the next run asks again."""
        if isinstance(self.closings_seen, dict) or not self.job or not isinstance(listed, dict):
            return None
        since = (self.now - timedelta(days=closings.RECORD_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        records = self.attempt("its own closings", lambda: self.engine.issues(self.org, self.control_repo, labels="digest", state="all", since=since), None)
        return closings.from_records([r for r in records if (r.get("user") or {}).get("login") == ACTIONS_BOT], self.job) if isinstance(records, list) else None

    def github_spend(self) -> dict:
        """For the `github_spend` check (agentlib/ghspend.py): who spent each
        of GitHub's hourly allowances in the last hour, summed from the
        `GitHub spend` ledger's lines of it (one per run, the run's jobs'
        counts). {"budgets": {limit: {counted, free, runs, by}}, "lines"}, or
        {} when the ledger could not be read."""
        from agentlib import ghspend
        if not self.control_repo:
            return {}
        since = self.now - ghspend.HOUR - timedelta(minutes=10)
        problems = len(self.problems)
        comments = self.ledger(ghspend.TITLE, since, months=ghspend.MONTHS)
        if len(self.problems) > problems and not comments:
            return {}
        lines = ghspend.entries(comments, ACTIONS_BOT)
        found = ghspend.split(lines, self.now)
        return {"budgets": {ghspend.key_text(key): row for key, row in found.items()}, "lines": len(lines)}

    def github_cost(self) -> dict:
        """For the `github_cost` check (agentlib/ghcost.py): this
        ISO week's records of what GitHub cost us. githubstatus.com's
        incident history; this repository's runs created during a watched
        incident and the Waits ledger's ticks then; this week's Plan cost
        and Runs lines; ledger issues and once-a-day digests made twice.
        Whatever cannot be read is a line in `unread`, never a crash."""
        from agentlib import config as config_mod, ghcost, ledgerstore, markers, plancost, schedules

        control = self.control_repo
        if not control:
            return {}
        week, since = ghcost.week_of(self.now)
        stamp = doctor.iso(since)
        out: dict = {"week": week, "since": stamp, "unread": []}
        try:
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

        issues = self.attempt(f"{control}: ledger issues", lambda: self.engine.paginate(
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

        named = {}
        with contextlib.suppress(Exception):
            named = config_mod.load(need_timezone=False).ledger_sources

        def lines(base: str, after: str) -> list:
            got = []
            if ledgerstore.BY_TITLE.get(base) in named:
                # Its lines may be the store's own: through the one reader that knows (`ledger`).
                problems = len(self.problems)
                got = self.ledger(base, markers.parse_time(after), months=2)
                if len(self.problems) > problems:
                    out["unread"].append(f"the {base} ledger")
                return got
            for issue in ours:
                if str(issue.get("title") or "") in {f"{base} {month}" for month in months}:
                    found = self.attempt(f"{control}: {issue.get('title')}", lambda issue=issue: self.engine.comments(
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
            found = self.attempt(f"{control}: runs during an outage", lambda window=window: self.engine.paginate(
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
        digests = self.attempt(f"{control}: this week's digests", lambda: self.engine.paginate(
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

    def project_ids(self) -> list:
        """For the `project_ids` check: [{repo, said, is}], where projects.yml says another GitHub number than GitHub does, and, once some
        repository has moved to the forge, one it says nothing of (`said` 0). GitHub's numbers are in the list this run started with.
        A projects.yml that can't be read says nothing of its numbers: the check's ticket stays (`checks_that_ran`)."""
        try:
            registry = projects.load()
        except (OSError, projects.ProjectsError) as error:
            self.problems.append(f"projects.yml: its repository numbers were not checked ({type(error).__name__})")
            self.unread_checks = getattr(self, "unread_checks", set()) | {"project_ids"}
            return []
        moved = any(project.home == "forge" for project in registry.projects)
        out = []
        for repo in self.repos:
            project = registry.get(repo["name"])
            said = project.github_id if project is not None else 0
            if type(repo.get("id")) is int and said != repo["id"] and (said or moved):
                out.append({"repo": repo["name"], "said": said, "is": repo["id"]})
        return out

    def left_on_branch(self) -> list:
        """For the `left_on_branch` check: each file a workflow left on a branch at GitHub (projects.yml) that isn't the default
        branch's. The branch is GitHub's wherever the repository lives now (`left`); the default branch is read where it lives."""
        try:
            registry = projects.load()
        except (OSError, projects.ProjectsError) as error:
            self.problems.append(f"projects.yml: what waits on a branch was not looked for ({type(error).__name__})")
            self.unproven("Collector.left_on_branch")
            return []
        out = []
        for repo in self.repos:
            project = registry.get(repo["name"])
            for branch, path in project.left_on_branch if project is not None else ():
                item = self.attempt(f"{repo['name']}: {path} on {branch}", lambda repo=repo, branch=branch, path=path: self.left_there(repo, branch, path), {"unread": True})
                if item:
                    out.append({"repo": repo["name"], "branch": branch, "file": path, **item})
        return out

    def left_there(self, repo: dict, branch: str, path: str) -> dict | None:
        """None: no such branch, or the same file on both."""
        name, main = repo["name"], repo.get("default_branch") or "main"
        tip = self.left.branch_sha(self.org, name, branch)
        if not tip:
            return None
        there, here = _file_id(self.left, self.org, name, path, tip), _file_id(self.gh, self.org, name, path, main)
        if there == here:
            return None
        commit = self.left.commit(self.org, name, tip)
        parents = [p.get("sha") for p in commit.get("parents") or []]
        if not there or len(parents) != 1:
            raise ValueError(f"not one commit that holds {path}")
        home = f"https://github.com/{self.org}/{name}"
        return {"content": there, "made_at": ((commit.get("commit") or {}).get("committer") or {}).get("date"), "remote": home,
                "older": _file_id(self.left, self.org, name, path, parents[0]) != here, "url": f"{home}/compare/{main}...{tip}"}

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
        data["unread_checks"] = sorted(getattr(self, "unread_checks", set()))
        data["beyond"] = self.beyond
        data["api_calls"] = getattr(self.gh, "calls", None)
        data["pin_sources"] = self.pin_sources
        return data

    def collect_jobs_only(self) -> dict:
        """Only what the jobs-only checks read (doctor.JOBS_ONLY_CHECKS, a
        business's stopped-pods doctor): the job records of the
        window, none of the failed runs' logs, lanes, pins, ledgers or
        releases the shift doctor gathers, and nothing of a lab repository."""
        data = self.collect_opt_in()
        jobs, counted = self.jobs()
        data.update(jobs=jobs, jobs_truncated=counted["read"] < counted["runs"], job_runs=counted, job_reads=dict(self.job_reads))
        data["could_not_fetch"] = self.problems[:60]
        data["unread_checks"] = sorted(getattr(self, "unread_checks", set()))
        data["beyond"] = self.beyond
        data["api_calls"] = getattr(self.gh, "calls", None)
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
        moved = {name for name in names if self.on_forge(name)}
        found = self.attempt("agents' stops: search", lambda: self.left.get("/search/issues", q=query, per_page=MAX_LANE_STOPS), None)
        if found is None and moved:
            self.unproven("Collector.agent_stops")
        found = found or {}
        items = [i for i in found.get("items") or [] if str(i.get("repository_url") or "").rsplit("/", 1)[-1] not in moved][:MAX_LANE_STOPS]
        for name in sorted(moved):
            said = self.attempt(f"{name}: comments since {doctor.iso(since)}", lambda name=name: self.gh.repo_comments(self.org, name, doctor.iso(since)), []) or []
            for number in sorted({int(str(c.get("issue_url") or "").rsplit("/", 1)[-1]) for c in said if str(c.get("body") or "").startswith(envfit.STOP_HEADING)})[-MAX_LANE_STOPS:]:
                issue = self.attempt(f"{name}#{number}", lambda name=name, number=number: self.gh.issue(self.org, name, number), {}) or {}
                items.append({"repository_url": f"/{name}", "number": number, "title": issue.get("title")})
        out = []
        for item in items:
            repo = str(item.get("repository_url") or "").rsplit("/", 1)[-1]
            number = item.get("number")
            if repo not in names or not isinstance(number, int):
                continue
            comments = self.attempt(f"{repo}#{number}: comments", lambda repo=repo, number=number: self.gh.comments(self.org, repo, number), []) or []
            for comment in comments:
                body = str(comment.get("body") or "")
                at = doctor.parse_time(comment.get("created_at"))
                who = comment.get("user") or {}
                # The forge marks no account as a program's: the engine's and the ghosts' go by their names there.
                ours = who.get("type") == "Bot" or (repo in moved and forgewrite.ENGINE_LOGIN.fullmatch(str(who.get("login") or "")) is not None)
                if not body.startswith(envfit.STOP_HEADING) or not at or at < since or not ours:
                    continue
                need = envfit.stop_need(body)
                if need:
                    out.append({"repo": repo, "issue": number, "need": need[0], "why": need[1], "at": doctor.iso(at),
                                "title": str(item.get("title") or "")[:200],
                                **({"tool": envfit.stop_tool(body)} if need[0] == "tool" and envfit.stop_tool(body) else {})})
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
            "unpublished": self.unpublished(), "published": self.published, "publish_waits": self.publish_waits(),
            "stacked_pulls": self.stacked_pulls(), "pins": self.pins(), "lab_running": self.lab_running(), "tag_runs": tag_runs, "releases": releases,
            "release_schedule": self.release_schedule(releases), "project_ids": self.project_ids(), "left_on_branch": self.left_on_branch(),
            "control_repo": self.control_repo, "mirrors": self.mirrors(), "arch": arch, "arch_runs": arch_runs,
        }
        # same_family reads the Runs and Reviews ledgers whole: read them whole
        # once, and every check with a window is served from that read.
        self.whole_ledgers = {"Runs", "Reviews"}
        data["workflow_files"], data["workflow_cache"] = self.workflow_files()
        # What the ghosts' shell has (the lab's images/agent-shell/tools.json), for `shell_tools`.
        data["shell_tools"] = self.shell_tools()
        # The router's names in the lab repository, and when they last changed, for `router_names`.
        data["router_names"], data["router_names_changed_at"] = self.router_names()
        # What the lab repository gives each machine, which differences wait, and when that last changed, for `node_settings`.
        data["node_settings"], data["node_settings_waiting"], data["node_settings_changed_at"] = self.node_settings()
        data["skill_files"], data["skill_cache"] = self.skill_files()
        # Which skills the writers read, and whether those runs passed their first review (agentlib/skilluse.py).
        data["skill_use"] = self.skill_use(data["skill_files"])
        # Each house rule's record: findings that cite it, and first reviews passed (agentlib/houserules.py).
        data["house_rules"] = self.house_rules()
        data["schedule_health"] = self.schedule_health()
        data["same_family"] = self.same_family()
        data["sandbox"] = self.sandbox_lines()
        # Runs that went on without the ghosts tool.
        data["ghosts_tool"] = self.ghosts_tool_lines()
        # The lab's runs before and after the loop guard's switch to stop_first, weekly (GS-886).
        data["loop_guard"] = self.loop_guard()
        # Which model for which job, from our own ledgers, weekly (agentlib/routingwatch.py).
        data["routing_evidence"] = self.routing_evidence()
        data["routing_costs"] = self.routing_costs()
        # Work started without a ghost of the cast (docs/ghosts.md, "Never a nameless ghost").
        data["nameless_ghosts"] = self.nameless_ghost_lines()
        # Starts no work run followed: a dispatch that was lost (the `lost_runs` check).
        data["lost_starts"] = self.lost_starts()
        # The paid runners' minutes this month, for the spend guard (agentlib/paidbudget.py).
        data["paid_ledger"] = self.paid_ledger()
        # Repeat attempts that carried on from the last one's work, against those that started over (agentlib/stoppedwork.py).
        data["carried_on"] = self.carried_on()
        # New cards a day made from stopped tickets (the `stopped_cards` check).
        data["stopped_cards"] = self.stopped_cards()
        # Starts the broker's restarts voided this week, with each restart's cause.
        data["broker_restarts"] = self.broker_restarts()
        # Paths the infrastructure broke, as the planner holds them.
        data["infra_holds"] = self.infra_holds()
        # Claude accounts whose sign-in the API refused on a run in the last day (a 401).
        data["signed_out"] = self.signed_out_lines()
        # Each plan's week, for a plan on course to run out before its reset (agentlib/planpace.py).
        data["plan_weeks"] = self.plan_weeks()
        data["account_readings"], data["account_spent"] = self.account_readings(), self.account_spent()
        data["claude_accounts"] = max([int(os.environ.get("AGENT_ACCOUNT_COUNT") or 0), *(line["account"] for line in data["plan_weeks"])])
        data["accounts_answered"] = self.accounts_answered()
        # Each Claude account's five-hour and weekly readings, for one with none.
        data["account_usage"] = self.account_usage()
        data["claude_sign_in_command"] = self.claude_sign_in_command()
        data["lead_lane"] = self.lead_lane()
        data["schedule_filing"] = self.schedule_filing()
        data["doctor_job"] = self.job
        data["closings_before"] = self.closings_before((data["schedule_filing"] or {}).get("open_findings"))
        data["copilot"] = self.copilot()
        data["gemini"] = self.gemini()
        # What each tick saw and did, for the watchdog (agentlib/watchdog.py).
        data["watch_ticks"] = self.watch_ticks()
        # Why each ticket that only waits to start has not, in the planner's words, for `idle_fleet`.
        data["queued_why"] = self.queued_why()
        data["failed_work_runs"] = self.attempt("failed work runs", self.failed_work_runs, []) or []
        data["stuck_runs"] = self.attempt("stuck runs", self.stuck_runs, []) or []
        # The work slots the fleet has (business.yml `limits.max_parallel_work`), for `idle_fleet`.
        data["work_capacity"] = self.attempt("capacity", lambda: __import__("agentlib.config", fromlist=["load"]).load().limit("max_parallel_work"), 0) or 0
        data["incremental_ticks"] = self.incremental_ticks()
        # The shadow of starting from the Plane item, and whether that switch is on (`plane_direct`).
        data["plane_direct_ticks"] = self.plane_direct_ticks()
        data["plan_outcomes"] = self.attempt("plan_outcomes", self.plan_outcomes, [])
        data["ledger_copies"] = self.ledger_copies()
        data["plane_direct_switch"] = self.plane_direct_switch()
        # The silent failures of 20-22 Dec: a ledger the fetch leaves out, a red default branch or lab/running, failing work runs.
        data["ledger_fetches"] = self.ledger_fetches()
        data["red_default"] = self.attempt("red default branches", self.red_default, None)
        data["red_at_github"] = self.attempt("what is red at GitHub on its copies", self.red_at_github, None)
        data["default_green"] = self.default_green
        data["lab_red"] = self.lab_red()
        data["starts_written"] = self.attempt("the starts in the Runs ledger", self.starts_written, None)
        data["work_runs_ended"] = self.attempt("work runs that ended", self.work_runs_ended, None)
        # The lab merge queue's order for its next repositories (`merge_queue_next`), from the doctor's schedule.
        data["merge_queue_order"] = list(self.merge_queue_order)
        # Commits on default branches with no green required checks (`unproven_main`), and the proven ones, kept.
        data["unproven_main"], data["proven_main"] = self.unproven_main(), self.proven_state()
        # The day's friction (agentlib/friction.py): the Reviews and Unstick ledgers' last hours.
        data["friction"] = self.friction()
        # The decision records' lint and the records whose cited code changed since.
        data["decision_records"] = self.decision_records()
        # The learned review rules' records and what the retro would propose .
        data["review_rules"] = self.review_rules()
        # Open pull requests GitHub ran no checks for, and whether GitHub reports an outage now.
        data["no_checks"] = self.no_checks()
        # Open pull requests that conflict, and how far behind those and the ones with no checks are (`stalled_pulls`).
        data["stalled_pulls"] = self.stalled_pulls()
        # Approved changes only a person may merge, and since when each is on the coordinator's lane (`gated_waiting`).
        data["gated_waiting"] = self.gated_waiting()
        # How often each open head was put in the merge queue (`queued_again`).
        data["queued_again"] = self.queued_again()
        # Open pull requests with no update for days, from the same lists (`stalled_pulls`, idle).
        data["idle_pulls"] = self.idle_pulls()
        data["pin_pull"] = self.pin_pull()
        waiting = [pull for pull in data["no_checks"] if pull.get("minutes", 0) >= doctor.STALL_NO_CHECKS_MINUTES and pull.get("base")]
        for name in dict.fromkeys(pull["repo"] for pull in waiting):
            mine = [pull for pull in waiting if pull["repo"] == name]
            behind = self.behind_many(name, mine)
            for pull in mine:
                pull["behind_by"] = behind.get((str(pull["base"]), pull["head_sha"]))
        data["outage"] = ghstatus.read() if os.environ.get("AGENTS_STATUS_PAGE") == "on" else ""
        data["agent_stops"] = self.agent_stops()
        # Runs stranded in the queue behind nothing, and ghost runs the sandbox cache let down.
        data["stranded_runs"] = self.stranded_runs()
        # The checks merges wait for, for `passed_over`: one that waits while its runner set starts newer jobs.
        data["required_checks"] = self.required_checks()
        data["mcp_cache"] = self.mcp_cache_lines()
        # Ghost runs the sandbox cache let down on their repository's prepared caches.
        data["repo_cache"] = self.repo_cache_lines()
        # Planned actions Act had no handler for and skipped (2026-12-12, `lapse_block`).
        data["act_unknown"] = self.act_unknown_lines()
        # Where VECTOR's seat stood at the end of each desk run.
        data["desk_seat"] = self.desk_seat_lines()
        # What GitHub cost us this week (agentlib/ghcost.py).
        data["github_cost"] = self.github_cost()
        # Who spent each of GitHub's hourly allowances in the last hour (agentlib/ghspend.py).
        data["github_spend"] = self.github_spend()
        # Gaps between the ticks' starts, and who started them again.
        data["tick_runs"] = self.tick_runs()
        data["updates_refused"] = self.updates_refused(data["tick_runs"].get("tick") or [])
        data["clock_ahead"] = self.clock_ahead()
        data["early_deaths"] = self.early_deaths()
        data["same_errors"] = self.same_errors()
        # Whether the planner and its wake-up job still do their work, against the company's limit.
        data["planner"] = self.planner(data["tick_runs"])
        # The planner watch's ticket for a stop, so `heartbeat_failing` files no second one.
        data["planner_watch_tickets"] = self.planner_watch_tickets(data)
        # The cards that wait on nobody, and since when the doctor saw each so.
        data["cards_unowned"] = self.cards_unowned()
        # Worked on -> fully done, and the stuck middle by step, as the tick's feed has it.
        data["flow"] = self.flow()
        if isinstance(data["flow"], dict):
            data["flow"]["starts_refused"] = self.starts_refused()
        # Every waiting card's state and since when (agentlib/statetable.py), and the health numbers (the audit of 2026-12-09).
        data["held_cards"] = self.held_cards()
        # Whether the feed names every card it cut, so the store can retire the gone ones (2026-12-14).
        data["cards_sweep"] = self.cards_sweep()
        data["cards_read"] = self.cards_read()
        status, _unread = self.status_feed() if self.control_repo else (None, "")
        data["missing_blockers"] = [r for r in (status or {}).get("missing_blockers") or [] if isinstance(r, str)][:50]
        # When the tick last wrote its status feed (`status_stale`, 2026-12-14: none for hours while every tick passed).
        data["status_generated_at"] = (status or {}).get("generated_at")
        data["status_unread"] = _unread
        data["status_issue_at"] = self.status_issue_written() if self.control_repo else None
        # How near each document we keep on GitHub is to what GitHub takes (2026-12-17).
        data["kept_documents"] = self.kept_documents() if self.control_repo else []
        data["doc_sizes"] = doctor.document_sizes(data["kept_documents"], self.doc_sizes, self.now)
        # Whether the Status issue's summary passed its own limit after its last row cut (control#4693).
        data["status_summary"] = self.status_summary() if self.control_repo else None
        # Lists of the session store the newest tick could not read (scripts/tickets_tick.py `_list`).
        data["lists_unread"] = [w for w in (status or {}).get("warnings") or [] if isinstance(w, str) and w.startswith(tickwords.LIST_UNREAD)][:10]
        data["work_flow"] = self.work_flow()
        # How we're improving, as this run's `ledgers` job fetched it, and the bottlenecks to hold a ticket for (`improving`).
        data["improving"] = self.improving()
        data["yield_day"] = self.attempt("yield", self.yield_day, {}) or {}
        # Each writer model and plan by day, for a writer gone almost silent while work waits; after `yield_day`, whose handoff notes it reads.
        data["writers_silent"] = self.attempt("writers", self.writers_silent, {}) or {}
        data["schedules_seen"] = self.schedules_seen
        data["cards_seen"] = self.cards_seen
        data["held_seen"] = self.held_seen
        data["lead_lane_seen"] = self.lead_lane_seen
        data["improving_seen"] = self.improving_seen
        data["forge_branches_seen"] = self.forge_branches()
        if truncated:
            self.problems.append(f"job records: the newest {counted['read']} of the {counted['runs']} runs in the private repositories in the last "
                                 f"{WINDOW_HOURS} h were read, so lane waits leave out the oldest {counted['runs'] - counted['read']} runs of that window")
        data["could_not_fetch"] = self.problems[:60]
        data["unread_checks"] = sorted(getattr(self, "unread_checks", set()))
        data["beyond"] = self.beyond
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
    # Why the observe job handed over no lab numbers, in its own words (`_observe`): the
    # `lab_read` check files it, so a doctor blind to the lab is a ticket, not a warning.
    github = {**github, "lab_unread": os.environ.get("LAB_UNREAD", "")[:300]} if lab is None and os.environ.get("LAB_UNREAD") else github
    findings, problems = doctor.run_checks(github, lab)
    problems = list(github.get("could_not_fetch") or [])[:20] + problems
    if github.get("lab_read") is False:
        # A doctor that does not read the lab (`lab-read` not in its tools).
        return findings, problems
    if lab is None:
        problems.insert(0, "the lab's numbers (the observe job handed over nothing): lane findings have no hardware evidence, Argo is not checked")
    else:
        failed = [name for name, result in (lab.get("results") or {}).items() if not isinstance(result, dict) or result.get("status") != "ok"]
        # Left out by this doctor's own size limit (`pack_lab_kept`), not unanswered: the two need different fixes.
        large = sorted(name for name in failed if isinstance(lab["results"][name], dict) and lab["results"][name].get("reason") == "too_large")
        failed = [name for name in failed if name not in large]
        missing = [name for name in doctor.LAB_QUERIES if name not in (lab.get("results") or {})]
        if len(missing) == len(doctor.LAB_QUERIES) and lab.get("results"):
            # A broker that answers only the business's own queries (ticket 1675: its stopped
            # pods), none of the lab-wide ones: those are not asked of it, not unanswered.
            missing = []
        if failed or missing:
            problems.insert(0, "lab queries " + ", ".join(sorted(set(failed + missing))[:12]) + " gave no answer")
        if large:
            problems.insert(0, "lab queries " + ", ".join(large[:12]) + " were answered and left out: the lab's numbers are over this doctor's size limit "
                               "(scripts/doctor.py MAX_LAB_BYTES), so the checks that read them are blind")
        if not isinstance(lab.get("credentials"), dict):
            problems.append("the broker's credential state (its answer has no `credentials` block): expiring or refused credentials are not checked")
    return findings, problems


# ------------------------------------------------------------------ observe

# What the observe job read, by the name the model and file jobs' scripts
# read it under. It leaves the job in the job's sealed file (agentlib/
# sealed.py), which the job's next step uploads as an artifact of this run,
# never as a job output: a job output is printed in the `env:` of the step
# that takes it, and a call's record, a tracker snapshot or the business's
# numbers are not for the run's log (a tenant's run, 2026-12-09;
# docs/security.md, "Nothing sensitive in a step's env").
SEALED = {"lab": "LAB_NUMBERS", "lab_unread": "LAB_UNREAD", "tracker": "TRACKER_SNAPSHOT", "admin": "ADMIN_NUMBERS", "google": "GOOGLE_DATA",
          "meeting": "MEETING_RECORD", "traces": "TRACES_COSTS", "feedback": "FEEDBACK_WINDOW",
          "card": "CAPABILITY_CARD", "outside_users": "OUTSIDE_USERS",
          "paying_customers": "PAYING_COUNT"}
# What the prepare job sealed for this one: VECTOR's desk's notes of the newest call.
FROM_PREPARE = ("DESK_NOTES",)


def hand_on(output: str, text: str) -> None:
    """Seal one of the observe job's reads for the model and file jobs."""
    sealed.put(SEALED[output], text)


def observe() -> int:
    """The observe job: this job's identity token, made out to the broker,
    for the lab's numbers and the schedule's other reads. They leave the job
    in its sealed file (`hand_on`), whose hash it announces as the output
    `sealed_sha256`; the file goes on as an artifact of this run."""
    try:
        sealed.into_environ("prepare", FROM_PREPARE)
        return _observe()
    finally:
        sealed.announce()


def _observe() -> int:
    from agentlib import brokerclient, runtime

    broker = os.environ.get("AGENT_BROKER_URL", "").rstrip("/")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        return unread("AGENT_BROKER_URL is not set or not an address")
    # What the company has (docs/capabilities.md), for the model's prompt, by this job's identity too.
    capability_card(broker, brokerclient.identity_token)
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
    # A goal keeper's daily count of outside users (agentlib/goalkeeper.py
    # `outside-users`), numbers only, by this job's identity too.
    if os.environ.get("OUTSIDE_USERS_READ") == "true":
        outside_users_numbers(broker, brokerclient.identity_token)
    # A goal keeper's daily count of paying customers (`paying-customers`),
    # counted from live Stripe in production; numbers only, by this job's
    # identity too.
    if os.environ.get("PAYING_COUNT_READ") == "true":
        paying_customers_numbers(broker, brokerclient.identity_token)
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
        # A fresh identity token for each try: the broker takes each once.
        # Its answer is read up to MAX_OBSERVE_ANSWER: the client's 32 KB default threw
        # every answer away from at least 2026-12-03 to 12-09 (about 90 KB by then), and
        # every lab check said nothing while the store crash-looped for 80 minutes.
        status, data = brokerclient.post(broker, "/v1/observe", lambda: brokerclient.identity_token(broker), {"schema": 1},
                                         timeout=OBSERVE_WAIT, max_bytes=MAX_OBSERVE_ANSWER)
    except brokerclient.NoToken as error:
        return unread(str(error))
    if status == 200 and not data:
        return unread(f"the broker answered 200 to /v1/observe, but the answer could not be read (over {MAX_OBSERVE_ANSWER // 1024} KB, or not JSON)")
    if status != 200 or data.get("schema") != 1 or not isinstance(data.get("results"), dict):
        return unread(f"the broker answered {status} to /v1/observe" + (f" ({str(data.get('reason') or data.get('error'))[:80]})" if data.get("reason") or data.get("error") else ""))
    text, dropped = pack_lab_kept(data)
    if not text:
        return unread("the lab's numbers are larger than the doctor hands on, even with only the queries it reads")
    hand_on("lab", text)
    ok = sum(1 for r in data["results"].values() if isinstance(r, dict) and r.get("status") == "ok")
    print(f"Lab numbers: {ok} of {len(data['results'])} queries answered ({len(text)} characters handed on).")
    if dropped:
        print(f"::warning::lab queries left out to fit {MAX_LAB_BYTES // 1024} KB: {', '.join(dropped)}")
    return 0


def unread(why: str) -> int:
    """No lab numbers this run: said in the log and handed on to the file job, where the
    `lab_read` check makes it a ticket on the lead's lane (a doctor blind to the lab)."""
    print(f"::warning::no lab numbers this run: {why}.")
    hand_on("lab_unread", why[:300])
    return 0


MAX_ADMIN_OUTPUT = 600 * 1024
# How long the observe job waits for the broker's admin read: its whole read
# (broker/admin.py READ_SECONDS, 150) and a margin.
ADMIN_READ_WAIT = 180
# The largest admin answer read: up to 24 queries, each at most what its
# shape allows. Larger is said, never cut (the client's own default is 32 KB,
# which a few answers passed: the run then had no numbers at all).
MAX_ADMIN_ANSWER = 8 * 1024 * 1024


# The card's largest answer read (120 entries of a few hundred characters each).
MAX_CARD_ANSWER = 512 * 1024


def capability_card(broker: str, identity) -> None:
    """The company's capability card (docs/capabilities.md), handed on as
    `card` (base64 JSON) for the model job's prompt. A notice, never a
    failure: a broker from before the card answers 404, and the prompt then
    has no card."""
    from agentlib import brokerclient, capcard

    try:
        status, data = brokerclient.post(broker, "/v1/capabilities", lambda: identity(broker), {"schema": 1}, max_bytes=MAX_CARD_ANSWER)
    except brokerclient.NoToken as error:
        print(f"::notice::no capability card this run: {str(error)[:200]}")
        return
    card = capcard.held(data) if status == 200 else None
    if card is None:
        print(f"::notice::no capability card this run (the broker answered {status}{'' if status != 200 else ', not a card'}).")
        return
    hand_on("card", capcard.pack(card))
    print(f"Capability card: {len(card['entries'])} entries.")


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


def outside_users_numbers(broker: str, identity) -> None:
    """The company's daily counts of outside users (broker
    `/v1/usage/outside`), sealed for the model and file jobs as
    OUTSIDE_USERS (compact JSON, base64). A warning, never a failure: the
    goal keeper then says the measure has no number."""
    daily_count_numbers(broker, identity, "outside_users", "/v1/usage/outside", "count of outside users")


def paying_customers_numbers(broker: str, identity) -> None:
    """The company's daily counts of paying customers (broker
    `/v1/usage/paying`), sealed as PAYING_COUNT the same way. A broker that
    fails seals nothing: the goal keeper then says "no number", never 0."""
    daily_count_numbers(broker, identity, "paying_customers", "/v1/usage/paying", "count of paying customers")


def daily_count_numbers(broker: str, identity, read: str, path: str, what: str) -> None:
    """One of the platform's daily counts through the broker, sealed under
    SEALED[read]: the read's time, whether it was whole, and each point's
    day end and whole number; nothing else of the answer."""
    import base64

    from agentlib import brokerclient

    try:
        status, data = brokerclient.post(broker, path, lambda: identity(broker), {"schema": 1})
    except brokerclient.NoToken as error:
        print(f"::warning::no {what} this run: {error}")
        return
    if status != 200 or not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get(read), dict):
        print(f"::warning::no {what} this run: the broker answered {status}")
        return
    from datetime import datetime, timezone

    def moment(text):
        try:
            when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        except ValueError:
            return None
        return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if when.tzinfo is not None else None

    answer = data[read]
    points, taken = answer.get("points"), moment(data.get("taken_at"))
    if not isinstance(points, list) or taken is None:
        print(f"::warning::no {what} this run: the answer had no points or no time")
        return
    # Only a time and a whole number each: nothing else of the answer is sealed.
    kept = [{"day_end": moment(p.get("day_end")), "count": p["count"]} for p in points
            if isinstance(p, dict) and type(p.get("count")) is int and p["count"] >= 0 and moment(p.get("day_end"))]
    whole = answer.get("complete") is True and len(kept) == len(points) and len(kept) <= 60
    text = json.dumps({"schema": 1, read: {"taken_at": taken, "complete": whole, "points": kept[:60]}}, separators=(",", ":"))
    hand_on(read, base64.b64encode(text.encode("utf-8")).decode("ascii"))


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
        token = lambda: identity(broker)  # noqa: E731  (a fresh one for each try: the broker takes each once)
        # The broker answers when its whole read is done (each query within
        # its own limit, all within its READ_SECONDS): wait past that.
        # An owners-only job says so: only then does the broker read the reads the lab marks for owners.
        owners = {"audience": "owners"} if os.environ.get("SCHEDULE_AUDIENCE") == "owners" else {}
        status, data = brokerclient.post(broker, "/v1/admin/read", token, {"schema": 1, **({"queries": list(names)} if names else {}), **owners},
                                         timeout=ADMIN_READ_WAIT, max_bytes=MAX_ADMIN_ANSWER)
    except brokerclient.NoToken as error:
        print(f"::warning::no admin numbers this run: {error}")
        # A restart is said as one on the card, apart from a business that has no numbers.
        none("the account broker was restarting (a lab update) and did not answer in time" if error.restarting else "the account broker did not answer")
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
    hand_on("admin", text)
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
        token = lambda: identity(broker)  # noqa: E731  (a fresh one for each try: the broker takes each once)
        body = {"schema": 1, "reads": reads, **({"accounts": list(accounts)} if accounts else {})}
        status, data = brokerclient.post(broker, "/v1/google/read", token, body)
        if status == 400 and accounts:
            # A broker from before several accounts refuses `accounts`: once
            # more without it, which reads its one account (less, never more).
            print("::notice::the account broker is older than several Google accounts: this run reads the default account only.")
            status, data = brokerclient.post(broker, "/v1/google/read", token, {"schema": 1, "reads": reads})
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
    hand_on("google", text)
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
    if os.environ.get("MEETING_CALLS") == "true" and not date:
        # A wrap-up: every call once, the oldest not wrapped up first
        # (docs/meetings.md, "Every call, once").
        listed: dict = {}
        chosen = wrapup_record(cfg, broker, identity, listed)
        if chosen is None and listed.get("calls") is not None:
            # Meet's calls are the ledger's, call by call: only VECTOR's desk's
            # notes may stand in now, for the one call the desk was in.
            chosen = wrapup_desk(meetingread.unpack(os.environ.get("DESK_NOTES", "")), listed["calls"], listed["done"])
            if chosen is None:
                print("No call record to wrap up: every Meet call is wrapped up, and VECTOR's desk has no notes waiting.")
                return
        if chosen is not None:
            text = meetingread.pack(chosen)
            if text:
                hand_on("meeting", text)
                runtime.set_output("meeting_sha256", meetingread.digest(text))
                print(f"Call record: {chosen['date']}, {len(chosen.get('calls') or [])} Meet call(s), {len(chosen['text'])} characters "
                      f"({len(text)} packed); {chosen.get('waiting', 0)} more call(s) or date(s) waiting.")
            return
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
        hand_on("meeting", text)
        runtime.set_output("meeting_sha256", meetingread.digest(text))
        print(f"Call record: {record['date']}, {len(record['text'])} characters ({len(text)} packed).")


def wrapup_since(events_text: str) -> str:
    """The start date a wrap-up run was asked for: an event `{"kind": "call",
    "ref": "since YYYY-MM-DD"}` in its `events` input (the planner's, for a
    call Meet just wrote up or a backfill going on; a person's, by hand).
    The earliest when several; '' without one."""
    try:
        events = json.loads(events_text or "[]")
    except ValueError:
        return ""
    found = [e["ref"][6:] for e in events if isinstance(events, list) and isinstance(e, dict) and e.get("kind") == "call"
             and isinstance(e.get("ref"), str) and re.fullmatch(r"since 20[0-9]{2}-[0-9]{2}-[0-9]{2}", e["ref"])] if isinstance(events, list) else []
    return min(found) if found else ""


def wrapup_desk(desk_record: dict | None, calls: list, done: set) -> dict | None:
    """VECTOR's desk's notes as the record of the one call the desk was in
    (docs/meetings.md, "Every call, once"), when Meet has written nothing of
    that call (`meetingread.choose`: after Meet's grace) and they are not
    wrapped up as they are; None otherwise. The record names that call
    (`meetingread.desk_call`) with no parts, so its digest covers it alone:
    never its date's other calls, and a part Meet writes of it later is
    wrapped up from Meet's own record."""
    from agentlib import meetingread, runtime, wrapup

    if not desk_record or not desk_record.get("ended"):
        return None
    record, why = meetingread.choose(None, desk_record, True, runtime.now())
    if why:
        print(why)
    if record is None:
        return None
    call = meetingread.desk_call(record, calls)
    if call is not None and meetingread.ready_parts(call):
        print(f"VECTOR's notes of the call of {record['date']} are not its record: Meet wrote that call up, and Meet's record is read.")
        return None
    if wrapup.fingerprint(record) in done:
        print(f"VECTOR's notes of the call of {record['date']} are wrapped up as they are.")
        return None
    return dict(record, calls=[{"record": call["record"], "account": call.get("account"), "parts": []}] if call else [])


def wrapup_record(cfg, broker: str, identity, listed: dict | None = None) -> dict | None:
    """The record a wrap-up run wraps up (docs/meetings.md, "Every call,
    once"), or None to read as before (the newest record, or the desk's).

    From the run's start date (`since`, else LOOKBACK_DAYS ago, in the
    business's time zone) to today: Meet's calls (the broker's `calls`
    list), the oldest call whose written parts the ledger (WRAPPED_CALLS,
    the digests' calls lines) does not have, read on its own (its conference
    record): each call is wrapped up once, by itself, never with the calls
    of its date already wrapped up. With a start date and no such call, the
    business's tracker is read date by date for a call record not wrapped
    up yet (WRAPPED, by fingerprint). The record says which call it holds
    (the ledger's next line), from where the next run goes on and how many
    calls or dates still wait. `listed`, when given, gets Meet's calls (None
    without Google), the ledger and the fingerprints wrapped up."""
    from datetime import timedelta

    from agentlib import brokerclient, meetingread, runtime, wrapup

    today = runtime.now().astimezone(cfg.tz).date()
    asked = wrapup_since(os.environ.get("IN_EVENTS", ""))
    start = asked or (today - timedelta(days=meetingread.LOOKBACK_DAYS)).isoformat()
    if start > today.isoformat() or (today - date_of(start)).days > meetingread.MAX_BACKFILL_DAYS:
        print(f"::warning::the start date {start} is not in the last {meetingread.MAX_BACKFILL_DAYS} days; from {meetingread.LOOKBACK_DAYS} days ago")
        start = (today - timedelta(days=meetingread.LOOKBACK_DAYS)).isoformat()
    ledger = meetingread.ledger_of(os.environ.get("WRAPPED_CALLS", ""))
    done = set(filter(None, os.environ.get("WRAPPED", "").split(",")))
    calls, problems = meetingread.fetch_calls(broker, identity, brokerclient.answer, start, accounts=google_accounts())
    for problem in problems:
        print(f"::warning::the calls could not be listed: {problem}")
    if listed is not None:
        listed.update(calls=calls, ledger=ledger, done=done)
    if calls is None:
        return None
    dates = meetingread.due(calls, ledger)
    # A call that took place with nothing written in Google ("notes elsewhere", e.g. Claude Team): its
    # record is the tracker's page of that date. Until 2026-12-08 these dates were read only once no Meet
    # date was left, and never counted as waiting, so a backfill whose last Meet date said "0 more
    # date(s) waiting" ended before the tracker page of 2026-12-07 was tried (another company's backfill).
    elsewhere = meetingread.elsewhere(calls, ledger, runtime.now())
    print(f"Calls from {start}: {len(calls)} in Meet, {sum(len(c) for _d, c in dates)} not wrapped up yet, on {len(dates)} date(s)"
          + (f"; {sum(len(c) for _d, c in elsewhere)} took place with no Google notes, on {len(elsewhere)} date(s), read from the tracker" if elsewhere else "")
          + ".")
    for call in calls:
        # Which calls, when, on which connection, with what written: never a title or a word.
        print(meetingread.call_line(call, ledger))
    # Oldest first: each Meet call with written parts on its own, by its start;
    # on one date, Meet's written calls before the tracker's page.
    todo = sorted([(date, 0, call.get("started_at") or "", [call]) for date, waiting_calls in dates for call in waiting_calls]
                  + [(date, 1, "", held) for date, held in elsewhere], key=lambda e: (e[0], e[1], e[2]))
    tried = set()
    for number, (date, source, _start, waiting_calls) in enumerate(todo):
        waiting = len(todo) - number - 1
        if source == 0:
            (call,) = waiting_calls
            record, problems = meetingread.fetch(cfg, broker, identity, brokerclient.answer, date, {}, accounts=google_accounts(), record=call["record"])
            for problem in problems:
                print(f"::warning::the record of the call of {date} ({call['record']}) could not be read: {problem}")
            if record is None or record.get("kind") != "google" or record.get("record", call["record"]) != call["record"]:
                continue
            record = dict(record, calls=[{"record": call["record"], "account": record.get("account") or call.get("account"),
                                          "parts": meetingread.ready_parts(call)}])
            slot = meetingread.slot_of(call)
            if slot is not None:
                record["slot"] = slot
            if wrapup.fingerprint(record) in done:
                print(f"The call of {date} ({call['record']}) is wrapped up as it is; its ledger line is added with the next.")
                continue
            return dict(record, since=start, waiting=waiting)
        tried.add(date)
        record, problems = meetingread.fetch(cfg, broker, identity, brokerclient.answer, date, {}, google=False)
        for problem in problems:
            print(f"::warning::the tracker's page of the call of {date} could not be read: {problem}")
        if record is None or record["date"] != date:
            print(f"The call of {date} took place with no Google notes, and the tracker has no page for it (a call record titled with its date).")
            continue
        if wrapup.fingerprint(record) in done:
            print(f"The tracker's page of the call of {date} is wrapped up as it is.")
            continue
        print(f"The call record of {date} is the tracker's ({record.get('kind') or 'tracker'}): Meet has no notes of that call.")
        # The calls it stands for go in the ledger with no parts, so they are not waiting again.
        return dict(record, calls=[{"record": c["record"], "account": c.get("account"), "parts": []} for c in waiting_calls],
                    since=start, waiting=waiting)
    # No Meet call left with written parts: the tracker's call records, date
    # by date (docs/meetings.md: a founder's notes of a call Meet did not
    # record, or a "Founders call <date>" page a session wrote from Claude's
    # notes), in a backfill and in the daily run's last LOOKBACK_DAYS alike.
    # Until 2026-12-08 the daily run skipped this and read only the newest
    # record, Google first, so a date whose Meet call had no parts was never
    # wrapped up from its tracker page.
    met = {c["date"] for c in calls if meetingread.ready_parts(c)}
    day = date_of(start)
    while day <= today:
        when = day.isoformat()
        day += timedelta(days=1)
        if when in met or when in ledger["dates"] or when in tried:
            continue
        record, _problems = meetingread.fetch(cfg, broker, identity, brokerclient.answer, when, {}, google=False)
        if record is not None and record["date"] == when and wrapup.fingerprint(record) not in done:
            print(f"The call record of {when} is the tracker's ({record.get('kind') or 'tracker'}): Meet has no notes of a call that day.")
            return dict(record, since=day.isoformat() if day <= today else "", waiting=1 if day <= today else 0)
    return None


def date_of(text: str):
    from datetime import date as Date
    return Date.fromisoformat(text)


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
            status, data = brokerclient.post(broker, "/v1/traces/scores", lambda: identity(broker), {"scores": scores[at:at + 500]}, timeout=120)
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
        token = lambda: identity(broker)  # noqa: E731  (a fresh one for each try: the broker takes each once)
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
    hand_on("traces", base64.b64encode(raw).decode("ascii"))
    print(f"Model usage: {(data.get('coverage') or {}).get('generations', 0)} model calls over {TRACES_DAYS} days ({len(raw)} bytes).")


def wants_asks() -> bool:
    """Whether this run's schedule asks for the owner's requests too
    (`tracker_asks`, agentlib/asks.py). A schedule that cannot be read
    asks for nothing more."""
    from agentlib import config, schedules

    job = os.environ.get("IN_SCHEDULE", "")
    if not job:
        return False
    try:
        return schedules.load_one(os.path.join(config.repo_root(), "schedules"), job).tracker_asks
    except Exception:  # noqa: BLE001 - the snapshot goes on without them
        return False


def wants_own() -> str:
    """The schedule whose own earlier tickets this run follows up
    (`follow_up_own`, agentlib/ownfollow.py), or ''. A schedule that cannot
    be read asks for nothing more."""
    from agentlib import config, schedules

    job = os.environ.get("IN_SCHEDULE", "")
    if not job:
        return ""
    try:
        return job if schedules.load_one(os.path.join(config.repo_root(), "schedules"), job).follow_up_own else ""
    except Exception:  # noqa: BLE001 - the snapshot goes on without them
        return ""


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
    data, problems = trackerread.fetch(cfg, broker, brokerclient.identity_token, brokerclient.answer, asks=wants_asks(), own=wants_own())
    for problem in problems:
        print(f"::warning::the tracker snapshot is missing a part: {problem}")
    text = trackerread.pack(data) if data else ""
    if text:
        hand_on("tracker", text)
        count = sum(len(p["items"]) for t in data["trackers"] for p in t["projects"])
        closed = sum(len(p.get("closed") or []) for t in data["trackers"] for p in t["projects"])
        print(f"Tracker snapshot: {count} open and {closed} recently closed item(s) from {len(data['trackers'])} tracker(s) ({len(text)} characters).")
        for line in trackerread.dropped(trackerread.unpack(text)):
            print(f"::warning::{line}")


def pack_lab(data: dict) -> str:
    raw = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(raw) > MAX_LAB_BYTES:
        return ""
    text = _LAB_ZIP + base64.b64encode(zlib.compress(raw, 9)).decode("ascii")
    return text if len(text) <= MAX_LAB_TEXT else ""


def pack_lab_kept(data: dict) -> tuple[str, list]:
    """The broker's answer as the later jobs get it: only the queries a check reads
    (doctor.LAB_QUERIES and OPTIONAL_LAB_QUERIES; the lab's broker answers others for other
    readers, ci_runner_pods_stopped_24h alone was 43 KB on 2026-12-09), and while it is
    still over MAX_LAB_BYTES the largest optional answer (never `lab_alarms` while another is left), then the largest, said as
    `too_large`. Returns (text, the names left out)."""
    wanted = set(doctor.LAB_QUERIES) | set(doctor.OPTIONAL_LAB_QUERIES)
    results = {k: v for k, v in (data.get("results") or {}).items() if k in wanted}
    kept = {**data, "results": results}
    dropped = []
    text = pack_lab(kept)
    while not text and any(isinstance(v, dict) and v.get("status") == "ok" for v in results.values()):
        sizes = {k: len(json.dumps(v)) for k, v in results.items() if isinstance(v, dict) and v.get("status") == "ok"}
        # The lab's alarms last: they are its own word on what is wrong. The
        # largest optional answer, they went first in every run of 2026-12-16.
        optional = {k: n for k, n in sizes.items() if k not in doctor.LAB_QUERIES and k != "lab_alarms"}
        name = max(optional or sizes, key=(optional or sizes).get)
        results[name] = {"status": "error", "reason": "too_large"}
        dropped.append(name)
        text = pack_lab(kept)
    return text, dropped


def unpack_lab(text: str) -> dict | None:
    """The observe job's output, as the model job and the file job get it
    (environment variable LAB_NUMBERS). Anything odd is no numbers."""
    if not text or len(text) > MAX_LAB_TEXT:
        return None
    try:
        raw = base64.b64decode(text.removeprefix(_LAB_ZIP).encode("ascii"), validate=True)
        if text.startswith(_LAB_ZIP):
            unpacker = zlib.decompressobj()
            raw = unpacker.decompress(raw, MAX_LAB_BYTES + 1)
            if len(raw) > MAX_LAB_BYTES or not unpacker.eof:
                return None
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError, zlib.error):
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
    # A terminal has no way to the lab forge: what lives there is said as not known.
    gh, left = homes.by_home(GitHub(os.environ["GH_TOKEN"]), cfg), GitHub(os.environ["GH_TOKEN"], leftovers=True)
    now = datetime.now(timezone.utc)
    repos = sorted((r for r in homes.org_repos(gh, cfg.org) if cfg.excluded_reason(r) is None), key=lambda r: r["name"].lower())
    github = Collector(gh, cfg.org, repos, now, tz=cfg.tz, bot_login=cfg.bot_login, left=left if callable(getattr(type(gh), "lives_on_forge", None)) else None, queue_logins=cfg.queue_record_logins, lab_repo=args.get("--lab-repo", schedule.lab_repo if schedule else ""), control_repo=cfg.control_repo, forge_schedules=cfg.forge_schedules, forge_trials=cfg.forge_trials, schedules_dir=os.path.join(config.repo_root(), "schedules"),
                       is_public=cfg.is_public, exclude_patterns=cfg.exclude_repos, lab_ignore=schedule.lab_ignore if schedule else (), merge_queue_order=schedule.merge_queue_order if schedule else (), required_checks=schedule.required_checks if schedule else (),
                       lanes=lanes_mod.load(cfg), stuck_label=cfg.label("stuck"), tick_minutes=cfg.limits["tick_minutes"],
                       planner_cycles=cfg.limits["planner_stopped_cycles"], enabled=os.environ.get("AGENTS_ENABLED", ""),
                       whole_history=True).collect()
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

    # The digest comes in the file job's sealed file, fetched by id and
    # checked by the step before (agentlib/sealed.py): never through this
    # step's `env:`, which GitHub prints in the log.
    sealed.into_environ("file", ("OWNERS_DIGEST",))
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
        token = lambda: identity(broker)  # noqa: E731  (a fresh one for each try: the broker takes each once)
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


def runner_health(argv: list[str]) -> int:
    """`doctor.py runner-health POOL (--observe FILE | --prometheus URL --queries FILE)`:
    whether a runner pool (a shell set's label, a CI pool) is reachable now,
    from the lab's listener numbers, without starting a run or spending an
    attempt. Exit 0 healthy, 1 not, 3 when the lab could not
    be asked."""
    pool, args = (argv[0] if argv else ""), dict(zip(argv[1::2], argv[2::2]))
    lab = None
    if args.get("--observe"):
        with open(args["--observe"], encoding="utf-8") as handle:
            lab = json.load(handle)
    elif args.get("--prometheus") and args.get("--queries"):
        with open(args["--queries"], encoding="utf-8") as handle:
            queries = json.load(handle)
        lab = prometheus(args["--prometheus"], {k: v for k, v in queries.items() if k.startswith("lane_listener_")})
    health = doctor.runner_health(lab, pool)
    print({True: "healthy", False: "not healthy", None: "unknown"}[health["healthy"]] + f": {health['why']}")
    return {True: 0, False: 1, None: 3}[health["healthy"]]


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["runner-health"]:
        return runner_health(argv[1:])
    if argv[:1] == ["observe"]:
        return observe()
    if argv[:1] == ["keep"]:
        return keep()
    if argv[:1] == ["local"]:
        return local(argv[1:])
    print("usage: doctor.py observe | keep | local [--prometheus URL --queries FILE] [--save DIR] [--schedule ID] [--lab-repo NAME]"
          " | runner-health POOL (--observe FILE | --prometheus URL --queries FILE)")
    return 2


if __name__ == "__main__":
    sys.exit(main())
