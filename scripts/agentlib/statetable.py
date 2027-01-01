"""Every state a piece of work can wait in, with its owner and its timeout
(docs/how-it-works.md, "Every state has an owner and a timeout").

The rule, decided 2026-12-09 after an audit found tickets held for 6 to 7
days in states nobody owned and nothing timed out (parked, split,
needs-split, owner-ask), 528 of the system's own Plane proposals waiting on
"the system" and 304 digests open in the control repository:

1. Every state has an owner that acts on it: a ghost, the reviewers, VECTOR
   (the lead), the system by itself, a builder, the coordinator or a
   founder. Never "nobody".
2. Every state has a finite timeout, at most `MAX_TIMEOUT_HOURS`.
3. Every state says what happens when its timeout passes (`ON_TIMEOUT`).
   A timeout moves the state to someone else: a state a founder owns ends
   in VECTOR's decision (the default), an expiry, a start or a retry, never
   in another wait on a person; VECTOR's own states time out to the
   coordinator (the system is short of something), and the coordinator's
   to VECTOR.

`tests/test_statetable.py` holds the table to every state the code can
put work in: each wait kind of the planner and its size check, each class
of agentlib/held.py, each reason grooming holds a tracker item for
(agentlib/groom.py `REASON_WORDS`), each lane label (agentlib/triage.py),
and the tracker and issue states below. A new state without a row fails
the test.

The shift doctor reads the table (agentlib/doctor.py `check_held_too_long`)
and files what sits in a state past its timeout. Nothing in the planner
decides from it: the planner's own movers (the ladder, unstick, the size
check) act sooner; the table is the promise they are held to.

Standard library only.
"""

from __future__ import annotations

from typing import NamedTuple

__all__ = ["State", "OWNERS", "ON_TIMEOUT", "MAX_TIMEOUT_HOURS", "PEOPLE", "TICKET", "GROOM", "LANES", "TRACKER", "ISSUE", "ALL", "of_class", "of_groom"]


class State(NamedTuple):
    owner: str          # who acts on it (OWNERS)
    hours: float        # how long it may sit there
    on_timeout: str     # what then (ON_TIMEOUT)
    exit: str           # how it leaves the state in the normal case, in plain words


OWNERS = ("ghost", "reviewer", "vector", "system", "builder", "coordinator", "founder")
# The people: a state a founder owns must time out into the system's or
# VECTOR's hands, never into another wait on a person.
PEOPLE = ("founder",)
ON_TIMEOUT = {
    "retry": "the system tries again by itself (a stale run's label cleared, a read repeated)",
    "start": "it starts as it is (whole, unsplit)",
    "vector": "VECTOR decides it (its unstick moves, its triage, a founder question's default)",
    "coordinator": "a ticket on the coordinator's lane: the system itself is short of something",
    "expire": "it is closed or cancelled with a comment that says why and how to bring it back",
}
MAX_TIMEOUT_HOURS = 14 * 24

