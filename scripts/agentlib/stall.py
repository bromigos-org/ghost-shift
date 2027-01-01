"""Nothing a ghost worked on is left without a next step (ticket 1234;
docs/how-it-works.md, "Work that stalls"). The owner, 2 Dec 2026: "make sure
that all of the work that is worked on gets completed and implemented and
fully done."

That night ghost pull requests sat for hours: green and unmerged while GitHub
had not worked out whether they could merge, conflicting with no rebase
(control#1057 waited on checks that a conflicting pull request never gets),
waiting on checks that never ran. Each waited on something no one moved.

An open ghost pull request, or a ticket a ghost worked on, with no progress
for `unstick.stall_hours` (2) is stalled. Progress is a new commit, a review
verdict, a CI run finishing, a label change by the system, or a merge, read
from what the planner already holds (agentlib/stallplan.py `stall_progress`).
A stalled one gets its next step by its shape, always an existing step:

    conflict       it conflicts with its base     a fix run (`conflict`), the rebase
    stale_approval approved against an old base   a review again
    red            a check failed                 a fix run (`checks`)
    too_large      too large for one change       the size check's split
    no_checks      no CI ran on its head          its checks started again, as the
                                                  doctor's `no_checks` does
    unknown_merge  mergeability not worked out    read again (control#1168)
    pending        its CI never finished          the coordinator's lane (a runner's
                                                  matter; starting it again would not help)
    gate           approved and green, waits for  the coordinator's lane, at once
                   a person's merge               ("Merge it: ...")
    ledger         its run ledger is short        the coordinator's lane

Every step the stall pass queues is one line of the `Stalls <yyyy-mm>`
ledger first, written by the tick, for its pull request and head:

    <!-- agent-stall card=app#7 pr=12 sha=<40 hex> shape=pending step=rerun try=1 run=<tick run> -->
    why, in one line

After `unstick.stall_tries` (3) tries of the same step on the same head with
no progress, the next is the coordinator's lane (`step=lane`): a tracker item
for a builder, with the reason and the tries, as `for_builder` files one.
A new head starts the count again. A pull request a person holds (a draft, or
one a person labelled stuck) is left alone. A change that only a person may
merge has nothing to wait for (`AT_ONCE`): it is on the lane the tick it is
green and approved, and grooming closes the item when the pull request is
merged, closed or has another head (`item_of`).

Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

__all__ = ["AT_ONCE", "item_key", "item_of", "TITLE", "BODY", "MONTHS", "SHAPES", "STEPS", "MOVERS", "RETRY", "comment", "lines", "tries", "laned", "last_try", "stalled",
           "latest", "words", "lane_text"]

TITLE = "Stalls"
BODY = ("Each step the tick queued by itself for a ghost's pull request or ticket that had no progress for two hours (docs/how-it-works.md, "
        "\"Work that stalls\"): one comment per try, written by the tick before the step. Written by the tick only. Do not edit.")
MONTHS = 2
# Each shape and the existing step that moves it (docs/how-it-works.md, "Work that stalls").
STEPS = {"conflict": "fix", "stale_approval": "review", "red": "fix", "too_large": "split", "no_checks": "rerun", "cancelled": "rerun", "pending": "lane",
         "unknown_merge": "reread", "gate": "lane", "ledger": "lane"}
SHAPES = tuple(STEPS)
# Shapes with no one to wait for: no `stall_hours` first (five approved changes sat unseen on 2026-12-16, one through 17
# reviews, each of which counted as progress).
AT_ONCE = frozenset({"gate"})
STEP_NAMES = ("fix", "review", "split", "rerun", "reread", "lane")
# A wait whose kind names who moves it next (planner `wait`): not a stall's step to take. `checks`, `merge` and `ledger` wait on
# GitHub or on nothing: those are the stall pass's.
MOVERS = {
    "queued": "queued, waiting for a free slot or an account",
    "working": "a run is in progress",
    "review": "a review is queued or in progress",
    "stuck": "stopped: the hand-off ladder, VECTOR or the person who stopped it",
    "blocked": "VECTOR answers what the ghost asked",
    "parked": "waits on its waits-on lines",
    "needs-file": "VECTOR opens the file or re-scopes it",
    "for-builder": "a builder has it",
    "size": "the size check is cutting it",
    "split": "split into parts; it waits on them",
    "needs-split": "the size check is cutting it",
    "needs-lane": "waits for a machine that has what it needs",
    "public-words": "the coordinator reads public wording before anyone starts it",
    "paused": "an owner paused it",
    "not-told": "waits for someone who may start it to read it again",
    "experiment": "waits for the replay suite",
    "owner-ask": "the owner's",
    "has-pr": "its pull request is the one that waits",
}
# How long after a try the same step is tried again on the same head, when nothing else counts as progress (a re-read).
RETRY = timedelta(hours=1)
_CARD = r"([A-Za-z0-9._-]{1,100})#([0-9]{1,9})"
_LINE = re.compile(rf"\A<!-- agent-stall card={_CARD} pr=([0-9]{{1,9}}) sha=([0-9a-f]{{40}}|-) shape=({'|'.join(SHAPES)}) "
                   rf"step=({'|'.join(STEP_NAMES)}) try=([0-9]{{1,3}}) run=([0-9]{{1,15}}) -->(?:\n(.*))?\Z", re.S)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_EDIT_SLACK_SECONDS = 2
WHY_CHARS = 300


def _clean(text, most: int = WHY_CHARS) -> str:
    return " ".join(re.sub(r"[`<>@]", "", _CONTROL.sub(" ", str(text or ""))).split())[:most]


def comment(card: tuple, pr: int, sha: str, shape: str, step: str, try_: int, run: int, why: str) -> str:
    """One line of the Stalls ledger."""
    repo, issue = card
    if (not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", repo) or shape not in SHAPES or step not in STEP_NAMES
            or not (sha == "-" or re.fullmatch(r"[0-9a-f]{40}", sha or "")) or not 0 <= int(try_) <= 999):
        raise ValueError("bad Stalls ledger line")
    return (f"<!-- agent-stall card={repo}#{int(issue)} pr={int(pr)} sha={sha} shape={shape} step={step} try={int(try_)} run={int(run)} -->\n"
            f"{_clean(why)}")


def lines(comments: list, author: str) -> list:
    """Every well-formed line `author` wrote and never edited, oldest first:
    {repo, issue, card, pr, sha, shape, step, try, run, at, why}. Whether its
    run checks out is the caller's."""
    from . import markers
    out = []
    for entry in comments or []:
        if (entry.get("user") or {}).get("login") != author:
            continue
        created, updated = entry.get("created_at"), entry.get("updated_at")
        try:
            if updated and updated != created and (markers.parse_time(updated) - markers.parse_time(created)).total_seconds() > _EDIT_SLACK_SECONDS:
                continue
            at = markers.parse_time(created)
        except (TypeError, ValueError):
            continue
        match = _LINE.match(str(entry.get("body") or "").replace("\r\n", "\n"))
        if not match:
            continue
        out.append({"repo": match.group(1), "issue": int(match.group(2)), "card": f"{match.group(1)}#{match.group(2)}", "pr": int(match.group(3)),
                    "sha": "" if match.group(4) == "-" else match.group(4), "shape": match.group(5), "step": match.group(6),
                    "try": int(match.group(7)), "run": int(match.group(8)), "at": at, "why": _clean(match.group(9))})
    out.sort(key=lambda line: line["at"])
    return out


