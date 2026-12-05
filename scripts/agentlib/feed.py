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
from datetime import datetime, timedelta, timezone

from . import config as config_mod, decisions as decisions_mod, feedtext, ledgerread, goals as goals_mod, markers, planner as planner_mod, projecthealth, quiet, runtime, sanitizer, schedules as schedules_mod, triage, usage as usage_mod, verdict as verdict_mod
from .config import Config, NAME_RE
from .github import ACTIONS_BOT, GitHubError
from . import dispatchstatus

__all__ = [
    "SCHEMA", "STATUS_TITLE", "DRIVERS", "collect", "build", "driver_of", "publish", "fit", "clean", "explain", "next_time", "JOB_STEPS",
    "LANES", "LEAD_LANE", "SEP", "WAIT_RULES", "WAIT_ELSEWHERE", "FLOW_DAYS", "FLOW_MIDDLE", "FLOW_STEPS", "flow_step", "say", "working_words", "waiting_words", "headline", "run_record", "held_note",
]

SCHEMA = 1
STATUS_TITLE = "Status"
# `driver`: what started the tick that wrote the feed.
DRIVERS = ("heartbeat", "schedule", "event")
# What scripts/wake_tick.py says when a review or a run that ended woke the tick.
EVENT_WAKES = ("review", "work")
STATUS_BODY_LIMIT = 60000          # GitHub refuses an issue body over 65536 characters
WINDOW = timedelta(days=7)         # `recent`, and the second window of `counts`
REFRESH = timedelta(minutes=55)    # an unchanged feed is written again after this: at least once an hour
STALE = timedelta(minutes=90)      # a feed older than this was not written by a running tick
RECENT = 20
STEER_WINDOW = timedelta(days=14)  # allowed actors' comments on open tickets sent as steers (`comments`)
MAX_STEERS = 200                   # of them, per tick (the newest)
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
MAX_DECISIONS = 20                 # decisions listed; the rest is counted in `omitted`
MAX_RECORDS_LISTED = 60            # decision records in the lead's index (`records`), newest first
MAX_TICKETS = 10                   # tickets listed for a schedule's last run (schedules.MAX_MAY_FILE)
MAX_PROJECTS = 40                  # projects a rota job's health lists (the session store's own limit)
PHRASE_CHARS = 300
DIGEST_WINDOW_DAYS = 14
# "Worked on -> fully done" (the related change, `flow`): the local days it counts,
# the steps of the stuck middle in the order a change meets them, and how
# many tickets each step lists (its count is always the true one).
FLOW_DAYS = 7
FLOW_MIDDLE = ("review", "merge", "pin", "roll", "publish", "check")
FLOW_STEPS = FLOW_MIDDLE + ("live",)
FLOW_LISTED = 20
# A merged change's step as the planner's shipping says it (agentlib/shipping.py STEPS, and `live`).
_SHIP_STEPS = ("pin", "roll", "publish", "check", "live")
# The feed's times that change with every tick although nothing happened.
VOLATILE = ("generated_at", "stale_after", "tick_url")

