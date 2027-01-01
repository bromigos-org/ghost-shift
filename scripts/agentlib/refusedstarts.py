"""The work runs a round planned and Act did not start, by reason
(docs/how-it-works.md, "GitHub's rate limit"). On 2026-12-23, 03:39 Pacific,
21 of 22 planned starts were refused for GitHub's allowance, and the plan
went on saying "40 of 40 slots in use".

One line on the month's `Plan cost` issue for each round that had any:

    <!-- agent-starts-refused run=51316248680 at=20261223T113925Z allowance=21 reset=20261223T115400Z -->

The next tick's pace plans at once when that reset has passed (agentlib/
pace.py); the shift doctor's digest counts them by day.

Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime

from . import markers

__all__ = ["REASONS", "causes", "line", "entries", "words"]

# allowance: kept for the runs going and the next round; limit: GitHub refused the tick itself; forge: the lab's forge gave
# no answer; choice: the owner's choice was not written down; time: the rest of the job is the later steps'. A start that was tried and failed has its own two lines on
# the Runs ledger (a start and its cancel) and fails the round, so it is not counted here.
REASONS = {"allowance": "GitHub's allowance", "limit": "the tick itself out of GitHub's allowance", "forge": "no answer from the lab's forge",
           "choice": "the owner's choice not written down", "time": "the round's time was up"}
_LINE = re.compile(r"\A<!-- agent-starts-refused((?: [a-z]+=[A-Za-z0-9]+)+) -->")


def causes(plan: dict) -> dict:
    """{reason: how many of this plan's work runs did not start}."""
    out: dict = {}
    for action in plan.get("actions") or []:
        dispatch = action.get("dispatch") if isinstance(action, dict) and action.get("type") == "work" else None
        if isinstance(dispatch, dict) and dispatch.get("state") == "not_started" and dispatch.get("cause") in REASONS:
            out[dispatch["cause"]] = out.get(dispatch["cause"], 0) + 1
    return out


def line(run: int, at: datetime, found: dict, reset: datetime | None = None) -> str:
    fields = [f"run={int(run)}", f"at={markers.epoch_of(at)}", *(f"{cause}={int(found[cause])}" for cause in REASONS if found.get(cause))]
    if reset is not None and found.get("allowance"):
        fields.append(f"reset={markers.epoch_of(reset)}")
    return f"<!-- agent-starts-refused {' '.join(fields)} -->\n{words(found)} planned but not started this round."


def entries(comments: list, author: str) -> list:
    """Every such line `author` wrote, oldest first: {run, at, causes, reset}."""
    out = []
    for comment in comments:
        match = _LINE.match(comment.get("body") or "") if (comment.get("user") or {}).get("login") == author else None
        if not match:
            continue
        fields = dict(pair.split("=", 1) for pair in match.group(1).split())
        at = markers.parse_epoch(fields.get("at", ""))
        if at is None or not fields.get("run", "").isdigit():
            continue
        out.append({"run": int(fields["run"]), "at": at, "reset": markers.parse_epoch(fields.get("reset", "")),
                    "causes": {cause: int(fields[cause]) for cause in REASONS if fields.get(cause, "").isdigit()}})
    return sorted(out, key=lambda entry: entry["at"])


def words(found: dict) -> str:
    """"21 starts (GitHub's allowance 21)"."""
    total = sum(found.values())
    return f"{total} start{'' if total == 1 else 's'} (" + ", ".join(f"{REASONS[c]} {found[c]}" for c in REASONS if found.get(c)) + ")"
