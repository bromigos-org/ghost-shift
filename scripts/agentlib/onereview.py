"""While no second reviewer can answer, the tickets one review lands start
first (business.yml `review.one_review_first`; docs/how-it-works.md, "One
review first while the second seat is out").

On 2026-12-24 every model the second seat may ask was on a spent plan until
26 December (the ChatGPT plan's week, the Copilot plan's and the paid Gemini
API's month), and 52 finished changes waited for it, about 78 more a day. A
change needs that seat when it touches a gated path of the control repository
or a high-risk path (agentlib/highrisk.py); the rest merge on the gate's one
approval. So, until a second seat answers again, a ticket whose text names no
such path starts before one that does.

This is an order among starts and never a hold: nothing waits for it, nothing
about who approves changes, and what a person or VECTOR put first (an alarm,
"this first", a date, VECTOR's ask, the owner's ask, a person's urgent or
high) keeps its place in front. A ticket names its files in its
`agent-may-edit:` lines, else in its text (`groom.paths_named`). Measured on
73 changes of 23 and 24 December, a ticket whose text names such a path
needed the second seat three times in four, and one that names none landed on
one review about as often (the ones that name a file and those that name
none alike).

It ends by itself: `out` is None as soon as one of the plans on the newest
such line answers again, the configured reviewers change, or the first of
their resets passes.

Some tickets of the control repository already have a finished change that
waits for that second company, made before the move to the lab's forge gave
them another number (FINISHED, 2026-12-28). Their files are known, whatever
their text names, so they count as tickets that need it (`finished`). None of them
starts before its pull request is opened there (planner `finished_before`).

Pure, but for that one file of its own checkout; standard library only.
"""

from __future__ import annotations

import functools
import json
import os
from datetime import datetime, timedelta

from . import controlpaths, groom, highrisk, pullkeys, quicktrial, spentplans

__all__ = ["FINISHED", "paths_of", "finished", "asks_second", "needs_two", "out", "tier"]

# {"<the ticket's number on the forge>": "<a file of its finished change that needs the second company>"}. Not there: no such ticket.
FINISHED = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "finished-changes.json")


@functools.lru_cache(maxsize=4)
def finished(path: str = "") -> dict:
    """{number: file} of FINISHED; {} without it. A file out of shape stops the tick: its tickets would all be written again."""
    try:
        with open(path or FINISHED, encoding="utf-8") as handle:
            rows = json.load(handle)
    except FileNotFoundError:
        return {}
    if not isinstance(rows, dict) or not all(number.isdecimal() and int(number) >= pullkeys.FIRST and isinstance(file, str) and file for number, file in rows.items()):
        raise ValueError(f"{os.path.basename(path or FINISHED)} is not {{number on the forge: file}}")
    return {int(number): file for number, file in rows.items()}


def paths_of(item: dict) -> list:
    """The files a ticket names: its `agent-may-edit:` lines, else the paths in its text."""
    return quicktrial.may_edit(item) or groom.paths_named(str(item.get("body") or ""))


def asks_second(cfg, item: dict, in_control: bool) -> str:
    """The first path the ticket names that asks for the second seat, or '':
    a gated path of the control repository (`in_control`), or a high-risk
    one. A test file it names counts as one it adds, as tickets mostly ask
    for new tests. First the file its finished change is known to touch."""
    known = finished().get(item.get("number")) if in_control else None
    if known:
        return known
    paths = paths_of(item)
    found = [path for path in paths if in_control and controlpaths.guarded_entry(path)]
    return next(iter(found or highrisk.risky(cfg, paths, [path for path in paths if highrisk.test_file(path)])), "")


def needs_two(cfg, item: dict, in_control: bool) -> bool:
    """Does a path the ticket names ask for the second seat?"""
    return bool(asks_second(cfg, item, in_control))


def out(lines, lists: str, chatgpt: datetime | None, answered, now: datetime) -> datetime | None:
    """Until when the second seat has no model that can answer, from the
    Reviews ledger's lines (oldest first): the newest second-seat line that
    no plan could serve, held as its commit is (spentplans.hold). None when
    there is none, one of its plans answered since, the reviewers changed, or
    the first reset passed."""
    last = next((e for e in reversed(list(lines or ())) if spentplans.ours(e) and getattr(e, "engine", "") == "second" and e.at is not None), None)
    if last is None:
        return None
    found = spentplans.read(" ".join(last.reasons))
    if found is None or found["lists"] != (lists or "none") or any(answered(plan, last.at) for plan in found["plans"]):
        return None
    held = spentplans.hold([last], lists, chatgpt, answered, now, timedelta(0))
    return held.until if held is not None and held.until is not None and held.until > now else None


def tier(front: bool, filler: bool, two: bool) -> int:
    """A start candidate's place while the seat is out, before its own order:
    what was put first, then the rest that one review lands, then the rest
    that needs two, then the system's own proposals nobody accepted, one
    review before two."""
    if front:
        return 0
    return (3 if filler else 1) + (1 if two else 0)
