#!/usr/bin/env python3
"""Carry out a plan written by plan.py. Used by tick.yml only.

    WRITE_TOKEN=<App token for the repositories in the plan> \
    CONTROL_TOKEN=<this workflow's GITHUB_TOKEN, actions: write> \
    python3 scripts/act.py plan.json

Order: clear stale labels, mark stuck, merge, start fix runs, start new work,
start reviews, start schedules, file the tickets the lead asked for, file
the issues for the trackers' ready items (Plane's, then Linear's;
docs/tickets.md), write down the items for the tracker (the step after
this one sends them; agentlib/trackeritems.py). Each
step is re-checked just before it happens, and one failure never stops the
rest. Every outcome goes to the job summary.

Every run it starts (work.yml, review.yml, schedule.yml) is written into the
`Runs` ledger first, bound to that one dispatch: a nonce the run is also
given, and a digest of all the inputs it is given (agentlib/starts.py). The
started run refuses, in its first step, unless it finds that line. If the
dispatch fails, a cancel line takes the start back.

A run of a kind business.yml `forge_runs` names for its repository starts on
the lab's forge: the same line first, then the account broker is asked for the
run (agentlib/forgestarts.py). When nobody can say whether it was started, the
line stays, and a later tick asks again.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
import os
import re
import sys
import secrets

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import actrequests, adminrequests, choices, config, keeper, ghostmessages, ghosts as ghosts_mod, ghosttickets, githubcatalog, groom, leadtickets, markers, planner, prompts, publicguard, runtime, goalsdraft, scheduledraft, sizecheck, starts, thread, trackeritems, trackers, triage  # noqa: E402
from agentlib import labroute, quicktrial, trackerclose  # noqa: E402
from agentlib import brokerclient, forgestarts, whole  # noqa: E402
from agentlib import approvals, controlpaths, grants as grants_mod, keptverdict, lifthold, ledgerwrite, mergequeue, schedevents, schedules, unstick as unstick_mod, whenwords  # noqa: E402
from agentlib import infrahold, linkedholds, pullkeys, secaccept, stall as stall_mod  # noqa: E402
from agentlib import claudewait, writerpick  # noqa: E402  (the writer's model and effort)
from agentlib import releaseprs  # noqa: E402  (release and bump pull requests landed on checks and content)
from agentlib import ledgerread  # noqa: E402  (the tick's ledgers file: store-first and store-indexed strict reads)
from agentlib import outputs, pagereview  # noqa: E402
from agentlib import forgepulls, forgewrite, homes, projects  # noqa: E402  (where a repository lives, and the client that asks and writes there)
from agentlib import builderprs, heldcopies  # noqa: E402  (builders' pull requests, P2-1)
from agentlib import owndrafts  # noqa: E402  (a change to a job or the goals, where the control repository lives on the forge)
from agentlib import brokerclient, dispatchstatus, forgejobs, plancost, refusedstarts, vectorasks
from agentlib import lanes as lanes_mod
from agentlib import effectivescope, reviewguard, task as tasks
from agentlib.github import ACTIONS_BOT, GitHub, GitHubError, NoGitHub, RateLimited, api as github_api  # noqa: E402
from agentlib import github as github_mod  # noqa: E402  (GitHub's own addresses)

# What GitHub answers when a ticket can never be filed in that repository:
# not found (or not for this token), issues switched off, a request it will
# not take. Recorded as `never` (rule `cannot-file`) instead of failing every tick.
CANNOT_FILE = (404, 410, 422)
# How long an owner's change from the Schedules screen waits when GitHub
# refuses a step (opening its pull request, merging it) before it is refused
# with GitHub's reason: each tick tries again until then.
EDIT_GIVE_UP = timedelta(hours=6)
EDIT_GIVE_UP_WORDS = "six hours"
NO_APP_WORDS = "this company's GitHub App is not set up for its tick, and only the App may open the change's pull request"


def _by_a_bot(event: dict) -> bool:
    """Did an App do this? GitHub keeps "[bot]" for Apps, so no person's account ends so. Nobody named: a person, to be safe.
    The engine closes a pull request and opens it again at once to have its checks run (`checks_again`, the shift doctor):
    2026-12-27, two pull requests counted as opened again by a person for that."""
    return str((event.get("actor") or {}).get("login") or "").endswith("[bot]")


class NoAppToken(Exception):
    """A schedule change needs the business's App token (WRITE_TOKEN), and
    this tick has none."""
# The starts come before everything that may take long (2026-12-23: 22 merges, nine minutes, stood before six starts of
# four seconds each, and the round was cut). Kept before them is what a start or a review stands on: its own ticket's size
# line, holds and grants, labels and marks put right, the lines of earlier runs, and an owner's word on a job before that job.
# The size check's decision (`size`) comes first where the plan does more with its ticket: its Split line is what
# every later step, here or in a later tick, follows from; a start or a stuck mark the planner decided with it comes
# after it. The other sizes come right after the starts (`Actor.run`, `place`): a ticket without its line can't start.
ORDER = {"forge_letgo": 6, "forge_lost": 2.7, "forge_start": 2.8, "kept_verdict": 1.5, "merged_line": 2.5, "schedule_event_line": 4, "size": -1, "split_close": 6, "size_again": 6, "size_landed": 6, "clear_working": 0, "refused_start": 0, "move_run": 0.8, "stuck": 1, "lift_hold": 2, "work": 3, "review": 4, "schedule": 4.1, "merge": 4.3, "lab_back": 4.3, "builder_merge": 4.3, "release_merge": 4.3, "note": 6, "file_lead_ticket": 7, "draft_schedule": 7,
         "merge_schedule": 7, "edit_schedule": 7, **{source.action: 8 + n for n, source in enumerate(trackers.SOURCES)},
         "file_tracker_item": 8 + len(trackers.SOURCES), "file_ghost_ticket": 9 + len(trackers.SOURCES), "propose_admin": 10 + len(trackers.SOURCES), "make_act": 10 + len(trackers.SOURCES),
         "send_ghost_message": 11 + len(trackers.SOURCES), "choice": 4.5, "triage": 13 + len(trackers.SOURCES), "relane": 14 + len(trackers.SOURCES), "lane_moved": 14 + len(trackers.SOURCES),
         "groom_public": 8 + len(trackers.SOURCES), "desk_tickets_line": 9 + len(trackers.SOURCES), "event_tickets_line": 9 + len(trackers.SOURCES),
         "event_ticket_close": 9 + len(trackers.SOURCES), "keep": 15 + len(trackers.SOURCES), "keep_read": 15 + len(trackers.SOURCES), "close_mirror": 15.5 + len(trackers.SOURCES), "close_finished": 15.6 + len(trackers.SOURCES), "security_accept": 15 + len(trackers.SOURCES), "grant": 2.5, "quick_trial": 2.6,
         # A hold comes before any start (agentlib/linkedholds.py).
         "linked_hold": 0.6,
         "unpark": 0.5, "parked_ended": 0.5, "unstick": 4.6, "for_builder": 4.7, "rescope_restart": 4.65,
         # A protected-file block whose files main changed since (planner `lapse_file_block`, control#2333): off before any start.
         "lapse_block": 0.5,
         # A stuck ticket a person labelled again after it stopped (planner `relabelled_after_stuck`): unstuck before any start.
         "relabelled": 0.5,
         # A stalled pull request's or ticket's try is written down before its step (agentlib/stall.py).
         "stall": 0.7, "reopen_pull": 0.7,
         # A ticket sent to an outside lane (agentlib/outsidelane.py): after the starts, so a ghost's start is never raced.
         "outside_send": 6.5, "outside_back": 6.5}
# The pile (agentlib/pile.py): an issue filed in the tracker is closed only after its Tracker line.
ORDER["pile_close"] = ORDER["file_tracker_item"] + 0.5
# Beside the kinds' own places: a choice about a job (its Choices line is the pause itself), and a size nothing of this plan waits for.
MERGES = ("merge", "builder_merge")
JOB_CHOICE, LONE_SIZE = ORDER["schedule"] - 0.05, ORDER["merge"] - 0.1
# An item filed beside another action, by who files it: just before that action (a stall's, the ladder's or VECTOR's move, a
# promotion). The action's own line or label says it is done, and no later plan would file the item; the item written twice is
# created once, by its key.
BESIDE = {"coordinator:stall": ORDER["stall"] - 0.05, "coordinator:builder": ORDER["unstick"] - 0.05, "lead:unstick": ORDER["unstick"] - 0.05,
          "lead:cliwire": ORDER["file_plane_ticket"] - 0.05}

# When Act stops taking new actions: this long before GitHub cuts the job (tick.yml `timeout-minutes`, counted from the job's
# start, JOB_BEGAN). The steps after Act took 63 to 242 seconds in 17 of the 21 full rounds of 23 December 2026, and up to 475
# where the trackers' filing had hours to catch up; the action it is in then takes up to a minute more.
JOB_MINUTES = 30
LATER_STEPS = timedelta(minutes=5)


def writer_choice(cfg, a: dict) -> dict:
    """work.yml's `model` and `effort` for a planner's work start: the
    ticket's choice (`writer_model`, `effort`) when the pair is on the
    family's allowed list (agentlib/writerpick.py), else both empty, so the
    run gets the default. Every dispatch sends both: the start line's digest
    covers every input of the workflow."""
    family = a.get("family") if a.get("family") in markers.FAMILIES else "claude"
    model, effort = str(a.get("writer_model") or ""), str(a.get("effort") or "")
    if writerpick.refusal(cfg, family, model, effort):
        return {"model": "", "effort": ""}
    return {"model": model, "effort": effort}


def label_time(value):
    """The start label's time from a plan (an ISO time), or None."""
    try:
        return markers.parse_time(value) if isinstance(value, str) and value else None
    except (TypeError, ValueError):
        return None


def sha12(a: dict) -> str:
    return str(a.get("sha") or "")[:12]


class NotAsRead(Exception):
    """The ticket is not what VECTOR read when it answered: nothing is done,
    and VECTOR is offered the ticket again as it is. Never a failed tick:
    anyone may edit a ticket at any moment."""


def this_job(broker: str) -> str:
    """The identity token GitHub signs for this job, for the broker alone: its ledger lines, and the runs on the lab's forge."""
    return brokerclient.identity_token(broker)


def filing_key(kind: str, item_id: str, repo: str, round_: int) -> str:
    """The key of a tracker item's ticket in one repository and round (how many tickets its
    ledger names for it there, the planner's): the same every tick until that ticket's line
    is written, so the ticket is made once wherever the answer to its write was lost, and
    whatever the item's text became meanwhile; a ticket closed and filed again on purpose
    is the next round, so a new ticket (64 hex)."""
    return hashlib.sha256(f"tracker-file/{kind}/{item_id}/{repo.lower()}/{int(round_)}".encode()).hexdigest()


def ticket_link(gh, org: str, repo: str, number: int, made: dict) -> tuple:
    """(where, its address) of a ticket the tick filed or took up. A number below pullkeys.FIRST is
    always GitHub's (the forge numbers every ticket from there up): GitHub's address, as before.
    Above it, the ticket's own address says where it lives (the write's answer, or one read of it):
    a GitHub repository with that many issues stays GitHub's."""
    # GitHub's own address, never GITHUB_SERVER_URL: Act on the forge has that set to the forge's.
    server = github_mod.WEB
    if number < pullkeys.FIRST:
        return "GitHub", f"{server}/{org}/{repo}/issues/{number}"
    url = str((made or {}).get("html_url") or "")
    if not url.startswith(("https://", "http://")):
        try:
            url = str((gh.issue(org, repo, number) or {}).get("html_url") or "")
        except GitHubError:
            url = ""
    if not url.startswith(("https://", "http://")):
        return "the lab forge", ""
    return ("GitHub" if url.startswith(server + "/") else "the lab forge"), url


