"""A nightly review of the engine's own record that proposes improvements
and changes nothing (ticket 2984, re-filed from control#3340).

It reads two things it is handed, and nothing else:

  * run records: the Runs ledger's lines as `markers.run_entries` reads
    them ({kind, repo, issue, run, at, ...});
  * findings: the Reviews ledger's verdicts as `markers.ledger_entries`
    reads them (`ReviewEntry`), each finding a reason's heading
    (`repeats.heading`), counted as `repeats.top` counts one: a request for
    changes or an approval with risk above low, never a check's refusal.

From the last `days` days before `now` it makes proposal records for three
patterns, each only when the record shows it:

  * `retried`: a ticket started or handed over RETRIED_AT times or more;
  * `stuck`: a ticket the Runs ledger marked stale;
  * `finding`: a finding the reviewer gave on FINDING_AT distinct tickets
    or more.

Each record carries its evidence (the ledger lines it came from, by ledger,
ticket, run and time) and a `held_out` result. Nothing here measures a
proposal against held-out runs, so `held_out` is NOT_MEASURED unless the
caller passes a measured result for that record's key.

`review` returns a list of dicts and does nothing else: it opens no
connection, reads no file, writes no file and imports no tracker, GitHub or
scheduler code. Filing a proposal (agentlib/proposalgate.py, then
agentlib/proposalfiling.py) is a separate step this module never takes.

Standard library only.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import markers, repeats

__all__ = ["KIND", "VERSION", "DAYS", "RETRIED_AT", "FINDING_AT", "MAX_EVIDENCE", "NOT_MEASURED", "PATTERNS", "review", "held_out_of"]

KIND = "proposal"
VERSION = 1
DAYS = 7                 # a nightly look back over the last week
RETRIED_AT = 3           # as retro.RETRIED_AT: starts and hand-overs that count as "retried"
FINDING_AT = 3           # distinct tickets a finding must be given on
MAX_EVIDENCE = 20        # ledger lines kept per record (the count is always whole)
MAX_HELD_OUT_CHARS = 200
NOT_MEASURED = "not measured"
PATTERNS = ("retried", "stuck", "finding")
_ATTEMPTS = ("start", "handover")


def _utc(value) -> datetime | None:
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    return value.astimezone(timezone.utc)


def _stamp(at: datetime) -> str:
    return markers.iso(at)


def _ref(repo, issue) -> str:
    return f"{repo}#{issue}"


def _key(pattern: str, subject: str, since: datetime, until: datetime) -> str:
    """A stable id: the same pattern on the same subject over the same window
    is the same proposal."""
    text = "|".join((KIND, str(VERSION), pattern, subject, _stamp(since), _stamp(until)))
    return pattern + "-" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def held_out_of(value) -> str:
    """A held-out result as given: a non-empty line of plain text, at most
    MAX_HELD_OUT_CHARS; anything else is NOT_MEASURED, never guessed."""
    if not isinstance(value, str):
        return NOT_MEASURED
    text = " ".join(value.split())
    if not text or len(text) > MAX_HELD_OUT_CHARS:
        return NOT_MEASURED
    return text


def _record(pattern: str, subject: str, title: str, summary: str, evidence: list[dict], count: int,
            since: datetime, until: datetime, held_out: dict, *, context: tuple = ()) -> dict:
    key = _key(pattern, subject, since, until)

    def order(entry):
        return entry["at"], entry["ledger"], entry["ref"], entry.get("run", 0)

    evidence = sorted(evidence, key=order)[:MAX_EVIDENCE]
    evidence.extend(sorted(context, key=order)[:MAX_EVIDENCE - len(evidence)])
    return {
        "kind": KIND, "version": VERSION, "key": key, "pattern": pattern, "subject": subject,
        "title": title, "summary": summary,
        "window": {"since": _stamp(since), "until": _stamp(until)},
        "count": count,
        "evidence": sorted(evidence, key=order),
        "held_out": held_out_of(held_out.get(key)),
    }


def _runs(run_entries, since: datetime, until: datetime) -> list[dict]:
    out = []
    for entry in run_entries if isinstance(run_entries, list) else []:
        if not isinstance(entry, dict) or entry.get("kind") not in markers.RUN_KINDS:
            continue
        at = _utc(entry.get("at"))
        repo, issue = entry.get("repo"), entry.get("issue")
        if at is None or not since <= at < until or not isinstance(repo, str) or not repo:
            continue
        if isinstance(issue, bool) or not isinstance(issue, int) or issue <= 0:
            continue
        out.append(dict(entry, at=at))
    return out


def _run_evidence(entry: dict) -> dict:
    return {"ledger": "Runs", "ref": _ref(entry["repo"], entry["issue"]), "line": entry["kind"],
            "run": entry.get("run") if isinstance(entry.get("run"), int) else 0, "at": _stamp(entry["at"])}


def _found(entry) -> bool:
    """A verdict that found something, as repeats.top counts one."""
    verdict, risk, error = getattr(entry, "verdict", ""), getattr(entry, "risk", ""), getattr(entry, "error", "")
    return (verdict == "request_changes" or (verdict == "approve" and risk != "low")) and error not in markers.PRE_GATE_ERRORS


def review(run_entries, review_entries, now: datetime, days: int = DAYS, held_out: dict | None = None) -> list[dict]:
    """The proposal records of the last `days` days before `now`, in a fixed
    order (pattern, then most evidence first, then subject). `held_out`:
    {record key: a measured result}; a record not in it, or with a result
    that is not a plain line, says NOT_MEASURED. `now` must carry its time
    zone; `days` is a whole number from 1 to 90."""
    now = _utc(now)
    if now is None:
        raise ValueError("now must be a datetime with its time zone")
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 90:
        raise ValueError("days must be a whole number from 1 to 90")
    held_out = held_out if isinstance(held_out, dict) else {}
    since = now - timedelta(days=days)
    out: list[dict] = []

    runs = _runs(run_entries, since, now)
    attempts: dict = defaultdict(list)
    stale: dict = defaultdict(list)
    for entry in runs:
        ticket = (entry["repo"], entry["issue"])
        if entry["kind"] in _ATTEMPTS:
            attempts[ticket].append(entry)
        elif entry["kind"] == "stale":
            stale[ticket].append(entry)

    retried = [(t, lines) for t, lines in attempts.items() if len(lines) >= RETRIED_AT]
    for (repo, issue), lines in sorted(retried, key=lambda item: (-len(item[1]), item[0])):
        ref = _ref(repo, issue)
        out.append(_record(
            "retried", ref, f"Find why {ref} needed {len(lines)} attempts",
            f"{ref} was started or handed over {len(lines)} times in {days} days (the retro counts {RETRIED_AT} or more as retried).",
            [_run_evidence(e) for e in lines], len(lines), since, now, held_out))

    for (repo, issue), lines in sorted(stale.items(), key=lambda item: (-len(item[1]), item[0])):
        ref = _ref(repo, issue)
        out.append(_record(
            "stuck", ref, f"Find why {ref} went stale",
            f"The Runs ledger marked {ref} stale {len(lines)} times in {days} days.",
            [_run_evidence(e) for e in lines], len(lines), since, now, held_out,
            context=tuple(_run_evidence(e) for e in attempts.get((repo, issue), ()))))

    given: dict = defaultdict(dict)
    for entry in review_entries if isinstance(review_entries, list) else []:
        at = _utc(getattr(entry, "at", None))
        repo, issue = getattr(entry, "repo", ""), getattr(entry, "issue", 0)
        if at is None or not since <= at < now or not repo or not isinstance(issue, int) or issue <= 0 or not _found(entry):
            continue
        for heading in sorted({repeats.heading(r) for r in getattr(entry, "reasons", None) or []} - {""}):
            # One line per ticket: the first verdict on it that gave the finding.
            ticket = (repo, issue)
            if ticket in given[heading] and given[heading][ticket]["at"] <= _stamp(at):
                continue
            given[heading][ticket] = {"ledger": "Reviews", "ref": _ref(repo, issue), "line": heading, "run": getattr(entry, "run", 0) or 0,
                                      "sha": str(getattr(entry, "sha", "") or ""), "at": _stamp(at)}
    common = [(h, tickets) for h, tickets in given.items() if len(tickets) >= FINDING_AT]
    for heading, tickets in sorted(common, key=lambda item: (-len(item[1]), item[0])):
        out.append(_record(
            "finding", heading, f"Make \"{heading}\" findings rarer",
            f"The reviewer gave \"{heading}\" on {len(tickets)} tickets in {days} days.",
            list(tickets.values()), len(tickets), since, now, held_out))
    return out
