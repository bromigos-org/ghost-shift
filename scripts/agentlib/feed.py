"""The status feed: what the fleet is doing, as one JSON document.

Every screen shows this document and nothing else: the `Status` issue on a
phone, `scripts/status.py` in a terminal, later a board. docs/status-feed.md
is its reference: every field, and what a change of `schema` means.

Three parts, split by which token can see what:

  collect()  In the plan step, with the organisation's read-only token: the
             titles of the open items the planner looked at (a schedule's
             tickets that wait for a yes among them), why and since when an
             item needs a person, the agents' pull requests that were merged
             in the last seven days, and what the run records on those items
             say (account, turns, time). It goes into the plan under
             `status`.
  build()    In the tick's last step, with the workflow's own token, which
             reaches this repository only: the runs in progress, the run and
             review ledgers, the schedules' runs and digests. With the plan
             that makes the feed.
  publish()  Writes the feed into the `Status` issue here, when it changed
             or the issue's copy is an hour old.

The words every screen shows are made here too, once, so that no screen maps
anything: each work item's `lane` and `phrase`, the lanes' order and titles,
and the `headline` ("the words every screen uses", below).

Nothing here decides anything, and the planner never reads the feed back.
A part that cannot be read is left out and named in `warnings`; the feed is
written all the same.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import config as config_mod, companyrules, decisions as decisions_mod, miniyaml, standing as standing_mod, feedtext, ledgerread, goals as goals_mod, markers, mergequeue, outsidelane, ownermerge, planner as planner_mod, projecthealth, quiet, runtime, sanitizer, schedules as schedules_mod, statetable, triage, usage as usage_mod, verdict as verdict_mod
from .config import Config, NAME_RE
from .github import ACTIONS_BOT, GitHubError
from . import dispatchstatus, forgejobs, forgestarts
from . import ticketlinks  # a ticket's or pull request's address by its home
from . import outputs, runreason
from . import sizecheck, spentplans, whole

__all__ = [
    "SCHEMA", "STATUS_TITLE", "DRIVERS", "collect", "build", "driver_of", "publish", "fit_file", "clean", "explain", "last_result", "marked_by", "explain_marked", "needs_reason", "next_time", "JOB_STEPS",
    "LANES", "LEAD_LANE", "SEP", "WAIT_RULES", "WAIT_ELSEWHERE", "FLOW_DAYS", "FLOW_MIDDLE", "FLOW_STEPS", "DONE_STATES", "DONE_WORDS", "flow_step", "done_state", "say", "working_words", "waiting_words", "headline", "run_record", "held_note",
]

SCHEMA = 1
STATUS_TITLE = "Status"
# `driver`: what started the tick that wrote the feed.
DRIVERS = ("heartbeat", "schedule", "event")
# What scripts/wake_tick.py says when a review or a run that ended woke the tick.
EVENT_WAKES = ("review", "work")
# Failed scheduled runs whose reason a tick reads (two calls each: the run's
# jobs and the failed job's error lines; agentlib/runreason.py).
MAX_REASON_READS = 4
# The feed's own independent reads at once (`read_together`): as many as Plan asks ahead (agentlib/readahead.py).
READS_AT_ONCE = 4
STATUS_BODY_LIMIT = 16000          # the Status issue is a summary: a quarter of GitHub's 65536, whatever the feed's size
WINDOW = timedelta(days=7)         # `recent`, and the second window of `counts`
REFRESH = timedelta(minutes=55)    # an unchanged feed is written again after this: at least once an hour
STALE = timedelta(minutes=90)      # a feed older than this was not written by a running tick
RECENT = 20
STEER_WINDOW = timedelta(days=14)  # allowed actors' comments on open tickets sent as steers (`comments`)
MAX_STEERS = 200                   # of them, per tick (the newest; the log says how many more there were)
MAX_STEER_READS = 40               # tickets whose comments are read one by one in a tick, when no query held them whole
MAX_STEER_TEXT = 2000              # characters of one, as a message holds
RELEASED_WINDOW = timedelta(days=30)  # work started this recently that was taken off the ghosts without a close (`released`)
CLOSED_WINDOW = timedelta(days=30)  # issues closed without a ghost's merge whose sessions are resolved (`closed`)
CLOSED_REASONS = ("completed", "not_planned", "duplicate")
TITLE_CHARS = 200
WHY_CHARS = 300
# The tick's line on the ready tickets that did not start (`ready_held`).
READY_LINE_CHARS = 2000
MAX_EXPLAINED = 30                 # items whose "why" is read from their comments, per tick
MAX_MERGED_REPOS = 30              # repositories asked for their merged pull requests, per tick
MAX_RUN_RECORDS = 10               # merged pull requests whose run record is read from their issue, per tick
MAX_PROPOSED = 30                  # proposals listed; the rest is counted in `omitted`
# Every proposal's ticket, as `proposed_refs` (at most this many): what the session
# store's run carries for the proposals `proposed` leaves out, so its `keeper.carried`
# is complete while more than MAX_PROPOSED wait (2026-12-14: never complete for days,
# and 88 of the 96 cards on the lead's lane were tickets long closed or moved).
MAX_DECISIONS = 20                 # decisions listed; the rest is counted in `omitted`
MAX_RECORDS_LISTED = 60            # decision records in the lead's index (`records`), newest first
MAX_TICKETS = 10                   # tickets listed for a schedule's last run (schedules.MAX_MAY_FILE)
MAX_PROJECTS = 40                  # projects a rota job's health lists (the session store's own limit)
PHRASE_CHARS = 300
DIGEST_WINDOW_DAYS = 14
# "Worked on -> fully done" (ticket 1235, `flow`): the local days it counts,
# the steps of the stuck middle in the order a change meets them, and how
# many tickets each step lists (its count is always the true one).
FLOW_DAYS = 7
FLOW_MIDDLE = ("review", "merge", "pin", "roll", "publish", "check")
FLOW_STEPS = FLOW_MIDDLE + ("live",)
FLOW_LISTED = 20
# A merged change's step as the planner's shipping says it (agentlib/shipping.py STEPS, and `live`).
_SHIP_STEPS = ("pin", "roll", "publish", "check", "live")
# Where a merged card stands after the merge (`recent[]` `state`):
# `merged`, and `shipped` once the planner's Shipping says its change is live
# (its deploy, package or release confirmed, agentlib/shipping.py), never from
# the merge alone. The words each screen shows for it.
DONE_STATES = ("merged", "shipped")
DONE_WORDS = {"merged": "Merged", "shipped": "Shipped"}
# The feed's times that change with every tick although nothing happened.
VOLATILE = ("generated_at", "stale_after", "tick_url")

# The jobs of work.yml and review.yml by their `name:`, as `step` values.
# A ticket job belongs to the model job it gets the ticket for. (The ticket
# jobs exist with the account broker only; with `accounts.source:
# github-secrets` no run has one, and their names here are never met.)
JOB_STEPS = {
    "Prepare": "prepare", "Ticket (author)": "agent",
    # A run's `ledgers` job: before the start check, part of preparing.
    "Fetch the ledgers from the lab": "prepare", "Agent": "agent", "Check the commits": "verify",
    # A work run's `ledgers_publish` job: beside the review, for publish, part of it.
    "Fetch the ledgers for publish": "finish",
    # A work run's `cachelookup` job: the repository's prepared caches, before the model starts.
    "Look up the repository's caches": "agent",
    # The repository's own tests before the gate (docs/how-it-works.md): part of checking the commits.
    "Tests (sandbox, no credentials)": "verify",
    # The whole suite on the lab forge's runners before the gate (agentlib/labchecks.py): the same step.
    "Wait for the lab's checks": "verify",
    # The gate in a job of its own, its ticket job and the job that records
    # its verdict: all the review step (agents #408).
    "Ticket (review-gate)": "review", "Gate (pre-filter and gate reviewer)": "review", "Review (record the gate's verdict)": "review", "Review": "review",
    "Ticket (second-review)": "second_review", "Ticket (review)": "second_review", "Second review (Claude, no tools)": "second_review",
    # A work run's `labpr` job (control#2863): the published change's lab pull request, part of it.
    "Open the lab pull request": "finish",
    # A run's `ledgerlines` job, which runs only when a line of Runs or Accounts was kept nowhere (scripts/ledger_lost.py).
    "Ledger lines were lost": "finish",
    "Publish and record": "finish", "Write the verdict": "finish", "Wake the tick": "finish",
}

# A Plane work item's address in its web app (config.PlaneTickets.item_url).
_PLANE_URL = re.compile(r"\Ahttps://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/[a-z0-9][a-z0-9_-]{0,47}/browse/[A-Z0-9]{1,12}-[0-9]{1,9}/\Z")
# A Linear issue's address in its web app (the same, `kind: linear`).
_LINEAR_URL = re.compile(r"\Ahttps://[A-Za-z0-9.-]{1,200}(:[0-9]{1,5})?/[a-z0-9][a-z0-9_-]{0,47}/issue/[A-Z0-9]{1,12}-[0-9]{1,9}\Z")
_TRACKER_URLS = {"plane": _PLANE_URL, "linear": _LINEAR_URL}
_RESULT = re.compile(r"result: (.+?)\.(?: Labelled `| Workflow: | \[Run\]\(|$)", re.S)
# The run record scripts/work.py leaves on the issue (new work) or the pull
# request (a fix): how long it took, its turns, its account, and whether it
# ended in a pull request. Numbers only are taken from it.
_RUN_RECORD = re.compile(
    r"\AAgent run \((?:fix|new work)\) for #[0-9]{1,9}: started [0-9A-Za-z:-]{1,30}, took (?:([0-9]{1,5})m ([0-9]{1,2})s|unknown) \(limit [0-9]{1,5} min\), "
    r"turns ([0-9]{1,6}|n/a) \((?:limit [0-9]{1,6}|no turn limit: [A-Za-z0-9 ,.:-]{1,120})\), account ([0-9]{1,3})(?: \(written by GPT\))?, result: (?:pull request #([0-9]{1,9})\b)?"
)
_SHA = re.compile(r"^[0-9a-f]{40}$")
_GHOST_ID = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


# ----------------------------------------- the words every screen uses
#
# A work item has a LANE (where a screen puts it) and a PHRASE (what the
# screen says about it). Both are made here and nowhere else. A phrase is
# fixed wording, sometimes followed by `SEP` and the system's own reason
# (`why`, already cleaned). No model's words are in one beyond that reason.

LANES = (("needs_you", "Needs you"), ("lead", "With VECTOR"), ("proposed", "Proposed"), ("working", "Working"), ("waiting", "Waiting"),
         ("done", "Done"))
# What needs a person but is not the owner's to decide (triage's `owner_level`
# false: the lead's, VECTOR, or the coordinator's where the lead does not move
# stopped work). Never `needs_you`: that lane is the owner's alone (decided
# 2026-12-03, after 77 of VECTOR's stopped cards stood in it).
LEAD_LANE = "lead"
SEP = " \u00b7 "
# A working (or reviewing) label whose run already ended: the planner has not
# read its result yet (`finished_run`), so it is no lost run. Within this many
# minutes of the run's end; after that, a label still on is "No active
# workflow observed" again.
FINISHED_PHRASE = f"Workflow finished{SEP}awaiting next plan"
FINISHED_MINUTES = 45

# `working[]`: what the job a run is in is called.
_STEP_WORDS = {
    "queued": "Starting", "prepare": "Starting", "agent": "Writing", "verify": "Checking the change", "review": "Reviewing",
    "second_review": "Second review", "finish": "Opening the pull request",
}

# A work run's model job by its `name:` in work.yml: the job that runs in the
# sandbox (its `runs-on` is the shell). A run is "Writing" only while this job
# is in progress; before that it waits for a sandbox (ticket 5698, part of
# ticket 455: on 2026-12-01 two runs showed "Writing" for over an hour
# while their model jobs were on no machine).
MODEL_JOB = "Agent"
# A job's GitHub `status` once a runner has picked it up (the REST API's
# "List jobs for a workflow run"); queued, waiting, pending and requested are before.
JOB_STARTED = ("in_progress", "completed")
SANDBOX_WORDS = "Waiting for sandbox"
# Past this many minutes without a sandbox, a run is marked stranded: it
# stands out on every screen. A sandbox normally takes a few minutes; the
# shift doctor's own stranded check (doctor.STRANDED_HOURS) acts later, at 2 h.
SANDBOX_STRANDED_MINUTES = 30


def waited_words(minutes: int) -> str:
    """How long something has waited, as people read it: "12 min", "1 h 5 min"."""
    minutes = max(int(minutes), 0)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


def sandbox_words(sandbox: dict) -> str:
    """The phrase of a run whose model job waits for a sandbox: the words,
    how long it has waited, and "stranded" past SANDBOX_STRANDED_MINUTES."""
    parts = [SANDBOX_WORDS]
    if isinstance(sandbox.get("minutes"), int):
        parts.append(waited_words(sandbox["minutes"]))
    if sandbox.get("stranded"):
        parts.append("stranded")
    return SEP.join(parts)

# `waiting[]`: the planner's `wait` kinds (planner.py, every `self.wait(...)`),
# each with the reasons it is known to give. The first rule whose kind and
# pattern fit decides: (kind, the reason as a pattern or None for any other,
# lane, words, whether the reason follows the words). `{ready}` is the start
# label. A kind no rule names waits in the `waiting` lane as "Waiting" with
# its reason. tests/test_status.py holds every `wait` of the planner to this
# table and docs/status-feed.md to both.
WAIT_RULES = (
    ("queued", r"; no free work slot \(", "waiting", f"Queued{SEP}no free work slot", False),
    ("queued", r"; every sandbox it may use is taken ", "waiting", f"Queued{SEP}no free sandbox", False),
    ("queued", r"; no Claude account is free ", "waiting", f"Queued{SEP}no Claude account is free", False),
    ("queued", r"; no Claude account is configured ", "waiting", f"Queued{SEP}no Claude account is configured", False),
    ("queued", r"^ready; this tick already started ", "waiting", f"Queued{SEP}this tick started its share", False),
    ("queued", r"^could not read who wrote ", "waiting", f"Queued{SEP}trying again next tick", False),
    ("queued", None, "waiting", "Queued", True),
    ("working", re.escape(forgestarts.NO_PLACE), "waiting", "Waiting", True),
    ("review", re.escape(forgestarts.NO_PLACE), "waiting", "Waiting", True),
    ("working", re.escape(forgestarts.THERE) + "$", "working", "In progress", False),
    ("review", re.escape(forgestarts.THERE) + "$", "working", "In progress", False),
    ("working", None, "waiting", "No active workflow observed", False),
    ("review", r"^a review is in progress$", "waiting", "No active workflow observed", False),
    ("review", r"^the reviewer was unavailable; ", "waiting", "Waiting for the reviewer", False),
    ("review", r"^its reviewers' plans are out: ", "waiting", "Waiting for the reviewers' reset", True),
    ("review", None, "waiting", "Waiting", True),
    ("scope", None, "waiting", "Acceptance scope held", True),
    # What follows waits for the owner: the phrase says what he must do.
    ("untrusted", None, "needs_you", f"Not started{SEP}re-apply {{ready}} yourself", False),
    # An owner paused it with an order (docs/sessions.md, "Orders"): it waits for their resume.
    ("paused", None, "waiting", f"Paused{SEP}an owner resumes it", False),
    # Its `waits-on:` lines do not hold yet (docs/lead.md, "What a ticket
    # waits on"): it starts by itself when they do, no attempt spent.
    ("parked", None, "waiting", "Parked", True),
    # The rules are certain to refuse it (agentlib/preflight.py): held before
    # a run is spent, until a person opens the file or makes that change.
    ("needs-file", None, "needs_you", f"Needs a file opened{SEP}a comment that opens it, then re-apply {{ready}}", False),
    # It cannot pass as written (agentlib/preflight.py `cannot_pass`, 2026-12-09): a file it names is not
    # there, another repository, a check the runner cannot run. VECTOR narrows or closes it when the lead is on.
    ("cannot-pass", None, "needs_you", f"Cannot pass as written{SEP}narrow its text, then re-apply {{ready}}", False),
    # The default branch's own checks are red: a first start waits until it is green.
    ("base-red", None, "waiting", "Waits for a green default branch", True),
    # It needs a file no line opens (a workflow, the control repository's closed list, a file that
    # instructs agents): off the ghosts' queue, a builder's (decided 2026-12-02).
    ("for-builder", None, "waiting", f"For a builder{SEP}it needs a file a ghost cannot open", False),
    # It needs what the shell lacks (agentlib/envfit.py): GitHub's downloads, a GPU, a
    # device, a tool, or its last run stopped on its machine. Off the shell until the lab has it.
    ("needs-lane", None, "waiting", "Needs another lane", True),
    # A promise, a price or legal words on a public page (agentlib/publicwords.py): the lead reads them first.
    ("public-words", None, "waiting", f"Public wording{SEP}the lead reads it first", True),
    # An edit or a label on the lab forge the broker was not told of (it was away; the forge never says it again).
    ("not-told", None, "waiting", f"Changed while nobody was told{SEP}to be read again", False),
    # A lab change that needs engine code the lab's pinned image lacks (agentlib/builderprs.py `lab_engine_hold`).
    ("engine-pin", None, "waiting", "Waits for the engine's pin", True),
    # The other way round: an engine change that needs a lab change first (`waits_for_lab`).
    ("lab-live", None, "waiting", "Waits for the lab", True),
    ("lab-gone", None, "waiting", "Waits for a change that won't come", True),
    # VECTOR sent a builder's pull request in for one commit, and its head moved since (`pin_waits`).
    ("vector-pin", None, "waiting", "Waits for VECTOR to read its new commit", True),
    ("needs-split", None, "needs_you", f"Too large to start again{SEP}narrow or split its text, then re-apply {{ready}}", False),
    # Run records are missing (more work runs than starts): no founder's decision is in it (decided
    # 2026-12-03), so it is VECTOR's lane whatever triage or the Unstick say. The shift
    # doctor's `held_too_long` takes it to the coordinator past its timeout (agentlib/statetable.py).
    ("ledger", None, LEAD_LANE, f"Run records are missing{SEP}the shift doctor takes it to the coordinator", False),
    # Approved and handed to the lab forge (docs/merge-queue.md, "The lab forge's lane"): its lab PR, then one pull request.
    ("lab-pr", None, "waiting", "In the lab: the lab merge queue ships it", False),
    ("has-pr", r"^pull request #[0-9]+ is open for it$", "waiting", "Waiting on its pull request", False),
    ("has-pr", r"^pull request #[0-9]+ is open for it: shipped from the lab forge", "waiting", "Shipped from the lab: merges when its checks are green", False),
    ("has-pr", r"^pull request #[0-9]+ was merged after ", "needs_you", f"Pull request merged{SEP}close the issue, or re-apply {{ready}}", False),
    ("has-pr", r"^pull request #[0-9]+ was closed without merging after ", "needs_you", f"Pull request closed{SEP}close the issue, or re-apply {{ready}}", False),
    ("has-pr", None, "waiting", "Waiting", True),
    # Approved and green, but a draft: VECTOR's, never the owner's.
    ("merge", r"^approved and green, but it is a draft$", LEAD_LANE, f"Approved and green, but a draft{SEP}VECTOR decides: ready for review, or closed", False),
    ("merge", None, "waiting", "Waiting", True),
    # The size check (docs/how-it-works.md, "The size check").
    ("size", None, "waiting", "Size check", True),
    # A scout's experiment (agentlib/experiments.py): scored on the replay suite before it starts.
    ("experiment", r"^dropped ", "waiting", f"Experiment dropped{SEP}it scored no better on the replay suite", False),
    ("experiment", None, "waiting", f"Experiment{SEP}scored on the replay suite first", False),
    ("split", None, "waiting", "Split", True),
    # Noise: in no lane, counted in `ignored`.
    ("ignored", None, None, "Left alone", False),
    # It carries an outside lane's label and the start label (agentlib/outsidelane.py): a founder's
    # own agents take it, so no ghost starts it until a person takes one of the two off. Its outside
    # lane's card says so when the lane's tickets were listed; this is the card when they were not.
    ("outside", None, "waiting", f"Not started{SEP}it is an outside lane's ticket too: take one label off", False),
    # A trial repository's ticket without a person's `model:` label.
    ("trial", None, "waiting", f"Not started{SEP}a trial ticket starts only with a person's model: label", False),
)
# The kinds WAIT_RULES gives VECTOR's lane: `decider()` keeps them there, with or without triage.
LEAD_WAITS = tuple(sorted({kind for kind, _pattern, lane, _words, _with_why in WAIT_RULES if lane == LEAD_LANE}))
# An outside lane's card in everyday words (agentlib/outsidelane.py).
_OUTSIDE_PLAIN = "Work on this is outside the lab, with {who}: {what}."
# Kinds of the planner's `wait` that never stand in `waiting[]`: `stuck` and
# `blocked` are under `needs_person`, `checks` is under `working`, and
# `owner-ask` is a tracker item with no issue (the tick report and the Waits
# ledger have it; docs/lead.md, "The owner's asks that nobody started").
WAIT_ELSEWHERE = ("stuck", "blocked", "checks", "owner-ask")
# The start of a trial repository's card's phrase (business.yml
# `scope.trial_repos`): its cards follow their tickets like any other, and
# are never counted.
TRIAL_MARK = "Trial · "


def say(words: str, why=None) -> str:
    """A phrase: the fixed words, then the reason if there is one."""
    why = clean(why, WHY_CHARS)
    return (f"{words}{SEP}{why}" if why else words)[:PHRASE_CHARS]


def reviewer_words(cfg, engine: str, model: str) -> str:
    """Name the ledger's reviewer model; unnamed legacy seconds used Claude."""
    if engine == "second" and not model:
        return "the Claude reviewer"
    if engine not in ("gate", "second"):
        return "the reviewer"
    if not model:
        return "the gate reviewer"
    family = verdict_mod.model_family(model, getattr(cfg, "review_model_families", {}) or {})
    if family == "gpt":
        return "the review model (GPT)"
    if family == "lab" or model == getattr(cfg, "review_prefilter_model", ""):
        return "the lab's model"
    if family == "gemini":
        return "the review model (Gemini)"
    return "the review model (Claude)" if family == "claude" else f"the review model ({model})"

def working_words(stage, step=None, why=None, fix_round=None, review_round=None, sandbox=None) -> str:
    """The phrase of an entry of `working[]`. `review_round` is (n, of) when
    the running attempt is in its n-th fix round after a reviewer asked for
    changes (docs/how-it-works.md, "Fix rounds"): the words of the step,
    then "fix round n of <of>". `sandbox` is the entry's `sandbox_wait`
    when its model job has not started: "Waiting for sandbox" and how long,
    never "Writing" or "Fixing"."""
    if sandbox and stage in ("agent", "fixing"):
        words = sandbox_words(sandbox)
        if review_round:
            return say(words, f"fix round {int(review_round[0])} of {int(review_round[1])}")
        if stage == "fixing":
            return say(words, f"fixing, round {int(fix_round)}" if fix_round else "fixing")
        return words[:PHRASE_CHARS]
    if review_round and stage in ("agent", "fixing"):
        number, limit = review_round
        return say(working_words(stage, step, why), f"fix round {int(number)} of {int(limit)}")
    if stage == "fixing":
        return say("Fixing", f"round {int(fix_round)}") if fix_round else "Fixing"
    if stage == "agent":
        return _STEP_WORDS.get(step, "Working")
    if stage == "review":
        return "Second review" if step == "second_review" else "Reviewing"
    if stage == "checks":
        # "no checks yet", "no checks on this pull request although ...": none has reported.
        return "Waiting for checks" if str(why or "").startswith("no checks") else "Checks running"
    if stage == "merging":
        return "Merging"
    return "Working"


# The next step on a card that is VECTOR's, in place of the person's step its rule above gives: nobody has to comment, or to put
# a label on again that is still there (2026-12-30: a session with the lead's seat read "then re-apply agent-ready" on a ticket
# that had it, and took it for an act it lacked).
LEAD_STEPS = {
    "needs-file": "VECTOR opens it or narrows the ticket",
    "cannot-pass": "VECTOR narrows or closes it",
    "needs_split": "VECTOR narrows, splits or closes it",
    "pr_closed": "VECTOR starts it again, narrows it or closes it",
    "pr_merged": "VECTOR closes it, or narrows it to what is left",
}


