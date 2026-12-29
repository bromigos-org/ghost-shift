"""Which writer model or plan worked every day and went almost silent while
work waited for it (ticket 4701; docs/shift-doctor.md, `writers_silent`).

From 2026-12-20 the lab's coding runs fell from 77-91M tokens a day to
0-4M and nobody noticed for three days: 28 of the lab model's 30 starts
were two tickets started again and again, each stopped before its model
because the work it carried on changed a file the ticket no longer opened
(work.py `not_open`, subtype `file_not_open`). The model and the gateway
were healthy; the work just never reached them.

This reads the three ledgers the doctor reads anyway and gives, for every
writer of one table (`WRITERS`), each 24-hour window of the last
`WORKED_DAYS` + 1 days, newest first:

  - starts: the Runs ledger's start lines on it (a trial repository's left out);
  - runs: the Accounts ledger's spent lines on it that report tokens, that is
    runs that reached a model;
  - tokens: what those spent lines report (input, output, cache reads and
    writes);

and, for the newest window, how its runs ended (their handoff notes, in
agentlib/yieldwatch.py's words), the tickets started on it more than once,
and how many cards of the tick's status feed wait with this writer as their
last start's. The doctor's `check_writers_silent` decides from these.

Pure functions of ledger lines; no network, no clock of their own.
Standard library only.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta

from . import yieldwatch

__all__ = ["WRITERS", "WORKED_DAYS", "plan_of", "spent_plan", "rows", "measure"]

# How many days in a row a writer must have done real work before a silent day is news.
WORKED_DAYS = 3

# Every writer model and plan the doctor watches, from one table: its plan
# name (markers.plan_name; a Claude account's is `claude-account-<n>`, one
# row per account seen in the ledgers), the start line's family, its words,
# and whether it writes at all. Gemini reviews and never writes
# (docs/gemini.md, `verdict.REVIEW_FAMILIES`): it is listed so the table
# says so, and has no starts to watch until it writes.
WRITERS = (
    {"plan": "lab-model", "family": "lab", "words": "the lab's model", "writes": True},
    {"plan": "claude-account-", "family": "claude", "words": "Claude account {n}", "writes": True},
    {"plan": "chatgpt-plan", "family": "gpt", "words": "the ChatGPT plan", "writes": True},
    {"plan": "gemini", "family": "gemini", "words": "Gemini", "writes": False},
)
_TOKENS = ("input", "output", "cache_read", "cache_write")


def plan_of(line: dict) -> str:
    """The plan a start line drew on: its `plan=`, else from its family and account; '' for none."""
    if line.get("plan"):
        return line["plan"]
    family = line.get("family") or "claude"
    if family == "lab":
        return "lab-model"
    if family == "gpt":
        return "chatgpt-plan"
    return f"claude-account-{int(line['account'])}" if line.get("account") else ""


def spent_plan(entry: dict) -> str:
    """The plan a spent line (markers.spent_entries) belongs to."""
    if entry.get("family") == "lab":
        return "lab-model"
    if entry.get("family") == "gpt":
        return "chatgpt-plan"
    return f"claude-account-{int(entry['account'])}" if entry.get("account") else ""


def _row(plan: str) -> dict | None:
    for row in WRITERS:
        if row["plan"] == plan or (row["plan"].endswith("-") and plan.startswith(row["plan"]) and plan[len(row["plan"]):].isdigit()):
            n = plan[len(row["plan"]):] if row["plan"].endswith("-") else ""
            return {"plan": plan, "family": row["family"], "words": row["words"].format(n=n), "writes": row["writes"]}
    return None


def rows(plans) -> list[dict]:
    """The table's rows for these plans: every fixed row, and one per Claude account seen, in the table's order."""
    out, seen = [], set()
    accounts = sorted({p for p in plans if p.startswith("claude-account-") and p[15:].isdigit()}, key=lambda p: int(p[15:]))
    for row in WRITERS:
        for plan in (accounts if row["plan"].endswith("-") else [row["plan"]]):
            found = _row(plan)
            if found and plan not in seen:
                seen.add(plan)
                out.append(found)
    return out


def _ticket(repo: str, issue: int) -> str:
    return f"{repo}#{issue}"


def measure(run_lines: list[dict], spent: list[dict], notes: list[dict], waiting: list, now: datetime, days: int = WORKED_DAYS) -> dict:
    """{days, taken_at, writers: [{plan, family, words, writes, model, windows, endings, restarted, waiting}]}.
    `run_lines`: markers.run_entries of the Runs ledger; `spent`: markers.spent_entries of the
    Accounts ledger; `notes`: handoffnote.entries; `waiting`: (repo, issue) of the status feed's
    waiting cards. `windows`: days + 1 dicts {starts, runs, tokens}, the last 24 hours first."""
    def at(value):
        return value if isinstance(value, datetime) else None

    starts = sorted((l for l in run_lines if l.get("kind") == "start" and at(l.get("at")) and not l.get("trial") and plan_of(l)),
                    key=lambda l: l["at"])
    plans = {plan_of(l) for l in starts} | {spent_plan(s) for s in spent if spent_plan(s)}
    table = rows(plans)
    windows = {r["plan"]: [{"starts": 0, "runs": 0, "tokens": 0} for _ in range(days + 1)] for r in table}

    def window(when: datetime) -> int | None:
        if when > now:
            return None
        index = int((now - when).total_seconds() // 86400)
        return index if index <= days else None

    models: dict = {r["plan"]: Counter() for r in table}
    for line in starts:
        index = window(line["at"])
        if index is not None and plan_of(line) in windows:
            windows[plan_of(line)][index]["starts"] += 1
            if line.get("model"):
                models[plan_of(line)][line["model"]] += 1
    for entry in spent:
        plan, when = spent_plan(entry), at(entry.get("at"))
        if not plan or plan not in windows or not when or entry.get("trial"):
            continue
        index = window(when)
        tokens = sum(int((entry.get("tokens") or {}).get(k) or 0) for k in _TOKENS)
        if index is not None and tokens > 0:
            windows[plan][index]["runs"] += 1
            windows[plan][index]["tokens"] += tokens

    def last_start(repo, issue, before=None):
        found = None
        for line in starts:
            if line.get("repo") == repo and line.get("issue") == issue and (before is None or line["at"] <= before):
                found = line
        return found

    endings: dict = {r["plan"]: Counter() for r in table}
    since = now - timedelta(days=1)
    for note in notes:
        try:
            when = datetime.strptime(str(note.get("created_at") or ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=now.tzinfo)
        except ValueError:
            continue
        if not since <= when <= now:
            continue
        line = last_start(note.get("repo"), note.get("issue"), when)
        if line and plan_of(line) in endings:
            endings[plan_of(line)][yieldwatch.ending((note.get("note") or {}).get("ended"))] += 1

    restarted: dict = {r["plan"]: Counter() for r in table}
    for line in starts:
        if since <= line["at"] <= now and plan_of(line) in restarted:
            restarted[plan_of(line)][_ticket(line.get("repo"), line.get("issue"))] += 1

    queued = Counter()
    for card in waiting or []:
        if isinstance(card, (list, tuple)) and len(card) == 2:
            line = last_start(card[0], card[1])
            if line:
                queued[plan_of(line)] += 1

    return {"days": days, "taken_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "writers": [
        dict(r, model=(models[r["plan"]].most_common(1)[0][0] if models[r["plan"]] else ""), windows=windows[r["plan"]],
             endings=dict(endings[r["plan"]].most_common()),
             restarted=[[ticket, count] for ticket, count in restarted[r["plan"]].most_common() if count > 1][:5],
             waiting=queued.get(r["plan"], 0))
        for r in table]}