class Actor:
    # When no new action begins (`stop_at`; None: not known, no stop), and who says each result as it happens (a cut round can
    # be read in the job's log). `main` sets both.
    until: datetime | None = None
    say = None

    def __init__(self, cfg, write: GitHub | None, control: GitHub, ref: str, ghosts: "ghosts_mod.Registry | None" = None, read: GitHub | None = None):
        self.cfg, self.write, self.control, self.ref = cfg, write, control, ref
        # What only looks: a commit's checks, statuses and workflow runs, which the write token may not read (tick.yml).
        self.read = read or write
        # The identity index (agentlib/ghosts.py): a ghost the plan names is
        # written into a start line only if it is in it.
        self.ghosts = ghosts
        # projects.yml's `home` of each repository (`homes_now`, set by `main`): None when the
        # file could not be read, and then no home is known. One made without `main` says none moved.
        self.homes = projects.Registry(())
        # Which runs start on the lab's forge, and whether it left a start of this tick without an answer.
        self.place, self.forge_silent = forgestarts.Place(cfg, here=os.environ.get("AGENT_RUN_PLACE") == "forge"), False
        self.results: list[tuple[str, str, str]] = []
        self.failed = 0
        # What became of the lead's requests this tick, for the broker.
        self.lead_results: list[dict] = []
        # Each ticket source's ledger issue this month, once found, and what
        # the tick tells each tracker about the items Act filed
        # (docs/tickets.md), by kind.
        self.ticket_updates: dict[str, list[dict]] = {source.kind: [] for source in trackers.SOURCES}
        # The items for the company's tracker whose Tracker ledger line this
        # tick wrote, for the step that sends them (scripts/tickets_tick.py
        # `create`; agentlib/trackeritems.py).
        # What the tick tells the session store of the choices it carried out
        # (scripts/tickets_tick.py `report`), beside the plan's refusals.
        self.choice_outcomes: list[dict] = []
        # What VECTOR asked for that this tick started (agentlib/vectorasks.py).
        self.ask_outcomes: list[dict] = []
        self.tracker_creates: list[dict] = []
        # Plan actions with no handler this tick, by type: where each was for.
        # Skipped, never a failure; one Runs line a type for the shift doctor.
        self.unknown: dict[str, list[str]] = {}
        # What was left when Act's time was up (`until`), by type.
        self.left: dict[str, int] = {}
        # The merges of this plan not yet begun: `allowance_kept` keeps their calls.
        self.merges_left = 0
        # The actions of this plan that were not carried out: nobody is told they were (`untold`).
        self.undone: list[dict] = []

    @property
    def plane_updates(self) -> list[dict]:
        return self.ticket_updates["plane"]


    def record(self, what: str, where: str, outcome: str, ok: bool = True):
        self.results.append((what, where, outcome))
        if not ok:
            self.failed += 1
        if self.say is not None:
            self.say(prompts.one_line(f"{what}: {where}: {outcome}", 600))

    def time_up(self) -> bool:
        """Is what is left of the job kept for the steps after Act (LATER_STEPS)?"""
        return self.until is not None and runtime.now() >= self.until

    def need_write(self) -> GitHub:
        if self.write is None:
            raise GitHubError(0, "-", "-", "no write token was minted for this tick")
        return self.write

    def there(self, repo: str) -> bool:
        """Does it live on the lab's forge, and is this tick's client one that writes there (agentlib/homes.py)?"""
        return projects.home(self.homes, repo) == "forge" and homes.on_forge(self.write, repo)

    def close_pull(self, gh, repo: str, number: int, why: str, delete_branch: bool = False):
        """A pull request the engine opened, closed. The forge's reader is told `why` on it, and its branch goes in the same step."""
        if self.there(repo):
            gh.close_pull(self.cfg.org, repo, number, comment=why, delete_branch=delete_branch)
        else:
            gh.close_pull(self.cfg.org, repo, number)

    def delete_branch(self, gh, repo: str, branch: str):
        """One of the engine's own branches: on the forge those are in its working copy."""
        (gh.drop_branch if self.there(repo) else gh.delete_branch)(self.cfg.org, repo, branch)

    # ------------------------------------------------------------- actions

    def ledger(self, marker: str, note: str):
        ledgerwrite.append(self.control, self.cfg, planner.RUNS_TITLE, f"{marker}\n{note}")

    def line(self, title: str, body: str, line: str):
        """One line of a ledger, where that ledger is written now. `body`: the text of the month's issue, while it has one."""
        ledgerwrite.append(self.control, self.cfg, title, line, body)

    def line_can_be_kept(self, title: str, body: str):
        """Asked before something is made outside that only its line accounts for: if the ledger can't be had, nothing is made."""
        ledgerwrite.ready(self.control, self.cfg, title, body)

    def keyed_line(self, title: str, line: str, body: str):
        """The line of a request the broker makes once by its key, across its restarts too (an act: its spend ledger).
        When the store gave no answer the line may be kept, and then no later tick asks again: the request goes on. If
        the line is not there after all, the next tick asks once more, and the broker knows its key. (An admin
        proposal's key is in the broker's memory alone, so it never goes on: a proposal lost, never two.)"""
        try:
            ledgerwrite.append(self.control, self.cfg, title, line, body)
        except ledgerwrite.NotWritten as error:
            if not error.maybe:
                raise
            print(f"::warning::{prompts.one_line(error.message, 400)}; it may be kept all the same, so its request goes on")

    def ledger_start(self, marker: str, workflow: str, nonce: str, inputs: dict | None, note: str, cancel: bool = False, forge: bool = False) -> dict:
        """A start line (or the cancel line that takes it back), bound to the
        one dispatch it is for: the line as it was written. With `forge`, it
        holds the whole request too, for a tick that has to ask again."""
        if forge:
            note = f"{forgestarts.row(workflow, forgestarts.words_of(inputs or {}, nonce))}\n{note}"
        return ledgerwrite.append(self.control, self.cfg, planner.RUNS_TITLE, starts.stamped(marker, workflow, nonce, inputs, note, cancel))

    def on_forge(self, kind: str, repo: str = "", job: str = "") -> bool:
        """Does this run start on the lab's forge? Asked before its line is
        written. GitHubError when it can start nowhere now (forgestarts.py
        `Place.nowhere`): the plan holds those, and this holds the plan to it."""
        if self.place.nowhere(kind, repo, job):
            raise GitHubError(0, "-", "-", f"this {kind} run waits: business.yml `forge_runs` does not list it, and it is not GitHub's")
        return self.place.forge(kind, repo, job)

    def start_run(self, a: dict, kind: str, inputs: dict, nonce: str, written: dict, forge: bool) -> int:
        """Start the run a start line was written for, on GitHub or the lab's
        forge. The run's id when GitHub gave it (asked for a work run), else
        0. GitHubError: no run exists, and the caller takes the line back. A
        start of the forge's that nobody answered is not taken back."""
        if not forge:
            run = self.control.dispatch(self.cfg.org, self.cfg.control_repo, starts.WORKFLOWS[kind], self.ref, {**inputs, "nonce": nonce},
                                        **({"details": True} if kind == "work" else {}))
            dispatchstatus.queued(a, run if kind == "work" else 0)
            return run if kind == "work" else 0
        self.ask_forge(a, forgestarts.key_of(written), kind, forgestarts.words_of(inputs, nonce))
        return 0

    def ask_forge(self, a: dict, start: str, kind: str, words: dict) -> str:
        """Ask the lab for a run: what to say of it. GitHubError when it refused."""
        broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
        try:
            forgestarts.ask(broker, lambda: this_job(broker), start, kind, words)
        except forgestarts.NoAnswer as error:
            self.forge_silent = True
            dispatchstatus.asked(a, "the lab's forge was asked and nobody answered; the next tick asks again")
            print(f"::warning::a start on the lab's forge got no answer; its line stays, and the next tick asks again: {prompts.one_line(str(error), 300)}", flush=True)
            return "asked for on the lab's forge; no answer yet, so the next tick asks again"
        dispatchstatus.queued(a)
        return "started on the lab's forge"

    def forge_start(self, a: dict):
        """A start whose line stands and that the lab has no run of (planner
        `forge_again`): asked for again, as the line has it. Its line is never
        taken back here, whatever the lab says: the call before may still
        have started it. After forgestarts.AGAIN it is left alone, and the
        work goes on as after any run that never reported back."""
        if not self.place.forge(a["kind"], a["words"].get("repo") or "", a["words"].get("schedule") or ""):
            self.record("not done", a["name"], "this tick starts no such run on the lab's forge (business.yml `forge_runs`; a scheduled job goes with the tick); its line stays")
            return
        if self.forge_silent:
            self.record("not done", a["name"], "the lab gave no answer to the start before it; the next tick asks again")
            return
        number = forgestarts.ticket_of(a["kind"], a["words"])
        if number:
            # The write of its line may have looked failed, and the mark was taken off then.
            self.need_write().add_labels(self.cfg.org, a["words"]["repo"], number, [self.cfg.label("working")])
        try:
            said = self.ask_forge(a, a["start"], a["kind"], a["words"])
        except GitHubError as error:
            said = f"the lab refused it ({error.status} {error.message}); its line stays, for the call before this one may have started it"
        self.record("asked for a start again", a["name"], said)

    def forge_lost(self, a: dict):
        """A start of the forge's that never became a run (planner
        `forge_lost`): the ticket's working label comes off, the line is taken
        back, so the try does not count, and the ticket is told. The next tick
        does it again unless the line was taken back, so that comes after
        whatever else must not be left undone."""
        words, run = a["words"], runtime.run_id()
        repo, subject = words.get("repo") or "", words.get("subject") or ""
        if a["kind"] == "work":
            marker = markers.run_marker("cancel", repo, int(words["issue"]), words["epoch"], run=run, **({"subject": subject} if subject else {}))
        elif a["kind"] == "review":
            marker = markers.review_start_marker(repo, int(words["pr"]), words["sha"], run, cancel=True)
        else:
            marker = starts.schedule_start_marker(words["schedule"], int(words["account"]), run, cancel=True)
        number = forgestarts.ticket_of(a["kind"], words)
        if number:
            self.need_write().remove_label(self.cfg.org, repo, number, self.cfg.label("working"))
        if a.get("event_nonce"):
            ledgerwrite.append(self.control, self.cfg, schedevents.TITLE, schedevents.cancel(words["schedule"], run, a["event_nonce"]), schedevents.BODY)
        self.ledger_start(marker, a["kind"], words["nonce"], None, f"{a['name']}: its run never started; that start does not count", cancel=True)
        if number:
            self.need_write().comment(self.cfg.org, repo, number, forgestarts.NEVER_RAN)
        self.record("a start that never ran", a["name"], a["why"])

    def forge_letgo(self, a: dict):
        """Kept work nobody goes on from (planner `forge_kept`), let go of at the broker."""
        broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
        try:
            said = f"{forgestarts.letgo(broker, lambda: this_job(broker), a['starts'])} let go"
        except forgestarts.NoAnswer as error:
            said = f"no answer ({prompts.one_line(str(error), 200)}); the next tick asks again"
        self.record("work the lab kept", f"{len(a['starts'])} run(s)", said)

    def checked_ghost(self, ghost) -> dict | None:
        """A ghost from the plan, if it is one of the index's (display data:
        anything else is left out, never a reason not to start)."""
        if (self.ghosts is None or not isinstance(ghost, dict) or not self.ghosts.known(ghost.get("id")) or ghost.get("id") == self.ghosts.lead
                or ghost.get("assigned_by") not in ghosts_mod.ASSIGNED_BY):
            return None
        return ghost

    @staticmethod
    def writer_words(a: dict) -> str:
        """Who writes the run, in plain words: "account 2" for Claude; for
        GPT "written by GPT", since its account only proves the ticket job's
        identity to the broker and takes no Claude room."""
        return {"gpt": "written by GPT", "lab": "written by the lab's model"}.get(a.get("family") or "", "") or f"account {a['account']}"

    def on_shift(self, ghost: dict | None) -> str:
        """`; DEEPWIRE on the shift` for a ledger note, from the identity
        index (agentlib/ghosts.py); '' when the ghost is not known."""
        if not ghost or self.ghosts is None or not self.ghosts.known(ghost.get("id")):
            return ""
        return f"; {self.ghosts.callsign(ghost['id'])} on the shift"

    def refused_start(self, a: dict):
        """A start whose run ended at its start check (planner `refused_start`): the working label comes off and the
        line is taken back, in that order. The next tick does it again unless the line was."""
        self.need_write().remove_label(self.cfg.org, a["repo"], a["number"], self.cfg.label("working"))
        self.ledger(markers.run_marker("cancel", a["repo"], a["issue"], a["epoch"], run=runtime.run_id(), work=a["run"]),
                    f"{a['repo']}#{a['number']}: its run ended at its start check; that start does not count")
        self.need_write().comment(self.cfg.org, a["repo"], a["number"],
                                  f"The last run for this [ended before it did anything](https://github.com/{self.cfg.org}/{self.cfg.control_repo}/actions/runs/{a['run']}): "
                                  "its start could not be checked. That start does not count, and the next tick starts it again.")
        self.record("took back a refused start", f"{a['repo']}#{a['number']}", a["why"])

    def clear_working(self, a: dict):
        gh = self.need_write()
        # Written down first: the second time this happens to the same work,
        # the planner stops instead of clearing again.
        self.ledger(markers.run_marker("stale", a["repo"], a["issue"], a["epoch"], run=runtime.run_id()), f"{a['repo']}#{a['number']}: stale working label cleared")
        gh.remove_label(self.cfg.org, a["repo"], a["number"], self.cfg.label("working"))
        gh.comment(self.cfg.org, a["repo"], a["number"], a["comment"])
        self.record("cleared stale label", f"{a['repo']}#{a['number']}", a["why"])

    def move_run(self, a: dict):
        """Cancels a work run that waits for one shell set's sandbox while
        another set has room (planner `move_waiting`), after one more look at
        its jobs: a run whose sandbox has come is left alone. Its finish job
        takes the start back and the next tick starts it on the freer set."""
        org, control, where = self.cfg.org, self.cfg.control_repo, f"{a['repo']}#{a['issue']}"
        if not lanes_mod.waits_for_sandbox(self.control.run_jobs(org, control, a["run"])):
            self.record("left run where it is", where, "its sandbox has come, or it has ended, since the plan")
            return
        try:
            self.control.cancel_run(org, control, a["run"])
        except GitHubError as error:
            # Ended in the meantime, or GitHub would not: it goes on waiting, and the next tick looks again.
            self.record("left run where it is", where, f"it was not cancelled ({error.status} {error.message})")
            return
        self.record("took back a waiting run", where, a["why"])

    def lapse_block(self, a: dict):
        """A bot's protected-file block whose every named file the default
        branch changed since (planner `lapse_file_block`, control#2333): the
        same block checked to be still on, one comment that says why (once:
        a retry after a failed label removal does not say it again), then
        `agent-blocked` off. The ticket keeps `agent-ready` and starts again
        through the normal queue."""
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], a["number"]
        where, blocked = f"{repo}#{number}", self.cfg.label("blocked")
        item = gh.issue(org, repo, number)
        labels = {label.get("name") for label in item.get("labels") or []}
        if item.get("state") != "open" or blocked not in labels or labels & {self.cfg.label("working"), self.cfg.label("stuck")}:
            self.record("left block", where, "the ticket changed since the plan (closed, unblocked, working or stuck); nothing to lift")
            return
        events = gh.issue_events(org, repo, number)
        expected = (self.cfg.bot_login, markers.parse_time(a["blocked_at"]))
        if planner.events_lag(events, labels, {blocked}) or planner._last_labeled(events, blocked) != expected:
            self.record("left block", where, "the block on it now is not the one the plan read; the next tick reads it again")
            return
        marker = f"<!-- agent-file-block-lapse {a['blocked_at']} -->"
        if not any((c.get("user") or {}).get("login") == self.cfg.bot_login and (c.get("body") or "").endswith("\n" + marker)
                   for c in gh.comments(org, repo, number)):
            gh.comment(org, repo, number, a["comment"] + "\n\n" + marker)
        gh.remove_label(org, repo, number, blocked)
        self.record("lifted protected-file block", where, a["why"])

    def relabelled(self, a: dict):
        """A stuck ticket whose start label a person put on again after the
        bot's stuck label (planner `relabelled_after_stuck`): the
        same two labellings checked to be the newest still, one comment that
        says why it restarts (once: a retry after a failed label removal does
        not say it again), then `agent-stuck` off. The person's labelling is
        the count's start; the bot's removal starts nothing of its own."""
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], a["number"]
        where, stuck, ready = f"{repo}#{number}", self.cfg.label("stuck"), self.cfg.label("ready")
        item = gh.issue(org, repo, number)
        labels = {label.get("name") for label in item.get("labels") or []}
        if item.get("state") != "open" or stuck not in labels or ready not in labels or self.cfg.label("working") in labels:
            self.record("left stuck", where, "the ticket changed since the plan (closed, unstuck, unlabelled or working); nothing to restart")
            return
        events = gh.issue_events(org, repo, number)
        if (planner.events_lag(events, labels, {stuck, ready})
                or planner._last_labeled(events, stuck) != (self.cfg.bot_login, markers.parse_time(a["stuck_at"]))
                or planner._last_labeled(events, ready) != (a["actor"], markers.parse_time(a["labeled_at"]))):
            self.record("left stuck", where, "its labels now are not the ones the plan read; the next tick reads them again")
            return
        marker = f"<!-- agent-relabelled {a['labeled_at']} -->"
        if not any((c.get("user") or {}).get("login") == self.cfg.bot_login and (c.get("body") or "").endswith("\n" + marker)
                   for c in gh.comments(org, repo, number)):
            gh.comment(org, repo, number, a["comment"] + "\n\n" + marker)
        gh.remove_label(org, repo, number, stuck)
        self.record("started fresh", where, a["why"])

    def unpark(self, a: dict):
        """A parked run's question answered by a person (planner
        `parked_turn`; docs/how-it-works.md, "A parked run"): the parked
        attempt's start taken back first (its refund line, which says why),
        then `agent-blocked` off, and one comment. The next tick starts the
        attempt that carries on from the parked work."""
        gh = self.need_write()
        q, where = f"Q-{int(a['question'])}", f"{a['repo']}#{a['number']}"
        tried = not int(a["question"])      # parked on a trial it asked for (agentlib/ghosttrials.py)
        if a.get("refund"):
            self.ledger(markers.run_marker("refund", a["repo"], a["issue"], a["epoch"], run=runtime.run_id(), parked=int(a["run"])),
                        f"{where}: the parked attempt {int(a['attempt'])} is refunded: " + ("the trial it asked for is scored" if tried else
                        f"{q}, which it was parked on, was answered by {a.get('by') or 'a person'}"))
        gh.remove_label(self.cfg.org, a["repo"], a["number"], self.cfg.label("blocked"))
        if tried:
            gh.comment(self.cfg.org, a["repo"], a["number"], "The trial this ticket waited for is scored: the next attempt carries on from where the run stopped, "
                       "with the scorecard. The parked attempt does not count as one of this ticket's starts.")
            self.record("un-parked", where, a["why"])
            return
        gh.comment(self.cfg.org, a["repo"], a["number"], f"{q} was answered" + (" by VECTOR" if a.get("by") == "VECTOR" else "")
                   + ", so this ticket is no longer blocked: the next attempt carries on from "
                   "where the parked run stopped, with the answer. The parked attempt does not count as one of this ticket's starts.")
        self.record("un-parked", where, a["why"])

    def parked_ended(self, a: dict):
        """A parked run's question expired or was withdrawn unanswered: the
        parked attempt's start taken back (its refund line says why), and the
        ticket to the coordinator's lane, still blocked."""
        gh = self.need_write()
        q, where = f"Q-{int(a['question'])}", f"{a['repo']}#{a['number']}"
        state = "expired" if a.get("state") == "expired" else "was withdrawn"
        self.ledger(markers.run_marker("refund", a["repo"], a["issue"], a["epoch"], run=runtime.run_id(), parked=int(a["run"])),
                    f"{where}: the parked attempt {int(a['attempt'])} is refunded: {q}, which it was parked on, {state} unanswered")
        if a.get("to_lead"):
            # The lead moves stopped work (agentlib/unstick.py): no one's lane label.
            gh.comment(self.cfg.org, a["repo"], a["number"], f"{q}, the question this run was parked on, {state} without an answer, so VECTOR decides "
                       "what it asked and moves the ticket on. Its work stays kept until the archive's retention ends.")
        else:
            gh.add_labels(self.cfg.org, a["repo"], a["number"], [triage.label(triage.COORDINATOR)])
            gh.comment(self.cfg.org, a["repo"], a["number"], f"{q}, the question this run was parked on, {state} without an answer, so the ticket goes "
                       f"to the coordinator. Its work stays kept until the archive's retention ends; removing `{self.cfg.label('blocked')}` carries "
                       "it on from there.")
        self.record("parked question ended", where, a["why"])

    def triage(self, a: dict):
        """The lead's decision on a routine proposal (docs/lead.md,
        "Triage"), as the planner checked it: its line in the `Triage
        <yyyy-mm>` ledger, and nothing else. The tracker is told from that
        line by the next plan (`announce_triage`), so a tick that dies here
        leaves the decision whole or not at all."""
        self.line(triage.TITLE, triage.BODY, triage.comment(a["key"], a["decision"], a["request_id"], runtime.run_id(), a["reason"]))
        self.record("the lead's decision written down", a["key"], f"{a['decision']}: {a['reason']}")

    def relane(self, a: dict):
        """A proposal's lane decided again (docs/lead.md, "A lane checked
        again"): its line in the `Lanes <yyyy-mm>` ledger, and nothing else.
        The tracker is told from that line by the next plan
        (`announce_lanes`)."""
        self.line(triage.LANES_TITLE, triage.LANES_BODY, triage.lane_comment(a["key"], a["lane"], a.get("was") or "", runtime.run_id(), a["reason"], a.get("number") or ""))
        self.record("a proposal's lane decided again", a["key"], f"{a.get('was') or 'before triage'} -> {a['lane']}: {a['reason']}")

    def groom_public(self, a: dict):
        """A public issue the lead drafted for the coordinator, or is about
        to file (docs/lead.md, "Grooming the backlog"): its line in the
        Plane ledger, which `groom.public_per_day` counts. The draft's text
        and its lane go to the item as the plan's update."""
        source = trackers.by_kind("plane")
        self.line(source.title, source.body, groom.draft_comment(a["item"], a["ref"], a["repo"], a["mode"], runtime.run_id()))
        self.record("a public issue drafted" if a["mode"] == "propose" else "a public issue filed", a["ref"], f"for {a['repo']}")

    def linked_hold(self, a: dict):
        """What the tracker item an issue was filed from waits on
        (agentlib/linkedholds.py): its hold line in the Plane
        ledger first, which is what every later tick holds the issue by, then,
        when a hold begins, one note on the issue that names nothing private.
        A note that fails leaves the hold in place (control#2561)."""
        source = trackers.by_kind("plane")
        repo, number = a["repo"], int(a["issue"])
        self.line(source.title, source.body, linkedholds.comment(repo, number, a["item"], a.get("waits") or [], runtime.run_id()))
        self.record("held by its tracker item" if a.get("waits") else "its tracker item's hold released", f"{repo}#{number}", a["why"])
        if not a.get("note"):
            return
        try:
            self.need_write().comment(self.cfg.org, repo, number, linkedholds.NOTE)
        except GitHubError as error:
            self.record("the hold's note was not posted; the hold stands", f"{repo}#{number}", f"{error.status} {error.message}", ok=False)

    def quick_trial(self, a: dict):
        """The quick lane's trial (agentlib/quicktrial.py): its begin line, with
        the baseline, or its decision, once, in the `Quick trial` ledger."""
        if a.get("event") not in ("begin", "keep", "stop") or not isinstance(a.get("data"), dict):
            self.record("skipped", "quick trial", "not a trial line", ok=False)
            return
        self.line(quicktrial.TITLE, quicktrial.BODY, quicktrial.line(a["event"], runtime.run_id(), a["data"]))
        self.record("the quick lane's trial " + ("began" if a["event"] == "begin" else f"decided: {a['event']}"), "quick trial", a.get("why") or "")

    def grant(self, a: dict):
        """A path the tick opens for one ticket's next attempt (agentlib/grants.py,
        docs/security.md "Grants the tick makes"): its line in the `Grants
        <yyyy-mm>` ledger first, which is all the work run trusts, then a note
        on the issue saying why and how a person takes it back. VECTOR's is
        written inside its own move (`unstick`), never as a step apart."""
        repo, number, path = a["repo"], int(a["issue"]), a["path"]
        self.line(grants_mod.TITLE, grants_mod.BODY, grants_mod.line(repo, number, a["epoch"], path, runtime.run_id(), a.get("reason") or "", a.get("by") or "tick",
                                                                     task=a.get("task") or "", since=a.get("since") or "", narrowing=a.get("narrowing") or "",
                                                                     listed=a.get("outputs") or ()))
        self.need_write().comment(self.cfg.org, repo, number, grants_mod.note(path, a.get("by") or "tick", a.get("reason") or "", a.get("since") or "", a.get("outputs") or ()))
        self.record("a read-only path stays open for the next attempt" if a.get("since") else "a read-only path opened for the next attempt", f"{repo}#{number}", path)

    def keep(self, a: dict):
        """The card keeper's verdict on one of the owner's cards (docs/lead.md,
        "Keeping the cards true"), as the planner checked it: its line in
        the `Keeper <yyyy-mm>` ledger first, then the change, saying why.

          done     the issue closed as completed, with "Settled by ..."; a
                   tracker item finished the same way (accepted first if it
                   waited in the intake)
          agent    the issue labelled with the lane it went to (none for a
                   person who took it), with why; a tracker item relabelled
                   (accepted out of the intake first)
          owner,   nothing on the issue: the card's words change from the
          not_yet  line (the status feed); a tracker item gets the line as
                   one comment

        A question for the one missing fact is posted before the ledger
        line: once that is there the reading is never handed over again, so a
        post that failed after it was a question nobody saw. A tracker item's
        goes out after it, and is sent again until it is there (keepplan
        `keep_ask_again`)."""
        card, verdict, by, at = a["card"], a["verdict"], a["by"], runtime.now()
        if card.get("source") == "github" and keeper.asks_a_fact(verdict, a["line"]):
            gh, question = self.need_write(), keeper.card_line(verdict, a["line"], keeper.MAX_LINE)
            # Asked already, by a tick whose ledger line failed: not a second time.
            asked = gh.comments(self.cfg.org, card["repo"], int(card["issue"]), since=markers.iso(at - timedelta(days=1)))
            if not any((c.get("user") or {}).get("login") == self.cfg.bot_login and str(c.get("body") or "").strip() == question for c in asked):
                gh.comment(self.cfg.org, card["repo"], int(card["issue"]), question)
        self.line(keeper.TITLE, keeper.BODY, keeper.comment(card["card"], verdict, by, a.get("evidence") or "", a.get("lane") or "", a.get("request_id") or "",
                                        runtime.run_id(), a["line"], a.get("settled") or "", a.get("sided") or ""))
        where = card["card"]
        if card.get("source") == "github" and verdict in ("done", "agent"):
            gh = self.need_write()
            org, repo, number = self.cfg.org, card["repo"], int(card["issue"])
            if verdict == "done":
                gh.comment(org, repo, number, keeper.settled_words(a["evidence"], a["line"], by))
                gh.close_issue(org, repo, number, reason="completed")
            else:
                gh.comment(org, repo, number, keeper.agent_words(a["lane"], a["line"], a.get("was") or ""))
                if a["lane"] in ("coordinator", "lead"):
                    gh.add_labels(org, repo, number, [triage.label(a["lane"])])
                    if a.get("was") in ("coordinator", "lead") and a["was"] != a["lane"]:
                        # One lane at a time: the lane it left loses its label.
                        gh.remove_label(org, repo, number, triage.label(a["was"]))
        elif card.get("source") == "plane":
            lead = a.get("lead") or ""
            text = (keeper.settled_words(a["evidence"], a["line"], by) if verdict == "done"
                    else keeper.intake_words(a["line"]) if verdict == "agent" and by == "intake"
                    else keeper.agent_words(a["lane"], a["line"]) if verdict == "agent"
                    else ("What it takes from you: " if verdict == "owner" else "") + keeper.card_line(verdict, a["line"], keeper.MAX_LINE if keeper.asks_a_fact(verdict, a["line"]) else 160))
            intake = "accept" if card.get("intake") and verdict in ("done", "agent") else ""
            # `queue`: no one's lane; grooming reads it next as any item (docs/lead.md, "The owner's lane").
            lane = (triage.label(a["lane"]) if verdict == "agent" and a["lane"] in ("coordinator", "lead")
                    else "none" if (verdict == "agent" and a["lane"] == "queue") or (verdict == "done" and card.get("intake")) else "")
            self.ticket_updates["plane"].append(trackers.update(
                card["item"], card["project"], keeper.item_key(verdict, at),
                text, (), "group:completed" if verdict == "done" else "", ghost=lead, lane=lane, intake=intake))
        self.record(f"the keeper: {verdict}", where, a["line"])

    def keep_read(self, a: dict):
        """A reading of a card that changed nothing: its line in the Keeper
        ledger, and nothing on the card (docs/lead.md, "Every reading is
        written down")."""
        self.line(keeper.TITLE, keeper.BODY, keeper.read_comment(a["card"], a["outcome"], a.get("read") or "", a.get("request_id") or "", runtime.run_id(), a["line"]))
        self.record(f"the keeper read it: {a['outcome']}", a["card"], a["line"])

    def still_as_read(self, repo: str, issue: int, read: dict, path: str = "", files=()) -> str:
        """Raises unless the ticket is what VECTOR read when it answered: its
        snapshot is whole, recent and for this ticket, and the ticket's
        fingerprint, read now, is the same. With `path` (an `open`): the file
        may be opened by VECTOR at all, and no person took it back. That it is
        the file and the start VECTOR read of is the tick's check, minutes
        before (unstickplan `open_as_read`, against the card it holds); here
        `path` is the answer's own, so comparing it again would prove
        nothing. `files`: the same for those a `narrow` or an `open` opens with it."""
        from agentlib import task
        if unstick_mod.task_cutoff(read, f"{repo}#{issue}", runtime.now()) is None:
            raise NotAsRead("VECTOR's snapshot of the ticket is missing, stale or for another ticket")
        if path and not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", str(read.get("open_epoch") or "")):
            raise NotAsRead("the answer names no start")
        if path and grants_mod.grantable(path, repo, self.cfg.control_repo, "lead"):
            raise NotAsRead(f"{path} cannot be opened by VECTOR")
        shut = next((name for name in files if grants_mod.narrow_opens(name, repo, self.cfg.control_repo)), "")
        if shut:
            raise NotAsRead(f"{shut} cannot be opened with {'the file' if path else 'a narrowing'}")
        current = self.need_write().issue(self.cfg.org, repo, issue)
        vouched = trackers.trusted_vouch(self.control, self.cfg, repo, issue, runtime.now()) if (current.get("user") or {}).get("login") == self.cfg.bot_login else ""
        if task.read(self.need_write(), self.cfg, repo, current, runtime.now(), vouched).fingerprint != read["task_hash"]:
            raise NotAsRead("the task changed after the lead read it")
        if path or files:
            taken = task.taken_back(self.need_write(), self.cfg, repo, current)
            gone = sorted(name for name in {path, *files} if name and controlpaths.person_closed(name, taken))
            if gone:
                raise NotAsRead(f"a person took {gone[0]} back")
        # The ticket's title and text as this read has them: what a permission is bound to (grants.line `task`, markers.task_hash).
        # Not `read["task_hash"]`, which is tasks.read's fingerprint and covers where opt-in lines came from too.
        return markers.task_hash(current.get("title"), current.get("body"))

    def unstick(self, a: dict):
        """The lead's move on a stopped ticket (agentlib/unstick.py; docs/lead.md,
        "Moving stopped work on"), as the planner checked it: its line in the
        `Unstick <yyyy-mm>` ledger first (what makes the bot's start label
        count, and the lead's one reset), then the change, with the same words.

          rule, narrow, writer  the words on the ticket, then started again:
                                on a stopped pull request its stuck label
                                comes off (its fix rounds go on); on an issue
                                the start label off and on as the bot, as an
                                owner's "try again" does; `writer` labels the
                                other writer's model first
          done                  the words, and the issue closed as completed (its
                                pull request merged already)
          drop                  the words, the bot's open pull request and the
                                issue closed as not planned (its narrower
                                item goes to the tracker by its own action)"""
        if "reconcile" in a["fields"]:
            try:
                self.reconcile_unstick(a)
            except (effectivescope.ScopeError, ValueError) as error:
                self.record("review scope held", f"{a['repo']}#{a['issue']}", str(error), ok=False)
            return
        gh = self.need_write()
        org, repo, issue = self.cfg.org, a["repo"], int(a["issue"])
        pr = int(a.get("pr") or 0)
        if a["klass"] == "one_writer":
            self.write_again(gh, a, repo, issue, pr)
            return
        try:
            files = list(a["fields"].get("files") or ()) if a["move"] in ("narrow", "open") else []
            if a["move"] in ("narrow", "same", "changed", "freed"):
                text_hash = self.still_as_read(repo, issue, a["fields"], files=files)
            elif a["move"] == "open":
                listed = list(a["fields"].get("outputs") or ())
                if any(not outputs.recorded(path, repo, self.cfg.control_repo) for path in listed):
                    raise NotAsRead("a file of the list is no recorded output")
                text_hash = self.still_as_read(repo, issue, a["fields"], a["fields"].get("open_path") or "?", files + listed)
        except NotAsRead as error:
            # Never an error out of Act: one would skip the rest of this tick's actions, and anyone may edit a ticket at any moment.
            self.record("not done", f"{repo}#{issue}", f"VECTOR's {a['move']}: {error}; VECTOR reads the ticket again as it is now")
            return
        if a.get("close_head"):
            # Refused as last narrowed, or it can't be reviewed (unstickplan `no_review_left`): closed before anything is written, so that whatever
            # stops this half-way leaves a ticket whose pull request was closed, which VECTOR is asked about like any other.
            why, item = self.not_to_close(gh, repo, issue, pr, a["close_head"], own_mark=True)
            if why:
                self.record("not done", f"{repo}#{issue}", f"VECTOR's narrow: pull request #{pr} was to be closed, but {why}; VECTOR reads the ticket again")
                return
            if not self.there(repo):
                gh.comment(org, repo, pr, a["line"])
            self.close_pull(gh, repo, pr, a["line"])
            a = {**a, "labels": sorted(label.get("name") for label in item.get("labels") or [] if label.get("name"))}
        if a["move"] == "open":
            # The grant and the words are one step: a grant that cannot be written leaves the ticket as it is, held.
            try:
                for path in (a["fields"]["open_path"], *files):
                    # The recorded outputs it opens as one list, `open_path` the first of them: one line, which names each.
                    self.grant({"repo": repo, "issue": issue, "epoch": a["fields"]["open_epoch"], "path": path, "by": "lead",
                                "reason": a["fields"]["why"], "task": text_hash, "outputs": listed if path == a["fields"]["open_path"] else []})
            except ValueError as error:
                self.record("not done", f"{repo}#{issue}", f"VECTOR's open: its grant line could not be written ({error}); VECTOR reads the ticket again")
                return
        self.line(unstick_mod.TITLE, unstick_mod.BODY, unstick_mod.comment((repo, issue), a["klass"], a["move"], bool(a.get("reset")), a["where"], pr, a.get("request_id") or "",
                                                                           runtime.run_id(), a["fields"], a.get("refile")))
        for path in files if a["move"] == "narrow" else ():
            # The files the narrower words need changed, after the line that narrows (every narrowing ends what was open before
            # it, grants.over) and before the label they are for (grants.narrowed_with). One not written is asked for as any other.
            try:
                self.grant({"repo": repo, "issue": issue, "epoch": markers.epoch_of(runtime.now()), "path": path, "by": "lead",
                            "reason": a["fields"]["why"], "task": text_hash, "narrowing": a["request_id"]})
            except ValueError as error:
                self.record("not done", f"{repo}#{issue}", f"VECTOR's narrow: the grant line for {path} could not be written ({error})", ok=False)
        labels = set(a.get("labels") or [])
        stuck, ready, blocked = self.cfg.label("stuck"), self.cfg.label("ready"), self.cfg.label("blocked")
        words = a["line"] + ("" if not a.get("reset") else " The reviews count from here again (VECTOR's one reset for this ticket).")
        if a["move"] == "builder":
            # The ladder's last rung (agentlib/ladder.py): the line alone; the builder's hand-off goes by its own action.
            pass
        elif a["move"] == "open":
            # VECTOR opened one file for a held ticket (its grant line came first, by its own action): the
            # words on the ticket; the next tick starts it with that file open. A ticket a run stopped
            # for that file loses its stop label; its start label stays, so its labelling, and the
            # grant made for it, hold.
            gh.comment(org, repo, issue, words)
            for label in (stuck, blocked):
                if label in labels:
                    gh.remove_label(org, repo, issue, label)
        elif a["move"] == "changed":
            # The words alone: nothing starts it but a person's label.
            gh.comment(org, repo, issue, words)
        elif a["move"] == "done":
            # Its pull request merged already (class `pr_merged`): the words, then closed as completed.
            gh.comment(org, repo, issue, words)
            gh.close_issue(org, repo, issue, reason="completed")
        elif a["move"] == "drop":
            gh.comment(org, repo, issue, words)
            branch = markers.branch_for(issue)
            for pull in gh.pulls_for_branch(org, repo, branch, state="open"):
                if (pull.get("user") or {}).get("login") == self.cfg.bot_login:
                    self.close_pull(gh, repo, int(pull["number"]), words)
            gh.close_issue(org, repo, issue, reason="not_planned")
        else:
            if a["move"] == "writer" and a.get("writer") in ("gpt", "claude", "lab"):
                for other in ("model:claude", "model:gpt", "model:lab"):
                    if other in labels and other != f"model:{a['writer']}":
                        gh.remove_label(org, repo, issue, other)
                gh.add_labels(org, repo, issue, [f"model:{a['writer']}"])
            if a["where"] == "pr" and pr:
                gh.comment(org, repo, pr, words)
                gh.remove_label(org, repo, pr, stuck)
            else:
                gh.comment(org, repo, issue, words)
                # The start label always comes off first, whatever the plan read: put on again where it was
                # still on, adding it is no labelling at all, the attempt keeps its old start, and the
                # move is newer than it (effectivescope `StaleAttempt`).
                # The word that it is done already goes with them: one opened again carries it still (agentlib/reopened.py).
                for label in (ready, stuck, blocked, self.cfg.label("builder"), trackerclose.ALREADY_DONE):
                    if label in labels or label == ready:
                        gh.remove_label(org, repo, issue, label)
                gh.add_labels(org, repo, issue, [ready])
        self.record(f"VECTOR: {a['move']}", f"{repo}#{issue}", a["line"])

    def not_to_close(self, gh, repo: str, issue: int, pr: int, sha: str, holds: bool = True, own_mark: bool = False) -> tuple[str, dict]:
        """(why the engine's own pull request of this ticket may not be closed at `sha`, or '', the ticket), all of it read
        from GitHub now; an error here ends the action with nothing closed. `holds`: a hold on it keeps it too, but with `own_mark` not the
        mark the bot alone put on it, for the files it changes: that says who merges it, and nobody asked to keep it."""
        org = self.cfg.org
        pull, item = gh.pull(org, repo, pr), gh.issue(org, repo, issue)
        labels = {label.get("name") for label in pull.get("labels") or []}
        events = gh.issue_history(org, repo, pr)
        if own_mark and controlpaths.GATED_LABEL in labels:
            put = [e for e in events if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == controlpaths.GATED_LABEL]
            if put and all((e.get("actor") or {}).get("login") == self.cfg.bot_login for e in put):
                labels.discard(controlpaths.GATED_LABEL)
        return ("the pull request changed since it was planned" if pull.get("state") != "open" or (pull.get("head") or {}).get("sha") != sha
                or (pull.get("head") or {}).get("ref") != markers.branch_for(issue) or pull.get("draft")
                else "the bot did not open it" if (pull.get("user") or {}).get("login") != self.cfg.bot_login
                else "a person opened the pull request again" if any(e.get("event") == "reopened" and not _by_a_bot(e) for e in events)
                else "it is in the merge queue, or a run works on it" if labels & {mergequeue.LABEL, self.cfg.label("working")}
                else controlpaths.held(labels, {label.get("name") for label in item.get("labels") or []}) if holds else ""), item

    def write_again(self, gh, a: dict, repo: str, issue: int, pr: int):
        """A change two model families wrote, closed so that one writes it again
        (planner `write_again`: its Plane item is in the backlog already, or
        this is never planned). Read again first: a new commit, a hold, a
        person who opened the ticket again, and it stays. The ledger's line,
        the words, the ticket, then the pull request: while that is open the
        next tick finishes what this one could not (`finish`)."""
        org, where, home = self.cfg.org, f"{repo}#{issue}", str(a["fields"].get("home") or "")
        def changed() -> tuple[str, dict]:
            """Why nothing may be closed, all of it read from GitHub now; an error here ends the action with nothing closed."""
            held, item = self.not_to_close(gh, repo, issue, pr, a["sha"])
            return ("it names no ticket to go back to" if not home or a["move"] != "drop" or a.get("refile")
                    else held or ("a person opened the ticket again" if item.get("state_reason") == "reopened" else "")), item

        why, item = changed()
        if not why and not a.get("finish"):
            self.line(unstick_mod.TITLE, unstick_mod.BODY,
                      unstick_mod.comment((repo, issue), a["klass"], "drop", False, "issue", pr, "", runtime.run_id(), a["fields"], None))
            gh.comment(org, repo, issue, a["line"])
            why, item = changed()       # the whole of it once more: a commit or a hold that came while the lines above were written
        if why:
            self.record("not written again", where, f"{why}; nothing was closed, and the next tick looks again")
            return
        if item.get("state") != "closed":
            gh.close_issue(org, repo, issue, reason="not_planned")
        why, _item = changed()          # a commit or a hold that came while the ticket was closed keeps the pull request
        if why:
            self.record("ticket closed, its pull request kept", where, f"{why}; the ticket is back in the tracker, and the pull request stays open for whoever changed it")
            return
        gh.close_pull(org, repo, pr)
        self.record("closed, to be written again", where, a["line"])

    def reconcile_unstick(self, a: dict):
        """Commit one linked review authority; failed display cannot restart a writer."""
        from agentlib import scopereconcile
        gh = self.need_write()
        org, repo, issue, pr = self.cfg.org, a["repo"], int(a["issue"]), int(a.get("pr") or 0)
        receipt = scopereconcile.Receipt.parse(a["fields"]["reconcile"])
        if (a["move"] != "narrow" or a["where"] != "issue" or a.get("reset")
                or (repo, issue, pr, a.get("request_id")) != (receipt.target.repo, receipt.target.issue, receipt.target.pr, receipt.request)):
            raise effectivescope.ScopeError("the reconciliation action changed")
        scopereconcile.validate(gh, self.control, self.cfg, receipt, a["fields"])
        recorded = scopereconcile.matching(effectivescope._decisions(self.control, self.cfg, repo, issue), receipt)
        if not recorded:
            if unstick_mod.task_cutoff(a["fields"], f"{repo}#{issue}", runtime.now()) is None:
                raise effectivescope.ScopeError("the narrowing's task snapshot is missing, stale or for another ticket")
            text = unstick_mod.comment((repo, issue), a["klass"], "narrow", False, "issue", pr,
                                      receipt.request, runtime.run_id(), a["fields"], a.get("refile"))
            try:
                self.line(unstick_mod.TITLE, unstick_mod.BODY, text)
            except GitHubError:
                if not scopereconcile.matching(effectivescope._decisions(self.control, self.cfg, repo, issue), receipt):
                    raise
            try:
                gh.comment(org, repo, pr, a["line"])
            except GitHubError as error:
                self.record("review scope recorded", f"{repo}#{issue}", f"display update unavailable ({error.status})")
        self.record("review scope recorded", f"{repo}#{issue}", receipt.id)

    def rescope_restart(self, a: dict):
        """The lead's narrowing (or other restart move) came after the
        attempt's start label (planner `rescope_restart`): the words, then the
        start label off and on as the bot, which counts by that move's
        Unstick line, so the next attempt's start is after the decision and
        it is given the decided scope."""
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], int(a["number"])
        ready = self.cfg.label("ready")
        gh.comment(org, repo, number, a["comment"])
        gh.remove_label(org, repo, number, ready)
        gh.add_labels(org, repo, number, [ready])
        self.record("started again on VECTOR's decision", f"{repo}#{number}", a["why"])

    def for_builder(self, a: dict):
        """A ticket that needs a file no line opens (decided 2026-12-02): the
        words on it, its start label off and `agent-builder` on, so it leaves
        the ghosts' queue; its tracker ticket for a builder goes by its own
        action."""
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], int(a["number"])
        gh.comment(org, repo, number, a["comment"])
        labels = set(a.get("labels") or [])
        for label in (self.cfg.label("ready"), self.cfg.label("stuck"), self.cfg.label("blocked")):
            if label in labels:
                gh.remove_label(org, repo, number, label)
        gh.add_labels(org, repo, number, [self.cfg.label("builder")])
        self.record("for a builder", f"{repo}#{number}", a["path"])

    def stall(self, a: dict):
        """A step the tick queued by itself for work with no progress for two
        hours (agentlib/stall.py; docs/how-it-works.md, "Work that stalls"):
        its line in the `Stalls <yyyy-mm>` ledger (what counts its tries on
        this head). For `rerun` its checks are then started again, as the
        doctor's `no_checks` does (closed and reopened at once: the
        `reopened` event starts its workflows), with one note on it. The line
        before says only that they are being started: without it a ledger that
        takes nothing would let the same head be restarted for ever. When it
        did not happen a second line of the same try says so. Every
        other step goes by its own action (a fix run, a review, the tracker
        item and `for_builder` of the coordinator's lane) or is the planner's
        own read (`reread`)."""
        org, repo, issue, pr = self.cfg.org, a["repo"], int(a["issue"]), int(a.get("pr") or 0)

        def line(why: str):
            self.line(stall_mod.TITLE, stall_mod.BODY,
                      stall_mod.comment((repo, issue), pr, a.get("sha") or "-", a["shape"], a["step"], int(a.get("try_") or 0), runtime.run_id(), why))
        if not (a["step"] == "rerun" and pr and a.get("sha")):
            line(a["why"])
            self.record(f"stalled: {a['step']}", f"{repo}#{pr or issue}", a["why"])
            return
        gh = self.need_write()
        line(f"asking for its checks again: {a['why']}")
        done = ""
        try:
            done, trouble = self.failed_again(gh, a) if a.get("runs") else self.checks_again(gh, a)
        except GitHubError as error:
            # Counted as a try all the same, or a refusal for good would be asked every tick.
            trouble = f"not started again ({error.status} {error.message})"
        if trouble:
            self.record("checks not started again", f"{repo}#{pr}", trouble, ok=trouble in forgepulls.WARNED.values())
            line(trouble)
            if trouble in forgepulls.WARNED.values():
                self.say_not_started(gh, a, trouble)
        if done:
            gh.comment(org, repo, pr, done)
        if trouble:
            return
        self.record(f"stalled: {a['step']}", f"{repo}#{pr or issue}", a["why"])

    def failed_again(self, gh, a: dict) -> tuple[str, str]:
        """An approved, forge-shipped change's failed jobs once more on the same commit (planner `failed_once`): (the note for
        its pull request; what went wrong, or ''). With this workflow's own token, which may do so in this repository alone.
        Never closed and opened again: the lab merge queue takes a closed pull request for one that was stopped."""
        org, repo, pr, sha = self.cfg.org, a["repo"], int(a["pr"]), a["sha"]
        pull = gh.pull(org, repo, pr)
        if repo.lower() != self.cfg.control_repo.lower() or self.there(repo):
            return "", "only this repository's own runs can be started again here"
        if pull.get("state") != "open" or (pull.get("head") or {}).get("sha") != sha:
            return "", "the pull request has another commit now, or is closed"
        for run in a["runs"]:
            self.control.request("POST", f"repos/{org}/{repo}/actions/runs/{int(run)}/rerun-failed-jobs")
        return (f"What failed on `{sha[:12]}` runs once more on the same commit. Green, it goes on with the approval it has; red again, "
                + ("the lead looks at it: a fix run found nothing to change." if a.get("found_right") else "it goes back to its ghost with the names of what failed.")), ""

    def checks_again(self, gh, a: dict) -> tuple[str, str]:
        """A pull request's checks started again: (the note still to be put on it, '' when it is there; what went wrong, or '')."""
        repo, pr, sha = a["repo"], int(a["pr"]), a["sha"]
        if a.get("found_right"):
            why = f"The checks on `{sha[:12]}` are red, and a fix run found nothing to change on this approved commit, so they {{}}"
            count = "once; red again, the lead looks at it."
        elif a.get("shape") == "red":
            # The tests said infrastructure or a flake (agentlib/nextstep.py): a cheap retry, no attempt spent.
            why = f"The checks on `{sha[:12]}` failed on what looks like infrastructure, not the change, so they {{}} and no attempt was spent"
            count = f"retry {int(a.get('try_') or 0)} of {int(a.get('tries') or 1)} on this commit; after that, a fix round."
        elif a.get("shape") == "cancelled":
            why = f"The checks on `{sha[:12]}` were cancelled, which says nothing about the change, so they {{}}"
            count = "A run that begins now and is cancelled too counts as a failure: a job out of its time ends so."
        else:
            why = f"No checks ran on `{sha[:12]}` for two hours, so they {{}}"
            count = f"try {int(a.get('try_') or 0)} of {int(a.get('tries') or 3)}; after that, the coordinator's lane."
        if self.there(repo):
            # On the forge the note goes on first, so that the close beside it is not read as somebody's (broker/forgetokens.py `_pr_again`).
            said = gh.again(self.cfg.org, repo, pr, sha, f"{why.format('are started again')}: this closes the pull request and opens it again at once. ({count})")
            return "", {"started": "", "moved": "the pull request has another commit now", **forgepulls.WARNED}.get(
                said, "it was closed to start its checks and could not be opened again yet; the next tick opens it")
        from schedule import retrigger
        done = retrigger(gh, self.cfg.org, {"repo": repo, "pull": pr, "sha": sha}).replace(" (once for this commit)", "")
        if "reopening it was refused" in done:
            return done, "closed to start its checks, and GitHub refused to open it again"
        return f"{why.format('were started again')}: {done} ({count})", ""

    def say_not_started(self, gh, a: dict, why: str):
        """On the ticket, and on the pull request: nothing starts its checks again now but what `why` says. The word on the
        pull request also ends the next plans' `half_restarted`, so this is said once."""
        text = f"The checks of pull request #{a['pr']} on `{sha12(a)}` were not started again: {why}."
        for number in dict.fromkeys(int(n) for n in (a["pr"], a.get("issue")) if n):
            try:
                gh.comment(self.cfg.org, a["repo"], number, text)
            except GitHubError as error:
                self.record("could not say it on the ticket", f"{a['repo']}#{number}", f"{error.status} {error.message}", ok=False)

    def reopen_pull(self, a: dict):
        """A pull request on the lab forge that a check's restart closed and could not open again (planner `half_restarted`):
        the same ask once more, which only opens it, and only if nobody else has closed it since."""
        gh = self.need_write()
        if (gh.pull(self.cfg.org, a["repo"], int(a["pr"])) or {}).get("state") != "closed":
            self.record("open already", f"{a['repo']}#{a['pr']}", "somebody opened it since this was planned")
            return
        said = gh.again(self.cfg.org, a["repo"], int(a["pr"]), a["sha"], "Its checks are started again.")
        self.record("opened again" if said == "started" else "not opened again yet", f"{a['repo']}#{a['pr']}", forgepulls.WARNED.get(said, a["why"]),
                    ok=said == "started" or said in forgepulls.WARNED)
        if said in forgepulls.WARNED:
            self.say_not_started(gh, a, forgepulls.WARNED[said])

    def lane_moved(self, a: dict):
        """A proposal moved out of the intake, done: the Lanes ledger's line
        with the number it had and the one it has (the broker said so)."""
        self.line(triage.LANES_TITLE, triage.LANES_BODY, triage.moved_comment(a["key"], a["number"], a["new_number"], runtime.run_id()))
        self.record("a moved proposal's numbers written down", a["key"], f"{a['number']} is now {a['new_number']}")

    def size(self, a: dict):
        """The size check's decision (agentlib/sizecheck.py; docs/how-it-works.md,
        "The size check"), as the planner checked it, in this order, so that a
        tick that dies at any step is finished by the next one from the line
        (planner `split_follow`):

          1. its line in the `Split <yyyy-mm>` ledger (`recorded`: written by
             an earlier tick; not again);
          2. split or narrowed: the parts, as one request line of the ghost
             tickets (`source=split`) in the Reviews ledger, where the tick
             files each in its lane like any ghost's ticket (a split of a
             tracker item's copy has none: its parts are that item's
             sub-items, `file_tracker_item` after this, GS-909);
          3. the comment on the ticket, once (its marker);
          4. split, or the same as another: the start label off; narrowed:
             the ticket closed as not planned.

        A whole outcome is the line alone: the start the planner decided
        with it follows."""
        org, repo, number = self.cfg.org, a["repo"], int(a["issue"])
        if not a.get("recorded"):
            self.line(sizecheck.TITLE, sizecheck.BODY, sizecheck.comment(a["key"], a["outcome"], a["rule"], a["depth"], a["request_id"], runtime.run_id(), a["block"],
                                                                         a.get("note") or a["outcome"], a.get("read")))
        if a.get("request_line"):
            parts = [{k: v for k, v in part.items() if k != "after"} for part in a["block"]["children"]]
            self.reviews_line(ghosttickets.request_comment(repo, number, 0, runtime.run_id(), sizecheck.SOURCE, parts))
        if a.get("comment") or a.get("unready") or a.get("close") or a.get("unblocked"):
            gh = self.need_write()
            if a.get("comment"):
                marker = f"<!-- agent-split-note key={a['key']} -->"
                said = any(marker in str(c.get("body") or "") and (c.get("user") or {}).get("login") == self.cfg.bot_login
                           for c in gh.comments(org, repo, number))
                if not said:
                    gh.comment(org, repo, number, f"{a['comment']}\n\n{marker}")
            if a.get("unready"):
                gh.remove_label(org, repo, number, self.cfg.label("ready"))
            if a.get("unstuck"):
                # A ticket too large for one change, split: it waits on its parts, no longer stopped.
                gh.remove_label(org, repo, number, self.cfg.label("stuck"))
            if a.get("unblocked"):
                # Its run found the work belongs in another repository (agentlib/otherrepo.py): it waits on its parts there.
                gh.remove_label(org, repo, number, self.cfg.label("blocked"))
            if a.get("close"):
                gh.remove_label(org, repo, number, self.cfg.label("ready"))
                gh.close_issue(org, repo, number, reason="not_planned")
        self.record(f"size check: {a['outcome']}", f"{repo}#{number}", a["why"])

    def reviews_line(self, text: str) -> None:
        """One line of the Reviews ledger."""
        import review as reviewing  # scripts/review.py: the Reviews ledger's own words
        ledgerwrite.append(self.control, self.cfg, planner.REVIEWS_TITLE, text, reviewing.REVIEWS_BODY)

    def pile_close(self, a: dict):
        """One of the system's own issues in the control repository the lead
        moved off the pile (agentlib/pile.py): its comment, then closed (a
        filed one after its tracker line, by ORDER)."""
        gh = self.need_write()
        gh.comment(self.cfg.org, a["repo"], int(a["number"]), a["comment"])
        gh.close_issue(self.cfg.org, a["repo"], int(a["number"]), reason="completed" if a["move"] in ("file", "fixed", "page") else "not_planned")
        self.record(f"pile: {a['move']}", f"{a['repo']}#{a['number']}", a["why"])

    def split_close(self, a: dict):
        """A ticket the size check split, closed once every part is done."""
        gh = self.need_write()
        gh.comment(self.cfg.org, a["repo"], a["number"], a["comment"])
        gh.close_issue(self.cfg.org, a["repo"], a["number"], reason="completed")
        self.record("closed a split ticket", f"{a['repo']}#{a['number']}", a["why"])

    def size_again(self, a: dict):
        """A ticket the size check held as another one's copy goes back to
        work (agentlib/heldcopies.py `settle_copies`): the start label back.
        So does one the system closed and somebody opened again (`said`, its
        words; agentlib/reopened.py), unless it is closed by now."""
        gh = self.need_write()
        if a.get("said") and gh.issue(self.cfg.org, a["repo"], a["number"]).get("state") != "open":
            return
        for lane in a["lanes"]:
            gh.remove_label(self.cfg.org, a["repo"], a["number"], lane)
        gh.add_labels(self.cfg.org, a["repo"], a["number"], [self.cfg.label("ready")])
        gh.comment(self.cfg.org, a["repo"], a["number"], a.get("said") or f"Starting again: this was held as a copy, and {a['says']}.")
        self.record("start label back on a ticket opened again" if a.get("said") else "start label back on a ticket held as a copy", f"{a['repo']}#{a['number']}", a["why"])

    def size_landed(self, a: dict):
        """A ticket held as another one's copy, closed as done now that the
        other one landed (agentlib/heldcopies.py): the comment, the label that
        takes its tracker item to done (agentlib/trackerclose.py
        `done_already`), then the close; a tick that dies on the way is
        finished by the next one. One somebody reopened is left alone."""
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], a["number"]
        now = gh.issue(org, repo, number)
        if now.get("state") != "open" or now.get("state_reason") == "reopened":
            return
        gh.add_labels(org, repo, number, [trackerclose.ALREADY_DONE])
        marker = heldcopies.MARKER.format(of=a["of"])
        if not any(marker in str(c.get("body") or "") and (c.get("user") or {}).get("login") == self.cfg.bot_login for c in gh.comments(org, repo, number)):
            gh.comment(org, repo, number, a["comment"])
        gh.close_issue(org, repo, number, reason="completed")
        self.record("closed a ticket held as a copy, its outcome landed", f"{repo}#{number}", a["why"])

    def choice(self, a: dict):
        """An owner's choice on a card (docs/sessions.md, "Choices"), carried
        out: its Choices ledger line first (what makes the bot's start label
        count, and the outcome the card shows), then the change. `drop`
        closes the issue and the bot's open pull request, and deletes the
        branch only when it has nothing the closed pull request did not;
        the line keeps the branch's last commit so it can be restored."""
        if a["kind"] not in choices.ISSUE_KINDS or a.get("target"):
            return self.choice_elsewhere(a)
        gh = self.need_write()
        org, repo, number, kind = self.cfg.org, a["repo"], int(a["issue"]), a["kind"]
        branch = markers.branch_for(number)
        sha, line, delete = None, choices.LINES[kind], False
        pulls = []
        if kind in choices.CLOSE_KINDS:
            line = line.format(what=f"{repo}#{number}")
        if kind == "drop":
            sha = gh.branch_sha(org, repo, branch)
            pulls = [p for p in gh.pulls_for_branch(org, repo, branch, state="open") if (p.get("user") or {}).get("login") == self.cfg.bot_login]
            delete = bool(sha) and all((p.get("head") or {}).get("sha") == sha for p in pulls) and bool(pulls)
            if sha and not delete:
                line = choices.LINES["drop_kept"]
        self.line(choices.TITLE, choices.BODY, choices.comment(a["choice_id"], kind, repo, number, runtime.run_id(), sha, a.get("brief"), line))
        if kind in choices.RETRIES:
            # The start label off and on again as the bot: a fresh count of
            # starts from a labelling that counts (the line above).
            for label in (self.cfg.label("ready"), self.cfg.label("stuck"), self.cfg.label("blocked")):
                if label in (a.get("labels") or []):
                    gh.remove_label(org, repo, number, label)
            if kind == "retry_narrow" and a.get("brief"):
                gh.comment(org, repo, number, "Started again by the owner, narrower. The next attempt is told: " + prompts.one_line(a["brief"], 300))
            elif a.get("session"):
                # A founder's "restart GS-n" to VECTOR.
                gh.comment(org, repo, number, f"Started again by a founder through VECTOR ({a['session']}), with a fresh set of attempts.")
            else:
                gh.comment(org, repo, number, "Started again by the owner, with a fresh set of attempts.")
            gh.add_labels(org, repo, number, [self.cfg.label("ready")])
        elif kind == "handoff":
            gh.assign(org, repo, number, [a["coordinator"]])
            gh.comment(org, repo, number, f"Handed to the coordinator (@{a['coordinator']}) by the owner. Nothing restarts by itself.")
        elif kind == "stop":
            # The start label off: nothing starts it again. A run that is
            # working stops itself (its run carries out the order).
            if self.cfg.label("ready") in (a.get("labels") or []):
                gh.remove_label(org, repo, number, self.cfg.label("ready"))
            gh.comment(org, repo, number, f"Stopped by an owner. It will not start again until someone puts `{self.cfg.label('ready')}` back on.")
        elif kind in ("pause", "resume"):
            gh.comment(org, repo, number, "Paused by an owner: no ghost starts on it until they resume it." if kind == "pause"
                       else "Resumed by an owner: a ghost can pick it up again.")
        elif kind in choices.CLOSE_KINDS:
            # Closing a card: the person's reason on the issue, then closed as they said.
            gh.comment(org, repo, number, choices.close_words(kind, a.get("brief"), a.get("by")))
            gh.close_issue(org, repo, number, reason="completed" if kind == "close_done" else "not_planned")
        elif kind == "drop":
            for pull in pulls:
                self.close_pull(gh, repo, int(pull["number"]), "Dropped by the owner, with its ticket.")
            gh.comment(org, repo, number, "Dropped by the owner: closed, and nothing more is tried."
                       + (f" Its branch `{branch}` was at {sha[:12]} and can be restored from there." if sha and delete
                          else f" Its branch `{branch}` is kept: it has commits the pull request did not." if sha else ""))
            gh.close_issue(org, repo, number, reason="not_planned")
            if delete:
                self.delete_branch(gh, repo, branch)
        if not a.get("session"):
            # A founder's restart through VECTOR has no card choice to answer: the lead's request is answered by the tick.
            self.choice_outcomes.append({"choice_id": a["choice_id"], "state": "done", "line": line})
        self.record(f"choice: {kind}", f"{repo}#{number}", line)

    def choice_elsewhere(self, a: dict):
        """A choice on a proposal's card or a job's (docs/sessions.md,
        "Choices"): its Choices ledger line first (for a job's pause or
        resume, the line is the pause itself: the planner reads it every
        tick), then, for an accept or a decline, the intake's decision, sent
        to the tracker with the tick's updates as the lead's account. A run
        now is dispatched by the schedule action that follows this one."""
        kind, target = a["kind"], a["target"]
        self.line(choices.TITLE, choices.BODY, choices.comment(a["choice_id"], kind, target, 0, runtime.run_id(), None, a.get("brief"), a["line"], key=a.get("key") or "",
                                                               by=a.get("by") or "", filed=a.get("filed") is True))
        if kind in choices.CLOSE_KINDS:
            # Closed by the tracker, read back there: said only from its answer.
            self.ticket_updates[a["tracker"]].append(choices.close_update(a["tracker"], target, a["item"], a["project"], a["choice_id"], kind,
                                                                          a.get("brief"), a.get("by"), a.get("lead") or ""))
            self.choice_outcomes.append({"choice_id": a["choice_id"], "state": "tracker", "line": a["line"]})
            self.record(f"choice: {kind}", target, "sent to the tracker; its outcome is said once the tracker took it")
            return
        if kind in choices.ITEM_KINDS:
            words = choices.tracker_words(kind, prompts.one_line(a["brief"], 300) if a.get("brief") else None, a.get("by"), a.get("back") is True and "reopen" in a,
                                          a.get("filed") is True)
            # Decided by the tracker, read back there: the outcome is said
            # only from the broker's answer (scripts/tickets_tick.py report).
            self.ticket_updates["plane"].append(trackers.update(f"ref:{target}", a["project"], f"choice/{a['choice_id']}", words, (),
                                                                # `back`: it was closed when this yes was carried out (planner `reopening`).
                                                                "group:cancelled" if kind == "decline" else "group:backlog" if a.get("back") else "",
                                                                a.get("assignee") or "", a.get("lead") or "", lane="none", intake=kind, reopen=a.get("reopen") or ""))
            self.choice_outcomes.append({"choice_id": a["choice_id"], "state": "tracker", "line": a["line"]})
            self.record(f"choice: {kind}", target, "sent to the tracker; its outcome is said once the tracker took it")
            return
        self.choice_outcomes.append({"choice_id": a["choice_id"], "state": "done", "line": a["line"]})
        self.record(f"choice: {kind}", target, a["line"])

    def stuck(self, a: dict):
        gh = self.need_write()
        # The planner may name the blocked label instead (work it refused to
        # start); any other label is not its to choose.
        label = self.cfg.label("blocked") if a.get("label") == self.cfg.label("blocked") else self.cfg.label("stuck")
        gh.add_labels(self.cfg.org, a["repo"], a["number"], [label])
        if a.get("clear_working"):
            gh.remove_label(self.cfg.org, a["repo"], a["number"], self.cfg.label("working"))
        gh.comment(self.cfg.org, a["repo"], a["number"], a["comment"])
        self.record("marked blocked" if label == self.cfg.label("blocked") else "marked stuck", f"{a['repo']}#{a['number']}", a["why"])

    def public_wording(self, gh, repo: str, number, asked: bool = True) -> str:
        """Why a person merges it for what it says on a public page, or '',
        read again here, just before the merge (agentlib/publicwords.py)."""
        site = self.cfg.public_words.get(repo)
        if not site:
            return ""
        try:
            files = gh.pull_files(self.cfg.org, repo, int(number))
        except GitHubError:
            files = None
        return pagereview.why_person(self.cfg, repo, files, lambda: runtime.ledger_comments(self.control, self.cfg, planner.REVIEWS_TITLE), ACTIONS_BOT, asked=asked)

    def issue_labels(self, gh, repo: str, number) -> set | None:
        """The issue's labels as they are now, just before a merge: an empty
        set for a pull request with no issue, None when they cannot be read."""
        if not number:
            return set()
        try:
            return {label.get("name") for label in (gh.issue(self.cfg.org, repo, int(number)) or {}).get("labels") or []}
        except (GitHubError, TypeError, ValueError):
            return None

    def moved(self, repo: str) -> str:
        """Why nothing may be merged or queued for this repository, or '': its
        main lives on the lab forge and this tick has no client that asks
        there, or nobody can tell (docs/projects.md `home`; docs/forge-main.md)."""
        home = projects.home(self.homes, repo)
        if home == "github" or self.there(repo):
            return ""
        return ("its main lives on the lab forge (projects.yml `home`), and GitHub has a copy: the change lands there" if home == "forge"
                else "where it lives is not known (projects.yml `home`), so nothing merges on GitHub")

    def lab_back(self, a: dict):
        """planner `lab_back`: a forge-shipped pull request that cannot merge as it is goes back to its ghost. The
        engine says why and closes it; the lab merge queue, seeing its word, frees the issue (merge_queue.py
        `stopped_by_hand`): a new attempt from the default branch, or a person the second time."""
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], int(a["pr"])
        where = f"{repo}#{number}"
        pull = gh.pull(org, repo, number)
        if (pull.get("state") != "open" or (pull.get("head") or {}).get("sha") != a.get("sha") or not mergequeue.app(self.cfg)
                or (pull.get("user") or {}).get("login") != mergequeue.app(self.cfg)
                or mergequeue.SHIPPED_LABEL not in {label.get("name") for label in pull.get("labels") or []}):
            self.record("lab back skipped", where, "it changed since it was planned, or is no forge-shipped pull request; the next tick looks again")
            return
        gh.comment(org, repo, number, mergequeue.back_comment(str(a.get("reason") or a.get("why") or ""), bool(a.get("person"))))
        gh.close_pull(org, repo, number)
        self.record("sent back to its ghost" if not a.get("person") else "sent to a person", where, str(a.get("reason") or a.get("why") or ""))

    def land(self, gh, a: dict, approval: str, record: str, decided: bool = False):
        """An approved pull request of a repository that lives on the lab
        forge: its lane is asked to land exactly this head (docs/forge-main.md),
        by the one word it listens for. Asking lands nothing: the lane reads
        the verdict itself, tests the change on the default branch, and the
        next plans see what became of it. Asked every tick until then, and
        written down once: `record` names the approving run for the merged
        line, as a queued one's does on GitHub (planner `person_merges`). One
        that could not be written, or whose ask went through unheard, is
        written by the next tick's ask."""
        org, repo, number, sha = self.cfg.org, a["repo"], int(a["pr"]), a["sha"]
        where = f"{repo}#{number}"
        try:
            said = gh.land(org, repo, number, sha, approval)
        except GitHubError as error:
            self.record("landing not asked", where, f"{error.status} {error.message}; the next tick tries again", ok=False)
            return
        if said == "taken_back" and isinstance(a.get("taken_back"), dict):
            # No review can make this commit land any more (docs/how-it-works.md, "A commit sent back is a writer's once"): asked
            # this once, then VECTOR's with both sides, not asked again by each tick.
            self.stuck({"repo": repo, "number": number, "why": a["taken_back"]["why"], "comment": a["taken_back"]["comment"]})
            return
        if said not in forgepulls.ASKED:
            self.record("merge skipped", where, {"moved": "the pull request changed since it was planned; the next tick looks again", "not_open": "it is not open any more",
                                                 "held": "it is held on the forge", "taken_back": "the lane or a person took this commit back; a new push is looked at again"}.get(said, f"the lane was not asked: {said}"))
            return
        if said == "asked" and decided:
            self.say_decided(gh, a)
        try:
            if said == "asked" or mergequeue.queued_at(gh.comments(org, repo, number), sha, self.cfg.bot_login, self.cfg.queue_record_logins) is None:
                gh.comment(org, repo, number, record)
        except GitHubError as error:
            self.record("could not write down what is landing", where, f"{error.status} {error.message}; the next tick does", ok=False)
        self.record("asked to land" if said == "asked" else "landing", where, f"{sha[:12]}, by the forge's merge lane: {a['why']}")

    def merge(self, a: dict):
        if isinstance(a.get("pr"), str):
            # A key (agentlib/pullkeys.py): a forge pull request is never merged here, nor anything of it read from
            # or written to GitHub. On the forge one way lands a change, the forge's lane, on its own approval
            # reading; Act only queues there (control#2863), which comes with that lane.
            try:
                key = pullkeys.parse(a["pr"])
            except ValueError:
                self.record("merge skipped", f"{a.get('repo')}", "the action names no pull request's key", ok=False)
                return
            if key.place == pullkeys.FORGE:
                self.record("merge skipped", str(key), "a forge pull request is landed by the forge's lane, never merged here", ok=False)
                return
            if key.repo != a.get("repo"):
                self.record("merge skipped", str(key), "the pull request's key names another repository", ok=False)
                return
            a = {**a, "pr": key.number}
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], a["pr"]
        where = f"{repo}#{number}"
        moved = self.moved(repo)
        if moved:
            self.record("merge skipped", where, moved)
            return
        pull = gh.pull(org, repo, number)
        if pull.get("state") != "open" or pull.get("draft") or (pull.get("head") or {}).get("sha") != a["sha"]:
            self.record("merge skipped", where, "the pull request changed since it was planned; the next tick looks again")
            return
        lab = a.get("lab") if isinstance(a.get("lab"), dict) else None
        if lab and not a.get("queue"):
            self.record("merge skipped", where, "a forge-shipped pull request is only ever queued", ok=False)
            return
        if lab and (not mergequeue.app(self.cfg) or (pull.get("user") or {}).get("login") != mergequeue.app(self.cfg)):
            self.record("merge skipped", where, "the forge-shipped pull request was not opened by the merge queue App", ok=False)
            return
        if not lab and (pull.get("user") or {}).get("login") != self.cfg.bot_login:
            # Only a pull request the bot opened is ever merged by the system.
            self.record("merge skipped", where, "the pull request was not opened by the bot", ok=False)
            return
        labels = {label.get("name") for label in pull.get("labels") or []}
        # A change labelled as touching a gated engine path, anywhere, never
        # merges on a model's approval; in the control repository, neither
        # does one whose files, read afresh here, hold one a person merges or
        # a closed or gated path without its two proven approvals, nor one
        # whose files cannot be read: a person merges it
        # (docs/security.md; agentlib/controlpaths.py `merge_refused`). The
        # last line of defence: the plan's reading is not trusted for this.
        # One exception: that a gated change of a repository on the forge has its
        # two approvals is the plan's word here, and the forge's lane proves it.
        # Elsewhere they say whether it changes what the lab forge runs.
        files, unread = self.merge_files(gh, repo, number, a["sha"])
        there = self.there(repo)        # read once: what the plan's word may do and where the change lands can't differ
        two = self.two_approvals(repo, number, a, files, there)
        refused = (controlpaths.merge_refused(repo, self.cfg.control_repo, labels, self.issue_labels(gh, repo, a.get("issue")), files=files, unread=unread, two=two, there=there, persons=self.cfg.person_files(repo))
                   or self.public_wording(gh, repo, number))
        if not refused and str(repo).lower() == str(self.cfg.control_repo).lower() and not a.get("queue") and not there:
            # Since control#1200 every merge in the control repository goes through the
            # coordinator's merge queue: the engine only ever queues there (below).
            refused = "in the control repository the engine only queues (projects.yml `merge_queue`): a person merges"
        if refused:
            self.record("merge skipped", where, refused, ok=False)
            return
        if self.cfg.label("stuck") in labels or self.cfg.label("working") in labels:
            self.record("merge skipped", where, "it was labelled stuck or working since it was planned")
            return
        # A Plane item's pull request with no issue (planner `item_merge`, P4b
        # 3c-5): issue 0 and its subject, never queued; checked again here by
        # its subject (reviewguard `check_subject`).
        subject = str(a.get("subject") or "")
        if subject and (a.get("issue") != 0 or not markers.SUBJECT_RE.fullmatch(subject)) or (not subject and not a.get("issue")):
            self.record("merge skipped", where, "a merge with no issue names its Plane item, and one with an issue names none", ok=False)
            return
        try:
            # A forge-shipped pull request's approval is at the lab head the merge queue's proof names (agentlib/labgate.py).
            # Its pull request is GitHub's (`approval_for`, agentlib/pullkeys.py): a forge key never reaches here.
            # `review: pull`: a fresh review of the pull request's own head, the commit the proof shows is that change.
            fresh = bool(lab) and lab.get("review") == "pull"
            approval = reviewguard.approval_for(repo, int(number), issue=int(a["issue"]), head=str(lab["head"]) if lab and not fresh else a["sha"],
                                                run=a.get("approved_run") or 0, task_hash=a.get("task_hash") or "", epoch=a.get("epoch") or "0",
                                                scope_digest=a.get("scope_digest") or "", subject=subject)
            if subject and lab:
                raise effectivescope.ScopeError("a forge-shipped pull request is an issue's")
            if subject:
                reviewguard.check_subject(gh, self.control, self.cfg, approval)
            else:
                reviewguard.check(gh, self.control, self.cfg, approval, shipped=(a["sha"], str(lab["base"])) if lab else None, fresh=fresh)
        except (effectivescope.ScopeError, GitHubError) as error:
            self.record("merge skipped", where, f"acceptance scope held: {error}", ok=False)
            return
        # The commit that lands on the default branch gets its title and
        # message from here, not from the agent's commits: a squash would
        # otherwise carry their text (and a "[skip ci]" in it) along.
        title = f"{prompts.commit_title(a.get('title') or '') or 'Agent change'} (#{number})"
        message = f"Issue #{a['issue']}. Written by an agent, reviewed at {a['sha'][:12]}, merged by the system when every check was green."
        if subject:
            message = f"Plane {subject.split(':', 1)[1]}. Written by an agent, reviewed at {a['sha'][:12]}, merged by the system when every check was green."
        if there:
            work = a.get("approved_run") if isinstance(a.get("approved_run"), int) and not isinstance(a.get("approved_run"), bool) else 0
            what = "Plane " + subject.split(":", 1)[1] if subject else f"Issue #{a['issue']}"
            self.land(gh, a, f"{what}: approved with low risk at {sha12(a)}" + (f" by run {work}" if work else "") + ", and every check is green.",
                      mergequeue.enqueue_comment(a["sha"], int(a["issue"]), int(number), title,
                                                 f"{what}. Written by an agent, reviewed at {sha12(a)}, landed by the lab forge's lane when every check on the default branch with it was green.",
                                                 work, task_hash=approval.task_hash, epoch=approval.epoch, scope_digest=approval.scope_digest, subject=subject,
                                                 **(self.approval_record(a) if two == "" else {})), decided=True)
            return
        if a.get("queue"):
            # projects.yml `merge_queue` (agentlib/mergequeue.py): the coordinator's merge queue
            # tests it on the default branch with the entries ahead of it and squash-merges it,
            # pinned to this commit, when every check there is green. Queued is in progress: the
            # planner waits on the label, and the merged line is written when it has merged.
            work = a.get("approved_run") if isinstance(a.get("approved_run"), int) and not isinstance(a.get("approved_run"), bool) else 0
            message = (f"{'Plane ' + subject.split(':', 1)[1] if subject else 'Issue #' + str(a['issue'])}. Written by an agent, reviewed at "
                       f"{a['sha'][:12]}, merged by the merge queue when every check on the default branch with it was green."
                       + self.approved_by(a, two))
            try:
                gh.comment(org, repo, number, mergequeue.enqueue_comment(a["sha"], int(a["issue"]), int(number), title, message, work,
                           task_hash=approval.task_hash, epoch=approval.epoch, scope_digest=approval.scope_digest, subject=subject,
                           **(self.approval_record(a) if two == "" else {})))
                gh.add_labels(org, repo, number, [mergequeue.LABEL])
            except GitHubError as error:
                self.record("queue failed", where, f"{error.status} {error.message}; the next tick tries again", ok=False)
                return
            self.say_decided(gh, a)
            self.record("queued", where, f"queued {a['sha'][:12]} for the merge queue: {a['why']}")
            return
        try:
            # `sha` makes GitHub refuse the merge if the head moved in between.
            gh.merge(org, repo, number, a["sha"], a["method"], title, message)
        except GitHubError as error:
            if error.status in (405, 422):
                # Not allowed to merge it (a branch rule, a conflict, a
                # workflow file in the diff). Retrying every tick will not
                # help: hand it to a person.
                gh.add_labels(org, repo, number, [self.cfg.label("stuck")])
                gh.comment(
                    org, repo, number,
                    "The system tried to merge this pull request (green, approved with low risk) and GitHub refused: "
                    f"{prompts.one_line(error.message)}\n\n"
                    f"Needs a person: merge it by hand, or fix what blocks it and remove `{self.cfg.label('stuck')}`.",
                )
                self.record("merge refused, marked stuck", where, error.message, ok=False)
                return
            self.record("merge failed", where, f"{error.status} {error.message}; the next tick tries again", ok=False)
            return
        outcome = f"merged {a['sha'][:12]} ({a['method']}): {a['why']}"
        self.say_decided(gh, a)
        try:
            # The merged line: which change of which issue, at
            # which commit, merged by the tick, on whose approval.
            work = a.get("approved_run") if isinstance(a.get("approved_run"), int) and not isinstance(a.get("approved_run"), bool) else 0
            self.ledger(markers.merged_marker(repo, int(a["issue"]), int(number), a["sha"], runtime.run_id(), "tick", work, trial=self.cfg.is_trial(repo),
                                              **({"subject": subject} if subject else {})),
                        f"{repo} {subject}: pull request #{number} merged at {a['sha'][:12]}" if subject
                        else f"{repo}#{a['issue']}: pull request #{number} merged at {a['sha'][:12]}")
        except (GitHubError, ValueError, TypeError, KeyError) as error:
            outcome += f"; the merged line could not be written ({getattr(error, 'status', type(error).__name__)})"
        try:
            if a.get("branch"):
                self.delete_branch(gh, repo, a["branch"])
        except GitHubError:
            outcome += "; could not delete the branch"
        self.record("merged", where, outcome)

    def say_decided(self, gh, a: dict) -> None:
        """On the ticket, one comment edited in place: which model's review
        decided the change GPT wrote, and which only read it first
        (agentlib/claudewait.py `decided`). This run's token may write on
        issues; the review's own may not. An extra: a failure is on the
        record and stops nothing."""
        if not a.get("decided") or not a.get("issue"):
            return
        repo, issue, body = a["repo"], int(a["issue"]), f"{claudewait.MARK}\n{a['decided']}"
        try:
            mine = [c for c in gh.comments(self.cfg.org, repo, issue)
                    if (c.get("user") or {}).get("login") == self.cfg.bot_login and (c.get("body") or "").startswith(claudewait.MARK)]
            if mine:
                gh.update_comment(self.cfg.org, repo, mine[-1]["id"], body)
            else:
                gh.comment(self.cfg.org, repo, issue, body)
        except GitHubError as error:
            self.record("could not say who decided", f"{repo}#{issue}", f"{error.status} {error.message}", ok=False)

    def builder_merge(self, a: dict):
        """A builder's pull request the planner found approved by another
        family at its head and green (agentlib/builderprs.py): merged, or
        queued where the merge queue serves the repository (always in the
        control repository), pinned to that head. Everything the plan read is
        read again here, just before: the pull request (open, not a draft, its
        head the approved commit, a builder's, still labelled for review, not
        stuck or queued), its files in the control repository, and its checks,
        which must still all be finished and green. So a head that moved or a
        check that turned since the plan refuses, and the next tick looks again."""
        gh = self.need_write()
        org, repo, number, sha = self.cfg.org, a["repo"], int(a["pr"]), a["sha"]
        where = f"{repo}#{number}"
        settings, own = self.cfg.builders, a.get("own")
        if settings is None and own is None:
            self.record("merge skipped", where, "business.yml has no `builders`", ok=False)
            return
        moved = self.moved(repo)
        if moved:
            self.record("merge skipped", where, moved)
            return
        pull = gh.pull(org, repo, number)
        head = pull.get("head") or {}
        if pull.get("state") != "open" or pull.get("draft") or head.get("sha") != sha:
            self.record("merge skipped", where, "the pull request changed since it was planned (its head moved, or it closed); the next tick looks again")
            return
        login = (pull.get("user") or {}).get("login") or ""
        labels = {label.get("name") for label in pull.get("labels") or []}
        if own is not None:
            # A change an owner said yes to: exactly that one, read from this head (agentlib/owndrafts.py).
            wrong = owndrafts.wrong(gh, self.cfg, number, pull, own)
            if wrong:
                self.record("merge skipped", where, wrong)
                return
        elif not builderprs.sent(settings, self.cfg.bot_login, pull):
            self.record("merge skipped", where, f"not a builder's pull request sent to the review any more (`{settings.label}`, or no draft on the lab's forge)", ok=False)
            return
        if (pull.get("base") or {}).get("ref") != a.get("base"):
            self.record("merge skipped", where, "its base changed since it was planned")
            return
        if self.cfg.label("stuck") in labels or mergequeue.LABEL in labels:
            self.record("merge skipped", where, "it was labelled stuck or queued since it was planned")
            return
        control = str(repo).lower() == str(self.cfg.control_repo).lower()
        files, unread = self.merge_files(gh, repo, number, sha)
        there = self.there(repo)        # read once: what the plan's word may do and where the change lands can't differ
        two = self.two_approvals(repo, number, a, files, there)
        refused = controlpaths.merge_refused(repo, self.cfg.control_repo, labels, set(), files=files, unread=unread, two=two, there=there, persons=self.cfg.person_files(repo)) or self.public_wording(gh, repo, number, asked=False)
        if not refused and control and not a.get("queue") and not there:
            refused = "in the control repository the engine only queues: a person merges"
        if refused:
            self.record("merge skipped", where, refused, ok=False)
            return
        state, failed, pending = planner.commit_state(self.read, org, repo, sha, a.get("base") or "", number, own=builderprs.own_branch(pull) if own is None else None)
        if state != "success":
            self.record("merge skipped", where, f"its checks are {state} now ({', '.join((failed or pending)[:4])}); the next tick looks again")
            return
        title = f"{prompts.commit_title(a.get('title') or '') or 'Builder change'} (#{number})"
        queue = bool(a.get("queue")) or there
        message = builderprs.merge_message(login, sha, queue) + self.approved_by(a, two, there)
        if queue:
            work = a.get("approved_run") if isinstance(a.get("approved_run"), int) and not isinstance(a.get("approved_run"), bool) else 0
            if there:
                self.land(gh, a, f"{'A builder' if own is None else 'An owner'}'s change, approved by another model family at {sha[:12]}" + (f" by run {work}" if work else "") + ", and every check is green.",
                          mergequeue.enqueue_comment(sha, 0, number, title, message, work, **(self.approval_record(a) if two == "" else {})))
                return
            try:
                gh.comment(org, repo, number, mergequeue.enqueue_comment(sha, 0, number, title, message, work, **(self.approval_record(a) if two == "" else {})))
                gh.add_labels(org, repo, number, [mergequeue.LABEL])
            except GitHubError as error:
                self.record("queue failed", where, f"{error.status} {error.message}; the next tick tries again", ok=False)
                return
            self.record("queued", where, f"queued {sha[:12]} for the merge queue: {a['why']}")
            return
        try:
            gh.merge(org, repo, number, sha, a.get("method") or self.cfg.merge_method, title, message)
        except GitHubError as error:
            if error.status in (405, 422):
                gh.add_labels(org, repo, number, [self.cfg.label("stuck")])
                gh.comment(org, repo, number, "The system tried to merge this builder's pull request (green, approved by another model family) and GitHub "
                                              f"refused: {prompts.one_line(error.message)}\n\nThe builder fixes what blocks it and takes "
                                              f"`{self.cfg.label('stuck')}` off; the system merges it once it is green and approved again.")
                self.record("merge refused, marked stuck", where, error.message, ok=False)
                return
            self.record("merge failed", where, f"{error.status} {error.message}; the next tick tries again", ok=False)
            return
        self.record("merged", where, f"merged {sha[:12]}: {a['why']}")

    def release_merge(self, a: dict):
        """A release or bump pull request the planner found green with only what its kind may
        change (agentlib/releaseprs.py): merged at GitHub, never queued, pinned to that
        head. All of it is read again here first: still switched on, the pull request (open, its
        head the planned one, by a release login, the branch of its kind, the same base, not held,
        stuck or queued), its files and their lines against ghost's tag, and every check green."""
        gh = self.need_write()
        org, repo, number, sha = self.cfg.org, a["repo"], int(a["pr"]), a["sha"]
        where = f"{repo}#{number}"
        settings = self.cfg.release_prs
        if settings is None or not settings.on:
            self.record("merge skipped", where, "release pull requests aren't switched on (business.yml `release_prs`)", ok=False)
            return
        # Its content and its base are read from GitHub, and it merges there: once the repository's main lives on the
        # lab's forge, a merge at GitHub would part the copy from it (docs/forge-main.md).
        moved = self.moved(repo) or (releaseprs.ON_THE_FORGE if self.there(repo) else "")
        if moved:
            self.record("merge skipped", where, moved)
            return
        pull = gh.pull(org, repo, number)
        head = pull.get("head") or {}
        if pull.get("state") != "open" or pull.get("draft") or head.get("sha") != sha:
            self.record("merge skipped", where, "the pull request changed since it was planned; the next tick looks again")
            return
        login = (pull.get("user") or {}).get("login") or ""
        labels = {label.get("name") for label in pull.get("labels") or []}
        found = releaseprs.kind_of(settings, repo, head.get("ref") or "")
        if found is None or found[0] != a.get("kind") or not releaseprs.listed(settings, repo, login, pull.get("title") or "") \
                or (head.get("repo") or {}).get("full_name") != ((pull.get("base") or {}).get("repo") or {}).get("full_name"):
            self.record("merge skipped", where, "not a release or bump pull request of a release login any more", ok=False)
            return
        default = (gh.repo(org, repo) or {}).get("default_branch") or ""
        if (pull.get("base") or {}).get("ref") != a.get("base") or a.get("base") != default or self.cfg.label("stuck") in labels or mergequeue.LABEL in labels:
            self.record("merge skipped", where, "its base isn't the default branch as planned, or it was labelled stuck or queued since")
            return
        if pull.get("mergeable") is False:
            self.record("merge skipped", where, "it conflicts with the default branch now: a reviewer looks", ok=False)
            return
        held = controlpaths.held(labels, set())
        if held:
            self.record("merge skipped", where, held)
            return
        kind, version = found
        checked_against: list = []
        why = releaseprs.judge(gh, org, settings, repo, number, sha, kind, version, head.get("ref") or "", default, checked_against,
                               persons=self.cfg.person_files(repo))
        if why:
            self.record("merge skipped", where, f"it stays with a reviewer: {why}", ok=False)
            return
        state, failed, pending = planner.commit_state(gh, org, repo, sha, a.get("base") or "", number)
        if state != "success":
            self.record("merge skipped", where, f"its checks are {state} now ({', '.join((failed or pending)[:4])}); the next tick looks again")
            return
        # the default branch's tip right before landing must be the very commit the content was checked against
        # (the same comparison's merge base): one that moved since waits for the next tick
        checked = checked_against[0] if checked_against else ""
        try:
            tip = (gh.commit(org, repo, default) or {}).get("sha") or ""
        except GitHubError as error:
            self.record("merge skipped", where, f"the default branch could not be read again ({error.status}); the next tick looks again")
            return
        if not checked or checked != tip:
            self.record("merge skipped", where, "the default branch moved since its content was checked; the next tick checks again")
            return
        # and the pull request still targets it at the same head: the merge pins only the head
        again = gh.pull(org, repo, number)
        held = controlpaths.held({label.get("name") for label in again.get("labels") or []}, set())
        if held or (again.get("base") or {}).get("ref") != default or (again.get("head") or {}).get("sha") != sha or again.get("state") != "open":
            self.record("merge skipped", where, held or "the pull request's base or head changed since it was checked; the next tick checks again")
            return
        title = f"{prompts.commit_title(a.get('title') or '') or 'Release'} (#{number})"
        # never queued (agentlib/releaseprs.py): a queue would merge it later onto another main than the one checked
        message = releaseprs.merge_message(kind, login, sha, False)
        try:
            # always squashed: what lands is the one checked tree, never the pull request's own commits,
            # where one could add something and a later one take it out again
            gh.merge(org, repo, number, sha, "squash", title, message)
        except GitHubError as error:
            self.record("merge failed", where, f"{error.status} {error.message}; the next tick tries again", ok=False)
            return
        self.record("merged", where, f"merged {sha[:12]}: {a['why']}")

    def two_approvals(self, repo: str, number: int, a: dict, files, there: bool) -> str | None:
        """What controlpaths.merge_refused asks of a gated path: '' when its
        two approvals of exactly this head are proven, read from the ledger
        again here (agentlib/approvals.py), else why not; None when nobody
        needs to ask. A read GitHub does not answer proves nothing. Once the
        repository lives on the forge (`there`, the caller's one reading, by
        which it also lands) its lane proves them, and here only the plan's
        own record is asked."""
        if str(repo).lower() != str(self.cfg.control_repo).lower() or not controlpaths.needs_two(files):
            return None
        settings = approvals.settings_of(self.cfg)
        if not settings.on:
            return None
        if there:
            # On the lab's forge asking lands nothing: its lane reads both approvals and who wrote the change from the store itself, before
            # its test and again just before it lands (approvals.py `forge_refusal`). So the plan's word is enough to ask on, and GitHub,
            # which has only a copy, is asked nothing.
            return "" if a.get("approvals") and a.get("writers") else "the plan names no two approvals of it, or not who wrote it"
        try:
            _pair, why = approvals.proven(self.read, self.control, self.cfg.org, self.cfg.control_repo, repo, int(number), a["sha"], settings, a.get("approvals"),
                                          branch=self.ref, writers=a.get("writers"), paths=files)
        except GitHubError as error:
            return f"GitHub answered {error.status}; the next tick looks again"
        return why

    @staticmethod
    def approval_record(a: dict) -> dict:
        """What the queue's record says of a gated path's two approvals: where they are, and who wrote the change."""
        return {"approvals": a.get("approvals") or (), "writers": a.get("writers") or ()}

    @staticmethod
    def approved_by(a: dict, two, there: bool = False) -> str:
        """The commit's own line for a gated path: which two models approved it. On the forge the lane says which count."""
        if there:
            return " It changes the engine's own gated files; the lane checked the approvals it takes, of this exact commit." if two == "" else ""
        return f" It changes the engine's own gated files; two models approved this exact commit: {a['approved_by']}." if two == "" and a.get("approved_by") else ""

    def lift_hold(self, a: dict):
        """The engine's own hold off a pull request that had it for a gated
        path alone (agentlib/lifthold.py), read again from GitHub here. Only
        the files its ready patches name in the Reviews ledger (`patched`)
        are the plan's: Act does not read that ledger."""
        gh = self.need_write()
        org, repo, number, issue = self.cfg.org, a["repo"], int(a["number"]), int(a["issue"])
        where = f"{repo}#{number}"
        pull = gh.pull(org, repo, number)
        labels = {label.get("name") for label in pull.get("labels") or []}
        if (str(repo).lower() != str(self.cfg.control_repo).lower() or self.cfg.review_gated_merge != approvals.TWO or pull.get("state") != "open"
                or (pull.get("head") or {}).get("sha") != a["sha"] or controlpaths.GATED_LABEL not in labels):
            self.record("hold kept", where, "the pull request changed since it was planned; the next tick looks again")
            return
        files, unread = self.merge_files(gh, repo, number, a["sha"])
        kept = lifthold.why_kept(pull, gh.issue_history(org, repo, number), self.issue_labels(gh, repo, issue),
                                 gh.comments(org, repo, number), gh.comments(org, repo, issue), files, unread, self.cfg.bot_login, a.get("patched") or ())
        if kept:
            self.record("hold kept", where, kept)
            return
        # The label that says how it merges first: a step that fails leaves the hold, and the next tick begins again.
        gh.add_labels(org, repo, number, [controlpaths.TWO_LABEL])
        if not gh.remove_label(org, repo, number, controlpaths.GATED_LABEL):
            self.record("hold kept", where, "someone took the label off meanwhile")
            return
        gh.comment(org, repo, number, lifthold.comment_text())
        self.record("took the hold off", where, a["why"])

    def merge_files(self, gh: GitHub, repo: str, number: int, sha: str) -> tuple[list | None, str]:
        """(the paths a pull request changes, read afresh
        from GitHub's list of its files, renames' old names too; '') or
        (None, why). The pull request is read again after its files: they
        count only if its head is still `sha`, the approved commit, so the
        list is that commit's (the merge itself is pinned to `sha` too)."""
        try:
            entries = gh.pull_files(self.cfg.org, repo, number)
            head = ((gh.pull(self.cfg.org, repo, number) or {}).get("head") or {}).get("sha")
        except GitHubError as error:
            return None, f"GitHub answered {error.status}"
        if head != sha:
            return None, "its head moved while its files were read"
        return controlpaths.listed_paths(entries, controlpaths.PULL_FILES_MOST)

    def kept_verdict(self, a: dict):
        """A verdict a review run finished and GitHub's rate limit kept it
        from writing (agentlib/keptverdict.py; the planner checked the run
        and its artifact): written to the Reviews ledger as that run's
        verdict, with `posted=` naming this tick run. Once: not when a line
        of the last days names the run already."""
        repo, pr, run = a["repo"], int(a["pr"]), int(a["run"])
        where = f"{repo}#{pr}"
        if keptverdict.none_here(self.cfg.control_repo):
            # A plan made before the move, or by an older engine: never written on the forge.
            self.record("kept verdict not written", where, f"review run {run}: no kept verdicts on the forge", ok=False)
            return
        try:
            comment = keptverdict.posted(keptverdict.checked_comment(a["comment"], run, repo, int(a["issue"]), a["sha"]), runtime.run_id())
        except (KeyError, TypeError, ValueError) as error:
            self.record("kept verdict not written", where, f"review run {run}: {error}", ok=False)
            return
        recent = runtime.ledger_comments(self.control, self.cfg, planner.REVIEWS_TITLE, since=runtime.now() - timedelta(days=3))
        if any(entry.run == run for entry in markers.ledger_entries(recent, ACTIONS_BOT)):
            self.record("kept verdict already written", where, f"review run {run}: the Reviews ledger names it")
            return
        try:
            binding = keptverdict.checked_binding(a.get("binding"))
            if binding is None or self.write is None:
                raise effectivescope.ScopeError("the saved verdict has no authenticated scope binding or target identity")
            if (self.write.pull(self.cfg.org, repo, pr).get("head") or {}).get("sha") != a["sha"]:
                raise effectivescope.ScopeError("the pull request head changed")
            current = self.write.issue(self.cfg.org, repo, int(a["issue"]))
            vouched = trackers.trusted_vouch(self.control, self.cfg, repo, int(a["issue"]), runtime.now()) if (current.get("user") or {}).get("login") == self.cfg.bot_login else ""
            fingerprint = tasks.read(self.write, self.cfg, repo, current, markers.parse_epoch(binding.epoch), vouched).fingerprint
            if fingerprint != binding.task_hash:
                raise effectivescope.ScopeError("the authenticated task changed after the review")
            inputs = {"repo": repo, "issue": int(a["issue"]), "pr": pr, "task_hash": binding.task_hash, "epoch": binding.epoch}
            scope = effectivescope.resolve_review(self.control, self.cfg, inputs, a["sha"], target=self.write)
            effectivescope.check(scope, binding.scope_digest)
            effectivescope.check_review(self.control, self.cfg, inputs, a["sha"], scope, target=self.write)
        except (effectivescope.ScopeError, GitHubError, ValueError) as error:
            reason = f"GitHub answered {error.status}" if isinstance(error, GitHubError) else str(error)
            self.record("kept verdict held", where, f"review run {run}: {reason}; saved verdict retained without a writer retry", ok=False)
            return
        self.reviews_line(comment)
        self.record("kept verdict written", where, a["why"])

    def merged_line(self, a: dict):
        """A change of the agents' a person merged (planner `person_merges`):
        its merged line, `by=person`."""
        # `by=tick`: the merge queue merged what the tick queued (planner person_merges).
        by = "tick" if a.get("by") == "tick" else "person"
        work = a.get("work") if by == "tick" and isinstance(a.get("work"), int) and not isinstance(a.get("work"), bool) else 0
        who = "the merge queue" if by == "tick" else "a person"
        # An item's pull request (planner `person_merges`, P4b 3c-8): issue 0 and its subject.
        subject = str(a.get("subject") or "") if markers.SUBJECT_RE.fullmatch(str(a.get("subject") or "")) and not int(a["issue"]) else ""
        self.ledger(markers.merged_marker(a["repo"], int(a["issue"]), int(a["pr"]), a["sha"], runtime.run_id(), by, work, trial=self.cfg.is_trial(a["repo"]),
                                          **({"subject": subject} if subject else {})),
                    f"{a['repo']} {subject}: pull request #{int(a['pr'])} was merged by {who}" if subject
                    else f"{a['repo']}#{a['issue']}: pull request #{int(a['pr'])} was merged by {who}")
        self.record("merged line", f"{a['repo']}#{a['pr']}", f"merged by {who}, written down")

    def waits_line(self, waiting: list, actions: list | None = None):
        """What waited this tick (the plan's `waiting`), one comment in the
        month's Waits ledger, each wait with the planner's rule that holds
        it, and what moved since the tick before with who moved it
        (markers.waits_moves; ticket 606: read from the last line of the
        last two hours, none when there is none). Never fails the tick."""
        try:
            items = [i for i in waiting if isinstance(i, dict)]
            try:
                earlier = markers.waits_entries(runtime.ledger_comments(self.control, self.cfg, markers.WAITS_TITLE, runtime.now(), months=1,
                                                                        since=runtime.now() - timedelta(hours=2)), ACTIONS_BOT)
            except GitHubError:
                earlier = []
            moved = markers.waits_moves(earlier[-1] if earlier else None, items, [a for a in actions or [] if isinstance(a, dict)])
            line = markers.waits_comment(runtime.run_id(), runtime.now(), items, moved)
            there, waits = markers.waits_size(line)
            if there < waits + len(moved):
                whole.cut("the Waits line", there, waits + len(moved))
            ledgerwrite.append(self.control, self.cfg, markers.WAITS_TITLE, line, markers.WAITS_BODY)
        except GitHubError as error:
            self.record("waits line failed", "Waits", f"{error.status} {error.message}", ok=False)

    def work(self, a: dict):
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], a["label_number"]
        # A run of a Plane item with no issue copy (planner `start_item`, P4b
        # 3c-3): issue 0 and its subject; no issue is labelled, and every
        # line names the subject. Anything else with issue 0 starts nothing.
        subject = str(a.get("subject") or "")
        # A fix round on an item's pull request (planner `item_fix`, P4b 3c-7): the
        # same, with `mode` fix and the pull request; never a restart or kept work.
        item_fix = a["mode"] == "fix" and isinstance(a.get("pr"), int) and not isinstance(a.get("pr"), bool) and a["pr"] > 0 \
            and a.get("reason") in ("checks", "review", "conflict") and not a.get("restart") and not a.get("resume")
        if subject and (a["issue"] != 0 or not (a["mode"] == "new" or item_fix) or not markers.SUBJECT_RE.fullmatch(subject)) or (not subject and not a["issue"]):
            self.record("could not start work", f"{repo}#{number}", "a start with no issue must name its Plane item, and one with an issue none", ok=False)
            return
        on = {"subject": subject} if subject else {}
        resume = str((a.get("resume") or {}).get("prior") or "") if a.get("reason") in ("resume", "parked") else ""
        if resume and not markers.PRIOR_RE.match(resume) or (resume and "-" in resume.split(".", 1)[0]):
            self.record("could not start work", f"{repo}#{number}", "the kept work to carry on is not named as one earlier run's archive", ok=False)
            return
        if resume and a.get("mode") == "fix" and (a.get("reason") != "resume" or resume.split(".")[5] != "none"):
            self.record("could not start work", f"{repo}#{number}", "a saved fix must name its own contract-free archive", ok=False)
            return
        if a.get("reason") in ("resume", "parked") and not resume:
            self.record("could not start work", f"{repo}#{number}", "a resumed attempt names no kept work", ok=False)
            return
        where = f"{repo} {subject}" if subject else f"{repo}#{number}"
        working = self.cfg.label("working")
        mode = a.get("ledger_mode") or a["mode"]
        # 1. The start is written down in this repository, before anything is
        #    started: the planner counts these, and nothing a run says later
        #    can take one back. 2. The mark. 3. The dispatch. If the dispatch
        #    itself fails, the start is taken back with a cancel line: a run
        #    that never existed must not use up the issue's starts.
        inputs = {
            # `subject`: a Plane item's run with no issue (P4b 3c-2, started by planner `start_item`); empty for an issue's.
            "repo": repo, "issue": a["issue"], "subject": subject, "mode": a["mode"], "pr": a.get("pr") or "", "attempt": a.get("attempt") or 1,
            "reason": a.get("reason") or "", "runner": a["runner"], "review_runner": a["review_runner"], "account": a["account"],
            "tries": a.get("tries") or 1, "timeout_minutes": a["timeout_minutes"], "epoch": a["epoch"], "task_hash": a["task_hash"],
            # The session store's anchor of the work, for the run's session
            # grant (docs/media.md, "The session grant"); empty when unknown.
            "session_anchor": a.get("session_anchor") or "",
            # Acts the ghost may ask for (docs/tools.md): set only for a
            # ticket a person allowed them on, so absent everywhere else.
            "create_acts": str(int(a["create_acts"])) if a.get("create_acts") else "",
            # Only these of the business's Google accounts (docs/google.md,
            # "Several accounts"): empty, every account it connected for its agents.
            "google_accounts": a.get("google_accounts") or "",
            # The first round of an attempt: only a work run's own finish job
            # starts a fix round (docs/how-it-works.md, "Fix rounds"). Kept
            # work carried on in a new attempt starts at round 2, from the
            # kept archive the planner named ("Kept work and the review cap"):
            # the round follows from its `prior` (work.py `round_of`).
            "prior": resume or "",
            # Which model family writes it (docs/how-it-works.md, "Which model writes").
            # Empty is Claude, so every run's binding stays as it was.
            "family": a.get("family") if a.get("family") in markers.OTHER_WRITERS else "",
            # One start's sandbox size, after a run killed for memory (planner `memory_size`).
            "sandbox": a.get("sandbox") if a.get("sandbox") in ("small", "standard", "large") else "",
            # A proof run, from a person's `proof:any` label (planner `proof_allowed`).
            "arch": "any" if a.get("arch") == "any" else "",
            # The shell set the planner picked by free room (docs/how-it-works.md,
            # "Which shell set"): one runner label, or empty for the usual one.
            # Only one of business.yml's sets (`runners.shells`); the run's
            # prepare job checks it again, with the repository's architecture.
            "shell": a["shell"] if a.get("shell") in {s.label for s in self.cfg.shell_sets} else "",
            # The ticket's own model and effort (planner): only a pair on the
            # family's allowed list (agentlib/writerpick.py), else both empty, the default.
            **writer_choice(self.cfg, a),
        }
        nonce = starts.new_nonce()
        forge = self.on_forge("work", repo)
        if forge and a.get("lab_read") is True:
            inputs["lab"] = "yes"               # the ticket is for the lab: there the broker gives its run the pod that reads it, and reads the label itself
        if forge and forgestarts.machine_of(a):
            inputs["machine"] = forgestarts.ARM64       # its models' runs there: the planner's choice, for a repository that builds on it (`prepare` looks again)
        restart = a.get("restart")
        # A branch left over from a pull request closed without merging
        # (planner `stale_branch`) is kept: no work is lost (agentlib/
        # stoppedwork.py). The run carries on from it, its checks and review
        # over the whole change. Until 2026-12-12 it was deleted here first.
        stale = a.get("stale_branch") if isinstance(a.get("stale_branch"), dict) else None
        if stale and (stale.get("branch") != markers.branch_for(a["issue"]) or not re.fullmatch(r"[0-9a-f]{40}", str(stale.get("sha") or ""))):
            stale = None
        # But not the lab merge queue's own of an approved change that was sent back: its commit is the queue's, so no
        # attempt that starts on it can publish. It stays on its closed pull request, from where the run takes the change
        # (work.py `came_back`); the branch goes first, for with it there the run's own commits would not fit on it.
        back = stale if stale and stale.get("shipped") is True else None
        if back or restart:
            stale = None
        if back and not self.there(repo):
            try:
                if gh.branch_sha(org, repo, back["branch"]) == back["sha"]:
                    self.delete_branch(gh, repo, back["branch"])
            except GitHubError as error:
                if error.status not in (404, 422):
                    self.record("could not start work", where, f"the sent-back pull request's branch could not be removed ({error.status}); the next tick tries again", ok=False)
                    return
        def close_old():
            """A restart's old pull request, closed once its start is written down: the planner knows a restart by that line, not by the pull request."""
            if restart:
                # A restart: the old pull request is closed, and its branch is
                # kept (agentlib/stoppedwork.py), so the new run carries on from
                # its commits with the handoff note and what failed. Until
                # 2026-12-12 the branch was deleted and the run began from scratch.
                closing = ("The fix rounds for this pull request are used up. The system is closing it and starting "
                           f"{'the Plane item ' + subject.split(':', 1)[1] if subject else 'the issue'} again, "
                           "once, on the same branch: its commits are kept, and the new attempt gets a brief that says what failed here.")
                if not self.there(repo):
                    gh.comment(org, repo, restart["pr"], closing)
                self.close_pull(gh, repo, restart["pr"], closing)

        def mark():
            if not subject:
                gh.add_labels(org, repo, number, [working])
                gh.remove_label(org, repo, a["issue"], self.cfg.label("blocked"))

        def unmark():
            try:
                if not subject:
                    gh.remove_label(org, repo, number, working)
            except GitHubError:
                pass

        # On the lab's forge the line alone can start the run (planner
        # `forge_again`), so there the mark comes before it.
        try:
            if forge:
                mark()
            written = self.ledger_start(
                markers.run_marker("start", repo, a["issue"], a["epoch"], mode, a["account"], a["task_hash"], run=runtime.run_id(), ghost=self.checked_ghost(a.get("ghost")),
                                   family=a.get("family") if a.get("family") in markers.FAMILIES else "", labelled_by=str(a.get("labelled_by") or ""),
                                   label_at=label_time(a.get("label_at")), trial=self.cfg.is_trial(repo), proof=a.get("arch") == "any",
                                   why=a.get("why_code") if markers.why_code(a.get("why_code") or "") else "",
                                   plan=str(a.get("plan") or "") if re.fullmatch(r"(?:claude-account-[1-9][0-9]?|chatgpt-plan|lab-model)", str(a.get("plan") or "")) else "",
                                   model=inputs["model"] or (str(a.get("model") or "") if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", str(a.get("model") or "")) else ""),
                                   shell=inputs["shell"], tests=str(a.get("tests") or "") if re.fullmatch(r"[0-9a-f]{12}", str(a.get("tests") or "")) else "",
                                   handoff=str(a.get("handoff") or "") if a.get("handoff") in quicktrial.REASONS else "",
                                   route=str(a.get("route") or "") if labroute.valid(a.get("route") or "") else "",
                                   rule=a.get("route_rule") if a.get("route_rule") in markers.ROUTE_RULES else "",
                                   pick=a.get("pick_rule") if a.get("pick_rule") in markers.PICK_RULES else "", **on),
                "work", nonce, inputs, f"{where}: start {a.get('attempt') or 1} ({mode}), {self.writer_words(a)}" + self.on_shift(self.checked_ghost(a.get("ghost")))
                + (f"; its model job on {inputs['shell']}" if inputs["shell"] else "")
                + (f"; carries on from {stale['branch']} at {stale['sha'][:12]}, kept from pull request #{int(stale.get('pr') or 0)} that was closed without merging" if stale else "")
                + (f"; carries on the approved change of pull request #{int(back.get('pr') or 0)}, which was sent back" if back else "")
                # Why it was next, in words, for whoever reads the ledger (agentlib/workorder.py `why`).
                + (f". {prompts.one_line(a['why_next'], 400)}" if a.get("why_next") else "")
                # What the order of worth would have started here, while it is on trial (agentlib/worth.py).
                + (f" {prompts.one_line(a['worth'], 200)}" if a.get("worth") else ""), forge=forge,
            )
        except GitHubError as error:
            if not forge:
                raise
            unmark()
            self.record("could not start work", where, f"{error.status} {error.message}", ok=False)
            return
        removed = f"; carries on from {stale['branch']}, kept from closed pull request #{int(stale.get('pr') or 0)}" if stale else ""
        try:
            close_old()
            if not forge:
                mark()
            work_run = self.start_run(a, "work", inputs, nonce, written, forge)
            # Said once its run exists: a start the lab's forge has not answered yet (`dispatchstatus.asked`) says nothing.
            if a.get("vector_ask") and not a["dispatch"].get("why"):
                self.ask_outcomes.append({"id": a["vector_ask"], "result": "done", "line": vectorasks.STARTED})
        except GitHubError as error:
            # Whatever failed after the start was written down (the restart's
            # calls, the label, the dispatch itself): no run exists, so the
            # start is taken back. The cancel names the nonce: should a run
            # with it turn up after all, it finds its start taken back.
            try:
                self.ledger_start(markers.run_marker("cancel", repo, a["issue"], a["epoch"], run=runtime.run_id(), **on), "work", nonce, None,
                                  f"{where}: the run was not started; that start does not count", cancel=True)
            finally:
                unmark()
            self.record("could not start work", where, f"{error.status} {error.message}", ok=False)
            return
        if work_run:
            # The run the start became, by its id (the hand-off ladder's trail links each run). Never fails the start.
            try:
                ledgerwrite.append(self.control, self.cfg, planner.RUNS_TITLE,
                                   markers.run_marker("dispatched", repo, a["issue"], a["epoch"], run=runtime.run_id(), work=work_run, **on)
                                   + f"\n{where}: that start is run {work_run}")
            except GitHubError as error:
                self.record("dispatched line failed", where, f"{error.status} {error.message}", ok=False)
        kind = "clean restart" if restart else ("fix run" if a["mode"] == "fix" else "work")
        self.record(f"started {kind}", where, f"{self.writer_words(a)}, runner {a['runner']}: {a['why']}{removed}" + (f"; {a['dispatch']['why']}" if a["dispatch"].get("why") else "") + (f". {prompts.one_line(a['why_next'], 400)}" if a.get("why_next") else ""))

    def review(self, a: dict):
        if self.there(a["repo"]):
            # The plan read it a moment ago, and the forge's lane may have landed it since, or be landing it: its own commit is
            # then the head, with no verdict, and a paid review of it would say nothing (2026-12-22).
            where = f"{a['repo']}#{a['pr']}"
            pull = self.read.pull(self.cfg.org, a["repo"], int(a["pr"])) or {}
            if pull.get("state") != "open" or (pull.get("head") or {}).get("sha") != a["sha"]:
                self.record("review skipped", where, "the pull request landed, closed or got another head since it was planned; the next tick looks again")
                return
            if mergequeue.forge_lands_now(pull, self.read.commit(self.cfg.org, a["repo"], a["sha"]) or {}, a["repo"], runtime.now()):
                self.record("review skipped", where, f"{a['sha'][:12]} is the merge lane's own commit, which it lands now")
                return
        inputs = {"repo": a["repo"], "pr": a["pr"], "sha": a["sha"], "runner": a["runner"], "account": a["account"], "task_hash": a.get("task_hash") or "",
                  "epoch": a.get("epoch") or "0",
                  # Which family wrote the change: its review is by another (docs/how-it-works.md, "Which model writes").
                  "author_family": a.get("author_family") if a.get("author_family") in markers.OTHER_WRITERS else "",
                  # The Plane item of a pull request from `agent/<REF>` (P4b 3c-4); empty for an issue's.
                  "subject": a["subject"] if markers.SUBJECT_RE.fullmatch(str(a.get("subject") or "")) else ""}
        # Written down before it is started, like a work run: a review that
        # dies without a verdict has still left this line for the planner to
        # count. A dispatch that failed is taken back.
        nonce = starts.new_nonce()
        forge = self.on_forge("review", a["repo"])
        if forge and a.get("ticket"):
            # The ticket it answers. A run's name on GitHub says none and review.yml takes none; on the forge the store writes the
            # verdict's line from these words, and without it that line was about "issue 0": the tick counted no review of a ghost's
            # change, so a no got no fix run and the ticket was held after three reviews (2026-12-26, on a trial forge).
            inputs["issue"] = int(a["ticket"])
        if forge and forgestarts.machine_of(a):
            inputs["machine"] = forgestarts.ARM64
        seats = a.get("ghosts") if isinstance(a.get("ghosts"), dict) else {}
        gate, second = self.checked_ghost(seats.get("gate")), self.checked_ghost(seats.get("second"))
        if gate and second and gate["id"] == second["id"]:
            second = None
        written = self.ledger_start(markers.review_start_marker(a["repo"], a["pr"], a["sha"], runtime.run_id(), gate=gate, second=second),
                                    "review", nonce, inputs, f"{a['repo']}#{a['pr']}: review of {a['sha'][:12]} started", forge=forge)
        try:
            self.start_run(a, "review", inputs, nonce, written, forge)
        except GitHubError:
            self.ledger_start(markers.review_start_marker(a["repo"], a["pr"], a["sha"], runtime.run_id(), cancel=True), "review", nonce, None,
                              f"{a['repo']}#{a['pr']}: the review was not started; that start does not count", cancel=True)
            raise
        self.record("started review", f"{a['repo']}#{a['pr']}", a["why"])

    def file_lead_ticket(self, a: dict):
        """A ticket the lead asked for, as the planner decided it
        (agentlib/policy.py, docs/lead.md). In this order:

          1. the issue, filed as the bot with the `filed` and `lead` labels
             and WITHOUT the start label (or taken up, if an earlier tick
             filed it and died);
          2. the line in the Lead ledger, which names that issue and holds
             what the change may touch;
          3. for `start` only: the start label.

        The start label is the one thing that starts an agent, and the
        planner accepts the bot's start label only on an issue the bot
        opened that has a `start` line in the ledger. The line needs the
        issue's number, so the issue comes first; the label comes last,
        after the line is written. Whatever step this dies at, there is
        never a labelled issue without its line:

          * before 1: nothing happened; the request is still pending at the
            broker (it is reported done only after this tick) and the next
            tick decides it again;
          * between 1 and 2: an issue without the start label, a proposal at
            most (the `filed` label puts it in the Proposed lane); the next
            tick finds it by its body, exactly as the system writes it for
            that request, only on an issue the bot opened after the lead
            decided, and carries on from there: nothing is filed twice;
          * between 2 and 3: the line and no label, so nothing starts; the
            next tick, within the hour, puts the label on, unless someone
            put it on or took it off since, or the issue is blocked;
          * after 3: the next tick answers the request as recorded.

        LEAD_AUTOSTART is read again here, just before anything is filed:
        anything but exactly `true`, and a `start` is filed as a proposal.

        `never`: the line only, with issue 0. Nothing is filed. A ticket
        GitHub refuses to file there for good (CANNOT_FILE) becomes such a
        line too, with rule `cannot-file`."""
        request, outcome, rule, repo = a["request"], a["outcome"], a["rule"], a["repo"]
        org, run = self.cfg.org, runtime.run_id()
        where = f"{repo}: lead request {request['request_id'][:8]}"
        if outcome == "start" and runtime.env("LEAD_AUTOSTART") != "true":
            if a.get("recorded"):
                self.record("skipped", where, "LEAD_AUTOSTART is off now: the start label is not put on")
                return
            outcome, rule = "propose", "autostart-off"

        # The ledger first: if it cannot be had, nothing is filed.
        if not a.get("recorded"):
            self.line_can_be_kept(leadtickets.TITLE, leadtickets.BODY)

        def ledger(number: int, note: str):
            self.line(leadtickets.TITLE, leadtickets.BODY, leadtickets.comment(repo, number, request, outcome, rule, a.get("max_changed_lines") or 1, run, note))

        if outcome == "never":
            ledger(0, f"{repo}: the lead asked for something policy.yml never does ({rule}); nothing was filed")
            self.lead_results.append({"request_id": request["request_id"], "outcome": "never", "rule": rule, "repo": repo, "issue": 0})
            self.record("lead request refused", where, a["why"])
            return
        if outcome not in ("start", "propose"):
            self.record("skipped", where, f"unknown outcome {outcome!r}", ok=False)
            return
        gh = self.need_write()
        ready = self.cfg.label("ready")
        number = int(a.get("issue") or 0)
        if not number:
            body, _hidden = leadtickets.ticket_body(request, outcome, rule, a.get("owner") or "", ready)
            try:
                number = int(gh.create_issue(org, repo, leadtickets.ticket_title(request), body, [self.cfg.label("filed"), self.cfg.label("lead")])["number"])
            except GitHubError as error:
                if error.status not in CANNOT_FILE:
                    raise
                # GitHub will not file it there (no such repository for this
                # token, issues switched off, a title or label it refuses):
                # asking again every tick changes nothing. Written down as
                # never, so the request is answered and not decided again.
                outcome, rule = "never", "cannot-file"
                ledger(0, f"{repo}: GitHub would not file the lead's ticket ({error.status}); nothing was filed")
                self.lead_results.append({"request_id": request["request_id"], "outcome": "never", "rule": rule, "repo": repo, "issue": 0})
                self.record("lead request not filed", where, f"{error.status} {prompts.one_line(error.message, 200)}", ok=False)
                return
        if not a.get("recorded"):
            ledger(number, f"{repo}#{number}: " + ("started for the owner" if outcome == "start" else "proposed; it waits for the owner's label") + f" ({rule})")
        if outcome == "start":
            gh.add_labels(org, repo, number, [ready])
        self.lead_results.append({"request_id": request["request_id"], "outcome": outcome, "rule": rule, "repo": repo, "issue": number})
        self.record("lead ticket started" if outcome == "start" else "lead ticket proposed", f"{repo}#{number}", a["why"])

    # ----------------------------------------------- jobs VECTOR drafted

    def _lead_line(self, repo: str, number: int, request: dict, outcome: str, rule: str, note: str, draft: dict | None = None):
        self.line(leadtickets.TITLE, leadtickets.BODY, leadtickets.comment(repo, number, request, outcome, rule, 1, runtime.run_id(), note, draft))
        self.lead_results.append({"request_id": request["request_id"], "outcome": outcome, "rule": rule, "repo": repo, "issue": number})

    def draft_schedule(self, a: dict):
        """A job VECTOR drafted for the owner (docs/lead.md, "Jobs: the
        schedule kind"), with this workflow's own token on the control
        repository, in this order:

          1. the Lead ledger (if it cannot be had, nothing is made);
          2. the new file, from the edit and the file on the default branch,
             held to scheduledraft.check (a digest, no auto_start, the
             snapshot or the web, at most 3 tickets): else a `never` line;
          3. no other open draft of the same file (else `never`,
             schedule-draft-waiting);
          4. the branch `schedule-draft/<id>-<request>` from the default
             branch, the file committed on it, the pull request;
          5. the line: `propose`, schedule.draft, the pull request's number,
             and a block with the file's SHA-256 and the branch.

        Whatever step this dies at, nothing merges without the line and the
        owner's yes: before 5 the request is still pending at the broker and
        the next tick takes up the branch and its pull request by name (the
        branch's file is replaced with the one this tick makes). `mode:
        record` (a refusal, a member's answer) writes the line only."""
        request, outcome, rule, repo = a["request"], a["outcome"], a["rule"], a["repo"]
        where = f"{repo}: the lead's job request {request['request_id'][:8]}"
        if a.get("mode") == "record":
            self._lead_line(repo, 0, request, outcome, rule, f"{repo}: a job the lead asked for; nothing was drafted or merged ({rule})")
            self.record("job request recorded", where, a["why"])
            return
        self.line_can_be_kept(leadtickets.TITLE, leadtickets.BODY)
        org, control, base = self.cfg.org, self.cfg.control_repo, self.ref
        path = request["paths"][0]
        # The same steps for a drafted job and for a change to the goals
        # (agentlib/goalsdraft.py): only the file and its rules differ.
        draft = goalsdraft if path == goalsdraft.PATH else scheduledraft
        word = "goals" if draft is goalsdraft else "job"

        def refuse(rule_: str, why: str):
            self._lead_line(repo, 0, request, "never", rule_, f"{repo}: the {word} change was not drafted ({rule_})")
            self.record(f"{word} not drafted", where, why)

        unmade = self.moved(control)
        if unmade:
            return refuse("home-no-route", unmade)

        try:
            edit = draft.parse_edit(request["body"])
            if draft.path_of(edit["id"]) != path:
                raise draft.DraftError(f"{'goals' if draft is goalsdraft else 'schedule'}-path", "the edit names another file than the request's path")
            current, was = self.control.file_text(org, control, path, base)
            text, job, notes, model = draft.make(edit, current, runtime.now().date())
        except draft.DraftError as error:
            refuse(error.rule, prompts.one_line(str(error), 300))
            return
        if draft is scheduledraft:
            try:
                before = schedules.parse(edit["id"], current) if current else None
            except schedules.ScheduleError:
                before = None
            if scheduledraft.raises_paid(before, job, self.cfg):
                # A paid model, or a paid job more often: a person's yes only.
                notes.append("This puts the job on a paid model, or runs a job on one more often: it merges only on the owner's yes, never by itself.")
        branch = draft.branch_name(edit["id"], request["request_id"])
        drafts = [p for p in self.control.open_pulls(org, control)
                  if str((p.get("head") or {}).get("ref") or "").startswith(draft.branch_prefix(edit["id"]))
                  and ((p.get("user") or {}).get("login")) == (self.cfg.bot_login if self.there(control) else ACTIONS_BOT)]
        if any(p["head"]["ref"] != branch for p in drafts):
            refuse(f"{'goals' if draft is goalsdraft else 'schedule'}-draft-waiting", f"another draft of this {word} change waits for the owner's answer")
            return
        mine = next((p for p in drafts if p["head"]["ref"] == branch), None)
        heading = goalsdraft.title(edit) if draft is goalsdraft else f"Schedule {edit['action']}: {edit['id']}"
        preview = draft.preview(edit, job, self.cfg.timezone, notes, model)
        if self.there(control):
            # Through the broker, and landed on the owner's yes only once it is reviewed (agentlib/owndrafts.py).
            asked = f"\n\nAsked for by the owner, to VECTOR ({request['source'].get('provenance') or 'the lead'}, request `{request['request_id'][:8]}`)."
            try:
                mine = self.control.draft_file(org, control, branch, path, text, was, heading, preview + asked, f"draft:{request['request_id']}")
            except GitHubError as error:
                self.record(f"{word} not drafted yet", where, f"{error.status} {error.message}; the next tick tries again", ok=False)
                return
            if mine["state"] != "open":
                return refuse("schedule-draft-missing", "the draft's pull request was closed before the owner answered")
            written = self.control.file_text(org, control, path, mine["head"])[0]
            if written != text and written != draft.make(edit, current, runtime.now().date() - timedelta(days=1))[0]:       # (its date, when an earlier tick made it)
                return refuse("schedule-draft-changed", "the file of the draft's pull request is not the one drafted")
            text = written
        elif self.control.branch_sha(org, control, branch) is None:
            head = self.control.branch_sha(org, control, base)
            if head is None:
                raise GitHubError(404, "GET", base, "the default branch could not be read")
            self.control.create_branch(org, control, branch, head)
        if not self.there(control):
            _old, blob = self.control.file_text(org, control, path, branch)
            if _old != text:
                self.control.put_file(org, control, path, branch, text, draft.COMMIT_MESSAGE.format(request=request["request_id"][:8]), blob)
            if mine is None:
                mine = self.control.create_pull(org, control, heading, preview, branch, base)
        number = int(mine["number"])
        self._lead_line(repo, number, request, "propose", rule, f"{repo}#{number}: a {word} change drafted for the owner's yes ({rule})",
                        {"path": path, "sha256": draft.sha256(text), "branch": branch, "action": edit["action"]})
        self.record(f"{word} drafted", f"{repo}#{number}", a["why"])

    def merge_schedule(self, a: dict):
        """The owner said yes to a drafted job: merge its pull request, and
        only if it is still exactly what was drafted: open, from the draft's
        branch of this repository, opened by this workflow's identity, one
        file changed (the job's), whose text at the head hashes to the
        draft line's SHA-256. Squashed, pinned to that head, with a fixed
        title. Then the line: `start`, schedule.merge. Anything else is a
        `never` line and nothing merges."""
        request, repo, number = a["request"], a["repo"], int(a["pr"])
        org, control, path = self.cfg.org, self.cfg.control_repo, request["paths"][0]
        where = f"{repo}#{number}"
        draft = goalsdraft if path == goalsdraft.PATH else scheduledraft
        word = "goals" if draft is goalsdraft else "job"

        def refuse(rule_: str, why: str):
            self._lead_line(repo, number, request, "never", rule_, f"{repo}#{number}: the {word} change was not merged ({rule_})")
            self.record(f"{word} not merged", where, why)

        unmade = self.moved(control)
        if unmade:
            return refuse("home-no-route", unmade)
        if self.there(control):
            return self._land_schedule(a, request, repo, number, word, refuse)
        pull = self.control.pull(org, control, number)
        head = pull.get("head") or {}
        if pull.get("state") != "open" or pull.get("merged"):
            return refuse("schedule-draft-missing", "the draft's pull request is not open")
        if (head.get("ref") != a["branch"] or ((head.get("repo") or {}).get("full_name") or "").lower() != f"{org}/{control}".lower()
                or ((pull.get("user") or {}).get("login")) != ACTIONS_BOT or ((pull.get("base") or {}).get("ref")) != self.ref):
            return refuse("schedule-draft-changed", "the pull request is not the draft this tick opened")
        held = controlpaths.held(controlpaths.labels_of(pull), set())
        if held:
            return refuse("held", held)
        files = [f.get("filename") for f in self.control.pull_files(org, control, number)]
        if files != [path]:
            return refuse("schedule-draft-changed", "the pull request changes more than the job's file")
        text, _blob = self.control.file_text(org, control, path, head.get("sha") or "")
        if text is None or draft.sha256(text) != a["sha256"]:
            return refuse("schedule-draft-changed", "the file is not the one drafted")
        try:
            draft.check(draft.id_of_path(path), text)
        except draft.DraftError as error:
            return refuse(error.rule, prompts.one_line(str(error), 300))
        job = draft.id_of_path(path)
        heading = goalsdraft.merge_title(a.get("action") or "", number) if draft is goalsdraft else f"Schedule {a.get('action') or 'change'}: {job} (#{number})"
        self.control.merge(org, control, number, head["sha"], "squash", heading,
                           f"Merged on the owner's yes in the Command Center (the lead's request {request['request_id'][:8]}, "
                           f"the draft {a.get('draft_request', '')[:8]}).")
        self._lead_line(repo, number, request, "start", a["rule"], f"{repo}#{number}: merged on the owner's yes ({a['rule']})")
        try:
            self.control.delete_branch(org, control, a["branch"])
        except GitHubError:
            pass
        self.record(f"{word} merged", where, a["why"])

    def _land_schedule(self, a: dict, request: dict, repo: str, number: int, word: str, refuse):
        """The owner's yes where the control repository lives on the forge (agentlib/owndrafts.py): the plan has the drafted
        pull request reviewed and the lane lands it, over some ticks. The request stays open until it has; then the line."""
        org, control = self.cfg.org, self.cfg.control_repo
        pull = self.control.pull(org, control, number)
        said = {k: a[k] for k in ("sha256", "branch")} | {"path": request["paths"][0]}
        if pull.get("merged_at") or pull.get("merged"):
            self._lead_line(repo, number, request, "start", a["rule"], f"{repo}#{number}: landed on the owner's yes ({a['rule']})")
            self._drop_draft(control, a["branch"])
            return self.record(f"{word} merged", f"{repo}#{number}", a["why"])
        if pull.get("state") != "open":
            return refuse("schedule-draft-missing", "the draft's pull request is not open")
        held = controlpaths.held(controlpaths.labels_of(pull), set())
        if held:
            return refuse("held", held)
        wrong = owndrafts.wrong(self.control, self.cfg, number, pull, said)
        if wrong or a.get("changes_asked"):
            why = wrong or f"the reviewer asked for changes: {a['changes_asked']}"
            self.close_pull(self.control, control, number, f"Not landed: {why}. Ask for the change again.", delete_branch=True)
            return refuse("schedule-draft-changed" if wrong else "schedule-draft-refused", why)
        self.record(f"{word} change waits", f"{repo}#{number}", "said yes to; it is reviewed, then the forge's merge lane lands it")

    def _drop_draft(self, control: str, branch: str):
        try:
            self.delete_branch(self.control, control, branch)
        except GitHubError:
            pass                        # gone, or left: a branch of the working copy with nothing on it that did not land

    def edit_schedule(self, a: dict):
        """An owner's change to a job from the Schedules screen, made by
        `_edit_schedule` below. A step GitHub refuses (the branch, the file,
        opening the pull request: a token that may not open one, a rule on
        the branch) never fails the tick: the change waits and is tried
        again each tick, and once it has waited EDIT_GIVE_UP since the
        owner's choice (or at once, when the choice says no time) it is
        refused with GitHub's reason, its pull request closed and its branch
        removed. One choice that cannot be made never stops the rest."""
        cid, job = a["choice_id"], (a.get("detail") or {}).get("job") or "?"
        try:
            self._edit_schedule(a)
        except NoAppToken:
            # The workflow's own token may not open pull requests (an
            # organisation's rule we keep); only the business's App does it.
            self._edit_waits_or_gives_up(a, cid, job, NO_APP_WORDS, "no_app")
        except GitHubError as error:
            self._edit_waits_or_gives_up(a, cid, job, prompts.one_line(f"{error.status} {error.message}", 100),
                                       "merge_failed" if self.there(self.cfg.control_repo) else "make_failed")

    def _edit_waits_or_gives_up(self, a: dict, cid: str, job: str, why: str, word: str):
        """A change that could not be made this tick waits, said in plain
        words, and EDIT_GIVE_UP after the owner's choice it is refused: its
        pull request closed and its branch removed (by the App, when there
        is one; a branch the App made only the App removes)."""
        asked = markers.parse_time(a.get("at") or "")
        if asked is not None and runtime.now() - asked <= EDIT_GIVE_UP:
            head = "it waits" if word == "no_app" else f"{'the forge' if self.there(self.cfg.control_repo) else 'GitHub'} refused a step"
            self.record("job change waits", job, f"{head}; it is tried again next tick, for {EDIT_GIVE_UP_WORDS} "
                                                 f"after the owner's choice: {why}")
            return
        org, control = self.cfg.org, self.cfg.control_repo
        branch = scheduledraft.screen_branch(job, cid)
        writer = self.control if self.there(control) else self.write
        if writer is not None:
            try:
                for pull in self.control.pulls_for_branch(org, control, branch, state="open"):
                    self.close_pull(writer, control, int(pull["number"]), f"Not made: {why}.", delete_branch=True)
                if not self.there(control) and self.control.branch_sha(org, control, branch) is not None:
                    self.write.delete_branch(org, control, branch)
            except GitHubError:
                pass
        self._refuse_choice(cid, job, word, why=why)

    def _refuse_choice(self, cid: str, job: str, word: str, **names):
        line = choices.LINES[word].format(**names)[:choices.MAX_LINE]
        self.choice_outcomes.append({"choice_id": cid, "state": "refused", "line": line})
        self.record("job change refused", job, line)

    def _edit_schedule(self, a: dict):
        """An owner's change to a job from the Schedules screen (docs/
        sessions.md, "The Schedules screen"), on the control repository: read
        with this workflow's own token, written (the branch, the file, the
        pull request, its merge) with the business's App token, in this order:

          1. the job's new file (or its removal), made from the owner's
             change and the file on the default branch, and held to the
             loader (agentlib/scheduledraft.py `screen_text`): else refused;
          2. if the default branch already holds it (a tick that died after
             merging), its pull request is looked up, nothing is changed;
          3. otherwise the branch `schedule-edit/<job>-<choice>`, the file
             on it, the pull request, merged on this choice (the owner's
             yes to exactly this change), squashed and pinned to its head;
          4. the Choices ledger line, with the pull request's address, and
             the outcome the card shows.

        A merge GitHub refuses leaves the pull request open and the choice
        pending: the next tick tries again, and after six hours it is
        refused with GitHub's reason and the pull request is closed. Where
        the control repository lives on the lab's forge, `_edit_on_forge`."""
        org, control, base = self.cfg.org, self.cfg.control_repo, self.ref
        kind, detail, cid = a["kind"], a["detail"], a["choice_id"]
        job = detail["job"]

        def refuse(word: str, **names):
            self._refuse_choice(cid, job, word, **names)

        unmade = self.moved(control)
        if unmade:
            return refuse("no_app", why=unmade)

        if kind == "add_job":
            current = scheduledraft.template_text(detail.get("template") or job)
            if current is None:
                return refuse("template_gone")
        else:
            current, _blob = self.control.file_text(org, control, scheduledraft.path_of(job), base)
        try:
            path, text = scheduledraft.screen_text(kind, detail, current)
        except scheduledraft.DraftError as error:
            if error.rule == "schedule-missing" and kind == "remove_job":
                path, text = scheduledraft.path_of(job), None
            elif error.rule == "schedule-missing":
                return refuse("job_gone")
            else:
                return refuse("edit_invalid", why=prompts.one_line(str(error), 120))
        branch = scheduledraft.screen_branch(job, cid)
        there, was = self.control.file_text(org, control, path, base)
        url = None
        if there == text:
            # Made already: by an earlier tick that died before its line.
            merged = [p for p in self.control.pulls_for_branch(org, control, branch, state="all") if p.get("merged_at") or p.get("merged")]
            url = (merged[0].get("html_url") if merged else None)
            if self.there(control):
                self._drop_draft(control, branch)
        else:
            if kind in ("duplicate_job", "add_job") and there is not None:
                return refuse("id_taken")
            if self.there(control) and not self._edit_on_forge(a, path, text, was, branch):
                return
        if there != text and not self.there(control):
            # Every write with the business's App (the workflow's own token
            # may not open a pull request); reads stay on the control token.
            gh = self.write
            if gh is None:
                raise NoAppToken()
            if self.control.branch_sha(org, control, branch) is None:
                head = self.control.branch_sha(org, control, base)
                if head is None:
                    raise GitHubError(404, "GET", base, "the default branch could not be read")
                gh.create_branch(org, control, branch, head)
            on_branch, blob = self.control.file_text(org, control, path, branch)
            message = f"Schedule change from the Schedules screen: {job} (an owner's choice {cid[4:12]})"
            if text is None and on_branch is not None:
                gh.delete_file(org, control, path, branch, message, blob)
            elif text is not None and on_branch != text:
                gh.put_file(org, control, path, branch, text, message, blob)
            open_ = [p for p in self.control.pulls_for_branch(org, control, branch, state="open") if ((p.get("user") or {}).get("login")) == self.cfg.bot_login]
            title, facts = self._edit_words(kind, detail, cid)
            body = f"An owner's change from the Schedules screen (choice `{cid}`), made by the tick and merged on that choice.\n\n{facts}"
            pull = open_[0] if open_ else gh.create_pull(org, control, title, body, branch, base)
            number = int(pull["number"])
            now_ = self.control.pull(org, control, number) or {}
            head = (now_.get("head") or {}).get("sha") or ((pull.get("head") or {}).get("sha"))
            held = controlpaths.held(controlpaths.labels_of(now_), set()) or self.moved(control)
            if held:
                self.record("job change waits", f"{control}#{number}", held)
                return
            try:
                gh.merge(org, control, number, head, "squash", f"{title} (#{number})",
                                   f"Merged on an owner's choice in the Schedules screen ({cid}).")
            except GitHubError as error:
                asked = markers.parse_time(a.get("at") or "")
                if asked is not None and runtime.now() - asked > EDIT_GIVE_UP:
                    gh.close_pull(org, control, number)
                    return refuse("merge_failed", why=prompts.one_line(str(error), 100))
                self.record("job change waits", f"{control}#{number}", f"GitHub did not merge it yet: {prompts.one_line(str(error), 200)}")
                return
            try:
                gh.delete_branch(org, control, branch)
            except GitHubError:
                pass
            url = f"https://github.com/{org}/{control}/pull/{number}"
        words = None
        when = (detail.get("to") or {}).get("when")
        if when is None and kind in ("duplicate_job", "add_job") and current:
            try:
                when = schedules.parse(job, current).when
            except schedules.ScheduleError:
                when = None
        if when and kind != "remove_job":
            words = whenwords.words(when, self.cfg.timezone)
        line = scheduledraft.screen_line(kind, detail, a.get("name") or job, words)
        self.line(choices.TITLE, choices.BODY, choices.comment(cid, kind, job, 0, runtime.run_id(), None, None, line, url))
        self.choice_outcomes.append({"choice_id": cid, "state": "done", "line": line, **({"url": url} if url else {})})
        self.record(f"job change: {kind}", job, line)

    @staticmethod
    def _edit_words(kind: str, detail: dict, cid: str) -> tuple:
        """The title and the text of the pull request that makes an owner's change from the Schedules screen."""
        job, more = detail["job"], kind in ("duplicate_job", "add_job")
        title = {"edit_job": f"Schedule change: {job}", "duplicate_job": f"Schedule duplicate: {job} as {detail.get('new_id')}",
                 "remove_job": f"Schedule removal: {job}", "add_job": f"Schedule added: {detail.get('new_id')} from the template {job}"}[kind]
        return title, (f"- Job: `{job}`\n- From: `{json.dumps(detail.get('from') or {}, sort_keys=True)}`\n- To: `{json.dumps(detail.get('to') or {}, sort_keys=True)}`"
                       + (f"\n- New job: `{detail.get('new_id')}`" if more else ""))

    def _edit_on_forge(self, a: dict, path: str, text: str | None, was: str | None, branch: str) -> bool:
        """The change where the control repository lives on the lab's forge (agentlib/owndrafts.py): its pull request through the
        broker; the plan has it reviewed and the lane lands it, over some ticks, while the choice waits. True: it landed.
        A GitHubError is the caller's: it waits, and is refused once EDIT_GIVE_UP is over."""
        org, control, cid, job = self.cfg.org, self.cfg.control_repo, a["choice_id"], a["detail"]["job"]
        title, facts = self._edit_words(a["kind"], a["detail"], cid)
        gh = self.control                   # the broker writes: no token of the App's
        try:
            found = gh.draft_file(org, control, branch, path, text, was, title,
                                  f"An owner asked for this on the Schedules screen (choice `{cid}`). The merge lane lands it once it is reviewed.\n\n{facts}", f"edit:{cid}")
        except GitHubError as error:
            if error.status != 409 or error.message != "changed":
                raise
            self.record("job change waits", job, "its file changed while this was made; the next tick makes it again")
            return False
        number = found["number"]
        if found["state"] == "merged":
            self._drop_draft(control, branch)
            return True
        if found["state"] == "closed":
            self._refuse_choice(cid, job, "merge_failed", why="its pull request was closed")
            return False
        pull = self.control.pull(org, control, number)
        held = controlpaths.held(controlpaths.labels_of(pull), set())
        if held:
            self.record("job change waits", f"{control}#{number}", held)
            return False
        asked = markers.parse_time(a.get("at") or "")
        why = ("the job was changed by somebody else meanwhile; make the change again" if owndrafts.wrong(self.control, self.cfg, number, pull, owndrafts.own(path, text, branch))
               else f"the reviewer asked for changes: {a['changes_asked']}" if a.get("changes_asked")
               else f"it was not reviewed and landed in {EDIT_GIVE_UP_WORDS}" if asked is not None and runtime.now() - asked > EDIT_GIVE_UP else "")
        if why:
            self.close_pull(gh, control, number, f"Not made: {why}.", delete_branch=True)
            self._refuse_choice(cid, job, "merge_failed", why=prompts.one_line(why, 150))
            return False
        self.record("job change waits", f"{control}#{number}", "it is reviewed, then the forge's merge lane lands it")
        return False

    def file_ticket(self, source, a: dict):
        """The issue for a tracker's ready item (docs/tickets.md: a Plane work
        item, a Linear issue), as the planner decided it, in the lead's
        order and for the lead's reasons (`file_lead_ticket`):

          1. the issue, filed as the bot with the `filed` label and the
             source's (`plane`, `linear`) and WITHOUT the start label (or
             taken up, if an earlier tick filed it and died: the planner
             found it by its whole body);
          2. the line in the source's ledger, which names that issue and
             the item;
          3. the start label.

        There is never a labelled issue without its line. Then the tracker
        hears that a ghost picked it up (scripts/tickets_tick.py sends it
        after the status feed). A ticket GitHub refuses to file there for
        good (CANNOT_FILE) is said on the item instead. With `recorded`, the
        line is there already (a tick died before the label): only step 3."""
        org, repo, item, run = self.cfg.org, a["repo"], a["item"], runtime.run_id()
        gh = self.need_write()
        ready, name = self.cfg.label("ready"), source.name
        updates = self.ticket_updates[source.kind]
        number = int(a.get("issue") or 0)
        if a.get("recorded"):
            gh.add_labels(org, repo, number, [ready])
            self.record(f"{name} ticket started", f"{repo}#{number}", a["why"])
            return
        # The ledger first: if it cannot be had, nothing is filed.
        self.line_can_be_kept(source.title, source.body)
        if not number and a.get("public"):
            # A promoted item for a public repository (docs/lead.md,
            # "Grooming the backlog"): its text checked once more here.
            hit = publicguard.find(self.cfg, a["title"], a["body"], private_repos=(self.cfg.control_repo,))
            if hit:
                self.record(f"{name} ticket not filed", f"{repo}: {name} {item['ref']}", f"not filed in public {repo} ({hit})", ok=False)
                return
        made = {}
        if not number:
            try:
                # Keyed by the item and the repository: for a repository on the lab forge the broker
                # looks for a ticket with this key before it writes, so a retry after a lost answer,
                # a re-run or the next tick finds the first (broker/forgewrites.py). GitHub takes none.
                made = gh.create_issue(org, repo, a["title"], a["body"], [self.cfg.label("filed"), self.cfg.label(source.kind)]
                                       + ([self.cfg.label("lab")] if a.get("lab") is True else []), key=filing_key(source.kind, item["id"], repo, a.get("round") or 0))
                number = int(made["number"])
            except GitHubError as error:
                if error.status not in CANNOT_FILE:
                    raise
                updates.append(trackers.update(item["id"], item["project_id"], f"refused/cannot-file/{repo}",
                                               f"No ghost takes this: GitHub would not file an issue in `{repo}` ({error.status}). "
                                               "Check that the repository exists and has issues switched on."))
                self.record(f"{name} ticket not filed", f"{repo}: {name} {item['ref']}", f"{error.status} {prompts.one_line(error.message, 200)}", ok=False)
                return
        self.line(source.title, source.body, source.comment(repo, number, item["id"], item["project_id"], item["ref"], run, a.get("by_id") or "", a.get("ghost"),
                                                            vouched=a.get("vouched") is True, call=a.get("call") if thread.parse(a.get("call")) else "",
                                                            fills=a.get("fills") is True, follows=tuple(a["follows"]) if a.get("follows") else None, own=a.get("own") is True))
        gh.add_labels(org, repo, number, [ready])
        where, link = ticket_link(gh, org, repo, number, made)
        handed = (f"Assigned to {a.get('callsign') or 'the ghosts'} by {a.get('by') or 'a member'}." if a.get("how") == "assignment"
                  else (f"A scheduled job found it and the system filed it for the ghost backlog, decision-ready, with this issue as its copy on {where}"
                        ": closing either closes the other, and the pull request moves both. Not wanted? Close it here or in the tracker "
                        "with a reason.") if a.get("how") == "finding"
                  else ((f"Proposed by {a['origin']} and accepted by VECTOR; " if a.get("origin") else "")
                        + "Promoted from the backlog by the lead: it was decision-ready under policy."
                        + (f" It was asked for in the founders' call of {thread.parse(a['call'])[0]} (line {thread.parse(a['call'])[1]}). Not what was "
                           "meant? Say so here, or stop it from its card on any screen: the ghost stops and nothing merges."
                           if thread.parse(a.get("call")) else "")) if a.get("how") == "lead"
                  else f"Made ready by {a.get('by') or 'a member'}.")
        updates.append(trackers.update(
            item["id"], item["project_id"], f"picked/{repo}/{number}",
            f"{a.get('callsign') or ghosts_mod.unnamed('coder', 'tracker pick-up')} picked this up: it works on it as {org}/{repo}#{number} on {where}. This item hears about a pull "
            f"request, a merge, or anything only a person can decide. {handed}",
            [{"title": f"{'GitHub' if where == 'GitHub' else 'Lab forge'}: {repo}#{number}", "url": link}] if link else [], a.get("state") or "", a.get("assignee") or "",
            a.get("writer") or ""))
        self.record(f"{name} ticket started", f"{repo}#{number}", a["why"])

    def send_ghost_message(self, a: dict):
        """A message between ghosts the planner decided (agentlib/
        ghostmessages.py): its line in this month's Messages ledger, and
        nothing else. What it sends (the note, the tracker comment) the
        planner already put in the plan, keyed: the step after the status
        feed sends it, and every tick again for a while, each key once."""
        block = a["block"]
        named = lambda ghost: (self.ghosts.callsign(ghost) if self.ghosts is not None and ghost else "") or ghost  # noqa: E731
        note = (f"{named(block['from']) or ghosts_mod.unnamed(None, 'ghost message')} to {named(block['to']) or a['block'].get('about')} about {block['about']}: "
                f"{a['outcome']} ({a['rule']})")
        self.line(ghostmessages.TITLE, ghostmessages.BODY, ghostmessages.comment(a["key"], a["outcome"], a["rule"], runtime.run_id(), block, note))
        self.record("message between ghosts", a["key"], f"{a['outcome']} ({a['rule']})")

    def security_accept(self, a: dict):
        """A security rotate card the owner cancelled, as the planner decided
        it (agentlib/secaccept.py): one line in this month's `Security
        accepted` ledger with the card's fingerprints (`legacy`: an old
        one-finding card the tick closed as declined). The security scan's
        prepare job reads that ledger: they are never filed or counted again."""
        note = (f"The owner declined the old one-finding card {a['ref']} on 2026-12-07 (closed by the tick): "
                if a.get("legacy") else f"The owner cancelled {a['ref']}: ") + \
            f"its {len(a['fingerprints'])} finding(s) are accepted as they are, never filed or counted again."
        self.line(secaccept.TITLE, secaccept.BODY, secaccept.comment(a["key"], a["ref"], runtime.run_id(), a["fingerprints"], note))
        self.record("security finding accepted", a["ref"], a["why"])

    def file_plane_ticket(self, a: dict):
        self.file_ticket(trackers.PLANE, a)

    def file_linear_ticket(self, a: dict):
        self.file_ticket(trackers.LINEAR, a)

    def file_tracker_item(self, a: dict):
        """An item for the company's tracker, as the planner decided it
        (agentlib/trackeritems.py): its line in the `Tracker <yyyy-mm>`
        ledger, with the whole item, and then the item handed to the step
        after Act, which sends it to the broker. The line comes first: a tick
        that dies after it is followed by one that sends the item again from
        the line (the plan's `tracker_resend`), and the broker creates it
        once, by its key."""
        made, kind, source = a["item"], a["kind"], a["source"]
        note = f"{source}: \"{made['title'][:120]}\" for the tracker ({kind} {made['project']})"
        self.line(trackeritems.TITLE, trackeritems.BODY, trackeritems.comment(kind, source, runtime.run_id(), made, note))
        self.tracker_creates.append({"kind": kind, "item": made})
        if a.get("lead_request"):
            # Answered `filed` with the item's reference once the step after
            # this one has it (scripts/lead_tick.py reads its results).
            self.lead_results.append({"request_id": a["lead_request"], "outcome": "filed", "rule": a.get("rule") or "tracker_items", "repo": "", "issue": 0,
                                      "tracker_key": made["key"]})
        self.record("tracker item written down", f"{kind} {made['project']}: {made['key']}", a["why"])

    def propose_admin(self, a: dict):
        """A proposal to the business's admin system, as the planner decided
        it (agentlib/adminrequests.py): its line in the `Admin proposals
        <yyyy-mm>` ledger, then handed to the tracker step after Act, which
        sends it to the broker once."""
        note = f"proposed by the scheduled job's run {int(a['run'])}: {a['proposal'].get('why') or 'a proposal'}"
        ledgerwrite.append(self.control, self.cfg, adminrequests.TITLE, adminrequests.comment(a["key"], runtime.run_id(), a["proposal"], note), adminrequests.BODY)
        self.tracker_creates.append({"kind": "admin", "item": {"key": a["key"], "arguments": a["proposal"]["arguments"]}})
        self.record("admin proposal written down", a["key"], a["why"])

    def make_act(self, a: dict):
        """An act for the business's own product, as the planner decided it
        (agentlib/actrequests.py): its line in the `Acts <yyyy-mm>` ledger,
        then handed to the tracker step after Act, which sends it to the
        broker once by its key (the broker keeps each key once too, across
        restarts, in its spend ledger)."""
        note = f"asked for by the scheduled job's run {int(a['run'])} (digest #{a.get('number')}): {a['entry'].get('why') or 'an act'}"
        self.keyed_line(actrequests.TITLE, actrequests.comment(a["key"], runtime.run_id(), a["entry"], note), actrequests.BODY)
        self.tracker_creates.append({"kind": actrequests.RESULT_KIND, "number": a.get("number"),
                                     "item": {"key": a["key"], "act": a["entry"]["act"], "arguments": a["entry"]["arguments"]}})
        self.record("act written down", a["key"], a["why"])

    def desk_tickets_line(self, a: dict):
        """VECTOR's desk's tickets from a call still on (agentlib/planner.py
        `handle_desk_tickets`): one ghost tickets request line, source
        `call`, for the call's page here. The next tick decides each by
        policy.yml, as a ghost's."""
        self.reviews_line(ghosttickets.request_comment(self.cfg.control_repo, int(a["issue"]), 0, runtime.run_id(), "call", a["items"]))
        self.record("desk tickets written down", f"{self.cfg.control_repo}#{int(a['issue'])}", a["why"])

    def event_tickets_line(self, a: dict):
        """The event bus's tickets for alerts (agentlib/planner.py
        `handle_event_tickets`; broker/eventtickets.py): one ghost tickets
        request line, source `event`, in this repository. The next tick
        decides each by policy.yml, as a ghost's."""
        self.reviews_line(ghosttickets.request_comment(self.cfg.control_repo, 0, 0, runtime.run_id(), "event", a["items"]))
        self.record("alert tickets written down", f"{len(a['items'])} ticket(s)", a["why"])

    def close_mirror(self, a: dict):
        """A GitHub copy whose tracker item was finished or cancelled
        (agentlib/planner.py `close_mirrors`, agentlib/trackerclose.py): one
        comment naming the item (once: its marker), the start label off, the
        bot's own open pull request for it closed when the item was
        cancelled, and the issue closed as completed or not planned. A
        finished one's pull request is the next tick's (`close_finished`)."""
        gh = self.need_write()
        org, repo, number = self.cfg.org, a["repo"], int(a["issue"])
        marker = trackerclose.MARKER.format(item=a["item"])
        said = any(marker in str(c.get("body") or "") and (c.get("user") or {}).get("login") == self.cfg.bot_login
                   for c in gh.comments(org, repo, number))
        if not said:
            gh.comment(org, repo, number, a["comment"])
        if self.cfg.label("ready") in (a.get("labels") or []):
            gh.remove_label(org, repo, number, self.cfg.label("ready"))
        if a["reason"] == "not_planned":
            for pull in gh.pulls_for_branch(org, repo, markers.branch_for(number), state="open"):
                if (pull.get("user") or {}).get("login") == self.cfg.bot_login:
                    self.close_pull(gh, repo, int(pull["number"]), a["comment"])
        gh.close_issue(org, repo, number, reason="completed" if a["reason"] == "completed" else "not_planned")
        self.record("closed a copy whose item closed", f"{repo}#{number}", a["why"])

    def close_finished(self, a: dict):
        """The bot's own pull request of a ticket that closed with its item in the tracker (agentlib/planner.py
        `close_finished`), read again first: a new commit, a merge queue's entry, a ticket opened again or a person's
        word on it, and it stays. One comment with the reason; its branch stays."""
        gh, org, repo, number, issue = self.need_write(), self.cfg.org, a["repo"], int(a["number"]), int(a["issue"])
        why, ticket = self.not_to_close(gh, repo, issue, number, a["sha"], holds=False)
        if not why:
            why = ("its ticket is open again" if ticket.get("state") != "closed" else "a person wrote on it" if trackerclose.person_wrote(
                [*gh.comments(org, repo, number), *trackerclose.reviews(gh, org, repo, number)], self.cfg.bot_login) else "")
        if why:
            self.record("not closed", f"{repo}#{number}", f"{why}; the next tick looks again")
            return
        if not self.there(repo):
            gh.comment(org, repo, number, a["comment"])
        self.close_pull(gh, repo, number, a["comment"])
        self.record("closed the pull request of a finished ticket", f"{repo}#{number}", a["why"])

    def event_ticket_close(self, a: dict):
        """An alert's ticket whose incident closed (agentlib/planner.py
        `handle_event_tickets`): a comment, and the issue closed when nothing
        was started for it. A started one is noted only: its ghost carries
        on, and its review decides."""
        gh = self.need_write()
        if a.get("close"):
            said = ("The alert this ticket was filed for cleared by itself before a run began: closed, so none starts. "
                    if a.get("queued") else "The alert this ticket was filed for has closed, and nothing was started for it: closed. ")
            gh.comment(self.cfg.org, a["repo"], int(a["issue"]), said + "If it comes back, the event bus files it again.")
            gh.close_issue(self.cfg.org, a["repo"], int(a["issue"]), reason="not_planned")
            self.record("alert ticket closed", f"{a['repo']}#{a['issue']}", a["why"])
            return
        gh.comment(self.cfg.org, a["repo"], int(a["issue"]), "The alert this ticket was filed for has closed. The work goes on: if the change is "
                                                             "no longer needed, say so in the pull request and close it.")
        self.record("alert ticket noted", f"{a['repo']}#{a['issue']}", a["why"])

    def file_ghost_ticket(self, a: dict):
        """A ticket a ghost proposed, as the planner decided it
        (agentlib/ghosttickets.py; docs/tickets.md, "Tickets from the
        ghosts"). In this order, so that whatever step this dies at, nothing
        is filed twice and nothing is filed without a line:

          * for the tracker: its Tracker ledger line (the step after Act
            creates it, by its key, exactly once), then its Ghost tickets
            line. A tick that dies in between leaves the key in the Tracker
            ledger, and a key there is never decided again;
          * as a GitHub issue: the issue, as the bot, with `agent-filed`
            (and `from:<origin>`) and never the start label (or taken up, if
            an earlier tick filed it and died: the planner found its key's
            line in it), then its Ghost tickets line with the issue's number;
          * never: the line only, with issue 0.

          * start: as a GitHub issue, then its `start` line, then the start
            label, last: the planner accepts the bot's label only on an issue
            the bot opened that has a `start` line. LEAD_AUTOSTART is read
            again here: anything but exactly `true`, and it is filed as a
            proposal. `recorded`: the line is there and a tick died before
            the label; only the label.

        A ticket GitHub refuses to file there for good (CANNOT_FILE) becomes
        a `never` line, rule `cannot-file`."""
        if a.get("recorded"):
            if runtime.env("LEAD_AUTOSTART") != "true":
                self.record("skipped", a["key"], "LEAD_AUTOSTART is off now: the start label is not put on")
                return
            self.need_write().add_labels(self.cfg.org, a["repo"], int(a["issue"]), [self.cfg.label("ready")])
            self.record("ghost's ticket started", f"{a['repo']}#{a['issue']}", a["why"])
            return
        item, made, outcome, rule, repo = a["item"], a["key"], a["outcome"], a["rule"], a["repo"]
        if outcome == "start" and runtime.env("LEAD_AUTOSTART") != "true":
            outcome, rule = "propose", "autostart-off"
        origin, who, depth = a["origin"], a["who"], int(a["depth"])
        self.line_can_be_kept(ghosttickets.TITLE, ghosttickets.BODY)

        def ledger(number: int, outcome_: str, rule_: str, where: str, note: str):
            block = {"kind": item["kind"], "max_changed_lines": max(1, int(a.get("max_changed_lines") or 1)), "paths": list(item["paths"]),
                     "size": int(item["size"]), "title": ghosttickets.ticket_title(item), "source": who.get("source") or "author",
                     "ghost": who.get("ghost") or "", "role": who.get("role") or "", "session": who.get("session") or "", "where": where}
            if a.get("lane") in triage.LANES and outcome_ in ("propose", "never"):
                # Who decides it (agentlib/triage.py), for the retro's count.
                block["lane"] = a["lane"]
            if a.get("read") in ghosttickets.READ:
                block["read"] = a["read"]
            self.line(ghosttickets.TITLE, ghosttickets.BODY, ghosttickets.comment(made, repo, number, outcome_, rule_, (origin["repo"], origin["issue"]), depth, runtime.run_id(), block, note))

        source = f"{origin['repo']}#{origin['issue']}"
        if outcome == "never":
            ledger(0, "never", rule, "", f"{made} from {source}: not filed ({rule})")
            self.record("ghost's ticket not filed", made, a["why"])
            return
        if outcome not in ("start", "propose"):
            self.record("skipped", made, f"unknown outcome {outcome!r}", ok=False)
            return
        if outcome == "propose" and a["where"] in ("plane", "linear"):
            tracked = a["tracked"]
            self.file_tracker_item({"item": tracked, "kind": a["where"], "source": "ghost", "why": a["why"]})
            ledger(0, outcome, rule, a["where"], f"{made} from {source}: for the tracker ({a['where']} {tracked['project']}), filed by "
                                                f"{who.get('callsign') or ghosts_mod.unnamed(who.get('role'), 'ghost ticket')}")
            self.record("ghost's ticket for the tracker", made, a["why"])
            return
        gh = self.need_write()
        org, number = self.cfg.org, int(a.get("issue") or 0)
        if not number:
            run_url = f"https://github.com/{org}/{self.cfg.control_repo}/actions/runs/{int(origin['run'])}" if origin.get("run") else ""
            if a.get("public"):
                # A public repository: only a start, its text with nothing
                # private (agentlib/publicguard.py), checked once more here,
                # and no `from:` label (it may name a private repository).
                body, _hidden = ghosttickets.public_ticket_body(item, made, who, outcome, rule)
                hit = publicguard.find(self.cfg, ghosttickets.ticket_title(item), body, private_repos=(self.cfg.control_repo,))
                # A split's part is filed whether it starts or waits: its text is held to the
                # private terms like a start's, and it carries no start label until it is decided.
                split_part = who.get("source") == "split"
                # The planner decides no such start; held to it here too.
                hit = hit or ghosttickets.READ.get(a.get("read"), "")
                if (outcome != "start" and not split_part) or hit:
                    why = hit or "only a start is filed in a public repository"
                    ledger(0, "never", "public.private-term" if hit else "repo-public", "", f"{made} from {source}: not filed in public {repo} ({why})")
                    self.record("ghost's ticket not filed", made, why)
                    return
                labels = [self.cfg.label("filed")]
            else:
                lane = a.get("lane") if outcome == "propose" and a.get("lane") in triage.LANES else ""
                section = triage.lane_section(lane, a.get("lane_why") or "") if lane else None
                body, _hidden = ghosttickets.ticket_body(item, made, who, {**origin, "run_url": run_url}, depth, outcome, rule, self.cfg.label("ready"),
                                                         first=section)
                labels = [self.cfg.label("filed")] + [label for label in [ghosttickets.from_label(origin["repo"], origin["issue"])] if label]
                if lane:
                    # Whose it is (docs/lead.md, "Triage"): the session store
                    # keeps what isn't the owner's out of his "Needs you".
                    labels.append(triage.label(lane))
            # The ticket's labels the repository has, and its milestone
            # (agentlib/githubcatalog.py): nothing is made, a label or a
            # milestone it does not have is left out.
            milestone = None
            if item.get("labels") or item.get("module") or item.get("cycle"):
                try:
                    repo_labels, milestones = gh.repo_labels(org, repo), gh.open_milestones(org, repo)
                    kept, _left = githubcatalog.labels_for(item.get("labels"), repo_labels, self.cfg.labels.values())
                    labels += [label for label in kept if label not in labels][:6]
                    milestone = githubcatalog.milestone_for(item, milestones, runtime.now().strftime("%Y-%m-%d"))
                except GitHubError:
                    pass
            try:
                number = int(gh.create_issue(org, repo, ghosttickets.ticket_title(item), body, labels, milestone=milestone)["number"])
            except GitHubError as error:
                if error.status not in CANNOT_FILE:
                    raise
                ledger(0, "never", "cannot-file", "", f"{made} from {source}: GitHub would not file it in {repo} ({error.status})")
                self.record("ghost's ticket not filed", made, f"{error.status} {prompts.one_line(error.message, 200)}", ok=False)
                return
        by = who.get("callsign") or ghosts_mod.unnamed(who.get("role"), "ghost ticket")
        ledger(number, outcome, rule, "github", f"{repo}#{number} from {source}: " + (f"filed by {by}; starts by itself ({rule})" if outcome == "start"
                                                                                    else f"proposed by {by}; it waits for a person's label"))
        if outcome == "start":
            gh.add_labels(org, repo, number, [self.cfg.label("ready")])
        elif ghosttickets.workflow_change(item) and repo == origin["repo"] and not a.get("issue"):
            # A CI workflow change the work needs: the work it
            # came from links to it, on its pull request, or on the issue
            # when nothing was published. Display only: a failure is said
            # in the summary and changes nothing.
            on = int(origin.get("pr") or 0) or int(origin["issue"])
            try:
                gh.comment(org, repo, on, f"The CI workflow change this work needs was filed for a person: #{number}. "
                                          "Agents may not edit workflows, so a person makes it.")
            except GitHubError as error:
                self.record("could not link the workflow ticket", f"{repo}#{on}", f"{error.status}; the ticket is filed all the same")
        self.record("ghost's ticket started" if outcome == "start" else "ghost's ticket proposed", f"{repo}#{number}", a["why"])

    def outside_send(self, a: dict):
        """A ticket the planner sent to an outside lane (agentlib/outsidelane.py):
        the lane's label, then one comment saying why and how to take it back."""
        gh = self.need_write()
        gh.add_labels(self.cfg.org, a["repo"], int(a["issue"]), [a["label"]])
        gh.comment(self.cfg.org, a["repo"], int(a["issue"]), a["comment"])
        self.record("sent to an outside lane", f"{a['repo']}#{a['issue']}", a["why"])

    def outside_back(self, a: dict):
        """A ticket the system had sent to an outside lane comes back (planner
        `take_back_outside`): one comment, then the labels it put on, off."""
        gh = self.need_write()
        gh.comment(self.cfg.org, a["repo"], int(a["issue"]), a["comment"])
        for label in a["labels"]:
            gh.remove_label(self.cfg.org, a["repo"], int(a["issue"]), label)
        self.record("back from an outside lane", f"{a['repo']}#{a['issue']}", a["why"])

    def note(self, a: dict):
        gh = self.need_write()
        gh.comment(self.cfg.org, a["repo"], a["number"], a["comment"])
        self.record("left a note", f"{a['repo']}#{a['number']}", a["why"])

    @staticmethod
    def job_of(a: dict) -> str:
        """The job a `schedule` action starts, for where it goes. A model trial's is '': those have no version for the forge."""
        return "" if a.get("trial") else a.get("id") or ""

    def schedule(self, a: dict):
        forge = self.on_forge("schedule", job=self.job_of(a))
        inputs = {"schedule": a["id"], "runner": a["runner"], "account": a["account"], "timeout_minutes": a["timeout_minutes"],
                  # A doctor's session in the store, for its run's session
                  # grant (docs/shift-doctor.md); the ticket job reads it from
                  # the inputs. Empty for every other schedule.
                  "session_anchor": a.get("session_anchor") or "",
                  # A model trial (docs/schedules.md, "A model trial"): by hand,
                  # or the planner's model comparison ("The model comparison"),
                  # one at a time; the digest the run checks holds its models.
                  # Empty for every other start.
                  "trial": a.get("trial") or "",
                  # A `model: frontier` job the order put on the gateway's model
                  # (docs/schedules.md, "Claude, in order"), and why; else empty.
                  "fallback": a.get("fallback") or "",
                  # The events this run starts on (docs/schedules.md, "Starting on an event"); else empty.
                  "events": "",
                  # A late run's slot (docs/schedules.md, "A late run"); its name then ends in "(late)". Else empty.
                  "late": a.get("late") or ""}
        if a.get("calls"):
            # A wrap-up started for calls Meet wrote up, or a backfill going on
            # (docs/meetings.md, "Every call, once"): its start date, as an
            # event of kind `call`. Its ledger is the wrap-up's own digests.
            inputs["events"] = a["calls"]
        if a.get("event_entry"):
            # Started on events (docs/schedules.md, "Starting on an event"):
            # their references for the run, and their keys written down first,
            # so each event starts one run whatever step this dies at.
            inputs["events"] = a.get("events") or "[]"
            event_nonce = self.schedule_event_line({"id": a["id"], "entry": a["event_entry"], "why": "the events this run starts on"})
        # Written down before it is started, like a work run and a review:
        # the line is what the started run shows for itself.
        nonce = starts.new_nonce()
        written = None
        try:
            written = self.ledger_start(starts.schedule_start_marker(a["id"], a["account"], runtime.run_id()), "schedule", nonce, inputs,
                                        f"schedule {a['id']}: started, account {a['account']}" + (forgejobs.TRIAL if a.get("trial") else ""), forge=forge)
            self.start_run(a, "schedule", inputs, nonce, written, forge)
        except GitHubError:
            if written is None and not forge:
                raise
            # On the forge its line too when the write looked failed: it may be there, and there a line alone can start the run.
            # Its events only after it: while the line may stand, they are its run's.
            self.ledger_start(starts.schedule_start_marker(a["id"], a["account"], runtime.run_id(), cancel=True), "schedule", nonce, None,
                              f"schedule {a['id']}: the run was not started", cancel=True)
            if a.get("event_entry"):
                # Its events were not started on: they wait for the next tick.
                ledgerwrite.append(self.control, self.cfg, schedevents.TITLE, schedevents.cancel(a["id"], runtime.run_id(), event_nonce), schedevents.BODY)
            raise
        said = ""
        if not forge and self.place.named("schedule"):
            said = f"; at GitHub, for this tick runs there (`forge_runs` names {self.cfg.control_repo})"
            print(f"schedule {a['id']} starts{said[1:]}", flush=True)
        self.record("started schedule", a["id"], f"{a['why']}{said}")

    def schedule_event_line(self, a: dict) -> str:
        """A line of the Schedule events ledger (agentlib/schedevents.py): the
        keys of what started a job, or the first sight of its triggers. Its
        nonce, which a cancel line names."""
        entry = dict(a["entry"], nonce=secrets.token_hex(8))
        ledgerwrite.append(self.control, self.cfg, schedevents.TITLE, schedevents.line(a["id"], runtime.run_id(), entry), schedevents.BODY)
        self.record("schedule events written down", a["id"], a["why"])
        return entry["nonce"]

    # ----------------------------------------------------------------- run

    def out_of_allowance(self) -> RateLimited | None:
        """The refusal of a token whose allowance ran out this tick (the App's
        write token or the workflow's own), or None."""
        for client in (self.write, self.control):
            refused = getattr(client, "exhausted", None)
            if refused is not None:
                return refused
        return None

    def allowance_kept(self, plan: dict, action: dict) -> str:
        """Why a new run must wait for the App's allowance, or ''. One rule,
        whatever the time to the reset (docs/how-it-works.md, "GitHub's rate
        limit"): of what is left, what the runs already going and one more
        planning round will really spend before the reset is kept, with a
        margin (infrahold.kept_calls), and each start of this tick takes what
        it spends before the reset (`start_calls`). What a run costs is
        HALF_CALLS twice, or more when this hour says so (`half_calls`: a
        night when every run costs ten times its usual is seen too). In the
        last minutes nothing is held. The run's own check
        (`infrahold.start_floor`) never asks for more than this did, so a
        start made here is not taken back there. 2026-12-17 08:38Z: about
        1,900 were left with 11 runs going, the tick started nine more, and
        the hour was gone four minutes later: seven of those, six that were
        already going and two reviews failed. 2026-12-23 11:38Z: 2,216 were
        left 16 minutes before the reset, 100 were kept for each of 20 runs,
        and 21 of 22 starts were put off."""
        if self.write is None or (action.get("repo") and self.there(action["repo"])):
            return ""                      # (a run about a repository on the lab's forge asks GitHub nothing)
        if getattr(self, "_probed", None) is None:
            # One read counted where the runs' own reads are (agentlib/github.py
            # `_note_rate`): the labels and pull requests of this tick are not.
            self._probed, self._new_runs = True, 0
            try:
                self.write.repo(self.cfg.org, action.get("repo") or self.cfg.control_repo)
            except GitHubError:
                pass                       # (out of it: `out_of_allowance` says so at the next action)
            self.runs_now(plan)
        core = (getattr(self.write, "rate", None) or {}).get("core") or {}
        left, reset = core.get("remaining"), core.get("reset")
        if not isinstance(left, int) or not isinstance(reset, int):
            return ""
        now, limit = runtime.now().timestamp(), core.get("limit") or 0
        to_come = reset - now
        if to_come <= infrahold.NEAR_RESET:
            self._new_runs += 1
            return ""
        ages, moved, rounds, planned = self.going(plan, now, reset - 3600)
        half = infrahold.half_calls(max(0, limit - left), rounds, moved)
        # The merges come after the starts and finish work that is done: what they ask GitHub is not a start's to take.
        kept = {**infrahold.kept_calls(to_come, ages, half, planned), "merges": infrahold.MERGE_CALLS * self.merges_left}
        landing = f"{kept['merges']} for {self.merges_left} merges, " if self.merges_left else ""
        # The run's own check (`start_floor`) comes minutes later and must not ask for more than this did.
        if left - max(sum(kept.values()), infrahold.start_floor(to_come)) >= infrahold.start_calls(to_come, half) * (self._new_runs + 1):
            self._new_runs += 1
            return ""
        back = datetime.fromtimestamp(reset, tz=timezone.utc)
        return (f"GitHub's allowance is nearly gone ({left} of {limit} left), and it is kept for the runs already going; "
                f"it returns at {back:%H:%M} UTC, and the next tick plans this again (kept until then: {kept['round']} for the next round, "
                f"{kept['runs']} for the {len(ages)} runs going, {kept['margin']} spare, {landing}and {self._new_runs} started now; "
                f"this hour {limit - left} spent, {round(rounds)} of them by its rounds, {round(moved)} times a run prepared or ended, so {round(half)} each)")

    def runs_now(self, plan: dict) -> None:
        """The work runs as they are now, in the plan's `active_runs` (`began`, `moved`), for `going`: the newest 100 of
        work.yml, one read on this workflow's own token. The plan's list is ten minutes old and one page of every workflow's
        runs. 2026-12-23 20:28Z: that page reached back 38 minutes, so the plan knew 30 runs going, where 20 still were, and
        none of the hour's 36 ends; each half was reckoned at 54 calls and 11 of 13 starts were put off. A run older
        than a full page is known from the plan alone. Not readable: the plan's own stay."""
        try:
            found = self.control.workflow_runs(self.cfg.org, self.cfg.control_repo, starts.WORKFLOWS["work"])
        except (GitHubError, ValueError):
            return
        began, moved = [], []
        for run in found:
            repo, at = (markers.parse_run_name(run.get("display_title") or run.get("name") or "") or {}).get("repo") or "", str(run.get("created_at") or "")
            if not at:
                continue
            moved.append({"repo": repo, "at": at})
            if run.get("status") != "completed":
                began.append({"repo": repo, "at": at})
            elif run.get("updated_at"):
                moved.append({"repo": repo, "at": str(run["updated_at"]), "ended": True})
        if not moved:
            return
        active = plan.get("active_runs") or {}
        if len(found) >= 100:
            oldest = min(entry["at"] for entry in moved if not entry.get("ended"))
            began += [entry for entry in active.get("began") or [] if isinstance(entry, dict) and str(entry.get("at") or "") < oldest]
        plan["active_runs"] = {**active, "began": began, "moved": moved, "read_at": markers.iso(runtime.now())}

    def going(self, plan: dict, now: float, since: float) -> tuple:
        """(the ages of the work runs going at GitHub, how many times a run prepared or ended there since `since`, what the
        hour's planning rounds took with this one (`infrahold.rounds_spent`), how long ago this one's Plan began), in
        seconds, from the plan's `active_runs` and `cost`. The runs were read just now (`runs_now`: `read_at`) or, where that
        failed, when the plan began, about ten minutes ago: a run that began up to PREPARES before the hour prepared in it, and of those going then as many have ended since as
        their ages say. A plan that does not say when they began: each has gone for 20 minutes, the age at which most is
        still to come."""
        active = plan.get("active_runs") or {}

        def when(text) -> float | None:
            try:
                return markers.parse_time(text).timestamp()
            except (ValueError, TypeError, AttributeError):
                return None

        def times(name: str) -> list:
            return [(at, bool(entry.get("ended"))) for entry in active.get(name) or [] if isinstance(entry, dict) and not self.there(str(entry.get("repo") or ""))
                    and (at := when(entry.get("at"))) is not None]
        work = active.get("work") if isinstance(active.get("work"), list) else []
        ages = [max(0.0, now - at) for at, _ in times("began")] if isinstance(active.get("began"), list) else [20 * 60.0] * len(work)
        begun = when(plan.get("generated_at"))
        planned = max(0.0, now - begun) if begun is not None else None
        read = when(active.get("read_at"))
        unseen = min(max(0.0, now - read) if read is not None else planned or 0.0, max(0.0, now - since))
        moved = (sum(1 for at, ended in times("moved") if at >= (since if ended else since - infrahold.PREPARES))
                 + sum(infrahold.ends_by(max(0.0, age - unseen), unseen) for age in ages))
        plans = [{**entry, "at": at} for entry in active.get("rounds") or [] if isinstance(entry, dict) and (at := when(entry.get("at"))) is not None]
        cost = plan.get("cost") if isinstance(plan.get("cost"), dict) else {}
        plans.append({"at": now - (planned or 0.0), "seconds": cost.get("seconds"), "calls": cost.get("calls")})
        return ages, moved, infrahold.rounds_spent(plans, since), planned

    @staticmethod
    def split_of(action: dict) -> str:
        """The item whose part this files, else "". A split begun is finished: with one part written, the next plan sees a split item and files no other."""
        if action.get("type") != "file_tracker_item" or action.get("source") not in trackeritems.PART_SOURCES:
            return ""
        return str((action.get("item") or {}).get("key") or "").rpartition("/")[0]

    def leave(self, action: dict) -> None:
        """One more action not begun because the job's time is up. The next plan has it again: nothing of it was written
        anywhere, and nobody is told it was done (`untold`)."""
        self.left[action.get("type")] = self.left.get(action.get("type"), 0) + 1
        self.undone.append(action)
        if action.get("type") in dispatchstatus.KINDS:
            action["dispatch"] = {"state": "not_started", "why": "this round's time was up; the next one plans it again", "cause": "time"}

    def say_left(self) -> None:
        if self.left:
            what = ", ".join(f"{n} {kind}" for kind, n in sorted(self.left.items(), key=lambda kv: (-kv[1], str(kv[0]))))
            self.record("left for the next plan", f"Act stops {int(LATER_STEPS.total_seconds() // 60)} minutes before the job's end, for the steps after it", what)

    def untold(self, plan: dict) -> None:
        """What the plan tells the broker beforehand of an action that was not carried out, taken out of the plan: the steps
        after Act send it (scripts/lead_tick.py `report`). An alert's or a desk's ticket told `recorded` with no line, an
        incident told `closed` with its issue open, or a call told `started` with no job is never served again;
        nor is VECTOR's request that was answered with the action it became."""
        keys = {key for a in self.undone if a.get("type") in ("desk_tickets_line", "event_tickets_line") for key in a.get("keys") or []}
        closes = {f"{a.get('repo')}#{a.get('issue')}" for a in self.undone if a.get("type") == "event_ticket_close"}
        asked = {a["request_id"] for a in self.undone if a.get("request_id")}
        for name in ("desk_results", "event_results"):
            if isinstance(plan.get(name), list):
                plan[name] = [told for told in plan[name] if not (isinstance(told, dict) and (
                    told.get("outcome") == "recorded" and told.get("key") in keys or told.get("closed") and told.get("ref") in closes))]
        if asked and isinstance(plan.get("lead_results"), list):
            plan["lead_results"] = [told for told in plan["lead_results"] if told.get("request_id") not in asked]
        calls = {record for a in plan.get("actions") or [] if a.get("type") == "schedule"
                 and (a["dispatch"]["state"] == "not_started" or self.place.forge("schedule", job=self.job_of(a)) and (a["dispatch"]["state"] == "failed" or a["dispatch"].get("answered") is False))
                 for record in a.get("call_records") or []}
        for result in plan.get("meet_results") or []:
            if result.get("record") in calls:
                result["outcome"] = "waiting"

    def run(self, plan: dict):
        self.unknown, self.left, self.undone = {}, {}, []
        self.merges_left = sum(1 for a in plan.get("actions") or [] if a.get("type") in MERGES)
        # An owner's "run it again" is written down before any job is started. On the lab's forge right before
        # its own job, so that one that is not asked for leaves its choice open.
        counted, unsaid, begun = set(), set(), set()

        def again(a: dict) -> bool:
            return a.get("type") == "choice" and a.get("kind") == "run_again" and self.place.forge("schedule", job=a.get("target") or "")
        jobs = [a.get("id") for a in plan.get("actions", []) if a.get("type") == "schedule"]

        def ticket(a: dict) -> tuple:
            return a.get("repo"), a.get("issue") or a.get("number")
        # The tickets this plan does more with than size them.
        more = {ticket(a) for a in plan.get("actions", []) if a.get("type") != "size"}

        def place(a: dict) -> tuple:
            job = a.get("target") if again(a) else a.get("id") if a.get("type") == "schedule" and self.place.forge("schedule", job=self.job_of(a)) else None
            if job in jobs:
                return ORDER["schedule"], jobs.index(job), not again(a)
            if a.get("type") == "choice" and a.get("target"):
                return JOB_CHOICE, 0, False
            if a.get("type") == "size" and ticket(a) not in more:
                return LONE_SIZE, 0, False
            if a.get("type") == "file_tracker_item" and a.get("source") in BESIDE:
                return BESIDE[a["source"]], 0, False
            return ORDER.get(a.get("type"), 99), 0, False
        for action in sorted(plan.get("actions", []), key=place):
            dispatch = action.get("type") in dispatchstatus.KINDS
            if dispatch:
                action["dispatch"] = {"state": "attempted"}
            handler = getattr(self, action.get("type", ""), None) if action.get("type") in ORDER else None
            where = action.get("id") or (f"job {(action.get('detail') or {}).get('job')}" if action.get("type") == "edit_schedule" else
                                         f"{action.get('repo')}#{action.get('label_number') or action.get('pr') or action.get('number')}")
            whole = self.split_of(action)
            if self.time_up() and (not whole or whole not in begun):
                self.leave(action)
                continue
            begun.add(whole)
            if self.until is not None:                    # a wait for GitHub's allowance ends with Act's own time too
                self.control.limit_wait = min(self.control.limit_wait, max(ACT_LIMIT_WAIT, (self.until - runtime.now()).total_seconds()))
            self.merges_left -= action.get("type") in MERGES
            # GitHub's allowance ran out (docs/how-it-works.md, "GitHub's rate
            # limit"): Act stops here, between two actions, never inside one.
            # The action it was in took its own way out (a start line gets its
            # cancel line, a label that did not go on starts nothing); the
            # ones after it are not begun, and the next tick plans them again.
            if self.out_of_allowance() is not None:
                self.record("not done", where, f"{action.get('type')}: no GitHub allowance left this tick; the next tick plans it again")
                self.undone.append(action)
                if dispatch:
                    action["dispatch"] = {"state": "not_started", "why": self.results[-1][2], "cause": "limit"}
                continue
            # A choice right before its job is counted as that job: neither goes without the other.
            kept = "" if action.get("id") in counted else self.allowance_kept(plan, action) if action.get("type") in NEW_WORK or again(action) else ""
            cause = "allowance" if kept else ""
            if again(action) and not kept:
                counted.add(action.get("target"))
            if not kept and dispatch and action.get("id") in unsaid:
                # Its choice is still open: the next tick carries out both.
                kept, cause = "the owner's choice could not be written down; the next tick plans both again", "choice"
            if not kept and self.forge_silent and (again(action) or (dispatch and self.place.forge(action["type"], action.get("repo") or "", self.job_of(action)))):
                # Asked once for all of them: each would wait as long for the same silence.
                kept, cause = "the lab's forge gave no answer to the start before it; the next tick plans this again", "forge"
            if kept:
                self.record("not done", where, f"{action.get('type')}: {kept}")
                if dispatch:
                    action["dispatch"] = {"state": "not_started", "why": kept, "cause": cause}
                continue
            if handler is None:
                # Never a failed tick (2026-12-12: an unhandled `lapse_block`
                # failed Act after ~20 starts had gone out): skipped, and the
                # shift doctor's `act_unknown` check files the missing handler.
                self.record("skipped", where, f"unknown action {action.get('type')!r}: no handler in Act; the shift doctor files it")
                self.unknown.setdefault(markers.act_unknown_type(action.get("type")), []).append(where)
                continue
            before, failed = len(self.results), self.failed
            try:
                handler(action)
            except RateLimited as error:
                self.record("not done", where, f"{action['type']}: GitHub's allowance ran out in it ({error.status} {error.message}); "
                            "the next tick plans it again")
                self.undone.append(action)
            except GitHubError as error:
                self.record(f"{action['type']} failed", where, f"{error.status} {error.message}", ok=False)
                if again(action):
                    unsaid.add(action.get("target"))
            finally:
                # The allowance ran out inside this action: what it recorded
                # as failed (a handler that caught the refusal itself) is
                # undone, not a failure. A spent allowance never fails the
                # round: the later steps run and the next tick plans it again.
                if self.failed > failed and self.out_of_allowance() is not None:
                    self.failed = failed
                if dispatch and action["dispatch"]["state"] == "attempted":
                    action["dispatch"] = {"state": "failed" if self.failed > failed else "not_started",
                                          "why": self.results[-1][2] if len(self.results) > before else "the action did not confirm a dispatch"}
        # A call whose wrap-up was not started is not told as started (lead_tick.py `meet_report`): it waits for the next tick.
        # Nor, on the lab's forge, one whose start nobody answered for: that start may never run, and the call would never be wrapped up.
        # If it does run, the wrap-up after it finds the call done, and no model runs.
        self.untold(plan)
        self.start_next(plan)
        self.start_next_reviews(plan)
        self.say_left()
        self.unknown_lines()
        refused = self.out_of_allowance()
        if refused is not None:
            undone = sum(1 for what, _, _ in self.results if what == "not done")
            print(f"::warning::GitHub's allowance ran out during Act ({refused.status} {prompts.one_line(refused.message, 200)}): "
                  f"{undone} action{'' if undone == 1 else 's'} left undone for the next tick to plan again; not a failed round.", flush=True)
        dispatchstatus.finish(plan, self.cfg)
        self.refused_line(plan)
        if isinstance(plan.get("waiting"), list) and getattr(self.control, "exhausted", None) is None:
            self.waits_line(plan["waiting"], plan.get("actions") if isinstance(plan.get("actions"), list) else [])

    # ------------------------------------------ a slot that freed since the plan

    def work_going(self, plan: dict) -> int:
        """How many work runs are not finished now, at GitHub and on the lab's forge, with the ones this tick started and a
        list may not show yet. One that waits for a sandbox counts too. GitHubError when a list can't be had."""
        runs = {run["id"]: run for run in self.control.unfinished_runs(self.cfg.org, self.cfg.control_repo, starts.WORKFLOWS["work"]) if run.get("status") != "completed"}
        begun = [a["dispatch"] for a in plan.get("actions") or [] if a.get("type") == "work" and (a.get("dispatch") or {}).get("state") == "queued"]
        mine = {said["run"] for said in begun if said.get("run")}
        # Which they are, and when each began, for what is kept of GitHub's allowance for it (`going`; this tick's own are counted there already).
        named = [(markers.parse_run_name(run.get("display_title") or run.get("name") or "") or {}, run) for number, run in runs.items() if number not in mine]
        plan["active_runs"] = {**(plan.get("active_runs") or {}), "began": [{"repo": said.get("repo") or "", "at": run.get("created_at")} for said, run in named]}
        self.on_now = {(said.get("repo"), said.get("issue")) for said, _run in named}
        there = 0
        if any("work" in kinds for kinds in self.place.runs.values()):
            broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
            chains = forgestarts.chains(broker, lambda: this_job(broker))
            if chains is None:
                raise GitHubError(0, "-", "-", "the lab did not say what runs on its forge")
            there = sum(1 for chain in chains if chain["kind"] == "work" and chain["state"] == "open")
        return len(runs.keys() | mine) + there + sum(1 for said in begun if not said.get("run"))

    def moved_since(self, a: dict) -> str:
        """Why a start the plan worked out may not go out now, or '': the ticket is exactly as the plan read it (nobody
        wrote on it, labelled, edited or closed it), so what the plan judged by it still holds. One read."""
        item = self.read.issue(self.cfg.org, a["repo"], a["issue"]) or {}
        labels = {label.get("name") if isinstance(label, dict) else label for label in item.get("labels") or []}
        if item.get("state") != "open" or self.cfg.label("ready") not in labels or self.cfg.label("working") in labels:
            return "it is closed, not ready any more or already started"
        return "" if a.get("updated_at") and item.get("updated_at") == a["updated_at"] else "something changed on it since the plan"

    def start_next(self, plan: dict) -> None:
        """The plan's next ready starts (`next_starts`), one for each work slot that freed since it read the runs
        (docs/how-it-works.md, "A slot that frees between two plans"). By Act's own rules, asked again now: the slots,
        each ticket as the plan read it, GitHub's allowance. Whatever is not sure waits for the next Plan."""
        found = [a for a in plan.get("next_starts") or [] if isinstance(a, dict) and a.get("type") == "work" and a.get("mode") == "new" and a.get("issue")]
        if not found or self.write is None or self.out_of_allowance() is not None or self.forge_silent or self.time_up():
            return
        try:
            free = self.cfg.limit("max_parallel_work") - self.work_going(plan)
        except GitHubError as error:
            self.record("no more starts", "the slots", f"how many are free now is not known ({error.status} {error.message})")
            return
        done = self.on_now | {(a.get("repo"), a.get("issue") or a.get("number")) for a in plan.get("actions") or []}
        for a in found:
            where = f"{a['repo']}#{a['issue']}"
            if free <= 0 or self.out_of_allowance() is not None or self.forge_silent or self.time_up():
                return
            if (a["repo"], a["issue"]) in done:
                continue
            failed = self.failed
            try:
                moved = self.moved_since(a)
                if moved:
                    self.record("left for the next plan", where, moved)
                    continue
                kept = self.allowance_kept(plan, a)
                if kept:
                    self.record("left for the next plan", where, kept)
                    return
                a["dispatch"], a["why"] = {"state": "attempted"}, f"{a['why']}; a slot freed since the plan"
                self.work(a)
            except GitHubError as error:
                self.record("left for the next plan", where, f"{error.status} {error.message}")
            finally:
                if self.failed > failed and self.out_of_allowance() is not None:
                    self.failed = failed
            if (a.get("dispatch") or {}).get("state") == "queued":
                free -= 1
                plan.setdefault("actions", []).append(a)
                self.held_no_more(plan, a)

    def start_next_reviews(self, plan: dict) -> None:
        """The plan's reviews that waited only for a place on the lab's model (`next_reviews`, planner `review_or_wait`),
        one for each place free now (2026-12-23: a place freed at :05 stood empty until the next round's Act, and a review
        run takes 25 minutes at the median). The end of a review run wakes a tick, whose first step brings these here.
        Asked again now, by Act's own rules: the places, counted from the review runs going (at most what a plan allows
        whatever the work runs hold, planner LAB_REVIEW_FLOOR, never more than `review.lab_reviews_at_once`); the pull
        request open at that very head; no review run of it started since the plan. Then started as any planned review
        (`review`: its ledger line first, its trust checks). Whatever is not sure waits for the next Plan."""
        found = [a for a in plan.get("next_reviews") or [] if isinstance(a, dict) and a.get("type") == "review" and a.get("account") == 0]
        if not found or self.out_of_allowance() is not None or self.forge_silent or self.time_up():
            return
        cap = min(planner.LAB_REVIEW_FLOOR, self.cfg.review_lab_at_once or planner.LAB_REVIEW_FLOOR)
        since = str(plan.get("planned_at") or plan.get("generated_at") or "")
        try:
            going = [run for run in self.control.unfinished_runs(self.cfg.org, self.cfg.control_repo, starts.WORKFLOWS["review"])
                     if run.get("status") != "completed"]
            recent, _whole = self.control.workflow_runs_since(self.cfg.org, self.cfg.control_repo, starts.WORKFLOWS["review"], since, 2) if since else ([], True)
        except GitHubError as error:
            self.record("no more reviews", "the review places", f"how many are free now is not known ({error.status} {error.message})")
            return
        begun = {((said := markers.parse_run_name(run.get("display_title") or run.get("name") or "") or {}).get("repo"), said.get("pr"), said.get("sha"))
                 for run in [*going, *recent]}
        free = cap - len(going) - sum(1 for a in plan.get("actions") or [] if a.get("type") == "review" and (a.get("dispatch") or {}).get("state") == "queued")
        for a in found:
            where = f"{a['repo']}#{a['pr']}"
            if free <= 0 or self.out_of_allowance() is not None or self.forge_silent or self.time_up():
                return
            if (a["repo"], a["pr"], a["sha"]) in begun:
                self.record("left for the next plan", where, "a review of this head was started since the plan")
                continue
            failed = self.failed
            try:
                pull = self.read.pull(self.cfg.org, a["repo"], int(a["pr"])) or {}
                if pull.get("state") != "open" or (pull.get("head") or {}).get("sha") != a["sha"]:
                    self.record("left for the next plan", where, "the pull request landed, closed or got another head since the plan")
                    continue
                a["dispatch"] = {"state": "attempted"}
                self.review(a)
                started = bool(self.results) and self.results[-1][0] == "started review"
                a["dispatch"] = {"state": "queued" if started else "not_started"}
            except GitHubError as error:
                self.record("left for the next plan", where, f"{error.status} {error.message}")
                a["dispatch"] = {"state": "failed"}
            finally:
                if self.failed > failed and self.out_of_allowance() is not None:
                    self.failed = failed
            if (a.get("dispatch") or {}).get("state") == "queued":
                free -= 1
                begun.add((a["repo"], a["pr"], a["sha"]))
                plan.setdefault("actions", []).append(a)

    @staticmethod
    def held_no_more(plan: dict, a: dict) -> None:
        """The plan said this ticket waits for a slot: it has one now, and every reading of the plan says so."""
        if isinstance(plan.get("waiting"), list):
            plan["waiting"] = [w for w in plan["waiting"] if (w.get("repo"), w.get("number"), w.get("kind")) != (a["repo"], a["issue"], "queued")]
        reading = plan.get("ready_held")
        held = reading.get("held") if isinstance(reading, dict) else None
        if isinstance(held, dict) and held.get("queued-slots"):
            left = {**held, "queued-slots": held["queued-slots"] - 1}
            plan["ready_held"] = {**reading, "started": (reading.get("started") or 0) + 1, "held": {k: n for k, n in left.items() if n}}

    def refused_line(self, plan: dict):
        """What became of the planned starts, in the log, and, when some were
        refused, one line on the Plan cost ledger (agentlib/refusedstarts.py):
        the next tick's pace and the shift doctor's digest read it. Best effort."""
        if isinstance(plan.get("ready_held"), dict) and plan["ready_held"].get("line"):
            print(f"After Act: {plan['ready_held']['line']}", flush=True)
        causes = refusedstarts.causes(plan)
        if not causes or getattr(self.control, "exhausted", None) is not None:
            return
        core = (getattr(self.write, "rate", None) or {}).get("core") or {}
        reset = datetime.fromtimestamp(core["reset"], tz=timezone.utc) if isinstance(core.get("reset"), int) else None
        try:
            ledgerwrite.append(self.control, self.cfg, plancost.PLAN_COST_TITLE, refusedstarts.line(runtime.run_id(), runtime.now(), causes, reset), plancost.PLAN_COST_BODY)
        except (GitHubError, ledgerwrite.NotWritten) as error:
            print(f"::warning::the starts Act refused were not written down: {prompts.one_line(str(error), 200)}", flush=True)

    def unknown_lines(self):
        """One `agent-act-unknown` Runs line per action type Act had no
        handler for this tick, and a warning in the log. Best effort: a line
        that cannot be written is a note, never a failed tick."""
        for kind, where in sorted(self.unknown.items()):
            print(f"::warning::Act has no handler for the planned action {kind!r} ({len(where)} skipped); the shift doctor files it (act_unknown)")
            if self.out_of_allowance() is not None:
                continue
            try:
                ledgerwrite.append(self.control, self.cfg, planner.RUNS_TITLE, markers.act_unknown_line(kind, len(where), runtime.run_id(), where))
            except GitHubError as error:
                self.record("not written", f"act {kind}", f"the Runs line for the unknown action: {error.status} {error.message}")

    def summary(self) -> str:
        if not self.results:
            return "### Done\n\nNothing to do.\n"
        lines = ["### Done", "", "| What | Where | Outcome |", "| --- | --- | --- |"]
        for what, where, outcome in self.results:
            lines.append(f"| {what} | {where} | {prompts.one_line(outcome, 500).replace('|', chr(92) + '|')} |")
        return "\n".join(lines) + "\n"


# The most Act waits for GitHub's rate limit, in seconds, per token.
ACT_LIMIT_WAIT = 10
# This workflow's own token starts the work, review and schedule runs (a run
# the App started would be refused by the start check), and every job of this
# repository spends its hour's allowance. When the plan starts runs, Act waits
# for that token's reset when it is this near, instead of leaving every start
# undone (2026-12-14 19:56Z: 18 selected, the token at 0 with its reset at
# 19:59, all 18 left undone; no work run was created from 18:27 to past 20:00).
ACT_DISPATCH_WAIT = 6 * 60
DISPATCHING = ("work", "review", "schedule")
# What starts something new, so what waits when the App's allowance is nearly
# gone (`Actor.allowance_kept`). A review finishes work that is going.
NEW_WORK = ("work", "schedule")


def control_wait(plan: dict) -> int:
    """How long Act's own token waits for GitHub's rate limit this tick:
    ACT_DISPATCH_WAIT when the plan starts a run, else ACT_LIMIT_WAIT."""
    actions = plan.get("actions") if isinstance(plan, dict) and isinstance(plan.get("actions"), list) else []
    return ACT_DISPATCH_WAIT if any(isinstance(a, dict) and a.get("type") in DISPATCHING for a in actions) else ACT_LIMIT_WAIT


def stop_at() -> datetime | None:
    """When Act takes no new action: LATER_STEPS before GitHub cuts the job, whose start its first step wrote down (tick.yml
    JOB_BEGAN, seconds). None when that is not known: then nothing stops it, as before."""
    began = runtime.env("JOB_BEGAN")
    if not re.fullmatch(r"[0-9]{10}", began):
        return None
    return datetime.fromtimestamp(int(began), tz=timezone.utc) + timedelta(minutes=JOB_MINUTES) - LATER_STEPS


def homes_now():
    """projects.yml of this checkout, or None when it cannot be read: then no home is known."""
    try:
        return projects.load_homes()
    except (projects.ProjectsError, ValueError, RecursionError) as error:      # whatever is wrong with the file, the rest of the tick goes on
        print(f"::warning::nothing merges this tick: {prompts.one_line(str(error), 300)}")
        return None


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    # Where to leave what became of the lead's requests (scripts/lead_tick.py
    # tells the broker), and what to tell each tracker (scripts/tickets_tick.py):
    # `--plane-results`, `--linear-results`. Without them, nothing is left.
    files = {"--lead-results": "", "--tracker-create": "", "--ledgers": "", **{f"--{source.kind}-results": "" for source in trackers.SOURCES}}
    while len(argv) >= 3 and argv[1] in files and not files[argv[1]]:
        files[argv[1]], argv = argv[2], argv[:1] + argv[3:]
    lead_results = files["--lead-results"]
    if len(argv) != 1:
        print("usage: act.py plan.json [--lead-results FILE] [--tracker-create FILE] [--ledgers FILE] " + " ".join(f"[--{source.kind}-results FILE]" for source in trackers.SOURCES))
        return 2
    runtime.require_enabled()
    cfg = config.load()
    runtime.require_control_repo(cfg)
    with open(argv[0], encoding="utf-8") as handle:
        plan = json.load(handle)
    if files["--ledgers"]:
        # This tick's ledgers from the store (its "Fetch the ledgers from the lab" step, this run and this
        # job's own file): reads store-first, and the strict scope and approval checks take the store's copy
        # as an index only, every line they use read again from GitHub (agentlib/ledgerread.py `matching`).
        # 2026-12-15: an Act read the Reviews and Unstick ledgers whole for each queued merge and each of
        # VECTOR's narrowings, 376 pages in 7 minutes, and the next ticks queued behind it.
        ledgerread.use_file(files["--ledgers"], runtime.run_id(), job=runtime.env("GITHUB_JOB", "tick"))
    ledgerwrite.identify(this_job)
    api = github_api()
    write_token = os.environ.get("WRITE_TOKEN", "")
    # A few seconds for GitHub's rate limit at most, per token: past that Act
    # stops between actions (Actor.run), and the next tick plans the rest again.
    control = runtime.github_from_env("CONTROL_TOKEN")
    control.limit_wait = control_wait(plan)
    try:
        ghosts = ghosts_mod.load()
    except config.ConfigError as error:
        print(f"::warning::no ghosts on this tick's start lines: {prompts.one_line(str(error), 300)}")
        ghosts = None
    write = GitHub(write_token, api=api) if write_token else None
    if write is not None:
        write.limit_wait = ACT_LIMIT_WAIT
    read_token = os.environ.get("READ_TOKEN", "")
    read = GitHub(read_token, api=api) if read_token else None
    if read is not None:
        read.limit_wait = ACT_LIMIT_WAIT
    # A repository that lives on the lab's forge is read, written and landed there, and never on GitHub (agentlib/homes.py);
    # the engine's own runs and records stay with `control`'s own. Nothing is in front of any of the three while none has moved.
    registry = homes_now()
    if registry is None or any(project.home != projects.DEFAULT_HOME for project in registry.projects):
        control = homes.by_home(control, cfg, this_job, registry=registry, writer=lambda broker: forgewrite.ForgeWrite(broker, this_job), pulls=this_job)
        write = control.over(write if write is not None else NoGitHub("no write token was minted for this tick"))
        read = control.over(read) if read is not None else None
    actor = Actor(cfg, write, control, runtime.env("GITHUB_REF_NAME", "main"), ghosts, read)
    actor.homes, actor.until = registry, stop_at()
    actor.say = lambda line: print(line, flush=True)
    actor.run(plan)
    dispatchstatus.save(argv[0], plan)
    if lead_results:
        handle = os.open(lead_results, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="ascii") as out:
            json.dump({"results": actor.lead_results}, out, ensure_ascii=True)
    if files["--tracker-create"]:
        handle = os.open(files["--tracker-create"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="ascii") as out:
            json.dump({"items": actor.tracker_creates}, out, ensure_ascii=True)
    # The choices carried out, beside the Plane results (scripts/tickets_tick.py
    # `report` tells the session store); with no tracker results, nowhere.
    there = files.get("--plane-results") or files.get("--linear-results") or ""
    if there and actor.choice_outcomes:
        handle = os.open(os.path.join(os.path.dirname(there), "choice-results.json"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="ascii") as out:
            json.dump({"outcomes": actor.choice_outcomes}, out, ensure_ascii=True)
    if there and actor.ask_outcomes:
        handle = os.open(os.path.join(os.path.dirname(there), "ask-results.json"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(handle, "w", encoding="ascii") as out:
            json.dump({"outcomes": actor.ask_outcomes}, out, ensure_ascii=True)
    for source in trackers.SOURCES:
        path = files[f"--{source.kind}-results"]
        if path:
            handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(handle, "w", encoding="ascii") as out:
                json.dump({"updates": actor.ticket_updates[source.kind]}, out, ensure_ascii=True)
    runtime.summary(actor.summary())
    return 1 if actor.failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as unexpected:  # noqa: BLE001 - one line the tick keeper can read, then the traceback as before
        from agentlib.scrub import error_annotation
        print(error_annotation("Act", unexpected), flush=True)
        raise