def lead_step(phrase, step) -> str:
    """The card's phrase with VECTOR's step (LEAD_STEPS, by kind or wait class) in place of a person's; as it was without one."""
    words = LEAD_STEPS.get(step)
    return say(str(phrase or "").split(SEP, 1)[0], words) if words and phrase else phrase


def waiting_words(kind, why, ready: str = "agent-ready") -> tuple[str | None, str]:
    """(lane, phrase) of an entry of `waiting[]`, from the planner's kind and
    reason. The lane is None for what the system leaves alone."""
    why = str(why or "")
    for rule_kind, pattern, lane, words, with_why in WAIT_RULES:
        if rule_kind == kind and (pattern is None or re.search(pattern, why)):
            return lane, say(words.replace("{ready}", ready), why if with_why else None)
    return "waiting", say("Waiting", why)


# ------------------------------------- the plain words (docs/ticket-style.md)
#
# Beside each phrase, for people who don't know the system: `plain`, one
# sentence in everyday words, what happened and where it stands; `waiting_on`
# for a wait; `ask`, for what needs a person: the question and the choices,
# each with what it does (the choice kinds every surface draws the same). Fixed
# templates, no model's words, no rule or label names, no backticks.

def flow_step(name: str, entry: dict, shipped: dict | None = None) -> str | None:
    """Where a card stands between "worked on" and "fully done" (FLOW_STEPS),
    or None before its pull request (writing) or off that road: `review`
    while its pull request's checks run, a review or a fix round runs, or it
    waits for the reviewer; `merge` once it is approved and waits to be
    merged; then, merged, the planner's Shipping step (`shipped`: (repo, pr)
    -> step), `live` at the end."""
    if name == "working":
        if entry.get("stage") in ("checks", "review") or (entry.get("stage") == "fixing" and entry.get("pr")):
            return "review"
        return "merge" if entry.get("stage") == "merging" else None
    if name == "waiting":
        return {"review": "review", "merge": "merge"}.get(entry.get("kind"))
    if name == "recent" and entry.get("outcome") == "merged" and shipped is not None:
        return shipped.get((entry.get("repo"), entry.get("pr")))
    return None


def done_state(step: str | None) -> str:
    """A merged card's state (DONE_STATES): `shipped` only when its flow step
    is `live` (the planner's Shipping confirmed its deploy, package or release
    live), else `merged`, also when the plan said nothing of where it stands."""
    return "shipped" if step == "live" else "merged"


PLAIN_CHARS = 160
VECTOR_HAS = "VECTOR is sorting this out."
CHOICE_KINDS = ("retry", "retry_narrow", "handoff", "drop", "accept", "decline", "run_again", "pause_job", "answer")
_CHOICES = {
    "retry": ("Try again", "A ghost starts over with a fresh set of attempts."),
    "retry_narrow": ("Try again, narrower", "You say what to leave out; a ghost starts over on the smaller change."),
    "handoff": ("Hand to the coordinator", "The coordinator takes it from here and tells you what happened."),
    "drop": ("Drop it", "The ticket and its branch are closed; nothing more is tried."),
}

_PLAIN_WORKING = {
    "Starting": "A ghost is starting on it.", "Writing": "A ghost is writing the change.", "Checking the change": "The system is checking the change.",
    "Reviewing": "The reviewer is reading the change.", "Second review": "A second reviewer is reading the change.",
    "Opening the pull request": "The change is ready and its pull request is being opened.", "Waiting for checks": "Waiting for the checks to start.",
    "Checks running": "The checks are running.", "Merging": "Approved and green: it is being merged.", "Working": "A ghost is working on it.",
}

# (the planner's stuck reason as a pattern, the plain sentence with {n}, the
# choices, and the card's pick with its reason: docs/sessions.md, "Cards").
# The pick is a fixed rule of thumb for that kind of stop, never a model's.
_STUCK_RULES = (
    (r"reviewer (?:has )?turned (?:it )?down (?P<n>[0-9]+) times and it could not be narrowed",
     "Sent back {n} times by the reviewer, and the size check found no narrower ticket, so it stopped for a decision.",
     ("retry_narrow", "handoff", "drop"),
     ("handoff", "The size check could not narrow it either, so a person should decide how to cut it.")),
    (r"reviewer (?:has )?turned (?:it )?down (?P<n>[0-9]+) times|turned down (?P<m>[0-9]+) attempts",
     "Reviewed and sent back {n} times, so it stopped for a decision.", ("retry_narrow", "handoff", "drop"),
     ("retry_narrow", "The reviewer keeps finding problems in the whole change; a smaller one usually passes.")),
    (r"(?P<n>[0-9]+) of [0-9]+ starts used and no pull request|started on it (?P<m>[0-9]+) times",
     "Tried {n} times without a change that passed the checks and the reviewer.", ("retry", "handoff", "drop"),
     ("handoff", "Fresh tries didn't get to a change that passes, so a person should look before more are spent.")),
    (r"(?P<n>[0-9]+) fix rounds and a clean restart did not make it green",
     "Its checks still fail after {n} fix rounds and a clean restart.", ("retry", "handoff", "drop"),
     ("retry", "Checks that fail the same way after a clean restart are often flaky; one more fresh try is cheap.")),
    (r"labelled stuck", "Marked stuck: it needs someone to decide what happens next.", ("retry", "handoff", "drop"),
     ("handoff", "Someone marked it stuck on purpose, so a person should look before it is tried again.")),
)
_BLOCKED_PICK = ("handoff", "The ghost stopped on a question only a person can answer.")


def _sentence(text: str) -> str:
    text = " ".join(str(text or "").replace("`", "").split())
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else text + "."


def _ask(question: str, kinds, pick=None) -> dict:
    out = {"question": question, "choices": list(kinds)}
    if pick and pick[0] in out["choices"]:
        out["pick"] = {"choice": pick[0], "why": pick[1]}
    return out


def expand_ask(ask) -> dict | None:
    """An entry's `ask` with each choice spelled out, {question, choices:
    [{id, label, does, kind}]}, as the session store keeps it; None for
    anything of another shape."""
    if not isinstance(ask, dict) or not isinstance(ask.get("question"), str) or not isinstance(ask.get("choices"), list):
        return None
    out = [{"id": kind, "label": _CHOICES[kind][0], "does": _CHOICES[kind][1], "kind": kind} for kind in ask["choices"] if kind in _CHOICES]
    if not out:
        return None
    expanded = {"question": clean(ask["question"], 120), "choices": out}
    pick = ask.get("pick")
    if isinstance(pick, dict) and pick.get("choice") in [c["id"] for c in out] and isinstance(pick.get("why"), str):
        expanded["pick"] = {"choice": pick["choice"], "why": clean(pick["why"], 200)}
    return expanded


def plain_words(lane, kind=None, why=None, stage=None, step=None, phrase="", outcome=None, review_round=None, resumes=None, clock=markers.iso) -> dict:
    """{plain, waiting_on, ask} for one work item (docs/ticket-style.md,
    "Beyond tickets"): never just "Stuck", always why in one sentence and the
    next steps. `ask` is None unless a person must choose. `resumes`: when
    work queued on an account's usage resumes, as people read it ("3:40 PM",
    `resume_words`), or None when no account's reading says. `clock`: a time as
    people read it (`date_words`)."""
    why = clean(why, WHY_CHARS)
    out = {"plain": "", "waiting_on": None, "ask": None}
    if lane == "working":
        words = phrase.split(SEP)[0] if phrase else ""
        plain = _PLAIN_WORKING.get(words, "A ghost is working on it.")
        if words == SANDBOX_WORDS:
            stranded = "stranded" in phrase.split(SEP)
            plain = (f"Stranded: no sandbox has picked up its model's job in over {SANDBOX_STRANDED_MINUTES} minutes, so nothing is being written."
                     if stranded else "Its run has started, but no sandbox has picked up its model's job yet; writing starts when one does.")
        elif review_round:
            plain = f"A ghost is fixing what the reviewer asked for (round {int(review_round[0])} of {int(review_round[1])})."
        elif words == "Fixing":
            plain = "A ghost is fixing what the checks or the reviewer found."
        out["plain"] = plain
    elif lane == "waiting":
        if "no free work slot" in phrase or "no free sandbox" in phrase or "started its share" in phrase:
            out.update(plain="Queued: it starts as soon as a ghost is free.", waiting_on="free_slot")
        elif "no Claude account is free" in phrase:
            plain = (f"Waiting for the limit to reset, resumes at {resumes}." if resumes
                     else "Waiting for the limit to reset; the reset time is not known yet.")
            out.update(plain=plain, waiting_on="account_reset")
        elif "no Claude account is configured" in phrase:
            out.update(plain="Queued, but no account is set up to run it.", waiting_on="other")
        elif spentplans.waits(why):
            out.update(plain=spentplans.plain(why, clock), waiting_on="reviewer")
        elif phrase.startswith("Waiting for the reviewer"):
            out.update(plain="Waiting for the reviewer, who couldn't be reached; it tries again by itself.", waiting_on="reviewer")
        elif phrase.startswith("Waiting on its pull request"):
            out.update(plain="Its pull request is open and waiting for checks or a review.", waiting_on="reviewer")
        elif phrase.startswith("Queued"):
            out.update(plain="Queued: it starts by itself shortly.", waiting_on="free_slot")
        else:
            out.update(plain=_sentence(f"Waiting: {why}") if why else "Waiting.", waiting_on="other")
    elif lane == "needs_you" and kind in ("stuck", "blocked"):
        if kind == "blocked":
            out["plain"] = "The ghost stopped because it couldn't do this honestly; it asked a question on the ticket."
            out["ask"] = _ask("What should happen with this ticket?", ("retry", "handoff", "drop"), _BLOCKED_PICK)
        else:
            for pattern, template, kinds, pick in _STUCK_RULES:
                found = re.search(pattern, why or "")
                if found:
                    n = next((g for g in found.groups() if g), "")
                    out["plain"], out["ask"] = template.format(n=n), _ask("What should happen with this ticket?", kinds, pick)
                    break
            else:
                out["plain"] = _sentence(f"Stopped: {why}") if why else "Stopped: it needs someone to decide what happens next."
                out["ask"] = _ask("What should happen with this ticket?", ("retry", "handoff", "drop"))
    elif lane == "needs_you":
        if phrase.startswith("Not started"):
            out["plain"] = "Not started: it was handed over by someone the system can't confirm, so a member has to hand it over again."
        elif phrase.startswith("Pull request merged"):
            out["plain"] = "Its pull request was merged, but the ticket is still open."
        elif phrase.startswith("Pull request closed"):
            out["plain"] = "Its pull request was closed without merging."
        else:
            out["plain"] = _sentence(phrase.replace(SEP, ": ")) or "It needs a person."
    elif lane == LEAD_LANE:
        # A wait of WAIT_RULES in VECTOR's lane: what waits, then who moves it next.
        if phrase.startswith("Run records are missing"):
            out["plain"] = ("Its run records are missing, so it won't start again on its own. Next: the shift doctor files it for the "
                            f"coordinator after {statetable.TICKET['ledger'].hours:g} hours.")
        elif phrase.startswith("Approved and green, but a draft"):
            out["plain"] = ("Its pull request is approved and green but still a draft. Next: VECTOR decides whether it goes ready for "
                            "review (then the tick merges it) or is closed.")
        else:
            out["plain"] = "VECTOR is sorting this out. " + (_sentence(phrase.replace(SEP, ": ")) or "")
    elif lane == "proposed":
        out["plain"] = "Proposed and waiting for a decision; nothing has started."
    elif lane == "done":
        out["plain"] = "Merged." if outcome == "merged" else (_sentence(f"Closed without merging: {why}") if why else "Closed without merging.")
    out["plain"] = out["plain"][:PLAIN_CHARS]
    return out


def headline(counts: dict, merged_today) -> str:
    """One line for the top of every screen, from the lanes' counts and
    today's merges: "2 need you, 3 working, 1 waiting, 4 merged today" with
    `SEP` between the parts.
    Proposals are named when there are any; the merges are left out when
    their count is not known."""
    needs, proposed = int(counts.get("needs_you") or 0), int(counts.get("proposed") or 0)
    parts = ["Nothing needs you" if not needs else f"{needs} need{'s' if needs == 1 else ''} you"]
    # What needs a person who is not the owner (the `lead` lane, triage's
    # `owner_level` false): VECTOR has it, and the headline says so.
    others = int(counts.get(LEAD_LANE) or counts.get("others") or 0)
    if others:
        parts.append(f"{others} with VECTOR")
    if proposed:
        parts.append(f"{proposed} proposed")
    parts += [f"{int(counts.get('working') or 0)} working", f"{int(counts.get('waiting') or 0)} waiting"]
    if isinstance(merged_today, int) and not isinstance(merged_today, bool):
        parts.append(f"{merged_today} merged today")
    return SEP.join(parts)


def clean(text, limit: int) -> str:
    """Text someone else wrote, as a value of the feed: on one line, capped,
    with no invisible or control characters and no credential-shaped string.
    Nothing else is changed; each screen escapes it for itself."""
    text = sanitizer.redact_secrets(sanitizer.strip_invisible_characters(str(text if text is not None else "")))
    return " ".join(text.split())[:limit]


def resume_at(untils, named, now: datetime) -> datetime | None:
    """When work queued on an account's usage resumes: the
    earliest time a resting account is used again (the plan's
    `accounts.until`), when that account's own reading named it
    (`accounts.until_named`). None when no reading says, or when the
    earliest is the cooldown's guess: never a guessed time."""
    times = []
    for account, stamp in (untils or {}).items():
        try:
            times.append((markers.parse_time(stamp), str(account) in named))
        except (TypeError, ValueError):
            continue
    ahead = sorted(t for t in times if t[0] > now)
    if not ahead:
        return None
    first = [read for at, read in ahead if at == ahead[0][0]]
    return ahead[0][0] if all(first) else None


def resume_words(at: datetime, now: datetime, tz) -> str:
    """A resume time as people read it, in the business's time zone:
    "3:40 PM" today, "Fri 9:05 AM" another day."""
    local, today = at.astimezone(tz), now.astimezone(tz).date()
    clock = local.strftime("%I:%M %p").lstrip("0")
    return clock if local.date() == today else f"{local.strftime('%a')} {clock}"


def date_words(at: datetime, now: datetime, tz) -> str:
    """The same for a time that may be weeks away: "3:40 PM" today, "Dec 31, 4:00 PM" another day."""
    local = at.astimezone(tz)
    clock = local.strftime("%I:%M %p").lstrip("0")
    return clock if local.date() == now.astimezone(tz).date() else f"{local.strftime('%b')} {local.day}, {clock}"


def _stamp(value) -> str | None:
    """An API timestamp if it is one, else None."""
    try:
        return markers.iso(markers.parse_time(value))
    except (TypeError, ValueError):
        return None


# ------------------------------------------------- the plan step's part

# agentlib/unstick.py UNREVIEWED_WORDS (imported where it is used: unstick is read lazily here).
_UNREVIEWED_WORDS = "<!-- agent-unreviewed -->"


def explain(comments: list[dict], bot: str) -> tuple[str, str]:
    """Why an item needs a person and since when: (the reason, the time),
    from the newest comment in which the system itself said so. Those are the
    comments that end in "Needs a person: ..." (the tick's), the run record
    of a run that labelled the item (`Agent run (...) ... result: ...
    Labelled ...`), and the one that introduces an agent's "I cannot do this
    honestly" note. Only comments by the bot count. ('', '') if there is none."""
    ordered = sorted((c for c in comments if (c.get("user") or {}).get("login") == bot), key=lambda c: str(c.get("created_at") or ""))
    for comment in reversed(ordered):
        body = str(comment.get("body") or "")
        if "Needs a person" in body:
            why = body.split("\n\n", 1)[0]
        elif body.startswith(_UNREVIEWED_WORDS):
            # A pull request no reviewer could judge: the lead's, never a person's (planner `unreviewed_words`).
            why = body[len(_UNREVIEWED_WORDS):].strip().split("\n\n", 1)[0]
        elif body.startswith("The agent says this cannot be done honestly as asked"):
            # The agent's own words follow in that comment; they stay there.
            why = "the agent said it cannot be done honestly as asked; its reason is in its comment there"
        elif body.startswith("Agent run (") and " Labelled `" in body.split("\n\n", 1)[0]:
            # The run record is its first paragraph; a receipt may follow.
            match = _RESULT.search(body.split("\n\n", 1)[0])
            why = match.group(1) if match else ""
        else:
            continue
        return clean(why, WHY_CHARS), _stamp(comment.get("created_at")) or ""
    return "", ""


def run_record(comments: list[dict], bot: str, pr=None) -> dict | None:
    """What the newest run record among these comments says about its run:
    {account, turns, minutes}. With `pr`, the newest record of a run that
    ended in that pull request. Only comments by the bot count, and only
    numbers are taken from them. None if there is no such record."""
    ordered = sorted((c for c in comments if (c.get("user") or {}).get("login") == bot), key=lambda c: str(c.get("created_at") or ""))
    for comment in reversed(ordered):
        match = _RUN_RECORD.match(str(comment.get("body") or ""))
        if not match or (pr is not None and match.group(5) != str(pr)):
            continue
        minutes = round((int(match.group(1)) * 60 + int(match.group(2))) / 60, 1) if match.group(1) else None
        return {"account": int(match.group(4)), "turns": int(match.group(3)) if match.group(3).isdigit() else None, "minutes": minutes}
    return None


# A run record's first words (scripts/work.py): new work's on the issue, a fix's on its pull request.
_ANY_RECORD = re.compile(r"\AAgent run \((?:fix|new work)\) for #[0-9]{1,9}:")
# A GitHub login as an event names it (an app's with `[bot]`).
_LOGIN = re.compile(r"\A[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?\Z")


def last_result(comments: list[dict], bot: str) -> tuple[str, str]:
    """The newest run record's result, for an item `explain` finds no reason
    on: ("its last run: <result>", when it was written). At least the last
    stop message is a reason a person can act on. Only comments by the bot
    count. ('', '') if there is none."""
    ordered = sorted((c for c in comments if (c.get("user") or {}).get("login") == bot), key=lambda c: str(c.get("created_at") or ""))
    for comment in reversed(ordered):
        first = str(comment.get("body") or "").split("\n\n", 1)[0]
        match = _RESULT.search(first) if _ANY_RECORD.match(first) else None
        if match:
            return clean(f"its last run: {match.group(1)}", WHY_CHARS), _stamp(comment.get("created_at")) or ""
    return "", ""


def marked_by(events: list[dict], label: str) -> dict | None:
    """{by, at}: who put `label` on last, and when, from an item's events
    (oldest first, as GitHub lists them). None if no event says."""
    found = [e for e in events if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == label and _stamp(e.get("created_at"))]
    if not found:
        return None
    last = max(found, key=lambda e: _stamp(e.get("created_at")))
    login = str((last.get("actor") or {}).get("login") or "")
    return {"by": login if _LOGIN.match(login) else "an unknown account", "at": _stamp(last.get("created_at"))}


def explain_marked(gh, org: str, cfg, marked: list[dict], items: list[dict], warnings: list[str]) -> None:
    """Fill in `why`, `since` and `run` of each item that carries the stuck or
    the blocked label (newest first), from the comments, in this order: the
    system's own words (`explain`) on the item or, for an issue whose
    agents' pull request is open, on the pull request (a fix run writes its
    record there, and a block the reviewer raised is named only there),
    whichever is newer; the newest run record on either (`last_result`). An item none of them
    explain gets `marked` ({by, at}, `marked_by`): who put its label on, and
    when, for the feed to say so (`needs_reason`).

    The comments are read in one query per COMMENTS_BATCH; those it could not
    read whole, and the label events, at most MAX_EXPLAINED reads of their
    own each per tick (the planner's batch answers most of the events)."""
    bot, stuck, blocked = cfg.bot_login, cfg.label("stuck"), cfg.label("blocked")
    pull_of = {(i["repo"], i.get("issue")): i["number"] for i in items if i.get("pull") and i.get("bot") and i.get("issue")}

    def sources(item) -> list:
        pr = None if item.get("pull") else pull_of.get((item["repo"], item["number"]))
        return [item["number"]] + ([pr] if pr else [])

    batch = batched_comments(gh, org, [(item["repo"], n) for item in marked for n in sources(item)])
    reads = {"comments": 0, "events": 0}

    def comments_of(repo, number):
        found = batch.get((repo, number))
        if found is None:
            if reads["comments"] >= MAX_EXPLAINED:
                return None
            reads["comments"] += 1
            try:
                found = gh.comments(org, repo, number)
            except GitHubError as error:
                warnings.append(f"{repo}#{number}: its comments could not be read ({error.status}), so its reason may be missing")
                return None
        return found

    unexplained = []
    for item in marked:
        why, since, read = "", "", []
        for number in sources(item):
            found = comments_of(item["repo"], number)
            if found is None:
                continue
            if number == item["number"]:
                item["run"] = run_record(found, bot)
            read += found
            said, at = explain(found, bot)
            if said and (not why or at > since):
                why, since = said, at          # the newer of the issue's and its pull request's
        if not why and read:
            why, since = last_result(read, bot)
        item["why"], item["since"] = why, since
        if not why:
            unexplained.append(item)

    unread = 0
    for item in unexplained:
        if reads["events"] >= MAX_EXPLAINED:
            unread += 1
            continue
        reads["events"] += 1
        try:
            events = gh.issue_events(org, item["repo"], item["number"])
        except GitHubError as error:
            warnings.append(f"{item['repo']}#{item['number']}: its events could not be read ({error.status}), so who marked it is missing")
            continue
        found = marked_by(events or [], stuck if stuck in item["labels"] else blocked)
        if found:
            item["marked"] = found
            item["since"] = item["since"] or found["at"]
    if unread:
        warnings.append(f"{unread} items that need a person are listed without their reason or who marked them "
                        f"(only {MAX_EXPLAINED} are looked up on their own per tick)")


def nothing_collected(why: str) -> dict:
    """The status details of a tick that has none: `unread` says so of every repository, so nobody takes a missing card for a closed one."""
    return {"items": [], "merged": [], "merged_complete": False, "unread": ["*"], "warnings": [f"the status details could not be collected ({why})"]}


def collect(planner) -> dict:
    """What only the organisation's read token can see, for the feed. Called
    with the planner once it has decided (planner.build_plan `facts`).

    It never raises: whatever goes wrong here costs the feed some detail and
    the plan nothing."""
    try:
        return _collect(planner)
    except Exception as error:  # noqa: BLE001  (a display must never stop a tick)
        return nothing_collected(type(error).__name__)


def contains_ghost_work(gh, cfg, repo, issue, close_repo, closing_pr) -> bool:
    """Use shared commit IDs as evidence, independent of the merger's identity."""
    branch = f"agent/issue-{issue}"
    ghost_pulls = [
        pull for pull in gh.pulls_for_branch(cfg.org, repo, branch)
        if (pull.get("user") or {}).get("login") == cfg.bot_login
        and (pull.get("head") or {}).get("ref") == branch
        and ((pull.get("head") or {}).get("repo") or {}).get("full_name") == f"{cfg.org}/{repo}"
        and (repo, pull["number"]) != (close_repo, closing_pr)
    ]
    if not ghost_pulls:
        return False
    closing = {c["sha"] for c in gh.pull_commits(cfg.org, close_repo, closing_pr)}
    return any(closing.intersection(c["sha"] for c in gh.pull_commits(cfg.org, repo, pull["number"])) for pull in ghost_pulls)


def person_finished_words(from_ghost: bool) -> str:
    return "Finished by a person from the ghost's work" if from_ghost else "Finished by a person"


