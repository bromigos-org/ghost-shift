#!/usr/bin/env python3
"""The tick's step for the engine's ledgers in the store, when
`accounts.source` is `broker` (docs/sessions.md, "The ledgers in the store";
ticket 732, slices 1b and 2):

    python3 scripts/ledgers_fetch.py fetch "$RUNNER_TEMP/ledgers.json"

Before the plan: asks the account broker, for each ledger the store keeps
(agentlib/ledgerstore.py REGISTRY: Runs, Reviews, Accounts and the rest), for
the months its readers read (the Accounts ledger's last ACCOUNTS_DAYS only) (`POST
/v1/sessions/ledger/read`, whole lines, in pages) and the store's last
complete copy of that ledger's mirror (`check.complete`: when, and the
newest comment id it held), and leaves them in one file for the plan step
(`scripts/plan.py --ledgers`). Plan takes each ledger's store lines up to
that copy's watermark and only the mirror's tail after it from GitHub, or
the whole ledger from GitHub when its part is missing, has no complete copy,
or one older than two ticks (agentlib/ledgerread.py). Every line is held to
the planner's checks either way: nothing in the file is trusted more than
the mirror's comments.

It proves what it is the way the lead's steps do: an identity token GitHub
signs for this job, made out to the broker, which the broker pins to the
tick's workflow file on the default branch, in the `agents` environment
(docs/security.md). It holds no GitHub token of any kind.

A line the store refuses (its screen, or its limit) is not in the store: the
session store's run notes it in the store's own ledger of such lines
(agentlib/ledgerstore.py REFUSED_LEDGER) before it counts a copy complete
without it. That ledger is read last, after every part (so a copy a part
names never omits a line it does not list), and each part's last complete
copy carries its ledger's noted lines (`complete.refused`), which every
reader reads alone from GitHub; when it cannot be read, `complete.refused`
is None and the readers take no part's copy.

It never fails the tick: a ledger that cannot be fetched is one warning and
no part for it (Plan reads that one from GitHub); nothing at all fetched is
no file. With `accounts.source: github-secrets` there is no broker: it does
nothing, and the step is not in that form of tick.yml
(scripts/account_source.py).

Standard library only.
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.request
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import brokerclient, config, github, ledgerread, ledgersource, ledgerstore, markers, ownrepo, prompts, runtime, trackers  # noqa: E402

# One page's answer at most, the lines asked for a page (fewer for the
# Reviews ledger, whose lines carry the reviewers' reasons), the pages at most
# a ledger, and the file at most (agentlib/ledgerread.py MAX_FILE_BYTES).
MAX_PAGE_BYTES = 8 * 1024 * 1024
PAGE_LINES = {"reviews": 400}   # every other ledger: 1000 a page
# No count of pages ends a ledger (until 2026-12-25: 40, then 100, then 200, each raised when a ledger had grown to it and was read
# whole from GitHub, 120 pages in every job, or refused once it had left GitHub). What such a count was for has its own end: a fetch
# that takes too long (LEDGER_SECONDS, and the fetch's own end), a ledger larger than the file may be (MAX_FILE_BYTES), and a store
# that says there is more and gives nothing further. Whichever it is, the ledger is left out by name, never given in part.
# Pages of runs asked for in one fetch, and twice that of runs by id (`fetch_runs`).
RUN_PAGES = 40
# Tickets asked for by number in one read (`bring`; sessions.py MAX_LEDGER_TICKETS, and the broker takes an ask of 4096 bytes).
TICKETS_A_READ = 30
# A ledger that took more than this share of its time, or a file of this share of its most, is said in a warning, before anything is left out.
WARN_SHARE = 0.75
# What one ledger's pages may take: past it that ledger is left out and the rest of the file is kept, rather than the step running out
# of time with nothing (Astra on #4831). As long as a fetch has before its file must be written: a run's steps end after 4 minutes, and
# RUN_MOST_SECONDS ends its fetch at about the same moment. On 2026-12-25 Reviews took 28 to 50 s, half a second a page.
LEDGER_SECONDS = 190
# Ledgers fetched at once. Two: the Reviews ledger is about half of all pages (43 of 76 on 2026-12-22), and more would only ask the session store more at once, which serves six pages at
# a time to the whole fleet (sessions.py LEDGER_READS_AT_ONCE) and answers 503 past its line.
FETCH_AT_ONCE = 2
_ASKING = threading.BoundedSemaphore(FETCH_AT_ONCE)      # held for each page, so a Reviews page left behind (`_bounded`) counts too
RETRY_UNTIL_SECONDS = 180                 # from the fetch's begin: the steps have 4 minutes, and the file is written after this
# The longest: one of the two lanes begins with these, the other with every small ledger (`fetch_side_by_side`). Runs before Reviews:
# a run that lacks Runs cannot even check its own start; one that lacks Reviews stops a step later (ledgerread.py `store_only`).
FETCH_LONG = ("runs", "reviews")
FETCH_LAST_SMALL = "tracker"              # longer than all the other small ones: they go before it
# A fetch later in a run starts from the lines an earlier one of the same run left (`_base`): it asks the store only for
# what was kept since, and for this many numbers before it again. Lines are numbered as they are written and seen once
# their write is done, seconds later, so a line may appear below the newest number seen; numbers are shared by
# every ledger. On 2026-12-23 a run's second fetch read 46,000 lines in 133 pages and 39 s to find a few new ones.
BASE_OVERLAP = 2000
PROBE = "lead"                            # a few lines: asked alone before all, so a silent broker is waited for once
# The thread that fetches such a ledger is waited for this much past its budget (`_bounded`).
FETCH_GRACE_SECONDS = 5
# The broker relays a store answer of at most this many bytes (broker/broker.py
# MAX_SESSIONS_ANSWER_BYTES). A page over it is refused: 413 `answer_too_large`
# from a broker that says so, 503 from an older one (a tick on 2026-12-10: the
# Plan cost ledger's first 1,000 lines, about 1.2 MiB, read from GitHub
# instead; another business's Waits and Tracker the same). So a page asked
# is sized from the last one's bytes to BROKER_ANSWER_SHARE of that, and a
# refused page is asked again smaller: halved after a 413, down to
# MIN_PAGE_LINES; once, at a quarter, after a 503, which may be an outage.
BROKER_ANSWER_BYTES = 1024 * 1024
BROKER_ANSWER_SHARE = 0.75
MIN_PAGE_LINES = 25
MAX_FILE_BYTES = ledgerread.MAX_FILE_BYTES
OLDER_BROKER = (404, 405)


class NotDone(Exception):
    """Why the step left no file, or no part for a ledger. For the run's log; never a token."""


class NotKept(NotDone):
    """The store does not know this ledger, or what was asked of it: an older one."""


class NoAnswer(NotDone):
    """The broker gave no HTTP answer at all (it is restarting, or its node is)."""


class Away(NotDone):
    """The store's runs were not read because the broker, or its store, is away right now (no answer, or 503)."""


