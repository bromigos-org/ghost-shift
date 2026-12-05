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
    lines cost a call each (`Reader.learn`);
  * tick.yml's recent runs and their `sessions-input` artifacts.

After the ticks, the Runs, Reviews and Accounts ledgers themselves go into
the store's own table (`copy_ledger`, docs/sessions.md "The ledgers in the
store"; the related change): every line of this month's and last month's issues the
store lacks (the Accounts ledger: since its last complete copy, at most its
last 8 days), whole and once by its comment's id (the first run is the
backfill), and then the store's lines compared with the mirror's, the
comparison kept in the store. A mismatch is a warning.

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

import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.request
import zipfile
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import callevents, desk as desklib  # noqa: E402
from agentlib import brokerclient, calendarfeed, config, goalsfeed, jobposts, workposts, ghosts, ghosttickets, leadtickets, markers, prompts, runtime, schedcatalog, schedules, sessions, starts, storesources, trackerindex, trackers, wakes  # noqa: E402
from agentlib import ticklinks  # noqa: E402  (its own line: the long import above changes often)
from agentlib import doctor as doctor_mod  # noqa: E402
from agentlib import ledgerstore, publicguard, stepdiff  # noqa: E402
from agentlib import pagefile  # noqa: E402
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
# The most ticks one run covers; the rest wait for the next run (which the
# tick that is running, or the schedule, starts).
MAX_TICKS = 12
# What the store needs of a plan (everything `collect` reads, and no more).
PLAN_KEYS = ("repos", "status", "accounts", "keeper", "keeper_lines", "unstick_lines", "notices", "triage_decisions", "waiting_on", "lane_by_itself", "shipped",
             "owner_cards", "linear_refs",
             # The work in the line channels and the cards' edges (agentlib/workposts.py): the Ready tickets line for the
             # daily status, the messages between ghosts, what each ticket waits on and is part of.
             "ready_held", "ghost_messages", "card_edges",
             # The work slots and the runs on each runner set, for the fleet row (agentlib/storesources.py `fleet_events`).
             "fleet", "execution")
BYS = ("heartbeat", "bell", "review", "work")


class NotSent(Exception):
    """Why the events did not reach the store. For the run's log; never a token."""


def broker_name(business: str) -> str:
    """The broker's name for the business (broker.py: lower case, other
    characters as hyphens), which is the store's tenant."""
    out = "".join(c if c.isalnum() and c.isascii() else "-" for c in business.lower()).strip("-")
    return out or "business"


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

    def __getattr__(self, name):
        return getattr(self._gh, name)


