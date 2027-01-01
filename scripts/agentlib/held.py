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

from . import failcause

__all__ = ["READY_HELD", "CLASSES", "WHO", "classify", "who_of", "words_of", "for_allowance", "for_entry", "held_pulls"]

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
    "cannot-pass": "cannot pass as written (VECTOR narrows or closes them)",
    "base-red": "wait for their default branch's checks to be green",
    "paused": "paused by an owner",
    "untrusted": "labelled by someone who may not start work",
    "outside": "an outside lane's too (a person takes one label off)",
    "ledger": "held: run records are missing",
    "queued-slots": "at the work-slot limit (max_parallel_work), or with every sandbox taken",
    "queued-tick": "at the per-tick start limit (max_new_work_per_tick)",
    "queued-account": "no writer with room (Claude accounts, the GPT plan)",
    "queued-read": "a read to try again next tick",
    "queued-infra": "a path the infrastructure broke is held (the plan's infra_holds)",
    "queued-forge": "not on the forge yet (business.yml forge_runs)",
    "needs-lane": "need what the shell lacks (another lane, CI or the lab's fix)",
    "public-words": "a promise, a price or legal words on a public page: the coordinator reads them first",
    "not-told": "changed or labelled on the lab forge while nobody was told how the text read",
    "unexplained": "not looked at this tick",
}
# `queued-infra`'s own words when the hold is GitHub's allowance: nothing is broken and it comes back by itself. Words
# only, no class of their own: a session store refuses an event with a class it does not know.
ALLOWANCE_WORDS = "wait for GitHub's allowance (it comes back by the hour; the plan's infra_holds)"
# A card's own words for the classes a ready ticket never has (it is past its start).
CARD_WORDS = {
    "for-builder": "for a builder: it needs a file a ghost cannot open",
    "job-labels": "a job changed its labels on the forge, which doesn't count",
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
        "needs-split": "vector", "size": "vector", "needs-file": "vector", "cannot-pass": "vector", "base-red": "system", "for-builder": "builder", "job-labels": "vector", "paused": "founder", "untrusted": "founder", "outside": "founder",
        "ledger": "system", "queued-slots": "system", "queued-tick": "system", "queued-account": "system", "queued-read": "system", "queued-infra": "system", "queued-forge": "system", "needs-lane": "builder", "public-words": "builder", "lab-pr": "system", "not-told": "system",
        "review": "reviewer", "checks": "system", "merging": "system", "unexplained": "system", "other": "nobody"}


def classify(kind, why, account_held: bool = False, keep_unknown: bool = False) -> str:
    """The class of one planner wait (`kind`, `why`), as the Ready tickets
    line counts it: a `queued` wait by its reason; a `parked` one that is
    not on its `waits-on:` lines is blocked on a question. A kind of no
    class is `other` (or itself, with `keep_unknown`, for the line)."""
    kind, why = str(kind or "other"), str(why or "")
    if kind == "queued":
        if "not on the forge yet" in why:        # forgestarts.py HELD
            return "queued-forge"
        if account_held or "no Claude account" in why or "no writer" in why:
            return "queued-account"
        if "no free work slot" in why or "every sandbox it may use is taken" in why or "every place on the lab's forge may be taken" in why:
            return "queued-slots"
        if "max_new_work_per_tick" in why or "this tick already started" in why:
            return "queued-tick"
        if why.startswith("held: "):
            # An infrastructure hold (agentlib/infrahold.py `words`): until 2026-12-14 counted as
            # "a read to try again next tick", which hid 32 tickets held on GitHub's allowance.
            return "queued-infra"
        return "queued-read"
    if kind == "parked" and not why.startswith("waits on:") and " waits on: " not in why:
        return "blocked"
    return kind if kind in CLASSES or keep_unknown else "other"


def who_of(cls: str) -> str:
    return _WHO.get(cls, "nobody")


def for_allowance(why) -> bool:
    """Whether a wait's reason is the hold on GitHub's allowance (agentlib/infrahold.py `words`)."""
    return str(why or "").startswith(f"held: {failcause.words('github_allowance')}")


def words_of(cls: str, why="") -> str:
    if cls == "queued-infra" and for_allowance(why):
        return ALLOWANCE_WORDS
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
        return {"class": cls, "words": words_of(cls, entry.get("why")), "who": who_of(cls)}
    if list_name == "proposed" and entry.get("not_yet"):
        # A split parent waits on its parts (feed.py `proposed`): held, with
        # the split's timeout (agentlib/statetable.py), never "not waiting".
        cls = "split"
        return {"class": cls, "words": words_of(cls), "who": who_of(cls)}
    return None


# A held pull request's reason in a few words, for the daily report's one line per reason.
_GATE, _QUEUED = "(the coordinator's gate)", ("in the merge queue at ", "GitHub is still working out")
PULL_WORDS = {"stuck": "stopped, VECTOR moves it on", "for-builder": "a builder has it", "parked": "waits on another item",
              "scope": "its acceptance scope could not be read", "ledger": "its run records are missing", "engine-pin": "waits for the lab's engine pin",
              "lab-live": "waits until the lab runs a change", "lab-gone": "waits for a lab change that won't come",
              "vector-pin": "waits until VECTOR reads its new commit",
              "ignored": "not a pull request the system may take"}


def _pull_words(wait: dict | None) -> str:
    if wait is None:
        return "the tick said nothing of it"
    kind, why = wait.get("kind"), str(wait.get("why") or "")
    if kind == "merge" and _GATE in why:
        return "approved, a person merges it"
    if kind == "blocked":
        return "its ticket was blocked and that is not settled"
    return PULL_WORDS.get(str(kind)) or " ".join(why.split())[:80] or str(kind)


def held_pulls(plan: dict) -> list[dict]:
    """Every open pull request of the agents that this plan neither moved nor
    left to a run, its checks or the merge queue: {ref, words, since}, the
    longest first. `since` is when it began to wait where the planner read
    that, else its last change. From the plan alone: no read of its own."""
    status = plan.get("status") if isinstance(plan.get("status"), dict) else {}
    waits: dict = {}
    for wait in plan.get("waiting") or []:
        if isinstance(wait, dict):
            waits.setdefault((wait.get("repo"), wait.get("number")), wait)
    acted = {(a.get("repo"), a.get("pr") or a.get("number")) for a in plan.get("actions") or [] if isinstance(a, dict)}
    out = []
    for item in status.get("items") or []:
        if not (isinstance(item, dict) and item.get("pull") and item.get("bot")) or (item.get("repo"), item.get("number")) in acted:
            continue
        wait = waits.get((item["repo"], item["number"]))
        kind, why = (wait or {}).get("kind"), str((wait or {}).get("why") or "")
        if kind in ("checks", "working") or (kind == "merge" and why.startswith(_QUEUED)) or (kind == "review" and why == "a review is in progress"):
            continue
        out.append({"ref": f"{item['repo']}#{item['number']}", "words": _pull_words(wait), "since": (wait or {}).get("since") or item.get("updated_at") or ""})
    return sorted(out, key=lambda e: e["since"])