# The jobs of work.yml and review.yml by their `name:`, as `step` values.
# A ticket job belongs to the model job it gets the ticket for. (The ticket
# jobs exist with the account broker only; with `accounts.source:
# github-secrets` no run has one, and their names here are never met.)
JOB_STEPS = {
    "Prepare": "prepare", "Ticket (author)": "agent",
    # A run's `ledgers` job (the related change, slice 4): before the start check, part of preparing.
    "Fetch the ledgers from the lab": "prepare", "Agent": "agent", "Check the commits": "verify",
    # A work run's `ledgers_publish` job (the related change): just before publish, part of it.
    "Fetch the ledgers for publish": "finish",
    # The repository's own tests before the gate (docs/how-it-works.md): part of checking the commits.
    "Tests (sandbox, no credentials)": "verify",
    # The gate in a job of its own, its ticket job and the job that records
    # its verdict: all the review step (agents #408).
    "Ticket (review-gate)": "review", "Gate (pre-filter and gate reviewer)": "review", "Review (record the gate's verdict)": "review", "Review": "review",
    "Ticket (second-review)": "second_review", "Ticket (review)": "second_review", "Second review (Claude, no tools)": "second_review",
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

# `working[]`: what the job a run is in is called.
_STEP_WORDS = {
    "queued": "Starting", "prepare": "Starting", "agent": "Writing", "verify": "Checking the change", "review": "Reviewing",
    "second_review": "Second review", "finish": "Opening the pull request",
}

# `waiting[]`: the planner's `wait` kinds (planner.py, every `self.wait(...)`),
# each with the reasons it is known to give. The first rule whose kind and
# pattern fit decides: (kind, the reason as a pattern or None for any other,
# lane, words, whether the reason follows the words). `{ready}` is the start
# label. A kind no rule names waits in the `waiting` lane as "Waiting" with
# its reason. tests/test_status.py holds every `wait` of the planner to this
# table and docs/status-feed.md to both.
WAIT_RULES = (
    ("queued", r"; no free work slot \(", "waiting", f"Queued{SEP}no free work slot", False),
    ("queued", r"; no Claude account is free ", "waiting", f"Queued{SEP}no Claude account is free", False),
    ("queued", r"; no Claude account is configured ", "waiting", f"Queued{SEP}no Claude account is configured", False),
    ("queued", r"^ready; this tick already started ", "waiting", f"Queued{SEP}this tick started its share", False),
    ("queued", r"^could not read who wrote ", "waiting", f"Queued{SEP}trying again next tick", False),
    ("queued", None, "waiting", "Queued", True),
    ("working", None, "waiting", "No active workflow observed", False),
    ("review", r"^a review is in progress$", "waiting", "No active workflow observed", False),
    ("review", r"^the reviewer was unavailable; ", "waiting", "Waiting for the reviewer", False),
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
    # It needs a file no line opens (a workflow, the control repository's closed list, a file that
    # instructs agents): off the ghosts' queue, a builder's (decided 2026-12-02).
    ("for-builder", None, "waiting", f"For a builder{SEP}it needs a file no ghost may change", False),
    # It needs what the shell lacks (agentlib/envfit.py; the related change): GitHub's downloads, a GPU, a
    # device, a tool, or its last run stopped on its machine. Off the shell until the lab has it.
    ("needs-lane", None, "waiting", "Needs another lane", True),
    ("needs-split", None, "needs_you", f"Too large to start again{SEP}narrow or split its text, then re-apply {{ready}}", False),
    ("ledger", None, "needs_you", f"Run records are missing{SEP}check the Runs ledger, then re-apply {{ready}}", False),
    ("has-pr", r"^pull request #[0-9]+ is open for it$", "waiting", "Waiting on its pull request", False),
    ("has-pr", r"^pull request #[0-9]+ was merged after ", "needs_you", f"Pull request merged{SEP}close the issue, or re-apply {{ready}}", False),
    ("has-pr", r"^pull request #[0-9]+ was closed without merging after ", "needs_you", f"Pull request closed{SEP}close the issue, or re-apply {{ready}}", False),
    ("has-pr", None, "waiting", "Waiting", True),
    ("merge", r"^approved and green, but it is a draft$", "needs_you", f"Ready to merge{SEP}mark the draft ready for review", False),
    ("merge", None, "waiting", "Waiting", True),
    # The size check (docs/how-it-works.md, "The size check").
    ("size", None, "waiting", "Size check", True),
    # A scout's experiment (agentlib/experiments.py): scored on the replay suite before it starts.
    ("experiment", r"^dropped ", "waiting", f"Experiment dropped{SEP}it scored no better on the replay suite", False),
    ("experiment", None, "waiting", f"Experiment{SEP}scored on the replay suite first", False),
    ("split", None, "waiting", "Split", True),
    # Noise: in no lane, counted in `ignored`.
    ("ignored", None, None, "Left alone", False),
    # A trial repository's ticket without a person's `model:` label.
    ("trial", None, "waiting", f"Not started{SEP}a trial ticket starts only with a person's model: label", False),
)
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

def working_words(stage, step=None, why=None, fix_round=None, review_round=None) -> str:
    """The phrase of an entry of `working[]`. `review_round` is (n, of) when
    the running attempt is in its n-th fix round after a reviewer asked for
    changes (docs/how-it-works.md, "Fix rounds"): the words of the step,
    then "fix round n of <of>"."""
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


PLAIN_CHARS = 160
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


def plain_words(lane, kind=None, why=None, stage=None, step=None, phrase="", outcome=None, review_round=None) -> dict:
    """{plain, waiting_on, ask} for one work item (docs/ticket-style.md,
    "Beyond tickets"): never just "Stuck", always why in one sentence and the
    next steps. `ask` is None unless a person must choose."""
    why = clean(why, WHY_CHARS)
    out = {"plain": "", "waiting_on": None, "ask": None}
    if lane == "working":
        words = phrase.split(SEP)[0] if phrase else ""
        plain = _PLAIN_WORKING.get(words, "A ghost is working on it.")
        if review_round:
            plain = f"A ghost is fixing what the reviewer asked for (round {int(review_round[0])} of {int(review_round[1])})."
        elif words == "Fixing":
            plain = "A ghost is fixing what the checks or the reviewer found."
        out["plain"] = plain
    elif lane == "waiting":
        if "no free work slot" in phrase or "started its share" in phrase:
            out.update(plain="Queued: it starts as soon as a ghost is free.", waiting_on="free_slot")
        elif "no Claude account is free" in phrase:
            out.update(plain="Queued: it starts when an account's usage resets.", waiting_on="account_reset")
        elif "no Claude account is configured" in phrase:
            out.update(plain="Queued, but no account is set up to run it.", waiting_on="other")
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
        elif phrase.startswith("Run records are missing"):
            out["plain"] = "Its run records are missing, so the system won't start it again on its own."
        elif phrase.startswith("Pull request merged"):
            out["plain"] = "Its pull request was merged, but the ticket is still open."
        elif phrase.startswith("Pull request closed"):
            out["plain"] = "Its pull request was closed without merging."
        elif phrase.startswith("Ready to merge"):
            out["plain"] = "Approved and green, but its pull request is still a draft."
        else:
            out["plain"] = _sentence(phrase.replace(SEP, ": ")) or "It needs a person."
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


def _stamp(value) -> str | None:
    """An API timestamp if it is one, else None."""
    try:
        return markers.iso(markers.parse_time(value))
    except (TypeError, ValueError):
        return None


# ------------------------------------------------- the plan step's part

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


def collect(planner) -> dict:
    """What only the organisation's read token can see, for the feed. Called
    with the planner once it has decided (planner.build_plan `facts`).

    It never raises: whatever goes wrong here costs the feed some detail and
    the plan nothing."""
    try:
        return _collect(planner)
    except Exception as error:  # noqa: BLE001  (a display must never stop a tick)
        return {"items": [], "merged": [], "merged_complete": False, "warnings": [f"the status details could not be collected ({type(error).__name__})"]}


def _collect(planner) -> dict:
    cfg, gh, org = planner.cfg, planner.gh, planner.org
    warnings: list[str] = []
    items = []
    for seen in planner.seen:
        facts = planner.pull_facts.get((seen["repo"], seen["number"])) or {}
        items.append(dict(seen, issue=facts.get("issue"), draft=bool(facts.get("draft")), why="", since="", run=None))

    # Why, and since when, for what carries the stuck or the blocked label:
    # one read of its comments each, newest first, a bounded number per tick.
    # The same comments hold the record of the last run on it.
    marks = {cfg.label("stuck"), cfg.label("blocked")}
    marked = sorted((item for item in items if marks & set(item["labels"])), key=lambda item: item["updated_at"], reverse=True)
    # Their comments in one query (`batched_comments`); an item it could not
    # read whole is read on its own, as before.
    batch = batched_comments(gh, org, [(item["repo"], item["number"]) for item in marked[:MAX_EXPLAINED]])
    for item in marked[:MAX_EXPLAINED]:
        try:
            comments = batch.get((item["repo"], item["number"]))
            if comments is None:
                comments = gh.comments(org, item["repo"], item["number"])
            item["why"], item["since"] = explain(comments, cfg.bot_login)
            item["run"] = run_record(comments, cfg.bot_login)
        except GitHubError as error:
            warnings.append(f"{item['repo']}#{item['number']}: its comments could not be read ({error.status}), so its reason is missing")
    if len(marked) > MAX_EXPLAINED:
        warnings.append(f"{len(marked) - MAX_EXPLAINED} items that need a person are listed without their reason (only {MAX_EXPLAINED} are looked up per tick)")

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
    merged, complete = [], len(names) <= MAX_MERGED_REPOS
    for name in names[:MAX_MERGED_REPOS]:
        try:
            pulls = gh.closed_pulls(org, name)
        except GitHubError as error:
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
            if (pull.get("user") or {}).get("login") != cfg.bot_login or base.get("ref") != branches[name]:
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
    system = {cfg.label(name) for name in ("ready", "stuck", "blocked", "working", "filed", "lead", "plane", "linear")}
    after = markers.iso(planner.now - CLOSED_WINDOW)
    # Every repository's in a query per ten (agentlib/github.py
    # `closed_issues_many`: the same query, asked once for many); one it left
    # out is asked on its own, as before.
    listed = [name for name in sorted(branches) if name not in planner.unlisted]
    try:
        batch = gh.closed_issues_many(org, listed, after) if hasattr(gh, "closed_issues_many") else {}
    except Exception:  # noqa: BLE001 - asked one by one below
        batch = {}
    for name in listed:
        try:
            found = batch.get(name)
            if isinstance(found, GitHubError):
                raise found
            if found is None:
                found = gh.closed_issues(org, name, after)
        except GitHubError as error:
            warnings.append(f"{name}: its closed issues could not be read ({error.status}); their sessions are resolved by a later tick")
            continue
        for issue in found:
            closer = issue.get("closer") or {}
            ghosts_merge = (closer.get("kind") == "pull" and closer.get("author") in (cfg.bot_login, cfg.bot_login.removesuffix("[bot]"))
                            and closer.get("repo") == name and markers.issue_from_branch(closer.get("branch") or "") == issue["number"])
            at = _stamp(issue.get("closed_at"))
            if ghosts_merge or not at or markers.parse_time(at) < planner.now - CLOSED_WINDOW or not system & set(issue.get("labels") or []):
                continue
            closed.append({"repo": name, "issue": issue["number"], "title": str(issue.get("title") or "")[:300], "at": at,
                           "reason": issue["reason"] if issue.get("reason") in CLOSED_REASONS else "completed", "by": str(issue.get("by") or "")[:40],
                           "closer": {k: closer[k] for k in ("kind", "repo", "number") if k in closer} if closer else None})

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
    # that person. One read per repository with such a ticket at work; nobody else's
    # comment is direction, and the system's own comments are not read.
    comments = []
    tickets = {}
    # Work started, under way or waiting for a person; a proposal that only
    # waits for a yes costs no read (its comments are read once it starts).
    active = {cfg.label(name) for name in ("ready", "working", "stuck", "blocked")}
    for seen in planner.seen:
        if not seen.get("pull") and set(seen.get("labels") or []) & active:
            tickets.setdefault(seen["repo"], set()).add(seen["number"])
    people = {actor for actor in cfg.allowed_actors if actor != cfg.bot_login}
    after = markers.iso(planner.now - STEER_WINDOW)
    for name in sorted(tickets):
        if name in planner.unlisted:
            continue
        try:
            found = gh.repo_comments(org, name, after)
        except GitHubError as error:
            warnings.append(f"{name}: its issue comments could not be read ({error.status}); an allowed actor's comment reaches its ghost at a later tick")
            continue
        for comment in found:
            steer = steer_of(comment, name, tickets[name], people)
            if steer is not None:
                comments.append(steer)
    comments = comments[-MAX_STEERS:]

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
    out = {"items": items, "merged": merged, "merged_complete": complete, "closed": closed, "released": released, "comments": comments, "warnings": warnings,
           "split": split}
    # Where each ghost's merged change stands (the planner's Shipping, agentlib/shipping.py;
    # the related change): left out by a planner from before it, so the feed says it cannot tell.
    shipping = getattr(planner, "shipping", None)
    if isinstance(shipping, list):
        out["shipping"] = [{"repo": e["repo"], "issue": e["issue"], "pr": e["pr"], "step": e["step"], "why": clean(e.get("why"), WHY_CHARS) or None,
                            "check": e.get("check") or None} for e in shipping
                           if isinstance(e, dict) and isinstance(e.get("repo"), str) and NAME_RE.match(e["repo"]) and isinstance(e.get("issue"), int)
                           and isinstance(e.get("pr"), int) and e.get("step") in _SHIP_STEPS]
    return out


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
        self.server = (runtime.env("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
        self.facts = plan.get("status") if isinstance(plan.get("status"), dict) else None
        self.warnings = [str(w) for w in plan.get("warnings") or []] + [str(w) for w in (self.facts or {}).get("warnings") or []]
        if self.facts is None:
            self.warnings.append("the plan carried no status details: titles, reasons and merged pull requests are missing")
        self.items = {(item["repo"], item["number"]): item for item in (self.facts or {}).get("items") or []}
        # The tickets the size check split, with how many parts (feed `_collect`).
        self.split_parts = {(e.get("repo"), e.get("issue")): int(e.get("parts") or 0) for e in (self.facts or {}).get("split") or []
                            if isinstance(e, dict) and isinstance(e.get("issue"), int)}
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

    def load(self):
        gh, cfg, org, control = self.gh, self.cfg, self.org, self.control
        self.runs = self.read("the workflow runs", lambda: gh.workflow_runs(org, control))
        # Store-first, GitHub's whole read the fallback (agentlib/ledgerread.py `comments`; the related change).
        self.run_lines = self.read("the run ledger", lambda: markers.run_entries(ledgerread.comments(gh, cfg, planner_mod.RUNS_TITLE, self.now, self.ledgers,
                                                                                                  warn=self.warn_plain)[0], ACTIONS_BOT))
        review_comments = self.read("the review ledger", lambda: ledgerread.comments(gh, cfg, planner_mod.REVIEWS_TITLE, self.now, self.ledgers,
                                                                                     warn=self.warn_plain)[0])
        self.reviews = None if review_comments is None else markers.ledger_entries(review_comments, ACTIONS_BOT)
        # The decisions agents recorded with their published changes.
        self.decision_lines = None if review_comments is None else markers.decision_entries(review_comments, ACTIONS_BOT)

        def schedule_runs():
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

        self.schedule_runs = self.read("the schedule runs", schedule_runs)
        since = markers.iso(self.now - timedelta(days=DIGEST_WINDOW_DAYS))
        self.digests = self.read("the digests", lambda: gh.issues(org, control, labels=cfg.label("digest"), state="all", since=since))
        # Each schedule's newest digest, and which schedule filed which
        # ticket: a digest lists its tickets as `agent-ticket` markers
        # (scripts/schedule.py), and only a workflow of this repository can
        # write a digest. The ticket's own text says so too, but anyone who
        # can edit the ticket can change that.
        self.latest_digest: dict[str, dict] = {}
        # Each schedule's newest failed digest's mark: which model did not answer, and why (quiet.read_failed).
        self.latest_failure: dict[str, dict] = {}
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
        return f"{self.server}/{self.org}/{repo}/{kind}/{int(number)}"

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

    def step(self, run: dict) -> str | None:
        """Which job of a work or review run is running or waiting for a
        runner; between two jobs, the last one that started. `queued` before
        the first."""
        # A first attempt GitHub still lists as queued has started no job:
        # `queued`, without asking for its jobs (the related change: about 12 job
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
            return JOB_STEPS[live[0]["name"]]
        if known:
            return JOB_STEPS[max(known, key=lambda job: str(job.get("started_at") or ""))["name"]]
        return "queued"

    # ----------------------------------------------------------- sections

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
            fields = {"step": None, "attempt": self.attempt(repo, issue), "account": None, "started_at": None, **fields}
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
                moving(repo, issue, self.pr_of.get((repo, issue)), "fixing" if parsed["mode"] == "fix" else "agent", run=run.get("id"),
                       step=self.step(run), account=parsed["account"], started_at=started, family=self.family_of(repo, issue))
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
            elif kind == "working" or (kind == "review" and why == "a review is in progress"):
                observed = "Workflow status unavailable" if self.runs is None else "No active workflow observed"
                pending(repo, issue, pr, observed, f"{observed}; {why}" if why else observed)
            else:
                waiting[here] = self.entry(repo, issue, pr, kind=str(kind or "waiting"), why=clean(why, WHY_CHARS) or None)
        return list(working.values()), list(waiting.values())

    def needs_person(self) -> list[dict] | None:
        """Open items that carry the stuck or the blocked label, and the ones
        this tick marked. None when the plan carried no items."""
        stuck, blocked = self.cfg.label("stuck"), self.cfg.label("blocked")
        # A blocked label is over once a person re-applied the start label:
        # the planner then queues or starts the issue, and the start takes
        # the label off.
        again = {(a.get("repo"), a.get("issue")) for a in self.actions if a.get("type") == "work"}
        again |= {(w.get("repo"), w.get("number")) for w in self.plan_waiting if w.get("kind") == "queued"}
        out, seen = [], set()

        def add(repo, number, kind, why, since):
            if (repo, number) in seen:
                return
            seen.add((repo, number))
            issue, pr = self.ids(repo, number)
            item = self.items.get((repo, number)) or {}
            on_pull = bool(item.get("pull"))
            self.needs_runs[(repo, issue, pr)] = item.get("run")
            out.append(self.entry(repo, issue, pr, first="pr" if on_pull else "issue", kind=kind, why=clean(why, WHY_CHARS) or None, since=_stamp(since)))

        for action in self.actions:
            if action.get("type") == "stuck":
                add(action.get("repo"), action.get("number"), "blocked" if action.get("label") == blocked else "stuck", action.get("why"), self.plan.get("generated_at"))
        for item in self.items.values():
            labels = set(item.get("labels") or [])
            if stuck in labels:
                add(item["repo"], item["number"], "stuck", item.get("why"), item.get("since"))
            elif blocked in labels and (item["repo"], item["number"]) not in again:
                add(item["repo"], item["number"], "blocked", item.get("why"), item.get("since"))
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
            out.append(self.entry(item["repo"], item["number"], None, title=item.get("title") or "", filed_at=_stamp(item.get("created_at")), by=by,
                                  lane="proposed", phrase=phrase, **({"owner_level": lane == triage.OWNER} if lane else {}), **words))
        out.sort(key=lambda entry: (entry["filed_at"] or "", entry["repo"], entry["issue"]), reverse=True)
        return out

    def recent(self, needs, merged, rejected) -> list[dict]:
        out = []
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

    def words(self, working, waiting, needs, recent) -> None:
        """`lane` and `phrase` for every entry of the four lists (a proposal
        gets its own when it is made). The one place where what the system
        knows becomes what a screen says."""
        ready = self.cfg.label("ready")
        limit = self.cfg.limit("review_fix_rounds")
        for entry in working:
            fix_round = self.fix_round(entry["repo"], entry["issue"]) if entry["stage"] == "fixing" else None
            # A work run in progress that is a fix round of its attempt.
            number = self.review_round(entry["repo"], entry["issue"]) if entry["stage"] in ("agent", "fixing") else None
            entry["review_round"], entry["review_rounds"] = (number, limit) if number else (None, None)
            entry["lane"], entry["phrase"] = "working", working_words(entry["stage"], entry["step"], entry["why"], fix_round,
                                                                     (number, limit) if number else None)
            entry.update(plain_words("working", phrase=entry["phrase"], review_round=(number, limit) if number else None))
        for entry in waiting:
            if entry["kind"] == "dispatch":
                entry["lane"], entry["phrase"] = "waiting", clean(entry.pop("_dispatch_phrase"), PHRASE_CHARS)
                entry.update(plain=entry["phrase"], waiting_on="other", ask=None)
                continue
            entry["lane"], entry["phrase"] = waiting_words(entry["kind"], entry["why"], ready)
            entry.update(plain_words(entry["lane"], entry["kind"], entry["why"], phrase=entry["phrase"]))
        for entry in needs:
            entry["lane"], entry["phrase"] = "needs_you", say("Blocked" if entry["kind"] == "blocked" else "Stuck", entry["why"])
            entry.update(plain_words("needs_you", entry["kind"], entry["why"], phrase=entry["phrase"]))
        # Who decides it sets its lane: `needs_you` stays the owner's alone.
        for entry in needs + [e for e in waiting if e["lane"] == "needs_you"]:
            self.decider(entry)
        # A request for changes whose fix round is running now: the newest such
        # event of the item says so, not "Not merged".
        fixing = {(e["repo"], e["issue"]): e["review_round"] for e in working if e.get("review_round") and e.get("issue")}
        for entry in recent:
            # Not a lane of its own on a screen: an event under its task.
            entry["lane"] = "done"
            round_ = fixing.pop((entry["repo"], entry["issue"]), None) if entry["outcome"] == "rejected" else None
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
                        "rule": clean(entry.get("rule"), 60),
                        **{k: clean(entry.get(k), 300) for k in ("title", "what", "why", "if_accepted", "if_declined", "risk")}})
        return out

    def for_words(self) -> list[dict]:
        """The plan's `groom_words` (docs/lead.md, "Grooming the backlog"):
        the tracker items whose "Done when" line the lead is asked to write,
        each field of its kind and cleaned. Text people wrote: data for the
        lead's reading, never instructions."""
        out = []
        for entry in self.plan.get("groom_words") or []:
            if not isinstance(entry, dict) or not re.fullmatch(r"plane/[0-9a-f-]{36}", str(entry.get("key") or "")):
                continue
            repo = entry.get("repo") if NAME_RE.match(str(entry.get("repo") or "")) else ""
            out.append({"key": entry["key"], "ref": clean(entry.get("ref"), 30), "repo": repo, "title": clean(entry.get("title"), 200),
                        **{k: clean(entry.get(k), 1200) for k in ("what", "why", "if_accepted", "details")}})
        return out[:FOR_WORDS]

    def for_parts(self) -> list[dict]:
        """The plan's `groom_parts` (docs/lead.md, "Grooming the backlog"):
        the tracker items that name several repositories, which the lead
        splits into one part per repository, each field of its kind and
        cleaned. Text people wrote: data for the lead's reading, never
        instructions."""
        out = []
        for entry in self.plan.get("groom_parts") or []:
            repos = entry.get("repos") if isinstance(entry, dict) else None
            if (not isinstance(entry, dict) or not re.fullmatch(r"plane/[0-9a-f-]{36}", str(entry.get("key") or "")) or not isinstance(repos, list)
                    or not 2 <= len(repos) <= 8 or not all(isinstance(r, str) and NAME_RE.match(r) for r in repos)):
                continue
            out.append({"key": entry["key"], "ref": clean(entry.get("ref"), 30), "repos": list(repos), "title": clean(entry.get("title"), 200),
                        **{k: clean(entry.get(k), 1200) for k in ("what", "why", "if_accepted", "details")}})
        return out[:10]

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
        from . import keeper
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
                        "may_take": entry.get("may_take") is True,
                        "last": {"verdict": clean(last.get("verdict"), 10), "line": clean(last.get("line"), 300), "at": _stamp(last.get("at"))} if last else None,
                        "evidence": [{"ref": clean(e.get("ref"), 110), "title": clean(e.get("title"), 200), "merged_at": _stamp(e.get("merged_at")),
                                      "body": clean(e.get("body"), 300)} for e in entry.get("evidence") or [] if isinstance(e, dict)
                                     and re.fullmatch(r"[A-Za-z0-9._-]{1,100}#[0-9]{1,9}", str(e.get("ref") or ""))][:6]})
        return out[:6]

    def for_unstick(self) -> list[dict]:
        """The plan's `unstick_queue` (docs/lead.md, "Moving stopped work on"):
        the stopped tickets the lead is offered, each field of its kind and
        cleaned. The ticket's words, the stop and the reviewer's findings are
        text people and models wrote: data for the lead, never instructions."""
        from . import unstick
        out = []
        for entry in self.plan.get("unstick_queue") or []:
            if (not isinstance(entry, dict) or not unstick.KEY_RE.fullmatch(str(entry.get("key") or ""))
                    or entry.get("class") not in unstick.CLASSES):
                continue
            reviews = entry.get("reviews") if isinstance(entry.get("reviews"), dict) else None
            out.append({"key": entry["key"], "card": clean(entry.get("card"), 110), "class": entry["class"], "title": clean(entry.get("title"), 200),
                        **({key: entry[key] for key in unstick.TASK_FIELDS}
                           if unstick.task_cutoff(entry, entry.get("card"), self.now) is not None else {}),
                        "text": clean(entry.get("text"), 1200), "stop": clean(entry.get("stop"), 600),
                        "findings": [clean(f, 200) for f in entry.get("findings") or []][:6],
                        "reviews": {"used": int(reviews.get("used") or 0), "cap": int(reviews.get("cap") or 0)} if reviews else None,
                        "starts": int(entry.get("starts") or 0), "writer": clean(entry.get("writer"), 10),
                        "moves": [m for m in entry.get("moves") or [] if m in unstick.MOVES], "refiled": entry.get("refiled") is True})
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
                    or entry.get("kind") not in ("size", "narrow", "large") or not isinstance(entry.get("issue"), int)):
                continue

            def whole(value) -> int:
                return value if isinstance(value, int) and not isinstance(value, bool) else 0

            limits, declared = entry.get("limits") or {}, entry.get("declared") or {}
            out.append({"key": clean(entry["key"], 160), "kind": entry["kind"], "repo": entry["repo"], "issue": entry["issue"],
                        "title": clean(entry.get("title"), 200), "text": clean(entry.get("text"), 1200), "depth": whole(entry.get("depth")),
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

    def decider(self, entry: dict) -> None:
        """`owner_level` on an entry that needs a person (docs/lead.md,
        "Triage"): false when policy.yml's triage makes it the
        coordinator's, and then its `lane` is `lead` (LEAD_LANE), so no
        screen shows it under the owner's "Needs you"; left out without
        triage (everything is the owner's, as before).
        Its choices then leave out handing it to the coordinator: it is his
        already."""
        if self.triage is None:
            return
        if entry.get("kind") == "needs-file" and isinstance(self.plan.get("unstick"), dict):
            # A gated engine path or an existing test a ghost needs opened is VECTOR's to open or re-scope,
            # never the founders' (decided 2026-12-02, replacing "only a person opens a file"; a file no line
            # opens goes to a builder before it waits here).
            path = str(entry.get("why") or "").split(":", 1)[0].strip() or "a protected file"
            entry["owner_level"], entry["triage_lane"] = False, triage.LEAD
            entry["plain"] = clean(f"VECTOR is sorting this out. A ghost needs {path} opened to do this ticket: VECTOR opens that one file for "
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
            entry["plain"] = ("VECTOR is sorting this out. " + str(entry.get("plain") or "")).strip()[:PLAIN_CHARS]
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
                if step in middle and not entry.get("trial") and all((e["repo"], e["issue"], e["pr"]) != (entry["repo"], entry["issue"], entry["pr"])
                                                                     for e in middle[step]):
                    why = next((e.get("why") for e in facts.get("shipping") or [] if isinstance(e, dict) and (e.get("repo"), e.get("pr")) ==
                                (entry["repo"], entry["pr"])), None) if step in _SHIP_STEPS else entry.get("why")
                    middle[step].append({"repo": entry["repo"], "issue": entry["issue"], "pr": entry["pr"], "title": entry.get("title"),
                                         "url": entry.get("url"), "why": clean(why, WHY_CHARS) or None})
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
        routes by (the related change; docs/decisions/README.md, "Routing"): each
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
            if outcome == "failed" and failure and started and failure["created_at"] >= started:
                # Its model did not answer: which, by which route, and what the gateway said.
                words = quiet.failed_words(failure)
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
        recent = self.recent(needs, merged, rejected)
        listed = {(entry["repo"], entry["issue"]) for entry in working + waiting + (needs or []) if entry["issue"]}
        proposed = self.proposed(listed)
        decided = self.decisions()
        self.words(working, waiting, needs or [], recent)
        for entry in [*working, *waiting, *(needs or []), *recent]:
            if entry.get("trial") and isinstance(entry.get("phrase"), str) and not entry["phrase"].startswith(TRIAL_MARK):
                entry["phrase"] = TRIAL_MARK + entry["phrase"]
        self.kept((needs or []) + [e for e in waiting if e["lane"] in ("needs_you", LEAD_LANE)] + proposed)
        counts = self.counts(needs, merged, rejected, starts)
        flow = self.flow(working, waiting, recent)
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
            "done": len(counted(recent)),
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
            # `needs_you`'s `others` is the `lead` lane's count again, for a reader
            # written before that lane (schema 1, docs/status-feed.md).
            "lanes": [{"id": lane, "title": title, "count": sizes[lane], **({"others": sizes[LEAD_LANE]} if lane == "needs_you" else {})} for lane, title in LANES],
            "counts": counts,
            # Worked on -> fully done, each day, and the stuck middle by step (the related change).
            "flow": flow,
            "accounts": self.accounts(),
            "working": working,
            "waiting": waiting,
            "needs_person": needs or [],
            "proposed": proposed[:MAX_PROPOSED],
            # The routine proposals that wait for the lead's decision
            # (docs/lead.md, "Triage"): what the lead reads to decide them.
            "for_lead": self.for_lead(),
            # The tracker items whose "Done when" the lead writes (docs/lead.md,
            # "Grooming the backlog"): never a question to a person.
            "for_words": self.for_words(),
            # The tracker items that name several repositories, which the lead
            # splits into one part per repository (only when there are any).
            **({"for_parts": parts} if (parts := self.for_parts()) else {}),
            # The owner's cards the lead reads again (docs/lead.md, "Keeping
            # the cards true"): stale ones are resolved, handed on, rewritten
            # or parked, each by code after the lead's two readings agree.
            "for_keeper": self.for_keeper(),
            # The tickets the lead is asked to check for size before they start,
            # or before they go to a person (docs/how-it-works.md, "The size check").
            "size_check": self.size_check(),
            # The stopped tickets the lead is offered, and its moves of the day
            # (docs/lead.md, "Moving stopped work on"): only with policy.yml's `unstick`.
            **({"for_unstick": self.for_unstick(), "unstick": self.plan["unstick"]} if isinstance(self.plan.get("unstick"), dict) else {}),
            # Whether the lead learns the owner's answers, and the bar for
            # offering a kind (policy.yml `learning`; docs/lead.md): only
            # with the block.
            **({"learning": self.learning()} if self.learning() else {}),
            "recent": recent[:RECENT],
            "schedules": self.schedules(),
            # The business's goals (docs/goals.md), for the lead to read a
            # change against; null when there is no goals.md.
            "goals": self.goals(),
            # The company's decision records in force, by id, title and what
            # each applies to: the lead loads the ones a question touches
            # (the related change). Titles and routing only, at most MAX_RECORDS_LISTED.
            "records": self.records(),
            "decisions": decided[:MAX_DECISIONS],
            "warnings": [clean(warning, WHY_CHARS) for warning in self.warnings],
            "ignored": len([e for e in waiting if e["lane"] is None]),
            "omitted": {
                "working": 0, "waiting": 0, "needs_person": 0, "proposed": max(0, len(proposed) - MAX_PROPOSED), "recent": max(0, len(recent) - RECENT), "warnings": 0,
                "decisions": max(0, len(decided) - MAX_DECISIONS),
            },
            # The same, by the section a reader shows them in (feedtext.display_lane).
            "omitted_lanes": _by_lane({"proposed": proposed[MAX_PROPOSED:], "recent": recent[RECENT:]}),
        }


def held_note(why: str) -> str | None:
    """The planner's `why` for a job, when it says why a due run did not
    start (the Schedules screen's missed reasons, docs/sessions.md "Why a run
    is missing"): held for an account or the engine's load, its tries used,
    its run before still going, GitHub down, or its one late run held."""
    if (why.startswith(("due, but", "not started while")) or "without filing a digest" in why or why == "its run is in progress"
            or "run was missed; it runs once, late, but" in why):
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


# Lists a person reads for what happened, not for what to do: cut first.
_MINOR = ("recent", "decisions")


def _cut(feed: dict, most: int, minor: int | None = None) -> dict:
    """The feed with every list cut from its end to `most` entries (`minor`
    for the lists of what happened, _MINOR), never fewer than one while it
    has any, and `omitted` / `omitted_lanes` saying how many each list and
    each section lost."""
    most = max(1, most)
    minor = most if minor is None else max(1, minor)
    cut = dict(feed)
    omitted, by_lane = dict(feed.get("omitted") or {}), dict(feed.get("omitted_lanes") or _by_lane({}))
    for name in feedtext.LISTS:
        entries = _owner_first(feed.get(name) or [], name)
        keep = minor if name in _MINOR else most
        cut[name] = entries[:keep]
        omitted[name] = int(omitted.get(name) or 0) + len(entries) - len(cut[name])
        for lane, n in _by_lane({name: entries[keep:]}).items():
            by_lane[lane] = int(by_lane.get(lane) or 0) + n
    cut["omitted"], cut["omitted_lanes"] = omitted, by_lane
    return cut


# What only the lead reads, from the mirror (docs/lead.md): the issue leaves
# it out when the issue would be too long, and `mirror_only` names what it
# left out. The tick's file (`fit_file`) keeps it.
MIRROR_ONLY = ("for_lead", "for_words", "for_parts", "for_keeper", "size_check", "for_unstick", "unstick", "learning", "goals", "records")
# Each text of a card, when the issue must be short: enough to know the card.
CARD_CHARS = 160
_CARD_TEXT = ("title", "why", "plain", "what", "undo", "note", "last_words")
# What the picture does not draw of a card (feedtext.outline): a short issue
# leaves it out; the tick's file keeps the whole card.
_CARD_UNDRAWN = ("origin", "plane_url", "ghost", "plain", "waiting_on", "ask", "triage_lane", "gate_model", "review_rounds", "held", "keeper")
# What the picture draws of a schedule (feedtext.outline): all a short issue keeps of one.
_SCHEDULE_DRAWN = ("id", "name", "when", "next_at", "paused", "note", "last_run_at", "last_outcome", "last_words", "last_run_url", "digest_url", "tickets")


def _lean(feed: dict) -> dict:
    """The feed without what only the lead reads (MIRROR_ONLY)."""
    lean = dict(feed)
    left = [key for key in MIRROR_ONLY if feed.get(key)]
    for key in MIRROR_ONLY:
        if key in lean:
            lean[key] = [] if isinstance(lean[key], list) else None
    lean["mirror_only"] = left
    return lean


def _short(feed: dict, chars: int = CARD_CHARS) -> dict:
    """Every card's text cut to `chars` characters and to what the picture
    draws of it (not _CARD_UNDRAWN), and a schedule to what the picture
    draws of it (_SCHEDULE_DRAWN): each card stays, shorter. A phrase that ends in the card's reason ends in the shorter
    reason, so the picture still shows that reason once."""
    def text(value: str) -> str:
        return value if len(value) <= chars else value[:chars - 3].rstrip() + "..."

    def trim(entry):
        if not isinstance(entry, dict):
            return entry
        out = {k: (text(v) if k in _CARD_TEXT and isinstance(v, str) else v) for k, v in entry.items() if k not in _CARD_UNDRAWN}
        phrase, why = entry.get("phrase"), entry.get("why")
        if isinstance(phrase, str):
            head, sep, tail = phrase.partition(SEP)
            out["phrase"] = head + sep + out["why"] if sep and isinstance(why, str) and why and tail == why else text(phrase)
        return out
    short = dict(feed)
    for name in feedtext.LISTS:
        if isinstance(feed.get(name), list):
            short[name] = [text(w) if isinstance(w, str) else trim(w) for w in feed[name]]
    if isinstance(feed.get("schedules"), list):
        short["schedules"] = [trim({k: v for k, v in e.items() if k in _SCHEDULE_DRAWN}) if isinstance(e, dict) else e for e in feed["schedules"]]
    if isinstance(feed.get("flow"), dict):
        # Worked on -> fully done: the numbers and the middle's tickets by their
        # address only (the shift doctor's report needs no more); the tick's file keeps it all.
        flow = dict(feed["flow"])
        flow["days"] = [{k: v for k, v in d.items() if k != "tickets"} if isinstance(d, dict) else d for d in flow.get("days") or []]
        flow["middle"] = {step: [{k: e.get(k) for k in ("repo", "issue", "pr", "url")} for e in entries if isinstance(e, dict)]
                          for step, entries in (flow.get("middle") or {}).items() if isinstance(entries, list)}
        short["flow"] = flow
    return short


def fit(feed: dict) -> tuple[dict, str]:
    """(the feed, the issue body made from it), short enough for an issue.
    In this order, until it fits: what only the lead reads is left out (it
    reads the mirror, which keeps it); every card's text is cut short; then
    the lists are cut from their ends, all to the same length but never to
    nothing while they hold anything, the owner's own cards last, and
    `omitted` (by list) and `omitted_lanes` (by section) say how many each
    lost. The counts and the headline are the whole feed's, never the cut's.

    2026-12-02: only the lists were cut, so the lead's blocks (36 000
    characters) and the schedules filled the issue, every list was cut to
    nothing, and the Status issue said "Nothing needs you" over "and 22
    more, not shown"."""
    lean = _short(_lean(feed))
    tries = [lambda: feed, lambda: _lean(feed), lambda: lean] + [lambda most=most, minor=minor: _cut(lean, most, minor)
                                                                 for most, minor in ((40, 10), (20, 5), (10, 3), (6, 2), (4, 1), (2, 1), (1, 1))]
    for attempt in tries:
        cut = dict(attempt())
        cut.setdefault("omitted_lanes", _by_lane({}))
        body = feedtext.render_body(cut)
        if len(body) <= STATUS_BODY_LIMIT:
            break
    return cut, body


# What the tick's own file of the feed may hold (status.py `keep`): the
# account broker's MAX_FEED_BYTES (1 MiB) less a margin. The issue is cut far
# shorter (STATUS_BODY_LIMIT); the file is not, because the session step reads
# every entry from it (decided 2026-12-01: cut to the issue's length, it held
# two entries a list, and most cards in the session store never heard their
# tickets had moved on). The mirror step cuts its own copy again to what the
# broker it meets says it takes (scripts/feed_mirror.py `broker_takes`), so
# the file never waits on the broker's roll. 250000 until 3 Dec 2026, when one
# tick's feed was 248,720 bytes and VECTOR's queue had to widen (the related change).
FILE_FEED_BYTES = 1000000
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
# stuck (the related change).
FOR_UNSTICK = 12


def fit_file(feed: dict, limit: int = FILE_FEED_BYTES) -> dict:
    """The feed for the tick's file: whole when its JSON fits in `limit`
    bytes, else its lists cut from their ends, all to the same length but
    never to nothing, with `omitted` and `omitted_lanes` saying how many
    entries each lost (as `fit` does for the issue)."""
    def size(doc: dict) -> int:
        return len(json.dumps(doc, ensure_ascii=True, separators=(",", ":")))
    cut = feed
    for most in (None, 200, 100, 40, 20, 10, 5, 2, 1):
        cut = dict(feed) if most is None else _cut(feed, most)
        if size(cut) <= limit:
            return cut
    return cut


def unchanged(old_body: str, feed: dict, now: datetime) -> bool:
    """Does the issue already show this feed, written less than an hour ago?

    The old body's own times are put into the new feed and the whole body is
    made again. Equal text means that only the times would change; it also
    means nobody edited the body by hand, because an edited one is not what
    this code would write. White space is not compared: what GitHub does to
    line ends is not this code's to know."""
    try:
        old = feedtext.parse_body(old_body)
        age = now - markers.parse_time(old.get("generated_at"))
        if not timedelta(0) <= age < REFRESH:
            return False
        same = dict(feed)
        for key in VOLATILE:
            same[key] = old.get(key)
        return feedtext.render_body(same).split() == str(old_body).split()
    except (feedtext.FeedError, TypeError, ValueError, KeyError, AttributeError):
        return False


def publish(cfg: Config, gh, feed: dict, now: datetime) -> tuple[str, int]:
    """Write the feed into the `Status` issue of the control repo: found by
    its exact title and the state label like the ledgers, made on first use,
    open or closed. Returns (`created`, `updated` or `unchanged`, the issue's
    number). The body is rewritten only when it would differ in more than its
    times, or when it is an hour old; editing a body notifies nobody."""
    feed, body = fit(feed)
    issue = runtime.titled_issue(gh, cfg, STATUS_TITLE, body, create=False)
    if issue is None:
        return "created", runtime.titled_issue(gh, cfg, STATUS_TITLE, body)["number"]
    if unchanged(issue.get("body") or "", feed, now):
        return "unchanged", issue["number"]
    gh.update_issue(cfg.org, cfg.control_repo, issue["number"], body)
    return "updated", issue["number"]
