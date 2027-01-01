"""A fair paired test for a scout's experiment (ticket 4236; docs/schedules.md,
"The paired test").

The experiments job keeps a reviewer rule when it gets more of its set right
than today's rubric (agentlib/experiments.py `decide`). On a handful of
replay cases that rewards luck: Onus (arXiv 2612.21080, 2026-12-13) found
best-score selection kept pure noise in 30-58% of comparisons, and most
reported gains rested on fewer than 6 cases where the two prompts disagreed.

This module reads what a paired test needs from the counts the job already
records for each experiment (the ledger line's `four`: how many replayed
cases both prompts got right, only today's, only the change, neither) and
says what the stricter rule would do:

1. at least MIN_DIFFERING replay cases where one prompt was right and the
   other wrong (`today` + `change`);
2. an exact one-sided sign test on those cases, change better, p < ALPHA,
   on the experiment's own set, fixed in its ticket before the run;
3. no significant loss on the other cases: the same test the other way
   round, today better, is not below ALPHA.

It reports and decides nothing: the job's keep or drop stays
experiments.decide's. Standard library only; no network.
"""

from __future__ import annotations

from math import comb

__all__ = ["MIN_DIFFERING", "ALPHA", "sign_p", "differing", "four_of", "basis", "judge", "from_scores", "rescore", "digest_line"]

MIN_DIFFERING = 6
ALPHA = 0.05
_KEYS = ("both", "today", "change", "neither")


def sign_p(wins: int, losses: int) -> float:
    """The exact one-sided sign test: the chance of `wins` or more of
    wins + losses fair coin flips. 1.0 when nothing differed."""
    wins, losses = int(wins), int(losses)
    if wins < 0 or losses < 0:
        raise ValueError("a count below zero")
    n = wins + losses
    if n == 0:
        return 1.0
    return min(1.0, sum(comb(n, k) for k in range(wins, n + 1)) / 2 ** n)


def four_of(value) -> dict | None:
    """Counts of the shape the job records ({both, today, change, neither},
    each a whole number from 0), or None for anything else."""
    if not isinstance(value, dict) or set(value) != set(_KEYS):
        return None
    if not all(isinstance(value[k], int) and not isinstance(value[k], bool) and 0 <= value[k] < 10 ** 6 for k in _KEYS):
        return None
    return {k: value[k] for k in _KEYS}


def differing(four: dict) -> int:
    """The cases where the two prompts did not both get it right or both
    get it wrong."""
    return four["today"] + four["change"]


def basis(numbers: dict) -> tuple[str, dict | None, dict | None]:
    """(what the test is on, the own set's counts, the other cases' counts)
    from an experiment's numbers. `paired` ({own, other}) is the own set
    split out, which the job records once the ready patch for
    scripts/replay.py is landed; before that only `four`, over
    every replayed case; before 2026-12-22 neither ("scores")."""
    numbers = numbers if isinstance(numbers, dict) else {}
    paired = numbers.get("paired")
    if isinstance(paired, dict) and four_of(paired.get("own")) is not None:
        return "own set", four_of(paired["own"]), four_of(paired.get("other"))
    if four_of(numbers.get("four")) is not None:
        return "all replayed cases", four_of(numbers["four"]), None
    return "scores", None, None


def judge(own: dict, other: dict | None = None) -> dict:
    """The three gates on the own set's counts (and the other cases', when
    known): {differing, p, outcome: keep | drop, why}."""
    n, p = differing(own), sign_p(own["change"], own["today"])
    result = {"differing": n, "p": p, "gained": own["change"], "lost": own["today"]}
    if n < MIN_DIFFERING:
        return {**result, "outcome": "drop", "why": f"only {n} case(s) differ, fewer than {MIN_DIFFERING}"}
    if p >= ALPHA:
        return {**result, "outcome": "drop", "why": f"the sign test gives p = {p:.4f}, not below {ALPHA} ({own['change']} gained, {own['today']} lost)"}
    if other is not None:
        loss_p = sign_p(other["today"], other["change"])
        result["other_p"] = loss_p
        if loss_p < ALPHA:
            return {**result, "outcome": "drop", "why": f"it loses significantly on the other cases (p = {loss_p:.4f}: {other['today']} lost, {other['change']} gained)"}
    return {**result, "outcome": "keep", "why": f"{n} cases differ and the sign test gives p = {p:.4f} ({own['change']} gained, {own['today']} lost)"}


def from_scores(numbers: dict) -> dict | None:
    """For a line with only the two scores (no paired counts): every split
    of the cases into gains and losses those scores allow is judged; the
    outcome is keep or drop only when all agree, else "can't tell". The
    differing count and p-value given are those of the fewest differing
    cases the scores allow. None when the scores cannot be read."""
    numbers = numbers if isinstance(numbers, dict) else {}
    today, change, cases = numbers.get("today"), numbers.get("change"), numbers.get("cases")
    try:
        before, after, answered = int(today["right"]), int(change["right"]), int(change["answered"])
    except (TypeError, KeyError, ValueError):
        return None
    if isinstance(cases, int) and not isinstance(cases, bool):
        answered = min(answered, cases)
    if min(before, after, answered) < 0 or max(before, after) > answered:
        return None
    lead = after - before
    splits = []
    for lost in range(0, answered + 1):
        gained = lost + lead
        if gained < 0 or gained + lost > answered or gained > after or lost > before:
            continue
        splits.append(judge({"both": before - lost, "today": lost, "change": gained, "neither": answered - before - gained}))
    if not splits:
        return None
    outcomes = {s["outcome"] for s in splits}
    fewest = splits[0]
    if len(outcomes) == 1:
        return {**fewest, "why": fewest["why"] + " (from its scores: every split of the cases they allow agrees)"}
    return {**fewest, "outcome": "can't tell", "why": (f"its line has no paired counts, and its scores ({before} against {after} of {answered}) "
                                                       "allow splits the rule would keep and splits it would drop")}


def rescore(numbers: dict) -> dict:
    """What the paired test says of an experiment's recorded numbers:
    {basis, differing, p, outcome: keep | drop | can't tell, why}."""
    kind, own, other = basis(numbers)
    if own is not None:
        return {"basis": kind, **judge(own, other)}
    found = from_scores(numbers)
    if found is None:
        return {"basis": kind, "differing": None, "p": None, "outcome": "can't tell", "why": "its numbers cannot be read"}
    return {"basis": kind, **found}


def digest_line(numbers: dict) -> str:
    """The line under an experiment's scorecard in the job's digest."""
    found = rescore(numbers)
    if found["differing"] is None:
        return "**Paired test:** not computed: " + found["why"] + "."
    words = {"keep": "would keep it", "drop": "would drop it", "can't tell": "can't tell"}[found["outcome"]]
    return (f"**Paired test** (on {found['basis']}): {found['differing']} differing case(s), p = {found['p']:.4f}; "
            f"the stricter rule {words}: {found['why']}.")