# A ticket on GitHub: the planner's wait kinds and the classes held.py makes of them.
TICKET = {
    "working": State("ghost", 3, "retry", "the run ends: a pull request, a stop or a refund"),
    "review": State("reviewer", 3, "retry", "the gate's verdict is in the Reviews ledger"),
    "checks": State("system", 6, "coordinator", "the pull request's checks finish"),
    "merging": State("system", 2, "coordinator", "the merge (or the merge queue) lands it"),
    "merge": State("system", 6, "coordinator", "approved and green: the tick merges it"),
    "has-pr": State("reviewer", 48, "coordinator", "its pull request merges or closes"),
    "lab-pr": State("system", 3, "coordinator", "the lab merge queue opens its lab PR and ships one pull request (docs/merge-queue.md)"),
    "queued-slots": State("system", 2, "coordinator", "a work slot frees up"),
    "queued-tick": State("system", 1, "coordinator", "the next tick starts its share"),
    "queued-account": State("system", 6, "coordinator", "a Claude window or the GPT plan resets, or the lab's model takes it"),
    "queued-read": State("system", 1, "retry", "the next tick reads it again"),
    "queued-infra": State("system", 1, "retry", "the hold lifts at its time, at GitHub's reset, or when a run on the path ends well (agentlib/infrahold.py)"),
    "queued-forge": State("system", 72, "coordinator", "its workflow is on the forge and business.yml `forge_runs` lists its kind (agentlib/forgestarts.py)"),
    "queued": State("system", 2, "coordinator", "a slot, a writer or the next tick"),
    "stuck": State("vector", 24, "coordinator", "the hand-off ladder: again, the other writer, VECTOR narrows or drops, a builder"),
    "blocked": State("vector", 6, "coordinator", "VECTOR or a person answers its question; the start is refunded"),
    "parked": State("system", 72, "vector", "its waits-on lines hold"),
    "split": State("system", 48, "vector", "the earlier part of its split closes"),
    "needs-split": State("vector", 24, "coordinator", "VECTOR narrows or splits its text"),
    "size": State("vector", 1, "start", "the size check says whole, split or narrow"),
    "needs-file": State("vector", 24, "coordinator", "VECTOR opens the file (Grants ledger) or a person's agent-may-edit line"),
    "cannot-pass": State("vector", 24, "coordinator", "VECTOR narrows or closes it (agentlib/preflight.py), or a person's agent-preflight: start line"),
    "base-red": State("system", 12, "coordinator", "its default branch's checks are green again; then it starts by itself"),
    "for-builder": State("builder", 72, "coordinator", "a builder's pull request closes it"),
    "needs-lane": State("builder", 72, "coordinator", "the lab gets the lane, tool or device it needs"),
    "job-labels": State("vector", 72, "coordinator", "VECTOR sets the label itself, or leaves it: what a job did to it counts for nothing"),
    "public-words": State("builder", 72, "coordinator", "the coordinator reads the words, or hands them to a builder"),
    "not-told": State("system", 72, "coordinator", "VECTOR says it still asks for the same, or someone who may start it reads it as it is now, then takes the ready label off and puts it on again"),
    "engine-pin": State("system", 72, "coordinator", "the pin bot rolls an engine image that contains the change it needs"),
    "lab-live": State("system", 72, "coordinator", "the lab runs the change it needs"),
    "lab-gone": State("builder", 24, "coordinator", "its \"Needs\" line names the change that brings it, or goes"),
    "vector-pin": State("vector", 24, "coordinator", "VECTOR reads the new head and pins it (`queue_pr` with `sha`)"),
    "paused": State("founder", 14 * 24, "vector", "the owner resumes it"),
    "untrusted": State("founder", 72, "expire", "someone in allowed_actors re-applies the ready label"),
    "ledger": State("system", 2, "coordinator", "the Runs ledger is readable again"),
    "scope": State("system", 6, "coordinator", "its acceptance scope is read or reconciled"),
    "experiment": State("system", 48, "expire", "the replay suite scores it"),
    "trial": State("founder", 14 * 24, "expire", "a person's model: label"),
    # A ticket that carries an outside lane's label and the start label (agentlib/outsidelane.py): never a ghost's start.
    "outside": State("founder", 24, "vector", "a person takes the outside lane's label or the start label off"),
    "owner-ask": State("vector", 24, "coordinator", "an owner's ask is filed and started"),
    "ignored": State("system", 14 * 24, "expire", "noise: left alone"),
    "unexplained": State("system", 1, "coordinator", "the next tick looks at it"),
    "other": State("system", 1, "coordinator", "a class is given to it"),
}

