"""Tickets the engine stopped by a fault of its own that this engine no longer
has (docs/lead.md, "A stop that was the engine's own fault").

An attempt's commits are refused when they are not the bot's, do not follow
from the commit it started on, or would overwrite what is on its branch
(work.py `check_bundle`). In December 2026 these refusals had two causes no
writer could do anything about:

    queue   the attempt started on the lab merge queue's own commit of the
            ticket's approved change, left on the branch when the engine sent
            that change back;
    depth   the attempt's start was further back than the 200 commits of the
            default branch the check had read.

A pull request had two more (planner.py, "No checks have run" and
`review_or_wait`):

    conflict  it conflicted with its base, so GitHub ran no checks on it. The
            one read of a tick met "not worked out yet", and the engine took
            that for no conflict and for checks that never ran;
    unread    no reviewer could answer, VECTOR ruled that it is reviewed
            again, and the tries from before the ruling still counted: it was
            stopped once more with no review started.

All are mended in this engine (work.py `came_back`, `reach_starts`; planner.py `merge_known`, `review_or_wait`), but a
ticket stopped by then stays stopped: nobody asks again about a stop whose
cause went away. The tick starts each one again, once ever (unstickplan.py
`free_own_stops`, `free_own_pull_stops`).

What counts is the engine's own record: the first words of the hand-on note
the finish job wrote (agentlib/handoffnote.py `ended`, never the ghost's part
of it). After a `queue` refusal, a run that said it could not do the ticket
started on the queue's commit too, so whatever it did would have been refused
as well: such a note is passed over, and what its ghost said is not read.
After a `depth` refusal it isn't: that run may have stopped for a reason of
its own.

Standard library only.
"""

from __future__ import annotations

import re

from . import mergequeue

__all__ = ["NO_CHECKS", "REFUSED", "CAUSES", "cause", "stopped_by", "lost"]

NO_CHECKS = "No checks have run on this pull request's latest commit"      # planner.py, on the pull request
REFUSED = "no pull request (the agent's commits were not published: "
# Each refusal's own words (work.py `check_bundle`), and its cause.
CAUSES = (
    (re.compile(r"a commit is not authored and committed as the agent's bot identity \(it says author \"[^\"]*\", committer \"" + re.escape(mergequeue.FORGE_LANE_NAME) + r" <"), "queue"),
    # The default branch's own commits, made by GitHub at a merge, read as the run's.
    (re.compile(r"a commit is not authored and committed as the agent's bot identity \(it says author \"[^\"]*\", committer \"GitHub <noreply\(at\)github\.com>\"\)"), "depth"),
    (re.compile(r"the branch was rewritten: it no longer contains the commit the run started from\)"), "depth"),
    # Since 2026-12-25 an account of those commits may follow, after a full stop.
    (re.compile(r"the branch brings in commits that do not descend from the commit the run started from[.)]"), "depth"),
    # Anything may move a branch. It is the queue's commit only where the ticket's change was shipped and sent back.
    (re.compile(r"agent/issue-[1-9][0-9]{0,8} moved on the remote while the agent worked; this push would not be a fast-forward\)"), "moved"),
)


def cause(note: dict) -> str:
    """`queue`, `depth`, `moved` (to be proven), or '' for any other end."""
    ended = str(note.get("ended") or "")
    if note.get("stop") != "checks" or not ended.startswith(REFUSED):
        return ""
    return next((name for words, name in CAUSES if words.match(ended, len(REFUSED))), "")


def stopped_by(notes: list) -> tuple[str, dict | None]:
    """(the cause, the refusal's note) when the last thing the engine itself
    said of this ticket's attempts, `notes` oldest first, is such a refusal;
    else ('', None)."""
    passed = False
    for note in reversed(notes):
        if note.get("stop") == "blocked":
            passed = True
            continue
        found = cause(note)
        return (found, note) if found and not (passed and found == "depth") else ("", None)
    return "", None


def lost(notes: list) -> int:
    """How many of these attempts no writer could have passed (`moved` is not
    proven here, so it does not count)."""
    return len([note for note in notes if cause(note) in ("queue", "depth")])
