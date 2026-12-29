"""Scheduled jobs: `schedules/<id>.md` files and when they are due.

A schedule file is front matter plus a prompt:

    ---
    name: Mission Control
    when: weekdays 07:00        # days + HH:MM in the business timezone
    tools: [github-read]        # `web`, `github-read`, `tracker-read` (and `lab-read`, a doctor's)
    may_file: 0                 # most tickets one run may file; `all`: every new finding
    auto_start: false           # filed tickets also get the start label
    repos: any                  # where tickets may go: `any`, a list, or `projects` (projects.yml's active and maintained)
    visibility: any             # snapshot covers: any, private or public repositories
    ghost_role: ci_doctor       # optional: the role whose ghost wears it (docs/ghosts.md)
    kind: digest                # `digest` (the model writes it) or `doctor` (docs/shift-doctor.md)
    file_to: github             # where its tickets go: `github` issues, or the company's `tracker`
    lab_repo: infra             # doctor only: the repository the lab is described in
    enabled: true               # optional: false keeps the job and never runs it (paused)
    lab_ignore: ["*other-co*"]  # doctor only: lab workloads it never reports (names or globs)
    merge_queue_order: [a, b]   # doctor only: the repositories the lab merge queue drives next, in order (`merge_queue_next`)
    citations: false            # true: every claim line cites the snapshot, or is marked "Unverified:"
    model: local                # optional: `local` (the lab's models) or `frontier` (Claude); default business.yml schedule_model
    feeds: [https://...]        # optional, with `web`: public RSS/Atom feeds and forum listings, read before the model starts
    read_files: [repo:path]     # optional: files of repositories in scope (`repo:docs/x.md#Heading` for one section)
    doc_files: false            # optional: true lists each repository's doc files and merged pull requests' files in the snapshot
    structure_proposals: false  # optional: a local job whose proposals block is missing gets it from one small frontier call
    no_public: true             # optional: nothing this job writes may reach a public repository
    shape: ticket               # optional, with `file_to: tracker`: its items in the shared ticket shape (agentlib/ticketshape.py)
    writer: lab                 # optional, with `shape: ticket` and `model: local`: its own `content` tickets start on the lab's model (docs/schedules.md)
    mirrors: repo:path#Heading  # optional: the prompt restates that section; the shift doctor says when it changes
    mirrors_sha256: <64 hex>    # with `mirrors`: section_sha256 of the section as the prompt restates it
    rota: projects              # optional: each run covers the projects of projects.yml whose day it is (docs/projects.md)
    goals: keep                 # optional: the goal keeper; code counts each objective's check and decides what is filed (agentlib/goalkeeper.py)
    goal_checks:                # optional, with goals: keep: how code counts an objective's check, one measure line each
      O9: digests docs-keeper in 7d at least all
    checks: [media]             # doctor only: which checks run (default: every check but the opt-in ones)
    turns:                      # optional: each run takes the next subject in turn, with that turn's files
      site: ["repo:docs/site.md"]
      phone: []
    digests_from: [ui-scout]    # optional, with github-read: that job's digest of today, whole, by its own key
    control_digests: [own]      # optional: whose earlier digests `_control.json` holds (`own` = this job); default every job's
    page: true                  # optional: the job keeps one page of its own, named by its id, from pages/<id>.json (agentlib/pagefile.py)
    post: no_call               # optional, with page and calendar-read: on a day with no call, its short version in General with the page
    tracker_asks: true          # optional, with page and tracker-read: the snapshot also holds the owner's requests (agentlib/asks.py)
    follow_up_own: true         # optional, with tracker-read and file_to: tracker: the job follows up its own earlier tickets (agentlib/ownfollow.py)
    renders: ["repo:play-phone-*"]  # optional: our own renders (media manifest asset ids), as pictures; or a mapping per turn
    renders_max: 30             # optional, with renders: how many pictures a run fetches, 1 to 40 (default 6); the vision model sees them 6 at a time
    renders_focus: "..."        # optional, with renders: one extra thing the vision model is asked to say about each picture (at most 400 characters)
    renders_rotate: true        # optional, with renders: each run (each round of its turn) takes the next renders_max of the matching renders, in turn
    option_sets: design/options # optional: this repository's folder of design option sets; each run picks the oldest set not yet picked (agentlib/optionsets.py)
    judge: repo:path#Heading    # optional, `model: local` with `renders`: the design judge scores each screen row of that table (agentlib/judgetable.py)
    drive: [<file id or link>]  # optional, with `drive-read`: documents of the business's Google Workspace to read (docs/google.md)
    google: [default, nick]     # optional, with calendar-read, drive-read or meeting-read: only these of the business's Google accounts (default: every one it connected for its agents)
    admin_reads: [funnel_health]  # optional, with admin-read: only these of the business's admin queries (default: those the lab marks `any_job`)
    audience: owners            # optional: `owners` keeps the digest and the job's card to the company's owners (default `members`)
    reports_into: repo:site     # optional: the line of work the job reports into: a module's key (or `module:<key>`), `project:<name>` or `repo:<name>`
    on:                         # optional: also start when something happens (agentlib/schedevents.py); `when` still runs it at its times
      merged:
        label: release-note
        repos: [app]
    max_per_hour: 2             # optional, with `on`: event starts an hour (1 to 6) and a day (`max_per_day`, 1 to 24)
    keep_days: 30               # optional: the digest is kept this many days (1 to 365) in the app, then removed; the issue holds a stub
    scan: nightly               # `kind: security` only: which scan set runs (nightly or weekly; docs/security-ghost.md)
    read_code: true             # `kind: security` with `scan: nightly`: the gateway's model reads each finding in the code (agentlib/seccode.py)
    ---
    <the prompt>

Days: `daily`, `weekdays`, `weekends`, or a comma list of mon..sun, then
one time or several (`daily 06:35,10:35,14:35`: each its own run slot, at
most MAX_TIMES, at least an hour apart). Or `monthly D HH:MM`: on day D (1 to
28) of every month. Or `hourly :MM`: every hour at that minute (a doctor only).
"""

from __future__ import annotations

import os
import re
import dataclasses
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from . import miniyaml
from .config import _GLOB_RE, NAME_RE

__all__ = ["SNAPSHOT_TOOLS", "Schedule", "ScheduleError", "parse", "load_all", "is_due", "on_day", "DOCTOR_CHECKS", "OPT_IN_CHECKS", "start_of_day_utc", "slot_start_utc", "interval_hours", "created_today", "model_of", "MODELS",
           "slot_of", "times_of", "MAX_TIMES", "QUIET_HOURS",
           "turn_of", "turn_prompt", "TURNS_FROM"]

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,48}$")
_TIME = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
_WHEN = re.compile(rf"^(\S+)\s+({_TIME}(?:,{_TIME})*)$")
# Several run slots a day (`daily 06:35,10:35`): at most this many, each at
# least MIN_SLOT_GAP after the one before.
MAX_TIMES = 8
MIN_SLOT_GAP = timedelta(hours=1)
_HOURLY = re.compile(r"^hourly\s+:([0-5][0-9])$")
_MONTHLY = re.compile(r"^monthly\s+([1-9]|1[0-9]|2[0-8])\s+([01][0-9]|2[0-3]):([0-5][0-9])$")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_GROUPS = {
    "daily": frozenset(range(7)),
    "weekdays": frozenset(range(5)),
    "weekends": frozenset((5, 6)),
}
# `lab-read`: the lab's numbers through the account broker (the schedule's
# observe job); a doctor only. `tracker-read`: a read-only snapshot of the
# company's tracker, through the broker too (agentlib/trackerread.py).
# `goals-read`: the business's goals.md as `_goals.json` (agentlib/goals.py),
# and two weeks of earlier digests instead of eight days.
# `admin-read`: the business's own admin numbers, aggregates only, through
# the account broker (docs/admin.md).
# `media-read`: each repository's media manifest and lock, recomputed from
# its git tree as `_media.json` (agentlib/media.py).
# `meeting-read`: one call's record (notes and transcript) from the business's
# own tracker, through the account broker, read only (docs/meetings.md).
# `calendar-read`: the business's Google calendar, the coming days; `drive-read`:
# the documents `drive:` names, from its Google Drive (docs/google.md). Both
# through the account broker, never beside the web.
# `admin-create`: acts the business listed, made through its own product
# under its founders' budget (docs/tools.md); with `admin-read` and
# `may_create`. The model only asks; the tick sends, the broker decides.
# `traces-read`: the business's own model usage from the lab's trace store,
# counts only, through the account broker, as `_costs.json` (agentlib/costs.py).
TOOLS = ("web", "github-read", "lab-read", "tracker-read", "goals-read", "admin-read", "media-read", "meeting-read", "calendar-read", "drive-read",
         "admin-create", "traces-read")
# The tools that put a snapshot beside the run (every tool but `web`): a
# frontier run of a job with any of them gets the file tools to open it
# (scripts/schedule.py `file_tools`). Derived, so a source added to TOOLS is
# never left without them (2026-12-02: admin-read jobs had their `_admin.json`
# written and no tool to read it).
SNAPSHOT_TOOLS = tuple(tool for tool in TOOLS if tool != "web")
# The system's own labels a job may put on every item it files to the
# tracker (`labels`); the same shapes the broker makes when missing.
_SYSTEM_LABEL = re.compile(r"roadmap|board:(todo|research)|meeting:[0-9]{4}-[0-9]{2}-[0-9]{2}")
# `media-read`: the repositories' media manifests, assessed at their default
# branch (agentlib/media.py), beside the GitHub snapshot; needs `github-read`.
# A doctor's checks (agentlib/doctor.py CHECKS, by name). The opt-in ones
# run only in a doctor that lists them in `checks`; every other check runs in
# a doctor that lists none.
DOCTOR_CHECKS = ("lanes", "stuck", "flakes", "stranded", "stranded_runs", "passed_over", "mcp_cache", "act_unknown", "repo_cache", "desk_seat", "pins", "argo", "outages", "core_services", "forge_branches", "lab_read", "tags", "channel", "egress", "forge", "forge_writes", "forge_refused", "forge_unknown", "forge_runners", "control_server", "failed_workloads",
                 "failed_runners", "listeners", "stopped_pods", "prometheus_ingest", "prometheus_backup", "credentials", "workflows", "mirrors", "arch", "media", "spend", "ci_gap", "shell_tools", "silent_schedules", "unpublished", "paid_runners", "paid_runner_budget", "same_family", "lead_lane", "failing_schedules", "sandbox", "copilot", "gemini_budget", "no_checks", "unproven_main", "watchdog", "runner_deaths", "ghost_runs", "idle_fleet", "plan_incremental", "plane_direct", "merge_queue_next", "friction", "skill_blocks", "decision_records", "lane_needs", "review_rules", "gcp", "github_cost", "github_spend", "skill_use", "house_rules", "tick_gaps", "heartbeat_failing", "status_stale", "planner_stopped", "broker_restarts", "infra_holds", "signed_out",
                 "cards_waiting_on_nobody", "cards_sweep", "cards_read", "stalled_pulls", "silent_waits", "ghosts_tool", "loop_guard", "nameless_ghosts", "carried_on", "held_too_long", "work_flowing", "improving", "shipping_stuck", "yield_day", "desk_check", "desk_calls",
                 "schedule_filing", "report_work", "owner_list", "unfiled_tickets", "lead_backlog", "lead_seen", "plan_allowance", "forge_room", "tracker_lanes", "idle_ghost", "plane_webhooks", "lost_runs", "git_mirror", "missing_blockers")