class Reader:
    """The control repository's ledgers and runs, read once each."""

    def __init__(self, gh, cfg, now, backfill: bool):
        self.gh, self.cfg, self.now, self.backfill = gh, cfg, now, backfill
        self.org, self.control = cfg.org, cfg.control_repo
        self._runs: dict = {}
        self._listed = _Listed(gh)
        self.branch = (gh.repo(self.org, self.control) or {}).get("default_branch") or "main"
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

    def comments(self, title: str, months: int = 2) -> list:
        if (title, months) in self._comments:
            return list(self._comments[(title, months)])
        try:
            found = runtime.ledger_comments(self._listed, self.cfg, title, self.now, months=months)
        except GitHubError as error:
            self.warnings.append(f"the {title} ledger could not be read ({error.status})")
            self.failed.add(title)
            return []
        self._comments[(title, months)] = found
        return list(found)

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

    def ok(self, run: int, files: tuple, at, comment: dict | None = None) -> bool:
        """Did a run of one of these workflow files write this line? A line
        the store holds did (`learn`), without asking GitHub again."""
        if comment is not None and sessions.ledger_key(comment) in self.trusted:
            return True
        if not run:
            return False
        if run not in self._runs:
            try:
                self._runs[run] = self.gh.workflow_run(self.org, self.control, run)
            except GitHubError:
                self._runs[run] = None
        try:
            return starts.checked_run(self.gh, self.org, self.control, run, self._runs[run], files, self.branch, at=at)
        except GitHubError:
            return False

    @property
    def checked(self) -> int:
        """How many runs were asked of GitHub."""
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
    if ask is not None:
        everything = out.lead_comments + [c for cs in out.tracker_comments.values() for c in cs] + out.ghost_comments + out.run_comments + out.review_comments
        media = {c.get("id") for _e, c in each(out.review_comments, lambda cs: markers.media_entries(cs, bot))}
        out.learned = reader.learn(everything, ask, media)
    else:
        out.learned = 0
    out.lead = [(e, c) for e, c in each(out.lead_comments, lambda cs: leadtickets.lines(cs, bot))
                if e["issue"] and reader.ok(e["run"], ("tick.yml",), e["at"], c)]
    out.tracked = {}
    for source in trackers.SOURCES:
        out.tracked[source.kind] = [(e, c) for e, c in each(out.tracker_comments[source.kind], lambda cs, s=source: s.lines(cs, bot))
                                    if reader.ok(e["run"], ("tick.yml",), e["at"], c)]
    # A line that filed nothing is no event and tells nothing: it is not checked.
    out.ghost_tickets = [(e, c) for e, c in each(out.ghost_comments, lambda cs: ghosttickets.lines(cs, bot))
                         if e["outcome"] != "never" and reader.ok(e["run"], ("tick.yml",), e["at"], c)]
    # Lines of an issue whose session no plan can know (its repository's
    # number is not known) are no event and number nothing else: they are
    # checked once a plan names their repository (`_anchored`).
    out.runs_raw = [(e, c) for e, c in each(out.run_comments, lambda cs: markers.run_entries(cs, bot)) if e["kind"] in ("start", "handover", "cancel")]
    out.reviews_raw = each(out.review_comments, lambda cs: markers.ledger_entries(cs, bot))
    out.review_starts = [(e, c) for e, c in each(out.run_comments, lambda cs: markers.review_starts(cs, bot))
                         if reader.ok(e["run"], ("tick.yml",), e["at"], c)]
    out.decisions_raw = each(out.review_comments, lambda cs: markers.decision_entries(cs, bot))
    out.contracts_raw = each(out.review_comments, lambda cs: markers.contracts(cs, bot))
    out.stored_raw = each(out.review_comments, lambda cs: markers.media_entries(cs, bot))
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

    out = ledgers.checked
    runs = []
    for entry, comment in ledgers.runs_raw:
        files = ("work.yml",) if entry["kind"] == "handover" else ("tick.yml",)
        if known(entry["repo"], entry["issue"]) and reader.ok(entry["run"], files, entry["at"], comment):
            runs.append((entry, comment))
    out["runs"] = runs
    out["reviews"] = [(e, c, markers.parse_review_marker(c.get("body") or "") or {}) for e, c in ledgers.reviews_raw
                      if known(e.repo, e.issue) and reader.ok(e.run, ("work.yml", "review.yml"), e.at, c)]
    out["decisions"] = [(e, c) for e, c in ledgers.decisions_raw if known(e["repo"], e["issue"]) and reader.ok(e["run"], ("work.yml",), e["at"], c)]
    out["contracts"] = [(e, c) for e, c in ledgers.contracts_raw if known(e["repo"], e["issue"]) and reader.ok(e["run"], ("work.yml",), e["at"], c)]
    # A work run's stored files, and since the desk (docs/desk.md) a desk
    # run's, on its call page in this repository.
    out["stored"] = [(e, c) for e, c in ledgers.stored_raw
                     if known(e["repo"], e["issue"]) and (reader.ok(e["run"], ("work.yml",), e["at"], c)
                                                          or (e["repo"] == cfg.control_repo and reader.ok(e["run"], ("desk.yml",), e["at"], c)))]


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
    own = os.environ.get("GITHUB_REPOSITORY_ID", "")
    if own.isdigit() and int(own) > 0:
        repo_ids.setdefault(cfg.control_repo, int(own))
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
    return ctx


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
    events += recent(sessions.review_events(ctx, reviews, legacy, seats))
    events += recent(sessions.ghost_events(ctx, ledgers.registry, runs, ledgers.review_starts, issue_of, kinds, second_seats))
    events += sessions.review_start_events(ctx, sessions.since(ledgers.review_starts, window), issue_of, legacy)
    events += sessions.decision_events(ctx, sessions.since(checked["decisions"], window))
    events += sessions.ghost_ticket_events(ctx, sessions.since(ledgers.ghost_tickets, window))
    events += sessions.contract_events(ctx, sessions.since(checked["contracts"], window))
    events += sessions.media_events(ctx, sessions.since(checked["stored"], window))
    return events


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
        events += sessions.carried_event(ctx, feed)
    # Closed some other way than a ghost's merge: the session is resolved.
    events += sessions.closed_events(ctx, (plan.get("status") or {}).get("closed") or [], feed, plan.get("keeper") if isinstance(plan.get("keeper"), dict) else None)
    events += sessions.released_events(ctx, (plan.get("status") or {}).get("released") or [], feed)
    events += catalog(reader, tenant, feed, ledgers.registry, ledgers.run_comments, titles=ctx.titles)
    # The accounts' usage (from the feed) and what each project shipped (from
    # the plan's `shipped`, agentlib/shipments.py): docs/sessions.md, "Accounts and releases".
    events += storesources.account_events(tenant, feed)
    # The ChatGPT plan and the Copilot plan's month, beside the accounts (the related change).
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
    """`call.item` from the wrap-up digests of the last CALL_DAYS and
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
    own = os.environ.get("GITHUB_REPOSITORY_ID", "")
    try:
        repo_id = int(own) if own.isdigit() else (reader.gh.repo(cfg.org, cfg.control_repo) or {}).get("id")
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
        except GitHubError as error:
            reader.warnings.append(f"the owners-only job {job.id} names no page session this tick: its issue could not be read ({error.status}); "
                                   "its page is refused until it does")
            continue
        anchor = ghosts.fleet_anchor(repo_id, (issue or {}).get("number"))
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


def catalog(reader: Reader, tenant: str, feed: dict | None, registry, run_comments: list, titles: dict | None = None) -> list:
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
                page_titles[job.id] = pagefile.load(config.repo_root(), job.id)["title"]
            except (pagefile.PageFileError, OSError, ValueError, KeyError):
                pass                     # its page file did not read: the screen shows the page by its job
    events = schedcatalog.catalog_events(tenant, ghosts.tenant_slug(cfg.business), schedule_list, feed, registry, cfg.timezone,
                                         cfg.limit("schedule_window_hours"), reader.now, cfg.schedule_model, cfg=cfg,
                                         titles=titles, page_titles=page_titles, page_anchors=page_anchors(reader, schedule_list))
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


MAX_INDEX_BYTES = 4 * 1024 * 1024
# How far ahead the business's own calendar reaches on the store's calendar.
CALENDAR_DAYS = 14


def tracker_events(broker: str, cfg, tenant: str, now, warnings: list, ask=None, cards=None, refs=None) -> list:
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
        events += trackerindex.index_events(tenant, kind, document, word, cfg.timezone, now, known, cards=cards, refs=refs,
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
SCREEN_KEYS = ("purpose", "category", "skip_unchanged", "quiet_hours", "runner", "note", "template", "last_run.started_by", "last_run.duration_s",
               # A late run of a missed slot (docs/schedules.md, "When a job is due").
               "last_run.late",
               # The job's own screen (docs/sessions.md, "Schedules"): its page, what a run filed, its plan.
               "page", "page_title", "last_run.filed", "last_run.plan")
NEWER_KEYS = {"attempt.started": ("family", "writer"), "review.verdict": ("model",), "account.usage": ("scheduled_pct", "coding_pct", "five_hour_pct", "five_hour_resets_at", "five_hour_as_of"),
              "schedule.changed": ("last_run.wrote", "last_run.for", "last_run.failures") + SCREEN_KEYS,
              "schedule.registered": ("last_run.wrote", "last_run.for", "last_run.failures") + SCREEN_KEYS,
              # The owner's card words (docs/sessions.md, "Cards"): the card arrives by itself once the store is pinned.
              "tracker.item": ("card",),
              # Why a card waits (docs/sessions.md, "Why it waits"): the card says it by itself once the store is pinned.
              "state.changed": ("held",)}


def older_store_copy(event: dict, reason: str) -> dict | None:
    """The same record without the keys an older store refused, keyed by what
    is left; None when that is not why it was refused, or nothing is left out."""
    newer = NEWER_KEYS.get(event.get("type"))
    if not newer or "key_not_allowed:" not in str(reason):
        return None
    if (event.get("payload") or {}).get("audience") == "owners" or (event.get("payload") or {}).get("keep_days"):
        # An owners-only job is never sent without its audience: a store from
        # before it would show the job to members (docs/schedules.md, "Owners only").
        # Only its page's session may go (a store from before it): the job
        # then goes as it did, and its page waits for the newer store.
        if str(reason).endswith("key_not_allowed:page_session") and "page_session" in (event.get("payload") or {}):
            payload = {k: v for k, v in event["payload"].items() if k != "page_session"}
            prefix = str(event["source"]["key"]).rsplit("/", 1)[0]
            return dict(event, payload=payload, source=dict(event["source"], key=f"{prefix}/{schedcatalog._digest(payload)}"))
        return None
    payload = json.loads(json.dumps(event.get("payload") or {}))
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
    if event.get("type") == "attempt.started":
        # Its key names its ledger line, not its content: it stays.
        return dict(event, payload=payload)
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
_sleep = time.sleep


def held_keys(broker: str, adapter: str, keys: list) -> tuple[set | None, str]:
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
        waits = list(HELD_RETRY_WAITS)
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
            if not waits:
                return None, why
            print(f"Which keys the session store holds: {why}; asking again.", flush=True)
            _sleep(waits.pop(0))
        found = answer.get("held") if status == 200 and isinstance(answer, dict) else None
        if not isinstance(found, list):
            return None, f"the account broker or the session store is older than this tick (held: {status})"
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


def send(broker: str, events: list, again: int = 2) -> dict:
    """The batches, each with a fresh identity token. Counts of the
    receipts' statuses; NotSent at the first batch that did not get through.
    A record an older store refused for a newer key goes once more without it
    (one line says so)."""
    counts: dict = {}
    retry: list = []
    dropped: set = set()
    for batch in sessions.batches(events):
        payload = json.dumps({"schema": 1, "events": batch}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        identity = fresh_identity(broker)
        request = urllib.request.Request(f"{broker}/v1/sessions/events", data=payload, method="POST", headers={
            "Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-session-tick"})
        try:
            status, answer = brokerclient.answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=60)
        except OSError as error:
            raise NotSent(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
        if status in OLDER_BROKER:
            raise NotSent("the account broker has no session store relay (404): it is older than this workflow, or the lab has not set its "
                          "session store address yet (helm/agent-broker `sessions`)")
        if status not in (200, 409):
            reasons = {403: "the account broker refused this job's identity", 400: "the account broker or the store did not take the batch",
                       502: "the session store did not answer as the broker expected", 503: "the session store, or its writer token, is not there right now"}
            raise NotSent(reasons.get(status, f"the account broker answered {status}"))
        receipts = answer.get("receipts") or []
        for n, receipt in enumerate(receipts):
            kind = str((receipt or {}).get("status") or "unknown")[:20] if isinstance(receipt, dict) else "unknown"
            older = ((older_session_copy(batch[n], receipt.get("reason")) or older_store_copy(batch[n], receipt.get("reason")))
                     if again and kind == "refused" and len(receipts) == len(batch) else None)
            if older is not None:
                if older.get("session") != batch[n].get("session"):
                    dropped.add("the call its work came from")
                else:
                    dropped.update(NEWER_KEYS.get(older["type"], ()))
                retry.append(older)
                continue
            if kind == "refused" and batch[n].get("type") in ("keeper.waiting", "keeper.carried", "keeper.notice") \
                    and str(receipt.get("reason") or "").startswith(sessions.WAITING_OLDER_STORE):
                kind = "waits_for_store"            # a store from before `keeper.waiting`: it comes once the store is pinned
            elif (kind == "refused" and batch[n].get("type") == "ref.added" and (batch[n].get("payload") or {}).get("provider") == "linear"
                  and str(receipt.get("reason")) == "ref_provider_not_known"):
                kind = "waits_for_store"            # a store from before `linear` refs: it comes once the store is pinned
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
    if retry:
        print(f"The session store is older than this tick: {len(retry)} record(s) sent again without {', '.join(sorted(dropped))}; "
              "they carry it by themselves once the store is pinned.")
        for kind, count in send(broker, retry, again=again - 1).items():
            if kind == "reasons":
                for reason, n in count.items():
                    counts.setdefault("reasons", {})[reason] = counts.get("reasons", {}).get(reason, 0) + n
            else:
                counts[kind] = counts.get(kind, 0) + count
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
    TL;DR is read from its issue; one that cannot be read says "nothing new"."""
    catalog_events = [e for e in events if e.get("type") in ("schedule.registered", "schedule.changed")
                      and (e.get("source") or {}).get("adapter") == schedcatalog.ADAPTER]
    try:
        pages_of = {s.id for s in schedules.load_all(schedules_dir()) if getattr(s, "page", False)}
    except (schedules.ScheduleError, OSError):
        pages_of = set()

    def read_digest(number: int) -> str | None:
        try:
            return (reader.gh.issue(reader.org, reader.control, number) or {}).get("body")
        except (GitHubError, OSError):
            return None

    return jobposts.posts_of(tenant, catalog_events, pages_of, read_digest, reader.now)


