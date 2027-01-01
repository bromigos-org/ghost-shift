"""The engine's ledgers read from the session store (Runs, Reviews and
Accounts), with only the mirror's tail from GitHub (docs/sessions.md, "The
ledgers in the store"; ticket 732, slices 1b and 2).

The tick's step before Plan (scripts/ledgers_fetch.py) leaves, for each
ledger, the store's lines of this month and last month (the Accounts
ledger's last days only) and its last complete copy of the mirror (the
newest comparison with no line failed: when, and the newest comment id the
mirror had, the watermark), in one file. Plan then reads each ledger as:

  * the store's lines up to the watermark, as the mirror's comments
    (agentlib/ledgerstore.py `as_comments`: every reader reads the same
    fields from either), and
  * the mirror's tail after the watermark from GitHub: each of the months'
    issues read `since` the watermark line was written (a few minutes
    before, for clocks), only the comments after the watermark kept,

merged, one line per comment id. That covers the lag of the copy (the
session store's run follows the tick, so the newest lines are not there yet).

A line the store refuses by its own check (its screen, or its limit) is never
in the store, and a copy is complete without it once the store has noted it
(agentlib/ledgerstore.py REFUSED_LEDGER); the fetch step hands each part's
noted lines with its copy (`complete.refused`: each one's comment id, issue,
month and time). `resolve_refused` reads each such line alone from GitHub,
by its id, into the part's lines (once a process), and `read` takes the copy
only when every noted line of its months and window was read so: one it
could not read (`refused_line`), or a list the fetch step could not read
(`refused_unknown`), is the whole ledger from GitHub, never a copy read as
if it held that line.

It reads the whole ledger from GitHub instead, with a warning naming its
reason (FALLBACKS), when the store could not be read, when the file is out
of shape or not of these months, when the store has no complete copy yet,
or when that copy is more than a day old (older than four ticks it is read all the same, its tail longer). Every line is held to the
planner's checks either way (the run check, the author): the store is never
trusted more than the mirror's comments.

Pure: the GitHub read is the caller's (`read_tail`). Standard library only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
from datetime import datetime, timedelta, timezone

from . import brokerclient, infrahold, ledgerdirect, ledgersource, ledgerstore, markers, ownrepo
from . import github
from .github import ACTIONS_BOT, GitHubError

__all__ = ["CURRENT_TICKS", "TAIL_SKEW", "PAGE", "FALLBACKS", "REREAD_SKEW", "read", "full_calls", "remember", "forget", "issue_comments", "of_repo", "renumbered", "NUMBERED"]

# How many ticks old the last complete copy may be. 4 (40 minutes at 10-minute ticks) since
# 3 Dec 2026, 2 before: the session step cannot copy while the workflow token is out of
# allowance, and every copy went stale with it. Lines added or edited since the copy are
# read from GitHub (the tail) either way; what an older copy cannot show is a comment
# deleted since, and nothing in the engine deletes a ledger comment or undoes anything by
# deleting one (an undo is a line of its own: a refund, a cancel), the coordinator's check.
CURRENT_TICKS = 4
# How old a copy may be and still be read, with a longer tail from GitHub (2026-12-19). Past
# CURRENT_TICKS the copy is only behind, never wrong (nothing deletes a ledger comment, above):
# read whole from GitHub instead, the Runs, Reviews and other ledgers cost Plan 278 s and 502 calls
# of its 600 s, every tick ran out of time, no tick's session step ran, and so the copy never caught
# up. The tail is what the copy lacks, issue by issue, read `since` its watermark.
STALE_LIMIT_MINUTES = 24 * 60
# Only these ledgers, whose readers never decide on whether a line was edited (the store's copy keeps no
# `updated_at`, so an edit a person made on GitHub is not in it): the large append-only records. Grants,
# Choices, Keeper, Triage, Lead, Unstick and the rest reject an edited line on purpose (a person's edit
# ends a grant), so they keep the four-tick copy and fall back to GitHub past it (the review of control#4507).
# Those that left GitHub are read from the longer tail too (`long_copy`, 2026-12-23): a line of theirs that a person edited
# before the copy was taken back in the store (`edits`), and one edited since is in the tail with its edit time, for GitHub's
# `since` goes by that. GitHub's comments alone would not do for them (`only_github`): with a copy 41 minutes old nothing could
# be read at all, and before they moved each reader in a job read the whole ledger again, a minute each time.
LONG_COPY_LEDGERS = ("runs", "reviews", "accounts", "plan_cost", "waits")
# How old a copy a step may take instead (`remember(copy_minutes=...)`): a work run's
# verify step takes its own run's first `ledgers` file, fetched before the agent ran
# (2026-12-14: with no file it read the Reviews and Unstick ledgers whole from GitHub,
# about 116 calls a run, a third of the workflow token's hour). None: CURRENT_TICKS.
COPY_MINUTES: int | None = None
# `matching` takes the copy as an index only (every comment it gives is GitHub's, by
# id): a copy this old still only lengthens the tail.
MATCHING_COPY_MINUTES = 24 * 60
# How long before the watermark line was written the tail is read from (GitHub's
# `since` is an update time; a comment written in the same moment is still read).
TAIL_SKEW = timedelta(minutes=10)
# A direct line's id as the store gives it (sessions/sessions.py DIRECT_ID_BASE): its seq above every comment's id.
DIRECT_ID_BASE = ledgerstore.DIRECT_ID_BASE
# GitHub's comments per page (agentlib/github.py `paginate`).
PAGE = 100
# The ledgers file at most, for the fetch that writes it and every reader of it. 96 MiB until 2026-12-23, when the file was
# 102 MB and the Reviews ledger was left out of it: about 150 calls to GitHub for each reader of a round.
MAX_FILE_BYTES = 256 * 1024 * 1024
# The most refused lines one part reads from GitHub by id (one call each);
# any more and the reader reads that ledger whole (`refused_line`).
MAX_REFUSED_READS = 20
# Why Plan read the whole ledger from GitHub, one code each: in its warning,
# and on the Plan cost line (`runs_why`), so the line says which one fired.
FALLBACKS = {
    "not_fetched": "the store's lines were not fetched",
    "bad_file": "the store's file is not one this planner reads",
    "other_months": "the store's file is not of this month and the last",
    "no_copy": "the store has no complete copy of the mirror yet",
    "bad_copy": "the store's last complete copy is out of shape",
    "stale_copy": "the store's last complete copy is too old (four ticks; a day for the large append-only ledgers)",
    "no_watermark": "the store's lines do not include its own watermark",
    "refused_line": "a line the store refuses was not read from GitHub",
    "refused_unknown": "the store's list of the lines it refuses was not fetched",
    "bad_sources": "the store's intervals of where the ledger's lines were written are out of shape",
    "bad_line": "a line of the store's file is out of shape, or given twice",
    "no_revokes": "the store's list of the lines taken back was not fetched, or is out of shape",
    "edits_unread": "the store's copy was not made with every comment's edit time",
}
# A ledger issue a process read once is read again only from this long before
# its last read (GitHub's `since` is an update time; its clock and the
# runner's differ by seconds).
REREAD_SKEW = timedelta(minutes=10)
# The ledger issues this process read from GitHub (`remember`): None, every
# read is GitHub's whole read, as before. {(org, repo, number): {"from": the
# `since` of its first read or None for the whole issue, "at": when the last
# read was sent, "comments": {id: comment}}}.
_MEMO: dict | None = None
# The same, for a ledger a process with a ledgers file (`use_file`) had to read whole from GitHub after all (`_once`): None, no
# such process. Apart from _MEMO, so the strict reads (`matching`: what a merge or an approval is decided on) stay as they are.
# (2026-12-23: Act read the Plane ledger whole for each of six starts, a minute each, and was cut off at the job's 25 minutes.)
_WHOLE: dict | None = None
# Never kept so, each read is GitHub's whole read: what a person allowed. A line of these edited since would be seen, one
# deleted since would not.
READ_EACH_TIME = ("grants", "unstick", "security_accepted", "admin_proposals")
# A read-only step's list of the ledger issues (`remember(list_once=True)`):
# None, every ledger read lists them, as before. {"issues": the list, "at":
# when it was listed, "titles": the titles asked for}. A read from it is the
# read it would have been at that moment for an issue the list says nothing
# was written on since (its `updated_at`), so it is listed again once it is
# LIST_FRESH old.
_LISTED: dict | None = None
LIST_FRESH = timedelta(minutes=2)


def long_copy(name: str, spans) -> bool:
    """Whether a copy of this ledger older than CURRENT_TICKS is read all the same, up to STALE_LIMIT_MINUTES, with a longer
    tail (LONG_COPY_LEDGERS)."""
    return name in LONG_COPY_LEDGERS or (spans is not None and any(span["source"] != ledgersource.GITHUB for span in spans))


# The ledgers a work run takes from the store before its model (work.yml's `ledgers` job, scripts/work_home.py): its
# preparation stops when `stale` names one of them.
WORK_READS = ("runs", "reviews", "plane", "linear", "tracker", "grants", "lead", "ghost_tickets", "choices", "unstick", "split", "trials")


def copied_at(part: dict) -> datetime | None:
    """When a store part's last complete copy was made; None with none, or a time nobody can read."""
    complete = part.get("complete")
    at = complete.get("at") if isinstance(complete, dict) else None
    try:
        return markers.parse_time(at) if isinstance(at, str) else None
    except ValueError:
        return None


def work_stale(ledgers: dict | None, now: datetime, tick_minutes: int) -> list:
    """The ledgers whose copy would stop a work run started now (`stale`, by the time its preparation has read them)."""
    return stale({name: part for name, part in (ledgers or {}).items() if name in WORK_READS},
                 now + timedelta(seconds=infrahold.PREPARES), tick_minutes)


