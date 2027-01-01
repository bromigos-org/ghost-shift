"""A day of ghost work, counted from the engine's own records.

What the ghosts did on one UTC day, as numbers: the work runs the tick
started, handed over, sent into a fix round, took back (cancel) or refunded;
the reviews given and their verdicts; the changes merged; and the tickets,
repositories and ghosts that work touched. Every number comes from the Runs
and Reviews ledgers' lines, read with the same parsers the planner uses
(agentlib/markers.py `run_entries`, `merged_entries`, `ledger_entries`), so a
line counts here exactly as it counts there. No model writes any of it.

The lines are taken as the session store keeps them (its `ledger_line` rows:
{comment_id, body, author, at, ...}; agentlib/ledgerstore.py `as_comments`)
or as the mirror's comments ({id, body, user, created_at}), or both mixed:
one line is counted once by its comment id, as agentlib/ledgerread.py merges
the store's copy with the mirror's tail; a copy that is no line holds no id.
Only lines ACTIONS_BOT wrote count (the same trust rule as every reader), and
no caller can name another author.

Pure: no network, no files, no clock; the caller reads the records and names
the day. Wiring the summary into a delivery is a later ticket. Standard
library only.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone

from . import ledgerstore, markers
from .github import ACTIONS_BOT

__all__ = ["compute"]


def _comments(lines, counts) -> list:
    """Store rows and mirror comments as mirror comments, one per comment id.
    A copy is checked before its id is taken: only a copy `counts` reads as a
    line of ACTIONS_BOT's holds the id, so a broken copy (out of shape, another
    author's) never hides the good copy of the same line, whichever comes first."""
    out, seen = [], set()
    for line in lines or []:
        if not isinstance(line, dict):
            continue
        if "comment_id" in line:
            converted = ledgerstore.as_comments([line])
            if not converted:
                continue
            comment = converted[0]
        else:
            comment = line
        cid = comment.get("id")
        if not isinstance(cid, int) or isinstance(cid, bool) or cid in seen or not counts(comment):
            continue
        seen.add(cid)
        out.append(comment)
    return out


def _a_run_line(comment) -> bool:
    return bool(markers.run_entries([comment], ACTIONS_BOT) or markers.merged_entries([comment], ACTIONS_BOT))


def _a_review_line(comment) -> bool:
    return bool(markers.ledger_entries([comment], ACTIONS_BOT))


def _day_bounds(day) -> tuple[datetime, datetime]:
    if isinstance(day, datetime):
        if day.tzinfo is None or day.utcoffset() is None:
            # astimezone would read it in the host's zone: one input, a different day per host.
            raise ValueError("day as a datetime needs a time zone")
        day = day.astimezone(timezone.utc).date()
    elif isinstance(day, str):
        day = date.fromisoformat(day)
    elif not isinstance(day, date):
        raise TypeError("day is a date, a datetime or YYYY-MM-DD")
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return start, start + timedelta(days=1)


def compute(day, runs, reviews) -> dict:
    """The day's ghost work counts from the Runs ledger's lines (`runs`) and
    the Reviews ledger's lines (`reviews`), each the store's rows or the
    mirror's comments. `day`: a date, a datetime (its UTC day) or
    `YYYY-MM-DD`; the day is UTC, from 00:00 to 24:00. A datetime without a
    time zone is refused. Only ACTIONS_BOT's lines count, and no caller can
    name another author."""
    author = ACTIONS_BOT
    start, end = _day_bounds(day)

    def inside(moment) -> bool:
        return moment is not None and start <= moment < end

    run_comments, review_comments = _comments(runs, _a_run_line), _comments(reviews, _a_review_line)
    entries = [e for e in markers.run_entries(run_comments, author) if inside(e["at"]) and e["kind"] != "merged"]
    merged = [m for m in markers.merged_entries(run_comments, author) if inside(m["at"])]
    verdicts = [r for r in markers.ledger_entries(review_comments, author) if inside(r.at)]

    kinds = Counter(e["kind"] for e in entries)
    starts = [e for e in entries if e["kind"] == "start"]
    # A pre-gate line (checks, tests, stand-ins) is a refusal before any review: counted apart.
    gate = [r for r in verdicts if r.error not in markers.PRE_GATE_ERRORS]
    pre_gate = [r for r in verdicts if r.error in markers.PRE_GATE_ERRORS]

    tickets = {(e["repo"], e["issue"]) for e in entries} | {(m["repo"], m["issue"]) for m in merged} | {(r.repo, r.issue) for r in verdicts}
    repos: dict = {}

    def repo(name: str) -> dict:
        return repos.setdefault(name, {"starts": 0, "handovers": 0, "rounds": 0, "reviews": 0, "approved": 0, "merged": 0, "tickets": 0})

    for e in entries:
        key = {"start": "starts", "handover": "handovers", "round": "rounds"}.get(e["kind"])
        if key:
            repo(e["repo"])[key] += 1
    for r in gate:
        repo(r.repo)["reviews"] += 1
        repo(r.repo)["approved"] += r.verdict == "approve"
    for m in merged:
        repo(m["repo"])["merged"] += 1
    for name, _issue in tickets:
        repo(name)["tickets"] += 1

    ghosts: dict = {}
    for e in entries:
        if e["kind"] in ("start", "handover") and e["ghost"]:
            slot = ghosts.setdefault(e["ghost"]["id"], {"starts": 0, "handovers": 0, "tickets": set()})
            slot["starts" if e["kind"] == "start" else "handovers"] += 1
            slot["tickets"].add((e["repo"], e["issue"]))

    return {
        "day": start.strftime("%Y-%m-%d"),
        "totals": {
            "starts": kinds["start"], "handovers": kinds["handover"], "rounds": kinds["round"],
            "cancels": kinds["cancel"], "refunds": kinds["refund"], "stale": kinds["stale"],
            "trials": sum(1 for e in starts if e["trial"]),
            "reviews": len(gate),
            "approved": sum(1 for r in gate if r.verdict == "approve"),
            "changes_requested": sum(1 for r in gate if r.verdict == "request_changes"),
            "unavailable": sum(1 for r in gate if r.verdict == "unavailable"),
            "pre_gate_refusals": len(pre_gate),
            "merged": len(merged),
            "merged_by_tick": sum(1 for m in merged if m["by"] == "tick"),
            "tickets": len(tickets),
        },
        "starts_by_family": dict(sorted(Counter(e["family"] for e in starts).items())),
        "repos": {name: repos[name] for name in sorted(repos)},
        "ghosts": {gid: {"starts": g["starts"], "handovers": g["handovers"], "tickets": len(g["tickets"])} for gid, g in sorted(ghosts.items())},
    }