# A broker that gives no answer is waited for, once a fetch, up to
# LEDGERS_WAIT_SECONDS (the step's env, at most MAX_WAIT_SECONDS; unset, a
# run's own fetch: RUN_WAIT_SECONDS) before Plan reads every ledger from GitHub. 2026-12-13
# 22:44 UTC: the lab came back from an outage, the tick's fetch ran 95 s
# before the broker answered again, and Plan read all 19 ledgers from GitHub:
# 1,118 calls for a Plan that takes about 400 from the store. tick.yml waits
# 150 s. A run's own fetch waits since 2026-12-22: at 20:00 PT the broker was
# away for about 70 s while a round's runs began, 12 of them went on without
# the store at once, and each Prepare read whole ledgers from GitHub: about 450
# calls instead of 50, and five minutes on its machine instead of one.
# A broker whose store answered 503 is waited for too, out of the same seconds
# (`_Waits`), and the ledger goes on at the page it had reached: in the week to
# 2026-12-22, 18 ticks lost a ledger to a store that was away for a moment only.
MAX_WAIT_SECONDS = 240
WAIT_STEP_SECONDS = 15
# With a wait, no page is asked for later than this after the fetch began. The tick stops the fetch after 270 s
# (fetch_before_plan.py MOST_SECONDS), and with it goes every ledger that was fetched: so this, what is read after the ledgers
# (FETCH_REST_SECONDS, FETCH_GRACE_SECONDS) and the writing of the file have to end before that. With 240, on 2026-12-27, they did
# not: a slow store took the two long ledgers past 240 s, the fetch was stopped before it wrote, and Plan had no ledger at all.
FETCH_MOST_SECONDS = 220
# A run's own fetch: its steps end after four minutes, FETCH_REST_SECONDS and the writing of the file included.
RUN_WAIT_SECONDS, RUN_MOST_SECONDS = 120, 195
# A scheduled job reads every ledger and nobody waits for it, so its workflow gives it longer (LEDGERS_MOST_SECONDS, at most this),
# and then one ledger's own budget is all of that. On 2026-12-27 its fetch took 141 s at the median and 214 s at the ninetieth
# percentile: at its end, so that ledgers were left out, and with a restart of the store 25 of them.
MOST_SECONDS = 480
# What is read after the ledgers (the lines the store refuses, without which no copy counts, and the runs) may take this much longer.
FETCH_REST_SECONDS = 30
# What a 503 may say of itself, printed in the step's log: never other text of the store's or the broker's.
_WHY_RE = re.compile(r"(?:no_answer:[A-Za-z]{1,50}|answered_503|broker_restarting)")
_POD_RE = re.compile(r"[a-z0-9]([a-z0-9.-]{0,98}[a-z0-9])?")
_sleep = time.sleep
_clock = time.monotonic


class _Waits:
    """The seconds one fetch waits in all, for a broker with no answer or a store that is not there, and when it ends."""

    def __init__(self, most: int, until: int = FETCH_MOST_SECONDS):
        self.left, self.waited, self.lost = most, 0, 0.0
        self.end = _clock() + until if most else None
        # What one ledger's pages may take: as long as the whole fetch, where that was given more than a run's.
        self.ledger = until - FETCH_GRACE_SECONDS if most and until > FETCH_MOST_SECONDS else None
        self.steps, self._one, self._counted = 0, threading.Lock(), None

    def away(self, asked: float, wait: bool = True) -> bool:
        """The store, or its broker, was away for a page asked at `asked`. What that ask took is waiting too: counted once
        for two ledgers fetched side by side. With `wait`, one step more, which the other ledger waits with this one;
        False, at once, when the time for it is used up."""
        if self.end is None:
            return False
        begun, now = self.steps, _clock()
        with self._one:
            since = asked if self._counted is None else max(asked, self._counted)
            if now > since:
                self.left, self.lost, self._counted = self.left - (now - since), self.lost + (now - since), now
            if not wait:
                return False
            if self.steps != begun:
                return True
            if self.left < WAIT_STEP_SECONDS or _clock() + WAIT_STEP_SECONDS >= self.end:
                return False
            self.left -= WAIT_STEP_SECONDS
            self.waited += WAIT_STEP_SECONDS
            self.lost += WAIT_STEP_SECONDS
            _sleep(WAIT_STEP_SECONDS)
            self.steps, self._counted = self.steps + 1, _clock()
            return True


class PageRefused(NotDone):
    """The broker refused a page's answer: `too_large` when it said the
    answer was over what it relays, else it said only that the store was
    not there (an older broker says that of a large answer too); `named`
    when it said which of the two it was, so it was no large answer."""

    def __init__(self, words: str, too_large: bool, named: bool = False):
        super().__init__(words)
        self.too_large, self.named = too_large, named


def _broker(cfg) -> str:
    if cfg.accounts_source != "broker":
        return ""
    broker = runtime.env("AGENT_BROKER_URL").rstrip("/")
    if not broker:
        return ""
    if not brokerclient.BROKER_URL_RE.fullmatch(broker):
        raise NotDone("repository variable AGENT_BROKER_URL is not an address like http://host:port (docs/setup.md)")
    here, expected = runtime.env("GITHUB_REPOSITORY"), f"{cfg.org}/{cfg.control_repo}"
    if here.lower() != expected.lower():
        raise NotDone(f"business.yml describes {expected} but this is {here or 'an unknown repository'}")
    return broker


def _identity(broker: str) -> str:
    """What this ask shows the broker: the run's pass for reading ledgers where the job was handed one (a home step on the
    lab's forge, which has no identity token; LEDGER_READ_PASS_FILE), else a fresh identity token (it takes each once)."""
    held = brokerclient.run_pass("LEDGER_READ_PASS_FILE")
    if held:
        return held
    try:
        return brokerclient.identity_token(broker)
    except brokerclient.NoToken as error:
        raise NotDone(str(error)) from None


