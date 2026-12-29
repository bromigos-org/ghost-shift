"""What a ticket is worth next to its size (docs/lead.md, "Worth"): the order
inside the rest of agentlib/workorder.py's line, once the company's owner has
put its goals in order.

    value = goal weight x goal state x impact x proof
    score = value / size

A model proposes the facts (the goal, the impact, the size), code checks them
and does the sum; no model ever writes a score. The facts are labels on the
tracker item:

    goal:O3 | goal:upkeep | goal:none     impact:big|some|little     size:S|M|L|XL

  * **Goal weight**: the first goal of goals.md's `order` 4, the second 3,
    the third 2, every other goal and upkeep 1. A ticket for no goal is worth nothing.
  * **Goal state**: off track 1.5, unknown 1, on track 0.75, met 0.25, from
    the goal keeper's last numbers.
  * **Impact**: big 9, some 3, little 1. **Size**: S 1, M 2, L 4, XL 8 (the tracker's
    one scale, tracker.md "Size"; size:XL also on a ticket filed that size).
  * **Proof**: 1 when the ticket cites a record code can open (a failed run, an
    alarm, a check's finding), else 0.5.

A blocker's value is the best of its own and of what waits on it; it keeps its
own size. One start in UPKEEP_EVERY is upkeep's when upkeep has one ready, and
either lane takes the other's place when it has none.

The numbers are starting values; none is measured yet. Until goals.md has an
`order`, and business.yml says `worth: decides`, nothing here decides a start: the
tick only writes down what this would have started beside what did.

Pure: no clock, no network, no model. Standard library only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["OFF", "TRIAL", "ON", "CHOICES", "UPKEEP", "NONE", "IMPACT", "SIZE", "STATE", "UPKEEP_EVERY", "Worth", "weights", "facts_in", "labels_of",
           "has_proof", "value", "score", "Line", "FACT_RE", "shares_line", "SHARE_HOURS", "over_share", "yields"]

# business.yml `worth`: unused; `trial` (written down, never decides a start); `decides`.
OFF, TRIAL, ON = "unused", "trial", "decides"
CHOICES = (OFF, TRIAL, ON)

UPKEEP, NONE = "upkeep", "none"
IMPACT = {"big": 9, "some": 3, "little": 1}
SIZE = {"S": 1, "M": 2, "L": 4, "XL": 8}   # the one scale (tracker.md, "Size"; trackeritems.SIZES), ticket 367
STATE = {"off": 1.5, "unknown": 1.0, "on": 0.75, "met": 0.25}
PLACES = (4, 3, 2)               # the weights of the first three goals in order; every other, 1 (the owner, 2026-12-17: his three outrank every other)
UPKEEP_EVERY = 5                 # one start in so many is upkeep's

FACT_RE = re.compile(r"goal:(?:[OG][1-9][0-9]?|upkeep|none)|impact:(?:big|some|little)|size:(?:S|M|L|XL)")
# A record code can open: a workflow run, a cloud incident, or the key of a ticket an alarm or a check filed.
_RECORD = re.compile(r"https://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/actions/runs/[0-9]+|https://console\.cloud\.google\.com/monitoring/alerting/incidents/")
_RECORD_KEY = re.compile(r"\A(?:finding/|ghost/[0-9]{1,15}/event/)")


@dataclass(frozen=True)
class Worth:
    """One ticket's facts. `goal` '' and `impact` '' are not known yet."""
    goal: str = ""
    impact: str = ""
    size: str = ""
    proof: bool = False

    @property
    def known(self) -> bool:
        return bool(self.goal) and (self.goal == NONE or bool(self.impact))


def facts_in(labels, proof: bool = False) -> Worth:
    """An item's facts from its labels; one named twice with two answers is
    not known."""
    held: dict = {}
    for label in labels or ():
        name, _, said = str(label).partition(":")
        name = name.casefold()
        said = said.upper() if name == "size" or re.fullmatch(r"[og][0-9]+", said, re.I) else said.casefold()
        if FACT_RE.fullmatch(f"{name}:{said}"):
            held.setdefault(name, set()).add(said)
    one = {name: next(iter(said)) for name, said in held.items() if len(said) == 1}
    return Worth(one.get("goal", ""), one.get("impact", ""), one.get("size", ""), proof)


def labels_of(goal: str, impact: str, size: str) -> list:
    made = [f"goal:{goal}"] + ([f"impact:{impact}"] if goal != NONE else []) + [f"size:{size}"]
    return made if all(FACT_RE.fullmatch(label) for label in made) else []


def has_proof(key, text: str) -> bool:
    return bool(_RECORD_KEY.match(str(key or "")) or _RECORD.search(str(text or "")))