def send_job_posts(broker: str, posts: list, warnings: list) -> dict:
    """Through the broker's `/v1/sessions/job-posts`, in one call, with a
    fresh identity token. The store keeps each run's post once. Counts; a
    call that fails is a warning."""
    if not posts:
        return {}
    return send_batch(broker, "/v1/sessions/job-posts", {"schema": 1, "posts": posts[:60]}, "the jobs channel was not posted", warnings)


def send_work_posts(broker: str, posts: list, warnings: list) -> dict:
    """The ghosts' work in the line channels (agentlib/workposts.py), through
    the broker's `/v1/sessions/work-posts`, in one call. The store keeps
    each post's key once and caps a ticket's posts an hour."""
    if not posts:
        return {}
    return send_batch(broker, "/v1/sessions/work-posts", {"schema": 1, "posts": posts[:workposts.MAX_POSTS]},
                      "the ghosts' work was not posted in the channels", warnings)


def send_links(broker: str, links: list, warnings: list) -> dict:
    """The links the tick knows (agentlib/ticklinks.py), through the broker's
    `/v1/sessions/links`, in one call. The store keeps each once."""
    if not links:
        return {}
    return send_batch(broker, "/v1/sessions/links", {"schema": 1, "links": links[:ticklinks.MAX_LINKS]}, "the links were not sent", warnings)