# On its own line too: runner pods no node has room for (2026-12-17).
DOCTOR_CHECKS += ("unplaced_runners",)
# control#2870's check on its own line, so the checks added at the lists' ends do not meet it.
DOCTOR_CHECKS += ("store_answer_size",)
DOCTOR_CHECKS += ("ticket_lists",)
DOCTOR_CHECKS += ("events_aside",)
DOCTOR_CHECKS += ("search_index",)
DOCTOR_CHECKS += ("session_starts",)
DOCTOR_CHECKS += ("ledger_copies",)
DOCTOR_CHECKS += ("create_cap",)
DOCTOR_CHECKS += ("plane_reads",)
DOCTOR_CHECKS += ("forge_claims",)
DOCTOR_CHECKS += ("homes",)
DOCTOR_CHECKS += ("project_ids",)
DOCTOR_CHECKS += ("run_chain",)
DOCTOR_CHECKS += ("tick_switch",)
DOCTOR_CHECKS += ("stopped_cards",)
DOCTOR_CHECKS += ("gpu_render",)
DOCTOR_CHECKS += ("builder_lane",)
DOCTOR_CHECKS += ("untold_tickets",)
DOCTOR_CHECKS += ("gated_waiting",)
DOCTOR_CHECKS += ("release_stalled",)
DOCTOR_CHECKS += ("queued_again",)
DOCTOR_CHECKS += ("owner_answers",)
DOCTOR_CHECKS += ("answers_unmoved",)
DOCTOR_CHECKS += ("early_deaths",)
DOCTOR_CHECKS += ("same_error",)
DOCTOR_CHECKS += ("orders_unheard",)
DOCTOR_CHECKS += ("clock_ahead",)
DOCTOR_CHECKS += ("tick_duration",)
DOCTOR_CHECKS += ("updates_refused",)
DOCTOR_CHECKS += ("github_documents",)
DOCTOR_CHECKS += ("lists_cut",)
DOCTOR_CHECKS += ("writers_silent",)
DOCTOR_CHECKS += ("plan_pace",)
OPT_IN_CHECKS = ("media",)
# `retro`: a digest whose numbers come from the engine's own ledgers,
# computed by code (agentlib/retro.py); the model writes only the summary.
# `wrapup`: a call's wrap-up (agentlib/wrapup.py, docs/meetings.md): the
# record read part by part, verified, merged and filed by code.
# `security`: the security ghost (docs/security-ghost.md): open scanners run
# in the lab's scanner lane, code decides where each finding goes, the lab's
# model only triages; its digest is the owners', its items the tracker's.
# `experiments`: scout ideas scored on the replay suite (agentlib/experiments.py,
# ticket 719): code replays the cases through the gateway; no model writes.
# `highlights`: the Progress pieces' highlights (agentlib/highlights.py): the
# lab's model words what moved, code checks every word and citation, and the
# store keeps them; nothing public.
KINDS = ("digest", "doctor", "retro", "wrapup", "corrections", "experiments", "security", "highlights", "unread")
# A security job's scan sets (`scan`; scripts/security_scan.py).
SCANS = ("nightly", "weekly")
DOCTOR_CHECKS += ("desk_service",)   # down here, away from the list's end, where new checks meet
DOCTOR_CHECKS += ("logs_lost",)
DOCTOR_CHECKS += ("routing_evidence",)
DOCTOR_CHECKS += ("merge_queue_workflows", "merge_queue_unread")
DOCTOR_CHECKS += ("account_usage",)
DOCTOR_CHECKS += ("ledger_left_out", "red_default", "work_failures")   # the silent failures of 20-22 Dec
DOCTOR_CHECKS += ("left_on_branch",)   # what a workflow left on a branch for somebody to bring in
DOCTOR_CHECKS += ("red_at_github",)   # what fails at GitHub on its copy of a repository that moved
DOCTOR_CHECKS += ("router_names",)   # the router's names against the lab repository's (control#6066)
DOCTOR_CHECKS += ("node_settings",)   # what each machine runs with against the lab repository (control#7168)
# Which model runs a job (docs/schedules.md, "Which model"): the lab's own,
# through the gateway; the gateway's stronger model (business.yml
# `schedule_local.gateway_model`), falling back to the lab's own when it
# cannot be reached; or Claude through the subscription.
MODELS = ("local", "gateway", "frontier")
# A job's group on the Schedules screen (`category`).
CATEGORIES = ("brief", "doctor", "watcher", "keeper")
# `skip_unchanged`: a run whose inputs are exactly the last written one's, within
# this many hours of it, skips the model (docs/schedules.md, "Free when nothing moved").
QUIET_HOURS = 24
MOST_MINUTES = 240        # a job's own `minutes`, at most
MAX_MAY_FILE = 10
# `may_file: all`: every new thing the job finds, with no count of its own. What bounds it is real: one ticket per
# finding, an open one never filed again, and the tick files as many at once as the broker takes (trackeritems.MAX_PER_TICK).
ALL = 1_000_000
# `admin_reads`: the most admin queries one job names (the broker's own
# limit on a business's list, broker/admin.py MAX_QUERIES), each a query's name.
MAX_ADMIN_READS = 24
_ADMIN_READ = re.compile(r"[a-z][a-z0-9_]{0,47}")
# `may_create`: the most acts one run may ask for, as a person writes it in
# the job's file (docs/tools.md, "More than three acts a run"). The same
# number holds in the file job (actrequests.MAX_PER_RUN), the tick
# (actrequests.MAX_PER_TICK, tickets_tick.MAX_ACT_ITEMS) and the broker
# (acts.MAX_ITEMS, `@1` to `@8`); the founders' budgets cap what they cost.
MAX_MAY_CREATE = 8
# `turns`: a job that takes its subjects in turn (one surface of a product a
# run, say). Which turn a run is, is counted by code from the date: the
# job's run days since TURNS_FROM, so two jobs on the same days with the same
# turns cover the same subject on the same day (docs/schedules.md, "Turns").
TURNS_FROM = date(2026, 1, 5)
MAX_TURNS = 8
_TURN_NAME = re.compile(r"^[a-z0-9][a-z0-9.-]{0,30}$")
_TURN_HEADING = re.compile(r"^## Turn: (\S+)\s*$")
_READ_FILE = re.compile(r"[A-Za-z0-9._-]{1,100}:[A-Za-z0-9._/-]{1,200}(?:#[^\n#]{1,120})?")


class ScheduleError(ValueError):
    pass


