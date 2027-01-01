"""How many starts one merge costs, each day, and why the rest were thrown
away (the yield audit of 2026-12-14; docs/shift-doctor.md, `yield_day`).

The weekly `work_flowing` check said "one merge costs 21.8 starts" once a
week, from the status feed, with no cause. This reads the two ledgers the
doctor already reads whole and gives, for the last day and the last week:

  - starts: the Runs ledger's start lines, less the cancel and refund lines
    that took starts back (markers.WorkItem's own arithmetic, summed);
  - merges: its `merged` lines (by the tick or by a person), a trial
    repository's left out like its starts;
  - distinct tickets merged after a recorded review-cap requeue, using the
    requeue lines available in the Reviews ledger;
  - send-backs by cause (agentlib/refusals.py: gate, second, tests,
    standins, size, protected, secret, unchanged, checks), plus approvals
    with a risk above low, which the status feed counts as rejected too;
  - how each run ended (`ENDINGS`, from its handoff note's `ended`), the
    largest first.

Pure functions of ledger lines; no network, no clock of their own.
Standard library only.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta

from . import refusals

__all__ = ["ENDINGS", "ending", "rejected", "measure", "top_line"]

# How a run ended, by its handoff note's `ended` (work.py's words), first match wins.
ENDINGS = (
    # Before checks_refused: the carried work changed a file the ticket does not open, and no model ran (work.py FILE_NOT_OPEN_WHY).
    ("file_not_open", re.compile(r"does not open \(any more\), so no model was started")),
    ("cannot_as_written", re.compile(r"cannot be done honestly")),
    ("reviewer_rejected", re.compile(r"reviewer did not approve")),
    ("no_verdict", re.compile(r"could not give a verdict|change could not be checked")),
    ("no_commit", re.compile(r"stopped without committing")),
    ("checks_refused", re.compile(r"commits were not published|needs a read-only file")),
    ("usage_limit", re.compile(r"usage limit|sign-in was refused")),
    # Before job_failed, for a job that ran its whole time. Until 2026-12-22 every failed job said "or (it) hit the limit": those stay job_failed.
    ("run_limit", re.compile(r"(?<!or )(?<!or it )hit the \d+-minute limit|tokens \(business|turn limit|stopped making progress|in a loop|changed nothing after half")),
    ("job_failed", re.compile(r"job failed before the model|job was cancelled|run was cancelled while it waited for a sandbox|later step of its job failed|job that checks the commits failed|sandbox died under the agent's job|failed around the model")),
    ("too_large", re.compile(r"too large")),
    ("escalated", re.compile(r"escalated a decision")),
    ("tool_missing", re.compile(r"tool the tests need is not installed")),
    ("pushed", re.compile(r"approved by the reviewer before the push|commit\(s\) pushed to pull request")),
)
WORDS = {"file_not_open": "its carried work changed a file the ticket does not open, so no model started", "cannot_as_written": "the ticket cannot be done as written", "reviewer_rejected": "the reviewer turned the commits down before the push",
         "no_verdict": "the reviewer gave no verdict", "no_commit": "stopped with no commit", "checks_refused": "the system's checks refused the commits",
         "usage_limit": "an account's usage limit or sign-in", "job_failed": "the job failed around the model", "run_limit": "a run limit (time, tokens, turns, no progress)",
         "too_large": "too large", "escalated": "escalated a decision", "tool_missing": "a tool missing on the runner", "pushed": "pushed for review",
         "other": "another ending", "risk": "approved with a risk above low"}


def ending(text: str) -> str:
    for name, pattern in ENDINGS:
        if pattern.search(str(text or "")):
            return name
    return "other"


def rejected(entry) -> str:
    """The cause a review line counts as rejected under, as the status feed
    counts rejections (`request_changes` other than the system's checks, or
    an approval with a risk above low); '' for one it does not count."""
    if getattr(entry, "verdict", "") == "approve" and getattr(entry, "risk", "") not in ("", "low"):
        return "risk"
    found = refusals.cause(entry)
    return found if found in ("gate", "second", "tests", "standins") else ""


def _window(lines, merged, reviews, notes, since: datetime, now: datetime, returned_at: dict[tuple[str, int], datetime]) -> dict:
    def at(value):
        return value if isinstance(value, datetime) else None
    mine = [l for l in lines if at(l.get("at")) and l["at"] >= since and not l.get("trial")]
    starts = len([l for l in mine if l.get("kind") == "start"])
    taken_back = len([l for l in mine if l.get("kind") == "refund" or (l.get("kind") == "cancel" and not l.get("round"))])
    counted = max(0, starts - taken_back)
    merge_lines = [m for m in merged if at(m.get("at")) and m["at"] >= since and not m.get("trial")]
    merges = len(merge_lines)
    returned_merges = set()
    for m in merge_lines:
        ticket = (m.get("repo"), m.get("issue"))
        requeued = returned_at.get(ticket)
        if requeued is not None and requeued < m["at"] <= now:
            returned_merges.add(ticket)
    causes = Counter(c for c in (rejected(e) for e in reviews if at(getattr(e, "at", None)) and e.at >= since) if c)
    sent_back = Counter(c for c in (refusals.cause(e) for e in reviews if at(getattr(e, "at", None)) and e.at >= since) if c)
    endings = Counter(ending((n.get("note") or {}).get("ended")) for n in notes if str(n.get("created_at") or "") >= since.strftime("%Y-%m-%dT%H:%M:%SZ"))
    return {"starts": counted, "merges": merges, "returned_merges": len(returned_merges),
            "starts_per_merge": round(counted / merges, 1) if merges else None,
            "rejected": sum(causes.values()), "rejected_by": dict(causes.most_common()), "sent_back_by": dict(sent_back.most_common()),
            "endings": dict((k, v) for k, v in endings.most_common() if k != "pushed"), "pushed": endings.get("pushed", 0)}


def measure(run_lines: list[dict], merged: list[dict], review_entries: list, handoff_entries: list[dict], now: datetime,
            *, requeues: list[dict] | None = None) -> dict:
    """{day, week}: each `_window`'s numbers, over the last 24 hours and 7
    days. `run_lines`: markers.run_entries; `merged`: markers.merged_entries
    (the Runs ledger's merged lines); `review_entries`:
    markers.ledger_entries of the Reviews ledger; `handoff_entries`:
    handoffnote.entries; `requeues`: caprequeue.requeues, oldest first."""
    returned_at = {}
    for row in requeues or ():
        if row["issue"] > 0:
            returned_at.setdefault((row["repo"], row["issue"]), row["at"])
    return {"day": _window(run_lines, merged, review_entries, handoff_entries, now - timedelta(days=1), now, returned_at),
            "week": _window(run_lines, merged, review_entries, handoff_entries, now - timedelta(days=7), now, returned_at)}


def top_line(counts: dict, most: int = 4) -> str:
    """'a 12, b 7, c 3' in plain words, the largest first."""
    return ", ".join(f"{WORDS.get(k, k)} {v}" for k, v in list(counts.items())[:most]) or "none"
