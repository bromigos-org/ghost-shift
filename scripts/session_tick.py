#!/usr/bin/env python3
"""Tell the lab's session store what the fleet did (docs/sessions.md, "The
session store's run"), when `accounts.source` is `broker`. Three modes:

    python3 scripts/session_tick.py --keep "$RUNNER_TEMP/plan.json" "$RUNNER_TEMP/feed.json" "$RUNNER_TEMP/sessions-input"
    python3 scripts/session_tick.py --ring
    python3 scripts/session_tick.py [--backfill]

The first two run in the tick's job, in its last steps, and take seconds:
`--keep` writes what the store needs of this tick (a slice of the plan, the
whole feed, the word `by`) into one file, which the next step uploads as
this run's artifact `sessions-input`; `--ring` then starts
sessions-tick.yml, with this run's id as its input. The tick waits for
nothing else: the work below runs in that workflow's own job, its own
concurrency group, and the next tick is not queued behind it.

The third is that job (sessions-tick.yml, started by `--ring`, or by its own
schedule as the backstop). Its cursor is the session store's own: the
newest tick whose marker the store holds, the tick's `wake.fired` event
`wakes/tick/<run id>`, read back through the broker (`POST
/v1/sessions/held`, adapter `wakes`). It is sent last for each tick, only
after every other event of that tick got through. So the cursor never says
more than the store holds; a store that lost its data has no cursor. The
run covers each tick after the cursor, oldest first (at most MAX_TICKS a
run), each from its own artifact: the tick's plan and feed, so each tick
still gets its own `keeper.carried` and its own states, in order. It stops at
the first tick it cannot send, and the next run starts there again.

What it reads, with the workflow's own token (CONTROL_TOKEN; this
repository's issues and runs, nothing else):

  * the ledgers here, through the readers the planner and the status feed
    use, and only lines written by github-actions[bot] from a run that
    checks out (one of our workflow files, on the default branch, started by
    the schedule or a dispatch, alive when the line was written:
    agentlib/starts.run_checks_out): Lead and Plane (six months, for which
    session an issue belongs to), Runs and Reviews (sent: the last LIVE_DAYS;
    with --backfill or SESSIONS_BACKFILL=true, their whole two months). A
    line the store already holds (by its key) was checked before it was
    first sent, so it is not checked against GitHub again: only the new
    lines cost a call each (`Reader.learn`), and none whose run the store
    keeps (`Reader.keep_runs`); the ledgers read whole come from the store's
    copy first, GitHub only for the tail after it (`Reader.use_store`);
  * tick.yml's recent runs and their `sessions-input` artifacts.

After the ticks, the Runs, Reviews and Accounts ledgers themselves go into
the store's own table (`copy_ledger`, docs/sessions.md "The ledgers in the
store"): every line of this month's and last month's issues the
store lacks (the Accounts ledger: since its last complete copy, at most its
last 8 days), whole and once by its comment's id (the first run is the
backfill), and then the store's lines compared with the mirror's, the
comparison kept in the store. A mismatch is a warning.

On the lab's forge (AGENT_RUN_PLACE is `forge`; docs/sessions.md, "What the
forge's tick hands over") there is no artifact and no GitHub. The tick's step

    python3 scripts/session_tick.py --hand-over "$RUNNER_TEMP"

gives the kept file to the store through the broker, and this job takes it
from there. The ledgers' lines are the store's own there, so none are copied.

Every event has a key the store keeps, so sending the same ones again,
from a second run or a second backfill, changes nothing. Nothing here
decides anything, and nothing in the tick reads what this sends: the one
thing the tick reads from the store is people's choices on cards
(`tickets_tick.py fetch`, before the plan), which people write, not this.

The store is a display. Whatever goes wrong here is a warning on the run and
never a failed job: this script always exits 0, and the next run starts
again from the store's cursor. It does nothing, quietly, when business.yml
says `accounts.source: github-secrets` or AGENT_BROKER_URL is not set.

Standard library only.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.request
import zipfile
import zlib
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import callevents, desk as desklib  # noqa: E402
from agentlib import brokerclient, calendarfeed, config, goalsfeed, jobposts, workposts, ghosts, ghosttickets, leadtickets, markers, prompts, runtime, schedcatalog, schedules, sessions, starts, storesources, trackerindex, trackers, wakes  # noqa: E402
from agentlib import ticklinks, whole  # noqa: E402  (its own line: the long import above changes often)
from agentlib import projects, ticketlinks  # noqa: E402  (a ticket's address by its home)
from agentlib import handoffnote  # noqa: E402  (the attempts' ends, agentlib/sessions.py handoff_events)
from agentlib import alertevents  # noqa: E402  (the allowance, the doctor's findings and lab alarms, for the founders' channel)
from agentlib import doctor as doctor_mod  # noqa: E402
from agentlib import ledgerdirect, ledgerstore, publicguard, stepdiff  # noqa: E402
from agentlib import github as github_mod, ledgerread  # noqa: E402  (the store's runs and ledger lines, before GitHub's)
import ledgers_fetch  # noqa: E402  (the same store reads the tick's fetch step makes)
from agentlib import pagefile  # noqa: E402
from agentlib import optionsets  # noqa: E402  (a design pick's pictures for its jobs-channel post)
from agentlib import ownissue  # noqa: E402  (which session a page job's page is in)
from agentlib import ownrepo  # noqa: E402  (this repository's number at GitHub, on the lab's forge too)
from agentlib import actrequests  # noqa: E402  (what a run's acts made and cost, read back from its digest for the jobs channel)
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402

LIVE_DAYS = 3
MAX_ANSWER_BYTES = 1024 * 1024
OLDER_BROKER = (404,)

# The workflow this job is, the one it follows, and what passes between them.
SESSIONS_WORKFLOW = "sessions-tick.yml"
TICK_WORKFLOW = "tick.yml"
INPUT_ARTIFACT = "sessions-input"
INPUT_FILE = "sessions-input.json"
MAX_INPUT_BYTES = 16 * 1024 * 1024
# The same between a tick and this job on the lab's forge: through the broker, into the store (migration 117).
INPUT_ROUTE, INPUT_READ_ROUTE = "/v1/sessions/tick-input", "/v1/sessions/tick-input/read"
MAX_PACKED_BYTES = 3 * 1024 * 1024
# The most ticks one run covers; the rest wait for the next run (which the
# tick that is running, or the schedule, starts).
MAX_TICKS = 12
# What the store needs of a plan (everything `collect` reads, and no more).
PLAN_KEYS = ("repos", "status", "accounts", "keeper", "keeper_lines", "unstick_lines", "notices", "triage_decisions", "waiting_on", "lane_by_itself", "shipped",
             "owner_cards", "linear_refs",
             # The work in the line channels and the cards' edges (agentlib/workposts.py): the Ready tickets line for the
             # daily status, the messages between ghosts, what each ticket waits on and is part of.
             "ready_held", "ghost_messages", "card_edges",
             # The merge-share guard's sentence (agentlib/mergeshare.py), for the fleet row and the waiting line.
             "self_starts",
             # The work runs of the lab's forge that ended well, for the shift doctor (scripts/doctor.py `infra_holds`).
             "forge_ended",
             # A stopped attempt's hand-off and refused work kept, in the ticket's thread (workposts.py `handoffs`, `kept`: not kept
             # before 2026-12-15, so the store-side run never posted them), and each tracker's web address for the links to its items.
             "handoff_notes", "kept_lines", "tracker_web",
             # A big ticket's plan and its review, and (from the feed) each merge's Done-when check, for the line channels.
             "plan_reviews",
             # The work slots and the runs on each runner set, for the fleet row (agentlib/storesources.py `fleet_events`).
             "fleet", "execution", "generated_at", "schedules",
             # What comes next and why, per tracker and project, for the Command Center's list (planner.py `next_up`).
             "next_up",
             # The items on the Lead's lane it has decided already, which their tickets don't say yet (planner.py `lead_decided`).
             "lead_decided",
             # The stopped tickets the Lead may move now, which VECTOR may ask it about (unstickplan.py `lead_may`).
             "lead_may",
             # The doctors' own tickets still open, for a doctor to see which of its closings were not carried out (planner.py
             # `open_found`, agentlib/closings.py). Beside the feed, which had 7,500 of its 1,000,000 bytes left on 2026-12-24.
             "open_findings",
             # The old tickets nobody has read, for the job that holds them against the code (planner.py `old_unread`).
             "unread_tickets",
             # The security job's tickets still open, for it to close one only when nobody works on it.
             "open_security")
BYS = ("heartbeat", "bell", "review", "work")


class NotSent(Exception):
    """Why the events did not reach the store. For the run's log; never a token."""


def broker_name(business: str) -> str:
    """The broker's name for the business (broker.py: lower case, other
    characters as hyphens), which is the store's tenant."""
    out = "".join(c if c.isalnum() and c.isascii() else "-" for c in business.lower()).strip("-")
    return out or "business"


# The hour (UTC) in which the session store's run reads every ledger whole from
# GitHub, so `copy_ledger` compares the store's whole copy with the mirror once a
# day; in every other run the store's copy is read first and GitHub only for the
# tail after it (`Reader.use_store`; 2026-12-14: 127 pages of comments a run, of
# about 1,400 calls). 11:00 UTC is 03:00 in Los Angeles.
WHOLE_READ_HOUR_UTC = 11
# The most runs one run asks GitHub for one by one, and the store's runs read's
# waits before it gives up. 2026-12-14 19:52Z: the broker did not answer the
# runs read once, the run asked GitHub for 1,498 runs one by one, and the
# workflow token's 5,000 an hour, which the tick's dispatches need, hit 0: no
# ghost could start for six minutes. A run that would ask more stops instead
# (`Unchecked`), sends nothing, and the next run starts at the same tick.
RUN_ASKS_MOST = 150
STORE_RUNS_WAITS = (3, 10)


class Unchecked(Exception):
    """This run cannot check the ledgers' lines without spending the workflow
    token's allowance run by run: it stops, and the next run starts here again.
    Not a NotSent, so no step on the way takes it for a store that is away."""


class NoGitHub:
    """The client of a run on the lab's forge: there is no GitHub to ask. Each
    read says so as one GitHub could not answer, which every reader here
    takes as a warning and goes on without. The default branch is the one
    the broker let this run in from."""

    def repo(self, *_args) -> dict:
        return {"default_branch": runtime.env("GITHUB_REF_NAME") or "main"}

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def away(*_args, **_kwargs):
            raise GitHubError(0, "GET", name, "a run on the lab's forge asks nothing of GitHub")
        return away


class _Listed:
    """The GitHub client, with the control repository's issue listing read
    once a run: every ledger's reader lists the same `agent-state` issues."""

    def __init__(self, gh):
        self._gh, self._issues = gh, {}

    def issues(self, *args, **kwargs):
        key = (args, tuple(sorted(kwargs.items())))
        if key not in self._issues:
            self._issues[key] = self._gh.issues(*args, **kwargs)
        return list(self._issues[key])

    def state_list(self, *args):
        """The state issues' list (runtime.state_issues asks for it by this
        name), once a run like `issues`: 2026-12-14, each ledger's read and
        each ledger's copy listed it again, 51 calls a run."""
        return self.issues(*args[:2], labels=args[2], state="all")

    def __getattr__(self, name):
        return getattr(self._gh, name)


class Reader:
    """The control repository's ledgers and runs, read once each."""

    def __init__(self, gh, cfg, now, backfill: bool, whole: bool = False):
        self.gh, self.cfg, self.now, self.backfill = gh, cfg, now, backfill
        # Every ledger that has to be compared whole is read from its first comment: in the day's hour for it, in a backfill, or when asked.
        self.whole = whole or backfill or now.hour == WHOLE_READ_HOUR_UTC
        # A person asked for it, before the engine moves (docs/sessions.md, "One whole copy, when asked").
        self.asked = whole
        # The ledgers whose copy is not whole and alike after this run, each with why (`copy_ledger_or_warn`).
        self.unlike: dict = {}
        # On the lab's forge: the store alone answers.
        self.forge = isinstance(gh, NoGitHub)
        self.org, self.control = cfg.org, cfg.control_repo
        self._runs: dict = {}
        self._listed = _Listed(gh)
        self.branch = starts.own_branch(gh, self.org, self.control)
        self.warnings: list[str] = []
        # The ledger lines (by `sessions.ledger_key`) the store holds already
        # (`learn`): each was checked when it was first sent.
        self.trusted: set = set()
        # Each ledger's comments, read once a run (the events and the copy
        # into the store's ledgers read the same), and the ledgers that could
        # not be read.
        self._comments: dict = {}
        self.failed: set = set()
        # Ledger issues not read at all: nothing was written on them since the store's last complete copy.
        self.skipped = 0
        # The ledgers that matched their mirrors with nothing new this run (counted in the summary, not said one by one).
        self.quiet: list = []
        # The store's copy of each ledger this run reads whole (`use_store`): its lines up to its last complete
        # copy, so GitHub is asked only for the tail after it. Empty: every ledger is GitHub's, as before.
        self.parts: dict = {}
        # How each ledger was read (`store` or `github`), and the runs the store answered (`keep_runs`).
        self.sources: dict = {}
        self.runs_kept = 0
        # Runs answered by GitHub's newest list (`keep_runs`), and asked one by one (`ok`).
        self.runs_listed = 0
        self.runs_asked = 0
        # The completed runs `ok` had to ask GitHub for (the store did not keep them): `copy_runs` keeps them.
        # 2026-12-14: the store kept runs back to 11-28 only, so the lines before it cost 238 asks every run.
        self.asked_records: dict = {}
        # The account broker (`run`); empty in a reader without one (a test's): nothing is asked of the store.
        self.broker = ""
        self.number_asked = False        # `own_number`

    def comments(self, title: str, months: int = 2, *, fresh: bool = False) -> list:
        if not fresh and (title, months) in self._comments:
            return list(self._comments[(title, months)])
        name = ledgerstore.BY_TITLE.get(title)
        try:
            if self.broker and name in (getattr(self.cfg, "ledger_sources", None) or {}) and (fresh or name not in self.parts):
                self._fetch_moved(name)
            if self.forge:
                found = self._stored(title, months)
                self.sources[title] = "store"
            elif fresh and name not in self.parts:
                ledgerread.only_github(self.cfg, name, None, self.now, months)
                found = runtime.ledger_comments(self.gh, self.cfg, title, self.now, months=months, direct=True)
                self.sources[title] = "github"
            elif name in self.parts:
                # Store-first (agentlib/ledgerread.py `comments`): the store's lines up to its last complete
                # copy and GitHub's tail after it; GitHub's whole read when the copy cannot be used.
                found, info = ledgerread.comments(self._listed, self.cfg, title, self.now, self.parts, months=months,
                                                  warn=lambda line: self.warnings.append(line.replace("::warning::", "", 1)))
                self.sources[title] = str(info.get("source") or "github")
            else:
                found = runtime.ledger_comments(self._listed, self.cfg, title, self.now, months=months)
                self.sources[title] = "github"
        except GitHubError as error:
            why = prompts.one_line(error.message, 200) if self.forge else error.status
            self.warnings.append(f"the {title} ledger could not be read ({why})")
            self.failed.add(title)
            return []
        self._comments[(title, months)] = found
        return list(found)

    def _stored(self, title: str, months: int) -> list:
        """A ledger's lines from the store alone, or GitHubError when GitHub
        would have to be asked for the newest: its lines are not (or only
        since a moment ago) written to the store itself. A line the store
        refuses to hold is on GitHub alone, so it is left out here, and
        said: nothing this run sends is a decision."""
        name = ledgerstore.BY_TITLE.get(title)
        part = self.parts.get(name)
        if part is None:
            raise GitHubError(0, "GET", title, "the store gave no copy of this ledger")
        for entry in (part.get("complete") or {}).get("refused") or []:
            if isinstance(entry, dict) and not entry.get("read"):
                entry["read"] = "absent"
                self.warnings.append(f"a line of the {title} ledger is not in the store and was left out ({entry.get('id')})")

        def tail(*_args):
            raise GitHubError(0, "GET", title, "the ledger's newest lines are on GitHub")
        # (The one issue stands for all of them: asking for its tail is asking GitHub.)
        found, info = ledgerread.read(part, [{"number": 0}], tail, self.now, self.cfg.limit("tick_minutes"), ledger=name, months=months)
        if found is None:
            raise GitHubError(0, "GET", title, str(info.get("why") or ""))
        return found

    def _fetch_moved(self, name: str) -> None:
        """A ledger the configuration names (`ledger_sources`), from the store as it is now: its own lines may be there
        and nowhere else. One it cannot give is read from GitHub only while every line has its comment there
        (ledgerread.only_github); else it counts as a ledger that could not be read. A warning either way."""
        try:
            fetched = {name: ledgers_fetch.fetch_ledger(self.broker, name, self.now)}
            ledgers_fetch.attach_refused(self.broker, fetched, self.now)
            self.parts.update(fetched)
            ledgerread.learn_forge_runs(self.control, fetched)
        except ledgers_fetch.NotDone as error:
            self.parts.pop(name, None)
            self.warnings.append(f"the store's copy of the {ledgerstore.LEDGERS[name]} ledger could not be fetched ({prompts.one_line(str(error), 160)})")

    def comments_since(self, title: str, since, months: int = 2) -> list:
        """A ledger's comments written or edited since then (a ledger copied
        since its last complete copy): read once a run, like `comments`, and
        only from the months' issues GitHub says were updated since then
        (the issue list this run read already): an issue nothing was
        written on since costs no call. `skipped` counts those."""
        key = (title, "since", markers.iso(since), months)
        if key in self._comments:
            return list(self._comments[key])
        stamp = markers.iso(since)
        titles = {runtime.ledger_title(title, month) for month in runtime.ledger_months(self.now, months)}
        found = []
        try:
            for issue in runtime.state_issues(self._listed, self.cfg, titles=(runtime.ledger_title(title, self.now),)):
                if issue.get("title") not in titles:
                    continue
                if str(issue.get("updated_at") or "9999") < stamp:
                    self.skipped += 1
                    continue
                found += self.gh.comments(self.org, self.control, issue["number"], since=stamp)
        except GitHubError as error:
            self.warnings.append(f"the {title} ledger could not be read ({error.status})")
            self.failed.add(title)
            return []
        self._comments[key] = found
        return list(found)

    def use_store(self, broker: str) -> str:
        """Read the ledgers this run reads whole (ledgerstore.READ_WHOLE) from
        the store first (the tick's fetch step's reads, scripts/ledgers_fetch.py,
        through this job's own broker routes): GitHub is then asked only for
        each ledger's tail after the store's last complete copy, which this
        job itself writes. Once a day (WHOLE_READ_HOUR_UTC) and in a backfill,
        every ledger is read whole from GitHub, so the comparison in
        `copy_ledger` still checks the whole copy against the mirror. A
        ledger the store cannot give is GitHub's, as before. One sentence."""
        if self.whole and not self.forge:
            return "the ledgers were read whole from GitHub (the day's whole comparison)"
        fetched = {}
        for ledger in ledgerstore.READ_WHOLE:
            try:
                fetched[ledger] = ledgers_fetch.fetch_ledger(broker, ledger, self.now)
            except ledgers_fetch.NotDone as error:
                self.warnings.append(f"the {ledgerstore.LEDGERS[ledger]} ledger was {'not read' if self.forge else 'read whole from GitHub'}: the store's copy could not be "
                                     f"fetched ({prompts.one_line(str(error), 160)})")
        if fetched:
            # Without the store's own ledger of the lines it refuses, no copy is taken (ledgerread.read: `refused_unknown`).
            ledgers_fetch.attach_refused(broker, fetched, self.now)
        self.parts = fetched
        ledgerread.learn_forge_runs(self.control, fetched)
        return f"{len(fetched)} of {len(ledgerstore.READ_WHOLE)} ledgers store-first"

    def keep_runs(self, broker: str, comments: list) -> int:
        """The completed runs these ledger lines name, from the store's copy of
        the control repository's runs (POST /v1/sessions/runs/read by id, as
        the tick's fetch step reads them; this job keeps them, `copy_runs`):
        each settled one answers `ok` without a call (agentlib/github.py
        KEPT_RUNS), so a line's run is asked of GitHub only when the store
        does not have it yet. How many runs the store gave; 0 and a warning
        when it could not be read (every run is GitHub's, as before)."""
        ids = sorted({int(m) for c in comments if isinstance(c, dict) for m in ledgers_fetch._RUN_NAMED.findall(str(c.get("body") or ""))})
        repo, kept = self.control.lower(), 0
        ids = [run for run in ids if (repo, run) not in github_mod.FORGE_RUNS]

        def read(chunk):
            waits = list(STORE_RUNS_WAITS)
            while True:
                try:
                    return ledgers_fetch._read(broker, "/v1/sessions/runs/read", {"schema": 1, "repo": self.control, "ids": chunk})
                except ledgers_fetch.NotDone:
                    if not waits:
                        raise
                    _sleep(waits.pop(0))
        try:
            for at in range(0, len(ids), ledgers_fetch.RUN_IDS_A_READ):
                answer = read(ids[at:at + ledgers_fetch.RUN_IDS_A_READ])
                for record in answer.get("runs") or []:
                    if (isinstance(record, dict) and isinstance(record.get("id"), int) and record.get("status") == "completed"
                            and isinstance(record.get("path"), str) and isinstance(record.get("created_at"), str)):
                        github_mod.KEPT_RUNS[(repo, record["id"])] = record
                        # Any age: what `ok` checks of a run (its file, branch, event, start and end)
                        # a re-run does not undo, and a line written after the record's end is read
                        # again from GitHub (starts.checked_run). 2026-12-14: the settle window still
                        # left 239 young runs a run to GitHub.
                        self._runs.setdefault(record["id"], record)
                        kept += 1
        except ledgers_fetch.NotDone as error:
            if self.backfill:
                # A person's backfill reads the two months whole anyway: it may ask GitHub.
                self.warnings.append(f"the store's runs could not be read, so each ledger line's run is asked of GitHub ({prompts.one_line(str(error), 160)})")
                return kept
            raise Unchecked(f"the store's runs could not be read ({prompts.one_line(str(error), 160)}), and asking GitHub for each ledger line's "
                            f"run would spend the workflow token the tick's dispatches need: nothing was sent; the next run starts here again") from None
        self.runs_kept += kept
        # The runs the store has not copied yet (it copies them at the end of this run): GitHub's newest
        # hundred, one call, as GitHub answers each of them by id.
        missing = {i for i in ids if i not in self._runs}
        if missing:
            try:
                for record in self.gh.workflow_runs(self.org, self.control):
                    if isinstance(record, dict) and record.get("id") in missing:
                        self._runs[record["id"]] = record
                        self.runs_listed += 1
            except GitHubError:
                pass
        return kept

    def learn(self, comments: list, ask, media=()) -> int:
        """Which of these ledger comments the store already holds a record
        of: `ask(keys)` is the store's answer (a set), or None when it cannot
        be asked. A held line was sent by this step after it checked out, and
        its comment never changes (its key is its id), so it is not checked
        against GitHub again. How many were learned."""
        keys = {}
        for comment in comments:
            if (comment.get("user") or {}).get("login") != ACTIONS_BOT:
                continue
            key = sessions.ledger_key(comment)
            if key:
                # A media line's records are `<key>/media/<n>`; every other line's is `<key>`.
                keys[f"{key}/media/1" if comment.get("id") in media else key] = key
        held = ask(sorted(keys)) if keys and ask is not None else None
        if not held:
            return 0
        before = len(self.trusted)
        self.trusted.update(keys[k] for k in held if k in keys)
        return len(self.trusted) - before

    def ok(self, run: int, files: tuple, at, comment: dict | None = None, match=None) -> bool:
        """Did a run of one of these workflow files write this line? A line
        the store holds did (`learn`), without asking GitHub again. `match`:
        asked of a run on the lab's forge alone, whose last run for a ticket counts as work.yml's (agentlib/starts.py)."""
        if comment is not None and sessions.ledger_key(comment) in self.trusted:
            return True
        if not run:
            return False
        forge = github_mod.FORGE_RUNS.get((self.control.lower(), run))
        if forge is not None:
            # GitHub's run of that number is another: no call, and nothing for `copy_runs`.
            return starts.run_checks_out(forge, files, self.branch, at=at, match=match, forge_files=starts.FORGE_FINISH)
        if self.forge and run not in self._runs:
            return False                    # (on the forge nobody else knows it)
        if run not in self._runs:
            if self.runs_asked >= RUN_ASKS_MOST and not self.backfill:
                raise Unchecked(f"more than {RUN_ASKS_MOST} runs would be asked of GitHub one by one: nothing was sent; the next run starts here again")
            self.runs_asked += 1
            try:
                self._runs[run] = self.gh.workflow_run(self.org, self.control, run)
            except GitHubError:
                self._runs[run] = None
            found = self._runs[run]
            if isinstance(found, dict) and found.get("status") == "completed" and found.get("id") == run:
                # Into the store with this run's copy (`copy_runs`), so the next run is not asked it again.
                self.asked_records[run] = found
        try:
            return starts.checked_run(self.gh, self.org, self.control, run, self._runs[run], files, self.branch, at=at)
        except GitHubError:
            return False

    @property
    def checked(self) -> int:
        """How many runs `ok` looked up (from the store's copy or GitHub)."""
        return len(self._runs)

    def window(self):
        return None if self.backfill else self.now - timedelta(days=LIVE_DAYS)