def _same(line: dict, repo: str, issue: int, pr: int, sha: str) -> bool:
    return line["repo"] == repo and line["issue"] == issue and line["pr"] == pr and line["sha"] == (sha or "")


def tries(found: list, repo: str, issue: int, pr: int, sha: str, step: str) -> list:
    """The tries of `step` on this pull request's head (or this ticket, pr 0), oldest first. A second line of the same tick
    about the same try (it did not happen: act.py `stall`) is that try's word, not another try."""
    return list({(line["run"], line["try"]): line for line in found if _same(line, repo, issue, pr, sha) and line["step"] == step}.values())


def laned(found: list, repo: str, issue: int, pr: int, sha: str) -> dict | None:
    """The line that put this head on the coordinator's lane, or None."""
    return next((line for line in found if _same(line, repo, issue, pr, sha) and line["step"] == "lane"), None)


def last_try(found: list, repo: str, issue: int, pr: int, sha: str):
    """When a step was last tried on this head, or None."""
    times = [line["at"] for line in found if _same(line, repo, issue, pr, sha)]
    return max(times) if times else None


def latest(times) -> datetime | None:
    """The newest of these times (None and unreadable ones left out)."""
    found = [t for t in times if isinstance(t, datetime)]
    return max(found) if found else None


def stalled(now: datetime, progress: datetime | None, hours: int) -> bool:
    """No progress for more than `hours` (progress unknown: not stalled; the report still lists what it can)."""
    return progress is not None and now - progress > timedelta(hours=hours)


