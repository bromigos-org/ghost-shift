"""The review cap: how many times the gate has reviewed one ticket, over all
its attempts (docs/how-it-works.md, "Kept work and the review cap").

Re-labelling does not start the count again; kept work resumed in a new
attempt does not either. Only a person in `allowed_actors` does, with one
line of their own in a comment on the issue:

    agent-reviews-reset: <why, in their own words>

Reviews counted toward the cap (`used`): every verdict in the `Reviews`
ledger for the issue that approved or sent its commits back, whoever gave
it: the gate, the second reviewer, the system's checks, the writer's own
contract checks (red tests) and the stand-in check, one per
reviewed commit and run, after the latest such reset line. Never an
unavailable reviewer. Until 2026-12-08 only the gate's counted, and five
tickets took 52 of 130 reviews in two days, control#1910 15 of them with 4
counted.

The findings rounds (`findings_rounds`, `max_findings_rounds`) and the
earlier review a later attempt is held to stay the gate's own (`counted`).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from . import markers, repeats

RESET = re.compile(r"^agent-reviews-reset:[ \t]*(\S.{2,300}?)[ \t]*$", re.M)


def reset(comments: list[dict], people, bot: str) -> tuple[datetime, str, str] | None:
    """The latest reset line a person in `people` (never the bot) wrote:
    (when, who, why), or None."""
    found = None
    for comment in comments or []:
        who = (comment.get("user") or {}).get("login") or ""
        if who not in set(people or ()) or who == bot:
            continue
        match = RESET.search(str(comment.get("body") or ""))
        if not match or not comment.get("created_at"):
            continue
        try:
            at = markers.parse_time(comment["created_at"])
        except (TypeError, ValueError):
            continue
        if found is None or at > found[0]:
            found = (at, who, match.group(1).strip())
    return found


def counted(entry: markers.ReviewEntry) -> bool:
    """Is this ledger line one of the gate's reviews?"""
    return entry.verdict in ("approve", "request_changes") and entry.error not in markers.PRE_GATE_ERRORS and entry.engine in ("gate", "")


# The tests job's own words when the guards check before the gate (tests/guards_check.py, control#6015) was not in the
# checkout it ran in: an attempt resumed from an older checkout. control#6073 fixed it, landing at FAULT_ENDED; a line
# after that is never excused, whatever it says.
_GUARDS_MISSING = re.compile(r"\A\[new\] The repository's tests failed before review: `python3 tests/guards_check\.py` exited 2\. "
                             r"The end of its output: python3: can't open file '/home/runner/_work/_temp/agent-area/repo/tests/guards_check\.py': "
                             r"\[Errno 2\] No such file or directory\s*\Z")
FAULT_ENDED = datetime(2026, 12, 24, 16, 7, tzinfo=timezone.utc)
# The tests job's words when kept work carried on had left the default branch more than the clone's depth before its
# tip: the guards check found no base to re-run its reds on, and only packages the check machine lacks were red there.
# control#6687 fetches that history (work.py `reach_prior`), landing at BASE_UNREAD_ENDED; from 06:01 UTC that day ten
# tickets were sent back for it. A line outside that window is never excused, whatever it says.
_BASE_UNREAD = re.compile(r"\A\[new\] The repository's tests failed before review: `if \[ -f tests/guards_check\.py \]; then python3 tests/guards_check\.py; "
                          r"else [^`]*` exited 1\. The end of its output: .*No module named '(?:mcp|yaml)'.* "
                          r"red: test_\w+(?:, test_\w+)*\. The change's base can't be read here, so these stand as the change's\.\s*\Z", re.S)
BASE_UNREAD_BEGAN = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)
BASE_UNREAD_ENDED = datetime(2026, 12, 26, 16, 11, 45, tzinfo=timezone.utc)