# Keyword-only (2 Dec 2026): `parse` built it from about 45 arguments in
# order, so a field added anywhere but the end shifted every one after it
# (agents #613's first run). Now a positional call fails at once, and the
# order of the fields below decides nothing.
@dataclass(frozen=True, kw_only=True)
class Schedule:
    id: str
    name: str
    days: frozenset
    at: time
    when: str
    tools: tuple[str, ...]
    may_file: int
    auto_start: bool
    repos: tuple[str, ...] | None  # None means any non-excluded repository
    prompt: str
    visibility: str = "any"  # which repositories the snapshot covers: any, private, public
    # The role whose ghost wears this schedule's runs (agentlib/ghosts.py),
    # unless ghosts.yml pins one; '' for the default (`ci_doctor`). Display only.
    ghost_role: str = ""
    # `hourly :MM`: due every hour from that minute (docs/shift-doctor.md).
    hourly: bool = False
    # `doctor`: deterministic checks decide; the model writes the opening
    # paragraph only (scripts/agentlib/doctor.py).
    kind: str = "digest"
    lab_repo: str = ""
    # Doctor only: lab namespaces, workloads and Argo CD apps it never
    # reports, as names or globs (case ignored). For what runs in the lab but
    # is not this business's to fix, for example another company's.
    lab_ignore: tuple[str, ...] = ()
    # Doctor only: the repositories the lab merge queue should drive next, in
    # order (the `merge_queue_next` check; docs/merge-queue.md, "The cut-over").
    merge_queue_order: tuple[str, ...] = ()
    required_checks: tuple[str, ...] = ()
    # Every claim line of the digest cites what the run read, or the file job
    # marks it "Unverified:" (agentlib/citations.py).
    citations: bool = False
    # `enabled: false`: kept, never due (a paused job; docs/schedules.md).
    enabled: bool = True
    # Where the tickets go: `github` (issues in a repository) or `tracker`
    # (items in the company's tracker, created by the next tick;
    # agentlib/trackeritems.py).
    file_to: str = "github"
    # `local` or `frontier`; '' for business.yml's `schedule_model` (model_of).
    model: str = ""
    # Public feeds (RSS, Atom, a forum's listings) the model job reads before
    # the model starts (agentlib/feeds.py); only with `web`.
    feeds: tuple[str, ...] = ()
    # Files of repositories in scope the prepare job puts beside the snapshot,
    # `repo:path` or `repo:path#Heading` (one Markdown section). With `web`,
    # only public repositories' files: no private data beside a way out.
    read_files: tuple[str, ...] = ()
    # `doc_files: true`: each repository's snapshot also lists its
    # documentation files (Markdown anywhere but vendored folders) and the
    # files each merged pull request changed, so a docs job can name exact
    # paths (docs/schedules.md, "Scene, models and docs jobs").
    doc_files: bool = False
    # `structure_proposals: true`: on the local path, when the model's
    # proposals block is still missing after its one follow-up, one small
    # call to business.yml's `schedule_local.structure_model` (no tools, no
    # web; input: only the digest and the ticket shape) writes it.
    structure_proposals: bool = False
    # Nothing this job writes may reach a public repository: its tickets go
    # to the tracker or to private repositories only, checked again by the
    # file job (for a job whose subject a public repository must not name).
    no_public: bool = False
    # `ticket`: a tracker job's items in the shared ticket shape
    # (agentlib/ticketshape.py: why, acceptance, kind, size, evidence, goal).
    shape: str = ""
    # `writer: lab`: the `content` tickets this job files itself start on
    # the lab's model with no person's `model:lab` label, for a public
    # repository or one in business.yml `public_guard.sites`, exact paths
    # only (decision 20261202-232216; planner `schedule_lab_writer`). ''
    # for none: the writer is chosen as for any ticket.
    writer: str = ""
    # A section of another file the prompt restates (a job that reads the
    # web cannot read a private file, so it carries a copy), and that
    # section's fingerprint when the copy was made: the shift doctor files a
    # ticket when the section changes (agentlib/doctor.py check_mirrors).
    mirrors: str = ""
    mirrors_sha256: str = ""
    # System labels on every item it files to the tracker (`roadmap`).
    labels: tuple[str, ...] = ()
    # `window_days`: what happened in the last N days, listed by code from
    # the snapshot (agentlib/week.py), not by the model. 0: no window.
    window_days: int = 0
    # `may_propose`: proposals this job may suggest to the business's admin
    # system (docs/admin.md, "Proposing"); 0: none. Only with `admin-read`.
    may_propose: int = 0
    # `projects`: each run covers only the projects of projects.yml whose
    # rota day it is (agentlib/projects.py), with their health computed by
    # code (agentlib/projecthealth.py) beside the snapshot.
    rota: str = ""
    # `goals: keep`: the goal keeper (agentlib/goalkeeper.py): code counts
    # each objective's check by its `goal_checks` measure ((id, Check), ...),
    # weighs the gap against the work in flight and decides what is filed.
    goals: str = ""
    goal_checks: tuple = dataclasses.field(default=(), hash=False)
    # `standards: watch`: the standards watch (agentlib/standards.py): code
    # picks the watch list's items due today, reads their feeds and pins, and
    # files what is already known; the lab's model reads the sources, one
    # call to the structure model works out the impact.
    standards: str = ""
    # `monthly D HH:MM`: the day of the month it runs on; 0 for every day of `days`.
    month_day: int = 0
    # Doctor only: the checks it runs; () for every check but the opt-in ones.
    checks: tuple[str, ...] = ()
    # `turns`: (name, files) pairs in the file's order; each run covers one,
    # chosen by code from the date (turn_of), and reads that turn's files
    # beside `read_files`. () for a job that covers everything every run.
    turns: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # `carry_forward`: the id of the business's call wrap-up (kind: wrapup).
    # The digest opens with last call's items and where each stands, by code
    # (agentlib/carryforward.py, docs/meetings.md "Carried into the next brief").
    carry_forward: str = ""
    # `follow_through_days`: how many days after the call an item with no
    # movement is listed as such (with `carry_forward`). Default 3.
    follow_through_days: int = 3
    # `digests_from`: schedule ids whose digest of today the prepare job puts
    # beside the snapshot whole, as `_digest--<id>.md` (not inside the list
    # of earlier digests, which is cut to fit).
    digests_from: tuple[str, ...] = ()
    # `renders`: our own renders, `repo:<asset id glob>` of that repository's
    # media.toml, fetched as pictures (docs/schedules.md, "Renders"): one
    # list for every run, or per turn ((name, entries), ...).
    renders: tuple[str, ...] = ()
    turn_renders: tuple[tuple[str, tuple[str, ...]], ...] = ()
    # `drive`: Google Drive files (ids or links) a `drive-read` job reads.
    drive: tuple[str, ...] = ()
    # `may_create`: acts this job may ask for a run (docs/tools.md); 0:
    # none. Only with `admin-create`.
    may_create: int = 0
    # Several run slots a day (`daily 06:35,10:35`): every time, in order;
    # () for one time a day (`at`), an hourly or a monthly job.
    times: tuple = ()
    # `skip_unchanged: true`: a run whose inputs are what the last written
    # run's were skips the model, files no digest, and says "checked, nothing
    # new" (agentlib/quiet.py); at least one written run every `quiet_hours`.
    skip_unchanged: bool = False
    quiet_hours: int = QUIET_HOURS
    # The model job's own limit in minutes, where it needs longer than business.yml's `schedule_timeout_minutes`; 0: that one.
    minutes: int = 0
    # For people (the Schedules screen, docs/sessions.md): one line on what
    # the job is for, its group on the screen, and the template it was made
    # from. Display only; nothing decides by them.
    purpose: str = ""
    category: str = ""
    template: str = ""
    # `google`: only these of the business's Google accounts (docs/google.md,
    # "Several accounts"); () for every one it connected for its agents.
    google: tuple[str, ...] = ()
    # `admin_reads`: the business's admin queries this job reads, by name
    # (docs/admin.md, "Which reads a job gets"); the broker reads those and
    # no other. () for a job that names none: it gets only the queries the
    # lab's configuration marks `any_job`.
    admin_reads: tuple[str, ...] = ()
    # `audience: owners`: the job's digest and card are for the company's
    # owners alone (docs/schedules.md, "Owners only"). Its issue holds a
    # stub; its text goes to the session store, which shows the job, its
    # session and its digests to owners only. `members` (the default):
    # everyone in the company, as before.
    audience: str = "members"
    # `on`: what else starts the job (agentlib/schedevents.py `parse`):
    # {kind: spec}, {} for none; and its caps on event starts.
    on: dict = dataclasses.field(default_factory=dict, hash=False)
    max_per_hour: int = 2
    max_per_day: int = 12
    # `keep_days`: the digest's text is kept this many days in the session
    # store, then removed (docs/schedules.md, "Kept only so long"); its issue
    # holds a stub. 0: kept, in its issue, as before.
    keep_days: int = 0
    # `control_digests`: whose earlier digests `_control.json` holds, as
    # schedule ids (`own` in the file is this job's own id); () for every
    # job's, as before (docs/schedules.md). A job that compares only with
    # its own last runs need not page a week of every other job's.
    control_digests: tuple[str, ...] = ()
    # `page: true`: the job keeps one page of the company's, named by the
    # job's id, its widgets from `pages/<id>.json`; each run writes its next
    # version with the model's note (agentlib/pagefile.py, docs/pages.md).
    page: bool = False
    # `lab_only: true` (with `model: local`): every model call of the run is
    # the lab's own; an input too long for it fails the run with a line
    # saying so, never the gateway's model (docs/schedules.md, "Lab only").
    lab_only: bool = False
    # `small_model` (with `model: local`): the lab's small model answers first,
    # the lab's own model after it, the gateway's last (localmodel.cascade,
    # docs/schedules.md, "Small model first"); '' for the lab's model alone.
    small_model: str = ""
    # `page_audience: owners`: the job's page is for the company's owners
    # alone, so its owners-only reads (admin.money_counts) read on it. Only
    # for a job that is owners-only itself (`audience: owners`); the store
    # checks the same against the job's own session (docs/pages.md).
    page_audience: str = "members"
    # `post: no_call`: on a day with no call on the business's calendar, the
    # run posts its answer's "For the channel" section into the company's
    # General channel with its page attached; on a call day, nothing
    # (scripts/schedule.py `post_when_no_call`).
    post: str = ""
    # `tracker_asks: true` (with `page` and `tracker-read`): the tracker snapshot
    # also asks the broker for the owner's requests, done ones too, for the
    # page's parts built by code (agentlib/asks.py, docs/pages.md).
    tracker_asks: bool = False
    # `follow_up_own: true` (with `tracker-read` and `file_to: tracker`): the
    # snapshot also holds this job's own earlier tickets, of any state; done
    # ones are judged, ones open too long go to the lead, declined ideas are
    # never proposed again (agentlib/ownfollow.py; GS-301).
    follow_up_own: bool = False
    # `judge`: a `repo:path#Heading` (also in `read_files`) whose Markdown
    # table lists screens with their audit verdict and pictures; the model
    # job asks the design judge once per row and records both verdicts
    # (agentlib/judgetable.py, docs/schedules.md, "The design judge's table").
    judge: str = ""
    # `renders_max`: how many pictures the prepare job fetches for this job
    # (0: visionjudge.MAX_RENDERS; a `judge` job always JUDGE_MAX_RENDERS).
    renders_max: int = 0
    # `renders_focus`: one more thing the vision model is asked to say about
    # each picture, besides what is on it and the standing rules it breaks.
    renders_focus: str = ""
    # `renders_rotate`: more renders match than a run fetches, so each run
    # (each round of its turn, for a job with `turns`) takes the next ones,
    # decided by the date and the slot alone (render_round).
    renders_rotate: bool = False
    # `option_sets`: this repository's folder of design option sets; the
    # prepare job hands the oldest set not yet picked to the run, its pictures
    # as renders (docs/schedules.md, "The design pick").
    option_sets: str = ""
    # `kind: security`: which scan set runs, `nightly` (repositories with
    # their history, images, charts, GitHub's settings) or `weekly` (our own
    # endpoints); '' for every other kind.
    scan: str = ""
    # `read_code: true` (a nightly security job): the gateway's frontier model
    # reads the code around each new finding of a code scanner, one question a
    # rule; a clear false alarm is not filed, and its ticket closes
    # (agentlib/seccode.py, docs/security-ghost.md "Read in the code").
    read_code: bool = False
    # `closes_a_day` (`kind: unread`): how many tickets its readings may close in one day, the rest on the next; 0 is no number of its own.
    closes_a_day: int = 0
    # `reports_into`: the line of work the job reports into, as the session
    # store keys a line target (sessions/sessions.py `check_target`): a
    # module's key, `project:<name>` or `repo:<name>`; '' for none. Parsed
    # here only; posting into the line is a later part of ticket 5769.
    reports_into: str = ""

    def allows_repo(self, name: str) -> bool:
        return self.repos is None or name in self.repos


def minutes_of(cfg, schedule) -> int:
    """How long this job's model step may take: the job's own `minutes`, never less than every job has."""
    return max(cfg.limit("schedule_timeout_minutes"), getattr(schedule, "minutes", 0) or 0)


def _parse_days(spec: str) -> frozenset:
    spec = spec.lower()
    if spec in _GROUPS:
        return _GROUPS[spec]
    days = set()
    for part in spec.split(","):
        if part not in _DAYS:
            raise ScheduleError(f"unknown day {part!r} (use daily, weekdays, weekends or mon..sun)")
        days.add(_DAYS.index(part))
    return frozenset(days)