STEP_WORDS = {"fix": "a fix run", "review": "a review", "split": "the size check's split", "rerun": "its checks started again",
              "reread": "read again", "lane": "the coordinator's lane"}
SHAPE_WORDS = {"conflict": "it conflicts with its base branch", "stale_approval": "its approval is for a base that moved",
               "red": "a check failed", "too_large": "it is too large for one change", "no_checks": "no checks ran on its head",
               "cancelled": "its checks were cancelled, so they say nothing",
               "pending": "its checks never finished", "unknown_merge": "GitHub has not worked out whether it can merge",
               "gate": "approved and green, it waits for a person's merge",
               "ledger": "its run ledger has fewer starts than there were runs, so nothing more starts until that is explained"}


def words(shape: str, step: str, hours: float, try_: int, most: int) -> str:
    """The Stalls line's why, and the plan's: what stalled and what is tried."""
    return (f"no progress for {hours:.1f} h: {SHAPE_WORDS.get(shape, shape)}; next: {STEP_WORDS.get(step, step)}"
            + (f" (try {try_} of {most})" if step != "lane" else ""))


def item_key(repo: str, issue: int, pr: int, sha: str) -> str:
    """The tracker item's key on the coordinator's lane: one per head."""
    return f"stall/{repo}/{int(issue)}/{int(pr)}/{(sha or 'ticket')[:12]}"


def item_of(key) -> tuple | None:
    """(repo, issue, pr, the head's first 12) from such a key, or None."""
    match = re.fullmatch(r"stall/([A-Za-z0-9._-]{1,100})/([0-9]{1,9})/([0-9]{1,9})/([0-9a-f]{12}|ticket)", str(key or ""))
    return (match.group(1), int(match.group(2)), int(match.group(3)), match.group(4)) if match else None


def merge_text(card: str, pr: int, sha: str, url: str) -> str:
    """The item's text for a change only a person may merge: one thing to do."""
    return "\n".join([
        f"Why: {card}'s change is finished: every check is green and the reviewers approved it. It touches a guarded path, so only a person may merge it.",
        f"If accepted: merge it. {url} at {sha[:12]}, through the merge queue, which tests it on the newest main.",
        "If declined: close the pull request with the reason, so nothing waits on it.",
        "Size: one action.",
        "", "---", "Machine text (the trail):",
        f"Where: pull request #{pr} at {sha[:12]}", "Shape: gate; step: lane",
    ])


def lane_text(card: str, pr: int, sha: str, shape: str, step: str, used: list, hours: float, title: str) -> str:
    """The tracker item's text for the coordinator's lane: the reason and the tries."""
    tried = [f"- try {line['try']} ({line['step']}), {line['at'].strftime('%Y-%m-%d %H:%M UTC')}: {line['why']}" for line in used[-6:]]
    where = f"pull request #{pr} at {sha[:12]}" if pr else "the ticket"
    reason = (f"{len(used)} tries of {STEP_WORDS.get(step, step)} on the same head and still no progress" if used
              else "no step the system can take by itself")
    return "\n".join([
        f"Why: {card} ({title}) has had no progress for {hours:.1f} hours: {SHAPE_WORDS.get(shape, shape)}. {reason[:1].upper()}{reason[1:]}.",
        "If accepted: a builder moves it on by hand (rebase, re-run, merge or re-scope), or tells the system what holds it.",
        "If declined: close the pull request or the ticket, so nothing waits on it.",
        "Size: small, unless the trail says otherwise.",
        "", "---", "Machine text (the trail):",
        f"Where: {where}", f"Shape: {shape}; step: {step}",
        "Tries:", *(tried or ["- none: it goes straight to a builder"]),
    ])
