"""The planner: reads GitHub, decides what happens next, changes nothing.

`build_plan` returns a plain dict (printed as JSON by `plan.py --dry-run`,
executed by `act.py`). Every decision carries a `why`, and everything the
planner looked at but left alone is listed under `waiting`, so the tick's job
summary explains itself.

Decision table (the tests in tests/test_planner.py pin each row):

  Before anything
    a ledger in the control repo cannot be read        decide nothing this tick
  Issues with the start label
    working/stuck label, or a run in progress          wait
    the label is on because of someone not allowed     ignore, say who (their
                                                       labelling resets nothing)
    label applied by the bot, not via a schedule run
      and with no `start` line in the Lead ledger      ignore
    blocked label newer than the start label           wait for a person
    first start of an issue someone outside
      allowed_actors opened, with text the labeller
      may not have seen (HTML, collapsed or drawn
      blocks, long alt text, reference definitions,
      invisible characters)                            refuse: blocked label, one
                                                       comment, no start counted
    a PR from agent/issue-N is open, or was merged or
      closed after the label went on                   wait
    more work runs than starts in the ledger           wait (lines are missing)
    starts so far (run ledger) at the limit            stuck: needs a person
    the reviewer turned it down `max_review_rounds`
      times                                            stuck; with policy.yml's
                                                       `split:` on, first the
                                                       size check: narrowed into
                                                       smaller tickets (closed as
                                                       split), or stuck with a
                                                       card that says it could
                                                       not be narrowed
                                                       (agentlib/sizeplan.py)
    first start: title or body edited after the label
      by someone not allowed, a revision deleted, or
      the edit history unreadable                      stuck: needs a person
    who wrote the issue and its comments cannot be
      read (it decides whose opt-in lines count)       wait
    its last pull request was closed without merging,
      and agent/issue-N still holds exactly that pull
      request's commits, all the bot's                 remove the branch first
                                                       (act), then start from
                                                       the default branch
    first start with policy.yml's `split:` on: the
      size check has not answered                      wait, listed for the lead
                                                       (`size_queue`), at most
                                                       `split.wait_minutes`; then
                                                       start whole
      it answered: split, or the same as another       not started; the parts go
                                                       to the ghost tickets'
                                                       intake (agentlib/sizeplan.py)
      a part that comes after an open one              wait
    otherwise                                          start work (oldest label
                                                       first, within the caps);
                                                       a later attempt reuses the
                                                       first start's fingerprint
                                                       and gets the last
                                                       rejection's reasons
  Pull requests labelled as the agents' but opened by a person
    from an agent/issue-N branch                       say once that the system
                                                       leaves it alone; never fix,
                                                       restart, close or merge it
    from any other branch                              ignore
  Agent pull requests (opened by the bot, head agent/issue-N, same repo, into
  the default branch)
    stuck label                                        leave for a person
    the issue was marked blocked by a fix run          wait for a person
    working label, run in progress                     wait
    working label, stale, no run                       clear it once; the second
                                                       time: stuck
    a check, status or workflow run not finished       wait
    a check or status failed, or a workflow run ended
      any way but success/neutral/skipped              fix run (`max_fix_attempts`
                                                       rounds), then ONE clean
                                                       restart, then stuck
    no checks, conflicts with the base (GitHub starts
      no checks while it conflicts)                    fix run (`conflict`)
    no checks, head newer than the grace period        wait
    no checks, but the default branch has checks       wait, then stuck
    green, mergeability unknown                        wait
    green, conflicts with the base                     fix run, restart or stuck
    green, no verdict for this head, and a review run
      of it ended with its finished verdict kept for
      GitHub's rate limit (its artifact, checked; no
      ledger line names the run)                       write that verdict, as
                                                       that run's, once
    green, no verdict for this head                    review (review.yml)
    reviewer unavailable                               review again later; stuck
                                                       after `review_tries`
    `review_tries` review starts in a row (run
      ledger) that recorded no verdict at all          stuck
    request_changes, or risk above low                 one fix and re-review;
                                                       stuck after
                                                       `max_review_rounds`
    approve + low, default branch moved since          review again
    approve + low, draft                               wait
    approve + low                                      merge
  Schedules
    time passed within the window, no digest today,
      tries left                                       run
    hourly (a doctor): its minute passed this hour, no
      run of it since then                             run
  Requests of the lead (fetched from the account broker by the tick)
    not a start request                                drop it, say so
    names another business                             drop it, say so
    its repository's issues could not be listed        wait (no answer)
    its id is already in the Lead ledger               answer as recorded; if
                                                       it was a start less than
                                                       an hour ago, the label
                                                       is not on, the blocked
                                                       label is not on either,
                                                       and the issue's events
                                                       show nobody put the
                                                       label on or took it off
                                                       since the line, put it
                                                       on (a tick died); events
                                                       unreadable: wait
    policy.yml says never (agentlib/policy.py), the
      repository is not one agents work on, it is
      public, or a cap on filing is reached            write it down, file nothing
    policy.yml unreadable, or any reason to ask        file the ticket without
                                                       the start label
    the brief could hide text from a reader            the same
    otherwise                                          file the ticket, write it
                                                       down, then the start label
  Plane work items (docs/plane.md; only with `tickets.plane` in business.yml)
    an item the Plane ledger mirrors, filed in the
      last 30 days                                     tell Plane where its issue
                                                       stands: picked up, a pull
                                                       request, merged, closed,
                                                       or needs a person (one
                                                       keyed update each)
    its line is less than an hour old and the start
      label is not on (a tick died), nobody touched
      the label since, not blocked                     put the label on
    a ready item whose issue is open                   leave it (followed above)
    whose issue is closed, made ready again after      file it again; otherwise
                                                       leave it
    who made it ready cannot be told yet               wait
    made ready by a guest; no repository, two, one
      agents do not work on, or a public one; a
      description too long or not plain; an earlier
      issue for it that differs                        tell Plane why; file nothing
    `open_at_once` items from Plane open               tell Plane it waits
    `per_tick` filed this tick                         wait
    otherwise                                          file the issue, write it
                                                       down, then the start label

Starts are counted in the control repo's monthly `Runs` issue, written by the
tick before each dispatch, per (repository, issue, time the start label went
on by someone whose labelling counts). A start whose dispatch failed is taken
back by a cancel line. Nothing a run reports about itself changes the count.

Reviews are written down the same way before they are dispatched, so review
runs that die without a verdict are counted from the ledger too.

A ledger line counts only if github-actions[bot] wrote it AND it names a
workflow run of this repository that exists, belongs to the expected workflow
file on the default branch, was started by the schedule or a dispatch, and
(for runs with inputs) is about the same thing as the line.

The start label counts when a person in `allowed_actors` applied it. When
the bot applied it, it counts for a ticket a schedule run filed (the digest
in the control repo lists it), for a ticket the lead asked for: an issue
the bot opened that has a line in the monthly `Lead` issue with outcome
`start`, for exactly that repository and issue, written by github-actions[bot]
from a tick run on the default branch that was alive when the line was
written, and never edited; and, the same way, for an issue the bot opened
for a Plane work item, with its line in the monthly `Plane` issue. The tick
writes that line before it applies the label, so a labelled ticket always
has its line.

An account is benched for everyone only when a schedule or review run, or two
different work items, reported it limited; one work item's report keeps only
that item off the account. A report counts until the reset its limit named
(`until`), or for `account_cooldown_hours` when it named none.

Of the accounts that are free, the planner prefers those with the most room
left: the latest usage line per account (written by the trusted job after a
run, agentlib/usage.py) gives the binding window's utilization until that
window resets. Accounts within HEADROOM_BAND of the least used one count as
equal and take turns (round robin); an account with no line counts as
unused. With no usage lines at all this is the round robin it always was.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import scheduledraft as scheduledraft_mod
from . import schedevents
from . import parking
from . import projects as projects_mod
from . import shipping as shipping_mod
from . import held as held_mod
from . import envfit
from . import actrequests, controlpaths, preflight, protected, adminrequests, choices as choices_mod, keeper, keepplan, ghostmessages, ghosts as ghosts_mod, ghosttickets, groom as groom_mod, lanes as lanes_mod, leadtickets, plancost, publicguard, sizecheck, sizeplan, thread, meetingread, ticketshape, ticketstyle, trackercatalog, triage, githubcatalog, markers, policy as policies, trackers, trackeritems, prompts, runtime, schedules as schedules_mod, starts, task as tasks, usage as usage_mod
from . import config as config_mod
from . import mergequeue
from . import watchdog as watchdog_mod
from . import experiments as experiments_mod
from . import grants as grants_mod
from . import reviewcap
from . import keptverdict
from . import effectivescope, scopeplan
from . import stopturn
from .verdict import model_family
from . import unstick as unstick_mod, unstickplan
from . import ladder
from . import stall as stall_mod, stallplan
from . import splitparts
from . import ledgerread, ledgerstore
from .config import PLANE_EVENTS, Config
from . import github as github_mod
from .github import ACTIONS_BOT, GitHubError

# A writer family in the start's reason (`lane_writer`).
FAMILY_WORDS = {"claude": "Claude", "gpt": "GPT", "lab": "the lab's model"}

__all__ = ["build_plan", "head_state", "commit_state", "check_scope", "CheckScope", "ACCOUNTS_TITLE", "REVIEWS_TITLE"]

# Accounts whose utilization is within this of the least used free account
# are taken in turn; one further ahead is passed over while there is room
# elsewhere.
HEADROOM_BAND = 0.10
# A Claude account's reading older than this counts as no reading when a new
# start picks its account (`account_room`): the account is measured again by
# taking the start. Schedules keep their own, stricter age (policy.yml).
ACCOUNT_READING_HOURS = 24
# The labels that let a ticket start in a trial repository (business.yml
# `scope.trial_repos`): a person's choice of writer. No code here applies one.
TRIAL_LABELS = ("model:claude", "model:gpt", "model:lab")
# After how long a trial ticket that has not started says why on the ticket
# (two ticks): its waits are in no feed (planner `trial_notes`).
TRIAL_SAY_MINUTES = 20
# What held a ready ticket this tick, in the words of the tick's line on them
# (`ready_held`): agentlib/held.py, which every card and channel post says too.
READY_HELD = held_mod.READY_HELD
# A parked run's question still open this long past the company's pick time
# (policy.yml `unstick.pick_after_hours`) goes to VECTOR's moves on stopped
# work (parked_turn): the hour the lead's own pick has to land.
PARKED_GRACE_HOURS = 1
# A model trial's run name (schedule.yml, docs/schedules.md "A model trial").
TRIAL_RUN = re.compile(r"schedule [a-z0-9][a-z0-9-]{0,48} \(trial\)")
# Why a `model: frontier` scheduled job ran on the gateway's model instead
# (the schedule.yml input `fallback`; docs/schedules.md, "Claude, in order").
FALLBACK_WHY = {
    "coding_waits": "a ghost's coding run was waiting for a Claude account, and coding goes first",
    "no_room": "one more run on either Claude account would have pushed coding into a bench before its week resets",
    "writing_first": "the Claude accounts are kept for the ghosts' writing (business.yml writers.schedules_on_claude: false)",
}
# How far back the Accounts ledger is read: a limit counts at most seven days
# and an hour (markers.MAX_UNTIL), the cooldown at most 168 hours.
ACCOUNTS_DAYS = 8

ACCOUNTS_TITLE = "Accounts"
REVIEWS_TITLE = "Reviews"
RUNS_TITLE = "Runs"
# With no checks on a pull request although its base branch has them, wait
# this many grace periods, then hand it to a person.
NO_CHECKS_STUCK_FACTOR = 24
STALE_EXTRA_MINUTES = 15
# A ledger line must have been written while the run it names was alive,
# give or take this much.
RUN_CLOCK_SLACK = starts.RUN_CLOCK_SLACK
LEDGER_WINDOW_DAYS = 30
TICKET_WINDOW_DAYS = 14
# Requests of the lead decided in one tick; the rest wait at the broker.
MAX_LEAD_REQUESTS = 10
# Routine proposals the status feed carries for the lead's decision at once.
MAX_LEAD_QUEUE = 6
# Tickets the ghosts proposed (agentlib/ghosttickets.py): a run's request
# line is taken up for this long, and at most this many are decided in one
# tick, the rest wait. How many may come of one origin and in 24 hours is
# policy.yml's `ghost_filed` (agentlib/policy.py GHOST_DEFAULTS).
GHOST_REQUEST_DAYS = 14
GHOST_PER_TICK = 6
# An open ticket of the ghosts' whose title agrees with a new one's makes the
# new one a duplicate for this long after it was filed.
GHOST_DUPLICATE_DAYS = 30
# A start the Lead ledger has, whose label is missing, gets the label from a
# later tick only this soon after the line was written (a tick that died in
# between). Later, a missing label is someone's decision.
LEAD_RELABEL_WINDOW = timedelta(hours=1)
# Plane (docs/plane.md). An item whose issue was filed longer ago than this
# is no longer followed back to Plane; a closed one is told once.
PLANE_FOLLOW = timedelta(days=30)
# The lead's grooming (docs/lead.md, "Grooming the backlog").
GROOM_ASKS_PER_TICK = 5               # comments asking for a repository or a ticket's missing words, or giving an owner's or a coordinator's lane
GROOM_LANES_PER_TICK = 20             # builders' items and private subjects put on the coordinator's (or the owner's) list
OWNER_ASK_LINES = 10                  # the owner's asks nobody started, one line each in the tick report (the rest counted)
GROOM_WORDS_ASKED = 24                # items whose "Done when" the lead is asked to write at once (the feed's `for_words`; 4 until 2 Dec 2026, when 83 waited on one)
GROOM_WORDS_PER_TICK = 24             # "Done when" lines appended in one tick (5 until 2 Dec 2026)
BLOCKED_READS = 12                    # blocked tickets' stops read a tick, in turn, for a closed file that stopped them (`blocked_on_closed`, `stop_turn`)
GROOM_PARTS_ASKED = 10                # items that name several repositories the lead is asked to split at once (the feed's `for_parts`)
GROOM_PARTS_PER_TICK = 5              # items whose parts are filed in one tick (the broker files them on an allowance of their own)
PREFLIGHT_READS = 6                   # stopped tickets' comments read a tick for the pre-flight's siblings (agentlib/preflight.py)
WAITS_CALLS = 20                      # questions to GitHub for `waits-on:` lines in one tick (agentlib/groom.py `waits_on`)
SHIPPING_CALLS = 40                   # reads of GitHub a tick may make for merged changes in Shipping (agentlib/shipping.py)
SHIPPING_FEED = timedelta(days=7)     # a ghost's merge this recent is followed into Shipping for the feed, besides the tracker's items
WAITS_READY_PER_TICK = 20             # items on the coordinator's lane handed back to the ghosts in one tick
RELATIONS_PER_TICK = 10               # items whose text's blockers are written as the tracker's own relations in one tick
GROOM_TREES_PER_TICK = 8              # repositories whose file list is read to find which one holds the paths an item names
GROOM_DONE_WINDOW = timedelta(days=30)  # merged pull requests searched for "Closes <item>"
GROOM_MAX_PULLS = 100                 # ... a page of them, per project
GROOM_PULL_PAGES = 5                  # ... pages at most (GitHub's search answers 1000 at most), newest first
GROOM_SHIPPED_BY_REF = 10             # items the backlog did not list that a merged pull request claims, closed by reference a tick
GROOM_LEAD = {"id": "", "name": "the lead", "role": trackers.MEMBER_ROLE, "bot": False, "at": None}
# Items that need a person whose reason is read from their comments, per tick.
PLANE_EXPLAINED = 5
# The actions that file a ticket source's issue (agentlib/trackers.py).
TICKET_ACTIONS = tuple(source.action for source in trackers.SOURCES)
# The actions Act carries out with the App token in a ticket's repository: the
# plan's `write_repos`, which the token is minted for, names each one's
# repository (report). A kind missing here is a 404 in Act (2 Dec 2026: an
# un-park and a parked run's end in brodec, every tick); tests/test_planner.py
# walks every write action of act.py against these two lists.
WRITE_ACTIONS = ("work", "merge", "stuck", "clear_working", "note", "split_close", "unpark", "parked_ended", "unstick", "grant", "for_builder",
                 "event_ticket_close", *TICKET_ACTIONS)
# Those that write there only in some cases (report says which).
CONDITIONAL_WRITE_ACTIONS = ("choice", "size", "keep", "file_lead_ticket", "file_ghost_ticket", "stall")

_CHECK_OK = ("success", "neutral", "skipped")


WORKFLOW_DIR = ".github/workflows/"
# GitHub's comparison lists at most this many changed files; a list that long
# may have been cut short (planner `compare_files`).
COMPARE_FILES = 300


# The review contract: the files an approval was judged by. A base
# move that changes one of them, in the control repository, voids the approval.
REVIEW_CONTRACT = (".github/workflows/review.yml", "scripts/review.py", "scripts/agentlib/verdict.py", "scripts/agentlib/reviewcap.py",
                   "scripts/agentlib/addressed.py", "scripts/agentlib/visionjudge.py", "review-rules.yml", "prompts/review*.md")


def review_contract(path: str, repo: str, control: str) -> bool:
    """Is this path, in this repository, part of the review contract
    (REVIEW_CONTRACT, in the control repository only)?"""
    if str(repo or "").lower() != str(control or "").lower():
        return False
    lowered = str(path or "").lower()
    while lowered.startswith("./"):
        lowered = lowered[2:]
    lowered = lowered.lstrip("/")
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in REVIEW_CONTRACT)


def base_move_guarded(path: str, repo: str, control: str) -> str:
    """Why a path on either side of a moved base keeps an approval from
    standing (planner `base_move_refusal`), or '': as preflight.guarded
    decides closed and gated, a workflow file in any repository, and in the
    control repository its closed and gated lists (agentlib/controlpaths.py)."""
    lowered = str(path or "").lower()
    while lowered.startswith("./"):
        lowered = lowered[2:]
    lowered = lowered.lstrip("/")
    if lowered.startswith(WORKFLOW_DIR) or lowered == WORKFLOW_DIR.rstrip("/"):
        return "a workflow"
    if str(repo or "").lower() == str(control or "").lower():
        if controlpaths.control_closed(path):
            return "closed"
        if controlpaths.control_gated(path):
            return "gated"
    return ""


class CheckScope:
    """Which of a commit's checks decide whether it is green.

    `workflows`: the workflow files that still exist (on the pull request's
    base branch, plus those the pull request itself adds or changes); None
    when that could not be read, and then every check counts, as before.
    `required`: the names of the checks the base branch requires (branch
    protection and rulesets).

    A run of a workflow whose file is gone (retired, renamed) and its check
    runs no longer count, unless a check is required: one business had to
    merge two ghost pull requests by hand because their heads still carried a
    retired workflow's failed runs (2026-11-30)."""

    __slots__ = ("workflows", "required")

    def __init__(self, workflows=None, required=()):
        self.workflows = None if workflows is None else frozenset(workflows)
        self.required = frozenset(required)


def _workflow_file(run: dict) -> str:
    return (run.get("path") or "").split("@", 1)[0]


def _in_scope(check_runs, workflow_runs, scope: CheckScope | None):
    if scope is None or scope.workflows is None:
        return list(check_runs), list(workflow_runs)
    retired, kept = set(), []
    for run in workflow_runs:
        path = _workflow_file(run)
        if path.startswith(WORKFLOW_DIR) and path not in scope.workflows:
            if run.get("check_suite_id") is not None:
                retired.add(run["check_suite_id"])
            continue
        kept.append(run)
    checks = [c for c in check_runs if c.get("name") in scope.required or (c.get("check_suite") or {}).get("id") not in retired]
    return checks, kept


def check_scope(gh, org: str, name: str, branch: str, number: int | None = None) -> CheckScope:
    """The CheckScope of a commit on `branch` (of pull request `number`).
    What cannot be read leaves every check counting."""
    try:
        required = gh.required_checks(org, name, branch)
        workflows = set(gh.workflow_paths(org, name, branch))
        if number is not None:
            for entry in gh.pull_files(org, name, number):
                filename = entry.get("filename") or ""
                if filename.startswith(WORKFLOW_DIR) and entry.get("status") != "removed":
                    workflows.add(filename)
    except GitHubError:
        return CheckScope()
    return CheckScope(workflows, required)


def commit_state(gh, org: str, name: str, sha: str, branch: str, number: int | None = None, seen: dict | None = None) -> tuple[str, list[str], list[str]]:
    """head_state of a commit, from what GitHub says of it now. Only a
    commit that is not green yet costs the reads of its CheckScope. `seen`,
    when given, gets `finished`: when its newest check, status or workflow
    run finished (the stall pass's progress; agentlib/stallplan.py)."""
    checks, statuses, runs = gh.check_runs(org, name, sha), gh.statuses(org, name, sha), gh.runs_for_sha(org, name, sha)
    if seen is not None:
        seen["finished"] = ci_finished(checks, statuses, runs)
    state = head_state(checks, statuses, runs)
    if state[0] in ("failure", "pending") and runs and branch:
        state = head_state(checks, statuses, runs, check_scope(gh, org, name, branch, number))
    return state


def ci_finished(check_runs, statuses, workflow_runs) -> str | None:
    """When the newest of a commit's checks, statuses and workflow runs
    finished (an ISO time), or None: what counts as "a CI run finishing"."""
    times = [c.get("completed_at") for c in check_runs or () if c.get("status") == "completed"]
    times += [s.get("updated_at") for s in statuses or () if s.get("state") != "pending"]
    times += [r.get("updated_at") for r in workflow_runs or () if r.get("status") == "completed"]
    found = sorted(t for t in times if isinstance(t, str) and t)
    return found[-1] if found else None


def head_state(check_runs: list[dict], statuses: list[dict], workflow_runs: list[dict] | tuple = (), scope: CheckScope | None = None) -> tuple[str, list[str], list[str]]:
    """The state of a commit from ALL its check runs, commit statuses and
    Actions workflow runs (with `scope`, those it leaves; see CheckScope).

    Returns (state, failed names, pending names); state is `pending`,
    `failure`, `success`, or `none` when nothing has reported at all.
    Pending wins over failure: the fix run should see every failure at once.
    A workflow run that has not finished counts as pending even while it has
    no check runs yet (queued, or waiting for a runner); one that finished
    without success counts as failed, check runs or not.
    """
    check_runs, workflow_runs = _in_scope(check_runs, workflow_runs, scope)
    failed, pending, total = [], [], 0
    for run in check_runs:
        total += 1
        name = run.get("name") or "check"
        if run.get("status") != "completed":
            pending.append(name)
        elif run.get("conclusion") not in _CHECK_OK:
            failed.append(name)
    for status in statuses:
        total += 1
        name = status.get("context") or "status"
        state = status.get("state")
        if state == "pending":
            pending.append(name)
        elif state != "success":
            failed.append(name)
    for run in workflow_runs:
        total += 1
        label = f"workflow {run.get('name') or run.get('id')}"
        if run.get("status") != "completed":
            pending.append(label)
        elif run.get("conclusion") not in _CHECK_OK:
            # Cancelled, timed out, failed to start, waiting for approval:
            # a run that did not succeed, even if it never made a check run.
            failed.append(label)
    if total == 0:
        return "none", [], []
    if pending:
        return "pending", sorted(set(failed)), sorted(set(pending))
    if failed:
        return "failure", sorted(set(failed)), []
    return "success", [], []


def config_events() -> dict:
    """The state for each Plane event when business.yml names none."""
    return dict(PLANE_EVENTS)


def business_slug(name: str) -> str:
    """business.yml's `business` as the account broker names it: lower
    case, every run of other characters one hyphen (`Example Co` is
    `example-co`). A start request carries this name."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _labels(item: dict) -> set[str]:
    return {label.get("name") for label in item.get("labels") or []}


def _login(item: dict, key: str = "user") -> str:
    return (item.get(key) or {}).get("login") or ""


def _last_labeled(events: list[dict], label: str) -> tuple[str, datetime] | None:
    """Who applied `label` most recently, and when."""
    found = None
    for event in events:
        if event.get("event") == "labeled" and (event.get("label") or {}).get("name") == label and event.get("created_at"):
            when = markers.parse_time(event["created_at"])
            if found is None or when >= found[1]:
                found = (_login(event, "actor"), when)
    return found


def events_lag(events: list[dict], labels: set, watched: set) -> str:
    """A watched label whose presence the issue's events do not explain: the
    events' last word on it says on and the issue has it off, or the other
    way round.
    GitHub's events list lags its labels by seconds now and then. The label's
    name, or "" when they agree."""
    last: dict = {}
    for event in sorted((e for e in events if e.get("event") in ("labeled", "unlabeled") and e.get("created_at")),
                        key=lambda e: markers.parse_time(e["created_at"])):
        name = (event.get("label") or {}).get("name")
        if name in watched:
            last[name] = event["event"] == "labeled"
    for name in sorted(watched):
        # Only where the events have a say: a label with no event in the list read
        # (an older page, a fixture) is not taken for lag.
        if name in last and last[name] != (name in labels):
            return name
    return ""


class LedgerError(Exception):
    """The control repo's ledgers could not be read. Nothing is decided."""


# On an issue: its ghost may ask for the business's acts (docs/tools.md),
# under the founders' budget. Counts only when a person in allowed_actors put
# it on (never the bot, never a ghost), and only for a run's first round.
CREATE_LABEL = "agent-may-create"
# A person's word that one ticket's runs prove the repository on another
# architecture (docs/how-it-works.md, "Proving a repository on another
# architecture"): its model jobs go to the wide label. The engine never puts
# it on; a proof never marks the repository.
PROOF_LABEL = "proof:any"
MAX_CREATE_ACTS = 3
# A ticket marked important: when an attempt at it
# failed, the next attempt runs once on GPT through Codex instead of Claude
# (docs/how-it-works.md, "Which model writes"). The engine never puts it on.
IMPORTANT_LABEL = "important"


def trusted_label(events: list[dict], label: str, is_trusted) -> tuple[str, datetime] | None:
    """Who applied `label` so that it is on now, and when, if that was someone
    whose labelling counts: (actor, time), else None.

    The events are replayed in order. A labelling by a trusted actor starts
    the clock; taking the label off stops it. A labelling by anyone else
    changes nothing: it neither starts work nor resets a count.
    """
    current = None
    ordered = sorted((e for e in events if e.get("created_at")), key=lambda e: e["created_at"])
    for event in ordered:
        if (event.get("label") or {}).get("name") != label:
            continue
        if event.get("event") == "unlabeled":
            current = None
        elif event.get("event") == "labeled" and current is None and is_trusted(_login(event, "actor")):
            current = (_login(event, "actor"), markers.parse_time(event["created_at"]))
    return current


def start_epoch(events: list[dict], ready: str, is_trusted, people, stops=(), parked_unblock=None) -> tuple[str, datetime] | None:
    """When the issue's current count of starts began, and who began it:
    (actor, time), else None.

    `trusted_label` for the start label, and one thing more: while that
    label stays on, a person in `people` (allowed_actors) taking one of
    `stops` off (`agent-stuck`, `agent-blocked`) starts a fresh count, with
    every check a fresh labelling gets. So unsticking an issue is one step:
    remove the stuck label. The bot taking a label off counts for nothing,
    and nor does anyone outside `people`. A checked parked clarification's
    matching unblock preserves its epoch through `parked_unblock`."""
    current = None
    applied = {}
    people, stops = set(people or ()), set(stops or ())
    ordered = sorted((e for e in events if e.get("created_at")), key=lambda e: e["created_at"])
    for event in ordered:
        name = (event.get("label") or {}).get("name")
        if name == ready:
            if event.get("event") == "unlabeled":
                current = None
                applied.clear()
            elif event.get("event") == "labeled" and current is None and is_trusted(_login(event, "actor")):
                current = (_login(event, "actor"), markers.parse_time(event["created_at"]))
                applied.clear()
        elif name in stops:
            if event.get("event") == "labeled":
                applied[name] = event
            elif event.get("event") == "unlabeled":
                blocked = applied.pop(name, None)
                if current is not None and _login(event, "actor") in people:
                    if not (parked_unblock and blocked and parked_unblock(current[1], blocked, event)):
                        current = (_login(event, "actor"), markers.parse_time(event["created_at"]))
    return current


# How long after a failed run of a once-a-day job the next try may start (docs/schedules.md, "When a job is due").
RETRY_AFTER_FAILURE = timedelta(minutes=30)
# Changed files a builder's trail lists (the hand-off ladder, agentlib/ladder.py), then how many more.
LADDER_FILES = 30
# Pages of the day's schedule runs a late run is weighed against (docs/schedules.md, "A late run").
LATE_RUN_PAGES = 5
MERGEABLE_REREADS = (2, 4)              # seconds before each re-read of a pull request GitHub had not worked out yet
SCHEDULE_DAY_PAGES = 5                # today's schedule runs, read whole (at most 500)
_RUN_LINK = re.compile(r"/actions/runs/([0-9]{1,15})\)")


def _digest_run(issue: dict) -> int | None:
    """The run a digest names in its last line ("[Run](…/actions/runs/<id>)"), or None."""
    found = _RUN_LINK.findall(str(issue.get("body") or ""))
    return int(found[-1]) if found else None

class _Planner(sizeplan.SizeChecks, keepplan.KeepCards, unstickplan.Unsticking, stallplan.Stalls):
    # What each phase of `run` cost (agentlib/plancost.py): timed and
    # counted, never read by a decision. build_plan sets the tick's clock.
    clock = plancost.NULL

    def __init__(self, cfg: Config, gh, now: datetime, account_count: int, schedule_list, lead: dict | None = None, plane: dict | None = None,
                 tickets: dict | None = None, ghosts: "ghosts_mod.Registry | None" = None, ghost_policy: dict | None = None, choices=None,
                 lanes: "lanes_mod.Lanes | None" = None, desk: dict | None = None, events: dict | None = None, questions=None):
        self.cfg, self.gh, self.now = cfg, gh, now.astimezone(timezone.utc)
        self.scope_reads = scopeplan.Reads(gh, cfg)
        # GitHub itself down (agentlib/ghstatus.py): the reason, or ''. While
        # it is set nothing starts and nothing is marked stale or stuck; set by build_plan.
        self.outage = ""
        # The questions its ghosts' runs asked that were settled lately, from
        # the session store through the broker (scripts/tickets_tick.py
        # `fetch_questions`; docs/how-it-works.md, "A parked run"): states only.
        self.questions = parking.parse(questions)
        self.parked_lines: list[dict] = []
        # What the tick fetched for the events its jobs start on (scripts/tickets_tick.py
        # `fetch_events`): the tracker index and the admin reads' fingerprints, or None.
        self.events_input = events if isinstance(events, dict) else None
        self.event_lines: list[dict] = []
        self._event_pulls: dict = {}
        self._event_releases: dict = {}
        # Which lane each run asks for (agentlib/lanes.py): without
        # AGENT_LANE_AMD64, `runners.lane` and `runners.public` as always.
        self.lanes = lanes or lanes_mod.of(cfg)
        # The choices people made on cards, from the session store through
        # the broker (agentlib/choices.py), and what the tick tells the store
        # of the ones it refused or carried out before.
        self.choices = choices_mod.parse(choices)
        self.choice_outcomes: list[dict] = []
        self.choice_lines: list[dict] = []
        # The lead's decisions on routine proposals (the Triage ledger), and
        # the proposals that wait for it (for the status feed, which the lead
        # reads).
        self.triage_lines: list[dict] = []
        self.lane_lines: list[dict] = []
        self.lead_queue: list[dict] = []
        # The lead's accepts and declines of the last two days, by the number
        # the owner knows each proposal under (the session store's digest).
        self.triage_decisions: list[dict] = []
        # The size check (agentlib/sizeplan.py): the Split ledger's lines,
        # the tickets the lead is asked to check, its answers this tick.
        self.size_init()
        # The card keeper (agentlib/keepplan.py): the Keeper ledger, the
        # lead's readings, the cards it is asked to read.
        self.keep_init()
        # The day's allowances the system reached, for the founders' channel (session_tick: `keeper.notice`).
        self.notices: list[dict] = []
        # The watchdog (agentlib/watchdog.py): the earlier ticks' numbers from their Plan cost lines
        # (set by build_plan), what grooming did this tick, and the stuck tickets' last change.
        self.watch_history: list = []
        self.groom_open: int | None = None
        self.groom_promoted = 0
        self.groom_counts: dict = {}
        # The owner's asks that wait in the backlog, and why they were not promoted (the watchdog's `asked`, `askwhy`).
        self.groom_asked: int | None = None
        self.groom_asked_counts: dict = {}
        self.stuck_updated: list = []
        # The lead's moves on stopped tickets (agentlib/unstickplan.py).
        self.unstick_init()
        # Work that stalls (agentlib/stallplan.py): the Stalls ledger, what the stall pass did this tick.
        self.stall_init()
        # Who wears each session (agentlib/ghosts.py): display data the
        # planner writes into the start lines. None: no ghosts this tick.
        # Nothing below decides by a ghost.
        self.ghosts = ghosts
        self.tenant = ghosts_mod.tenant_slug(cfg.business)
        self.plan_ghosts: dict[str, dict] = {}
        self._busy_ghosts: set[str] | None = None
        # Per ticket source (agentlib/trackers.py), by kind: the ready items
        # the tick fetched (broker.py `PlaneDesk.items`, linear.py
        # `LinearDesk.items`), or None: none could be fetched, or there is
        # no such tracker. `plane` is the same as tickets={"plane": ...}.
        self.docs = {source.kind: None for source in trackers.SOURCES}
        self.docs.update({kind: doc for kind, doc in (tickets or {}).items() if kind in self.docs})
        if plane is not None:
            self.docs["plane"] = plane
        # The tracker's web address for links: business.yml's, else what the broker said.
        self.web = {kind: trackers.web_of(doc) for kind, doc in self.docs.items()}
        # Each source's ledger lines, the updates the tick sends it, and the
        # ready items left alone this tick and why (for the job summary).
        self.ticket_lines: dict[str, list[dict]] = {source.kind: [] for source in trackers.SOURCES}
        self.groom_drafts: list[dict] = []
        # The lead's "Done when" lines this tick, by item id: every request
        # for it, oldest first (`decide_words`); the lines appended this tick
        # (`groom` reads them); the items whose line the lead is asked to
        # write (the feed's `for_words`).
        self.words_requests: dict[str, list[dict]] = {}
        self.words_added: dict[str, str] = {}
        self.groom_words: list[dict] = []
        # The lead's parts of items that name several repositories, the same
        # way: every request by item id (`decide_parts`), the items split this
        # tick, and the items the lead is asked to split (the feed's `for_parts`).
        self.parts_requests: dict[str, list[dict]] = {}
        self.parts_filed: set = set()
        self.groom_parts: list[dict] = []
        # What the lead's grooming and its "Done when" lines did this tick, or
        # the one reason they did not run: printed in the tick's log every
        # run (scripts/plan.py), never only in the job summary.
        self.groom_report: list[str] = []
        # `waits-on:` lines (Planner.waits_met): each answered once a tick;
        # what the coordinator's lane waits on, and what went back to the ghosts.
        self._waits_cache: dict = {}
        self._waits_calls = WAITS_CALLS
        # Merged changes in Shipping (agentlib/shipping.py): each one's stage,
        # once a tick, by (repo, pull request); `shipping` lists them for the
        # status feed (docs/status-feed.md), a display: nothing decides by it.
        self._shipping_budget = shipping_mod.Budget(SHIPPING_CALLS)
        self._shipping_memo: dict = {}
        self._shipping_of: dict = {}
        self.shipping: list[dict] = []
        self._relations_left = RELATIONS_PER_TICK
        self.waiting_on: list[dict] = []
        self.readied: list[str] = []
        self.lane_read = 0
        self.ticket_updates: dict[str, list[dict]] = {source.kind: [] for source in trackers.SOURCES}
        self.ticket_notes: dict[str, list[dict]] = {source.kind: [] for source in trackers.SOURCES}
        # The ghost wearing each followed item's work, by the item's id (the
        # Runs ledger's start line): for the tracker hub's mirror only, a
        # display (docs/hub.md); nothing decides from it.
        self.ticket_ghosts: dict[str, dict] = {source.kind: {} for source in trackers.SOURCES}
        # Each tracker's items the ghosts took, by the item's id: its
        # reference (`ENG-1911`), from the ledger lines that count; the
        # session step names a hub mirror's Linear ticket by it.
        self.ticket_refs: dict[str, dict] = {source.kind: {} for source in trackers.SOURCES}
        # The lead's pending requests and what decides them: {requests,
        # policy (or None), policy_error, autostart}. None: nothing to decide.
        self.lead = lead or {}
        self.lead_lines: list[dict] = []
        self.lead_results: list[dict] = []
        # The Tracker ledger (agentlib/trackeritems.py): the items the tick
        # created or is creating in the company's tracker, and the ones it
        # sends again this tick (`tracker_resend`).
        self.tracker_lines: list[dict] = []
        self._call_keys: set | None = None
        # VECTOR's desk's tickets while the call is on (broker/desktickets.py),
        # and what the tick tells the broker became of each.
        self.desk_in = desk if isinstance(desk, dict) else None
        self.desk_results: list = []
        # The event bus's tickets for alerts (broker/eventtickets.py; docs/
        # events.md), set by build_plan, and what the tick tells the broker
        # became of each and of their incidents' closes.
        self.event_in: dict | None = None
        self.event_results: list = []
        # VECTOR's desk's calls that ended lately (`desk_calls`).
        self._desk_calls: list | None = None
        # The Admin proposals ledger (agentlib/adminrequests.py).
        self.admin_lines: list[dict] = []
        # The Acts ledger (agentlib/actrequests.py): what the tick asked the
        # business's own product to make.
        self.act_lines: list[dict] = []
        # The Experiments ledger (agentlib/experiments.py): the experiments job's outcomes, by ticket and version.
        self.experiment_lines: list[dict] = []
        self.tracker_resend: list[dict] = []
        self.tracker_notes: list[str] = []
        # The tickets the ghosts proposed (agentlib/ghosttickets.py): the
        # Reviews ledger's comments (their request lines), the Ghost tickets
        # ledger's lines, and what was left alone this tick and why.
        self.review_comments: list[dict] = []
        self.ghost_lines: list[dict] = []
        self.ghost_notes: list[str] = []
        # Messages between ghosts (agentlib/ghostmessages.py): the Messages
        # ledger's lines, the notes for the receivers' mailboxes this tick
        # (scripts/tickets_tick.py sends them), and what was left alone.
        self.message_lines: list[dict] = []
        self.message_notes_out: list[dict] = []
        self.message_skips: list[str] = []
        # What decides whether a ghost's ticket starts by itself: {policy (or
        # None), autostart}. None: every ghost's ticket is a proposal.
        self.ghost_policy = ghost_policy or {}
        self._digests: list[dict] | None = None
        self.open_issues: dict[str, dict[int, dict]] = {}
        # Repositories whose open issues could not be listed this tick.
        self.unlisted: set[str] = set()
        self.account_count = max(0, int(account_count))
        self.schedule_list = list(schedule_list)
        self.actions: list[dict] = []
        self.waiting: list[dict] = []
        # The owner's line on the tracker (groom.plane_line), '' when grooming did not run.
        self.plane_line = ""
        # What became of each ready tracker item this tick (`take_count`), and projects.yml's words, read once.
        self.take_counts: dict = {}
        self._repo_words = None
        # The next start's sandbox size after a stop out of memory its comment said (lane_hold).
        self.env_bigger: dict = {}
        # Starts held this tick for want of an account (`dispatch_work`).
        self.account_held: set = set()
        self.warnings: list[str] = []
        self.schedule_report: list[dict] = []
        self.excluded: list[dict] = []
        self.included: list[dict] = []
        # Trial repositories (business.yml `scope.trial_repos`): never in
        # `included`, so no job but a ticket's own run sees them; their waits
        # are kept apart from the business's (`trial_waiting`).
        self.trial: list[dict] = []
        self.trial_waiting: list[dict] = []
        # A trial ticket's start label (its time, its epoch), and its place in
        # this tick's line of ready tickets with how many of them started.
        self.trial_labelled: dict[tuple, tuple] = {}
        self.trial_ahead: dict[tuple, int] = {}
        self.active_work: set[tuple[str, int]] = set()
        # Work runs in flight per shell set (`shell_busy`), counted once a tick, then kept up to date by each start.
        self._shell_busy: dict | None = None
        self.active_review: set[tuple[str, int, str]] = set()
        self.review_runs: dict[tuple[str, int, str], int] = {}
        # Review runs that ended in failure, newest first, by (repo, pr, sha):
        # where a verdict GitHub's rate limit kept from being written is
        # looked for (`kept_verdict`).
        self.failed_reviews: dict[tuple[str, int, str], list[dict]] = {}
        self.review_start_lines: list[dict] = []
        self.work_runs: dict[tuple[str, int], list[datetime]] = {}
        self.active_schedules: set[str] = set()
        # Every work, review and scheduled run GitHub listed as not finished:
        # (kind, repository or job id, GitHub's status), for the fleet's
        # runner sets (`fleet_report`). Display only.
        self.open_runs: list[tuple[str, str, str]] = []
        # The control repo's schedule runs of the last day, read once a tick when a late run is weighed.
        self.late_runs: list | bool | None = None
        # Model trials in progress (`schedule <id> (trial)`): each calls the
        # lab's model, so each counts in the order of our own load.
        self.active_trials = 0
        # Scheduled runs this tick started, and how many of them on the lab's model.
        self.started_schedules = 0
        self.started_local = 0
        self.last_account = 0
        self.limited: dict[int, datetime] = {}
        self.limited_until: dict[int, datetime] = {}
        # The broker's holds on Claude accounts ({account: until}; scripts/
        # plan.py `account_holds`): an account another business, or this
        # one, found at its limit. None from a broker without holds.
        self.holds_in: dict[int, datetime] | None = None
        self.held: dict[int, datetime] = {}
        self.reports: list[dict] = []
        # The latest usage line per account whose window has not reset:
        # {account: {window, utilization, resets_at, run, written}}.
        self.usage: dict[int, dict] = {}
        # Every usage line of each account's current window, oldest first: its
        # pace, for the order in which scheduled jobs take Claude.
        self.usage_history: dict[int, list] = {}
        # Each account's latest five-hour reading, and what the order said of each account this tick.
        self.usage_five: dict[int, dict] = {}
        self.claude_reasons: dict[int, str] = {}
        # Why each account took no new start this tick (`account_room`).
        self.account_reasons: dict[int, str] = {}
        # Why the last writer_for chose its family: words for the start's
        # reason, and the code for the start line's `why=` (WHY_CODES).
        self.choice = ""
        self.choice_code = ""
        # A ghost's coding run found no account this tick: scheduled jobs then
        # leave Claude to it (docs/schedules.md, "Claude, in order").
        self.coding_waits = False
        # When the GPT plan's limit lifts, from account 0's limit lines (None: GPT has room).
        self.gpt_until = None
        # Scheduled runs this tick put on each account, so two in one tick are counted.
        self.scheduled_claude: dict[int, int] = {}
        self.last_schedule_account = 0
        self.slots = 0
        self.cap = cfg.start_cap
        self.control_branch = "main"
        self.run_lines: list[dict] = []
        self.merged_lines: list[dict] = []
        self.review_lines: list[markers.ReviewEntry] = []
        self._verdict_scopes = {}
        # Kept work (markers.kept_entries): attempts whose fix rounds ran out, kept to be carried on.
        self.kept_lines: list[dict] = []
        self._run_cache: dict[int, dict | None] = {}
        # The runs this tick's own run list answered, not yet counted (KEPT_COUNTS `listed`).
        self._listed: set = set()
        self._tickets: dict[tuple[str, int], int] | None = None
        # For the status feed (agentlib/feed.py); no decision reads these.
        self.seen: list[dict] = []
        self.pull_facts: dict[tuple[str, int], dict] = {}
        # The agents' open pull request for an issue, for the trackers: (repo, issue) -> {pr, delivered}.
        self.plane_pulls: dict[tuple[str, int], dict] = {}

    # The Plane names of the code before Linear (tests and readers use them).
    @property
    def plane_lines(self) -> list[dict]:
        return self.ticket_lines["plane"]

    @property
    def plane_updates(self) -> list[dict]:
        return self.ticket_updates["plane"]

    @property
    def plane_notes(self) -> list[dict]:
        return self.ticket_notes["plane"]

    # ------------------------------------------------------------ helpers

    @property
    def org(self) -> str:
        return self.cfg.org

    @property
    def control(self) -> str:
        return self.cfg.control_repo

    def wait(self, repo: str, number: int | None, kind: str, why: str):
        # A trial repository's wait never counts as the business's (the Waits
        # ledger, the status feed): it is reported on its own.
        # `rule`: the planner's rule that holds it, the method that decided
        # the wait, for the Waits ledger; never the words of why.
        rule = sys._getframe(1).f_code.co_name.lstrip("_")[:40]
        (self.trial_waiting if self.cfg.is_trial(repo or "") else self.waiting).append({"repo": repo, "number": number, "kind": kind, "why": why,
                                                                                         "rule": rule})

    def act(self, type_: str, why: str, **fields):
        if type_ in ("work", "review", "merge") and fields.get("repo") and fields.get("issue"):
            try:
                _, active_scope = self.verdict_scope(fields["repo"], fields["issue"])
                if type_ == "work" and active_scope is not None and active_scope.reconciliation:
                    raise effectivescope.ScopeError("the reconciliation authorizes review of the existing head only")
            except (effectivescope.ScopeError, GitHubError) as error:
                self.wait(fields["repo"], fields.get("pr") or fields["issue"], "scope", f"acceptance scope held: {error}")
                return
        self.actions.append({"type": type_, **fields, "why": why})

    def run_ok(self, run_id: int, files: tuple, match=None, at: datetime | None = None) -> bool:
        """Was this ledger line written by a run of one of our own workflows,
        on the default branch, started by the schedule or a dispatch, and (for
        runs with inputs) for the thing the line is about? A line by
        github-actions[bot] alone proves little: any workflow file on any
        branch of this repository can write as that account.

        With `at` (when GitHub says the line was written), the line must also
        fall inside the run's lifetime: naming some old run that fits is not
        enough."""
        if not run_id:
            return False
        if run_id not in self._run_cache:
            self._run_cache[run_id] = self.gh.workflow_run(self.org, self.control, run_id)
        elif run_id in self._listed:
            # Answered by this tick's own list of its newest runs: counted once, beside the store's and GitHub's.
            self._listed.discard(run_id)
            github_mod.KEPT_COUNTS["listed"] = github_mod.KEPT_COUNTS.get("listed", 0) + 1
        # The same check a started run makes of its own start line (agentlib/starts.py).
        return starts.checked_run(self.gh, self.org, self.control, run_id, self._run_cache[run_id], files,
                                  self.control_branch, at=at, match=match)

    def item(self, repo: str, issue: int, epoch: str) -> markers.WorkItem:
        """What the run ledger says about this issue since its label went on,
        from lines whose writing run checks out."""
        lines = []
        for line in self.run_lines:
            if line["repo"] != repo or line["issue"] != issue or line["epoch"] != epoch:
                continue
            if line["kind"] == "refund" and line.get("parked"):
                # The tick's refund of a parked attempt: by a tick run, and for
                # a parked line of this work that checks out (`parked_line`).
                ok = self.run_ok(line["run"], ("tick.yml",), at=line["at"]) and self.parked_line(repo, issue, epoch, line["parked"]) is not None
            elif line["kind"] in ("handover", "round", "refund") or (line["kind"] == "cancel" and line.get("round")):
                ok = self.run_ok(line["run"], ("work.yml",), lambda p: p["kind"] == "work" and p["repo"] == repo and p["issue"] == issue, at=line["at"])
            else:
                ok = self.run_ok(line["run"], ("tick.yml",), at=line["at"])
            if ok:
                lines.append(line)
        return markers.WorkItem(lines)

    def continued_runs(self, repo: str, issue: int) -> set[int]:
        """The work runs for an issue that started a fix round of their own
        attempt (a `round` line in the run ledger, written by that very
        run): their gate's request for changes was answered inside the
        attempt, by the next round, and is not an attempt the reviewer
        turned down. A round whose dispatch failed was taken back by a
        cancel line of the same run (`markers.live_rounds`), and then the
        rejection counts."""
        def ok(line):
            return line["run"] and self.run_ok(line["run"], ("work.yml",), lambda p: p["kind"] == "work" and p["repo"] == repo and p["issue"] == issue, at=line["at"])

        mine = [line for line in self.run_lines if line["repo"] == repo and line["issue"] == issue and line["kind"] in ("round", "cancel") and ok(line)]
        return {line["run"] for line in markers.live_rounds(mine)}

    def grant_for(self, name: str, number: int, epoch: str, item: dict, labeled_at) -> dict | None:
        """A grant of the tick's (agentlib/grants.py; rule 4 of the stopped
        tickets, 1 Dec 2026) for this ticket's next attempt, or None: the
        newest check refusal since the labelling refused a test
        configuration file the code may open, the ticket's own text names
        that exact file, a member wrote that text, and it was not granted
        for this labelling already (then the second refusal goes on as
        before, to a person), at most MAX_PER_ISSUE a labelling."""
        refused = [e for e in self.verdicts(name, number) if e.error == "checks" and (e.at is None or labeled_at is None or e.at >= labeled_at)]
        path = grants_mod.refused_path(refused[-1].reasons) if refused else ""
        if not path or grants_mod.grantable(path, name, self.control):
            return None
        mine = [g for g in getattr(self, "grant_lines", []) if g["repo"] == name and g["issue"] == number and g["epoch"] == epoch and self.lead_line_ok(g)]
        if any(g["path"] == path for g in mine) or len(mine) >= grants_mod.MAX_PER_ISSUE:
            return None
        if not grants_mod.names(item.get("body") or "", path) or not self.member_wrote(name, number, item):
            return None
        return {"path": path, "why": f"a check refused {path}; the ticket's own text, written by a member, names it"}

    def experiment_hold(self, name: str, number: int, item: dict) -> bool:
        """An experiment ticket of this repository (its text carries an
        `## Experiment` block: a scout's idea as a change to a prompt, scored
        on the replay suite) waits until the experiments job's line for its
        version says kept. True when held. Lines count only from a
        schedule.yml run of ours."""
        if name != self.control:
            return False
        found = experiments_mod.parse(item.get("body") or "")
        if found is None:
            return False
        version = experiments_mod.fingerprint(found)
        trusted = [line for line in self.experiment_lines if self.run_ok(line["run"], ("schedule.yml",), at=line["at"])]
        outcome = experiments_mod.kept_for(trusted, name, number, version)
        if outcome == "kept":
            return False
        self.wait(name, number, "experiment", "dropped on the replay suite (its scorecard is on the ticket)" if outcome == "dropped"
                  else "an experiment: it starts once the experiments job has scored it on the replay suite and kept it")
        return True

    def preflight_hold(self, repo: dict, item: dict, number: int, epoch: str, labeled_at, starts: int) -> bool:
        """Hold a ticket the rules are certain to refuse (agentlib/preflight.py;
        decided 2026-12-01): before its first start, a protected file its own
        text names that no counted `agent-may-edit:` line opens; after a run
        the checks refused for such a file, any further start of the same
        labelling, unless the tick grants that file itself (`grant_for`). It
        waits as `needs-file` with one comment, said once per labelling and
        file. True when held."""
        name = repo["name"]
        after = starts > 0
        sibling = 0
        if not after:
            if self.unstick_rescoped(name, number):
                # VECTOR's latest trusted issue decision narrowed it: its old text still names the file,
                # but the start goes ahead; the checks still judge it.
                return self.preflight_size(repo, item, number, epoch, labeled_at)
            found = preflight.named(item.get("body") or "", name, self.control, lambda path: bool(self.on_default(name, path)))
            if not found:
                found, sibling = self.preflight_sibling(name, number, item)
            if not found:
                return self.preflight_size(repo, item, number, epoch, labeled_at)
        else:
            refused = [e for e in self.verdicts(name, number) if e.error == "checks" and (labeled_at is None or e.at is None or e.at >= labeled_at)]
            paths = preflight.refused_paths(refused[-1].reasons) if refused else []
            if not paths or self.grant_for(name, number, epoch, item, labeled_at) is not None:
                return False
            # A file the tick already granted for this labelling is open to the next attempt.
            granted = {g["path"] for g in getattr(self, "grant_lines", []) if g["repo"] == name and g["issue"] == number and g["epoch"] == epoch
                       and self.lead_line_ok(g)}
            paths = [p for p in paths if p not in granted]
            if not paths:
                return False
            found = []
            for path in paths:
                why, openable = preflight.guarded(path, name, self.control)
                found.append({"path": path, "why": why or "the checks refused it as read-only", "openable": openable if why else True})
        if not found:
            return False
        if any(b["openable"] for b in found):
            try:
                task_now = tasks.read(self.gh, self.cfg, name, item, labeled_at, self.tracker_vouch(name, number))
            except GitHubError as error:
                self.warnings.append(f"{name}#{number}: could not read which files its ticket opens ({error.status}); not held by the pre-flight")
                return False
            opened = list(task_now.opened)
            found = [b for b in found if not (b["openable"] and protected.opted_in(opened, b["path"]))]
            if task_now.behaviour:
                # Its "Done when" names a behaviour change: the run may edit an existing
                # test file by its name, judged apart by the test reviewer; never a gated engine path.
                found = [b for b in found if not (b["openable"] and protected.behaviour_opens(b["path"])
                                                  and not (name.lower() == self.control.lower() and controlpaths.control_gated(b["path"])))]
            if not found:
                return False
        # What a grant opened for this labelling (the tick's, or VECTOR's `open`) is open to the next attempt.
        granted = {g["path"] for g in getattr(self, "grant_lines", []) if g["repo"] == name and g["issue"] == number and g["epoch"] == epoch
                   and self.lead_line_ok(g)}
        found = [b for b in found if b["path"] not in granted]
        if not found:
            return False
        if self.unstick_policy is not None:
            # Decided 2026-12-02 (docs/decisions/20261202-180000-vector-opens-gated-paths-and-tests.md): a file no
            # line opens (a workflow, the control repository's closed list, a file that instructs agents) is a
            # builder's, never the founders' or VECTOR's; a gated engine path or an existing test is VECTOR's to
            # open or re-scope. "Needs you" holds only the founders' list.
            closed = [b for b in found if not b["openable"] or protected.kind(b["path"], "M") == "steering"]
            if closed:
                return self.for_builder(repo, item, number, closed[0], after)
            self.needs_file_holds[(name, number)] = {"path": found[0]["path"], "why": found[0]["why"], "epoch": epoch}
        first = found[0]["path"]
        try:
            comments = self.gh.comments(self.org, name, number)
        except GitHubError:
            comments = None                              # say it on a later tick rather than twice
        if comments is not None and self.preflight_overridden(comments, labeled_at):
            return False
        also = f"; #{sibling}, a ticket of the same kind, was stopped by it" if sibling else ""
        self.wait(name, number, "needs-file", f"{first}: " + found[0]["why"] + ("; the checks refused it in the last run" if after else "") + also)
        mark = preflight.marker(epoch, first)
        said = comments is None or any(_login(c) == self.cfg.bot_login and mark in (c.get("body") or "") for c in comments)
        if not said:
            self.act("note", f"not started: the rules would refuse {first}", repo=name, number=number,
                     comment=preflight.comment_text(found, after, epoch, sibling, vector=self.unstick_policy is not None))
        return True

    def for_builder(self, repo: dict, item: dict, number: int, blocked: dict, after: bool) -> bool:
        """A ticket that needs a file no line opens (decided 2026-12-02): off the
        ghosts' queue (its start label off, `agent-builder` on), onto the
        coordinator's lane as a tracker ticket for a builder, with a comment in
        plain words. Never the founders' and never VECTOR's. True: held."""
        name = repo["name"]
        path, why = blocked["path"], blocked["why"]
        self.wait(name, number, "for-builder", f"{path}: {why}")
        title = f"Builder: {prompts.one_line(item.get('title') or f'{name}#{number}', 100)}"[:120]
        text = (f"{name}#{number} needs {path} changed, and no ghost may change it ({why}). A builder does it, or re-scopes the ticket so it "
                f"does not need that file.{' A run was refused for it already.' if after else ''}")[:trackeritems.MAX_TEXT_CHARS]
        where = trackeritems.target(self.cfg)
        filed = False
        if where is not None:
            kind, project = where
            made = trackeritems.item(f"builder/{name}/{int(number)}", project, title, text, ["for:coordinator", f"repo:{name}"])
            if made is not None:
                filed = True
                self.act("file_tracker_item", f"{name}#{number} needs a file no ghost may change: a builder's", kind=kind, source="coordinator:builder",
                         item=made, repo=self.control, number=0)
        self.act("for_builder", f"{name}#{number} needs {path}, which no ghost may change", repo=name, number=number, path=path,
                 labels=sorted(l for l in _labels(item) if isinstance(l, str)),
                 comment=(f"A builder takes this: it needs `{path}` changed, and no ghost may change it ({why}). It is off the ghosts' queue"
                          + (", and a ticket for a builder is filed on the tracker." if filed else ".")
                          + " A builder does it, or re-scopes it so it does not need that file; then `agent-builder` comes off and `agent-ready` goes on."))
        return True

    def stop_files(self, name: str, number: int) -> list:
        """The protected files a stopped ticket's own last stop names as what
        stopped it (`preflight.stopped_on`: its `agent-may-edit:` lines, a
        check refusal, or a closed file it says is closed), each
        {path, why, openable}; [] when none, when it is not this tick's turn
        to be read (`stop_turn`), or past BLOCKED_READS tickets a tick."""
        cache = self.__dict__.setdefault("_blocked_words", {})
        if (name, number) not in cache:
            turn = getattr(self, "_stop_turn", None)
            if len(cache) >= BLOCKED_READS or (turn is not None and (name, number) not in turn):
                return []
            try:
                stops = [c.get("body") or "" for c in self.gh.comments(self.org, name, number)
                         if _login(c) == self.cfg.bot_login and preflight.is_stop(c.get("body") or "")]
            except GitHubError:
                stops = []
            cache[(name, number)] = stops[-1] if stops else ""
        if not cache[(name, number)]:
            return []
        return preflight.stopped_on(cache[(name, number)], name, self.control, lambda path: bool(self.on_default(name, path)))

    def stop_turn(self, issues: list) -> None:
        """Read after the last completed plan's cursor, independent of time.

        Without a usable kept artifact this starts at the first ticket;
        fairness across ticks requires that the artifact is carried forward.
        """
        marks = {self.cfg.label("stuck"), self.cfg.label("blocked")}
        stopped = sorted({(repo["name"], item["number"]) for repo, item in issues if marks & _labels(item)})
        kept = getattr(self.gh, "kept", None)
        rotation = kept.stops if kept is not None else stopturn.Rotation()
        self._stop_turn = set(rotation.select(stopped, BLOCKED_READS))

    def hold_for_file(self, name: str, number: int, epoch: str) -> dict | None:
        """A stopped ticket whose stop asks for a file a grant may open (a
        gated engine path or an existing test): held as `needs_file`, so
        VECTOR is offered `open` or `narrow` for it, as for the pre-flight's
        holds (decision 20261202-180000). Until 2 Dec 2026 such a stop was
        offered only rule, narrow or drop: 13 blocked and stuck tickets
        waited for a file no move could open. None when there is no such
        file, or every one is granted for this labelling already."""
        granted = {g["path"] for g in getattr(self, "grant_lines", []) if g["repo"] == name and g["issue"] == number and g["epoch"] == epoch
                   and self.lead_line_ok(g)}
        found = next((b for b in self.stop_files(name, number) if b["openable"] and b["path"] not in granted), None)
        if found is None:
            return None
        self.needs_file_holds[(name, number)] = {"path": found["path"], "why": found["why"], "epoch": epoch}
        self.wait(name, number, "needs-file", f"{found['path']}: {found['why']}; its last run stopped for it, and VECTOR opens it or narrows the ticket")
        return found

    def blocked_on_closed(self, name: str, number: int) -> dict | None:
        """The closed file a blocked ticket's own stop names as what stopped
        it ({path, why, openable: False}), or None: its last stop handoff,
        read at most BLOCKED_READS tickets a tick, in turn (`stop_turn`; `preflight.stopped_on`,
        which counts a file the stop says is closed, or asks a builder for,
        only when the closed list holds it). A file a line could open stays
        VECTOR's (its `needs_file` turn)."""
        return next((b for b in self.stop_files(name, number) if not b["openable"]), None)

    def preflight_overridden(self, comments: list[dict], labeled_at) -> bool:
        """Did a person on the allowed list say `agent-preflight: start` in a
        comment since the label went on? Then the pre-flight does not hold
        this labelling: the person judged the hold wrong, and the work run's
        checks still judge the change."""
        allowed = set(self.cfg.allowed_actors)
        for comment in comments:
            if _login(comment) not in allowed or not preflight.overrides(comment.get("body") or ""):
                continue
            try:
                if labeled_at is None or markers.parse_time(comment["created_at"]) >= labeled_at:
                    return True
            except (KeyError, ValueError, TypeError):
                continue
        return False

    def preflight_size(self, repo: dict, item: dict, number: int, epoch: str, labeled_at=None) -> bool:
        """Hold a new labelling of a ticket whose run in an earlier labelling
        was refused as too large, when its text and title are unchanged since
        and no allowed person has commented on it since (agentlib/preflight.py;
        such a comment is the change that makes it another attempt):
        the same text is the same attempt. It waits
        as `needs-split` with one comment that carries the refused run's
        lines per file. Only a ticket with starts in an earlier labelling
        is read (its comments and edits), at most PREFLIGHT_READS a tick.
        True when held."""
        name = repo["name"]
        if not any(line["repo"] == name and line["issue"] == number and line["kind"] == "start" and line["epoch"] != epoch for line in self.run_lines):
            return False
        reads = self.__dict__.setdefault("_preflight_size_reads", [0])
        if reads[0] >= PREFLIGHT_READS:
            return False
        reads[0] += 1
        try:
            everything = self.gh.comments(self.org, name, number)
            if self.preflight_overridden(everything, labeled_at):
                return False
            comments = [c for c in everything if _login(c) == self.cfg.bot_login]
            refused = [c for c in comments if preflight.is_too_large(c.get("body") or "")]
            if not refused:
                return False
            at = markers.parse_time(refused[-1]["created_at"])
            if any(markers.parse_time(edit["at"]) > at for edit in self.gh.issue_edits(self.org, name, number) if edit.get("at")):
                return False
            # A decision an allowed person recorded on the ticket after the too-large record
            #: what the next attempt does differs, so it is not the same attempt.
            people = {actor for actor in self.cfg.allowed_actors if actor != self.cfg.bot_login}
            if any(_login(c) in people and c.get("created_at") and markers.parse_time(c["created_at"]) > at
                   and (c.get("body") or "").strip() and "<!-- agent-" not in (c.get("body") or "") for c in everything):
                return False
            if any(e.get("event") == "renamed" and e.get("created_at") and markers.parse_time(e["created_at"]) > at
                   for e in self.gh.issue_events(self.org, name, number)):
                return False
        except (GitHubError, ValueError, TypeError, KeyError) as error:
            self.warnings.append(f"{name}#{number}: could not read its last too-large record ({getattr(error, 'status', error)}); not held by the pre-flight")
            return False
        record = refused[-1].get("body") or ""
        self.wait(name, number, "needs-split", preflight.size_line(record))
        mark = preflight.marker(epoch, "size")
        if not any(mark in (c.get("body") or "") for c in comments):
            self.act("note", "not started: its last run was too large and its text is unchanged", repo=name, number=number,
                     comment=preflight.size_comment(record, epoch, self.cfg.label("ready")))
        return True

    def preflight_sibling(self, name: str, number: int, item: dict) -> tuple[list, int]:
        """A ticket of the same kind (`preflight.shape` of its title) in the
        same repository that stopped on a protected file (blocked or stuck,
        its last word naming the file): this one will need that file too.
        ([{path, why, openable}], that ticket's number), or ([], 0). The
        stopped tickets' last words are read at most PREFLIGHT_READS a tick,
        each once.

        The hold lapses by itself when its reason is gone: a file that a
        commit on the default branch touched since the sibling's stop no
        longer counts, and a ticket of the same kind closed as done since
        then (it merged, so the kind can be done) ends the hold. When that
        cannot be read, nothing is held: the pre-flight holds only what is
        certain."""
        mine = preflight.shape(item.get("title") or "")
        if not mine:
            return [], 0
        stopped = {self.cfg.label("blocked"), self.cfg.label("stuck")}
        cache = self.__dict__.setdefault("_preflight_words", {})
        for other, issue in sorted((self.open_issues.get(name) or {}).items()):
            if other == number or not stopped & _labels(issue) or preflight.shape(issue.get("title") or "") != mine:
                continue
            if (name, other) not in cache:
                if len(cache) >= PREFLIGHT_READS:
                    return [], 0
                try:
                    words = [(c.get("body") or "", c.get("created_at") or "") for c in self.gh.comments(self.org, name, other) if _login(c) == self.cfg.bot_login]
                except GitHubError:
                    words = []
                cache[(name, other)] = words[-3:]
            for text, at in reversed(cache[(name, other)]):
                if not preflight.is_stop(text):
                    continue
                found = preflight.stopped_on(text, name, self.control, lambda path: bool(self.on_default(name, path)))
                if not found:
                    continue
                if not at or self.preflight_kind_done(name, mine, at):
                    break
                try:
                    found = [b for b in found if not self.gh.path_changed_since(self.org, name, b["path"], at)]
                except GitHubError:
                    found = []
                if found:
                    return found, other
                break
        return [], 0

    def preflight_kind_done(self, name: str, shape: str, since: str) -> bool:
        """Was a ticket of this kind (`preflight.shape`) in `name` closed as
        done since `since`? Unreadable is yes (no hold)."""
        cache = self.__dict__.setdefault("_preflight_closed", {})
        if (name, since) not in cache:
            try:
                cache[(name, since)] = [i for i in self.gh.closed_issues(self.org, name, since) if i.get("reason") == "completed"]
            except GitHubError:
                cache[(name, since)] = None
        closed = cache[(name, since)]
        return closed is None or any(preflight.shape(i.get("title") or "") == shape for i in closed)

    def member_wrote(self, name: str, number: int, item: dict) -> bool:
        """Did a member write the ticket's text: a person in allowed_actors
        opened it and only such people edited it, or the bot opened it for a
        tracker item whose description members wrote (its ledger line says
        so) and only the bot or such people edited it (agentlib/task.py's
        rules (a) and (c)). Never a ghost's own proposal or split."""
        allowed = set(self.cfg.allowed_actors)
        try:
            trust = self.gh.issue_trust(self.org, name, number)
        except GitHubError:
            return False
        author = _login(item)
        if author in allowed and trust["author"] == author and all(editor in allowed for editor in trust["editors"]):
            return True
        bot = self.cfg.bot_login
        return bool(author == bot and self.tracker_vouch(name, number) and trust["author"] in (bot, bot.removesuffix("[bot]"))
                    and all(editor in allowed or editor in (bot, bot.removesuffix("[bot]")) for editor in trust["editors"]))

    def verdict_scope(self, repo: str, issue: int) -> tuple[dict, effectivescope.Scope | None]:
        key = (repo, issue)
        if key not in self._verdict_scopes:
            try:
                inputs, scope = {}, None
                if effectivescope.has_narrowing(self.scope_reads, self.cfg, repo, issue):
                    found = self.started_at(repo, issue, self.gh.issue_events(self.org, repo, issue))
                    since = found[1] if found else None
                    epoch = markers.epoch_of(since) if since else "0"
                    open_pulls = self.gh.pulls_for_branch(self.org, repo, markers.branch_for(issue), state="open")
                    retained = (bool(open_pulls)
                                or self.kept_for(repo, issue, since) is not None or self.parked_for(repo, issue, epoch, since) is not None)
                    if retained:
                        for line in reversed(self.run_lines):
                            if line["repo"] == repo and line["issue"] == issue and line["kind"] == "start" and self.item(repo, issue, line["epoch"]).task:
                                epoch = line["epoch"]
                                since = markers.parse_epoch(epoch)
                                break
                    work = self.item(repo, issue, epoch)
                    if retained and not work.task:
                        raise effectivescope.ScopeError("saved work has no authenticated original attempt epoch")
                    fingerprint = tasks.read(self.gh, self.cfg, repo, self.gh.issue(self.org, repo, issue), since,
                                             self.tracker_vouch(repo, issue)).fingerprint
                    if work.task and fingerprint != work.task:
                        raise effectivescope.ScopeError("the narrowed task no longer matches the work's authenticated start")
                    inputs = {"repo": repo, "issue": issue, "epoch": epoch, "task_hash": fingerprint}
                    if len(open_pulls) == 1:
                        pull = self.gh.pull(self.org, repo, int(open_pulls[0]["number"]))
                        inputs["pr"] = int(pull["number"])
                        scope = effectivescope.resolve_review(self.scope_reads, self.cfg, inputs, (pull.get("head") or {}).get("sha", ""), target=self.gh)
                    else:
                        scope = effectivescope.resolve(self.scope_reads, self.cfg, inputs)
                self._verdict_scopes[key] = (inputs, scope)
            except (effectivescope.ScopeError, GitHubError) as error:
                self._verdict_scopes[key] = error
        result = self._verdict_scopes[key]
        if isinstance(result, (effectivescope.ScopeError, GitHubError)):
            raise result
        return result

    def verdicts(self, repo: str, issue: int) -> list[markers.ReviewEntry]:
        """The reviewer's verdicts for an issue, from lines whose writing run
        was a work run for that issue or a review run for that commit."""
        try:
            _, scope = self.verdict_scope(repo, issue)
        except (effectivescope.ScopeError, GitHubError):
            return []
        out = []
        for entry in self.review_lines:
            if entry.repo != repo or entry.issue != issue:
                continue
            if scope is not None and entry.scope_digest != scope.digest:
                continue
            if scope is None and entry.scope_digest not in ("", "none"):
                continue
            if getattr(entry, "posted", 0):
                # A verdict a review run finished and GitHub's rate limit kept
                # it from writing (agentlib/keptverdict.py): written by a tick
                # run alive at the time, for a review run of that commit.
                if self.run_ok(entry.posted, ("tick.yml",), at=entry.at) and self.run_ok(
                        entry.run, ("review.yml",), lambda p, e=entry: p["kind"] == "review" and p["repo"] == repo and p["sha"] == e.sha):
                    out.append(entry)
                continue
            if self.run_ok(entry.run, ("work.yml", "review.yml"), lambda p, e=entry: (
                (p["kind"] == "work" and p["repo"] == repo and p["issue"] == issue) or (p["kind"] == "review" and p["repo"] == repo and p["sha"] == e.sha)
            ), at=entry.at):
                out.append(entry)
        return out

    def kept_verdict(self, repo: str, number: int, issue: int, sha: str) -> tuple[dict | None, str]:
        """A verdict a review run of exactly this head finished and GitHub's
        rate limit kept it from writing (agentlib/keptverdict.py), to be
        written now: ({run, comment, binding}, '') or (None, why one was not used, or
        ''). The run must have ended in failure, be our own review.yml run
        on the default branch for this repository, pull request and commit,
        and no ledger line may name it yet (written once); its artifact is
        checked whole (`keptverdict.read`)."""
        named = {entry.run for entry in self.review_lines if entry.run}
        refused = ""
        for run in self.failed_reviews.get((repo, number, sha), [])[:keptverdict.MOST_RUNS]:
            run_id = run["id"]
            if run_id in named:
                continue
            if not starts.run_checks_out(run, ("review.yml",), self.control_branch,
                                         match=lambda p: p["kind"] == "review" and p["repo"] == repo and p["pr"] == number and p["sha"] == sha):
                continue
            try:
                artifact = keptverdict.pick(self.gh.run_artifacts(self.org, self.control, run_id))
                if artifact is None:
                    continue
                raw = self.gh.artifact_zip(self.org, self.control, artifact["id"], keptverdict.MAX_BYTES)
            except GitHubError as error:
                refused = f"review run {run_id}'s kept verdict could not be read ({error.status})"
                continue
            saved, why = keptverdict.read(raw, artifact, run_id, repo, number, issue, sha)
            if saved is None:
                refused = f"review run {run_id}'s kept verdict is not used: {why}"
                continue
            binding = saved.binding
            return {"run": run_id, "comment": saved.comment, "binding":
                    {"task_hash": binding.task_hash, "epoch": binding.epoch, "scope_digest": binding.scope_digest} if binding else None}, ""
        return None, refused

    def last_word(self, repo: str, issue: int) -> str:
        """The latest reviewer or check reasons for an issue, for a stuck comment."""
        entries = [e for e in self.verdicts(repo, issue) if not e.mergeable]
        if not entries or not entries[-1].reasons:
            return ""
        return "\n\nThe last word on it:\n" + "\n".join(f"- {reason}" for reason in entries[-1].reasons[:4])

    def filed_tickets(self) -> dict[tuple[str, int], int]:
        """Tickets a schedule filed, from the digests in the control repo."""
        if self._tickets is None:
            self._tickets = {}
            since = markers.iso(self.now - timedelta(days=TICKET_WINDOW_DAYS))
            for issue in runtime.labelled_issues(self.gh, self.org, self.control, self.cfg.label("digest"), "all", since):
                if _login(issue) == ACTIONS_BOT:
                    self._tickets.update(markers.ticket_markers(issue.get("body") or ""))
        return self._tickets

    def handle_admin_proposals(self):
        """A schedule's proposals to its business's admin system (docs/admin.md,
        "Proposing"): from a digest github-actions[bot] opened for a run of
        that schedule (one with `may_propose`), each once by its key, at most
        its `may_propose` a run and adminrequests.MAX_PER_TICK a tick. Act
        writes the ledger line, the tracker step sends it; the broker checks
        every field against the tool's spec and keeps its own daily cap."""
        schedules = {s.id: s for s in self.schedule_list if getattr(s, "may_propose", 0)}
        if not schedules:
            return
        known = {line["key"] for line in self.admin_lines}
        left = adminrequests.MAX_PER_TICK
        for issue in sorted(self.recent_digests(), key=lambda i: (i.get("created_at") or "", i.get("number") or 0)):
            for schedule_id, run, wanted in adminrequests.requests(issue.get("body") or ""):
                schedule = schedules.get(schedule_id)
                if schedule is None:
                    continue
                keys = [adminrequests.key(schedule_id, run, n) for n in range(1, len(wanted) + 1)][:schedule.may_propose]
                if all(k in known for k in keys):
                    continue
                opened = markers.parse_time(issue.get("created_at")) if issue.get("created_at") else None
                if not self.run_ok(run, ("schedule.yml",), lambda p, sid=schedule_id: p["kind"] == "schedule" and p["id"] == sid, at=opened):
                    self.warnings.append(f"digest #{issue.get('number')}: its admin proposals name run {run}, which is not a run of `{schedule_id}`; ignored")
                    continue
                for made, proposal in zip(keys, wanted):
                    if made in known or left <= 0:
                        continue
                    left -= 1
                    known.add(made)
                    self.act("propose_admin", f"the scheduled job `{schedule_id}` proposed it (digest #{issue.get('number')})", key=made, run=run,
                             proposal=proposal, number=issue.get("number"), repo=self.control)

    def handle_acts(self):
        """A schedule's acts through its business's own product (docs/tools.md):
        from a digest github-actions[bot] opened for a run of that schedule
        (one with `may_create`), each once by its key, at most its
        `may_create` a run and actrequests.MAX_PER_TICK a tick, a run's acts
        together (a later one may use what an earlier one made). Act writes
        the ledger line, the tracker step sends it; the broker holds every
        field to the act's limits and every cost to the founders' budget."""
        schedules = {s.id: s for s in self.schedule_list if getattr(s, "may_create", 0)}
        if not schedules:
            return
        known = {line["key"] for line in self.act_lines}
        left = actrequests.MAX_PER_TICK
        for issue in sorted(self.recent_digests(), key=lambda i: (i.get("created_at") or "", i.get("number") or 0)):
            for schedule_id, run, wanted in actrequests.requests(issue.get("body") or ""):
                schedule = schedules.get(schedule_id)
                if schedule is None:
                    continue
                keys = [actrequests.key(schedule_id, run, n) for n in range(1, len(wanted) + 1)][:schedule.may_create]
                fresh = [(made, entry) for made, entry in zip(keys, wanted) if made not in known]
                if not fresh or len(fresh) > left:
                    continue
                opened = markers.parse_time(issue.get("created_at")) if issue.get("created_at") else None
                if not self.run_ok(run, ("schedule.yml",), lambda p, sid=schedule_id: p["kind"] == "schedule" and p["id"] == sid, at=opened):
                    self.warnings.append(f"digest #{issue.get('number')}: its acts name run {run}, which is not a run of `{schedule_id}`; ignored")
                    continue
                for made, entry in fresh:
                    left -= 1
                    known.add(made)
                    self.act("make_act", f"the scheduled job `{schedule_id}` asked for it (digest #{issue.get('number')})", key=made, run=run,
                             entry=entry, number=issue.get("number"), repo=self.control)

    def recent_digests(self) -> list[dict]:
        """The digests of the last two days, opened by github-actions[bot]."""
        if self._digests is None:
            since = markers.iso(self.now - timedelta(days=2))
            # GitHub's REST list can leave a new digest out for hours (one
            # company's on 2026-12-02: its act request was never sent):
            # runtime.labelled_issues adds what GraphQL lists that it does not.
            listed = runtime.labelled_issues(self.gh, self.org, self.control, self.cfg.label("digest"), "all", since)
            self._digests = [issue for issue in listed if _login(issue) == ACTIONS_BOT and (issue.get("created_at") or "") >= since]
        return self._digests

    def call_keys(self) -> set:
        """The keys of the founders' calls' items the system filed in the
        tracker (`meeting/<date>/L0123`), from Tracker ledger lines whose
        tick checks out (agentlib/thread.py `call_of`)."""
        if self._call_keys is None:
            self._call_keys = {line["key"] for line in self.tracker_lines
                               if thread.parse(line["key"]) and self.run_ok(line["run"], ("tick.yml",), at=line["at"])}
        return self._call_keys

    def handle_tracker_items(self):
        """Items for the company's tracker (agentlib/trackeritems.py; docs/
        schedules.md, "Filing to the tracker"):

          * Again: every Tracker ledger line of the last RESEND_HOURS whose
            writing tick checks out is sent again (`tracker_resend`). The
            broker answers `present` for one it made, without asking the
            tracker, and creates one a tick wrote down and died before
            sending: exactly once, whatever step a tick died at.
          * New: each item a `file_to: tracker` schedule's digest asked for
            (a request block its file job wrote) and the ledger does not
            have: `file_tracker_item`, at most MAX_PER_TICK a tick, the rest
            next tick. The digest must be github-actions[bot]'s and name a
            run of that schedule (schedule.yml on the default branch) that
            was alive when the digest was opened; at most `may_file` of a
            run's items count.

        Nothing happens without a tracker in business.yml."""
        where = trackeritems.target(self.cfg)
        if where is None:
            return
        kind, project = where
        cutoff = self.now - timedelta(hours=trackeritems.RESEND_HOURS)
        known = {line["key"] for line in self.tracker_lines}
        for line in self.tracker_lines:
            if line["at"] >= cutoff and self.run_ok(line["run"], ("tick.yml",), at=line["at"]):
                self.tracker_resend.append({"kind": line["kind"], "item": line["item"]})
        schedules = {schedule.id: schedule for schedule in self.schedule_list}
        left = trackeritems.MAX_PER_TICK
        for issue in sorted(self.recent_digests(), key=lambda i: (i.get("created_at") or "", i.get("number") or 0)):
            for schedule_id, run, wanted in trackeritems.requests(issue.get("body") or ""):
                schedule = schedules.get(schedule_id)
                if schedule is None or getattr(schedule, "file_to", "github") != "tracker":
                    self.tracker_notes.append(f"digest #{issue.get('number')}: a tracker request from `{schedule_id}`, which does not file to the tracker; ignored")
                    continue
                # A meeting item's own identity (the call and the line it was
                # said on) is its key, so a rerun never files it twice; a
                # security finding's too (its finding, docs/security-ghost.md),
                # each only from its own kind of job.
                prefix = trackeritems.IDENTITY_PREFIX.get(getattr(schedule, "kind", ""))
                keys = [(entry.get("identity") if prefix and str(entry.get("identity") or "").startswith(prefix) else None)
                        or trackeritems.schedule_key(schedule_id, run, n) for n, entry in enumerate(wanted, 1)]
                if all(key in known for key in keys[:schedule.may_file]):
                    continue
                opened = markers.parse_time(issue.get("created_at")) if issue.get("created_at") else None
                if not self.run_ok(run, ("schedule.yml",), lambda p, sid=schedule_id: p["kind"] == "schedule" and p["id"] == sid, at=opened):
                    self.tracker_notes.append(f"digest #{issue.get('number')}: its tracker request names run {run}, which is not a run of `{schedule_id}`; ignored")
                    continue
                for key, entry in list(zip(keys, wanted))[:schedule.may_file]:
                    if key in known:
                        continue
                    if left <= 0:
                        self.tracker_notes.append(f"{key}: waits for the next tick (at most {trackeritems.MAX_PER_TICK} new items a tick)")
                        continue
                    assignee = self.cfg.tracker_name(entry["assignee"], kind) if entry["assignee"] else ""
                    labels, fields = self.hold_to_catalog(kind, project, key, entry["labels"], entry.get("fields") or {})
                    # Its document to a broker that renders one, "Who raised it"
                    # naming the digest it came from (docs/ticket-style.md).
                    doc = None
                    if entry.get("doc") and "doc" in ((self.docs.get(kind) or {}).get("renders") or []):
                        who = ticketstyle.who_raised({"source": "schedule", "schedule": getattr(schedule, "name", schedule_id)},
                                                     {"repo": self.control, "issue": int(issue.get("number") or 0)})
                        doc = {"sections": [dict(s, text=who) if s["heading"] == ticketstyle.HEADINGS["who"] else s for s in entry["doc"]["sections"]],
                               "details": entry["doc"]["details"]}
                    made = trackeritems.item(key, project, entry["title"], entry["text"], labels, assignee, None, fields, doc=doc)
                    if made is None:
                        continue
                    left -= 1
                    known.add(key)
                    self.act("file_tracker_item", f"the scheduled job `{schedule_id}` asked for it (digest #{issue.get('number')})", kind=kind,
                             source=f"schedule:{schedule_id}", item=made, number=issue.get("number"), repo=self.control)

    def lead_line_ok(self, line: dict) -> bool:
        """Does this Lead ledger line count? `lead_lines` holds every
        well-formed line github-actions[bot] wrote and never edited; this
        is the run check every ledger line is held to: written by a tick.yml
        run of this repository on its default branch, started by the
        schedule or a dispatch, while that run was alive."""
        return self.run_ok(line["run"], ("tick.yml",), at=line["at"])

    def lead_start(self, repo: str, number: int) -> dict | None:
        """The Lead ledger's earliest `start` line for this issue that counts
        (`lead_line_ok`), if the issue is one the bot opened. The earliest,
        as the work run reads it (leadtickets.trusted_start)."""
        item = self.open_issues.get(repo, {}).get(number)
        if item is None or _login(item) != self.cfg.bot_login:
            return None
        return next((line for line in self.lead_lines
                     if line["outcome"] == "start" and line["repo"] == repo and line["issue"] == number and self.lead_line_ok(line)), None)

    def ghost_start(self, repo: str, number: int) -> dict | None:
        """The Ghost tickets ledger's earliest `start` line for this issue
        that counts (written by a tick.yml run on the default branch while
        it was alive), if the issue is one the bot opened: a ticket a ghost
        filed that policy.yml let start by itself."""
        item = self.open_issues.get(repo, {}).get(number)
        if item is None or _login(item) != self.cfg.bot_login:
            return None
        return next((line for line in self.ghost_lines
                     if line["outcome"] == "start" and line["repo"] == repo and line["issue"] == number and self.lead_line_ok(line)), None)

    def lab_writer_job(self, made: str) -> str:
        """The `writer: lab` job whose run filed the Ghost tickets item with
        this key (`ghost/<run>/schedule/<n>`), or "": the run is a
        schedule.yml run of this repository on its default branch, started by
        the schedule or a dispatch, of a job whose file says `writer: lab`
        now (decision 20261202-232216). Read from the key the tick wrote and
        the run GitHub names, never from a ticket's text or labels."""
        found = re.fullmatch(r"ghost/([0-9]{1,15})/schedule/[1-9]", made or "")
        jobs = {job.id for job in self.schedule_list if getattr(job, "writer", "") == "lab"}
        if found is None or not jobs:
            return ""
        run = int(found.group(1))
        try:
            if not self.run_ok(run, ("schedule.yml",), lambda p: p["kind"] == "schedule" and p["id"] in jobs):
                return ""
        except GitHubError:
            return ""
        return (markers.parse_run_name((self._run_cache.get(run) or {}).get("display_title") or "") or {}).get("id") or ""

    def lab_content(self, item: dict, made: str, repo: dict | None) -> str:
        """The `writer: lab` job (`lab_writer_job`) whose own article this
        is, when it may start on the lab's model, else "": kind `content`,
        for a public repository or one in business.yml `public_guard.sites`,
        naming exact files only (no folder, no wildcard). The work run is held
        to those files by its Ghost tickets line (work.py `lead_scope_of`)."""
        if item.get("kind") != policies.LAB_CONTENT_KIND or not isinstance(repo, dict):
            return ""
        if not (policies.repo_public(repo) or str(repo.get("name") or "").lower() in self.cfg.public_sites):
            return ""
        paths = list(item.get("paths") or [])
        if not paths or not all(sizecheck.concrete(path) for path in paths):
            return ""
        return self.lab_writer_job(made)

    def schedule_lab_writer(self, repo: str, issue: int) -> str:
        """The `writer: lab` job whose own article this issue is, or "": the
        Ghost tickets ledger's start line that counts for an issue the bot
        opened (`ghost_start`), from a scheduled job, held to `lab_content`.
        A label, a body or a title says nothing here."""
        line = self.ghost_start(repo, issue)
        if line is None or line["block"].get("source") != "schedule":
            return ""
        block = line["block"]
        named = next((entry for entry in self.included if entry.get("name") == repo), None)
        return self.lab_content({"kind": block["kind"], "paths": block["paths"]}, line["key"], named)

    def choice_start(self, repo: str, number: int) -> dict | None:
        """The Choices ledger's line for an owner's "try again" (or "try
        again, narrower") on this issue that counts: github-actions[bot]'s,
        never edited, written by a tick.yml run of this repository on its
        default branch while it was alive (`lead_line_ok`). Only the tick
        writes one, and only for a choice the session store's relay gave
        it, which only an owner can make (docs/sessions.md, "Choices")."""
        return next((line for line in getattr(self, "choice_lines", [])
                     if line["kind"] in choices_mod.RETRIES and line["repo"] == repo and line["issue"] == number and self.lead_line_ok(line)), None)

    def plane_start(self, repo: str, number: int) -> dict | None:
        """A ticket source's ledger's earliest line for this issue that
        counts (written by a tick.yml run on the default branch while it was
        alive), if the issue is one the bot opened: an issue the system
        filed for a Plane work item or a Linear issue (docs/tickets.md)."""
        item = self.open_issues.get(repo, {}).get(number)
        if item is None or _login(item) != self.cfg.bot_login:
            return None
        return next((line for kind in self.ticket_lines for line in self.ticket_lines[kind]
                     if line["repo"] == repo and line["issue"] == number and self.lead_line_ok(line)), None)

    def tracker_vouch(self, repo: str, number: int) -> str:
        """`<kind>:<item>` when the line `plane_start` finds for this issue
        keeps the item's `agent-may-edit:` lines (everyone who wrote its
        description is a member or an admin: agentlib/trackers.py
        `vouched`), else ''. What `tasks.read` is given, as the work run
        finds it with `trackers.trusted_vouch`."""
        item = self.open_issues.get(repo, {}).get(number)
        if item is None or _login(item) != self.cfg.bot_login:
            return ""
        for kind, lines in self.ticket_lines.items():
            for line in lines:
                if line["repo"] == repo and line["issue"] == number and self.lead_line_ok(line):
                    return f"{kind}:{line['item']}" if line.get("vouched") else ""
        return ""

    def label_counts(self, repo: str, number: int):
        """A labelling counts when a person in allowed_actors did it, or the
        bot for a ticket that a schedule run filed or that the lead asked
        for and the planner decided to start (the Lead ledger says so)."""
        def is_trusted(actor: str) -> bool:
            if actor in self.cfg.allowed_actors:
                return True
            if actor == self.cfg.bot_login:
                if self.lead_start(repo, number) or self.plane_start(repo, number) or self.ghost_start(repo, number):
                    return True
                # An owner chose "try again" on the ticket's card: the tick
                # wrote that choice's line before putting the label back.
                if self.choice_start(repo, number):
                    return True
                # The lead started a stopped ticket again (agentlib/unstick.py):
                # the tick wrote that move's Unstick line before the label.
                if self.unstick_start(repo, number):
                    return True
                run = self.filed_tickets().get((repo, number))
                return bool(run) and self.run_ok(run, ("schedule.yml",))
            return False

        return is_trusted

    def started_at(self, repo: str, number: int, events: list[dict]) -> tuple[str, datetime] | None:
        """`start_epoch` for an issue: the start label by someone whose
        labelling counts, or since then a person in allowed_actors taking
        the stuck or blocked label off, preserving a checked parked unblock."""
        return start_epoch(events, self.cfg.label("ready"), self.label_counts(repo, number), self.cfg.allowed_actors,
                           (self.cfg.label("stuck"), self.cfg.label("blocked")),
                           parked_unblock=lambda since, blocked, removed: self.parked_unblock(repo, number, since, blocked, removed))

    def parked_unblock(self, repo: str, number: int, since: datetime, blocked: dict, removed: dict) -> bool:
        """An owner's removal of this parked clarification's own block.

        Judge eligibility at removal, so later starts or archive expiry do
        not rewrite the epoch. Current-time selection still governs reuse."""
        if (blocked.get("label") or {}).get("name") != self.cfg.label("blocked") or _login(blocked, "actor") != self.cfg.bot_login:
            return False
        at = markers.parse_time(removed["created_at"])
        parked = self.parked_for(repo, number, markers.epoch_of(since), since, before=at)
        applied = markers.parse_time(blocked["created_at"])
        return bool(parked and since <= applied <= parked["at"] <= at
                    and self.run_ok(parked["run"], ("work.yml",),
                                    lambda p: p["kind"] == "work" and p["repo"] == repo and p["issue"] == number and p["mode"] == "new", at=applied))

    def written_by(self, repo: str, issue: int) -> str:
        """The model family of the latest start, hand-over or round line of
        this work in the run ledger (`claude` when it names none)."""
        lines = [line for line in self.run_lines if line["repo"] == repo and line["issue"] == issue and line["kind"] in ("start", "handover", "round")]
        return lines[-1].get("family", "claude") if lines else "claude"

    def writer_family(self, repo: str, issue: int) -> str:
        """`claude`, `gpt` or `lab` from the run ledger's latest start,
        hand-over or round line of this work, or `unknown` when the ledger the
        tick read has none for it (the guard on merging treats that as a
        writer that is not Claude)."""
        lines = [line for line in (self.run_lines or []) if line["repo"] == repo and line["issue"] == issue and line["kind"] in ("start", "handover", "round")]
        return lines[-1].get("family", "claude") if lines else "unknown"

    def review_family(self, repo: str, issue: int) -> str:
        """The writer family a review run is told: GPT also when the ledger
        does not say and the business writes on GPT, so the review is by
        another family than GPT's and Claude's seat comes with it."""
        writer = self.writer_family(repo, issue)
        if writer in ("gpt", "lab"):
            return writer
        if writer == "unknown":
            return "gpt" if self.cfg.work_gpt_model else "lab" if self.cfg.work_local_model else "claude"
        return "claude"

    def gpt_ready(self) -> str:
        """"" when a run may go to GPT now, else why not, in words."""
        if not self.cfg.work_gpt_model:
            return "this business has no `work_gpt` in business.yml"
        if self.cfg.accounts_source != "broker":
            return "a run on GPT needs the account broker (its gateway key)"
        until = getattr(self, "gpt_until", None)
        if until is not None and until > self.now:
            return f"GPT has no room until {markers.iso(until)} (the plan's limit)"
        return ""

    def writer_for(self, repo: str, issue: int, second_try: str | bool = "", keep: str = "", fix: bool = False) -> tuple[str, int | None, str]:
        """(the model family that writes this run, the account its jobs run
        under or None, why it waits). In order (docs/how-it-works.md, "Which
        model writes"): the ticket's own choice (a `model:` label), lore,
        canon and art for Claude, a second try on the other family
        (`second_try`: the family `second_try_family` named), the
        repository's (projects.yml `model`), and otherwise the company's
        share (`writers.weights`) among the families with room (a Claude
        account takes no new attempt past its lines, so with none left GPT
        writes). `keep`: a fix round's family, the one its attempt began on.
        `self.choice` says why in words for the start's reason, and
        `self.choice_code` as the start line's `why=` (markers.WHY_CODES). A run on GPT takes no Claude account: its ticket
        job runs under one only so the broker can check its identity, and
        gets the gateway's key."""
        self.choice, self.choice_code = "", ""
        item = ((self.open_issues.get(repo) or {}).get(issue)) or {}
        labels = _labels(item)
        canon = self.canon_class(item) if self.cfg.work_gpt_model else ""
        # The lab's own model: OpenCode on the gateway's local model; only
        # where the business has `work_local`. Chosen two ways and no other:
        # a person's `model:lab` label, or a `writer: lab` job's own content
        # ticket (`schedule_lab_writer`, decision 20261202-232216), unless a
        # `model:` label (a person's, or a hand-off's) chose another.
        lab_job = "" if labels & set(TRIAL_LABELS) else self.schedule_lab_writer(repo, issue)
        if "model:lab" in labels or lab_job:
            if not self.cfg.work_local_model:
                return "lab", None, (f"filed by `{lab_job}`, whose `writer: lab` asks for the lab's model" if lab_job else "labelled model:lab") + \
                    ", but this business runs no ghost on the lab's model (business.yml work_local)"
            if lab_job:
                self.choice = f"written by the lab's model: an article the scheduled job `{lab_job}` filed itself, which says `writer: lab`"
            return "lab", self.ticket_account(), ""
        if keep in ("claude", "gpt"):
            # A fix round, or kept work carried on, stays on the family that
            # wrote its attempt: a model is chosen at the start of an attempt
            # only, never mid-attempt (`why=keep`). Only a fix round may use
            # an account past its lines (`fix`); carried-on work is a new
            # attempt and respects them.
            self.choice_code = "keep"
            if keep == "claude":
                account = self.pick_account(repo, issue, fix=fix)
                return "claude", account, ("" if account is not None else self.no_account_reason())
            gpt_why = self.gpt_ready()
            return ("gpt", None, gpt_why) if gpt_why else ("gpt", self.ticket_account(), "")
        if second_try is True:
            second_try = "gpt"
        wanted = ("gpt" if "model:gpt" in labels else "claude" if "model:claude" in labels or canon
                  else second_try if second_try in ("gpt", "claude") else self.lanes.model(repo))
        self.choice_code = ("label" if labels & {"model:gpt", "model:claude"} else "lore" if canon
                            else "second_try" if second_try in ("gpt", "claude") else "project" if wanted else "")
        gpt_why = self.gpt_ready()
        if not wanted and (repo or "").lower() == (self.cfg.control_repo or "").lower() and self.stricter_paths(item):
            # The engine's own work goes into the share, except a ticket that
            # opens a stricter path (a control file closed or gated to ghosts,
            # docs/security.md): Claude's, as its review needs the second
            # family anyway (decision 20261202-160000).
            wanted, self.choice_code = "claude", "project"
        if not wanted:
            lane = self.lane_for(item)
            if lane is not None:
                return self.lane_writer(repo, issue, lane, gpt_why)
            return self.shared_writer(repo, issue, gpt_why)
        if wanted != "gpt":
            account = self.pick_account(repo, issue)
            if account is not None or wanted == "claude":
                why = self.no_account_reason()
                return "claude", account, (f"{why}; {canon}: Claude writes it unless a person labels it model:gpt" if canon and "model:claude" not in labels else why)
        if gpt_why:
            # Asked for GPT, it waits for GPT; else it waits for Claude as before.
            return ("gpt", None, gpt_why) if wanted == "gpt" else ("claude", None, f"{self.no_account_reason()}; and {gpt_why}")
        return "gpt", self.ticket_account(), ""

    def lane_for(self, item: dict):
        """The kind of work this ticket is (business.yml `writers.lanes`):
        the first lane, in the file's order, that one of its
        labels names, whose word or phrase is a whole word of its title, or
        one of whose paths a path in its `agent-may-edit:` lines matches. None:
        no lane, the company's share decides as before."""
        lanes = self.cfg.writers_lanes
        if not lanes:
            return None
        labels = {label.lower() for label in _labels(item)}
        title = str(item.get("title") or "").lower()
        paths = [p.strip("`'\"") for line in re.findall(r"(?im)^\s*agent-may-edit:\s*(.+)$", str(item.get("body") or ""))
                 for p in re.split(r"[\s,]+", line.strip()) if p.strip("`'\"")]
        for lane in lanes:
            if labels & set(lane.labels):
                return lane
            if any(re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", title) for word in lane.words):
                return lane
            if any(fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(path.rstrip("/") + "/x", pattern) for path in paths for pattern in lane.paths):
                return lane
        return None

    def lane_writer(self, repo: str, issue: int, lane, gpt_why: str) -> tuple[str, int | None, str]:
        """A ticket of a lane: the first family of its chain with room
        (`why=lane:<name>`). With `share` and both Claude and GPT in the
        chain, the company's share (fixed per ticket) says which of the two
        comes first, at the place of the first of them. Nothing ready: it
        waits for the chain's first family, saying why for each."""
        chain = list(lane.families)
        if lane.share and "claude" in chain and "gpt" in chain:
            first = self.share_family(repo, issue)
            pair = iter([first, "gpt" if first == "claude" else "claude"])
            chain = [next(pair) if family in ("claude", "gpt") else family for family in chain]
        self.choice_code = f"lane:{lane.name}"
        order = ", then ".join(FAMILY_WORDS[f] for f in chain)
        waits = []
        for family in chain:
            if family == "claude":
                account = self.pick_account(repo, issue)
                if account is not None:
                    self.choice = f"written by Claude: a {lane.name} ticket goes to {order} first" + (" (the first had no room)" if family != chain[0] else "")
                    return "claude", account, ""
                waits.append(self.no_account_reason())
            elif family == "gpt":
                if not gpt_why:
                    self.choice = f"written by GPT: a {lane.name} ticket goes to {order} first" + (" (the first had no room)" if family != chain[0] else "")
                    return "gpt", self.ticket_account(), ""
                waits.append(gpt_why)
            elif family == "lab":
                self.choice = f"written by the lab's model: a {lane.name} ticket goes to {order} first"
                return "lab", self.ticket_account(), ""
        return chain[0], None, f"the {lane.name} lane's writers have no room: " + "; and ".join(w for w in waits if w)

    @staticmethod
    def stricter_paths(item: dict) -> list:
        """The stricter paths a ticket's `agent-may-edit:` lines name (a
        control file closed or gated to ghosts, agentlib/controlpaths.py),
        whoever wrote the lines: reading them only keeps a ticket on Claude,
        it opens nothing."""
        found = []
        for line in re.findall(r"(?im)^\s*agent-may-edit:\s*(.+)$", str(item.get("body") or "")):
            for path in re.split(r"[\s,]+", line.strip()):
                path = path.strip("`'\"")
                if path and (controlpaths.control_closed(path) or controlpaths.control_gated(path)):
                    found.append(path)
        return found

    def share_family(self, repo: str, issue: int) -> str:
        """The family `writers.weights` gives this ticket: fixed per ticket
        (a hash of its name), so every tick and every attempt that is not a
        second try draws the same, and over many tickets the shares hold."""
        weights = self.cfg.writers_weights
        total = weights["claude"] + weights["gpt"]
        if not weights["gpt"] or not self.cfg.work_gpt_model:
            return "claude"
        if not weights["claude"]:
            return "gpt"
        draw = int(hashlib.sha256(f"{repo.lower()}#{issue}".encode()).hexdigest()[:8], 16) % total
        return "claude" if draw < weights["claude"] else "gpt"

    def shared_writer(self, repo: str, issue: int, gpt_why: str) -> tuple[str, int | None, str]:
        """A ticket with no writer of its own: the company's share
        (`writers.weights`) among the families with room; a family with no
        room hands the ticket to the other (`plan_room`). With no GPT lane at
        all, Claude is the only family ready (`only_ready`)."""
        weights = self.cfg.writers_weights
        ratio = f"Claude {weights['claude']} : GPT {weights['gpt']}"
        if not self.cfg.work_gpt_model:
            account = self.pick_account(repo, issue)
            self.choice_code = "only_ready"
            return "claude", account, ("" if account is not None else self.no_account_reason())
        if self.share_family(repo, issue) == "gpt":
            if not gpt_why:
                self.choice_code = "weights"
                self.choice = f"written by GPT, reviewed by the lab's model and then Claude: the company's writer shares ({ratio}) gave this ticket to GPT"
                return "gpt", self.ticket_account(), ""
            account = self.pick_account(repo, issue)
            if account is not None:
                self.choice_code = "plan_room"
                self.choice = f"written by Claude, reviewed by GPT: the shares gave it to GPT, but {gpt_why}"
                return "claude", account, ""
            return "claude", None, f"{self.no_account_reason()}; and {gpt_why}"
        account = self.pick_account(repo, issue)
        if account is not None:
            self.choice_code = "weights"
            if weights["gpt"]:
                self.choice = f"written by Claude, reviewed by GPT: the company's writer shares ({ratio}) gave this ticket to Claude"
            return "claude", account, ""
        if not gpt_why:
            reasons = "; ".join(self.account_reasons[a] for a in sorted(self.account_reasons))
            self.choice_code = "plan_room"
            self.choice = "written by GPT, reviewed by the lab's model and then Claude: no Claude account may take a new attempt" + (f" ({reasons})" if reasons else "")
            return "gpt", self.ticket_account(), ""
        return "claude", None, f"{self.no_account_reason()}; and {gpt_why}"

    def second_try_family(self, repo: str, issue: int, epoch: str) -> str:
        """The family a ticket's next attempt goes to after a failed one, or
        "" for the usual choice (docs/how-it-works.md, "Which model writes").
        `writers.second_try: other_family`: a ticket whose attempt in this
        label period failed (a start that was not taken back: it ended with
        nothing published, or its pull request's checks stayed red and it
        was closed for a clean restart) gets its next attempt on the other
        family, once: GPT after Claude, Claude after GPT. `important`: the rule
        before 2026-12-02, GPT once for a ticket labelled `important`. Only
        where the business can write on GPT (`work_gpt` and the broker); never
        when a person's choice decides the writer anyway (a `model:` label,
        or lore, canon and art)."""
        item = ((self.open_issues.get(repo) or {}).get(issue)) or {}
        labels = _labels(item)
        if not self.cfg.work_gpt_model or self.cfg.accounts_source != "broker":
            return ""
        if labels & {"model:gpt", "model:claude", "model:lab"} or self.canon_class(item):
            return ""
        starts = markers.work_item(self.run_lines or [], repo, issue, epoch).starts
        if not starts:
            return ""
        # An attempt is a new start or a clean restart: a fix run inside an
        # attempt does not count as a try of its family.
        tried = [line.get("family") or "claude" for line in starts if line.get("mode") in ("new", "restart")]
        if self.cfg.writers_second_try == "important":
            return "gpt" if IMPORTANT_LABEL in labels and "gpt" not in tried else ""
        first = tried[0] if tried else (starts[0].get("family") or "claude")
        other = {"claude": "gpt", "gpt": "claude"}.get(first, "")
        return other if other and other not in tried else ""

    def second_try_on_gpt(self, repo: str, issue: int, epoch: str) -> bool:
        """Is this start a second try on GPT? (`second_try_family`)"""
        return self.second_try_family(repo, issue, epoch) == "gpt"

    def canon_class(self, item: dict) -> str:
        """Why this ticket is Claude's by default (lore, canon or art: a label
        or a whole word in its title from business.yml's `work_gpt.claude_for`),
        or "" when it is not. Only a person's `model:gpt` label overrides it:
        the engine never applies a `model:` label itself."""
        for label in sorted(_labels(item)):
            if (label or "").lower() in self.cfg.work_gpt_claude_labels:
                return f"labelled {label}"
        title = (item.get("title") or "").lower()
        for word in self.cfg.work_gpt_claude_words:
            if re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", title):
                return f"its title says {word!r}"
        return ""

    def account_room(self, account: int, fix: bool = False) -> tuple[bool, datetime | None, str]:
        """(may `account` take this start, when its week resets (None: no
        reading), why not in words). The readings are what Claude Code
        reported on the account's latest run (the Accounts ledger's usage
        lines; a window that has reset since is no reading, and one older
        than a day counts as none). A new attempt takes no account at or past
        `writers.account_five_hour_pct` of its five-hour window or
        `writers.account_week_pct` of its week: the rest is kept for the fix
        rounds of attempts already on it (`fix`), which never change family
        or need a fresh account."""
        if fix:
            return True, None, ""
        five_cap, week_cap = self.cfg.writers_account_five_hour_pct / 100, self.cfg.writers_account_week_pct / 100
        five = self.usage_five.get(account)
        if five and float(five.get("utilization") or 0.0) >= five_cap:
            return False, None, f"account {account}: {round(float(five['utilization']) * 100)}% of its five-hour window (new attempts stop at {round(five_cap * 100)}%)"
        week = self.usage.get(account)
        age = self.age_hours(week) if week else None
        if not week or age is None or age > ACCOUNT_READING_HOURS:
            return True, None, ""
        used = float(week.get("utilization") or 0.0)
        if used >= week_cap:
            return False, None, f"account {account}: {round(used * 100)}% of its week (new attempts stop at {round(week_cap * 100)}%)"
        return True, week["resets_at"], ""

    def pick_account(self, repo: str | None = None, issue: int | None = None, fix: bool = False) -> int | None:
        """The account a start takes (`account_room`): not benched (for
        everyone, or by this work item itself), under its lines (a new
        attempt only), and of those the one whose week resets soonest: what
        would be lost unused goes first. An account with no reading comes
        after those with one (taking the start measures it). Equal ones take
        turns from the last one used."""
        own = markers.benched_for(self.reports, repo, issue) if repo else set()
        order = [(self.last_account - 1 + step) % self.account_count + 1 for step in range(1, self.account_count + 1)] if self.account_count else []
        free = [candidate for candidate in order if candidate not in self.limited and candidate not in own]
        room = {}
        for candidate in free:
            ok, resets, why = self.account_room(candidate, fix)
            if ok:
                room[candidate] = resets or (self.now + timedelta(days=8))
            else:
                self.account_reasons[candidate] = why
        if not room:
            return None
        soonest = min(room.values())
        candidate = next(c for c in free if c in room and room[c] == soonest)
        self.last_account = candidate
        return candidate

    def usage_split(self, account: int) -> dict:
        """How much of `account`'s current window went to scheduled jobs and
        how much to coding and review (docs/schedules.md, "Claude, in order"):
        each usage line's rise over the one before it, put to the run that
        wrote it (the first line's whole share to its run). Runs that
        overlapped on one account share the rise between them, so these are
        estimates, in fractions of the window."""
        lines = self.usage_history.get(account) or []
        latest = self.usage.get(account)
        if not latest:
            return {}
        split = {"scheduled": 0.0, "coding": 0.0}
        before = 0.0
        for line in lines:
            if line.get("resets_at") != latest["resets_at"]:
                continue
            now = float(line.get("utilization") or 0.0)
            rise, before = max(0.0, now - before), max(before, now)
            run = self._run_cache.get(line.get("run")) or {}
            parsed = markers.parse_run_name(run.get("display_title") or run.get("name") or "") or {}
            split["scheduled" if parsed.get("kind") == "schedule" else "coding"] += rise
        return {key: round(value, 4) for key, value in split.items()}

    def claude_order(self) -> dict:
        """policy.yml's `schedule_claude` (its defaults when the file has an error)."""
        policy = self.ghost_policy.get("policy")
        if policy is None:
            return dict(policies.SCHEDULE_CLAUDE_DEFAULTS)
        return dict(policy.schedule_claude)

    def age_hours(self, line: dict) -> float | None:
        written = line.get("written")
        return (self.now - written).total_seconds() / 3600 if written else None

    def projected(self, account: int, settings: dict) -> tuple[float | None, str]:
        """(where `account`'s week would be at its reset with one more
        scheduled run now, or None for no room; why, in words). Its share
        used, its pace over the last `pace_hours` until the reset, and the runs
        this tick already put on it. No room: benched; a reading older than
        `max_age_hours` or none (the ledger sees only the fleet's own runs,
        so an old number is not current); a five-hour window that one more run
        would take past `five_hour_ceiling_pct`."""
        label = f"account {account}"
        if account in self.limited:
            until = self.limited_until.get(account)
            return None, f"{label}: benched" + (f" until {markers.iso(until)}" if until else "")
        line = self.usage.get(account)
        if not line:
            return None, f"{label}: no reading of its week: treated as no room"
        age = self.age_hours(line)
        if age is None or age > settings["max_age_hours"]:
            return None, f"{label}: last reading {round(age) if age is not None else 'of unknown age'} hours old: treated as no room"
        five = self.usage_five.get(account)
        if five is not None and five.get("resets_at") and five["resets_at"] > self.now:
            five_age = self.age_hours(five)
            if five_age is not None and five_age <= settings["max_age_hours"]:
                after = float(five.get("utilization") or 0.0) + settings["five_hour_cost_tenths"] / 1000 * (1 + self.scheduled_claude.get(account, 0))
                if after > settings["five_hour_ceiling_pct"] / 100:
                    return None, (f"{label}: its five-hour window would be at {round(after * 100)}% "
                                  f"(over {settings['five_hour_ceiling_pct']}%) until {markers.iso(five['resets_at'])}")
        used = float(line.get("utilization") or 0.0)
        left_hours = max(0.0, (line["resets_at"] - self.now).total_seconds() / 3600)
        since = self.now - timedelta(hours=settings["pace_hours"])
        seen = [h for h in self.usage_history.get(account, []) if h.get("written") and h["written"] >= since and h.get("resets_at") == line["resets_at"]]
        pace = 0.0
        if len(seen) >= 2:
            hours = (seen[-1]["written"] - seen[0]["written"]).total_seconds() / 3600
            if hours >= 1:
                pace = max(0.0, (float(seen[-1]["utilization"]) - float(seen[0]["utilization"])) / hours)
        cost = settings["run_cost_tenths"] / 1000
        value = used + pace * left_hours + cost * (1 + self.scheduled_claude.get(account, 0))
        words = f"{label}: {round(used * 100)}% of its week ({round(age, 1)} h old), projected {round(value * 100)}% at its reset"
        if value > settings["ceiling_pct"] / 100:
            return None, words + f" (over {settings['ceiling_pct']}%)"
        return value, words

    def fallback_note(self, fallback: str) -> str:
        """Why a Claude job runs on the gateway's model, with each account's reason."""
        reasons = "; ".join(self.claude_reasons[a] for a in sorted(self.claude_reasons))
        return FALLBACK_WHY[fallback] + (f" ({reasons})" if reasons and fallback == "no_room" else "")

    def schedule_claude_account(self) -> tuple[int | None, str]:
        """The order in which a `model: frontier` scheduled job takes Claude
        (docs/schedules.md, "Claude, in order"; policy.yml `schedule_claude`).
        Coding and review take accounts first (they are handled before the
        schedules each tick): a job takes Claude only on an account where one
        more run leaves coding clear of a bench before its week resets, the
        one with the most room, in turn among near-equals; else (None, why),
        and the job runs at once on the gateway's model. An ordering rule,
        not a cap: nothing waits."""
        if not self.account_count:
            return None, "no_account"
        if self.coding_waits:
            return None, "coding_waits"
        settings = self.claude_order()
        ceiling = settings["ceiling_pct"] / 100
        order = [(self.last_schedule_account + step) % self.account_count + 1 for step in range(self.account_count)]
        room = {}
        for a in order:
            value, words = self.projected(a, settings)
            self.claude_reasons[a] = words
            if value is not None and value <= ceiling:
                room[a] = value
        if not room:
            return None, "no_room"
        least = min(room.values())
        account = next(a for a in order if a in room and room[a] <= least + HEADROOM_BAND)
        self.last_schedule_account = account
        self.scheduled_claude[account] = self.scheduled_claude.get(account, 0) + 1
        return account, "room"

    def ticket_account(self) -> int | None:
        """An account number for a job that spends no account (the lab's
        model, or the gateway's): its ticket job runs in that account's
        environment only so the broker can check the identity token, and the
        broker hands it the gateway key, never the account's token. Benched
        or not; in turn, so no one environment takes every such run."""
        if not self.account_count:
            # A business with no Claude account at all (the sandbox): its ticket
            # job runs under `agent-account-1`, which must exist and holds no
            # secret; the broker answers its purpose with the gateway key alone.
            return 1
        self.last_ticket_account = getattr(self, "last_ticket_account", 0) % self.account_count + 1
        return self.last_ticket_account

    def no_account_reason(self) -> str:
        if self.account_count == 0:
            return "no Claude account is configured (AGENT_ACCOUNT_COUNT)"
        if self.limited_until and len(self.limited_until) >= self.account_count:
            return f"no Claude account is free for it (the first is free again at {markers.iso(min(self.limited_until.values()))})"
        return f"no Claude account is free for it (limits reported in the last {self.cfg.limit('account_cooldown_hours')} h)"

    # -------------------------------------------------------------- inputs

    def load_runs(self):
        runs = self.gh.workflow_runs(self.org, self.control)
        newest_work = None
        for run in runs:
            if isinstance(run.get("id"), int) and run.get("path"):
                # Already fetched: saves looking the same run up again when a
                # ledger line names it.
                self._run_cache[run["id"]] = run
                self._listed.add(run["id"])
            parsed = markers.parse_run_name(run.get("display_title") or run.get("name") or "")
            if not parsed:
                if run.get("status") != "completed" and TRIAL_RUN.fullmatch(run.get("display_title") or run.get("name") or ""):
                    self.active_trials += 1
                continue
            active = run.get("status") != "completed"
            if active and parsed["kind"] in ("work", "review", "schedule"):
                self.open_runs.append((parsed["kind"], str(parsed.get("repo") or parsed.get("id") or ""), str(run.get("status") or "")))
            if parsed["kind"] == "work":
                if newest_work is None:
                    newest_work = parsed
                if run.get("created_at"):
                    self.work_runs.setdefault((parsed["repo"], parsed["issue"]), []).append(markers.parse_time(run["created_at"]))
                if active:
                    self.active_work.add((parsed["repo"], parsed["issue"]))
            elif parsed["kind"] == "review":
                key = (parsed["repo"], parsed["pr"], parsed["sha"])
                self.review_runs[key] = self.review_runs.get(key, 0) + 1
                if active:
                    self.active_review.add(key)
                elif run.get("conclusion") == "failure" and isinstance(run.get("id"), int):
                    self.failed_reviews.setdefault(key, []).append(run)
            elif parsed["kind"] == "schedule" and active:
                self.active_schedules.add(parsed["id"])
        if newest_work and self.account_count:
            self.last_account = min(newest_work["account"], self.account_count)
        self.slots = self.cfg.limit("max_parallel_work") - len(self.active_work)

    def load_ledgers(self):
        """The three ledgers, this month's and last month's, open or closed.
        If they cannot be read, nothing is decided this tick."""
        try:
            titles: dict[str, list[dict]] = {}
            # The state issues through runtime.state_issues: GitHub's REST list
            # can leave a ledger made in the last hour out (2026-12-02), and a
            # ledger the planner cannot see is starts it does not count.
            current = tuple(runtime.ledger_title(base, self.now) for base in (RUNS_TITLE, REVIEWS_TITLE, ACCOUNTS_TITLE))
            for issue in runtime.state_issues(self.gh, self.cfg, titles=current):
                if _login(issue) == ACTIONS_BOT:
                    titles.setdefault(issue.get("title", ""), []).append(issue)

            def github_comments(base: str, months: int = 2, since: str | None = None) -> list[dict]:
                out = []
                for month in runtime.ledger_months(self.now, months):
                    for issue in titles.get(runtime.ledger_title(base, month), []):
                        out += self.gh.comments(self.org, self.control, issue["number"], since=since) if since else self.gh.comments(self.org, self.control, issue["number"])
                return out

            def comments(base: str, months: int = 2, since: str | None = None) -> list[dict]:
                """Every ledger store-first (`store_comments`), GitHub's whole read its fallback."""
                return self.store_comments(ledgerstore.name_of(base), base, titles, github_comments, months, markers.parse_time(since) if since else None)

            run_comments = comments(RUNS_TITLE)
            self.run_lines = markers.run_entries(run_comments, ACTIONS_BOT)
            # Merged changes, by the tick or a person.
            self.merged_lines = markers.merged_entries(run_comments, ACTIONS_BOT)
            self.review_start_lines = markers.review_starts(run_comments, ACTIONS_BOT)
            self.review_comments = comments(REVIEWS_TITLE)
            self.review_lines = markers.ledger_entries(self.review_comments, ACTIONS_BOT)
            self.kept_lines = markers.kept_entries(self.review_comments, ACTIONS_BOT)
            # Runs parked on a question only a person answers (the Runs ledger).
            self.parked_lines = markers.parked_entries(run_comments, ACTIONS_BOT)
            # The tickets the ghosts filed, as far back as the Lead ledger.
            self.ghost_lines = ghosttickets.lines(comments(ghosttickets.TITLE, ghosttickets.MONTHS), ACTIONS_BOT)
            # The messages between ghosts the tick decided (agentlib/ghostmessages.py).
            self.message_lines = ghostmessages.lines(comments(ghostmessages.TITLE, ghostmessages.MONTHS), ACTIONS_BOT)
            # The Lead ledger, further back than the others. Its lines are
            # held to the run check when one is used for anything that can
            # start work (`lead_line_ok`); counting them for the lead's limits
            # takes them as they are, which can only make it ask more.
            self.lead_lines = leadtickets.lines(comments(leadtickets.TITLE, leadtickets.MONTHS), ACTIONS_BOT)
            # Each ticket source's ledger (`Plane`, `Linear`), as far back. No
            # issue of that name: no read.
            for source in trackers.SOURCES:
                read = comments(source.title, trackers.MONTHS)
                self.ticket_lines[source.kind] = source.lines(read, ACTIONS_BOT)
                if source.kind == "plane":
                    # The lead's public issues (docs/lead.md, "Grooming the backlog").
                    self.groom_drafts = groom_mod.draft_lines(read, ACTIONS_BOT)
            # The Tracker ledger: the items the tick creates in the tracker.
            if self.cfg.trackers:
                self.tracker_lines = trackeritems.lines(comments(trackeritems.TITLE, trackeritems.MONTHS), ACTIONS_BOT)
            if any(getattr(s, "may_propose", 0) for s in self.schedule_list):
                self.admin_lines = adminrequests.lines(comments(adminrequests.TITLE, adminrequests.MONTHS), ACTIONS_BOT)
            if any(getattr(s, "may_create", 0) for s in self.schedule_list):
                self.act_lines = actrequests.lines(comments(actrequests.TITLE, actrequests.MONTHS), ACTIONS_BOT)
            # The Experiments ledger: scored experiments, read only while a job scores them.
            if any(getattr(s, "kind", "") == "experiments" for s in self.schedule_list):
                self.experiment_lines = experiments_mod.lines(comments(experiments_mod.TITLE, experiments_mod.MONTHS), ACTIONS_BOT)
            # The Schedule events ledger: what started a job besides its clock, each event key once.
            if any(getattr(s, "on", None) for s in self.schedule_list):
                self.event_lines = schedevents.lines(comments(schedevents.TITLE, schedevents.MONTHS), ACTIONS_BOT)
            # The Choices ledger: the choices people made on cards that the
            # tick carried out (agentlib/choices.py), read only when there are
            # choices this tick or a line could make a bot's label count.
            self.choice_lines = choices_mod.lines(comments(choices_mod.TITLE, choices_mod.MONTHS), ACTIONS_BOT)
            # The Triage ledger: the lead's decisions on routine proposals
            # (agentlib/triage.py), each key once.
            self.triage_lines = triage.lines(comments(triage.TITLE, triage.MONTHS), ACTIONS_BOT)
            # The Lanes ledger: proposals whose lane was decided again.
            self.lane_lines = triage.lane_lines(comments(triage.LANES_TITLE, triage.MONTHS), ACTIONS_BOT)
            # The Split ledger: the size check's decisions (agentlib/sizecheck.py), each key once.
            self.split_lines = sizecheck.lines(comments(sizecheck.TITLE, sizecheck.MONTHS), ACTIONS_BOT)
            # The Keeper ledger: the card keeper's verdicts (agentlib/keeper.py),
            # read only while policy.yml's `keep` is on.
            if self.keep_policy is not None:
                self.keep_lines = keeper.lines(comments(keeper.TITLE, keeper.MONTHS), ACTIONS_BOT)
            # The Unstick ledger: the lead's moves on stopped tickets
            # (agentlib/unstick.py), read only while policy.yml's `unstick` is on.
            if self.unstick_policy is not None:
                self.unstick_lines = unstick_mod.lines(comments(unstick_mod.TITLE, unstick_mod.MONTHS), ACTIONS_BOT)
            # The Stalls ledger (agentlib/stall.py): the steps the tick queued for work that stalled, read only while it is on.
            if self.stall_on():
                self.stall_lines = stall_mod.lines(comments(stall_mod.TITLE, stall_mod.MONTHS), ACTIONS_BOT)
            # The Grants ledger (agentlib/grants.py): paths the tick opened.
            self.grant_lines = grants_mod.lines(comments(grants_mod.TITLE, grants_mod.MONTHS), ACTIONS_BOT)
            hours = self.cfg.limit("account_cooldown_hours")
            # Every run leaves a usage line here: only the days a line can
            # still matter are read.
            account_comments = comments(ACCOUNTS_TITLE, since=markers.iso(self.now - timedelta(days=ACCOUNTS_DAYS)))
            reports = markers.limit_reports(account_comments, ACTIONS_BOT, self.now, hours)
            self.reports = [
                r for r in reports
                if 1 <= r["account"] <= self.account_count and self.run_ok(r["run"], ("work.yml", "schedule.yml", "review.yml"), lambda p, r=r: (
                    (r["kind"] == "work" and p["kind"] == "work" and f"{p['repo']}#{p['issue']}" == r["key"])
                    or (r["kind"] == "schedule" and p["kind"] == "schedule" and p["id"] == r["key"])
                    or (r["kind"] == "review" and p["kind"] in ("review", "work"))
                ), at=r["written"])
            ]
            # The GPT plan's limits (account 0, written by a work run on GPT):
            # GPT starts pause until the latest of them lifts (docs/how-it-works.md,
            # "Which model writes"). A pause, never a cap of ours.
            gpt = [r for r in reports if r["account"] == 0 and r["kind"] == "work" and self.run_ok(r["run"], ("work.yml",), lambda p, r=r: (
                p["kind"] == "work" and f"{p['repo']}#{p['issue']}" == r["key"]), at=r["written"])]
            self.gpt_until = max((r["until"] for r in gpt), default=None)
            # Work names bind the account; trusted schedule/review reports
            # bind it from their dispatched inputs. Check review.yml separately
            # so a work or schedule run cannot impersonate a review by name.
            for line in markers.usage_reports(account_comments, ACTIONS_BOT, self.now, usage_mod.WINDOWS):
                if 1 <= line["account"] <= self.account_count and (self.run_ok(line["run"], ("work.yml", "schedule.yml"), lambda p, line=line: (
                    (p["kind"] == "work" and p["account"] == line["account"]) or p["kind"] == "schedule"
                ), at=line["written"]) or (line["written"] is not None and self.run_ok(
                    line["run"], ("review.yml",), lambda p: p["kind"] == "review", at=line["written"]
                ))):
                    # The week (or the binding window a run named) and, apart, the
                    # five-hour window coding fills (docs/schedules.md, "Claude, in order").
                    if line["window"] == "five_hour":
                        self.usage_five[line["account"]] = line
                    else:
                        self.usage[line["account"]] = line
                        self.usage_history.setdefault(line["account"], []).append(line)
        except GitHubError as error:
            raise LedgerError(f"{error.status} {error.message}") from error
        self.limited = markers.benched(self.reports)
        self.limited_until = markers.bench_until(self.reports)
        # A hold from the account broker benches its account for everyone
        # until it ends, on one report, whichever business made it
        # (docs/accounts.md, "When an account hits its limit"). No holds: nothing changes.
        self.held = {a: t for a, t in (self.holds_in or {}).items() if 1 <= a <= self.account_count and t > self.now}
        for account, until in self.held.items():
            self.limited.setdefault(account, self.now)
            self.limited_until[account] = max(until, self.limited_until.get(account, until))

    def hold_reports(self) -> list[dict]:
        """The limit reports the planner believes (`self.reports`), one per
        account, the latest end: {account, until, at, by, run}."""
        latest: dict[int, dict] = {}
        for report in self.reports:
            if report["until"] > self.now and (report["account"] not in latest or report["until"] > latest[report["account"]]["until"]):
                latest[report["account"]] = report
        return [{"account": a, "until": markers.iso(r["until"]), "at": markers.iso(r["at"]), "by": r["kind"], "run": int(r["run"])}
                for a, r in sorted(latest.items())]

    def store_comments(self, ledger: str, base: str, titles: dict, comments, months: int = 2, since: datetime | None = None) -> list[dict]:
        """A ledger's comments (every one the planner reads): from the session
        store up to its last complete copy, and the mirror's tail after it
        from GitHub, when the tick fetched the store's lines and they are
        current (agentlib/ledgerread.py); otherwise from GitHub
        whole, as before, with a warning naming the reason when the store's
        lines were there but not usable. `since`: only lines written since
        then (the Accounts ledger's window). Either way every line is held
        to the same checks by its readers (the author, the run check). What
        it did goes on the clock, for the Plan cost line."""
        issues = [issue for month in runtime.ledger_months(self.now, months) for issue in titles.get(runtime.ledger_title(base, month), [])]

        def tail(number: int, after: str) -> list[dict]:
            return self.gh.comments(self.org, self.control, number, since=after)

        store = (getattr(self, "ledgers_store", None) or {}).get(ledger)
        found, info = ledgerread.read(store, issues, tail, self.now, self.cfg.limit("tick_minutes"), ledger=ledger, since=since, months=months)
        if found is None:
            if info.get("warn"):
                self.warnings.append(f"the {base} ledger was read from GitHub ({info['why_code']}): {info['why']}")
            found = comments(base, months, since=markers.iso(since)) if since is not None else comments(base, months)
            info = {**info, "lines": len(found)}
        if isinstance(self.clock, plancost.Clock):
            reads = getattr(self.clock, "ledger_reads", None)
            if not isinstance(reads, dict):
                reads = self.clock.ledger_reads = {}
            reads[ledger] = info
        return found

    def load_repos(self):
        for repo in sorted(self.gh.org_repos(self.org), key=lambda r: r.get("name", "").lower()):
            if repo.get("name", "").lower() == self.control.lower():
                self.control_branch = repo.get("default_branch") or "main"
            reason = self.cfg.excluded_reason(repo, trial_ok=True)
            if not reason and self.cfg.is_trial(repo.get("name", "")):
                self.trial.append(repo)
            elif reason:
                # Its id too: a session of work started there before it left
                # scope is still addressed by it (feed.py `released`).
                self.excluded.append({"repo": repo.get("name"), "why": reason, **({"id": repo["id"]} if isinstance(repo.get("id"), int) else {})})
            else:
                self.included.append(repo)

    # -------------------------------------------------------------- ghosts
    #
    # Display data only: which character of the public roster wears a
    # session (agentlib/ghosts.py). Computed here so that it can be written
    # into the start lines, and so kept in the ledger; no decision of the
    # planner reads any of it.

    def session_anchor(self, name: str, issue: int) -> str | None:
        """The session store's anchor for an issue, as the tick computes it
        (agentlib/sessions.Context.anchor): the lead's request, the Plane
        item, the issue under its repository's number."""
        lead = [line["request"] for line in self.lead_lines if line["repo"] == name and line["issue"] == issue and self.lead_line_ok(line)]
        plane = [line["item"] for line in self.ticket_lines.get("plane", []) if line["repo"] == name and line["issue"] == issue and line.get("item")
                 and self.lead_line_ok(line)]
        repo_id = next((r.get("id") for r in (*self.included, *self.trial) if r.get("name") == name), None)
        return ghosts_mod.fleet_anchor(repo_id, issue, lead[-1] if lead else None, plane[-1] if plane else None)

    def task_kind(self, name: str, issue: int) -> str | None:
        """The lead's task kind for an issue it started (its Lead ledger line's block)."""
        line = self.lead_start(name, issue)
        return ((line or {}).get("scope") or {}).get("kind")

    def first_ghost(self, name: str, issue: int) -> tuple[bool, dict | None]:
        """(the issue has a start line that checks out, the ghost on the first
        such line). Kept for life: a fix run, a restart and a hand-over wear
        the ghost of the session's first start."""
        lines = []
        for line in self.run_lines:
            if line["repo"] != name or line["issue"] != issue or line["kind"] not in ("start", "handover"):
                continue
            if line["kind"] == "handover":
                ok = self.run_ok(line["run"], ("work.yml",), lambda p: p["kind"] == "work" and p["repo"] == name and p["issue"] == issue, at=line["at"])
            else:
                ok = self.run_ok(line["run"], ("tick.yml",), at=line["at"])
            if ok:
                lines.append(line)
        return markers.first_ghost(lines, name, issue)

    def session_ghost(self, name: str, issue: int, fresh: bool = False) -> dict | None:
        """The ghost of an issue's session: the first start line's, else (a
        first line older than the field) the hash-only assignment the tick's
        backfill makes too, else, with `fresh`, a new one that passes over
        ghosts on other in-flight items. None without a registry or when
        nothing is known."""
        if self.ghosts is None:
            return None
        key = f"{name}#{issue}"
        if key in self.plan_ghosts:
            return self.plan_ghosts[key]
        handed = self.handoff_ghost(name, issue)
        if handed:
            # The ladder handed it to another family: that family's ghost wears it now (docs/ghosts.md, "A hand-off").
            self.plan_ghosts[key] = handed
            return handed
        has_line, ghost = self.first_ghost(name, issue)
        found = None
        if not has_line:
            # An issue the tick filed for a tracker's item: the ghost it put
            # on it then (one a person assigned it to, or the wheel's), which
            # the item was told.
            ghost = self.tracker_ghost(name, issue)
        if ghost and self.ghosts.known(ghost["id"]) and ghost["id"] != self.ghosts.lead:
            found = self.ghosts.record(ghost["id"], ghost["assigned_by"])
        elif has_line or fresh:
            anchor = self.session_anchor(name, issue)
            if anchor:
                found = self.ghosts.fleet_task(self.tenant, anchor, self.task_kind(name, issue), skip=self.busy_ghosts() if not has_line else ())
        if found:
            self.plan_ghosts[key] = found
            if self._busy_ghosts is not None:
                self._busy_ghosts.add(found["id"])
        return found

    def tracker_ghost(self, name: str, issue: int) -> dict | None:
        """The ghost on a ticket source's ledger line for this issue (the
        earliest that counts), if the issue is one the bot opened."""
        line = self.plane_start(name, issue)
        return (line or {}).get("ghost")

    def busy_ghosts(self) -> set[str]:
        """Ghosts already on an in-flight item: a run in progress, or an open
        pull request of the agents."""
        if self._busy_ghosts is None:
            self._busy_ghosts = set()
            inflight = set(self.active_work) | {(name, facts["issue"]) for (name, _pr), facts in self.pull_facts.items() if facts.get("issue")}
            for name, issue in sorted(inflight):
                ghost = self.session_ghost(name, issue)
                if ghost:
                    self._busy_ghosts.add(ghost["id"])
        return self._busy_ghosts

    def review_ghosts(self, name: str, issue: int) -> dict:
        """The reviewer seats' ghosts for a review of this issue's work:
        {gate, second}, never the session's own ghost; {} without a registry."""
        if self.ghosts is None:
            return {}
        anchor = self.session_anchor(name, issue)
        if not anchor:
            return {}
        author = self.session_ghost(name, issue)
        return self.ghosts.review(self.tenant, anchor, author["id"] if author else None)

    def ghosts_report(self) -> dict:
        """Every issue's ghost this tick knows of, for the plan and the
        status feed: `repo#issue` -> {id, roster, assigned_by,
        identity_version}."""
        if self.ghosts is None:
            return {}
        for line in self.run_lines:
            if line["kind"] in ("start", "handover"):
                self.session_ghost(line["repo"], line["issue"])
        return dict(sorted(self.plan_ghosts.items()))

    # ---------------------------------------------------------------- work

    def ledger_gap(self, repo: str, issue: int, item: markers.WorkItem, since: datetime | None) -> bool:
        """More work runs in the Actions run list than starts in the ledger:
        ledger lines are missing (an issue was deleted). Fail closed. A
        refunded start ran (a refund takes back the start, not its run: the
        broker restarted under it, or its reviewer could not answer), so each
        refund explains one run; a cancel's dispatch never ran and explains
        none. Without this, every refund stopped its ticket as "Run records
        are missing" (1 Dec 2026)."""
        seen = len([t for t in self.work_runs.get((repo, issue), []) if since is None or t >= since])
        handovers = max(0, len(item.accounts) - len({e["account"] for e in item.starts}))
        return seen > len(item.starts) + handovers + len(item.rounds) + item.refunds

    def dispatch_work(self, repo: dict, issue: int, mode: str, why: str, epoch: str, task: str, attempt: int, pr: int | None = None, reason: str = "",
                      restart: dict | None = None, as_restart: bool = False, stale_branch: dict | None = None, resume: dict | None = None,
                      labelled: tuple | None = None, review_only: dict | None = None) -> bool:
        name = repo["name"]
        number = pr if mode == "fix" else issue
        if self.outage:
            # Started now, it would never begin, then go stale: it starts when GitHub is back.
            self.wait(name, number, "queued", f"{why}; not started while {self.outage}")
            return False
        if self.slots <= 0:
            self.wait(name, number, "queued", f"{why}; no free work slot ({self.cfg.limit('max_parallel_work')} at once)")
            return False
        # An important ticket's attempt after a failed one: once on GPT
        # (Codex), with the same checks and reviewers. Not for
        # kept work carried on: its session is its writer's family's.
        second_try = self.second_try_family(name, issue, epoch) if mode == "new" and not resume else ""
        # A fix round (or kept work carried on) stays on its attempt's family.
        keep = ""
        if mode == "fix" or resume:
            started = markers.work_item(self.run_lines or [], name, issue, epoch).starts
            if review_only:
                # A review outage refunds the start, but not who authored its archive.
                started = [line for line in self.run_lines or [] if line["kind"] == "start" and line["repo"] == name
                           and line["issue"] == issue and line["epoch"] == epoch and line.get("at") is not None
                           and line["at"] <= review_only["at"]]
            keep = (started[-1].get("family") or "claude") if started else ""
            # A hand-off to another family after that start (the ladder's rung 2, or VECTOR's `writer`): the branch is that family's now.
            handed = [l for l in self.unstick_ok() if l["repo"] == name and l["issue"] == issue and l["move"] == "writer" and l.get("writer")
                      and (not started or started[-1].get("at") is None or l["at"] > started[-1]["at"])] if self.unstick_policy is not None else []
            if review_only:
                handed = [line for line in handed if line["at"] <= review_only["at"]]
            if handed:
                keep = handed[-1]["writer"]
        if review_only:
            family = keep or "claude"
            account = self.ticket_account() if self.cfg.gateway_second(family) else self.pick_account(fix=True)
            waits = self.no_account_reason() if account is None else ""
        else:
            family, account, waits = self.writer_for(name, issue, second_try, keep=keep, fix=mode == "fix")
        if second_try and family == second_try:
            why += (f"; labelled {IMPORTANT_LABEL} and an earlier attempt failed: this one is on GPT (Codex), once"
                    if self.cfg.writers_second_try == "important" else
                    f"; an earlier attempt failed on {'Claude' if second_try == 'gpt' else 'GPT'}: this one is on "
                    f"{'GPT (Codex)' if second_try == 'gpt' else 'Claude'}, once")
        elif self.choice and account is not None:
            why += f"; {self.choice}"
        if account is None:
            self.coding_waits = family == "claude"
            self.account_held.add((name, number))
            self.wait(name, number, "queued", f"{why}; {waits}")
            return False
        self.slots -= 1
        ghost = self.session_ghost(name, issue, fresh=True)
        bigger = self.memory_size(name, issue, epoch) or self.env_bigger.get((name, issue), "")
        proof = self.proof_allowed(name, issue)
        # The shell set its model job runs on, when business.yml lists the
        # sets (docs/how-it-works.md, "Which shell set"): the one with the
        # most free room that the repository's architecture may use.
        shell = ""
        if self.cfg.shell_sets:
            arch = "any" if proof else self.lanes.arch(name)
            shell = lanes_mod.pick_shell(self.cfg.shell_sets, arch, bigger or self.lanes.sandbox(name), self.shell_busy())
            if shell:
                self._shell_busy[shell] = self._shell_busy.get(shell, 0) + 1
        self.act(
            "work", why, repo=name, issue=issue, mode=mode, pr=pr or "", attempt=attempt, reason=reason,
            runner=self.lanes.runner(name, self.cfg.is_public(repo)), review_runner=self.lanes.review_runner(name), account=account, tries=1,
            timeout_minutes=self.cfg.limit("timeout_minutes"), label_number=number, epoch=epoch, task_hash=task,
            ledger_mode="restart" if restart or as_restart else mode, **({"restart": restart} if restart else {}),
            # A leftover branch of a pull request closed without merging, for
            # act to remove before the dispatch (`stale_branch`).
            **({"stale_branch": stale_branch} if stale_branch else {}),
            # Kept work to carry on (`kept_for`): round 2 of the new attempt, from the kept archive.
            **({"resume": resume} if resume else {}),
            # Who put the start label on, and when, for the start line.
            **({"labelled_by": labelled[0], "label_at": markers.iso(labelled[1])} if labelled else {}),
            # Why this family wrote it, and on which plan (the start line's
            # `why=` and `plan=`; the store turns the code into a plain line).
            **({"why_code": self.choice_code} if markers.why_code(self.choice_code) else {}),
            plan=markers.plan_name(family, account),
            # The writer's model by its business.yml name, for the start line (the hand-off ladder's trail).
            model={"gpt": self.cfg.work_gpt_model, "lab": self.cfg.work_local_model}.get(family, self.cfg.agent_model) or "",
            **({"ghost": ghost} if ghost else {}),
            # The run's session, for its session grant (docs/media.md, "The
            # session grant"): computed from the ledgers like the ghost, read
            # by no decision; empty when unknown.
            session_anchor=self.session_anchor(name, issue) or "",
            # Acts the run's ghost may ask for (docs/tools.md): only when a
            # person allowed them on this ticket.
            **({"create_acts": MAX_CREATE_ACTS} if mode == "new" and self.create_allowed(name, issue) else {}),
            # Which model family writes it (docs/how-it-works.md, "Which model writes").
            family=family,
            # The next sandbox size up, once, after a run killed for memory.
            **({"sandbox": bigger} if bigger else {}),
            # A proof run: a person's `proof:any` label on the ticket.
            **({"arch": "any"} if proof else {}),
            # The shell set picked above, by its own label.
            **({"shell": shell} if shell else {}),
        )
        return True

    def shell_busy(self) -> dict:
        """Work runs in flight on each shell set, by its label: for every
        active work run, the set its latest start line names (`shell=`, the
        input this planner gave it). A run with no such line (started by
        hand, or before the sets were listed) counts on none. Counted once a
        tick; `dispatch_work` adds each start it makes."""
        if self._shell_busy is None:
            latest: dict = {}
            for line in self.run_lines or []:
                if line["kind"] == "start":
                    latest[(line["repo"], line["issue"])] = line.get("shell") or ""
            busy: dict = {}
            for key in self.active_work:
                if latest.get(key):
                    busy[latest[key]] = busy.get(latest[key], 0) + 1
            self._shell_busy = busy
        return self._shell_busy

    def memory_size(self, repo: str, issue: int, epoch: str) -> str:
        """The sandbox size for the next start when this attempt's latest run
        was killed for memory (a refund line with `sandbox=`, written by its
        finish job, with no start after it), else ''."""
        lines = [l for l in self.run_lines if l["repo"] == repo and l["issue"] == issue and l["epoch"] == epoch and l["kind"] in ("start", "refund")]
        last = lines[-1] if lines else None
        return last.get("sandbox") or "" if last and last["kind"] == "refund" else ""

    def proof_allowed(self, name: str, issue: int) -> bool:
        """Did a person in allowed_actors put PROOF_LABEL on this issue (and
        it is still on), for a repository that is not already `arch: any`?
        Never the bot's labelling: the engine cannot send a repository's
        work to another architecture by itself."""
        if self.lanes.arch(name) == "any":
            return False
        item = self.open_issues.get(name, {}).get(issue)
        if item is None or PROOF_LABEL not in _labels(item):
            return False
        try:
            events = self.gh.issue_events(self.org, name, issue)
        except GitHubError:
            return False
        return trusted_label(events, PROOF_LABEL, lambda actor: actor in self.cfg.allowed_actors and actor != self.cfg.bot_login) is not None

    def create_allowed(self, name: str, issue: int) -> bool:
        """Did a person in allowed_actors put CREATE_LABEL on this issue (and
        it is still on)? Never the bot's labelling: a ghost or a schedule
        cannot allow itself to spend."""
        item = self.open_issues.get(name, {}).get(issue)
        if item is None or CREATE_LABEL not in _labels(item):
            return False
        try:
            events = self.gh.issue_events(self.org, name, issue)
        except GitHubError:
            return False
        return trusted_label(events, CREATE_LABEL, lambda actor: actor in self.cfg.allowed_actors and actor != self.cfg.bot_login) is not None

    def rejections(self, repo: str, issue: int, since: datetime | None) -> int:
        """How often a reviewer (not the system's own checks) turned this
        work down. Counted per run, not per fix round: a verdict whose run
        went on to its next fix round (`continued_runs`) was answered inside
        the attempt and does not count."""
        continued = self.continued_runs(repo, issue)
        verdicts = [e for e in self.verdicts(repo, issue) if e.run not in continued and (since is None or e.at is None or e.at >= since)]
        # The repository's own tests going red is not the reviewer's word.
        return len([e for e in verdicts if e.verdict == "request_changes" and e.error not in markers.PRE_GATE_ERRORS]
                   + [e for e in verdicts if e.verdict == "approve" and e.risk != "low"])

    def person_merges(self):
        """A change of the agents' merged by a person (the coordinator merges
        gated-path and sandbox changes by hand) gets its merged line too,
        `by=person`, so no merge is missing from the count. Only
        once the tick writes merged lines itself (any merged line by=tick),
        so merges from before are not taken for a person's; for repositories
        with an agent start in the last 7 days; for the bot's pull requests
        merged in the last 2 days, on an agent branch, with no merged line.
        A tick merge whose own line failed would be counted here as a
        person's: its pull request still counts once."""
        if not any(line["by"] == "tick" for line in self.merged_lines):
            return
        recent = {l["repo"] for l in self.run_lines if l["kind"] == "start" and l["at"] is not None and self.now - l["at"] < timedelta(days=7)}
        known = {(l["repo"], l["pr"]) for l in self.merged_lines}
        listed = {r["name"] for r in self.included}
        for repo in sorted(recent & listed):
            for pull in self.gh.closed_pulls(self.org, repo):
                merged = pull.get("merged_at")
                if not merged or _login(pull) != self.cfg.bot_login or (repo, pull.get("number")) in known:
                    continue
                try:
                    if self.now - markers.parse_time(merged) > timedelta(days=2):
                        continue
                except (TypeError, ValueError):
                    continue
                issue = markers.issue_from_branch((pull.get("head") or {}).get("ref", ""))
                sha = pull.get("merge_commit_sha") or (pull.get("head") or {}).get("sha") or ""
                if issue is None or not re.fullmatch(r"[0-9a-f]{40}", sha):
                    continue
                if mergequeue.LABEL in _labels(pull):
                    # The merge queue merged what the tick queued (agentlib/mergequeue.py): the
                    # tick's merge, on the approval its enqueue record names.
                    try:
                        record = mergequeue.queued_at(self.gh.comments(self.org, repo, int(pull["number"])), (pull.get("head") or {}).get("sha", ""),
                                                      self.cfg.bot_login, frozenset(self.cfg.allowed_actors))
                    except GitHubError:
                        record = None
                    if record is not None:
                        work = record.get("work") if isinstance(record.get("work"), int) and not isinstance(record.get("work"), bool) else 0
                        self.act("merged_line", f"pull request #{pull['number']} was merged by the merge queue", repo=repo, pr=int(pull["number"]), issue=issue,
                                 sha=sha, by="tick", work=work)
                        continue
                self.act("merged_line", f"pull request #{pull['number']} was merged by a person", repo=repo, pr=int(pull["number"]), issue=issue, sha=sha)

    def reviews_used(self, repo: str, issue: int) -> tuple[int, int] | None:
        """(the gate's reviews of this ticket over all its attempts, the cap
        `max_reviews_per_ticket`) (agentlib/reviewcap.py). Re-labelling does
        not start the count again; a person's `agent-reviews-reset:` line
        does, and the issue's comments are read for one only when the cap is
        reached. None when they cannot be read: nothing more is started."""
        cap = self.cfg.limit("max_reviews_per_ticket")
        try:
            self.verdict_scope(repo, issue)
        except (effectivescope.ScopeError, GitHubError):
            return None
        entries = self.verdicts(repo, issue)
        # The lead's one reset of this ticket (agentlib/unstick.py), counted like a person's.
        lead = self.unstick_reset_at(repo, issue)
        used = reviewcap.used(entries, repo, issue, lead)
        if used < cap:
            return used, cap
        try:
            found = reviewcap.reset(self.gh.comments(self.org, repo, issue), self.cfg.allowed_actors, self.cfg.bot_login)
        except GitHubError:
            return None
        since = max([t for t in (found[0] if found else None, lead) if t is not None], default=None)
        return reviewcap.used(entries, repo, issue, since), cap

    def findings_stop(self, repo: str, issue: int, since: datetime | None = None) -> str:
        """Why no more review rounds start on this ticket, or '':
        the gate asked for changes in `max_findings_rounds` reviews over all
        its attempts (after a person's or the lead's reset), and its latest
        review did too. Every finding was listed in the first round and later
        rounds check only those, so more rounds would not end it: the lead's
        moves do (agentlib/unstick.py, class `turned_down`), or a person.
        `since`: the ticket's fresh count (its labelling, or a person taking
        the stuck label off); reviews before it never count."""
        cap = self.cfg.limit("max_findings_rounds")
        entries = self.verdicts(repo, issue)
        lead = self.unstick_reset_at(repo, issue)
        since = max([t for t in (since, lead) if t is not None], default=None)
        asked, last = reviewcap.findings_rounds(entries, repo, issue, since)
        if asked < cap or not last:
            return ""
        try:
            found = reviewcap.reset(self.gh.comments(self.org, repo, issue), self.cfg.allowed_actors, self.cfg.bot_login)
        except GitHubError:
            found = None
        if found is not None:
            since = max(found[0], since) if since is not None else found[0]
            asked, last = reviewcap.findings_rounds(entries, repo, issue, since)
            if asked < cap or not last:
                return ""
        mover = "VECTOR moves it on" if self.unstick_policy is not None else "it goes to a person"
        return (f"the reviewer has turned it down {asked} times: {asked} review rounds with findings left, which is where more rounds stop "
                f"(`max_findings_rounds`), so {mover} instead of rounds {asked + 1} and {asked + 2}")

    def ladder_or_stuck(self, name: str, issue: int, number: int, why: str, epoch: str, since, comment: str) -> None:
        """A stop climbs the hand-off ladder (agentlib/ladder.py; decision
        20261202-210000) instead of resting under the stuck label: the same
        writer once more, then another model family on the branch, then
        VECTOR, then a builder. Only while the lead moves stopped work
        (policy.yml `unstick`), for the stops the ladder takes, and never a
        founders' matter (triage `stuck_lane`): those are marked stuck, as
        before. `number`: the pull request or the issue the stop is on."""
        klass = unstick_mod.classify(comment)
        policy = self.ghost_policy.get("policy") or (self.lead or {}).get("policy")
        item = (self.open_issues.get(name) or {}).get(issue) or {}
        owners = policy is not None and policy.triage is not None and triage.stuck_lane(
            policy, self.keep_kind(name, issue), item.get("title") or "", name)[0] == triage.OWNER
        if not self.ladder_on() or klass not in ladder.CLASSES or owners:
            self.act("stuck", why, repo=name, number=number, comment=comment)
            return
        self.ladder_step(name, issue, number, why, epoch, since, comment, klass)

    def ladder_on(self) -> bool:
        """policy.yml `unstick:` on, with its `ladder` (on unless it says `false`)."""
        return self.unstick_policy is not None and getattr(self.unstick_policy, "ladder", True)

    def ladder_pass(self) -> None:
        """The ladder for tickets already labelled stuck (the
        stuck pull requests of 2 Dec 2026 climb too): each card the lead may
        move whose stop the ladder takes and that has not reached VECTOR's
        rung climbs one rung now, by code. At VECTOR's rung it is offered to
        VECTOR with its narrow or drop only (`unstick_cards`)."""
        if not self.ladder_on():
            return
        for card in list(self.unstick_cards(ladder_first=True).values()):
            if card["class"] in ladder.CLASSES:
                self.ladder_step(card["repo"], card["issue"], card["pr"] or card["issue"], card["stop"], "0", None, card["stop"], card["class"],
                                 stuck_already=True)

    def ladder_step(self, name: str, issue: int, number: int, why: str, epoch: str, since, comment: str, klass: str,
                    stuck_already: bool = False) -> str:
        """One rung (agentlib/ladder.py): the rung taken."""
        item = (self.open_issues.get(name) or {}).get(issue) or {}
        lines = ladder.rung_lines(self.unstick_ok(), name, issue, since)
        # Every start of the ticket, in any labelling: a family that tried it once is never handed it again.
        starts = [e for e in (self.run_lines or []) if e["repo"] == name and e["issue"] == issue and e["kind"] == "start"]
        families = ladder.tried(starts, lines)
        gpt_possible = bool(self.cfg.work_gpt_model) and self.cfg.accounts_source == "broker"
        may_write = ladder.candidates(self.cfg.writers_weights, gpt_possible, gpt_possible and not self.gpt_ready(), True, bool(self.cfg.work_local_model))
        rung, family = ladder.next_rung(ladder.rung_of(lines), families, may_write)
        stop = prompts.one_line(why, 200)
        pr = number if number != issue else 0
        labels = sorted(l for l in _labels(item) if isinstance(l, str))
        card = f"{name}#{issue}"
        if rung == "vector":
            # Rung 3: marked stuck with the ladder's words, and offered to VECTOR with its narrow or drop only (`unstick_cards`).
            if not stuck_already:
                self.act("stuck", why, repo=name, number=number, comment=ladder.words("vector", stop) + "\n\n" + comment)
            return rung
        if rung == "builder":
            self.ladder_builder(name, issue, pr, item, stop, comment, lines, starts, labels, klass)
            return rung
        findings = self.findings(name, issue)
        fields = {"why": ladder.note(stop, findings, families), "done_when": "", "title": "", **({"writer": family} if family else {})}
        callsign = ""
        if rung == "writer":
            # Another family is another ghost (decided 2026-12-02): it takes the ticket with its own face and callsign;
            # the old ghost's posts stay its own (docs/ghosts.md, "A hand-off").
            new, old = self.handoff_ghost_for(name, issue, family)
            if new:
                fields.update({"ghost": new["id"], **({"from": old} if old else {})})
                callsign = self.ghosts.callsign(new["id"])
        self.act("unstick", f"the ladder: rung {'1' if rung == 'again' else '2'} on {card} ({klass})", repo=name, number=pr or issue, issue=issue,
                 card=card, klass=klass, move=rung, reset=True, where="pr" if pr else "issue", pr=pr, request_id="", fields=fields, refile=None,
                 gave_up=False, writer=family, labels=labels, line=ladder.words(rung, stop, family, callsign))
        return rung

    def handoff_ghost_for(self, name: str, issue: int, family: str) -> tuple:
        """(the ghost a hand-off to `family` puts on the ticket, the ghost it
        leaves): a writer of the role, never the one on it now, nor VECTOR,
        nor one the ladder already handed this ticket to, chosen the same way
        every tick (keyed by the ticket and the family). (None, old) without a
        registry or a free ghost."""
        if self.ghosts is None:
            return None, ""
        old = (self.session_ghost(name, issue) or {}).get("id", "")
        given = {line.get("ghost") for line in self.unstick_ok() if line.get("repo") == name and line.get("issue") == issue and line.get("ghost")}
        anchor = self.session_anchor(name, issue) or f"{name}#{issue}"
        found = self.ghosts.assign(self.tenant, ghosts_mod.session_ref(self.tenant, anchor) + f"/handoff/{family}", self.ghosts.role_for(self.task_kind(name, issue)),
                                   skip=self.busy_ghosts(), never={old, self.ghosts.lead, *given} - {""})
        return (self.ghosts.record(found["id"], "handoff") if found else None), old

    def handoff_ghost(self, name: str, issue: int) -> dict | None:
        """The ghost the ladder's newest hand-off to another family put on this
        ticket (its tick-written `writer` line naming one), or None."""
        if self.ghosts is None or self.unstick_policy is None:
            return None
        lines = [line for line in ladder.rung_lines(self.unstick_ok(), name, issue) if line["move"] == "writer" and line.get("ghost")]
        if not lines or not self.ghosts.known(lines[-1]["ghost"]) or lines[-1]["ghost"] == self.ghosts.lead:
            return None
        return self.ghosts.record(lines[-1]["ghost"], "handoff")

    def ladder_builder(self, name: str, issue: int, pr: int, item: dict, stop: str, comment: str, lines: list, starts: list, labels: list,
                       klass: str) -> None:
        """Rung 4: a builder's ticket with the whole trail, in the shape of a
        decision-ready ticket (plain title, why, the outcomes, size; the
        machine text at the bottom), and the ticket off the ghosts' queue."""
        control = f"https://github.com/{self.org}/{self.control}/actions/runs"
        verdicts = [e for e in self.verdicts(name, issue) if e.error not in ("checks",)]
        rounds = []
        for entry in verdicts[-8:]:
            rounds.append(f"- review {entry.round or '?'} ({entry.verdict}, {entry.engine or 'gate'}, {entry.model or 'model not named'}): "
                          + "; ".join(prompts.one_line(r, 200) for r in entry.reasons[:3]))
        records = sorted({m for e in verdicts for r in e.reasons for m in re.findall(r"\b[0-9]{8}-[0-9]{6}\b", str(r))})
        # Each start's work run, from its `dispatched` line (the first after the start, of the same ticket).
        dispatched = [e for e in (self.run_lines or []) if e["repo"] == name and e["issue"] == issue and e["kind"] == "dispatched" and e.get("work")]

        def run_of(start: dict) -> str:
            later = [d for d in dispatched if start.get("at") is None or d.get("at") is None or d["at"] >= start["at"]]
            return f", run {control}/{later[0]['work']}" if later else ""

        tried = [f"- {s.get('mode') or 'new'} by {ladder.FAMILY_WORDS.get(s.get('family') or 'claude', 'Claude')}"
                 + (f" ({s['model']})" if s.get("model") else "") + (f", why {s['why']}" if s.get("why") else "")
                 + (f", {markers.iso(s['at'])}" if s.get("at") else "") + run_of(s) for s in starts[-10:]]
        rungs = [f"- rung {ladder.rung_of([line])} ({line['move']}): {control}/{line['run']}" + (f", {line['writer']}" if line.get("writer") else "")
                 + f": {line['why']}" for line in lines]
        vector = [f"- {line['move']}: {line['why']}" + (f" Done when: {line['done_when']}" if line.get("done_when") else "")
                  for line in self.unstick_ok() if line["repo"] == name and line["issue"] == issue and line.get("request")]
        title = f"Builder: {prompts.one_line(item.get('title') or f'{name}#{issue}', 100)}"[:120]
        text = "\n".join([
            f"Why: every ghost and model the ladder tried on {name}#{issue} stopped, and VECTOR's narrowing did not get it through either. A builder "
            "does it by hand, or re-scopes it.",
            "If accepted: a builder makes the change, or re-scopes the ticket and puts `agent-ready` back on.",
            "If declined: the ticket stays off the ghosts' queue; close it if it is no longer wanted.",
            "Size: unknown until a builder reads the trail below.",
            "", "---", "Machine text (the trail):",
            f"Ticket: {prompts.one_line(item.get('title'), 200)}", prompts.one_line(item.get("body"), 1500),
            f"Decision records it touched: {', '.join(records) or 'none named'}",
            "Attempts:", *tried, "Rungs:", *rungs, "What VECTOR tried:", *(vector or ["- nothing yet"]),
            "Review findings per round:", *(rounds or ["- none"]),
            *self.ladder_files(name, pr),
            "The last stop, verbatim:", comment[:1500],
        ])[:trackeritems.MAX_TEXT_CHARS]
        where = trackeritems.target(self.cfg)
        if where is not None:
            kind, project = where
            made = trackeritems.item(f"builder/{name}/{int(issue)}", project, title, text, ["for:coordinator", f"repo:{name}"])
            if made is not None:
                self.act("file_tracker_item", f"{name}#{issue} climbed the whole ladder: a builder's", kind=kind, source="coordinator:builder",
                         item=made, repo=self.control, number=0)
        self.act("unstick", f"the ladder: rung 4 on {name}#{issue} ({klass})", repo=name, number=issue, issue=issue, card=f"{name}#{issue}",
                 klass=klass, move="builder", reset=False, where="issue", pr=pr, request_id="", fields={"why": prompts.one_line(stop, 300),
                 "done_when": "", "title": ""}, refile=None, gave_up=False, writer="", labels=labels, line=ladder.words("builder", stop))
        self.act("for_builder", f"{name}#{issue} climbed the whole ladder", repo=name, number=issue, path="", labels=labels,
                 comment=ladder.words("builder", stop) + " The trail is on the builder's tracker ticket.")

    def ladder_files(self, name: str, pr: int) -> list:
        """The pull request's changed files for a builder's trail: each name
        with its lines added and removed, at most LADDER_FILES, then how many
        more. A list that cannot be read says so."""
        if not pr:
            return ["Files changed: no pull request."]
        try:
            files = self.gh.pull_files(self.org, name, pr, max_pages=2)
        except GitHubError as error:
            return [f"Files changed: pull request #{pr}'s files could not be read ({error.status})."]
        rows = [f"- {prompts.one_line(f.get('filename'), 200)} (+{int(f.get('additions') or 0)} -{int(f.get('deletions') or 0)})"
                for f in files if isinstance(f, dict) and f.get("filename")]
        more = len(rows) - LADDER_FILES
        return [f"Files changed ({len(rows)}) in pull request #{pr}:", *rows[:LADDER_FILES]] + ([f"- and {more} more"] if more > 0 else [])

    def capped_words(self, used: int, cap: int) -> str:
        return (f"The reviewer has reviewed this ticket {used} times over all its attempts, which is the cap (`max_reviews_per_ticket` in business.yml). "
                f"To give it more reviews, a person writes one line in a comment here, `agent-reviews-reset: ` and why in their own words; the count "
                "starts again from that line.")

    def latest_kept(self, repo: str, issue: int, since: datetime | None) -> dict | None:
        lines = [k for k in self.kept_lines if k["repo"] == repo and k["issue"] == issue and k["at"] is not None and (since is None or k["at"] >= since)]
        if not lines:
            return None
        kept = lines[-1]
        mode = "fix" if kept["contract"] == "none" else "new"
        if not self.run_ok(kept["run"], ("work.yml",), lambda p: p["kind"] == "work" and p["repo"] == repo and p["issue"] == issue and p["mode"] == mode,
                           at=kept["at"]):
            return None
        return kept

    def kept_for(self, repo: str, issue: int, since: datetime | None, mode: str = "new") -> dict | None:
        """The kept work to carry on in this ticket's next attempt
        (docs/how-it-works.md, "Kept work and the review cap"): the latest
        kept line since the label went on, converging or awaiting review,
        of the requested mode, younger than its retention (a day to spare), by
        a work run for this issue on the default branch, and not resumed
        already (no start since it, refunded starts aside). Else None, and
        the next attempt starts fresh with the earlier findings."""
        kept = self.latest_kept(repo, issue, since)
        if not kept:
            return None
        if ((mode == "fix") != (kept["contract"] == "none") or (mode == "fix" and not kept.get("pending_review"))
                or (not kept["converging"] and not kept.get("pending_review")) or self.now - kept["at"] >= timedelta(days=markers.KEPT_DAYS - 1)):
            return None
        # Its archive was gone when an attempt tried to carry it on (that run's refund line names it): not handed out again.
        if any(l["kind"] == "refund" and l.get("gone") == kept["run"] and l["repo"] == repo and l["issue"] == issue for l in self.run_lines):
            return None
        later = [l for l in self.run_lines if l["repo"] == repo and l["issue"] == issue and l["at"] is not None and l["at"] > kept["at"]]
        if len([l for l in later if l["kind"] == "start"]) > len([l for l in later if l["kind"] == "refund"]):
            return None
        return kept

    def kept_review_wait(self, kept: dict) -> str:
        unavailable = [e for e in self.verdicts(kept["repo"], kept["issue"]) if e.sha == kept["head"] and e.verdict == "unavailable"]
        pending_runs = {k["run"] for k in self.kept_lines if k.get("pending_review") and k["repo"] == kept["repo"]
                        and k["issue"] == kept["issue"] and k["head"] == kept["head"]
                        and self.run_ok(k["run"], ("work.yml",), lambda p: p["kind"] == "work" and p["repo"] == kept["repo"]
                                        and p["issue"] == kept["issue"], at=k["at"])}
        if max(len(unavailable), len(pending_runs)) >= self.cfg.limit("review_tries"):
            return "reviewer retry limit reached; completed work is preserved for reviewer recovery"
        if self.now - kept["at"] < timedelta(minutes=self.cfg.limit("review_retry_minutes")):
            return "completed work is preserved; waiting before retrying its unavailable reviewer"
        return ""

    def parked_line(self, repo: str, issue: int, epoch: str, run: int) -> dict | None:
        """This work's parked line by that run (docs/how-it-works.md, "A
        parked run"), checked like a start: written by the engine, in this
        label period, by a work run for this repository and issue, inside
        that run's lifetime. None when there is no such line."""
        for line in reversed(self.parked_lines):
            if line["repo"] == repo and line["issue"] == issue and line["epoch"] == epoch and line["run"] == run and line["at"] is not None:
                if self.run_ok(run, ("work.yml",), lambda p: p["kind"] == "work" and p["repo"] == repo and p["issue"] == issue, at=line["at"]):
                    return line
                return None
        return None

    def parked_for(self, repo: str, issue: int, epoch: str, since: datetime | None, *, before: datetime | None = None) -> dict | None:
        """The parked run to carry on in this ticket's next attempt: the
        latest parked line of this label period since the label went on,
        that checks out, younger than its archive's retention (a day to
        spare), and not carried on already (no start since it, refunded
        starts aside). Else None. `before` reconstructs eligibility when
        an owner removed a block, without counting later events."""
        at = self.now if before is None else before
        lines = [p for p in self.parked_lines if p["repo"] == repo and p["issue"] == issue and p["epoch"] == epoch and p["at"] is not None
                 and (before is None or p["at"] <= before) and (since is None or p["at"] >= since)]
        if not lines or at - lines[-1]["at"] >= timedelta(days=markers.KEPT_DAYS - 1):
            return None
        parked = self.parked_line(repo, issue, epoch, lines[-1]["run"])
        if parked is None or parked["at"] != lines[-1]["at"]:
            return None
        # Its archive was gone when an attempt tried to carry it on (that run's refund line names it): not handed out again.
        if any(l["kind"] == "refund" and l.get("gone") == parked["run"] and l["repo"] == repo and l["issue"] == issue
               and (before is None or l["at"] is not None and l["at"] <= before) for l in self.run_lines):
            return None
        later = [l for l in self.run_lines if l["repo"] == repo and l["issue"] == issue and l["at"] is not None and l["at"] > parked["at"]
                 and (before is None or l["at"] <= before)]
        if len([l for l in later if l["kind"] == "start"]) > len([l for l in later if l["kind"] == "refund"]):
            return None
        return parked

    def parked_refunded(self, repo: str, issue: int, epoch: str, run: int) -> bool:
        """Did a tick already take back the start of the attempt that run
        parked (its refund line, by a tick run)?"""
        return any(l["kind"] == "refund" and l.get("parked") == run and l["repo"] == repo and l["issue"] == issue and l["epoch"] == epoch
                   and self.run_ok(l["run"], ("tick.yml",), at=l["at"]) for l in self.run_lines)

    def parked_turn(self, name: str, number: int, epoch: str, since: datetime | None) -> bool:
        """A blocked ticket whose last run is parked on a question
        (docs/how-it-works.md, "A parked run"). Only a person's answer (an
        owner's or a member's, by the store's record; never an assumption
        note and never the lead's own) un-parks it: the bot takes
        `agent-blocked` off and the parked attempt's start is taken back.
        One that expired or was withdrawn is taken back too and goes to the
        coordinator's lane. The question must be the parked run's own, by the
        store's record of who asked it. False when there is no parked run."""
        parked = self.parked_for(name, number, epoch, since)
        if parked is None:
            return False
        q = f"Q-{parked['question']}"
        how = parking.settled(parked, self.questions)
        refunded = self.parked_refunded(name, number, epoch, parked["run"])
        lead_moves = self.unstick_policy is not None
        escalated = parked.get("why") == "escalate"
        if how == "lead" and escalated and not lead_moves:
            # A decision the run escalated instead of guessing (docs/how-it-works.md,
            # "Escalating a decision"): VECTOR's answer is the one it asked for.
            how = "lead_answer"
        if how == "lead" and lead_moves:
            # The lead moves stopped work (agentlib/unstick.py): its own answer
            # un-parks the run as a person's does; a decline is the lead's to
            # follow with a move (re-scope or drop), never left blocked.
            if (self.questions.get(parked["question"]) or {}).get("kind") == "decline":
                self.unstick_hints[(name, number)] = "declined"
                self.wait(name, number, "blocked", f"parked on {q}, which VECTOR declined: VECTOR re-scopes or drops it")
                return True
            how = "lead_answer"
        if how in ("person", "lead_answer"):
            by = "a person" if how == "person" else "VECTOR"
            self.act("unpark", f"{q}, which attempt {parked['attempt']} was parked on, was answered by {by}", repo=name, number=number, issue=number,
                     epoch=epoch, run=parked["run"], question=parked["question"], attempt=parked["attempt"], refund=not refunded, by=by)
            self.wait(name, number, "blocked", f"parked on {q}, which {by} answered: `{self.cfg.label('blocked')}` comes off, and the next attempt "
                                               "carries on from the parked work")
        elif how in ("expired", "withdrawn"):
            if not refunded:
                self.act("parked_ended", f"{q}, which attempt {parked['attempt']} was parked on, {how} unanswered", repo=name, number=number, issue=number,
                         epoch=epoch, run=parked["run"], question=parked["question"], attempt=parked["attempt"], refund=True, state=how, to_lead=lead_moves)
            if lead_moves:
                self.unstick_hints[(name, number)] = "blocked"
            self.wait(name, number, "blocked", f"parked on {q}, which {how} unanswered: " + ("VECTOR moves it on" if lead_moves else "on the coordinator's lane"))
        elif how in ("lead", "other"):
            self.wait(name, number, "blocked", f"parked on {q}; it was answered, but not by a person, and only a person's answer un-parks a run: remove "
                                               f"`{self.cfg.label('blocked')}` to carry on from the parked work")
        elif lead_moves and self.now - parked["at"] >= timedelta(hours=getattr(self.unstick_policy, "pick_after_hours", 2) + PARKED_GRACE_HOURS):
            # Still open well past the company's pick time: VECTOR's answering
            # had its chance, and its ghost's-own-pick rule (lead/answering.py) its time, and
            # neither settled it (a widening, no pick, or a note the store never offers again).
            # VECTOR moves it on like one that expired: rules, narrows or drops it, never a
            # card that waits for ever. A founders' kind of ticket stays his (unstick_cards).
            hours = int((self.now - parked["at"]).total_seconds() // 3600)
            self.unstick_hints[(name, number)] = "blocked"
            self.wait(name, number, "blocked", f"parked on {q}, unanswered for {hours} h, past the company's time for it: VECTOR moves it on")
        elif escalated:
            self.wait(name, number, "blocked", f"parked on {q}, a decision it escalated: it carries on from where it stopped when VECTOR or a person "
                                               f"answers {q}")
        else:
            self.wait(name, number, "blocked", f"parked on {q}: it carries on from where it stopped when a person answers {q}")
        return True

    def fix_or_stuck(self, repo: dict, pull: dict, issue: int, item: markers.WorkItem, epoch: str, since: datetime | None, reason: str, what: str):
        name, number = repo["name"], pull["number"]
        starts = len(item.starts)
        restarted = self.unstick_pr_restart(name, issue)
        fix_starts, was_restarted = item.fix_starts, item.restarted
        if restarted is not None:
            # The lead started this pull request again (a ruling, a narrower "Done when" or the other
            # writer, agentlib/unstick.py): its starts count from then, as when a person takes the stuck
            # label off. Fix rounds reset too (a ladder rung, agentlib/ladder.py).
            since_restart = [e for e in item.starts if e.get("at") is not None and e["at"] > restarted]
            starts = len(since_restart)
            fix_starts = len([e for e in since_restart if e.get("mode") == "fix"])
            was_restarted = any(e.get("mode") == "restart" for e in since_restart)
        rounds = self.cfg.limit("max_fix_attempts")

        def stuck(why: str):
            self.ladder_or_stuck(
                name, issue, number, f"{what}; {why}", epoch, since,
                comment=(
                    f"The agent has stopped on this pull request: {what}, and {why}.{self.last_word(name, issue)}\n\n"
                    f"Needs a person: fix it by hand and remove the `{self.cfg.label('stuck')}` label "
                    "(the system reviews a person's push and merges it once it is green and approved), or close the pull request."
                ),
            )

        if self.ledger_gap(name, issue, item, since):
            facts = self.pull_facts.get((name, number)) or {}
            # Nothing moves it but a person: on the coordinator's lane once it has had no progress for `stall_hours` (agentlib/stall.py).
            self.stall_step(name, issue, number, (pull.get("head") or {}).get("sha", ""), "ledger", facts.get("progress"), draft=bool(pull.get("draft")))
            self.wait(name, number, "ledger", "the run ledger has fewer starts than there were runs; not starting more until that is explained")
            self.warnings.append(f"{name}#{number}: run ledger lines are missing")
            return
        pending = self.latest_kept(name, issue, since)
        if pending and pending.get("pending_review") and pending["contract"] == "none":
            kept = self.kept_for(name, issue, since, mode="fix")
            held = ("the kept fix archive is no longer eligible; recover its review before starting another writer" if kept is None else
                    "the PR moved since the kept fix; resolve the preserved commits before starting another writer"
                    if kept["base"] != (pull.get("head") or {}).get("sha") else self.kept_review_wait(kept))
            if held:
                self.wait(name, number, "review", held)
                return
            task = item.task
            if not task:
                current = self.gh.issue(self.org, name, issue)
                task = tasks.read(self.gh, self.cfg, name, current, since, self.tracker_vouch(name, issue)).fingerprint
            resume = {"prior": f"{kept['run']}.{kept['archive']}.{kept['sha256']}.{kept['head']}.{kept['base']}.none"}
            if kept.get("session"):
                resume["prior"] += f".r{kept['session']['artifact']}.{kept['session']['sha256']}"
            self.dispatch_work(repo, issue, "fix", f"completed fix {kept['head'][:12]} awaits review; reuse its exact archive without rewriting",
                               epoch, task, starts + 1, pr=number, reason="resume", resume=resume, review_only=kept)
            return
        if starts >= self.cap:
            return stuck(f"agents have been started on it {starts} times (the limit is {self.cap})")
        if reason == "review" and self.rejections(name, issue, since) >= self.cfg.limit("max_review_rounds"):
            # A person's `agent-reviews-reset:` line starts this count again too
            # (agentlib/reviewcap.py): a pull request released with one on
            # 2026-12-01 stopped again at once on its old verdicts.
            try:
                found = reviewcap.reset(self.gh.comments(self.org, name, issue), self.cfg.allowed_actors, self.cfg.bot_login)
            except GitHubError:
                found = None
            after = max(since, found[0]) if found and since is not None else (found[0] if found else since)
            # The lead's one reset (agentlib/unstick.py) starts this count again as a person's line does.
            lead = self.unstick_reset_at(name, issue)
            if lead is not None:
                after = max(after, lead) if after is not None else lead
            if (not found and lead is None) or self.rejections(name, issue, after) >= self.cfg.limit("max_review_rounds"):
                return stuck(f"the reviewer has turned it down {self.cfg.limit('max_review_rounds')} times")
        if reason == "review":
            halted = self.findings_stop(name, issue, since)
            if halted:
                return stuck(halted)
        counted = self.reviews_used(name, issue)
        if counted is None:
            self.wait(name, number, "queued", "could not read the issue's comments to check its review cap; trying again next tick")
            return
        if counted[0] >= counted[1]:
            return stuck(f"it has had {counted[0]} reviews, the cap. {self.capped_words(*counted)}")
        what += f"; {reviewcap.words(counted[0] + 1, counted[1])}"
        task = item.task
        if not task:
            # A pull request that no recorded run started (opened by hand):
            # fingerprint the issue as it is now.
            current = self.gh.issue(self.org, name, issue)
            task = tasks.read(self.gh, self.cfg, name, current, since, self.tracker_vouch(name, issue)).fingerprint
        if reason != "review" and fix_starts >= rounds:
            if was_restarted:
                return stuck(f"{rounds} fix rounds and a clean restart did not make it green")
            # The fix rounds are used up: one clean restart, from the default
            # branch, with a brief that says what failed. The old pull request
            # is closed and its branch removed by the tick.
            self.dispatch_work(
                repo, issue, "new", f"{what}; {rounds} fix rounds used: one clean restart (start {starts + 1} of {self.cap})", epoch, task, starts + 1,
                reason="restart", restart={"pr": number, "branch": (pull.get("head") or {}).get("ref")},
            )
            return
        self.dispatch_work(repo, issue, "fix", f"{what}; start {starts + 1} of {self.cap}", epoch, task, starts + 1, pr=number, reason=reason)

    def stale_working(self, repo: dict, item: dict, issue: int, epoch: str) -> bool:
        """Handles an item carrying the working label. Returns True when the
        label is stale and something was planned for it."""
        name, number = repo["name"], item["number"]
        if (name, issue) in self.active_work:
            self.wait(name, number, "working", "an agent run is in progress")
            return False
        found = _last_labeled(self.gh.issue_events(self.org, name, number), self.cfg.label("working"))
        limit = timedelta(minutes=self.cfg.limit("timeout_minutes") + STALE_EXTRA_MINUTES)
        age = self.now - found[1] if found else limit + timedelta(seconds=1)
        if age <= limit:
            self.wait(name, number, "working", f"marked working {int(age.total_seconds() // 60)} min ago; waiting for its run")
            return False
        minutes = int(age.total_seconds() // 60)
        working = self.cfg.label("working")
        if self.outage:
            # A run lost to GitHub's own outage is not the ticket's fault.
            self.wait(name, number, "working", f"its run has not reported back for {minutes} min, but {self.outage}: not counted as stale while it lasts")
            return False
        if self.item(name, issue, epoch).stale >= 1:
            # It happened before: a run that never reports back is not going
            # to start reporting. Stop here instead of starting it for ever.
            self.act(
                "stuck", f"`{working}` went stale a second time: the runs for it never report back", repo=name, number=number, clear_working=True,
                comment=(
                    f"For the second time a run for this ended without reporting back (the `{working}` label was {minutes} minutes old and "
                    "no run was in progress). The system has stopped starting agents on it.\n\n"
                    f"Needs a person: look at the work runs in the control repository, then remove `{self.cfg.label('stuck')}` (that one step; "
                    f"leave `{self.cfg.label('ready')}` on) to start over."
                ),
            )
            return True
        self.act(
            "clear_working", f"`{working}` is {minutes} min old and no run is in progress",
            repo=name, number=number, issue=issue, epoch=epoch,
            comment=(
                f"Cleared a stale `{working}` label: it was {minutes} minutes old and no agent run "
                "is in progress (the run was cancelled, or died before it could clean up). The next tick looks at this again; "
                "if it happens once more the system stops and asks for a person."
            ),
        )
        return True

    def edited_since(self, name: str, number: int, events: list[dict], since: datetime) -> str:
        """Why the task may not be the one that was handed over, or ''.

        After the label went on, only people in allowed_actors may have
        changed the title or the text. If the history cannot be read, or a
        revision was deleted from it, the answer is "cannot tell", which is a
        refusal too."""
        for event in events:
            if event.get("event") == "renamed" and event.get("created_at") and markers.parse_time(event["created_at"]) > since:
                if _login(event, "actor") not in self.cfg.allowed_actors:
                    return f"its title was changed by {_login(event, 'actor') or 'an unknown account'} after the label went on"
        try:
            edits = self.gh.issue_edits(self.org, name, number)
        except GitHubError:
            return "its edit history could not be read"
        for edit in edits:
            try:
                if edit.get("deleted_at") and markers.parse_time(edit["deleted_at"]) > since:
                    return "a revision of its text was deleted after the label went on"
                if markers.parse_time(edit["at"]) > since and edit.get("editor") not in self.cfg.allowed_actors:
                    return f"its text was edited by {edit.get('editor') or 'an unknown account'} after the label went on"
            except (ValueError, TypeError, KeyError):
                return "its edit history could not be read"
        return ""

    def too_large_turn(self, repo: dict, item: dict, number: int) -> bool:
        """A stuck ticket whose last stop was a run too large for one change
        (the run's record): cut into parts by the size check (sizeplan
        `large_gate`). True when that is under way or done."""
        name = repo["name"]
        reads = self.__dict__.setdefault("_too_large_reads", [0])
        if reads[0] >= PREFLIGHT_READS:
            return False
        reads[0] += 1
        comments = sorted((c for c in self.gh.comments(self.org, name, number) if _login(c) == self.cfg.bot_login),
                          key=lambda c: str(c.get("created_at") or ""))
        stops = [c for c in comments if preflight.is_too_large(c.get("body") or "") or "Needs a person" in str(c.get("body") or "")]
        if not stops or not preflight.is_too_large(stops[-1].get("body") or ""):
            return False
        found = self.started_at(name, number, self.gh.issue_events(self.org, name, number))
        epoch = markers.epoch_of(found[1]) if found else "0"
        return self.large_gate(repo, item, number, epoch, stops[-1].get("body") or "")

    def own_waits(self, body, repo: str = "", number: int = 0) -> list:
        """A ticket's `waits-on:` lines, but its free-text ones once the lead
        lifted them (agentlib/unstickplan.py `lifted`)."""
        waiting_for = groom_mod.waits_on(str(body or ""))
        if waiting_for and repo and self.unstick_policy is not None and self.lifted(repo, number):
            waiting_for = [w for w in waiting_for if w["kind"] not in unstick_mod.FREE_WAITS]
        return waiting_for

    def parked_on(self, body, repo: str = "", number: int = 0) -> list:
        """The `waits-on:` lines of a ticket's text that do not hold yet ([]
        for none). A ticket whose lines do not hold is parked, whatever else
        its labels say: no one's decision holds it (decided 2026-12-01,
        when a ticket and its pull request, parked by the coordinator
        with such a line, stayed a stuck card for a person)."""
        waiting_for = self.own_waits(body, repo, number)
        if not waiting_for:
            return []
        open_refs, every_listed = self.tracker_open_refs()
        return self.waits_met(waiting_for, open_refs, every_listed)[1]

    def handle_issue(self, repo: dict, item: dict, candidates: list):
        name, number = repo["name"], item["number"]
        labels = _labels(item)
        ready = self.cfg.label("ready")
        if self.cfg.label("stuck") in labels:
            unmet = self.parked_on(item.get("body"), name, number)
            if unmet:
                self.wait(name, number, "parked", "waits on: " + "; ".join(w["line"] for w in unmet))
                return
            if self.unstick_policy is not None and self.too_large_turn(repo, item, number):
                return
            if self.unstick_policy is not None and self.stop_files(name, number):
                stuck_found = self.started_at(name, number, self.gh.issue_events(self.org, name, number))
                if stuck_found and self.hold_for_file(name, number, markers.epoch_of(stuck_found[1])):
                    return
            self.stuck_updated.append(item.get("updated_at"))
            self.wait(name, number, "stuck", "labelled stuck; needs a person")
            return
        if (name, number) in choices_mod.paused_issues(getattr(self, "choice_lines", []), self.lead_line_ok):
            self.wait(name, number, "paused", "an owner paused it; it starts again when they resume it")
            return
        events = self.gh.issue_events(self.org, name, number)
        lagging = events_lag(events, labels, {self.cfg.label(key) for key in ("ready", "stuck", "blocked", "working")})
        if lagging:
            # GitHub's list of the issue's events has not caught up with its labels (a
            # ticket relabelled two seconds before the read had its old labelling counted).
            # Nothing is decided on the old story: the next pass reads it again.
            self.wait(name, number, "queued", f"GitHub's events have not caught up with its `{lagging}` label yet; read again next tick")
            return
        found = self.started_at(name, number, events)
        epoch = markers.epoch_of(found[1]) if found else "0"
        if self.cfg.label("working") in labels:
            self.stale_working(repo, item, number, epoch)
            return
        if (name, number) in self.active_work:
            self.wait(name, number, "working", "an agent run is in progress")
            return
        if not found:
            latest = _last_labeled(events, ready)
            who = latest[0] if latest and latest[0] else "an unknown account"
            if latest and latest[0] == self.cfg.bot_login:
                why = (f"`{ready}` was applied by the bot, but no schedule digest in the control repo lists this ticket and the Lead ledger has no "
                       "start line for it; a person must apply the label")
            else:
                why = f"`{ready}` was applied by {who}, who is not in allowed_actors; that labelling starts nothing"
            self.wait(name, number, "untrusted", why)
            return
        actor, labeled_at = found
        if self.cfg.is_trial(name):
            self.trial_labelled[(name, number)] = (labeled_at, epoch)
        blocked = _last_labeled(events, self.cfg.label("blocked"))
        if self.cfg.label("blocked") in labels and (not blocked or blocked[1] >= labeled_at):
            closed = self.blocked_on_closed(name, number) if self.unstick_policy is not None else None
            if closed is not None:
                # Its stop says a closed file stopped it: a builder's, never a
                # question for VECTOR (decided 2026-12-02, as for the pre-flight).
                self.for_builder(repo, item, number, closed, True)
                return
            if not self.parked_turn(name, number, epoch, labeled_at):
                if self.unstick_policy is not None and self.hold_for_file(name, number, epoch):
                    return
                if self.unstick_policy is not None:
                    # The lead answers what the agent asked, re-scopes or drops it (agentlib/unstick.py).
                    self.unstick_hints[(name, number)] = "blocked"
                    self.wait(name, number, "blocked", "the agent said it cannot do this honestly as asked: VECTOR decides what it asked")
                    return
                self.wait(name, number, "blocked", f"the agent said it cannot do this honestly; remove `{self.cfg.label('blocked')}` after deciding what it asked")
            return

        work = self.item(name, number, epoch)
        branch_pulls = self.gh.pulls_for_branch(self.org, name, markers.branch_for(number), state="all")
        for pull in branch_pulls:
            if pull.get("state") == "open":
                self.wait(name, number, "has-pr", f"pull request #{pull['number']} is open for it")
                return
            ended = pull.get("merged_at") or pull.get("closed_at")
            if ended and markers.parse_time(ended) >= labeled_at and not (work.restart_begun and not pull.get("merged_at")):
                how = "merged" if pull.get("merged_at") else "closed without merging"
                self.wait(name, number, "has-pr", f"pull request #{pull['number']} was {how} after the label went on; close the issue, or re-apply `{ready}` to start again")
                return

        if self.ledger_gap(name, number, work, labeled_at):
            # Nothing moves it but a person: on the coordinator's lane once it has had no progress for `stall_hours` (agentlib/stall.py).
            self.stall_step(name, number, 0, "", "ledger", self.stall_progress(name, number, (item.get("updated_at"),)))
            self.wait(name, number, "ledger", "the run ledger has fewer starts than there were runs; not starting more until that is explained")
            self.warnings.append(f"{name}#{number}: run ledger lines are missing")
            return
        starts = len(work.starts)

        def stuck(why: str, text: str):
            self.ladder_or_stuck(name, number, number, why, epoch, labeled_at, comment=(
                f"{text}{self.last_word(name, number)}\n\n"
                f"Needs a person: do it by hand, or make the issue clearer and remove `{self.cfg.label('stuck')}`: that one step starts a fresh count "
                f"(leave `{ready}` on)."
            ))

        if starts >= self.cap:
            return stuck(f"{starts} of {self.cap} starts used and no pull request", f"Agents have been started on this issue {starts} times since `{ready}` went on (the limit is {self.cap}) and none produced a pull request that passed the checks and the reviewer.")
        rounds = self.cfg.limit("max_review_rounds")
        try:
            self.verdict_scope(name, number)
        except (effectivescope.ScopeError, GitHubError) as error:
            self.wait(name, number, "scope", f"acceptance scope held: {error}")
            return
        counted = self.reviews_used(name, number)
        if counted is None:
            self.wait(name, number, "queued", "could not read the issue's comments to check its review cap; trying again next tick")
            return
        if counted[0] >= counted[1]:
            # The cap over all attempts: narrowed once (rule 8), else a person,
            # with what was tried.
            narrow = self.narrow_gate(repo, item, number, epoch, labeled_at, rounds)
            if narrow == "":
                return
            return stuck(f"{counted[0]} reviews, the review cap" + (", and it could not be narrowed" if narrow else ""),
                         self.capped_words(*counted) + (f" {narrow}" if narrow else ""))
        if self.rejections(name, number, labeled_at) >= rounds:
            # The size check (agentlib/sizeplan.py): narrowed into smaller
            # tickets with what the reviews objected to, before it goes to a
            # person; a person's only when it cannot be narrowed.
            narrow = self.narrow_gate(repo, item, number, epoch, labeled_at, rounds)
            if narrow == "":
                return
            if narrow:
                return stuck(f"the reviewer turned it down {rounds} times and it could not be narrowed",
                             f"The reviewer has turned down {rounds} attempts at this issue since `{ready}` went on. {narrow}")
            return stuck(f"the reviewer turned it down {rounds} times", f"The reviewer has turned down {rounds} attempts at this issue since `{ready}` went on; a fix gets one more review, not more.")
        # After the size check's narrowing had its turn (above): two rounds with findings left go to
        # the lead's moves, not to more rounds.
        halted = self.findings_stop(name, number, labeled_at)
        if halted:
            return stuck(halted, f"The agent has stopped on this issue: {halted}.")
        if starts == 0 and _login(item) not in self.cfg.allowed_actors:
            # An issue someone else opened is handed over on what the person
            # who applied the label could read. If it holds text they may not
            # have seen, it is not started; no start is counted.
            system = _login(item) == self.cfg.bot_login
            hidden = tasks.hidden_text(item.get("title"), item.get("body"), system_text=system)
            if hidden:
                # The system's own issue is checked too (its text came from a
                # tracker item or a ghost's proposal), but it is not an
                # outside author's, and it says so.
                whose = "this issue the system filed" if system else "this issue from an outside author"
                self.act(
                    "stuck", f"refused: {whose} contains hidden or collapsed text ({hidden})",
                    repo=name, number=number, label=self.cfg.label("blocked"),
                    comment=(
                        f"Refused: {whose} contains hidden or collapsed text ({hidden}). "
                        "Whoever applied the start label may not have seen all of it, so no agent was started on it.\n\n"
                        "Needs a person: copy what you want done into a new issue of your own (a comment here is not read as the task), "
                        f"or have the hidden parts taken out of this one and then remove `{self.cfg.label('blocked')}` (that one step; leave `{ready}` on)."
                    ),
                )
                return
        if starts == 0:
            # The task is what a person in allowed_actors left there when
            # the label went on. Anything else changed since: refuse.
            changed = self.edited_since(name, number, events, labeled_at)
            if changed:
                self.act("stuck", f"the issue is not as it was handed over: {changed}", repo=name, number=number, comment=(
                    f"Agents were not started on this issue: {changed}. The issue was edited after it was handed to agents.\n\n"
                    f"Needs a person: read the issue as it is now, then remove `{self.cfg.label('stuck')}` (that one step; leave `{ready}` on)."
                ))
                return
            # Fingerprinted when it is actually started (below): the text,
            # and every source of an `agent-may-edit:` line that counts.
            task = ""
        else:
            # Every later start reuses the first start's fingerprint: the run
            # refuses if the issue no longer matches what the first run got.
            task = work.task
        # A clean restart whose dispatch failed after the old pull request was
        # closed: this start is that restart.
        restart = work.restart_begun and not work.restarted
        # What it waits on (its `waits-on:` lines; rules 2 and 6 of the
        # stopped tickets, 1 Dec 2026): parked, not started and not stuck,
        # until every line holds; then it starts by itself, no attempt spent.
        # The lines only ever hold work back, so whoever wrote them, they
        # widen nothing.
        waiting_for = self.own_waits(item.get("body"), name, number)
        if waiting_for:
            open_refs, every_listed = self.tracker_open_refs()
            _met, unmet = self.waits_met(waiting_for, open_refs, every_listed)
            if unmet:
                self.wait(name, number, "parked", "waits on: " + "; ".join(w["line"] for w in unmet))
                return
        # An experiment (agentlib/experiments.py) starts only once
        # the replay suite kept it.
        if starts == 0 and not restart and self.experiment_hold(name, number, item):
            return
        # What it needs of the machine (agentlib/envfit.py): a
        # need the shell lacks, said in its text or learned from its last
        # stop, holds it off the shell; out of memory sends the next start
        # one sandbox size up.
        lane = self.lane_hold(repo, item, number, labeled_at, starts)
        if lane:
            self.wait(name, number, "needs-lane", lane)
            return
        # Are the rules certain to refuse it (agentlib/preflight.py)? Then no
        # run is spent: one comment and a "Needs a file opened" card.
        if not restart and self.preflight_hold(repo, item, number, epoch, labeled_at, starts):
            return
        # The size check before the first start (agentlib/sizeplan.py):
        # held for it, split, or not started as a duplicate.
        if starts == 0 and not restart and not self.size_gate(repo, item, number, epoch, labeled_at):
            return
        candidates.append((labeled_at, name, number, repo, actor, starts, epoch, task, restart, item, branch_pulls))

    def lane_hold(self, repo: dict, item: dict, number: int, labeled_at, starts: int) -> str:
        """Why this ticket does not start on the shell (agentlib/envfit.py),
        or '' to go on. Before a start: what its text says it
        needs, against business.yml's `environment.lacks`. After a start: its
        newest stop since the label, when the reason was its machine's
        (network refused, a missing tool, out of memory) and the lab has not
        changed the shell since (`environment.fixed_since`): never the same
        lane again. Out of memory is not held: the next start goes one
        sandbox size up (`env_bigger`), and only a ticket already on the
        largest is."""
        name = repo["name"]
        lacks = set(self.cfg.environment_lacks)
        said = envfit.text_needs(item.get("title") or "", item.get("body") or "", _labels(item)) & lacks
        stop = None
        if starts:
            try:
                comments = self.gh.comments(self.org, name, number)
            except GitHubError as error:
                self.warnings.append(f"{name}#{number}: could not read its last stop ({error.status}); started as it is")
                comments = []
            stops = [c for c in comments if _login(c) == self.cfg.bot_login and str(c.get("body") or "").startswith(envfit.STOP_HEADING)
                     and markers.parse_time(c.get("created_at")) >= labeled_at]
            if stops:
                newest = max(stops, key=lambda c: str(c.get("created_at") or ""))
                at = markers.parse_time(newest.get("created_at"))
                found = envfit.stop_need(newest.get("body") or "")
                fixed = self.cfg.environment_fixed_since
                if found and not (fixed and fixed > at):
                    stop = found
        if stop and stop[0] == "memory":
            if self.lanes.sandbox(name) != "large":
                self.env_bigger[(name, number)] = "large"
                stop = None
        needs = sorted(said | ({stop[0]} if stop else set()))
        if not needs:
            return ""
        reshoot = False
        if self.MEDIA_RESHOOT.search(item.get("title") or ""):
            try:
                reshoot = self.gh.file_text(self.org, name, ".github/workflows/media-reshoot.yml", repo.get("default_branch") or "main")[0] is not None
            except GitHubError:
                reshoot = False
        what = "; ".join(envfit.words(n) for n in needs)
        why = (f"its last run stopped on its machine (\"{stop[1]}\")" if stop else "its text says it needs it")
        return f"it needs {what}, which the shell lacks: {why}; {envfit.route(needs[0], reshoot)}"

    MEDIA_RESHOOT = re.compile(r"re-shoot [0-9]+ picture", re.I)

    def stale_branch(self, name: str, number: int, pulls: list[dict]) -> dict | None:
        """The agent branch of an issue whose last pull request was closed
        without merging and that still holds exactly that pull request's
        commits, all the bot's: {branch, sha, pr}, for act to remove before
        the fresh attempt starts from the default branch. Without that the
        new run would start on the old commits (prepare builds on a leftover
        branch) and could only add to them: the push must be a fast-forward.

        None (the branch is left as it is) when there is no such branch,
        when the last pull request was merged or is open, when it was a
        person's, or when the branch moved after it was closed (someone
        pushed to it: their commits are not the system's to delete).
        Raises GitHubError when the branch or its commit cannot be read."""
        branch = markers.branch_for(number)
        ended = [p for p in pulls if p.get("state") != "open" and (p.get("merged_at") or p.get("closed_at"))]
        if not ended or any(p.get("state") == "open" for p in pulls):
            return None
        latest = max(ended, key=lambda p: p.get("merged_at") or p.get("closed_at") or "")
        head = latest.get("head") or {}
        if (latest.get("merged_at") or _login(latest) != self.cfg.bot_login or head.get("ref") != branch
                or (head.get("repo") or {}).get("full_name", "").lower() != f"{self.org}/{name}".lower()):
            return None
        sha = head.get("sha") or ""
        if not re.fullmatch(r"[0-9a-f]{40}", sha) or self.gh.branch_sha(self.org, name, branch) != sha:
            return None
        commit = self.gh.commit(self.org, name, sha)
        if _login(commit, "author") != self.cfg.bot_login or _login(commit, "committer") != self.cfg.bot_login:
            return None
        return {"branch": branch, "sha": sha, "pr": int(latest["number"])}

    def trial_behind(self, name: str, labeled_at) -> bool:
        """Does this ticket still stand behind the business's own work? Only a
        trial repository's, and only until `scope.trial_wait_minutes` after
        its start label."""
        return self.cfg.is_trial(name) and self.now < labeled_at + timedelta(minutes=self.cfg.trial_wait_minutes)

    def trial_notes(self) -> None:
        """A trial ticket a person labelled that has not started after
        TRIAL_SAY_MINUTES is told why on the ticket, once per labelling: its
        waits are kept out of the business's feed and Waits ledger, so the
        ticket is the one place that says it (docs/how-it-works.md, "Trial
        repositories")."""
        for wait in self.trial_waiting:
            name, number = wait.get("repo"), wait.get("number")
            if not number or wait.get("kind") in ("working", "has-pr", "stuck", "blocked", "ignored"):
                continue
            labelled = self.trial_labelled.get((name, number))
            if labelled is None or self.now - labelled[0] < timedelta(minutes=TRIAL_SAY_MINUTES):
                continue
            marker = f"<!-- agent-trial-wait epoch={labelled[1]} -->"
            try:
                said = any(_login(c) == self.cfg.bot_login and marker in (c.get("body") or "") for c in self.gh.comments(self.org, name, number))
            except GitHubError as error:
                self.warnings.append(f"{name}#{number}: could not read its comments to say why it waits ({error.status})")
                continue
            if said:
                continue
            place = self.trial_ahead.get((name, number))
            line = (f" At this tick it was number {place[0] + 1} in the line of ready tickets, and {place[1]} started." if place else "")
            until = labelled[0] + timedelta(minutes=self.cfg.trial_wait_minutes)
            turn = (f"behind the business's own work until {until.astimezone(self.cfg.tz).strftime('%H:%M %Z')}, then by its own turn"
                    if self.now < until else "by its own turn now, its place set by its start label's time like any other ticket")
            self.act("note", f"a trial ticket waiting since {markers.iso(labelled[0])}: said why on the ticket", repo=name, number=number, comment=(
                f"{marker}\nNot started yet: {wait.get('why')}.\n\n"
                f"This repository is a trial repository (business.yml `scope.trial_repos`): its tickets wait in the same line as the business's "
                f"own work. This one is {turn} (`scope.trial_wait_minutes`: {self.cfg.trial_wait_minutes}).{line} "
                "It starts by itself when there is room; nothing to do. This is said once for this labelling."))

    def start_new_work(self, candidates: list):
        # Oldest start label first; a trial repository's ticket (business.yml
        # `scope.trial_repos`) behind every ticket of the business's own until
        # `scope.trial_wait_minutes` after its label, then by its label's time.
        # What the owner asked for (its text quotes him, groom.owner_asked) goes
        # before the system's own proposals and the rest (the coordinator, 2026-12-02).
        candidates.sort(key=lambda c: (self.trial_behind(c[1], c[0]),
                                       0 if groom_mod.owner_asked(f"{c[9].get('title') or ''}\n{c[9].get('body') or ''}") else 1, c[0], c[1], c[2]))
        cap = self.cfg.limit("max_new_work_per_tick")
        started = 0
        for place, (labeled_at, name, number, repo, actor, starts, epoch, task, restart, item, branch_pulls) in enumerate(candidates):
            if self.cfg.is_trial(name):
                self.trial_ahead[(name, number)] = (place, started)
            if started >= cap:
                self.wait(name, number, "queued", f"ready; this tick already started {cap} (max_new_work_per_tick)")
                continue
            if not task:
                try:
                    task = tasks.read(self.gh, self.cfg, name, item, labeled_at, self.tracker_vouch(name, number)).fingerprint
                except GitHubError as error:
                    # Who wrote the issue and its comments decides which
                    # opt-in lines count. Unreadable: not started on a guess.
                    self.wait(name, number, "queued", f"could not read who wrote the issue and its comments ({error.status}); trying again next tick")
                    self.warnings.append(f"{name}#{number}: {error.status} {error.message}")
                    continue
            try:
                stale = self.stale_branch(name, number, branch_pulls)
            except GitHubError as error:
                # A leftover branch that cannot be looked at is not removed
                # on a guess, and a run started on it might not be able to
                # push: not started this tick.
                self.wait(name, number, "queued", f"could not read the agent branch or its commit ({error.status}); trying again next tick")
                self.warnings.append(f"{name}#{number}: {error.status} {error.message}")
                continue
            why = f"`{self.cfg.label('ready')}` applied by {actor} at {markers.iso(labeled_at)}"
            if starts:
                why += f"; start {starts + 1} of {self.cap}: the earlier attempt produced nothing that could be published"
            counted = self.reviews_used(name, number) or (0, self.cfg.limit("max_reviews_per_ticket"))
            why += f"; {reviewcap.words(counted[0] + 1, counted[1])}"
            kept = self.kept_for(name, number, labeled_at) if not restart else None
            pending = self.latest_kept(name, number, labeled_at)
            if pending and pending.get("pending_review"):
                held = ("the kept archive awaiting review is no longer eligible; recover it before starting another writer"
                        if kept is None else self.kept_review_wait(kept))
                if held:
                    self.wait(name, number, "review", held)
                    continue
            # A parked run (docs/how-it-works.md, "A parked run"), when it is newer than any kept work:
            # its attempt's start may have been taken back, so it is looked for with no start counted.
            parked = self.parked_for(name, number, epoch, labeled_at) if not restart else None
            if parked and kept and kept["at"] > parked["at"]:
                parked = None
            if parked:
                kept = parked
                why += f"; carries on attempt {parked['attempt']}'s parked work at {parked['head'][:12]} (it was parked on Q-{parked['question']})"
            elif kept:
                why += f"; carries on attempt {kept['attempt']}'s kept work at {kept['head'][:12]} (" + ("awaiting review" if kept.get("pending_review") else "it was converging") + ")"
            if stale:
                why += f"; first removes {stale['branch']}, left over from pull request #{stale['pr']} that was closed without merging, so it starts from the default branch"
            grant = self.grant_for(name, number, epoch, item, labeled_at) if starts else None
            if grant is not None:
                why += f"; the tick opens {grant['path']}, which the ticket names (a grant)"
            # With the writer's session kept beside it, when there is one (docs/how-it-works.md, "The writer's session").
            resume = ({"prior": f"{kept['run']}.{kept['archive']}.{kept['sha256']}.{kept['head']}.{kept['base']}.{kept['contract']}"
                       + (f".r{kept['session']['artifact']}.{kept['session']['sha256']}" if kept.get("session") else "")} if kept else None)
            if self.dispatch_work(repo, number, "new", why, epoch, task, starts + 1,
                                  reason="restart" if restart else ("parked" if parked else "resume" if kept else ""), as_restart=restart,
                                  stale_branch=None if kept else stale, resume=resume, labelled=(actor, labeled_at),
                                  review_only=kept if kept and kept.get("pending_review") else None):
                started += 1
                if grant is not None:
                    # Only for a start that goes out; act.py writes it before the start (ORDER).
                    self.act("grant", f"the tick opens {grant['path']} for this ticket's next attempt: its own text, written by a member, names it",
                             repo=name, issue=number, epoch=epoch, path=grant["path"], reason=grant["why"])

    # ------------------------------------------------------- pull requests

    def not_ours(self, repo: dict, item: dict):
        """A pull request with the agents' label that a person opened. The
        system never fixes, restarts, closes or merges it. If it sits on an
        agent branch, that is said on it, once."""
        name, number = repo["name"], item["number"]
        author = _login(item) or "someone else"
        head = (self.gh.pull(self.org, name, number).get("head") or {}).get("ref", "")
        why = f"labelled `{self.cfg.label('pr')}` but opened by {author}, not by the bot; the system leaves it alone"
        if markers.issue_from_branch(head) is None:
            self.wait(name, number, "ignored", why)
            return
        said = any(_login(c) == self.cfg.bot_login and markers.NOT_OURS in (c.get("body") or "") for c in self.gh.comments(self.org, name, number))
        if said:
            self.wait(name, number, "ignored", why)
            return
        self.act("note", why, repo=name, number=number, comment=(
            f"{markers.NOT_OURS}\nThis pull request has the `{self.cfg.label('pr')}` label and comes from an agent branch, but a person opened it, not the agents' bot. "
            "The agent system only works on pull requests it opened itself: it will not fix, restart, close or merge this one, and no agent is started "
            "on the issue while this pull request is open. Review and merge it by hand, or close it to hand the issue back to the agents."
        ))

    def handle_pull(self, repo: dict, item: dict):
        name, number = repo["name"], item["number"]
        labels = _labels(item)
        pull = self.gh.pull(self.org, name, number)
        head, base = pull.get("head") or {}, pull.get("base") or {}
        issue = markers.issue_from_branch(head.get("ref", ""))
        if issue is None:
            self.wait(name, number, "ignored", f"head branch `{head.get('ref')}` is not agent/issue-<N>")
            return
        if (head.get("repo") or {}).get("full_name") != (base.get("repo") or {}).get("full_name"):
            self.wait(name, number, "ignored", "the head branch is in another repository")
            return
        if base.get("ref") != repo.get("default_branch"):
            self.wait(name, number, "ignored", f"targets `{base.get('ref')}`, not the default branch")
            return
        # `times`: what the stall pass counts as progress, from what this read already has (agentlib/stallplan.py).
        self.pull_facts[(name, number)] = {"issue": issue, "draft": bool(pull.get("draft")), "times": [pull.get("updated_at"), pull.get("created_at")]}
        if self.cfg.trackers:
            # For what the tick tells the trackers (handle_tickets); no decision reads it.
            self.plane_pulls[(name, issue)] = {"pr": number, "delivered": trackers.receipt_summary(pull.get("body") or ""),
                                               "stuck": self.cfg.label("stuck") in labels}
        if self.stall_on() and self.cfg.label("builder") in _labels((self.open_issues.get(name) or {}).get(issue) or {}):
            # On the coordinator's lane (a stall's tries ran out, or the ladder's last rung): a builder has it,
            # and nothing here starts, re-reviews or climbs it again until `agent-builder` comes off.
            self.wait(name, number, "for-builder", f"#{issue} is labelled `{self.cfg.label('builder')}`: a builder has it")
            return
        if self.cfg.label("stuck") in labels:
            self.stuck_pulls[(name, issue)] = number
        try:
            _, early_scope = self.verdict_scope(name, issue)
        except (effectivescope.ScopeError, GitHubError) as error:
            self.wait(name, number, "scope", f"acceptance scope held: {error}")
            return
        review_only = bool(early_scope is not None and early_scope.reconciliation)
        if self.cfg.label("stuck") in labels and not review_only:
            # Parked by its issue's `waits-on:` lines: not a stuck card.
            try:
                unmet = self.parked_on((self.gh.issue(self.org, name, issue) or {}).get("body"), name, issue)
            except GitHubError:
                unmet = []
            if unmet:
                self.wait(name, number, "parked", f"#{issue} waits on: " + "; ".join(w["line"] for w in unmet))
                return
            # For the lead's moves on stopped tickets (agentlib/unstickplan.py).
            self.stuck_pulls[(name, issue)] = number
            self.stuck_updated.append(pull.get("updated_at"))
            self.wait(name, number, "stuck", "labelled stuck; needs a person")
            return
        # The work item: the issue, counted from when its start label went on
        # by someone whose labelling counts.
        try:
            events = self.gh.issue_events(self.org, name, issue)
            found = self.started_at(name, issue, events)
        except GitHubError:
            events, found = [], None
        epoch = markers.epoch_of(found[1]) if found else "0"
        since = found[1] if found else None
        # The system's own label changes on the issue are progress (agentlib/stallplan.py).
        self.pull_facts[(name, number)]["times"] += [e.get("created_at") for e in events if e.get("event") in ("labeled", "unlabeled")
                                                     and _login(e, "actor") == self.cfg.bot_login]
        # A fix run that said "this cannot be done honestly" marked the issue.
        # Nothing more happens here until a person whose labelling counts
        # re-applies the start label.
        blocked = _last_labeled(events, self.cfg.label("blocked"))
        if blocked and (not found or blocked[1] >= found[1]) and not review_only:
            self.wait(name, number, "blocked", f"the agent said it cannot do this honestly; remove `{self.cfg.label('blocked')}` from #{issue} after deciding what it asked")
            return
        if self.cfg.label("working") in labels:
            self.stale_working(repo, item, issue, epoch)
            return
        if (name, issue) in self.active_work:
            self.wait(name, number, "working", "an agent run is in progress")
            return
        if mergequeue.LABEL in labels:
            # In the coordinator's merge queue (agentlib/mergequeue.py): it is merging. Its
            # checks there, and the default branch moving meanwhile, are the queue's; a new
            # push takes it out, and one the queue took out comes back here without the label.
            self.wait(name, number, "merge", f"in the merge queue at {head.get('sha', '')[:12]}: tested on `{repo.get('default_branch')}` "
                                              "with the entries ahead of it, and merged when every check there is green")
            return
        work = self.item(name, issue, epoch)

        try:
            scope_inputs, scope = self.verdict_scope(name, issue)
            if scope is not None:
                effectivescope.check_review(self.scope_reads, self.cfg, scope_inputs, head.get("sha", ""), scope, target=self.gh)
                epoch = scope_inputs["epoch"]
                since = markers.parse_epoch(epoch)
                work = self.item(name, issue, epoch)
        except (effectivescope.ScopeError, GitHubError) as error:
            self.wait(name, number, "scope", f"acceptance scope held: {error}")
            return

        sha = head.get("sha", "")
        ci: dict = {}
        state, failed, pending = commit_state(self.gh, self.org, name, sha, base.get("ref") or repo.get("default_branch") or "", number, seen=ci)
        facts = self.pull_facts[(name, number)]
        facts["times"].append(ci.get("finished"))
        # The newest progress on it (agentlib/stallplan.py): what decides whether it stalled.
        progress = facts["progress"] = self.stall_progress(name, issue, facts["times"])
        draft = bool(pull.get("draft"))
        if review_only:
            entries = [entry for entry in self.verdicts(name, issue) if entry.sha == sha]
            final = [entry for entry in entries if entry.verdict != "unavailable"]
            if final and not final[-1].mergeable:
                self.wait(name, number, "scope", "the existing head failed its reconciled review; no writer transition is authorized")
                return
            if state in ("failure", "pending") or pull.get("mergeable") is not True:
                self.wait(name, number, "checks", "the existing head needs green checks and a clean merge; review-only scope authorizes no fix run")
                return
            if not final:
                self.review_or_wait(repo, pull, issue, sha, entries, "review the existing head under its authenticated narrowing", work.task, epoch)
                return
            if self.cfg.label("stuck") in labels or (blocked and (not found or blocked[1] >= found[1])):
                self.wait(name, number, "merge", "the reconciled head is approved; ordinary stopped-label merge protection still applies")
                return
        if state == "pending":
            # Checks that have not finished in `stall_hours`: a conflict is rebased (it gets no new checks until it is),
            # anything else goes to the coordinator's lane, once per head (agentlib/stall.py).
            conflict = pull.get("mergeable") is False
            step = self.stall_step(name, issue, number, sha, "conflict" if conflict else "pending", progress, draft=draft,
                                   take=(lambda: self.fix_or_stuck(repo, pull, issue, work, epoch, since, "conflict",
                                                                   "it conflicts with the base branch, and its checks never finished")) if conflict else None)
            if step == "fix":
                return
            self.wait(name, number, "checks", f"waiting for {len(pending)} check(s): {', '.join(pending[:5])}")
            return
        if state == "failure":
            shown = ", ".join(failed[:8]) + (" and more" if len(failed) > 8 else "")
            self.fix_or_stuck(repo, pull, issue, work, epoch, since, "checks", f"failing checks: {shown}")
            return

        entries = [e for e in self.verdicts(name, issue) if e.sha == sha]
        if state == "none" and pull.get("mergeable") is False:
            # GitHub runs no pull request workflow while a pull request conflicts with its base, so no
            # check will come: its next step is the rebase, never a wait for checks.
            self.fix_or_stuck(repo, pull, issue, work, epoch, since, "conflict", "it conflicts with the base branch, so no checks run on it")
            return
        if state == "none":
            grace = timedelta(minutes=self.cfg.limit("no_checks_grace_minutes"))
            # Server-side times only decide this: the commit's own date is
            # written by whoever made the commit, so it can only make the wait
            # longer (capped at now), never shorter. A verdict for this commit
            # was written just before the system pushed it.
            base_times = [markers.parse_time(pull["created_at"])] + [e.at for e in entries if e.at]
            try:
                date = (((self.gh.commit(self.org, name, sha).get("commit") or {}).get("committer") or {}).get("date"))
                if date:
                    base_times.append(min(markers.parse_time(date), self.now))
            except (GitHubError, ValueError):
                pass
            age = self.now - max(base_times)
            if age < grace:
                self.wait(name, number, "checks", f"no checks yet; waiting out the {self.cfg.limit('no_checks_grace_minutes')} min grace period")
                return
            # "No checks" is only green where the repository has none. If the
            # default branch's tip has checks, their absence here means they
            # were skipped or have not started, not that there are none.
            default = repo.get("default_branch")
            if self.gh.check_runs(self.org, name, default) or self.gh.statuses(self.org, name, default):
                if age < grace * NO_CHECKS_STUCK_FACTOR:
                    # No CI for `stall_hours`: its checks started again, as the doctor's `no_checks` does (agentlib/stall.py),
                    # before the ladder takes it at NO_CHECKS_STUCK_FACTOR.
                    self.stall_step(name, issue, number, sha, "gate" if pull.get("auto_merge") else "no_checks", progress, draft=draft)
                    self.wait(name, number, "checks", f"no checks on this pull request although `{default}` has checks; not treating that as green")
                    return
                self.ladder_or_stuck(
                    name, issue, number, f"no checks ever ran on it although `{default}` has checks", epoch, since,
                    comment=(
                        f"No checks have run on this pull request's latest commit, although `{default}` has checks. The system does not "
                        "merge on missing checks.\n\n"
                        f"Needs a person: find out why CI did not run (a skipped workflow, a path filter, a runner), then remove `{self.cfg.label('stuck')}`."
                    ),
                )
                return

        mergeable = pull.get("mergeable")
        for pause in MERGEABLE_REREADS if mergeable is None else ():
            # GitHub works mergeability out after a read asks for it, and again after
            # every push to the base. A short retry gives GitHub time to compute it.
            time.sleep(pause)
            try:
                pull = self.gh.pull(self.org, name, number)
            except GitHubError:
                break
            mergeable = pull.get("mergeable")
            if mergeable is not None:
                break
        if mergeable is None and self.stall_step(name, issue, number, sha, "unknown_merge", progress, draft=draft) == "reread":
            # Still not worked out after `stall_hours` (each tick reads it again, above): one more read, counted as a try;
            # after `stall_tries` of them, the coordinator's lane (agentlib/stall.py).
            try:
                pull = self.gh.pull(self.org, name, number)
                mergeable = pull.get("mergeable")
            except GitHubError:
                mergeable = None
        if mergeable is None:
            self.wait(name, number, "merge", "GitHub is still working out whether it can merge")
            return
        if mergeable is False:
            self.fix_or_stuck(repo, pull, issue, work, epoch, since, "conflict", "it conflicts with the base branch")
            return
        queue = self.merge_queue(name)
        if queue:
            # The merge queue took this very commit out (red on the default branch with the
            # entries ahead, or a conflict with them): back to the writer, like a red check,
            # before any review is spent on it again.
            try:
                comments = self.gh.comments(self.org, name, number)
            except GitHubError:
                comments = []
            reason = mergequeue.dequeued_reason(comments, sha, frozenset({self.cfg.bot_login, *self.cfg.allowed_actors}))
            if reason and mergequeue.for_a_person(reason):
                # One of the queue's own refusals (a guarded path in the control repository,
                # a gated-path label, stuck): no fix run can answer it, so it waits for a
                # person, on the coordinator's lane once per head, like any gated merge.
                self.stall_step(name, issue, number, sha, "gate", progress, draft=draft)
                self.wait(name, number, "merge", f"the merge queue took it out: {prompts.one_line(reason, 240)}; a person merges (the coordinator's gate)")
                return
            if reason and review_only:
                self.wait(name, number, "scope", "the queue refused the reconciled head; no writer transition is authorized")
                return
            if reason:
                kind = "conflict" if "conflict" in reason.lower() else "checks"
                self.fix_or_stuck(repo, pull, issue, work, epoch, since, kind, f"the merge queue took it out: {prompts.one_line(reason, 240)}")
                return

        green = "all checks green" if state == "success" else "no checks, grace period over"
        final = [e for e in entries if e.verdict != "unavailable"]
        if any(e.error == "edited" for e in entries):
            self.act(
                "stuck", "the issue was edited after it was handed to agents", repo=name, number=number,
                comment=(
                    "The issue this pull request answers was edited after it was handed to agents, so the reviewer cannot judge the change "
                    f"against the task the agents were given.\n\nNeeds a person: review and merge by hand, or re-apply `{self.cfg.label('ready')}` on the issue."
                ),
            )
            return
        if not final:
            self.review_or_wait(repo, pull, issue, sha, entries, green, work.task, epoch)
            return
        verdict = final[-1]
        if not verdict.mergeable and self.stale_inputs(verdict):
            # The gate judged these commits with an older version of its inputs. One more
            # review, never a fix run or a count toward stuck for the system's mistake.
            self.review_or_wait(repo, pull, issue, sha, [], f"{green}; the reviewer judged {sha[:12]} on inputs the system has fixed since (version "
                                f"{verdict.inputs}, now {markers.REVIEW_INPUTS_VERSION}), so it is reviewed once more", work.task, epoch)
            return
        if not verdict.mergeable:
            what = "the reviewer asked for changes" if verdict.verdict == "request_changes" else f"the reviewer approved but rated the risk {verdict.risk}"
            self.fix_or_stuck(repo, pull, issue, work, epoch, since, "review", what)
            return
        # An approval is for a diff against one base. If the default branch
        # has moved since, what would be merged is not what was reviewed,
        # unless it moved only beside the change (`base_move_refusal`),
        # or the merge queue serves the repository:
        # then the approval stands.
        try:
            tip = self.gh.commit(self.org, name, repo.get("default_branch")).get("sha", "")
        except GitHubError:
            tip = ""
        if not verdict.base or verdict.base != tip:
            refused, shared = self.base_move_refusal(name, pull, sha, verdict.base, tip, state)
            if refused:
                self.review_or_wait(repo, pull, issue, sha, [], f"{green}; `{repo.get('default_branch')}` moved since the review, so the approval no longer "
                                    f"counts ({refused})", work.task, epoch)
                return
            if shared:
                more = f" and {len(shared) - 1} more" if len(shared) > 1 else ""
                green = (f"{green}; the approval stands although `{repo.get('default_branch')}` moved from {verdict.base[:12]} to {tip[:12]}, also in "
                         f"`{prompts.one_line(shared[0], 200)}`{more}, which the change changes: the merge queue tests it on the new tip")
            else:
                green = (f"{green}; the approval stands although `{repo.get('default_branch')}` moved from {verdict.base[:12]} to {tip[:12]}, only in "
                         "files the change does not touch")
        # `work_gpt.merge: after_claude` (docs/how-it-works.md, "Which model
        # writes"): a change GPT wrote merges only after a Claude review passed
        # it, whatever approved it before (the in-run gate included). Without
        # one it is reviewed again with a Claude account when one has room,
        # and waits meanwhile; no try is counted.
        # Fail closed: a writer the run ledger does not name counts as GPT.
        # `final` holds this commit's verdicts only, so a Claude review of an
        # older commit does not count.
        writer = self.writer_family(name, issue)
        # Local changes always require their configured second tier.
        waits = ((writer == "gpt" and self.cfg.work_gpt_model and self.cfg.work_gpt_merge in ("after_claude", "after_review")) or writer == "lab"
                 or (writer == "unknown" and (self.cfg.work_gpt_model or self.cfg.work_local_model)))
        gateway_second = self.cfg.gateway_second(self.review_family(name, issue))
        second_passed = any(e.engine == "second" and e.mergeable and e.base == verdict.base
                            and ((e.review_context == "fresh" and e.model and e.gate_model) if gateway_second
                                 else (not e.model or model_family(e.model, self.cfg.review_model_families) == "claude")) for e in final)
        if waits and not second_passed:
            who = {"gpt": "written by GPT", "lab": "written by the lab's model"}.get(writer, "the run ledger does not say which model wrote it")
            if not gateway_second and self.pick_account() is None:
                self.wait(name, number, "review", f"{who}; approved by the gate, it waits for a Claude review before it merges")
                return
            reviewer = "a fresh gateway second review" if gateway_second else "a Claude review"
            self.review_or_wait(repo, pull, issue, sha, [e for e in entries if e.verdict == "unavailable"],
                                f"{green}; {who}: it merges after {reviewer}", work.task, epoch)
            return
        if pull.get("draft"):
            self.wait(name, number, "merge", "approved and green, but it is a draft")
            return
        # The merge rule (agentlib/controlpaths.py `merge_refused`): a
        # GATED_LABEL anywhere waits for a person. In the control repository
        # (the coordinator, 2026-12-02) a ghost's change merges by itself only
        # when its own files touch no closed or gated path: they are read from
        # GitHub's comparison of the default branch's tip and the approved
        # head (`compare_files`: from GitHub each time, never kept), one call
        # per approved, green, mergeable pull request there.
        # A list that cannot be read or was cut short waits for a person.
        files, unread = None, ""
        if name.lower() == self.control.lower():
            files, unread = self.control_files(name, tip, sha)
        refused = controlpaths.merge_refused(name, self.control, labels, _labels(pull), files=files, unread=unread)
        if not refused and name.lower() == self.control.lower() and not queue:
            # Every merge in the control repository goes through the
            # coordinator's merge queue: the engine's own merge there is only ever a
            # queueing (Act `queue`), never a direct merge. Without projects.yml's
            # `merge_queue` on its entry, a person merges, as before.
            refused = "in the control repository the engine's merge is a queueing, and projects.yml does not say the merge queue serves it: a person merges"
        if refused:
            # Waiting for a person's merge for `stall_hours`: on the coordinator's lane, once per head (agentlib/stall.py).
            self.stall_step(name, issue, number, sha, "gate", progress, draft=draft)
            self.wait(name, number, "merge", f"{green}; reviewer approved with low risk at {sha[:12]}: {refused} (the coordinator's gate)")
            return
        self.act(
            "merge", f"{green}; reviewer approved with low risk at {sha[:12]}", repo=name, pr=number, issue=issue, sha=sha,
            method=self.cfg.merge_method, branch=head.get("ref"), title=pull.get("title") or "",
            # The run whose approval this merge rests on, for the merged line.
            approved_run=verdict.run,
            scope_digest=scope.digest if scope else "", task_hash=work.task, epoch=epoch,
            # projects.yml `merge_queue`: Act queues it instead of merging (agentlib/mergequeue.py).
            queue=queue,
        )

    def base_move_refusal(self, name: str, pull: dict, sha: str, base: str, tip: str, state: str) -> tuple[str, list]:
        """(why an approval of `sha` against `base` does not stand now that the
        default branch is at `tip`, or '' when it stands; the files the move
        changed that the change changes too, when it stands across them):
        every one of these holds, else the change is reviewed
        again as before.

        - CI is green on the head as GitHub reports it now, after the move
          (`state` is `success`: never the no-checks grace period);
        - GitHub says the pull request merges cleanly (`mergeable`, read this tick);
        - `tip` is `base` with commits on top (GitHub's compare: `ahead`);
        - the pull request touches no closed or gated path, and neither does
          the move (`base_move_guarded`);
        - no file the move changed is one the pull request changes, by its
          own diff against its merge base with `tip` (with renames' old names),
          unless the merge queue serves the repository (`merge_queue`): then
          those files are returned, and the approval stands.

        Both lists are read from GitHub each time they are needed, never
        kept (`compare_files`): a target repository's file names stay out of
        Plan's kept answers (agentlib/kept.py). A list GitHub cut short (300
        files), or one that cannot be read, refuses. The cheap conditions
        come first, so only an approved, green, mergeable pull request whose
        base moved costs the two reads."""
        if not re.fullmatch(r"[0-9a-f]{40}", base or "") or not re.fullmatch(r"[0-9a-f]{40}", tip or ""):
            return ("the review names no base" if not base else "the default branch's tip could not be read"), []
        if state != "success":
            return "no checks report on the head, so nothing says it is green after the move", []
        if pull.get("mergeable") is not True or pull.get("mergeable_state") == "dirty":
            return "GitHub does not say it merges cleanly onto the new tip", []
        moved, why = self.compare_files(name, base, tip, ahead=True)
        if moved is None:
            return f"the move could not be read ({why})", []
        changed, why = self.compare_files(name, tip, sha)
        if changed is None:
            return f"the change's own files could not be read ({why})", []
        guarded = [p for p in changed if base_move_guarded(p, name, self.control)]
        if guarded:
            return f"the change touches a closed or gated path: `{prompts.one_line(guarded[0], 200)}`", []
        # The move may change the engine's own closed files: the approval covers the
        # change's own diff, which is the same (the coordinator, 2026-12-02: on that
        # rule every ghost pull request in the control repository was reviewed again
        # on each builder's merge, and none merged). Not the review contract: rules
        # it was judged by that changed since.
        contract = [p for p in moved if review_contract(p, name, self.control)]
        if contract:
            return f"the move changed the review contract the approval was judged by: `{prompts.one_line(contract[0], 200)}`", []
        lowered = {p.lower() for p in changed}
        both = [p for p in moved if p.lower() in lowered]
        if both and self.merge_queue(name):
            # In a repository the merge
            # queue serves, the approval stands although the move changed files
            # the change also changes. The reviewer judged the change's own diff,
            # which did not change; the queue tests it merged onto the new tip with
            # the entries ahead of it, and takes it out on a conflict or a red
            # check (agentlib/mergequeue.py). A review per move only spent a model
            # run and an hour. A new head of its own is still reviewed again (no
            # verdict for it), and every condition above still holds.
            return "", both
        if both:
            more = f" and {len(both) - 1} more" if len(both) > 1 else ""
            return f"the move changed `{prompts.one_line(both[0], 200)}`, which the change also changes{more}", []
        return "", []

    def control_files(self, name: str, tip: str, sha: str) -> tuple[list | None, str]:
        """(the paths a control-repository pull request at `sha` changes, by
        its own diff against its merge base with the default branch's `tip`,
        renames' old names too; '') or (None, why) for the merge rule."""
        if not re.fullmatch(r"[0-9a-f]{40}", tip or ""):
            return None, "the default branch's tip could not be read"
        if not re.fullmatch(r"[0-9a-f]{40}", sha or ""):
            return None, "the head is not named by its full SHA"
        return self.compare_files(name, tip, sha)

    def compare_files(self, name: str, base: str, head: str, ahead: bool = False) -> tuple[list | None, str]:
        """(every path GitHub's comparison `base...head` lists as changed,
        renames' old names too; '') or (None, why). With `ahead`, `head` must
        be `base` with commits on top. Asked as `page=1` (the page that lists
        the files), which agentlib/kept.py never keeps, so it is always read
        from GitHub and no file name of a target repository is kept."""
        try:
            found = self.gh.get(f"repos/{self.org}/{name}/compare/{base}...{head}", page=1) or {}
        except GitHubError as error:
            return None, f"GitHub answered {error.status}"
        if ahead and found.get("status") != "ahead":
            return None, f"GitHub calls it {prompts.one_line(str(found.get('status') or 'unknown'), 40)}, not ahead"
        files = found.get("files")
        if not isinstance(files, list):
            return None, "GitHub listed no files"
        if len(files) >= COMPARE_FILES:
            return None, f"GitHub lists at most {COMPARE_FILES} files"
        paths = []
        for entry in files:
            if not isinstance(entry, dict) or not isinstance(entry.get("filename"), str):
                return None, "a file out of shape"
            paths.append(entry["filename"])
            if isinstance(entry.get("previous_filename"), str):
                paths.append(entry["previous_filename"])
        return paths, ""

    def merge_queue(self, name: str) -> bool:
        """Does the coordinator's merge queue serve this repository (projects.yml
        `merge_queue`)? Read once a tick; an unreadable file means no."""
        if not hasattr(self, "_queued_repos"):
            registry = self.project_registry()      # read once a tick, shared with the other readers
            self._queued_repos = {p.name.lower() for p in registry.projects if p.merge_queue} if registry else set()
        return name.lower() in self._queued_repos

    @staticmethod
    def stale_inputs(verdict) -> bool:
        """Was this verdict of the gate's given on what the system showed it
        before a fix to that (markers.REVIEW_INPUTS_VERSION)? A
        verdict under today's version is final as before, so each stale one
        gets one more review at most: the review it starts is under today's."""
        return verdict.engine in ("gate", "") and not verdict.error and getattr(verdict, "inputs", 1) < markers.REVIEW_INPUTS_VERSION

    def dead_reviews(self, repo: str, number: int, issue: int, sha: str) -> int:
        """Review starts for this commit, written by a tick that checks out,
        since the last verdict of any kind for it; cancelled starts (the
        dispatch failed) taken off."""
        verdicts = [e.at for e in self.verdicts(repo, issue) if e.sha == sha and e.at]
        since = max(verdicts) if verdicts else None
        _, scope = self.verdict_scope(repo, issue)
        if scope is not None and scope.review_since:
            receipt_at = markers.parse_time(scope.review_since)
            since = max(since, receipt_at) if since else receipt_at
        count = 0
        for line in self.review_start_lines:
            if line["repo"] != repo or line["pr"] != number or line["sha"] != sha:
                continue
            if since is not None and (line["at"] is None or line["at"] <= since):
                continue
            if self.run_ok(line["run"], ("tick.yml",), at=line["at"]):
                count += 1 if line["kind"] == "start" else -1
        return max(0, count)

    def review_or_wait(self, repo: dict, pull: dict, issue: int, sha: str, unavailable: list, green: str, task: str, epoch: str = "0"):
        if self.outage:
            # No review starts while GitHub is down, and none that died with it counts as dead.
            self.wait(repo["name"], pull.get("number") if isinstance(pull, dict) else None, "review", f"{green}; no review started while {self.outage}")
            return
        name, number = repo["name"], pull["number"]
        if (name, number, sha) in self.active_review:
            self.wait(name, number, "review", "a review is in progress")
            return
        # A review run of this head finished its verdict and GitHub's rate
        # limit kept it from writing it: the tick writes that verdict, once,
        # instead of starting another review (agentlib/keptverdict.py).
        kept, kept_refused = self.kept_verdict(name, number, issue, sha)
        if kept is not None:
            binding = kept["binding"]
            _, current_scope = self.verdict_scope(name, issue)
            if (binding is None or binding["task_hash"] != task or binding["epoch"] != epoch
                    or (current_scope is not None and binding["scope_digest"] != current_scope.digest)):
                kept_refused = f"review run {kept['run']}'s saved verdict is retained but cannot be replayed: its authenticated task/scope binding is missing or changed; fresh review required"
            else:
                self.act("kept_verdict", f"review run {kept['run']} finished its verdict for {sha[:12]} and GitHub's rate limit kept it from writing it",
                         repo=name, pr=number, issue=issue, sha=sha, run=kept["run"], comment=kept["comment"], binding=binding)
                return
        if kept_refused:
            green = f"{green}; {kept_refused}"
        if any(e.error == "oversize" for e in unavailable):
            self.act(
                "stuck", "the diff is too large for the reviewer", repo=name, number=number,
                comment=(
                    "The agent reviewer cannot read this pull request: the diff is larger than it accepts, so the system will not merge it.\n\n"
                    f"Needs a person: review and merge it by hand, or split it. (`{self.cfg.label('stuck')}` keeps the system away.)"
                ),
            )
            return
        # A change GPT wrote that the lab's gate passed and that waits for a
        # Claude review (`awaits_claude`; docs/how-it-works.md, "Which model
        # writes"): it waits for an account with room, and no try is counted.
        waits_for_claude = bool(unavailable) and unavailable[-1].error == "awaits_claude"
        unavailable = [e for e in unavailable if e.error != "awaits_claude"]
        gateway_second = self.cfg.gateway_second(self.review_family(name, issue))
        if waits_for_claude and not gateway_second and self.pick_account() is None:
            self.wait(name, number, "review", "written by GPT, reviewed by the lab's model, waits for a Claude review")
            return
        tries = self.cfg.limit("review_tries")
        if len(unavailable) >= tries:
            self.act(
                "stuck", f"the reviewer was unavailable {len(unavailable)} times", repo=name, number=number,
                comment=(
                    f"The agent reviewer failed to give a verdict {len(unavailable)} times for {sha[:12]} (engine or credential trouble, "
                    "not a judgement on the change), so the system will not merge it.\n\n"
                    f"Needs a person: check the review runs in the control repo, then remove `{self.cfg.label('stuck')}` to try again, or merge by hand."
                ),
            )
            return
        # Review runs that were started and left no verdict at all (they died
        # before they could write one). Counted from the ledger the tick
        # writes before each dispatch, so the count does not fade when the
        # runs age out of the run list.
        dead = self.dead_reviews(name, number, issue, sha)
        if dead >= tries:
            self.act(
                "stuck", f"{dead} review runs for {sha[:12]} ended without recording a verdict", repo=name, number=number,
                comment=(
                    f"The review workflow was started {dead} times in a row for {sha[:12]} and none of those runs recorded a verdict "
                    "(they failed or were cancelled before they could), so the system will not merge it.\n\n"
                    f"Needs a person: check the review runs in the control repo, then remove `{self.cfg.label('stuck')}` to try again, or merge by hand."
                ),
            )
            return
        if unavailable and unavailable[-1].at:
            retry = timedelta(minutes=self.cfg.limit("review_retry_minutes"))
            if self.now - unavailable[-1].at < retry:
                self.wait(name, number, "review", f"the reviewer was unavailable; trying again {self.cfg.limit('review_retry_minutes')} min after the last try")
                return
        account = 0 if gateway_second else self.pick_account() or 0
        seats = {seat: ghost for seat, ghost in self.review_ghosts(name, issue).items() if ghost}
        self.act(
            "review", f"{green}; no verdict that counts for {sha[:12]}" + (f" (try {len(unavailable) + 1} of {tries})" if unavailable else ""),
            repo=name, pr=number, sha=sha, runner=self.lanes.review_runner(name), account=account, task_hash=task, epoch=epoch,
            **({"ghosts": seats} if seats else {}),
            # Which family wrote it, from the run ledger's latest start of the
            # work (a GPT change is reviewed by another family).
            author_family=self.review_family(name, issue),
        )

    # ------------------------------------------------------------ schedules

    def handle_schedules(self):
        tz = self.cfg.tz
        runs_today = None
        # Paused or run now by an owner from a card (docs/sessions.md, "Choices").
        paused = choices_mod.paused(self.choice_lines, self.lead_line_ok)
        done = {line["id"] for line in self.choice_lines}
        run_now = {c["target"]: c for c in self.choices if c["choice"] == "run_again" and c["choice_id"] not in done and c.get("target")}
        for schedule in self.schedule_list:
            report = {"id": schedule.id, "when": schedule.when, "due": False}
            self.schedule_report.append(report)
            if self.outage:
                # Nothing starts while GitHub is down; a job due now runs on the first tick after.
                report.update(why=f"not started while {self.outage}", outage=True)
                continue
            window = self.cfg.limit("schedule_window_hours")
            hourly = getattr(schedule, "hourly", False)
            asked = run_now.pop(schedule.id, None)
            if schedule.id in paused:
                report.update(why="paused by an owner from its card", paused=True)
                if asked:
                    self.refuse_choice(asked, "run_paused", job=schedule.name)
                continue
            if asked:
                if schedule.id in self.active_schedules:
                    self.refuse_choice(asked, "run_busy", job=schedule.name)
                    continue
                held = self.held_back(schedule)
                if held:
                    # The choice stays open: a later tick starts it.
                    report["why"] = f"an owner asked for a run now; it {held}"
                    continue
                account, fallback = self.schedule_account(schedule)
                if account is None:
                    self.refuse_choice(asked, "run_no_account", job=schedule.name)
                    continue
                report.update(due=True, why="an owner asked for a run now from its card")
                if fallback:
                    report["model_note"] = self.fallback_note(fallback)
                ghost = self.ghosts.schedule(self.tenant, schedule.id, getattr(schedule, "ghost_role", "") or None) if self.ghosts is not None else None
                # A doctor's session, and a job's that keeps its own page (its grant writes the page).
                anchor = self.schedule_anchor(schedule) if getattr(schedule, "kind", "digest") == "doctor" or getattr(schedule, "page", False) else None
                self.act("choice", "an owner chose `run_again` on its card", repo=self.control, issue=0, choice_id=asked["choice_id"], kind="run_again",
                         target=schedule.id, line=choices_mod.LINES["run_again"].format(job=schedule.name))
                self.act("schedule", report["why"], id=schedule.id, runner=self.cfg.lane, account=account,
                         timeout_minutes=self.cfg.limit("schedule_timeout_minutes"), **({"ghost": ghost} if ghost else {}),
                         **({"session_anchor": anchor} if anchor else {}), **({"fallback": fallback} if fallback else {}))
                self.count_start(schedule)
                continue
            if getattr(schedule, "on", None):
                # Something happened (docs/schedules.md, "Starting on an event"):
                # an extra run, under the job's caps; its time still runs it too.
                found = self.event_check(schedule)
                report["events"] = found["words"]
                if found["note"]:
                    report["events_note"] = found["note"]
                if found["baseline"]:
                    self.act("schedule_event_line", "the job's triggers, seen for the first time: what happens from now on starts it", id=schedule.id,
                             entry=found["baseline"])
                if found["start"] and schedule.id not in self.active_schedules:
                    held = self.held_back(schedule)
                    account, fallback = (None, None) if held else self.schedule_account(schedule)
                    if held or account is None:
                        report["events_note"] = (f"{len(found['events'])} event(s) waiting: it {held}" if held
                                                 else f"{len(found['events'])} event(s) waiting: {self.no_account_reason()}")[:200]
                    else:
                        why = f"started on {len(found['events'])} event(s): " + ", ".join(e["ref"] for e in found["events"][:3])
                        report.update(due=True, why=why[:300])
                        if fallback:
                            report["model_note"] = self.fallback_note(fallback)
                        ghost = self.ghosts.schedule(self.tenant, schedule.id, getattr(schedule, "ghost_role", "") or None) if self.ghosts is not None else None
                        self.act("schedule", report["why"], id=schedule.id, runner=self.cfg.lane, account=account,
                                 timeout_minutes=self.cfg.limit("schedule_timeout_minutes"), **({"ghost": ghost} if ghost else {}),
                                 **({"fallback": fallback} if fallback else {}), events=schedevents.pack(found["events"]), event_entry=found["entry"])
                        self.count_start(schedule)
                        continue
            ended = self.call_ended(schedule) if getattr(schedule, "kind", "digest") == "wrapup" else ""
            if ended:
                # A call just ended (docs/meetings.md, "The wrap-up"): its
                # wrap-up runs now, not at its time.
                if schedule.id in self.active_schedules:
                    report["why"] = f"{ended}; its run is in progress"
                    continue
                held = self.held_back(schedule)
                account, fallback = (None, None) if held else self.schedule_account(schedule)
                if held or account is None:
                    report["why"] = f"{ended}, but it {held}" if held else f"{ended}, but {self.no_account_reason()}"
                    continue
                report.update(due=True, why=ended)
                if fallback:
                    report["model_note"] = FALLBACK_WHY[fallback]
                ghost = self.ghosts.schedule(self.tenant, schedule.id, getattr(schedule, "ghost_role", "") or None) if self.ghosts is not None else None
                self.act("schedule", ended, id=schedule.id, runner=self.cfg.lane, account=account, timeout_minutes=self.cfg.limit("schedule_timeout_minutes"),
                         **({"ghost": ghost} if ghost else {}), **({"fallback": fallback} if fallback else {}))
                self.count_start(schedule)
                continue
            if not schedules_mod.is_due(schedule, self.now, tz, window):
                local = self.now.astimezone(tz)
                if hourly:
                    report["why"] = f"not due yet this hour (from :{schedule.at.minute:02d})"
                elif not schedules_mod.on_day(schedule, local.date()):
                    report["why"] = "not one of its days"
                elif getattr(schedule, "times", ()):
                    later = [t for t in schedule.times if (t.hour, t.minute) > (local.hour, local.minute)]
                    report["why"] = (f"not due yet; next today at {later[0].strftime('%H:%M')}" if later
                                     else f"today's slots have passed; next on its next day at {schedule.times[0].strftime('%H:%M')}")
                elif (local.hour, local.minute) < (schedule.at.hour, schedule.at.minute):
                    report["why"] = "not due yet today"
                else:
                    report["why"] = f"its time passed more than {window} h ago; next on its next day"
                self.late_run(schedule, report, window)
                continue
            if schedule.id in self.active_schedules:
                report["why"] = "its run is in progress"
                continue
            start = schedules_mod.start_of_day_utc(self.now, tz)
            slotted = bool(getattr(schedule, "times", ()))
            if runs_today is None:
                try:
                    # Every run since the start of the day, not the newest 100
                    # (122 schedule runs on 2 Dec 2026: the morning's fell off,
                    # and "already ran today" could not see them).
                    runs_today, _whole = self.gh.workflow_runs_since(self.org, self.control, "schedule.yml", markers.iso(start), SCHEDULE_DAY_PAGES)
                except GitHubError as error:
                    if error.status != 404:  # 404: the workflow has never existed on the default branch
                        raise
                    runs_today = []
            mine = [run for run in runs_today if (markers.parse_run_name(run.get("display_title") or "") or {}).get("id") == schedule.id]
            # The clock's own runs: never one a person started by hand, nor an
            # extra run an event started (docs/schedules.md, "When a job is
            # due"), so neither takes the job's slot or its tries.
            others = {run.get("id") for run in mine if not self.clock_run(run)}
            mine = [run for run in mine if self.clock_run(run)]
            if not hourly and not slotted:
                # Its time today: runs and digests from before it (a person's
                # test run in the night) do not count against it, nor a digest
                # a hand or event run filed after it.
                due_at = self.now.astimezone(tz).replace(hour=schedule.at.hour, minute=schedule.at.minute, second=0, microsecond=0).astimezone(timezone.utc)
                mine = [run for run in mine if (markers.parse_time(run.get("created_at") or "") or start) >= due_at]
                done = [
                    issue for issue in runtime.labelled_issues(self.gh, self.org, self.control, f"schedule:{schedule.id}", "all", markers.iso(start))
                    if issue.get("created_at") and markers.parse_time(issue["created_at"]) >= due_at
                    and schedules_mod.created_today(markers.parse_time(issue["created_at"]), self.now, tz)
                    and _digest_run(issue) not in others
                ]
                if done:
                    report["why"] = f"already ran today (#{done[0]['number']})"
                    continue
            if slotted:
                # Several slots a day: one run per slot, whatever became of it
                # (a run that skipped as unchanged files no digest), so the
                # runs say whether this slot is taken.
                slot = schedules_mod.slot_start_utc(schedule, self.now, tz)
                if any((markers.parse_time(run.get("created_at") or "") or start) >= slot for run in mine) and not self.run_again(mine, slot, start):
                    report["why"] = f"already ran this slot ({slot.astimezone(tz).strftime('%H:%M')})"
                    continue
            elif hourly or getattr(schedule, "kind", "digest") == "doctor":
                # A doctor files a digest only when something changed
                # (docs/shift-doctor.md), so its runs say whether its slot
                # (this hour, or today for a daily or weekly doctor) is
                # taken: one run per slot, whatever became of it.
                slot = schedules_mod.slot_start_utc(schedule, self.now, tz)
                if any((markers.parse_time(run.get("created_at") or "") or start) >= slot for run in mine) and not self.run_again(mine, slot, start):
                    report["why"] = (f"already ran this hour (from :{schedule.at.minute:02d})" if hourly else "already ran today")
                    continue
            else:
                tried = len(mine)
                cap = self.cfg.limit("schedule_tries_per_day")
                if tried >= cap:
                    report["why"] = f"ran {tried} times today without filing a digest; giving up until tomorrow"
                    self.warnings.append(f"schedule {schedule.id} ran {tried} times today and filed no digest")
                    continue
                last = max(mine, key=lambda run: run.get("created_at") or "", default=None)
                failed = last is not None and last.get("status") == "completed" and last.get("conclusion") not in ("success", None)
                ended = markers.parse_time(last.get("updated_at") or "") if failed else None
                if failed and (ended is None or self.now < ended + RETRY_AFTER_FAILURE):
                    # A run that failed is tried again, once its wait is over:
                    # never straight after, and never while one is running.
                    when = (ended + RETRY_AFTER_FAILURE).astimezone(tz).strftime("%H:%M") if ended else "its end plus 30 minutes"
                    report["why"] = f"its run of {(markers.parse_time(last.get('created_at') or '') or self.now).astimezone(tz).strftime('%H:%M')} failed; tries again from {when} (try {tried + 1} of {cap})"
                    continue
            held = self.held_back(schedule)
            if held:
                report["why"] = f"due, but it {held}"
                continue
            account, fallback = self.schedule_account(schedule)
            if account is None:
                report["why"] = f"due, but {self.no_account_reason()}"
                continue
            report["due"] = True
            if slotted:
                at = schedules_mod.slot_start_utc(schedule, self.now, tz).astimezone(tz)
                report["why"] = f"due since {at.strftime('%H:%M')} {self.cfg.timezone}; not run this slot"
            else:
                report["why"] = (f"due since :{schedule.at.minute:02d}; not run this hour" if hourly
                                 else f"due since {schedule.at.strftime('%H:%M')} {self.cfg.timezone}; no digest today")
            ghost = self.ghosts.schedule(self.tenant, schedule.id, getattr(schedule, "ghost_role", "") or None) if self.ghosts is not None else None
            # A doctor's session, and a job's that keeps its own page (its grant writes the page).
            anchor = self.schedule_anchor(schedule) if getattr(schedule, "kind", "digest") == "doctor" or getattr(schedule, "page", False) else None
            if fallback:
                report["model_note"] = self.fallback_note(fallback)
            self.act("schedule", report["why"], id=schedule.id, runner=self.cfg.lane, account=account, timeout_minutes=self.cfg.limit("schedule_timeout_minutes"),
                     **({"ghost": ghost} if ghost else {}), **({"session_anchor": anchor} if anchor else {}), **({"fallback": fallback} if fallback else {}))
            self.count_start(schedule)

    def event_check(self, schedule) -> dict:
        """What happened that starts `schedule` (agentlib/schedevents.py), from
        the engine's own sources: the named repositories' recently closed pull
        requests and releases (this tick's read-only token), the tracker index
        and the admin read's fingerprint the tick fetched. Each event key once
        (the Schedule events ledger); the job's caps; the rest waits.
        {start, events, entry, baseline, words, note}."""
        triggers, job = schedule.on, schedule.id
        words = schedevents.words(triggers, schedule.max_per_hour, schedule.max_per_day)
        out = {"start": False, "events": [], "entry": None, "baseline": None, "words": words, "note": None}
        digest = schedevents.digest(triggers)
        mine = sorted((l for l in self.event_lines if l["job"] == job), key=lambda l: l["at"])
        read = (triggers.get("admin") or {}).get("read")
        prints = ((self.events_input or {}).get("fingerprints") or {}).get(job) or {}
        current = prints.get(read) if read else None
        base = next((l for l in mine if f"baseline/{digest}" in l["keys"]), None)
        if base is None:
            # The first tick that sees these triggers: what happened before does not count.
            out["baseline"] = {"keys": [f"baseline/{digest}"], "started": False, "at": markers.iso(self.now),
                               **({"fingerprints": {read: current[:16]}} if read and isinstance(current, str) else {})}
            return out
        since = max(base["at"], self.now - schedevents.LOOKBACK)
        taken = {k for l in mine for k in l["keys"]}
        allowed = frozenset(self.cfg.allowed_actors) | {self.cfg.bot_login}
        found = []
        for kind, spec in triggers.items():
            if kind in ("merged", "released"):
                source, read_one = (self._event_pulls, self.gh.closed_pulls) if kind == "merged" else (self._event_releases, self.gh.releases)
                for repo in spec["repos"]:
                    if repo not in source:
                        try:
                            source[repo] = read_one(self.org, repo)
                        except GitHubError as error:
                            source[repo] = []
                            self.warnings.append(f"schedule {job}: {kind} events of {repo} were not read ({error.status})")
                found += (schedevents.merged if kind == "merged" else schedevents.released)(spec, source, allowed, since)
            elif kind == "tracker":
                found += schedevents.tracker(spec, (self.events_input or {}).get("tracker"), since)
            else:
                last = next((l["fingerprints"][read] for l in reversed(mine) if read in l["fingerprints"]), None)
                found += schedevents.admin(spec, prints, last, self.now)
        fresh = {e["key"]: e for e in found if e["key"] not in taken}
        starts = [l["at"] for l in mine if l["started"]]
        start, chosen, waiting, next_at = schedevents.decide(list(fresh.values()), starts, self.now, schedule.max_per_hour, schedule.max_per_day)
        if waiting:
            when = f"; next start {next_at.astimezone(self.cfg.tz).strftime('%H:%M')}" if next_at else ""
            out["note"] = (f"{waiting} event(s) waiting{when} (at most {schedule.max_per_hour} an hour, {schedule.max_per_day} a day)")[:200]
        if start:
            fingerprints = {e["ref"]: e["fingerprint"] for e in chosen if e.get("fingerprint")}
            out.update(start=True, events=chosen, entry={"keys": [e["key"] for e in chosen], "started": True, "at": markers.iso(self.now),
                                                        "refs": [e["ref"] for e in chosen],
                                                        **({"fingerprints": fingerprints} if fingerprints else {})})
        return out

    CALL_LOOKBACK_HOURS = 12

    def desk_calls(self) -> list:
        """When VECTOR's desk's calls of the last CALL_LOOKBACK_HOURS ended,
        newest first: [(date, ended)], from the notes lines its finish job
        writes on each call page (agentlib/desk.py `notes_entries`), each
        written by a desk.yml run that checks out."""
        if self._desk_calls is None:
            from . import desk as desklib
            since = self.now - timedelta(hours=self.CALL_LOOKBACK_HOURS)
            out = []
            for issue in runtime.labelled_issues(self.gh, self.org, self.control, desklib.LABEL, "all", markers.iso(since)):
                if not desklib._TITLE_RE.fullmatch(issue.get("title") or "") or not desklib._ours(issue):
                    continue
                for entry in desklib.notes_entries(self.gh.comments(self.org, self.control, issue["number"])):
                    at = markers.parse_time(entry["at"]) if entry.get("at") else None
                    ended = markers.parse_time(entry["ended"])
                    if ended >= since and at is not None and self.run_ok(entry["run"], (desklib.WORKFLOW,), at=at):
                        out.append((entry["call"], ended))
            self._desk_calls = sorted(out, key=lambda e: e[1], reverse=True)
        return self._desk_calls

    def call_ended(self, schedule) -> str:
        """Why a wrap-up runs now, or '': the desk's last call ended and the
        wrap-up has not run since; and again once Meet has had its hour to
        write its own notes (agentlib/meetingread.py DESK_GRACE_MINUTES),
        after which the desk's notes stand in for them."""
        calls = self.desk_calls()
        if not calls:
            return ""
        date, ended = calls[0]
        grace = ended + timedelta(minutes=meetingread.DESK_GRACE_MINUTES)
        runs = self.gh.workflow_runs(self.org, self.control, workflow="schedule.yml", created=f">={markers.iso(ended)}")
        mine = [markers.parse_time(run.get("created_at") or "") for run in runs
                if (markers.parse_run_name(run.get("display_title") or "") or {}).get("id") == schedule.id and run.get("created_at")]
        local = ended.astimezone(self.cfg.tz).strftime("%H:%M")
        if self.now >= grace and not any(at >= grace for at in mine):
            return f"the call of {date} ended at {local}, and Meet has had an hour for its notes: wrapped up from Meet's record or VECTOR's notes"
        if not mine:
            return f"the call of {date} ended at {local}: wrapped up now"
        return ""

    def count_start(self, schedule) -> None:
        self.started_schedules += 1
        if self.on_lab_model(schedule):
            self.started_local += 1

    def load_order(self) -> dict:
        """policy.yml's `schedule_order` (its defaults when the file has an error)."""
        policy = self.ghost_policy.get("policy")
        return dict(policy.schedule_order) if policy is not None else dict(policies.SCHEDULE_ORDER_DEFAULTS)

    def on_lab_model(self, schedule) -> bool:
        try:
            return schedules_mod.model_of(schedule, self.cfg) == "local"
        except schedules_mod.ScheduleError:
            return False

    def held_back(self, schedule) -> str | None:
        """Why a due scheduled run waits for a later tick, or None (docs/
        schedules.md, "Our own load first in line"): scheduled runs hold at
        most `at_once` lane pods, so the ghosts' work and the tick find one;
        and runs on the lab's model, with every model trial, start one after
        another, at most `local_at_once` at a time. Ordering, not a cap."""
        order = self.load_order()
        if self.started_schedules >= order["starts_per_tick"]:
            # Runs that share a start minute are spread over ticks, so a burst cannot land at once.
            return f"waits: {self.started_schedules} scheduled runs started this tick already (at most {order['starts_per_tick']} a tick)"
        running = len(self.active_schedules) + self.active_trials + self.started_schedules
        if running >= order["at_once"]:
            return (f"waits: {running} scheduled runs already hold lane pods (at most {order['at_once']} at once; "
                    "the ghosts' work and the tick go first)")
        if self.on_lab_model(schedule):
            by_id = {s.id: s for s in self.schedule_list}
            local = (sum(1 for sid in self.active_schedules if sid in by_id and self.on_lab_model(by_id[sid]))
                     + self.active_trials + self.started_local)
            if local >= order["local_at_once"]:
                return (f"waits: {local} runs already call the lab's model (at most {order['local_at_once']} at once, "
                        "so nothing slows it for everyone else)")
        return None

    def schedule_account(self, schedule) -> tuple[int | None, str]:
        """(the account number its ticket job runs under, the fallback code or
        ""). A job on the lab's model or through the gateway spends no Claude
        account: its ticket only carries the gateway key, so a benched
        account never holds it back. A `model: frontier` job takes Claude by
        the order (`schedule_claude_account`), and otherwise runs at once on
        the gateway: never None for want of an account while one exists."""
        try:
            path = schedules_mod.model_of(schedule, self.cfg)
        except schedules_mod.ScheduleError:
            path = "frontier"
        if path in ("local", "gateway"):
            return self.ticket_account(), ""
        if not self.cfg.writers_schedules_on_claude and self.cfg.accounts_source == "broker" and self.cfg.schedule_gateway_model and self.account_count:
            # The company keeps its Claude accounts for writing: the job runs
            # on the gateway's model (the ChatGPT plan), as when no account has room.
            return self.ticket_account(), "writing_first"
        account, why = self.schedule_claude_account()
        if account is not None:
            return account, ""
        if self.cfg.accounts_source != "broker" or not self.cfg.schedule_gateway_model:
            # No gateway to fall back to (its key comes from the broker): a
            # free account as before, or the job waits.
            return (self.pick_account() if why != "no_account" else None), ""
        return self.ticket_account(), "no_room" if why == "no_account" else why

    def late_run(self, schedule, report: dict, window: int) -> None:
        """One late run of a slot no run was started for (docs/schedules.md,
        "A late run"): the system was off, or the tick did not start it. Only
        the latest slot of the last day, only when the next slot is more than
        the job's window away, and once: the late run is a run since the slot.
        It is marked late (`late`, the run's name ends in "(late)")."""
        tz = self.cfg.tz
        slot = schedules_mod.missed_slot(schedule, self.now, tz, window)
        if slot is None or schedule.id in self.active_schedules:
            return
        if self.late_runs is None:
            try:
                runs, whole = self.gh.workflow_runs_since(self.org, self.control, "schedule.yml", markers.iso(self.now - timedelta(hours=24)), LATE_RUN_PAGES)
                # Not all of the day's runs: never guess that a slot was missed.
                self.late_runs = runs if whole else False
            except GitHubError as error:
                self.late_runs = [] if error.status == 404 else False
        if self.late_runs is False:
            return
        # Any run of the job since its slot (the clock's, a person's, an event's, an earlier late
        # run) means it was not missed, or was made up for already.
        if any((markers.parse_run_name(run.get("display_title") or "") or {}).get("id") == schedule.id
               and (markers.parse_time(run.get("created_at") or "") or self.now) >= slot for run in self.late_runs):
            return
        at = slot.astimezone(tz).strftime("%H:%M")
        held = self.held_back(schedule)
        account, fallback = (None, None) if held else self.schedule_account(schedule)
        if held or account is None:
            report["why"] = f"its {at} run was missed; it runs once, late, but it {held}" if held else f"its {at} run was missed; it runs once, late, but {self.no_account_reason()}"
            return
        report.update(due=True, late=markers.iso(slot), why=f"its {at} run was missed (no run was started in its window); it runs once, late")
        if fallback:
            report["model_note"] = self.fallback_note(fallback)
        ghost = self.ghosts.schedule(self.tenant, schedule.id, getattr(schedule, "ghost_role", "") or None) if self.ghosts is not None else None
        anchor = self.schedule_anchor(schedule) if getattr(schedule, "kind", "digest") == "doctor" or getattr(schedule, "page", False) else None
        self.act("schedule", report["why"], id=schedule.id, runner=self.cfg.lane, account=account, timeout_minutes=self.cfg.limit("schedule_timeout_minutes"),
                 late=markers.iso(slot), **({"ghost": ghost} if ghost else {}), **({"session_anchor": anchor} if anchor else {}),
                 **({"fallback": fallback} if fallback else {}))
        self.count_start(schedule)

    def clock_run(self, run: dict) -> bool:
        """A run the tick started for the job's time (or a choice on its card),
        not a person's dispatch by hand and not an event's extra run."""
        if (markers.parse_run_name(run.get("display_title") or "") or {}).get("event"):
            return False
        who = ((run.get("triggering_actor") or run.get("actor") or {}).get("login"))
        return who in (None, ACTIONS_BOT, self.cfg.bot_login)

    def run_again(self, mine: list, slot, start) -> bool:
        """policy.yml `owner_lane.retry_failed_runs` (docs/lead.md, "The
        owner's lane"): this slot's one run failed, so it runs once more. A
        second failure stays failed: the coordinator's, with its cause."""
        rules = getattr(self.ghost_policy.get("policy") or (self.lead or {}).get("policy"), "owner_lane", None)
        if rules is None or not rules.retry_failed_runs:
            return False
        here = [run for run in mine if (markers.parse_time(run.get("created_at") or "") or start) >= slot]
        return len(here) == 1 and here[0].get("status") == "completed" and here[0].get("conclusion") not in ("success", None)

    def schedule_anchor(self, schedule) -> str | None:
        """A doctor's session in the session store (docs/shift-doctor.md), or
        a job's that keeps its own page (docs/pages.md, "A job's own page"):
        anchored on its own issue in this repository, the one titled with its
        name that a workflow opened. None until its first run has opened it.
        Display only: no decision reads it."""
        try:
            issue = runtime.titled_issue(self.gh, self.cfg, schedule.name, "", create=False)
            repo = self.gh.repo(self.org, self.control) if issue else None
        except GitHubError:
            return None
        return ghosts_mod.fleet_anchor((repo or {}).get("id"), (issue or {}).get("number"))

    # ------------------------------------------------------------------ run

    def remember(self, repo: dict, item: dict, labels: set):
        """Remember an open item for the status feed: one that carries a
        label of the system's (the `filed` label of a schedule's ticket
        too: a ticket without the start label is a proposal), or a pull
        request the bot opened."""
        ours = sorted(labels & ({self.cfg.label(key) for key in ("ready", "working", "stuck", "blocked", "filed", "lead", "plane", "linear")}
                                | set(triage.LANE_OF_LABEL)))
        pull = "pull_request" in item
        bot = _login(item) == self.cfg.bot_login
        if ours or (pull and (bot or self.cfg.label("pr") in labels)):
            seen = {
                "repo": repo["name"], "number": item["number"], "pull": pull, "bot": bot, "title": str(item.get("title") or "")[:300],
                "labels": ours, "updated_at": str(item.get("updated_at") or ""), "created_at": str(item.get("created_at") or ""),
                # Its sub-issues still open (GitHub's summary): a parent split
                # by hand waits on them, as one the size check split does.
                "open_parts": keepplan.open_parts(item),
            }
            # The tracker's item an issue the system filed mirrors (its
            # ledger says so; the footer is editable), for the feed's
            # `plane_url` or `linear_url`.
            for source in trackers.SOURCES:
                settings = source.settings(self.cfg)
                line = next((line for line in self.ticket_lines[source.kind] if line["repo"] == repo["name"] and line["issue"] == item["number"]),
                            None) if bot and not pull and settings is not None else None
                if line and settings.item_url(line["ref"], self.web[source.kind]):
                    seen[f"{source.kind}_url"] = settings.item_url(line["ref"], self.web[source.kind])
                    break
            self.seen.append(seen)

    # ---------------------------------------------------------------- lead

    def repo_has_checks(self, repo: dict) -> bool:
        """Does this repository run checks? Asked of its default branch's
        tip, as for a pull request without checks."""
        name = repo["name"]
        tip = self.gh.commit(self.org, name, repo.get("default_branch")).get("sha", "")
        if not tip:
            return False
        state, _failed, _pending = commit_state(self.gh, self.org, name, tip, repo.get("default_branch") or "")
        return state != "none"

    def relabel_ok(self, repo: str, number: int, item: dict, since: datetime) -> bool:
        """May this tick put the start label back on a ticket whose `start`
        line was written at `since`, by a tick that died before the label?
        Only if nobody has decided otherwise since: the blocked label is not
        on (the agent said it cannot be done as asked), and the issue's
        events show nobody putting the start label on or taking it off
        since the line was written (the owner removing it, or a work run
        swapping it for the blocked label). Raises GitHubError when the
        events cannot be read: the caller then puts nothing on."""
        ready = self.cfg.label("ready")
        if self.cfg.label("blocked") in _labels(item):
            return False
        for event in self.gh.issue_events(self.org, repo, number):
            if event.get("event") not in ("labeled", "unlabeled") or (event.get("label") or {}).get("name") != ready:
                continue
            try:
                if markers.parse_time(event["created_at"]) < since:
                    continue
            except (KeyError, TypeError, ValueError):
                pass  # an event without a time: someone may have decided
            return False
        return True

    def handle_lead(self):
        """The lead's pending requests (docs/lead.md): each is decided by
        policy.yml (agentlib/policy.py) and becomes one `file_lead_ticket`
        action, or an answer that needs no action. A request is decided
        once: its id is in the Lead ledger afterwards, and a request whose
        id is there is answered as recorded. A request for a repository
        whose open issues could not be listed this tick waits (no answer):
        without the list, an issue an earlier tick filed for it could not
        be found, and it would be filed twice."""
        requests = self.lead.get("requests") or []
        if not requests:
            return
        policy = self.lead.get("policy")
        if policy is None:
            self.warnings.append(f"policy.yml cannot be used ({self.lead.get('policy_error') or 'it did not load'}): every request of the lead is proposed")
        autostart = self.lead.get("autostart") is True
        included = {repo["name"]: repo for repo in self.included}
        ready, lead_label = self.cfg.label("ready"), self.cfg.label("lead")
        owner = policy.owner if policy else ""
        day_ago = self.now - timedelta(hours=24)
        # Counted from the ledger as it is: a line that would not pass the
        # run check can only make the lead ask more, never start more. A
        # start in a repository that could not be listed counts as open.
        # A drafted job's merge (rule schedule.merge) is the owner's yes, not
        # a start of the lead's: it counts toward none of its limits.
        started = [line for line in self.lead_lines if line["outcome"] == "start" and line["issue"] and line["rule"] not in policies.MERGE_RULES]
        open_started = [line for line in started if self.holds_a_slot(line["repo"], line["issue"])]
        counts = {"today": len([line for line in started if line["at"] >= day_ago]), "open": len(open_started),
                  "proposals": len([line for line in self.lead_lines if line["outcome"] == "propose" and line["issue"] and line["at"] >= day_ago])}
        in_repo: dict[str, int] = {}
        for line in open_started:
            in_repo[line["repo"]] = in_repo.get(line["repo"], 0) + 1
        from_intake: dict[str, int] = {}
        for line in self.lead_lines:
            if line["issue"]:
                from_intake[line["intake"]] = from_intake.get(line["intake"], 0) + 1
        seen: set[str] = set()

        def answer(request_id: str, outcome: str, rule: str, repo: str = "", issue: int = 0):
            self.lead_results.append({"request_id": request_id, "outcome": outcome, "rule": rule, "repo": repo, "issue": issue})

        def unlisted(name: str, request_id: str) -> bool:
            if name not in self.unlisted:
                return False
            self.warnings.append(f"the lead's request {request_id[:8]} for {name} waits: the repository's issues could not be listed")
            return True

        for raw in requests[:MAX_LEAD_REQUESTS]:
            try:
                request = policies.parse_request(raw)
            except policies.RequestError as error:
                request_id = raw.get("request_id") if isinstance(raw, dict) else ""
                self.warnings.append(f"a request of the lead was dropped: {error}")
                if isinstance(request_id, str) and re.fullmatch(r"[0-9a-f]{32}", request_id) and request_id not in seen:
                    seen.add(request_id)
                    answer(request_id, "never", "not-a-request")
                continue
            request_id, name = request["request_id"], request["repo"]
            if request_id in seen:
                continue
            seen.add(request_id)
            if request["business"] != business_slug(self.cfg.business):
                self.warnings.append(f"a request of the lead names another business ({request['business']}); it was dropped")
                answer(request_id, "never", "other-business")
                continue
            if request["kind"] == policies.TICKET_KIND:
                self.lead_ticket(request, policy, answer)
                continue
            if request["kind"] == policies.TRIAGE_KIND:
                self.lead_triage(request, policy, answer)
                continue
            if request["kind"] == policies.SIZE_KIND:
                self.lead_size(request, answer)
                continue
            if request["kind"] == policies.UNSTICK_KIND:
                # The lead's move on a stopped ticket: checked once the
                # stopped tickets are known (`handle_unstick`), answered there.
                self.unstick_requests.append(request)
                continue
            if request["kind"] == policies.KEEP_KIND:
                # The card keeper's reading: checked against the owner's
                # cards once they are known (`handle_keep`), answered there.
                self.keep_requests.append(request)
                continue
            if request["kind"] == policies.WORDS_KIND:
                # The lead's "Done when" line: decided in a step of its own
                # (`decide_words`), whether grooming runs this tick or not.
                self.words_requests.setdefault(request["key"].split("/", 1)[1], []).append(request)
                continue
            if request["kind"] == policies.PARTS_KIND:
                # The lead's parts of an item that names several repositories:
                # decided in a step of its own too (`decide_parts`).
                self.parts_requests.setdefault(request["key"].split("/", 1)[1], []).append(request)
                continue
            recorded = next((line for line in self.lead_lines if line["request"] == request_id and self.lead_line_ok(line)), None)
            if recorded:
                if unlisted(recorded["repo"], request_id):
                    continue
                # Decided by an earlier tick. If that tick died after the
                # line and before the start label, and only just now, and
                # nobody has touched the label since, this one puts the
                # label on: the line is there. Otherwise a missing label is
                # someone's decision, and stays.
                item = self.open_issues.get(recorded["repo"], {}).get(recorded["issue"])
                if (recorded["outcome"] == "start" and item is not None and ready not in _labels(item) and recorded["repo"] in included
                        and _login(item) == self.cfg.bot_login and self.now - recorded["at"] <= LEAD_RELABEL_WINDOW and autostart):
                    try:
                        relabel = self.relabel_ok(recorded["repo"], recorded["issue"], item, recorded["at"])
                    except GitHubError as error:
                        self.warnings.append(f"{recorded['repo']}#{recorded['issue']}: could not read its events ({error.status}); the lead's start label "
                                             "is not put back this tick")
                        continue
                    if relabel:
                        self.act("file_lead_ticket", "its start is in the Lead ledger, but the start label is not on the issue yet", repo=recorded["repo"],
                                 request=request, outcome="start", rule=recorded["rule"], issue=recorded["issue"], recorded=True, owner=owner,
                                 max_changed_lines=0)
                        continue
                answer(request_id, recorded["outcome"], recorded["rule"], recorded["repo"], recorded["issue"])
                continue
            if request["kind"] == policies.SCHEDULE_KIND or policies.is_goals_request(request, self.cfg):
                # A job VECTOR drafted (docs/lead.md, "Jobs: the schedule
                # kind"): a pull request in the control repository, merged
                # only on the owner's yes to that exact file.
                outcome, rule = policies.check(request, self.cfg, policy, policies.Counters(
                    today=self.now.date(), from_intake=from_intake.get(request["source"]["intake_id"], 0), proposals_today=counts["proposals"]
                )) if policy is not None else ("never", "policy-unreadable")
                self.schedule_action(request, outcome, rule)
                if outcome != "never":
                    from_intake[request["source"]["intake_id"]] = from_intake.get(request["source"]["intake_id"], 0) + 1
                if outcome == "propose" and rule in policies.DRAFT_RULES:
                    counts["proposals"] += 1
                continue
            if unlisted(name, request_id):
                continue
            repo = included.get(name)
            public = repo is not None and policies.repo_public(repo)

            def counted(has_checks: bool) -> policies.Counters:
                return policies.Counters(
                    autostart=autostart, today=self.now.date(), repo_in_scope=repo is not None, repo_has_checks=has_checks,
                    repo_private=repo is not None and not public, starts_today=counts["today"], open=counts["open"], open_in_repo=in_repo.get(name, 0),
                    from_intake=from_intake.get(request["source"]["intake_id"], 0), proposals_today=counts["proposals"],
                )

            if policy is None:
                if repo is None:
                    outcome, rule = "never", "repo-not-in-scope"
                elif public:
                    outcome, rule = "never", "repo-public"
                else:
                    outcome, rule = policies.capped("propose", "policy-unreadable", None, counted(False))
            else:
                # Whether the repository runs checks is asked only of a
                # request that would otherwise start (it costs a few reads).
                outcome, rule = policies.check(request, self.cfg, policy, counted(True))
                if outcome == "start" and policy.need_checks:
                    try:
                        has_checks = self.repo_has_checks(repo)
                    except GitHubError as error:
                        self.warnings.append(f"{name}: could not tell whether it runs checks ({error.status}); the lead's request is proposed")
                        has_checks = False
                    outcome, rule = policies.check(request, self.cfg, policy, counted(has_checks))
            if outcome == "start" and leadtickets.ticket_body(request, outcome, rule, owner, ready)[1]:
                # Text a reader of the rendered issue would not see: the
                # owner reads it and decides, as for any other such ticket.
                outcome, rule = policies.capped("propose", "brief-not-plain", policy, counted(True))
            if outcome == "never":
                self.act("file_lead_ticket", f"the lead asked; policy says never ({rule})", repo=name, request=request, outcome=outcome, rule=rule, issue=0,
                         recorded=False, owner=owner, max_changed_lines=0)
                continue
            # A tick that died after filing the issue and before writing it
            # down left an issue of the bot's with exactly this request's
            # body, filed after the lead decided it. It is taken up, not
            # filed twice.
            existing = next((number for number, item in sorted(self.open_issues.get(name, {}).items())
                             if _login(item) == self.cfg.bot_login and lead_label in _labels(item) and leadtickets.same_ticket(item, request, owner, ready)), 0)
            self.act("file_lead_ticket", f"the lead asked; policy says {outcome} ({rule})", repo=name, request=request, outcome=outcome, rule=rule, issue=existing,
                     recorded=False, owner=owner, max_changed_lines=policy.max_changed_lines if policy else 0)
            from_intake[request["source"]["intake_id"]] = from_intake.get(request["source"]["intake_id"], 0) + 1
            if outcome == "start":
                counts["today"] += 1
                counts["open"] += 1
                in_repo[name] = in_repo.get(name, 0) + 1
            else:
                counts["proposals"] += 1
        if len(requests) > MAX_LEAD_REQUESTS:
            self.warnings.append(f"{len(requests) - MAX_LEAD_REQUESTS} request(s) of the lead wait for the next tick ({MAX_LEAD_REQUESTS} are decided per tick)")

    def schedule_action(self, request: dict, outcome: str, rule: str):
        """The action for a `schedule` request policy decided. `never`, and a
        `propose` that drafts nothing (a member's answer, a lead switched
        off), are only written down; a draft is `draft_schedule`; a merge is
        `merge_schedule` on the newest draft line for the same file that
        counts, or `never` (schedule-draft-missing) without one. Act checks
        the pull request itself before it merges anything."""
        name = request["repo"]
        if outcome == "never" or (outcome == "propose" and rule not in policies.DRAFT_RULES):
            self.act("draft_schedule", f"the lead asked for a job; policy says {outcome} ({rule})", repo=name, request=request, outcome=outcome,
                     rule=rule, mode="record")
            return
        if outcome == "propose":
            self.act("draft_schedule", f"the owner asked for a job; it is drafted for his yes ({rule})", repo=name, request=request, outcome=outcome,
                     rule=rule, mode="draft")
            return
        path = request["paths"][0]
        drafts = [line for line in self.lead_lines if line["outcome"] == "propose" and line["rule"] in policies.DRAFT_RULES and line["repo"] == name
                  and line["issue"] and (line.get("draft") or {}).get("path") == path and self.lead_line_ok(line)]
        if not drafts:
            self.act("draft_schedule", "the owner said yes to a job, but no draft of it counts", repo=name, request=request, outcome="never",
                     rule="schedule-draft-missing", mode="record")
            return
        draft = drafts[-1]
        self.act("merge_schedule", f"the owner said yes to the drafted job ({rule})", repo=name, request=request, outcome=outcome, rule=rule,
                 pr=draft["issue"], sha256=draft["draft"]["sha256"], branch=draft["draft"]["branch"], action=draft["draft"]["action"],
                 draft_request=draft["request"])

    def lead_ticket(self, request: dict, policy, answer) -> None:
        """A request of the lead to file an item in the company's tracker
        (docs/lead.md, "Tickets"): decided by `tracker_items` in policy.yml
        (agentlib/policy.py `check_ticket`), `file` or `never`, never a
        start. Filed means a `file_tracker_item` action: Act writes the
        Tracker ledger line, the step after it creates the item, and the
        lead is answered `filed` with the item's reference once the broker
        has one (scripts/lead_tick.py). A request whose key is in the
        Tracker ledger was decided before: it is answered from there, and
        the item is sent again with the ledger's other recent lines."""
        request_id, intake = request["request_id"], request["source"]["intake_id"]
        key = trackeritems.lead_key(request_id)
        recorded = next((line for line in self.tracker_lines if line["key"] == key and self.run_ok(line["run"], ("tick.yml",), at=line["at"])), None)
        if recorded is not None:
            self.lead_results.append({"request_id": request_id, "outcome": "filed", "rule": "tracker_items", "repo": "", "issue": 0, "tracker_key": key})
            return
        where = trackeritems.target(self.cfg)
        day_ago = self.now - timedelta(hours=24)
        mine = [line for line in self.tracker_lines if line["source"].startswith("lead:")]
        mine += [{"source": a["source"], "at": self.now} for a in self.actions if a["type"] == "file_tracker_item" and a.get("lead_request")]
        counters = policies.Counters(today=self.now.date(), tracker_configured=where is not None,
                                     items_from_intake=len([line for line in mine if line["source"] == f"lead:{intake}"]),
                                     items_today=len([line for line in mine if line["at"] >= day_ago]))
        if policy is None:
            outcome, rule = ("never", "no-tracker") if where is None else ("never", "policy-unreadable")
        else:
            outcome, rule = policies.check_ticket(request, policy, counters)
        if outcome != "file":
            answer(request_id, "never", rule)
            return
        kind, project = where
        assignee = trackeritems.assignee_for(self.cfg, request["assignee"], kind)
        if request["assignee"] and not assignee:
            rule = "tracker_items.no-owner"
        text = (f"{request['body']}\n\nAsked by the owner: \"{request['source']['quote']}\"\n"
                f"Filed by the lead for the owner (request {request_id[:8]}).")[:trackeritems.MAX_TEXT_CHARS]
        made = trackeritems.item(key, project, request["title"], text, [], assignee)
        if made is None:
            answer(request_id, "never", "not-a-ticket")
            return
        self.act("file_tracker_item", f"the lead asked for a tracker item; policy says file ({rule})", kind=kind, source=f"lead:{intake}", item=made,
                 repo=self.control, number=0, lead_request=request_id, rule=rule)

    # ------------------------------------------------- the ghosts' tickets

    def lead_triage(self, request: dict, policy, answer) -> None:
        """The lead's decision on a routine proposal (docs/lead.md, "Triage";
        agentlib/triage.py): code checks it, and only then is it written
        down. A key decided before is answered as recorded. Refused (`never`)
        unless triage's lead is switched on and the key's Ghost tickets line
        (written by a tick that checks out) put it in the lead's lane. The
        lane is decided again by code from policy.yml as it is now: if it is
        no longer the lead's, the decision becomes the owner's whatever the
        lead said. `ask` is the owner's too. Past `triage.lead.per_day`
        decisions in 24 hours it waits (no answer). A decision is a `triage`
        action: Act writes its Triage line, and the tracker is told from that
        line (`announce_triage`), never before. Nothing starts from it."""
        request_id, key = request["request_id"], request["key"]
        recorded = next((line for line in self.triage_lines if line["key"] == key and self.lead_line_ok(line)), None)
        if recorded:
            # Nothing is filed for it: `never`, with the decision as the rule.
            answer(request_id, "never", f"triage.{recorded['decision']}", request["repo"], 0)
            return
        if policy is None or policy.triage is None or not policy.triage.lead_enabled:
            answer(request_id, "never", "triage-off")
            return
        line = next((line for line in self.ghost_lines if line["key"] == key), None)
        if line is None or line["outcome"] != "propose" or self.lane_of(line) != triage.LEAD or not self.lead_line_ok(line):
            answer(request_id, "never", "triage-not-the-leads")
            return
        if any(a["type"] == "triage" and a["key"] == key for a in self.actions):
            return
        decided = len([t for t in self.triage_lines if t["at"] >= self.now - timedelta(hours=24)]) + len([a for a in self.actions if a["type"] == "triage"])
        if decided >= policy.triage.lead_per_day:
            self.warnings.append(f"the lead's decision on {key} waits: {policy.triage.lead_per_day} were made in the last 24 hours")
            return
        block = line["block"]
        lane, why = triage.proposal_lane(policy, {"kind": block["kind"], "repo": line["repo"], "paths": list(block["paths"]), "title": block["title"]},
                                         line["rule"], False)
        decision, reason = request["decision"], triage.reason_line(request["body"])
        if lane != triage.LEAD:
            decision, reason = "ask", f"It is no longer a routine proposal: {why}."
        if decision == "ask":
            decision = "owner"
        if not reason:
            reason = "The lead gave no reason."
        self.act("triage", f"the lead decided ({decision})", repo=line["repo"], key=key, decision=decision, request_id=request_id, reason=reason)

    def announce_triage(self):
        """The tracker is told what the lead decided (docs/lead.md, "Triage"),
        from the Triage ledger's lines of the last two days, so a tick that
        died after the line tells it on the next: one comment as the lead's
        own account with the reason, and then accepted: its `for:lead` label
        off, it stays in the backlog; declined: the label off and the item
        cancelled; the owner's: labelled `needs-owner` for his Needs you.
        The broker and Plane keep each comment once (its key). Plane only:
        an item in another tracker is said in the notes."""
        if "plane" not in self.ticket_updates:
            return
        tracked = {line["key"]: line for line in self.tracker_lines if line["kind"] == "plane"}
        lead_ghost = self.ghosts.lead if self.ghosts is not None else ""
        name = self.ghosts.callsign(lead_ghost) if lead_ghost else "the lead"
        doc = self.docs.get("plane") or {}
        pending = {key: number for project in doc.get("projects") or [] if isinstance(project, dict)
                   for key, number in (project.get("intake_refs") or {}).items() if isinstance(key, str) and isinstance(number, str)}
        for line in self.triage_lines:
            if self.now - line["at"] > timedelta(hours=48) or not self.lead_line_ok(line):
                continue
            if line["decision"] in ("accept", "decline") and line["key"] in pending:
                # For the owner's daily digest (docs/sessions.md, "The card keeper"):
                # "VECTOR accepted 4, declined 1: ...", each one he can override.
                self.triage_decisions.append({"card": pending[line["key"]], "decision": line["decision"], "reason": line["reason"],
                                              "title": str(((tracked.get(line["key"]) or {}).get("item") or {}).get("title") or "")[:120],
                                              "who": name, "run": line["run"], "at": markers.iso(line["at"])})
            if line["key"] not in tracked:
                self.tracker_notes.append(f"{line['key']}: the lead's decision ({line['decision']}) is in the Triage ledger; its item is not one in Plane")
                continue
            state, lane = {"accept": ("", "none"), "decline": ("group:cancelled", "none"), "owner": ("", triage.label(triage.OWNER))}[line["decision"]]
            self.ticket_updates["plane"].append(trackers.update(
                f"key:{line['key']}", tracked[line["key"]]["item"]["project"], f"triage/{line['decision']}",
                triage.update_words(line["decision"], line["reason"], name), [], state, ghost=lead_ghost, lane=lane))

    def lane_of(self, line: dict) -> str:
        """A proposal's lane now: its newest Lanes line that checks out, else
        the one its Ghost tickets line was filed with ('' before triage)."""
        moved = [lane for lane in self.lane_lines if lane["key"] == line["key"] and not lane.get("moved") and self.lead_line_ok(lane)]
        return moved[-1]["lane"] if moved else (line["block"].get("lane") or "")

    def recheck_lanes(self):
        """Every proposal that may still wait, its lane decided again by the
        same code (docs/lead.md, "A lane checked again"): one filed before
        triage that still waits in the owner's intake (the broker lists the
        keys pending there), and one triaged in the last GHOST_REQUEST_DAYS
        whose lane policy.yml now decides differently. Not one the lead
        decided, nor one that started, went stale or was never filed. A
        change is a `relane` action: Act writes its Lanes line, and the
        tracker hears of it from the line (`announce_lanes`). At most
        GHOST_PER_TICK a tick, oldest first. Only with triage, Plane, and a
        broker that files by lane."""
        policy = self.ghost_policy.get("policy")
        doc = self.docs.get("plane") or {}
        if policy is None or policy.triage is None or doc.get("lanes") is not True or "plane" not in self.cfg.trackers:
            return                          # an older broker could not move it: nothing is written that it could not carry out
        pending = {key: number for project in doc.get("projects") or [] if isinstance(project, dict)
                   for key, number in (project.get("intake_refs") or {}).items() if isinstance(key, str) and isinstance(number, str)}
        self.record_moves(doc)
        tracked = {line["key"] for line in self.tracker_lines if line["kind"] == "plane"}
        decided = {line["key"] for line in self.triage_lines}
        entries = [entry for entry in ghosttickets.request_entries(self.review_comments, ACTIONS_BOT)
                   if entry["at"] >= self.now - timedelta(days=GHOST_REQUEST_DAYS)]
        by_key = {ghosttickets.key(entry["run"], entry["source"], n): (entry, item) for entry in entries for n, item in enumerate(entry["items"], 1) if item}
        included = {repo["name"]: repo for repo in self.included}
        left = GHOST_PER_TICK
        for line in self.ghost_lines:
            if line["outcome"] != "propose" or line["block"].get("where") != "plane" or line["key"] not in tracked or line["key"] in decided:
                continue
            was = self.lane_of(line)
            if not was and line["key"] not in pending:
                continue                    # before triage, and no longer waiting in the intake: a person decided it
            if was and line["key"] not in by_key:
                continue                    # triaged long ago: its fields are gone, it is not decided again
            if left <= 0:
                self.ghost_notes.append(f"{line['key']}: its lane waits for the next tick (at most {GHOST_PER_TICK} a tick)")
                break
            block = line["block"]
            found = by_key.get(line["key"])
            item = found[1] if found else {"kind": block["kind"], "repo": line["repo"], "paths": list(block["paths"]), "title": block["title"],
                                           "size": block["size"]}
            if found:
                entry = found[0]
                origin = (entry["repo"], entry["issue"])
                lane, why = self.triage_lane(item, line["key"], origin, self.ghost_depth(origin), included.get(line["repo"]), policy, line["rule"],
                                             entry["source"] == "schedule", family="split" if entry["source"] == sizecheck.SOURCE else "")
            else:
                lane, why = triage.proposal_lane(policy, item, line["rule"], False)
            if lane == was:
                continue
            left -= 1
            self.act("relane", f"its lane is decided again: {lane} ({why})", repo=line["repo"], key=line["key"], lane=lane, was=was, reason=why,
                     number=pending.get(line["key"], "") if lane in (triage.QUEUED, triage.LEAD, triage.COORDINATOR) else "")

    def record_moves(self, doc: dict):
        """A proposal moved out of the intake gets a new number in the
        tracker. Once the broker says the move is done (its items document's
        `moved`: the key, the number it had, the one it has), the Lanes
        ledger records both, once (`lane_moved`): the old number stays
        findable from the new one."""
        done = {line["key"] for line in self.lane_lines if line.get("moved")}
        asked = {line["key"]: line for line in self.lane_lines if not line.get("moved") and line.get("from")}
        for project in doc.get("projects") or []:
            for move in (project.get("moved") or []) if isinstance(project, dict) else []:
                if not isinstance(move, dict) or move.get("key") in done or move.get("key") not in asked:
                    continue
                if not all(isinstance(move.get(k), str) and re.fullmatch(r"[A-Z0-9]{1,12}-[0-9]{1,9}", move[k]) for k in ("from", "to")) or move["from"] == move["to"]:
                    continue
                done.add(move["key"])
                self.act("lane_moved", f"moved out of the intake: {move['from']} is now {move['to']}", repo=self.control, key=move["key"],
                         number=move["from"], new_number=move["to"])

    def announce_lanes(self):
        """The tracker is told where a proposal moved (its Lanes line of the
        last two days, keyed, so a tick that died after the line tells it on
        the next), as the ghost that filed it: one plain comment with why,
        and its lane label. A proposal moved out of the owner's intake
        becomes an ordinary item in its lane (the broker moves it). One
        filed before triage that stays the owner's needs nothing: it is in
        his intake already."""
        if "plane" not in self.ticket_updates:
            return
        tracked = {line["key"]: line for line in self.tracker_lines if line["kind"] == "plane"}
        copy = getattr(self.cfg.plane, "moved_from_intake", "keep") if self.cfg.plane is not None else "keep"
        for line in self.lane_lines:
            if line.get("moved") or self.now - line["at"] > timedelta(hours=48) or line["key"] not in tracked or not self.lead_line_ok(line):
                continue
            if not line["was"] and line["lane"] == triage.OWNER:
                continue
            item = tracked[line["key"]]["item"]
            self.ticket_updates["plane"].append(trackers.update(
                f"key:{line['key']}", item["project"], f"lane/{line['lane']}/{line['at'].strftime('%Y%m%d%H%M%S')}",
                triage.move_words(line["lane"], line["was"], line["why"]), [], "", ghost=item.get("ghost") or "", lane=triage.label(line["lane"]),
                intake_copy=copy))

    def triage_queue(self):
        """The routine proposals waiting for the lead (lane `lead` in the Ghost
        tickets ledger, filed in the last GHOST_REQUEST_DAYS, not decided
        yet), with their person-facing fields from their request lines, for
        the status feed the lead reads. At most MAX_LEAD_QUEUE, oldest first. Only while
        policy.yml's triage has the lead switched on."""
        policy = self.ghost_policy.get("policy")
        if policy is None or policy.triage is None or not policy.triage.lead_enabled:
            return
        entries = [entry for entry in ghosttickets.request_entries(self.review_comments, ACTIONS_BOT)
                   if entry["at"] >= self.now - timedelta(days=GHOST_REQUEST_DAYS)]
        by_key = {ghosttickets.key(entry["run"], entry["source"], n): item for entry in entries for n, item in enumerate(entry["items"], 1) if item}
        decided = {line["key"] for line in self.triage_lines}
        for line in self.ghost_lines:
            if (line["outcome"] != "propose" or self.lane_of(line) != triage.LEAD or line["key"] in decided or line["key"] not in by_key
                    or line["at"] < self.now - timedelta(days=GHOST_REQUEST_DAYS)):
                continue
            item = by_key[line["key"]]
            self.lead_queue.append({"key": line["key"], "repo": line["repo"], "kind": item["kind"], "size": item["size"], "rule": line["rule"],
                                    **{k: prompts.one_line(str(item.get(k) or ""), 300) for k in ("title", "what", "why", "if_accepted", "if_declined", "risk")}})
            if len(self.lead_queue) >= MAX_LEAD_QUEUE:
                break

    def ghost_request_ok(self, entry: dict) -> bool:
        """Does this request line count? Written by a run of work.yml for
        exactly this repository and issue (the author's tickets and the
        reviewers' findings of a work run), or of review.yml for exactly
        this repository and pull request (a reviewer's findings), on the
        default branch, started by the schedule or a dispatch, alive when
        the line was written."""
        if entry["source"] == "event":
            # An alert's ticket from the event bus (`handle_event_tickets`):
            # written by a tick.yml run, in this repository.
            return entry["repo"] == self.control and self.run_ok(entry["run"], ("tick.yml",), at=entry["at"])
        if entry["source"] == "call":
            # What VECTOR's desk handed over while the call was on
            # (`handle_desk_tickets`): written by a tick.yml run, for a call
            # page here.
            return entry["repo"] == self.control and self.run_ok(entry["run"], ("tick.yml",), at=entry["at"])
        if entry["source"] == "desk":
            # What the people asked VECTOR to file in a call (docs/desk.md):
            # written by a desk.yml run, for a call page here.
            return entry["repo"] == self.control and self.run_ok(entry["run"], ("desk.yml",), lambda p: p["kind"] == "desk", at=entry["at"])
        if entry["source"] == sizecheck.SOURCE:
            # The parts the size check cut a ticket into: written by a tick.yml
            # run, for a ticket whose Split line counts (agentlib/sizeplan.py).
            return self.split_request_ok(entry)
        if entry["source"] == "schedule":
            # A scheduled job's tickets: written by a schedule.yml run, for a
            # digest it filed here (docs/schedules.md, "Starting a schedule's tickets").
            return entry["repo"] == self.control and self.run_ok(entry["run"], ("schedule.yml",), lambda p: p["kind"] == "schedule", at=entry["at"])
        if self.run_ok(entry["run"], ("work.yml",), lambda p: p["kind"] == "work" and p["repo"] == entry["repo"] and p["issue"] == entry["issue"],
                       at=entry["at"]):
            return True
        return entry["source"] != "author" and self.run_ok(
            entry["run"], ("review.yml",), lambda p: p["kind"] == "review" and p["repo"] == entry["repo"] and p["pr"] == entry["pr"], at=entry["at"])

    def ghost_depth(self, origin: tuple[str, int]) -> int:
        """How deep in a chain of ghost-filed tickets a ticket filed from
        work on `origin` is: one more than `origin`'s own depth when origin
        is a ticket a ghost filed (its line in the Ghost tickets ledger,
        written by a tick that checks out), else 1."""
        own = [line["depth"] for line in self.ghost_lines if line["outcome"] != "never" and line["issue"] and (line["repo"], line["issue"]) == origin
               and self.lead_line_ok(line)]
        return (max(own) + 1) if own else 1

    def github_catalog(self, repo: str) -> dict | None:
        """A repository's catalog (agentlib/githubcatalog.py): its labels
        and open milestones, once per tick; None when they cannot be read
        (the tracker-only fields then go, said)."""
        cache = self.__dict__.setdefault("_github_catalogs", {})
        if repo not in cache:
            try:
                labels, milestones = self.gh.repo_labels(self.org, repo), self.gh.open_milestones(self.org, repo)
                cache[repo] = githubcatalog.catalog(labels, milestones, self.cfg.labels.values(), self.now.strftime("%Y-%m-%d"), self.roster())
            except (GitHubError, AttributeError):
                cache[repo] = None
        return cache[repo]

    def hold_to_catalog(self, kind: str, project: str, key: str, labels: list, fields: dict) -> tuple[list, dict]:
        """A scheduled job's item held to the tracker's catalog
        (agentlib/trackercatalog.py): the system's labels always; another
        label, and each field, only where the tracker has it, the rest said
        in tracker_notes. Without a catalog (a broker from before it) only
        the system's labels go, and no fields."""
        catalog = trackercatalog.flat(trackercatalog.of_document(self.docs.get(kind), project), [])
        kept = [label for label in labels if trackeritems.system_label(label) or (catalog is not None and label in catalog["labels"])]
        for label in labels:
            if label not in kept:
                self.tracker_notes.append(f"{key}: label {label!r} left off: " + ("the tracker has no such label" if catalog else "no tracker catalog"))
        if catalog is None:
            if fields:
                self.tracker_notes.append(f"{key}: its fields left off: no tracker catalog")
            return kept, {}
        known = {"module": catalog["modules"], "cycle": catalog["cycles"], "estimate": catalog["estimates"], "parent": catalog["refs"]}
        held = {}
        for name, value in fields.items():
            if name == "due" or value in known.get(name, ()):
                held[name] = value
            else:
                self.tracker_notes.append(f"{key}: {name} {value!r} left off: the tracker has no such {name}")
        return kept, held

    def roster(self) -> list:
        """The ghosts' callsigns and roles: who a ticket may suggest as its
        assignee (ticketshape `assignee`)."""
        if self.ghosts is None:
            return []
        return sorted({value for ghost in self.ghosts.ghosts.values() for value in (ghost["callsign"], ghost["role"])})

    def ghost_who(self, entry: dict) -> dict:
        """Who filed it, from the tick's own data (display only; nothing is
        decided by it): the session's ghost for the author's tickets, the
        reviewer seat's ghost for a reviewer's findings, their callsign and
        role, and the session's id."""
        who = {"source": entry["source"], "ghost": "", "callsign": "", "role": "", "session": ""}
        if entry["source"] == sizecheck.SOURCE:
            return self.split_who(entry)
        if entry["source"] == "schedule":
            parsed = markers.parse_run_name((self._run_cache.get(entry["run"]) or {}).get("display_title") or "") or {}
            who["schedule"] = parsed.get("id") or ""
            return who
        if entry["source"] == "event":
            # An alert's ticket: no ghost raised it, the event bus did.
            return who
        if self.ghosts is None:
            return who
        anchor = self.session_anchor(entry["repo"], entry["issue"])
        if anchor:
            who["session"] = ghosts_mod.session_ref(self.tenant, anchor)
        ghost = self.session_ghost(entry["repo"], entry["issue"]) if entry["source"] == "author" else (self.review_ghosts(entry["repo"], entry["issue"]) or {}).get(entry["source"])
        if ghost and self.ghosts.known(ghost.get("id")):
            who.update({"ghost": ghost["id"], "callsign": self.ghosts.callsign(ghost["id"]), "role": str(self.ghosts.ghosts[ghost["id"]].get("role") or "")})
        return who

    def holds_a_slot(self, repo: str, issue: int) -> bool:
        """Does a self-started ticket count toward `limits.open_at_once` and
        `per_repo_at_once`? Only while the system still has it: open and
        neither stuck nor blocked. A stuck or blocked one has left the
        system's hands (it shows under "Needs you"), so it frees its slot;
        if a person takes the label off, it counts again. A repository whose
        issues could not be listed counts as holding."""
        if repo in self.unlisted:
            return True
        item = self.open_issues.get(repo, {}).get(issue)
        return item is not None and not ({self.cfg.label("stuck"), self.cfg.label("blocked")} & set(_labels(item)))

    def ghost_start_decision(self, item: dict, made: str, origin: tuple[str, int], depth: int, repo: dict | None, policy, autostart: bool,
                             starts_today: int, open_started: list, scheduled: bool = False, family: str = "") -> tuple[str, str]:
        """`start` or `propose` for a ghost's ticket that will be filed. It
        starts by itself only when policy.yml lists `ghost_filed` in
        `start_alone.provenance`, the chain is not deeper than
        `ghost_filed.max_depth`, fewer than `ghost_filed.starts_per_day`
        ghost-filed tickets started in 24 hours, and every line the lead's
        tickets are held to holds (agentlib/policy.py `check`, with
        LEAD_AUTOSTART, the repository's checks, `limits.open_at_once` and
        `per_repo_at_once` over the lead's and the ghosts' open starts).
        Never for a kind in `always_ask` (but a small `follow-up`) or
        `never`, a public repository or one in `start_alone.exclude_repos`."""
        if policy is None:
            return "propose", "schedule.proposed" if scheduled else "ghost.proposed"
        if scheduled:
            # A scheduled job's ticket: only where policy.yml lists
            # `schedule_filed`, within its own caps; no chain to bound.
            if policies.SCHEDULE_FILED not in policy.provenance:
                return "propose", "schedule.proposed"
            if starts_today >= policy.schedule_limit("starts_per_day"):
                return "propose", "schedule.starts_per_day"
        elif policies.GHOST_FILED not in policy.provenance:
            return "propose", "ghost.proposed"
        elif depth > policy.ghost_limit("max_depth"):
            return "propose", "ghost.depth"
        elif family == "split":
            # A part the size check cut (agentlib/sizecheck.py): a ghost's
            # ticket in every way, with its own daily cap on starts.
            if starts_today >= (policy.split.starts_per_day if policy.split is not None else 0):
                return "propose", "split.starts_per_day"
        elif starts_today >= policy.ghost_limit("starts_per_day"):
            return "propose", "ghost.starts_per_day"
        if repo is None:
            return "propose", "schedule.proposed" if scheduled else "ghost.proposed"
        public = policies.repo_public(repo)
        if public and family == "event":
            # An alert's ticket: its words are the system's, but the alert is
            # about our own production; it never starts by itself in public.
            return "propose", "public.event"
        # A `writer: lab` job's own article (decision 20261202-232216): kind
        # `content` may start too, for this ticket alone.
        lab_job = self.lab_content(item, made, repo) if scheduled else ""
        if lab_job and not public and publicguard.find(self.cfg, item["title"], item["why"], item["acceptance"], *item["evidence"], *item["paths"],
                                                       private_repos=self.private_names()):
            # A site published from a private repository: its text is held
            # to the private terms as a public repository's is.
            return "propose", "public.private-term"
        if public:
            # A public repository (docs/lead.md, "Public repositories"):
            # only where policy.yml switches it on, only from work our own
            # people started, and only text that holds none of the
            # business's private terms.
            if not policy.public_starts:
                return "propose", "public.off"
            if not scheduled and not self.origin_ours(origin):
                return "propose", "public.outsider-origin"
            if publicguard.find(self.cfg, item["title"], item["why"], item["acceptance"], *item["evidence"], *item["paths"],
                                private_repos=self.private_names()):
                return "propose", "public.private-term"
        # Rule 3 of the stopped tickets (1 Dec 2026): a ticket that names a
        # file the default branch does not hold never starts by itself.
        if any(sizecheck.concrete(path) and self.on_default(item["repo"], path) is False for path in item["paths"]):
            return "propose", "ghost.not-on-default"
        request = ghosttickets.as_request(item, made, origin, business_slug(self.cfg.business), markers.iso(self.now))

        def counted(has_checks: bool) -> policies.Counters:
            return policies.Counters(autostart=autostart, today=self.now.date(), repo_in_scope=True, repo_has_checks=has_checks, repo_private=not public,
                                     starts_today=0, open=len(open_started), open_in_repo=len([1 for name, _n in open_started if name == item["repo"]]))

        also = (policies.LAB_CONTENT_KIND,) if lab_job else ()
        outcome, rule = policies.check(request, self.cfg, policy, counted(True), also)
        if outcome == "start" and policy.need_checks:
            try:
                has_checks = self.repo_has_checks(repo)
            except GitHubError as error:
                self.warnings.append(f"{item['repo']}: could not tell whether it runs checks ({error.status}); a ghost's ticket is proposed")
                has_checks = False
            outcome, rule = policies.check(request, self.cfg, policy, counted(has_checks), also)
        return ("start", rule) if outcome == "start" else ("propose", rule)

    def origin_ours(self, origin: tuple[str, int]) -> bool:
        """Was the work a ghost's ticket came from opened by our own people
        (the bot, or someone in `allowed_actors`)? An issue an outsider
        opened is data: what came of working on it never starts by itself
        in a public repository. Not known: no."""
        issue = self.open_issues.get(origin[0], {}).get(origin[1])
        if issue is None:
            try:
                issue = self.gh.issue(self.org, origin[0], origin[1])
            except GitHubError:
                return False
        return _login(issue) in {self.cfg.bot_login, *self.cfg.allowed_actors}

    def private_names(self) -> tuple:
        """The business's repositories anyone outside cannot read: the
        control repository, the private ones agents work on, and the excluded
        ones named outright. A reference to one never goes into a public
        repository (agentlib/publicguard.py)."""
        names = {self.control} | {repo["name"] for repo in self.included if not policies.repo_public(repo)}
        return tuple(sorted(names | {name for name in self.cfg.exclude_repos if re.fullmatch(r"[A-Za-z0-9._-]+", name)}))

    def public_safe(self, item: dict) -> dict:
        """A ghost's ticket as it may be filed in a public repository: its
        evidence without what points into a private repository."""
        kept = [entry for entry in item["evidence"] if not publicguard.find(self.cfg, entry, private_repos=self.private_names())]
        return dict(item, evidence=kept) if kept else item

    def ghost_relabel(self):
        """A ghost's ticket whose `start` line is in the ledger but whose
        start label is not on (a tick died between the line and the label):
        put it on, within the hour, if nobody has touched the label since
        and LEAD_AUTOSTART is on. Later, a missing label is someone's
        decision."""
        if self.ghost_policy.get("autostart") is not True:
            return
        included = {repo["name"] for repo in self.included}
        for line in self.ghost_lines:
            if line["outcome"] != "start" or not line["issue"] or line["repo"] not in included or self.now - line["at"] > LEAD_RELABEL_WINDOW:
                continue
            item = self.open_issues.get(line["repo"], {}).get(line["issue"])
            if item is None or self.cfg.label("ready") in _labels(item) or _login(item) != self.cfg.bot_login or not self.lead_line_ok(line):
                continue
            try:
                relabel = self.relabel_ok(line["repo"], line["issue"], item, line["at"])
            except GitHubError as error:
                self.warnings.append(f"{line['repo']}#{line['issue']}: could not read its events ({error.status}); a ghost's start label is not put back")
                continue
            if relabel:
                self.act("file_ghost_ticket", "its start is in the Ghost tickets ledger, but the start label is not on the issue yet", repo=line["repo"],
                         issue=line["issue"], key=line["key"], outcome="start", rule=line["rule"], recorded=True, where="github")

    def triage_lane(self, item: dict, made: str, origin: tuple[str, int], depth: int, repo: dict | None, policy, rule: str,
                    scheduled: bool, family: str = "") -> tuple[str, str]:
        """(lane, why) of a ghost's or a job's proposal (agentlib/triage.py):
        held by the switch or a rate cap, it is queued only if it would start
        with the switch on and every cap free (policy asked again with them
        lifted); otherwise the lane by policy.yml's lists and its fields."""
        would_start = False
        if rule in ghosttickets.HELD_RULES:
            would_start = self.ghost_start_decision(item, made, origin, depth, repo, policy, True, 0, [], scheduled=scheduled, family=family)[0] == "start"
        return triage.proposal_lane(policy, item, rule, would_start)

    MAX_DESK_PER_TICK = 6

    def handle_desk_tickets(self):
        """VECTOR's desk's tickets while the call is on (docs/desk.md; the
        broker keeps them, broker/desktickets.py). The tick writes each new
        one down as a ghost tickets request line of its own (source `call`,
        for the call's page here), which the next tick decides exactly as it
        decides a ghost's: policy.yml, every cap, the lanes. The broker
        rings the bell when it hears one was written down, so that tick
        comes at once. One written down before is answered with what became
        of it: started, proposed or never (its Ghost tickets line). The
        ticket is the people's words: held to the shape, never read as
        instructions."""
        tickets = (self.desk_in or {}).get("tickets")
        if not isinstance(tickets, list):
            return
        lines = {line["key"]: line for line in self.ghost_lines if self.lead_line_ok(line)}
        new: dict = {}
        for entry in tickets[:40]:
            if not isinstance(entry, dict) or not isinstance(entry.get("key"), str) or not re.fullmatch(r"[0-9]{1,15}\.[0-9]{1,4}/[1-3]", entry["key"]):
                continue
            made = entry.get("made") if isinstance(entry.get("made"), str) and re.fullmatch(r"ghost/[0-9]{1,15}/call/[1-9]", entry["made"]) else ""
            if made:
                line = lines.get(made)
                if line is not None:
                    outcome = {"start": "started", "propose": "proposed"}.get(line["outcome"], "never")
                    ref = f"{line['repo']}#{line['issue']}" if line.get("issue") else None
                    self.desk_results.append({"key": entry["key"], "outcome": outcome, "rule": line["rule"][:60] or None, "ref": ref, "url": None})
                continue
            anchor = entry.get("anchor") if isinstance(entry.get("anchor"), str) else ""
            found = re.fullmatch(r"github:([0-9]{1,20})#([0-9]{1,9})", anchor)
            if found is None:
                continue
            ticket, problems = ghosttickets.parse_file(json.dumps([entry.get("ticket")]), ticketshape.goal_ids())
            if not ticket:
                self.desk_results.append({"key": entry["key"], "outcome": "never", "rule": "shape", "ref": None, "url": None})
                self.warnings.append(f"desk ticket {entry['key']}: not of the ticket shape ({prompts.one_line('; '.join(problems), 160)})")
                continue
            new.setdefault(int(found.group(2)), []).append((entry["key"], ticket[0]))
        left = self.MAX_DESK_PER_TICK
        for issue, items in sorted(new.items()):
            items = items[:min(left, ghosttickets.most_of("call"))]
            if not items:
                continue
            left -= len(items)
            self.act("desk_tickets_line", f"VECTOR's desk filed {len(items)} ticket(s) while the call was on", repo=self.control, issue=issue,
                     items=[ticket for _key, ticket in items], keys=[key for key, _ticket in items])
            for n, (key, _ticket) in enumerate(items, 1):
                self.desk_results.append({"key": key, "outcome": "recorded", "rule": None, "ref": None, "url": None,
                                          "made": ghosttickets.key(runtime.run_id(), "call", n)})

    def handle_event_tickets(self):
        """The event bus's tickets for alerts (docs/events.md, "Subscribers":
        `ticket`; the broker keeps them, broker/eventtickets.py): one per
        incident, built by the broker's code from the alert's allowlisted
        facts. The tick writes each new one down as a ghost tickets request
        line of its own (source `event`, in this repository), which the next
        tick decides exactly as it decides a ghost's: policy.yml, the ghosts'
        caps and starts, the lanes. A ticket the broker marked `start: false`
        (an investigation of a money alert) is filed as `ops`, which always
        asks. One written down before is answered with what became of it.

        An incident that closed is the broker's `closes`: a ticket filed as a
        GitHub issue and never started is closed with a comment (nothing was
        done for it); one that was started is noted on its issue (the ghost
        carries on, and its review decides); one in the tracker or never
        filed is noted only, here."""
        data = self.event_in or {}
        tickets, closes = data.get("tickets"), data.get("closes")
        lines = {line["key"]: line for line in self.ghost_lines if self.lead_line_ok(line)}
        new = []
        for entry in (tickets if isinstance(tickets, list) else [])[:40]:
            if not isinstance(entry, dict) or not isinstance(entry.get("key"), str) or not re.fullmatch(r"e[0-9a-f]{24}", entry["key"]):
                continue
            made = entry.get("made") if isinstance(entry.get("made"), str) and re.fullmatch(r"ghost/[0-9]{1,15}/event/[1-9]", entry["made"]) else ""
            if made:
                line = lines.get(made)
                if line is not None:
                    outcome = {"start": "started", "propose": "proposed"}.get(line["outcome"], "never")
                    ref = f"{line['repo']}#{line['issue']}" if line.get("issue") else None
                    self.event_results.append({"key": entry["key"], "outcome": outcome, "rule": line["rule"][:60] or None, "ref": ref, "url": None})
                continue
            raw = entry.get("ticket") if isinstance(entry.get("ticket"), dict) else None
            if raw is not None and entry.get("start") is False:
                raw = {**raw, "kind": "ops"}
            ticket, problems = ghosttickets.parse_file(json.dumps([raw]), ticketshape.goal_ids())
            if not ticket:
                self.event_results.append({"key": entry["key"], "outcome": "never", "rule": "shape", "ref": None, "url": None})
                self.warnings.append(f"event ticket {entry['key']}: not of the ticket shape ({prompts.one_line('; '.join(problems), 160)})")
                continue
            new.append((entry["key"], ticket[0]))
        # One request line a tick (its keys are the tick's run and the item's
        # place in it); the rest are served again and wait for the next tick.
        items = new[:ghosttickets.most_of("event")]
        if items:
            self.act("event_tickets_line", f"{len(items)} alert(s) from the event bus to file", repo=self.control, issue=0,
                     items=[ticket for _key, ticket in items], keys=[key for key, _ticket in items])
            for n, (key, _ticket) in enumerate(items, 1):
                self.event_results.append({"key": key, "outcome": "recorded", "rule": None, "ref": None, "url": None,
                                           "made": ghosttickets.key(runtime.run_id(), "event", n)})
        for entry in (closes if isinstance(closes, list) else [])[:40]:
            if not isinstance(entry, dict) or not isinstance(entry.get("key"), str) or not re.fullmatch(r"e[0-9a-f]{24}", entry["key"]):
                continue
            ref = entry.get("ref") if isinstance(entry.get("ref"), str) else ""
            found = re.fullmatch(r"([A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,8})", ref)
            if found is None or found.group(1) not in {r["name"] for r in self.included}:
                self.event_results.append({"key": entry["key"], "closed": "noted", **({"ref": ref} if ref else {})})
                continue
            started = entry.get("outcome") == "started"
            self.act("event_ticket_close", "its alert's incident closed" + ("; it was started, so it is noted" if started else "; nothing was started for it"),
                     repo=found.group(1), issue=int(found.group(2)), close=not started)
            self.event_results.append({"key": entry["key"], "closed": "noted" if started else "closed", "ref": ref})

    def handle_ghost_tickets(self):
        """The tickets the ghosts proposed (docs/tickets.md, "Tickets from
        the ghosts"; agentlib/ghosttickets.py). Each item of a request line
        in the Reviews ledger whose run checks out (`ghost_request_ok`) and
        whose key the Ghost tickets ledger (or the Tracker ledger) does not
        have yet becomes one `file_ghost_ticket` action:

          * never: its repository is not one agents work on; a GitHub issue
            would go to a public repository; an open ticket's title agrees
            with its title (`duplicate`, the lead's title rule);
            `ghost_filed.per_origin` tickets already came of the same work,
            or `ghost_filed.per_day` in 24 hours. Written down, nothing filed.
          * start (`ghost_start_decision`): a GitHub issue, labelled
            `agent-filed` (and `from:<origin>`), then its `start` line, then
            the start label.
          * propose: filed for a person, labelled `agent-filed` (and
            `from:<origin>`), never the start label: in the company's tracker
            when business.yml names one, else as a GitHub issue in its
            repository.

        A target repository whose issues could not be listed waits."""
        entries = [entry for entry in ghosttickets.request_entries(self.review_comments, ACTIONS_BOT)
                   if entry["at"] >= self.now - timedelta(days=GHOST_REQUEST_DAYS)]
        if not entries:
            return
        where = trackeritems.target(self.cfg)
        included = {repo["name"]: repo for repo in self.included}
        known = {line["key"] for line in self.ghost_lines} | {line["key"] for line in self.tracker_lines}
        day_ago = self.now - timedelta(hours=24)
        policy = self.ghost_policy.get("policy")
        autostart = self.ghost_policy.get("autostart") is True
        limit = policy.ghost_limit if policy is not None else (lambda key: policies.GHOST_DEFAULTS[key])
        schedule_limit = policy.schedule_limit if policy is not None else (lambda key: policies.SCHEDULE_DEFAULTS[key])

        def family(line_key: str) -> str:
            """A scheduled job's tickets, the size check's parts and the
            ghosts' are counted apart."""
            return ("schedule" if "/schedule/" in line_key else "split" if f"/{sizecheck.SOURCE}/" in line_key
                    else "event" if "/event/" in line_key else "ghost")

        # The size check's parts: as many as its splits may make (policy.yml `split:`).
        split = policy.split if policy is not None else None
        split_caps = (2 * split.max_children, split.per_day * split.max_children) if split is not None else (ghosttickets.MAX_SPLIT, 0)
        # An alert's tickets: one per incident and the source's hourly and
        # daily caps are the broker's (eventtickets.py); here the ghosts' daily
        # cap holds, counted apart, and no origin cap (every alert's line has
        # the same origin, this repository).
        caps = {"ghost": (limit("per_origin"), limit("per_day")), "schedule": (schedule_limit("per_origin"), schedule_limit("per_day")),
                "split": split_caps, "event": (10 ** 6, limit("per_day"))}
        # The ghosts' own starts in 24 hours (apart from the lead's), and
        # what is open of every self-started ticket, the lead's and theirs:
        # `limits.open_at_once` and `per_repo_at_once` hold over both.
        ghost_started = [line for line in self.ghost_lines if line["outcome"] == "start" and line["issue"]]
        started_today = {"ghost": 0, "schedule": 0, "split": 0, "event": 0}
        for line in ghost_started:
            if line["at"] >= day_ago:
                started_today[family(line["key"])] += 1
        lead_started = [line for line in self.lead_lines if line["outcome"] == "start" and line["issue"] and line["rule"] not in policies.MERGE_RULES]
        open_started = [(line["repo"], line["issue"]) for line in lead_started + ghost_started if self.holds_a_slot(line["repo"], line["issue"])]
        filed = [line for line in self.ghost_lines if line["outcome"] != "never"]
        filed_today = {"ghost": 0, "schedule": 0, "split": 0, "event": 0}
        for line in filed:
            if line["at"] >= day_ago:
                filed_today[family(line["key"])] += 1
        per_origin: dict[tuple[str, int], int] = {}
        for line in filed:
            per_origin[line["origin"]] = per_origin.get(line["origin"], 0) + 1
        recent = [(line["repo"], line["block"]["title"]) for line in filed if line["at"] >= self.now - timedelta(days=GHOST_DUPLICATE_DAYS)]
        # A proposal waiting in the tracker's intake is an open ticket too
        # (Plane's pending intake items, which the tick fetched).
        intake = [title for project in ((self.docs.get(where[0]) or {}).get("projects") or [] if where else [])
                  if isinstance(project, dict) for title in project.get("intake") or [] if isinstance(title, str)]
        settings = getattr(self.cfg, where[0]) if where else None
        # Only to a broker that takes it (its answer says `assignment`).
        # A proposal is filed as the ghost that made it, into the intake with
        # `proposals: intake`: only to a Plane broker that takes it (its
        # answer says `assignment`).
        as_ghost = bool(where and where[0] == "plane" and (self.docs.get("plane") or {}).get("assignment") is True)
        to_intake = bool(as_ghost and settings is not None and settings.proposals == "intake")
        left = GHOST_PER_TICK
        for entry in entries:
            keys = [ghosttickets.key(entry["run"], entry["source"], n) for n in range(1, len(entry["items"]) + 1)]
            if all(made in known for made in keys):
                continue
            if not self.ghost_request_ok(entry):
                self.ghost_notes.append(f"{entry['repo']}#{entry['issue']}: a request for tickets names run {entry['run']}, which is not a run for that work; ignored")
                continue
            origin = (entry["repo"], entry["issue"])
            depth = self.ghost_depth(origin)
            who = self.ghost_who(entry)
            kin = ("schedule" if entry["source"] == "schedule" else "split" if entry["source"] == sizecheck.SOURCE
                   else "event" if entry["source"] == "event" else "ghost")
            per_origin_cap, per_day_cap = caps[kin]
            # The parts of one split are never duplicates of the ticket they
            # were cut from, or of each other.
            family_titles = {item["title"] for item in entry["items"] if item} if kin == "split" else set()
            for made, item in zip(keys, entry["items"]):
                if made in known or item is None:
                    continue
                # Its optional fields held to what the tracker really has
                # (agentlib/ticketshape.py): an unknown value is dropped and
                # said, never invented. Without a tracker the ticket is a
                # GitHub issue, held to its repository's labels and milestones.
                shaped = trackercatalog.of_document(self.docs.get(where[0]), where[1]) if where else None
                catalog = trackercatalog.flat(shaped, self.roster()) if where else self.github_catalog(item["repo"])
                item, dropped = ticketshape.apply_catalog(item, catalog)
                self.ghost_notes += [f"{made}: {note}" for note in dropped]
                # The ticket standard (docs/ticket-style.md), said: what a
                # person reading it will miss.
                below = ticketstyle.check(item)
                if below:
                    self.ghost_notes.append(f"{made}: below the ticket standard ({len(below)}): " + "; ".join(below[:4]))
                target = item["repo"]
                if target in self.unlisted:
                    self.ghost_notes.append(f"{made}: waits; the issues of {target} could not be listed")
                    continue
                if left <= 0:
                    self.ghost_notes.append(f"{made}: waits for the next tick (at most {GHOST_PER_TICK} a tick)")
                    continue
                repo = included.get(target)
                duplicate = next((number for number, issue in sorted(self.open_issues.get(target, {}).items())
                                  if ghosttickets.titles_agree(issue.get("title") or "", item["title"])
                                  and not (kin == "split" and (number == origin[1] or (issue.get("title") or "") in family_titles))), 0)
                kind = where[0] if where else "github"
                public = repo is not None and policies.repo_public(repo)
                safe = self.public_safe(item) if public else item
                if repo is None:
                    outcome, rule = "never", "repo-not-in-scope"
                elif kind == "github" and public and not (policy is not None and policy.public_starts):
                    outcome, rule = "never", "repo-public"
                elif (duplicate or any(name == target and title not in family_titles and ghosttickets.titles_agree(title, item["title"]) for name, title in recent)
                      or (kind != "github" and any(ghosttickets.titles_agree(title, item["title"]) for title in intake))):
                    outcome, rule = "never", "duplicate"
                elif below and self.cfg.ticket_style_enforce:
                    # Below the ticket standard after the rewrite pass
                    # (docs/ticket-style.md): refused, the reason said; the
                    # Reviews ledger keeps the ticket as it was proposed.
                    outcome, rule = "never", "style"
                elif per_origin.get(origin, 0) >= per_origin_cap:
                    outcome, rule = "never", f"{kin}.per_origin"
                elif filed_today[kin] >= per_day_cap:
                    outcome, rule = "never", f"{kin}.per_day"
                else:
                    outcome, rule = self.ghost_start_decision(safe, made, origin, depth, repo, policy, autostart, started_today[kin], open_started,
                                                              scheduled=kin == "schedule", family=kin)
                    if outcome == "start":
                        item = safe
                    if kind == "github" and public and outcome != "start":
                        # Without a tracker, a proposal would be an issue
                        # anyone can read: only a start goes there.
                        outcome, rule = "never", f"repo-public ({rule})"
                left -= 1
                known.add(made)
                # Who decides it (agentlib/triage.py): code, from policy.yml
                # and the ticket's own fields, only for a proposal.
                lane, lane_why = ("", "")
                # In a tracker, only through a broker that says it files by
                # lane (`triage` in its items document): an older one would
                # take a lane label as an ordinary one and drop it, and the
                # item, made once by its key, would never get it.
                laned = not where or (self.docs.get(where[0]) or {}).get("triage") is True
                if outcome == "propose" and policy is not None and policy.triage is not None and not laned:
                    self.ghost_notes.append(f"{made}: filed as before: the broker does not file by lane yet")
                if outcome == "propose" and policy is not None and policy.triage is not None and laned:
                    lane, lane_why = self.triage_lane(safe, made, origin, depth, repo, policy, rule, kin == "schedule", family=kin)
                    if lane == triage.LEAD and where is None:
                        # The lead decides in the tracker (a comment, a label,
                        # a state): without one, it is the owner's, as before.
                        lane, lane_why = triage.OWNER, "the lead decides only proposals in the company's tracker"
                    if lane == triage.OWNER:
                        item = {**item, **triage.decision_fields(item, lane_why)}
                fields = {"key": made, "item": item, "outcome": outcome, "rule": rule, "origin": {"repo": origin[0], "issue": origin[1], "pr": entry["pr"],
                          "run": entry["run"]}, "depth": depth, "who": who, "where": kind if outcome != "never" else "", "max_changed_lines": item["size"],
                          "public": public, "lane": lane, "lane_why": lane_why}
                if outcome == "never":
                    self.act("file_ghost_ticket", f"a ghost proposed it; not filed ({rule}{f', #{duplicate}' if duplicate else ''})", repo=target, issue=0, **fields)
                    continue
                filed_today[kin] += 1
                per_origin[origin] = per_origin.get(origin, 0) + 1
                recent.append((target, item["title"]))
                if outcome == "start":
                    # A start is a GitHub issue, whatever tracker the
                    # business has: that is where the work happens.
                    started_today[kin] += 1
                    open_started.append((target, -1))
                    kind = "github"
                    fields["where"] = "github"
                    fields["max_changed_lines"] = policy.max_changed_lines
                elif kin == "split":
                    # A split's every part is an issue from the moment it is cut (two parts waited on
                    # earlier parts filed to the tracker, "which has no issue yet"), so a later part's wait names an
                    # issue, and a held part can start there later.
                    kind = "github"
                    fields["where"] = "github"
                if kind == "github":
                    # A tick that died after filing the issue and before
                    # writing it down left an issue of the bot's with this
                    # key's line: it is taken up, not filed twice.
                    existing = next((number for number, issue in sorted(self.open_issues.get(target, {}).items())
                                     if _login(issue) == self.cfg.bot_login and ghosttickets.has_key(issue, made)), 0)
                    self.act("file_ghost_ticket", f"a ghost proposed it ({rule}); filed for a person" + (f"; {lane}: {lane_why}" if lane else ""),
                             repo=target, issue=existing, **fields)
                else:
                    project = where[1]
                    link = {"title": f"{origin[0]}#{entry['pr'] or origin[1]}",
                            "url": f"https://github.com/{self.org}/{origin[0]}/{'pull' if entry['pr'] else 'issues'}/{entry['pr'] or origin[1]}"}
                    if kin == "event":
                        # An alert's ticket links to the incident, not to a piece of work.
                        link = {"title": "The alert", "url": item["evidence"][0]} if str(item["evidence"][0]).startswith("https://") else None
                    # The fields the tracker has (the catalog held them), sent
                    # only to a broker that described its tracker. With
                    # `proposals: intake`, a proposal waits in the project's
                    # intake for a member. Either way it is filed as the
                    # ghost that proposed it (its own account, when the
                    # broker has its token).
                    extra = trackeritems.fields_of(item) if shaped is not None else {}
                    # Its document (docs/ticket-style.md), to a broker that
                    # renders one: the person-facing sections first, the
                    # worker's details, the key last, in the tracker's markup.
                    # With triage, a first section saying whose it is.
                    renders = (self.docs.get(where[0]) or {}).get("renders") or []
                    section = triage.lane_section(lane, lane_why) if lane else None
                    doc = trackeritems.doc_of(ghosttickets.document(item, made, who, fields["origin"], first=section)) if "doc" in renders else None
                    labels = item["labels"][:6] if shaped is not None else []
                    assignee, into_intake = "", to_intake
                    if lane:
                        labels = [label for label in labels if label not in triage.LANE_OF_LABEL] + [triage.label(lane)]
                        # Only the owner's waits in the intake, for him to
                        # accept or decline. Queued, the coordinator's and the
                        # lead's are ordinary items: the lead decides by a
                        # comment, its label and the item's state, which the
                        # system's member account may change (accepting an
                        # intake item takes a project admin in Plane).
                        into_intake = to_intake and lane == triage.OWNER
                        person = {triage.OWNER: policy.owner, triage.COORDINATOR: self.cfg.coordinator()}.get(lane, "")
                        assignee = trackeritems.assignee_for(self.cfg, person, kind) if person else ""
                        if lane == triage.COORDINATOR and not assignee:
                            self.ghost_notes.append(f"{made}: for the coordinator, unassigned: business.yml names no coordinator in {kind}")
                    tracked = trackeritems.item(made, project, ghosttickets.ticket_title(item),
                                                ghosttickets.tracker_text(item, made, who, fields["origin"], depth, first=section),
                                                labels, assignee, link, extra,
                                                intake=into_intake, ghost=(who.get("ghost") or "") if as_ghost else "", doc=doc)
                    if tracked is None:
                        self.ghost_notes.append(f"{made}: not of a shape the tracker takes; left out")
                        continue
                    self.act("file_ghost_ticket", f"a ghost proposed it ({rule}); for the tracker ({kind} {project})"
                             + (f"; {lane}: {lane_why}" if lane else ""), repo=target, issue=0, tracked=tracked, **fields)
        self.redecide_held(entries, included, policy, autostart, started_today, open_started, left)

    def announce_held_starts(self):
        """A held proposal that started later (rule `switch-on.*` or
        `queued.*`) was first filed as a tracker item, which the owner reads:
        that item gets one comment "Started by the system: <issue>" and
        moves to its project's started state. A queued one that went stale
        instead is cancelled with the reason. Sent every tick for two days
        by the item's creation key (the broker finds the item by it); the
        broker and Plane keep each comment once."""
        if "plane" not in self.ticket_updates:
            return
        tracked = {line["key"]: line for line in self.tracker_lines if line["kind"] == "plane"}
        for line in self.ghost_lines:
            if (line["outcome"] == "never" and line["rule"] == "stale" and self.lane_of(line) == triage.QUEUED and line["key"] in tracked
                    and self.now - line["at"] <= timedelta(hours=48) and self.lead_line_ok(line)):
                # A queued item (docs/lead.md, "Triage") that will never
                # start: it is an ordinary item nobody was asked about, so it
                # is closed with the reason rather than left queued.
                self.ticket_updates["plane"].append(trackers.update(
                    f"key:{line['key']}", tracked[line["key"]]["item"]["project"], "stale/queued",
                    "Not started: the files it would change have changed since it was proposed, so it may be done already.", [], "group:cancelled"))
                continue
            if line["outcome"] != "start" or not line["issue"] or not line["rule"].startswith(("switch-on.", "queued.")):
                continue
            if self.now - line["at"] > timedelta(hours=48) or line["key"] not in tracked or not self.lead_line_ok(line):
                continue
            url = f"https://github.com/{self.org}/{line['repo']}/issues/{line['issue']}"
            self.ticket_updates["plane"].append(trackers.update(
                f"key:{line['key']}", tracked[line["key"]]["item"]["project"], f"started/{line['repo']}/{line['issue']}",
                f"Started by the system: {url}", [{"title": f"{line['repo']}#{line['issue']}", "url": url}], "group:started"))

    def redecide_held(self, entries: list, included: dict, policy, autostart: bool, started_today: dict, open_started: list, left: int):
        """Proposals held back only by the switch or a rate cap (docs/tickets.md,
        "Held proposals"): a Ghost tickets line `propose` whose rule is in
        `ghosttickets.HELD_RULES` (`autostart-off`, a `starts_per_day`,
        `open_at_once`, `per_repo_at_once`) was a start but for the switch or
        the day's window. While the switch is on, each is decided again every
        tick, oldest first, by every rule and cap as if it were new, at most
        GHOST_PER_TICK a tick with the new ones. Before that, a stale check:
        a declared path that changed on the default branch since the proposal
        makes it `never, rule=stale`. A start files its GitHub issue and
        writes a `start` line (rule `switch-on.<rule>` or `queued.<rule>`)
        that takes the place of the held one; held by a cap again, it waits;
        any other outcome leaves it a proposal, said in the notes. A proposal
        for any other reason is never decided again."""
        if not autostart or policy is None:
            return
        by_key = {ghosttickets.key(entry["run"], entry["source"], n): (entry, item)
                  for entry in entries for n, item in enumerate(entry["items"], 1) if item is not None}
        held = [line for line in self.ghost_lines if line["outcome"] == "propose" and line["rule"] in ghosttickets.HELD_RULES
                and line["at"] >= self.now - timedelta(days=GHOST_REQUEST_DAYS) and self.lead_line_ok(line)]
        for line in held:
            made = line["key"]
            if left <= 0:
                self.ghost_notes.append(f"{made}: held; waits for the next tick (at most {GHOST_PER_TICK} a tick)")
                break
            found = by_key.get(made)
            if found is None:
                self.ghost_notes.append(f"{made}: held, but its request line is older than {GHOST_REQUEST_DAYS} days or gone; stays a proposal")
                continue
            entry, item = found
            if not self.ghost_request_ok(entry):
                continue
            target = item["repo"]
            repo = included.get(target)
            if repo is None or target in self.unlisted:
                continue
            twin = next((number for number, issue in sorted(self.open_issues.get(target, {}).items())
                         if ghosttickets.titles_agree(issue.get("title") or "", item["title"]) and not ghosttickets.has_key(issue, made)), 0)
            if twin:
                self.ghost_notes.append(f"{made}: held; an open issue (#{twin}) has its title, so it stays a proposal")
                continue
            kin = "schedule" if entry["source"] == "schedule" else "split" if entry["source"] == sizecheck.SOURCE else "ghost"
            public = policies.repo_public(repo)
            safe = self.public_safe(item) if public else item
            origin = (entry["repo"], entry["issue"])
            depth = self.ghost_depth(origin)
            # Stale: a declared path changed on the default branch after the
            # proposal was written, so its gap may be closed already. A path
            # that does not exist yet still counts (a docs item may add a file).
            try:
                changed = [path for path in item["paths"] if self.gh.path_changed_since(self.org, target, path, markers.iso(line["at"]))]
            except GitHubError as error:
                self.ghost_notes.append(f"{made}: held; could not tell whether its paths changed ({error.status}); waits")
                continue
            if changed:
                self.ghost_notes.append(f"{made}: held, but {', '.join(changed)} changed since it was proposed; not started (stale)")
                self.act("file_ghost_ticket", f"held; stale: {', '.join(changed)} changed since it was proposed", repo=target, issue=0,
                         key=made, item=safe, outcome="never", rule="stale",
                         origin={"repo": origin[0], "issue": origin[1], "pr": entry["pr"], "run": entry["run"]}, depth=depth,
                         who=self.ghost_who(entry), where="", max_changed_lines=item["size"], public=public, lane=self.lane_of(line))
                continue
            outcome, rule = self.ghost_start_decision(safe, made, origin, depth, repo, policy, autostart, started_today[kin], open_started,
                                                      scheduled=kin == "schedule", family=kin)
            if outcome != "start":
                # Held by a cap again: it waits for the next window. Anything
                # else is a real reason now: it stays a proposal, said.
                self.ghost_notes.append(f"{made}: held ({line['rule']}); decided again, " + (
                    f"it waits for the window ({rule})" if rule in ghosttickets.HELD_RULES else f"it stays a proposal ({rule})"))
                continue
            left -= 1
            started_today[kin] += 1
            open_started.append((target, -1))
            prefix = "switch-on." if line["rule"] == "autostart-off" else "queued."
            fields = {"key": made, "item": safe, "outcome": "start", "rule": f"{prefix}{rule}"[:60],
                      "origin": {"repo": origin[0], "issue": origin[1], "pr": entry["pr"], "run": entry["run"]}, "depth": depth,
                      "who": self.ghost_who(entry), "where": "github", "max_changed_lines": policy.max_changed_lines, "public": public}
            existing = next((number for number, issue in sorted(self.open_issues.get(target, {}).items())
                             if _login(issue) == self.cfg.bot_login and ghosttickets.has_key(issue, made)), 0)
            self.act("file_ghost_ticket", (f"proposed while self-starts were off (autostart-off); the switch is on, so it starts now ({rule})"
                                           if prefix == "switch-on." else f"held by a cap ({line['rule']}); the window is free, so it starts now ({rule})"),
                     repo=target, issue=existing, **fields)

    # ---------------------------------------------------- ghost messages

    def message_target(self, about: str) -> tuple | None:
        """The work a message is about: (repo, issue, tracker kind, item,
        project) for a tracker ref the tick filed an issue for (its ledger
        line, the newest that counts), or a `<repo>#<n>` of a repository
        agents work on (with its tracker item when it has one); else None."""
        lines = [(kind, line) for kind in self.ticket_lines for line in self.ticket_lines[kind] if self.lead_line_ok(line)]
        if "#" in about:
            repo, number = about.split("#", 1)
            if repo not in {r["name"] for r in self.included}:
                return None
            found = [(kind, line) for kind, line in lines if line["repo"] == repo and line["issue"] == int(number)]
        else:
            found = [(kind, line) for kind, line in lines if line["ref"] == about]
            if not found:
                return None
            repo, number = found[-1][1]["repo"], found[-1][1]["issue"]
        kind, line = found[-1] if found else ("", {})
        return repo, int(number), kind, line.get("item", ""), line.get("project", "")

    def ghost_matches(self, ghost: dict | None, to: str) -> bool:
        """Is `to` (a callsign, a roster id or a role) this ghost?"""
        if not ghost or self.ghosts is None or not self.ghosts.known(ghost.get("id")):
            return False
        entry = self.ghosts.ghosts[ghost["id"]]
        wanted = to.strip().casefold()
        return wanted in (entry["callsign"].casefold(), ghost["id"].casefold(), str(entry.get("role") or "").casefold())

    def handle_ghost_messages(self):
        """Messages between ghosts (docs/sessions.md, "Ghost-to-ghost
        messages"; agentlib/ghostmessages.py). Each item of a request line
        in the Reviews ledger whose run checks out (work.yml for exactly that
        repository and issue) and whose key the Messages ledger does not
        have yet is decided once, by the tick's own data only:

          * who sent it: the ghost on that work's session (its start line);
          * what it is about: a ticket the tick filed (its tracker ref) or
            an issue of a repository agents work on;
          * who it is for: the ghost on that ticket's session, which `to`
            must name (its callsign, roster id or role); never the sender;
          * the caps: MAX_PER_RUN a run (its file), MAX_PER_TICKET about one
            ticket in 24 hours; the session store's own caps and reply
            limit apply when it is sent.

        `send`: a comment on the ticket's tracker item from the sender's own
        account, mentioning the receiver's, and a note into the receiver's
        mailbox (`message_notes`), each sent again for RESEND_HOURS (each
        key once: the tracker and the store keep each key once). `never`:
        written down, nothing sent. A message never starts work."""
        if self.ghosts is None:
            return
        known = {line["key"] for line in self.message_lines}
        entries = [entry for entry in ghostmessages.request_entries(self.review_comments, ACTIONS_BOT)
                   if entry["at"] >= self.now - timedelta(days=GHOST_REQUEST_DAYS)]
        day_ago = self.now - timedelta(hours=24)
        per_ticket: dict[str, int] = {}
        for line in self.message_lines:
            if line["outcome"] == "send" and line["at"] >= day_ago:
                per_ticket[line["block"]["target"]] = per_ticket.get(line["block"]["target"], 0) + 1
        decided = []
        for entry in entries:
            keys = [ghostmessages.key(entry["run"], n) for n in range(1, len(entry["items"]) + 1)]
            if all(made in known for made in keys):
                continue
            if not self.run_ok(entry["run"], ("work.yml",), lambda p, e=entry: p["kind"] == "work" and p["repo"] == e["repo"] and p["issue"] == e["issue"],
                               at=entry["at"]):
                self.message_skips.append(f"{entry['repo']}#{entry['issue']}: a messages line names run {entry['run']}, which is not a run for that work; ignored")
                continue
            sender = self.session_ghost(entry["repo"], entry["issue"])
            sender_anchor = self.session_anchor(entry["repo"], entry["issue"]) or ""
            for made, item in zip(keys, entry["items"]):
                if made in known:
                    continue
                known.add(made)
                target = self.message_target(item["about"])
                receiver = self.session_ghost(target[0], target[1]) if target else None
                block = {"from": (sender or {}).get("id", ""), "to": (receiver or {}).get("id", ""), "about": item["about"], "kind": item["kind"],
                         "target": f"{target[0]}#{target[1]}" if target else "", "text": item["text"], "from_anchor": sender_anchor,
                         "to_session": "", "item": target[3] if target else "", "project": target[4] if target else ""}
                if not sender or not sender_anchor:
                    outcome, rule = "never", "no-sender"
                elif target is None:
                    outcome, rule = "never", "unknown-ticket"
                elif receiver is None:
                    outcome, rule = "never", "no-session"
                elif not self.ghost_matches(receiver, item["to"]):
                    outcome, rule = "never", "not-on-ticket"
                elif receiver["id"] == sender["id"]:
                    outcome, rule = "never", "to-self"
                elif per_ticket.get(block["target"], 0) >= ghostmessages.MAX_PER_TICKET:
                    outcome, rule = "never", "per-ticket"
                else:
                    outcome, rule = "send", "ok"
                    per_ticket[block["target"]] = per_ticket.get(block["target"], 0) + 1
                    anchor = self.session_anchor(target[0], target[1])
                    block["to_session"] = ghosts_mod.session_ref(self.tenant, anchor) if anchor else ""
                    if not block["to_session"]:
                        outcome, rule = "never", "no-session"
                self.act("send_ghost_message", f"a ghost wrote to another about {item['about']} ({rule})", repo=self.control, issue=0, key=made,
                         outcome=outcome, rule=rule, block=block)
                decided.append({"key": made, "outcome": outcome, "block": block, "at": self.now})
        # What is sent this tick: the new ones and the recent ones again.
        cutoff = self.now - timedelta(hours=ghostmessages.RESEND_HOURS)
        for line in [l for l in self.message_lines if l["at"] >= cutoff and self.lead_line_ok(l)] + decided:
            if line["outcome"] != "send":
                continue
            self.send_message(line["key"], line["block"])

    def send_message(self, made: str, block: dict) -> None:
        """A decided message, out: the note for the receiver's mailbox and,
        when the ticket has a tracker item, the comment on it."""
        callsign = self.ghosts.callsign(block["from"]) if self.ghosts is not None else block["from"]
        receiver = self.ghosts.callsign(block["to"]) if self.ghosts is not None else block["to"]
        if block["from_anchor"] and block["to_session"]:
            _msg, run, number = made.split("/")
            self.message_notes_out.append({"run": run, "key": f"msg.{number}", "anchor": block["from_anchor"], "to": block["to_session"],
                                           "text": ghostmessages.note_text(callsign, block["kind"], block["about"], block["text"])})
        if block["item"] and block["project"]:
            kind = next((k for k in self.ticket_lines if any(l["item"] == block["item"] for l in self.ticket_lines[k])), "")
            if not kind:
                return
            doc = self.docs.get(kind) or {}
            new = doc.get("assignment") is True
            mention = self.tracker_account(trackers.by_kind(kind), {"id": block["to"]}) if kind == "plane" and new else ""
            shared = self.tracker_account(trackers.by_kind(kind), None) if kind == "plane" and new else ""
            update = trackers.update(block["item"], block["project"], made, ghostmessages.tracker_text(callsign, receiver, block["kind"], block["text"]),
                                     ghost=block["from"] if kind == "plane" and new else "")
            if mention and mention != shared:
                update["mention"] = mention
            self.ticket_updates[kind].append(update)

    # ---------------------------------------------------- ticket sources

    def _refusal(self, source, item: dict, rule: str, text: str):
        """A ready item no ghost takes: said on the item once per version of
        it (the key holds its fingerprint), and nothing is filed."""
        self.ticket_updates[source.kind].append(trackers.update(item, item["project_id"], f"refused/{rule}/{item['fingerprint']}", text))
        self.ticket_notes[source.kind].append({"ref": item["ref"], "why": f"refused ({rule})"})
        self.take_count(f"refused: {rule}")

    def take_count(self, why: str) -> None:
        """One ready tracker item's outcome this tick, for the tick's line on
        them (`take_line`): filed, has an issue already, waits, refused."""
        self.take_counts[why] = self.take_counts.get(why, 0) + 1

    def repo_words(self) -> dict:
        """{repository: words} from projects.yml `words` (groom.guess_repo), once a tick."""
        if self._repo_words is None:
            try:
                registry = projects_mod.load()
            except (projects_mod.ProjectsError, OSError):
                registry = None
            self._repo_words = {p.name: p.words for p in (registry.projects if registry is not None else ()) if getattr(p, "words", ())}
        return self._repo_words

    def tracker_account(self, source, ghost: dict | None) -> str:
        """Who a ticket source's item is assigned to while a ghost works on
        it (docs/plane.md, "Ghosts in Plane"): in Plane the member id of that
        ghost's own account (business.yml `tickets.plane.ghosts`, as the
        broker resolved it this tick), else the shared `ghosts` account's,
        else '' (no change); in Linear always `app` (the broker's app as the
        issue's delegate, its one identity there)."""
        doc = self.docs.get(source.kind) or {}
        if doc.get("assignment") is not True:
            return ""  # a broker from before assignment takes no `assignee`
        if source.kind == "linear":
            return "app" if doc.get("delegation") is True else ""
        accounts = doc.get("accounts")
        if not isinstance(accounts, dict):
            return ""
        for key in ((ghost or {}).get("id"), trackers.SHARED):
            member = accounts.get(key) if key else None
            if isinstance(member, str) and re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", member):
                return member
        return ""

    def ghost_name(self, ghost: dict | None) -> str:
        """A ghost's callsign for the words on a tracker item, or ''."""
        return self.ghosts.callsign(ghost["id"]) if ghost and self.ghosts is not None else ""

    def handed_over(self, source, settings, item: dict):
        """How a ready item was handed to the ghosts, and whether it counts
        (docs/plane.md, "Ghosts in Plane"):

          * the ready label, put on by a workspace member or admin; then a
            person's assignment to a named ghost names the ghost too;
          * an assignment to a ghost's account (`tickets.plane.ghosts`; in
            Linear, a delegation to the broker's app), made by a member or
            admin: to the shared `ghosts` the wheel picks the ghost, to a
            named ghost that ghost runs it. Never VECTOR or a ghost whose
            role writes no code (ghosts.yml `work_roles`).

        A guest's label or assignment is refused with a comment; a bot's
        (a ghost's account, the shared one, the engine's own reassignment)
        or an integration's never counts and is not said on the item.
        ("take", who, ghost or None, how) | ("wait", why) |
        ("refuse", rule, text, who) | ("skip", why)."""
        labelled = any(label.casefold() == settings.ready_label.casefold() for label in item["labels"])
        assigned = item.get("assigned_by")
        if labelled:
            who, how = item["ready_by"], "label"
            if who is None:
                return "wait", f"who made it ready cannot be told yet ({source.lag}); next tick"
            if who["bot"]:
                return "skip", f"the label `{settings.ready_label}` was put on by a bot account, which never hands work to a ghost"
            if who["role"] < trackers.MEMBER_ROLE:
                name = prompts.one_line(who["name"] or "someone", 60)
                return "refuse", "ready-by-guest", (f"No ghost takes this: the label `{settings.ready_label}` was put on by {name}, who is not a "
                                                    "member of the workspace (guests cannot hand work to ghosts). A member can take the label off and put it "
                                                    "back on."), who
            # A person's assignment names the ghost; any other is not theirs.
            named = assigned["ghost"] if assigned and not assigned["bot"] and assigned["role"] >= trackers.MEMBER_ROLE else None
        else:
            who, how = assigned, "assignment"
            if who is None:
                return "wait", f"who assigned it to a ghost cannot be told yet ({source.lag}); next tick"
            if who["bot"]:
                return "skip", "it was assigned to a ghost by a bot account or an integration, which never hands work to a ghost"
            if who["role"] < trackers.MEMBER_ROLE:
                name = prompts.one_line(who["name"] or "someone", 60)
                return "refuse", "assigned-by-guest", (f"No ghost takes this: it was assigned to a ghost by {name}, who is not a member of the "
                                                       "workspace (guests cannot hand work to ghosts). A member can assign it again."), who
            named = who["ghost"]
        ghost = None
        if named and named != trackers.SHARED and self.ghosts is not None:
            if not self.ghosts.works(named):
                role = str((self.ghosts.ghosts.get(named) or {}).get("role") or "unknown")
                return "skip", (f"it is assigned to {self.ghosts.callsign(named) or named} ({role}), who never starts a work run "
                                "(VECTOR runs the shift; ghosts.yml `work_roles` names the roles that write code)")
            ghost = self.ghosts.named(named)
        return "take", who, ghost, how

    def handle_tickets(self, source):
        """A ticket source's items (docs/tickets.md; Plane's work items,
        docs/plane.md, and Linear's issues, docs/linear.md). Two halves:

          * Follow: every item an issue was filed for (the source's ledger)
            within PLANE_FOLLOW gets one update for where its issue stands
            now: picked up (working), a pull request (with what it
            delivered), merged, closed without a merge, or stopped and
            needing a person. Each has a key; the tracker keeps each key once,
            and the broker skips the ones it already delivered, so sending
            the same one every tick costs nothing.
          * Take: every ready item the tick fetched (`self.docs`) that has
            no open issue is filed (`file_<kind>_ticket`), or refused with a
            comment saying why: who made it ready is a guest, or cannot be
            told yet (waits, no comment); no repository, an ambiguous one,
            one agents do not work on, a public one (an item's text is the
            company's private words, the rule M1 of docs/lead.md); a
            description too long or not plain; an earlier issue for it that
            differs; or the limits (`open_at_once`: said, and it waits;
            `per_tick`: it waits).

        Nothing happens without `tickets.<kind>` in business.yml."""
        plane = source.settings(self.cfg)
        if plane is None:
            if source.kind == "plane":
                self.groom_off("business.yml has no `tickets.plane`")
            return
        name_ = source.name
        updates, notes = self.ticket_updates[source.kind], self.ticket_notes[source.kind]
        ready, plane_label = self.cfg.label("ready"), self.cfg.label(source.kind)
        server = (runtime.env("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")

        def issue_url(repo: str, number: int, kind: str = "issues") -> str:
            return f"{server}/{self.org}/{repo}/{kind}/{int(number)}"

        latest: dict[str, dict] = {}
        for line in self.ticket_lines[source.kind]:
            latest[line["item"]] = line
        # Who an item goes back to, and which ghost writes, when the broker
        # takes an `assignee` and `as` (its answer this tick says
        # `assignment`).
        assigns = (self.docs.get(source.kind) or {}).get("assignment") is True

        def back(line: dict) -> str:
            return line.get("by") or "" if assigns else ""

        def writer(line: dict) -> str:
            """The ghost an item's update is written as: the one on its
            ledger line, else the session's (its first start line). From
            the tick's own ledgers, never from what a run wrote."""
            if not assigns or source.kind != "plane":
                return ""
            ghost = line.get("ghost") or (self.session_ghost(line["repo"], line["issue"]) if self.ghosts is not None else None)
            return (ghost or {}).get("id") or ""
        # `open_at_once` counts only what a ghost could start now and has
        # not: the mirrors that wait as ready issues (`unstarted_mirrors`),
        # and each item filed this tick.
        open_mirrors = self.unstarted_mirrors(latest)

        # -- follow
        closed_pulls: dict[str, list] = {}
        explained = 0
        self.ticket_refs[source.kind] = {line["item"]: line["ref"] for line in latest.values() if line.get("ref") and self.lead_line_ok(line)}
        for line in latest.values():
            repo, number = line["repo"], line["issue"]
            if self.now - line["at"] > PLANE_FOLLOW or repo in self.unlisted or repo not in self.open_issues or not self.lead_line_ok(line):
                continue
            starts_of = [e for e in self.run_lines if e["repo"] == repo and e["issue"] == number and e["kind"] == "start" and e.get("ghost")]
            if starts_of:
                self.ticket_ghosts[source.kind][line["item"]] = (starts_of[-1]["ghost"] or {}).get("id")
            identifier = line["ref"].rsplit("-", 1)[0]
            project = plane.project(identifier)
            states = project.states if project else dict(config_events())
            where = f"{self.cfg.org}/{repo}#{number}"
            item = self.open_issues[repo].get(number)
            if item is not None:
                labels = _labels(item)
                pull = self.plane_pulls.get((repo, number))
                if labels & {self.cfg.label("stuck"), self.cfg.label("blocked")} or (pull and pull["stuck"]):
                    why = ""
                    if explained < PLANE_EXPLAINED:
                        explained += 1
                        try:
                            from . import feed as feed_mod  # the feed imports this module
                            # The system says why on what it labelled: the
                            # pull request when that is stuck, else the issue.
                            on = pull["pr"] if pull and pull["stuck"] else number
                            why = feed_mod.explain(self.gh.comments(self.org, repo, on), self.cfg.bot_login)[0]
                        except GitHubError:
                            why = ""
                    episode = len([e for e in self.run_lines if e["repo"] == repo and e["issue"] == number and e["kind"] == "start"])
                    text = (f"The ghost stopped on {where}, and it needs a person" + (f": {prompts.one_line(why, 600)}" if why else ".")
                            + f"\n\nRead the GitHub issue and decide; to hand it back to a ghost, remove `{self.cfg.label('stuck')}` (or `{self.cfg.label('blocked')}`) "
                              f"from it there: that one step starts a fresh count.")
                    if back(line):
                        text += "\n\nIt is assigned back to the person who handed it to the ghosts."
                    updates.append(trackers.update(line["item"], line["project"], f"needs/{repo}/{number}/{episode}", text,
                                                                  [{"title": f"GitHub: {repo}#{number}", "url": issue_url(repo, number)}], states["needs"],
                                                                  back(line), writer(line)))
                elif pull:
                    text = (f"The ghost opened a pull request for {where}: {repo}#{pull['pr']}. The checks and a reviewer look at it before anything merges."
                            + (f"\n\nWhat was delivered: {pull['delivered']}" if pull["delivered"] else ""))
                    updates.append(trackers.update(line["item"], line["project"], f"pr/{repo}/{pull['pr']}", text,
                                                                  [{"title": f"Pull request: {repo}#{pull['pr']}", "url": issue_url(repo, pull["pr"], "pull")}],
                                                                  states["review"], ghost=writer(line)))
                else:
                    callsign = self.ghost_name(line.get("ghost"))
                    updates.append(trackers.update(
                        line["item"], line["project"], f"picked/{repo}/{number}",
                        f"{callsign or 'A ghost'} picked this up: it works on it as {where} on GitHub. This item hears about a pull request, a merge, "
                        "or anything only a person can decide.", [{"title": f"GitHub: {repo}#{number}", "url": issue_url(repo, number)}], states["working"],
                        self.tracker_account(source, line.get("ghost")), writer(line)))
                continue
            # Not open any more (or gone): merged, or closed without a merge.
            if repo not in closed_pulls:
                try:
                    closed_pulls[repo] = self.gh.closed_pulls(self.org, repo)
                except GitHubError as error:
                    self.warnings.append(f"{repo}: its closed pull requests could not be read ({error.status}); {name_} hears about {where} later")
                    closed_pulls[repo] = None
            if closed_pulls[repo] is None:
                continue
            merged = next((p for p in closed_pulls[repo] if p.get("merged_at") and _login(p) == self.cfg.bot_login
                           and (p.get("head") or {}).get("ref") == markers.branch_for(number)), None)
            if merged is None:
                # Merged longer ago than the closed list's one page reaches: the Runs ledger's merged line.
                pr_of = next((l["pr"] for l in reversed(self.merged_lines) if l["repo"] == repo and l["issue"] == number), None)
                merged = {"number": pr_of, "merged_at": "", "body": ""} if pr_of else None
            if merged:
                summary = trackers.receipt_summary(merged.get("body") or "")
                pr_link = [{"title": f"Pull request: {repo}#{merged['number']}", "url": issue_url(repo, merged["number"], "pull")}]
                found = self.shipping_stage(repo, number, int(merged["number"]))
                labels_ok = source.kind == "plane" and (self.docs.get(source.kind) or {}).get("shipping") is True
                text = (f"Merged: the ghost's pull request {repo}#{merged['number']} was merged, after every check was green and the reviewer approved. "
                        "It is not done yet: it is shipping until it runs where its repository's release flow puts it and its Done when holds there."
                        + (f"\n\nWhat was delivered: {summary}" if summary else ""))
                updates.append(trackers.update(line["item"], line["project"], f"merged/{repo}/{merged['number']}", text, pr_link,
                                               states.get("shipping", ""), ghost=writer(line),
                                               shipping=(found.step if found is not None and not found.live else "") if labels_ok else ""))
                if found is not None:
                    where_pr = f"{repo}#{merged['number']}"
                    if found.live:
                        updates.append(trackers.update(line["item"], line["project"], f"live/{repo}/{merged['number']}", shipping_mod.words(where_pr, found),
                                                       pr_link, states.get("live", states["done"]), ghost=writer(line), shipping="none" if labels_ok else ""))
                    else:
                        key = f"shipping/{repo}/{merged['number']}/{found.step}" + (f"/{found.check}" if found.check in ("failed", "waiting") else "")
                        updates.append(trackers.update(line["item"], line["project"], key, shipping_mod.words(where_pr, found), pr_link, "",
                                                       ghost=writer(line), shipping=found.step if labels_ok else ""))
            else:
                updates.append(trackers.update(
                    line["item"], line["project"], f"closed/{repo}/{number}",
                    f"{where} was closed on GitHub without a merge; no ghost works on it now" + (", and it is assigned back to the person who handed "
                    "it over" if back(line) else "") + f". To hand this item to a ghost again, take the label `{plane.ready_label}` off and put it "
                    "back on, or assign it to a ghost again.", [{"title": f"GitHub: {repo}#{number}", "url": issue_url(repo, number)}], states["closed"],
                    back(line), writer(line)))

        # -- relabel: a tick that died between the ledger line and the start label
        for line in latest.values():
            item = self.open_issues.get(line["repo"], {}).get(line["issue"])
            if (item is None or ready in _labels(item) or _login(item) != self.cfg.bot_login or self.now - line["at"] > LEAD_RELABEL_WINDOW
                    or not self.lead_line_ok(line)):
                continue
            try:
                relabel = self.relabel_ok(line["repo"], line["issue"], item, line["at"])
            except GitHubError as error:
                self.warnings.append(f"{line['repo']}#{line['issue']}: could not read its events ({error.status}); its start label is not put back this tick")
                continue
            if relabel:
                self.act(source.action, f"{name_} {line['ref']}: its line is in the {name_} ledger, but the start label is not on the issue yet",
                         repo=line["repo"], issue=line["issue"], recorded=True, item={"id": line["item"], "project_id": line["project"], "ref": line["ref"]})

        # -- take
        if self.docs.get(source.kind) is None:
            if source.kind == "plane":
                self.groom_off(f"{name_}'s items were not fetched this tick (the step \"Fetch the ready tracker items\" says why)")
                if self.words_requests:
                    self.groom_report.append(groom_mod.words_line({}, {f"{name_}'s items were not fetched this tick": len(self.words_requests)}))
                if self.parts_requests:
                    self.groom_report.append(splitparts.line({}, {f"{name_}'s items were not fetched this tick": len(self.parts_requests)}))
            return
        items, warnings = source.parse_items(self.docs[source.kind], plane)
        self.warnings += warnings
        included = {repo["name"]: repo for repo in self.included}
        excluded = {entry["repo"]: entry["why"] for entry in self.excluded}
        # The lead's "Done when" lines: decided on their own, before the
        # grooming, which may then promote an item whose line was just added.
        with self.clock.phase("decide_words"):
            self.decide_words(source, plane)
            self.decide_parts(source, plane, included)
            self.close_split_parents(source, plane, latest)
        # The coordinator's lane: what waits on something that holds now goes
        # back to the ghosts before the grooming looks at the backlog.
        self.keep_coordinator_lane(source)
        # The lead's grooming: decision-ready backlog items, best first, after
        # what people handed over (docs/lead.md, "Grooming the backlog").
        with self.clock.phase("groom"):
            promoted = self.groom(source, plane, latest, included, open_mirrors)
        filed = 0
        for item in items + promoted:
            mapped = latest.get(item["id"])
            if mapped is not None and (mapped["repo"] in self.unlisted or mapped["issue"] in self.open_issues.get(mapped["repo"], {})):
                self.take_count("has an open issue already")
                continue  # a ghost has it (followed above)
            handed = ("take", GROOM_LEAD, None, "lead") if item.get("groomed") else self.handed_over(source, plane, item)
            if handed[0] in ("wait", "skip"):
                if mapped is None:
                    notes.append({"ref": item["ref"], "why": handed[1]})
                self.take_count(f"waits: {prompts.one_line(str(handed[1]), 80)}" if handed[0] == "wait"
                                else "made ready by a bot (the lead grooms it instead)" if "bot account" in str(handed[1])
                                else f"not handed over: {prompts.one_line(str(handed[1]), 80)}")
                continue
            if mapped is not None:
                # Its issue is closed. Taken (or refused) again only if it was
                # handed over again after that.
                when = (handed[1] if handed[0] == "take" else handed[3])["at"]
                try:
                    closed_at = self.gh.issue(self.org, mapped["repo"], mapped["issue"]).get("closed_at")
                    again = when and closed_at and markers.parse_time(when) > markers.parse_time(closed_at)
                except (GitHubError, ValueError, TypeError):
                    again = False
                if not again:
                    self.take_count("its issue was closed and it was not handed over again")
                    continue
            if handed[0] == "refuse":
                self._refusal(source, item, handed[1], handed[2])
                continue
            _take, by, ghost, how = handed
            project = plane.project(item["project"])
            name, rule = (item["groomed"]["repo"], "") if item.get("groomed") else trackers.repo_choice(item, project)
            if rule == "repo-missing":
                # The lead settles the repository itself before anyone is asked
                # (the coordinator, 2026-12-02), as grooming does for the backlog.
                guessed, _why = groom_mod.guess_repo(groom_mod.parse_text(item.get("name") or "", item.get("text") or "", self.lab_repos()),
                                                     sorted(n for n in included if n not in self.unlisted), self.groom_has_path, self.repo_words())
                if guessed in included:
                    name, rule = guessed, ""
                    self.take_count("repository settled by the lead")
                    updates.append(trackers.update(item, item["project_id"], f"repo/{name}",
                                                   f"The lead set this item's repository to `{name}`, the one its own words name.", (), "", repo=name))
            if rule == "repo-missing":
                self._refusal(source, item, rule, f"No ghost takes this yet: it does not say which repository. Add a label `repo:<name>` (one), or set "
                                    f"`default_repo` for {item['project']} in business.yml.")
                continue
            if rule:
                self._refusal(source, item, rule, "No ghost takes this: its `repo:` labels name more than one repository, or one that cannot be a "
                                    "repository name. Leave exactly one `repo:<name>` label.")
                continue
            repo = included.get(name)
            if repo is None:
                why = excluded.get(name)
                self._refusal(source, item, "repo-excluded" if why else "repo-unknown",
                                    f"No ghost takes this: ghosts do not work on `{name}`" + (f" ({why})." if why else f" (no such repository in {self.org})."))
                continue
            if name in self.unlisted:
                notes.append({"ref": item["ref"], "why": f"waits: the issues of {name} could not be listed"})
                continue
            public_groomed = bool(item.get("groomed") and item["groomed"].get("public"))
            if policies.repo_public(repo) and not public_groomed:
                self._refusal(source, item, "repo-public", f"No ghost takes this: `{name}` is a public repository, and an item's text is the company's "
                                    "own words, which are never filed in a public repository. Point it at a private repository, or open the "
                                    "issue there yourself with only what may be public.")
                continue
            if item["truncated"] or len(item["text"]) > trackers.MAX_TEXT_CHARS:
                self._refusal(source, item, "too-long", f"No ghost takes this: its description is longer than a ghost's ticket may be "
                                    f"({trackers.MAX_TEXT_CHARS} characters of text). Shorten it, or split the item.")
                continue
            url = plane.item_url(item["ref"], self.web[source.kind])
            # Its `agent-may-edit:` lines count only when the tracker's own
            # records say everyone who wrote the description is a member.
            # A promoted item: no member handed it over, so its `agent-may-edit:` lines never count.
            vouch = False if item.get("groomed") else trackers.vouched(item, by)
            body, hidden = (item["groomed"]["body"], "") if public_groomed else source.ticket_body(item, url, vouch)
            if hidden:
                self._refusal(source, item, "not-plain", f"No ghost takes this: its text holds {hidden}, which a reader of the GitHub issue would not "
                                    "see. Write it as plain text.")
                continue
            existing = 0
            for number, issue in sorted(self.open_issues.get(name, {}).items()):
                if _login(issue) != self.cfg.bot_login or plane_label not in _labels(issue) or not source.mirrors(issue, item["id"]):
                    continue
                if (str(issue.get("body") or "").replace("\r\n", "\n") == body if public_groomed else source.same_ticket(issue, item, url, vouch)):
                    existing = number
                    break
                existing = -number
            if existing < 0:
                self._refusal(source, item, "earlier-issue", f"No ghost takes this: {self.org}/{name}#{-existing} was filed for it earlier and no "
                                    "longer matches the item. Close that issue on GitHub, and the next tick files a fresh one.")
                continue
            if open_mirrors >= plane.open_at_once:
                updates.append(trackers.update(
                    item, item["project_id"], f"waiting/{item['fingerprint']}",
                    f"Not picked up yet: {open_mirrors} items from {name_} already wait as ready issues no ghost has started (at most "
                    f"{plane.open_at_once}, tickets.{source.kind}.open_at_once). It is picked up when one of them starts; nothing to do."))
                notes.append({"ref": item["ref"], "why": f"waits: {open_mirrors} items from {name_} already ready and unstarted (open_at_once {plane.open_at_once})"})
                self.take_count(f"waits: open_at_once ({plane.open_at_once})")
                continue
            if filed >= plane.per_tick:
                notes.append({"ref": item["ref"], "why": f"waits: this tick already filed {plane.per_tick} (per_tick)"})
                self.take_count(f"waits: per_tick ({plane.per_tick})")
                continue
            if ghost is None and self.ghosts is not None:
                # The wheel's ghost, put on it now so the item can say who:
                # the work wears it (session_ghost reads it from the line).
                ghost = self.ghosts.fleet_task(self.tenant, f"{source.kind}:{item['id']}", None, skip=self.busy_ghosts())
            if ghost and self._busy_ghosts is not None:
                self._busy_ghosts.add(ghost["id"])
            words = {"label": "was made ready by a workspace member", "lead": "was promoted from the backlog by the lead (decision-ready under policy)"}.get(
                how, "was assigned to a ghost by a workspace member")
            # The founders' call it came from (agentlib/thread.py): only an
            # item the system filed from that call, as its Tracker ledger says.
            call = thread.call_of(item.get("text") or "", item.get("labels"), self.call_keys())
            if (item.get("groomed") or {}).get("origin"):
                words = f"was proposed by {item['groomed']['origin']}, accepted by VECTOR, and promoted from the backlog by the lead"
            self.act(source.action, f"{name_} {item['ref']} {words}; {self.ghost_name(ghost) or 'a ghost'} takes it in {name}", repo=name,
                     **({"origin": item["groomed"]["origin"]} if (item.get("groomed") or {}).get("origin") else {}),
                     issue=existing, recorded=False, item={"id": item["id"], "project_id": item["project_id"], "ref": item["ref"]}, call=call or "",
                     title=item["name"] if public_groomed else trackers.ticket_title(item), body=body, vouched=vouch, by=prompts.one_line(by["name"] or "a member", 60), by_id=by["id"], how=how,
                     ghost=ghost, callsign=self.ghost_name(ghost), assignee=self.tracker_account(source, ghost), public=public_groomed,
                     writer=(ghost or {}).get("id", "") if assigns and source.kind == "plane" else "",
                     state=(project.states if project else dict(config_events()))["working"])
            filed += 1
            self.take_count("filed")
            open_mirrors += 1

    def unstarted_mirrors(self, latest: dict) -> int:
        """How many of a tracker's open mirrors are ready and unstarted, as
        grooming's `open_at_once` counts them: the issue has the start label,
        is not working, stuck or blocked on a question, did not start this
        tick, and nothing holds it but a free place (no wait this tick but
        `queued`, and not held for an account). Parked tickets, ones waiting
        on a review, a merge or checks, and ones on a lane are not counted:
        they took the door's places and never left them (agents, 30 Nov
        2026: 24 decision-ready, 0 promoted, the 12 places held by such
        tickets). A mirror in a repository whose issues were not listed
        counts, as nothing is known of it."""
        held = {(w["repo"], w["number"]) for w in self.waiting if w["kind"] != "queued"} | self.account_held
        started = {(a["repo"], int(a["issue"])) for a in self.actions if a.get("type") == "work" and a.get("issue")}
        not_ready = {self.cfg.label("working"), self.cfg.label("stuck"), self.cfg.label("blocked")}
        count = 0
        for line in latest.values():
            name, number = line["repo"], line["issue"]
            if name in self.unlisted:
                count += 1
                continue
            item = self.open_issues.get(name, {}).get(number)
            if item is None:
                continue
            labels = {label["name"] for label in item.get("labels") or []}
            if (self.cfg.label("ready") in labels and not labels & not_ready and (name, number) not in held and (name, number) not in started):
                count += 1
        return count

    def groom(self, source, plane, latest: dict, included: dict, open_mirrors: int) -> list[dict]:
        """The lead's standing job on the backlog (docs/lead.md, "Grooming
        the backlog"; agentlib/groom.py decides each item, in code). With
        policy.yml `groom` on and a broker that lists the backlog, every
        open item the ready items do not hold is looked at once a tick:

          * one a merged pull request says it finishes (`close_done`) is
            closed, the comment naming that pull request and what it
            delivered;
          * one In Progress that no ghost's issue follows, quiet for
            `stale_days`, is asked about once, then returned to the queue;
          * one that waits for nobody and whose text was read this tick is
            decision-ready or not. Decision-ready ones are returned, best
            first, at most `per_tick` and what `per_day` leaves (with the
            switch on): the take path files and starts each as it does a
            member's (its repository checks, the tracker's `open_at_once`
            and `per_tick`, and the size check at its first start). Beyond
            the caps one gets the `queued` lane (next). One whose only lack
            is its repository gets the `repo:` label its own words name, or
            one comment asking; one that only falls short of the ticket
            standard gets one comment naming what is missing; one that is
            the owner's or the coordinator's goes on their list, once each
            (at most GROOM_ASKS_PER_TICK comments of these a tick).

        A count of every open item by why it was not promoted goes in the
        plan's notes. Items an issue was ever filed for never come back
        this way: a person hands them over again."""
        doc = self.docs.get(source.kind)
        policy = self.ghost_policy.get("policy")
        if source.kind != "plane":
            return []
        if policy is None:
            self.groom_off("policy.yml does not load (see the warning above)")
            return []
        if policy.groom is None:
            self.groom_off("policy.yml has no `groom:` with `enabled: true`")
            return []
        if not isinstance(doc, dict) or doc.get("groom") is not True:
            self.groom_off("the account broker's answer does not say it lists the backlog (`groom`): its image is from before grooming")
            return []
        rules, autostart = policy.groom, self.ghost_policy.get("autostart") is True
        updates, notes = self.ticket_updates[source.kind], self.ticket_notes[source.kind]
        groomed_from = len(updates)
        lead = (self.ghosts.lead if self.ghosts is not None else "") or ""
        server = (runtime.env("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
        rows = []
        for project in doc.get("projects") or []:
            if not isinstance(project, dict) or not isinstance(project.get("backlog"), list) or plane.project(project.get("identifier")) is None:
                continue
            if not isinstance(project.get("id"), str):
                continue
            for raw in project["backlog"]:
                if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or isinstance(raw.get("sequence_id"), bool) \
                        or not isinstance(raw.get("sequence_id"), int) or not isinstance(raw.get("labels"), list) or not isinstance(raw.get("state"), dict):
                    continue
                rows.append({**raw, "project_id": project["id"], "project": project["identifier"], "ref": f"{project['identifier']}-{raw['sequence_id']}",
                             "name": str(raw.get("name") or "")[:trackers.MAX_NAME_CHARS]})
        if not rows:
            asked = any(isinstance(p, dict) and isinstance(p.get("backlog"), list) for p in doc.get("projects") or [])
            self.groom_off("the backlog has no open item" if asked else "the account broker's answer holds no backlog (it was not asked for one, or "
                           "listed none)")
            return []
        ever = set(latest)
        open_refs = {row["ref"] for row in rows}
        states_of = {identifier: (plane.project(identifier).states if plane.project(identifier) else dict(config_events())) for identifier in
                     {row["project"] for row in rows}}
        counts: dict = {}
        # The owner's asks (groom.owner_asked) still waiting to be promoted,
        # and their reasons on their own: the watchdog's `grooming` reads them.
        asked_counts: dict = {}
        asked_open, on_ask = 0, [False]
        # The owner's asks nobody started for `watchdog.owner_ask_hours`: their
        # age in hours by item id, and why each was left (its first reason).
        overdue: dict = {}
        ask_why: dict = {}

        def count(reason: str) -> None:
            counts[reason] = counts.get(reason, 0) + 1
            if on_ask[0]:
                asked_counts[reason] = asked_counts.get(reason, 0) + 1
                ask_why.setdefault(on_ask[1], reason)

        # -- done: a merged pull request says it finishes the item; in
        # review: an open one does
        identifiers = sorted({row["project"] for row in rows})
        pulls = self.groom_pulls(identifiers) if rules.close_done else {}
        open_pulls = self.groom_pulls(identifiers, "open") if rules.close_done else {}
        listed_all = all(isinstance(p.get("backlog"), list) and not p.get("backlog_more") for p in doc.get("projects") or []
                         if isinstance(p, dict) and isinstance(p.get("id"), str))
        by_ref = self.shipped_unlisted(pulls, open_refs, {line.get("ref") for line in latest.values() if line.get("ref")}, listed_all,
                                       states_of, updates, lead, server)
        if by_ref:
            counts["done-unlisted"] = by_ref
        # -- read the candidates' texts
        texts = {}
        for row in rows:
            if isinstance(row.get("description_html"), str):
                texts[row["ref"]] = groom_mod.parse_text(row["name"], row["description_html"], self.lab_repos())
        waits = groom_mod.waited_on(texts)
        workable = sorted(name for name, repo in included.items() if name not in self.unlisted)
        # The words each project is known by (projects.yml `words`): the lead
        # settles an item's repository from them when its text names none.
        try:
            registry = projects_mod.load()
        except (projects_mod.ProjectsError, OSError):
            registry = None
        repo_words = {p.name: p.words for p in (registry.projects if registry is not None else ()) if getattr(p, "words", ())}
        # A sub-item that names no repository takes its parent's `repo:` label
        # (a parent's parts are promotable on their own).
        parent_repo = {}
        for row in rows:
            named = [str(label)[5:] for label in row["labels"] if str(label).lower().startswith("repo:")]
            if len(named) == 1:
                parent_repo[(row["project"], row["sequence_id"])] = named[0]
        lane_whose: dict = {}
        for row in rows:
            texts_plain = (texts.get(row["ref"]) or {}).get("plain") or ""
            row["owner_asked"] = groom_mod.owner_asked(f"{row['name']}\n{texts_plain}")
        asks, ready, lanes_left = 0, [], GROOM_LANES_PER_TICK
        restructured: set = set()
        rewritten: dict = {}            # item id: the commands its Done-when runs that have a script here
        titled: dict = {}                 # an item the lead restructured: the title it is filed under (groom.short_title)
        # For the log: the items that got as far as the ticket checks and were
        # not promoted, with every reason; the public ones held by the day's cap.
        near, public_waits = [], []
        works = (lambda ghost: self.ghosts.works(ghost)) if self.ghosts is not None else (lambda ghost: True)
        # Each item once, and only what was filed: a draft for the coordinator
        # (`propose`) filed nothing and uses none of the day's allowance.
        public_today = len({d["item"] for d in self.groom_drafts if d["mode"] == "start" and self.now - d["at"] < timedelta(days=1)
                            and self.lead_line_ok(d)})
        # The public issues the lead drafted for the coordinator (`propose`):
        # with `public_mode: start` now, each is taken back from the
        # coordinator's lane and goes through the same path as any other.
        proposed = {d["item"] for d in self.groom_drafts if d["mode"] == "propose" and self.lead_line_ok(d)}
        filed_public = {d["item"] for d in self.groom_drafts if d["mode"] == "start" and self.lead_line_ok(d)}
        retaken: set = set()
        # Parents with an open sub-item (the broker's `parent`):
        # every row listed is open, so a row naming a parent is an open part.
        with_open_parts = {(row["project"], row["parent"]) for row in rows if isinstance(row.get("parent"), int) and not isinstance(row.get("parent"), bool)}
        # `ticket <REF> done` holds when the item is not open, and that is
        # known only when the broker listed every open item.
        every_listed = all(isinstance(p.get("backlog"), list) and not p.get("backlog_more") for p in doc.get("projects") or []
                           if isinstance(p, dict) and isinstance(p.get("id"), str))
        # The system's own proposals the lead accepted, by item id: their keys.
        accepted_rows: dict = {}
        for row in rows:
            on_ask[:] = [False, None]
            if row["id"] in ever:
                count("started")
                continue
            evidence = groom_mod.done_by(row["ref"], row.get("created_at") or "", pulls.get(row["project"], []))
            if evidence is not None:
                count("done")
                delivered = trackers.receipt_summary(evidence.get("body") or "") or prompts.one_line(evidence.get("title") or "", 200)
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"done/{evidence['repo']}/{evidence['number']}",
                    f"Closed by the lead: {evidence['repo']}#{evidence['number']} was merged on {str(evidence.get('merged_at') or '')[:10]} and says it "
                    f"finishes this item. What it delivered: {delivered}", [{"title": f"Pull request: {evidence['repo']}#{evidence['number']}",
                                                                           "url": f"{server}/{self.org}/{evidence['repo']}/pull/{int(evidence['number'])}"}],
                    states_of[row["project"]]["done"] or "group:completed", ghost=lead))
                continue
            review = groom_mod.in_review_by(row["ref"], open_pulls.get(row["project"], []))
            if review is not None:
                # Someone's pull request is open for it: In Review (the
                # project's `review` state; without one, a waiting item goes
                # In Progress), never back from a later state; and never
                # promoted to a ghost while it is there.
                count("review")
                group = (row.get("state") or {}).get("group")
                target = states_of[row["project"]]["review"] or ("group:started" if group in ("backlog", "unstarted") else "")
                if target and (str((row.get("state") or {}).get("name") or "").casefold() == target.casefold()
                               or target == "group:started" and group == "started"):
                    target = ""
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"review/{review['repo']}/{review['number']}",
                    f"In review: {review['repo']}#{review['number']} is open and says it finishes this item. The checks and a reviewer look at it "
                    "before it merges; the merge closes this item.",
                    [{"title": f"Pull request: {review['repo']}#{review['number']}", "url": f"{server}/{self.org}/{review['repo']}/pull/{int(review['number'])}"}],
                    target, ghost=lead))
                continue
            part = groom_mod.part_by(row["ref"], open_pulls.get(row["project"], []) + pulls.get(row["project"], []))
            if part is not None:
                # A pull request that does a part of it ("(ACME-12, part)"):
                # In Progress with the link, never Done, and not promoted.
                count("part")
                group = (row.get("state") or {}).get("group")
                merged_on = str(part.get("merged_at") or "")[:10]
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"part/{part['repo']}/{part['number']}",
                    f"A part of this: {part['repo']}#{part['number']} " + (f"was merged on {merged_on}" if merged_on else "is open")
                    + ". It says it does a part of this item, not all of it, so the item stays open until a pull request finishes it.",
                    [{"title": f"Pull request: {part['repo']}#{part['number']}", "url": f"{server}/{self.org}/{part['repo']}/pull/{int(part['number'])}"}],
                    "group:started" if group in ("backlog", "unstarted") else "", ghost=lead))
                continue
            step = groom_mod.stale_step(row, self.now, rules.stale_days)
            days = "a day" if rules.stale_days == 1 else f"{rules.stale_days} days"
            if step == "ask":
                count("started")
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"stale/{str(row.get('updated_at') or '')[:10]}",
                    f"This has been In Progress with no ghost's session, no pull request and no change for {days} or more. Is "
                    f"someone on it? Say so here (a work note or a pull request counts), or move it on. With no answer and no change in {days}, the "
                    "lead returns it to the queue, where a ghost can take it.", (), "", ghost=lead))
                continue
            if step == "return":
                count("started")
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"returned/{str(row.get('asked_at') or '')[:10]}",
                    f"Returned to the queue: it was In Progress with no session, no pull request and no change, and no one answered the lead's "
                    f"question in {days}. Anyone can pick it up again.", (), "group:unstarted", ghost=lead))
                continue
            if row.get("owner_asked"):
                # Not started, not done, not In Progress: the owner's ask waits for grooming.
                asked_open += 1
                on_ask[:] = [True, row["id"]]
                age = watchdog_mod.owner_ask_hours(row.get("created_at"), self.now)
                if age is not None and age >= policy.owner_ask_hours and (row.get("state") or {}).get("group") in ("backlog", "unstarted"):
                    overdue[row["id"]] = age
            seen_as = row
            if rules.public_mode == "start" and row["id"] in proposed and row["id"] not in filed_public \
                    and "for:coordinator" in {label.casefold() for label in row["labels"]}:
                seen_as = dict(row, labels=[label for label in row["labels"] if label.casefold() != "for:coordinator"])
                retaken.add(row["id"])
            why = groom_mod.waiting(seen_as, works)
            # Old builder handoffs were filed without a lane and then held as
            # system proposals forever. Restore only their explicit handoff;
            # a coordinator still decides who does the work.
            handoff = re.fullmatch(r"(builder|unstick)/([A-Za-z0-9._-]{1,45})/[1-9][0-9]{0,8}(/follow(?:[2-9]|[1-9][0-9]+)?)?",
                                   str(row.get("key") or ""))
            if why == "system" and handoff and (handoff[1] == "unstick" or handoff[3] is None) \
                    and str(row.get("name") or "").startswith("Builder: ") and not row.get("assignees") \
                    and not groom_mod.waiting(dict(row, system=False), works) \
                    and "queued" not in {str(label).casefold() for label in row["labels"]} \
                    and not any(str(label).casefold().startswith("repo:") and str(label).casefold() != f"repo:{handoff[2]}".casefold()
                                for label in row["labels"]):
                count("builder")
                if lanes_left > 0:
                    lanes_left -= 1
                    updates.append(trackers.update(
                        row["id"], row["project_id"], f"handoff/{row['key']}",
                        "Restored the builder handoff to the coordinator's list. The source ticket and saved work stay with the builder; "
                        "this does not start a ghost or grant access to a closed file.", (), "", lane="for:coordinator", repo=handoff[2]))
                continue
            if not why and (row["project"], row["sequence_id"]) in with_open_parts:
                why = "open-parts"            # a parent waits for its parts
            if not why and (row["id"] in self.parts_filed or splitparts.split_before(row["id"], self.tracker_lines)):
                why = "split"                 # its parts are filed (closed once all are done: `close_split_parents`)
            if why == "system" and str(row.get("key") or "").startswith(splitparts.PREFIX):
                # A part of an item the lead split (`decide_parts`): the tick
                # filed it after checking it, and it is groomed like any item.
                why = groom_mod.waiting(dict(seen_as, system=False), works)
            elif why == "system" and self.groom_call(source, row):
                # A founders' call's ask (docs/meetings.md, "What starts by
                # itself"): the system filed it, and the lead decides it like
                # any item in the backlog; everything else stays as it was.
                why = groom_mod.waiting(dict(seen_as, system=False), works)
            elif why == "system" and rules.system_per_day and self.groom_accepted(row):
                # The system's own proposal the lead accepted (2026-12-02: the
                # system keeps itself moving): promoted like any item, under every check
                # below, within `groom.system_per_day`; never a founder's matter or the
                # engine's own guards (`groom.system_guard`, once its text is read).
                why = groom_mod.waiting(dict(seen_as, system=False), works)
                accepted_rows[row["id"]] = row.get("key")
            elif why == "system" and row["id"] in overdue:
                # An owner's ask the system filed (the lead's "file a ticket
                # for X") that nobody handed over in `watchdog.owner_ask_hours`:
                # decided like any item from now on (docs/lead.md, "The owner's
                # asks that nobody started"); one assigned to a person stays theirs.
                why = groom_mod.waiting(dict(seen_as, system=False), works)
            if why:
                count(why)
                if why == "lane":
                    labels_now = {str(label).casefold() for label in row["labels"]}
                    whose = ("the owner" if "needs-owner" in labels_now else "the coordinator" if "for:coordinator" in labels_now
                             else "the lead" if "for:lead" in labels_now else "moved")
                    lane_whose[whose] = lane_whose.get(whose, 0) + 1
                continue
            fields = texts.get(row["ref"])
            if fields is None:
                count("no-text")
                continue
            if row["id"] in accepted_rows and groom_mod.system_guard(row["name"], fields.get("plain") or ""):
                count("system-guard")
                continue
            fingerprint = trackers.fingerprint(row["name"], row.get("description_html") or "", row["labels"])
            # Its blockers: Plane's own blocked-by relations first, the text's
            # "depends on" as the fallback; what the text names and the
            # relations lack is written as relations.
            fields = dict(fields, depends=sorted(set(fields.get("depends") or []) | set(groom_mod.blockers(row))))
            self.relate(source, row, fields, open_refs)
            # What it waits on (its `waits-on:` lines): while one does not
            # hold, the item is the coordinator's, by that line alone; once all
            # hold it is an ordinary item (the keeper re-readies one already on
            # the coordinator's lane).
            waiting_for = groom_mod.waits_on(fields.get("plain") or "")
            if waiting_for:
                _met, unmet = self.waits_met(waiting_for, open_refs, every_listed)
                if unmet:
                    count("waits-on")
                    if lanes_left > 0:
                        lanes_left -= 1
                        updates.append(trackers.update(
                            row["id"], row["project_id"], f"lane/waits/{fingerprint}",
                            "On the coordinator's list until what it waits on holds: " + "; ".join(w["line"] for w in unmet)
                            + ". The card keeper checks it every tick and hands it back to the ghosts by itself.", (), "", ghost=lead,
                            lane="for:coordinator"))
                    continue
            written = self.words_added.get(row["id"], "") if not fields.get("done") else ""
            if written:
                fields = dict(fields, done=True)
            item = {"labels": row["labels"]}
            name, rule = trackers.repo_choice(item, plane.project(row["project"]))
            label_repo = ""
            if rule == "repo-missing":
                name, rule = groom_mod.guess_repo(fields, workable, self.groom_has_path, repo_words)
                if not name and isinstance(row.get("parent"), int) and parent_repo.get((row["project"], row["parent"])) in included:
                    name, rule = parent_repo[(row["project"], row["parent"])], ""
                label_repo = name if name and name in included else ""
            elif rule:
                name = ""
            # Nothing goes to the coordinator by its words, its labels or who
            # is assigned (docs/lead.md, "Whose list"): an item that names its
            # repository and passes every check is a ghost's, engine and lab
            # work included; one that names none is asked which. The owner's
            # own act (only his login can do it) is the one kind still moved
            # by its words, and to him. "Not a ghost ticket" in its text holds
            # it where it is (counted), never on anyone's list.
            if (groom_mod.builders(row, works) or fields.get("not_ghost") or (not name and groom_mod.fleet_work(fields))) \
                    and groom_mod.builders_kind(fields, name, groom_mod.RepositoryRoles(tuple(self.cfg.exclude_repos), self.lab_repos())) == "owner-act":
                count("owner-act")
                if lanes_left > 0:
                    lanes_left -= 1
                    updates.append(trackers.update(
                        row["id"], row["project_id"], f"lane/owner-act/{fingerprint}",
                        f"On the owner's list: {groom_mod.BUILDERS_KINDS['owner-act']}, not a ghost's. Only the owner can do it.", (), "",
                        ghost=lead, lane="needs-owner"))
                continue
            if fields.get("not_ghost"):
                count("not-ghost")
                continue
            repo = included.get(name) if name and name not in self.unlisted else None
            reasons = groom_mod.reasons(fields, row, name, repo, policy, open_refs, trackers.MAX_TEXT_CHARS)
            # A public repository is not a hold where the lead files public
            # issues itself: such an item goes the public way once nothing
            # else holds it (its public body, the public guard and the
            # allowance, below). Until then it is counted, worded and laned by
            # what does hold it. On 2 Dec 2026 "public" came first and hid it:
            # 73 items counted as public, none worded or restructured.
            public_way = "repo-public" in reasons and bool(rules.public and policy.public_starts)
            if public_way:
                reasons = [r for r in reasons if r != "repo-public"]
            if rule and "no-repo" in reasons:
                reasons[reasons.index("no-repo")] = rule if rule in groom_mod.REASON_WORDS else "no-repo"
            named = groom_mod.paths_named(fields.get("plain") or "") + re.findall(r"(?<![\w/.-])(?:policy|business|ghosts|projects)\.yml\b|\bCODEOWNERS\b",
                                                                                 fields.get("plain") or "")
            closed = sorted({config_mod.control_closed(p) for p in named} - {""}) if name and name.casefold() == self.control.casefold() else []
            if name and name.casefold() == self.control.casefold() and (self.cfg.control_repo_mode != "gated" or closed):
                # Engine work in the control repository: closed to ghosts
                # (`scope.control_repo` is not `gated`), or it names code that
                # decides what a ghost may do or reach (config.CONTROL_CLOSED).
                # A builder's, and the coordinator's lane is where builders look.
                count("control-repo")
                if lanes_left > 0 and not ({"owner", "coordinator"} & set(reasons)):
                    lanes_left -= 1
                    updates.append(trackers.update(
                        row["id"], row["project_id"], f"lane/control/{fingerprint}",
                        (f"On the coordinator's list, needs a builder: it names {', '.join(f'`{c}`' for c in closed)} in `{name}`, code that decides "
                         "what a ghost may do or reach, which no ghost changes." if closed else
                         f"On the coordinator's list: engine work in `{name}`, the repository that runs the ghosts, which no ghost ever changes. "
                         "A builder takes it."), (), "", ghost=lead, lane="for:coordinator"))
                continue
            # What no ghost can honestly finish (docs/lead.md, "What a
            # ghost cannot finish"): its own text says it is a builder's, or its
            # "Done when" runs another repository's command. Neither is handed to
            # a ghost to find out after a run.
            held_by = {"owner", "coordinator", "not-yet", "lab-art"} & set(reasons)      # each has its own way
            builder = groom_mod.builder_why(fields, name, self.control) if not held_by else ""
            if builder:
                count("builder")
                if lanes_left > 0:
                    lanes_left -= 1
                    updates.append(trackers.update(
                        row["id"], row["project_id"], f"lane/builder/{fingerprint}",
                        f"On the coordinator's list, needs a builder: {builder}. No ghost takes it; a builder does it, or its filer narrows it to "
                        "what a ghost can do and takes that line out.", (), "", ghost=lead, lane="for:coordinator"))
                continue
            foreign = groom_mod.other_repo_commands(fields, name, self.control) if not held_by else []
            if foreign and (public_way or repo is None or not all(f["run"] for f in foreign) or groom_mod.wiring_item(row, fields, foreign, name) is None):
                # No script here grooming knows the command calls: back to its filer.
                count("other-repo")
                if asks < GROOM_ASKS_PER_TICK:
                    asks += 1
                    updates.append(trackers.update(row["id"], row["project_id"], f"otherrepo/{fingerprint}", groom_mod.other_repo_words(foreign, name),
                                                   (), "", ghost=lead))
                continue
            if foreign:
                # Every command it runs has its script here (docs/cli.md): the
                # issue says the script, and wiring the command is its owner's item.
                rewritten[row["id"]] = foreign
            public = False
            body = ""
            if public_way and reasons in ([], ["style"]):
                seen = fields
                if reasons == ["style"]:
                    # Short of the ticket standard only: the lead's structure,
                    # the item's own words kept, then the public way.
                    made = groom_mod.restructure(fields, name) if repo is not None else None
                    seen = made["fields"] if made is not None else None
                    if made is not None:
                        restructured.add(row["id"])
                        titled[row["id"]] = made["title"]
                if seen is None:
                    reasons = ["style"]
                else:
                    reasons = ["repo-public"]
            if public_way and reasons == ["repo-public"]:
                subject = groom_mod.private_subject(fields, lab_repos=self.lab_repos())
                body = groom_mod.public_body(source, row, seen)
                if subject:
                    reasons = ["private-subject"]
                elif publicguard.find(self.cfg, row["name"], body, private_repos=self.private_names()) or groom_mod.private_marks(f"{row['name']}\n{body}"):
                    reasons = ["public-private-term"]
                elif row["id"] in retaken:
                    reasons, public = [], True          # counted when it was drafted
                elif public_today >= rules.public_per_day:
                    reasons = ["waits-for-room"]
                    public_waits.append(row)
                elif rules.public_mode == "start":
                    public_today += 1
                    reasons, public = [], True
                elif rules.public_mode == "propose":
                    public_today += 1
                    count("public-proposed")
                    self.act("groom_public", f"{row['ref']}: its public issue for {name} drafted for the coordinator", repo=self.control, issue=0,
                             item=row["id"], ref=row["ref"], mode="propose")
                    updates.append(trackers.update(
                        row["id"], row["project_id"], f"public/{fingerprint}",
                        f"Ready for a ghost in the public repository `{name}`. The lead drafted its public issue, below, word for word; nothing is "
                        "filed until the coordinator reads it (policy.yml groom.public_mode: propose).\n\nTitle: " + row["name"] + "\n\n" + body[:3200],
                        (), "", ghost=lead, lane="for:coordinator", repo=label_repo))
                    continue
                else:
                    reasons, public = [], True
            if reasons == ["style"] and repo is not None:
                # Short of the ticket standard only: the lead adds the structure,
                # the item's own words kept as written (the coordinator, 2026-12-02),
                # and files that; nothing is asked of anyone.
                made = groom_mod.restructure(fields, name)
                if made is not None:
                    reasons, body = [], made["body"]
                    restructured.add(row["id"])
                    titled[row["id"]] = made["title"]
            if not reasons:
                ready.append((row, fields, name, label_repo, public, body))
                continue
            split_repos = splitparts.repos_of(row["labels"])
            if reasons == ["repo-ambiguous"] and not row.get("system") and self.parts_listable(fields, split_repos, included):
                # Several repositories are its only hold: the lead splits it
                # into one part per repository (lead/splitting.py), never a question.
                count("parts-wait")
                if row["id"] not in self.parts_requests and len(self.groom_parts) < GROOM_PARTS_ASKED:
                    self.groom_parts.append(splitparts.entry(row, fields, split_repos))
                continue
            for reason in reasons[:1]:
                count(reason)
            if reasons != ["waits-for-room"]:
                near.append((row, reasons))
            if "no-done" in reasons and len(self.groom_words) < GROOM_WORDS_ASKED and row["id"] not in self.words_requests:
                # The lead writes the missing "Done when" (lead/wording.py),
                # never a question to a person.
                self.groom_words.append(groom_mod.words_entry(row, fields, name))
            if "lab-art" in reasons and "not-yet" not in reasons and lanes_left > 0:
                lanes_left -= 1
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"lane/lab-art/{fingerprint}",
                    "On the coordinator's list: it is art made on the lab's own models, which no ghost run can reach. A builder with lab "
                    "access runs its art jobs; the files they make go to a ghost's pull request.", (), "", ghost=lead, lane="for:coordinator"))
                continue
            if reasons[0] == "private-subject" and lanes_left > 0:
                lanes_left -= 1
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"lane/private/{fingerprint}",
                    f"On the coordinator's list: its repository `{name}` is public and its subject is itself private "
                    f"({groom_mod.private_subject(fields, lab_repos=self.lab_repos())}), so the lead never files it there.", (), "", ghost=lead, lane="for:coordinator"))
                continue
            if asks >= GROOM_ASKS_PER_TICK:
                continue
            if set(reasons) <= {"no-repo", "repo-ambiguous"}:
                asks += 1
                named = sorted({r for r in workable if re.search(rf"(?<![A-Za-z0-9._-]){re.escape(r)}(?![A-Za-z0-9_-])", fields.get("plain") or "", re.I)})
                question = (f"Which repository is this in: {', '.join(f'`{r}`' for r in named[:4])}?" if "repo-ambiguous" in reasons and len(named) > 1
                            else "Which repository is this in? Its text names no file and no repository the lead could find in the code.")
                updates.append(trackers.update(row["id"], row["project_id"], f"askrepo/{fingerprint}",
                                               f"{question} Add the label `repo:<name>` and the lead takes it from there.", (), "", ghost=lead))
            elif set(reasons) <= {"style", "no-done"} and "style" in reasons:
                asks += 1
                missing = ticketstyle.check({k: fields.get(k, "") for k in ("title", "what", "why", "if_accepted", "if_declined", "risk")})[:2]
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"askwords/{fingerprint}",
                    "One thing before a ghost takes this: " + "; ".join(prompts.one_line(m, 200) for m in missing) + ".", (), "", ghost=lead))
            elif reasons[0] in ("owner", "coordinator") and "style" not in reasons:
                asks += 1
                whose = "the owner's" if reasons[0] == "owner" else "the coordinator's"
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"lane/{reasons[0]}/{fingerprint}",
                    f"The lead put this on {whose} list: it {groom_mod.REASON_WORDS[reasons[0]].removeprefix('is ')}"
                    f" ({prompts.one_line(groom_mod.decision_why(fields, policy), 160)}). No ghost takes it until that decision.", (), "", ghost=lead,
                    lane="needs-owner" if reasons[0] == "owner" else "for:coordinator"))
        ready.sort(key=lambda found: groom_mod.order_key(found[0], waits))
        # What the lead promoted in the last 24 hours: the ledger's lines no member's hand-over names.
        today = len([line for line in self.ticket_lines[source.kind] if not line.get("by") and self.now - line["at"] < timedelta(days=1)])
        # Of them, the system's own accepted proposals (their issue carries the system's key).
        system_today = len([line for line in self.ticket_lines[source.kind] if not line.get("by") and self.now - line["at"] < timedelta(days=1)
                            and sizecheck.engine_key(((self.open_issues.get(line["repo"]) or {}).get(line["issue"]) or {}).get("body"))])
        names = {schedule.id: schedule.name for schedule in self.schedule_list}
        capped_system = False
        room = min(rules.per_tick, max(0, rules.per_day - today)) if autostart else 0
        room = min(room, max(0, plane.open_at_once - open_mirrors))
        out, private_waits = [], []
        # Owner's asks nobody started in time go past grooming's caps
        # (`per_tick`, `per_day`, the system's allowance), never past the
        # switch or the tracker's `open_at_once` (watchdog.owner_ask_per_tick).
        tracker_room = max(0, plane.open_at_once - open_mirrors) if autostart else 0
        overdue_promoted: set = set()
        for row, fields, name, label_repo, public, body in ready:
            on_ask[:] = [bool(row.get("owner_asked")), row["id"]]
            fingerprint = trackers.fingerprint(row["name"], row.get("description_html") or "", row["labels"])
            if row["id"] in accepted_rows and system_today + len([o for o in out if o.get("groomed", {}).get("origin")]) >= rules.system_per_day:
                count("system-cap")
                capped_system = True
                continue
            if len(out) >= room and row["id"] in overdue and len(overdue_promoted) < policy.owner_ask_per_tick and len(out) < tracker_room:
                overdue_promoted.add(row["id"])
            elif len(out) >= room:
                count("waits-for-room")
                private_waits.append(row)
                if "queued" not in row["labels"]:
                    updates.append(trackers.update(
                        row["id"], row["project_id"], f"lane/queued/{fingerprint}",
                        "Ready for a ghost: the lead checked it is decision-ready. It starts when a place is free" + ("" if autostart else
                        " and the switch is on") + ".", (), "", ghost=lead, lane="queued", repo=label_repo))
                continue
            # An item the lead gave the standard's structure is filed with it
            # (its own words kept as written; groom.restructure).
            text = body if row["id"] in restructured and not public else source.text(row["description_html"])
            wiring = groom_mod.wiring_item(row, fields, rewritten[row["id"]], name) if row["id"] in rewritten and not public else None
            if wiring is not None:
                text = groom_mod.rewrite_commands(text, rewritten[row["id"]], row["ref"], wiring["title"])
            out.append({"id": row["id"], "project_id": row["project_id"], "project": row["project"], "ref": row["ref"], "sequence_id": row["sequence_id"],
                        "name": titled.get(row["id"]) or row["name"], "text": text, "truncated": row.get("truncated") is not False,
                        "labels": row["labels"], "state": row["state"], "ready_by": None, "assignees": row.get("assignees") or [], "assigned_by": None,
                        "written_by": row.get("written_by"), "fingerprint": fingerprint,
                        "groomed": {"repo": name, "public": public, "body": body if public else "", **({"restructured": True} if row["id"] in restructured else {}),
                                    **({"origin": groom_mod.origin_words(accepted_rows[row["id"]], names)} if row["id"] in accepted_rows else {})}})
            if public:
                # Every public filing is an event on the item, with the exact text.
                self.act("groom_public", f"{row['ref']}: its public issue for {name} filed", repo=self.control, issue=0, item=row["id"], ref=row["ref"],
                         mode="start")
                # Its own key: a proposal taken back already has `public/...`,
                # and a new comment is what takes the coordinator's lane off.
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"publicfiled/{fingerprint}",
                    f"The lead files this in the public repository `{name}`, word for word as below.\n\nTitle: {row['name']}\n\n{body[:3200]}"
                    + ("\n\nIt was drafted for the coordinator before; policy.yml now has the lead file it itself (groom.public_mode: start)."
                       if row["id"] in retaken else ""), (), "", ghost=lead, lane="none" if row["id"] in retaken else ""))
            if wiring is not None:
                owner = rewritten[row["id"]][0]["owner"]
                if not any(line.get("key") == wiring["key"] for line in self.tracker_lines or []):
                    self.act("file_tracker_item", f"{row['ref']}'s Done-when ran {owner}'s command: wiring it is {owner}'s item", kind=source.kind,
                             source="lead:cliwire", item=wiring, repo=self.control, number=0)
                updates.append(trackers.update(
                    row["id"], row["project_id"], f"rewrote/{fingerprint}",
                    "The lead filed this for a ghost with its Done-when rewritten: " + "; ".join(
                        f"`{f['command']}` is {f['owner']}'s command, and in `{name}` its work is `{f['run']}`" for f in rewritten[row["id"]])
                    + f". Wiring the command itself is filed for {owner} as its own item (\"{wiring['title']}\"), keeping where this came from.",
                    (), "", ghost=lead))
            if label_repo:
                updates.append(trackers.update(row["id"], row["project_id"], f"repo/{label_repo}",
                                               f"The lead set this item's repository to `{label_repo}`, the one its own words name.", (), "", ghost=lead,
                                               repo=label_repo))
        if capped_system:
            # A notice, never a silent stop: the day's allowance is the owner's setting.
            notice = (f"The system's own accepted proposals: {rules.system_per_day} started in the last 24 hours, the day's allowance "
                      "(policy.yml groom.system_per_day); the rest wait for tomorrow")
            self.warnings.append(f"must see: {notice}")
            self.groom_report.append(notice)
            # The founders' channel hears it (the store's `alert`, once a day).
            self.notices.append({"kind": "system_proposals", "date": self.now.astimezone(self.cfg.tz).date().isoformat(), "at": markers.iso(self.now),
                                 "line": "The system's own accepted proposals reached the day's allowance; the rest start tomorrow."})
        promoted = len(out)
        # For the watchdog: how many were open, how many promoted, and why the rest were not.
        on_ask[:] = [False, None]
        self.groom_open, self.groom_promoted, self.groom_counts = len(rows), self.groom_promoted + promoted, dict(counts)
        self.groom_asked, self.groom_asked_counts = asked_open, dict(asked_counts)
        self.owner_asks_overdue(rows, overdue, ask_why, overdue_promoted, {o["id"] for o in out}, updates, lead,
                                "LEAD_AUTOSTART is off" if not autostart else
                                f"{open_mirrors} item(s) already ready and unstarted, open_at_once {plane.open_at_once}"
                                if open_mirrors + len(out) >= plane.open_at_once else
                                f"this tick's overdue asks past the caps are used (watchdog.owner_ask_per_tick: {policy.owner_ask_per_tick})")
        none_why = ""
        if not promoted and ready:
            none_why = ("LEAD_AUTOSTART is off" if not autostart
                        else f"{open_mirrors} already ready and unstarted, open_at_once {plane.open_at_once}" if open_mirrors >= plane.open_at_once
                        else f"{today} promoted in the last 24 hours, per_day {rules.per_day}" if today >= rules.per_day
                        else "")
        notes.append({"ref": "backlog", "why": groom_mod.summary(counts, len(rows), promoted, none_why)})
        mine = updates[groomed_from:]
        moved = len([u for u in mine if u.get("lane") or str(u["key"]).startswith(("done/", "returned/"))])
        self.plane_line = groom_mod.plane_line(counts, len(rows), promoted, lane_whose)
        rewrote = [u["item"] for u in mine if str(u["key"]).startswith("rewrote/")]
        if rewrote:
            self.groom_report.append(f"Done-when rewritten to this repository's own script, the command's wiring filed for its owner: {len(rewrote)} "
                                     f"item(s) ({', '.join(r['ref'] for r in rows if r['id'] in rewrote)[:300]}).")
        if restructured:
            self.groom_report.append(f"Structure added by the lead (the items' own words kept): {len(restructured)} item(s) "
                                     f"({', '.join(r['ref'] for r in rows if r['id'] in restructured)[:300]}).")
        self.groom_report.append(groom_mod.report_line(counts, len(rows), len(texts), promoted, moved,
                                                       len([u for u in mine if str(u["key"]).startswith(("askrepo/", "askwords/", "stale/", "otherrepo/"))]),
                                                       none_why))
        # The weekly plan: how much of this week's cycle the ghosts have.
        week = [r for r in rows if r.get("cycle") == "current"]
        if week:
            mine = {i["id"] for i in out}
            taken = [r for r in week if r["id"] in ever or r["id"] in mine]
            self.groom_report.append(f"This week's cycle: {len(taken)} of its {len(week)} open item(s) promoted"
                                     + (f" ({len([r for r in week if r['id'] in mine])} this tick)" if mine else "") + ".")
        # Which items, by number: promoted, held by a cap (and which cap), and
        # the three closest to ready with what each lacks.
        if out:
            self.groom_report.append("Promoted: " + "; ".join(f"{i['ref']} to {i['groomed']['repo']}" for i in out)
                                     + " (decision-ready under policy.yml; best first: what waits on it, then priority, then age).")
        if private_waits:
            self.groom_report.append(
                f"Decision-ready, waiting for room: {', '.join(r['ref'] for r in private_waits[:8])}"
                + (f" and {len(private_waits) - 8} more" if len(private_waits) > 8 else "")
                + f" (room this tick {room}: per_tick {rules.per_tick}, per_day {rules.per_day} with {today} promoted in 24 hours, "
                + f"open_at_once {plane.open_at_once} with {open_mirrors} ready and unstarted, LEAD_AUTOSTART {'on' if autostart else 'off'}).")
        # What holds promotion back this tick, named, so nobody has to guess:
        # the day's public allowance, the room (per_tick, per_day,
        # open_at_once, the switch), or no Claude account with room.
        free = [n for n in range(1, self.account_count + 1) if n not in self.limited]
        held = (["the public allowance (groom.public_per_day %d, used)" % rules.public_per_day] if public_waits else []) \
            + (["the room this tick (%d)" % room] if private_waits else []) \
            + (["no Claude account with room (each starts when one has room)"] if not free and (out or private_waits or public_waits) else [])
        if held:
            self.groom_report.append("Promotion is limited by: " + "; ".join(held) + ".")
        if public_waits:
            public_waits.sort(key=lambda row: groom_mod.order_key(row, waits))
            self.groom_report.append(
                f"Decision-ready in a public repository, waiting for tomorrow's drafts: {', '.join(r['ref'] for r in public_waits[:8])}"
                + (f" and {len(public_waits) - 8} more" if len(public_waits) > 8 else "")
                + f" (groom.public_per_day {rules.public_per_day}, all filed in the last 24 hours; public_mode {rules.public_mode}: "
                + ("each goes to the coordinator, not to a ghost)." if rules.public_mode == "propose" else "each is filed and started)."))
        if out:
            # A promoted item is a ready issue; a Claude account starts it. With
            # none free it waits as ready work (the tick's "Looked at and left
            # alone", queued, with the reason), never a failed start.
            free = [n for n in range(1, self.account_count + 1) if n not in self.limited]
            if not free:
                self.groom_report.append("No Claude account has room this tick (" + ", ".join(
                    f"account {n} benched until {markers.iso(at)}" for n, at in sorted(self.limited.items())) + "): what was promoted waits as a "
                    "ready issue, queued, and starts when one has room; open_at_once bounds how many wait.")
        near.sort(key=lambda found: (len(found[1]), groom_mod.order_key(found[0], waits)))
        if near:
            self.groom_report.append("Closest to ready: " + "; ".join(
                f"{row['ref']} {', '.join(groom_mod.REASON_WORDS.get(r, r).removeprefix('is ') for r in reasons)}" for row, reasons in near[:3]) + ".")
        return out

    def relate(self, source, row: dict, fields: dict, open_refs: set) -> None:
        """Write what an item's text says it waits on (its "depends on" /
        "blocked by" refs and its `waits-on: ticket` lines, open items of
        the same project) as Plane's own blocked-by relations, when the
        broker reads and writes them (`relations` in its document) and the
        row's relations were read this tick and lack them. At most
        RELATIONS_PER_TICK a tick; each set of refs once (its key)."""
        doc = self.docs.get(source.kind) or {}
        if doc.get("relations") is not True or "blocked_by" not in row or self._relations_left <= 0:
            return
        said = set(fields.get("depends") or []) | {w["ref"] for w in groom_mod.waits_on(fields.get("plain") or "") if w["kind"] == "ticket"}
        missing = sorted(ref for ref in said if ref in open_refs and ref != row["ref"] and ref.startswith(f"{row['project']}-")
                         and ref not in set(groom_mod.blockers(row)))[:5]
        if not missing:
            return
        self._relations_left -= 1
        lead = (self.ghosts.lead if self.ghosts is not None else "") or ""
        self.ticket_updates[source.kind].append(trackers.update(
            row["id"], row["project_id"], f"relation/{hashlib.sha256('|'.join(missing).encode()).hexdigest()[:10]}",
            "What this waits on, now also as the tracker's own blocked-by: " + ", ".join(missing) + ".", (), "", ghost=lead, blocked_by=missing))

    def tracker_open_refs(self) -> tuple[set, bool]:
        """(the refs of every open item the broker listed in the tracker's
        backlog and ready items, whether that is all of them), for
        `ticket <REF> done` lines."""
        doc = self.docs.get("plane") or {}
        projects = [p for p in doc.get("projects") or [] if isinstance(p, dict) and isinstance(p.get("id"), str)]
        refs = {f"{p.get('identifier')}-{r.get('sequence_id')}" for p in projects for r in (p.get("backlog") or []) + (p.get("items") or [])
                if isinstance(r, dict)}
        every = bool(projects) and all(isinstance(p.get("backlog"), list) and not p.get("backlog_more") for p in projects)
        return refs, every

    def lab_repos(self) -> tuple[str, ...]:
        return tuple(sorted({job.lab_repo for job in self.schedule_list if getattr(job, "lab_repo", "")}))

    def lab_repo(self) -> str:
        configured = self.lab_repos()
        return configured[0] if len(configured) == 1 else ""

    def shipping_stage(self, repo: str, issue: int, pr: int):
        """Where a ghost's merged pull request stands (agentlib/shipping.py
        `stage`): a Stage, or None when it merged more than SHIPPING_DAYS ago
        or the tick could not read what decides it (the next tick asks
        again). Each once a tick, within SHIPPING_CALLS reads; listed in
        `self.shipping` for the status feed."""
        key = (repo, int(pr))
        if key in self._shipping_of:
            return self._shipping_of[key]
        found, merged_at = None, ""
        budget = self._shipping_budget
        try:
            budget.spend()
            pull = self.gh.pull(self.org, repo, int(pr))
            merged_at = str(pull.get("merged_at") or "")
            if merged_at and self.now - markers.parse_time(merged_at) <= timedelta(days=shipping_mod.SHIPPING_DAYS):
                project = self.project_registry().get(repo) if self.project_registry() is not None else None
                files = []
                if project is not None and project.lab_charts:
                    budget.spend()
                    files = [f["filename"] for f in self.gh.pull_files(self.org, repo, int(pr), max_pages=5) if isinstance(f.get("filename"), str)]
                budget.spend()
                body = self.gh.issue(self.org, repo, int(issue)).get("body") or ""
                lab = self.lab_repo()
                if project is not None and project.lab_charts and not lab:
                    raise shipping_mod.Later("Configure one lab repository in the doctor schedules before checking chart deployment.")
                branch = next((r.get("default_branch") for r in self.included if r.get("name") == repo), None) or "main"
                ask = shipping_mod.GitHubAsk(self.gh, self.org, repo, pull, lab, self.now, budget, self._shipping_memo, branch)
                found = shipping_mod.stage(project, lab, files, merged_at, shipping_mod.done_when_of(body), ask)
        except (shipping_mod.Later, GitHubError, KeyError, TypeError, ValueError):
            found = None
        self._shipping_of[key] = found
        if found is not None:
            self.shipping.append({"repo": repo, "issue": int(issue), "pr": int(pr), "merged_at": merged_at, "step": found.step, "why": found.why,
                                  "check": found.check, "check_words": found.check_words})
        return found

    def project_registry(self):
        """projects.yml, once a tick, or None."""
        if not hasattr(self, "_project_registry"):
            try:
                self._project_registry = projects_mod.load()
            except (projects_mod.ProjectsError, OSError):
                self._project_registry = None
        return self._project_registry

    def follow_shipping(self) -> None:
        """Every ghost's merge of the last SHIPPING_FEED (the Runs ledger's
        merged lines, newest first) that the trackers' follow did not ask
        about: where it stands, for the status feed. Within the same reads."""
        for line in sorted(self.merged_lines, key=lambda l: l["at"] or self.now, reverse=True):
            if line["at"] is None or self.now - line["at"] > SHIPPING_FEED or line.get("trial"):
                continue
            if self._shipping_budget.left <= 0:
                break
            self.shipping_stage(line["repo"], line["issue"], line["pr"])

    def waits_met(self, waits: list, open_refs: set, every_listed: bool) -> tuple[list, list]:
        """(the lines that hold, the lines that do not) of a ticket's
        `waits-on:` lines (groom.waits_on), each decided by code from what
        GitHub, the tracker and the clock say:

          pr       the pull request is merged;
          pin      the lab repository's chart values (helm/<chart>/values.yaml
                   on its default branch) pin an image tag `sha-<x>` at or
                   after the sha (GitHub's compare, in the repository named,
                   else the control repository);
          date     the business's date is that day or later;
          ticket   the item is not open, and the broker listed every open one;
          owner-step, coordinator   never by code: a person clears the line.

        A question GitHub does not answer is a line that does not hold this
        tick. At most WAITS_CALLS questions to GitHub a tick, each answered
        once a tick."""
        cache = self._waits_cache
        met, unmet = [], []
        for w in waits:
            key = w["line"].lower()
            if key not in cache:
                cache[key] = self._waits_one(w, open_refs, every_listed)
            (met if cache[key] else unmet).append(w)
        return met, unmet

    def _waits_one(self, w: dict, open_refs: set, every_listed: bool) -> bool:
        kind = w["kind"]
        if kind == "date":
            try:
                return self.now.astimezone(ZoneInfo(self.cfg.timezone)).date().isoformat() >= w["date"]
            except (ValueError, ZoneInfoNotFoundError):
                return False
        if kind == "ticket":
            return every_listed and w["ref"] not in open_refs
        if kind not in ("pr", "issue", "pin") or self._waits_calls <= 0:
            return False
        self._waits_calls -= 1
        try:
            if kind == "pr":
                return bool(self.gh.pull(self.org, w["repo"], w["number"]).get("merged_at"))
            if kind == "issue":
                # A part before it, filed as an issue: done when it is closed
                # as completed (its pull request merged), never "not planned".
                found = self.gh.issue(self.org, w["repo"], w["number"])
                return found.get("state") == "closed" and found.get("state_reason") in ("completed", None) and "pull_request" not in found
            lab = self.lab_repo()
            if not lab:
                return False
            text, _blob = self.gh.file_text(self.org, lab, f"helm/{w['chart']}/values.yaml", "HEAD")
            pinned = sorted(set(re.findall(r"\bsha-([0-9a-f]{7,40})\b", text or "")))
            for sha in pinned[:3]:
                if self._waits_calls <= 0:
                    return False
                self._waits_calls -= 1
                if self.gh.compare_status(self.org, w["repo"] or self.control, w["sha"], sha) in ("ahead", "identical"):
                    return True
            return False
        except (GitHubError, KeyError):
            return False

    def coordinator_lane(self, source) -> list[dict]:
        """The tracker's items on the coordinator's lane (`for:coordinator`)
        whose text the broker read this tick, each as a row of the backlog."""
        doc = self.docs.get(source.kind) or {}
        out = []
        for project in doc.get("projects") or []:
            if not isinstance(project, dict) or not isinstance(project.get("id"), str):
                continue
            for raw in project.get("backlog") or []:
                if isinstance(raw, dict) and isinstance(raw.get("id"), str) and isinstance(raw.get("sequence_id"), int) \
                        and "for:coordinator" in {str(l).casefold() for l in raw.get("labels") or []}:
                    out.append({**raw, "project_id": project["id"], "project": project.get("identifier"),
                                "ref": f"{project.get('identifier')}-{raw['sequence_id']}"})
        return out

    def keep_coordinator_lane(self, source) -> None:
        """The card keeper on the coordinator's lane (docs/lead.md, "What a
        ticket waits on"): an item there whose `waits-on:` lines all hold now
        goes back to the ghosts (its lane taken off, one comment saying what
        was met), decided by code, no model. At most WAITS_READY_PER_TICK a
        tick. An item with no such line stays: nothing says what it waits on."""
        if source.kind != "plane":
            return
        doc = self.docs.get(source.kind) or {}
        rows = self.coordinator_lane(source)
        if not rows:
            return
        open_refs = {f"{p.get('identifier')}-{r.get('sequence_id')}" for p in doc.get("projects") or [] if isinstance(p, dict)
                     for r in (p.get("backlog") or []) + (p.get("items") or []) if isinstance(r, dict)}
        every_listed = all(isinstance(p.get("backlog"), list) and not p.get("backlog_more") for p in doc.get("projects") or []
                           if isinstance(p, dict) and isinstance(p.get("id"), str))
        lead = (self.ghosts.lead if self.ghosts is not None else "") or ""
        left, read = WAITS_READY_PER_TICK, 0
        for row in sorted(rows, key=lambda r: str(r.get("created_at") or "")):
            if not isinstance(row.get("description_html"), str):
                continue
            read += 1
            fields = groom_mod.parse_text(str(row.get("name") or ""), row["description_html"], self.lab_repos())
            waits = groom_mod.waits_on(fields.get("plain") or "")
            if not waits:
                continue
            self.relate(source, row, dict(fields, depends=[]), open_refs)
            met, unmet = self.waits_met(waits, open_refs, every_listed)
            # An open blocker in the tracker's own relations holds it too.
            unmet += [{"kind": "ticket", "ref": ref, "line": f"ticket {ref} done"} for ref in groom_mod.blockers(row)
                      if ref in open_refs and all(w.get("ref") != ref for w in unmet)]
            if unmet:
                self.waiting_on.append({"ref": row["ref"], "created_at": row.get("created_at"), "waits": [w["kind"] for w in unmet],
                                        "lines": [w["line"] for w in unmet]})
                continue
            if left <= 0:
                break
            left -= 1
            digest = hashlib.sha256("|".join(w["line"] for w in met).encode()).hexdigest()[:10]
            self.ticket_updates[source.kind].append(trackers.update(
                row["id"], row["project_id"], f"waitsmet/{digest}",
                "What it waited on holds now: " + "; ".join(w["line"] for w in met) + ". Back to the ghosts: the lead promotes it when it is next. "
                "Checked by code, no model.", (), "", ghost=lead, lane="none"))
            self.readied.append(row["ref"])
        self.lane_read = read

    def lane_by_itself(self) -> dict:
        lane = {c["card"] for c in self.coordinator_cards()}
        return {"readied": list(self.readied), "closed": [a["card"]["card"] for a in self.actions if a["type"] == "keep" and a.get("by") == "settles"
                                                           and a["card"]["card"] in lane]}

    def waiting_lines(self) -> list[str]:
        """The tick's line on the coordinator's lane: what its items wait on
        (by kind), the oldest first, and what the system did by itself this
        tick (handed back to the ghosts, closed by a merged pull request that
        also settles it). Nothing when the lane's texts were not read."""
        if not self.lane_read:
            return []
        lane = {c["card"] for c in self.coordinator_cards()}
        closed = [a["card"]["card"] for a in self.actions if a["type"] == "keep" and a.get("by") == "settles" and a["card"]["card"] in lane]
        kinds: dict = {}
        for w in self.waiting_on:
            for kind in w["waits"]:
                kinds[kind] = kinds.get(kind, 0) + 1
        oldest = sorted(self.waiting_on, key=lambda w: str(w.get("created_at") or ""))[:3]
        line = (f"The coordinator's lane: {len(self.waiting_on)} item(s) wait on a line code checks"
                + (" (" + ", ".join(f"{n} on {k}" for k, n in sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0]))) + ")" if kinds else "")
                + (", oldest first: " + "; ".join(f"{w['ref']} ({w['lines'][0]})" for w in oldest) if oldest else "")
                + f". By itself this tick: {len(self.readied)} handed back to the ghosts"
                + (f" ({', '.join(self.readied[:8])})" if self.readied else "")
                + f", {len(closed)} closed by a merged pull request" + (f" ({', '.join(closed[:8])})" if closed else "") + ".")
        return [line]

    def ready_held(self) -> dict:
        """Why the ready tickets this tick did not start, in one line for the
        log, the summary and the Status issue (`ready_held`): every open
        issue of a repository in scope that carries the start label, counted
        once, by what held it (its wait this tick, `READY_HELD`), or as
        started. A `queued` wait is split by its reason: the work slots
        (`max_parallel_work`), the starts a tick (`max_new_work_per_tick`),
        no writer with room (a Claude account or the GPT plan), or a read to
        try again. Display only: no decision reads it. {line, ready,
        started, held: {class: count}, examples: {class: [repo#n, ...]}}."""
        if not self.open_issues:
            # The tick stopped before it listed any issue (the ledgers unreadable).
            return {"line": "The ready tickets were not read this tick, so none was started.", "ready": None, "started": 0, "held": {}, "examples": {}}
        ready = self.cfg.label("ready")
        trial = {repo["name"] for repo in self.trial}
        ready_issues = {(name, number) for name, issues in self.open_issues.items() if name not in trial
                        for number, item in issues.items() if ready in _labels(item)}
        started = {(a["repo"], int(a["issue"])) for a in self.actions
                   if a.get("type") == "work" and a.get("mode") == "new" and a.get("issue")} & ready_issues
        held: dict[str, int] = {}
        examples: dict[str, list] = {}
        seen = set(started)
        for wait in self.waiting:
            key = (wait.get("repo"), wait.get("number"))
            if key not in ready_issues or key in seen:
                continue
            seen.add(key)
            # One classifier for the line, the cards and the channels (agentlib/held.py).
            kind = held_mod.classify(wait.get("kind"), wait.get("why"), key in self.account_held, keep_unknown=True)
            held[kind] = held.get(kind, 0) + 1
            examples.setdefault(kind, []).append(f"{key[0]}#{key[1]}")
        unseen = sorted(ready_issues - seen)
        if unseen:
            # Ready, and nothing this tick says why: a repository whose issues
            # were not handled (the tick stopped early), never left out silently.
            held["unexplained"] = len(unseen)
            examples["unexplained"] = [f"{name}#{number}" for name, number in unseen]
        order = sorted(held, key=lambda k: (-held[k], k))
        parts = [f"{held[k]} {READY_HELD.get(k, k)}" for k in order]
        slots = self.cfg.limit("max_parallel_work")
        busy = len(self.active_work) + len([a for a in self.actions if a.get("type") == "work"])
        line = (f"{len(ready_issues)} ready, {len(started)} started this tick"
                + (f"; {len(ready_issues) - len(started)} not started: " + ", ".join(parts) if parts else "")
                + f". Work slots: {min(busy, slots)} of {slots} in use (max_parallel_work), at most "
                + f"{self.cfg.limit('max_new_work_per_tick')} new starts a tick (max_new_work_per_tick).")
        if self.take_counts:
            take = ("Plane ready items: " + "; ".join(f"{n} {why}" for why, n in sorted(self.take_counts.items(), key=lambda kv: (-kv[1], kv[0]))) + ".")
            self.plane_line = (self.plane_line + " " + take).strip()
        if self.plane_line:
            line += " " + self.plane_line
        return {"line": line, "ready": len(ready_issues), "started": len(started), "held": {k: held[k] for k in order},
                "examples": {k: examples[k][:10] for k in order}, **({"plane": self.plane_line} if self.plane_line else {})}

    def fleet_report(self) -> dict:
        """The fleet this tick, for the session store's dashboard
        (docs/sessions.md, "The fleet"). `slots`: the work slots in use of
        `max_parallel_work`, counted as the Ready tickets line counts them
        (the work runs not finished and this tick's starts). `runners`: each
        runner set this business starts runs on (the lab lane, its amd64
        label when set, the public runner when a repository in scope is
        public), with this business's work, review and scheduled runs GitHub
        listed for it when the tick read the runs: `running` (started) and
        `queued` (not started yet). Counted by runs, not runner pods: a run's
        model job goes to the shell pool, which the tick does not see. The
        set's size is not the tick's to know (the lab's files hold it).
        Display only: no decision reads it."""
        capacity = self.cfg.limit("max_parallel_work")
        busy = len(self.active_work) + len([a for a in self.actions if a.get("type") == "work"])
        public = {str(r["name"]).lower(): self.cfg.is_public(r) for r in self.included}
        sets = {self.lanes.lane: "lane"}
        if self.lanes.amd64:
            sets.setdefault(self.lanes.amd64, "amd64")
        if self.lanes.public and self.lanes.public != self.lanes.lane and any(public.values()):
            sets.setdefault(self.lanes.public, "public")
        counts = {label: {"running": 0, "queued": 0} for label in sets if label}
        for kind, name, status in self.open_runs:
            if kind == "work":
                label = self.lanes.runner(name, public.get(name.lower(), False))
            elif kind == "review":
                label = self.lanes.review_runner(name)
            else:
                label = self.cfg.lane
            if not label:
                continue
            if label not in counts:
                sets.setdefault(label, "amd64" if label == self.lanes.amd64 else "public" if label == self.lanes.public else "lane")
                counts[label] = {"running": 0, "queued": 0}
            counts[label]["running" if status == "in_progress" else "queued"] += 1
        return {"slots": {"in_use": min(busy, capacity), "capacity": capacity},
                "runners": [{"set": sets[label], "label": label, **counts[label]} for label in counts]}

    def card_edges(self) -> list:
        """What each open ticket waits on and is part of, for the cards' edges
        (docs/sessions.md, "Card edges"; scripts/session_tick.py sends them):
        its own text's `waits-on:` lines on a ticket, an issue or a pull
        request, the ticket a split cut it from, and a tracker item's own
        blocked-by relations. Display only: no decision reads it.
        [{repo, issue | plane_item, kind, to {kind, ref, repo?, issue?, item?}, source}]."""
        out = []
        trial = {repo["name"] for repo in self.trial}
        for name, issues in sorted(self.open_issues.items()):
            if name in trial:
                continue
            for number, item in sorted(issues.items()):
                for wait in groom_mod.waits_on(str(item.get("body") or "")):
                    if wait["kind"] in ("issue", "pr"):
                        out.append({"repo": name, "issue": number, "kind": "waits_on", "source": "issue",
                                    "to": {"kind": "ticket", "ref": f"{wait['repo']}#{wait['number']}", "repo": wait["repo"], "issue": wait["number"]}})
                    elif wait["kind"] == "ticket":
                        out.append({"repo": name, "issue": number, "kind": "waits_on", "source": "issue", "to": {"kind": "tracker", "ref": wait["ref"]}})
                parent = self.split_parent(name, number) if hasattr(self, "split_parent") else None
                if parent:
                    out.append({"repo": name, "issue": number, "kind": "part_of", "source": "split",
                                "to": {"kind": "ticket", "ref": f"{parent[0]}#{parent[1]}", "repo": parent[0], "issue": parent[1]}})
        doc = self.docs.get("plane") or {}
        for project in doc.get("projects") or []:
            if not isinstance(project, dict) or not isinstance(project.get("identifier"), str):
                continue
            rows = [r for r in (project.get("backlog") or []) + (project.get("items") or []) if isinstance(r, dict)]
            ids_of = {r.get("sequence_id"): r.get("id") for r in rows if isinstance(r.get("id"), str)}
            for row in rows:
                if not isinstance(row.get("id"), str):
                    continue
                for n in row.get("blocked_by") or []:
                    if isinstance(n, int) and not isinstance(n, bool):
                        out.append({"plane_item": row["id"], "kind": "waits_on", "source": "plane",
                                    "to": {"kind": "tracker", "ref": f"{project['identifier']}-{n}", "item": ids_of.get(n)}})
        return out[:1000]

    def groom_off(self, why: str) -> None:
        """The one reason the grooming did not run this tick, for the log."""
        self.groom_report.append(f"Grooming did not run this tick: {why}.")

    def decide_words(self, source, plane) -> None:
        """The lead's "Done when" lines (requests of kind `words`; docs/lead.md,
        "Grooming the backlog"), each decided this tick, in a step of its own:
        not inside the grooming and not only on a tick that happens to read
        the item's text (the broker reads a few texts a tick, a different
        few each tick, so an answer that waited for its item's text waited
        for ticks on end). For each item, the oldest request decides:

          * not open any more (the broker lists every open item, and this
            one is not among them): `words.gone`;
          * its text, when read this tick, says when it is done already:
            `words.has-one`;
          * the line fails the code's check (groom.done_shape): `words.refused`;
          * else the broker appends it (an update's `done_when`, which it
            adds only while the item's description says no "done when", so
            a line sent twice is added once) with one comment: `words.added`.

        Any later request for the same item: `words.duplicate`. At most
        GROOM_WORDS_PER_TICK lines are added a tick; the rest are not
        answered and wait, served again by the broker next tick. Where the
        broker listed no backlog (grooming off, or a broker from before it)
        and the business has one project, the item is taken to be in it:
        the broker reads the item before it appends anything."""
        if source.kind != "plane" or not self.words_requests:
            return
        doc = self.docs.get(source.kind) or {}
        updates = self.ticket_updates[source.kind]
        lead = (self.ghosts.lead if self.ghosts is not None else "") or ""
        projects = [p for p in doc.get("projects") or [] if isinstance(p, dict) and isinstance(p.get("id"), str) and plane.project(p.get("identifier"))]
        where: dict = {}
        for project in projects:
            for raw in list(project.get("backlog") or []) + list(project.get("items") or []):
                if isinstance(raw, dict) and isinstance(raw.get("id"), str):
                    where.setdefault(raw["id"], (project, raw))
        # "Gone" only when the broker listed every open item of every project.
        every_listed = bool(projects) and all(isinstance(p.get("backlog"), list) and not p.get("backlog_more") and not p.get("more")
                                              for p in projects)
        counts: dict = {}
        named: dict = {}

        def answer(request: dict, rule: str, ref: str = "") -> None:
            counts[rule] = counts.get(rule, 0) + 1
            named.setdefault(rule, []).append(ref or request["key"].split("/", 1)[1][:8])
            self.lead_results.append({"request_id": request["request_id"], "outcome": "never", "rule": rule, "repo": "", "issue": 0})

        waits = {"the tick's room for them is used (next tick)": 0, "the broker listed no backlog, so the item's project is not known": 0}
        for item_id, requests in self.words_requests.items():
            first, rest = requests[0], requests[1:]
            for request in rest:
                answer(request, "words.duplicate")
            found = where.get(item_id)
            if found is None and every_listed:
                answer(first, "words.gone")
                continue
            if found is None and len(projects) != 1:
                waits["the broker listed no backlog, so the item's project is not known"] += 1
                continue
            project, raw = found if found is not None else (projects[0], {"id": item_id})
            ref = f"{project['identifier']}-{raw['sequence_id']}" if isinstance(raw.get("sequence_id"), int) else item_id[:8]
            if isinstance(raw.get("description_html"), str) and groom_mod.parse_text(str(raw.get("name") or ""), raw["description_html"], self.lab_repos()).get("done"):
                answer(first, "words.has-one", ref)
                continue
            why = groom_mod.done_shape(first["body"])
            if why:
                answer(first, "words.refused", f"{ref}: {why}")
                self.warnings.append(f"{ref}: the lead's \"Done when\" was refused ({why})")
                continue
            if counts.get("words.added", 0) >= GROOM_WORDS_PER_TICK:
                waits["the tick's room for them is used (next tick)"] += 1
                continue
            line = " ".join(first["body"].split())
            updates.append(trackers.update(item_id, project["id"], f"donewhen/{hashlib.sha256(line.encode()).hexdigest()[:10]}",
                                           f"The lead added how anyone can tell this is finished: \"Done when: {line}\"", (), "", ghost=lead, done_when=line))
            self.words_added[item_id] = line
            answer(first, "words.added", ref)
        self.groom_report.append(groom_mod.words_line(counts, waits, named))

    def parts_listable(self, fields: dict, repos: list, included: dict) -> bool:
        """May an item that names these repositories be split into parts:
        two to eight of them, each a repository's name, and no public one
        among them when its subject is itself private (groom.private_subject)?"""
        if not splitparts.MIN_PARTS <= len(repos) <= splitparts.MAX_PARTS or not all(re.fullmatch(r"[A-Za-z0-9._-]{1,45}", r) for r in repos):
            return False
        public = [r for r in repos if r in included and policies.repo_public(included[r])]
        return not (public and groom_mod.private_subject(fields, lab_repos=self.lab_repos()))

    def decide_parts(self, source, plane, included: dict) -> None:
        """The lead's parts of items that name several repositories (requests
        of kind `parts`; docs/lead.md, "Grooming the backlog"), each decided
        in a step of its own, as the "Done when" lines are. For each item,
        the oldest request decides:

          * not open any more: `parts.gone`;
          * split before (a part in the Tracker ledger) or with open
            sub-items: `parts.has-parts`;
          * fewer than two `repo:` labels now: `parts.not-several`;
          * the parts fail the code's checks (agentlib/splitparts.py
            `check`: the item's own repositories, every one covered, a title
            and a "Done when" each, the ticket standard, nothing private in a
            public repository): `parts.refused`, and the item stays as it is;
          * else each part is a `file_tracker_item` (a sub-item of the item
            with one `repo:` label, its other labels and its priority) and
            the item gets one comment naming them: `parts.filed`.

        Any later request for the same item: `parts.duplicate`. The checks
        need the item's text: one not read this tick waits (no answer), as
        do those past GROOM_PARTS_PER_TICK items."""
        if source.kind != "plane" or not self.parts_requests:
            return
        doc = self.docs.get(source.kind) or {}
        updates = self.ticket_updates[source.kind]
        lead = (self.ghosts.lead if self.ghosts is not None else "") or ""
        projects = [p for p in doc.get("projects") or [] if isinstance(p, dict) and isinstance(p.get("id"), str) and plane.project(p.get("identifier"))]
        where: dict = {}
        parents: set = set()
        for project in projects:
            for raw in project.get("backlog") or []:
                if isinstance(raw, dict) and isinstance(raw.get("id"), str) and isinstance(raw.get("sequence_id"), int):
                    where.setdefault(raw["id"], (project, raw))
                    if isinstance(raw.get("parent"), int) and not isinstance(raw.get("parent"), bool):
                        parents.add((project["identifier"], raw["parent"]))
        every_listed = bool(projects) and all(isinstance(p.get("backlog"), list) and not p.get("backlog_more") for p in projects)
        counts: dict = {}
        named: dict = {}

        def answer(request: dict, rule: str, ref: str = "") -> None:
            counts[rule] = counts.get(rule, 0) + 1
            named.setdefault(rule, []).append(ref or request["key"].split("/", 1)[1][:8])
            self.lead_results.append({"request_id": request["request_id"], "outcome": "never", "rule": rule, "repo": "", "issue": 0})

        unread, no_room, unknown = ("its text was not read this tick (the next tick that reads it)", "the tick's room for them is used (next tick)",
                                    "the broker listed no backlog, so the item is not known")
        waits = {unread: 0, no_room: 0, unknown: 0}
        filed = 0
        for item_id, requests in self.parts_requests.items():
            first = requests[0]
            for request in requests[1:]:
                answer(request, "parts.duplicate")
            found = where.get(item_id)
            if found is None:
                if every_listed:
                    answer(first, "parts.gone")
                else:
                    waits[unknown] += 1
                continue
            project, raw = found
            ref = f"{project['identifier']}-{raw['sequence_id']}"
            if item_id in self.parts_filed or splitparts.split_before(item_id, self.tracker_lines) or (project["identifier"], raw["sequence_id"]) in parents:
                answer(first, "parts.has-parts", ref)
                continue
            labels = [str(label) for label in raw.get("labels") or []]
            repos = splitparts.repos_of(labels)
            if len(repos) < splitparts.MIN_PARTS:
                answer(first, "parts.not-several", ref)
                continue
            if not isinstance(raw.get("description_html"), str):
                waits[unread] += 1
                continue
            name = str(raw.get("name") or "")[:trackers.MAX_NAME_CHARS]
            fields = groom_mod.parse_text(name, raw["description_html"], self.lab_repos())
            public = {r for r in repos if r in included and policies.repo_public(included[r])}
            parts, why = splitparts.check(first["body"], repos, fields, public,
                                          lambda title, text: groom_mod.private_subject({"title": title, "what": text}, lab_repos=self.lab_repos())
                                          or publicguard.find(self.cfg, title, text, private_repos=self.private_names()))
            row = {"id": item_id, "ref": ref, "project": project["identifier"], "name": name, "labels": labels, "priority": raw.get("priority")}
            made = splitparts.items(row, parts, fields) if parts else []
            if not why and len(made) != len(parts):
                why = "a part would not be of the tracker's shape"
            if why:
                answer(first, "parts.refused", f"{ref}: {why}")
                self.warnings.append(f"{ref}: the lead's parts were refused ({why})")
                continue
            if filed >= GROOM_PARTS_PER_TICK:
                waits[no_room] += 1
                continue
            for part, item in zip(parts, made):
                self.act("file_tracker_item", f"the lead split {ref}, which names several repositories: its part for {part['repo']}", kind=source.kind,
                         source=trackeritems.PART_SOURCE, item=item, repo=self.control, number=0)
            updates.append(trackers.update(item_id, project["id"], f"split/{item_id}", splitparts.comment(parts), (), "", ghost=lead))
            self.parts_filed.add(item_id)
            filed += 1
            answer(first, "parts.filed", f"{ref} into {len(parts)}")
        self.groom_report.append(splitparts.line(counts, waits, named))

    def close_split_parents(self, source, plane, latest: dict) -> None:
        """An item the lead split is closed once every part it filed is Done
        (docs/lead.md, "Grooming the backlog"). Its parts are the Tracker
        ledger's `parts/<item>/...` keys; what became of each comes from the
        broker's listing: still open (the backlog's rows that name the item
        as parent, by key) or finished or cancelled (`parts_closed`). Every
        part Completed: the item is closed with a note naming each part and
        its pull request. One still open, or not listed yet: it waits. One
        Cancelled: it stays open, said once. An open child that is not one
        of its parts: left alone. A broker that sends no `parts_closed`
        closes nothing."""
        doc = self.docs.get(source.kind) or {}
        if source.kind != "plane":
            return
        filed: dict = {}
        for line in self.tracker_lines:
            key = str(line.get("key") or "")
            if key.startswith(splitparts.PREFIX) and line.get("source") == trackeritems.PART_SOURCE and key.count("/") == 2:
                filed.setdefault(key.split("/")[1], set()).add(key)
        updates, lead = self.ticket_updates[source.kind], (self.ghosts.lead if self.ghosts is not None else "") or ""
        server = (runtime.env("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
        closed_now, cancelled, pulls = [], [], {}
        for project in doc.get("projects") or []:
            if not isinstance(project, dict) or not isinstance(project.get("parts_closed"), list) or not isinstance(project.get("backlog"), list) \
                    or plane.project(project.get("identifier")) is None:
                continue
            rows = [r for r in project["backlog"] if isinstance(r, dict) and isinstance(r.get("id"), str) and isinstance(r.get("sequence_id"), int)]
            done = [c for c in project["parts_closed"] if isinstance(c, dict) and isinstance(c.get("key"), str) and isinstance(c.get("parent"), int)]
            for row in rows:
                keys = filed.get(row["id"])
                if not keys:
                    continue
                children = [r for r in rows if r.get("parent") == row["sequence_id"]]
                if any(r.get("key") not in keys for r in children):
                    continue                    # a child that is not one of its parts: left alone
                closed = {c["key"]: c for c in done if c["parent"] == row["sequence_id"] and c["key"] in keys}
                if children or set(closed) != keys:
                    continue                    # a part still open, or not listed yet: it waits
                ref = f"{project['identifier']}-{row['sequence_id']}"
                dropped = sorted(c["ref"] for c in closed.values() if c.get("group") != "completed")
                if dropped:
                    cancelled.append(ref)
                    updates.append(trackers.update(row["id"], project["id"], f"partscancelled/{row['id']}",
                                                   f"Not closed by the lead: its part{'s' if len(dropped) > 1 else ''} {', '.join(dropped)} "
                                                   "was cancelled, not done, so this item is not finished. A person decides what becomes of it.",
                                                   (), "", ghost=lead))
                    continue
                said, links = [], []
                for part in sorted(closed.values(), key=lambda c: c["key"]):
                    repo, line = part["key"].rsplit("/", 1)[1], latest.get(part["id"])
                    merged = None
                    if line is not None:
                        if line["repo"] not in pulls:
                            try:
                                pulls[line["repo"]] = self.gh.closed_pulls(self.org, line["repo"])
                            except GitHubError:
                                pulls[line["repo"]] = []
                        merged = next((p for p in pulls[line["repo"]] if p.get("merged_at")
                                       and (p.get("head") or {}).get("ref") == markers.branch_for(line["issue"])), None)
                    if merged:
                        said.append(f"{part['ref']} in `{repo}`: {line['repo']}#{merged['number']}")
                        links.append({"title": f"Pull request: {line['repo']}#{merged['number']}",
                                      "url": f"{server}/{self.org}/{line['repo']}/pull/{int(merged['number'])}"})
                    else:
                        said.append(f"{part['ref']} in `{repo}`: done in {source.name}")
                states = plane.project(project["identifier"]).states
                updates.append(trackers.update(row["id"], project["id"], f"partsdone/{row['id']}",
                                               "Closed by the lead: every part of it is done. " + "; ".join(said) + ".", links[:3],
                                               states["done"] or "group:completed", ghost=lead))
                closed_now.append(ref)
        if closed_now or cancelled:
            self.groom_report.append(f"Items the lead split: {len(closed_now)} closed, every part done" + (f" ({', '.join(closed_now[:8])})" if closed_now else "")
                                     + (f"; {len(cancelled)} left open, a part cancelled ({', '.join(cancelled[:8])})" if cancelled else "") + ".")

    def groom_accepted(self, row: dict) -> bool:
        """Did the lead accept this system proposal (its key's newest Triage
        line that counts says `accept`)?"""
        key = row.get("key")
        lines = [line for line in self.triage_lines if line["key"] == key and self.lead_line_ok(line)] if key else []
        return bool(lines) and lines[-1]["decision"] == "accept"

    def groom_call(self, source, row: dict) -> str:
        """The call and line a backlog item the system filed came from
        (agentlib/thread.py `call_of`: its key in the Tracker ledger, its
        key line and the call's label still on it), or '' when it is not a
        call's ask or its text was not read this tick."""
        if not isinstance(row.get("description_html"), str) or not any(str(label).startswith("meeting:") for label in row.get("labels") or []):
            return ""
        return thread.call_of(source.text(row["description_html"]), row.get("labels"), self.call_keys()) or ""

    def groom_has_path(self, repo: str, path: str) -> bool:
        """Does `repo`'s default branch hold this file (the lead reading the
        code for an item's repository)? Its file list read once a tick, at
        most GROOM_TREES_PER_TICK repositories; one not read is no."""
        trees = self.__dict__.setdefault("_groom_trees", {})
        if repo not in trees:
            if len(trees) >= GROOM_TREES_PER_TICK:
                return False
            found = next((r for r in self.included if r["name"] == repo), None)
            try:
                trees[repo] = set(self.gh.tree_paths(self.org, repo, (found or {}).get("default_branch") or "main")) if found else set()
            except GitHubError:
                trees[repo] = set()
        return path in trees[repo] or any(p.endswith("/" + path) for p in trees[repo]) if "/" in path else False

    def on_default(self, repo: str, path: str) -> bool | None:
        """Does `repo`'s default branch hold this file? None when its file
        list could not be read this tick (the same reads as groom_has_path)."""
        trees = self.__dict__.setdefault("_groom_trees", {})
        if repo not in trees and len(trees) < GROOM_TREES_PER_TICK:
            self.groom_has_path(repo, path)
        if repo not in trees or not trees[repo]:
            return None
        return path.lstrip("/") in trees[repo]

    def groom_sized(self, name: str, number: int, item: dict) -> str:
        """Why an issue the lead's grooming promoted is already sized
        (groom.sized, from its own ticket), or '': only an issue the bot
        opened whose Plane ledger line counts and names no member (the
        lead's promotion), with policy.yml `groom` on."""
        policy = (self.ghost_policy or {}).get("policy")
        if policy is None or policy.groom is None or _login(item) != self.cfg.bot_login:
            return ""
        line = next((l for l in self.ticket_lines.get("plane", []) if l["repo"] == name and l["issue"] == number and self.lead_line_ok(l)), None)
        if line is None or line.get("by"):
            return ""
        body = str(item.get("body") or "").replace("\r\n", "\n").split("\n---\n", 1)[0]
        return groom_mod.sized(groom_mod.parse_text(item.get("title") or "", body, self.lab_repos()), policy.max_changed_lines or self.cfg.limit("max_changed_lines"))

    def groom_pulls(self, identifiers: list, state: str = "merged") -> dict:
        """{project identifier: [pull request]} from GitHub's search, newest
        first, every page up to GROOM_PULL_PAGES: the organisation's pull
        requests that name the project's identifier, merged in
        GROOM_DONE_WINDOW (`state` "merged") or open now ("open"), as
        {repo, number, title, body, merged_at, created_at}. Which items each
        one finishes is groom.claims'. A project whose search fails has none
        (said once). Before every page was read, one page of best matches was: 187
        merged in a month named the project's key and most were never seen."""
        out = {}
        since = (self.now - GROOM_DONE_WINDOW).strftime("%Y-%m-%d")
        for identifier in identifiers:
            query = (f"org:{self.org} is:pr is:merged merged:>={since} {identifier}" if state == "merged"
                     else f"org:{self.org} is:pr is:open {identifier}")
            try:
                found = self.gh.paginate("/search/issues", {"q": query, "sort": "updated", "order": "desc", "per_page": GROOM_MAX_PULLS},
                                         key="items", max_pages=GROOM_PULL_PAGES)
            except GitHubError as error:
                self.warnings.append(f"{state} pull requests naming {identifier} could not be searched ({error.status}); "
                                     + ("no item is closed as done this tick" if state == "merged" else "no item is marked in review this tick"))
                continue
            pulls = []
            for entry in found or []:
                if not isinstance(entry, dict):
                    continue
                repo = str(entry.get("repository_url") or "").rsplit("/", 1)[-1]
                merged = (entry.get("pull_request") or {}).get("merged_at")
                if repo and isinstance(entry.get("number"), int) and (isinstance(merged, str) or state == "open"):
                    pulls.append({"repo": repo, "number": entry["number"], "title": str(entry.get("title") or ""), "body": str(entry.get("body") or ""),
                                  "merged_at": merged if isinstance(merged, str) else None, "created_at": str(entry.get("created_at") or "")})
            out[identifier] = pulls
        return out

    def shipped_unlisted(self, pulls: dict, open_refs: set, ever_refs: set, every_listed: bool, states_of: dict, updates: list,
                         lead: str, server: str) -> int:
        """Items a merged pull request claims (groom.claims) that the
        broker's backlog did not list (it lists at most its cap of a
        project's open items, oldest first): each is closed by its reference
        (`ref:ACME-12`, the broker finds the item), with the same key the
        listed ones get (`done/<repo>/<pr>`), so it is said once however it
        is found, and a note.py the merge itself ran (the coordinator's gate)
        is already there. Not when the broker listed every open item (then
        an unlisted item is not open), not for an item an issue was filed
        for (its own follow says it), at most GROOM_SHIPPED_BY_REF a tick,
        newest merge first. Returns how many were sent."""
        if every_listed:
            return 0
        sent = 0
        seen: set = set()
        for identifier, found in sorted(pulls.items()):
            for pull in sorted(found, key=lambda p: str(p.get("merged_at") or ""), reverse=True):
                for ref in groom_mod.claims(pull.get("title") or "", pull.get("body") or ""):
                    if not ref.startswith(identifier + "-") or ref in open_refs or ref in ever_refs or ref in seen:
                        continue
                    if sent >= GROOM_SHIPPED_BY_REF:
                        return sent
                    seen.add(ref)
                    sent += 1
                    delivered = trackers.receipt_summary(pull.get("body") or "") or prompts.one_line(pull.get("title") or "", 200)
                    updates.append(trackers.update(
                        f"ref:{ref}", identifier, f"done/{pull['repo']}/{pull['number']}",
                        f"Closed by the lead: {pull['repo']}#{pull['number']} was merged on {str(pull.get('merged_at') or '')[:10]} and says it "
                        f"finishes this item. What it delivered: {delivered}",
                        [{"title": f"Pull request: {pull['repo']}#{pull['number']}", "url": f"{server}/{self.org}/{pull['repo']}/pull/{int(pull['number'])}"}],
                        (states_of.get(identifier) or {}).get("done") or "group:completed", ghost=lead))
        return sent

    def refuse_choice(self, choice: dict, word: str, **names) -> None:
        self.choice_outcomes.append({"choice_id": choice["choice_id"], "state": "refused", "line": choices_mod.LINES[word].format(**names)})

    def handle_choices(self) -> None:
        """The choices people made on cards (docs/sessions.md, "Choices"),
        each decided once: carried out by Act (`choice`), or refused with a
        plain line the card shows (`choice_outcomes`). A choice whose ledger
        line exists was carried out by an earlier tick that did not get to
        tell the store: its line's outcome is sent again."""
        done = {line["id"]: line for line in getattr(self, "choice_lines", [])}
        jobs = {s.id: s for s in self.schedule_list}
        for choice in self.choices:
            cid, kind = choice["choice_id"], choice["choice"]
            if kind in choices_mod.EDIT_KINDS:
                # A change to a job from the Schedules screen: made as a pull
                # request here and merged on this choice (Act `edit_schedule`);
                # once its line is written, said again with its pull request.
                detail = choice.get("detail")
                if cid in done:
                    self.choice_outcomes.append({"choice_id": cid, "state": "done", "line": done[cid]["line"],
                                                 **({"url": done[cid]["url"]} if done[cid].get("url") else {})})
                elif not getattr(self.cfg, "sessions_schedule_edits", False):
                    self.refuse_choice(choice, "edits_off")
                elif kind == "add_job":
                    # A new job from a template: the template's file in this
                    # repository's templates/schedules/ (agentlib/scheduledraft.py).
                    if not detail or detail.get("new_id") != choice.get("target") or not scheduledraft_mod.template_text(detail.get("template") or ""):
                        self.refuse_choice(choice, "template_gone")
                    else:
                        self.act("edit_schedule", f"an owner added {detail['new_id']} from a template on the Schedules screen", choice_id=cid,
                                 kind=kind, detail=detail, name=detail.get("name") or detail["new_id"],
                                 at=markers.iso(choice["at"]) if choice.get("at") else None)
                elif not detail or detail["job"] != choice.get("target") or detail["job"] not in jobs:
                    self.refuse_choice(choice, "job_gone")
                else:
                    self.act("edit_schedule", f"an owner chose `{kind}` for {detail['job']} on the Schedules screen", choice_id=cid, kind=kind,
                             detail=detail, name=jobs[detail["job"]].name, at=markers.iso(choice["at"]) if choice.get("at") else None)
                continue
            if cid in done and kind in choices_mod.ITEM_KINDS:
                # Decided by the tracker: asked again (keyed, the broker
                # checks the item again) and said only from its answer.
                line = done[cid]
                project = line["repo"].rsplit("-", 1)[0]
                self.ticket_updates.setdefault("plane", []).append(trackers.update(
                    f"ref:{line['repo']}", project, f"choice/{cid}", choices_mod.tracker_words(kind, line.get("brief")), (),
                    "group:cancelled" if kind == "decline" else "", ghost=(self.ghosts.lead if self.ghosts is not None else "") or "", lane="none",
                    intake=kind))
                self.choice_outcomes.append({"choice_id": cid, "state": "tracker", "line": line["line"]})
                continue
            if cid in done:
                self.choice_outcomes.append({"choice_id": cid, "state": "done", "line": done[cid]["line"]})
                continue
            if kind in choices_mod.JOB_KINDS:
                job = jobs.get(choice.get("target") or "")
                if job is None:
                    self.refuse_choice(choice, "job_gone")
                elif kind in ("pause_job", "resume_job"):
                    self.act("choice", f"an owner chose `{kind}` on its card", repo=self.control, issue=0, choice_id=cid, kind=kind, target=job.id,
                             line=choices_mod.LINES[kind].format(job=job.name))
                continue      # run_again: decided with the schedules (handle_schedules)
            if kind in choices_mod.ITEM_KINDS:
                ref = choice.get("target") or ""
                project = ref.rsplit("-", 1)[0] if "-" in ref else ""
                settings = trackers.by_kind("plane").settings(self.cfg)
                if settings is None or project not in {p.identifier for p in settings.projects}:
                    self.refuse_choice(choice, "no_ticket")
                    continue
                words = "decline" if kind == "decline" and choice.get("brief") else ("decline_plain" if kind == "decline" else "accept")
                self.act("choice", f"an owner chose `{kind}` on its card", repo=self.control, issue=0, choice_id=cid, kind=kind, target=ref,
                         brief=choice.get("brief"), project=project, lead=(self.ghosts.lead if self.ghosts is not None else "") or "",
                         line=choices_mod.LINES[words].format(ref=ref))
                continue
            found = choices_mod.issue_of(choice["issue"], self.org)
            if found is None:
                self.choice_outcomes.append({"choice_id": cid, "state": "refused", "line": choices_mod.LINES["no_ticket"]})
                continue
            repo, number = found
            if repo not in self.included_names():
                self.choice_outcomes.append({"choice_id": cid, "state": "refused", "line": choices_mod.LINES["not_ours"]})
                continue
            item = self.open_issues.get(repo, {}).get(number)
            if item is None:
                self.choice_outcomes.append({"choice_id": cid, "state": "refused", "line": choices_mod.LINES["closed"]})
                continue
            labels = _labels(item)
            if kind in choices_mod.ORDER_KINDS:
                # An owner's order (docs/sessions.md, "Orders"): the tick's
                # part is the start label (stop) or the pause line (pause,
                # resume); a run that is working does its own part.
                self.act("choice", f"an owner ordered `{kind}`", repo=repo, issue=number, choice_id=cid, kind=kind, labels=labels,
                         line=choices_mod.LINES[kind])
                continue
            if kind in choices_mod.RETRIES and not {self.cfg.label("stuck"), self.cfg.label("blocked")} & set(labels):
                self.choice_outcomes.append({"choice_id": cid, "state": "refused", "line": choices_mod.LINES["not_stuck"]})
                continue
            if kind == "handoff" and not self.cfg.coordinator():
                self.choice_outcomes.append({"choice_id": cid, "state": "refused", "line": choices_mod.LINES["no_coordinator"]})
                continue
            self.act("choice", f"an owner chose `{kind}` on its card", repo=repo, issue=number, choice_id=cid, kind=kind, brief=choice.get("brief"),
                     labels=sorted(labels), coordinator=self.cfg.coordinator() if kind == "handoff" else "")

    def owner_cards(self) -> list:
        """What it is, why it is the owner's and what was checked, for each
        ticket the system filed in a tracker in the last 30 days, read back
        from its own Tracker ledger line (the ticket's person-facing
        sections; docs/ticket-style.md), matched in the store by project and
        title. Never a pick: the card says "no pick" unless a rule gives one."""
        policy = self.ghost_policy.get("policy")
        out = []
        for line in self.tracker_lines:
            if line.get("kind") != "plane" or self.now - line["at"] > timedelta(days=30):
                continue
            item = line["item"]
            words = groom_mod.card_words(item.get("title") or "", item.get("text") or "", policy)
            if words is None:
                continue
            out.append({"project": item.get("project"), "title": prompts.one_line(item.get("title") or "", 120), **words})
            if len(out) >= 200:
                break
        return out

    def learning_report(self) -> dict | None:
        """policy.yml `learning` as the lead reads it from the feed, or None."""
        policy = self.ghost_policy.get("policy")
        found = getattr(policy, "learning", None)
        if found is None:
            return None
        return {"enabled": found.enabled, "min_answers": found.min_answers, "agreement_percent": found.agreement_percent}

    def triage_report(self) -> dict | None:
        """Whose each open ticket the system has stopped on is to decide
        (agentlib/triage.py `stuck_lane`): `repo#issue` -> {lane, why}, for
        the status feed and the session store (`owner_level`). The owner's
        when it is his kind of decision (its kind from the Lead or Ghost
        tickets ledger, its title), else the coordinator's. None without a
        `triage:` block in policy.yml: everything stays the owner's."""
        policy = self.ghost_policy.get("policy")
        if policy is None or policy.triage is None:
            return None
        out = {}
        for seen in self.seen:
            issue = (self.pull_facts.get((seen["repo"], seen["number"])) or {}).get("issue") if seen["pull"] else seen["number"]
            if not issue or f"{seen['repo']}#{issue}" in out:
                continue
            kinds = [((line.get("scope") or {}).get("kind")) for line in self.lead_lines if line["repo"] == seen["repo"] and line["issue"] == issue]
            kinds += [line["block"]["kind"] for line in self.ghost_lines if line["repo"] == seen["repo"] and line["issue"] == issue]
            kind = next((k for k in kinds if isinstance(k, str) and k), "")
            title = (self.open_issues.get(seen["repo"], {}).get(issue) or {}).get("title") or seen["title"]
            lane, why = triage.stuck_lane(policy, kind, title, seen["repo"])
            kept = self.keep_latest().get(f"{seen['repo']}#{issue}") if self.keep_lines else None
            if kept and kept["verdict"] == "agent" and lane == triage.OWNER:
                # The card keeper handed it on (docs/lead.md, "Keeping the cards true").
                lane, why = triage.COORDINATOR, kept["line"]
            out[f"{seen['repo']}#{issue}"] = {"lane": lane, "why": why}
        return out

    def included_names(self) -> set:
        return {r["name"] for r in self.included}

    def drop_unlandable(self) -> None:
        """An update the broker could not land (its item not found by the key
        it was created with) was reported once and is dropped (broker.py
        `unlandable`): not sent again, and a standing warning on every
        screen until it expires, so someone sees it."""
        for kind, updates in self.ticket_updates.items():
            held = [u for u in ((self.docs.get(kind) or {}).get("unlandable") or []) if isinstance(u, dict)]
            gone = {(u.get("item"), u.get("key")) for u in held}
            if not gone:
                continue
            self.ticket_updates[kind] = [u for u in updates if (u.get("item"), u.get("key")) not in gone]
            for u in held[:10]:
                self.warnings.append(f"{kind}: an update could not reach its item ({prompts.one_line(str(u.get('item')), 80)}, "
                                     f"{prompts.one_line(str(u.get('key')), 80)}: {prompts.one_line(str(u.get('why')), 40)}); it is no longer sent")

    def owner_asks_overdue(self, rows: list, overdue: dict, ask_why: dict, past_caps: set, promoted: set, updates: list, lead: str,
                           room_why: str) -> None:
        """The owner's asks nobody started (docs/lead.md, "The owner's asks
        that nobody started"; agentlib/watchdog.py): each one grooming left
        in Backlog or Todo, with no issue, pull request or session, older
        than policy.yml `watchdog.owner_ask_hours`. One line each in the tick
        report, oldest first; one note on the item a day (key
        `stall/owner-ask/<date>`); and by why grooming left it: promoted past
        the caps (done above, `past_caps`), on the Waits list when only room
        holds it, said to whoever has it, or on the owner's or the
        coordinator's lane with the reason."""
        day = self.now.astimezone(self.cfg.tz).date().isoformat()
        lines = []
        for row in sorted((r for r in rows if r["id"] in overdue), key=lambda r: (-overdue[r["id"]], r["ref"])):
            hours, reason = overdue[row["id"]], ask_why.get(row["id"], "")
            if row["id"] in promoted and row["id"] not in past_caps:
                continue
            move = "promote" if row["id"] in past_caps else watchdog_mod.owner_ask_move(reason)
            if not move:
                continue
            said = groom_mod.REASON_WORDS.get(reason, "was not promoted")
            said = said if said.startswith(("it ", "its ", "someone ", "a merged ")) else f"it {said}"
            asked = f"The owner asked for this {hours} hours ago and nobody has started it (no issue, no pull request, no session)."
            lane = ""
            if move == "promote" and row["id"] in past_caps:
                what, text = "promoted now, past the day's caps", f"{asked} It is ready for a ghost, so the lead promotes it now, past the day's caps."
            elif move == "promote":
                what = f"ready for a ghost, waits for room: {room_why}"
                text = f"{asked} It is ready for a ghost and waits for room ({room_why}). It is on the tick's Waits list and in its report."
            elif move == "keep" and reason in watchdog_mod.OWNER_ASK_LEAD_FIXES:
                what = f"the lead fixes it in grooming: {said}"
                text = (f"{asked} Why it waits: {said}. The lead fixes that itself in grooming, so it stays where grooming promotes it "
                        "once it is fixed.")
            elif move == "keep":
                what = said
                text = f"{asked} Why it waits: {said}. Whoever has it: start it, or say here why it waits."
            elif move == "needs-owner":
                what, lane = f"on the owner's list: {said}", move
                text = f"{asked} Why it waits: {said}. It goes on the owner's list; no ghost takes it until he decides."
            else:
                what, lane = f"on the coordinator's list: {said}", move
                text = f"{asked} No ghost can take it as it stands: {said}. It goes on the coordinator's list until one can."
            lines.append(watchdog_mod.owner_ask_line(hours, row["ref"], row["name"], what))
            updates.append(trackers.update(row["id"], row["project_id"], f"{watchdog_mod.OWNER_ASK_KEY}{day}", text, (), "", ghost=lead, lane=lane))
            if row["id"] not in past_caps:
                named = [str(label)[5:] for label in row["labels"] if str(label).lower().startswith("repo:")]
                where = named[0] if len(named) == 1 and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", named[0]) else self.control
                self.wait(where, None, "owner-ask", f"{row['ref']}: the owner's ask, not started for {hours} h; {what}")
        self.groom_report.extend(lines[:OWNER_ASK_LINES])
        if len(lines) > OWNER_ASK_LINES:
            self.groom_report.append(f"Owner asks not started: {len(lines) - OWNER_ASK_LINES} more (the Waits list and each item's note have them).")

    def watchdog(self) -> None:
        """The watchdog (agentlib/watchdog.py): this tick's numbers, for its
        Plan cost line and the clock, and each stalled condition over this
        tick and the earlier ones, as one line in the founders' channel (a
        `keeper.notice`, once a day by its key) that says who has it. The
        shift doctor files the ticket VECTOR acts on."""
        self.watch = watchdog_mod.tick_numbers(self.waiting, self.actions, self.groom_promoted, self.groom_open, self.groom_counts,
                                               self.stuck_updated, self.now, asked=self.groom_asked, asked_reasons=self.groom_asked_counts)
        if isinstance(self.clock, plancost.Clock):
            self.clock.watch = self.watch
        self.watch_firings = watchdog_mod.evaluate([self.watch] + [t for t in self.watch_history if isinstance(t, dict)])
        day = self.now.astimezone(self.cfg.tz).date().isoformat()
        for firing in self.watch_firings:
            self.notices.append({"kind": f"watch_{firing['condition']}", "date": day, "at": markers.iso(self.now),
                                 "line": f"{firing['line']}. VECTOR has it (the shift doctor files the ticket)."[:160]})

    def report(self) -> dict:
        self.drop_unlandable()
        self.watchdog()
        # Work with no progress for `stall_hours` and who moves it next (agentlib/stallplan.py): there should be none without one.
        stalled = self.stall_report()
        # Every action that writes to a ticket's repository (WRITE_ACTIONS; CONDITIONAL_WRITE_ACTIONS below).
        write_repos = sorted({a["repo"] for a in self.actions if (a["type"] in WRITE_ACTIONS
                                                                  or (a["type"] == "choice" and a["kind"] in choices_mod.ISSUE_KINDS))
                              or (a["type"] == "size" and (a.get("comment") or a.get("unready") or a.get("close")))
                              or (a["type"] == "stall" and a.get("step") == "rerun")
                              or (a["type"] == "keep" and a["card"].get("source") == "github" and a["verdict"] in ("done", "agent"))
                              or (a["type"] == "file_lead_ticket" and a["outcome"] != "never")
                              or (a["type"] == "file_ghost_ticket" and a["outcome"] != "never" and a.get("where") == "github")})
        if any(a["type"] == "edit_schedule" for a in self.actions):
            # An owner's change from the Schedules screen is a branch, one file
            # and a pull request in the control repository, made with the App:
            # the workflow's own token may not open a pull request.
            write_repos = sorted({*write_repos, self.control})
        return {
            "generated_at": markers.iso(self.now),
            "business": self.cfg.business,
            "control_repo": f"{self.org}/{self.control}",
            "repos": {
                # The numeric id too: the session store keys a repository's
                # sessions by number, not by a name that can change.
                "included": [{"repo": r["name"], "id": r.get("id") if isinstance(r.get("id"), int) else None, "runner": self.lanes.runner(r["name"], self.cfg.is_public(r))}
                             for r in self.included],
                "excluded": self.excluded,
                # Trial repositories (`scope.trial_repos`): a ticket's own run only.
                "trial": [{"repo": r["name"], "id": r.get("id") if isinstance(r.get("id"), int) else None} for r in self.trial],
            },
            "accounts": {
                "count": self.account_count,
                "limited": {str(a): markers.iso(t) for a, t in sorted(self.limited.items())},
                # When each limited account is used again, and what the
                # latest usage line says of each account (for the feed).
                "until": {str(a): markers.iso(t) for a, t in sorted(self.limited_until.items())},
                # Of those, the accounts the broker holds (any business's report).
                **({"held": {str(a): markers.iso(t) for a, t in sorted(self.held.items())}} if self.held else {}),
                # This business's limit reports that still count, one per
                # account (its latest end), for the broker's holds
                # (scripts/lead_tick.py `holds_report`).
                "reports": self.hold_reports(),
                # When the GPT plan's limit lifts (account 0's limit lines), while
                # it has not: the store's ChatGPT plan reads benched until then.
                **({"gpt_until": markers.iso(self.gpt_until)} if self.gpt_until and self.gpt_until > self.now else {}),
                "usage": {str(a): {"window": u["window"], "utilization": u["utilization"], "resets_at": markers.iso(u["resets_at"]),
                                   # when the usage line was written: how old the reading is
                                   "as_of": markers.iso(u["written"]) if u.get("written") else None,
                                   # how much of this window went to scheduled jobs and to coding
                                   **self.usage_split(a),
                                   # the five-hour window coding fills, when a run reported it
                                   **({"five_hour": {"utilization": f["utilization"], "resets_at": markers.iso(f["resets_at"]),
                                                     "as_of": markers.iso(f["written"]) if f.get("written") else None}}
                                      if (f := self.usage_five.get(a)) and f["resets_at"] > self.now else {})}
                          for a, u in sorted(self.usage.items())},
            },
            "active_runs": {
                "work": sorted(f"{r}#{n}" for r, n in self.active_work),
                "review": sorted(f"{r}#{n}@{s[:12]}" for r, n, s in self.active_review),
                "schedule": sorted(self.active_schedules),
                # Work runs on each shell set after this tick's starts, against its runners (`runners.shells`).
                **({"shells": {s.label: f"{self.shell_busy().get(s.label, 0)}/{s.runners}" for s in self.cfg.shell_sets}} if self.cfg.shell_sets else {}),
            },
            "actions": self.actions,
            "waiting": self.waiting,
            "trial_waiting": self.trial_waiting,
            "schedules": self.schedule_report,
            # Requests of the lead that needed no action this tick (decided
            # before); the tick tells the broker with the ones it carried out.
            "lead_results": self.lead_results,
            "desk_results": self.desk_results,
            "event_results": self.event_results,
            # The items whose "Done when" the lead is asked to write (the
            # status feed's `for_words`; docs/lead.md, "Grooming the backlog").
            "groom_words": self.groom_words,
            # The items that name several repositories, which the lead splits
            # into parts (the status feed's `for_parts`).
            "groom_parts": self.groom_parts,
            # What the grooming and the lead's "Done when" lines did, or why
            # they did not run: one line each, printed by scripts/plan.py.
            "groom_report": self.groom_report + self.waiting_lines() + self.stall_words(stalled),
            # Why the ready tickets did not start (`ready_held`): the log, the
            # summary and the Status issue say it in one line.
            "ready_held": self.ready_held(),
            # The work slots and the runs on each runner set, for the
            # session store's fleet row (docs/sessions.md, "The fleet").
            "fleet": self.fleet_report(),
            # The coordinator's lane by what it waits on (`waits-on:` lines that
            # do not hold yet), oldest first, for the daily digest.
            "waiting_on": sorted(self.waiting_on, key=lambda w: str(w.get("created_at") or "")),
            # What the tick handed back to the ghosts and closed by itself on
            # the coordinator's lane (the day's line counts them).
            "lane_by_itself": self.lane_by_itself(),
            # The choices on cards this tick refused, or carried out before
            # without telling the store (scripts/tickets_tick.py `report`).
            "choice_outcomes": self.choice_outcomes,
            # What the tick tells each tracker this tick about the items
            # ghosts took or refused (docs/tickets.md), `<kind>_updates` and
            # `<kind>_notes`: `plane_updates`, `linear_updates`, ... Act adds
            # what it filed.
            **{f"{kind}_{part}": by_kind[kind] for part, by_kind in (("updates", self.ticket_updates), ("notes", self.ticket_notes),
                                                                    ("ghosts", self.ticket_ghosts), ("refs", self.ticket_refs))
               for kind in by_kind},
            "write_repos": write_repos,
            # The items the tick sends to the tracker again this tick (the
            # Tracker ledger's recent lines; scripts/tickets_tick.py `create`),
            # and what it left alone and why.
            "tracker_resend": self.tracker_resend,
            "tracker_notes": self.tracker_notes,
            # The tickets the ghosts proposed that were left alone this tick, and why.
            "ghost_notes": self.ghost_notes,
            # Messages between ghosts: the notes for the receivers'
            # session-store mailboxes (scripts/tickets_tick.py sends them,
            # each key once), and the ones left alone and why.
            "message_notes": self.message_notes_out,
            "message_skips": self.message_skips,
            # Who wears each issue's session (agentlib/ghosts.py), for the
            # status feed and the session store; display data.
            "ghosts": self.ghosts_report(),
            # Whose each open ticket is to decide when it needs a person
            # (agentlib/triage.py), for the feed's `owner_level`; display.
            "triage": self.triage_report(),
            # The lead's learning of the owner's answers (policy.yml
            # `learning`), for the status feed it reads; null without the block.
            "learning": self.learning_report(),
            # The card words of the proposals the system filed in the tracker
            # (docs/sessions.md, "Cards"), from its own Tracker ledger, for
            # the owner's Needs you: display only.
            "owner_cards": self.owner_cards(),
            # The routine proposals that wait for the lead's decision
            # (docs/lead.md, "Triage"), for the status feed it reads.
            "lead_queue": self.lead_queue,
            # The tickets the lead is asked to check for size (docs/how-it-works.md,
            # "The size check"), for the status feed it reads.
            "size_queue": self.size_queue,
            # The cards the lead is asked to read again (docs/lead.md,
            # "Keeping the cards true"), for the status feed it reads, and each
            # card's newest Keeper line, for the feed's words on the card.
            "keeper_queue": self.keeper_queue,
            "notices": self.notices,
            "watch": self.watch, "watch_firings": self.watch_firings,
            # The stopped tickets the lead is offered (docs/lead.md, "Moving
            # stopped work on"), for the status feed's `for_unstick`, and its
            # moves of the day and what it gave up on (the founders' brief).
            "unstick_queue": self.unstick_queue,
            "unstick": self.unstick_report(),
            # Every ghost pull request and worked ticket with no progress for `stall_hours`, its step and who moves it next.
            "stalled": stalled,
            # Its moves of the last three days, for the session store (scripts/session_tick.py:
            # each a `decision.recorded` in the ticket's own session).
            "unstick_lines": [{"card": l["card"], "move": l["move"], "reset": l["reset"], "why": l["why"], "run": l["run"], "at": markers.iso(l["at"]),
                               # For the channel posts (agentlib/workposts.py): which family a hand-off went to, and the stop's class.
                               "writer": l.get("writer") or "", "class": l.get("class") or "", "request": l.get("request") or "",
                               # A hand-off's new ghost and the one it leaves (docs/ghosts.md, "A hand-off").
                               "ghost": l.get("ghost") or "", "from_ghost": l.get("from_ghost") or ""}
                              for l in self.unstick_ok() if self.now - l["at"] < timedelta(days=3)],
            # The messages between ghosts sent in the last three days, for the line channels (agentlib/workposts.py).
            "ghost_messages": [{"key": l["key"], "from": l["block"].get("from", ""), "to": l["block"].get("to", ""), "about": l["block"].get("about", ""),
                                "target": l["block"].get("target", ""), "kind": l["block"].get("kind", ""), "text": l["block"].get("text", ""),
                                "at": markers.iso(l["at"])}
                               for l in self.message_lines if l.get("outcome") == "send" and self.now - l["at"] < timedelta(days=3)
                               and self.lead_line_ok(l)],
            # What each open ticket waits on, is part of (docs/sessions.md, "Card edges"), from its own text and its split.
            "card_edges": self.card_edges(),
            "triage_decisions": self.triage_decisions,
            # The Keeper ledger's lines of the last three days, for the session
            # store (scripts/session_tick.py: each a `keeper.verdict`).
            "keeper_lines": [{"card": line["card"], "verdict": line["verdict"], "by": line["by"], "evidence": line["evidence"], "lane": line["lane"],
                              "line": line["line"], "run": line["run"], "at": markers.iso(line["at"])}
                             for line in self.keep_lines if self.now - line["at"] < timedelta(days=3) and self.lead_line_ok(line)],
            # The owner's-lane rule is on (docs/lead.md, "The owner's lane"): the
            # feed says whose a failed scheduled run is.
            "owner_lane": getattr(self.ghost_policy.get("policy") or (self.lead or {}).get("policy"), "owner_lane", None) is not None,
            "keeper": {card: {"verdict": line["verdict"], "by": line["by"], "evidence": line["evidence"], "lane": line["lane"], "line": line["line"],
                              "at": markers.iso(line["at"])}
                       for card, line in self.keep_latest().items() if self.now - line["at"] < timedelta(days=30)} if self.keep_lines else {},
            "warnings": self.warnings,
        }

    def run(self) -> dict:
        # Each phase is timed by its name here (agentlib/plancost.py): the
        # same calls in the same order as without the clock.
        clock = self.clock
        with clock.phase("load_runs"):
            self.load_runs()
        with clock.phase("load_repos"):
            self.load_repos()
        try:
            with clock.phase("load_ledgers"):
                self.load_ledgers()
        except LedgerError as error:
            # Fail closed: without the ledgers nothing is known about starts,
            # verdicts or limits, so nothing is started, merged or cleared.
            self.warnings.append(f"LEDGERS UNREADABLE ({error}): nothing was started, reviewed or merged this tick")
            with clock.phase("report"):
                return self.report()

        issue_candidates: list = []
        pulls: list = []
        issues: list = []
        with clock.phase("index_size_requests"):
            self.index_size_requests()
        with clock.phase("open_items"):
            for repo in (*self.included, *self.trial):
                trial = repo in self.trial
                try:
                    items = self.gh.open_items(self.org, repo["name"])
                except GitHubError as error:
                    self.warnings.append(f"{repo['name']}: could not list issues ({error.status} {error.message})")
                    self.unlisted.add(repo["name"])
                    continue
                self.open_issues[repo["name"]] = {item["number"]: item for item in items if "pull_request" not in item}
                for item in items:
                    labels = _labels(item)
                    self.remember(repo, item, labels)
                    if "pull_request" in item:
                        # Only a pull request the bot opened is the agents'.
                        if _login(item) == self.cfg.bot_login:
                            pulls.append((repo, item))
                        elif trial:
                            continue                    # a trial repository: only the ghosts' own pull requests
                        elif self.cfg.label("pr") in labels:
                            try:
                                self.not_ours(repo, item)
                            except GitHubError as error:
                                self.warnings.append(f"{repo['name']}#{item['number']}: {error.status} {error.message}")
                    elif self.cfg.label("ready") in labels and trial and not any(label in TRIAL_LABELS for label in labels):
                        # A trial repository takes only a ticket a person chose a
                        # writer for: the engine never applies a `model:` label,
                        # so a ghost's or a schedule's ticket never starts there.
                        self.wait(repo["name"], item["number"], "trial", "a trial repository: it starts only with a person's model:claude, model:gpt or model:lab label")
                        try:
                            found = self.started_at(repo["name"], item["number"], self.gh.issue_events(self.org, repo["name"], item["number"]))
                        except GitHubError:
                            found = None        # not said this tick; the next one tries again
                        if found:
                            self.trial_labelled[(repo["name"], item["number"])] = (found[1], markers.epoch_of(found[1]))
                    elif self.cfg.label("ready") in labels:
                        issues.append((repo, item))
                    elif self.cfg.label("working") in labels:
                        # A working label left on an issue that is no longer ready.
                        self.stale_working(repo, item, item["number"], "0")

        # Pull requests first: finishing work beats starting more, so fix runs
        # get the free slots before new issues do.
        with clock.phase("handle_pull"):
            for repo, item in pulls:
                try:
                    self.handle_pull(repo, item)
                except GitHubError as error:
                    self.warnings.append(f"{repo['name']}#{item['number']}: {error.status} {error.message}")
        with clock.phase("handle_issue"):
            self.stop_turn(issues)
            for repo, item in issues:
                try:
                    self.handle_issue(repo, item, issue_candidates)
                except GitHubError as error:
                    self.warnings.append(f"{repo['name']}#{item['number']}: {error.status} {error.message}")
        with clock.phase("start_new_work"):
            self.start_new_work(issue_candidates)
            self.trial_notes()
        try:
            with clock.phase("split"):
                self.split_follow()
                self.split_close()
        except GitHubError as error:
            self.warnings.append(f"the size check's decisions could not be followed up ({error.status} {error.message}); next tick")
        with clock.phase("handle_schedules"):
            self.handle_schedules()
        try:
            with clock.phase("handle_lead"):
                self.handle_lead()
        except GitHubError as error:
            self.warnings.append(f"the lead's requests could not be decided ({error.status} {error.message}); they wait for the next tick")
        for source in trackers.SOURCES:
            try:
                with clock.phase("handle_tickets"):
                    self.handle_tickets(source)
            except GitHubError as error:
                self.warnings.append(f"{source.name}'s items could not be decided ({error.status} {error.message}); they wait for the next tick")
                if source.kind == "plane" and not any(line.startswith("Grooming") for line in self.groom_report):
                    self.groom_off(f"GitHub answered {error.status} while {source.name}'s items were decided")
        with clock.phase("follow_shipping"):
            self.follow_shipping()
        with clock.phase("handle_choices"):
            self.handle_choices()
        try:
            with clock.phase("ghost_tickets"):
                self.ghost_relabel()
                self.handle_desk_tickets()
                self.handle_event_tickets()
                self.handle_ghost_tickets()
                self.announce_held_starts()
                self.announce_triage()
                self.recheck_lanes()
                self.announce_lanes()
                self.triage_queue()
        except GitHubError as error:
            self.warnings.append(f"the tickets the ghosts proposed could not be decided ({error.status} {error.message}); they wait for the next tick")
        try:
            with clock.phase("handle_ghost_messages"):
                self.handle_ghost_messages()
        except GitHubError as error:
            self.warnings.append(f"the messages between ghosts could not be decided ({error.status} {error.message}); they wait for the next tick")
        try:
            with clock.phase("handle_tracker_items"):
                self.handle_tracker_items()
        except GitHubError as error:
            self.warnings.append(f"the items for the tracker could not be decided ({error.status} {error.message}); they wait for the next tick")
        try:
            with clock.phase("handle_admin_proposals"):
                self.handle_admin_proposals()
        except GitHubError as error:
            self.warnings.append(f"the admin proposals could not be decided ({error.status} {error.message}); they wait for the next tick")
        try:
            with clock.phase("handle_acts"):
                self.handle_acts()
        except GitHubError as error:
            self.warnings.append(f"the acts could not be decided ({error.status} {error.message}); they wait for the next tick")
        try:
            with clock.phase("handle_keep"):
                self.handle_keep()
        except GitHubError as error:
            self.warnings.append(f"the owner's cards could not be kept ({error.status} {error.message}); they wait for the next tick")
        try:
            with clock.phase("handle_unstick"):
                self.handle_unstick()
        except GitHubError as error:
            self.warnings.append(f"the lead's moves on stopped tickets could not be decided ({error.status} {error.message}); next tick")
        try:
            with clock.phase("person_merges"):
                self.person_merges()
        except GitHubError as error:
            self.warnings.append(f"merges by a person could not be looked for ({error.status} {error.message}); the next tick looks again")

        with clock.phase("report"):
            return self.report()


def build_plan(cfg: Config, gh, now: datetime, account_count: int, schedule_list=(), facts=None, lead: dict | None = None, plane: dict | None = None,
               tickets: dict | None = None, ghosts: "ghosts_mod.Registry | None" = None, ghost_policy: dict | None = None, choices: dict | None = None,
               lanes: "lanes_mod.Lanes | None" = None, desk: dict | None = None, events: dict | None = None, lead_seen: dict | None = None,
               clock: "plancost.Clock | None" = None, questions: dict | None = None, outage: str = "", watch_history: list | None = None,
               ledgers_store: dict | None = None, event_tickets: dict | None = None, holds: dict | None = None) -> dict:
    """`facts`, when given, is called with the planner once it has decided;
    what it returns goes into the plan under `status`. That is the status
    feed's part of a tick (agentlib/feed.py `collect`): it reads, it decides
    nothing, and no action depends on it.

    `lead` is what the tick fetched from the account broker and what decides
    it: {requests, policy, policy_error, autostart}. Left out: no request.

    `plane` is the document the tick fetched from the account broker: the
    ready Plane work items (docs/plane.md). Left out: none could be fetched
    (what ghosts already took is still followed back to Plane). `tickets`
    is the same for every ticket source, by kind ({"plane": ...,
    "linear": ...}; docs/tickets.md).

    `ghosts` is the identity index and ghosts.yml (agentlib/ghosts.py
    `load`): who wears each session, written into the start lines. Left
    out: no ghosts (display data; nothing is decided differently).

    `ghost_policy` is what decides whether a ticket a ghost filed starts by
    itself: {policy (policy.yml, or None), autostart (LEAD_AUTOSTART)}.
    Left out: every ghost's ticket is a proposal.

    `lanes` is which lane each run asks for (agentlib/lanes.py `load`: the
    variable AGENT_LANE_AMD64 and projects.yml's `arch`). Left out: the lanes
    of business.yml alone, as before AGENT_LANE_AMD64 existed.

    `clock` (agentlib/plancost.py) times and counts each phase for the
    plan's cost line; it changes nothing the planner decides. Left out:
    nothing is timed."""
    planner = _Planner(cfg, gh, now, account_count, schedule_list, lead, plane, tickets, ghosts, ghost_policy, choices, lanes, desk, events, questions)
    # When the business's lead last read its feed (scripts/plan.py
    # `lead_seen_inputs`): the size check does not wait for a lead nobody
    # has heard from (agentlib/sizeplan.py `lead_away`).
    planner.lead_seen = lead_seen
    # The account broker's holds on Claude accounts ({account: until}; scripts/plan.py `account_holds`).
    planner.holds_in = holds if isinstance(holds, dict) else None
    # The event bus's tickets for alerts (scripts/lead_tick.py fetch; broker/eventtickets.py).
    planner.event_in = event_tickets if isinstance(event_tickets, dict) else None
    # The earlier ticks' watch numbers, newest first (their Plan cost lines; agentlib/watchdog.py).
    planner.watch_history = [t for t in (watch_history or []) if isinstance(t, dict)]
    # GitHub itself down (agentlib/ghstatus.py): starts paused, nothing marked stale or stuck.
    planner.outage = outage
    # The ledgers' lines from the session store, by ledger (runs, reviews,
    # accounts), as the tick fetched them (scripts/ledgers_fetch.py),
    # or None: each read from GitHub.
    planner.ledgers_store = ledgers_store if isinstance(ledgers_store, dict) else None
    if clock is not None:
        planner.clock = clock
    plan = planner.run()
    if outage:
        plan["outage"] = outage
    if facts is not None:
        with planner.clock.phase("facts"):
            plan["status"] = facts(planner)
    return plan
