"""Does a ticket the system files by itself say when it is done? (control#2265,
ticket 451; docs/ticket-style.md, "Done when".)

One rule, as the lead narrowed the ticket on 2026-12-15: a ticket a ghost, a
scheduled job or the size check filed whose "Done when" (its `acceptance`)
is missing or blank never starts a ghost. The planner's start decision
(planner.py `ghost_start_decision`) files it as a proposal instead, with the
rule `ghost.no-done-when`, `schedule.no-done-when` or `split.no-done-when`.
A ticket with any "Done when" that says something starts as before: how
clear that text is, is not judged here.

Blank means: no text at all, or text with no letter or digit in it (spaces,
"-", "…"). Standard library only.
"""

import re

__all__ = ["missing_done_when", "rule"]

# A letter or a digit, in any script: the least a "Done when" must hold.
_SAYS_SOMETHING = re.compile(r"[^\W_]")


def missing_done_when(item) -> bool:
    """True when the ticket has no "Done when" or only a blank one."""
    text = item.get("acceptance") if isinstance(item, dict) else None
    return not isinstance(text, str) or not _SAYS_SOMETHING.search(text)


def rule(scheduled: bool = False, family: str = "") -> str:
    """The rule a proposal kept for this reason is written down with, named
    as the planner names its other rules for the same ticket's family."""
    prefix = "schedule" if scheduled else "split" if family == "split" else "ghost"
    return f"{prefix}.no-done-when"