def system_fault(entry: markers.ReviewEntry) -> bool:
    """Was this send-back the system's own fault, not the commit's? The
    tests job's red because the guards check was missing from the checkout
    it ran in, recorded before control#6073 landed; or because it could not
    read the change's base for a missing package's red, recorded between
    BASE_UNREAD_BEGAN and control#6687's landing: exactly the engine's own
    reason and nothing else. It counts toward no cap, a start it spent is
    given back (planner `faulted_runs`), and the same commit is tested and
    reviewed again in full (work.py `unchanged_sendback`)."""
    if entry.verdict != "request_changes" or entry.error != "tests" or entry.at is None or len(entry.reasons) != 1:
        return False
    said = str(entry.reasons[0])
    return ((entry.at < FAULT_ENDED and bool(_GUARDS_MISSING.match(said)))
            or (BASE_UNREAD_BEGAN <= entry.at < BASE_UNREAD_ENDED and bool(_BASE_UNREAD.match(said))))


def refused_for_fault(entry: markers.ReviewEntry, entries) -> bool:
    """Was this the checks' refusal of an unchanged commit (work.py
    `unchanged_sendback`) whose only send-back was such a fault? Then the
    start it ended is given back too (control#5431's start 8, 2026-12-24)."""
    if entry.verdict != "request_changes" or entry.error != "checks" or not any(str(r).startswith(f"The system's checks refused the commits: {markers.UNCHANGED_SENDBACK} ") for r in entry.reasons):
        return False
    earlier = [e for e in entries if e.repo == entry.repo and e.issue == entry.issue and e.sha == entry.sha and e.run != entry.run
               and e.verdict == "request_changes" and e.error != "checks" and e.at is not None and entry.at is not None and e.at < entry.at]
    return bool(earlier) and all(system_fault(e) for e in earlier)


def faulted_runs(entries) -> frozenset:
    """The runs one of these lines says the system's own fault ended (`system_fault`, `refused_for_fault`)."""
    entries = list(entries or ())
    return frozenset(e.run for e in entries if e.run and (system_fault(e) or refused_for_fault(e, entries)))


def sent_back(entry: markers.ReviewEntry) -> bool:
    """Does this ledger line count toward the review cap? Any verdict that
    approved or sent the commits back, by any engine; never an unavailable
    reviewer's line, nor a send-back that was the system's own
    fault (`system_fault`)."""
    return entry.verdict in ("approve", "request_changes") and entry.engine != "none" and not system_fault(entry)


def used(entries: list[markers.ReviewEntry], repo: str, issue: int, since: datetime | None = None) -> int:
    """The reviews of repo#issue after `since` (a reset) that count toward
    the cap (`sent_back`), one per reviewed commit and run: the gate and the
    second reviewer on the same commit are one."""
    seen, faulted = set(), faulted_runs(entries)
    for entry in entries:
        if entry.repo != repo or entry.issue != issue or not sent_back(entry) or entry.run in faulted:
            continue
        if since is not None and entry.at is not None and entry.at <= since:
            continue
        seen.add((entry.run, entry.sha))
    return len(seen)


def findings_rounds(entries: list[markers.ReviewEntry], repo: str, issue: int, since: datetime | None = None) -> tuple[int, bool]:
    """(the gate's reviews of repo#issue after `since` that asked for changes,
    one per reviewed commit and run; whether the latest of its reviews did):
    once that count reaches `max_findings_rounds` with findings
    left, the ticket goes to the lead's moves, not to more rounds."""
    asked, latest = set(), None
    for entry in entries:
        if entry.repo != repo or entry.issue != issue or not counted(entry):
            continue
        if since is not None and entry.at is not None and entry.at <= since:
            continue
        latest = entry
        if entry.verdict == "request_changes":
            asked.add((entry.run, entry.sha))
    return len(asked), latest is not None and latest.verdict == "request_changes"


# A point the change goes ahead with (agentlib/verdict.py): a note, or a ticket for later.
_HOLDS_NOTHING = re.compile(r"^\s*(?:[-*]\s*)?\[(note|follow-up)\]", re.I)