def each(comments: list, parse) -> list:
    """(entry, comment) for every comment the parser takes, one at a time:
    the parsers drop the comment's id, which is the event's key."""
    out = []
    for comment in comments:
        for entry in parse([comment]):
            out.append((entry, comment))
    return out


class Ledgers:
    """Every ledger line that counts, read and checked once a run."""


def read_ledgers(reader: Reader, ask=None) -> Ledgers:
    """The ledgers' comments; with `ask` (the store's held keys), the lines
    it holds are not checked against GitHub again. The lines are checked
    after every ledger is read, so one question covers them all."""
    cfg, bot = reader.cfg, ACTIONS_BOT
    out = Ledgers()
    out.lead_comments = reader.comments(leadtickets.TITLE, leadtickets.MONTHS)
    out.tracker_comments = {source.kind: reader.comments(source.title, trackers.MONTHS) for source in trackers.SOURCES}
    out.ghost_comments = reader.comments(ghosttickets.TITLE, ghosttickets.MONTHS)
    out.run_comments = reader.comments("Runs")
    out.review_comments = reader.comments("Reviews")
    everything = out.lead_comments + [c for cs in out.tracker_comments.values() for c in cs] + out.ghost_comments + out.run_comments + out.review_comments
    if reader.broker:
        # Every run these lines name that the store keeps answers `ok` from there, before any line is checked.
        reader.keep_runs(reader.broker, everything)
    if ask is not None:
        media = {c.get("id") for _e, c in each(out.review_comments, lambda cs: markers.media_entries(cs, bot))}
        out.learned = reader.learn(everything, ask, media)
    else:
        out.learned = 0
    # Every line that should tell the store something, whether or not it counts in the end (`left_out`).
    out.said = []
    said = lambda found: out.said.extend(found) or found  # noqa: E731
    out.lead = [(e, c) for e, c in said([(e, c) for e, c in each(out.lead_comments, lambda cs: leadtickets.lines(cs, bot)) if e["issue"]])
                if reader.ok(e["run"], ("tick.yml",), e["at"], c)]
    out.tracked = {}
    for source in trackers.SOURCES:
        out.tracked[source.kind] = [(e, c) for e, c in said(each(out.tracker_comments[source.kind], lambda cs, s=source: s.lines(cs, bot)))
                                    if reader.ok(e["run"], ("tick.yml",), e["at"], c)]
    # A line that filed nothing is no event and tells nothing: it is not checked.
    out.ghost_tickets = [(e, c) for e, c in said([(e, c) for e, c in each(out.ghost_comments, lambda cs: ghosttickets.lines(cs, bot)) if e["outcome"] != "never"])
                         if reader.ok(e["run"], ("tick.yml",), e["at"], c)]
    # Lines of an issue whose session no plan can know (its repository's
    # number is not known) are no event and number nothing else: they are
    # checked once a plan names their repository (`_anchored`).
    out.runs_raw = [(e, c) for e, c in each(out.run_comments, lambda cs: markers.run_entries(cs, bot)) if e["kind"] in ("start", "handover", "cancel")]
    out.reviews_raw = each(out.review_comments, lambda cs: markers.ledger_entries(cs, bot))
    out.review_starts = [(e, c) for e, c in said(each(out.run_comments, lambda cs: markers.review_starts(cs, bot)))
                         if reader.ok(e["run"], ("tick.yml",), e["at"], c)]
    out.decisions_raw = each(out.review_comments, lambda cs: markers.decision_entries(cs, bot))
    out.contracts_raw = each(out.review_comments, lambda cs: markers.contracts(cs, bot))
    # How each attempt ended, with its hand-on (agentlib/handoffnote.py): the store's record of it.
    out.handoffs_raw = [({**e, "at": sessions.markers_time(e["created_at"])}, c) for e, c in each(out.review_comments, lambda cs: handoffnote.entries(cs, bot))]
    out.stored_raw = each(out.review_comments, lambda cs: markers.media_entries(cs, bot))
    for found in (out.runs_raw, out.reviews_raw, [(e, c) for e, c in out.decisions_raw if e["decisions"]], out.contracts_raw, out.handoffs_raw, out.stored_raw):
        said(found)
    # Who wears each session (docs/ghosts.md): the first start line's ghost,
    # the review seats'. The identity index is this checkout's.
    try:
        out.registry = ghosts.load()
    except config.ConfigError as error:
        reader.warnings.append(f"no ghosts for the session store this run: {error}")
        out.registry = None
    out.checked = {}
    return out


def _anchored(reader: Reader, ledgers: Ledgers, ctx: sessions.Context) -> None:
    """The Runs and Reviews lines that count, for the sessions this context
    knows: checked once each (a line of an issue no session is known for is
    no event, and no other session's number counts it)."""
    cfg = reader.cfg

    def known(repo, issue) -> bool:
        if ctx.anchor(repo, issue) is not None:
            return True
        ctx.skipped += 1          # said on the run: left out, its repository's number is not known
        return False

    def worked(entry):
        """Asked of a run on the lab's forge: was it started for this line's ticket?"""
        return lambda p: p["kind"] == "work" and p["repo"] == entry["repo"] and p["issue"] == entry["issue"]

    out = ledgers.checked
    runs = []
    for entry, comment in ledgers.runs_raw:
        handed = entry["kind"] == "handover"
        files = ("work.yml",) if handed else ("tick.yml",)
        if known(entry["repo"], entry["issue"]) and reader.ok(entry["run"], files, entry["at"], comment, match=worked(entry) if handed else None):
            runs.append((entry, comment))
    out["runs"] = runs
    out["reviews"] = [(e, c, markers.parse_review_marker(c.get("body") or "") or {}) for e, c in ledgers.reviews_raw
                      if known(e.repo, e.issue) and reader.ok(e.run, ("work.yml", "review.yml"), e.at, c, match=lambda p, e=e: starts.verdict_of(p, e))]
    out["decisions"] = [(e, c) for e, c in ledgers.decisions_raw if known(e["repo"], e["issue"]) and reader.ok(e["run"], ("work.yml",), e["at"], c, match=worked(e))]
    out["contracts"] = [(e, c) for e, c in ledgers.contracts_raw if known(e["repo"], e["issue"]) and reader.ok(e["run"], ("work.yml",), e["at"], c, match=worked(e))]
    out["handoffs"] = [(e, c) for e, c in ledgers.handoffs_raw if e["at"] and known(e["repo"], e["issue"]) and reader.ok(e["run"], ("work.yml",), e["at"], c, match=worked(e))]
    # A work run's stored files, and since the desk (docs/desk.md) a desk
    # run's, on its call page in this repository.
    out["stored"] = [(e, c) for e, c in ledgers.stored_raw
                     if known(e["repo"], e["issue"])
                     and ((e["repo"] == cfg.control_repo and reader.ok(e["run"], ("desk-finish.yml",), e["at"], c)) if e.get("stored")
                          else (reader.ok(e["run"], ("work.yml",), e["at"], c, match=worked(e))
                                or (e["repo"] == cfg.control_repo and reader.ok(e["run"], ("desk.yml",), e["at"], c))))]


def own_number(reader: Reader) -> int | None:
    """This repository's number at GitHub (agentlib/ownrepo.py). On the forge the broker says it with the kept runs; a run that
    read none asks for no run, once."""
    broker = getattr(reader, "broker", "")
    if ownrepo.number() is None and not ownrepo.at_github() and isinstance(broker, str) and broker and not reader.number_asked:
        reader.number_asked = True
        try:
            ledger_post(broker, "/v1/sessions/runs/read", {"schema": 1, "repo": reader.cfg.control_repo, "ids": []})
        except NotSent as error:
            reader.warnings.append(f"this repository's number at GitHub is not known, so its own issues' sessions get nothing from this run ({error})")
        else:
            if ownrepo.number() is None:
                reader.warnings.append("this repository's number at GitHub is not known, so its own issues' sessions get nothing from this run: the "
                                       "account broker is older than this workflow")
    return ownrepo.number()