def parse(schedule_id: str, text: str) -> Schedule:
    if not ID_RE.match(schedule_id):
        raise ScheduleError(f"schedule id {schedule_id!r}: use lowercase letters, digits and dashes")
    try:
        meta, body = miniyaml.split_front_matter(text)
    except miniyaml.YamlError as error:
        raise ScheduleError(f"{schedule_id}: {error}") from error

    known = ("name", "when", "tools", "may_file", "auto_start", "repos", "visibility", "ghost_role", "kind", "lab_repo", "lab_ignore", "merge_queue_order", "required_checks", "citations",
             "enabled", "file_to", "model", "feeds", "read_files", "doc_files", "structure_proposals", "no_public", "shape", "writer", "mirrors", "mirrors_sha256", "labels", "window_days", "may_propose", "may_create", "rota", "goals", "goal_checks", "carry_forward", "follow_through_days",
             "checks", "turns", "digests_from", "renders", "drive", "google", "skip_unchanged", "quiet_hours", "minutes", "purpose", "category", "template", "admin_reads", "audience", "on", "max_per_hour",
             "max_per_day", "keep_days", "control_digests", "page", "lab_only", "page_audience", "judge", "tracker_asks", "follow_up_own", "post",
             "renders_max", "renders_focus", "renders_rotate", "option_sets", "scan", "read_code", "standards", "small_model", "reports_into", "closes_a_day")
    extra = sorted(set(meta) - set(known))
    if extra:
        raise ScheduleError(f"{schedule_id}: unknown key(s): {', '.join(extra)}")
    for key in ("name", "when", "tools"):
        if key not in meta:
            raise ScheduleError(f"{schedule_id}: missing `{key}`")

    name = meta["name"]
    if not isinstance(name, str) or not re.match(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,60}$", name):
        raise ScheduleError(f"{schedule_id}: `name` has an unexpected shape")

    when = meta["when"]
    hourly = _HOURLY.match(when) if isinstance(when, str) else None
    match = _WHEN.match(when) if isinstance(when, str) else None
    monthly = _MONTHLY.match(when) if isinstance(when, str) else None
    month_day, times_ = 0, ()
    if monthly:
        days, at, month_day = _GROUPS["daily"], time(int(monthly.group(2)), int(monthly.group(3))), int(monthly.group(1))
    elif hourly:
        days, at = _GROUPS["daily"], time(0, int(hourly.group(1)))
    elif match:
        days = _parse_days(match.group(1))
        slots = [time(int(t[:2]), int(t[3:])) for t in match.group(2).split(",")]
        if len(slots) > MAX_TIMES:
            raise ScheduleError(f"{schedule_id}: `when` names at most {MAX_TIMES} times a day")
        stamps = [t.hour * 60 + t.minute for t in slots]
        if any(b - a < MIN_SLOT_GAP.total_seconds() / 60 for a, b in zip(stamps, stamps[1:])):
            raise ScheduleError(f"{schedule_id}: `when`'s times go in order, at least an hour apart")
        at = slots[0]
        times_ = tuple(slots) if len(slots) > 1 else ()
    else:
        raise ScheduleError(f"{schedule_id}: `when` must look like `weekdays 07:00` (or `monthly 1 09:00`, or `hourly :20`)")

    tools = meta["tools"]
    if isinstance(tools, str):
        tools = [tools]
    # The highlights job reads nothing but the store, through its grant: no tools.
    if not isinstance(tools, list) or (not tools and meta.get("kind") != "highlights") or any(t not in TOOLS for t in tools) or len(set(tools)) != len(tools):
        raise ScheduleError(f"{schedule_id}: `tools` must be a list drawn from {', '.join(TOOLS)}")

    may_file = ALL if meta.get("may_file") == "all" else meta.get("may_file", 0)
    if may_file == ALL:
        if meta.get("auto_start") or meta.get("file_to", "github") != "tracker" and meta.get("kind") != "doctor":
            raise ScheduleError(f"{schedule_id}: `may_file: all` is for a job that files to the tracker, or a doctor, and never with `auto_start`")
    elif isinstance(may_file, bool) or not isinstance(may_file, int) or not 0 <= may_file <= MAX_MAY_FILE:
        raise ScheduleError(f"{schedule_id}: `may_file` must be 0 to {MAX_MAY_FILE}, or `all`")

    # Starting an agent on a ticket nobody read is opt-in, always: the default
    # is false, which is what keeps web-derived tickets waiting for a person.
    auto_start = meta.get("auto_start", False)
    if not isinstance(auto_start, bool):
        raise ScheduleError(f"{schedule_id}: `auto_start` must be true or false")
    if auto_start and may_file == 0:
        raise ScheduleError(f"{schedule_id}: `auto_start` needs `may_file` above 0")
    if auto_start and tuple(tools) != ("github-read",):
        # Tickets that start agents by themselves may only come from a run
        # that read nothing an outsider could have written. The snapshot can
        # be held to that; the web cannot.
        raise ScheduleError(f"{schedule_id}: `auto_start: true` is only allowed with `tools: [github-read]` (no web)")

    if {"calendar-read", "drive-read"} & set(tools) and "web" in tools:
        # The business's calendar and documents never sit beside a way out.
        raise ScheduleError(f"{schedule_id}: `calendar-read` and `drive-read` never come with `web`")
    drive = meta.get("drive", [])
    if (not isinstance(drive, list) or len(drive) > 10
            or not all(isinstance(d, str) and re.fullmatch(r"[A-Za-z0-9_-]{10,200}|https://(?:docs|drive)\.google\.com/[!-~]{1,300}", d) for d in drive)):
        raise ScheduleError(f"{schedule_id}: `drive` is a list of at most 10 Google Drive file ids or links")
    if bool(drive) != ("drive-read" in tools):
        raise ScheduleError(f"{schedule_id}: `drive-read` and `drive` come together")
    # `google`: only these of the business's Google accounts (docs/google.md,
    # "Several accounts"). Without it, every account the business connected
    # for its agents; a narrowing, never a way to more.
    google = meta.get("google", [])
    if (not isinstance(google, list) or len(google) > 8
            or not all(isinstance(a, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,30}", a) for a in google) or len(set(google)) != len(google)):
        raise ScheduleError(f"{schedule_id}: `google` is a list of at most 8 of the business's Google accounts (`default`, or a connection's name)")
    if google and not {"calendar-read", "drive-read", "meeting-read"} & set(tools):
        raise ScheduleError(f"{schedule_id}: `google` comes with `calendar-read`, `drive-read` or `meeting-read`")

    if "media-read" in tools and "github-read" not in tools:
        # The manifests are read with the snapshot's read token, into the snapshot.
        raise ScheduleError(f"{schedule_id}: `media-read` comes with `github-read`")

    if "tracker-read" in tools:
        # The tracker's items are the company's own words, and a person
        # wrote them: never beside a way out (the web), never the evidence
        # for a ticket that starts an agent with nobody reading it.
        if auto_start:
            raise ScheduleError(f"{schedule_id}: `tracker-read` is never allowed with `auto_start`")
        if "web" in tools:
            raise ScheduleError(f"{schedule_id}: `tracker-read` is never allowed with `web`")

    visibility = meta.get("visibility", "any")
    if visibility not in ("any", "private", "public"):
        raise ScheduleError(f"{schedule_id}: `visibility` must be any, private or public")
    if "traces-read" in tools and ("web" in tools or visibility == "public"):
        # What the company's runs spent is its own: never beside a way out, never in public.
        raise ScheduleError(f"{schedule_id}: `traces-read` is never allowed with `web` or `visibility: public`")

    repos = meta.get("repos", "any")
    if repos == "any":
        repos = None
    elif repos == "projects":
        # projects.yml's active and maintained projects (docs/projects.md):
        # one list for every job, so a retired repository leaves them all.
        from . import projects as projects_mod
        try:
            registry = projects_mod.load()
        except projects_mod.ProjectsError as error:
            raise ScheduleError(f"{schedule_id}: `repos: projects`, but projects.yml does not load: {error}") from None
        if registry is None or not registry.kept():
            raise ScheduleError(f"{schedule_id}: `repos: projects` needs a projects.yml with active or maintained projects")
        repos = tuple(project.name for project in registry.kept())
    else:
        if isinstance(repos, str):
            repos = [repos]
        if not isinstance(repos, list) or not repos or any(not isinstance(r, str) or not NAME_RE.match(r) for r in repos):
            raise ScheduleError(f"{schedule_id}: `repos` must be `any` or a list of repository names")
        repos = tuple(repos)

    ghost_role = meta.get("ghost_role", "")
    if ghost_role != "" and (not isinstance(ghost_role, str) or not re.match(r"^[a-z][a-z_]{0,39}$", ghost_role) or ghost_role == "lead"):
        raise ScheduleError(f"{schedule_id}: `ghost_role` must be a role, like `ci_doctor`")

    kind = meta.get("kind", "digest")
    if kind not in KINDS:
        raise ScheduleError(f"{schedule_id}: `kind` must be digest, doctor, retro, wrapup or security")
    lab_repo = meta.get("lab_repo", "")
    if lab_repo != "" and (not isinstance(lab_repo, str) or not NAME_RE.match(lab_repo)):
        raise ScheduleError(f"{schedule_id}: `lab_repo` must be a repository name")
    lab_ignore = meta.get("lab_ignore", [])
    if isinstance(lab_ignore, str):
        lab_ignore = [lab_ignore]
    if not isinstance(lab_ignore, list) or any(not isinstance(p, str) or not _GLOB_RE.match(p) for p in lab_ignore):
        raise ScheduleError(f"{schedule_id}: `lab_ignore` must be a list of names or globs")
    merge_queue_order = meta.get("merge_queue_order", [])
    if not isinstance(merge_queue_order, list) or any(not isinstance(r, str) or not NAME_RE.match(r) for r in merge_queue_order) \
            or len(set(merge_queue_order)) != len(merge_queue_order):
        raise ScheduleError(f"{schedule_id}: `merge_queue_order` must be a list of repository names, each once")
    # `<repository>: <check name>`: what must have succeeded on a commit of its default branch (`unproven_main`).
    required_checks = meta.get("required_checks", [])
    if not isinstance(required_checks, list) or any(not isinstance(r, str) or not NAME_RE.match(r.partition(":")[0].strip()) or not r.partition(":")[2].strip()
                                                    for r in required_checks):
        raise ScheduleError(f"{schedule_id}: `required_checks` must be a list of \"<repository>: <check name>\"")
    if required_checks and kind != "doctor":
        raise ScheduleError(f"{schedule_id}: `required_checks` is for `kind: doctor` only")
    if kind == "doctor":
        # A doctor's tickets come from its checks, never from the model, and
        # the checks decide which of them start a ghost.
        if "github-read" not in tools or "web" in tools:
            raise ScheduleError(f"{schedule_id}: a doctor reads `github-read` (and `lab-read`), never the web")
        if auto_start:
            raise ScheduleError(f"{schedule_id}: a doctor's checks decide which tickets start a ghost: leave out `auto_start`")
        if "tracker-read" in tools:
            raise ScheduleError(f"{schedule_id}: a doctor reads `github-read` and `lab-read`, not `tracker-read`")
    else:
        if "lab-read" in tools or lab_repo or lab_ignore or merge_queue_order or hourly:
            raise ScheduleError(f"{schedule_id}: `lab-read`, `lab_repo`, `lab_ignore`, `merge_queue_order` and `hourly` are for `kind: doctor` only")

    checks = meta.get("checks", [])
    if isinstance(checks, str):
        checks = [checks]
    if not isinstance(checks, list) or any(c not in DOCTOR_CHECKS for c in checks) or len(set(checks)) != len(checks):
        raise ScheduleError(f"{schedule_id}: `checks` must be a list drawn from {', '.join(DOCTOR_CHECKS)}")
    if checks and kind != "doctor":
        raise ScheduleError(f"{schedule_id}: `checks` is for `kind: doctor` only")
    if "media" in checks and "media-read" not in tools:
        raise ScheduleError(f"{schedule_id}: the `media` check reads the manifests: add `media-read` to `tools`")

    citations = meta.get("citations", False)
    if not isinstance(citations, bool):
        raise ScheduleError(f"{schedule_id}: `citations` must be true or false")
    model = meta.get("model", "")
    if model != "" and model not in MODELS:
        raise ScheduleError(f"{schedule_id}: `model` must be local, gateway or frontier")
    skip_unchanged = meta.get("skip_unchanged", False)
    if not isinstance(skip_unchanged, bool):
        raise ScheduleError(f"{schedule_id}: `skip_unchanged` must be true or false")
    quiet_hours = meta.get("quiet_hours", QUIET_HOURS)
    if isinstance(quiet_hours, bool) or not isinstance(quiet_hours, int) or not 1 <= quiet_hours <= 168:
        raise ScheduleError(f"{schedule_id}: `quiet_hours` must be 1 to 168")
    if "quiet_hours" in meta and not skip_unchanged:
        raise ScheduleError(f"{schedule_id}: `quiet_hours` goes with `skip_unchanged: true`")
    minutes = meta.get("minutes", 0)
    if "minutes" in meta and (isinstance(minutes, bool) or not isinstance(minutes, int) or not 30 <= minutes <= MOST_MINUTES):
        raise ScheduleError(f"{schedule_id}: `minutes` must be 30 to {MOST_MINUTES}")
    if kind == "wrapup" and ("meeting-read" not in tools or "web" in tools or auto_start or meta.get("shape")):
        # It reads one call's record (and may read the tracker to see what is
        # already ticketed); nothing it files starts by itself, and its items
        # are its own layout, not the shared shape's start path.
        raise ScheduleError(f"{schedule_id}: a wrap-up reads `meeting-read` (not the web), with no `auto_start` and no `shape`")
    if kind in ("retro", "corrections") and ("github-read" not in tools or "web" in tools or auto_start or visibility == "public"):
        # Its numbers come from this repository's ledgers and the agents'
        # pull requests: the snapshot, never the web, and nothing starts by itself.
        raise ScheduleError(f"{schedule_id}: a retro reads `github-read` (not the web), with no `auto_start`, and not public-only")
    if kind == "experiments" and ("web" in tools or auto_start or may_file or meta.get("model") not in ("gateway", "local")):
        # Its prepare step reads the experiment tickets and the replay cases
        # itself; it asks the gate through the gateway (the gateway's key) and
        # files nothing: its ledger lines and comments are its output.
        raise ScheduleError(f"{schedule_id}: the experiments job never reads the web, runs on `model: gateway` or `local`, "
                            "and files nothing (`may_file: 0`, no `auto_start`)")
    if kind == "unread" and (list(tools) != ["github-read"] or auto_start or may_file or meta.get("model") != "gateway" or visibility != "any"):
        # It closes tickets or hands them to the lead, by code (agentlib/ticketread.py), and files none.
        raise ScheduleError(f"{schedule_id}: `kind: unread` has `tools: [github-read]` and `model: gateway`, and files and starts nothing")
    closes_a_day = meta.get("closes_a_day", 0)
    if isinstance(closes_a_day, bool) or not isinstance(closes_a_day, int) or not 0 <= closes_a_day <= 500 or closes_a_day and kind != "unread":
        raise ScheduleError(f"{schedule_id}: `closes_a_day` is a number up to 500, for `kind: unread` alone")
    if kind == "highlights" and (tools or auto_start or may_file or meta.get("model") not in ("gateway", "local") or visibility != "any"
                                 or meta.get("page") or meta.get("post")):
        # It reads the pieces that moved from the store through its grant,
        # words them on the lab's model and writes them back there: no tools,
        # nothing filed, no page, no post, nothing public.
        raise ScheduleError(f"{schedule_id}: the highlights job has no `tools`, runs on `model: local` or `gateway`, files nothing "
                            "(`may_file: 0`, no `auto_start`), and keeps no page or post")
    if citations and (kind not in ("digest", "retro") or not ("github-read" in tools or "web" in tools)):
        # What a citation names must be something the file job can check it
        # against: the snapshot, or the pages and feeds the run itself
        # fetched (the lab's and the gateway's web tools are answered by this
        # engine; Claude's WebFetch calls are read from its output).
        raise ScheduleError(f"{schedule_id}: `citations` is for a digest that reads `github-read` or the web")
    file_to = meta.get("file_to", "github")
    if file_to not in ("github", "tracker"):
        raise ScheduleError(f"{schedule_id}: `file_to` must be github or tracker")
    if file_to == "tracker":
        # A tracker item is for people: nothing it says starts a ghost. A
        # doctor files its checks' findings there as a digest files its items
        #: at most `may_file`, keyed by finding so an open one is
        # never filed twice; a doctor never has `auto_start` (above).
        if may_file == 0:
            raise ScheduleError(f"{schedule_id}: `file_to: tracker` needs `may_file` above 0")
        if auto_start:
            raise ScheduleError(f"{schedule_id}: `file_to: tracker` files items for people: leave out `auto_start`")
        if kind not in ("digest", "doctor", "retro", "wrapup", "corrections", "security"):
            raise ScheduleError(f"{schedule_id}: `file_to: tracker` is for a digest, a doctor, a retro, a wrap-up, the corrections or a security job")

    feeds = meta.get("feeds", [])
    if (not isinstance(feeds, list) or len(feeds) > 10
            or not all(isinstance(f, str) and (re.fullmatch(r"https://[A-Za-z0-9.-]{1,200}(?:/[!-~]{0,400})?", f)
                                               or re.fullmatch(r"github-topics:[a-z0-9][a-z0-9-]{0,49}(?:,[a-z0-9][a-z0-9-]{0,49}){0,5}", f)
                                               or re.fullmatch(r"search:[!-~][ -~]{0,199}", f)) for f in feeds)):
        raise ScheduleError(f"{schedule_id}: `feeds` is a list of at most 10 sources: https addresses, `github-topics:<topic>,...` or `search:<query>`")
    if feeds and "web" not in tools:
        raise ScheduleError(f"{schedule_id}: `feeds` are read from the web: list `web` in `tools`")
    doc_files = meta.get("doc_files", False)
    if not isinstance(doc_files, bool):
        raise ScheduleError(f"{schedule_id}: `doc_files` must be true or false")
    structure_proposals = meta.get("structure_proposals", False)
    if not isinstance(structure_proposals, bool):
        raise ScheduleError(f"{schedule_id}: `structure_proposals` must be true or false")
    read_files = meta.get("read_files", [])
    if (not isinstance(read_files, list) or len(read_files) > 5
            or not all(_file_entry(f) for f in read_files)):
        raise ScheduleError(f"{schedule_id}: `read_files` is a list of at most 5 `repo:path` or `repo:path#Heading`")
    turns = _turns(schedule_id, meta.get("turns"), body)
    no_public = meta.get("no_public", False)
    if not isinstance(no_public, bool):
        raise ScheduleError(f"{schedule_id}: `no_public` must be true or false")
    if no_public and not (file_to == "tracker" or visibility == "private"):
        raise ScheduleError(f"{schedule_id}: `no_public` needs `file_to: tracker` or `visibility: private`")
    shape = meta.get("shape", "")
    if shape not in ("", "ticket"):
        raise ScheduleError(f"{schedule_id}: `shape` is `ticket` or left out")
    if shape and file_to != "tracker":
        raise ScheduleError(f"{schedule_id}: `shape: ticket` is for `file_to: tracker`")
    writer = meta.get("writer", "")
    if writer not in ("", "lab"):
        raise ScheduleError(f"{schedule_id}: `writer` is `lab` or left out")
    if writer and (shape != "ticket" or no_public or model != "local"):
        raise ScheduleError(f"{schedule_id}: `writer: lab` needs `shape: ticket` and `model: local`, and never `no_public`")
    mirrors, mirrors_sha256 = meta.get("mirrors", ""), meta.get("mirrors_sha256", "")
    if bool(mirrors) != bool(mirrors_sha256):
        raise ScheduleError(f"{schedule_id}: `mirrors` and `mirrors_sha256` go together")
    if mirrors and (not isinstance(mirrors, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}:[A-Za-z0-9._/-]{1,200}#[^\n#]{1,120}", mirrors)
                    or not isinstance(mirrors_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", mirrors_sha256)):
        raise ScheduleError(f"{schedule_id}: `mirrors` is `repo:path#Heading` and `mirrors_sha256` 64 hex characters")
    labels = meta.get("labels", [])
    if (not isinstance(labels, list) or len(labels) > 3 or len(set(map(str, labels))) != len(labels)
            or not all(isinstance(label, str) and _SYSTEM_LABEL.fullmatch(label) for label in labels)):
        raise ScheduleError(f"{schedule_id}: `labels` is a list of at most 3 of the system's labels (roadmap, board:todo, board:research)")
    if labels and file_to != "tracker":
        raise ScheduleError(f"{schedule_id}: `labels` is for `file_to: tracker`")

    window_days = meta.get("window_days", 0)
    if isinstance(window_days, bool) or not isinstance(window_days, int) or not 0 <= window_days <= 14:
        raise ScheduleError(f"{schedule_id}: `window_days` is a whole number from 1 to 14")
    if window_days and (kind not in ("digest", "retro") or "github-read" not in tools):
        raise ScheduleError(f"{schedule_id}: `window_days` is for a digest that reads `github-read`")
    rota = meta.get("rota", "")
    if rota not in ("", "projects"):
        raise ScheduleError(f"{schedule_id}: `rota` is `projects` or left out")
    if rota and (kind != "digest" or "github-read" not in tools or not citations or "web" in tools):
        # The health it reports is computed from the snapshot, and every line
        # of it must be checkable against what the run read.
        raise ScheduleError(f"{schedule_id}: `rota: projects` is for a digest that reads `github-read` (not the web) with `citations: true`")
    if rota and repos is not None:
        raise ScheduleError(f"{schedule_id}: `rota: projects` picks its repositories from projects.yml: leave out `repos`")
    goals, goal_checks = _goal_keeper(schedule_id, meta, kind, tools, citations, file_to, shape, may_file, rota)
    standards = _standards(schedule_id, meta, kind, tools, citations, file_to, shape, may_file)
    digests_from = meta.get("digests_from", [])
    if (not isinstance(digests_from, list) or len(digests_from) > 3 or len(set(map(str, digests_from))) != len(digests_from)
            or not all(isinstance(d, str) and ID_RE.match(d) and d != schedule_id for d in digests_from)):
        raise ScheduleError(f"{schedule_id}: `digests_from` is a list of at most 3 other schedule ids")
    if digests_from and "github-read" not in tools:
        raise ScheduleError(f"{schedule_id}: `digests_from` reads this repository's digests: list `github-read` in `tools`")
    control_digests = meta.get("control_digests", [])
    if (not isinstance(control_digests, list) or not 1 <= len(control_digests) <= MAX_CONTROL_DIGESTS
            or not all(isinstance(d, str) and (d == "own" or ID_RE.match(d)) for d in control_digests)) and "control_digests" in meta:
        raise ScheduleError(f"{schedule_id}: `control_digests` is a list of 1 to {MAX_CONTROL_DIGESTS} schedule ids (`own` for this job's own)")
    control_digests = tuple(dict.fromkeys(schedule_id if d == "own" else d for d in control_digests))
    page = meta.get("page", False)
    if not isinstance(page, bool):
        raise ScheduleError(f"{schedule_id}: `page` is true or false")
    lab_only = meta.get("lab_only", False)
    if not isinstance(lab_only, bool):
        raise ScheduleError(f"{schedule_id}: `lab_only` is true or false")
    if lab_only and meta.get("model") != "local":
        raise ScheduleError(f"{schedule_id}: `lab_only: true` comes with `model: local`")
    if lab_only and any(meta.get(k) for k in ("renders", "judge", "option_sets")):
        # Pictures are described by the vision model through the gateway: never on a lab-only job.
        raise ScheduleError(f"{schedule_id}: a `lab_only` job reads no `renders`, `judge` or `option_sets` (a vision model on the gateway describes them)")
    small_model = meta.get("small_model", "")
    if small_model and (not isinstance(small_model, str) or not re.match(r"^[a-z0-9][a-z0-9._:/-]{0,79}$", small_model) or meta.get("model") != "local"):
        raise ScheduleError(f"{schedule_id}: `small_model` is a lab model's name on the gateway (`qwen3.5-9b`), with `model: local`")
    tracker_asks = meta.get("tracker_asks", False)
    if not isinstance(tracker_asks, bool) or (tracker_asks and (not page or "tracker-read" not in tools)):
        raise ScheduleError(f"{schedule_id}: `tracker_asks` is true or false, and true only with `page: true` and `tracker-read`")
    follow_up_own = meta.get("follow_up_own", False)
    if not isinstance(follow_up_own, bool) or (follow_up_own and ("tracker-read" not in tools or meta.get("file_to") != "tracker")):
        raise ScheduleError(f"{schedule_id}: `follow_up_own` is true or false, and true only with `tracker-read` and `file_to: tracker`")
    post = meta.get("post", "")
    if post not in ("", "no_call"):
        raise ScheduleError(f"{schedule_id}: `post` is no_call")
    page_audience = meta.get("page_audience", "members")
    if page_audience not in ("members", "owners") or ("page_audience" in meta and not page):
        raise ScheduleError(f"{schedule_id}: `page_audience` is members or owners, with `page: true`")
    if page_audience == "owners" and (meta.get("audience", "members") != "owners" or post):
        # An owners' page from a job members can see would show them what it reads; and it is never posted to a channel.
        raise ScheduleError(f"{schedule_id}: `page_audience: owners` is for a job that is owners-only itself (`audience: owners`), "
                            "and never with `post`")
    if post and (not page or "calendar-read" not in tools):
        raise ScheduleError(f"{schedule_id}: `post: no_call` needs `page: true` and `calendar-read` in `tools` (it reads whether there is a call today)")
    renders, turn_renders = _renders(schedule_id, meta.get("renders"), turns)
    judge = meta.get("judge", "")
    if "judge" in meta:
        # The design judge over a table of screens: its pictures are the job's
        # renders, its statements the prompt's `## Acceptance`, its verdicts
        # the record; it proposes nothing and runs where the gateway key is.
        if not isinstance(judge, str) or "#" not in judge or not _file_entry(judge) or judge not in (meta.get("read_files") or []):
            raise ScheduleError(f"{schedule_id}: `judge` is one of its `read_files`, as `repo:path#Heading`")
        if not renders or turn_renders:
            raise ScheduleError(f"{schedule_id}: `judge` needs `renders` as one list (the table's pictures)")
        if meta.get("model") != "local" or meta.get("may_file", 0) or kind != "digest":
            raise ScheduleError(f"{schedule_id}: `judge` is for a digest with `model: local` and `may_file: 0`")
        if markdown_section(body, "Acceptance") is None:
            raise ScheduleError(f"{schedule_id}: `judge` needs an `## Acceptance` section in the prompt: the statements each screen is held to")
    renders_max, renders_focus = meta.get("renders_max", 0), meta.get("renders_focus", "")
    option_sets = meta.get("option_sets", "")
    if "option_sets" in meta:
        # The design judge's pick: its pictures come from the set, never a
        # media manifest; its marker (which set) is read back from the
        # prepare job's archive, which only a citing job's file step opens.
        if not isinstance(option_sets, str) or not re.fullmatch(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*", option_sets) or ".." in option_sets.split("/"):
            raise ScheduleError(f"{schedule_id}: `option_sets` is a folder of this repository, like design/options")
        if renders or turn_renders or judge or "web" in tools or "github-read" not in tools or not citations or kind != "digest":
            raise ScheduleError(f"{schedule_id}: `option_sets` is for a citing digest that reads `github-read`, not the web, with no `renders` or `judge`")
    if "renders_max" in meta:
        # A whole app's screens in one run (the desktop motion audit's 27);
        # the vision model still sees them MAX_RENDERS at a time.
        if not renders and not turn_renders and not option_sets:
            raise ScheduleError(f"{schedule_id}: `renders_max` needs `renders` or `option_sets`")
        if judge:
            raise ScheduleError(f"{schedule_id}: a `judge` job already fetches up to {MAX_RENDERS_MAX} renders; leave out `renders_max`")
        if not isinstance(renders_max, int) or isinstance(renders_max, bool) or not 1 <= renders_max <= MAX_RENDERS_MAX:
            raise ScheduleError(f"{schedule_id}: `renders_max` is a number from 1 to {MAX_RENDERS_MAX}")
    if "renders_focus" in meta:
        if not renders and not turn_renders and not option_sets:
            raise ScheduleError(f"{schedule_id}: `renders_focus` needs `renders` or `option_sets`")
        if not isinstance(renders_focus, str) or not renders_focus.strip() or len(renders_focus) > MAX_RENDERS_FOCUS or "\n" in renders_focus.strip():
            raise ScheduleError(f"{schedule_id}: `renders_focus` is one line of at most {MAX_RENDERS_FOCUS} characters")
        renders_focus = renders_focus.strip()
    renders_rotate = meta.get("renders_rotate", False)
    if "renders_rotate" in meta:
        if not isinstance(renders_rotate, bool):
            raise ScheduleError(f"{schedule_id}: `renders_rotate` is true or false")
        if renders_rotate and (not renders and not turn_renders or judge):
            raise ScheduleError(f"{schedule_id}: `renders_rotate` needs `renders`, and not with `judge` (which fetches every picture its table names)")
    if turns and (kind == "doctor" or rota or hourly):
        # A doctor's checks cover everything every hour; the project rota is
        # its own kind of turn.
        raise ScheduleError(f"{schedule_id}: `turns` is for a digest or a retro, never with `rota` or `hourly`")

    may_propose = meta.get("may_propose", 0)
    if isinstance(may_propose, bool) or not isinstance(may_propose, int) or not 0 <= may_propose <= 3:
        raise ScheduleError(f"{schedule_id}: `may_propose` is 0 to 3")
    if may_propose and "admin-read" not in tools:
        raise ScheduleError(f"{schedule_id}: `may_propose` needs `admin-read`")
    admin_reads = meta.get("admin_reads", [])
    if (not isinstance(admin_reads, list) or len(admin_reads) > MAX_ADMIN_READS or len(set(map(str, admin_reads))) != len(admin_reads)
            or not all(isinstance(r, str) and _ADMIN_READ.fullmatch(r) for r in admin_reads)):
        raise ScheduleError(f"{schedule_id}: `admin_reads` is a list of at most {MAX_ADMIN_READS} distinct admin query names")
    if "admin_reads" in meta and ("admin-read" not in tools or not admin_reads):
        raise ScheduleError(f"{schedule_id}: `admin_reads` names 1 or more of the business's admin queries, with `admin-read` in `tools`")
    may_create = meta.get("may_create", 0)
    if isinstance(may_create, bool) or not isinstance(may_create, int) or not 0 <= may_create <= MAX_MAY_CREATE:
        raise ScheduleError(f"{schedule_id}: `may_create` is 0 to {MAX_MAY_CREATE}")
    if bool(may_create) != ("admin-create" in tools):
        raise ScheduleError(f"{schedule_id}: `admin-create` and `may_create` (1 to {MAX_MAY_CREATE}) go together")
    if "admin-create" in tools and ("admin-read" not in tools or visibility == "public" or kind != "digest"):
        # It reads what it may make and what is left of the budget from
        # `_admin.json`; and what it makes is the business's, never a public digest's.
        raise ScheduleError(f"{schedule_id}: `admin-create` needs `admin-read`, a digest, and never `visibility: public`")

    from . import schedevents

    triggers = {}
    if "on" in meta:
        # A wrap-up may start after a call (`call_ended`), and on nothing else.
        if hourly or not (kind == "digest" or (kind == "wrapup" and isinstance(meta["on"], dict) and set(meta["on"]) == {"call_ended"})):
            raise ScheduleError(f"{schedule_id}: `on` is for a digest that runs at its times of day (a wrap-up: `call_ended` only), "
                                f"never an hourly job or a {kind}")
        try:
            triggers = schedevents.parse(schedule_id, meta["on"], admin_reads if "admin-read" in tools else ())
        except schedevents.EventError as error:
            raise ScheduleError(str(error)) from None
    caps = {}
    for key, default, most in (("max_per_hour", schedevents.DEFAULT_PER_HOUR, schedevents.MAX_PER_HOUR),
                               ("max_per_day", schedevents.DEFAULT_PER_DAY, schedevents.MAX_PER_DAY)):
        value = meta.get(key, default)
        if key in meta and not triggers:
            raise ScheduleError(f"{schedule_id}: `{key}` comes with `on`")
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= most:
            raise ScheduleError(f"{schedule_id}: `{key}` is 1 to {most}")
        caps[key] = value
    audience = meta.get("audience", "members")
    if audience not in ("members", "owners"):
        raise ScheduleError(f"{schedule_id}: `audience` is members or owners")
    scan = meta.get("scan", "")
    if (kind == "security") != bool(scan):
        raise ScheduleError(f"{schedule_id}: `scan` (nightly or weekly) comes with `kind: security`, and `kind: security` needs it")
    if kind == "security":
        if not isinstance(meta.get("read_code", False), bool) or meta.get("read_code") and scan != "nightly":
            raise ScheduleError(f"{schedule_id}: `read_code` is true or false, for the nightly scan (the weekly one reads no code)")
        _security(schedule_id, scan, meta, tools, model=meta.get("model", ""), file_to=file_to, may_file=may_file, audience=audience,
                  no_public=no_public, visibility=visibility)
    if audience == "owners" and kind == "security":
        # The one owners-only job that files (docs/security-ghost.md): its
        # items go to the private tracker by their own request block, which
        # the issue's stub keeps; its digest stays the owners'
        # (agentlib/ownersdigest.py). Nothing else it could write is allowed.
        if may_propose or may_create or rota or meta.get("carry_forward"):
            raise ScheduleError(f"{schedule_id}: a security job files tracker items only (no `may_propose`, `may_create`, `rota` or `carry_forward`)")
    elif audience == "owners" and (kind != "digest" or visibility == "public" or may_file or may_propose or may_create or rota
                                   or meta.get("carry_forward")):
        # Everything else a job writes lands where members read it (tickets,
        # the tracker, proposals and acts noted on the issue, a project's
        # health, the call dashboard): an owners-only job writes its digest only.
        raise ScheduleError(f"{schedule_id}: `audience: owners` is for a digest that files nothing (no `may_file`, `may_propose`, `may_create`, "
                            "`rota` or `carry_forward`) and is never `visibility: public`")

    reports_into = _reports_into(schedule_id, meta.get("reports_into", ""), "reports_into" in meta)
    if reports_into and audience == "owners":
        # A line's channel is read by every member of the company; an owners-only digest never lands there.
        raise ScheduleError(f"{schedule_id}: `reports_into` is for a job members may see, never `audience: owners`")

    keep_days = meta.get("keep_days", 0)
    if isinstance(keep_days, bool) or not isinstance(keep_days, int) or not 0 <= keep_days <= 365 or ("keep_days" in meta and not keep_days):
        raise ScheduleError(f"{schedule_id}: `keep_days` is 1 to 365")
    if keep_days and may_file:
        raise ScheduleError(f"{schedule_id}: a job whose notes are kept only {keep_days} days cannot file tickets, which are kept (`may_file`); "
                            "a job that needs both is two jobs")
    if keep_days and (kind != "digest" or visibility == "public"):
        raise ScheduleError(f"{schedule_id}: `keep_days` is for a digest, never `visibility: public`")

    if len(body.strip()) < 20:
        raise ScheduleError(f"{schedule_id}: the prompt is missing")

    enabled = meta.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ScheduleError(f"{schedule_id}: `enabled` must be true or false")

    carry_forward = meta.get("carry_forward", "")
    if not isinstance(carry_forward, str) or (carry_forward and not ID_RE.match(carry_forward)):
        raise ScheduleError(f"{schedule_id}: `carry_forward` is the id of the business's call wrap-up")
    if carry_forward and (kind != "digest" or "tracker-read" not in tools):
        # Where each item stands comes from the tracker snapshot.
        raise ScheduleError(f"{schedule_id}: `carry_forward` is for a digest that reads `tracker-read`")
    follow_through_days = meta.get("follow_through_days", 3)
    if isinstance(follow_through_days, bool) or not isinstance(follow_through_days, int) or not 1 <= follow_through_days <= 14:
        raise ScheduleError(f"{schedule_id}: `follow_through_days` is a whole number from 1 to 14")
    if "follow_through_days" in meta and not carry_forward:
        raise ScheduleError(f"{schedule_id}: `follow_through_days` needs `carry_forward`")

    purpose = meta.get("purpose", "")
    if not isinstance(purpose, str) or len(purpose) > 120 or re.search(r"[\x00-\x1f\x7f]", purpose):
        raise ScheduleError(f"{schedule_id}: `purpose` is one line of at most 120 characters")
    category = meta.get("category", "")
    if category not in ("", *CATEGORIES):
        raise ScheduleError(f"{schedule_id}: `category` is one of {', '.join(CATEGORIES)}")
    template = meta.get("template", "")
    if not isinstance(template, str) or (template and not ID_RE.match(template)):
        raise ScheduleError(f"{schedule_id}: `template` is a template's id")
    job = Schedule(id=schedule_id, name=name, days=days, at=at, when=when, tools=tuple(tools), may_file=may_file, auto_start=auto_start, repos=repos,
                   prompt=body, visibility=visibility, ghost_role=ghost_role, hourly=bool(hourly), kind=kind, lab_repo=lab_repo,
                   lab_ignore=tuple(lab_ignore), merge_queue_order=tuple(merge_queue_order), required_checks=tuple(required_checks), citations=citations, enabled=enabled, file_to=file_to, model=model, feeds=tuple(feeds),
                   read_files=tuple(read_files), doc_files=doc_files, structure_proposals=structure_proposals, no_public=no_public, shape=shape, writer=writer,
                   mirrors=mirrors, mirrors_sha256=mirrors_sha256, labels=tuple(labels), window_days=window_days, may_propose=may_propose, rota=rota,
                   month_day=month_day, checks=tuple(checks), turns=turns, carry_forward=carry_forward, follow_through_days=follow_through_days,
                   digests_from=tuple(digests_from), renders=renders, turn_renders=turn_renders, drive=tuple(drive), may_create=may_create,
                   times=times_, skip_unchanged=skip_unchanged, quiet_hours=quiet_hours, minutes=minutes)
    return dataclasses.replace(job, purpose=purpose.strip(), category=category, template=template, google=tuple(google),
                               admin_reads=tuple(admin_reads), audience=audience, on=triggers, keep_days=keep_days, control_digests=control_digests, page=page, tracker_asks=tracker_asks, follow_up_own=follow_up_own, lab_only=lab_only, small_model=small_model, page_audience=page_audience, judge=judge, post=post,
                               renders_max=renders_max, renders_focus=renders_focus, renders_rotate=renders_rotate, option_sets=option_sets, closes_a_day=closes_a_day, reports_into=reports_into, goals=goals, goal_checks=goal_checks, scan=scan, read_code=kind == "security" and meta.get("read_code") is True, standards=standards, **caps)


# The line keys the session store takes as a target (sessions/sessions.py
# `check_target`): a module's key is lines.LINE_RE (sessions/lines.py),
# the others `_PREFIXED_LINE_RE`. Kept in step by hand: agentlib does not
# import the store.
_MODULE_LINE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}")
_PREFIXED_LINE_RE = re.compile(r"(project|repo):[A-Za-z0-9][A-Za-z0-9._-]{0,55}")


def _reports_into(schedule_id: str, value, given: bool) -> str:
    """`reports_into`: the line key the job reports into, '' for none. A
    module's key, bare or as `module:<key>` (kept bare, as the store keys
    it), `project:<name>` or `repo:<name>`. After `module:` only a module's
    own key is taken, so `module:repo:site` or `module:project:BROMI` is
    refused, never read as a repository's or a project's line."""
    if not given:
        return ""
    if isinstance(value, str):
        if value.startswith("module:"):
            if _MODULE_LINE_RE.fullmatch(value[len("module:"):]):
                return value[len("module:"):]
        elif _MODULE_LINE_RE.fullmatch(value) or _PREFIXED_LINE_RE.fullmatch(value):
            return value
    raise ScheduleError(f"{schedule_id}: `reports_into` is a line of work: a module's key (or `module:<key>`), "
                        "`project:<name>` or `repo:<name>`, with no other prefix after `module:`")


def _goal_keeper(schedule_id: str, meta: dict, kind: str, tools: list, citations: bool, file_to: str, shape: str, may_file: int, rota: str) -> tuple:
    """`goals: keep` and its `goal_checks` (agentlib/goalkeeper.py): a digest
    that reads the repositories, the tracker and the goals, cites them, and
    files at most goalkeeper.MAX_TICKETS shaped tickets to the tracker."""
    from . import goalkeeper

    goals = meta.get("goals", "")
    if goals not in ("", "keep"):
        raise ScheduleError(f"{schedule_id}: `goals` is `keep` or left out")
    if "goal_checks" in meta and not goals:
        raise ScheduleError(f"{schedule_id}: `goal_checks` comes with `goals: keep`")
    if not goals:
        return "", ()
    if (kind != "digest" or not {"github-read", "tracker-read", "goals-read"} <= set(tools) or "web" in tools or not citations
            or file_to != "tracker" or shape != "ticket" or not 1 <= may_file <= goalkeeper.MAX_TICKETS or rota):
        # The numbers come from the snapshot, the work in flight from the
        # tracker too, and the file job reads the prepare job's archive
        # (which it fetches for a citing job) to hold the tickets to the plan.
        raise ScheduleError(f"{schedule_id}: `goals: keep` is for a digest that reads github-read, tracker-read and goals-read (not the web), with "
                            f"`citations: true`, `file_to: tracker`, `shape: ticket` and `may_file` 1 to {goalkeeper.MAX_TICKETS}, never `rota`")
    try:
        return goals, goalkeeper.parse_checks(meta.get("goal_checks"))
    except goalkeeper.CheckError as error:
        raise ScheduleError(f"{schedule_id}: {error}") from None


def _standards(schedule_id: str, meta: dict, kind: str, tools: list, citations: bool, file_to: str, shape: str, may_file: int) -> str:
    """`standards: watch` (agentlib/standards.py, docs/schedules.md "The
    standards watch"): a digest that reads the web on the lab's model, cites
    it, keeps its page and files shaped tickets to the tracker; not
    lab-only, since the impact is worked out by the structure model."""
    standards = meta.get("standards", "")
    if standards not in ("", "watch"):
        raise ScheduleError(f"{schedule_id}: `standards` is `watch` or left out")
    if not standards:
        return ""
    if (kind != "digest" or tuple(tools) != ("web",) or meta.get("model") != "local" or meta.get("lab_only") or not citations
            or file_to != "tracker" or shape != "ticket" or may_file < 1 or meta.get("page") is not True or meta.get("auto_start")):
        raise ScheduleError(f"{schedule_id}: `standards: watch` is for a digest with `tools: [web]`, `model: local` (not `lab_only`), "
                            "`citations: true`, `file_to: tracker`, `shape: ticket`, `may_file` above 0 and `page: true`")
    return standards


# What a security job may not have: everything that would put the web, a
# person's words or a public place beside its findings, or start work by
# itself (docs/security-ghost.md).
_SECURITY_REFUSED = ("auto_start", "shape", "labels", "rota", "turns", "citations", "feeds", "read_files", "digests_from", "renders", "judge",
                     "on", "window_days", "may_propose", "may_create", "carry_forward", "keep_days", "skip_unchanged", "structure_proposals", "post",
                     "doc_files", "drive", "google", "admin_reads", "mirrors")


def _security(schedule_id: str, scan, meta: dict, tools, model: str, file_to: str, may_file: int, audience: str, no_public: bool, visibility: str) -> None:
    """A security job's rules (docs/security-ghost.md): the lab's own model,
    which only triages; GitHub read through the prepare job only (its read
    token, for the bundles and the settings), never the web; its digest the
    owners' alone; its items in the private tracker, never a public
    repository (`no_public`); nothing it files starts by itself."""
    if scan not in SCANS:
        raise ScheduleError(f"{schedule_id}: `scan` is nightly or weekly")
    if model != "local":
        raise ScheduleError(f"{schedule_id}: a security job runs on the lab's model: `model: local`")
    if tuple(tools) != ("github-read",):
        raise ScheduleError(f"{schedule_id}: a security job reads `tools: [github-read]` and nothing else (never the web)")
    if audience != "owners":
        raise ScheduleError(f"{schedule_id}: a security job's digest is the owners' alone: `audience: owners`")
    if not no_public or visibility == "public":
        raise ScheduleError(f"{schedule_id}: a security job never writes to a public repository: `no_public: true`, never `visibility: public`")
    if may_file and file_to != "tracker":
        raise ScheduleError(f"{schedule_id}: a security job files to the private tracker: `file_to: tracker`")
    # A copy from the Schedules screen files nothing (scheduledraft INERT,
    # `may_file` and `file_to` left out): it keeps its digest and page only.
    refused = [key for key in _SECURITY_REFUSED if key in meta and meta[key] not in (False, [], "", 0, None)]
    if refused:
        raise ScheduleError(f"{schedule_id}: a security job takes none of: {', '.join(refused)}")


MAX_CONTROL_DIGESTS = 10
_RENDER_ENTRY = re.compile(r"[A-Za-z0-9._-]{1,100}:[a-z0-9*?][a-z0-9_*?.-]{0,79}")
MAX_RENDER_ENTRIES = 4
# `renders_max`'s ceiling: the same as a `judge` job's (scripts/schedule.py
# JUDGE_MAX_RENDERS), and `renders_focus`'s length.
MAX_RENDERS_MAX = 40
MAX_RENDERS_FOCUS = 400


def _renders(schedule_id: str, raw, turns: tuple) -> tuple[tuple, tuple]:
    """`renders`: a list of at most MAX_RENDER_ENTRIES `repo:<asset id glob>`
    for every run, or a mapping of turn names (each one of `turns`) to such
    lists. Returns (the list, the per-turn pairs)."""
    def entries(value, where: str) -> tuple:
        if not isinstance(value, list) or len(value) > MAX_RENDER_ENTRIES or not all(isinstance(v, str) and _RENDER_ENTRY.fullmatch(v) for v in value):
            raise ScheduleError(f"{schedule_id}: {where} is a list of at most {MAX_RENDER_ENTRIES} `repo:<asset id glob>`")
        return tuple(value)
    if raw is None:
        return (), ()
    if isinstance(raw, list):
        return entries(raw, "`renders`"), ()
    if not isinstance(raw, dict) or not turns:
        raise ScheduleError(f"{schedule_id}: `renders` is a list, or a mapping of `turns` names to lists")
    names = {name for name, _files in turns}
    out = []
    for name, value in raw.items():
        if name not in names:
            raise ScheduleError(f"{schedule_id}: `renders` names {name!r}, which is not a turn")
        out.append((name, entries(value, f"`renders.{name}`")))
    return (), tuple(out)


def renders_for(schedule: Schedule, turn: str = "") -> tuple[str, ...]:
    """The render entries a run reads: today's turn's, else the job's list."""
    if schedule.turn_renders:
        return next((entries for name, entries in schedule.turn_renders if name == turn), ())
    return schedule.renders


def _file_entry(entry) -> bool:
    """One `read_files` entry: `repo:path` or `repo:path#Heading`, never `..`."""
    return (isinstance(entry, str) and bool(_READ_FILE.fullmatch(entry))
            and ".." not in entry.split("#")[0].split(":", 1)[1].split("/"))


def _turns(schedule_id: str, raw, body: str) -> tuple:
    """`turns`: a mapping of 2 to MAX_TURNS names, each to a list of at most
    5 files (as `read_files` names them, `[]` for none). A `## Turn: <name>`
    section of the prompt must name one of them."""
    if raw is None:
        if any(_TURN_HEADING.match(line) for line in body.splitlines()):
            raise ScheduleError(f"{schedule_id}: the prompt has `## Turn:` sections but no `turns`")
        return ()
    if not isinstance(raw, dict) or not 2 <= len(raw) <= MAX_TURNS:
        raise ScheduleError(f"{schedule_id}: `turns` maps 2 to {MAX_TURNS} names to their files")
    out = []
    for name, files in raw.items():
        if not _TURN_NAME.match(name):
            raise ScheduleError(f"{schedule_id}: turn {name!r}: use lowercase letters, digits, dots and dashes")
        if not isinstance(files, list) or len(files) > 5 or not all(_file_entry(f) for f in files):
            raise ScheduleError(f"{schedule_id}: turn {name!r}: a list of at most 5 `repo:path` or `repo:path#Heading` (`[]` for none)")
        out.append((name, tuple(files)))
    names = {name for name, _ in out}
    for line in body.splitlines():
        found = _TURN_HEADING.match(line)
        if found and found.group(1) not in names:
            raise ScheduleError(f"{schedule_id}: `## Turn: {found.group(1)}` names no turn of `turns`")
    return tuple(out)


def turn_of(schedule: Schedule, day: date, slot: int = 0) -> tuple[int, str, tuple[str, ...]]:
    """(index, name, files) of the turn a run on local date `day`, in the
    day's slot `slot` (0 for a job with one time a day), covers: the number
    of the job's run slots from TURNS_FROM up to it, counted from 0, modulo
    the number of turns. Decided by the date and the slot alone, so a missed
    run skips its turn until the next round, and every job with the same
    days, slots and turns is on the same turn in the same slot."""
    if not schedule.turns:
        raise ScheduleError(f"{schedule.id}: no `turns`")
    index = _run_slots(schedule, day, slot) % len(schedule.turns)
    name, files = schedule.turns[index]
    return index, name, files


def _run_slots(schedule: Schedule, day: date, slot: int = 0) -> int:
    """How many of the job's run slots come before this one, from TURNS_FROM."""
    count, cursor = 0, TURNS_FROM
    while cursor < day:
        if on_day(schedule, cursor):
            count += 1
        cursor += timedelta(days=1)
    return count * len(times_of(schedule)) + slot


def render_round(schedule: Schedule, day: date, slot: int = 0) -> int:
    """Which round of `renders_rotate` a run on local date `day`, in slot
    `slot`, is: for a job with `turns`, how many times its turn came round
    before (so each turn's renders move on once per round of that turn);
    else how many run slots came before. By the date and the slot alone, as
    turn_of: a retry sees the same renders, the next round the next ones."""
    slots = _run_slots(schedule, day, slot)
    return slots // len(schedule.turns) if schedule.turns else slots


def rotated(matched: list, most: int, round_: int) -> list:
    """`matched` started at this round's place: round r begins at r * most,
    wrapping, so consecutive rounds take consecutive groups of `most` and
    every one comes round. All of them, in order, when no more than `most`."""
    if len(matched) <= most or most <= 0:
        return list(matched)
    start = (round_ * most) % len(matched)
    return list(matched[start:]) + list(matched[:start])


def turn_prompt(prompt: str, name: str) -> str:
    """The prompt with only this turn's `## Turn: <name>` section: every
    other turn's section (from its heading to the next level-2 heading) is
    left out, so the model reads the brief for today's subject only."""
    out, keep = [], True
    for line in prompt.splitlines():
        found = _TURN_HEADING.match(line)
        if found:
            keep = found.group(1) == name
        elif line.startswith("## "):
            keep = True
        if keep:
            out.append(line)
    return "\n".join(out) + ("\n" if prompt.endswith("\n") else "")


def markdown_section(text: str, heading: str) -> str | None:
    """The section under a Markdown heading (any level, matched without
    case), up to the next heading of the same or a higher level."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        found = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", line)
        if found and found.group(2).strip().lower() == heading.strip().lower():
            level, out = len(found.group(1)), [line]
            for rest in lines[index + 1:]:
                deeper = re.match(r"^(#{1,6})\s", rest)
                if deeper and len(deeper.group(1)) <= level:
                    break
                out.append(rest)
            return "\n".join(out)
    return None


def section_sha256(text: str) -> str:
    """A section's fingerprint: its lines without trailing spaces or blank
    lines at either end, so only a change of words changes it."""
    import hashlib

    lines = [line.rstrip() for line in text.splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def model_of(schedule: Schedule, cfg) -> str:
    """`local`, `gateway` or `frontier`: the job's own `model`, else business.yml's
    `schedule_model` (`local` means local; anything else, a Claude model or
    empty, means frontier). A job that names `local` needs
    `schedule_local.model`, and one that reads the web also its
    `search_url`; a job that only takes the default runs on the frontier
    when they are not there."""
    local_model = getattr(cfg, "schedule_local_model", "")
    search = getattr(cfg, "schedule_search_url", "")
    can = bool(local_model) and ("web" not in schedule.tools or bool(search))
    if schedule.model == "local":
        if not can:
            raise ScheduleError(f"{schedule.id}: `model: local` needs `schedule_local.model` in business.yml"
                                + (" and its `search_url` (the job reads the web)" if "web" in schedule.tools else ""))
        return "local"
    if schedule.model == "gateway":
        # The gateway's stronger model, and the lab's own as its fall-back.
        if not getattr(cfg, "schedule_gateway_model", "") or not can:
            raise ScheduleError(f"{schedule.id}: `model: gateway` needs `schedule_local.gateway_model` and `schedule_local.model` in business.yml"
                                + (" and its `search_url` (the job reads the web)" if "web" in schedule.tools else ""))
        return "gateway"
    if schedule.model == "frontier":
        return "frontier"
    return "local" if getattr(cfg, "schedule_model", "") == "local" and can else "frontier"


def trial_refusals(schedule_list, trial_repos) -> list[str]:
    """Every schedule that names a trial repository (business.yml
    `scope.trial_repos`, docs/how-it-works.md "Trial repositories"): in
    `repos`, `lab_repo`, `read_files`, `mirrors` or `renders`. No schedule
    may act on one; a job with `repos: any` leaves it out already."""
    trial = {name.lower() for name in trial_repos}
    out = []
    for job in schedule_list:
        named = set(job.repos or ()) | ({job.lab_repo} if job.lab_repo else set())
        named |= {ref.split(":", 1)[0] for ref in (*job.read_files, *((job.mirrors,) if job.mirrors else ()), *job.renders) if ":" in ref}
        for name in sorted(n for n in named if n.lower() in trial):
            out.append(f"{job.id}: names {name}, a trial repository (`scope.trial_repos`); no schedule acts on one")
    return out


def load_all(directory: str) -> list[Schedule]:
    out = []
    for entry in sorted(os.listdir(directory)):
        if not entry.endswith(".md"):
            continue
        with open(os.path.join(directory, entry), encoding="utf-8") as handle:
            out.append(parse(entry[:-3], handle.read()))
    return out


def load_one(directory: str, schedule_id: str) -> Schedule:
    if not ID_RE.match(schedule_id):
        raise ScheduleError(f"bad schedule id {schedule_id!r}")
    with open(os.path.join(directory, schedule_id + ".md"), encoding="utf-8") as handle:
        return parse(schedule_id, handle.read())


def is_due(schedule: Schedule, now: datetime, tz: ZoneInfo, window_hours: int = 24) -> bool:
    """True from today's scheduled time until `window_hours` later, in the
    business timezone.

    The window is what keeps a system that was off all day from running every
    schedule at once when it is switched on: a schedule whose time passed
    longer ago than the window waits for its next day.

    Wall-clock comparison, so daylight saving needs no special case: a time
    that does not exist on a spring-forward day is due as soon as the clock
    jumps past it, and a time that happens twice on a fall-back day is due at
    its first occurrence (the "already ran today" check stops the second).
    A window never reaches past midnight: a missed day is not caught up.
    """
    if not schedule.enabled:
        return False
    local = now.astimezone(tz)
    if schedule.hourly:
        # Every hour from its minute until that minute of the next. On 2026-12-24 no shift doctor (`hourly :20`) ran for almost
        # six hours: GitHub's allowance came back on the hour, the plans that had some came before :20, and later starts were refused. A day's first
        # slot is not carried over midnight: the planner reads the runs of the day.
        return local.minute >= schedule.at.minute or local.hour > 0
    if not on_day(schedule, local.date()):
        return False
    if schedule.times:
        # Several slots a day: due from the latest slot's time until the
        # window ends or the next slot begins, whichever comes first.
        index = slot_of(schedule, local)
        if index is None:
            return False
        minutes = [t.hour * 60 + t.minute for t in schedule.times]
        late = (local.hour * 60 + local.minute) - minutes[index]
        room = (minutes[index + 1] - minutes[index]) if index + 1 < len(minutes) else 24 * 60
        return 0 <= late < room and late <= window_hours * 60
    late = (local.hour * 60 + local.minute) - (schedule.at.hour * 60 + schedule.at.minute)
    return 0 <= late <= window_hours * 60


def interval_hours(schedule: Schedule) -> float:
    """The longest time between two of a schedule's slots, in hours: 1 for
    an hourly job, 24 for a daily one, 72 for weekdays (Friday to Monday),
    168 for one day a week, 31 days for a monthly one. The shift doctor
    calls a job silent after twice this with no run (docs/shift-doctor.md)."""
    if schedule.hourly:
        return 1.0
    if schedule.month_day:
        return 31 * 24.0
    if schedule.times:
        # Several slots a day: the longest wait between two slots in the week.
        moments = sorted(day * 24 * 60 + t.hour * 60 + t.minute for day in schedule.days for t in schedule.times)
        gaps = [(moments[(i + 1) % len(moments)] - moment) % (7 * 24 * 60) or 7 * 24 * 60 for i, moment in enumerate(moments)]
        return max(gaps) / 60.0
    days = sorted(schedule.days)
    if not days:
        return 7 * 24.0
    gaps = [(days[(i + 1) % len(days)] - day) % 7 or 7 for i, day in enumerate(days)]
    return max(gaps) * 24.0


def times_of(schedule: Schedule) -> tuple:
    """Every time of day a job's runs are due (one for most jobs)."""
    return schedule.times or (schedule.at,)


def slot_of(schedule: Schedule, local: datetime) -> int | None:
    """Which of the day's slots a local time is in: the index of the latest
    time at or before it, or None before the first."""
    found = None
    for index, at in enumerate(times_of(schedule)):
        if (local.hour, local.minute) >= (at.hour, at.minute):
            found = index
    return found


def on_day(schedule: Schedule, day) -> bool:
    """Does the schedule run on this local date: one of its days, and for a
    monthly one, its day of the month."""
    if day.weekday() not in schedule.days:
        return False
    return not schedule.month_day or day.day == schedule.month_day


def slot_start_utc(schedule: Schedule, now: datetime, tz: ZoneInfo) -> datetime:
    """When the current run slot began: today's midnight for a job with one
    time a day, the latest scheduled minute for an hourly one, the latest of
    today's times for one with several."""
    if schedule.times:
        local = now.astimezone(tz)
        index = slot_of(schedule, local)
        if index is None:
            return start_of_day_utc(now, tz)
        at = schedule.times[index]
        return local.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0).astimezone(timezone.utc)
    if not schedule.hourly:
        return start_of_day_utc(now, tz)
    local = now.astimezone(tz)
    slot = local.replace(minute=schedule.at.minute, second=0, microsecond=0).astimezone(timezone.utc)
    return slot if slot <= now else slot - timedelta(hours=1)


def slots_between(schedule: Schedule, start: datetime, end: datetime, tz: ZoneInfo) -> list:
    """Every slot of a job with set times (not an hourly one) in [start, end],
    as UTC times, oldest first: each of its times on each of its days."""
    if schedule.hourly:
        return []
    out, day = [], start.astimezone(tz).date() - timedelta(days=1)
    while day <= end.astimezone(tz).date():
        if on_day(schedule, day):
            for at in times_of(schedule):
                moment = datetime.combine(day, at, tzinfo=tz).astimezone(timezone.utc)
                if start <= moment <= end:
                    out.append(moment)
        day += timedelta(days=1)
    return sorted(out)


def missed_slot(schedule: Schedule, now: datetime, tz: ZoneInfo, window_hours: int, back: timedelta = timedelta(hours=24)) -> datetime | None:
    """The slot a late run would make up for (docs/schedules.md, "A late
    run"): the job's latest slot of the last day (`back`), when the job is not due now
    (its window or its room passed) and its next slot is more than its window
    away. None for an hourly or paused job, or when the next run comes soon."""
    if schedule.hourly or not schedule.enabled or is_due(schedule, now, tz, window_hours):
        return None
    passed = slots_between(schedule, now - back, now, tz)
    if not passed:
        return None
    coming = slots_between(schedule, now + timedelta(seconds=1), now + timedelta(days=32), tz)
    if coming and coming[0] - now <= timedelta(hours=window_hours):
        return None
    return passed[-1]


def start_of_day_utc(now: datetime, tz: ZoneInfo) -> datetime:
    local = now.astimezone(tz)
    midnight = datetime(local.year, local.month, local.day, tzinfo=tz)
    return midnight.astimezone(timezone.utc)


def created_today(created_at: datetime, now: datetime, tz: ZoneInfo) -> bool:
    return created_at.astimezone(tz).date() == now.astimezone(tz).date()
