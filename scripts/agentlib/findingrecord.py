"""Review findings earn their place (docs/schedules.md,
"The retro").

Cursor's review bot kept each learned rule as a candidate until it proved
itself and retired the ones that kept drawing pushback; Uber's uReview
suppressed whole comment categories the authors kept rightly dismissing. Ours
counts, for each kind of finding the gate gives (its heading, agentlib/
repeats.py), over the last DAYS of the Reviews ledger:

- a **catch**: a request for changes with that finding, and the gate's next
  verdict on the same ticket approves it plainly (no rule made the approval)
  without the finding: the writer fixed what it said;
- a **false hold**: the gate's next verdict on the same ticket approves it
  by a rule (`round_rule`, `unchanged_rule`, `read_only`) with the finding
  still there, or marks it a follow-up: the finding held the change and
  was not needed for it.

A finding with HOLDS_TO_DEMOTE false holds or more and no catch is proposed
for demotion to a note (the retro lists it; the reviewer's rubric is a gated
path, so the change itself is a reviewed pull request, never the learner's
own write). Standard library only.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from . import markers, repeats

__all__ = ["DAYS", "HOLDS_TO_DEMOTE", "RULES", "record", "demote"]

DAYS = 14
HOLDS_TO_DEMOTE = 3
RULES = ("round_rule", "unchanged_rule", "read_only")
MAX_LISTED = 10


def _gate(entry) -> bool:
    return (getattr(entry, "verdict", "") in ("approve", "request_changes") and getattr(entry, "error", "") not in markers.PRE_GATE_ERRORS
            and getattr(entry, "engine", "") in ("gate", ""))


def _findings(entry) -> dict:
    """{heading: whether the reviewer marked it a follow-up} of one verdict."""
    out = {}
    for reason in getattr(entry, "reasons", None) or []:
        found = repeats.heading(reason)
        if found:
            out[found] = out.get(found, False) or str(reason).lstrip().lower().startswith("[follow-up]")
    return out


def record(entries: list, now: datetime, days: int = DAYS) -> list[dict]:
    """[{heading, catches, holds, given}] for every finding the gate gave in
    the window, the most given first. `given` counts the verdicts that gave it."""
    since = now - timedelta(days=days)
    by_ticket: dict = {}
    for entry in entries:
        if getattr(entry, "at", None) is not None and entry.at >= since and _gate(entry):
            by_ticket.setdefault((getattr(entry, "repo", ""), getattr(entry, "issue", 0)), []).append(entry)
    rows: dict = {}
    for verdicts in by_ticket.values():
        verdicts.sort(key=lambda e: e.at)
        for n, entry in enumerate(verdicts):
            found = _findings(entry)
            for heading, follow in found.items():
                row = rows.setdefault(heading, {"heading": heading, "catches": 0, "holds": 0, "given": 0})
                row["given"] += 1
                if follow:
                    row["holds"] += 1
                    continue
                if entry.verdict != "request_changes" or n + 1 >= len(verdicts):
                    continue
                after = verdicts[n + 1]
                later = _findings(after)
                by = getattr(after, "by", "")
                if after.verdict == "approve" and not by and heading not in later:
                    row["catches"] += 1
                elif after.verdict == "approve" and by in RULES and heading in later:
                    row["holds"] += 1
    return sorted(rows.values(), key=lambda r: (-r["given"], r["heading"]))


def demote(rows: list[dict]) -> list[dict]:
    """The findings proposed for demotion to a note: HOLDS_TO_DEMOTE false
    holds or more, and no catch."""
    return [r for r in rows if r["holds"] >= HOLDS_TO_DEMOTE and r["catches"] == 0]