def send_edges(broker: str, complete: list, edges: list, warnings: list) -> dict:
    """The cards' edges (docs/sessions.md, "Card edges"), through the
    broker's `/v1/sessions/edges`, in one call."""
    if not complete and not edges:
        return {}
    return send_batch(broker, "/v1/sessions/edges", {"schema": 1, "complete": complete, "edges": edges}, "the cards' edges were not sent", warnings)


def send_batch(broker: str, route: str, body: dict, failed: str, warnings: list) -> dict:
    """One batch to the broker's `route` with a fresh identity token: counts
    of the store's results; a call that fails is a warning (`failed`: what
    did not happen, in words)."""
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


def attach_diffs(reader: Reader, broker: str, events: list) -> tuple[list, list]:
    """Each new `pr.opened` (one the store does not hold yet) with its
    `diff_summary`, and the diffs to send after the events, read from the
    pull request's files on GitHub (agentlib/stepdiff.py); a public
    repository's through the public guard. With no answer on which openings
    the store holds, or a pull request that cannot be read, nothing is added
    (the event goes as before)."""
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
            reader.warnings.append(f"the diff of {repo}#{number} was not read ({getattr(error, 'status', type(error).__name__)})")
            continue
        public = not ((pull.get("base") or {}).get("repo") or {}).get("private", True)
        guard = (lambda text: bool(publicguard.find(reader.cfg, text))) if public else None
        record, summary = stepdiff.from_pull(reader.org, repo, number, pull, files, guard=guard)
        payload["diff_summary"] = summary
        diffs.append({"source": dict(event["source"]), "record": record})
    room = MAX_DIFFS_A_TICK - len(diffs)
    if room > 0:
        diffs += round_diffs(reader, broker, events, room)
    return events, diffs


