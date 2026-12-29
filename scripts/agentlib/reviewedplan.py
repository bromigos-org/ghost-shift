"""Whether a big ticket may start a writer: its reviewed plan, read back
from the Split ledger (ticket 3022, the writer's half of ticket 2370;
docs/how-it-works.md, "Big tickets plan first").

The planner's plan gate (agentlib/sizeplan.py `plan_gate`) holds a big
ticket's first start until the lead's plan came with a definition of done
and a recorded review, and only then writes the plan's own Split line
(rule `plan.in`, the definition of done as its reason, the review as its
`trial`). This module is the same rule read from the other end, for the
writer's entry: given the Split lines the tick wrote, it says why a writer
must not start, or nothing.

    size/<repo>/<issue>/<epoch>  outcome big      the ticket needs a plan
    plan/<repo>/<issue>/<epoch>  outcome whole,   its plan was usable, with
                                 rule plan.in     a definition of done and
                                                  a recorded review

Nothing here waits or times out: a big ticket with no reviewed plan stays
blocked however long it waited and whether or not a lead is there. Only
lines of the ticket's own start epoch count (putting the start label back
is a new epoch, which asks for a new plan). Which lines are trusted (the
run that wrote them checks out) is the caller's to say, as for every
ledger; a line that is not trusted counts as not written.

Standard library only.
"""

from __future__ import annotations

from typing import Callable, Iterable

from . import sizecheck

__all__ = ["REASON", "PLAN_RULE", "blocking_reason", "needs_plan"]

REASON = "plan_required"          # the word a stopped start carries, before its why
PLAN_RULE = "plan.in"             # the plan line's rule, as sizeplan.plan_gate writes it


def _line(lines: Iterable[dict], made: str, trusted: Callable[[dict], bool]) -> dict | None:
    # sizecheck.lines keeps each key's first line only; the first trusted one
    # here is that same line, or none.
    for line in lines:
        if isinstance(line, dict) and line.get("key") == made and trusted(line):
            return line
    return None


def needs_plan(lines: Iterable[dict], repo: str, issue: int, epoch: str, *, trusted: Callable[[dict], bool]) -> bool:
    """True when the size check found this start epoch big."""
    line = _line(lines, sizecheck.key(sizecheck.CHECK, repo, issue, epoch), trusted)
    return line is not None and line.get("outcome") == "big"


def blocking_reason(lines: Iterable[dict], repo: str, issue: int, epoch: str, *, trusted: Callable[[dict], bool]) -> str:
    """Why a writer may not start on `repo#issue` for this start epoch,
    beginning with `plan_required: `; "" when it may (not found big, or big
    with a usable plan, a valid definition of done and a recorded review).

    `lines` are the Split ledger's lines as `sizecheck.lines` reads them
    (never-edited lines of the tick's own account, each key once).
    `trusted(line)` says whether the run that wrote a line checks out."""
    lines = list(lines or ())
    if not needs_plan(lines, repo, issue, epoch, trusted=trusted):
        return ""
    big = _line(lines, sizecheck.key(sizecheck.CHECK, repo, issue, epoch), trusted)
    plan = _line(lines, sizecheck.key(sizecheck.PLAN, repo, issue, epoch), trusted)
    head = f"{REASON}: the size check found {repo}#{issue} big, so it starts only with a reviewed plan, and "
    if plan is None:
        return head + "no plan was recorded for this start"
    if plan.get("outcome") != "whole" or plan.get("rule") != PLAN_RULE:
        return head + f"its plan was not usable (recorded as {plan.get('outcome')}, {plan.get('rule')})"
    at, since = plan.get("at"), big.get("at")
    if at is None or since is None or at < since:
        return head + "its plan's line was not written after the size check's"
    block = plan.get("block") if isinstance(plan.get("block"), dict) else {}
    low, high = sizecheck.PLAN_LIMITS["done_when"]
    done = block.get("reason")
    if not isinstance(done, str) or not low <= len(" ".join(done.split())) <= high:
        return head + "its plan has no valid definition of done (acceptance contract)"
    if sizecheck.trial_of(block.get("trial")) is None:
        return head + "its plan has no recorded review"
    return ""
