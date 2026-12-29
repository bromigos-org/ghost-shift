"""The paired sign test for a scored experiment (control#5493).

The experiments job (agentlib/experiments.py) replays the same cases with
today's prompt and with a change. Each case where the two answers differ
is a pair the change won (it got the case right and today's prompt did
not) or lost; a case both get the same is a tie and says nothing. Raw
score alone lets luck through: a published study (arXiv 2612.21080) found
that keeping the best scorer passed pure noise in 30% of single
comparisons. The sign test asks how likely at least this many wins would
be if the change were no better than a coin flip on every differing pair.

`sign_test(wins, losses)` returns the counts, the differing-pair count and
that one-sided p-value, P(X >= wins) for X ~ Binomial(wins + losses, 1/2),
computed exactly in integers and divided once. With no differing pair the
p-value is 1.0: nothing is shown. Deciding what is "proven" (an alpha and a
minimum number of differing pairs) is the caller's: 5 wins out of 5 already
gives p = 1/32.

Standard library only.
"""

from __future__ import annotations

from fractions import Fraction
from math import comb

__all__ = ["sign_test"]


def _count(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be a whole number of pairs, not {type(value).__name__}")
    if value < 0:
        raise ValueError(f"{name} must not be negative, got {value}")
    return value


def sign_test(wins: int, losses: int) -> dict:
    """{wins, losses, differing, p_value}: the one-sided binomial tail of at
    least `wins` successes in `wins + losses` fair coin flips."""
    wins, losses = _count("wins", wins), _count("losses", losses)
    differing = wins + losses
    hits = sum(comb(differing, k) for k in range(wins, differing + 1))
    return {"wins": wins, "losses": losses, "differing": differing,
            "p_value": float(Fraction(hits, 2 ** differing))}