def weights(order) -> dict:
    """{goal id: its weight} for the goals goals.md puts in order."""
    return {goal: PLACES[n] if n < len(PLACES) else 1 for n, goal in enumerate(order or ())}


def value(w: Worth, weight: dict, states: dict | None = None) -> float:
    """What it is worth, whatever its size. A ticket whose facts are not
    known counts as the least a ticket for some goal can be."""
    if w.goal == NONE:
        return 0.0
    if not w.known:
        return IMPACT["little"] * 0.5
    state = STATE.get((states or {}).get(w.goal, "unknown"), 1.0)
    return (1 if w.goal == UPKEEP else weight.get(w.goal, 1)) * state * IMPACT[w.impact] * (1.0 if w.proof else 0.5)


def score(worth_: float, size: str) -> float:
    return worth_ / SIZE.get(size, SIZE["M"])


SHARE_HOURS = 3                  # the window both companies' Claude runs are known in (the broker's Spends)


def over_share(own: int, others: int, share: float) -> bool:
    """Has this company had more than its share of the shared plans' runs?"""
    return own + others > 0 and own / (own + others) > share


def yields(own: int, others: int, share: float, others_ready) -> bool:
    """Research 1.4: this company leaves the next start on the shared plans to
    another while it is over its share and another has a ticket waiting for a
    free place. `others_ready` None (a broker from before the counts) never
    yields: a share nobody is known to want is lent."""
    return over_share(own, others, share) and bool(others_ready)


def shares_line(own: int, others: int, share: float = 0.5, others_ready=None, mode: str = TRIAL) -> str:
    """Whose turn the next start would be by the companies' shares of the
    shared plans, from the runs both made on them in the last SHARE_HOURS,
    and how many tickets the other companies have waiting (`others_ready`,
    None when the broker did not say)."""
    label = "Company shares" + (" (trial)" if mode != ON else "")
    waiting = ("" if others_ready is None else
               f" The other companies have {others_ready} ticket{'s' if others_ready != 1 else ''} waiting for a free place.")
    total = own + others
    if total == 0:
        return f"{label}: no Claude run on the shared plans in the last {SHARE_HOURS} hours.{waiting}"
    mine = own / total
    if not over_share(own, others, share):
        turn = "this company's"
    elif others_ready:
        turn = "another company's: this one starts nothing new on the shared plans" if mode == ON else "another company's"
    else:
        turn = "this company's: no other company has one waiting, so its share is lent" if others_ready is not None else \
            "another company's, when it has one ready"
    return (f"{label}: {own} of the {total} Claude runs on the shared plans in the last {SHARE_HOURS} hours were this company's "
            f"({round(mine * 100)}%, on a share of {round(share * 100)}%); the next start is {turn}.{waiting}")


class Line:
    """The rest of one tick's line, by worth. `rows`: {ref: Worth} of every
    open item read; `waiting`: {ref: the refs that wait on it}
    (workorder.Order.waiting)."""

    def __init__(self, rows: dict, waiting: dict, order=(), states: dict | None = None):
        self.rows, self.waiting, self.weight, self.states = dict(rows), waiting or {}, weights(order), dict(states or {})

    def value(self, ref: str) -> float:
        best, seen, ahead = value(self.rows.get(ref, Worth()), self.weight, self.states), set(), [ref]
        while ahead:
            here = ahead.pop()
            if here in seen:
                continue
            seen.add(here)
            if here in self.rows:
                best = max(best, value(self.rows[here], self.weight, self.states))
            ahead += self.waiting.get(here, ())
        return best

    def known(self, ref: str) -> bool:
        """Was its worth read, or that of something that waits on it?"""
        seen, ahead = set(), [ref]
        while ahead:
            here = ahead.pop()
            if here in seen:
                continue
            seen.add(here)
            if self.rows.get(here, Worth()).known:
                return True
            ahead += self.waiting.get(here, ())
        return False

    def score(self, ref: str) -> float:
        return score(self.value(ref), self.rows.get(ref, Worth()).size)

    def lane(self, ref: str) -> str:
        return UPKEEP if self.rows.get(ref, Worth()).goal == UPKEEP else "goal"

    def arrange(self, refs, since_upkeep: int = 0) -> list:
        """`refs` (best first among equals, as the caller's order has them)
        by score, with upkeep's turn kept: every UPKEEP_EVERY-th start is
        its, counted on from `since_upkeep` starts without one."""
        ranked = sorted(refs, key=lambda r: -self.score(r))
        goal, upkeep = [r for r in ranked if self.lane(r) == "goal"], [r for r in ranked if self.lane(r) == UPKEEP]
        out, count = [], max(0, since_upkeep)
        while goal or upkeep:
            turn = upkeep and (not goal or count >= UPKEEP_EVERY - 1)
            out.append((upkeep if turn else goal).pop(0))
            count = 0 if turn else count + 1
        return out