def progress_since(entries: list[markers.ReviewEntry], repo: str, issue: int, since: datetime | None = None) -> datetime | None:
    """From when this ticket's rounds are counted while its findings shrink
    (business.yml `fix_rounds.while_findings_shrink`): just before the latest
    send-back that left fewer findings than every send-back before it, so
    that one is the first of a fresh count; `since` when none did.

    It cannot run for ever: each fresh count needs a new low, so there are
    never more of them than the first send-back had findings, and rounds that
    bring no new low end at the same caps as before. The caps are for that:
    from 6 to 8 Dec 2026 one ticket was sent back 76 times on 10
    commits. A send-back that names no finding says nothing about progress."""
    rounds: dict = {}
    for entry in entries:
        if (entry.repo != repo or entry.issue != issue or entry.verdict != "request_changes" or entry.at is None
                or entry.error in markers.PRE_GATE_ERRORS or entry.engine not in ("gate", "", "second")):
            continue
        if since is not None and entry.at <= since:
            continue
        found = rounds.setdefault((entry.run, entry.sha), [entry.at, 0])
        found[0] = min(found[0], entry.at)
        found[1] += len([r for r in entry.reasons if not repeats.passed(r) and not _HOLDS_NOTHING.match(str(r))])
    low, start = None, since
    for at, count in sorted(rounds.values()):
        if not count:
            continue
        if low is not None and count < low:
            start = at - timedelta(microseconds=1)
        low = count if low is None else min(low, count)
    return start


def words(n: int, cap: int) -> str:
    """"review 5 of 6", for cards and run records."""
    return f"review {int(n)} of {int(cap)}"


# The verify job's refusal of a commit an earlier run already sent back
# (work.py `unchanged_sendback`): a round that brought no new commit.
UNCHANGED_WORDS = "no change since commit "
# A finding's state word ([new], [still open], [fixed]) at its start.
_STATE = re.compile(r"^\s*\[[a-z ]{1,20}\]\s*")


def _findings_key(entry: markers.ReviewEntry) -> tuple:
    """What a send-back said, without its state words ([new], [still open])
    and numbers that change from run to run (times, durations, counts)."""
    out = []
    for reason in entry.reasons:
        text = _STATE.sub("", str(reason)).lower()
        out.append(re.sub(r"\d+(?:\.\d+)?", "#", text).strip())
    return tuple(sorted(out))


def no_progress(entries: list[markers.ReviewEntry], repo: str, issue: int, since: datetime | None = None) -> tuple[int, list[str]]:
    """(how many of repo#issue's latest send-backs in a row, after `since`,
    brought nothing new; the findings of the latest of them). A send-back
    brought nothing new when its commit was sent back before, the verify job
    refused the commit as unchanged, or it said exactly what the send-back
    before it said (the same red tests, the same findings). An approval, or
    a send-back with a new commit and new findings, ends the run of them.
    One per reviewed commit and run, as `used` counts (6 to 8 Dec 2026: one
    ticket was sent back 76 times on 10 commits, 118M writer tokens; see
    docs/how-it-works.md, "No progress goes to the lead")."""
    rounds: dict = {}
    faulted = faulted_runs(entries)
    for entry in entries:
        if entry.repo != repo or entry.issue != issue or not sent_back(entry) or entry.run in faulted:
            continue
        if since is not None and entry.at is not None and entry.at <= since:
            continue
        rounds.setdefault((entry.run, entry.sha), []).append(entry)
    seen_shas, previous, streak, latest = set(), None, 0, []
    for (_, sha), group in rounds.items():
        if any(e.verdict == "approve" for e in group):
            seen_shas.add(sha)
            previous, streak, latest = None, 0, []
            continue
        key = tuple(sorted(k for e in group for k in _findings_key(e)))
        unchanged = any(_STATE.sub("", str(r)).startswith(UNCHANGED_WORDS) for e in group for r in e.reasons)
        if unchanged or sha in seen_shas or (previous is not None and key and key == previous):
            streak += 1
        else:
            streak = 0
        seen_shas.add(sha)
        previous = key
        latest = [r for e in group for r in e.reasons]
    return streak, latest[:12]