def behind(ledgers: dict | None, now: datetime) -> list:
    """How old the copies are that a work run reads: [(ledger, minutes)], the oldest first; None minutes for one with no
    complete copy. Not those that will never be made again (`settled`). For the shift doctor's `ledger_copies`."""
    out = []
    for name, part in (ledgers or {}).items():
        if name not in WORK_READS or not isinstance(part, dict):
            continue
        copied = copied_at(part)
        if copied is None or not settled(ledgersource.intervals(part, name), copied, part.get("lines")):
            out.append((name, None if copied is None else max(0, int((now - copied).total_seconds() // 60))))
    return sorted(out, key=lambda row: (row[1] is not None, -(row[1] or 0), row[0]))


def stale(ledgers: dict | None, now: datetime, tick_minutes: int) -> list:
    """The ledgers of a store file (`use_file`'s parts) whose copy `read` would not take, so a
    reader would page each whole from GitHub: past CURRENT_TICKS (or COPY_MINUTES), or past
    STALE_LIMIT_MINUTES for one with a `long_copy`, or with no complete copy. Sorted names; [] with no file. 2026-12-21: with the ticks out of GitHub's allowance
    the copies aged, every work run's prepare and publish paged the Plane, Grants and other
    ledgers whole (about 450 calls a run), and that kept the ticks out of it: a work run takes
    this as the reason to wait (work.py prepare, `ledgers_stale`)."""
    out = []
    allowed = max(CURRENT_TICKS * max(1, int(tick_minutes)), COPY_MINUTES or 0)
    for name, part in sorted((ledgers or {}).items()):
        if not isinstance(part, dict):
            continue
        copied = copied_at(part)
        spans = ledgersource.intervals(part, name)
        limit = max(allowed, STALE_LIMIT_MINUTES) if long_copy(name, spans) else allowed
        if copied is None or (now - copied > timedelta(minutes=limit) and not settled(spans, copied, part.get("lines"))):
            out.append(name)
    return out


def settled(spans, copied: datetime | None, lines=None) -> bool:
    """Whether a complete copy made at `copied` holds every comment this ledger will ever have: the last stretch written
    as comments ended TAIL_SKEW before it (the ledger is the store's alone since). Such a copy is never old: every line
    since is the store's own, read with it. GitHub has nothing newer, and is not asked.

    On the lab's forge so is the last copy of a ledger that has left GitHub (`dual` too: ledgerwrite.py writes no comment
    there), for no other is ever made: the engine that made comments, and copies of them, was GitHub's. `lines`, the part's
    own, say whether that copy was made near the end of it: not more than STALE_LIMIT_MINUTES before the last line a run at
    GitHub wrote with a comment. (Until 2026-12-24 a tick there could read no ledger a day after the last copy, those of the store's alone
    among them.)"""
    written = [span for span in spans or () if span["source"] != ledgersource.STORE]
    last = written[-1]["to"] if written else None
    if copied is None:
        return False
    if not written or (last is not None and markers.parse_time(last) + TAIL_SKEW <= copied):
        return True
    if not brokerclient.on_forge() or ledgersource.current(spans) == ledgersource.GITHUB:
        return False
    theirs = [line["at"] for line in whole_seconds(lines or []) if isinstance(line, dict) and _is_direct(line) and ledgersource._real(line.get("at"))
              and (line.get("writer") or {}).get("place", "github") == "github" and ledgersource.source_at(spans, line["at"]) != ledgersource.STORE]
    return not theirs or markers.parse_time(max(theirs)) <= copied + timedelta(minutes=STALE_LIMIT_MINUTES)


# The ledgers this process had no copy of and could not read from GitHub either, by title, with why (`NoCopy`): Plan says them in
# one line and ends the tick red (scripts/plan.py `store_away`), so the tick keeper tells the founders after three in a row.
AWAY: dict = {}


class NoCopy(GitHubError):
    """A ledger with lines the store alone has, and no copy of it here to read. A GitHubError, so that its reader does
    what it does when GitHub's ledger cannot be read: the planner decides nothing this tick."""

    def __init__(self, words: str):
        super().__init__(503, "GET", "the session store", words)


def store_only(cfg, name: str | None) -> bool:
    """Whether a run with no copy of this ledger can't go on from GitHub's comments: it is, or was, the store's alone, or
    a line of it can be taken back in the store, which GitHub knows nothing of (`dual` too)."""
    wanted = (getattr(cfg, "ledger_sources", None) or {}).get(name)
    return wanted in (ledgersource.STORE, ledgersource.GITHUB) or (wanted is not None and (name in ledgerstore.EDIT_SENSITIVE or brokerclient.on_forge()))


def only_github(cfg, name: str | None, part, now: datetime, months: int, since: datetime | None = None, why: str = "not_fetched") -> None:
    """Raises NoCopy when GitHub's comments alone are not this ledger's lines since then: it was the store's alone for
    some of that time (the part says), or may have been (no part, and the configuration names it `store`, or `github`:
    a ledger is named `github` when it was taken back). `dual` with no part is GitHub's as before: every line has its
    comment, but one GitHub did not take. On the lab's forge always, but for a ledger the store has never held
    and no configuration names (a control repository that began there): GitHub's comments aren't there."""
    wanted = (getattr(cfg, "ledger_sources", None) or {}).get(name)
    spans = ledgersource.intervals(part, name) if isinstance(part, dict) else None
    # A line of these is taken back in the store, which GitHub knows nothing of: in `dual` too, and for good once it was kept
    # there at all, for a comment made since can be taken back there as well. Never GitHub's alone.
    ends = name in ledgerstore.EDIT_SENSITIVE
    if spans is not None:
        start = markers.iso(since) if since is not None else f"{ledgerstore.months_back(now, months)[-1]}-01T00:00:00Z"
        lacks = (any(span["source"] == ledgersource.STORE and (span["to"] is None or span["to"] > start) for span in spans)
                 or (ends and any(span["source"] != ledgersource.GITHUB for span in spans)))
    else:
        lacks = store_only(cfg, name)
    # Its comments are GitHub's: the forge's own tickets would give an empty ledger, or a few lines of it, to decide on.
    held = isinstance(part, dict) and bool(part.get("lines") or part.get("complete"))
    if lacks or (brokerclient.on_forge() and (wanted is not None or held)):
        AWAY.setdefault(ledgerstore.LEDGERS.get(name, name), why)
        held_there = wanted == ledgersource.STORE or any(span["source"] == ledgersource.STORE for span in spans or ())
        raise NoCopy(f"the {ledgerstore.LEDGERS.get(name, name)} ledger " + ("has lines in the session store alone" if held_there else "is read from the session store only") + f", and there is no copy of it here to read ({why}); "
                     "GitHub's comments are not all of it")


def away_line(away: dict | None = None) -> str:
    """'' when no ledger was missed, else the one line that names the store and what this tick could not do."""
    away = AWAY if away is None else away
    if not away:
        return ""
    names = sorted(away)
    return (f"The session store is away: no copy of {'ledger' if len(names) == 1 else 'ledgers'} {', '.join(names)} ({', '.join(sorted(set(away.values())))}), "
            "whose lines are there and not all on GitHub. What needs them waits for the next tick.")


def full_calls(counts: dict) -> int:
    """The calls a read of the whole ledger from GitHub costs: each issue's
    comments, a page of PAGE at a time (one for an empty issue)."""
    return sum(max(1, math.ceil(n / PAGE)) for n in counts.values())


def _github(code: str, detail: str = "", warn: bool = True) -> tuple:
    return None, {"source": "github", "why_code": code, "why": FALLBACKS[code] + (f" ({detail})" if detail else ""), "warn": warn}


def read(document, issues: list, read_tail, now: datetime, tick_minutes: int, ledger: str = "runs", since: datetime | None = None, months: int = 2) -> tuple:
    """(comments or None, what happened). `document`: the fetch step's part
    for this ledger (None when there was none); `issues`: the months'
    issues of the ledger ({number, title}) the planner found; `since`: only
    lines written since then (the Accounts ledger's window: the store's
    lines and the tail alike); `read_tail(number, since)`: one issue's
    comments from GitHub written or edited since then. None: read the whole
    ledger from GitHub, for the reason said (`why_code`, one of FALLBACKS,
    and `why` in words; `warn` when it is worth a warning). Otherwise the merged comments, and {source: "store", lines
    (from the store), tail (from GitHub), tail_calls, saved (the calls a
    whole read would have cost, less the tail's)}."""
    if document is None:
        return _github("not_fetched", warn=False)
    if not isinstance(document, dict) or document.get("schema") != 1 or document.get("ledger") != ledger or not isinstance(document.get("lines"), list):
        return _github("bad_file")
    # Where each stretch of the ledger was written (agentlib/ledgersource.py): all GitHub's unless the part says.
    spans = ledgersource.intervals(document, ledger)
    if spans is None:
        return _github("bad_sources")
    # Every line whole and once, before any is left out by its month: a line the readers would drop without a word
    # (no month, an id that is not a whole number, an empty text, the same id twice) is a file not to be read, never a
    # line that is not there (2026-12-22, the strict path's holes, control#4847).
    document = dict(document, lines=whole_seconds(document["lines"]))
    bad = _bad_line(document["lines"])
    if bad:
        return _github("bad_line", bad)
    months = ledgerstore.months_back(now, months)
    # A reader of fewer months than the copy holds takes those months of it (2026-12-14: a ghost's
    # start read the Unstick ledger's two months whole from GitHub beside the store's six, 11 calls).
    if not set(months) <= set(document.get("months") or []):
        return _github("other_months")
    # A part of the last days only (ledgerstore.DAYS_KEPT, WINDOWED): every reader of it reads that window, and is given none
    # of what the fetch asked for beyond it.
    if document.get("since") is not None:
        if not ledgersource._real(document["since"]):
            return _github("bad_file")
        since = max(since or markers.parse_time(document["since"]), markers.parse_time(document["since"]))
    complete = document.get("complete")
    if not isinstance(complete, dict):
        return _github("no_copy")
    watermark, at = complete.get("watermark"), complete.get("at")
    if not isinstance(watermark, int) or isinstance(watermark, bool) or watermark < 0 or not isinstance(at, str):
        return _github("bad_copy")
    try:
        copied = markers.parse_time(at)
    except ValueError:
        return _github("bad_copy")
    # A ledger a line of which can end (ledgerstore.EDIT_SENSITIVE), once it left GitHub: by a revocation in the store, those
    # for the comments a person had edited among them (scripts/session_tick.py `take_back_edited`).
    ends = ledger in ledgerstore.EDIT_SENSITIVE and spans != ledgersource.ALL_GITHUB
    revoked = _revoked(document) if ends else set()
    if revoked is None:
        return _github("no_revokes")
    done = settled(spans, copied, document["lines"])
    # (A month that began after a copy that holds every comment there will be has none.)
    commented = [month for month in _comment_months(spans, months) if not done or f"{month}-01T00:00:00Z" <= markers.iso(copied)]
    if ends and not set(commented) <= set(complete["edits"] if isinstance(complete.get("edits"), list) else ()):
        return _github("edits_unread")
    age = now - copied
    allowed = max(CURRENT_TICKS * max(1, int(tick_minutes)), COPY_MINUTES or 0)
    behind = age > timedelta(minutes=allowed) and not done
    if behind and not long_copy(ledger, spans):
        return _github("stale_copy", f"{int(age.total_seconds() // 60)} minutes old, more than {CURRENT_TICKS} ticks: "
                       "this ledger's readers decide on whether a line was edited, which only GitHub says")
    if age > timedelta(minutes=max(allowed, STALE_LIMIT_MINUTES)) and not done:
        return _github("stale_copy", f"{int(age.total_seconds() // 60)} minutes old, more than {STALE_LIMIT_MINUTES // 60} hours")
    lines = [line for line in document["lines"] if isinstance(line, dict) and line.get("month") in months]
    # The copies up to the watermark, and the direct lines (the store's own: no watermark), each taken only by the
    # interval it was written in; while the ledger is all GitHub's, no direct line (the tick's shadow lines among them).
    copies = [line for line in lines if not _is_direct(line) and isinstance(line.get("comment_id"), int) and line["comment_id"] <= watermark]
    # The window first (a windowed reader's `since`), then one line once: a line and its twin across the window's edge are
    # judged by the one the window holds, as GitHub's read of the window would.
    def window(found):
        return found if since is None else [line for line in found if str(line.get("at") or "") >= markers.iso(since)]
    held = (ledgersource.union(window(copies) + window([line for line in lines if _is_direct(line)]), spans)
            if spans != ledgersource.ALL_GITHUB else copies)
    direct_keys = {str(line.get("key")) for line in held if _is_direct(line)}
    # Each line the store refuses, of these months (and window), read from GitHub by `resolve_refused`, or none of the copy.
    if not isinstance(complete.get("refused", []), list):
        return _github("refused_unknown")
    # Which refused lines were read: among the copies, before `union` judged them (one bound to a direct line is read,
    # and is that line).
    have = {line["comment_id"] for line in copies}
    # Only the refused lines a reader takes: one of a stretch written to the store alone is no line (`union`).
    # One with no real time is needed all the same (it cannot be placed: never left out on a guess).
    refused = [entry for entry in _refused(complete, months, watermark, since)
               if ledgersource.source_at(spans, str(entry.get("at") or "")) in (ledgersource.GITHUB, ledgersource.DUAL, None)]
    unread = [entry["id"] for entry in refused if entry["id"] not in have and entry.get("read") != "absent"]
    if unread:
        return _github("refused_line", f"comment {', '.join(str(n) for n in unread[:5])}" + (f" and {len(unread) - 5} more" if len(unread) > 5 else ""))
    stored = ledgerstore.as_comments(held)
    mark = next((c for c in ledgerstore.as_comments(copies) if c["id"] == watermark), None)
    if mark is None:
        # The watermark may be a line the store refuses (its time is in the copy's list of them), not read because no
        # reader takes it (a stretch written to the store alone).
        noted = next((e for e in (complete.get("refused") or []) if isinstance(e, dict) and e.get("id") == watermark
                      and ledgersource._real(e.get("at"))), None)
        mark = {"id": watermark, "created_at": noted["at"]} if noted else None
    # (A ledger long in the store alone: its last comment is of a month nobody reads any more.)
    # (Nor of one whose newest comment is of a ticket left out: the tail is then read from the copy, as for a window.)
    if watermark and mark is None and since is None and not done and not document.get("left"):
        return _github("no_watermark")
    # A window's watermark line may be older than the window (no line since):
    # the tail is then read from the copy, which held every line up to it.
    after = markers.parse_time(mark["created_at"]) - TAIL_SKEW if mark else copied - TAIL_SKEW
    if since is not None:
        stored = [c for c in stored if c["created_at"] >= markers.iso(since)]
        after = max(after, since)
    tail_since = markers.iso(after)
    tail, calls, per_issue = [], 0, {}
    # Comments were last written up to the end of the last `github` or `dual` interval: when that is before the tail
    # would begin (the ledger is the store's alone since), GitHub has nothing newer for this ledger, and costs no call.
    # And a complete copy made TAIL_SKEW after that holds every comment there was (its watermark the newest).
    written = [span for span in spans if span["source"] != ledgersource.STORE]
    last_comment = None if not written else written[-1]["to"]
    for issue in issues if not done and (last_comment is None or last_comment > tail_since) else ():
        number = issue.get("number")
        if not isinstance(number, int):
            continue
        # An issue GitHub says nothing was written on since then (its list's `updated_at`) costs no call. With an old copy of a
        # ledger a person's edit ends lines of, it is asked all the same: nobody promises that an edit moves that time.
        if str(issue.get("updated_at") or "9999") < tail_since and not (ends and behind):
            continue
        found = read_tail(number, tail_since)
        calls += max(1, math.ceil(len(found) / PAGE))
        if ends:
            # Edited since the copy: ended, as the copy's next run will say in the store.
            revoked |= {f"gh-{c['id']}" for c in found if isinstance(c.get("id"), int) and ledgerstore.edited(c, ledger)}
        tail += [c for c in found if isinstance(c.get("id"), int) and c["id"] > watermark
                 and (since is None or str(c.get("created_at") or "") >= markers.iso(since))
                 and ledgersource.source_at(spans, str(c.get("created_at") or "")) in (ledgersource.GITHUB, ledgersource.DUAL)]
    # A comment of the tail and a `dual` direct line keyed from it (a dual writer's, or the tick's shadow) are one line:
    # the comment stands.
    twins = ledgersource.shadow_twins(c.get("id") for c in tail)
    gone = {str(line.get("key")) for line in held if _is_direct(line) and ledgersource.is_twin(line, spans, twins)}
    # And one GitHub made though its writer never heard so.
    gone |= set(ledgersource.unanswered([line for line in held if _is_direct(line) and str(line.get("key")) not in gone], tail, spans,
                                         {str(line.get("key")) for line in lines if _is_direct(line)}))
    if gone:
        held = [line for line in held if not (_is_direct(line) and str(line.get("key")) in gone)]
        direct_keys -= gone
        stored = ledgerstore.as_comments(held)
        if since is not None:
            stored = [c for c in stored if c["created_at"] >= markers.iso(since)]
    for comment in ledgerstore.as_comments([line for line in held if not _is_direct(line)]):
        number = ledgerstore.issue_number(comment)
        per_issue[number] = per_issue.get(number, 0) + 1
    for issue in issues:
        per_issue.setdefault(issue.get("number"), 0)
    merged = {c["id"]: c for c in stored}
    merged.update({c["id"]: c for c in tail})
    if ends:
        # A line the store refused, read alone from GitHub (`resolve_refused`), ended there if a person edited it.
        revoked |= {str(line.get("key")) for line in document["lines"] if line.get("edited")}
        merged = _standing(merged, held, _ended(document["lines"], tail, spans, revoked))
    out = sorted(merged.values(), key=lambda c: (str(c.get("created_at") or ""), c["id"]))
    return out, {"source": "store", "lines": len(stored), **({"direct": len(direct_keys)} if direct_keys else {}), "tail": len([c for c in tail]), "tail_calls": calls,
                 "saved": max(0, full_calls({k: v for k, v in per_issue.items() if k is not None}) - calls), "copied_at": at, "watermark": watermark,
                 **({"refused": len(refused)} if refused else {}),
                 # Older than CURRENT_TICKS: read all the same, the tail longer (said, for the warning and the cost line).
                 **({"behind_minutes": int(age.total_seconds() // 60)} if behind else {})}


def _revoked(document: dict) -> set | None:
    """The keys of the lines taken back (`revokes`, the store's answer); None when they are not all there to read."""
    found = document.get("revokes")
    if not isinstance(found, list) or not all(isinstance(r, dict) and isinstance(r.get("key"), str) and _LINE_KEY.fullmatch(r["key"]) for r in found):
        return None
    return {r["key"] for r in found}


def _comment_months(spans, months: list) -> list:
    """Those of these months in which a line of the ledger may be a comment: an edit of it on GitHub ended it."""
    out = []
    for month in months:
        year, number = int(month[:4]), int(month[5:])
        first, after = f"{month}-01T00:00:00Z", f"{year + number // 12:04d}-{number % 12 + 1:02d}-01T00:00:00Z"
        if any(span["source"] != ledgersource.STORE and (span["from"] is None or span["from"] < after) and (span["to"] is None or span["to"] > first) for span in spans):
            out.append(month)
    return out


def _ended(lines: list, tail: list, spans, revoked: set) -> set:
    """The keys of every line that has ended: those taken back, and the other half of one that is in both places (its comment
    and the direct line keyed from it, or, where the writer never heard of its comment, the pair `unanswered` finds)."""
    direct, copies = [line for line in lines if _is_direct(line)], [line for line in lines if not _is_direct(line)]
    # Each comment once, copied and in the tail or not: twice, it would be the other half of two lines.
    ids = {line.get("comment_id") for line in copies}
    comments = copies + [c for c in tail if c.get("id") not in ids]
    ids |= {c.get("id") for c in tail}
    # One keyed from a comment that is there is that comment's, and never another's of the same words. (Only in `dual`: a line
    # of the store alone is a record of its own, whatever its key.)
    twin_of = {ledgerdirect.direct_key(cid): f"gh-{cid}" for cid in ids if isinstance(cid, int) and 0 < cid < ledgerstore.DIRECT_ID_BASE}
    pairs = {str(line["key"]): twin_of[str(line["key"])] for line in direct if ledgersource.is_twin(line, spans, twin_of)}
    # (One taken back that is not among these lines: its comment's twin all the same.)
    given = {str(line.get("key")) for line in direct}
    pairs.update({key: theirs for key, theirs in twin_of.items() if key in revoked and key not in given})
    free = [line for line in direct if str(line.get("key")) not in twin_of]
    pairs.update({key: f"gh-{cid}" for key, cid in ledgersource.unanswered(free, comments, spans, given).items()})
    # A comment taken back whose writer never heard of it, its words changed since: which line was its own can't be said by the
    # words any more. Every line it may have been ends: one no comment is of, written about when it was, for the run it names.
    lost = {key for comment in comments if f"gh-{comment.get('comment_id', comment.get('id'))}" in revoked - set(pairs.values()) for key in _may_be(comment, free, pairs, spans)}
    return set(revoked) | lost | {theirs for mine, theirs in pairs.items() if mine in revoked} | {mine for mine, theirs in pairs.items() if theirs in revoked}


def _may_be(comment: dict, free: list, pairs: dict, spans) -> list:
    """The keys of the lines of `free` that may be this comment's (`_ended`). None of a run on the lab's forge: it makes no comment."""
    def runs(entry) -> set:
        return set(re.findall(r"\brun=([0-9]{1,18})\b", str(entry.get("body") or "").split("\n", 1)[0]))
    at, named = ledgersource.seconds(str(comment.get("at") or comment.get("created_at"))), runs(comment)
    return [str(line["key"]) for line in free if str(line["key"]) not in pairs and (line.get("writer") or {}).get("place", "github") == "github"
            and ledgersource.source_at(spans, line["at"]) != ledgersource.GITHUB and abs(ledgersource.seconds(line["at"]) - at) <= ledgersource.UNANSWERED_SECONDS
            and (not named or named & runs(line))]


def _standing(merged: dict, held: list, ended: set) -> dict:
    """The lines nobody took back. One that stands was never edited: its `updated_at` is its own time, which is what this
    ledger's readers ask for."""
    key_of = {line["comment_id"]: str(line.get("key")) for line in held}
    return {cid: {**comment, "updated_at": comment.get("updated_at") or comment["created_at"]} for cid, comment in merged.items()
            if key_of.get(cid, f"gh-{cid}") not in ended}


_LINE_KEY = re.compile(r"gh-[1-9][0-9]{0,18}|st-[0-9a-f]{32}")
_MONTH = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])")
_FRACTION = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})\.[0-9]{1,6}Z")


def whole_seconds(lines: list) -> list:
    """The lines, each time to its whole second (the store gives a time it was sent with a fraction as it was, a tick's
    shadow line among them): the precision the store keeps every interval's boundary at, so a line keeps its place
    against each, and every reader compares times as GitHub's own stamps."""
    out = []
    for line in lines:
        found = _FRACTION.fullmatch(line.get("at")) if isinstance(line, dict) and isinstance(line.get("at"), str) else None
        out.append(dict(line, at=found.group(1) + "Z") if found else line)
    return out


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _bad_line(lines: list) -> str:
    """Why a part's lines are not to be read ('' when they are): each line an
    object with its key, a whole positive id (a copy's the id its key names,
    a direct line's above every comment's), a month, a stamp, a text that is
    not empty and an issue that is none or a whole number; no key or id
    twice."""
    keys, ids = set(), set()
    for n, line in enumerate(lines):
        if not isinstance(line, dict):
            return f"line {n} is not an object"
        key, cid = line.get("key"), line.get("comment_id")
        if not isinstance(key, str) or not _whole(cid) or cid <= 0:
            return f"line {n} has no key or id"
        if (_is_direct(line) and (not key.startswith("st-") or cid < DIRECT_ID_BASE)) or (not _is_direct(line) and key != f"gh-{cid}"):
            return f"line {n}'s key and id differ"
        if not (isinstance(line.get("month"), str) and _MONTH.fullmatch(line["month"])):
            return f"line {n} ({key}) has no month"
        if not ledgersource._real(line.get("at")):
            return f"line {n} ({key}) has no time"
        if not isinstance(line.get("body"), str) or not line["body"].strip():
            return f"line {n} ({key}) has no text"
        issue = line.get("mirror_issue")
        if issue is not None and (not _whole(issue) or issue <= 0):
            return f"line {n} ({key}) names no issue"
        if key in keys or cid in ids:
            return f"{key} is given twice"
        keys.add(key)
        ids.add(cid)
    return ""


def _is_direct(line: dict) -> bool:
    """A line the engine wrote to the store itself (`st-`), not a copy of a comment."""
    return line.get("direct") is True or str(line.get("key") or "").startswith("st-")


def _refused(complete: dict, months: list, watermark: int, since: datetime | None) -> list:
    """The last complete copy's refused lines a read of these months (and
    window) needs: each an entry of `complete.refused`, its id at most the
    watermark (a newer line is in the tail anyway)."""
    out = []
    for entry in complete.get("refused") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), int) or isinstance(entry.get("id"), bool) or not 0 < entry["id"] <= watermark:
            continue
        # Left out by the window only when its time says so: one with no real time cannot be placed, and is needed.
        if entry.get("month") not in months or (since is not None and ledgersource._real(entry.get("at")) and entry["at"] < markers.iso(since)):
            continue
        out.append(entry)
    return out


def resolve_refused(part, read_one) -> int:
    """Read each line the store refuses (the part's `complete.refused`)
    alone from GitHub, by its comment id (`read_one(id)`: the comment, or
    None when there is none), into the part's lines, as the mirror has it:
    its text, author and time are GitHub's, its month the list's, and every
    reader holds it to the same checks as any line. Each entry is read once
    a process (it is marked `read`: `github`; `absent` for a comment deleted
    since; `failed` for GitHub's error or an answer not that comment's); one
    not read so (failed, or past MAX_REFUSED_READS) is not among the lines,
    and `read` then reads that ledger whole from GitHub. The calls made."""
    complete = part.get("complete") if isinstance(part, dict) else None
    if not isinstance(complete, dict) or not isinstance(complete.get("refused"), list) or not isinstance(part.get("lines"), list):
        return 0
    calls, watermark = 0, complete.get("watermark")
    # A line of a stretch written to the store alone is no line a reader takes: never one of the reads by id.
    spans = ledgersource.intervals(part)
    for entry in complete["refused"]:
        if not isinstance(entry, dict) or entry.get("read") or not isinstance(entry.get("id"), int) or isinstance(entry.get("id"), bool) or entry["id"] <= 0:
            continue
        if spans is not None and ledgersource.source_at(spans, str(entry.get("at") or "")) == ledgersource.STORE:
            continue
        # Not of the part's months, or newer than its copy (the mirror's tail has it): no reader needs it from here.
        if entry.get("month") not in (part.get("months") or []) or (isinstance(watermark, int) and entry["id"] > watermark):
            continue
        if brokerclient.on_forge() and isinstance(entry.get("cut"), dict):
            # No GitHub to read it from: what the last run there left for it (ledgerstore.cut_line).
            entry["read"] = "cut" if entry["cut"] else "absent"
            if entry["cut"]:
                part["lines"].append({"key": f"gh-{entry['id']}", "comment_id": entry["id"], "body": entry["cut"]["body"], "author": entry["cut"]["author"],
                                      "at": entry["at"], "mirror_issue": entry.get("issue"), "month": entry["month"], "from": "github"})
            continue
        if calls >= MAX_REFUSED_READS:
            break
        calls += 1
        try:
            comment = read_one(entry["id"])
        except Exception:  # noqa: BLE001 - GitHub's error: the line stays unread, and the reader reads the ledger whole
            entry["read"] = "failed"
            continue
        if comment is None:
            entry["read"] = "absent"
            continue
        at = str(comment.get("created_at") or "") if isinstance(comment, dict) else ""
        issue = ledgerstore.issue_number(comment) if isinstance(comment, dict) else None
        if (not isinstance(comment, dict) or comment.get("id") != entry["id"] or not isinstance(comment.get("body"), str)
                or (entry.get("issue") is not None and issue != entry.get("issue")) or not ledgerstore.is_stamp(at)):
            entry["read"] = "failed"
            continue
        part["lines"].append({"key": f"gh-{entry['id']}", "comment_id": entry["id"], "body": comment["body"],
                              "author": str((comment.get("user") or {}).get("login") or ""), "at": at, "mirror_issue": issue, "month": entry["month"],
                              "from": "github", **({"edited": True} if ledgerstore.edited(comment, str(part.get("ledger") or "")) else {})})
        entry["read"] = "github"
    return calls


def one_comment(gh, cfg, comment_id: int) -> dict | None:
    """One comment of the control repository's issues by its id, or None
    when there is none (deleted since): one call."""
    from .github import GitHubError

    try:
        return gh.get(f"repos/{cfg.org}/{cfg.control_repo}/issues/comments/{int(comment_id)}")
    except GitHubError as error:
        if error.status == 404:
            return None
        raise


# The ticket a strict reader asks about, in the words it looks for.
_TICKET_ASKED = re.compile(r"\b(?:repo=|card=)([A-Za-z0-9._-]{1,100})(?: issue=|#)([1-9][0-9]{0,8}) ")


# The ledgers that say what a ticket is, where it came from and what it is held to (docs/how-it-works.md, "When a repository moves").
# A ticket that moved to the lab forge has another number there, and its lines keep GitHub's. They are read with the number it has
# now, in the planner and in a run alike, and never written again. The others start over with the new number, on purpose: what was
# tried (Runs, Accounts, Stalls), a review's yes (Reviews) and a file opened for one attempt (Grants) don't come along. A tracker
# item's key stays as the tracker has it (Tracker): who reads a ticket out of one asks for its number now.
NUMBERED = ("Plane", "Linear", "Lead", "Ghost tickets", "Choices", "Split", "Keeper", "Unstick")
_MARKER = re.compile(r"\A<!-- agent-[^\n]*-->")
_TICKET_IN = re.compile(r"(?P<repo>(?<= repo=)[A-Za-z0-9._-]{1,100}(?= issue=))(?P<gap> issue=)(?P<n>[1-9][0-9]{0,8})(?=[ ])"
                        r"|(?P<repo2>(?:(?<= card=)|(?<= origin=))[A-Za-z0-9._-]{1,100})(?P<gap2>#)(?P<n2>[1-9][0-9]{0,8})(?=[ ])"
                        r"|(?P<repo3>(?<= key=)[a-z]{1,20}/[A-Za-z0-9._-]{1,100})(?P<gap3>/)(?P<n3>[1-9][0-9]{0,8})(?=/)")
_FOLLOWS = re.compile(r"^(<!-- agent-[a-z]+-follows )([A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,8})(?= -->$)", re.M)
_CARD_OF = re.compile(r'(?<=[{,] )("task_card": ")([A-Za-z0-9._-]{1,100})#([1-9][0-9]{0,8})(?="[,}])')       # what a narrowing was decided on
_TWIN_OF = re.compile(r'(?<=[{,])("of": ?)([1-9][0-9]{0,8})(?=[,}])')


def renumbered(title: str, comments: list, moved: dict) -> list:
    """A ledger's comments with the numbers its tickets have now. `moved`: {repository: {GitHub's number: the one it has now}}
    (homes.py `moved_tickets`). Only the engine's own fields change, never a word of a text; a comment without such a number is
    given as it is, and one with it as a copy, with its author, id and times. Pure."""
    if not moved or title not in NUMBERED:
        return comments

    def now(repo: str, number: str) -> str:
        return str((moved.get(repo) or {}).get(int(number), number))

    def ticket(found) -> str:
        repo, gap, number = next(tuple(found[name + end] for name in ("repo", "gap", "n")) for end in ("", "2", "3") if found["repo" + end])
        return f"{repo}{gap}{now(repo.rpartition('/')[2], number)}"

    out = []
    for comment in comments:
        body = str(comment.get("body") or "")
        first = _MARKER.match(body)
        if first is None:
            out.append(comment)
            continue
        said, rest = _TICKET_IN.sub(ticket, first[0]), body[first.end():]
        if title in ("Plane", "Linear"):
            rest = _FOLLOWS.sub(lambda m: f"{m[1]}{m[2]}#{now(m[2], m[3])}", rest)
        elif title == "Unstick":
            rest = _CARD_OF.sub(lambda m: f"{m[1]}{m[2]}#{now(m[2], m[3])}", rest, count=1)
        elif title == "Split" and (key := re.search(r" key=[a-z]{1,20}/([A-Za-z0-9._-]{1,100})/", first[0])):
            rest = _TWIN_OF.sub(lambda m: m[1] + now(key[1], m[2]), rest, count=1)
        out.append(comment if said + rest == body else {**comment, "body": said + rest})
    return out


def of_repo(gh, cfg, title: str, repo: str, now: datetime | None = None, months: int = 2) -> list:
    """A ledger's comments for a run that looks for one of `repo`'s tickets, with the numbers that repository's tickets have now
    (`renumbered`). Raises GitHubError when those can't be known, as when the ledger can't be read."""
    from . import homes, runtime
    found = runtime.ledger_comments(gh, cfg, title, when=now, months=months)
    return renumbered(title, found, {repo: tickets} if (tickets := homes.moved_tickets(gh, cfg, repo)) else {})


def matching(gh, cfg, title: str, token: str, months: int = 2) -> list:
    """`_matching`, and for a ticket that moved to the lab forge its lines from before too, with the number it has now
    (`renumbered`), oldest first. Raises GitHubError when it can't be known whether it had another number."""
    from . import homes
    named = _TICKET_ASKED.search(token) if title in NUMBERED else None
    tickets = homes.moved_tickets(gh, cfg, named[1]) if named else {}
    old = next((old for old, new in tickets.items() if new == int(named[2])), 0) if tickets else 0
    if not old:
        return _matching(gh, cfg, title, token, months)
    before = token[:named.start(2)] + str(old) + token[named.end(2):]
    return sorted([*renumbered(title, _matching(gh, cfg, title, before, months), {named[1]: tickets}), *_matching(gh, cfg, title, token, months)],
                  key=lambda comment: str(comment.get("created_at") or ""))


def _matching(gh, cfg, title: str, token: str, months: int = 2) -> list:
    """A strict reader's comments of a ledger whose text holds `token` (a
    marker's own words, such as `card=app#12 ` or `repo=app issue=12 `), each
    exactly as GitHub has it now, oldest first: what the strict readers
    (agentlib/effectivescope.py) keep of `runtime.ledger_comments(...,
    direct=True, strict=True)` after their own filters, which all match the
    token first.

    With the store's current, complete copy of the ledger (`read`; strict
    discovery of the months' issues for its tail), the copy only says which
    comments to look at: each one there with the token is read again from
    GitHub by its id (its author, its text and its edit time are GitHub's,
    and one deleted since is gone), and the tail after the copy is GitHub's
    already. A comment edited after the copy into one with the token is not
    looked at, which every strict reader asks of its comments anyway
    (`unedited`). Without such a copy: GitHub's whole strict read, as
    before, or, in a process that `remember`s, the same lines without paging
    an issue twice (`_remembered_matching`). A ledger with no line on GitHub
    at all is read from the copy alone: nobody can edit a line there.
    (2026-12-14: a ghost's start read the Reviews and Unstick
    ledgers whole for two of these filters, about 60 of its 95 calls.)"""
    import copy

    from . import runtime

    # A client that keeps its reads for one Plan (agentlib/scopeplan.py `Reads`) keeps the ledger's whole strict
    # read here once for those months, and each ask takes its own copy of only the lines with its token: the scope
    # checks asked this for every ticket, and each ask copied the whole ledger (2026-12-20: two thirds of Plan's
    # own compute, `hot=`). The store-copy path above is not kept: its freshness is judged on every ask.
    memo = gh.__dict__.get("matching_memo") if hasattr(gh, "__dict__") else None
    held = (runtime.STORE_LEDGERS or {}).get(ledgerstore.name_of(title))
    if held is None and memo is not None:
        held = (gh.__dict__.get("store_parts") or {}).get(ledgerstore.name_of(title))
    named = _TICKET_ASKED.search(token)
    if named and ledgersource.left(held, named.group(1), named.group(2)):
        # The copy leaves this ticket's lines out, and nobody had them read (Plan has an open ticket's, a run its own): it says nothing of it.
        only_github(cfg, ledgerstore.name_of(title), held, runtime.now(), months, why="left_out")
        return _bots([c for c in runtime.ledger_comments(gh, cfg, title, months=months, direct=True, strict=True) if token in str(c.get("body") or "")])
    part = _resolved(gh, cfg, (runtime.STORE_LEDGERS or {}).get(ledgerstore.name_of(title)))
    if part is not None:
        # Not kept: the copy's own freshness (its age now) is judged on every ask.
        now = runtime.now()
        wanted = {runtime.ledger_title(title, month) for month in runtime.ledger_months(now, months)}
        # (None asked for when GitHub has nothing of this ledger any more: `settled`.)
        issues = ([] if _all_there(part, ledgerstore.name_of(title)) else
                  [i for i in runtime.state_issues(gh, cfg, titles=(runtime.ledger_title(title, now),), strict=True) if i.get("title") in wanted])
        found = _store_matching(gh, cfg, part, issues, token, now, title, months)
        if found is not None:
            return found
    elif memo is not None:
        part = (gh.__dict__.get("store_parts") or {}).get(ledgerstore.name_of(title))
        found = _plans_copy(gh, cfg, part, memo, title, months)
        if found is not None:
            return [copy.deepcopy(c) for c in found if token in str(c.get("body") or "")]
    only_github(cfg, ledgerstore.name_of(title), part, runtime.now(), months)
    if memo is None and _MEMO is not None:
        return _bots(_remembered_matching(gh, cfg, title, token, months))
    if memo is None:
        return _bots([c for c in runtime.ledger_comments(gh, cfg, title, months=months, direct=True, strict=True) if token in str(c.get("body") or "")])
    # By the months' own ledger titles: a Plan that runs past the first of a month reads the new month's.
    key = ("whole", title, tuple(sorted(runtime.ledger_title(title, month) for month in runtime.ledger_months(runtime.now(), months))))
    if key not in memo:
        memo[key] = runtime.ledger_comments(gh, cfg, title, months=months, direct=True, strict=True)
    return _bots([copy.deepcopy(c) for c in memo[key] if token in str(c.get("body") or "")])


def _plans_copy(gh, cfg, part, memo: dict, title: str, months: int) -> list | None:
    """Every line of a ledger that is no longer GitHub's alone, for a Plan's strict readers, from the store's copy Plan was
    given (agentlib/scopeplan.py `Reads.store_parts`), or None: GitHub's whole strict read, where `only_github` allows it.
    Made once a Plan, as that whole read is: each ticket asks. A line of such a ledger that stands was never edited
    (`_standing`), so none is read again by its id. (Until 2026-12-23 this reader never got Plan's copy: with the Unstick
    ledger `dual` every ticket's scope would have been held, for want of a copy that was there.)"""
    from . import runtime

    name = ledgerstore.name_of(title)
    if not isinstance(part, dict) or name not in ledgerstore.EDIT_SENSITIVE or ledgersource.intervals(part, name) == ledgersource.ALL_GITHUB:
        return None
    now = runtime.now()
    wanted = {runtime.ledger_title(title, month) for month in runtime.ledger_months(now, months)}
    key = ("copy", title, tuple(sorted(wanted)))
    if key not in memo:
        part = _resolved(gh, cfg, part)
        issues = ([] if _all_there(part, name) else
                  [i for i in runtime.state_issues(gh, cfg, titles=(runtime.ledger_title(title, now),), strict=True) if i.get("title") in wanted])
        memo[key] = _store_matching(gh, cfg, part, issues, "", now, title, months)
    return memo[key]


def _remembered_matching(gh, cfg, title: str, token: str, months: int) -> list:
    """`matching` with no usable store copy, in a process that `remember`s: what
    GitHub's whole strict read would give, without paging an issue a second
    time. The months' issues come from the same strict discovery. One this
    process has not read whole is read whole now, and remembered. One it has
    is only an index, as the store's copy is: GitHub is asked for what was
    written or edited since (`issue_comments`), and each comment with the
    token is read again by its id, so its author, text and edit time are
    GitHub's of now, and one deleted since, or without the token since, is
    gone. Where that would take more calls than the pages do, the issue is
    paged as before. (2026-12-22: a work run whose store copy came late
    read the Reviews ledger twice in one step, 126 calls each.)"""
    from . import runtime

    now = runtime.now()
    wanted = {runtime.ledger_title(title, month) for month in runtime.ledger_months(now, months)}
    out, said = [], False
    for issue in runtime.state_issues(gh, cfg, titles=(runtime.ledger_title(title, now),), strict=True):
        if issue.get("title") not in wanted:
            continue
        number = int(issue["number"])
        held = _MEMO.get((cfg.org, cfg.control_repo, number))
        known = held is not None and held["from"] is None
        if not known and not said:
            print(f"::notice::the {title} ledger is read whole from GitHub here (strict)")
            said = True
        found = issue_comments(gh, cfg, number)
        mine = [c for c in found if token in str(c.get("body") or "")]
        if known and len(mine) > len(found) // PAGE + 1:
            mine = [c for c in gh.comments(cfg.org, cfg.control_repo, number) if token in str(c.get("body") or "")]
        elif known:
            again = [one_comment(gh, cfg, c["id"]) for c in mine]
            mine = [c for c in again if isinstance(c, dict) and token in str(c.get("body") or "") and ledgerstore.issue_number(c) == number]
        out += mine
    return out


def _bots(comments: list) -> list:
    """Only the comments the engine's bot wrote: every strict reader takes only those (a person's comment on a ledger
    issue is never a line), and the store's copy holds only those, so the two paths give the same (control#4847, hole 1)."""
    return [c for c in comments if (c.get("user") or {}).get("login") == ACTIONS_BOT]


def _store_matching(gh, cfg, part: dict, issues: list, token: str, now, title: str, months: int) -> list | None:
    """`matching` from the store's copy as an index, or None to read GitHub whole and strict. The copy is taken only
    when it can be proved to say every line: each of its lines of the listed issues of the asked months is on the issue
    the strict listing names, of that issue's month (else None); a line on an issue the listing does not give is not one
    a whole strict read would give, and is left out; an issue of the listing the copy holds no line of (one renamed or
    relabelled into the ledger, whose older comments a windowed copy never read) is read whole from GitHub. Every line
    the copy names is GitHub's own, read by its id, on a listed issue."""
    lines = part.get("lines")
    if not isinstance(lines, list) or _bad_line(whole_seconds(lines)):
        return None                  # checked before any line is used: `read` says why
    wanted, opened = {}, {}
    for issue in issues:
        number, month = issue.get("number"), ledgerstore.month_of_title(str(issue.get("title") or ""))
        if not _whole(number) or month is None:
            return None
        wanted[number] = month
        if ledgersource._real(issue.get("created_at")):
            opened[number] = markers.parse_time(issue["created_at"])
    asked = set(ledgerstore.months_back(now, months))
    alone = _all_there(part, ledgerstore.name_of(title))      # every comment there will be is in the copy: no issue is listed
    for line in lines:
        if _is_direct(line) or alone:
            continue
        number = line.get("mirror_issue")
        if number is None:
            if line["month"] in asked:
                return None          # a line of these months the copy cannot place: GitHub's whole read
            continue
        if number in wanted and line["month"] != wanted[number]:
            return None              # a line on a listed issue, of another month than its title's
    # The copy holds an issue whole only if it was this ledger's from when it was opened (the bot opens each ledger
    # issue with its title and label): one renamed, or labelled, into the ledger later holds older comments a windowed
    # copy never read, so it is read whole. Its history says which (one call an issue, once a process).
    known = {number for number in wanted if number in opened and _born_in_ledger(gh, cfg, number, opened[number])}
    found, _info = read(part, issues, lambda number, after: issue_comments(gh, cfg, number, since=after), now,
                        max(cfg.limit("tick_minutes"), MATCHING_COPY_MINUTES // CURRENT_TICKS), ledger=ledgerstore.name_of(title), months=months)
    if found is None:
        return None
    out, seen = [], set()
    for comment in found:
        # (A direct line is on no issue; `read` took it by its month.)
        elsewhere = not alone and comment["id"] < ledgerstore.DIRECT_ID_BASE and ledgerstore.issue_number(comment) not in wanted
        if elsewhere or token not in str(comment.get("body") or ""):
            continue
        # Of a ledger that left GitHub too (`dual`, `_standing`): what is decided on it asks for the comment's own id and edit
        # time. Not for Plan's whole copy (no token), and not where there is no comment to ask for.
        copied = "node_id" not in comment and comment["id"] < ledgerstore.DIRECT_ID_BASE
        if "updated_at" not in comment or (copied and token and not alone and not brokerclient.on_forge()):
            # The store's copy of it: GitHub's own comment instead, still on a listed issue.
            comment = one_comment(gh, cfg, comment["id"])
            if not isinstance(comment, dict) or token not in str(comment.get("body") or "") or ledgerstore.issue_number(comment) not in wanted:
                continue
        out.append(comment)
        seen.add(comment.get("id"))
    whole = [comment for number in sorted(set(wanted) - known) for comment in gh.comments(cfg.org, cfg.control_repo, number)]
    # What was taken back stays so in an issue read whole, its comments the copy never had among them.
    spans, mine = ledgersource.intervals(part, ledgerstore.name_of(title)), {line.get("comment_id") for line in lines}
    ended = set()
    if whole and spans != ledgersource.ALL_GITHUB:
        held, newer = whole_seconds(lines), [c for c in whole if isinstance(c.get("id"), int) and c["id"] not in mine]
        # (One edited since has ended too, as in `read`.)
        named = ledgerstore.name_of(title)
        since = {f"gh-{c['id']}" for c in whole if isinstance(c.get("id"), int) and ledgerstore.edited(c, named)} if named in ledgerstore.EDIT_SENSITIVE else set()
        ended = _ended(held, newer, spans, (_revoked(part) or set()) | since)
        # And one of those the store has a direct line of is one record, the comment, as in `read`.
        twins, keys = ledgersource.shadow_twins(c["id"] for c in newer), {str(line.get("key")): line["comment_id"] for line in held if _is_direct(line)}
        by_id = {cid: key for key, cid in keys.items()}
        gone = {str(line.get("key")) for line in held if _is_direct(line) and ledgersource.is_twin(line, spans, twins)}
        gone |= set(ledgersource.unanswered([line for line in held if _is_direct(line) and str(line.get("key")) not in gone], newer, spans, set(keys)))
        out = [c for c in out if c["id"] not in {keys[key] for key in gone} and by_id.get(c["id"], f"gh-{c['id']}") not in ended]
    for comment in whole:
        if comment.get("id") not in seen and f"gh-{comment.get('id')}" not in ended and token in str(comment.get("body") or ""):
            out.append(comment)
            seen.add(comment.get("id"))
    return sorted(_bots(out), key=lambda c: (str(c.get("created_at") or ""), c.get("id") or 0))


def _born_in_ledger(gh, cfg, number: int, opened) -> bool:
    """Whether a ledger issue was never renamed, and given or taken the state
    label by none but the engine's bots (which open each ledger issue with it
    and never change it after): GitHub's history of the issue, read once a
    process. False when the history cannot be read. A stopgap for the strict
    path: a renamed or relabelled issue is read whole, and slice
    (e) replaces this with the copy's own record of each issue it read whole."""
    from .github import GitHubError

    memo = gh.__dict__.setdefault("ledger_born", {}) if hasattr(gh, "__dict__") else {}
    if number not in memo:
        try:
            events = gh.issue_history(cfg.org, cfg.control_repo, number)
        except (GitHubError, OSError):
            # Kept too: the issue is read whole for the rest of the process, never its history asked again each read.
            memo[number] = False
            return False
        born = True
        for event in events if isinstance(events, list) else [None]:
            if not isinstance(event, dict):
                born = False
                break
            kind = event.get("event")
            if kind == "renamed":
                born = False
                break
            if (kind in ("labeled", "unlabeled") and (event.get("label") or {}).get("name") == cfg.label("state")
                    and (event.get("actor") or {}).get("login") not in (ACTIONS_BOT, cfg.bot_login)):
                born = False
                break
        memo[number] = born
    return memo[number]


def _resolved(gh, cfg, part):
    """The part, its refused lines read from GitHub by id (`resolve_refused`; once a process: the part keeps them)."""
    if isinstance(part, dict):
        resolve_refused(part, lambda comment_id: one_comment(gh, cfg, comment_id))
    return part


# Beside a second fetch's file, the first one's, which it goes on from (work.yml `finish` takes both).
FIRST_FILE = os.path.join("first", "ledgers.json")


def _first(path: str, data: dict) -> dict | None:
    """The file of the run's first fetch, which this one goes on from (scripts/ledgers_fetch.py `_since_told`): taken only with the
    hash this file names (it came with this one's own hash, from the job that wrote it), which has to be the one that fetch's own job
    announced where the step names it (LEDGERS_FIRST_SHA256), and only when it is the same run's, by the job named. None without one that fits."""
    from . import runtime  # here: runtime imports this module lazily

    named, announced = data.get("first"), runtime.env("LEDGERS_FIRST_SHA256").strip().lower()
    if not isinstance(named, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(named.get("sha256"))) or announced not in ("", named["sha256"]):
        return None
    try:
        with open(os.path.join(os.path.dirname(path), FIRST_FILE), "rb") as handle:
            raw = handle.read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES or not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), named["sha256"]):
            return None
        first = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    fits = (isinstance(first, dict) and first.get("schema") == 2 and first.get("run") == data.get("run") and first.get("job") == named.get("job") == "ledgers"
            and isinstance(first.get("ledgers"), dict) and "first" not in first)
    return first if fits else None


def _put_together(path: str, data: dict, parts: dict) -> dict:
    """The parts with every line: one that has only the lines since the run's first fetch (`goes_on`) put together with that fetch's.
    One that can't be is left out, as one that was not fetched: part of a ledger is never taken for all of it."""
    short = {name: part for name, part in parts.items() if "goes_on" in part}
    if not short:
        return parts
    first = (_first(path, data) or {}).get("ledgers") or {}
    whole = {}
    for name, part in parts.items():
        if name not in short:
            whole[name] = part
            continue
        after = part.pop("goes_on")
        base = ledgersource.unfold(first[name]) if isinstance(first.get(name), dict) else None
        found = ledgersource.joined(base, part, after) if type(after) is int and after >= 0 else None
        if found is not None:
            whole[name] = found
    if lost := sorted(set(parts) - set(whole)):
        print(f"::warning::{', '.join(ledgerstore.LEDGERS.get(name, name) for name in lost)}: only the lines since this run's first fetch are here, and that fetch's file "
              "is not, or does not fit: not taken")
    return whole


def load_file(path: str, most: int = MAX_FILE_BYTES, run: int = 0, job: str = "") -> dict | None:
    """The ledgers file (scripts/ledgers_fetch.py): {ledger: its part}, or
    None (no file, or not its shape: the readers read GitHub). With `run`
    and `job`, only a file that names that run and that job (the reading
    job's own run's `ledgers` job): another's is None. The forge's runs its
    lines were written by are known to this process from then on (`learn_forge_runs`)."""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read(most + 1)
        if len(text) > most:
            return None
        data = json.loads(text)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("schema") != 2 or not isinstance(data.get("ledgers"), dict):
        return None
    if (run and data.get("run") != run) or (job and data.get("job") != job):
        return None
    parts = {name: ledgersource.unfold(part) for name, part in data["ledgers"].items() if isinstance(name, str) and isinstance(part, dict)}
    parts = _put_together(path, data, parts)
    ledgersource.with_more(parts, (data.get("more") or {}).get("ledgers"))
    from . import runtime

    # Only from this run's own file, whatever its reader asked of it: here the file is the proof, not only the lines.
    if isinstance(data.get("control"), str) and data["control"] and 0 < runtime.run_id() == data.get("run"):
        learn_forge_runs(data["control"], parts)
        ownrepo.learn(data)
    return parts


def add_more(path: str, ledgers: dict, runs: list) -> None:
    """Into a tick's ledgers file, what Plan had to read besides (scripts/ledgers_fetch.py `bring`, and the runs those lines name), for the
    steps after it: written into the object's end, so the rest of a file of some 100 MB is not written again."""
    with open(path, "rb+") as handle:
        handle.seek(-1, 2)
        if handle.read(1) != b"}":
            raise ValueError("not a ledgers file")
        handle.seek(-1, 2)
        handle.write(b',"more":' + json.dumps({"ledgers": ledgers, "runs": runs}, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"}")


def stored(part, cfg, ledger: str, now: datetime) -> list:
    """The lines of one ledger the store gave this run's `ledgers` job, as
    comments, and nothing asked of GitHub: for a reader that only prefers
    something by them and does without when they are not there. [] when the
    part is missing or not to be read (`read`)."""
    found, _info = read(part, [], lambda number, after: [], now, cfg.limit("tick_minutes"), ledger=ledger)
    return found or []


def plane_item(path: str, run: int, job: str = "ledgers") -> dict | None:
    """The Plane item a work run's `ledgers` job fetched for its issue
    (scripts/ledgers_fetch.py `fetch_plane_item`: {item, ref, document}), from
    the file that names this run and that job, or None. For the prepare
    job's shadow comparison only (docs/plane.md, "Starting from the item")."""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.loads(handle.read(MAX_FILE_BYTES + 1))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("schema") != 2 or (run and data.get("run") != run) or (job and data.get("job") != job):
        return None
    found = data.get("plane_item")
    if not (isinstance(found, dict) and isinstance(found.get("item"), str) and isinstance(found.get("ref"), str)
            and isinstance(found.get("document"), dict)):
        return None
    return found


def improving(path: str, run: int, job: str = "ledgers") -> dict | None:
    """How we're improving (the store's `/v1/improving` for this business), as
    this run's `ledgers` job fetched it when the run asked (`IMPROVING_READ`),
    from the file that names this run and that job; None otherwise. For the
    shift doctor's weekly improvement check (agentlib/improvecheck.py)."""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.loads(handle.read(MAX_FILE_BYTES + 1))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("schema") != 2 or (run and data.get("run") != run) or (job and data.get("job") != job):
        return None
    found = data.get("improving")
    return found if isinstance(found, dict) and found.get("schema") == 1 and isinstance(found.get("metrics"), dict) else None


def comments(gh, cfg, title: str, now: datetime, ledgers: dict | None, months: int = 2, since: datetime | None = None, warn=print) -> tuple:
    """A ledger's comments for a reader outside the planner (the pace, the
    status feed): store-first by `read`, the mirror's tail from GitHub, and
    GitHub's whole read (runtime.ledger_comments) as the fallback, with a
    warning naming the reason when the store's part was there but not
    usable. (comments, what happened)."""
    from . import runtime  # here: runtime imports nothing of this module, and this module stays light

    name = ledgerstore.name_of(title)
    part = _resolved(gh, cfg, (ledgers or {}).get(name))
    found, info = None, {"source": "github", "why_code": "not_fetched", "why": FALLBACKS["not_fetched"], "warn": False}
    if part is not None:
        wanted = {runtime.ledger_title(title, month) for month in runtime.ledger_months(now, months)}
        # GitHub's list of the ledger's issues, unless every line is in the store: then it is not asked at all.
        issues = [] if _all_there(part, name) else [i for i in state_issues(gh, cfg, runtime.ledger_title(title, now)) if i.get("title") in wanted]
        found, info = read(part, issues, lambda number, after: issue_comments(gh, cfg, number, since=after), now, cfg.limit("tick_minutes"),
                           ledger=name, since=since, months=months)
    if found is None:
        only_github(cfg, name, part, now, months, since, info["why_code"])
        kept = (getattr(cfg, "ledger_sources", None) or {}).get(name, ledgersource.GITHUB)
        if kept != ledgersource.GITHUB:
            warn(f"::warning::the {title} ledger is written to the session store ({kept}), and this job has no copy of it to read "
                 f"({info['why_code']}): what GitHub has not is missing here")
        if info.get("warn"):
            warn(f"::warning::the {title} ledger was read from GitHub ({info['why_code']}): {info['why']}")
        elif runtime.STORE_LEDGERS is not None and since is None and _MEMO is not None:
            # (Without _MEMO the read below is runtime.ledger_comments', which says so itself.)
            # Quietly by design (not_fetched: this step's file has no part for it), but still a whole read: named.
            warn(f"::notice::the {title} ledger is read whole from GitHub here ({info['why_code']})")
        if _MEMO is None and _WHOLE is not None and name not in READ_EACH_TIME:
            found = _once(gh, cfg, title, now, months, since, info["why_code"], warn)
        elif _MEMO is None:
            found = runtime.ledger_comments(gh, cfg, title, now, months=months, direct=True, **({"since": since} if since is not None else {}))
        else:
            found = _direct(gh, cfg, title, now, months, since)
        info = {**info, "lines": len(found)}
    return found, info


def _all_there(part, name: str) -> bool:
    """Whether a part needs nothing of GitHub's (`settled`)."""
    complete = part.get("complete") if isinstance(part, dict) else None
    at = complete.get("at") if isinstance(complete, dict) else None
    try:
        return isinstance(at, str) and settled(ledgersource.intervals(part, name), markers.parse_time(at), part.get("lines"))
    except ValueError:
        return False


def _direct(gh, cfg, title: str, now: datetime, months: int, since: datetime | None) -> list:
    """runtime.ledger_comments' GitHub read (`direct`), each issue through
    `issue_comments`: the same issues, in the same order, the same comments."""
    from . import runtime

    titles = {runtime.ledger_title(title, month) for month in runtime.ledger_months(now, months)}
    out: list = []
    for issue in state_issues(gh, cfg, runtime.ledger_title(title, now)):
        if issue.get("title") in titles:
            out += issue_comments(gh, cfg, issue["number"], since=markers.iso(since) if since is not None else None, updated_at=issue.get("updated_at"))
    return out


def _once(gh, cfg, title: str, now: datetime, months: int, since: datetime | None, why: str, warn=print) -> list:
    """The same GitHub read in a process that took its ledgers from a file
    (`use_file`): each issue whole once, then only what was written or edited
    since the last read, this job's own new lines among it. Always asked,
    whatever the issue list says: the list may not show yet what this job
    has just written."""
    from . import runtime

    titles = {runtime.ledger_title(title, month) for month in runtime.ledger_months(now, months)}
    window, out = markers.iso(since) if since is not None else None, []
    issues = [i for i in state_issues(gh, cfg, runtime.ledger_title(title, now)) if i.get("title") in titles]
    if since is None and any((_WHOLE.get((cfg.org, cfg.control_repo, int(i["number"]))) or {"from": ""})["from"] is not None for i in issues):
        warn(f"::notice::the {title} ledger is read whole from GitHub here, once for this job ({why})")
    for issue in issues:
        out += issue_comments(gh, cfg, issue["number"], since=window, memo=_WHOLE)
    return out


def state_issues(gh, cfg, title: str) -> list:
    """The control repository's state issues (runtime.state_issues, asked for
    `title`). In a step that lists them once (`remember(list_once=True)`):
    listed again only for a title not asked for before and not in the list;
    and again once the list is LIST_FRESH old; otherwise the list from
    before."""
    from . import runtime

    if _LISTED is None:
        return runtime.state_issues(gh, cfg, titles=(title,))
    known = {i.get("title") for i in _LISTED["issues"]}
    started = datetime.now(timezone.utc)
    if (_LISTED["at"] is None or started - _LISTED["at"] >= LIST_FRESH
            or (title not in known and title not in _LISTED["titles"])):
        _LISTED["issues"] = [dict(i) for i in runtime.state_issues(gh, cfg, titles=(title,))]
        _LISTED["at"] = started
    _LISTED["titles"].add(title)
    return [dict(i) for i in _LISTED["issues"]]


def _fetch(gh, cfg, number: int, since: str | None) -> list:
    if since is None:
        return gh.comments(cfg.org, cfg.control_repo, number)
    return gh.comments(cfg.org, cfg.control_repo, number, since=since)


def _keyed(found) -> dict | None:
    """{id: comment}, or None when a comment has no id to key it by (then nothing is remembered)."""
    if not isinstance(found, list) or not all(isinstance(c, dict) and isinstance(c.get("id"), int) and not isinstance(c.get("id"), bool) for c in found):
        return None
    return {c["id"]: c for c in found}


def issue_comments(gh, cfg, number: int, since: str | None = None, updated_at: str | None = None, memo: dict | None = None) -> list:
    """One ledger issue's comments in the control repository (with `since`,
    only those written or edited since then, as GitHub's `since`).

    In a process that `remember`s, the issue is read whole once
    (or from its first `since`), and every later read asks GitHub only for
    the comments written or edited since the last read (REREAD_SKEW before
    it), merged by id: one call where the whole ledger cost a page per
    hundred lines, and none when the issue list says nothing was written on
    the issue since (`updated_at`, from the list this read was found in).
    The comments are GitHub's own, held as it gave them: a line edited since
    is taken in its new text, and every reader still holds each line to its
    author and its run check. What it cannot see is a comment deleted within
    the step (minutes; the store's copy, two ticks). Outside such a process,
    GitHub's read, as before. `memo`: held there instead (`_once`)."""
    number, memo = int(number), _MEMO if memo is None else memo
    if memo is None:
        return _fetch(gh, cfg, number, since)
    key = (cfg.org, cfg.control_repo, number)
    held = memo.get(key)
    if held is None or (held["from"] is not None and (since is None or since < held["from"])):
        started = datetime.now(timezone.utc)
        found = _fetch(gh, cfg, number, since)
        keyed = _keyed(found)
        if keyed is None:
            memo.pop(key, None)
        else:
            memo[key] = {"from": since, "at": started, "comments": keyed}
        return found
    mark = markers.iso(held["at"] - REREAD_SKEW)
    if updated_at is None or str(updated_at) >= mark:
        started = datetime.now(timezone.utc)
        keyed = _keyed(_fetch(gh, cfg, number, mark))
        if keyed is None:
            memo.pop(key, None)
            return issue_comments(gh, cfg, number, since, memo=memo)
        held["comments"].update(keyed)
        held["at"] = started
    out = [held["comments"][n] for n in sorted(held["comments"])]
    if since is not None:
        out = [c for c in out if str(c.get("updated_at") or c.get("created_at") or "") >= since]
    return [dict(c) for c in out]


def remember(path: str, run: int, job: str = "ledgers", say=print, list_once: bool = False, sha256: str | None = None,
             copy_minutes: int | None = None) -> str:
    """For a script that reads the same ledgers many times in one process
    (work.py's steps; ticket 1276: work runs read the whole Reviews and Runs
    ledgers again for each question, about 1,230 calls an hour on the
    workflow's own token): the ledgers store-first from its
    run's own `ledgers` job's file, as `use_file` (its code is returned),
    and every ledger issue read from GitHub read whole once in the process,
    then only what changed (`issue_comments`). `forget` ends it.

    `list_once`: a step that writes nothing to this repository (work.py
    prepare, whose job may only read issues) lists the ledger issues once
    for all its ledgers, not once a ledger (`state_issues`): about ten
    calls a run on 3 Dec 2026, against one. Never in a step that writes:
    a line it wrote would not be read back while the list says nothing was
    written on its issue."""
    from . import runtime

    global _MEMO, _LISTED, _WHOLE, COPY_MINUTES
    COPY_MINUTES = copy_minutes
    code = use_file(path, run, job, say, sha256=sha256) if path else "not_fetched"
    _MEMO, _WHOLE = {}, None
    _LISTED = {"issues": [], "at": None, "titles": set()} if list_once else None
    if runtime.STORE_LEDGERS is None:
        # Every runtime.ledger_comments of this process through `comments`:
        # with no part of the store's for a ledger, GitHub's read, remembered.
        runtime.STORE_LEDGERS = {}
    return code


def forget() -> None:
    """The end of `remember`: every read is GitHub's whole read again."""
    from . import runtime

    global COPY_MINUTES
    COPY_MINUTES = None

    global _MEMO, _LISTED, _WHOLE
    _MEMO = None
    _LISTED = None
    _WHOLE = None
    runtime.STORE_LEDGERS = None


def use_file(path: str, run: int, job: str = "ledgers", say=print, sha256: str | None = None) -> str:
    """For a script in a job that holds a GitHub token (the start check, the
    doctor, the retro; slice 4): take the ledgers' lines its own run's
    `ledgers` job fetched and handed it (an artifact of this run, the file
    naming this run and that job), so that every runtime.ledger_comments of
    this process reads store-first. Its code: `fetched`; `not_fetched`, quietly,
    when there is no file (no broker, or the ledgers job left none);
    `bad_file`, with a warning, when the file is not its own run's ledgers
    job's or not its shape. Never fails the run: without the file every read
    is GitHub's, as before.

    A ledger this process must read whole from GitHub all the same is read
    so once, then only what changed (`_once`); not those of READ_EACH_TIME.

    `sha256` (a job that also holds a model's artifact, where no shell step
    hashes anything: work.py publish): the file is taken only if
    its bytes have this SHA-256, the one its fetching job announced; an empty
    one takes no file at all (`bad_file`)."""
    from . import runtime  # here: runtime imports this module lazily

    global _WHOLE
    runtime.STORE_LEDGERS, _WHOLE = None, None
    if not path:
        return "not_fetched"
    try:
        exists = os.path.exists(path)
    except (OSError, ValueError):
        exists = False
    if not exists:
        return "not_fetched"
    if sha256 is not None:
        try:
            with open(path, "rb") as handle:
                digest = hashlib.sha256(handle.read(MAX_FILE_BYTES + 1)).hexdigest()
        except OSError:
            digest = ""
        if not sha256 or not hmac.compare_digest(digest, sha256.strip().lower()):
            say(f"::warning::the ledgers file does not have the hash its `{job}` job announced: every ledger is read from GitHub (bad_file)")
            return "bad_file"
    found = load_file(path, run=run, job=job)
    if found is None:
        say(f"::warning::the ledgers file is not this run's own `{job}` job's, or not its shape: every ledger is read from GitHub (bad_file)")
        return "bad_file"
    runtime.STORE_LEDGERS, _WHOLE = found, {}
    runs = use_runs(path, run, job)
    say(f"The ledgers come from the session store first ({len(found)} of them), GitHub's newest lines on top; {runs} completed run(s) kept once.")
    return "fetched"


def say_missing(cfg, code: str, say=print) -> None:
    """A warning when this process took no ledgers file (`use_file`'s code) and the configuration has ledgers written to
    the store (`ledger_sources`): lines the store alone has are missing from every read of them here."""
    kept = sorted(name for name, where in (getattr(cfg, "ledger_sources", None) or {}).items() if where != ledgersource.GITHUB)
    if kept and code != "fetched":
        say(f"::warning::this job has no copy of the session store's ledgers ({code}), and {', '.join(kept)} may have lines there that GitHub has "
            "not: what is said of them here may be short")


def lost(cfg) -> list[str]:
    """The ledgers the configuration keeps in the store (`ledger_sources`) that this process has no copy of, by name: the
    fetch left them out, or there is no file at all. Never one no fetch carries (ledgerstore.NOT_FETCHED)."""
    from . import runtime  # here: runtime imports this module lazily

    held = runtime.STORE_LEDGERS or {}
    return sorted(name for name, where in (getattr(cfg, "ledger_sources", None) or {}).items()
                  if where != ledgersource.GITHUB and name not in ledgerstore.NOT_FETCHED and name not in held)


def runs_of(path: str, run: int = 0, job: str = "") -> tuple:
    """The runs part of a ledgers file (scripts/ledgers_fetch.py): ({(repo,
    run id): record}, {(repo, run id): jobs}), held to the same run and job as
    its ledgers when they are asked; ({}, {}) without it."""
    if not path:
        return {}, {}
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.loads(handle.read(MAX_FILE_BYTES + 1))
    except (OSError, ValueError, RecursionError):
        return {}, {}
    if not isinstance(data, dict) or data.get("schema") != 2 or (run and data.get("run") != run) or (job and data.get("job") != job):
        return {}, {}
    part = data.get("runs") if isinstance(data.get("runs"), dict) else {}
    repo = str(part.get("repo") or "").lower()
    records, jobs = {}, {}
    if not repo:
        return records, jobs
    if part.get("short"):
        from . import github

        github.KEPT_SHORT.add(repo)         # for a tick on the forge, which can ask GitHub for none of the rest (agentlib/homes.py)
    before = ((_first(path, data) or {}).get("runs") or {}) if data.get("first") else {}
    earlier = (before.get("records") or []) if isinstance(before, dict) and str(before.get("repo") or "").lower() == repo else []
    for record in earlier + (part.get("records") or []) + ((data.get("more") or {}).get("runs") or []):
        if (isinstance(record, dict) and isinstance(record.get("id"), int) and record.get("status") == "completed"
                and isinstance(record.get("path"), str) and isinstance(record.get("created_at"), str)):
            records[(repo, record["id"])] = record
    for run_id, found in (part.get("jobs") or {}).items():
        # Each with the attempt it is of: a reader takes them only for that attempt.
        if str(run_id).isdigit() and isinstance(found, dict) and isinstance(found.get("run_attempt"), int) and isinstance(found.get("jobs"), list):
            jobs[(repo, int(run_id))] = {"run_attempt": found["run_attempt"], "jobs": [j for j in found["jobs"] if isinstance(j, dict)]}
    return records, jobs


# GitHub's numbers for our runs are far above this, the forge's far below: one of the two is never taken for the other.
MAX_FORGE_RUN = 10 ** 9


def learn_forge_runs(control: str, parts: dict | None) -> int:
    """The runs on the lab's forge that wrote these parts' lines to the store themselves (a direct line's `writer`, with
    `place: forge`; sessions migration 114), into github.FORGE_RUNS. How many this process knows.

    The store's word is the proof: it keeps a line only from the account broker, which checked the run's identity token
    (its workflow file, main, what started it) and says whose run it is. It proves that line and no other, by its second."""
    for part in (parts or {}).values():
        lines = part.get("lines") if isinstance(part, dict) else None
        for line in whole_seconds(lines) if isinstance(lines, list) else []:
            writer = line.get("writer") if isinstance(line, dict) else None
            if not isinstance(writer, dict) or writer.get("place") != "forge" or not str(line.get("key") or "").startswith("st-"):
                continue
            run, workflow, at = writer.get("run"), writer.get("workflow"), line.get("at")
            if type(run) is not int or not 0 < run < MAX_FORGE_RUN or not isinstance(workflow, str) or not ledgerstore.is_stamp(at):
                continue
            path = f".github/workflows/{workflow}"
            held = github.FORGE_RUNS.setdefault((str(control).lower(), run), github.ForgeRun(run, path))
            if held["path"] == path:
                held.wrote.add(at)
                held.started = held.started or _started_for(control, writer.get("started"))
    return len(github.FORGE_RUNS)


def _started_for(control: str, said) -> dict | None:
    """What the broker started a run on the forge for (a writer's `started`; sessions migration 115), as a run's name says it
    (`markers.parse_run_name`), or None: for a run of our control repository only, and only when its name and the ticket
    of its start (`about`) are of the same thing. A review's name has no ticket: the start's own is its `ticket`.

    The broker writes these rows for the company's own control repository alone, and the forge counts its runs over all its
    repositories, so a row can't be another repository's of that number; the name is looked at all the same."""
    if not isinstance(said, dict) or not isinstance(said.get("about"), dict) or not isinstance(said.get("name"), str):
        return None
    about, found = said["about"], markers.parse_run_name(said["name"])
    if found is None or str(said.get("repository") or "").rpartition("/")[2].lower() != str(control).lower() or about.get("repo") != found.get("repo"):
        return None
    if found["kind"] == "work" and (str(about.get("issue") or 0) != str(found["issue"]) or (not found["issue"] and (about.get("subject") or "") != found.get("subject", ""))):
        return None
    if found["kind"] == "review":           # "": of no ticket (a builder's pull request)
        issue, subject = str(about.get("issue") or 0), about.get("subject") or ""
        if not re.fullmatch(r"0|[1-9][0-9]{0,8}", issue) or not isinstance(subject, str) or (subject and not markers.SUBJECT_RE.fullmatch(subject)):
            return None                         # never read as "of no ticket"
        found = {**found, "ticket": int(issue) or subject}
    return found


def use_runs(path: str, run: int = 0, job: str = "") -> int:
    """Seed this process's kept runs (agentlib/github.py KEPT_RUNS,
    KEPT_JOBS) from a ledgers file: every completed run the store keeps is
    answered from there, never asked of GitHub. How many runs."""
    from . import github

    records, jobs = runs_of(path, run, job)
    github.KEPT_RUNS.update(records)
    github.KEPT_JOBS.update(jobs)
    return len(records)
