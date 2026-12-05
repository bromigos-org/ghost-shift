"""Why a ticket waits, in one set of classes for every place that says it
(docs/sessions.md, "Why it waits").

The tick's "Ready tickets" line (planner `ready_held`), each card's
`held {class, words, who}` (agentlib/sessions.py `feed_events`, into the
session store) and the channel posts (agentlib/workposts.py) all classify a
wait here, from the planner's own wait kind and reason, so the line, the
card and the channel never say different things. Display only: no decision
reads it.

Standard library only.
"""

from __future__ import annotations

__all__ = ["READY_HELD", "CLASSES", "WHO", "classify", "who_of", "for_entry"]

# What held a ready ticket this tick, in the words of the tick's line on them
# (`ready_held`): its wait's kind, a `queued` wait split by its reason.
READY_HELD = {
    "working": "running already",
    "stuck": "stuck (VECTOR or a person decides)",
    "has-pr": "have a pull request open (it is the one that waits)",
    "blocked": "blocked on a question",
    "parked": "wait on another open item",
    "split": "wait for an earlier part of their split",
    "needs-split": "too large to start again (narrow or split them)",
    "size": "in the size check before their first start",
    "needs-file": "need a file opened first",
    "paused": "paused by an owner",
    "untrusted": "labelled by someone who may not start work",
    "ledger": "held: run records are missing",
    "queued-slots": "at the work-slot limit (max_parallel_work)",
    "queued-tick": "at the per-tick start limit (max_new_work_per_tick)",
    "queued-account": "no writer with room (Claude accounts, the GPT plan)",
    "queued-read": "a read to try again next tick",
    "needs-lane": "need what the shell lacks (another lane, CI or the lab's fix)",
    "unexplained": "not looked at this tick",
}
# A card's own words for the classes a ready ticket never has (it is past its start).
CARD_WORDS = {
    "for-builder": "for a builder: it needs a file no ghost may change",
    "review": "with the reviewers",
    "checks": "waiting for its checks",
    "merging": "merging",
    "other": "waiting",
}
CLASSES = tuple(READY_HELD) + tuple(CARD_WORDS)
# Who has it now: the ghost writing it, the reviewers, VECTOR (the ladder,
# its rulings, the size check), a founder, a builder, the system by itself
# (a free slot, an account's reset, its checks), or nobody.
WHO = ("ghost", "reviewer", "vector", "founder", "builder", "system", "nobody")
_WHO = {"working": "ghost", "stuck": "vector", "has-pr": "reviewer", "blocked": "vector", "parked": "system", "split": "system",
        "needs-split": "vector", "size": "vector", "needs-file": "vector", "for-builder": "builder", "paused": "founder", "untrusted": "founder",
        "ledger": "system", "queued-slots": "system", "queued-tick": "system", "queued-account": "system", "queued-read": "system", "needs-lane": "builder",
        "review": "reviewer", "checks": "system", "merging": "system", "unexplained": "system", "other": "nobody"}


def classify(kind, why, account_held: bool = False, keep_unknown: bool = False) -> str:
    """The class of one planner wait (`kind`, `why`), as the Ready tickets
    line counts it: a `queued` wait by its reason; a `parked` one that is
    not on its `waits-on:` lines is blocked on a question. A kind of no
    class is `other` (or itself, with `keep_unknown`, for the line)."""
    kind, why = str(kind or "other"), str(why or "")
    if kind == "queued":
        if account_held or "no Claude account" in why or "no writer" in why:
            return "queued-account"
        if "no free work slot" in why:
            return "queued-slots"
        if "max_new_work_per_tick" in why or "this tick already started" in why:
            return "queued-tick"
        return "queued-read"
    if kind == "parked" and not why.startswith("waits on:") and " waits on: " not in why:
        return "blocked"
    return kind if kind in CLASSES or keep_unknown else "other"


def who_of(cls: str) -> str:
    return _WHO.get(cls, "nobody")


def words_of(cls: str) -> str:
    return READY_HELD.get(cls) or CARD_WORDS.get(cls) or "waiting"


def for_entry(list_name: str, entry: dict) -> dict | None:
    """A feed entry's `held` (the status feed's lists, agentlib/feed.py):
    {class, words, who}, or None for what does not wait (proposed, done).
    A stop is a founder's when triage made it the owner's."""
    if list_name == "needs_person":
        cls = "blocked" if entry.get("kind") == "blocked" else "stuck"
        who = "founder" if entry.get("triage_lane") == "owner" else who_of(cls)
        return {"class": cls, "words": words_of(cls), "who": who}
    if list_name == "working":
        stage = entry.get("stage")
        cls = {"review": "review", "checks": "checks", "merging": "merging"}.get(stage, "working")
        return {"class": cls, "words": words_of(cls), "who": who_of(cls)}
    if list_name == "waiting":
        cls = classify(entry.get("kind"), entry.get("why"))
        return {"class": cls, "words": words_of(cls), "who": who_of(cls)}
    return None