def _collect(planner) -> dict:
    cfg, gh, org = planner.cfg, planner.gh, planner.org
    warnings: list[str] = []
    items = []
    for seen in planner.seen:
        facts = planner.pull_facts.get((seen["repo"], seen["number"])) or {}
        items.append(dict(seen, issue=facts.get("issue"), draft=bool(facts.get("draft")), why="", since="", run=None,
                          **({"sha": head} if (head := (getattr(planner, "pull_heads", None) or {}).get((seen["repo"], seen["number"]))) else {})))

    # Why, and since when, for what carries the stuck or the blocked label
    # (`explain_marked`): every one of them, newest first. A card that needs a
    # person and does not say why is one nobody can act on (3 Dec 2026: 43 of
    # 73 had none, all past a cap of 30 items read per tick).
    marks = {cfg.label("stuck"), cfg.label("blocked")}
    marked = sorted((item for item in items if marks & set(item["labels"])), key=lambda item: item["updated_at"], reverse=True)
    explain_marked(gh, org, cfg, marked, items, warnings)

    # Merged pull requests of the agents, in the repositories where something
    # of theirs is open or was started in the window. A ticket that only
    # waits for a yes is not that: it costs no read of its own.
    since = planner.now - WINDOW
    # A trial repository's too (business.yml `scope.trial_repos`): its cards
    # follow their tickets to the end like any other, marked as a trial, and
    # stay out of every count (`_Feed.counts`).
    branches = {repo["name"]: repo.get("default_branch") for repo in (*planner.included, *getattr(planner, "trial", []))}
    filed = cfg.label("filed")
    active = {item["repo"] for item in items if item["pull"] or set(item["labels"]) - {filed, cfg.label("lead"), cfg.label("plane"), cfg.label("linear"),
                                                                                       *triage.LANE_OF_LABEL}}
    active |= {line["repo"] for line in planner.run_lines if line["at"] and line["at"] >= since}
    names = sorted(active & set(branches))
    closed_pulls = {}
    merged, complete = [], len(names) <= MAX_MERGED_REPOS
    for name in names[:MAX_MERGED_REPOS]:
        if getattr(planner, "list_cut", False) and name in planner.unlisted:
            closed_pulls[name], complete = None, False
            continue
        try:
            pulls = closed_pulls[name] = gh.closed_pulls(org, name)
        except GitHubError as error:
            closed_pulls[name] = None
            warnings.append(f"{name}: its closed pull requests could not be read ({error.status})")
            complete = False
            continue
        inside = 0
        for pull in pulls:
            head, base = pull.get("head") or {}, pull.get("base") or {}
            updated = _stamp(pull.get("updated_at"))
            inside += 1 if updated and markers.parse_time(updated) >= since else 0
            at = _stamp(pull.get("merged_at"))
            issue = markers.issue_from_branch(head.get("ref") or "")
            if not at or markers.parse_time(at) < since or issue is None:
                continue
            # The merge line opens the pull request that carries a ghost's change here from the forge: a ghost's merge too.
            opener = (pull.get("user") or {}).get("login")
            carried = bool(mergequeue.app(cfg)) and opener == mergequeue.app(cfg) and mergequeue.lab_shipped(pull)
            if not (opener == cfg.bot_login or carried) or base.get("ref") != branches[name]:
                continue
            if (head.get("repo") or {}).get("full_name") != (base.get("repo") or {}).get("full_name"):
                continue
            sha = str(head.get("sha") or "")
            merged.append({
                "repo": name, "pr": pull.get("number"), "issue": issue, "title": str(pull.get("title") or "")[:300], "at": at,
                "opened_at": _stamp(pull.get("created_at")), "sha": sha if _SHA.match(sha) else None, "run": None,
                **({"trial": True} if cfg.is_trial(name) else {}),
            })
        if pulls and inside == len(pulls) and len(pulls) >= 100:
            # The one page read is all inside the window: there may be more.
            warnings.append(f"{name}: more than {len(pulls)} pull requests were closed in the last 7 days; the merged count may be low")
            complete = False
    if not complete and len(names) > MAX_MERGED_REPOS:
        warnings.append(f"merged pull requests were looked up in {MAX_MERGED_REPOS} of {len(names)} repositories")

    # Issues the system worked on that were closed some other way than a
    # ghost's merge (done by someone else's change, a duplicate, not
    # planned): their sessions must stop asking anyone for anything
    # (docs/sessions.md, "Closed without the ghost"). One read per repository.
    # In the plan's `status`, for the session step; not a list of the feed.
    closed = []
    person_finished = []
    finished_complete = not (set(branches) & set(planner.unlisted))
    started = {(line["repo"], line["issue"]) for line in planner.run_lines if line["kind"] == "start"}
    left = planner.left_out()       # a ticket whose lines the fetch left out for being old had some: the system worked on it
    system = {cfg.label(name) for name in ("ready", "stuck", "blocked", "working", "filed", "lead", "plane", "linear")}
    after = markers.iso(planner.now - CLOSED_WINDOW)
    # Several repositories' to a query (agentlib/github.py
    # `closed_issues_many`: the same query, asked once for many); one it left
    # out is asked on its own.
    listed = [name for name in sorted(branches) if name not in planner.unlisted]
    try:
        batch = gh.closed_issues_many(org, listed, after) if hasattr(gh, "closed_issues_many") else {}
    except Exception:  # noqa: BLE001 - asked one by one below
        batch = {}
    for name in listed:
        try:
            found = batch.get(name)
            if isinstance(found, GitHubError):     # a home that asked it by itself already (agentlib/homes.py)
                raise found
            if found is None:
                found = gh.closed_issues(org, name, after)
        except GitHubError as error:
            finished_complete = False
            warnings.append(f"{name}: its closed issues could not be read ({error.status}); their sessions are resolved by a later tick")
            continue
        if len(found) >= 100 and all((_stamp(issue.get("closed_at")) or "") >= markers.iso(since) for issue in found):
            finished_complete = False
        for issue in found:
            closer = issue.get("closer") or {}
            ghosts_merge = (closer.get("kind") == "pull" and closer.get("author") in {form for login in (cfg.bot_login, mergequeue.app(cfg)) if login
                                                                                 for form in (login, login.removesuffix("[bot]"))}
                            and closer.get("repo") == name and markers.issue_from_branch(closer.get("branch") or "") == issue["number"])
            at = _stamp(issue.get("closed_at"))
            tracked = system & set(issue.get("labels") or []) or (name, issue["number"]) in started or f"{name}#{issue['number']}".lower() in left
            if ghosts_merge or not at or markers.parse_time(at) < planner.now - CLOSED_WINDOW or not tracked:
                continue
            closed.append({"repo": name, "issue": issue["number"], "title": str(issue.get("title") or "")[:300], "at": at,
                           "reason": issue["reason"] if issue.get("reason") in CLOSED_REASONS else "completed", "by": str(issue.get("by") or "")[:40],
                           "closer": {k: closer[k] for k in ("kind", "repo", "number") if k in closer} if closer else None})

            close_repo, pr = closer.get("repo"), closer.get("number")
            if (issue.get("reason") != "completed" or closer.get("kind") != "pull"
                    or issue["number"] in planner.open_issues.get(name, {})):
                continue
            if not isinstance(close_repo, str) or not NAME_RE.fullmatch(close_repo):
                finished_complete = False
                continue
            if close_repo not in closed_pulls:
                try:
                    closed_pulls[close_repo] = gh.closed_pulls(org, close_repo)
                except GitHubError as error:
                    closed_pulls[close_repo] = None
                    warnings.append(f"{close_repo}: its closing pull requests could not be read ({error.status})")
            pulls = closed_pulls[close_repo]
            if pulls is None:
                finished_complete = False
                continue
            pull = next((p for p in pulls if p.get("number") == pr
                         and (p.get("head") or {}).get("ref") == closer.get("branch")
                         and ((p.get("user") or {}).get("login") or "").removesuffix("[bot]") == closer.get("author", "").removesuffix("[bot]")), None)
            if pull is None:
                finished_complete = False
                continue
            merged_at = _stamp(pull.get("merged_at"))
            if not merged_at or merged_at > at:
                continue
            try:
                from_ghost = contains_ghost_work(gh, cfg, name, issue["number"], close_repo, pr)
            except GitHubError as error:
                from_ghost = False
                warnings.append(f"{name}#{issue['number']}: its closing pull request's source work could not be checked ({error.status})")
            closed[-1]["person_finished"] = True
            closed[-1]["from_ghost"] = from_ghost
            person_finished.append({**closed[-1], "pr": pr, "pr_repo": close_repo})

    # Work the system started that was taken off the ghosts without being
    # closed: every work label removed from its still-open issue, or its
    # repository left scope. Its session must stop showing it as running or
    # waiting (docs/sessions.md, "Taken off the ghosts"; GS-70 sat frozen when
    # sandbox-work left scope on 2026-12-01). From the Runs ledger's starts
    # in the window, each once.
    released = []
    excluded = {e["repo"]: e for e in planner.excluded if isinstance(e, dict) and isinstance(e.get("repo"), str)}
    open_pulls = {(item["repo"], item.get("issue")) for item in items if item.get("pull")}
    seen_work = set()
    starts = [line for line in planner.run_lines if line.get("kind") == "start" and line.get("at") and line["at"] >= planner.now - RELEASED_WINDOW]
    for line in sorted(starts, key=lambda l: l["at"], reverse=True):
        key = (line.get("repo"), line.get("issue"))
        if key in seen_work or not isinstance(key[0], str) or not isinstance(key[1], int) or isinstance(key[1], bool):
            continue
        seen_work.add(key)
        name, number = key
        if name in excluded:
            released.append({"repo": name, "issue": number, "repo_id": excluded[name].get("id"), "how": "repo-excluded",
                             "why": str(excluded[name].get("why") or "")[:120], "at": markers.iso(planner.now)})
            continue
        issue = planner.open_issues.get(name, {}).get(number)
        if issue is None or key in open_pulls or name in planner.unlisted:
            continue                                   # closed (`closed` says how), or a pull request still open, or unknown this tick
        if not system & {label.get("name") if isinstance(label, dict) else label for label in issue.get("labels") or []}:
            released.append({"repo": name, "issue": number, "how": "labels-removed", "why": "", "at": markers.iso(planner.now)})

    # Comments that steer (docs/sessions.md): what one of the business's
    # allowed actors wrote on a ticket the system works, after its body,
    # for the session step to put into the work's mailbox as a steer from
    # that person. Nobody else's comment is direction, and the system's own
    # comments are not read.
    tickets = {}
    # Work started, under way or waiting for a person; a proposal that only
    # waits for a yes costs no read (its comments are read once it starts).
    active = {cfg.label(name) for name in ("ready", "working", "stuck", "blocked")}
    for seen in planner.seen:
        if not seen.get("pull") and set(seen.get("labels") or []) & active and seen["repo"] not in planner.unlisted:
            tickets[(seen["repo"], seen["number"])] = str(seen.get("updated_at") or "")
    people = {actor for actor in cfg.allowed_actors if actor != cfg.bot_login}
    comments = steering_comments(gh, org, tickets, people, markers.iso(planner.now - STEER_WINDOW), warnings)

    # The record of the run that opened each of the newest merged pull
    # requests: one read of its issue's comments each, from when the pull
    # request was opened (the record is written after that), a bounded
    # number per tick. Older ones are listed without their turns and time.
    newest = sorted(merged, key=lambda m: m["at"], reverse=True)[:MAX_RUN_RECORDS]
    batch = batched_comments(gh, org, [(entry["repo"], entry["issue"]) for entry in newest])
    for entry in newest:
        try:
            found = batch.get((entry["repo"], entry["issue"]))
            if found is None:
                found = gh.comments(org, entry["repo"], entry["issue"], since=entry["opened_at"])
            else:
                found = updated_since(found, entry["opened_at"])
            entry["run"] = run_record(found, cfg.bot_login, pr=entry["pr"])
        except GitHubError as error:
            warnings.append(f"{entry['repo']}#{entry['issue']}: its comments could not be read ({error.status}), so its run record is missing")
    # The tickets the size check split (its Split ledger, lines a tick that
    # checks out wrote): each waits on its parts, so it is no one's to
    # decide (decided 2026-12-01, when three such parents sat on the lead's
    # lane as "From Plane, not started").
    split = []
    for line in getattr(planner, "split_lines", None) or []:
        if line.get("outcome") == "split" and planner.lead_line_ok(line):
            parts = (line.get("block") or {}).get("children") or []
            split.append({"repo": line["repo"], "issue": line["issue"], "parts": len(parts) if isinstance(parts, list) else 0})
    # Tickets of the outside lanes (business.yml `writers.outside`,
    # agentlib/outsidelane.py): a founder's own agents work them outside the
    # lab, and the Board shows each with the pull request that claims it.
    # No read unless a lane is named; then one per repository with such a ticket.
    outside = outsidelane.collect(getattr(cfg, "writers_outside", ()), gh, org, planner.open_issues, branches, warnings, cfg.label("ready"))
    out = {"items": items, "merged": merged, "merged_complete": complete, "closed": closed, "released": released, "comments": comments, "warnings": warnings,
           "split": split, "person_finished": person_finished, "person_finished_complete": finished_complete, "outside": outside,
           # The repositories whose open items this tick could not list: their cards are missing from the feed, not closed.
           "unread": sorted(planner.unlisted)}
    unmoved = getattr(planner, "answers_unmoved", None)
    if callable(unmoved):
        out["answers_unmoved"] = unmoved(closed)      # for the shift doctor's check of that name
    # Where each ghost's merged change stands (the planner's Shipping, agentlib/shipping.py;
    # ticket 1233): left out by a planner from before it, so the feed says it cannot tell.
    shipping = getattr(planner, "shipping", None)
    if isinstance(shipping, list):
        out["shipping"] = [{"repo": e["repo"], "issue": e["issue"], "pr": e["pr"], "step": e["step"], "why": clean(e.get("why"), WHY_CHARS) or None,
                            "check": e.get("check") or None, "chain": _chain(e.get("chain")),
                            # When it merged: how long it has waited (the shift doctor's `shipping_stuck`).
                            "merged_at": e["merged_at"] if _ISO_TIME.fullmatch(str(e.get("merged_at") or "")) else None} for e in shipping
                           if isinstance(e, dict) and isinstance(e.get("repo"), str) and NAME_RE.match(e["repo"]) and isinstance(e.get("issue"), int)
                           and isinstance(e.get("pr"), int) and e.get("step") in _SHIP_STEPS]
    return out


_ISO_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_CHAIN_LINK = re.compile(r"\A(?:merge|check|pin:[a-z0-9-]{1,63}|running:[a-z0-9-]{1,63})\Z")


def _chain(chain) -> list:
    """The recorded chain of a merged change (agentlib/shipping.py `Stage.chain`): merge, pin,
    the digest the lab runs, the check; [link, words] pairs, each checked and cut short."""
    out = []
    for row in chain if isinstance(chain, list) else []:
        if isinstance(row, (list, tuple)) and len(row) == 2 and isinstance(row[0], str) and _CHAIN_LINK.match(row[0]) and isinstance(row[1], str):
            out.append([row[0], clean(row[1], WHY_CHARS) or ""])
    return out[:12]


def batched_comments(gh, org: str, wanted: list) -> dict:
    """{(repo, number): its comments} for the items one query could read
    whole (agentlib/github.py `comments_many`); {} for a client without it
    or when the query fails. The caller reads the rest one by one."""
    if not wanted or not hasattr(gh, "comments_many"):
        return {}
    try:
        return gh.comments_many(org, wanted)
    except Exception:  # noqa: BLE001 - read one by one instead
        return {}


def updated_since(comments: list, since) -> list:
    """The comments GitHub's `since` gives: updated at or after it (all,
    without one)."""
    if not since:
        return list(comments)
    return [c for c in comments if str(c.get("updated_at") or "") >= str(since)]


def steering_comments(gh, org: str, tickets: dict, people: set, since: str, warnings: list) -> list:
    """What `people` wrote on these tickets ({(repo, number): when it last
    changed}) and wrote or edited since `since`, as `steer_of` gives it, the
    oldest first. Read by ticket, 40 to a query. Until 2026-12-24 each
    repository's whole list of comments was read, the oldest 300 of the 14
    days; where the fleet writes its own records that is less than an hour of
    them, so no new comment there could reach its ghost, and nothing said so.
    What still isn't read is said in `warnings`."""
    newest = sorted(tickets, key=lambda ticket: (tickets[ticket], ticket), reverse=True)
    batch = batched_comments(gh, org, newest)
    # A ticket with more comments than a query holds, or a query GitHub refused.
    alone = [ticket for ticket in newest if ticket not in batch]
    if len(alone) > MAX_STEER_READS:
        whole.cut("the tickets whose comments are read for a person's word", len(tickets) - len(alone) + MAX_STEER_READS, len(tickets))
        warnings.append(f"the comments of {len(alone) - MAX_STEER_READS} of {len(tickets)} tickets at work were not read this tick, the longest unchanged ones; an allowed "
                        "actor's comment there reaches its ghost once they are")
    out = []
    for repo, number in newest:
        try:
            if (repo, number) in batch:
                found = updated_since(batch[(repo, number)], since)
            elif (repo, number) in alone[:MAX_STEER_READS]:
                found = gh.comments(org, repo, number, since=since)
            else:
                continue
        except GitHubError as error:
            warnings.append(f"{repo}#{number}: its comments could not be read ({error.status}); an allowed actor's comment reaches its ghost at a later tick")
            continue
        steers = (steer_of(dict(comment, issue_url=f"/issues/{number}"), repo, {number}, people) for comment in found)
        out += [steer for steer in steers if steer is not None]
    out.sort(key=lambda steer: (str(steer["at"] or ""), steer["id"]))
    if len(out) > MAX_STEERS:
        whole.cut("the comments that steer", MAX_STEERS, len(out))
        warnings.append(f"{len(out) - MAX_STEERS} of {len(out)} comments that steer, the oldest, are not in this tick's plan")
    return out[-MAX_STEERS:]


_ISSUE_OF_COMMENT = re.compile(r"/issues/([1-9][0-9]{0,9})$")


def steer_of(comment: dict, repo: str, numbers: set, people: set) -> dict | None:
    """An allowed actor's comment on one of the tickets, as the session step
    sends it: {repo, issue, id, author, at, text, digest}; None for anyone
    else's, the system's own, an empty one or one on another issue.
    `digest` is the first 12 hex of the text's SHA-256: an edited comment is
    a new steer."""
    author = str((comment.get("user") or {}).get("login") or "")
    match = _ISSUE_OF_COMMENT.search(str(comment.get("issue_url") or ""))
    number = int(match.group(1)) if match else 0
    identifier = comment.get("id")
    if author not in people or number not in numbers or not isinstance(identifier, int) or isinstance(identifier, bool) or identifier <= 0:
        return None
    text = str(comment.get("body") or "").replace("\r\n", "\n")
    text = "".join(c for c in text if c in "\n\t" or (ord(c) >= 32 and ord(c) != 127)).strip()
    if not text or "<!-- agent-" in text:
        return None
    if len(text) > MAX_STEER_TEXT:
        text = text[:MAX_STEER_TEXT - 60].rstrip() + "\n(cut here: the whole comment is on the issue)"
    return {"repo": repo, "issue": number, "id": identifier, "author": author, "at": _stamp(comment.get("created_at")),
            "text": text, "digest": hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]}


# ------------------------------------------------------ the feed itself

def next_time(schedule, now: datetime, tz) -> datetime | None:
    """The next moment after `now` at which a schedule's time comes round,
    on one of its days, in the business time zone. An hourly one (a doctor):
    its minute in this hour or the next."""
    local = now.astimezone(tz)
    if getattr(schedule, "hourly", False):
        at = local.replace(minute=schedule.at.minute, second=0, microsecond=0)
        at = at if at > local else at + timedelta(hours=1)
        return at.astimezone(timezone.utc)
    for offset in range(0, 33 if getattr(schedule, "month_day", 0) else 8):
        day = local.date() + timedelta(days=offset)
        if day.weekday() not in schedule.days or (getattr(schedule, "month_day", 0) and day.day != schedule.month_day):
            continue
        for slot in getattr(schedule, "times", ()) or (schedule.at,):
            at = datetime(day.year, day.month, day.day, slot.hour, slot.minute, tzinfo=tz).astimezone(timezone.utc)
            if at > now:
                return at
    return None



def engine_marker(root: str | None = None) -> dict | None:
    """{"commit", "taken_at"} from the control repository's .engine.json, or None."""
    root = root or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        with open(os.path.join(root, ".engine.json"), encoding="utf-8") as handle:
            doc = json.load(handle)
    except (OSError, ValueError):
        return None
    commit = doc.get("commit") if isinstance(doc, dict) else None
    if not (isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit)):
        return None
    taken = doc.get("taken_at")
    return {"commit": commit, "taken_at": taken if isinstance(taken, str) and re.fullmatch(r"[0-9TZ:-]{20}", taken) else None}

# A run's statuses before any of its jobs started (GitHub's `status` of a workflow run).
QUEUED_RUN = ("queued", "requested", "pending")


def needs_reason(kind: str, said, marked, wait) -> str:
    """Why a card that needs a person waits, never empty: a block or a stop
    with no reason is a bug, for neither VECTOR nor the owner can act on it
    (3 Dec 2026, when 23 of 46 blocked cards had none). In this order: the
    planner's wait when the run is parked on a question (`parked on Q-...`,
    from its Runs ledger line); the system's own words on the item, or its
    last run's result (`explain_marked`); who put the label on, and when
    (`marked`); any other word of the planner's on it; and last, that none
    was recorded."""
    planned = clean((wait or {}).get("why"), WHY_CHARS)
    if planned.startswith("parked on "):
        return planned
    said = clean(said, WHY_CHARS)
    if said:
        return said
    what = "blocked" if kind == "blocked" else "marked stuck"
    if isinstance(marked, dict) and marked.get("by"):
        return clean(f"{what} by {marked['by']} at {marked.get('at') or 'a time GitHub did not give'}; no reason was recorded", WHY_CHARS)
    if planned:
        return planned
    return f"{what}; no reason was recorded, and who did it could not be read"