# A tracker item that grooming holds (agentlib/groom.py REASON_WORDS).
GROOM = {
    "system": State("vector", 72, "expire", "VECTOR's triage accepts it (it is groomed) or declines it (cancelled)"),
    "system-guard": State("builder", 7 * 24, "expire", "a builder or a person takes it"),
    "system-cap": State("system", 24, "start", "the next day's allowance (retired 2026-12-09: no day's cap of our own)"),
    "fill-cap": State("system", 1, "start", "the next tick fills the next free writers (groom.fill)"),
    "lane": State("vector", 48, "coordinator", "the lane's owner decides it"),
    # A restarted broker reads what fires within a minute (broker/labalerts.py AlertsAtStart), or after 15 minutes
    # goes on with its saved state: the next tick decides; an hour still not known is VECTOR's to look at.
    "alarm-unknown": State("system", 1, "vector", "the next tick, once the broker has read what fires"),
    "alarm-tried": State("vector", 72, "coordinator", "VECTOR says what is done differently, or closes it"),
    "assigned": State("vector", 7 * 24, "coordinator", "whoever has it moves it"),
    "idle-ghost": State("system", 24, "vector", "the tick takes the ghost off it (groom.free_idle), and it is groomed"),
    "started": State("ghost", 72, "retry", "its issue's run ends; a stale one goes back to Todo"),
    "moved": State("system", 14 * 24, "vector", "the items its work moved to close"),
    "copy-closed": State("vector", 1, "coordinator", "it goes on the lead's list the same tick"),
    "no-text": State("system", 1, "retry", "the next tick reads its text"),
    "blockers-unread": State("system", 1, "retry", "the next tick reads what blocks it first"),
    "no-repo": State("vector", 24, "coordinator", "the lead names the repository, by code (guess_repo) or by reading it"),
    "repo-ambiguous": State("vector", 24, "coordinator", "the lead splits it, one part per repository"),
    "repo-not-ghosts": State("builder", 7 * 24, "expire", "a builder takes it"),
    "repo-public": State("vector", 72, "coordinator", "a public issue is drafted within the day's allowance"),
    "repo-always-ask": State("vector", 48, "coordinator", "the lead asks and is answered"),
    "style": State("vector", 24, "coordinator", "the lead restructures it to the ticket standard"),
    "no-done": State("vector", 24, "coordinator", "VECTOR's wording service writes its Done when"),
    "owner": State("founder", 72, "vector", "the owner decides; past the timeout VECTOR takes the default"),
    "yes-first": State("vector", 24, "expire", "the lead says yes or no; one it is not sure of is the owner's"),
    "not-ghost": State("vector", 24, "expire", "the lead reads whether a ghost can do it now"),
    "waits-on": State("system", 7 * 24, "vector", "its waits-on lines hold"),
    "permission": State("system", 14 * 24, "vector", "the ghosts' app gets the GitHub permission for workflow files"),
    "closed-file": State("system", 14 * 24, "vector", "a person's own line opens the file (controlpaths.person_opens, asked every tick)"),
    "handoff-over": State("system", 1, "expire", "closed with the ticket it was handed off from"),
    "open-parts": State("system", 7 * 24, "vector", "its sub-items close"),
    "pipeline": State("system", 7 * 24, "vector", "the earlier items of its project close"),
    "parts-wait": State("vector", 24, "coordinator", "the lead names its repository, or files its parts, one per repository"),
    "split": State("system", 7 * 24, "expire", "its parts close, and it closes with them"),
    "writers": State("founder", 7 * 24, "expire", "a member rewrites it"),
    "depends": State("system", 7 * 24, "vector", "the item it waits on closes"),
    "too-long": State("vector", 24, "coordinator", "the lead narrows it"),
    "done": State("system", 1, "expire", "closed: a merged pull request finishes it"),
    "done-unlisted": State("system", 1, "expire", "closed by its reference"),
    "review": State("reviewer", 72, "coordinator", "its pull request merges"),
    "part": State("ghost", 7 * 24, "vector", "the rest of it is filed or it closes"),
    "public-private-term": State("vector", 72, "coordinator", "its text is made public-safe"),
    "waits-for-room": State("system", 24, "coordinator", "a free place opens"),
    "repo-full": State("system", 7 * 24, "coordinator", "what holds its repository's ready tickets ends (workorder.beyond_places)"),
    "private-reading": State("vector", 14 * 24, "coordinator", "the lead's ticket in general words goes public in its place; it stays open, whatever its age"),
    "private-subject": State("vector", 24, "expire", "the lead names a private repository for it, or closes it"),
    "not-yet": State("founder", 14 * 24, "expire", "its text says it can start"),
    "not-now": State("founder", 14 * 24, "vector", "a founder takes the label `not-now` off"),
    "lab-art": State("vector", 24, "expire", "the lead splits it: the lab's art job, and the change that uses its files"),
    "public-words": State("vector", 24, "expire", "the lead reads the words; what it is not sure of is the owner's to say"),
    "public-proposed": State("coordinator", 48, "vector", "the coordinator reads the draft"),
    "other-repo": State("vector", 24, "expire", "sent back to its filer"),
    "builder": State("vector", 24, "expire", "the lead reads whether its text still holds"),
}

# The lane labels (agentlib/triage.py LABELS), on Plane items and GitHub issues.
LANES = {
    "queued": State("system", 24, "coordinator", "a free place: grooming promotes it"),
    "for:lead": State("vector", 24, "coordinator", "VECTOR's triage accepts or declines it"),
    "for:coordinator": State("system", 24, "vector", "the next tick reads it again: the ghosts', the owner's or the lead's (what waits on a file is parked)"),
    "needs-owner": State("founder", 72, "vector", "a founder question is answered; past it VECTOR takes the default"),
    "moved": State("system", 14 * 24, "expire", "an intake copy kept after its proposal moved"),
}

# A tracker item's state (business.yml tickets.plane.states), as the follow-back moves it.
TRACKER = {
    "Backlog": State("vector", 14 * 24, "expire", "grooming promotes it, or it is cancelled as stale"),
    "Todo": State("vector", 7 * 24, "coordinator", "grooming promotes it"),
    "In Progress": State("ghost", 72, "retry", "a pull request (In Review); a stale one goes back to Todo"),
    "In Review": State("reviewer", 72, "coordinator", "its pull request merges (Shipping)"),
    "Shipping": State("system", 24, "coordinator", "its change is live where its release flow puts it (Live)"),
}

# A GitHub issue that is not a ticket for a ghost yet.
ISSUE = {
    "digest": State("system", 7 * 24, "expire", "read by the jobs that read digests; closed by the next one or by the follow-up keeper"),
    "proposal": State("vector", 14 * 24, "expire", "the ready label (a person, VECTOR's triage, auto_start)"),
    "doctor-finding": State("coordinator", 7 * 24, "expire", "its finding clears"),
}

ALL = {**{f"ticket:{k}": v for k, v in TICKET.items()}, **{f"groom:{k}": v for k, v in GROOM.items()},
       **{f"lane:{k}": v for k, v in LANES.items()}, **{f"tracker:{k}": v for k, v in TRACKER.items()},
       **{f"issue:{k}": v for k, v in ISSUE.items()}}


def of_class(cls: str) -> State:
    """The row of a ticket's held class (agentlib/held.py) or wait kind; a
    class of no row is `other`."""
    return TICKET.get(str(cls or ""), TICKET["other"])


def of_groom(reason: str) -> State | None:
    return GROOM.get(str(reason or ""))
