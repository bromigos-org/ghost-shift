"""What is not a ticket (docs/tickets.md, "Things that are not tickets").

A ticket asks for something to change. In the 17 days to 2026-12-17 the system
also filed lines that ask for nothing: what a call's notes say did not happen
("No decisions recorded"), how often the reviewer made a remark ("Friction:
The reviewer found ... on 3 tickets", 70 of them), and a job's "check this
once", whose moment had passed before anyone read it. Each stays where it is
shown already (the call's wrap-up, the shift doctor's page, the job's digest),
which says it was kept there; nothing is lost and nothing is filed.

Only for what the system files by itself. A person's request is never read
here, and neither is a call's line somebody said: a complaint is an ask,
however it is worded.

business.yml `filing.notes: file` files them all again, as before.

Pure: no clock, no network, no model. Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["state_line", "call_line", "one_look", "doctor_count"]

# A title that only says how things stand: nothing was decided, something was
# read, shown or kept, or is still waiting.
_STATE = (
    re.compile(r"(?i)^no (?:new )?(?:decisions?|action items?|actions|open questions?|asks?|follow-ups?)\b(?! (?:record|log|page|screen|button)\b)"),
    re.compile(r"(?i)^could not reach: "),
    re.compile(r"(?i)^(?:[a-z0-9'’,-]+ ){1,6}(?:still (?:pending|uncovered|waiting|open)|records? read|loaded but not presented|page kept)\.?$"),
)
# An item nobody said: the notes' own words. These types ask for nothing.
_TOLD = ("highlight", "open_question")
# How a job words a look at the state of something, not a change to it.
_LOOK = re.compile(r"(?i)^(?:check|confirm|verify|find(?: out)?|identify|pinpoint|name|record|decide|hand off|reproduce|finish reviewing|triage|look (?:at|into)|see)\b")
_LOOK_KINDS = ("ops", "research")


def state_line(title) -> bool:
    """Does this title only say how things stand?"""
    text = " ".join(str(title or "").split())
    return any(pattern.search(text) for pattern in _STATE)


def call_line(item: dict) -> bool:
    """Is this item of a call about the system (agentlib/systemwork.py) a line
    of the notes that asks for nothing? Never one a person said, and never an
    action or an automation ask: those are asks whoever wrote them down."""
    if item.get("type") not in _TOLD or str(item.get("speaker") or "").strip():
        return False
    return True


def one_look(made: dict) -> bool:
    """Is a job's proposal (the checked ticket shape, agentlib/ticketshape.py)
    a look to take once: it names no file, says it changes about one line, and
    asks to check, find or decide?"""
    return (made.get("kind") in _LOOK_KINDS and not made.get("paths") and int(made.get("size") or 0) <= 1
            and bool(_LOOK.match(str(made.get("title") or "").strip())))


def doctor_count(finding) -> bool:
    """Is a doctor's finding a count of the reviewer's remarks (the friction
    pass's `finding` pattern)? A step that stops tickets, or the owner's
    reverts, name a fault and stay tickets."""
    return getattr(finding, "check", "") == "friction" and str(getattr(finding, "key", "")).startswith("friction:finding:")
