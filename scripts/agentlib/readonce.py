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
anything else (tests/test_display_reads.py). One exception, ONCE_READS: who
wrote an issue and its comments (`issue_trust`) is read once a Plan and
answered from memory after that, while deciding too. The reviewer guard, the
scope anchor, the trackers and the grants each ask it of the same tickets
(2026-12-12: 94 GraphQL calls a Plan, about a seventh of them all), and Plan
writes nothing, so the second answer a few seconds later is the first. The
control repository's list of state issues (`state_list`) likewise: every
ledger and several checks ask it (2026-12-13: 66 of a Plan's 600 calls).
The same holds for an issue, its comments, its label events and its edit
history, and a repository's closed pull requests: several checks ask each of
the same tickets in one Plan (2026-12-14, one tick: closed pull requests by
`person_merges` and `handle_tickets` for each tracker; comments by `tail`,
`stop_words`, `lane_hold` and `stop_comment`; the issue by `verdict_scope`
and unstick). Act checks again what it acts on (the task's fingerprint
before a start, the head before a merge), so a Plan's answers being a few
minutes old is what Act already allows for. A read that fails is not
remembered: the next one asks again.
"""

from __future__ import annotations

import copy

__all__ = ["Remembered", "READS", "ONCE_READS"]

# Reads whose answer the display reads may take from the planner's. Each is
# a pure read of one thing, called with the same arguments by both.
READS = ("closed_pulls", "comments", "issue", "repo")
# Reads answered from memory the whole Plan, deciding included (above).
ONCE_READS = ("issue_trust", "state_list", "closed_pulls", "comments", "issue", "issue_events", "issue_edits")


class Remembered:
    def __init__(self, gh):
        self._gh = gh
        self._answers: dict = {}
        self.replay = False
        # Reads answered from memory, for the step's log.
        self.replayed = 0

    def __getattr__(self, name):
        attr = getattr(self._gh, name)
        if name == "fresh_issue" and callable(attr):
            return lambda *args, **kwargs: self._fresh(attr, args, kwargs)
        if name not in READS + ONCE_READS or not callable(attr):
            return attr

        def read(*args, **kwargs):
            key = (name, args, tuple(sorted(kwargs.items())))
            if (self.replay or name in ONCE_READS) and key in self._answers:
                self.replayed += 1
                return copy.deepcopy(self._answers[key])
            answer = attr(*args, **kwargs)
            self._answers[key] = copy.deepcopy(answer)
            if name == "issue":
                self._forget(("issue_trust", "issue_edits"), args, kwargs)     # who wrote and edited another text is asked again
            return answer
        return read

    def _fresh(self, read, args, kwargs):
        """The ticket as it is now. What was remembered of it goes first, so a read that fails leaves none of it to stand on."""
        self._forget(("issue", "issue_events", "issue_trust", "issue_edits"), args, kwargs)
        answer = read(*args, **kwargs)
        self._answers[("issue", args, tuple(sorted(kwargs.items())))] = copy.deepcopy(answer)
        return answer

    def _forget(self, reads: tuple, args: tuple, kwargs: dict) -> None:
        """What these reads said of the ticket that a call names, however either of them named it."""
        for key in [k for k in self._answers if k[0] in reads and self._ticket(k[1], dict(k[2])) == self._ticket(args, kwargs)]:
            del self._answers[key]

    @staticmethod
    def _ticket(args: tuple, kwargs: dict) -> tuple:
        return (*args[:3], *(kwargs.get(name) for name in ("owner", "repo", "number")[len(args[:3]):]))
