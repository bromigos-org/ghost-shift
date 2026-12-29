"""Whose turn it is among Plan's steps after the starts, when a round is too
short for all of them (docs/how-it-works.md, "When Plan runs long").

The steps run in one fixed order, and until 2026-12-23 one was left out when
Plan had run PLAN_SOFT_SECONDS as its place came. So the same ones were left
out every time: from 08:14 to 10:34 PT that day the last eight in 8 to 11 rounds
one after the other, though all eight together take about 25 seconds and the
trackers' step before them 80 to 100.

Now a step gives way to the later ones that have waited longer than it has,
when it and they don't all fit (one of a second or less never does); and one that has waited may start past the
soft line, as long as it is done, by what it usually takes, with room for the
report before PLAN_STEPS_SECONDS (scripts/plan.py). The order never changes: some steps read what
an earlier one decided.

What each round ran, and how long each step took, is in the Plan cost ledger
that Plan reads for its pace anyway. Not known: every step as before.
"""

from __future__ import annotations

from datetime import datetime, timedelta

__all__ = ["STEPS", "INSIDE", "Turns", "of_lines"]

# The steps that may be left out, in the order `_Planner.run` asks for them.
STEPS = ("split", "handle_comparison", "follow_shipping", "handle_tickets", "handle_choices", "ghost_tickets", "handle_ghost_messages",
         "handle_tracker_items", "handle_pile", "handle_admin_proposals", "handle_acts", "handle_keep", "close_mirrors", "handle_unstick",
         "person_merges")
# Phases timed apart that run inside a step: they are part of what it takes.
INSIDE = {"handle_tickets": ("groom", "handle_finding_copies", "decide_words", "decide_facts")}
# What comes after the steps in every round.
AFTER = ("report", "facts")
# How many of its last runs say what a step takes (the longest of them), and what one takes that no known round ran.
RUNS = 5
UNKNOWN_SECONDS = 30.0
# Kept free before that line, beside what the report and the feed's reads usually take.
SPARE_SECONDS = 50.0
# The Lead's list of stopped work, which VECTOR's asks wait for too: left out in this many rounds one after the other, it goes
# before every other step in the next, also one that waited as long or longer.
FIRST, FIRST_AFTER = "handle_unstick", 2
# A step that takes no longer than this gives way to none (eight of them do on 2026-12-23).
QUICK_SECONDS = 1.0


class Turns:
    """`rounds`: the last whole Plans, newest first, each {phase: seconds}; `times`: when each was. `hard`: the line
    they are all to be done by, the report too, in seconds from Plan's start (scripts/plan.py PLAN_STEPS_SECONDS)."""

    def __init__(self, rounds: list, hard: float, times: list | None = None):
        self.rounds, self.hard, self.times = list(rounds), float(hard), list(times or [])

    def waited(self, name: str) -> int:
        """In how many of the last rounds, one after the other, this step did not run."""
        for count, found in enumerate(self.rounds):
            if name in found:
                return count
        return len(self.rounds)

    def since(self, name: str, now: datetime) -> timedelta:
        """How long ago a known round ran it: at least as long as the oldest one is ago when none did, nothing when none is known."""
        ran = [at for at, found in zip(self.times, self.rounds) if name in found]
        return now - (ran[0] if ran else min(self.times)) if self.times else timedelta(0)

    def usual(self, name: str) -> float:
        """What it took at most in its last RUNS runs."""
        took = [sum(found.get(part, 0.0) for part in (name, *INSIDE.get(name, ()))) for found in self.rounds if name in found]
        return max(took[:RUNS]) if took else UNKNOWN_SECONDS

    def end(self) -> float:
        """By when the last step must be done."""
        return self.hard - SPARE_SECONDS - sum(self.usual(name) for name in AFTER)

    def say(self, name: str, elapsed: float) -> bool | None:
        """True: it runs, also past the soft line. False: it gives way. None: nothing here decides, the soft line does."""
        if not self.rounds or name not in STEPS:
            return None
        waited, needs = self.waited(name), self.usual(name)
        if needs <= QUICK_SECONDS and elapsed + needs <= self.end():
            return True
        longer = [later for later in STEPS[STEPS.index(name) + 1:] if self.waited(later) > waited or later == FIRST and self.waited(later) >= FIRST_AFTER]
        if longer and elapsed + needs + sum(self.usual(later) for later in longer) > self.end():
            return False
        if waited and elapsed + needs <= self.end():
            return True
        return None


def of_lines(lines: list, hard: float) -> Turns:
    """From the Plan cost ledger's lines (plancost.py `entries`): the whole Plans alone, a round that yielded or failed ran no step."""
    whole = [e for e in lines if e.get("outcome") == "ok" and not e.get("yielded") and "start_new_work" in (e.get("phases") or {})]
    whole.sort(key=lambda e: e["at"], reverse=True)
    return Turns([{name: row[0] for name, row in e["phases"].items()} for e in whole], hard, [e["at"] for e in whole])