def context(reader: Reader, plan: dict, tenant: str, ledgers: Ledgers) -> sessions.Context:
    """Which session each issue belongs to, for this plan: its repositories'
    numbers, its titles and pull requests, and the ledgers' requests, items
    and calls."""
    cfg = reader.cfg
    server = (runtime.env("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
    repos = plan.get("repos") or {}
    repo_ids = {r.get("repo"): r.get("id") for r in [*(repos.get("included") or []), *(repos.get("trial") or [])] if isinstance(r, dict)}
    # This repository's own number: a desk call's session is anchored on its
    # call page here (docs/desk.md). The job runs in this repository.
    own = own_number(reader)
    if own:
        repo_ids.setdefault(cfg.control_repo, own)
    items = _items(plan)
    titles = {(i["repo"], i["number"]): i.get("title") for i in items if not i.get("pull")}
    pulls = {(i["repo"], i["issue"]): i["number"] for i in items if i.get("pull") and i.get("bot") and i.get("issue")}
    for m in (plan.get("status") or {}).get("merged") or []:
        if isinstance(m, dict) and m.get("repo") and m.get("issue"):
            titles.setdefault((m["repo"], m["issue"]), m.get("title"))
            pulls.setdefault((m["repo"], m["issue"]), m.get("pr"))
    ctx = sessions.Context(tenant, cfg.org, cfg.control_repo, server, repo_ids,
                           lead={(e["repo"], e["issue"]): e["request"] for e, _ in ledgers.lead},
                           plane={(e["repo"], e["issue"]): e["item"] for e, _ in ledgers.tracked.get("plane", [])},
                           titles=titles, pulls=pulls)
    ctx.calls = {(e["repo"], e["issue"]): e["call"] for kind in ledgers.tracked for e, _ in ledgers.tracked[kind] if e.get("call")}
    # The writers' models by name, from business.yml (docs/sessions.md, "Which model").
    ctx.models = {"gpt": cfg.work_gpt_model or "", "lab": cfg.work_local_model or ""}
    ctx.transcript = cfg.sessions_transcript
    ctx.steer = cfg.sessions_steer
    ctx.orders = cfg.sessions_orders
    ctx.wheel = cfg.sessions_wheel
    # The links in the line channels (agentlib/workposts.py): each ticket's tracker item at its tracker's address, and the lab forge.
    web = plan.get("tracker_web") if isinstance(plan.get("tracker_web"), dict) else {}
    ctx.trackers = {}
    for kind, entries in ledgers.tracked.items():
        settings = getattr(cfg, kind, None) if kind in ("plane", "linear") else None
        for entry, _comment in entries:
            ref = entry.get("ref")
            if settings is None or not isinstance(ref, str) or not ref or (entry["repo"], entry["issue"]) in ctx.trackers:
                continue
            url = settings.item_url(ref, str(web.get(kind) or ""))
            if url:
                ctx.trackers[(entry["repo"], entry["issue"])] = {"kind": kind, "ref": ref, "url": url}
    # The lab forge's address: business.yml's, else the repository variable AGENT_FORGE_WEB (a lab host name stays out of the files).
    forge_web = cfg.sessions_forge_web or runtime.env("AGENT_FORGE_WEB").strip().rstrip("/")
    ctx.forge_web = forge_web if config.FORGE_WEB_RE.fullmatch(forge_web or "") else ""
    ctx.forge_readers = cfg.sessions_forge_readers
    # The forge's address only where every reader of a session may have it (`sessions.forge.readers: members`).
    homes = _homes()
    ctx.links = ticketlinks.Links(cfg.org, homes, ctx.forge_web if ctx.forge_readers == "members" else "")
    # For links that carry their audience: the store shows them to the forge's readers alone (an owner, by default).
    ctx.forge_links = ticketlinks.Links(cfg.org, homes, ctx.forge_web)
    return ctx


def _homes():
    """projects.yml's homes as this checkout has them, or None (then only GitHub's numbers get links)."""
    try:
        return projects.load_homes()
    except projects.ProjectsError:
        return None


def _items(plan: dict) -> list:
    return [i for i in ((plan.get("status") or {}).get("items") or []) if isinstance(i, dict)]


def ledger_events(reader: Reader, ctx: sessions.Context, ledgers: Ledgers, plan: dict) -> list:
    """What the ledgers say, for the sessions `ctx` knows: the last
    LIVE_DAYS (everything with --backfill)."""
    _anchored(reader, ledgers, ctx)
    checked, items, window = ledgers.checked, _items(plan), reader.window()
    runs, reviews = checked["runs"], checked["reviews"]
    # A review start names a pull request and a commit: its issue comes from
    # the plan's pull requests, or from a verdict on the same commit.
    issue_of = {(i["repo"], i["number"]): i["issue"] for i in items if i.get("pull") and i.get("issue")}
    issue_of.update({(e.repo, e.sha): e.issue for e, _c, _f in reviews})
    kinds = {}
    for entry, _comment in ledgers.lead:
        if entry["outcome"] == "start" and (entry["repo"], entry["issue"]) not in kinds:
            kinds[(entry["repo"], entry["issue"])] = (entry.get("scope") or {}).get("kind")
    seats = sessions.seat_ghosts(ledgers.review_starts)
    second_seats = {(e.repo, e.sha) for e, _c, _f in reviews if e.engine == "second"}
    legacy = reader.backfill
    recent = lambda found: [e for e in found if window is None or markers.parse_time(e["occurred_at"]) >= window]  # noqa: E731
    events = []
    events += sessions.lead_events(ctx, sessions.since(ledgers.lead, window))
    linear = reader.cfg.linear
    for kind, entries in ledgers.tracked.items():
        events += sessions.tracker_events(ctx, kind, sessions.since(entries, window), linear.item_url if kind == "linear" and linear else None)
    # The attempt numbers and review rounds count from the start of what is
    # read, so they are the same in every run that reads the same lines.
    events += recent(sessions.run_events(ctx, runs, legacy))
    events += recent(sessions.review_events(ctx, reviews, legacy, seats, ledgers.registry))
    events += recent(sessions.ghost_events(ctx, ledgers.registry, runs, ledgers.review_starts, issue_of, kinds, second_seats))
    events += sessions.review_start_events(ctx, sessions.since(ledgers.review_starts, window), issue_of, legacy)
    events += sessions.decision_events(ctx, sessions.since(checked["decisions"], window))
    events += sessions.ghost_ticket_events(ctx, sessions.since(ledgers.ghost_tickets, window))
    events += sessions.contract_events(ctx, sessions.since(checked["contracts"], window))
    events += sessions.handoff_events(ctx, sessions.since(checked["handoffs"], window), legacy)
    events += sessions.media_events(ctx, sessions.since(checked["stored"], window))
    return events


# The lines `left_out` looks at: long enough written that this run should have told of them, and no older.
LEFT_OUT_WINDOW = timedelta(hours=1)
LEFT_OUT_WORDS = {"no_key": "nothing to tell them apart by", "not_checked": "the run that wrote it did not check out",
                  "no_session": "its repository's number is not known", "no_ticket": "a review whose ticket is not known yet", "not_told": "no event came of it"}


def left_out(ctx: sessions.Context, ledgers: Ledgers, events: list, now) -> dict:
    """The ledger lines of the last hour that told the store nothing: {"lines": how many should have, "out": how many did not,
    "why": {code: count}, "examples": up to three tickets}. Compared with what was made, not counted where a line is passed
    over: from 2026-12-24 15:51 PT a line without a GitHub comment had no key, every start was passed over in silence for a
    day, and no count anywhere said so."""
    told = {"/".join(e["source"]["key"].split("/")[:2]) for e in events if (e.get("source") or {}).get("adapter") == "gh-ledger"}
    field = lambda entry, name: entry.get(name) if isinstance(entry, dict) else getattr(entry, name, None)  # noqa: E731
    lines = {}
    for entry, comment in ledgers.said:
        at = field(entry, "at")
        if at is not None and now - LEFT_OUT_WINDOW <= at <= now:
            lines.setdefault(comment.get("id"), (entry, comment))
    out = {"lines": len(lines), "out": 0, "why": {}, "examples": []}
    review_starts = {c.get("id") for _e, c in ledgers.review_starts}
    counted = {c.get("id") for found in (ledgers.lead, ledgers.ghost_tickets, *ledgers.tracked.values()) for _e, c in found}
    counted |= {pair[1].get("id") for found in ledgers.checked.values() for pair in found}
    for number, (entry, comment) in lines.items():
        key = sessions.ledger_key(comment)
        if key in told:
            continue
        repo, issue = field(entry, "repo"), field(entry, "issue")
        why = ("no_key" if key is None else "no_ticket" if number in review_starts else "no_session" if issue and ctx.anchor(repo, issue) is None
               else "not_told" if number in counted else "not_checked")
        out["out"] += 1
        out["why"][why] = out["why"].get(why, 0) + 1
        if len(out["examples"]) < 3:
            out["examples"].append(f"{repo}#{issue or field(entry, 'pr')}")
    return out


def left_out_words(found: dict) -> str:
    """For the account broker (broker/tickkeeper.py `StartsSeen`): `<how many> <why>=<count> ...`. A review whose ticket is not known
    yet is told by a later run, so it is said apart and not in the number."""
    later = found["why"].get("no_ticket", 0)
    return " ".join([str(found["out"] - later), *(f"{why}={count}" for why, count in sorted(found["why"].items()))])


def tick_events(reader: Reader, ctx: sessions.Context, plan: dict, feed: dict | None, tenant: str, ledgers: Ledgers, at) -> list:
    """What one tick's plan and feed say (each tick's, in its own order):
    its open pulls, its states, its carried sessions, what it closed and
    released, the job catalog, the accounts, the releases, the keeper's
    lines and the lead's decisions, what the coordinator's lane waits on.
    `at` is when the tick ran."""
    cfg = reader.cfg
    events = sessions.pull_events(ctx, _items(plan))
    if feed:
        until = sorted((plan.get("accounts") or {}).get("until", {}).values())
        events += sessions.feed_events(ctx, feed, until[0] if until else None)
        # A tracker's ledger this run could not read: its tickets' sessions are not the ones the
        # feed's cards name (their anchor falls back to GitHub), so nothing goes from this one.
        # Nor from one that could not list a repository, or none (`feed.collect`): their cards are missing there, not closed.
        partial = any(source.title in getattr(reader, "failed", ()) for source in trackers.SOURCES) or bool((plan.get("status") or {}).get("unread"))
        events += sessions.carried_event(ctx, feed, partial=partial)
    # Closed some other way than a ghost's merge: the session is resolved.
    events += sessions.closed_events(ctx, (plan.get("status") or {}).get("closed") or [], feed, plan.get("keeper") if isinstance(plan.get("keeper"), dict) else None)
    events += sessions.released_events(ctx, (plan.get("status") or {}).get("released") or [], feed)
    # A ghost's merge whose card the feed no longer carries: where it stands, as its state's step.
    events += sessions.shipping_events(ctx, (plan.get("status") or {}).get("shipping") or [], feed)
    events += catalog(reader, tenant, feed, ledgers.registry, ledgers.run_comments, titles=ctx.titles, plan=plan)
    # The accounts' usage (from the feed) and what each project shipped (from
    # the plan's `shipped`, agentlib/shipments.py): docs/sessions.md, "Accounts and releases".
    events += storesources.account_events(tenant, feed)
    # The ChatGPT plan and the Copilot plan's month, beside the accounts.
    events += storesources.plan_events(tenant, feed, plan, doctor_state(reader))
    events += storesources.release_events(tenant, plan.get("shipped"))
    events += sessions.keeper_events(ctx, plan.get("keeper_lines") if isinstance(plan.get("keeper_lines"), list) else [])
    events += sessions.lead_decision_events(ctx, plan.get("triage_decisions") if isinstance(plan.get("triage_decisions"), list) else [])
    events += sessions.unstick_events(ctx, plan.get("unstick_lines") if isinstance(plan.get("unstick_lines"), list) else [])
    events += sessions.notice_events(ctx, plan.get("notices") if isinstance(plan.get("notices"), list) else [])
    # What the coordinator's lane waits on this tick, for the owner's daily
    # line (docs/lead.md, "What a ticket waits on").
    try:
        day = at.astimezone(ZoneInfo(cfg.timezone)).date().isoformat()
    except (ValueError, ZoneInfoNotFoundError):
        day = at.date().isoformat()
    events += sessions.keeper_waiting_event(ctx, plan.get("waiting_on") if isinstance(plan.get("waiting_on"), list) else [],
                                            plan.get("lane_by_itself") if isinstance(plan.get("lane_by_itself"), dict) else {}, at, day)
    return events


def collect(reader: Reader, plan: dict, feed: dict | None, tenant: str, ask=None) -> tuple[list, sessions.Context]:
    """Everything one tick's plan and feed and the ledgers say, in the
    store's order: what a run that covers one tick sends (before the
    trackers' index and the calendar, which go after everything else)."""
    ledgers = read_ledgers(reader, ask)
    ctx = context(reader, plan, tenant, ledgers)
    events = ledger_events(reader, ctx, ledgers, plan)
    events += tick_events(reader, ctx, plan, feed, tenant, ledgers, reader.now)
    # A founders' call (docs/sessions.md, "Where work came from"): what its
    # wrap-up carries forward and the pages made in it, in its own session.
    events += call_events(reader, tenant)
    # What wakes the system (agentlib/wakes.py): the triggers, the
    # heartbeat's beats, what the shift doctor filed.
    events += wake_events(reader, tenant)
    return sessions.order(events), ctx


CALL_DAYS = 3


def call_events(reader: Reader, tenant: str) -> list:
    """`call.item` (and `call.missed`) from the wrap-up digests of the last CALL_DAYS and
    `call.page.made` from the call pages changed in them, each written by
    github-actions[bot] (agentlib/callevents.py). A read that fails is a
    warning and no event."""
    since = markers.iso(reader.now - timedelta(days=CALL_DAYS))
    cfg, out = reader.cfg, []
    try:
        wrapups = [s.id for s in schedules.load_all(schedules_dir()) if getattr(s, "kind", "") == "wrapup"]
        digests = []
        for schedule_id in wrapups:
            for issue in reader.gh.issues(cfg.org, cfg.control_repo, labels=f"schedule:{schedule_id}", state="all", since=since):
                if (issue.get("user") or {}).get("login") == ACTIONS_BOT and issue.get("created_at"):
                    digests.append((str(issue.get("body") or ""), issue["created_at"], issue.get("html_url")))
        out += callevents.item_events(tenant, digests)
        out += callevents.missed_events(tenant, digests)
        pages = []
        for issue in reader.gh.issues(cfg.org, cfg.control_repo, labels=desklib.LABEL, state="all", since=since):
            found = desklib._TITLE_RE.fullmatch(issue.get("title") or "")
            if found and desklib._ours(issue):
                entries = desklib.artifacts_entries(reader.gh.comments(cfg.org, cfg.control_repo, issue["number"]))
                if entries:
                    pages.append((found.group(1), entries, issue.get("updated_at") or issue.get("created_at")))
        out += callevents.page_events(tenant, pages)
    except (GitHubError, config.ConfigError, OSError) as error:
        reader.warnings.append(f"no call events this tick: {type(error).__name__}")
    return out


def schedules_dir() -> str:
    """This business's schedules/ (a seam for the tests, which use fixtures)."""
    return os.path.join(config.repo_root(), "schedules")


def page_anchors(reader: Reader, schedule_list: list, say=print) -> dict:
    """{job id: its own issue's anchor} for each owners-only job that keeps a
    page: the session its run's grant is on (planner.schedule_anchor, the
    issue here titled with the job's name), which the store then marks the
    owners' (docs/pages.md, "A job's own page"). Each such job says one line,
    its page session or why it has none: an empty answer is never silent,
    since its page is refused until the store knows the session."""
    jobs = [job for job in schedule_list if getattr(job, "page", False) and getattr(job, "audience", "members") == "owners"]
    if not jobs:
        return {}
    cfg, out = reader.cfg, {}
    try:
        repo_id = own_number(reader)
        if not repo_id and ownrepo.at_github():          # on the forge it would be the forge's number
            repo_id = (reader.gh.repo(cfg.org, cfg.control_repo) or {}).get("id")
    except GitHubError as error:
        repo_id, why = None, f"the control repository could not be read ({error.status})"
    else:
        why = "" if repo_id else "the control repository's id is not known"
    for job in jobs:
        if repo_id is None or not repo_id:
            reader.warnings.append(f"the owners-only job {job.id} names no page session this tick: {why}; its page is refused until it does")
            continue
        try:
            issue = runtime.titled_issue(reader.gh, cfg, job.name, "", create=False)
            number = ownissue.number(reader.gh, cfg, job, issue)
        except ownissue.NotOwn as error:
            reader.warnings.append(f"the owners-only job {job.id} names no page session this tick: {error}; its page is refused until it does")
            continue
        except GitHubError as error:
            reader.warnings.append(f"the owners-only job {job.id} names no page session this tick: its issue could not be read ({error.status}); "
                                   "its page is refused until it does")
            continue
        anchor = ghosts.fleet_anchor(repo_id, number)
        if anchor:
            out[job.id] = anchor
            say(f"page_session: {job.id} {anchor}")
            continue
        reader.warnings.append(f"the owners-only job {job.id} names no page session this tick: {missing_issue_why(reader, job.name)}; "
                               "its page is refused until it does")
    return out


def missing_issue_why(reader: Reader, title: str) -> str:
    """Why no issue answers as a job's own (runtime.titled_issue): none with
    exactly its title among the control repository's state issues, or one
    that is not the workflow's (another author)."""
    # A diagnostic never breaks the tick: any failure, or an answer that is not a list, is said as such.
    try:
        label = str(reader.cfg.label("state"))
        labelled = reader.gh.issues(reader.cfg.org, reader.cfg.control_repo, labels=label, state="all")
        if not isinstance(labelled, list):
            return f"could not read the issues: {type(labelled).__name__}"
        same = [i for i in labelled if isinstance(i, dict) and i.get("title") == title]
        if not same:
            return f"no issue titled exactly '{title}' carries the {label} label (the job's first run opens it)"
        authors = sorted({str((i.get("user") or {}).get("login") or "") for i in same})
        return f"its issue '{title}' was not opened by the workflow ({ACTIONS_BOT}) but by {', '.join(authors)[:80]}"
    except GitHubError as error:
        return f"could not read the issues: {error.status}"
    except Exception as error:  # noqa: BLE001 - a diagnostic never breaks the tick
        return f"could not read the issues: {type(error).__name__}"


def catalog(reader: Reader, tenant: str, feed: dict | None, registry, run_comments: list, titles: dict | None = None,
            plan: dict | None = None) -> list:
    """The job catalog (agentlib/schedcatalog.py): every job in schedules/,
    every tick, and the removal of a job that ran in the ledger's window and
    whose file is gone. The store keeps only what changed."""
    cfg = reader.cfg
    try:
        schedule_list = schedules.load_all(schedules_dir())
    except (schedules.ScheduleError, OSError) as error:
        reader.warnings.append(f"the job catalog was not sent this tick: {error}")
        return []
    page_titles = {}
    for job in schedule_list:
        if getattr(job, "page", False):
            try:
                pagefile.load(config.repo_root(), job.id)
            except (pagefile.PageFileError, OSError, ValueError, KeyError):
                continue
            # The page can have a narrower audience than the schedule record.
            page_titles[job.id] = "Dossier"
    events = schedcatalog.catalog_events(tenant, ghosts.tenant_slug(cfg.business), schedule_list, feed, registry, cfg.timezone,
                                         cfg.limit("schedule_window_hours"), reader.now, cfg.schedule_model, cfg=cfg,
                                         titles=titles, page_titles=page_titles, page_anchors=page_anchors(reader, schedule_list),
                                         plan=plan, warnings=reader.warnings)
    return events + schedcatalog.removed_events(tenant, schedcatalog.ran_ids(run_comments, ACTIONS_BOT), schedule_list, reader.now)


def tick_by() -> str:
    """This tick's input `by` (the heartbeat's word), from the run's own
    event file: `heartbeat`, `bell`, `review`, `work`, or "" (a word compared with fixed words)."""
    try:
        with open(os.environ.get("GITHUB_EVENT_PATH", ""), encoding="utf-8") as handle:
            value = (json.load(handle).get("inputs") or {}).get("by")
    except (OSError, ValueError, AttributeError):
        return ""
    return value if value in ("heartbeat", "bell", "review", "work") else ""


def doctor_state(reader: Reader) -> dict | None:
    """The shift doctor's saved state (its issue's state block), read once a
    tick: None when it cannot be read (a warning) or there is none."""
    if not hasattr(reader, "_doctor_state"):
        try:
            held = runtime.titled_issue(reader.gh, reader.cfg, "Shift doctor", "", create=False)
            reader._doctor_state = doctor_mod.read_state((held or {}).get("body") or "") if held else None
        except GitHubError as error:
            reader.warnings.append(f"the shift doctor's state could not be read for the store ({error.status})")
            reader._doctor_state = None
    return reader._doctor_state


def wake_events(reader: Reader, tenant: str) -> list:
    """Every trigger's definition; the heartbeat's beats; what the shift
    doctor filed and re-ran. A read that fails is a warning; the rest still
    goes. (Each tick's own firing is `firing_events`, from that tick's run.)"""
    gh, cfg, now = reader.gh, reader.cfg, reader.now
    try:
        jobs = schedules.load_all(schedules_dir())
    except (schedules.ScheduleError, OSError):
        jobs = []
    events = wakes.definition_events(tenant, now, [j.id for j in jobs if j.kind == "wrapup"])
    try:
        events += wakes.heartbeat_events(tenant, gh.workflow_runs(reader.org, reader.control, workflow="heartbeat.yml"), now)
    except GitHubError as error:
        reader.warnings.append(f"the heartbeat's runs could not be read for the store ({error.status})")
    since = markers.iso(now - timedelta(days=wakes.LOOKBACK_DAYS))
    for job in (j for j in jobs if j.kind == "doctor"):
        try:
            digests = gh.issues(reader.org, reader.control, labels=f"schedule:{job.id}", state="all", since=since)
            mine = [d for d in digests if (d.get("user") or {}).get("login") == ACTIONS_BOT]
            state = doctor_state(reader) if job.id == "shift-doctor" else None
        except GitHubError as error:
            reader.warnings.append(f"what {job.id} filed could not be read for the store ({error.status})")
            continue
        events += wakes.doctor_events(tenant, mine, state, now, doctor_mod.recent_preempted)
    return events


def fleet_events_of(reader: Reader, tenant: str, tick) -> list:
    """A tick's fleet reading (`fleet.tick`), with each runner set's size
    from the shift doctor's state, and one not-ok reading for each tick
    before it that failed and kept nothing."""
    out = []
    for run in getattr(tick, "failed_before", []) or []:
        out += storesources.failed_tick_events(tenant, run)
    return out + storesources.fleet_events(tenant, tick.id, tick.at, tick.plan, tick.act, doctor_state(reader))


def firing_events(tenant: str, run: dict, by: str) -> list:
    """A tick's own firing (and the doorbell's, when it rang for it), from
    GitHub's record of the tick's run and the word its input `by` had. The
    first, `wakes/tick/<run id>`, is the tick's marker: the store's cursor."""
    by_word = wakes.by_of(str(run.get("event") or ""), by if by in BYS else "", str((run.get("actor") or {}).get("login") or ""),
                          str((run.get("triggering_actor") or run.get("actor") or {}).get("login") or ""))
    return wakes.tick_events(tenant, int(run["id"]), run.get("run_started_at") or run.get("created_at"), by_word)


def marker_key(run_id: int) -> str:
    return f"wakes/tick/{int(run_id)}"


MAX_INDEX_BYTES = 8 * 1024 * 1024
# How far ahead the business's own calendar reaches on the store's calendar.
CALENDAR_DAYS = 14


def tracker_events(broker: str, cfg, tenant: str, now, warnings: list, ask=None, cards=None, refs=None, coming=None, decided=None) -> list:
    """The tracker (agentlib/trackerindex.py): each configured tracker's
    index from the account broker (metadata only), every tick, as
    `tracker.*` events. The store keeps only what changed. Anything that
    goes wrong is a warning: the rest of the session step goes on."""
    events = []
    try:
        registry = ghosts.load()
        known = registry.known
    except (config.ConfigError, OSError, ValueError):
        known = lambda ghost: False  # noqa: E731  (no index: every ghost is "any ghost")
    word = trackerindex.pass_word(runtime.env("GITHUB_RUN_ID"), now)
    for kind, projects in trackerindex.projects_of(cfg):
        try:
            document = ((ask or index_of)(broker, kind, projects, trackerindex.policy_of(cfg)) if kind == "linear"
                        else (ask or index_of)(broker, kind, projects))
        except NotSent as error:
            warnings.append(f"the {kind} index was not sent this tick: {error}")
            continue
        if document is None:
            continue
        events += trackerindex.index_events(tenant, kind, document, word, cfg.timezone, now, known, cards=cards, refs=refs, coming=(coming or {}).get(kind), decided=(decided or {}).get(kind),
                                            urls={"linear": cfg.linear.item_url} if getattr(cfg, "linear", None) else None)
    return events


def calendar_events(broker: str, tenant: str, now, warnings: list, ask=None) -> list:
    """The business's own calendar (agentlib/calendarfeed.py): the events of
    the Google calendars it marked shareable, from the account broker, every
    tick, as one `calendar.synced` event. A business without Google (404)
    sends nothing; anything else that goes wrong is a warning."""
    try:
        answer = (ask or calendar_of)(broker)
    except NotSent as error:
        warnings.append(f"the business's calendar was not sent this tick: {error}")
        return []
    if answer is None:
        return []
    return calendarfeed.events_of(tenant, answer, trackerindex.pass_word(runtime.env("GITHUB_RUN_ID"), now), now)


def calendar_of(broker: str) -> dict | None:
    """`POST /v1/google/calendar` with a fresh identity token: the shareable
    calendars' next 14 days, or None when the business has no Google (404)."""
    identity = fresh_identity(broker)
    request = urllib.request.Request(f"{broker}/v1/google/calendar", data=json.dumps({"schema": 1, "days": CALENDAR_DAYS}).encode("ascii"), method="POST",
                                     headers={"Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-session-tick"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=MAX_INDEX_BYTES, timeout=60)
    except OSError as error:
        raise NotSent(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
    if status == 404:
        return None
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1:
        reason = (answer or {}).get("reason") if isinstance(answer, dict) else None
        raise NotSent("the Google connection needs signing in again" if reason == "consent_needed" else
                      {403: "the account broker refused this job's identity", 502: "Google did not answer as the broker expected"}.get(
                          status, f"the account broker answered {status}"))
    return answer


STEERS_PER_CALL = 20


def fresh_identity(broker: str) -> str:
    """A new identity token for the broker (it takes each once)."""
    try:
        return brokerclient.identity_token(broker)
    except brokerclient.NoToken as error:
        raise NotSent(str(error)) from None


def index_of(broker: str, kind: str, projects: tuple, policy: dict | None = None) -> dict | None:
    """`POST /v1/<kind>/index` with a fresh identity token: the tracker's
    metadata, or None when this broker has no index (older image, 404).
    Linear's carries the privacy rule it is read under (`policy`)."""
    identity = fresh_identity(broker)
    body = {"projects": list(projects), **({"policy": policy} if policy is not None else {})}
    request = urllib.request.Request(f"{broker}/v1/{kind}/index", data=json.dumps(body).encode("ascii"), method="POST",
                                     headers={"Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-session-tick"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=MAX_INDEX_BYTES, timeout=90)
    except OSError as error:
        raise NotSent(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
    if status == 404:
        return None
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1:
        raise NotSent({403: "the account broker refused this job's identity", 502: f"{kind} did not answer as the broker expected"}.get(
            status, f"the account broker answered {status}"))
    return answer


# Keys added after stores were running (docs/schedules.md, "Claude, in
# order"): a store from before them refuses a record that has them
# (`…key_not_allowed:<key>`), so such a record is sent once more without them.
# The Schedules screen's keys of a job's record (docs/sessions.md, "The Schedules screen").
SCREEN_KEYS = ("effective_at", "purpose", "category", "skip_unchanged", "quiet_hours", "runner", "note", "template", "last_run.started_by", "last_run.duration_s",
               # A late run of a missed slot (docs/schedules.md, "When a job is due").
               "last_run.late",
               # The job's own screen (docs/sessions.md, "Schedules"): its page, what a run filed, its plan.
               "page", "page_title", "last_run.filed", "last_run.plan",
               # Why the last run failed, and which of its jobs (agentlib/runreason.py).
               "last_run.reason", "last_run.failed_step")
NEWER_KEYS = {"attempt.started": ("family", "writer"), "attempt.finished": ("handoff",), "review.verdict": ("model",), "account.usage": ("scheduled_pct", "coding_pct", "five_hour_pct", "five_hour_resets_at", "five_hour_as_of"),
              "schedule.changed": ("last_run.wrote", "last_run.for", "last_run.failures") + SCREEN_KEYS,
              "schedule.registered": ("last_run.wrote", "last_run.for", "last_run.failures") + SCREEN_KEYS,
              # The owner's card words (docs/sessions.md, "Cards"): the card arrives by itself once the store is pinned.
              # The day it was filed: every ticket has one, so it alone is left out when it alone is refused (`older_store_copy`).
              "tracker.item": ("card", "filed"),
              # What comes next and why (docs/lead.md, "Which ticket is next"): the Command Center's list takes the tick's order once the store is pinned.
              "tracker.synced": ("next", "decided"),
              # Why a card waits (docs/sessions.md, "Why it waits"): the card says it by itself once the store is pinned.
              "state.changed": ("held",),
              # Why the system starts fewer tickets of its own (docs/lead.md, "The limits on self-starts"): the fleet's row says it once the store is pinned.
              # What the Lead may move now (docs/sessions.md, "VECTOR's rounds"): VECTOR's rounds read it once the store is pinned.
              "fleet.tick": ("self_starts", "lead_may")}


def older_store_copy(event: dict, reason: str) -> dict | None:
    """The same record without the keys an older store refused, keyed by what
    is left; None when that is not why it was refused, or nothing is left out."""
    newer = NEWER_KEYS.get(event.get("type"))
    # A held class newer than the store (`payload.held.class_not_known`): the card's change still goes, without why it waits.
    unknown_class = event.get("type") == "state.changed" and str(reason).endswith("held.class_not_known")
    if not newer or not ("key_not_allowed:" in str(reason) or unknown_class):
        return None
    if (event.get("payload") or {}).get("audience") == "owners" or (event.get("payload") or {}).get("keep_days"):
        # An owners-only job is never sent without its audience: a store from
        # before it would show the job to members (docs/schedules.md, "Owners only").
        # Its page session and planning timestamp can be omitted while the store catches up.
        optional = str(reason).rsplit(":", 1)[-1]
        if optional in ("page_session", "effective_at") and optional in event["payload"]:
            payload = {k: v for k, v in event["payload"].items() if k != optional}
            prefix = str(event["source"]["key"]).rsplit("/", 1)[0]
            return dict(event, payload=payload, source=dict(event["source"], key=f"{prefix}/{schedcatalog._digest(payload)}"))
        return None
    payload = json.loads(json.dumps(event.get("payload") or {}))
    if event.get("type") == "tracker.item" and str(reason).endswith("key_not_allowed:filed"):
        newer = ("filed",)                       # the store takes the card's words: they stay
    if event.get("type") == "fleet.tick" and str(reason).endswith("key_not_allowed:lead_may"):
        newer = ("lead_may",)                    # and the sentence it knows
    for key in newer:
        where, _, inner = key.partition(".")
        if inner:
            if isinstance(payload.get(where), dict):
                payload[where].pop(inner, None)
        else:
            payload.pop(where, None)
    if payload == event.get("payload"):
        return None
    # The same digest the record's own key uses (a tracker's leaves its pass out).
    digest = trackerindex._digest(payload) if str(event.get("type")).startswith("tracker.") else hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()
    if event.get("type") in ("attempt.started", "fleet.tick"):
        # Its key names its ledger line (or its tick), not its content: it stays.
        return dict(event, payload=payload)
    if event.get("type") == "tracker.synced":
        # A pass's own key has its pass in it (trackerindex.py): the same key pass after pass is refused in the end.
        digest = hashlib.sha256((str(payload.get("pass") or "") + digest).encode("utf-8")).hexdigest()
    prefix = str(event["source"]["key"]).rsplit("/", 1)[0]
    return dict(event, payload=payload, source=dict(event["source"], key=f"{prefix}/{digest}"))


# A session's origin in a founders' call (docs/sessions.md, "Where work came
# from"): a store from before it refuses the session's `origin_ref`
# (`session_not_an_object`) and the origin `call` (`origin_not_known`), so
# such a record is sent once more as it was before: the tracker's origin,
# no reference. The store fills them in on the session's next record once it
# is pinned.
OLDER_SESSION_REASONS = ("session_not_an_object", "origin_not_known")


def older_session_copy(event: dict, reason: str) -> dict | None:
    """The same record with its session as an older store takes it; None
    when that is not why it was refused, or nothing in it is newer. The key
    stays: the payload is the same, and the refused record was not kept."""
    session = event.get("session") if isinstance(event.get("session"), dict) else {}
    if not (session.get("origin_ref") or session.get("origin") == "call") or not any(r in str(reason) for r in OLDER_SESSION_REASONS):
        return None
    older = {key: value for key, value in session.items() if key != "origin_ref"}
    if older.get("origin") == "call":
        if str(older.get("anchor") or "").startswith("plane:"):
            older["origin"] = "plane"
        else:
            older.pop("origin")
    return dict(event, session=older)


# The most keys one question of the store carries (the broker's and the
# store's MAX_HELD_KEYS); a tick asks again for the rest.
HELD_KEYS_PER_ASK = 2000


def heldless(event: dict) -> bool:
    """A ledger line the store may be asked about, and left out once it
    holds it: its key is its comment's own id, so the line never changes.
    Not a record whose session names the call it came from (the store links
    that on a resend, docs/sessions.md "Where work came from"), and not a
    request (its resend says the request's id back)."""
    source = event.get("source") if isinstance(event.get("source"), dict) else {}
    session = event.get("session") if isinstance(event.get("session"), dict) else {}
    return source.get("adapter") == "gh-ledger" and not session.get("origin_ref") and event.get("type") != "request.opened"


# A question of which keys the store holds that got no answer is asked
# again after these waits (seconds) before the run gives up on it: without
# the answer the run falls back to the slow way (the newest tick only, every
# ledger line checked against GitHub again: minutes, run 46703130550).
HELD_RETRY_WAITS = (2, 5, 10)
# A batch the store could not take (502, 503) goes again after each of these: an event that runs out of the database's time is
# set aside at its third try (sessions/aside.py), and the tick goes on. For at most STORE_RETRY_SECONDS of a run: a store that is
# away altogether must not use up the run's time.
STORE_RETRY_WAITS = (5, 15)
STORE_RETRY_SECONDS = 240
_sleep = time.sleep
_clock = time.monotonic
_retried = {"seconds": 0.0}            # this run's time on batches the store could not take (`send`)


def held_keys(broker: str, adapter: str, keys: list, waits: tuple = HELD_RETRY_WAITS) -> tuple[set | None, str]:
    """Which of these keys of one adapter the session store holds (POST
    /v1/sessions/held, docs/sessions.md "Held lines"): (the set, ""), or
    (None, why) when the question could not be asked or answered (an older
    broker or store, no answer). No answer at all (no identity token from
    GitHub, the broker not reached) or the store away (502, 503) is asked
    again after each of HELD_RETRY_WAITS; an answer that says the broker or
    the store is older is final."""
    held: set = set()
    keys = sorted(set(keys))
    for start in range(0, len(keys), HELD_KEYS_PER_ASK):
        body = json.dumps({"adapter": adapter, "keys": keys[start:start + HELD_KEYS_PER_ASK]}, separators=(",", ":")).encode("ascii")
        pause = list(waits)
        while True:
            try:
                request = urllib.request.Request(f"{broker}/v1/sessions/held", data=body, method="POST", headers={
                    "Authorization": f"Bearer {fresh_identity(broker)}", "Content-Type": "application/json", "Accept": "application/json",
                    "User-Agent": "agent-session-tick"})
                status, answer = brokerclient.answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=60)
                why = "" if status not in (502, 503) else f"the session store did not answer ({status})"
            except NotSent as error:
                status, answer, why = 0, {}, f"no identity token for the account broker ({prompts.one_line(str(error), 120)})"
            except OSError as error:
                status, answer, why = 0, {}, f"the account broker did not answer which lines it holds ({type(error).__name__})"
            if not why:
                break
            if not pause:
                return None, why
            print(f"Which keys the session store holds: {why}; asking again.", flush=True)
            _sleep(pause.pop(0))
        found = answer.get("held") if status == 200 and isinstance(answer, dict) else None
        if not isinstance(found, list):
            return None, (f"the account broker or the session store is older than this tick (held: {status})" if status in OLDER_BROKER
                          else f"the account broker or the session store refused the question (held: {status})")
        held.update(k for k in found if isinstance(k, str))
    return held, ""


def not_held(broker: str, events: list) -> tuple[list, int, str]:
    """The events less the ledger lines the session store holds already
    (POST /v1/sessions/held, docs/sessions.md "Held lines"), how many were
    left out, and why none were when the question could not be asked (an
    older broker or store: everything is sent, as before)."""
    keys = sorted({e["source"]["key"] for e in events if heldless(e)})
    if not keys:
        return events, 0, ""
    held, why = held_keys(broker, "gh-ledger", keys)
    if held is None:
        return events, 0, why
    kept = [e for e in events if not (heldless(e) and e["source"]["key"] in held)]
    return kept, len(events) - len(kept), ""


TAKEN = ("appended", "duplicate", "unchanged")       # a receipt's words for a record the store has (sessions/sessions.py `append`)


def not_whole(synced: dict) -> dict:
    """A pass's closing record when the store did not take one of its entries: the store then removes nothing for it, as it
    would every entry the pass did not reach it with."""
    payload = {**synced["payload"], "complete": False}
    digest = hashlib.sha256((str(payload.get("pass") or "") + trackerindex._digest(payload)).encode("utf-8")).hexdigest()
    return dict(synced, payload=payload, source=dict(synced["source"], key=str(synced["source"]["key"]).rsplit("/", 1)[0] + "/" + digest))


# What this run says of itself with every batch (`left_out_words`): the broker tells the shift doctor.
_saying = {"left_out": ""}


def send(broker: str, events: list, again: int = 2, short: set | None = None) -> dict:
    """The batches, each with a fresh identity token. Counts of the
    receipts' statuses; NotSent at the first batch that did not get through.
    A record an older store refused for a newer key goes once more without it
    (one line says so). A tracker's closing records go after everything else, what is sent again included, and close no pass as
    whole that the store did not take whole (`short`: those projects' anchors)."""
    if short is None:
        short = set()
        closing = [e for e in events if e.get("type") == "tracker.synced"]
        if closing:
            counts = send(broker, [e for e in events if e.get("type") != "tracker.synced"], again, short)
            return _add(counts, send(broker, [not_whole(e) if (e.get("session") or {}).get("anchor") in short else e for e in closing], again, short))
    counts: dict = {}
    retry: list = []
    dropped: set = set()
    for batch in sessions.batches(events):
        payload = json.dumps({"schema": 1, "events": batch}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        waits = list(STORE_RETRY_WAITS)
        while True:
            began = _clock()
            identity = fresh_identity(broker)
            request = urllib.request.Request(f"{broker}/v1/sessions/events", data=payload, method="POST", headers={
                "Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-session-tick",
                **({"Session-Left-Out": _saying["left_out"]} if _saying["left_out"] else {})})
            try:
                status, answer = brokerclient.answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=60)
            except OSError as error:
                raise NotSent(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
            if status not in (502, 503):
                break
            _retried["seconds"] += _clock() - began
            if not waits or _retried["seconds"] >= STORE_RETRY_SECONDS:
                break
            print(f"The session store could not take a batch ({status}): sending it again.", flush=True)
            pause = waits.pop(0)
            _retried["seconds"] += pause
            _sleep(pause)
        if status in OLDER_BROKER:
            raise NotSent("the account broker has no session store relay (404): it is older than this workflow, or the lab has not set its "
                          "session store address yet (helm/agent-broker `sessions`)")
        if status not in (200, 409):
            reasons = {403: "the account broker refused this job's identity", 400: "the account broker or the store did not take the batch",
                       502: "the session store did not answer as the broker expected", 503: "the session store, or its writer token, is not there right now"}
            raise NotSent(reasons.get(status, f"the account broker answered {status}"))
        receipts = answer.get("receipts") or []
        # Taken is what a receipt says was taken: one missing, or in words this tick doesn't know, is an entry the store may not have.
        taken = [isinstance(r, dict) and r.get("status") in TAKEN for r in receipts] if len(receipts) == len(batch) else [False] * len(batch)
        lost = {n for n, ok in enumerate(taken) if not ok and str(batch[n].get("type")).startswith("tracker.")}
        for n, receipt in enumerate(receipts[:len(batch)]):
            kind = str((receipt or {}).get("status") or "unknown")[:20] if isinstance(receipt, dict) else "unknown"
            older = ((older_session_copy(batch[n], receipt.get("reason")) or older_store_copy(batch[n], receipt.get("reason")))
                     if again and kind == "refused" and len(receipts) == len(batch) else None)
            if older is not None:
                if older.get("session") != batch[n].get("session"):
                    dropped.add("the call its work came from")
                else:
                    dropped.update(k for k in NEWER_KEYS.get(older["type"], ()) if older["type"] != "tracker.item" or k in batch[n]["payload"] and k not in older["payload"])
                retry.append(older)
                lost.discard(n)          # its own receipt says
                continue
            if kind == "refused" and batch[n].get("type") in ("keeper.waiting", "keeper.carried", "keeper.notice") \
                    and str(receipt.get("reason") or "").startswith(sessions.WAITING_OLDER_STORE):
                kind = "waits_for_store"            # a store from before `keeper.waiting`: it comes once the store is pinned
            elif (kind == "refused" and batch[n].get("type") == "ref.added" and (batch[n].get("payload") or {}).get("provider") == "linear"
                  and str(receipt.get("reason")) == "ref_provider_not_known"):
                kind = "waits_for_store"            # a store from before `linear` refs: it comes once the store is pinned
            elif kind == "conflict" and batch[n].get("type") == sessions.NOTICE_TYPE and str(receipt.get("reason")) == "same_key_other_content":
                kind = "notices told already"       # the day's first notice stands (untold): final, never a warning
            elif kind == "refused" and batch[n].get("type") == "fleet.tick" and str(receipt.get("reason")) == "type_not_known":
                kind = "waits_for_store"            # a store from before the fleet row: it comes once the store is pinned
            elif kind == "refused" and batch[n].get("type") in callevents.TYPES and str(receipt.get("reason")) in callevents.OLDER_STORE_REASONS:
                # A store from before calls (migration 025): they come by
                # themselves once it is pinned; not a refusal to warn about.
                kind = "waits_for_store"
            counts[kind] = counts.get(kind, 0) + 1
            if (kind == "refused" and str(receipt.get("reason") or "").startswith("payload_key_not_allowed")
                    and (batch[n].get("source") or {}).get("adapter") == schedcatalog.ADAPTER):
                counts.setdefault("again", []).append(batch[n])
            if kind in ("refused", "conflict"):
                reason = prompts.one_line(str(receipt.get("reason") or ""), 80)
                counts.setdefault("reasons", {})
                counts["reasons"][reason] = counts["reasons"].get(reason, 0) + 1
        short.update((batch[n].get("session") or {}).get("anchor") for n in lost)
    if retry:
        print(f"The session store is older than this tick: {len(retry)} record(s) sent again without {', '.join(sorted(dropped))}; "
              "they carry it by themselves once the store is pinned.")
        counts = _add(counts, send(broker, retry, again - 1, short))
    return counts


def steers_of(ctx: sessions.Context, comments: list) -> list:
    """The plan's allowed actors' comments (feed.py `steer_of`), each for its
    ticket's session, keyed by the repository's number, the comment's id and
    its text's digest (an edited comment is a new steer)."""
    out = []
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        anchor = ctx.anchor(comment.get("repo"), comment.get("issue"))
        rid = ctx.repo_ids.get(comment.get("repo"))
        if not anchor or not rid or not isinstance(comment.get("id"), int) or not isinstance(comment.get("digest"), str):
            continue
        out.append({"key": f"gh/{int(rid)}/{comment['id']}/{comment['digest']}", "anchor": anchor, "author": comment.get("author"),
                    "text": comment.get("text")})
    return out


def send_steers(broker: str, steers: list, warnings: list) -> dict:
    """Comments that steer (docs/sessions.md): through the broker's
    `/v1/sessions/steers`, 20 at a time, each with a fresh identity token.
    The store keeps each key once, so the same ones go every tick while they
    are in the window. Counts; a call that fails is a warning."""
    counts: dict = {}
    for start in range(0, len(steers), STEERS_PER_CALL):
        batch = steers[start:start + STEERS_PER_CALL]
        payload = json.dumps({"steers": batch}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        try:
            identity = fresh_identity(broker)
        except NotSent as error:
            warnings.append(f"comments that steer were not sent: {error}")
            break
        request = urllib.request.Request(f"{broker}/v1/sessions/steers", data=payload, method="POST", headers={
            "Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-session-tick"})
        try:
            status, answer = brokerclient.answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=60)
        except OSError as error:
            warnings.append(f"comments that steer were not sent: the account broker did not answer ({type(error).__name__})")
            break
        if status != 200:
            warnings.append(f"comments that steer were not sent: the account broker answered {status}"
                            + (" (it is older than this workflow)" if status in OLDER_BROKER else ""))
            break
        for result in answer.get("results") or []:
            word = str((result or {}).get("result") or "unknown")[:20] if isinstance(result, dict) else "unknown"
            counts[word] = counts.get(word, 0) + 1
    return counts


def job_posts_of(reader, tenant: str, events: list) -> list:
    """The jobs channel's posts for this tick's catalog (agentlib/jobposts.py):
    each recent run once, a doctor only when it found something. A digest's
    TL;DR is read from its issue; one that cannot be read says "nothing new"
    and is a warning on the run (control#5751). A digest that asked for acts for its run has the run's lines in the
    Acts ledger read (what the tick wrote down and sent), and its comments
    for what each made and cost (the Status step's note, github-actions[bot]'s
    alone). A read that fails is a warning and counts as nothing there yet:
    the run waits, then is posted without."""
    catalog_events = [e for e in events if e.get("type") in ("schedule.registered", "schedule.changed")
                      and (e.get("source") or {}).get("adapter") == schedcatalog.ADAPTER]
    try:
        loaded = schedules.load_all(schedules_dir())
    except (schedules.ScheduleError, OSError):
        loaded = []
    pages_of = {s.id for s in loaded if getattr(s, "page", False)}
    # A design pick's post carries the pictures of the set it picked (control#6185): the job's `option_sets` folder in the
    # control repository's tree, read at most once a tick and only when a digest names a set.
    roots = {s.id: s.option_sets for s in loaded if getattr(s, "option_sets", "")}
    tree: list = []

    def read_pictures(job: str, set_id: str) -> list:
        if job not in roots:
            return []
        if not tree:
            try:
                tree.append(reader.gh.tree_paths(reader.org, reader.control, reader.branch))
            except (GitHubError, OSError) as error:
                reader.warnings.append(f"the option sets could not be listed for the jobs channel "
                                       f"({getattr(error, 'status', None) or type(error).__name__}); a design pick's post goes without its pictures")
                tree.append([])
        return optionsets.set_pictures(tree[0], roots[job], set_id)

    def read_digest(number: int) -> str | None:
        try:
            return (reader.gh.issue(reader.org, reader.control, number) or {}).get("body")
        except (GitHubError, OSError) as error:
            reader.warnings.append(f"digest #{int(number)} could not be read for the jobs channel "
                                   f"({getattr(error, 'status', None) or type(error).__name__}); its run is posted as nothing new, "
                                   f"without what its acts made and cost")
            return None

    def read_acts(number: int) -> list | None:
        try:
            return actrequests.made_results(reader.gh.comments(reader.org, reader.control, number), ACTIONS_BOT)
        except (GitHubError, OSError) as error:
            reader.warnings.append(f"what digest #{int(number)}'s acts made and cost could not be read for the jobs channel "
                                   f"({getattr(error, 'status', None) or type(error).__name__}); its run waits, then is posted without")
            return None

    def read_ledger() -> list:
        return actrequests.lines(reader.comments(actrequests.TITLE, actrequests.MONTHS), ACTIONS_BOT)

    def refresh_ledger() -> list:
        return actrequests.lines(reader.comments(actrequests.TITLE, actrequests.MONTHS, fresh=True), ACTIONS_BOT)

    return jobposts.posts_of(tenant, catalog_events, pages_of, read_digest, reader.now, read_acts, read_ledger, refresh_ledger, read_pictures)


def send_job_posts(broker: str, posts: list, warnings: list) -> dict:
    """Through the broker's `/v1/sessions/job-posts`, in one call, with a
    fresh identity token. The store keeps each run's post once. Counts; a
    call that fails is a warning."""
    if not posts:
        return {}
    route, failed = "/v1/sessions/job-posts", "the jobs channel was not posted"
    posts = whole.first("the jobs channel's posts of a tick", posts, 60)
    refused: list = []
    said: list = []
    counts = send_batch(broker, route, {"schema": 1, "posts": posts}, failed, said, refused)
    if refused and any(post.get("attachments") for post in posts):
        # A store from before control#6185 refuses the whole batch for one post's pictures: the posts go without them.
        said = []
        plain = [{k: v for k, v in post.items() if k != "attachments"} for post in posts]
        counts = send_batch(broker, route, {"schema": 1, "posts": plain}, failed, said)
        if counts:
            said.append("a design pick's pictures were left off its post: the session store does not take them yet")
    warnings.extend(said)
    return counts


def send_work_posts(broker: str, posts: list, warnings: list) -> dict:
    """The ghosts' work in the line channels (agentlib/workposts.py), through
    the broker's `/v1/sessions/work-posts`, in as many calls as they need.
    The store keeps each post's key once and caps a ticket's posts an hour."""
    return send_all(broker, "/v1/sessions/work-posts", [{"schema": 1, "posts": part} for part in whole.batches(posts, workposts.MAX_POSTS, workposts.MAX_POSTS_BYTES)],
                    "the ghosts' work was not posted in the channels", warnings)


def send_links(broker: str, links: list, warnings: list) -> dict:
    """The links the tick knows (agentlib/ticklinks.py), through the broker's
    `/v1/sessions/links`, in as many calls as they need. The store keeps
    each once."""
    return send_all(broker, "/v1/sessions/links", [{"schema": 1, "links": part} for part in whole.batches(links, ticklinks.MAX_LINKS)], "the links were not sent", warnings)


def send_edges(broker: str, complete: list, edges: list, warnings: list) -> dict:
    """The cards' edges (docs/sessions.md, "Card edges"), through the
    broker's `/v1/sessions/edges`, each card whole in one call."""
    return send_all(broker, "/v1/sessions/edges", [{"schema": 1, "complete": cards, "edges": part} for cards, part in workposts.edge_batches(complete, edges)],
                    "the cards' edges were not sent", warnings)


def send_all(broker: str, route: str, bodies: list, failed: str, warnings: list) -> dict:
    """Every batch, in order: the counts together. One that is refused does
    not hold back the others; a broker that does not take calls ends the
    round, and all of them go again next tick."""
    counts: dict = {}
    for n, body in enumerate(bodies, 1):
        before, refused = len(warnings), []
        for word, count in send_batch(broker, route, body, failed, warnings, refused).items():
            counts[word] = counts.get(word, 0) + count
        if len(warnings) > before:
            if len(bodies) > 1:
                warnings[-1] += f" (part {n} of {len(bodies)}{'' if refused else '; the rest waits for the next tick'})"
            if not refused:
                break
    return counts


def send_batch(broker: str, route: str, body: dict, failed: str, warnings: list, refused: list | None = None) -> dict:
    """One batch to the broker's `route` with a fresh identity token: counts
    of the store's results; a call that fails is a warning (`failed`: what
    did not happen, in words). `refused` is told of a call that was answered
    with a no to this batch (4xx), so another may still go."""
    payload = json.dumps(body, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    try:
        identity = fresh_identity(broker)
    except NotSent as error:
        warnings.append(f"{failed}: {error}")
        return {}
    request = urllib.request.Request(f"{broker}{route}", data=payload, method="POST", headers={
        "Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-session-tick"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=60)
    except OSError as error:
        warnings.append(f"{failed}: the account broker did not answer ({type(error).__name__})")
        return {}
    if status != 200:
        if refused is not None and 400 <= status < 500 and status not in OLDER_BROKER:
            refused.append(status)
        warnings.append(f"{failed}: the account broker answered {status}" + (" (it is older than this workflow)" if status in OLDER_BROKER else "")
                        + (" (the session store is older than this workflow)" if status == 502 else ""))
        return {}
    counts: dict = {}
    for result in answer.get("results") or []:
        word = str((result or {}).get("result") or "unknown")[:20] if isinstance(result, dict) else "unknown"
        counts[word] = counts.get(word, 0) + 1
    return counts


# A step's diff (docs/sessions.md, "A step's diff"): at most this many new pull
# requests' diffs a tick, each read once (the store says which openings it holds already).
MAX_DIFFS_A_TICK = 8
# The broker and the store each take a body of at most 4 MiB on this route: more goes in several.
MAX_DIFFS_BODY = 4_000_000
# On GitHub this job holds its own workflow's token, which reads only this repository's commits: any other pull request
# would be a refusal and a warning. So pull requests are read by a run on the lab's forge alone, once its client can.
NO_CLIENT = "a run on the lab's forge has no client yet that reads them"


def diff_source(event: dict) -> dict:
    """Which step a diff is of. An event's own source may carry its page's `url` too, and the store refused the whole
    body for it: from the feature's first day no diff arrived (2026-12-24)."""
    return {name: event["source"][name] for name in ("adapter", "key")}


def attach_diffs(reader: Reader, broker: str, events: list) -> tuple[list, list]:
    """Each new `pr.opened` (one the store does not hold yet) with its
    `diff_summary`, and the diffs to send after the events, read from the
    pull request's files on GitHub (agentlib/stepdiff.py); a public
    repository's through the public guard. With no answer on which openings
    the store holds, or a pull request that cannot be read, nothing is added
    (the event goes as before). On GitHub no pull request is read,
    and only this repository's verdicts get their round's diff."""
    if not reader.forge:
        return events, round_diffs(reader, broker, events, MAX_DIFFS_A_TICK, only=reader.control)
    openings = [e for e in events if e.get("type") == "pr.opened" and (e.get("source") or {}).get("adapter") == "gh-pr"]
    held, why = held_keys(broker, "gh-pr", [e["source"]["key"] for e in openings]) if openings else (set(), "")
    if held is None:
        print(f"Diffs: none this tick ({why}).")
        return events, []
    diffs = []
    for event in [e for e in openings if e["source"]["key"] not in held][:MAX_DIFFS_A_TICK]:
        payload = event.get("payload") or {}
        repo, number = payload.get("repo"), payload.get("pr")
        if not isinstance(repo, str) or not isinstance(number, int):
            continue
        try:
            pull = reader.gh.pull(reader.org, repo, number) or {}
            files = reader.gh.pull_files(reader.org, repo, number, max_pages=4)
        except Exception as error:  # noqa: BLE001 - a diff is a display: it never stops the tick
            if getattr(error, "status", None) == 0:         # NoGitHub: every other one would say the same
                print(f"Diffs: none this tick ({NO_CLIENT}).")
                return events, []
            reader.warnings.append(f"the diff of {repo}#{number} was not read ({getattr(error, 'status', type(error).__name__)})")
            continue
        public = not ((pull.get("base") or {}).get("repo") or {}).get("private", True)
        guard = (lambda text: bool(publicguard.find(reader.cfg, text))) if public else None
        record, summary = stepdiff.from_pull(reader.org, repo, number, pull, files, guard=guard)
        payload["diff_summary"] = summary
        diffs.append({"source": diff_source(event), "record": record})
    room = MAX_DIFFS_A_TICK - len(diffs)
    if room > 0:
        diffs += round_diffs(reader, broker, events, room)
    return events, diffs


def round_diffs(reader: Reader, broker: str, events: list, room: int, only: str = "") -> list:
    """Each new gate verdict's diff: what its commit changed since the commit
    the gate saw before on the same ticket (or, for its first review, since
    the default branch it was reviewed against), from GitHub's compare; the
    verdict gets `diff_summary` (per round). `only`: of this repository alone."""
    verdicts = [e for e in events if e.get("type") == "review.verdict" and (e.get("payload") or {}).get("reviewer") == "gate"
                and re.fullmatch(r"[0-9a-f]{40}", str((e.get("payload") or {}).get("sha") or ""))
                and (not only or e["payload"].get("repo") == only)]
    if not verdicts:
        return []
    held, why = held_keys(broker, "gh-ledger", [e["source"]["key"] for e in verdicts])
    if held is None:
        print(f"Round diffs: none this tick ({why}).")
        return []
    out, seen = [], {}
    for event in sorted(verdicts, key=lambda e: e["occurred_at"]):
        payload, anchor = event["payload"], event["session"]["anchor"]
        before, seen[anchor] = seen.get(anchor), payload["sha"]
        if event["source"]["key"] in held or len(out) >= room:
            continue
        base = before or payload.get("base")
        repo = payload.get("repo")
        if not isinstance(repo, str) or not re.fullmatch(r"[0-9a-f]{40}", str(base or "")) or base == payload["sha"]:
            continue
        try:
            compared = reader.gh.get(f"repos/{reader.org}/{repo}/compare/{base}...{payload['sha']}") or {}
            public = not (reader.gh.repo(reader.org, repo) or {}).get("private", True)
        except Exception as error:  # noqa: BLE001 - a diff is a display: it never stops the tick
            if getattr(error, "status", None) == 0:
                print(f"Round diffs: none this tick ({NO_CLIENT}).")
                break
            reader.warnings.append(f"the round diff of {repo} at {payload['sha'][:12]} was not read ({getattr(error, 'status', type(error).__name__)})")
            continue
        guard = (lambda text: bool(publicguard.find(reader.cfg, text))) if public else None
        record, summary = stepdiff.from_compare(reader.org, repo, base, payload["sha"], compared.get("files") or [], guard=guard)
        payload["diff_summary"] = summary
        out.append({"source": diff_source(event), "record": record})
    return out


def send_diffs(broker: str, diffs: list, warnings: list) -> dict:
    """Through the broker's `/v1/sessions/diffs`, after the events they
    belong to, in bodies the route takes. Counts; one the store refuses is a
    warning that names it and why, and a call that fails is a warning (the
    event keeps its summary; the diff is read again only for a new opening)."""
    counts: dict = {}
    for part in diff_bodies(diffs):
        for result in _post_diffs(broker, part, warnings):
            result = result if isinstance(result, dict) else {}
            word = str(result.get("result") or "unknown")[:20]
            counts[word] = counts.get(word, 0) + 1
            if word == "refused":
                key = (result.get("source") or {}).get("key") if isinstance(result.get("source"), dict) else None
                warnings.append(f"the session store refused the diff of {prompts.one_line(str(key or 'an unnamed step'), 80)} "
                                f"({prompts.one_line(str(result.get('why') or 'no reason given'), 40)})")
    return counts


def diff_bodies(diffs: list) -> list:
    """The diffs in order, as many to a body as MAX_DIFFS_BODY has room for."""
    parts, used = [], 0
    for diff in diffs:
        size = len(json.dumps(diff, separators=(",", ":"), ensure_ascii=True)) + 1
        if not parts or used + size > MAX_DIFFS_BODY - 100:
            parts.append([])
            used = 0
        parts[-1].append(diff)
        used += size
    return parts


def _post_diffs(broker: str, diffs: list, warnings: list) -> list:
    """One body's results; [] and a warning when it was not taken."""
    payload = json.dumps({"schema": 1, "diffs": diffs}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    try:
        identity = fresh_identity(broker)
    except NotSent as error:
        warnings.append(f"the diffs were not sent: {error}")
        return []
    request = urllib.request.Request(f"{broker}/v1/sessions/diffs", data=payload, method="POST", headers={
        "Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-session-tick"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=60)
    except OSError as error:
        warnings.append(f"the diffs were not sent: the account broker did not answer ({type(error).__name__})")
        return []
    if status != 200:
        warnings.append(f"the diffs were not sent: the account broker answered {status} to {len(diffs)} of them ({len(payload)} bytes)"
                        + (" (it is older than this workflow)" if status in OLDER_BROKER else ""))
        return []
    found = answer.get("results") if isinstance(answer, dict) else None
    return found if isinstance(found, list) else []


# ------------------------------------------------- the ledgers in the store

# The most lines one read of the store's keys asks for (the store's own
# MAX_LEDGER_READ), and the most reads one comparison makes.
LEDGER_READ_LIMIT = 2000
MAX_LEDGER_READS = 50


def ledger_post(broker: str, path: str, body: dict) -> dict:
    """One POST of the ledgers' routes (`/v1/sessions/ledger`, `.../read`)
    with a fresh identity token: the store's answer, or NotSent."""
    request = urllib.request.Request(f"{broker}{path}", data=json.dumps(body, separators=(",", ":"), ensure_ascii=True).encode("ascii"), method="POST",
                                     headers={"Authorization": f"Bearer {fresh_identity(broker)}", "Content-Type": "application/json",
                                              "Accept": "application/json", "User-Agent": "agent-session-tick"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=60)
    except OSError as error:
        raise NotSent(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
    if status in OLDER_BROKER or (status == 502 and "older" in str((answer or {}).get("error") or "")):
        raise NotSent("the account broker or the session store has no ledger route: one of them is older than this workflow")
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1:
        raise NotSent({403: "the account broker refused this job's identity", 400: "the store did not take the request",
                       503: "the session store, or its writer token, is not there right now"}.get(status, f"the account broker answered {status}"))
    ownrepo.learn(answer)
    return answer


def store_ledger_keys(broker: str, ledger: str, months: list, since: str | None = None, check: dict | None = None, direct: str = "",
                      spans: list | None = None) -> dict:
    """{key: SHA-256 of its text} of every line the store holds of a
    ledger's months (written since `since`, when given), read in pages;
    NotSent when it cannot be read whole. `check`, when given, takes the
    store's comparisons as the read says them (`latest`, `complete`);
    `spans`, the ledger's intervals, none when it was always GitHub's."""
    held, after = {}, 0
    for _ in range(MAX_LEDGER_READS):
        answer = ledger_post(broker, "/v1/sessions/ledger/read", {"schema": 1, "ledger": ledger, "months": months, "after": after,
                                                                  "limit": LEDGER_READ_LIMIT, "keys_only": True, **({"since": since} if since else {}),
                                                                  **({"direct": direct} if direct else {})})
        if check is not None and isinstance(answer.get("check"), dict):
            check.update(answer["check"])
        if spans is not None and isinstance(answer.get("sources"), list):
            spans[:] = answer["sources"]
        lines, after = answer.get("lines"), answer.get("next")
        if not isinstance(lines, list) or not isinstance(after, int) or isinstance(after, bool):
            raise NotSent("the store's answer of its ledger lines is not one this workflow reads")
        for line in lines:
            if isinstance(line, dict) and isinstance(line.get("key"), str) and isinstance(line.get("sha256"), str):
                held[line["key"]] = line["sha256"]
        if not answer.get("more") or not lines:
            return held
    raise NotSent(f"the store holds more lines of the {ledger} ledger than {MAX_LEDGER_READS} reads take")


def note_refused(broker: str, ledger: str, entries: list) -> list:
    """Note the lines of `ledger` the store refuses in its own ledger of
    them (ledgerstore.REFUSED_LEDGER), before the comparison counts them
    apart: the entries it holds a note of now (kept now, or before), at most
    ledgerstore.MAX_REFUSED; none when the store could not be reached (each
    line is then failed, as before, and the next run notes them again)."""
    entries = sorted({entry["id"]: entry for entry in entries}.values(), key=lambda entry: entry["id"])[: ledgerstore.MAX_REFUSED]
    if not entries:
        return []
    by_key = {f"gh-{entry['id']}": entry for entry in entries}
    try:
        answer = ledger_post(broker, "/v1/sessions/ledger", {"schema": 1, "ledger": ledgerstore.REFUSED_LEDGER,
                                                             "lines": [ledgerstore.refused_line(entry, ledger) for entry in entries]})
    except NotSent:
        return []
    # `differs`: the store holds a note of that line already (said with another why): a note all the same.
    return [by_key[result["key"]] for result in answer.get("results") or []
            if isinstance(result, dict) and result.get("result") in ("kept", "duplicate", "differs") and result.get("key") in by_key]


CUTS_MOST = 20


def cut_refused(reader: Reader, broker: str) -> None:
    """What stands on the lab's forge for each line the store refuses (ledgerstore.CUT_LEDGER), for every noted line that
    has none yet: CUTS_MOST a run. One the store refuses even so is a warning on every run, for its ledger could not be
    read there."""
    months = ledgerstore.months_back(reader.now, ledgerstore.REFUSED_MONTHS)
    asked = {"schema": 1, "ledger": ledgerstore.REFUSED_LEDGER, "months": months, "after": 0, "limit": LEDGER_READ_LIMIT, "keys_only": False}
    noted = ledgerstore.refused_entries(ledger_post(broker, "/v1/sessions/ledger/read", asked).get("lines") or [])
    if not noted:
        return
    held = store_ledger_keys(broker, ledgerstore.CUT_LEDGER, months)
    wanted = [(name, entry) for name, entries in sorted(noted.items()) for entry in entries if f"gh-{entry['id']}" not in held]
    for name, entry in wanted[CUTS_MOST:]:
        reader.unlike[ledgerstore.LEDGERS.get(name, name)] = f"nothing stands yet for comment {entry['id']}, which the store refuses"
    for name, entry in wanted[:CUTS_MOST]:
        try:
            comment = ledgerread.one_comment(reader.gh, reader.cfg, entry["id"])
        except GitHubError:
            reader.unlike[ledgerstore.LEDGERS.get(name, name)] = f"comment {entry['id']}, which the store refuses, was not read from GitHub"
            continue
        # (An answer that isn't that comment stands for nothing.)
        if comment is None or (entry["why"] != "too_long" and comment.get("id") == entry["id"] and str(comment.get("body") or "").strip()):
            answer = ledger_post(broker, "/v1/sessions/ledger", {"schema": 1, "ledger": ledgerstore.CUT_LEDGER, "lines": [ledgerstore.cut_line(entry, comment, name)]})
            if any(isinstance(r, dict) and r.get("result") in ("kept", "duplicate", "differs") for r in answer.get("results") or []):
                continue
        reader.unlike[ledgerstore.LEDGERS.get(name, name)] = f"nothing stands for comment {entry['id']}, which the store refuses"
        reader.warnings.append(f"nothing stands in the store for comment {entry['id']} of the {ledgerstore.LEDGERS.get(name, name)} ledger, which the store "
                               f"refuses ({entry['why']}): a run on the forge could not read that ledger")


# The most lines whose comment is gone that one run looks at: more is no person's doing, and nothing is taken back for it.
GONE_MOST = 50


def take_back_edited(reader: Reader, broker: str, ledger: str, comments: list, gone: list = (), changed: list = ()) -> tuple[bool, int]:
    """Each of these comments a person edited (or whose text is no longer the copy's, `changed`: an edit within the seconds that count as none), and each line (`gone`, its key) whose comment GitHub says is deleted, taken back in the store (docs/sessions.md, "Taking a line back"): on GitHub
    the edit ended the line, and in the store no line can be edited. (Whether every one is, how many now). One the store
    refused to keep is read from GitHub by every reader, with its edit time, and is no line here to take back."""
    count = 0
    asks = [(f"gh-{comment['id']}", f"its comment was edited on GitHub at {comment.get('updated_at')}") for comment in comments
            if (comment.get("user") or {}).get("login") == ACTIONS_BOT and isinstance(comment.get("id"), int)
            and (ledgerstore.edited(comment, ledger) or f"gh-{comment['id']}" in changed)]
    gone = [key for key in gone if re.fullmatch(r"gh-[1-9][0-9]{0,18}", key)]
    if len(gone) > GONE_MOST:
        return False, count
    try:
        # Each by its own number: a list GitHub cut short takes nothing back.
        asks += [(key, "its comment was deleted on GitHub") for key in gone if ledgerread.one_comment(reader.gh, reader.cfg, int(key[3:])) is None]
    except GitHubError:
        return False, count
    for key, why in asks:
        try:
            answer = ledger_post(broker, "/v1/sessions/ledger/revoke", {"schema": 1, "ledger": ledger, "key": key, "why": why})
        except NotSent:
            return False, count
        if answer.get("result") not in ("revoked", "same", "no_such_line"):
            return False, count
        count += answer["result"] == "revoked"
    return True, count


def check_approvals(reader: Reader, broker: str, mirror: list, comments: list) -> str:
    """Every approval of these `Reviews` lines asked of GitHub once more: was it ever edited, by its own record? The answers go into
    ledgerstore.CHECKED_LEDGER, each approval once, for the merge check on the lab's forge (agentlib/reviewguard.py), which has no
    GitHub to ask. One that was edited is taken back in the store as well. A call for every hundred. NotSent when GitHub or the
    store does not answer; what is written by then stands, and the next run does the rest."""
    found = [line for line in mirror if (markers.parse_review_marker(line["body"]) or {}).get("verdict") == "approve"]
    nodes = {comment.get("id"): comment.get("node_id") for comment in comments}
    if not found:
        return ""
    if not all(isinstance(nodes.get(line["comment_id"]), str) and nodes[line["comment_id"]] for line in found):
        raise NotSent("an approval has no id to ask GitHub by")
    try:
        changed = reader.gh.edited_comments([nodes[line["comment_id"]] for line in found])
    except GitHubError as error:
        raise NotSent(f"GitHub did not say whether the approvals were edited ({error.status})") from None
    edited = {line["key"] for line in found if nodes[line["comment_id"]] in changed}
    held = store_ledger_keys(broker, ledgerstore.CHECKED_LEDGER, sorted({line["month"] for line in found}))
    new = [ledgerstore.checked_line(line, line["key"] in edited, runtime.run_id()) for line in found if line["key"] not in held]
    for batch in ledgerstore.batches(new):
        answer = ledger_post(broker, "/v1/sessions/ledger", {"schema": 1, "ledger": ledgerstore.CHECKED_LEDGER, "lines": batch})
        if [r.get("result") if isinstance(r, dict) else None for r in answer.get("results") or []] != ["kept"] * len(batch):
            raise NotSent("the store did not keep every answer about an approval")
    for key in sorted(edited):
        answer = ledger_post(broker, "/v1/sessions/ledger/revoke", {"schema": 1, "ledger": "reviews", "key": key, "why": "its comment was edited on GitHub, by GitHub's own record"})
        if answer.get("result") not in ("revoked", "same"):
            raise NotSent("an edited approval was not taken back")
    return f"; {len(found)} approval(s) asked of GitHub: {len(edited)} ever edited, {len(new)} answer(s) new"


def copy_ledger(reader: Reader, broker: str, ledger: str = "runs") -> str:
    """The ledger's lines into the store, and the store's against the
    mirror's (docs/sessions.md, "The ledgers in the store").
    The mirror is this month's and last month's issues, read as every
    reader reads them (this run read them already: no new call); every line
    the store lacks goes, whole and once by its comment's id (the first run
    is the backfill of both months); then the store keeps the comparison:
    the mirror's count, what it held, lacked and kept, and the lines it holds
    that the mirror has not or has with other text. One line for the run's
    summary; a mismatch is a warning. NotSent when the store cannot be
    reached: nothing is compared then, and the next run sends the same lines.

    A ledger this run does not read whole for its events (every one but
    ledgerstore.READ_WHOLE) is copied and compared over a window: since its
    last complete copy (ten minutes before, for clocks), from only the
    issues updated since then; its first run is the backfill of its months.
    The Accounts ledger (ledgerstore.WINDOWED: one comment a run, read for
    its last days only) never further back than ACCOUNTS_DAYS.

    A line the store refuses by its own check (`refused`, with why: its
    screen, or a line over its limit) would be refused on every run, so it
    does not hold the copy back: it is noted first in the
    store's own ledger of them (ledgerstore.REFUSED_LEDGER: its comment id,
    issue, month, time and why, never its text), and a line noted there is
    not failed, so the copy stays complete for every other line; every
    reader reads a noted line alone from GitHub (agentlib/ledgerread.py).
    A line that could not be noted is failed, as before. Each is said, with
    its id, as a warning."""
    title = ledgerstore.LEDGERS[ledger]
    count = ledgerstore.months_of(ledger)
    months = ledgerstore.months_back(reader.now, count)
    since, stored_check, spans, edits = None, {}, [], None
    moved = ledger in (getattr(reader.cfg, "ledger_sources", None) or {})
    # A ledger a line of which can end, once it left GitHub: every comment with its edit time, from GitHub itself, whole the
    # first time and since the last complete copy that did so from then on.
    ends = False
    if moved and ledger in ledgerstore.EDIT_SENSITIVE:
        store_ledger_keys(broker, ledger, months, since=markers.iso(reader.now), check=stored_check, spans=spans)
        ends = any(isinstance(span, dict) and span.get("source") != "github" for span in spans)
    if ends:
        complete = stored_check.get("complete") if isinstance(stored_check.get("complete"), dict) else {}
        known = set(complete["edits"]) & set(months) if isinstance(complete.get("edits"), list) else set()
        start = markers.parse_time(f"{months[-1]}-01T00:00:00Z")
        try:
            copied = markers.parse_time(str(complete.get("at") or "")) - ledgerstore.WINDOW_SKEW
        except ValueError:
            copied = start
        begun = {month for month in months if f"{month}-01T00:00:00Z" >= markers.iso(copied)}
        # Once a day from the months' beginning again: only there is an older comment that was deleted since seen to be gone.
        if known | begun == set(months) and not reader.whole:
            start = max(start, copied)
        since, edits = markers.iso(start), months
        # This read alone says whether the copy can be made. The run's own, for its events, goes by the store's copy, and is
        # refused while none has looked at the edits: left standing, that would keep this copy from being made, in every run.
        reader.failed.discard(title)
        comments = reader.comments_since(title, start, count)
    elif ledger in ledgerstore.READ_WHOLE and moved and reader.whole:
        # The day's whole comparison of a ledger read store-first at every hour (`Reader.comments`): its comments from GitHub.
        comments = reader.comments_since(title, markers.parse_time(f"{months[-1]}-01T00:00:00Z"), count)
    elif ledger in ledgerstore.READ_WHOLE:
        comments = reader.comments(title, count)
    else:
        store_ledger_keys(broker, ledger, months, since=markers.iso(reader.now), check=stored_check)
        complete = stored_check.get("complete") if isinstance(stored_check.get("complete"), dict) else None
        oldest = months[-1]
        start = markers.parse_time(f"{oldest}-01T00:00:00Z")
        if ledger in ledgerstore.WINDOWED:
            start = max(start, reader.now - timedelta(days=ledgerstore.WINDOW_DAYS))
        try:
            copied = markers.parse_time(str((complete or {}).get("at") or "")) - ledgerstore.WINDOW_SKEW
            start = max(start, copied)
        except ValueError:
            pass
        since = markers.iso(start)
        comments = reader.comments_since(title, start, count)
    if title in reader.failed:
        reader.unlike[title] = "not read from GitHub"
        return f"{title} ledger: the mirror could not be read, so nothing was copied or compared."
    try:
        titles = {int(i["number"]): str(i.get("title") or "") for i in runtime.state_issues(reader._listed, reader.cfg)}
    except (GitHubError, KeyError, TypeError, ValueError):
        titles = {}
    mirror = [line for line in ledgerstore.mirror_lines(comments, titles) if line["month"] in months and (since is None or line["at"] >= since)]
    held = store_ledger_keys(broker, ledger, months, since=since)
    found = ledgerstore.compare(mirror, held)
    sent, differs, refused, lines_refused = 0, list(found["differs"]), {}, []
    # A line over the store's limit is not sent (ledgerstore.batches): the store would refuse it every run.
    for line in ledgerstore.too_long(found["missing"]):
        lines_refused.append(ledgerstore.refused_entry(line, "too_long"))
        refused["too_long"] = refused.get("too_long", 0) + 1
    by_key = {line["key"]: line for line in found["missing"]}
    for batch in ledgerstore.batches(found["missing"]):
        answer = ledger_post(broker, "/v1/sessions/ledger", {"schema": 1, "ledger": ledger, "lines": batch})
        for result in answer.get("results") or []:
            word = str((result or {}).get("result") or "") if isinstance(result, dict) else ""
            if word in ("kept", "duplicate"):
                sent += 1
            elif word == "differs":
                differs.append(str(result.get("key")))
            else:
                why = str(result.get("why") or "unknown")[:30] if isinstance(result, dict) else "unknown"
                refused[why] = refused.get(why, 0) + 1
                # Refused by the store's own check, by its key: the same line is refused every run.
                line = by_key.get(str(result.get("key"))) if word == "refused" and isinstance(result, dict) else None
                if line is not None:
                    lines_refused.append(ledgerstore.refused_entry(line, why))
    listed = note_refused(broker, ledger, lines_refused)
    taken = 0
    if ends:
        said, taken = take_back_edited(reader, broker, ledger, comments, found["extra"], differs)
        if not said:
            edits = None
            reader.unlike[title] = "edited comments not all taken back"
            reader.warnings.append(f"the {title} ledger's edited comments could not all be taken back in the store: its readers wait for the next copy")
    # The newest comment id the mirror had; a window with no new line keeps the last complete copy's.
    kept_mark = ((stored_check.get("complete") or {}).get("watermark") if isinstance(stored_check.get("complete"), dict) else 0) or 0
    check = ledgerstore.check_record(months, len(mirror), len(held), len(found["missing"]), sent, len(found["extra"]), len(differs),
                                     watermark=max((line["comment_id"] for line in mirror), default=kept_mark if isinstance(kept_mark, int) else 0),
                                     refused=len(listed), edits=edits)
    ledger_post(broker, "/v1/sessions/ledger", {"schema": 1, "ledger": ledger, "lines": [], "check": check})
    words = (f"{title} ledger in the store: {check['mirror']} line(s) in the mirror, {check['held']} held before this run, "
             f"{check['missing']} copied now" + (f" ({sent} kept)" if sent != check["missing"] else "")
             + (f", {taken} taken back (edited on GitHub)" if taken else ""))
    problems = []
    if listed:
        ids = ", ".join(f"{entry['id']} ({entry['why']})" for entry in listed[:5]) + (f" and {len(listed) - 5} more" if len(listed) > 5 else "")
        # Not a mismatch the readers cannot see: the copy is complete for every other line, and each reader reads these from GitHub.
        reader.warnings.append(f"the {title} ledger in the store lacks {len(listed)} line(s) the store refuses, each read from GitHub alone by every "
                               f"reader: comment {ids}")
        words += f"; {len(listed)} refused by the store and read from GitHub alone (comment {ids})"
    if check["failed"]:
        problems.append(f"{check['failed']} not kept" + (f" ({', '.join(f'{n} {k}' for k, n in sorted(refused.items()))})" if refused else ""))
    if check["extra"]:
        problems.append(f"{check['extra']} in the store and not in the mirror (a comment deleted since?)")
    if check["differs"]:
        problems.append(f"{check['differs']} with other text than the mirror's (a comment edited since?)")
    direct, orphans = direct_words(reader, broker, ledger, title, months, since, mirror)
    words += direct
    if reader.asked and (not moved or (ledger in ledgerstore.EDIT_SENSITIVE and not ends)):
        problems.append("still GitHub's alone (business.yml `ledger_sources`)")
    elif reader.asked and ledger == "reviews":
        words += check_approvals(reader, broker, mirror, comments)
    if problems:
        reader.unlike[title] = "; ".join(problems)
        reader.warnings.append(f"the {title} ledger in the store does not match its mirror: " + "; ".join(problems))
        return words + "; does not match: " + "; ".join(problems) + "."
    if not check["missing"] and not orphans:
        reader.quiet.append(title)
    return words + ("; every other line matches the mirror." if listed else "; it matches the mirror.")


def direct_words(reader: Reader, broker: str, ledger: str, title: str, months: list, since: str | None, mirror: list) -> tuple[str, int]:
    """The shadow's comparison (docs/sessions.md, "Lines the engine writes
    here itself"): the direct lines the tick wrote to the store against the
    comments this run read anyway. Each direct line's key names its comment
    (agentlib/ledgerdirect.py `direct_key`), so a direct line with no comment
    in the mirror is an orphan, a warning: the switch to the store alone
    waits until there are none for a week. The words for the run's summary
    and how many orphans: none for a ledger that ever left `github` (its
    lines may be in the store alone, also from before it came back), ("", 0) when it has no direct line or the store
    could not say (a store from before them: nothing to compare)."""
    spans: list = []
    try:
        keys = store_ledger_keys(broker, ledger, months, since=since, direct="only", spans=spans)
    except NotSent:
        return "", 0
    if not keys:
        return "", 0
    found = ledgerdirect.twins(mirror, keys)
    if spans and found["orphans"]:
        # Written there too, or there alone, on purpose (docs/sessions.md, "The store as the ledgers' record"): a line GitHub
        # did not take has no comment, and in `store` none has.
        return f"; direct lines: {found['twinned']} with their comment, {len(found['orphans'])} in the store alone", 0
    if found["orphans"]:
        reader.warnings.append(f"the {title} ledger has {len(found['orphans'])} direct line(s) in the store with no comment in the mirror")
        return f"; direct lines: {found['twinned']} with their comment, {len(found['orphans'])} without one", len(found["orphans"])
    return f"; direct lines: {found['twinned']} of the mirror's {len(mirror)}, each with its comment", 0


# ------------------------------------------------------------ the tick's side

def keep(plan_path: str, feed_path: str, out_dir: str) -> str:
    """In the tick's job: what the session store needs of this tick, in one
    file for the next step to upload as this run's artifact INPUT_ARTIFACT:
    the plan's PLAN_KEYS, the whole feed the status step left, and the
    word `by`; on the forge, for the next tick, what a slot that frees may
    start (`next_of`). Nothing is read from anywhere else."""
    try:
        with open(plan_path, encoding="utf-8") as handle:
            plan = json.load(handle)
    except (OSError, ValueError) as error:
        # No plan because the GitHub allowance stopped it (scripts/plan.py
        # `no_allowance`): what it left beside the plan's path is all this
        # tick keeps, so the founders' channel hears it (agentlib/alertevents.py).
        allowance = alertevents.read_allowance(plan_path)
        if allowance is None:
            raise NotSent(f"the plan could not be read ({type(error).__name__})") from None
        return _keep_document(out_dir, {}, None, allowance)
    if not isinstance(plan, dict):
        raise NotSent("the plan is not an object")
    feed = None
    try:
        with open(feed_path, encoding="utf-8") as handle:
            feed = json.load(handle)
    except (OSError, ValueError):
        pass
    return _keep_document(out_dir, {key: plan[key] for key in PLAN_KEYS if key in plan}, feed if isinstance(feed, dict) else None,
                          ahead=next_of(plan) if brokerclient.on_forge() else None)


def next_of(whole: dict) -> dict:
    """What the forge's next tick needs of this plan to fill a slot that
    freed since (scripts/next_starts.py `take`, which reads GitHub's from the
    artifact `cycle-plan`): the ready starts and reviews that waited for a
    place, the settings and the time it was made with, what this round cost,
    and of its own actions only which ticket each touched."""
    # `whole`, not `plan`: PLAN_KEYS is what the session store's run reads of a plan, and that run reads none of this.
    active, cost = whole.get("active_runs") or {}, whole.get("cost") or {}
    return {"generated_at": whole.get("generated_at"), "settings": whole.get("settings"),
            "actions": [{key: a[key] for key in ("repo", "issue", "number") if key in a} for a in whole.get("actions") or [] if isinstance(a, dict)],
            "next_starts": whole.get("next_starts") or [], "next_reviews": whole.get("next_reviews") or [],
            "active_runs": {key: active[key] for key in ("moved", "rounds") if key in active}, "cost": {key: cost[key] for key in ("seconds", "calls") if key in cost}}


def _keep_document(out_dir: str, plan: dict, feed: dict | None, allowance: dict | None = None, ahead: dict | None = None) -> str:
    """The kept file: the plan's keys, the feed, the word `by`, and, for a
    tick the allowance stopped before it planned, only `allowance`."""
    run_id = runtime.env("GITHUB_RUN_ID")
    # What the tick's Act step came to (tick.yml hands its outcome in; `skipped`: nothing to do).
    act = runtime.env("ACT_OUTCOME")
    document = {"schema": 1, "run_id": int(run_id) if run_id.isdigit() else 0, "by": tick_by(), "plan": plan, "feed": feed,
                # GitHub's record of the run says what started it; on the forge nothing else does.
                **({"event": runtime.env("GITHUB_EVENT_NAME")} if brokerclient.on_forge() else {}), **({"next": ahead} if ahead else {}),
                **({"act": act} if act in storesources.ACT_OUTCOMES else {}), **({"allowance": allowance, "planned": False} if allowance else {})}
    os.makedirs(out_dir, exist_ok=True)
    text = json.dumps(document, separators=(",", ":"), ensure_ascii=True)
    if len(text) > MAX_INPUT_BYTES:
        raise NotSent(f"what the session store needs of this tick is {len(text)} bytes, over {MAX_INPUT_BYTES}")
    with open(os.path.join(out_dir, INPUT_FILE), "w", encoding="ascii") as handle:
        handle.write(text)
    if allowance:
        return f"Kept {len(text)} bytes for the session store's run: no plan, the GitHub allowance stopped it."
    return f"Kept {len(text)} bytes for the session store's run ({'with' if document['feed'] else 'without'} the feed)."


def hand_over(directory: str) -> str:
    """In the forge's tick, after `--keep`: the kept file, gzipped, to the
    store through the broker (`POST /v1/sessions/tick-input`), which writes
    this run's side and number on it from its identity. On GitHub the same
    file is the run's artifact; on the forge any job of the repository could
    read that."""
    if not brokerclient.on_forge():
        raise NotSent("only a tick on the forge hands its file over like this; on GitHub it is the run's artifact")
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotSent("AGENT_BROKER_URL is not an address like http://host:port (docs/setup.md)")
    try:
        with open(os.path.join(directory, INPUT_FILE), "rb") as handle:
            raw = handle.read(MAX_INPUT_BYTES + 1)
    except OSError as error:
        raise NotSent(f"the kept file could not be read ({type(error).__name__})") from None
    packed = gzip.compress(raw, mtime=0)
    if len(raw) > MAX_INPUT_BYTES or len(packed) > MAX_PACKED_BYTES:
        raise NotSent(f"what the session store needs of this tick is {len(raw)} bytes, {len(packed)} packed: more than it takes")
    answer = ledger_post(broker, INPUT_ROUTE, {"schema": 1, "sha256": hashlib.sha256(packed).hexdigest(), "gz": base64.b64encode(packed).decode("ascii")})
    if answer.get("result") != "kept":
        raise NotSent(f"the session store did not keep this tick's file ({prompts.one_line(str(answer.get('result')), 40)})")
    return f"The session store has what it needs of this tick: {len(packed)} bytes."


class Unreadable(NotSent):
    """A handed-over file that will not be read on another try either."""


def _handed(broker: str, run: int) -> dict | None:
    """What the forge's tick `run` handed over, put together from its parts
    and checked as `_input_of` checks an artifact; None when it is gone."""
    packed, whole = b"", None
    while whole is None or len(packed) < whole:
        part = ledger_post(broker, INPUT_READ_ROUTE, {"schema": 1, "run": run, "from": len(packed)})
        if part.get("missing"):
            return None
        try:
            piece = base64.b64decode(str(part.get("gz") or "").encode("ascii"), validate=True)
        except ValueError:
            piece = b""
        size, digest = part.get("bytes"), part.get("sha256")
        if not piece or not isinstance(size, int) or not 0 < size <= MAX_PACKED_BYTES or (whole is not None and (size, digest) != (whole, said)):
            raise NotSent(f"tick {run}'s file in the store could not be read")       # or a later attempt of it came in between
        packed, whole, said = packed + piece, size, digest
    try:
        if len(packed) != whole or hashlib.sha256(packed).hexdigest() != said:
            raise ValueError
        with gzip.GzipFile(fileobj=io.BytesIO(packed)) as archive:
            raw = archive.read(MAX_INPUT_BYTES + 1)
        document = json.loads(raw.decode("ascii")) if len(raw) <= MAX_INPUT_BYTES else None
    except (OSError, EOFError, zlib.error, ValueError, RecursionError):
        raise Unreadable(f"tick {run}'s file in the store could not be read") from None
    if not isinstance(document, dict) or document.get("schema") != 1 or document.get("run_id") != run:
        raise Unreadable(f"tick {run}'s file in the store is not its own")
    return document


def last_next(broker: str, before: int, since, most: int) -> tuple[int, dict] | None:
    """(run, what it left for the next tick) of the newest of the forge's
    ticks before run `before` that made a plan, among the `most` newest that
    handed a file over since `since`; None when there is none. NotSent when
    the store does not say, or the newest file is not what it should be: no
    older one is taken in its place."""
    found = ledger_post(broker, INPUT_READ_ROUTE, {"schema": 1}).get("runs")
    if not isinstance(found, list):
        raise NotSent("the store did not say which ticks it has")
    runs = sorted((r["run"] for r in found if isinstance(r, dict) and isinstance(r.get("run"), int) and r["run"] < before and isinstance(r.get("kept_at"), str)
                   and markers.parse_time(r["kept_at"]) >= since), reverse=True)
    for run in runs[:most]:
        document = _handed(broker, run)
        if document is not None and isinstance(document.get("next"), dict):      # none: a tick the allowance stopped before it planned
            return run, document["next"]
    return None


def pending_forge(broker: str) -> tuple[list, list]:
    """`pending` on the forge: the ticks to cover are those whose file the
    store has and whose marker it doesn't hold, in the order of their runs
    (one side's numbers alone). Each covered tick has a marker, so one whose
    file came late is found whenever it came."""
    said = []
    found = ledger_post(broker, INPUT_READ_ROUTE, {"schema": 1}).get("runs")
    runs = sorted((r for r in found if isinstance(r, dict) and isinstance(r.get("run"), int) and isinstance(r.get("kept_at"), str)), key=lambda r: r["run"]) \
        if isinstance(found, list) else []
    if not runs:
        return [], ["The store has no tick of the forge's to cover."]
    held, why = held_keys(broker, "wakes", [marker_key(r["run"]) for r in runs])
    if held is None:
        # Never the newest alone: what the ones before it did would be passed over for good.
        raise NotSent(f"it is not known which ticks the store has had ({why})")
    wanted = [r for r in runs if marker_key(r["run"]) not in held]
    if not wanted:
        return [], [f"The session store has every tick up to {runs[-1]['run']}: nothing new."]
    ticks = []
    for r in wanted:
        try:
            document = _handed(broker, r["run"])
        except Unreadable as error:
            said.append(f"::warning::{error}: passed over.")
            continue
        except NotSent as error:
            # No later tick before it: what they say is in the order the ticks came.
            said.append(f"::warning::tick {r['run']}'s file was not given ({error}): the next run starts there.")
            break
        if document is None:
            said.append(f"Tick {r['run']}'s file is gone from the store: passed over.")
            continue
        event = document.get("event") if document.get("event") in ("schedule", "workflow_dispatch") else ""
        bot = {"login": ACTIONS_BOT}
        ticks.append(Tick({"id": r["run"], "run_attempt": r.get("attempt"), "event": event, "actor": bot, "status": "completed", "created_at": r["kept_at"]}, document))
        if len(ticks) == MAX_TICKS:
            said.append(f"{MAX_TICKS} ticks this run; the next run covers the rest.")
            break
    newest = max((r["run"] for r in runs if marker_key(r["run"]) in held), default=0)
    if ticks and ticks[-1].id < newest:
        # The last tick of a run also says how things stand now, and that has been said by a newer one.
        said.append(f"Tick {ticks[-1].id}'s file came after tick {newest} was covered: it goes with the next tick's.")
        return [], said
    return ticks, said


def ring() -> str:
    """In the tick's job, its last step: start the session store's run
    (SESSIONS_WORKFLOW) with this tick's run id, by the workflow's own token
    (CONTROL_TOKEN, `actions: write`). The run covers every tick its cursor
    has not, so a ring that is lost costs time, never an event: the next
    tick's ring, or the workflow's own schedule, covers this tick too.

    That run also makes the ledgers' copies. A tick whose Plan did not go
    through (TICK_PLANNED `false`) has nothing for it to cover, and starts one
    only for a copy too old for a work run (`copies_due`)."""
    cfg = config.load()
    if cfg.accounts_source != "broker" or not runtime.env("AGENT_BROKER_URL"):
        return "No account broker: there is no session store's run to start."
    if brokerclient.on_forge():
        return "On the forge the session store's run comes by its own schedule: no job here may start another."
    runtime.require_control_repo(cfg)
    run_id = runtime.env("GITHUB_RUN_ID")
    if not run_id.isdigit():
        raise NotSent("GITHUB_RUN_ID is not a run id")
    gh, ref = runtime.github_from_env("CONTROL_TOKEN"), runtime.env("GITHUB_REF_NAME") or "main"
    planned = runtime.env("TICK_PLANNED") != "false"
    try:
        old, why_not = ([], "") if planned else copies_due(cfg, gh)
        if why_not:
            return why_not
        gh.dispatch(cfg.org, cfg.control_repo, SESSIONS_WORKFLOW, ref, {"tick": run_id})
    except GitHubError as error:
        raise NotSent(f"the session store's run could not be started ({error.status})") from None
    return f"Started the session store's run for tick {run_id}." if planned else f"Started the session store's run for a new copy of {', '.join(old)}."


def copies_due(cfg, gh) -> tuple:
    """(the ledgers whose copy this tick fetched is too old for a work run, "") when one is and no run that would renew it
    is under way or has ended since; else ([], why there is nothing to start)."""
    found = ledgerread.load_file(runtime.env("TICK_LEDGERS")) or {}
    old = ledgerread.work_stale(found, runtime.now(), cfg.limit("tick_minutes"))
    if not old:
        return [], "No copy of a ledger is too old: nothing to start."
    fetched = max(str(found[name].get("fetched_at") or "") for name in old)
    for run in gh.workflow_runs(cfg.org, cfg.control_repo, SESSIONS_WORKFLOW):
        if run.get("status") != "completed":
            return [], f"A run of the session store is under way: it renews the copy of {', '.join(old)}."
        if run.get("conclusion") == "success" and fetched and str(run.get("updated_at") or "") > fetched:
            return [], f"A run of the session store has renewed the copy of {', '.join(old)} since."
    return old, ""


# ---------------------------------------------------------- the store's run

class Tick:
    """One tick to cover: GitHub's record of its run, and what it kept."""

    def __init__(self, run: dict, document: dict):
        self.run, self.id = run, int(run["id"])
        self.plan = document.get("plan") if isinstance(document.get("plan"), dict) else {}
        self.feed = document.get("feed") if isinstance(document.get("feed"), dict) else None
        self.by = document.get("by") if document.get("by") in BYS else ""
        # What its Act step came to ("" for a tick kept before the tick said).
        self.act = document.get("act") if document.get("act") in storesources.ACT_OUTCOMES else ""
        # The tick runs before this one, since the one covered before it, that
        # failed and kept nothing: each is sent as a tick that was not ok.
        self.failed_before: list = []
        # A tick the GitHub allowance stopped before it planned (agentlib/alertevents.py):
        # it carries the allowance alone, and nothing it did not read is sent as if it had.
        self.planned = document.get("planned") is not False
        self.allowance = document.get("allowance") if isinstance(document.get("allowance"), dict) else None

    @property
    def at(self):
        """When the tick ran: its feed's time, or its run's start."""
        stamp = str((self.feed or {}).get("generated_at") or "")
        found = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]{1,6})?Z", stamp)
        return markers.parse_time(found.group(1) + "Z" if found else (self.run.get("run_started_at") or self.run["created_at"]))


def _kept(gh, cfg, run: dict, said: list) -> dict | None:
    """`_input_of`, with a file that cannot be read or is not the run's
    said and taken as none: it is passed over, never retried for ever."""
    try:
        return _input_of(gh, cfg, run)
    except NotSent as error:
        said.append(f"::warning::{error}: passed over.")
        return False


def _input_of(gh, cfg, run: dict) -> dict | None:
    """The tick's kept file (INPUT_ARTIFACT), read whole and checked, or
    None when the run kept none (or not yet)."""
    artifact = gh.run_artifact(cfg.org, cfg.control_repo, run["id"], INPUT_ARTIFACT)
    if artifact is None:
        return None
    raw = gh.artifact_zip(cfg.org, cfg.control_repo, artifact["id"], MAX_INPUT_BYTES)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            info = archive.getinfo(INPUT_FILE)
            if info.file_size > MAX_INPUT_BYTES or len(archive.namelist()) != 1:
                raise NotSent(f"tick {run['id']}'s kept file is not the one file it should be")
            document = json.loads(archive.read(info).decode("ascii"))
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, ValueError):
        raise NotSent(f"tick {run['id']}'s kept file could not be read") from None
    if not isinstance(document, dict) or document.get("schema") != 1 or document.get("run_id") != run["id"]:
        raise NotSent(f"tick {run['id']}'s kept file is not its own")
    return document


# How many of the newest ticks `newest_feed` looks at: a tick takes about ten
# minutes to leave its file, one cancelled leaves none. One that GitHub's
# allowance stopped before it planned (`planned`: false) says so in its file
# and isn't counted: on 2026-12-24 up to 8 came in a row at the end of an
# hour. FEED_LOOKS bounds what is asked of GitHub, two calls a tick.
FEED_TICKS, FEED_LOOKS = 8, 24


def newest_feed(gh, cfg) -> tuple[dict | None, str]:
    """(the newest status feed a tick kept, whole; why there is none, or ''
    before the first tick)."""
    document, why = newest_kept(gh, cfg)
    return (document or {}).get("feed"), why


def newest_kept(gh, cfg, having: str = "") -> tuple[dict | None, str]:
    """(the newest file a tick kept with its status feed: `feed`, and `plan`
    with PLAN_KEYS; why there is none, as `newest_feed`). For a reader with this repository's `actions:
    read` and nothing else: the shift doctor (scripts/doctor.py
    `status_feed`) and scripts/status.py. From the tick's own file
    (INPUT_ARTIFACT) of a run that checks out, never from the Status issue,
    which is a short summary anyone who can edit issues here can change.
    `having`: the newest whose plan holds this one of PLAN_KEYS, for what
    only a whole round works out."""
    branch = starts.own_branch(gh, cfg.org, cfg.control_repo)
    runs = sorted((r for r in gh.workflow_runs(cfg.org, cfg.control_repo, workflow=TICK_WORKFLOW)
                   if isinstance(r.get("id"), int) and starts.a_tick(r) and starts.run_checks_out(r, (TICK_WORKFLOW,), branch)),
                  key=lambda r: (r.get("created_at") or "", r["id"]), reverse=True)
    said: list = []
    looked = counted = 0
    for run in runs[:FEED_LOOKS]:
        document = _kept(gh, cfg, run, said)
        if document and isinstance(document.get("feed"), dict):
            if not having or (document.get("plan") or {}).get(having) is not None:
                return document, ""
            looked += 1
            continue
        looked += 1
        counted += not (document and document.get("planned") is False)
        if counted >= FEED_TICKS:
            break
    if not runs:
        return None, ""
    return None, (f"none of the newest {looked} ticks kept its status feed (the artifact `{INPUT_ARTIFACT}`, kept a day; "
                  "only with accounts.source: broker)")


def pending(reader: Reader, broker: str, wanted: int | None) -> tuple[list, list]:
    """The ticks to cover, oldest first, and what to say about them.

    tick.yml's runs that check out (this workflow file on the default
    branch, by the schedule or a dispatch), the newest 100. The cursor is the
    newest of them whose marker the store holds. Every one after it is
    covered in order, from its kept file; a finished run that kept nothing
    (the plan failed, or it ran before this) is passed over, and one still
    running that has kept nothing yet ends the list (the next run takes it).
    Without a cursor (a store that holds none of them, or cannot say), only
    the newest tick that kept a file."""
    gh, cfg = reader.gh, reader.cfg
    said = []
    runs = [r for r in gh.workflow_runs(cfg.org, cfg.control_repo, workflow=TICK_WORKFLOW) if isinstance(r.get("id"), int) and starts.a_tick(r)]
    if wanted and not any(r["id"] == wanted for r in runs):
        found = gh.workflow_run(cfg.org, cfg.control_repo, wanted)
        runs += [found] if isinstance(found, dict) and found.get("id") == wanted else []
    ours = sorted({r["id"]: r for r in runs if starts.run_checks_out(r, (TICK_WORKFLOW,), reader.branch)}.values(),
                  key=lambda r: (r.get("created_at") or "", r["id"]))
    if not ours:
        return [], ["No tick of this repository's to cover."]
    held, why = held_keys(broker, "wakes", [marker_key(r["id"]) for r in ours])
    after = [i for i, r in enumerate(ours) if held and marker_key(r["id"]) in held]
    if held is None or not after:
        said.append("The session store holds no recent tick's marker" + (f" ({why})" if why else "") + ": this run covers the newest tick only.")
        for run in reversed(ours):
            document = _kept(gh, cfg, run, said)
            if document:
                return [Tick(run, document)], said
        return [], said + ["No recent tick kept anything for the session store."]
    todo = ours[after[-1] + 1:]
    if not todo:
        return [], [f"The session store has every tick up to {ours[after[-1]]['id']}: nothing new."]
    ticks, failed = [], []
    for run in todo:
        document = _kept(gh, cfg, run, said)
        if document is False:
            continue
        if document is None:
            if run.get("status") == "completed":
                said.append(f"Tick {run['id']} kept nothing for the session store: passed over.")
                if run.get("conclusion") in storesources.FAILED_CONCLUSIONS:
                    failed.append(run)
                continue
            said.append(f"Tick {run['id']} is still running: the next run covers it.")
            break
        tick = Tick(run, document)
        tick.failed_before, failed = failed, []
        ticks.append(tick)
        if len(ticks) == MAX_TICKS:
            said.append(f"{MAX_TICKS} ticks this run; the next run covers the rest.")
            break
    return ticks, said


def by_tick(events: list, ticks: list) -> list:
    """The ledgers' events split among the ticks: each with the tick by
    whose time it was written, the rest with the newest, so every tick's
    batch is in the order a tick at that time would have sent."""
    out, rest = [], sorted(events, key=lambda e: e["occurred_at"])
    for tick in ticks[:-1]:
        cut = markers.iso(tick.at)
        out.append([e for e in rest if e["occurred_at"] <= cut])
        rest = [e for e in rest if e["occurred_at"] > cut]
    return out + [rest]


def untold(broker: str, events: list, told: set) -> tuple[list, int]:
    """The events less the day's notices the store holds already (or this run
    sent): a `keeper.notice` is keyed by its kind and day, and each tick that
    still sees the condition says it again with its own time and numbers, so
    the second one is other content under the same key, refused as
    `same_key_other_content` (2026-12-12: one business's `watch_starts`, every tick
    of a run that covered seven). The first one of the day stays the day's
    alert (docs/sessions.md, "Held lines"). `told`: the notices this run
    sent or found held already, which a later tick of the run leaves out
    without asking again. An older broker or store that cannot answer: they
    go as before, and its refusal is taken as told (`send`)."""
    keys = sorted({e["source"]["key"] for e in events if e.get("type") == sessions.NOTICE_TYPE} - told)
    if keys:
        held, _why = held_keys(broker, "keeper", keys, waits=())
        told.update(held or ())
    kept = [e for e in events if not (e.get("type") == sessions.NOTICE_TYPE and e["source"]["key"] in told)]
    told.update(e["source"]["key"] for e in kept if e.get("type") == sessions.NOTICE_TYPE)
    return kept, len(events) - len(kept)


def deliver(broker: str, events: list, told: set | None = None) -> dict:
    """The events less the ledger lines and the day's notices the store
    holds, sent. Counts."""
    events, held, why = not_held(broker, events)
    if why:
        print(f"Every ledger line is sent: {why}.")
    events, quiet = untold(broker, events, set() if told is None else told)
    counts = send(broker, events) if events else {}
    if held:
        counts["already held, not sent"] = held
    if quiet:
        counts["notices told already"] = counts.get("notices told already", 0) + quiet
    return counts


def cover(reader: Reader, broker: str, tenant: str, ticks: list, ask_ledgers=None) -> tuple[list, dict, int]:
    """Each tick in turn: its events (with the ledgers' of its time), then,
    only once they all got through, its marker. The newest tick also brings
    what is read now (calls, wakes, the trackers' index, the calendar). A
    tick whose marker the store already holds was covered by another run:
    this one stops there, since that run goes on in the same order.
    (covered tick ids, counts, events made)."""
    # A tick the GitHub allowance stopped before it planned carries its
    # allowance alone (`unplanned`): the plans, the ledgers' split and what
    # is read now go by the planned ticks.
    planned = [t for t in ticks if t.planned]
    covered, totals, made = [], {}, 0
    told: set = set()               # the day's notices sent or held (untold)
    newest = planned[-1] if planned else None
    if newest is not None:
        ledgers = read_ledgers(reader, ask_ledgers)
        base = context(reader, newest.plan, tenant, ledgers)
        from_ledgers = ledger_events(reader, base, ledgers, newest.plan)
        split = dict(zip((t.id for t in planned), by_tick(from_ledgers, planned)))
        missing = left_out(base, ledgers, from_ledgers, reader.now)
        _saying["left_out"] = left_out_words(missing)
        if missing["out"]:
            reader.warnings.append(f"{missing['out']} of the {missing['lines']} ledger lines of the last hour told the session store nothing: "
                                   + ", ".join(f"{count} {why} ({LEFT_OUT_WORDS[why]})" for why, count in sorted(missing["why"].items()))
                                   + f"; such as {', '.join(missing['examples'])}")
        # Who writes each ticket, for its posts in the line channels (agentlib/workposts.py): its first start line's ghost.
        writers = {} if reader.backfill or ledgers.registry is None else workposts.writers_of(
            sessions.ghost_events(base, ledgers.registry, ledgers.checked.get("runs") or [], [], {}, {}, set()))
    for n, tick in enumerate(ticks):
        if n:
            held, _why = held_keys(broker, "wakes", [marker_key(tick.id)])
            if held and marker_key(tick.id) in held:
                print(f"Tick {tick.id} was covered by another run: it goes on from there.")
                break
        if not tick.planned:
            sent = unplanned(reader, broker, tenant, tick)
            if sent is None:
                break
            totals, made = _add(totals, sent[0]), made + sent[1]
            covered.append(tick.id)
            continue
        ctx = base if tick is newest else context(reader, tick.plan, tenant, ledgers)
        firing = firing_events(tenant, tick.run, tick.by)
        marker = [e for e in firing if e["source"]["key"] == marker_key(tick.id)]
        events = split[tick.id] + tick_events(reader, ctx, tick.plan, tick.feed, tenant, ledgers, tick.at) + [e for e in firing if e not in marker]
        # The tick's fleet reading, and the failed ticks before it (docs/sessions.md, "The fleet").
        events += fleet_events_of(reader, tenant, tick)
        if tick is newest:
            # A founders' call (docs/sessions.md, "Where work came from"),
            # and what wakes the system (agentlib/wakes.py): read now.
            events += call_events(reader, tenant) + wake_events(reader, tenant)
            # The shift doctor's alert-level findings and the lab's alarms that stood past
            # their time, for the founders' channel (agentlib/alertevents.py): read now.
            events += alert_events(reader, tenant)
        events = sessions.order(events)
        if tick is newest:
            # After everything else, in its own order: each project's pass ends
            # with its `tracker.synced`, which must come after the pass's entries.
            events += tracker_events(broker, reader.cfg, tenant, reader.now, reader.warnings, cards=tick.plan.get("owner_cards"),
                                     refs={"linear": tick.plan.get("linear_refs") or {}}, coming=tick.plan.get("next_up"),
                                     decided=tick.plan.get("lead_decided"))
            events += calendar_events(broker, tenant, reader.now, reader.warnings)
            # The company's goals, keyed by what they say: an unchanged goals.md sends nothing new (agentlib/goalsfeed.py).
            events += goalsfeed.load_events(tenant, reader.now, reader.warnings)
        made += len(events)
        try:
            # A new pull request's diff: its summary on the event, the diff itself after it.
            events, diffs = attach_diffs(reader, broker, events)
            counts = deliver(broker, events, told)
            if diffs:
                sent = send_diffs(broker, diffs, reader.warnings)
                print(f"Tick {tick.id}, diffs: " + (", ".join(f"{k} {v}" for k, v in sorted(sent.items())) or "none taken") + ".")
            # Comments that steer: an allowed actor's comments on tickets, into the
            # work's mailbox (docs/sessions.md, "Comments that steer").
            steers = steers_of(ctx, (tick.plan.get("status") or {}).get("comments") or [])
            if steers:
                steered = send_steers(broker, steers, reader.warnings)
                print(f"Tick {tick.id}, comments that steer: " + (", ".join(f"{k} {v}" for k, v in sorted(steered.items())) or "none taken") + ".")
            if tick is newest:
                # What each scheduled run did, in the company's jobs channel (docs/sessions.md, "The jobs channel").
                posted = send_job_posts(broker, job_posts_of(reader, tenant, events), reader.warnings)
                if posted:
                    print("Jobs channel: " + ", ".join(f"{k} {v}" for k, v in sorted(posted.items())) + ".")
            if not reader.backfill:
                # The ghosts' work as conversation in the line channels, from the same records (docs/sessions.md, "Work in the channels").
                modules, repo_line = workposts.lines_of(ctx, events)
                posts = workposts.posts_of(ctx, events, tick.plan, ledgers.registry, writers, reader.now, modules, repo_line, feed=tick.feed)
                status = workposts.status_post(ctx, tick.plan, tick.feed, reader.now, reader.cfg.timezone, reader.cfg.business) if tick is newest else None
                said = send_work_posts(broker, ([status] if status else []) + posts, reader.warnings)
                if said:
                    print(f"Tick {tick.id}, the line channels: " + ", ".join(f"{k} {v}" for k, v in sorted(said.items())) + ".")
                if tick is newest:
                    # What each card waits on, is part of, came from (docs/sessions.md, "Card edges").
                    complete, edges = workposts.edges_of(ctx, tick.plan)
                    kept = send_edges(broker, complete, edges, reader.warnings)
                    if kept:
                        print("Card edges: " + ", ".join(f"{k} {v}" for k, v in sorted(kept.items())) + ".")
                # What relates to what: a pull request and its ticket, a ticket and its tracker item (docs/sessions.md, "Links").
                linked = send_links(broker, ticklinks.links_of(events), reader.warnings)
                if linked:
                    print(f"Tick {tick.id}, links: " + ", ".join(f"{k} {v}" for k, v in sorted(linked.items())) + ".")
            # Only now the marker: the store's cursor never says more than it holds.
            if marker:
                marked = send(broker, marker)
                if not any(k in marked for k in ("appended", "duplicate", "unchanged")):
                    reader.warnings.append(f"tick {tick.id}'s marker was not kept ({', '.join(sorted(k for k in marked if k not in ('reasons', 'again')))}): "
                                           "the next run covers it again")
                counts = _add(counts, marked)
        except NotSent as error:
            # What got through stays (each key once); the marker did not go, so
            # the next run starts at this tick again, and nothing after it went.
            reader.warnings.append(f"tick {tick.id} did not reach the session store: {error}; the next run starts there again")
            break
        totals = _add(totals, counts)
        covered.append(tick.id)
    return covered, totals, made


def unplanned(reader: Reader, broker: str, tenant: str, tick: Tick) -> tuple | None:
    """A tick the GitHub allowance stopped before it planned: its allowance
    (agentlib/alertevents.py) and its firing, then its marker. (counts,
    events made), or None when it did not get through (the next run starts
    there again)."""
    firing = firing_events(tenant, tick.run, tick.by)
    marker = [e for e in firing if e["source"]["key"] == marker_key(tick.id)]
    events = alertevents.allowance_events(tenant, tick.allowance, tick.at) + [e for e in firing if e not in marker]
    try:
        counts = send(broker, events) if events else {}
        if marker:
            counts = _add(counts, send(broker, marker))
    except NotSent as error:
        reader.warnings.append(f"tick {tick.id} did not reach the session store: {error}; the next run starts there again")
        return None
    print(f"Tick {tick.id}: no plan, the GitHub allowance stopped it; its allowance went to the store.")
    return counts, len(events) + len(marker)


def alert_events(reader: Reader, tenant: str) -> list:
    """The shift doctor's `block` findings that stood past their time and
    the lab's alarms firing past theirs, from the doctor's saved state
    (agentlib/alertevents.py). A state that cannot be read sends nothing."""
    state = doctor_state(reader)
    if not isinstance(state, dict):
        return []
    return alertevents.doctor_events(tenant, state, reader.now) + alertevents.alarm_events(tenant, tenant, state, reader.now)


def _add(one: dict, other: dict) -> dict:
    out = dict(one)
    for kind, count in other.items():
        if kind == "reasons":
            for reason, n in count.items():
                out.setdefault("reasons", {})
                out["reasons"][reason] = out["reasons"].get(reason, 0) + n
        elif kind == "again":
            out.setdefault("again", []).extend(count)
        else:
            out[kind] = out.get(kind, 0) + count
    return out


WHOLE_WORDS = "WHOLE COPY:"
# What GitHub must still leave this hour before one starts: it took up to 735 calls on 2026-12-25, and the approvals about 20.
WHOLE_CALLS = 1000


def whole_said(reader: Reader) -> str:
    """What the run a person asked for a whole copy says last (docs/sessions.md, "One whole copy, when asked"). NotSent when a
    ledger's copy is not whole and alike: whoever waits for it must see that on the run itself."""
    if reader.forge:
        raise NotSent("a whole copy is made at GitHub: the comments are there")
    if reader.unlike:
        raise NotSent("NOT WHOLE: " + "; ".join(f"{title}: {why}" for title, why in sorted(reader.unlike.items())))
    return f" {WHOLE_WORDS} all {len(ledgerstore.LEDGERS)} ledgers match, and each one a comment's edit or deletion can end was read from its first comment."


def run(backfill: bool, wanted: int | None = None, whole: bool = False) -> str:
    cfg = config.load()
    if cfg.accounts_source != "broker":
        return f"accounts.source is `{cfg.accounts_source}`: there is no broker, so nothing goes to the session store."
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not broker:
        return "AGENT_BROKER_URL is not set: nothing goes to the session store."
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotSent("repository variable AGENT_BROKER_URL is not an address like http://host:port (docs/setup.md)")
    runtime.require_control_repo(cfg)
    forge = brokerclient.on_forge()
    gh = NoGitHub() if forge else runtime.github_from_env("CONTROL_TOKEN")
    reader = Reader(gh, cfg, runtime.now(), backfill, whole)
    reader.broker = broker
    if whole and not forge:
        left = (gh.rate_allowance().get("core") or {}).get("remaining")
        if left is None or left < WHOLE_CALLS:
            raise NotSent(f"NOT WHOLE: GitHub leaves this repository's runs {left if left is not None else 'an unknown number of'} calls this hour, and a whole copy "
                          f"needs up to {WHOLE_CALLS}: start it again after the hour")
    tenant = broker_name(cfg.business)
    try:
        ticks, said = pending_forge(broker) if forge else pending(reader, broker, wanted)
    except GitHubError as error:
        raise NotSent(f"tick.yml's runs or kept files could not be read ({error.status})") from None
    for line in said:
        print(line)
    if not ticks:
        # The ledgers go into the store even with no tick to cover. A tick whose Plan ran out of time keeps no file
        # and is passed over; without this, ticks like that took no copy, Plan read every ledger whole from GitHub
        # because the copy was old, ran out of time again, and kept the copy old (2026-12-19 18:10-20:53 UTC: 14
        # ticks in a row, load_ledgers 250 s and more of each).
        stored = "" if backfill else reader.use_store(broker)
        copied = copy_ledger_or_warn(reader, broker)
        for warning in reader.warnings:
            print(f"::warning::{prompts.one_line(warning, 300)}")
        what = (said[-1] + " " if said and not backfill else "") + (f"No tick to cover; the ledgers copied ({stored}). " if stored else "")
        runtime.summary(f"### Session store\n\n{what}{copied}\n")
        return what + copied + (whole_said(reader) if whole else "")
    stored = reader.use_store(broker)
    try:
        covered, counts, made = cover(reader, broker, tenant, ticks, ask_ledgers=lambda keys: held_keys(broker, "gh-ledger", keys)[0])
    except Unchecked:
        # The runs it did ask GitHub for go into the store before it stops, so the next run asks
        # only the rest (2026-12-14: the store lacked 238 runs and the cap is RUN_ASKS_MOST; without
        # this every run asked the same first ones and stopped, and nothing reached the store again).
        keep_asked(reader, broker)
        raise
    # The Runs ledger into the store's own table, with this run's read of it.
    copied = copy_ledger_or_warn(reader, broker)
    for warning in reader.warnings:
        print(f"::warning::{prompts.one_line(warning, 300)}")
    reasons = counts.pop("reasons", {})
    counts.pop("again", None)
    if reasons:
        print(f"::warning::the session store refused some events: {prompts.one_line(json.dumps(reasons, sort_keys=True), 400)}")
    words = ", ".join(f"{n} {k}" for k, n in sorted(counts.items()))
    what = "Backfill" if backfill else "This run"
    span = f"tick {covered[0]}" if len(covered) == 1 else f"ticks {covered[0]} to {covered[-1]} ({len(covered)})" if covered else "no tick"
    checked = (f"; {reader.checked} run(s) checked: {reader.runs_kept} kept runs read from the store, {reader.runs_listed} from GitHub's "
               f"newest list, {reader.runs_asked} asked one by one; {stored}")
    missed = "" if len(covered) == len(ticks) else f"; {len(ticks) - len(covered)} tick(s) left for the next run"
    runtime.summary(f"### Session store\n\n{what}: {span}, {made} events ({words}){checked}{missed}.\n\n{copied}\n")
    return f"{what}: {span}, {made} events for the session store ({words}){checked}{missed}. {copied}" + (whole_said(reader) if whole else "")


# The control repository's completed runs, kept once (docs/sessions.md, "Runs
# kept once"): how far back the store keeps them (the furthest a ledger is
# read), the pages of GitHub's run list one pass reads forward and back, the
# jobs of the work and review runs (the doctor's arch check) read in one pass,
# and the workflows whose runs' jobs are kept.
RUNS_KEPT_DAYS = 186
RUNS_FORWARD_PAGES = 10
RUNS_BACK_PAGES = 5
RUNS_JOBS_A_PASS = 40
JOBS_KEPT_FOR = (".github/workflows/work.yml", ".github/workflows/review.yml")
RUN_FIELDS = ("id", "name", "display_title", "path", "head_branch", "head_sha", "event", "status", "conclusion", "created_at", "updated_at",
              "run_started_at", "run_attempt", "workflow_id")
# A job's fields the doctor reads (scripts/doctor.py `jobs` and `arch`): its
# lanes' waits are from `created_at` to `started_at`.
JOB_FIELDS = ("id", "name", "status", "conclusion", "created_at", "started_at", "completed_at", "labels", "runner_name")


def copy_runs(reader: Reader, broker: str) -> str:
    """The control repository's completed runs into the store, each once
    (ticket 732 follow-up): forward from the newest the store keeps (an hour
    before it, for runs that finished late), and back, a few pages a pass,
    until it keeps RUNS_KEPT_DAYS. Each run is one row of GitHub's run list
    (100 a call), never a call of its own; with each new work or review run,
    its jobs, once, for the doctor. A re-run (the same run id, a new
    run_attempt, a new conclusion and end) the list shows is kept again, as
    its own row, and its jobs read again; readers take each run's newest
    attempt. One line for the run's summary; NotSent
    when the store cannot be reached."""
    org, control = reader.cfg.org, reader.cfg.control_repo
    meta = ledger_post(broker, "/v1/sessions/runs/read", {"schema": 1, "repo": control, "ids": []})
    newest, oldest = meta.get("newest"), meta.get("oldest")
    floor = reader.now - timedelta(days=RUNS_KEPT_DAYS)
    since = markers.parse_time(newest) - timedelta(hours=1) if newest else reader.now - timedelta(days=1)
    windows = [(f">={markers.iso(since)}", RUNS_FORWARD_PAGES)]
    start = markers.parse_time(oldest) if oldest else reader.now - timedelta(days=1)
    if start > floor:
        windows.append((f"{markers.iso(max(floor, start - timedelta(days=7)))}..{markers.iso(start)}", RUNS_BACK_PAGES))
    runs: dict = {}
    for created, pages in windows:
        try:
            found = reader.gh.paginate(f"repos/{org}/{control}/actions/runs", {"status": "completed", "created": created}, key="workflow_runs",
                                       max_pages=pages)
        except GitHubError as error:
            reader.warnings.append(f"the control repository's runs could not be listed ({error.status})")
            continue
        for run in found:
            if isinstance(run, dict) and run.get("status") == "completed" and isinstance(run.get("id"), int):
                runs[run["id"]] = {key: run.get(key) for key in RUN_FIELDS if run.get(key) is not None}
                runs[run["id"]].setdefault("run_attempt", 1)
    # And the older ones the ledgers' lines named that the store did not have: asked of GitHub this run, kept now.
    # Their jobs are not read: the doctor's arch check reads the last day's (2026-12-14 21:2xZ: the first run to
    # keep them read 40 old runs' jobs, and the post of those jobs was more than the broker answered).
    listed = set(runs)
    for run_id, run in reader.asked_records.items():
        if run_id not in runs:
            runs[run_id] = {key: run.get(key) for key in RUN_FIELDS if run.get(key) is not None}
            runs[run_id].setdefault("run_attempt", 1)
    kept = held = refused = 0
    fresh = []
    records = sorted(runs.values(), key=lambda r: r["id"])
    for at in range(0, len(records), 400):
        answer = ledger_post(broker, "/v1/sessions/runs", {"schema": 1, "repo": control, "runs": records[at:at + 400]})
        for result in answer.get("results") or []:
            word = result.get("result") if isinstance(result, dict) else ""
            kept += word == "kept"
            held += word == "held"
            refused += word == "refused"
            if word == "kept":
                fresh.append(result.get("run_id"))
    # The jobs of the new work and review runs: what the doctor's arch check reads, once each.
    jobs, asked = [], 0
    for run_id in fresh:
        if (run_id not in listed or str(runs.get(run_id, {}).get("path", "")).split("@")[0] not in JOBS_KEPT_FOR
                or asked >= RUNS_JOBS_A_PASS):
            continue
        asked += 1
        try:
            found = reader.gh.paginate(f"repos/{org}/{control}/actions/runs/{int(run_id)}/jobs", key="jobs", max_pages=1)
        except GitHubError:
            continue
        jobs.append({"run_id": run_id, "run_attempt": int(runs[run_id].get("run_attempt") or 1),
                     "jobs": [{key: job.get(key) for key in JOB_FIELDS if job.get(key) is not None} for job in found if isinstance(job, dict)]})
    if jobs:
        ledger_post(broker, "/v1/sessions/runs", {"schema": 1, "repo": control, "jobs": jobs})
    total = int(meta.get("count") or 0) + kept
    return (f"Runs kept once: {kept} new, {held} held already" + (f", {refused} refused" if refused else "") + (f", {len(jobs)} runs' jobs" if jobs else "")
            + f" ({total} kept" + (f", back to {oldest[:10]}" if oldest else "") + ").")


def keep_asked(reader: Reader, broker: str) -> int:
    """The completed runs `ok` asked GitHub for this run, into the store's
    runs (as `copy_runs` posts them with the listed ones), for a run that
    stops before its copy: how many the store kept; 0 when it is away."""
    records = sorted(({key: run.get(key) for key in RUN_FIELDS if run.get(key) is not None} | {"run_attempt": run.get("run_attempt") or 1}
                      for run in reader.asked_records.values()), key=lambda r: r["id"])
    kept = 0
    try:
        for at in range(0, len(records), 400):
            answer = ledger_post(broker, "/v1/sessions/runs", {"schema": 1, "repo": reader.cfg.control_repo, "runs": records[at:at + 400]})
            kept += sum(1 for result in answer.get("results") or [] if isinstance(result, dict) and result.get("result") in ("kept", "held"))
    except NotSent:
        return 0
    print(f"Before stopping: {kept} of the {len(records)} run(s) asked of GitHub went into the store, so the next run does not ask them again.")
    return kept


def copy_ledger_or_warn(reader: Reader, broker: str) -> str:
    """`copy_ledger` for each ledger the store keeps (Runs, Reviews,
    Accounts), each one's failure a warning on the run (Plan falls back to
    GitHub for a ledger whose copy is not current; the next run sends the
    same lines). One line each, for the run's summary."""
    if brokerclient.on_forge():
        return "Nothing is copied on the forge: the ledgers' lines are written to the store itself."
    said = []
    for ledger, title in ledgerstore.LEDGERS.items():
        try:
            words = copy_ledger(reader, broker, ledger)
        except NotSent as error:
            reader.unlike[title] = "not copied"
            reader.warnings.append(f"the {title} ledger was not copied into the session store: {error}")
            said.append(f"{title} ledger: not copied into the store ({prompts.one_line(str(error), 200)}).")
            continue
        # A ledger with nothing new that matches its mirror is counted, not said.
        if title not in reader.quiet:
            said.append(words)
    if reader.quiet:
        said.append(f"{len(reader.quiet)} other ledger(s) match their mirrors, nothing new" + (f"; {reader.skipped} issue(s) not read, unchanged since the last copy"
                                                                                               if reader.skipped else "") + ".")
    try:
        cut_refused(reader, broker)
    except NotSent as error:
        reader.unlike["Lines the store refuses"] = "not written"
        reader.warnings.append(f"what stands on the forge for the lines the store refuses was not written: {error}")
    # The control repository's completed runs, kept once (ticket 732 follow-up).
    try:
        said.append(copy_runs(reader, broker))
    except NotSent as error:
        reader.warnings.append(f"the control repository's runs were not kept in the session store: {error}")
        said.append(f"Runs kept once: not this run ({prompts.one_line(str(error), 200)}).")
    return " ".join(said)


def main(argv=None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    whole = not arguments and runtime.env("SESSIONS_WHOLE") == "true"
    try:
        if arguments[:1] == ["--keep"]:
            if len(arguments) != 4:
                raise NotSent("usage: session_tick.py --keep <plan.json> <feed.json> <directory>")
            print(keep(*arguments[1:]))
            return 0
        if arguments[:1] == ["--hand-over"]:
            if len(arguments) != 2:
                raise NotSent("usage: session_tick.py --hand-over <directory>")
            print(hand_over(arguments[1]))
            return 0
        if arguments == ["--ring"]:
            print(ring())
            return 0
        backfill = "--backfill" in arguments or runtime.env("SESSIONS_BACKFILL") == "true"
        if [a for a in arguments if a != "--backfill"]:
            raise NotSent("usage: session_tick.py [--backfill] | --keep <plan.json> <feed.json> <directory> | --ring")
        wanted = runtime.env("SESSIONS_TICK")
        said = run(backfill, int(wanted) if wanted.isdigit() and len(wanted) <= 20 else None, whole)
        print(said)
        if whole and WHOLE_WORDS not in said:
            raise NotSent("NOT WHOLE: nothing was copied")
    except BaseException as error:  # noqa: BLE001  (a display: nothing here may fail a job, not even a stray exit)
        if isinstance(error, KeyboardInterrupt):
            raise
        if isinstance(error, runtime.Stop):
            return 1 if whole else 0
        words = str(error) if isinstance(error, NotSent) else f"{type(error).__name__}: {error}"
        print(f"::{'error' if whole else 'warning'}::the session store was not told what the fleet did: {prompts.one_line(words, 500)}")
        # A person waits for the whole copy, and goes on with the engine's move only after it: that run says so by failing.
        return 1 if whole else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
