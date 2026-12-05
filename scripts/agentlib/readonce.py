"""Display reads that repeat a read the planner made answer from it.

The Plan step reads the organisation twice: the planner, to decide, and
after it the display reads (agentlib/feed.py `collect` for the status feed,
agentlib/shipments.py `collect` for the session store), which decide
nothing. Some of the display reads ask GitHub exactly what the planner asked
a minute before: a repository's closed pull requests (the planner's
`person_merges`), an issue's comments. `Remembered` wraps the GitHub client
for the whole step, keeps a copy of each answer to the reads in `READS`,
and, once `replay` is on (scripts/plan.py turns it on after the planner has
decided), answers the same read from that copy instead of asking again.

While the planner decides, nothing is replayed: every read the planner makes
goes to GitHub exactly as without this wrapper, so no decision can see
anything else (tests/test_display_reads.py).
"""

from __future__ import annotations

import copy

__all__ = ["Remembered", "READS"]

# Reads whose answer the display reads may take from the planner's. Each is
# a pure read of one thing, called with the same arguments by both.
READS = ("closed_pulls", "comments", "issue", "repo")


class Remembered:
    def __init__(self, gh):
        self._gh = gh
        self._answers: dict = {}
        self.replay = False
        # Reads answered from memory, for the step's log.
        self.replayed = 0

    def __getattr__(self, name):
        attr = getattr(self._gh, name)
        if name not in READS or not callable(attr):
            return attr

        def read(*args, **kwargs):
            key = (name, args, tuple(sorted(kwargs.items())))
            if self.replay and key in self._answers:
                self.replayed += 1
                return copy.deepcopy(self._answers[key])
            answer = attr(*args, **kwargs)
            self._answers[key] = copy.deepcopy(answer)
            return answer
        return read