def _page(broker: str, ledger: str, months: list, after: int, since: str | None, limit: int, deadline: float | None = None,
          direct: bool = False, more: dict | None = None) -> dict:
    """One page of a ledger's lines, at most `limit`, with a fresh identity
    token (the broker takes each once). PageRefused when the broker said the
    answer was too large or the store was not there. With `deadline` (on
    `_clock`): the request waits only until then, and a page that ends after
    it is not taken (NotDone), so a ledger's budget holds for its last page
    and each retry alike."""
    if deadline is not None and deadline - _clock() <= 1:
        raise NotDone("its pages ran out of their time")
    identity = _identity(broker)
    if deadline is not None and deadline - _clock() <= 1:      # the token took what was left: nothing is sent past the end
        raise NotDone("its pages ran out of their time")
    ask = {"schema": 1, "ledger": ledger, "months": months, "after": after, "limit": limit, **({"since": since} if since else {}),
           **({"direct": "include"} if direct else {}), **(more or {})}
    request = urllib.request.Request(f"{broker}/v1/sessions/ledger/read", data=json.dumps(ask, separators=(",", ":")).encode("ascii"), method="POST",
                                     headers={"Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-ledgers-fetch"})
    try:
        with _ASKING:
            # Reckoned once its turn came: a page that waited for one (a Reviews page left behind holds a turn,
            # `_bounded`) asks only for what is left, and nothing is sent past the end.
            if deadline is not None and deadline - _clock() <= 1:
                raise NotDone("its pages ran out of their time")
            wait = 60 if deadline is None else max(1.0, min(60.0, deadline - _clock()))
            status, answer = brokerclient.answer(request, max_bytes=MAX_PAGE_BYTES, timeout=wait)
    except OSError as error:
        if deadline is not None and _clock() >= deadline - 1:
            raise NotDone("its pages ran out of their time") from None
        raise NoAnswer(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
    if deadline is not None and _clock() > deadline:
        raise NotDone("its pages ran out of their time")
    if status in OLDER_BROKER or (status == 502 and "older" in str((answer or {}).get("error") or "")):
        raise NotDone(f"the account broker or the session store is older than this workflow: no ledger route yet (it answered {status})")
    if status == 400:
        raise NotKept("the store does not keep this ledger yet (it answered 400): an older store")
    if status == 413 and (answer or {}).get("error") == "answer_too_large":
        raise PageRefused(f"{limit} line(s) of it are more than the account broker relays at once", True)
    if status == 503:
        # Who said it: the broker while it stops itself, the store's pod that had no turn free, or nobody of the store.
        said = answer if isinstance(answer, dict) else {}
        why = "broker_restarting" if said.get("error") == "restarting" else str(said.get("store") or "")
        why = why if _WHY_RE.fullmatch(why) else "unknown"
        pod = str(said.get("pod") or "")
        pod = pod if _POD_RE.fullmatch(pod) else "none"
        # A line for each one, waited out or not: counted later (docs/sessions.md, "The ledgers in the store").
        print(f"store-503 ledger={ledger} why={why} pod={pod} at={markers.iso(runtime.now())}")
        raise PageRefused(f"the session store, or its writer token, is not there right now ({why}, pod {pod})", False, named=why != "unknown")
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1 or not isinstance(answer.get("lines"), list):
        raise NotDone({403: "the account broker refused this job's identity"}.get(status, f"the account broker answered {status}"))
    return answer


def fetch_ledger(broker: str, ledger: str, now, waits: _Waits | None = None, base: dict | None = None, quiet: int = 0, told: dict | None = None) -> dict:
    """One ledger's part of the file: its lines and the store's last complete copy, and where each stretch of the
    ledger was written (`sources`, agentlib/ledgersource.py) when the store says it left GitHub: then its direct lines
    too, which a reader takes by those intervals (the store's answer names them on every page: a fetch that finds them
    on its first page starts again with direct lines; one whose answer names none takes none).

    `base`: this ledger's part as an earlier fetch of this run left it. Then only the lines since are asked for (`_since`),
    or all of them when it can't be continued.

    `told`: where the first fetch of this run ended, for a job that may not take its file (`_since_told`).

    `quiet`: without the lines of a ticket that has none in this many days (ledgerstore.QUIET_DAYS); the part names those tickets
    (`left`: {"repo#issue": [its pull requests]}). An older store can't, and gives every line."""
    part = _since(broker, ledger, now, base, waits) if base is not None else _since_told(broker, ledger, now, told, waits) if told is not None else None
    if part is not None:
        return part
    left, more = None, {}
    if quiet:
        more = {"quiet": markers.iso(now - timedelta(days=quiet)), "keep": ledgerstore.QUIET_KEEP.get(ledger, [])}
        try:
            # Before the lines: a ticket worked on in between is then named and has its lines too; none is left out unnamed.
            left = _asked(broker, ledger, now, waits, {**more, "left": True}).get("left")
        except NotKept:
            pass
        if not isinstance(left, dict):
            left, more = None, {}
    part = _fetch_ledger(broker, ledger, now, direct=False, waits=waits, more=more)
    if part.get("sources"):
        part = _fetch_ledger(broker, ledger, now, direct=True, waits=waits, more=more)
        spans = ledgersource.intervals(part, ledger)
        if spans is not None:       # else the reader refuses the part (`bad_sources`)
            part["lines"] = ledgersource.needed(part["lines"], spans)
    return part if left is None else {**part, "left": left}


def _asked(broker: str, ledger: str, now, waits: _Waits | None, more: dict) -> dict:
    """One answer of the store's about a ledger, waited for as a page is."""
    waits, months = waits or _Waits(0), ledgerstore.months_back(now, ledgerstore.months_of(ledger))
    while True:
        asked = _clock()
        try:
            return _page(broker, ledger, months, 0, None, 1000, waits.end, more=more)
        except (NoAnswer, PageRefused):
            if not waits.away(asked):
                raise


def bring(broker: str, parts: dict, tickets, now, waits: _Waits | None = None) -> dict:
    """Every line the store has of these tickets ("repo#issue"), into each part that left them out (`left`), which then names them no more.
    What was added: {ledger: {"tickets", "lines", "revokes"}}, as the file keeps it (`ledgersource.with_more`). NotDone when it can't be had
    whole: no part is changed then."""
    added = {}
    for ledger, part in parts.items():
        # By the name the lines have, whatever the case it was asked in.
        wanted = sorted(t for t in part.get("left") or {} if t.lower() in {asked.lower() for asked in tickets})
        lines, revokes, sources = [], part.get("revokes"), part.get("sources") or []
        for at in range(0, len(wanted), TICKETS_A_READ):
            found = _fetch_ledger(broker, ledger, now, direct=bool(sources), waits=waits, more={"tickets": wanted[at:at + TICKETS_A_READ]})
            if (found.get("sources") or []) != sources or found["months"] != part.get("months"):
                raise NotDone(f"the {ledger} ledger has moved since it was fetched")
            lines, revokes = lines + found["lines"], found.get("revokes")
        if wanted:
            spans = ledgersource.intervals(part, ledger)
            added[ledger] = {"tickets": wanted, "lines": ledgersource.needed(lines, spans) if sources and spans else lines,
                             **({"revokes": revokes} if isinstance(revokes, list) else {})}
    ledgersource.with_more(parts, added)
    return added


def _since(broker: str, ledger: str, now, base: dict, waits: _Waits | None) -> dict | None:
    """The ledger's part as a whole fetch would leave it now, from `base` and the lines kept since: the store never changes
    or removes a kept line, and says what is no line's own (the last complete copy, the intervals, the lines taken back)
    with every answer. None, so that all of it is fetched, when the base is of other months or of a window of a few days (which
    moves; one of DAYS_KEPT moves by minutes, and its reader is told where it begins now), when the ledger has moved since (other lines count then), or when a line of the base in the stretch asked
    for again is not in the answer: then it is not the same ledger."""
    if not _goes_on(ledger, base, now):
        return None
    after = max(0, max(line["seq"] for line in base["lines"]) - BASE_OVERLAP)
    part = _newer(broker, ledger, now, bool(base.get("sources")), after, waits)
    found = ledgersource.joined(base, part, after) if part is not None else None
    if found is not None:
        print(f"The {ledgerstore.LEDGERS[ledger]} ledger goes on from this run's first copy: {len(part['lines'])} of its lines asked for again or new.")
    return found


def _goes_on(ledger: str, base: dict, now) -> bool:
    """Whether a later fetch of the run can go on from this part: not one of a window of a few days, nor of other months."""
    return (base.get("schema") == 1 and base.get("ledger") == ledger and base.get("months") == ledgerstore.months_back(now, ledgerstore.months_of(ledger))
            and bool(base.get("since")) == (ledger in ledgerstore.DAYS_KEPT) and ledger not in ledgerstore.WINDOWED and ledger not in ledgerstore.NOT_FETCHED
            and ledgersource.well_kept(base.get("lines")))


def _newer(broker: str, ledger: str, now, direct: bool, after: int, waits: _Waits | None) -> dict | None:
    """The ledger's lines numbered above `after`, as a whole fetch would have them. None when its intervals can't be read."""
    part = _fetch_ledger(broker, ledger, now, direct=direct, waits=waits, after=after)
    if part.get("sources"):
        spans = ledgersource.intervals(part, ledger)
        if spans is None:
            return None
        part["lines"] = ledgersource.needed(part["lines"], spans)
    return part


# A work run's second fetch at GitHub (the job `ledgers_publish`) may ask for an identity token, so it takes no artifact
# (docs/security.md): it is told, as job outputs, only where the first fetch ended (`newest`: numbers and hashes) and that file's
# own hash. It reads the lines since and names the file they go on from; the job that takes both, which may ask for no such token,
# puts them together (agentlib/ledgerread.py `load_file`).
OPEN_RUNS = 400


def _of(part: dict) -> str:
    """What must be the same for two fetches to be of one ledger: its months and where each stretch of it was written."""
    return hashlib.sha256(json.dumps([part.get("months"), part.get("sources") or []], sort_keys=True).encode()).hexdigest()[:32]


def newest(parts: dict, runs: dict | None, now) -> str:
    """Where this fetch ended, for the run's next one (LEDGERS_NEWEST): each ledger's newest number, and the runs its lines name that
    had not ended yet."""
    marks = {name: {"to": max(line["seq"] for line in part["lines"]), "direct": bool(part.get("sources")), "of": _of(part)} for name, part in parts.items() if _goes_on(name, part, now)}
    ended = {record.get("id") for record in (runs or {}).get("records") or []}
    named = {int(m) for name in marks for line in parts[name]["lines"] for m in _RUN_NAMED.findall(str(line.get("body") or ""))}
    return json.dumps({"ledgers": marks, "runs": sorted(named - ended)[-OPEN_RUNS:]}, separators=(",", ":"))


def _begun() -> dict:
    """What the run's first fetch said of itself: {"sha256", "ledgers", "runs"}, or {} (a fetch from the start)."""
    sha, words = runtime.env("LEDGERS_FIRST_SHA256").strip().lower(), runtime.env("LEDGERS_NEWEST")
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or not words:
        return {}
    try:
        told = json.loads(words)
        marks = {name: mark for name, mark in told["ledgers"].items() if name in ledgerstore.LEDGERS and type(mark["to"]) is int and mark["to"] > 0
                 and isinstance(mark["direct"], bool) and re.fullmatch(r"[0-9a-f]{32}", mark["of"])}
        return {"sha256": sha, "ledgers": marks, "runs": [run for run in told["runs"] if type(run) is int and run > 0][:OPEN_RUNS]} if marks else {}
    except (ValueError, RecursionError, KeyError, TypeError, AttributeError):
        print("::warning::what this run's first fetch said of itself could not be read: the ledgers are fetched from the start")
        return {}


def _since_told(broker: str, ledger: str, now, mark: dict, waits: _Waits | None) -> dict | None:
    """Only the lines since the first fetch, the part saying from where (`goes_on`). None, so that all of it is fetched, when the
    ledger is of other months or intervals now."""
    after = max(0, mark["to"] - BASE_OVERLAP)
    part = _newer(broker, ledger, now, mark["direct"], after, waits)
    return {**part, "goes_on": after} if part is not None and _of(part) == mark["of"] else None


def _fetch_ledger(broker: str, ledger: str, now, direct: bool, waits: _Waits | None = None, after: int = 0, more: dict | None = None) -> dict:
    waits = waits or _Waits(0)
    months = ledgerstore.months_back(now, ledgerstore.months_of(ledger))
    days = ledgerstore.WINDOW_DAYS if ledger in ledgerstore.WINDOWED else ledgerstore.NOT_FETCHED.get(ledger)
    since = markers.iso(now - timedelta(days=days)) if days else None
    kept, asked_from = ledgerstore.DAYS_KEPT.get(ledger), since
    if kept:
        # What the part says it holds (`since`), and a little more than that to ask for (ledgerstore.WINDOW_EDGE).
        since, asked_from = markers.iso(now - timedelta(days=kept)), markers.iso(now - timedelta(days=kept) - ledgerstore.WINDOW_EDGE)
    lines, check, sources, revokes = [], None, [], None
    most = limit = PAGE_LINES.get(ledger, 1000)
    asked_again = False          # after a 503: one smaller ask, then it is an outage
    began = _clock()
    deadline = began + (waits.ledger or LEDGER_SECONDS)
    pages, held, texts = 0, 0, set()
    while True:
        pages += 1
        while True:
            asked = _clock()
            try:
                answer = _page(broker, ledger, months, after, asked_from, limit, min(d for d in (deadline, waits.end) if d is not None), direct=direct, more=more)
                break
            except (NoAnswer, PageRefused) as refused:
                too_large = isinstance(refused, PageRefused) and refused.too_large
                if not too_large:
                    # Away or busy, by the broker's own word: a fetch that can wait does so before it asks once more, so
                    # that a store with too much to do is asked less, not more. An older broker's 503 may be a page too large.
                    sure = isinstance(refused, NoAnswer) or asked_again or limit <= MIN_PAGE_LINES or (refused.named and waits.end is not None)
                    if not waits.away(asked, wait=sure) and sure:
                        raise
                    if sure:
                        deadline += _clock() - asked
                        continue
                if limit <= MIN_PAGE_LINES:
                    raise
                asked_again = asked_again or not too_large
                limit = max(MIN_PAGE_LINES, limit // 2 if too_large else limit // 4)
        size = len(json.dumps(answer, separators=(",", ":")))
        if answer["lines"] and size:
            # The next page: as many lines as fit BROKER_ANSWER_SHARE of the broker's answer at this page's bytes a line.
            limit = max(MIN_PAGE_LINES, min(most, int(len(answer["lines"]) * BROKER_ANSWER_BYTES * BROKER_ANSWER_SHARE / size)))
        check = answer.get("check") if isinstance(answer.get("check"), dict) else check
        # Any page that says the ledger left GitHub (it may have moved while the pages were read): fetch_ledger starts
        # again with the direct lines; the newest page's intervals are the part's.
        sources = answer.get("sources") or sources or []
        # The lines taken back, of all these months, on every page: the last page's, which knows the most. A page without them
        # leaves none, never an earlier page's: the reader then takes no line (ledgerread `no_revokes`).
        revokes = answer["revokes"] if isinstance(answer.get("revokes"), list) else None
        if sources and not direct:
            break
        lines += [line for line in answer["lines"] if isinstance(line, dict)]
        # As the file has them: a text that is there twice is written once (`ledgersource.folded`).
        held += size
        for body in (line.get("body") for line in answer["lines"] if isinstance(line, dict)):
            if isinstance(body, str) and body in texts:
                held -= len(json.dumps(body))
            elif isinstance(body, str):
                texts.add(body)
        if held > MAX_FILE_BYTES:
            raise NotDone(f"its lines are over the {MAX_FILE_BYTES // 1024 ** 2} MiB the ledgers' file may be, after {pages} page(s)")
        if not answer.get("more"):
            break
        before, after = after, answer.get("next")
        if not isinstance(after, int) or isinstance(after, bool):
            raise NotDone("the store's answer is not one this workflow reads")
        if after <= before or not answer["lines"]:
            raise NotDone(f"the store says there is more and gives nothing further, after {pages} page(s)")
    used, most_seconds = _clock() - began, min(d for d in (deadline, waits.end) if d is not None) - began
    if used > WARN_SHARE * most_seconds:
        print(f"::warning::the {ledger} ledger's {pages} page(s) took {used:.0f} of the {most_seconds:.0f} s they have; past them it is left out: read whole from GitHub, "
              "or refused once it has left GitHub (scripts/ledgers_fetch.py LEDGER_SECONDS)")
    return {"schema": 1, "ledger": ledger, "months": months, "fetched_at": markers.iso(now), **({"since": since} if since else {}),
            "lines": lines, "complete": (check or {}).get("complete"), **({"sources": sources} if sources else {}),
            **({"revokes": revokes} if revokes is not None else {})}


# The runs a ledger line names (its writer, and the runs it is about), and how
# far back the doctor's arch check reads work and review runs' jobs.
_RUN_NAMED = re.compile(r"\b(?:run|work|parked|gone)=([1-9][0-9]{0,14})\b")
# Runs by id to one read: at about 400 bytes a record, 1,000 is ~400 KB, well
# under the broker's 1 MB relay (2,000 came near it by 2026-12-12).
RUN_IDS_A_READ = 1000
JOBS_HOURS = 25
# Runs with their jobs to one read. The broker relays at most 1 MB of the
# store's answer (broker MAX_SESSIONS_ANSWER_BYTES); 2026-12-12 a read of 1,000
# runs with their jobs was over it, the broker answered 503 (answer_too_large),
# and the run checks lost every run the reads by id had already brought.
JOBS_A_READ = 100


def fetch_runs(broker: str, repo: str, parts: dict, now, with_jobs: bool, end: float | None = None, waits: _Waits | None = None, also: list = ()) -> dict:
    """The control repository's completed runs the store keeps (ticket 732
    follow-up): every run a fetched ledger line names (and `also`), and with `with_jobs`
    (a full fetch: the tick's, a schedule run's) the last JOBS_HOURS' runs
    with their jobs, for the doctor. {repo, records, jobs}."""
    ids = sorted({int(m) for part in parts.values() for line in part.get("lines") or [] if isinstance(line, dict)
                  for m in _RUN_NAMED.findall(str(line.get("body") or ""))} | set(also))
    # A run of the forge's own is none of GitHub's, whatever its number is there (ledgerread.learn_forge_runs).
    ledgerread.learn_forge_runs(repo, parts)
    ids = [run for run in ids if (repo.lower(), run) not in github.FORGE_RUNS]
    records, jobs = {}, {}
    # A read by ids that the store cut under its page's bytes (control#2870)
    # says which of its runs it left (`rest`), asked next. A read that fails
    # keeps the runs read before it: a run not read is asked of GitHub by the
    # run checks, as one the store does not keep.
    asks = [ids[at:at + RUN_IDS_A_READ] for at in range(0, len(ids), RUN_IDS_A_READ)]
    reads, short = 0, False
    while asks and reads < RUN_PAGES * 2:
        asked, reads = asks.pop(0), reads + 1
        try:
            answer = _read(broker, "/v1/sessions/runs/read", {"schema": 1, "repo": repo, "ids": asked}, end, waits)
        except NotDone as error:
            if not records:
                raise
            short = True
            left = len(asked) + sum(len(a) for a in asks)
            print(f"::warning::{left} run(s) were not read from the store (the run checks ask GitHub); the {len(records)} read before are kept: "
                  f"{prompts.one_line(str(error), 200)}")
            break
        for record in answer.get("runs") or []:
            if isinstance(record, dict) and isinstance(record.get("id"), int):
                records[record["id"]] = record
        rest, asked_set = answer.get("rest"), set(asked)
        if answer.get("more") and isinstance(rest, list) and rest and all(isinstance(i, int) and not isinstance(i, bool) and i in asked_set
                                                                            for i in rest) and len(rest) < len(asked):
            asks.insert(0, rest)
    if with_jobs:
        # The doctor's part: a read that fails leaves the runs read by id
        # above as they are (the run checks need only those), and no jobs.
        after, found_jobs = 0, {}
        try:
            for _ in range(RUN_PAGES):
                answer = _read(broker, "/v1/sessions/runs/read", {"schema": 1, "repo": repo, "since": markers.iso(now - timedelta(hours=JOBS_HOURS)),
                                                                 "after": after, "limit": JOBS_A_READ, "jobs": True}, end, waits)
                for record in answer.get("runs") or []:
                    if isinstance(record, dict) and isinstance(record.get("id"), int):
                        records[record["id"]] = record
                found_jobs.update({k: v for k, v in (answer.get("jobs") or {}).items() if isinstance(v, dict)})
                after = answer.get("next")
                if not answer.get("more") or not isinstance(after, int):
                    break
            jobs = found_jobs
        except NotDone as error:
            print(f"::warning::the runs' jobs were not fetched from the store (the doctor's arch check asks GitHub); "
                  f"the runs themselves were: {prompts.one_line(str(error), 200)}")
    return {"repo": repo, "records": [records[i] for i in sorted(records)], "jobs": jobs, **({"short": True} if short or asks else {})}


IMPROVING_ROUTE = "/v1/sessions/improving/read"


def _read(broker: str, path: str, ask: dict, end: float | None = None, waits: _Waits | None = None) -> dict:
    """One read of the store's runs, with a fresh identity token; not past `end` (`_Waits.end`). With `waits`, a broker
    that gives no answer or answers 503 is waited for, as for a ledger's page, and asked again: on 2026-12-22 the broker
    restarted between the ledgers and the runs, and Plan asked GitHub for 1,722 runs, an hour's allowance."""
    while True:
        asked = _clock()
        try:
            return _read_once(broker, path, ask, end)
        except Away:
            if waits is None or not waits.away(asked):
                raise


def _read_once(broker: str, path: str, ask: dict, end: float | None) -> dict:
    if end is not None and end - _clock() <= 1:
        raise NotDone("the fetch ran out of its time")
    identity = _identity(broker)
    if end is not None and end - _clock() <= 1:
        raise NotDone("the fetch ran out of its time")
    request = urllib.request.Request(f"{broker}{path}", data=json.dumps(ask, separators=(",", ":")).encode("ascii"), method="POST",
                                     headers={"Authorization": f"Bearer {identity}", "Content-Type": "application/json", "Accept": "application/json",
                                              "User-Agent": "agent-ledgers-fetch"})
    try:
        status, answer = brokerclient.answer(request, max_bytes=MAX_PAGE_BYTES, timeout=60 if end is None else max(1.0, min(60.0, end - _clock())))
    except OSError as error:
        raise Away(f"the account broker at {broker} did not answer ({type(error).__name__})") from None
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1:
        raise (Away if status == 503 else NotDone)(f"the store's runs could not be read (the account broker answered {status})")
    ownrepo.learn(answer)
    return answer


def attach_refused(broker: str, parts: dict, now, waits: _Waits | None = None) -> str:
    """Each part's last complete copy with the lines of its ledger the store
    refuses (`complete.refused`: [{id, issue, month, at, why}]), from the
    store's own ledger of them, read after the parts: a copy is counted
    complete without a line only once that line is noted there. When it
    cannot be read, every copy's `refused` is None: its readers do not take
    the copy. A few words for the step's line."""
    try:
        noted = ledgerstore.refused_entries(_bounded(ledgerstore.REFUSED_LEDGER, lambda: fetch_ledger(broker, ledgerstore.REFUSED_LEDGER, now, waits), waits=waits)["lines"])
    except NotDone as error:
        print(f"::warning::the lines the store refuses were not fetched; no ledger's copy is read from the store: {prompts.one_line(str(error), 400)}")
        noted = None
    if noted and brokerclient.on_forge():
        # What stands for each there. One with nothing is read by nobody: its ledger is then not read either.
        try:
            kept = ledgerstore.cuts(_bounded(ledgerstore.CUT_LEDGER, lambda: fetch_ledger(broker, ledgerstore.CUT_LEDGER, now, waits), waits=waits)["lines"])
        except NotDone as error:
            print(f"::warning::what stands for the lines the store refuses was not fetched: {prompts.one_line(str(error), 400)}")
            kept = {}
        noted = {name: [dict(entry, cut=kept[entry["id"]]) if entry["id"] in kept else entry for entry in entries] for name, entries in noted.items()}
    for name, part in parts.items():
        if isinstance(part.get("complete"), dict):
            part["complete"] = dict(part["complete"], refused=None if noted is None else noted.get(name, []))
    if noted is None:
        return "the lines the store refuses: not fetched"
    count = sum(len(noted.get(name, [])) for name in parts)
    return f"{count} line(s) the store refuses, read from {'what stands for them there' if brokerclient.on_forge() else 'GitHub'}" if count else "no line the store refuses"


def attach_checked(broker: str, parts: dict, now, waits: _Waits | None = None) -> str:
    """On the lab's forge: which approvals from before the engine moved GitHub said nobody ever edited (ledgerstore.CHECKED_LEDGER),
    into the Reviews part (`checked`), for the merge check (agentlib/reviewguard.py). Without them those approvals merge nothing,
    and their changes are reviewed again. A few words for the step's line, '' where there is nothing to fetch."""
    part = parts.get("reviews")
    if part is None or not brokerclient.on_forge():
        return ""
    try:
        found = _bounded(ledgerstore.CHECKED_LEDGER, lambda: fetch_ledger(broker, ledgerstore.CHECKED_LEDGER, now, waits), waits=waits)
    except NotDone as error:
        print(f"::warning::what GitHub said of the approvals from before the move was not fetched; they merge nothing: {prompts.one_line(str(error), 300)}")
        return "the approvals from before the move: not fetched"
    part["checked"] = ledgerstore.checked(found["lines"])
    return f"{len(part['checked'])} approval(s) from before the move count"


MAX_PLANE_ITEM_BYTES = 256 * 1024


def fetch_plane_item(broker: str, cfg, parts: dict) -> tuple[dict | None, str]:
    """For a work run's `ledgers` job (docs/plane.md, "Starting from the
    item", P4b 3a): the Plane item this run's issue was copied from, read
    now through the broker (`POST /v1/plane/item`), for the prepare job's
    shadow comparison with the copy. The item is the one the Plane ledger's
    line for this repository and issue names (written by the tick as
    github-actions[bot]); nothing is decided from it yet. For a run of an
    item with no issue (`IN_ISSUE` 0, `IN_SUBJECT` plane:<REF>, 3c-2): the
    item its subject names, which the prepare job takes the run's task
    from. (part or None, words for the step's line); never raises."""
    repo, issue = runtime.env("IN_REPO"), runtime.env("IN_ISSUE")
    settings = getattr(cfg, "plane", None)
    subject = markers.SUBJECT_RE.fullmatch(runtime.env("IN_SUBJECT").strip())
    if settings is not None and repo and issue in ("0", "") and subject:
        # A run of the item itself, with no issue (P4b 3c-2): the item its
        # subject names, which the prepare job takes the task from; or a
        # review of its pull request (review.yml `subject`, 3c-4), whose
        # reviewer is given the item's text.
        found = {"item": "", "ref": subject.group(1)}
        return _plane_item(broker, settings, found)
    if settings is None or not repo or not issue.isdigit() or "plane" not in parts:
        return None, ""
    found = None
    pattern = trackers.PLANE._line_re()
    for line in parts["plane"].get("lines") or []:
        if not isinstance(line, dict) or line.get("author") != "github-actions[bot]":
            continue
        match = pattern.match(str(line.get("body") or "").replace("\r\n", "\n"))
        if match and match.group(1) == repo and int(match.group(2)) == int(issue):
            found = {"item": match.group(3), "ref": match.group(5)}
            break                                    # the earliest line, as the start check takes it
    if found is None:
        return None, "no Plane item for this issue"
    return _plane_item(broker, settings, found)


def _plane_item(broker: str, settings, found: dict) -> tuple[dict | None, str]:
    """`fetch_plane_item`'s read of one item by its reference (`found`:
    {item, ref}; `item` '' when only the reference is known)."""
    ask = {"ref": found["ref"], "label": settings.ready_label}
    try:
        request = urllib.request.Request(f"{broker}/v1/plane/item", data=json.dumps(ask, separators=(",", ":")).encode("ascii"), method="POST",
                                         headers={"Authorization": f"Bearer {_identity(broker)}", "Content-Type": "application/json",
                                                  "Accept": "application/json", "User-Agent": "agent-ledgers-fetch"})
        status, answer = brokerclient.answer(request, max_bytes=MAX_PLANE_ITEM_BYTES, timeout=30)
    except (OSError, NotDone) as error:
        return None, f"Plane item {found['ref']}: not fetched ({type(error).__name__})"
    if status != 200 or not isinstance(answer, dict) or answer.get("schema") != 1:
        # A broker from before the route answers 404: the shadow waits for it.
        return None, f"Plane item {found['ref']}: not fetched (the account broker answered {status})"
    return dict(found, document=answer), f"Plane item {found['ref']}: fetched"


def _plain(value) -> str:
    """A number or a time of the store's for the step's log; anything else is not printed (the runner reads commands there)."""
    return str(value) if re.fullmatch(r"[0-9TZ:.+-]{1,40}", str(value)) else "?"


def wait_seconds() -> int:
    """How long this fetch waits for a broker that gives no answer (LEDGERS_WAIT_SECONDS; a run's own names none)."""
    value = runtime.env("LEDGERS_WAIT_SECONDS").strip()
    if not value:
        return RUN_WAIT_SECONDS
    return min(MAX_WAIT_SECONDS, int(value)) if value.isdigit() else 0


def most_seconds() -> int:
    """When this fetch asks for its last page (LEDGERS_MOST_SECONDS, for a step whose own limit leaves room for it; else what a
    fetch that waits has, or a run's)."""
    value = runtime.env("LEDGERS_MOST_SECONDS").strip()
    own = FETCH_MOST_SECONDS if runtime.env("LEDGERS_WAIT_SECONDS").strip() else RUN_MOST_SECONDS
    return max(own, min(MOST_SECONDS, int(value))) if value.isdigit() else own


def _bounded(ledger: str, fetch_one, most: float | None = None, waits: _Waits | None = None):
    """`fetch_one()`, for a ledger (LEDGER_SECONDS) in a thread of its own that is waited
    for only that long: past it, NotDone (that ledger left out, the rest kept), however the time went (a slow
    identity token, a page that streams slowly, the broker's outage wait). The thread is left to end with the
    process. Astra on #4831: a deadline checked inside the requests still had gaps. `most`: this long
    instead, grace included, whichever ledger it is."""
    budget = most - FETCH_GRACE_SECONDS if most is not None else (waits and waits.ledger or LEDGER_SECONDS) if ledger in ledgerstore.LEDGERS else None
    ends = waits is not None and waits.end is not None      # a fetch that waits: every ledger is left at its end
    if budget is None and not ends:
        return fetch_one()
    box: dict = {}

    def run():
        try:
            box["part"] = fetch_one()
        except BaseException as error:  # noqa: BLE001 - handed to the caller as it was raised
            box["error"] = error

    worker = threading.Thread(target=run, name=f"fetch-{ledger}", daemon=True)
    began, before = _clock(), waits.lost if waits else 0
    worker.start()
    while worker.is_alive():
        # What the store was waited for comes on top of the ledger's own budget; the fetch's end holds for both.
        until = [began + budget + FETCH_GRACE_SECONDS + (waits.lost - before if ends else 0)] if budget is not None else []
        left = min(until + ([waits.end + FETCH_GRACE_SECONDS] if ends else [])) - _clock()
        if left <= 0:
            raise NotDone("the fetch ran out of its time" if budget is None else f"its pages took more than {budget + FETCH_GRACE_SECONDS} s, or the fetch ran out of its time")
        worker.join(left)
    if "error" in box:
        raise box["error"]
    return box["part"]


def fetch_side_by_side(wanted: list, fetch_one, waits: _Waits) -> dict:
    """{ledger: (its part or None, why not or None, seconds)}: one small ledger alone first (a broker that gives no
    answer is waited for there, once), then FETCH_AT_ONCE at a time: one lane takes the long ones first, the others the
    small ones, and each goes on with what the other has not begun. So a slow store costs Reviews, never Runs or the small ones
    behind it (2026-12-27: Reviews and Runs held both lanes, the tick had 17 small ones not read, and 15 work runs
    stopped for want of Grants or Unstick, whose lines are in the store alone). One the store refused because
    it was busy is asked again at the end, alone, as long as RETRY_UNTIL_SECONDS leaves time to write the file; not in a
    fetch that waits (`_Waits`), which has waited for the store already, in the ledger's own place."""
    start = time.monotonic()

    def timed(ledger: str, most: float | None = None) -> tuple:
        began = time.monotonic()
        try:
            return _bounded(ledger, lambda: fetch_one(ledger), most, waits), None, time.monotonic() - began
        except NotDone as error:
            return None, error, time.monotonic() - began

    first = PROBE if PROBE in wanted else wanted[0] if wanted else None
    got = {first: timed(first)} if first else {}
    small = sorted((x for x in wanted if x != first and x not in FETCH_LONG), key=lambda x: x == FETCH_LAST_SMALL)
    long = [x for x in FETCH_LONG if x in wanted and x != first]
    rest, taking = small + long, threading.Lock()

    def lane(mine: list, others: list) -> None:
        while True:
            with taking:
                ledger = mine.pop(0) if mine else others.pop(0) if others else None
            if ledger is None:
                return
            got[ledger] = timed(ledger)

    with concurrent.futures.ThreadPoolExecutor(max_workers=FETCH_AT_ONCE) as pool:
        for lane_done in [pool.submit(lane, *((long, small) if n == 0 and FETCH_AT_ONCE > 1 else (small, long))) for n in range(FETCH_AT_ONCE)]:
            lane_done.result()
    for ledger in rest:
        _, error, seconds = got[ledger]
        left = RETRY_UNTIL_SECONDS - (time.monotonic() - start)
        if waits.end is None and left > FETCH_GRACE_SECONDS + 1 and isinstance(error, PageRefused) and not error.too_large:
            part, error, again = timed(ledger, left)
            got[ledger] = part, error, seconds + again
    return got


def _base() -> dict:
    """The ledgers an earlier fetch of this run left, to go on from: the file LEDGERS_BASE names, taken only with the hash
    its job announced (LEDGERS_BASE_SHA256) and only when it names this run and that job. {} without one: a fetch from the start."""
    path, wanted, run = runtime.env("LEDGERS_BASE"), runtime.env("LEDGERS_BASE_SHA256").strip().lower(), runtime.env("GITHUB_RUN_ID")
    if not path or not wanted or not run.isdigit():
        return {}
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_FILE_BYTES + 1)
    except OSError:
        return {}
    if len(data) > MAX_FILE_BYTES or not hmac.compare_digest(hashlib.sha256(data).hexdigest(), wanted):
        print("::warning::this run's first ledgers file is not the one its job announced: the ledgers are fetched from the start")
        return {}
    try:
        found = json.loads(data)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(found, dict) or found.get("schema") != 2 or found.get("run") != int(run) or found.get("job") != "ledgers" or not isinstance(found.get("ledgers"), dict):
        return {}
    return {name: ledgersource.unfold(part) for name, part in found["ledgers"].items() if isinstance(part, dict)}


def own_tickets(parts: dict) -> set:
    """The ticket this run is about (its inputs), where a part left it out. A review names its pull request alone: then the ticket the
    ledgers name beside it, or, where no line does, every ticket of that repository that was left out, for one of them may be its own."""
    repo, issue, pull = (runtime.env(name).strip().lower() for name in ("IN_REPO", "IN_ISSUE", "IN_PR"))
    mine = {t: pulls for part in parts.values() for t, pulls in (part.get("left") or {}).items() if repo and t.lower().rsplit("#", 1)[0] == repo}
    if issue.isdigit() and int(issue):
        return {t for t in mine if t.rsplit("#", 1)[1] == issue}
    if not mine or not pull.isdigit() or not int(pull):
        return set()
    named = {t.lower() for part in parts.values() for t, pulls in (part.get("left") or {}).items() if t in mine and int(pull) in pulls}
    for part in parts.values():
        for line in part.get("lines") or ():
            first = str(line.get("body") or "").split("\n", 1)[0]
            if f" pr={pull} " in first and f" repo={repo} " in first.lower() and (found := re.search(r" issue=(\d+) ", first)) and (int(found[1]) or " subject=" in first):
                named.add(f"{repo}#{int(found[1])}")
    return {t for t in mine if t.lower() in named} if named else set(mine)


def fetch(path: str, only: tuple = (), quiet: int = 0) -> str:
    """Leave each ledger's store lines and last complete copy in `path`
    (with `only`, those ledgers alone: a start check needs the Runs ledger),
    naming this run and this job, so the job it is handed to can tell it is
    its own run's (agentlib/ledgerread.py `use_file`). One sentence; a
    warning per ledger not fetched."""
    cfg = config.load()
    broker = _broker(cfg)
    if not broker:
        return "There is no account broker to ask (accounts.source or AGENT_BROKER_URL): Plan reads the ledgers from GitHub."
    if not path:
        raise NotDone("no file was named")
    now = runtime.now()
    until = most_seconds()
    parts, said, waits = {}, [], _Waits(wait_seconds(), until)
    # The shift doctor's run alone reads the ledgers no other fetch carries: from here, for their lines may be in the
    # store alone, and may have been an hour ago.
    doctors = runtime.env("IMPROVING_READ") == "1"
    wanted = [ledger for ledger in ledgerstore.LEDGERS if (ledger in only if only else doctors or ledger not in ledgerstore.NOT_FETCHED)]
    base = _base()
    begun = {} if base else _begun()
    began = time.monotonic()
    got = fetch_side_by_side(wanted, lambda ledger: fetch_ledger(
        broker, ledger, now, waits, base.get(ledger), max(quiet, ledgerstore.QUIET_DAYS[ledger]) if ledger in ledgerstore.QUIET_DAYS else 0,
        (begun.get("ledgers") or {}).get(ledger)), waits)
    took = time.monotonic() - began
    for ledger in wanted:
        title, (part, error, seconds) = ledgerstore.LEDGERS[ledger], got[ledger]
        if error is not None:
            print(f"::warning::the {title} ledger was not fetched from the store and is not in the file; its readers read it from GitHub, or not at all once it has left GitHub: "
                  f"{prompts.one_line(str(error), 400)}")
            said.append(f"{title}: not fetched ({seconds:.1f} s): {prompts.one_line(str(error), 200)}")
            continue
        parts[ledger] = part
        complete = part["complete"]
        said.append(f"{title}: {len(part['lines'])} line(s){' since the first fetch' if 'goes_on' in part else ''} in {seconds:.1f} s" + (f", complete to comment {_plain(complete.get('watermark'))} at {_plain(complete.get('at'))}"
                                                                 if isinstance(complete, dict) else ", no complete copy yet"))
    if waits.waited:
        print(f"The store or its broker was waited for {waits.waited} s in all.")
    if not parts:
        raise NotDone("no ledger could be fetched (" + "; ".join(said) + ")")
    said.append(f"all of them in {took:.1f} s, {FETCH_AT_ONCE} at once")
    if waits.end is not None:
        waits.end += FETCH_REST_SECONDS
    own = own_tickets(parts)
    try:
        if own:
            _bounded("this run's own ticket", lambda: bring(broker, parts, own, now, waits), waits=waits)
    except NotDone as error:
        # Its readers would take it for a ticket with no line: the ledgers that lack it are not used at all.
        lacks = sorted(name for name, part in parts.items() if own & set(part.get("left") or ()))
        print(f"::warning::this run's own ticket is not in {', '.join(lacks)} as fetched, and could not be read; left out: {prompts.one_line(str(error), 300)}")
        parts = {name: part for name, part in parts.items() if name not in lacks}
    said += [f"{ledgerstore.LEDGERS[name]}: {len(part['left'])} ticket(s) with no line for a while left out" for name, part in parts.items() if part.get("left")]
    said.append(attach_refused(broker, parts, now, waits))
    said += [words] if (words := attach_checked(broker, parts, now, waits)) else []
    # The completed runs those lines name, kept once in the store: the run checks answer from them.
    runs = None
    try:
        runs = _bounded("runs kept once", lambda: fetch_runs(broker, cfg.control_repo, parts, now, with_jobs=not only, end=waits.end, waits=waits, also=begun.get("runs") or ()), waits=waits)
        said.append(f"{len(runs['records'])} completed run(s) kept once" + (f", {len(runs['jobs'])} with their jobs" if runs["jobs"] else ""))
    except NotDone as error:
        print(f"::warning::the runs kept once were not fetched from the store; the run checks ask GitHub: {prompts.one_line(str(error), 300)}")
    plane_item, words = fetch_plane_item(broker, cfg, parts)
    if words:
        said.append(words)
    # How we're improving (the shift doctor's weekly check, docs/shift-doctor.md): asked for by the run, read only.
    improving = None
    if runtime.env("IMPROVING_READ") == "1":
        try:
            improving = _bounded("improving", lambda: _read(broker, IMPROVING_ROUTE, {"schema": 1}, waits.end), waits=waits)
            said.append("how we're improving, week by week")
        except NotDone as error:
            print(f"::warning::how we're improving was not read from the store; the improvement check waits for the next run: "
                  f"{prompts.one_line(str(error), 300)}")
    run = runtime.env("GITHUB_RUN_ID")
    number = {ownrepo.FIELD: ownrepo.told()} if ownrepo.told() else {}
    if any("goes_on" in part for part in parts.values()):
        number["first"] = {"sha256": begun["sha256"], "job": "ledgers"}
    elif only:
        runtime.set_output("newest", newest(parts, runs, now))
    parts = {name: ledgersource.folded(part) for name, part in parts.items()}
    text = json.dumps({"schema": 2, "run": int(run) if run.isdigit() else 0, "job": runtime.env("GITHUB_JOB"), "control": cfg.control_repo, **number, "ledgers": parts,
                       **({"runs": runs} if runs else {}), **({"plane_item": plane_item} if plane_item else {}),
                       **({"improving": improving} if improving else {})},
                      ensure_ascii=True, separators=(",", ":"))
    # Over the file's most: the largest ledger is left out (its readers read it from GitHub), then the next, never
    # every ledger at once (Astra on #4831: the Reviews ledger's 100 pages could fill most of it alone).
    while len(text) > MAX_FILE_BYTES and len(parts) > 1:
        largest = max(parts, key=lambda name: len(json.dumps(parts[name], separators=(",", ":"))))
        print(f"::warning::the {ledgerstore.LEDGERS.get(largest, largest)} ledger was left out of the file, which was {len(text)} bytes, "
              f"over {MAX_FILE_BYTES}; its readers read it from GitHub, or not at all once it has left GitHub")
        said.append(f"{ledgerstore.LEDGERS.get(largest, largest)}: left out, the file was over its {MAX_FILE_BYTES // 1024 ** 2} MiB")
        parts.pop(largest)
        text = json.dumps({"schema": 2, "run": int(run) if run.isdigit() else 0, "job": runtime.env("GITHUB_JOB"), "control": cfg.control_repo, **number, "ledgers": parts,
                           **({"runs": runs} if runs else {}), **({"plane_item": plane_item} if plane_item else {}),
                           **({"improving": improving} if improving else {})},
                          ensure_ascii=True, separators=(",", ":"))
    if len(text) > MAX_FILE_BYTES:
        raise NotDone(f"the store's ledgers are {len(text)} bytes, over {MAX_FILE_BYTES}")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="ascii") as out:
        out.write(text)
    # For a `ledgers` job (slice 4): the file's hash, which the next job
    # checks before its scripts read it; the tick's step reads its own file.
    runtime.set_output("out_sha256", hashlib.sha256(text.encode("ascii")).hexdigest())
    if len(text) > WARN_SHARE * MAX_FILE_BYTES:
        print(f"::warning::the ledgers' file is {len(text) / 1024 ** 2:.0f} of at most {MAX_FILE_BYTES // 1024 ** 2} MiB; past it the largest ledger is left out: "
              "read whole from GitHub, or refused once it has left GitHub (agentlib/ledgerread.py MAX_FILE_BYTES)")
    said.append(f"the file is {len(text) / 1024 ** 2:.0f} of at most {MAX_FILE_BYTES // 1024 ** 2} MiB")
    return "The ledgers from the store: " + "; ".join(said) + "."


