"""A judge's score for a cheap model's draft, and what each route cost
(ticket 1885, control#2223).

The cascade this serves: a cheaper model drafts a routine ticket's change, a
read-only judge scores the draft's diff from 1 to 5, a score of 3 or more is
kept, and anything lower goes to a stronger model to repair. This module is
the standalone part of it; wiring it into the engine (the planner and the
work step) is a separate ticket.

Three parts, each plain code with no model call of its own:

- `RUBRIC` is the scoring scale as data: what each score means. The caller's
  adapter turns it, with the diff, into whatever its model needs, calls the
  model, and returns the raw answer and the call's token usage. This module
  never writes words for a model.
- `score` reads that raw answer as untrusted text: one score from 1 to 5,
  or None. `judge` runs one judgement through the caller's adapter and
  decides `escalate`: a score below `ACCEPT_AT`, or no readable score at all
  (an unreadable judgement never keeps a draft).
- `compare` prices each route's attempts from their token usage at one rate
  card, judge calls and failed attempts included, and divides by the merged
  changes: the before/after cost per merged change, comparable because both
  routes are priced the same way. It also counts a route's low scores apart
  from its handoffs: a low score is only the decision to escalate, and a
  ticket counts as handed to the stronger model only once a repair attempt
  is recorded for it.

Standard library only.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Callable

__all__ = ["RUBRIC", "ACCEPT_AT", "MAX_ANSWER", "MAX_DIFF", "ROLES", "Verdict", "score", "escalate", "judge", "cost", "compare", "render_comparison"]

# The scale, as data. Its words describe a draft; they are not addressed to anyone.
RUBRIC = (
    (5, "complete and correct: meets every acceptance line of the ticket, with tests"),
    (4, "correct, with small gaps that do not change behaviour"),
    (3, "mostly right: one gap a reviewer would ask about, nothing wrong"),
    (2, "partly right: a missing part of the ticket, or a test that does not prove it"),
    (1, "wrong, empty or off the ticket"),
)
ACCEPT_AT = 3            # a score of 3 or more keeps the draft
MAX_ANSWER = 2000        # characters of a judge's raw answer, before anything is stripped
MAX_DIFF = 400_000       # characters of a diff worth a judgement; past it, escalate unjudged
ROLES = ("draft", "judge", "repair")

# The answer's first line: "4", "4/5", "Score: 4" or "score = 4/5", and nothing else on it.
_SCORE = re.compile(r"(?:score\s*[:=]\s*)?([1-5])(?:\s*/\s*5)?", re.IGNORECASE)


@dataclass(frozen=True)
class Verdict:
    score: int | None        # 1 to 5, or None when no readable score came back
    escalate: bool           # True: send the ticket to the stronger model (a decision, not a repair started)
    reason: str              # one short line for the ledger
    usage: dict | None       # the judge call's usage, as the adapter reported it (None: no call)


def score(answer) -> int | None:
    """The score in a judge's raw answer, or None. The raw answer's first
    line must hold the score alone (a blank first line is no score); later
    lines may explain it, but a second line that is itself a score makes
    the answer ambiguous and it is refused. An answer longer than
    MAX_ANSWER characters (padding included) is refused whole."""
    if not isinstance(answer, str) or len(answer) > MAX_ANSWER:
        return None
    lines = answer.splitlines()
    if not lines:
        return None
    found = _SCORE.fullmatch(lines[0].strip())
    if not found or any(_SCORE.fullmatch(line.strip()) for line in lines[1:]):
        return None
    return int(found.group(1))


def escalate(value: int | None) -> bool:
    """True when a draft with this score goes to the stronger model."""
    return value is None or value < ACCEPT_AT


def judge(diff: str, adapter: Callable[[str, tuple], tuple]) -> Verdict:
    """One judgement of `diff`. `adapter(diff, RUBRIC)` belongs to the caller:
    it asks its model and returns (raw answer, usage dict). An empty or
    oversized diff escalates without a call."""
    if not isinstance(diff, str) or not diff.strip():
        return Verdict(None, True, "empty diff: nothing to judge; escalate, no repair started", None)
    if len(diff) > MAX_DIFF:
        return Verdict(None, True, f"diff over {MAX_DIFF} characters: not judged; escalate, no repair started", None)
    answer, usage = adapter(diff, RUBRIC)
    value = score(answer)
    if value is None:
        return Verdict(None, True, "no readable score in the judge's answer: escalate, no repair started", usage)
    if escalate(value):
        return Verdict(value, True, f"score {value} is below {ACCEPT_AT}: escalate, no repair started", usage)
    return Verdict(value, False, f"score {value} keeps the draft", usage)


def _count(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _rate(value) -> float | None:
    """A rate as a finite, non-negative float, or None."""
    if isinstance(value, bool):
        return None
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return None
    return rate if math.isfinite(rate) and rate >= 0 else None


def cost(usage: dict, rates: dict) -> float | None:
    """The USD price of one call's usage ({model, input_tokens,
    output_tokens}) at `rates` ({model: {"input": usd per million,
    "output": usd per million}}). None for an unknown model, bad counts,
    or a rate that is missing, negative, NaN or infinite."""
    rate = rates.get(usage.get("model")) if isinstance(usage, dict) else None
    if not isinstance(rate, dict):
        return None
    tokens_in, tokens_out = _count(usage.get("input_tokens")), _count(usage.get("output_tokens"))
    if tokens_in is None or tokens_out is None:
        return None
    rate_in, rate_out = _rate(rate.get("input")), _rate(rate.get("output"))
    if rate_in is None or rate_out is None:
        return None
    return (tokens_in * rate_in + tokens_out * rate_out) / 1_000_000


def _score_of(value) -> int | None:
    """A recorded judge score as 1 to 5, or None (an unreadable judgement)."""
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5:
        return None
    return value


def _route(attempts: list, rates: dict) -> tuple[dict, float | None]:
    by_role = {role: 0.0 for role in ROLES}
    unpriced, merged, low, repaired = [], set(), set(), set()
    for attempt in attempts:
        role = attempt.get("role")
        ticket = attempt.get("ticket")
        # A merge is counted from the record, whether or not the attempt can be priced.
        if attempt.get("merged") and ticket:
            merged.add(ticket)
        # A low score is a decision to escalate; only a repair attempt starts the handoff.
        if role == "judge" and ticket and "score" in attempt and escalate(_score_of(attempt["score"])):
            low.add(ticket)
        if role == "repair" and ticket:
            repaired.add(ticket)
        price = cost(attempt, rates) if role in ROLES else None
        if price is None:
            unpriced.append(attempt)
            continue
        by_role[role] += price
    total = sum(by_role.values())
    complete = not unpriced
    per_merged = total / len(merged) if merged and complete else None
    return {
        "attempts": len(attempts),
        "merged": len(merged),
        "total_usd": round(total, 6),
        "judge_usd": round(by_role["judge"], 6),
        "judge_share": round(by_role["judge"] / total, 4) if total else 0.0,
        "per_merged_usd": round(per_merged, 6) if per_merged is not None else None,
        "unpriced": len(unpriced),
        "low_scores": len(low),
        "repairs_started": len(repaired),
        "awaiting_repair": len(low - repaired),
    }, per_merged


def compare(before: list, after: list, rates: dict) -> dict:
    """Cost per merged change for two routes, priced at one rate card.

    Each attempt is {ticket, role ("draft", "judge" or "repair"), model,
    input_tokens, output_tokens, merged}; a judge attempt may add its
    `score` (None for an unreadable one). Every attempt counts, failed ones
    and the judge's calls included; a ticket counts once as merged. An
    attempt that cannot be priced (unknown model or role, bad counts) leaves
    that route's cost per merged change at None, never a lower guess, while
    its merged tickets are still counted.

    Each route also reports, per ticket, `low_scores` (a judge attempt whose
    recorded score escalates), `repairs_started` (a repair attempt was
    recorded) and `awaiting_repair` (a low score with no repair attempt): a
    low score alone is never reported as a handoff."""
    (old, old_exact), (new, new_exact) = _route(before, rates), _route(after, rates)
    saving = None
    if old_exact and new_exact is not None:     # from unrounded costs, never the rounded figures
        saving = round(1 - new_exact / old_exact, 4)
    return {"before": old, "after": new, "saving": saving}


def render_comparison(result: dict) -> str:
    """Display compare()'s costs per merged change and savings as plain text."""
    lines = ["Cost per merged change"]
    for route in ("before", "after"):
        price = result[route]["per_merged_usd"]
        display = "unavailable" if price is None else f"${price:.6f}"
        lines.append(f"{route.capitalize()}: {display}")
    saving = result["saving"]
    display = "unavailable" if saving is None else f"{saving:.2%}"
    lines.append(f"Savings: {display}")
    return "\n".join(lines)