class _Feed:
    def __init__(self, cfg: Config, gh, plan: dict, schedule_list, now: datetime, enabled: bool, run_id: int = 0, driver: str | None = None,
                 ledgers: dict | None = None):
        self.cfg, self.gh, self.plan = cfg, gh, plan
        # The ledgers' lines from the session store, as the tick fetched them (agentlib/ledgerread.py), or None: read from GitHub.
        self.ledgers = ledgers
        self.driver = driver if driver in DRIVERS else None
        self.org, self.control = cfg.org, cfg.control_repo
        self.now = now.astimezone(timezone.utc).replace(microsecond=0)
        self.schedule_list = list(schedule_list)
        self.enabled, self.run_id = bool(enabled), int(run_id or 0)
        # The server this tick runs on: for its own runs' links alone. A ticket's or pull request's
        # address goes by its repository's home (agentlib/ticketlinks.py), never this.
        self.server = (runtime.env("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
        self.links = ticketlinks.links_from_env(self.org, getattr(cfg, "sessions_forge_web", ""), getattr(cfg, "sessions_forge_readers", "owners"))
        self.facts = plan.get("status") if isinstance(plan.get("status"), dict) else None
        self.warnings = [str(w) for w in plan.get("warnings") or []] + [str(w) for w in (self.facts or {}).get("warnings") or []]
        if self.facts is None:
            self.warnings.append("the plan carried no status details: titles, reasons and merged pull requests are missing")
        self.items = {(item["repo"], item["number"]): item for item in (self.facts or {}).get("items") or []}
        # The tickets the size check split, with how many parts (feed `_collect`).
        self.split_parts = {(e.get("repo"), e.get("issue")): int(e.get("parts") or 0) for e in (self.facts or {}).get("split") or []
                            if isinstance(e, dict) and isinstance(e.get("issue"), int)}
        # The open tickets of the outside lanes, each with its claiming pull request (`_collect`).
        self.outside = [e for e in (self.facts or {}).get("outside") or [] if isinstance(e, dict) and isinstance(e.get("repo"), str)
                        and NAME_RE.match(e["repo"]) and isinstance(e.get("issue"), int) and not isinstance(e.get("issue"), bool)
                        and (e.get("pr") is None or isinstance(e.get("pr"), int)) and e.get("pr_state") in (None, "open", "draft")]
        # The agents' open pull request for an issue.
        self.pr_of = {(item["repo"], item["issue"]): item["number"] for item in self.items.values() if item.get("pull") and item.get("bot") and item.get("issue")}
        # A merged pull request's title, for an issue that is closed by now.
        self.merged_titles = {(m.get("repo"), m.get("issue")): m.get("title") for m in (self.facts or {}).get("merged") or [] if isinstance(m, dict)}
        self.actions = [a for a in plan.get("actions") or [] if isinstance(a, dict)]
        # Who wears each issue's session (agentlib/ghosts.py), as the plan
        # computed it: `repo#issue` -> {id, assigned_by, ...}. A display.
        ghosts = plan.get("ghosts") if isinstance(plan.get("ghosts"), dict) else None
        self.ghosts = None if ghosts is None else {key: {"id": g["id"], "assigned_by": g.get("assigned_by")} for key, g in ghosts.items()
                                                   if isinstance(g, dict) and isinstance(g.get("id"), str) and _GHOST_ID.match(g["id"])}
        # A trial repository's waits too (the plan's `trial_waiting`): its
        # cards show where they stand, marked, and are never counted.
        self.plan_waiting = [w for w in [*(plan.get("waiting") or []), *(plan.get("trial_waiting") or [])] if isinstance(w, dict) and w.get("number")]
        # Whose each stopped ticket is to decide (planner `triage_report`):
        # None without triage, and everything is the owner's.
        self.triage = {k: v for k, v in plan["triage"].items() if isinstance(v, dict)} if isinstance(plan.get("triage"), dict) else None
        # The run record of the last run on an item that needs a person.
        self.needs_runs: dict[tuple, dict] = {}
        # Work runs whose model job waits for a sandbox: run id -> since when (`note_sandbox`).
        self.sandbox_since: dict = {}

    # ------------------------------------------------------------ reading

    def read(self, what: str, call, missing=None):
        """One read of the control repository. If it fails, that part of the
        feed is left out and a warning says which."""
        try:
            return call()
        except GitHubError as error:
            self.warnings.append(f"{what} could not be read ({error.status}); what depends on it is missing from this status")
            return missing

    def warn_plain(self, text: str) -> None:
        """A reader's warning, without its log prefix, among the feed's."""
        self.warnings.append(text.replace("::warning::", "", 1))

    def read_together(self, parts: list) -> list:
        """`read` for several independent reads, READS_AT_ONCE at a time
        (2026-12-22: the Status step took 77 s of a 17-minute round, its five
        reads one after another). What each gives, and the warnings each
        leaves, come back in the order of `parts`, as if read one by one;
        anything but a GitHubError is raised, the first in that order."""
        def one(what, call, missing):
            said: list = []
            try:
                return call(said.append), said, None
            except GitHubError as error:
                return missing, said + [f"{what} could not be read ({error.status}); what depends on it is missing from this status"], None
            except Exception as error:  # noqa: BLE001  (raised below, in order)
                return missing, said, error

        with ThreadPoolExecutor(max_workers=READS_AT_ONCE, thread_name_prefix="feed-read") as pool:
            done = [future.result() for future in [pool.submit(one, *part) for part in parts]]
        out = []
        for value, said, error in done:
            if error is not None:
                raise error
            self.warnings.extend(text.replace("::warning::", "", 1) for text in said)
            out.append(value)
        return out

    def load(self):
        gh, cfg, org, control = self.gh, self.cfg, self.org, self.control

        def schedule_runs(_warn):
            # Every run of the last SCHEDULE_RUN_DAYS, not the newest 100: on
            # 2 Dec 2026 the control repository ran 122 schedule runs in a day,
            # and a job that ran in the morning showed "no run seen" by evening.
            try:
                runs, _whole = gh.workflow_runs_since(org, control, "schedule.yml", markers.iso(self.now - timedelta(days=SCHEDULE_RUN_DAYS)),
                                                      SCHEDULE_RUN_PAGES)
                return runs
            except GitHubError as error:
                if error.status != 404:  # 404: the workflow has never run on the default branch
                    raise
                return []

        since = markers.iso(self.now - timedelta(days=DIGEST_WINDOW_DAYS))
        # Five reads that need nothing of each other. The ledgers: store-first, GitHub's whole read the fallback
        # (agentlib/ledgerread.py `comments`).
        self.runs, run_comments, review_comments, self.schedule_runs, self.digests = self.read_together([
            ("the workflow runs", lambda _warn: gh.workflow_runs(org, control), None),
            ("the run ledger", lambda warn: ledgerread.comments(gh, cfg, planner_mod.RUNS_TITLE, self.now, self.ledgers, warn=warn)[0], None),
            ("the review ledger", lambda warn: ledgerread.comments(gh, cfg, planner_mod.REVIEWS_TITLE, self.now, self.ledgers, warn=warn)[0], None),
            ("the schedule runs", schedule_runs, None),
            ("the digests", lambda _warn: gh.issues(org, control, labels=cfg.label("digest"), state="all", since=since), None),
        ])
        self.run_lines = None if run_comments is None else markers.run_entries(run_comments, ACTIONS_BOT)
        self.reviews = None if review_comments is None else markers.ledger_entries(review_comments, ACTIONS_BOT)
        # The decisions agents recorded with their published changes.
        self.decision_lines = None if review_comments is None else markers.decision_entries(review_comments, ACTIONS_BOT)
        # Each schedule's newest digest, and which schedule filed which
        # ticket: a digest lists its tickets as `agent-ticket` markers
        # (scripts/schedule.py), and only a workflow of this repository can
        # write a digest. The ticket's own text says so too, but anyone who
        # can edit the ticket can change that.
        self.latest_digest: dict[str, dict] = {}
        # Each schedule's newest failed digest's mark: which model did not answer, and why (quiet.read_failed).
        self.latest_failure: dict[str, dict] = {}
        self.reason_reads = 0
        self.filed_by: dict[tuple, str] = {}
        # A rota job's digests (the project keeper): each project's newest
        # health, metadata only (agentlib/projecthealth.py `newest`).
        self.health_digests: dict[str, list] = {}
        for issue in sorted(self.digests or [], key=lambda i: str(i.get("created_at") or ""), reverse=True):
            created = _stamp(issue.get("created_at"))
            if (issue.get("user") or {}).get("login") != ACTIONS_BOT or not created:
                continue
            body = issue.get("body")
            tickets = markers.ticket_markers(body) if isinstance(body, str) else None
            # What the run found, and the newest run that checked and found
            # nothing new (agentlib/quiet.py), from the digest's marks.
            found = quiet.read_found(body) if isinstance(body, str) else None
            checked = quiet.read_checked(body) if isinstance(body, str) else None
            wrote = quiet.read_wrote(body) if isinstance(body, str) else None
            failed = quiet.read_failed(body) if isinstance(body, str) else None
            if failed:
                self.latest_failure.setdefault(failed["id"], {"created_at": created, **failed})
            for label in issue.get("labels") or []:
                name = str(label.get("name") or "")
                if not name.startswith("schedule:") or not schedules_mod.ID_RE.match(name[9:]):
                    continue
                self.latest_digest.setdefault(name[9:], {"created_at": created, "number": issue.get("number"), "tickets": tickets, "found": found,
                                                         "checked": checked, "wrote": wrote})
                if isinstance(body, str) and projecthealth.BLOCK in body:
                    self.health_digests.setdefault(name[9:], []).append({"body": body})
                for key in tickets or {}:
                    self.filed_by.setdefault(key, name[9:])

    # ------------------------------------------------------------ helpers

    def link(self, repo: str, number, kind: str) -> str | None:
        """The address of an issue (`issues`) or a pull request (`pull`). Built
        here from a checked name and a number, never taken from anywhere."""
        if not number or not NAME_RE.match(str(repo or "")):
            return None
        return self.links.url(repo, number, kind)

    def failed_reason(self, run: dict) -> tuple:
        """(the failed job's id, one line) for a scheduled run that failed:
        its jobs and the failed job's error lines (agentlib/runreason.py), two
        reads, at most MAX_REASON_READS runs a tick; (None, None) past that or
        when GitHub does not answer."""
        if self.reason_reads >= MAX_REASON_READS or not isinstance(run.get("id"), int):
            return None, None
        self.reason_reads += 1
        try:
            jobs = self.gh.run_jobs(self.cfg.org, self.control, run["id"])
            failed = next((j for j in jobs if isinstance(j, dict) and j.get("conclusion") == "failure" and isinstance(j.get("id"), int)), None)
            notes = self.gh.paginate(f"repos/{self.cfg.org}/{self.control}/check-runs/{failed['id']}/annotations", max_pages=1) if failed else []
        except GitHubError:
            return None, None
        errors = [str((a or {}).get("message") or "") for a in notes or [] if isinstance(a, dict) and a.get("annotation_level") == "failure"]
        return runreason.reason(jobs, errors)

    def run_link(self, run) -> str | None:
        return f"{self.server}/{self.org}/{self.control}/actions/runs/{int(run)}" if run else None

    def ids(self, repo: str, number: int) -> tuple[int | None, int | None]:
        """(issue, pull request) for a number the plan names, which may be
        either."""
        item = self.items.get((repo, number))
        if item and item.get("pull"):
            return item.get("issue"), number
        return number, self.pr_of.get((repo, number))

    def of_pull(self, repo: str, pr) -> tuple[int | None, int | None]:
        """(issue, pull request) for a number that is a pull request's."""
        return (self.items.get((repo, pr)) or {}).get("issue"), pr

    def entry(self, repo: str, issue, pr, run=None, first: str = "pr", title: str = "", **fields) -> dict:
        """One work item, shaped the same in every list. `url` is where to
        look first: the pull request if there is one, else the issue, unless
        `first` says otherwise."""
        if not title:
            title = next((self.items[key]["title"] for key in ((repo, issue), (repo, pr)) if key[1] and key in self.items), "") or self.merged_titles.get((repo, issue)) or ""
        out = {"repo": repo, "issue": issue, "pr": pr, "title": clean(title, TITLE_CHARS) or None, **fields}
        if self.cfg.is_trial(repo):
            # A trial repository's card (business.yml `scope.trial_repos`):
            # shown, marked, never counted.
            out["trial"] = True
        out.setdefault("origin", self.origin(repo, issue))
        if out["origin"] in _TRACKER_URLS:
            # Where the item is in its tracker (docs/plane.md, docs/linear.md):
            # built by the plan step from the source's ledger and
            # business.yml, never from text. `plane_url`, `linear_url`.
            key = f"{out['origin']}_url"
            url = (self.items.get((repo, issue)) or {}).get(key)
            out[key] = url if isinstance(url, str) and _TRACKER_URLS[out["origin"]].match(url) else None
        if self.ghosts is not None:
            out["ghost"] = self.ghosts.get(f"{repo}#{issue}") if issue else None
        links = {"issue": self.link(repo, issue, "issues"), "pr": self.link(repo, pr, "pull"), "run": self.run_link(run)}
        out["issue_url"], out["pr_url"], out["run_url"] = links["issue"], links["pr"], links["run"]
        out["url"] = links[first] or links["pr"] or links["issue"] or links["run"]
        return out

    def origin(self, repo: str, issue) -> str | None:
        """Where an item's issue came from: `plane` (the bot filed it for a
        Plane work item), `linear` (for a Linear issue), `lead` (the bot
        filed it for the lead), `schedule` (the bot filed it for a
        schedule), `owner` (a person opened it), or None when this tick did
        not see the issue. A display: read from who opened the issue, its
        labels (which people with triage access can change) and, for a
        tracker, its ledger; nothing decides by it."""
        item = self.items.get((repo, issue)) if issue else None
        if not item or item.get("pull"):
            return None
        if not item.get("bot"):
            return "owner"
        labels = set(item.get("labels") or [])
        if item.get("plane_url") or self.cfg.label("plane") in labels:
            return "plane"
        if item.get("linear_url") or self.cfg.label("linear") in labels:
            return "linear"
        if self.cfg.label("lead") in labels:
            return "lead"
        if self.cfg.label("filed") in labels or (repo, issue) in self.filed_by:
            return "schedule"
        return None

    def attempt(self, repo: str, issue) -> int | None:
        """The starts counted for an issue since its start label last went on
        (the run ledger, cancelled starts taken off), or None if unknown."""
        if self.run_lines is None or not issue:
            return None
        mine = [line for line in self.run_lines if line["repo"] == repo and line["issue"] == issue and line["kind"] == "start"]
        if not mine:
            return None
        return len(markers.work_item(self.run_lines, repo, issue, mine[-1]["epoch"]).starts) or None

    def fix_round(self, repo: str, issue) -> int | None:
        """Which fix run this is for an issue: the fix starts counted since
        its start label last went on (the run ledger), or None if unknown."""
        if self.run_lines is None or not issue:
            return None
        mine = [line for line in self.run_lines if line["repo"] == repo and line["issue"] == issue and line["kind"] == "start"]
        if not mine:
            return None
        return markers.work_item(self.run_lines, repo, issue, mine[-1]["epoch"]).fix_starts or None

    def review_round(self, repo: str, issue) -> int | None:
        """The fix round the issue's current attempt is in (docs/how-it-works.md,
        "Fix rounds"): the round lines of the run ledger written since its
        latest start, less those a cancel took back; None for none, or when
        the ledger is not known."""
        if self.run_lines is None or not issue:
            return None
        mine = [line for line in self.run_lines if line["repo"] == repo and line["issue"] == issue]
        begun = [line["at"] for line in mine if line["kind"] == "start" and line["at"]]
        if not begun:
            return None
        rounds = [line for line in markers.live_rounds(mine) if line["at"] and line["at"] >= max(begun)]
        return len(rounds) or None

    def author(self, repo: str, issue, at) -> int | None:
        """The Claude account of the last agent run that was started for an
        issue at or before a moment: from the run ledger's start lines
        (those that were not taken back) and hand-overs. None if unknown."""
        try:
            moment = at if isinstance(at, datetime) else markers.parse_time(at)
        except (TypeError, ValueError):
            return None
        if self.run_lines is None or not issue:
            return None
        epochs: dict[str, list] = {}
        for line in self.run_lines:
            if line["repo"] == repo and line["issue"] == issue:
                epochs.setdefault(line["epoch"], []).append(line)
        found = None
        for lines in epochs.values():
            for line in markers.WorkItem(lines).starts + [line for line in lines if line["kind"] == "handover"]:
                if line["account"] and line["at"] and line["at"] <= moment and (found is None or line["at"] >= found["at"]):
                    found = line
        return found["account"] if found else None

    def run_facts(self, repo: str, issue, at, record) -> dict:
        """`account`, `turns` and `minutes` of an entry of `recent`: the
        account from the run ledger, else from the run record; turns and time
        from the run record, which is the only place they are written."""
        record = record if isinstance(record, dict) else {}

        def number(key, kinds=(int,)):
            value = record.get(key)
            return value if isinstance(value, kinds) and not isinstance(value, bool) and value >= 0 else None

        return {"account": self.author(repo, issue, at) or number("account") or None, "turns": number("turns"), "minutes": number("minutes", (int, float))}

    def approved_by(self, merged: dict) -> list | None:
        """The reviewers whose approval of a merged commit is on record (the
        review ledger), in the order they were asked: `gate`, then `second`
        where the change touched high-risk paths. The second reviewer is only
        ever asked after the gate approved with low risk, so its approval
        stands for both. [] when the ledger holds no approval for that commit
        (a person merged it); None when that cannot be told."""
        sha = merged.get("sha")
        if self.reviews is None or not isinstance(sha, str) or not _SHA.match(sha):
            return None
        mine = [e for e in self.reviews if e.repo == merged.get("repo") and e.issue == merged.get("issue") and e.sha == sha and e.mergeable]
        if not mine:
            return []
        return {"gate": ["gate"], "second": ["gate", "second"]}.get(mine[-1].engine)

    def approved_since(self, entry: dict) -> dict:
        """{"since": when the change was approved} for one that waits at the
        merge: the first low-risk approval of its head commit in the review
        ledger (no call), so one given again when the default branch moved
        keeps the first one's time. {} when the plan or the ledger has none."""
        sha = (self.items.get((entry.get("repo"), entry.get("pr"))) or {}).get("sha")
        times = [e.at for e in self.reviews or [] if sha and e.repo == entry.get("repo") and e.sha == sha and e.mergeable and e.at]
        return {"since": min(times).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")} if times else {}

    def step(self, run: dict) -> str | None:
        """Which job of a work or review run is running or waiting for a
        runner; between two jobs, the last one that started. `queued` before
        the first."""
        # A first attempt GitHub still lists as queued has started no job:
        # `queued`, without asking for its jobs (ticket 1276: about 12 job
        # reads a tick on the workflow's own token, one per live run).
        if run.get("status") in QUEUED_RUN and (run.get("run_attempt") or 1) == 1:
            return "queued"
        try:
            jobs = self.gh.run_jobs(self.org, self.control, run["id"])
        except (GitHubError, KeyError, TypeError):
            return None
        known = [job for job in jobs if job.get("name") in JOB_STEPS and job.get("conclusion") != "skipped"]
        live = [job for job in known if job.get("status") != "completed"]
        if live:
            step = JOB_STEPS[live[0]["name"]]
            if step == "agent":
                self.note_sandbox(run, known, live)
            return step
        if known:
            return JOB_STEPS[max(known, key=lambda job: str(job.get("started_at") or ""))["name"]]
        return "queued"

    def note_sandbox(self, run: dict, known: list, live: list) -> None:
        """A work run in its `agent` step whose model job has not started
        (no runner picked it up yet, or it is not even queued while its
        ticket job runs): since when it has waited for a sandbox, in
        `self.sandbox_since` by run id. From the model job's `created_at`
        (when it was queued; GitHub sets `started_at` on a queued job too),
        else the earliest of the step's live jobs, else the run's start."""
        model = next((job for job in known if job.get("name") == MODEL_JOB), None)
        if model is not None and model.get("status") in JOB_STARTED:
            return
        stamps = ([_stamp(model.get("created_at"))] if model is not None else
                  [_stamp(job.get("created_at")) or _stamp(job.get("started_at")) for job in live if JOB_STEPS.get(job.get("name")) == "agent"])
        stamps = sorted(s for s in stamps if s) or [s for s in (_stamp(run.get("run_started_at")) or _stamp(run.get("created_at")),) if s]
        self.sandbox_since[run.get("id")] = stamps[0] if stamps else None

    def sandbox_wait(self, run: dict) -> dict | None:
        """{since, minutes, stranded} for a work run whose model job waits
        for a sandbox (`note_sandbox`), None once it has started. `since` and
        `minutes` are null when no time could be read."""
        if run.get("id") not in self.sandbox_since:
            return None
        since = self.sandbox_since[run.get("id")]
        if not since:
            return {"since": None, "minutes": None, "stranded": False}
        minutes = max(int((self.now - markers.parse_time(since)).total_seconds() // 60), 0)
        return {"since": since, "minutes": minutes, "stranded": minutes >= SANDBOX_STRANDED_MINUTES}

    # ----------------------------------------------------------- sections

    def finished_run(self, repo: str, issue, pr, kind: str) -> dict | None:
        """The item's newest work run (a review's, for a review) when it
        ended within FINISHED_MINUTES and none of it is still going:
        {id, conclusion, at}; else None. An older one says nothing about the
        label: that start's run may be the one that is lost."""
        newest = None
        for run in self.runs or []:
            parsed = markers.parse_run_name(run.get("display_title") or run.get("name") or "")
            # A schedule's or a desk's run names no repository (markers.parse_run_name):
            # 2026-12-14, `parsed["repo"]` stopped every Status issue and mirrored feed.
            if not parsed or parsed.get("repo") != repo:
                continue
            if not ((kind == "working" and parsed["kind"] == "work" and parsed["issue"] == issue)
                    or (kind == "review" and parsed["kind"] == "review" and pr and parsed["pr"] == pr)):
                continue
            if run.get("status") != "completed":
                return None
            created = _stamp(run.get("created_at")) or ""
            if newest is None or created > (_stamp(newest.get("created_at")) or ""):
                newest = run
        if newest is None:
            return None
        ended = _stamp(newest.get("updated_at")) or _stamp(newest.get("created_at"))
        if ended is None or self.now - markers.parse_time(ended) > timedelta(minutes=FINISHED_MINUTES):
            return None
        return {"id": newest.get("id"), "conclusion": str(newest.get("conclusion") or "unknown")[:20], "at": ended}

    def plan_saw_run(self, repo: str, issue, pr, kind: str) -> bool | None:
        """Whether this tick's Plan saw the item's run going (its `active_runs`,
        from the same runs list read at the start of the tick); None when the
        plan carries no such list."""
        active = self.plan.get("active_runs")
        if not isinstance(active, dict) or not isinstance(active.get("work"), list) or not isinstance(active.get("review"), list):
            return None
        if kind == "review":
            return bool(pr) and any(str(r).split("@", 1)[0] == f"{repo}#{pr}" for r in active["review"])
        return f"{repo}#{issue}" in active["work"]

    def family_of(self, repo: str, issue: int) -> str:
        """Which model family writes the item's latest run, from its start
        line in the run ledger (`claude` when the line has none)."""
        lines = [e for e in self.run_lines or [] if e.get("repo") == repo and e.get("issue") == issue and e.get("kind") == "start"]
        return lines[-1].get("family", "claude") if lines else "claude"

    def working_and_waiting(self) -> tuple[list[dict], list[dict]]:
        working: dict[tuple, dict] = {}
        waiting: dict[tuple, dict] = {}

        def key(repo, issue, pr):
            return (repo, issue) if issue else (repo, f"pr{pr}")

        def moving(repo, issue, pr, stage, run=None, why="", **fields):
            fields = {"step": None, "attempt": self.attempt(repo, issue), "account": None, "started_at": None, "sandbox_wait": None, **fields}
            waiting.pop(key(repo, issue, pr), None)
            working.setdefault(key(repo, issue, pr), self.entry(repo, issue, pr, run=run, stage=stage, why=clean(why, WHY_CHARS) or None, **fields))

        def pending(repo, issue, pr, phrase, why="", run=None):
            if key(repo, issue, pr) not in working:
                waiting.setdefault(key(repo, issue, pr), self.entry(repo, issue, pr, run=run, kind="dispatch",
                                   _dispatch_phrase=phrase, why=clean(why, WHY_CHARS) or None))

        # 1. Runs in progress here: an agent, a fix, a review.
        for run in self.runs or []:
            if run.get("status") == "completed":
                continue
            parsed = markers.parse_run_name(run.get("display_title") or run.get("name") or "")
            started = _stamp(run.get("run_started_at")) or _stamp(run.get("created_at"))
            if parsed and parsed["kind"] in ("work", "review") and run.get("status") != "in_progress":
                repo = parsed["repo"]
                issue, pr = ((parsed["issue"], self.pr_of.get((repo, parsed["issue"]))) if parsed["kind"] == "work"
                             else self.of_pull(repo, parsed["pr"]))
                phrase = "Queued · awaiting runner" if run.get("status") in QUEUED_RUN else "Workflow waiting"
                pending(repo, issue, pr, phrase, run=run.get("id"))
                continue
            if parsed and parsed["kind"] == "work":
                repo, issue = parsed["repo"], parsed["issue"]
                step = self.step(run)
                moving(repo, issue, self.pr_of.get((repo, issue)), "fixing" if parsed["mode"] == "fix" else "agent", run=run.get("id"),
                       step=step, account=parsed["account"], started_at=started, family=self.family_of(repo, issue),
                       sandbox_wait=self.sandbox_wait(run) if step == "agent" else None)
            elif parsed and parsed["kind"] == "review":
                issue, pr = self.of_pull(parsed["repo"], parsed["pr"])
                moving(parsed["repo"], issue, pr, "review", run=run.get("id"), step=self.step(run), started_at=started)

        # 2. Selection and dispatch receipts do not prove a workflow is active.
        for action in self.actions:
            kind, repo = action.get("type"), action.get("repo")
            if kind in ("work", "review"):
                issue, pr = ((action.get("issue"), action.get("pr") or self.pr_of.get((repo, action.get("issue")))) if kind == "work"
                             else self.of_pull(repo, action.get("pr")))
                phrase, why = dispatchstatus.waiting(action)
                run = (action.get("dispatch") or {}).get("run")
                if run and any(r.get("id") == run and r.get("status") == "completed" for r in self.runs or []):
                    phrase, why = "Workflow finished · awaiting next plan", ""
                pending(repo, issue, pr, phrase, why, run)
            elif kind == "merge":
                moving(repo, action.get("issue"), action.get("pr"), "merging", why=action.get("why"))

        # 3. What the planner looked at and left alone: a pull request whose
        #    checks are running is on its way; the rest is waiting.
        for wait in self.plan_waiting:
            repo, kind, why = wait.get("repo"), wait.get("kind"), wait.get("why")
            issue, pr = self.ids(repo, wait["number"])
            here = key(repo, issue, pr)
            draft = bool((self.items.get((repo, pr)) or {}).get("draft"))
            if kind in ("stuck", "blocked"):
                continue  # under "needs a person"
            if kind == "checks" or (kind == "merge" and not draft):
                moving(repo, issue, pr, "checks" if kind == "checks" else "merging", why=why)
            elif here in working or here in waiting:
                continue  # its run, or its pull request, is listed above
            elif kind == "has-pr" and self.pr_of.get((repo, issue)):
                continue  # the open pull request has its own line
            elif kind == "outside" and any(t.get("repo") == repo and t.get("issue") == issue for t in self.outside):
                continue  # its outside lane's card (4. below) says it, with "take one off"
            elif kind in ("working", "review") and str(why or "").endswith(forgestarts.THERE):
                moving(repo, issue, pr, "review" if kind == "review" else "agent", why=why)        # not in GitHub's list of runs: the lab named it this tick
            elif kind in ("working", "review") and forgestarts.NO_PLACE in str(why or ""):
                pending(repo, issue, pr, waiting_words(kind, why)[1], why)
            elif kind == "working" or (kind == "review" and why == "a review is in progress"):
                ended = self.finished_run(repo, issue, pr, kind) if self.runs is not None else None
                if ended is not None:
                    # Its run ended and the label is not moved yet: the next plan
                    # reads the run's result (2026-12-12: 136 attempts in a week
                    # read "No active workflow observed" here, and in 177 of the
                    # 183 runs sampled the run had finished and posted its result).
                    pending(repo, issue, pr, FINISHED_PHRASE, f"run {ended['id']} ended {ended['conclusion']} at {ended['at']}; the next plan reads its result",
                            run=ended["id"])
                    continue
                if self.runs is None and (seen := self.plan_saw_run(repo, issue, pr, kind)) is not None:
                    # The runs list could not be read again (GitHub's allowance ran
                    # out after the Plan: 2026-12-14, 13 cards read "Workflow status
                    # unavailable"); the Plan read it this tick, so its view stands.
                    if seen:
                        moving(repo, issue, pr, "review" if kind == "review" else "agent",
                               why="its run was going when this tick's Plan read the runs")
                    else:
                        pending(repo, issue, pr, "No active workflow observed",
                                "No active workflow observed when this tick's Plan read the runs" + (f"; {why}" if why else ""))
                    continue
                observed = "Workflow status unavailable" if self.runs is None else "No active workflow observed"
                pending(repo, issue, pr, observed, f"{observed}; {why}" if why else observed)
            else:
                # A pull request's wait says since when: where the planner read it, else its last change.
                at = {"since": _stamp(wait.get("since") or (self.items.get((repo, pr)) or {}).get("updated_at"))} if pr else {}
                waiting[here] = self.entry(repo, issue, pr, kind=str(kind or "waiting"), why=clean(why, WHY_CHARS) or None, **at)

        # 4. The outside lanes' tickets (agentlib/outsidelane.py): with a pull
        #    request that claims it, working; without one, waiting for it.
        #    Nothing of the system's runs on them, so nothing above lists them.
        for ticket in self.outside:
            repo, issue, pr = ticket["repo"], ticket["issue"], ticket.get("pr")
            here = key(repo, issue, pr)
            if here in working or here in waiting:
                continue
            fields = {"outside": {"lane": clean(ticket.get("lane"), 40), "who": clean(ticket.get("who"), 60), "pr_state": ticket.get("pr_state"),
                                  "both": bool(ticket.get("both"))}}
            phrase = outsidelane.phrase({**ticket, "who": fields["outside"]["who"]})
            if ticket.get("both"):
                phrase = say(phrase, f"it also has {self.cfg.label('ready')}: take one off")
            if pr:
                working[here] = self.entry(repo, issue, pr, title=ticket.get("title") or "", stage="outside", why=None, step=None, attempt=None,
                                           account=None, started_at=None, _outside_phrase=phrase, **fields)
            else:
                waiting[here] = self.entry(repo, issue, None, first="issue", title=ticket.get("title") or "", kind="outside", why=None,
                                           _outside_phrase=phrase, **fields)
        # 5. No open pull request of the agents is on no screen: one nothing above
        #    lists says what the plan said of it, or that it said nothing.
        held = {(w.get("repo"), w.get("number")): w for w in reversed(self.plan_waiting)}
        stopped = {(a.get("repo"), a.get("number")) for a in self.actions if a.get("type") == "stuck"}
        acted = {(a.get("repo"), a.get("pr") or a.get("number")): a for a in self.actions}
        for (repo, number), item in self.items.items():
            if not (item.get("pull") and item.get("bot")):
                continue
            issue, wait, act = item.get("issue"), held.get((repo, number)) or {}, acted.get((repo, number)) or {}
            here = key(repo, issue, number)
            if here in working or here in waiting or wait.get("kind") in ("stuck", "blocked") or (repo, number) in stopped or (repo, issue) in stopped \
                    or self.plan_stopped(repo, number) or issue and self.plan_stopped(repo, issue):
                continue      # above, or under "needs a person"
            waiting[here] = self.entry(repo, issue, number, kind="has-pr", why=clean(
                f"its pull request #{number}: {wait.get('why') or act.get('why') or 'this tick said nothing of it'}", WHY_CHARS),
                                       since=_stamp(wait.get("since") or item.get("updated_at")))
        return list(working.values()), list(waiting.values())

    def plan_stopped(self, repo, number) -> bool:
        """Does an item stand still for someone to move? By this tick's plan, which says of the ticket, or of its open pull
        request, that it is stuck or blocked, or what else it waits for. The label alone counts only where the plan says
        nothing (one that lost its start label): it stays on while the merge queue ships the change again (2026-12-23: 14 of
        74 stopped cards stood so, five of them with the Lead beside their open pull request)."""
        here = {(repo, number), (repo, self.pr_of.get((repo, number)))}
        kinds = [wait.get("kind") for wait in self.plan_waiting if (wait.get("repo"), wait.get("number")) in here]
        labels = set((self.items.get((repo, number)) or {}).get("labels") or [])
        return any(kind in ("stuck", "blocked") for kind in kinds) if kinds else bool({self.cfg.label("stuck"), self.cfg.label("blocked")} & labels)

    def needs_person(self) -> list[dict] | None:
        """Open items that carry the stuck or the blocked label and stand still
        by this tick's plan (`plan_stopped`), and the ones this tick marked.
        None when the plan carried no items."""
        stuck, blocked = self.cfg.label("stuck"), self.cfg.label("blocked")
        # A blocked label is over once a person re-applied the start label:
        # the planner then queues or starts the issue, and the start takes
        # the label off.
        again = {(a.get("repo"), a.get("issue")) for a in self.actions if a.get("type") == "work"}
        again |= {(w.get("repo"), w.get("number")) for w in self.plan_waiting if w.get("kind") == "queued"}
        # The planner's own word on each: a run parked on a question, from its Runs ledger line, says which.
        waits = {(w.get("repo"), w.get("number")): w for w in self.plan_waiting if w.get("kind") in ("stuck", "blocked")}
        out, seen = [], set()

        def add(repo, number, kind, why, since, marked=None):
            if (repo, number) in seen:
                return
            seen.add((repo, number))
            issue, pr = self.ids(repo, number)
            item = self.items.get((repo, number)) or {}
            on_pull = bool(item.get("pull"))
            self.needs_runs[(repo, issue, pr)] = item.get("run")
            marked = marked or item.get("marked")
            why = needs_reason(kind, why, marked, waits.get((repo, number)))
            since = since or (marked or {}).get("at")
            out.append(self.entry(repo, issue, pr, first="pr" if on_pull else "issue", kind=kind, why=why, since=_stamp(since)))

        for action in self.actions:
            if action.get("type") == "stuck":
                add(action.get("repo"), action.get("number"), "blocked" if action.get("label") == blocked else "stuck", action.get("why"), self.plan.get("generated_at"),
                    {"by": "this tick", "at": _stamp(self.plan.get("generated_at"))})
        for item in self.items.values():
            labels = set(item.get("labels") or [])
            if not {stuck, blocked} & labels or not self.plan_stopped(item["repo"], item["number"]):
                continue
            if stuck in labels:
                add(item["repo"], item["number"], "stuck", item.get("why"), item.get("since"))
            elif blocked in labels and (item["repo"], item["number"]) not in again:
                add(item["repo"], item["number"], "blocked", item.get("why"), item.get("since"))
        # A pull request the planner holds as blocked or stuck though the label is off: on no screen until
        # 2026-12-22, when 16 of 36 open ones waited so, the oldest for six days.
        listed = {(entry["repo"], entry["issue"]) for entry in out}
        for (repo, number), wait in waits.items():
            item = self.items.get((repo, number)) or {}
            if item.get("pull") and item.get("bot") and (repo, item.get("issue")) not in listed:
                add(repo, number, wait["kind"], wait.get("why"), wait.get("since") or item.get("updated_at"))
        out.sort(key=lambda e: e["since"] or "", reverse=True)
        return out if self.facts is not None or out else None

    def rejections(self) -> list | None:
        """The reviewer's rejections in the window (the review ledger): asked
        for changes, or approved with a risk above low. A refusal by the
        system's own checks is not one."""
        if self.reviews is None:
            return None
        since = self.now - WINDOW
        # A trial repository's (`scope.trial_repos`) never counts as the business's.
        return [
            e for e in self.reviews
            if e.at and e.at >= since and ((e.verdict == "request_changes" and e.error != "checks") or (e.verdict == "approve" and e.risk != "low"))
        ]

    def starts(self) -> list[datetime] | None:
        """When every counted start of the ledger's two months was written."""
        if self.run_lines is None:
            return None
        groups: dict[tuple, list] = {}
        for line in self.run_lines:
            if line.get("trial") or self.cfg.is_trial(line["repo"]):
                continue                    # a trial repository's: never the business's throughput
            groups.setdefault((line["repo"], line["issue"], line["epoch"]), []).append(line)
        return [start["at"] for lines in groups.values() for start in markers.WorkItem(lines).starts if start["at"]]

    def recorded_starts(self, repo, issue) -> int:
        epochs = {}
        for line in self.run_lines or []:
            if (line["repo"], line["issue"]) == (repo, issue):
                epochs.setdefault(line["epoch"], []).append(line)
        return sum(len(markers.WorkItem(lines).starts) for lines in epochs.values())

    def merged(self) -> list[dict] | None:
        if self.facts is None:
            return None
        return [m for m in self.facts.get("merged") or [] if isinstance(m, dict) and _stamp(m.get("at"))]

    def decisions(self) -> list[dict]:
        """The judgement calls agents made and recorded in the last 7 days,
        newest first, at most MAX_DECISIONS: one entry per decision, with
        the work it came with. Text the agents wrote."""
        out = []
        for line in reversed(self.decision_lines or []):
            if line["at"] is None or line["at"] < self.now - WINDOW or not NAME_RE.match(line["repo"]):
                continue
            for decision in line["decisions"]:
                out.append({
                    "repo": line["repo"], "issue": line["issue"], "pr": line["pr"],
                    "what": clean(decision["what"], WHY_CHARS), "why": clean(decision["why"], WHY_CHARS) or None, "undo": clean(decision["undo"], WHY_CHARS) or None,
                    "at": markers.iso(line["at"]), "pr_url": self.link(line["repo"], line["pr"], "pull"), "run_url": self.run_link(line["run"]),
                })
        return out

    def proposed(self, listed: set) -> list[dict]:
        """Tickets that wait for the owner's yes: open issues with the
        `filed` label and without the start label, not stuck, not blocked,
        not marked as working, with no agent pull request, and not already
        listed in another list. Newest first."""
        cfg = self.cfg
        filed, others = cfg.label("filed"), {cfg.label(key) for key in ("ready", "working", "stuck", "blocked")}
        names = {schedule.id: schedule.name for schedule in self.schedule_list}
        out = []
        for item in self.items.values():
            labels, key = set(item.get("labels") or []), (item["repo"], item["number"])
            if item.get("pull") or filed not in labels or labels & others or key in self.pr_of or key in listed:
                continue
            by = self.filed_by.get(key)
            origin = self.origin(item["repo"], item["number"])
            phrase = ("Proposed by the lead" if origin == "lead" else "From Plane, not started" if origin == "plane"
                      else "From Linear, not started" if origin == "linear"
                      else f"Proposed by {names.get(by) or by}" if by else "Proposed")
            # Whose it is to decide (docs/lead.md, "Triage"), from its label.
            lane = triage.lane_of_labels(labels)
            if not lane and cfg.label("builder") in labels:
                # Handed to a builder (a file a ghost cannot open): the coordinator's
                # lane, never the owner's Needs you (2026-12-16: control#3473 and #3322).
                lane = triage.COORDINATOR
            words = plain_words("proposed")
            if lane == triage.QUEUED:
                words["plain"], words["waiting_on"] = "Queued: it starts by itself when a slot frees.", "free_slot"
            elif lane in (triage.COORDINATOR, triage.LEAD):
                words["plain"] = f"Proposed; the {lane} decides it."
            parts = self.split_parts.get(key)
            if parts is None and int(item.get("open_parts") or 0) > 0:
                parts = int(item["open_parts"])         # split by hand into sub-issues, still open
            if parts is not None:
                # Split by the size check: it waits on its parts and is done
                # when they are; not a proposal, no one's to decide.
                phrase = f"Split{SEP}waits on its {parts} parts" if parts else f"Split{SEP}waits on its parts"
                words.update(plain=f"Split into {parts or 'smaller'} parts filed under it; it is done when they are.", waiting_on="other")
                out.append(self.entry(item["repo"], item["number"], None, title=item.get("title") or "", filed_at=_stamp(item.get("created_at")), by=by,
                                      lane="proposed", phrase=phrase, not_yet=True, owner_level=False, **words))
                continue
            starts = self.recorded_starts(*key)
            if starts:
                recorded = f"{starts} recorded {'start' if starts == 1 else 'starts'}"
                phrase = phrase.removesuffix(", not started") + ", " + recorded
                words["plain"] = phrase + "."
            out.append(self.entry(item["repo"], item["number"], None, title=item.get("title") or "", filed_at=_stamp(item.get("created_at")), by=by,
                                  lane="proposed", phrase=phrase, **({"owner_level": lane == triage.OWNER} if lane else {}), **words))
        out.sort(key=lambda entry: (entry["filed_at"] or "", entry["repo"], entry["issue"]), reverse=True)
        return out

    def recent(self, needs, merged, rejected, finished) -> list[dict]:
        out = []
        for item in finished:
            repo, issue, pr = item["repo"], item["issue"], item["pr"]
            entry = self.entry(repo, issue, pr, title=item["title"], outcome="person_finished", at=item["at"], why=None,
                               from_ghost=item["from_ghost"], **self.run_facts(repo, issue, item["at"], None),
                               reviewers=None, gate_model=None, family=self.family_of(repo, issue))
            entry["pr_url"] = entry["url"] = self.link(item["pr_repo"], pr, "pull")
            out.append(entry)
        for m in merged or []:
            repo, issue = m.get("repo"), m.get("issue")
            out.append(self.entry(
                repo, issue, m.get("pr"), title=m.get("title") or "", outcome="merged", at=_stamp(m.get("at")), why=None,
                **self.run_facts(repo, issue, m.get("opened_at"), m.get("run")), reviewers=self.approved_by(m), gate_model=None,
                family=self.family_of(repo, issue),
            ))
        for entry in needs or []:
            if entry["since"]:
                out.append({
                    "repo": entry["repo"], "issue": entry["issue"], "pr": entry["pr"], "title": entry["title"], "outcome": entry["kind"], "at": entry["since"],
                    "why": entry["why"],
                    **self.run_facts(entry["repo"], entry["issue"], entry["since"], self.needs_runs.get((entry["repo"], entry["issue"], entry["pr"]))),
                    "reviewers": None, "gate_model": None, "family": self.family_of(entry["repo"], entry["issue"]),
                    "issue_url": entry["issue_url"], "pr_url": entry["pr_url"], "run_url": entry["run_url"], "url": entry["url"],
                    **({"trial": True} if entry.get("trial") else {}),
                })
        # The work run that recorded a verdict names its account.
        listed = {}
        for run in self.runs or []:
            parsed = markers.parse_run_name(run.get("display_title") or run.get("name") or "")
            if parsed and parsed["kind"] == "work" and run.get("id"):
                listed[run["id"]] = parsed["account"]
        for e in rejected or []:
            family = self.family_of(e.repo, e.issue)
            who = reviewer_words(self.cfg, e.engine, getattr(e, "model", ""))
            why = f"{who} asked for changes" if e.verdict == "request_changes" else f"{who} approved but rated the risk {e.risk}"
            out.append(self.entry(
                e.repo, e.issue, self.pr_of.get((e.repo, e.issue)), run=e.run, outcome="rejected", at=markers.iso(e.at), why=why,
                account=listed.get(e.run) or self.author(e.repo, e.issue, e.at), turns=None, minutes=None, reviewers=None,
                gate_model=(getattr(e, "model", "") or None) if e.engine == "gate" else None, family=family,
            ))
        out.sort(key=lambda entry: entry["at"], reverse=True)
        return out

    def job_labels(self) -> list[tuple]:
        """What jobs on the lab's forge did to the labels of this tick's tickets (the plan's `job_labels`): (repo, number, the sentence)."""
        return [(row["repo"], row["number"], clean(row.get("said"), WHY_CHARS)) for row in self.plan.get("job_labels") or []
                if isinstance(row, dict) and NAME_RE.match(str(row.get("repo") or "")) and isinstance(row.get("number"), int) and row.get("said")]

    def labels_alone(self, cards: list[dict]) -> list[dict]:
        """A card for each such ticket that has none and that this tick does nothing with: nothing else would say why it stands still."""
        there = {(card["repo"], card[key]) for card in cards for key in ("issue", "pr")} | {(e["repo"], e["issue"]) for e in (self.facts or {}).get("person_finished") or []}
        for action in self.actions:
            for on in (action, action.get("words") or {}):        # a start asked for again there names its ticket in its words
                there |= {(on.get("repo"), int(on[key])) for key in ("issue", "pr", "number") if str(on.get(key) or "").isdigit()}
        return [self.entry(repo, *self.ids(repo, number), kind="job-labels", why=said) for repo, number, said in self.job_labels() if (repo, number) not in there]

    def say_labels(self, cards: list[dict]) -> None:
        """The sentence on each such ticket's own card, its pull request's too: whole in `labels_said`, and its first
        change at the end of `plain`, whose own words make room for it."""
        for repo, number, said in self.job_labels():
            first, _, more = said.partition("; ")
            short = f"Its labels: {first.partition(', ')[0]}, " + (first.partition(", ")[2].partition(". ")[0] or "see the tick") + (" (and more)." if more else ".")
            for card in cards:
                if card["repo"] == repo and number in (card["issue"], card["pr"]) and card.get("kind") != "job-labels":
                    card["labels_said"] = said
                    card["plain"] = f"{clean(card.get('plain'), max(PLAIN_CHARS - len(short) - 1, 0))} {short}".strip()[:PLAIN_CHARS]

    def words(self, working, waiting, needs, recent) -> None:
        """`lane` and `phrase` for every entry of the four lists (a proposal
        gets its own when it is made). The one place where what the system
        knows becomes what a screen says."""
        ready = self.cfg.label("ready")
        limit = self.cfg.limit("review_fix_rounds")
        for entry in working:
            if entry["stage"] == "outside":
                entry["lane"], entry["phrase"] = "working", clean(entry.pop("_outside_phrase"), PHRASE_CHARS)
                entry["review_round"], entry["review_rounds"] = None, None
                entry.update(plain=_OUTSIDE_PLAIN.format(who=entry["outside"]["who"], what="their pull request is open"), waiting_on=None, ask=None)
                continue
            fix_round = self.fix_round(entry["repo"], entry["issue"]) if entry["stage"] == "fixing" else None
            # A work run in progress that is a fix round of its attempt.
            number = self.review_round(entry["repo"], entry["issue"]) if entry["stage"] in ("agent", "fixing") else None
            entry["review_round"], entry["review_rounds"] = (number, max(number, limit)) if number else (None, None)
            entry["lane"], entry["phrase"] = "working", working_words(entry["stage"], entry["step"], entry["why"], fix_round,
                                                                     (number, limit) if number else None, entry.get("sandbox_wait"))
            entry.update(plain_words("working", phrase=entry["phrase"], review_round=(number, limit) if number else None))
        for entry in waiting:
            if entry["kind"] == "job-labels":        # `labels_alone`: no wait of the planner's
                entry["lane"], entry["phrase"] = "waiting", say("Waiting", entry["why"])
                entry.update(plain_words("waiting", why=entry["why"], phrase=entry["phrase"]))
                continue
            if entry["kind"] == "dispatch":
                entry["lane"], entry["phrase"] = "waiting", clean(entry.pop("_dispatch_phrase"), PHRASE_CHARS)
                entry.update(plain=entry["phrase"], waiting_on="other", ask=None)
                continue
            if entry["kind"] == "outside" and "_outside_phrase" in entry:
                entry["lane"], entry["phrase"] = "waiting", clean(entry.pop("_outside_phrase"), PHRASE_CHARS)
                entry.update(plain=_OUTSIDE_PLAIN.format(who=entry["outside"]["who"], what="no pull request yet"), waiting_on="other", ask=None)
                continue
            entry["lane"], entry["phrase"] = waiting_words(entry["kind"], entry["why"], ready)
            resumes = None
            if "no Claude account is free" in entry["phrase"]:
                # Queued on an account's usage: when it resumes, from the account's own reading.
                untils, named = self.limit_untils()
                at = resume_at(untils, named, self.now)
                entry["resumes_at"] = markers.iso(at) if at else None
                resumes = resume_words(at, self.now, self.cfg.tz) if at else None
            entry.update(plain_words(entry["lane"], entry["kind"], entry["why"], phrase=entry["phrase"], resumes=resumes,
                                     clock=lambda at: date_words(at, self.now, self.cfg.tz)))
        for entry in needs:
            entry["lane"], entry["phrase"] = "needs_you", say("Blocked" if entry["kind"] == "blocked" else "Stuck", entry["why"])
            entry.update(plain_words("needs_you", entry["kind"], entry["why"], phrase=entry["phrase"]))
        for entry in waiting:
            if entry["phrase"].startswith("Not started") and self.recorded_starts(entry["repo"], entry["issue"]):
                entry["phrase"] = entry["phrase"].replace("Not started", "Restart on hold", 1)
                entry.update(plain_words(entry["lane"], entry["kind"], entry["why"], phrase=entry["phrase"]))
        # Who decides it sets its lane: `needs_you` stays the owner's alone.
        for entry in needs + [e for e in waiting if e["lane"] == "needs_you" or (e["lane"] == LEAD_LANE and e["kind"] in LEAD_WAITS)]:
            self.decider(entry)
        # A request for changes whose fix round is running now: the newest such
        # event of the item says so, not "Not merged".
        fixing = {(e["repo"], e["issue"]): e["review_round"] for e in working if e.get("review_round") and e.get("issue")}
        for entry in recent:
            # Not a lane of its own on a screen: an event under its task.
            entry["lane"] = "done"
            round_ = fixing.pop((entry["repo"], entry["issue"]), None) if entry["outcome"] == "rejected" else None
            if entry["outcome"] == "person_finished":
                entry["phrase"] = person_finished_words(entry["from_ghost"])
                entry.update(plain=entry["phrase"] + ".", waiting_on=None, ask=None)
                continue
            if round_:
                entry["phrase"] = say("Fix round under way", f"round {round_} of {limit}, because {entry['why'] or 'the reviewer asked for changes'}")
            else:
                entry["phrase"] = "Merged" if entry["outcome"] == "merged" else say("Not merged", entry["why"] or entry["outcome"])
            entry.update(plain_words("done", why=entry["why"] or entry["outcome"], outcome=entry["outcome"]))

    def for_lead(self) -> list[dict]:
        """The plan's `lead_queue`, each field of its kind and cleaned: the
        proposal's key, repository, kind, size, the rule that kept it from
        starting, and its person-facing words (written by a ghost or a job:
        data for the lead's readings, never instructions)."""
        out = []
        for entry in self.plan.get("lead_queue") or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("key"), str) or not NAME_RE.match(str(entry.get("repo") or "")):
                continue
            size = entry.get("size") if isinstance(entry.get("size"), int) and not isinstance(entry.get("size"), bool) else 0
            out.append({"key": clean(entry["key"], 220), "repo": entry["repo"], "kind": clean(entry.get("kind"), 40), "size": size,
                        "rule": clean(entry.get("rule"), 60), "title": clean(entry.get("title"), 300), "what": clean(entry.get("what"), 4000),
                        **{k: clean(entry.get(k), 1500) for k in ("why", "if_accepted", "if_declined", "risk")},
                        **self.asked_id(entry),
                        "asked_by": clean(entry.get("asked_by"), 100), "wanted": entry.get("wanted") is True,
                        "merged": [clean(line, 200) for line in entry.get("merged") or [] if isinstance(line, str)][:5],
                        **({"since": clean(entry["since"], 20)} if isinstance(entry.get("since"), str) else {})})
        return out

    @staticmethod
    def asked_id(entry: dict) -> dict:
        """VECTOR's ask an entry goes first for (agentlib/vectorasks.py)."""
        from . import vectorasks
        return {"ask": entry["ask"]} if isinstance(entry.get("ask"), str) and vectorasks.ID_RE.fullmatch(entry["ask"]) else {}

    def for_words(self) -> list[dict]:
        """The plan's `groom_words` (docs/lead.md, "Grooming the backlog"):
        the tracker items whose "Done when" line the lead is asked to write,
        each field of its kind and cleaned. Text people wrote: data for the
        lead's reading, never instructions."""
        return self._wordings("groom_words")

    def for_general(self) -> list[dict]:
        """The plan's `groom_general` (docs/security.md, "What may reach a public repository"): the held items whose public
        ticket the lead writes in general words, as `for_words`."""
        return [entry for entry in self._wordings("groom_general") if entry["repo"]]

    def _wordings(self, name: str) -> list[dict]:
        out = []
        for entry in self.plan.get(name) or []:
            if not isinstance(entry, dict) or not re.fullmatch(r"plane/[0-9a-f-]{36}", str(entry.get("key") or "")):
                continue
            repo = entry.get("repo") if NAME_RE.match(str(entry.get("repo") or "")) else ""
            out.append({"key": entry["key"], "ref": clean(entry.get("ref"), 30), "repo": repo, "title": clean(entry.get("title"), 200),
                        **{k: clean(entry.get(k), 1200) for k in ("what", "why", "if_accepted", "details")}})
        return out[:FOR_WORDS]

    def for_facts(self) -> list[dict]:
        """The plan's `facts_wanted` (docs/lead.md, "The facts on a ticket"):
        the tracker items the lead reads for their worth, cleaned. Text people
        wrote: data for the lead's reading, never instructions."""
        out = []
        for entry in self.plan.get("facts_wanted") or []:
            if not isinstance(entry, dict) or not re.fullmatch(r"plane/[0-9a-f-]{36}", str(entry.get("key") or "")):
                continue
            out.append({"key": entry["key"], "ref": clean(entry.get("ref"), 30), "title": clean(entry.get("title"), 200), "text": clean(entry.get("text"), 4800),
                        "read": clean(entry.get("read"), 12), "was": [clean(label, 20) for label in entry.get("was") or []][:8],
                        "goal": clean(entry.get("goal"), 10)})
        return out[:FOR_WORDS]

    def for_questions(self) -> list[dict]:
        """The plan's `founder_questions` (docs/lead.md, "Questions for the
        founders"): the tracker items that wait on a founder, which the lead
        asks about, each field of its kind and cleaned. Text people wrote:
        data for the lead's reading, never instructions."""
        out = []
        for entry in self.plan.get("founder_questions") or []:
            if not isinstance(entry, dict) or not re.fullmatch(r"(?:plane|linear)/[0-9a-f-]{36}", str(entry.get("key") or "")):
                continue
            repo = entry.get("repo") if NAME_RE.match(str(entry.get("repo") or "")) else ""
            owner = entry.get("owner_only") if entry.get("owner_only") in ("money", "secret", "legal", "send_as_person") else ""
            labels = [clean(label, 60) for label in entry.get("labels") or [] if isinstance(label, str)][:12]
            out.append({"key": entry["key"], "tracker": entry["key"].split("/", 1)[0], "item": entry["key"].split("/", 1)[1],
                        "project": clean(entry.get("project"), 12), "ref": clean(entry.get("ref"), 30), "url": clean(entry.get("url"), 300),
                        "title": clean(entry.get("title"), 200), "text": clean(entry.get("text"), 2000), "truncated": entry.get("truncated") is True,
                        "labels": labels, "state": clean(entry.get("state"), 60), "repo": repo, "owner_only": owner,
                        "ready_label": clean(entry.get("ready_label"), 50), "updated_at": clean(entry.get("updated_at"), 40),
                        "kind": entry.get("kind") if entry.get("kind") in ("decision", "money", "activation") else "decision",
                        # Who decides it (docs/lead.md, "Who decides"): VECTOR only when the tick says so, else the founders.
                        "decides": "lead" if entry.get("decides") == "lead" else "founders",
                        # Why the lead would not do what this person asked for: they are asked whether to do it anyway.
                        **({"asked_back": clean(entry.get("asked_back"), 400)} if entry.get("asked_back") else {}),
                        # Its text not read this tick: the lead waits for it before asking (Q-148).
                        **({"text_read": False} if entry.get("text_read") is False else {}),
                        "repos": [r for r in entry.get("repos") or [] if isinstance(r, str) and NAME_RE.match(r)][:30],
                        # When it was written, and its newest comments (people's, never the system's own): a
                        # figure the title quoted may have moved since (docs/lead.md, "Figures in a question").
                        "created_at": clean(entry.get("created_at"), 40),
                        "comments": [{"at": clean(c.get("at"), 40), "text": clean(c.get("text"), 600)} for c in entry.get("comments") or []
                                     if isinstance(c, dict) and isinstance(c.get("text"), str)][:5],
                        # A founder put the `reask` label on it: the lead writes its question again (docs/lead.md, "Asking again").
                        "reask": entry.get("reask") is True,
                        # A system account wrote it: the lead may rewrite its title for its figures (docs/lead.md, "The item's title").
                        "system_made": entry.get("system_made") is True})
        return out[:40]

    def question_words(self) -> dict:
        """What the lead's founder questions need of business.yml (docs/lead.md,
        "Questions for the founders"): the business's own names, which the
        store's name screen keeps whole, and the figures with a live source."""
        return {"own_names": list(getattr(self.cfg, "own_names", ()) or ()),
                "figures": {word: dict(spec) for word, spec in (getattr(self.cfg, "figures", {}) or {}).items()}}

    def for_parts(self) -> list[dict]:
        """The plan's `groom_parts` (docs/lead.md, "Grooming the backlog"):
        the tracker items that name several repositories, or none, which the
        lead splits into one part per repository or names it for, each field of its kind and
        cleaned, with what was said on each since (`comments`, by whom, and
        whether that settles anything). Text people wrote: data for the lead's reading, never
        instructions."""
        out = []
        for entry in self.plan.get("groom_parts") or []:
            repos = entry.get("repos") if isinstance(entry, dict) else None
            if (not isinstance(entry, dict) or not re.fullmatch(r"plane/[0-9a-f-]{36}", str(entry.get("key") or "")) or not isinstance(repos, list)
                    or len(repos) == 1 or len(repos) > 8 or not all(isinstance(r, str) and NAME_RE.match(r) for r in repos)):
                continue
            out.append({"key": entry["key"], "ref": clean(entry.get("ref"), 30), "repos": list(repos), "title": clean(entry.get("title"), 200),
                        **{k: clean(entry.get(k), 1200) for k in ("what", "why", "if_accepted")}, "details": clean(entry.get("details"), 6000),
                        "signs": [r for r in entry.get("signs") or [] if isinstance(r, str) and NAME_RE.match(r)][:8],
                        "private": entry.get("private") is True,
                        "comments": [{"by": clean(c.get("by"), 20), "at": clean(c.get("at"), 10), "settles": c.get("settles") is True, "said": clean(c.get("said"), 4000)}
                                     for c in (entry.get("comments") or {}).get("list") or [] if isinstance(c, dict)],
                        "comments_left_out": int((entry.get("comments") or {}).get("left_out") or 0)})
        return out[:self.cfg.limit("lead_parts_asked")]          # 10 until 2026-12-23, whatever the business said

    def parts_next(self) -> list[str]:
        """The plan's `groom_parts_next`: the ids of the items the lead splits
        next, whose comments the broker reads for the next tick."""
        return [i for i in self.plan.get("groom_parts_next") or [] if isinstance(i, str) and re.fullmatch(r"[0-9a-f-]{36}", i)][:60]

    def parts_repos(self) -> list[dict]:
        """The plan's `groom_choices`: the repositories the lead may choose
        from for an item that names none: name, what it is, the words it is
        known by, public or not."""
        return [{"repo": e["repo"], "about": clean(e.get("about"), 160),
                 "words": [clean(w, 60) for w in e.get("words") or [] if isinstance(w, str)][:40], "public": e.get("public") is not False}
                for e in self.plan.get("groom_choices") or [] if isinstance(e, dict) and isinstance(e.get("repo"), str) and NAME_RE.match(e["repo"])][:60]

    def kept(self, entries: list) -> None:
        """The card keeper's newest word on each card that waits on a person
        (docs/lead.md, "Keeping the cards true"; the plan's `keeper`), when
        it is newer than the card's own state: `owner`, its plain line is
        the exact action and where to do it; `not_yet`, it says what it
        waits for and is marked `not_yet` (no screen lists it under Needs
        you); `agent`, it is someone else's (`owner_level` false). A `done`
        card's issue is closed: the next tick does not list it."""
        found = self.plan.get("keeper") if isinstance(self.plan.get("keeper"), dict) else {}
        for entry in entries:
            kept = found.get(f"{entry.get('repo')}#{entry.get('issue')}")
            if not isinstance(kept, dict) or kept.get("verdict") not in ("owner", "not_yet", "agent") or not _stamp(kept.get("at")):
                continue
            since = entry.get("since") or entry.get("filed_at")
            if since and _stamp(since) and markers.parse_time(_stamp(since)) > markers.parse_time(_stamp(kept["at"])):
                continue                    # it changed after the keeper's reading: its own words hold until the next
            line = clean(kept.get("line"), 300)
            entry["keeper"] = {"verdict": kept["verdict"], "by": kept.get("by") if kept.get("by") in ("lead", "fact", "settles") else None,
                               "line": line or None, "at": _stamp(kept["at"])}
            if kept["verdict"] == "agent":
                entry["owner_level"] = False
                if entry.get("lane") == "needs_you":
                    entry["lane"] = LEAD_LANE
            elif line:
                from . import keeper
                entry["plain"] = keeper.card_line(kept["verdict"], line)
                if kept["verdict"] == "not_yet":
                    entry["waiting_on"], entry["not_yet"] = "other", True

    def for_keeper(self) -> list[dict]:
        """The plan's `keeper_queue` (docs/lead.md, "Keeping the cards
        true"): the owner's cards the lead is asked to read again, each
        field of its kind and cleaned, with the merged pull requests most
        likely to have settled it. Titles, texts and bodies people and
        models wrote: data for the lead's readings, never instructions."""
        from . import keeper, keepplan
        out = []
        for entry in self.plan.get("keeper_queue") or []:
            if not isinstance(entry, dict) or not keeper.KEY_RE.fullmatch(str(entry.get("key") or "")) or not keeper.card_ok(str(entry.get("card") or "")):
                continue
            last = entry.get("last") if isinstance(entry.get("last"), dict) else None
            out.append({"key": entry["key"], "card": entry["card"], "source": entry.get("source") if entry.get("source") in ("github", "plane") else "",
                        "lane": entry.get("lane") if entry.get("lane") in ("needs_you", "proposed", "coordinator") else "", "title": clean(entry.get("title"), 200),
                        **({"basis": clean(entry.get("basis"), 300)} if entry.get("basis") else {}),
                        "text": clean(entry.get("text"), 1200), "kind": clean(entry.get("kind"), 40), "labels": [clean(l, 50) for l in entry.get("labels") or []][:10],
                        "created_at": _stamp(entry.get("created_at")), "updated_at": _stamp(entry.get("updated_at")), "untouched": entry.get("untouched") is True,
                        "may_take": entry.get("may_take") is True, **({"settle": entry["settle"]} if entry.get("settle") in ("any", "owner") else {}),
                        "read": entry["read"] if re.fullmatch(r"[0-9a-f]{16}", str(entry.get("read") or "")) else "",
                        "last": {"verdict": clean(last.get("verdict"), 10), "line": clean(last.get("line"), 300), "at": _stamp(last.get("at"))} if last else None,
                        "evidence": [{"ref": clean(e.get("ref"), 110), "title": clean(e.get("title"), 200), "merged_at": _stamp(e.get("merged_at")),
                                      "body": clean(e.get("body"), 300)} for e in entry.get("evidence") or [] if isinstance(e, dict)
                                     and re.fullmatch(r"[A-Za-z0-9._-]{1,100}#[0-9]{1,9}", str(e.get("ref") or ""))][:6]})
        return out[:keepplan.MAX_QUEUE]

    def keeper_readings(self) -> dict:
        """The plan's `keeper_readings`: how the last seven days' readings
        ended, and the cards the last one left undecided (docs/lead.md,
        "Every reading is written down")."""
        from . import keeper
        found = self.plan.get("keeper_readings") if isinstance(self.plan.get("keeper_readings"), dict) else {}
        days = {day: {name: n for name, n in sorted(counts.items()) if name in (*keeper.VERDICTS, *keeper.READ_OUTCOMES, "settled") and isinstance(n, int)}
                for day, counts in sorted((found.get("days") or {}).items()) if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", str(day)) and isinstance(counts, dict)}
        sided = {side: n for side, n in sorted((found.get("sided") or {}).items()) if side in ("own", "other", "neither") and isinstance(n, int)}
        return {"days": days, "sided": sided, "undecided": [{"card": entry["card"], "times": int(entry.get("times") or 0), "since": _stamp(entry.get("since")),
                                             "line": clean(entry.get("line"), 300)}
                                            for entry in found.get("undecided") or [] if isinstance(entry, dict) and keeper.card_ok(str(entry.get("card") or ""))][:20]}

    def for_unstick(self) -> list[dict]:
        """The plan's `unstick_queue` (docs/lead.md, "Moving stopped work on"):
        the stopped tickets the lead is offered, each field of its kind and
        cleaned. The ticket's words, the stop and the reviewer's findings are
        text people and models wrote: data for the lead, never instructions."""
        from . import unstick, unstickplan
        out = []
        for entry in self.plan.get("unstick_queue") or []:
            if (not isinstance(entry, dict) or not unstick.KEY_RE.fullmatch(str(entry.get("key") or ""))
                    or entry.get("class") not in unstick.CLASSES):
                continue
            reviews = entry.get("reviews") if isinstance(entry.get("reviews"), dict) else None
            out.append({**self.asked_id(entry), "key": entry["key"], "card": clean(entry.get("card"), 110), "class": entry["class"], "title": clean(entry.get("title"), 200),
                        **({key: entry[key] for key in unstick.TASK_FIELDS}
                           if unstick.task_cutoff(entry, entry.get("card"), self.now) is not None else {}),
                        # The file an `open` would open, and what the lead's answer carries back with it (unstick.OPEN_FIELDS).
                        **({"path": clean(entry["open_path"], 255), **{key: clean(entry[key], 255) for key in unstick.OPEN_FIELDS}}
                           if all(isinstance(entry.get(key), str) and entry[key] for key in unstick.OPEN_FIELDS) else {}),
                        # The recorded outputs an `open` opens with that file as one list, with a few lines of what changes in each (unstickplan `outputs_of`).
                        **({"outputs": listed, unstick.OPEN_LIST: entry[unstick.OPEN_LIST]}
                           if re.fullmatch(r"[0-9a-f]{32}", str(entry.get(unstick.OPEN_LIST) or "")) and (listed := [
                               {"path": clean(row.get("path"), 255), "added": int(row.get("added") or 0), "removed": int(row.get("removed") or 0),
                                "lines": [clean(line, outputs.SHOWN_CHARS) for line in row.get("lines") or []][:outputs.SHOWN_LINES]}
                               for row in entry.get("outputs") or [] if isinstance(row, dict)][:outputs.MOST]) else {}),
                        # The existing tests of that file an `open` may open with it (unstickplan `tests_of`).
                        **({"tests": tests} if (tests := [{"path": clean(test.get("path"), 255), "why": clean(test.get("why"), 120)} for test in entry.get("tests") or []
                                                          if isinstance(test, dict)][:unstickplan.TESTS_SHOWN]) else {}),
                        # The closed files a narrow may open with it (unstickplan `may_open`).
                        **({"files": files} if (files := [clean(path, 255) for path in entry.get("files") or [] if isinstance(path, str)][:unstickplan.FILES_SHOWN]) else {}),
                        "text": clean(entry.get("text"), unstickplan.OPEN_TEXT if entry.get("class") in ("needs_file", "cannot_pass") or entry.get("files") else 1200), "stop": clean(entry.get("stop"), 600),
                        "findings": [clean(f, 200) for f in entry.get("findings") or []][:6],
                        "reviews": {"used": int(reviews.get("used") or 0), "cap": int(reviews.get("cap") or 0)} if reviews else None,
                        "starts": int(entry.get("starts") or 0), "writer": clean(entry.get("writer"), 10),
                        "moves": [m for m in entry.get("moves") or [] if m in unstick.MOVES], "refiled": entry.get("refiled") is True,
                        # What this engine takes in the answer: a follow-up's `same`, and how long a reason (unstickplan `unstick_offer`).
                        **({"leftovers": True} if entry.get("leftovers") is True else {}),
                        **({"why_chars": entry["why_chars"]} if isinstance(entry.get("why_chars"), int) and not isinstance(entry["why_chars"], bool) else {}),
                        # The tick's digest of the card's pull request, comments and hold (unstickplan `unstick_state`).
                        **({"state": entry["state"]} if re.fullmatch(r"[0-9a-f]{16}", str(entry.get("state") or "")) else {})})
        return out[:FOR_UNSTICK]

    def size_check(self) -> list[dict]:
        """The plan's `size_queue` (docs/how-it-works.md, "The size check"):
        the tickets the lead is asked to check, each field of its kind and
        cleaned. The ticket's words, the similar tickets' titles and the
        reviews' findings are text people and models wrote: data for the
        lead's reading, never instructions."""
        out = []
        for entry in self.plan.get("size_queue") or []:
            if (not isinstance(entry, dict) or not isinstance(entry.get("key"), str) or not NAME_RE.match(str(entry.get("repo") or ""))
                    or entry.get("kind") not in ("size", "narrow", "large", "plan") or not isinstance(entry.get("issue"), int)):
                continue

            def whole(value) -> int:
                return value if isinstance(value, int) and not isinstance(value, bool) else 0

            limits, declared = entry.get("limits") or {}, entry.get("declared") or {}
            out.append({"key": clean(entry["key"], 160), "kind": entry["kind"], "repo": entry["repo"], "issue": entry["issue"],
                        "title": clean(entry.get("title"), 200), "text": clean(entry.get("text"), sizecheck.MAX_TEXT + 500), "depth": whole(entry.get("depth")),
                        "max_children": whole(entry.get("max_children")),
                        "limits": {k: whole(limits.get(k)) for k in ("max_changed_lines", "starts_alone_up_to")},
                        "declared": {"kind": clean(declared.get("kind"), 40), "paths": [clean(p, 200) for p in (declared.get("paths") or [])][:20]},
                        "similar": [{"title": clean(x.get("title"), 120), "ended": clean(x.get("ended"), 40)} for x in entry.get("similar") or []
                                    if isinstance(x, dict)][:5],
                        "candidates": [{"issue": whole(x.get("issue")), "title": clean(x.get("title"), 120), "state": clean(x.get("state"), 10)}
                                       for x in entry.get("candidates") or [] if isinstance(x, dict)][:5],
                        "findings": [clean(x, 200) for x in entry.get("findings") or []][:5], "high_risk": entry.get("high_risk") is True})
        return out

    def learning(self) -> dict | None:
        """The plan's `learning`, held to its shape, or None (off)."""
        found = self.plan.get("learning")
        if not isinstance(found, dict) or not isinstance(found.get("enabled"), bool):
            return None
        n, pct = found.get("min_answers"), found.get("agreement_percent")
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in (n, pct)) or not 10 <= n <= 500 or not 80 <= pct <= 100:
            return None
        return {"enabled": found["enabled"], "min_answers": n, "agreement_percent": pct}

    def held_words(self, entry: dict) -> str:
        """Who has a stopped ticket now, in one sentence: VECTOR, or until when it is held back from it (unstickplan `unstick_held`)."""
        held = self.plan.get("unstick_held")
        held = held.get(f"{entry.get('repo')}#{entry.get('issue')}") if isinstance(held, dict) else None
        if isinstance(held, dict) and isinstance(held.get("owner"), str) and held["owner"]:
            return f"It waits for the owner: only they answer {held['owner']}."
        if isinstance(held, dict) and held.get("question") is True:
            return "It waits for the answer to the question its ghost asked."
        try:
            until, times = markers.parse_time(held["until"]), int(held["restarts"])
        except (TypeError, ValueError, KeyError):
            return VECTOR_HAS
        if until <= self.now or times < 1:
            return VECTOR_HAS
        count = {1: "one restart", 2: "two restarts", 3: "three restarts", 4: "four restarts", 5: "five restarts", 6: "six restarts"}.get(times, f"{times} restarts")
        return f"Held back until {date_words(until, self.now, self.cfg.tz)} after {count}, then VECTOR decides."

    def decider(self, entry: dict) -> None:
        """`owner_level` on an entry that needs a person (docs/lead.md,
        "Triage"): false when policy.yml's triage makes it the
        coordinator's, and then its `lane` is `lead` (LEAD_LANE), so no
        screen shows it under the owner's "Needs you"; left out without
        triage (everything is the owner's, as before).
        Its choices then leave out handing it to the coordinator: it is his
        already."""
        from . import unstick
        if entry.get("lane") == LEAD_LANE and entry.get("kind") in LEAD_WAITS:
            # A wait WAIT_RULES gives VECTOR's lane: no founder's decision is in it, with or
            # without triage and the Unstick; its words already name who moves it next.
            entry["owner_level"], entry["triage_lane"] = False, triage.LEAD
            return
        if isinstance(self.plan.get("unstick"), dict) and unstick.classify(entry.get("why")) == "unreviewed":
            # No reviewer could give a verdict: VECTOR moves it on, never the owner's "Needs you" nor a
            # founder's question, with or without triage (the owner's standing rule, 2026-12-09).
            entry["owner_level"], entry["triage_lane"], entry["lane"] = False, triage.LEAD, LEAD_LANE
            entry["plain"] = clean("VECTOR is sorting this out. No reviewer could give a verdict on its pull request: VECTOR re-scopes it, "
                                   "hands it to the other writer, or closes it.", PLAIN_CHARS)
            if isinstance(entry.get("ask"), dict):
                entry["ask"] = {**entry["ask"], "choices": [c for c in entry["ask"].get("choices") or [] if c != "handoff"]}
            return
        if self.triage is None:
            return
        if entry.get("kind") == "cannot-pass" and isinstance(self.plan.get("unstick"), dict):
            # Held before a start as not passable as written (2026-12-09): VECTOR narrows or closes it.
            entry["owner_level"], entry["triage_lane"] = False, triage.LEAD
            entry["phrase"] = lead_step(entry.get("phrase"), "cannot-pass")
            entry["plain"] = clean("VECTOR is sorting this out. As written, a ghost could not pass this ticket: VECTOR narrows it to what can "
                                   "pass, or closes it with the reason.", PLAIN_CHARS)
            if isinstance(entry.get("ask"), dict):
                entry["ask"] = {**entry["ask"], "choices": [c for c in entry["ask"].get("choices") or [] if c != "handoff"]}
            entry["lane"] = LEAD_LANE
            return
        waited = unstick.wait_class(entry.get("kind"), entry.get("why"))
        if waited and isinstance(self.plan.get("unstick"), dict):
            # No founder's decision is in it: VECTOR moves it on, never the owner's "Needs you".
            entry["owner_level"], entry["triage_lane"] = False, triage.LEAD
            entry["phrase"] = lead_step(entry.get("phrase"), waited)
            entry["plain"] = clean("VECTOR is sorting this out. " + {
                "needs_split": "It was too large to start again as written: VECTOR narrows or splits it, or closes it with the reason.",
                "pr_closed": "Its pull request was closed without merging: VECTOR starts it again with a ruling, narrows it, or closes it.",
                "pr_merged": "Its pull request was merged: VECTOR closes it as done, or narrows it to what is left.",
                "not_told": "It changed while nobody was told: VECTOR reads whether it still asks for the same.",
            }[waited], PLAIN_CHARS)
            if isinstance(entry.get("ask"), dict):
                entry["ask"] = {**entry["ask"], "choices": [c for c in entry["ask"].get("choices") or [] if c != "handoff"]}
            entry["lane"] = LEAD_LANE
            return
        if entry.get("kind") == "needs-file" and isinstance(self.plan.get("unstick"), dict):
            # A gated engine path or an existing test a ghost needs opened is VECTOR's to open or re-scope,
            # never the founders' (decided 2026-12-02, replacing "only a person opens a file"; a file no line
            # opens goes to a builder before it waits here).
            path = str(entry.get("why") or "").split(":", 1)[0].strip() or "a protected file"
            entry["phrase"] = (say("Needs a file opened", "a person closed it for this ticket") if ownermerge.CLOSED in str(entry.get("why") or "")
                               else lead_step(entry.get("phrase"), "needs-file"))
            entry["owner_level"], entry["triage_lane"] = False, triage.LEAD
            entry["plain"] = clean(f"It waits for {path}, which a person closed for this ticket: VECTOR can't open it. It goes on once that person's line is gone."
                                   if ownermerge.CLOSED in str(entry.get("why") or "") else
                                   f"VECTOR is sorting this out. A ghost needs {path} opened to do this ticket: VECTOR opens that one file for "
                                   "it or re-scopes the ticket.", PLAIN_CHARS)
            if isinstance(entry.get("ask"), dict):
                entry["ask"] = {**entry["ask"], "choices": [c for c in entry["ask"].get("choices") or [] if c != "handoff"]}
            entry["lane"] = LEAD_LANE
            return
        found = self.triage.get(f"{entry.get('repo')}#{entry.get('issue')}")
        entry["owner_level"] = not (found and found.get("lane") == triage.COORDINATOR)
        # Whose lane it is, for the lead's learning (docs/sessions.md,
        # "Learning"): the owner's own lane is never the lead's to answer. A
        # ticket that is the owner's only because nobody coordinates is not.
        entry["triage_lane"] = found.get("lane") if found and found.get("why") != "no coordinator is set up" else None
        if entry["triage_lane"] == triage.COORDINATOR and isinstance(self.plan.get("unstick"), dict):
            # The lead takes the coordinator's seat on stopped work (docs/lead.md, "Moving stopped
            # work on"): every screen says VECTOR is sorting it out, never "the coordinator".
            entry["triage_lane"] = triage.LEAD
            who, said = self.held_words(entry), str(entry.get("plain") or "")
            fits = who == VECTOR_HAS or len(who) + 1 + len(said) <= PLAIN_CHARS
            entry["plain"] = (f"{who} {said}" if fits else who).strip()[:PLAIN_CHARS]
        if not entry["owner_level"] and isinstance(entry.get("ask"), dict):
            entry["ask"] = {**entry["ask"], "choices": [c for c in entry["ask"].get("choices") or [] if c != "handoff"]}
            if (entry["ask"].get("pick") or {}).get("choice") == "handoff":
                entry["ask"].pop("pick")
        if not entry["owner_level"] or entry["triage_lane"] == triage.LEAD:
            # Not the owner's: the lead's lane, never his "Needs you" (decided 2026-12-03).
            entry["owner_level"], entry["lane"] = False, LEAD_LANE

    def counts(self, needs, merged, rejected, starts) -> dict:
        # A trial repository's work never counts as the business's (business.yml
        # `scope.trial_repos`); its cards are shown, marked `trial`.
        trial = self.cfg.is_trial
        needs = None if needs is None else [e for e in needs if not trial(e["repo"])]
        merged = None if merged is None else [m for m in merged if not trial(str(m.get("repo") or ""))]
        rejected = None if rejected is None else [e for e in rejected if not trial(e.repo)]

        def window(since: datetime) -> dict:
            def marked(kind):
                # Without the plan's items the list holds only what this tick marked.
                if needs is None or self.facts is None:
                    return None
                return len([e for e in needs if e["kind"] == kind and e["since"] and markers.parse_time(e["since"]) >= since])

            complete = merged is not None and bool((self.facts or {}).get("merged_complete", True))
            return {
                "started": None if starts is None else len([at for at in starts if at >= since]),
                "merged": len([m for m in merged if markers.parse_time(m["at"]) >= since]) if complete else None,
                "stuck": marked("stuck"), "blocked": marked("blocked"),
                "rejected": None if rejected is None else len([e for e in rejected if e.at >= since]),
            }

        return {"today": window(schedules_mod.start_of_day_utc(self.now, self.cfg.tz)), "seven_days": window(self.now - WINDOW)}

    def merge_counts(self, merged, finished, counts) -> dict:
        def observed(entries, since):
            return sum(not self.cfg.is_trial(e["repo"]) and markers.parse_time(e["at"]) >= since for e in entries)

        return {
            window: {
                "ghost_merged": observed(merged, since),
                "person_finished": observed(finished, since),
                "ghost_merged_complete": counts[window]["merged"] is not None,
                "person_finished_complete": bool((self.facts or {}).get("person_finished_complete")),
            }
            for window, since in (("today", schedules_mod.start_of_day_utc(self.now, self.cfg.tz)), ("seven_days", self.now - WINDOW))
        }

    def flow(self, working: list, waiting: list, recent: list) -> dict:
        """"Worked on -> fully done" (docs/status-feed.md, `flow`): for each of
        the last FLOW_DAYS local days, the tickets a ghost started (the Runs
        ledger's start lines) and how many of them are fully done now (their
        change is live and its Done when passed, or cannot be checked: the
        planner's Shipping says `live`); and the stuck middle, the cards by
        the step they wait at. Sets each card's `flow_step`."""
        facts = self.facts or {}
        known = isinstance(facts.get("shipping"), list)
        shipped = {(e["repo"], e["pr"]): e["step"] for e in facts.get("shipping") or [] if isinstance(e, dict)} if known else None
        live = {(e["repo"], e["issue"]) for e in facts.get("shipping") or [] if isinstance(e, dict) and e.get("step") == "live"}
        middle: dict = {step: [] for step in FLOW_MIDDLE}
        for name, entries in (("working", working), ("waiting", waiting), ("recent", recent)):
            for entry in entries:
                step = flow_step(name, entry, shipped)
                entry["flow_step"] = step
                if name == "recent" and entry.get("outcome") == "merged":
                    entry["state"] = done_state(step)
                if step in middle and not entry.get("trial") and all((e["repo"], e["issue"], e["pr"]) != (entry["repo"], entry["issue"], entry["pr"])
                                                                     for e in middle[step]):
                    ship = next((e for e in facts.get("shipping") or [] if isinstance(e, dict) and (e.get("repo"), e.get("pr")) ==
                                 (entry["repo"], entry["pr"])), {}) if step in _SHIP_STEPS else {}
                    why = ship.get("why") if step in _SHIP_STEPS else entry.get("why")
                    middle[step].append({"repo": entry["repo"], "issue": entry["issue"], "pr": entry["pr"], "title": entry.get("title"),
                                         "url": entry.get("url"), "why": clean(why, WHY_CHARS) or None,
                                         # How long it has waited (the shift doctor's `shipping_stuck`): since it
                                         # merged, or at the merge since its approval.
                                         **({"since": ship["merged_at"]} if isinstance(ship.get("merged_at"), str) else
                                            self.approved_since(entry) if step == "merge" else {})})
        tz, today = self.cfg.tz, self.now.astimezone(self.cfg.tz).date()
        first = today - timedelta(days=FLOW_DAYS - 1)
        by_day: dict = {}
        groups: dict = {}
        for line in self.run_lines or []:
            if not (line.get("trial") or self.cfg.is_trial(line["repo"])):
                groups.setdefault((line["repo"], line["issue"], line["epoch"]), []).append(line)
        for (repo, issue, _epoch), lines in groups.items():
            # The starts that count (a failed dispatch taken back does not), as `counts.started`.
            for start in markers.WorkItem(lines).starts:
                day = start["at"].astimezone(tz).date() if start.get("at") else None
                if day is not None and first <= day <= today:
                    by_day.setdefault(day, set()).add((repo, issue))
        days, every = [], set()
        for n in range(FLOW_DAYS):
            day = first + timedelta(days=n)
            tickets = sorted(by_day.get(day, set()))
            every |= set(tickets)
            done = [t for t in tickets if t in live]
            days.append({"day": day.isoformat(), "partial": day == today, "worked_on": len(tickets) if self.run_lines is not None else None,
                         "fully_done": len(done) if known and self.run_lines is not None else None,
                         "tickets": [{"repo": r, "issue": i, "done": (r, i) in live if known else None} for r, i in tickets[:FLOW_LISTED]]})
        return {
            "days": days,
            "seven_days": {"worked_on": len(every) if self.run_lines is not None else None,
                           "fully_done": len([t for t in every if t in live]) if known and self.run_lines is not None else None},
            "middle": {step: entries[:FLOW_LISTED] for step, entries in middle.items()},
            "middle_counts": {step: len(entries) for step, entries in middle.items()},
            "shipping_known": known,
            # At most 300 characters, as every text of the feed (docs/status-feed.md, `flow`, says it whole).
            "basis": "worked on: tickets a ghost started that local day; fully done: of those, the ones whose change is live where its "
                     "repository's release flow puts it and whose Done when passed there or cannot be checked; the middle: review, merge, "
                     "lab pin, roll-out, publish, check",
        }

    def ready_held(self) -> dict | None:
        """The planner's line on the ready tickets that did not start
        (`ready_held`): {line, ready, started, held: {class: count}}, the
        system's own words and numbers; null from a plan without it."""
        found = self.plan.get("ready_held")
        if not isinstance(found, dict) or not isinstance(found.get("line"), str):
            return None
        found = dispatchstatus.ready(self.plan)
        held = found.get("held") if isinstance(found.get("held"), dict) else {}
        return {"line": clean(found["line"], READY_LINE_CHARS),
                "ready": found["ready"] if isinstance(found.get("ready"), int) else None,
                "started": found["started"] if isinstance(found.get("started"), int) else 0,
                "selected": found["selected"],
                "held": {str(k)[:40]: v for k, v in held.items() if isinstance(v, int)}}

    def limit_untils(self) -> tuple[dict, set]:
        """({account: when it is used again}, the accounts whose time is the
        reset their limit named) from the plan (`accounts.until`,
        `accounts.until_named`)."""
        info = self.plan.get("accounts") if isinstance(self.plan.get("accounts"), dict) else {}
        named = info.get("until_named") if isinstance(info.get("until_named"), list) else []
        return (info.get("until") if isinstance(info.get("until"), dict) else {}), {str(a) for a in named}

    def accounts(self) -> list[dict]:
        info = self.plan.get("accounts") if isinstance(self.plan.get("accounts"), dict) else {}
        limited = info.get("limited") or {}
        untils = info.get("until") if isinstance(info.get("until"), dict) else {}
        usage = info.get("usage") if isinstance(info.get("usage"), dict) else {}
        hours = self.cfg.limit("account_cooldown_hours")
        out = []
        for number in range(1, int(info.get("count") or 0) + 1):
            at = _stamp(limited.get(str(number)))
            # The reset the limit named; a plan from before that knew only
            # when it was reported, and the cooldown.
            until = _stamp(untils.get(str(number))) or (markers.iso(markers.parse_time(at) + timedelta(hours=hours)) if at else None)
            used = usage.get(str(number)) if isinstance(usage.get(str(number)), dict) else {}
            fraction = used.get("utilization")
            known = isinstance(fraction, (int, float)) and not isinstance(fraction, bool) and used.get("window") in usage_mod.WINDOWS
            out.append({
                "number": number, "state": "resting" if at else "available", "until": until if at else None,
                "utilization": round(float(fraction), 4) if known else None, "window": used.get("window") if known else None,
                "resets_at": _stamp(used.get("resets_at")) if known else None,
                "as_of": _stamp(used.get("as_of")) if known else None,
                # How much of the window went to scheduled jobs and to coding (estimates).
                **{key: round(float(used[key]), 4) for key in ("scheduled", "coding")
                   if known and isinstance(used.get(key), (int, float)) and not isinstance(used.get(key), bool)},
                # The five-hour window, when a run reported it: its share, its reset, how old the reading is.
                **({"five_hour": {"utilization": round(float(five["utilization"]), 4), "resets_at": _stamp(five.get("resets_at")),
                                  "as_of": _stamp(five.get("as_of"))}}
                   if isinstance(five := used.get("five_hour"), dict) and isinstance(five.get("utilization"), (int, float))
                   and not isinstance(five.get("utilization"), bool) else {}),
            })
        return out

    def goals(self) -> dict | None:
        """goals.md as the feed carries it: its status, quarter and day of
        the owner's last yes, and each item's id and text (an objective's
        north star and check too). None when there is none; a goals.md that
        does not load is a warning and None."""
        try:
            held = goals_mod.load()
        except goals_mod.GoalsError as error:
            self.warnings.append(f"goals.md does not load: {error}")
            return None
        if held is None:
            return None
        items = []
        for item in held.items():
            entry = {"id": item.id, "text": clean(item.text, 300)}
            if item.goal:
                entry.update(goal=item.goal, check=clean(item.check, 300))
            items.append(entry)
        return {"status": held.status, "quarter": held.quarter, "reviewed": held.reviewed.isoformat(), "items": items}

    def records(self) -> dict | None:
        """The company's decision records in force, as an index the lead
        routes by (ticket 716; docs/decisions/README.md, "Routing"): each
        record's id, file, title, what it applies to and what it depends on,
        newest first, at most MAX_RECORDS_LISTED. The lead fetches the bodies
        of the ones that apply to a question, by file, through the broker. None
        when the control repository's checkout has no records."""
        folder = os.path.join(config_mod.repo_root(), decisions_mod.FOLDER)
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            return None
        found = []
        for name in names[:decisions_mod.MAX_RECORDS]:
            path = os.path.join(folder, name)
            if not decisions_mod.FILE_RE.match(name) or os.path.islink(path) or not os.path.isfile(path) or os.path.getsize(path) > decisions_mod.MAX_RECORD_BYTES:
                continue
            try:
                with open(path, encoding="utf-8") as handle:
                    record = decisions_mod.parse(name, handle.read())
            except (OSError, UnicodeDecodeError):
                continue
            if record:
                found.append({**record, "file": name})
        live = decisions_mod.in_force(found)
        if not live:
            return None
        items = [{"id": r["id"], "file": r["file"], "title": clean(r["title"], 120),
                  **({"applies": {k: list(v)[:10] for k, v in r["applies"].items() if v}} if r.get("applies") else {}),
                  **({"depends_on": list(r["depends_on"])} if r.get("depends_on") else {})} for r in live[:MAX_RECORDS_LISTED]]
        return {"repo": self.control, "folder": decisions_mod.FOLDER, "items": items, "omitted": len(live) - len(items)}

    def standing(self) -> list | None:
        """The company's standing decisions (docs/lead.md, "Standing decisions";
        agentlib/standing.py): the register in the control repository's
        checkout, each entry held to its shape, newest first. The lead answers
        from it before it would ask a founder. None when there is none; a
        broken file is a warning, never half read."""
        path = os.path.join(config_mod.repo_root(), standing_mod.FILE)
        try:
            if os.path.islink(path) or os.path.getsize(path) > 256 * 1024:
                return None
            with open(path, encoding="utf-8") as handle:
                data = miniyaml.loads(handle.read())
        except (OSError, UnicodeDecodeError):
            return None
        except miniyaml.YamlError as error:
            self.warnings.append(f"{standing_mod.FILE} is not read: {error}")
            return None
        entries, errors = standing_mod.check(data)
        for error in errors[:5]:
            self.warnings.append(f"{standing_mod.FILE}: {error} (left out)")
        return entries or None

    def rules(self) -> list | None:
        """The company's rules (docs/company-rules.md; agentlib/companyrules.py):
        how the system works and what the company decided, each held to its
        shape. The lead puts the ones for it in its frontier calls. None when
        there is none; a broken file is a warning, never half read."""
        path = os.path.join(config_mod.repo_root(), companyrules.FILE)
        try:
            if os.path.islink(path) or os.path.getsize(path) > 512 * 1024:
                return None
            with open(path, encoding="utf-8") as handle:
                data = miniyaml.loads(handle.read())
        except (OSError, UnicodeDecodeError):
            return None
        except miniyaml.YamlError as error:
            self.warnings.append(f"{companyrules.FILE} is not read: {error}")
            return None
        entries, errors = companyrules.feed_entries(data)
        for error in errors[:5]:
            self.warnings.append(f"{companyrules.FILE}: {error} (left out)")
        return entries or None

    def schedules(self) -> list[dict]:
        notes = {s.get("id"): s.get("why") for s in self.plan.get("schedules") or [] if isinstance(s, dict)}
        # Events waiting under a job's caps (agentlib/schedevents.py), the planner's words.
        waiting = {s.get("id"): s.get("events_note") for s in self.plan.get("schedules") or [] if isinstance(s, dict) and s.get("events_note")}
        paused = {s.get("id") for s in self.plan.get("schedules") or [] if isinstance(s, dict) and s.get("paused") is True}
        last: dict[str, dict] = {}
        failures: dict[str, int] = {}
        broken: set = set()
        for run in self.schedule_runs or []:  # newest first
            parsed = markers.parse_run_name(run.get("display_title") or "")
            if parsed and parsed["kind"] == "schedule":
                last.setdefault(parsed["id"], run)
                # Its failed runs in a row, newest first (docs/lead.md, "The owner's lane").
                if parsed["id"] not in broken and run.get("status") == "completed":
                    if run.get("conclusion") == "success":
                        broken.add(parsed["id"])
                    else:
                        failures[parsed["id"]] = failures.get(parsed["id"], 0) + 1
        lane_rule = self.plan.get("owner_lane") is True
        out = []
        for schedule in self.schedule_list:
            run, digest = last.get(schedule.id), self.latest_digest.get(schedule.id)
            outcome = None
            if run:
                outcome = "in_progress" if run.get("status") != "completed" else ("success" if run.get("conclusion") == "success" else "failed")
            started = (_stamp(run.get("run_started_at")) or _stamp(run.get("created_at"))) if run else None
            # What the last run produced, from the records it left: its
            # digest (filed after the run started) and the tickets that digest
            # lists under this run's id.
            words, tickets = {"in_progress": "running", "failed": "failed", "success": "digest filed"}.get(outcome), None
            found, skipped, wrote = None, False, None
            doctor = getattr(schedule, "kind", "digest") == "doctor"
            failure = self.latest_failure.get(schedule.id)
            failed_job, reason = None, None
            if outcome == "failed" and failure and started and failure["created_at"] >= started:
                # Its model did not answer: which, by which route, and what the gateway said.
                words = quiet.failed_words(failure)
                failed_job, reason = "model", runreason.model_reason(words)
            elif outcome == "failed" and run:
                failed_job, reason = self.failed_reason(run)
            if outcome == "success" and digest and started and digest["created_at"] >= started:
                # Which model wrote it: Claude, the gateway's or the lab's.
                wrote = digest.get("wrote")
                if digest["tickets"] is not None:
                    filed = sorted(key for key, by in digest["tickets"].items() if by == run.get("id"))
                    tickets = [{"repo": repo, "issue": issue, "url": self.link(repo, issue, "issues")} for repo, issue in filed][:MAX_TICKETS]
                    words = f"filed a digest and {len(filed)} ticket{'' if len(filed) == 1 else 's'}" if filed else "digest only"
                mark = digest.get("found")
                if tickets:
                    found = True
                elif mark is not None:
                    # The digest's own mark (agentlib/quiet.py): new in
                    # substance, a repeat of the last one, or it filed.
                    found = mark[0]
                    words = "a digest that repeats the last one" if mark[1] == "repeat" else "a new digest"
                elif doctor:
                    # A doctor files a digest only when something changed.
                    found, words = True, "a new digest"
            elif outcome == "success" and digest and ((digest.get("checked") or (None,))[0] == run.get("id") or (doctor and started)):
                # It ran and found nothing new: its inputs were the last written
                # run's (agentlib/quiet.py), or a doctor's findings had not changed.
                words, found, skipped = "checked, nothing new", False, True
            upcoming = next_time(schedule, self.now, self.cfg.tz)
            # For the Schedules screen (docs/sessions.md): a run a person
            # started by hand (not the tick's bot), how long a finished run
            # took, and why the tick held a due job (its fixed words).
            actor = ((run or {}).get("triggering_actor") or (run or {}).get("actor") or {}).get("login")
            ended = _stamp((run or {}).get("updated_at")) if outcome in ("success", "failed") else None
            duration = None
            if started and ended:
                duration = max(0, int((markers.parse_time(ended) - markers.parse_time(started)).total_seconds()))
            why = str(notes.get(schedule.id) or "")
            held = held_note(why)
            out.append({
                "id": schedule.id, "name": schedule.name, "when": schedule.when, "next_at": None if schedule.id in paused else (markers.iso(upcoming) if upcoming else None),
                "paused": schedule.id in paused,
                "note": clean(notes.get(schedule.id), WHY_CHARS) or None,
                "last_run_at": started, "last_outcome": outcome, "last_run_url": self.run_link(run.get("id")) if run else None,
                "last_words": words, "tickets": tickets, "last_found": found, "last_skipped": skipped, "last_wrote": wrote,
                "last_by_hand": bool(run) and actor not in (None, ACTIONS_BOT, self.cfg.bot_login), "last_duration_s": duration,
                # Why it failed, in the engine's own words (agentlib/runreason.py), and which job.
                "last_reason": reason, "last_failed_step": failed_job,
                # A late run of a missed slot (docs/schedules.md, "A late run"): its name ends in "(late)".
                "last_late": bool(run) and bool((markers.parse_run_name((run or {}).get("display_title") or "") or {}).get("late")),
                "held": clean(held, WHY_CHARS) if held else None,
                "events_note": clean(waiting.get(schedule.id), WHY_CHARS) if waiting.get(schedule.id) else None,
                # A failed run is never the owner's under the owner's-lane rule:
                # the system's while it runs again, the coordinator's after two.
                **({"failures": failures.get(schedule.id, 0), "last_for": "coordinator" if failures.get(schedule.id, 0) >= 2 else "system"}
                   if lane_rule and outcome == "failed" else {}),
                "digest_at": digest["created_at"] if digest else None, "digest_url": self.link(self.control, digest["number"], "issues") if digest else None,
                **({"projects": projecthealth.newest(self.health_digests.get(schedule.id, []))[:MAX_PROJECTS]} if getattr(schedule, "rota", "") else {}),
            })
        return out

    def feed(self) -> dict:
        self.load()
        working, waiting = self.working_and_waiting()
        needs, merged, rejected, starts = self.needs_person(), self.merged(), self.rejections(), self.starts()
        facts = self.facts or {}
        finished = facts.get("person_finished") or []
        finished_keys = {(item["repo"], item["issue"]) for item in finished}
        working = [entry for entry in working if (entry["repo"], entry["issue"]) not in finished_keys]
        waiting = [entry for entry in waiting if (entry["repo"], entry["issue"]) not in finished_keys]
        needs = None if needs is None else [entry for entry in needs if (entry["repo"], entry["issue"]) not in finished_keys]
        visible_rejections = [e for e in rejected or [] if (e.repo, e.issue) not in finished_keys]
        recent = self.recent(needs, merged, visible_rejections, [e for e in finished if markers.parse_time(e["at"]) >= self.now - WINDOW])
        listed = {(entry["repo"], entry["issue"]) for entry in working + waiting + (needs or []) if entry["issue"]}
        proposed = self.proposed(listed)
        decided = self.decisions()
        waiting += self.labels_alone([*working, *waiting, *(needs or []), *proposed])
        self.words(working, waiting, needs or [], recent)
        for entry in [*working, *waiting, *(needs or []), *recent]:
            if entry.get("trial") and isinstance(entry.get("phrase"), str) and not entry["phrase"].startswith(TRIAL_MARK):
                entry["phrase"] = TRIAL_MARK + entry["phrase"]
        self.kept((needs or []) + [e for e in waiting if e["lane"] in ("needs_you", LEAD_LANE)] + proposed)
        self.say_labels([*working, *waiting, *(needs or []), *proposed])
        counts = self.counts(needs, merged, rejected, starts)
        merge_counts = self.merge_counts(merged or [], finished, counts)
        flow = self.flow(working, waiting, recent)
        finished_cards = [e for e in recent if e["outcome"] == "person_finished"]
        for entry in finished_cards:
            del entry["outcome"]
        recent = [e for e in recent if "outcome" in e]
        show_merge_counts = any(m["person_finished"] or not (m["ghost_merged_complete"] and m["person_finished_complete"])
                                for m in merge_counts.values())
        # How many entries each lane holds, before any list is cut. An entry
        # of `waiting` can stand in the `working`, `needs_you` or `lead` lane,
        # or in none (`ignored`).
        # A trial repository's cards are in no lane's count.
        counted = lambda entries: [e for e in entries if not e.get("trial")]  # noqa: E731
        asking = [e for e in counted(needs or []) + counted([e for e in waiting if e["lane"] in ("needs_you", LEAD_LANE)]) if not e.get("not_yet")]
        sizes = {
            # Only what is the owner's (docs/lead.md, "Triage").
            "needs_you": len([e for e in asking if e["lane"] == "needs_you"]),
            # What needs a person but triage made someone else's (VECTOR's):
            # never under the owner's Needs you, but counted, so no screen
            # says "Nothing needs you" over cards it cannot account for.
            LEAD_LANE: len([e for e in asking if e["lane"] == LEAD_LANE]),
            "proposed": len([e for e in proposed if not e.get("not_yet")]),
            "working": len(counted(working)) + len(counted([e for e in waiting if e["lane"] == "working"])),
            "waiting": len(counted([e for e in waiting if e["lane"] == "waiting"])),
            "done": len(counted(recent)) + len(counted(finished_cards)),
        }
        return {
            "schema": SCHEMA,
            "generated_at": markers.iso(self.now),
            "stale_after": markers.iso(self.now + STALE),
            "business": self.cfg.business,
            "control_repo": f"{self.org}/{self.control}",
            "timezone": self.cfg.timezone,
            "enabled": self.enabled,
            "tick_url": self.run_link(self.run_id),
            "driver": self.driver,
            # Which engine commit this control repository carries (.engine.json,
            # scripts/engine.py take), or null for a copy never taken that way.
            "engine": engine_marker(),
            # The repositories in scope, by name (the lead reads them from
            # the mirror, docs/lead.md).
            "repos": sorted(str(r.get("repo")) for r in ((self.plan.get("repos") or {}).get("included") or []) if isinstance(r, dict) and NAME_RE.match(str(r.get("repo") or ""))),
            "headline": headline(sizes, counts["today"]["merged"]),
            # Why the ready tickets did not start this tick, in one line
            # (the planner's `ready_held`), and its numbers by what held them.
            "ready_held": self.ready_held(),
            # Completed work whose review waits for its reviewers' plan to reset
            # (the planner's `review_waits`): each ticket and when.
            **({"review_waits": waits} if (waits := review_waits(self.plan)) else {}),
            # ... and all of them as one number with the first of those times, for the shift doctor's digest.
            **({"review_waiting": waiting_} if (waiting_ := review_waiting(self.plan)) else {}),
            # Blockers that no longer exist in the tracker, whose waits were let go (the planner's
            # `missing_blockers`), for the shift doctor's `missing_blockers` check.
            **({"missing_blockers": whole.first("the feed's missing blockers", [r for r in self.plan["missing_blockers"] if isinstance(r, str)], 50)}
               if isinstance(self.plan.get("missing_blockers"), list) and self.plan["missing_blockers"] else {}),
            # Where each scheduled job's findings stand (the planner's `report_work`),
            # for the shift doctor's `report_work` check (agentlib/doctor.py).
            "report_work": self.plan.get("report_work") if isinstance(self.plan.get("report_work"), dict) else {},
            # The ended tickets of what a doctor still finds (the planner's `ended_found`), for the doctor to file again.
            "ended_findings": self.plan.get("ended_findings") if isinstance(self.plan.get("ended_findings"), dict) else None,
            # The tracker's lanes and their longest-unchanged items (the planner's `tracker_lanes`),
            # for the shift doctor's `tracker_lanes` check.
            # The founders' answers nothing followed (the planner's `carry_answers`), for the shift doctor's `owner_answers` check.
            "answers_unmoved": whole.first("the feed's answers nothing followed", [a for a in (self.plan.get("status") or {}).get("answers_unmoved") or [] if isinstance(a, dict)], 60),
            "owner_answers": whole.first("the feed's answers of the founders'", [a for a in self.plan.get("owner_answers") or [] if isinstance(a, dict)], 60),
            "tracker_lanes": self.plan.get("tracker_lanes") if isinstance(self.plan.get("tracker_lanes"), dict) else {},
            # The items a ghost was left on (agentlib/idleghost.py), for its `idle_ghost` check.
            "idle_ghosts": self.plan.get("idle_ghosts") if isinstance(self.plan.get("idle_ghosts"), dict) else {},
            # The broker's queue of the lead's requests (the planner's `lead_backlog`), for the shift doctor's `lead_backlog`.
            "lead_backlog": self.plan.get("lead_backlog") if isinstance(self.plan.get("lead_backlog"), dict) else {},
            # The lead's tracker items accepted and not filed (the planner's `unfiled_tickets`), for the shift doctor.
            "unfiled_tickets": self.plan.get("unfiled_tickets") if isinstance(self.plan.get("unfiled_tickets"), dict) else {},
            # What waits in the owner's Needs you and how much of it is not his
            # (the planner's `owner_list`), for the shift doctor's `owner_list` check.
            "owner_list": self.plan.get("owner_list") if isinstance(self.plan.get("owner_list"), dict) else {},
            # `needs_you`'s `others` is the `lead` lane's count again, for a reader
            # written before that lane (schema 1, docs/status-feed.md).
            "lanes": [{"id": lane, "title": title, "count": sizes[lane], **({"others": sizes[LEAD_LANE]} if lane == "needs_you" else {})} for lane, title in LANES],
            "counts": counts,
            **({"merge_counts": merge_counts} if show_merge_counts else {}),
            # Worked on -> fully done, each day, and the stuck middle by step.
            "flow": flow,
            "accounts": self.accounts(),
            "working": working,
            "waiting": waiting,
            "needs_person": needs or [],
            "proposed": proposed[:MAX_PROPOSED],
            # Every proposal's ticket, the ones `proposed` leaves out too: what the
            # session store's run carries (agentlib/sessions.py `carried_event`).
            "proposed_refs": [{"repo": e["repo"], "issue": e["issue"]} for e in proposed
                              if isinstance(e, dict) and isinstance(e.get("repo"), str) and isinstance(e.get("issue"), int)],
            # Those left out, each whole, for their cards: one a ghost worked on, or the size check split, stands in the lane of
            # that time until it hears where it is now (2026-12-23: eight stood with the Lead as stopped, the oldest a week).
            # Those come first, so that a cut (`fit_file`) takes the ones whose card never said anything else.
            "proposed_more": sorted(proposed[MAX_PROPOSED:], key=lambda e: not (e.get("not_yet") or self.recorded_starts(e["repo"], e["issue"]))),
            # The routine proposals that wait for the lead's decision
            # (docs/lead.md, "Triage"): what the lead reads to decide them.
            "for_lead": self.for_lead(),
            # The tracker items whose "Done when" the lead writes (docs/lead.md,
            # "Grooming the backlog"): never a question to a person.
            "for_words": self.for_words(),
            "for_general": self.for_general(),
            "for_facts": self.for_facts(),
            # The tracker items that name several repositories, which the lead
            # splits into one part per repository (only when there are any).
            # How many of them the lead splits in one pass (business.yml `limits.lead_parts_per_pass`).
            **({"for_parts": parts, "parts_per_pass": self.cfg.limit("lead_parts_per_pass"), "parts_repos": self.parts_repos()} if (parts := self.for_parts()) else {}),
            **({"parts_next": following} if (following := self.parts_next()) else {}),
            **({"for_questions": questions, "question_words": self.question_words()} if (questions := self.for_questions()) else {}),
            # Whether `for_questions` names every item that waits on a founder (mirror only): the lead takes back
            # a question whose item is missing only from a whole list (lead/asking.py `settle_open`).
            "questions_whole": self.plan.get("founder_questions_whole") is True,
            # The owner's cards the lead reads again (docs/lead.md, "Keeping
            # the cards true"): stale ones are resolved, handed on, rewritten
            # or parked, each by code after the lead's two readings agree.
            "for_keeper": self.for_keeper(),
            **({"keeper_readings": self.keeper_readings()} if self.plan.get("keeper_readings") else {}),
            # The tickets the lead is asked to check for size before they start,
            # or before they go to a person (docs/how-it-works.md, "The size check").
            "size_check": self.size_check(),
            # The stopped tickets the lead is offered, and its moves of the day
            # (docs/lead.md, "Moving stopped work on"): only with policy.yml's `unstick`.
            # The private repositories whose content a website publishes (business.yml `public_guard.sites`): what may
            # be written there is public, so no log of the lab is read for their tickets (docs/lab-reads.md).
            "site_repos": sorted(self.cfg.public_sites),
            **({"for_unstick": self.for_unstick(), "unstick": self.plan["unstick"]} if isinstance(self.plan.get("unstick"), dict) else {}),
            # Whether the lead learns the owner's answers, and the bar for
            # offering a kind (policy.yml `learning`; docs/lead.md): only
            # with the block.
            **({"learning": self.learning()} if self.learning() else {}),
            "recent": recent[:RECENT],
            **({"person_finished": finished_cards[:RECENT]} if finished_cards else {}),
            "schedules": self.schedules(),
            # The business's goals (docs/goals.md), for the lead to read a
            # change against; null when there is no goals.md.
            "goals": self.goals(),
            # The company's decision records in force, by id, title and what
            # each applies to: the lead loads the ones a question touches
            #. Titles and routing only, at most MAX_RECORDS_LISTED.
            "records": self.records(),
            # The company's standing decisions (standing-decisions.yml): what the lead answers from before it
            # would ask a founder, with the rule cited (docs/lead.md, "Standing decisions").
            "standing": self.standing(),
            # The company's rules (company-rules.yml): the lead's frontier calls carry the ones for it
            # (docs/company-rules.md).
            "rules": self.rules(),
            "decisions": decided[:MAX_DECISIONS],
            "warnings": [clean(warning, WHY_CHARS) for warning in self.warnings],
            "ignored": len([e for e in waiting if e["lane"] is None]),
            "omitted": {
                "working": 0, "waiting": 0, "needs_person": 0, "proposed": max(0, len(proposed) - MAX_PROPOSED), "recent": max(0, len(recent) - RECENT), "warnings": 0,
                "decisions": max(0, len(decided) - MAX_DECISIONS),
                **({"person_finished": max(0, len(finished_cards) - RECENT)} if finished_cards else {}),
            },
            # The same, by the section a reader shows them in (feedtext.display_lane).
            "omitted_lanes": _by_lane({"proposed": proposed[MAX_PROPOSED:], "recent": recent[RECENT:], "person_finished": finished_cards[RECENT:]}),
            # The lists Plan and this feed (all of it above) cut with work left out (agentlib/whole.py), for the shift doctor's `lists_cut`.
            **({"cuts": cuts} if (cuts := lists_cut(self.plan)) else {}),
        }


def lists_cut(plan: dict) -> list:
    """[{what, kept, of}]: what the plan says it cut, and what this process
    did, at most whole.MAX_CUTS."""
    theirs = [{"what": clean(c["what"], 120), "kept": c["kept"], "of": c["of"]} for c in (plan.get("cuts") if isinstance(plan.get("cuts"), list) else [])
              if isinstance(c, dict) and isinstance(c.get("what"), str) and all(isinstance(c.get(k), int) and not isinstance(c.get(k), bool) for k in ("kept", "of"))]
    named = {c["what"] for c in theirs}
    return (theirs + [c for c in whole.cuts() if c["what"] not in named])[:whole.MAX_CUTS]


MAX_REVIEW_WAITS = 20
_UNTIL_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


def review_waiting(plan: dict) -> dict:
    """{"count", "until"}: how many finished changes wait for a reviewer
    because the reviewers' plans are spent (all of the plan's `review_waits`,
    where the list below stops at MAX_REVIEW_WAITS), and the first time one
    of them is asked for again. {} when none does."""
    times = [w["until"] for w in plan.get("review_waits") or [] if isinstance(w, dict) and isinstance(w.get("until"), str) and _UNTIL_RE.fullmatch(w["until"])]
    return {"count": len(times), "until": min(times)} if times else {}


def review_waits(plan: dict) -> list:
    """The plan's `review_waits` as the feed carries them:
    [{"repo", "issue", "until"}], at most MAX_REVIEW_WAITS, soonest reset
    first; anything not of that shape is left out."""
    out = [{"repo": w["repo"], "issue": w["issue"], "until": w["until"]} for w in plan.get("review_waits") or []
           if isinstance(w, dict) and isinstance(w.get("repo"), str) and NAME_RE.match(w["repo"]) and isinstance(w.get("issue"), int)
           and not isinstance(w.get("issue"), bool) and w["issue"] > 0 and isinstance(w.get("until"), str) and _UNTIL_RE.fullmatch(w["until"])]
    return sorted(out, key=lambda w: (w["until"], w["repo"], w["issue"]))[:MAX_REVIEW_WAITS]


def held_note(why: str) -> str | None:
    """The planner's `why` for a job, when it says why a due run did not
    start (the Schedules screen's missed reasons, docs/sessions.md "Why a run
    is missing"): held for an account or the engine's load, its tries used,
    its run before still going, GitHub down, its one late run held, or no
    version of it for the lab's forge."""
    if (why.startswith(("due, but", "not started while")) or "without filing a digest" in why or why == "its run is in progress"
            or "run was missed; it runs once, late, but" in why or why == forgejobs.HELD):
        return why
    return None


def build(cfg: Config, gh, plan: dict, schedule_list, now: datetime, enabled: bool = True, run_id: int = 0, driver: str | None = None,
          ledgers: dict | None = None) -> dict:
    """The feed, from this tick's plan (after it was carried out) and from
    what the control repository itself holds. `gh` needs to read this
    repository's issues and workflow runs, nothing else. `driver` is what
    started the tick that builds it (`driver_of`), if that is known.
    `ledgers`: the store's lines the tick fetched (agentlib/ledgerread.py),
    read first; GitHub's the fallback."""
    return _Feed(cfg, gh, plan, schedule_list, now, enabled, run_id, driver, ledgers).feed()


def driver_of(event: str, by: str, actor: str, triggering_actor: str) -> str | None:
    """What started this tick, from the run's own context, or None when
    that does not say: `schedule` for GitHub's schedule; `heartbeat` for a
    dispatch that says so AND was made with a workflow's own token (the
    heartbeat's: a person who types `by=heartbeat` is not the heartbeat);
    `event` likewise for a review or a run that ended and woke it
    (scripts/wake_tick.py, `by` review or work).
    A tick a person started is neither."""
    if event == "schedule":
        return "schedule"
    # The doorbell's early tick (`bell`) is the heartbeat's too: it starts it.
    if event == "workflow_dispatch" and by in ("heartbeat", "bell") and actor == ACTIONS_BOT and triggering_actor == ACTIONS_BOT:
        return "heartbeat"
    if event == "workflow_dispatch" and by in EVENT_WAKES and actor == ACTIONS_BOT and triggering_actor == ACTIONS_BOT:
        return "event"
    return None


# -------------------------------------------------------- the Status issue

def _by_lane(cut_off: dict) -> dict:
    """How many entries cut from each list (`cut_off`: list -> the entries
    left out) stand in each section a reader shows (feedtext.display_lane)."""
    out = {lane: 0 for lane in [*feedtext.HOMES.values(), feedtext.OTHERS]}
    for name, entries in cut_off.items():
        for entry in entries:
            lane = feedtext.display_lane(entry, name) if isinstance(entry, dict) else None
            if lane in out:
                out[lane] += 1
    return out


def _owner_first(entries: list, name: str) -> list:
    """A list in the order it is cut from its end: the owner's Needs-you
    cards first, so the cut takes everything else before one of them."""
    if name not in ("needs_person", "waiting"):
        return list(entries)
    mine = [e for e in entries if isinstance(e, dict) and feedtext.display_lane(e, name) == "needs_you"]
    return mine + [e for e in entries if not (isinstance(e, dict) and feedtext.display_lane(e, name) == "needs_you")]


def _cut(feed: dict, most: int) -> dict:
    """The feed with every list cut from its end to `most` entries, never
    fewer than one while it has any, and `omitted` / `omitted_lanes` saying
    how many each list and each section lost."""
    cut = dict(feed)
    omitted, by_lane = dict(feed.get("omitted") or {}), dict(feed.get("omitted_lanes") or _by_lane({}))
    for name in feedtext.LISTS:
        if name == "person_finished" and name not in feed:
            continue
        entries = _owner_first(feed.get(name) or [], name)
        cut[name] = entries[:max(1, most)]
        omitted[name] = int(omitted.get(name) or 0) + len(entries) - len(cut[name])
        for lane, n in _by_lane({name: entries[len(cut[name]):]}).items():
            by_lane[lane] = int(by_lane.get(lane) or 0) + n
    cut["omitted"], cut["omitted_lanes"] = omitted, by_lane
    return cut


# What only the lead reads, from the mirror (docs/lead.md): never in the
# Status issue (`publish` drops it before it draws). The tick's file keeps it.
MIRROR_ONLY = ("for_lead", "for_words", "for_general", "for_facts", "for_parts", "parts_next", "parts_per_pass", "parts_repos", "for_questions", "question_words", "questions_whole", "for_keeper", "keeper_readings", "size_check", "for_unstick", "unstick", "site_repos", "learning", "goals", "records", "standing", "rules", "proposed_refs", "proposed_more")


# What the tick's own file of the feed may hold (status.py `keep`): the
# account broker's MAX_FEED_BYTES (4 MiB) less a margin. The session step and
# the shift doctor read every entry from it (decided 2026-12-01: cut to the issue's length, it held
# two entries a list, and most cards in the session store never heard their
# tickets had moved on). The mirror step cuts its own copy again to what the
# broker it meets says it takes (scripts/feed_mirror.py `broker_takes`), so
# the file never waits on the broker's roll. 250000 until 3 Dec 2026, when one
# tick's feed was 248,720 bytes and VECTOR's queue had to widen;
# 1000000 until 24 Dec 2026, when it was 992,473. Nothing but our own number
# held it there: the kept file may be 16 MiB (session_tick.MAX_INPUT_BYTES).
FILE_FEED_BYTES = 4000000
# What the mirror step sends the broker at most, whatever the broker takes:
# the lab's screens read that copy, and the one that takes the least is the
# Lab board, 2 MiB of an answer (its fleet.py MAX_BYTES), past which it
# shows nothing at all; VECTOR's bridge takes 4 MiB (BRODEC's fleet.rs MAX_BODY),
# the lead 24 MiB. The answer is a little larger than the feed (its envelope,
# and five characters as escapes), so this stays well under. Raise it when
# those readers take more.
MIRROR_FEED_BYTES = 1572864
# The schedule runs the feed reads for each job's last run: a twice-a-week
# job's last run is up to 4 days old, a weekly one's 7.
SCHEDULE_RUN_DAYS = 8
SCHEDULE_RUN_PAGES = 10
# Items the lead is asked to write a "Done when" for, as the planner chose
# them (planner GROOM_WORDS_ASKED). 4 until 2 Dec 2026: the planner chose 24
# from #1070 on, and this cut them back to 4 (about 1 KB each).
FOR_WORDS = 24
# Stopped tickets the lead is offered a tick (`for_unstick`), as the planner
# queued them (unstickplan MAX_QUEUE). 4 until 3 Dec 2026, with 47 blocked or
# stuck; 16 until 2026-12-20, with unstickplan MAX_READS.
FOR_UNSTICK = 32


def fit_file(feed: dict, limit: int = FILE_FEED_BYTES) -> dict:
    """The feed for the tick's file: whole when its JSON fits in `limit`
    bytes, else without the end of `proposed_more` (the proposals no screen
    lists), else its lists cut from their ends, all to the same length but
    never to nothing. `omitted` and `omitted_lanes` say how many entries
    each lost."""
    def size(doc: dict) -> int:
        return len(json.dumps(doc, ensure_ascii=True, separators=(",", ":")))
    if size(feed) <= limit:
        return feed
    more = feed.get("proposed_more") or []
    if more:
        kept, room = [], limit - size({**feed, "proposed_more": [], "omitted": {**(feed.get("omitted") or {}), "proposed_more": len(more)}})
        for entry in more:
            room -= size(entry) + 1
            if room < 0:
                break
            kept.append(entry)
        feed = {**feed, "proposed_more": kept, "omitted": {**(feed.get("omitted") or {}), "proposed_more": len(more) - len(kept)}}
    cut = feed
    for most in (None, 200, 100, 40, 20, 10, 5, 2, 1):
        cut = dict(feed) if most is None else _cut(feed, most)
        if size(cut) <= limit:
            return cut
    return cut


def status_body(feed: dict) -> str:
    """The Status issue's body: a summary of the feed, at most
    STATUS_BODY_LIMIT characters, and nothing only the lead reads."""
    return status_fit(feed)["body"]


def status_fit(feed: dict) -> dict:
    """How the Status issue's body fits STATUS_BODY_LIMIT
    (feedtext.summary_fit): the body, and whether even one card a list
    passed the limit so its text was cut. The shift doctor reads it."""
    return feedtext.summary_fit({k: v for k, v in feed.items() if k not in MIRROR_ONLY}, STATUS_BODY_LIMIT)


def unchanged(old_body: str, feed: dict, now: datetime) -> bool:
    """Does the issue already show this feed, written less than an hour ago?

    The old body's own times (its last line) are put into the new feed and
    the whole body is made again. Equal text means that only the times would
    change; it also means nobody edited the body by hand, because an edited
    one is not what this code would write. White space is not compared: what
    GitHub does to line ends is not this code's to know."""
    old = feedtext.summary_times(old_body)
    if old is None:
        return False
    if not timedelta(0) <= now - markers.parse_time(old["generated_at"]) < REFRESH:
        return False
    return status_body(dict(feed, **old)).split() == str(old_body).split()


def publish(cfg: Config, gh, feed: dict, now: datetime) -> tuple[str, int]:
    """Write the feed's summary into the `Status` issue of the control repo:
    found by its exact title and the state label like the ledgers, made on
    first use, open or closed. Returns (`created`, `updated` or `unchanged`,
    the issue's number). The body is rewritten only when it would differ in
    more than its times, or when it is an hour old; editing a body notifies
    nobody."""
    body = status_body(feed)
    issue = runtime.titled_issue(gh, cfg, STATUS_TITLE, body, create=False)
    if issue is None:
        return "created", runtime.titled_issue(gh, cfg, STATUS_TITLE, body)["number"]
    if unchanged(issue.get("body") or "", feed, now):
        return "unchanged", issue["number"]
    gh.update_issue(cfg.org, cfg.control_repo, issue["number"], body)
    return "updated", issue["number"]