def main(argv=None) -> int:
    arguments = sys.argv[1:] if argv is None else list(argv)
    try:
        only, quiet = (), 0
        if len(arguments) == 4 and arguments[2] == "--quiet" and arguments[3].isdigit():
            arguments, quiet = arguments[:2], int(arguments[3])
        if len(arguments) == 4 and arguments[2] == "--only":
            only = tuple(name for name in arguments[3].split(",") if name in ledgerstore.LEDGERS)
            if not only:
                raise NotDone("--only names no ledger the store keeps")
            arguments = arguments[:2]
        if len(arguments) != 2 or arguments[0] != "fetch":
            raise NotDone("usage: ledgers_fetch.py fetch <file> [--only <ledger>,... | --quiet <days>]")
        # A name made for this run, for a `ledgers` job's artifact (no other job can upload under it first).
        runtime.set_output("suffix", secrets.token_hex(8))
        print(fetch(arguments[1], only, quiet))
    except BaseException as error:  # noqa: BLE001 - never a failed tick
        if isinstance(error, KeyboardInterrupt):
            raise
        if isinstance(error, runtime.Stop):
            return 0
        words = str(error) if isinstance(error, NotDone) else f"{type(error).__name__}: {error}"
        print(f"::warning::the ledgers were not fetched from the store; Plan reads them from GitHub: {prompts.one_line(words, 400)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