def round_diffs(reader: Reader, broker: str, events: list, room: int) -> list:
    """Each new gate verdict's diff: what its commit changed since the commit
    the gate saw before on the same ticket (or, for its first review, since
    the default branch it was reviewed against), from GitHub's compare; the
    verdict gets `diff_summary` (per round)."""
    verdicts = [e for e in events if e.get("type") == "review.verdict" and (e.get("payload") or {}).get("reviewer") == "gate"
                and re.fullmatch(r"[0-9a-f]{40}", str((e.get("payload") or {}).get("sha") or ""))]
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
            reader.warnings.append(f"the round diff of {repo} at {payload['sha'][:12]} was not read ({getattr(error, 'status', type(error).__name__)})")
            continue
        guard = (lambda text: bool(publicguard.find(reader.cfg, text))) if public else None
        record, summary = stepdiff.from_compare(reader.org, repo, base, payload["sha"], compared.get("files") or [], guard=guard)
        payload["diff_summary"] = summary
        out.append({"source": dict(event["source"]), "record": record})
    return out


def send_diffs(broker: str, diffs: list, warnings: list) -> dict:
    """Through the broker's `/v1/sessions/diffs`, after the events they
    belong to. Counts; a call that fails is a warning (the event keeps its
    summary; the diff is read again only for a new opening)."""
    if not diffs:
        return {}
    payload = json.dumps({"schema": 1, "diffs": diffs}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    try:
        identity = fresh_identity(broker)
    except NotSent as error:
        warnings.append(f"the diffs were not sent: {error}")
        return {}
    request = urllib.request.Request(f"{broker}/v1/sessions/diffs", data=payload, method="POST", headers={
        "Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "agent-session-tick"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=MAX_ANSWER_BYTES, timeout=60)
    except OSError as error:
        warnings.append(f"the diffs were not sent: the account broker did not answer ({type(error).__name__})")
        return {}
    if status != 200:
        warnings.append(f"the diffs were not sent: the account broker answered {status}" + (" (it is older than this workflow)" if status in OLDER_BROKER else ""))
        return {}
    counts: dict = {}
    for result in answer.get("results") or []:
        word = str((result or {}).get("result") or "unknown")[:20] if isinstance(result, dict) else "unknown"
        counts[word] = counts.get(word, 0) + 1
    return counts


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
    return answer


def store_ledger_keys(broker: str, ledger: str, months: list, since: str | None = None, check: dict | None = None) -> dict:
    """{key: SHA-256 of its text} of every line the store holds of a
    ledger's months (written since `since`, when given), read in pages;
    NotSent when it cannot be read whole. `check`, when given, takes the
    store's comparisons as the read says them (`latest`, `complete`)."""
    held, after = {}, 0
    for _ in range(MAX_LEDGER_READS):
        answer = ledger_post(broker, "/v1/sessions/ledger/read", {"schema": 1, "ledger": ledger, "months": months, "after": after,
                                                                  "limit": LEDGER_READ_LIMIT, "keys_only": True, **({"since": since} if since else {})})
        if check is not None and isinstance(answer.get("check"), dict):
            check.update(answer["check"])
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


def copy_ledger(reader: Reader, broker: str, ledger: str = "runs") -> str:
    """The ledger's lines into the store, and the store's against the
    mirror's (docs/sessions.md, "The ledgers in the store"; the related change).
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
    does not hold the copy back (the related change): it is noted first in the
    store's own ledger of them (ledgerstore.REFUSED_LEDGER: its comment id,
    issue, month, time and why, never its text), and a line noted there is
    not failed, so the copy stays complete for every other line; every
    reader reads a noted line alone from GitHub (agentlib/ledgerread.py).
    A line that could not be noted is failed, as before. Each is said, with
    its id, as a warning."""
    title = ledgerstore.LEDGERS[ledger]
    count = ledgerstore.months_of(ledger)
    months = ledgerstore.months_back(reader.now, count)
    since, stored_check = None, {}
    if ledger in ledgerstore.READ_WHOLE:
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
    # The newest comment id the mirror had; a window with no new line keeps the last complete copy's.
    kept_mark = ((stored_check.get("complete") or {}).get("watermark") if isinstance(stored_check.get("complete"), dict) else 0) or 0
    check = ledgerstore.check_record(months, len(mirror), len(held), len(found["missing"]), sent, len(found["extra"]), len(differs),
                                     watermark=max((line["comment_id"] for line in mirror), default=kept_mark if isinstance(kept_mark, int) else 0),
                                     refused=len(listed))
    ledger_post(broker, "/v1/sessions/ledger", {"schema": 1, "ledger": ledger, "lines": [], "check": check})
    words = (f"{title} ledger in the store: {check['mirror']} line(s) in the mirror, {check['held']} held before this run, "
             f"{check['missing']} copied now" + (f" ({sent} kept)" if sent != check["missing"] else ""))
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
    if problems:
        reader.warnings.append(f"the {title} ledger in the store does not match its mirror: " + "; ".join(problems))
        return words + "; does not match: " + "; ".join(problems) + "."
    if not check["missing"]:
        reader.quiet.append(title)
    return words + ("; every other line matches the mirror." if listed else "; it matches the mirror.")


# ------------------------------------------------------------ the tick's side

def keep(plan_path: str, feed_path: str, out_dir: str) -> str:
    """In the tick's job: what the session store needs of this tick, in one
    file for the next step to upload as this run's artifact INPUT_ARTIFACT:
    the plan's PLAN_KEYS, the whole feed the status step left, and the
    word `by`. Nothing is read from anywhere else."""
    try:
        with open(plan_path, encoding="utf-8") as handle:
            plan = json.load(handle)
    except (OSError, ValueError) as error:
        raise NotSent(f"the plan could not be read ({type(error).__name__})") from None
    if not isinstance(plan, dict):
        raise NotSent("the plan is not an object")
    feed = None
    try:
        with open(feed_path, encoding="utf-8") as handle:
            feed = json.load(handle)
    except (OSError, ValueError):
        pass
    run_id = runtime.env("GITHUB_RUN_ID")
    # What the tick's Act step came to (tick.yml hands its outcome in; `skipped`: nothing to do).
    act = runtime.env("ACT_OUTCOME")
    document = {"schema": 1, "run_id": int(run_id) if run_id.isdigit() else 0, "by": tick_by(),
                "plan": {key: plan[key] for key in PLAN_KEYS if key in plan}, "feed": feed if isinstance(feed, dict) else None,
                **({"act": act} if act in storesources.ACT_OUTCOMES else {})}
    os.makedirs(out_dir, exist_ok=True)
    text = json.dumps(document, separators=(",", ":"), ensure_ascii=True)
    if len(text) > MAX_INPUT_BYTES:
        raise NotSent(f"what the session store needs of this tick is {len(text)} bytes, over {MAX_INPUT_BYTES}")
    with open(os.path.join(out_dir, INPUT_FILE), "w", encoding="ascii") as handle:
        handle.write(text)
    return f"Kept {len(text)} bytes for the session store's run ({'with' if document['feed'] else 'without'} the feed)."


def ring() -> str:
    """In the tick's job, its last step: start the session store's run
    (SESSIONS_WORKFLOW) with this tick's run id, by the workflow's own token
    (CONTROL_TOKEN, `actions: write`). The run covers every tick its cursor
    has not, so a ring that is lost costs time, never an event: the next
    tick's ring, or the workflow's own schedule, covers this tick too."""
    cfg = config.load()
    if cfg.accounts_source != "broker" or not runtime.env("AGENT_BROKER_URL"):
        return "No account broker: there is no session store's run to start."
    runtime.require_control_repo(cfg)
    run_id = runtime.env("GITHUB_RUN_ID")
    if not run_id.isdigit():
        raise NotSent("GITHUB_RUN_ID is not a run id")
    gh, ref = runtime.github_from_env("CONTROL_TOKEN"), runtime.env("GITHUB_REF_NAME") or "main"
    try:
        gh.dispatch(cfg.org, cfg.control_repo, SESSIONS_WORKFLOW, ref, {"tick": run_id})
    except GitHubError as error:
        raise NotSent(f"the session store's run could not be started ({error.status})") from None
    return f"Started the session store's run for tick {run_id}."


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
    runs = [r for r in gh.workflow_runs(cfg.org, cfg.control_repo, workflow=TICK_WORKFLOW) if isinstance(r.get("id"), int)]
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


def deliver(broker: str, events: list) -> dict:
    """The events less the ledger lines the store holds, sent. Counts."""
    events, held, why = not_held(broker, events)
    if why:
        print(f"Every ledger line is sent: {why}.")
    counts = send(broker, events) if events else {}
    if held:
        counts["already held, not sent"] = held
    return counts


def cover(reader: Reader, broker: str, tenant: str, ticks: list, ask_ledgers=None) -> tuple[list, dict, int]:
    """Each tick in turn: its events (with the ledgers' of its time), then,
    only once they all got through, its marker. The newest tick also brings
    what is read now (calls, wakes, the trackers' index, the calendar). A
    tick whose marker the store already holds was covered by another run:
    this one stops there, since that run goes on in the same order.
    (covered tick ids, counts, events made)."""
    ledgers = read_ledgers(reader, ask_ledgers)
    newest = ticks[-1]
    base = context(reader, newest.plan, tenant, ledgers)
    split = by_tick(ledger_events(reader, base, ledgers, newest.plan), ticks)
    covered, totals, made = [], {}, 0
    # Who writes each ticket, for its posts in the line channels (agentlib/workposts.py): its first start line's ghost.
    writers = {} if reader.backfill or ledgers.registry is None else workposts.writers_of(
        sessions.ghost_events(base, ledgers.registry, ledgers.checked.get("runs") or [], [], {}, {}, set()))
    for n, tick in enumerate(ticks):
        if n:
            held, _why = held_keys(broker, "wakes", [marker_key(tick.id)])
            if held and marker_key(tick.id) in held:
                print(f"Tick {tick.id} was covered by another run: it goes on from there.")
                break
        ctx = base if tick is newest else context(reader, tick.plan, tenant, ledgers)
        firing = firing_events(tenant, tick.run, tick.by)
        marker = [e for e in firing if e["source"]["key"] == marker_key(tick.id)]
        events = split[n] + tick_events(reader, ctx, tick.plan, tick.feed, tenant, ledgers, tick.at) + [e for e in firing if e not in marker]
        # The tick's fleet reading, and the failed ticks before it (docs/sessions.md, "The fleet").
        events += fleet_events_of(reader, tenant, tick)
        if tick is newest:
            # A founders' call (docs/sessions.md, "Where work came from"),
            # and what wakes the system (agentlib/wakes.py): read now.
            events += call_events(reader, tenant) + wake_events(reader, tenant)
        events = sessions.order(events)
        if tick is newest:
            # After everything else, in its own order: each project's pass ends
            # with its `tracker.synced`, which must come after the pass's entries.
            events += tracker_events(broker, reader.cfg, tenant, reader.now, reader.warnings, cards=tick.plan.get("owner_cards"),
                                     refs={"linear": tick.plan.get("linear_refs") or {}})
            events += calendar_events(broker, tenant, reader.now, reader.warnings)
            # The company's goals, keyed by what they say: an unchanged goals.md sends nothing new (agentlib/goalsfeed.py).
            events += goalsfeed.load_events(tenant, reader.now, reader.warnings)
        made += len(events)
        try:
            # A new pull request's diff: its summary on the event, the diff itself after it.
            events, diffs = attach_diffs(reader, broker, events)
            counts = deliver(broker, events)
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
                posts = workposts.posts_of(ctx, events, tick.plan, ledgers.registry, writers, reader.now, modules, repo_line)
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


def run(backfill: bool, wanted: int | None = None) -> str:
    cfg = config.load()
    if cfg.accounts_source != "broker":
        return f"accounts.source is `{cfg.accounts_source}`: there is no broker, so nothing goes to the session store."
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not broker:
        return "AGENT_BROKER_URL is not set: nothing goes to the session store."
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotSent("repository variable AGENT_BROKER_URL is not an address like http://host:port (docs/setup.md)")
    runtime.require_control_repo(cfg)
    gh = runtime.github_from_env("CONTROL_TOKEN")
    reader = Reader(gh, cfg, runtime.now(), backfill)
    tenant = broker_name(cfg.business)
    try:
        ticks, said = pending(reader, broker, wanted)
    except GitHubError as error:
        raise NotSent(f"tick.yml's runs or kept files could not be read ({error.status})") from None
    for line in said:
        print(line)
    if not ticks:
        if backfill:
            # A backfill copies the ledgers into the store even with no tick to cover.
            copied = copy_ledger_or_warn(reader, broker)
            for warning in reader.warnings:
                print(f"::warning::{prompts.one_line(warning, 300)}")
            runtime.summary(f"### Session store\n\n{copied}\n")
            return copied
        return said[-1] if said else "Nothing for the session store."
    covered, counts, made = cover(reader, broker, tenant, ticks, ask_ledgers=lambda keys: held_keys(broker, "gh-ledger", keys)[0])
    # The Runs ledger into the store's own table, with this run's read of it (the related change).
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
    checked = f"; {reader.checked} run(s) checked on GitHub"
    missed = "" if len(covered) == len(ticks) else f"; {len(ticks) - len(covered)} tick(s) left for the next run"
    runtime.summary(f"### Session store\n\n{what}: {span}, {made} events ({words}){checked}{missed}.\n\n{copied}\n")
    return f"{what}: {span}, {made} events for the session store ({words}){checked}{missed}. {copied}"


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
# lanes' waits are from `created_at` to `started_at` (the related change).
JOB_FIELDS = ("id", "name", "status", "conclusion", "created_at", "started_at", "completed_at", "labels", "runner_name")


def copy_runs(reader: Reader, broker: str) -> str:
    """The control repository's completed runs into the store, each once
    (the related change follow-up): forward from the newest the store keeps (an hour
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
        if str(runs.get(run_id, {}).get("path", "")).split("@")[0] not in JOBS_KEPT_FOR or asked >= RUNS_JOBS_A_PASS:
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


def copy_ledger_or_warn(reader: Reader, broker: str) -> str:
    """`copy_ledger` for each ledger the store keeps (Runs, Reviews,
    Accounts), each one's failure a warning on the run (Plan falls back to
    GitHub for a ledger whose copy is not current; the next run sends the
    same lines). One line each, for the run's summary."""
    said = []
    for ledger, title in ledgerstore.LEDGERS.items():
        try:
            words = copy_ledger(reader, broker, ledger)
        except NotSent as error:
            reader.warnings.append(f"the {title} ledger was not copied into the session store: {error}")
            said.append(f"{title} ledger: not copied into the store ({prompts.one_line(str(error), 200)}).")
            continue
        # A ledger with nothing new that matches its mirror is counted, not said.
        if title not in reader.quiet:
            said.append(words)
    if reader.quiet:
        said.append(f"{len(reader.quiet)} other ledger(s) match their mirrors, nothing new" + (f"; {reader.skipped} issue(s) not read, unchanged since the last copy"
                                                                                               if reader.skipped else "") + ".")
    # The control repository's completed runs, kept once (the related change follow-up).
    try:
        said.append(copy_runs(reader, broker))
    except NotSent as error:
        reader.warnings.append(f"the control repository's runs were not kept in the session store: {error}")
        said.append(f"Runs kept once: not this run ({prompts.one_line(str(error), 200)}).")
    return " ".join(said)


def main(argv=None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    try:
        if arguments[:1] == ["--keep"]:
            if len(arguments) != 4:
                raise NotSent("usage: session_tick.py --keep <plan.json> <feed.json> <directory>")
            print(keep(*arguments[1:]))
            return 0
        if arguments == ["--ring"]:
            print(ring())
            return 0
        backfill = "--backfill" in arguments or runtime.env("SESSIONS_BACKFILL") == "true"
        if [a for a in arguments if a != "--backfill"]:
            raise NotSent("usage: session_tick.py [--backfill] | --keep <plan.json> <feed.json> <directory> | --ring")
        wanted = runtime.env("SESSIONS_TICK")
        print(run(backfill, int(wanted) if wanted.isdigit() and len(wanted) <= 20 else None))
    except BaseException as error:  # noqa: BLE001  (a display: nothing here may fail a job, not even a stray exit)
        if isinstance(error, KeyboardInterrupt):
            raise
        if isinstance(error, runtime.Stop):
            return 0
        words = str(error) if isinstance(error, NotSent) else f"{type(error).__name__}: {error}"
        print(f"::warning::the session store was not told what the fleet did: {prompts.one_line(words, 500)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
