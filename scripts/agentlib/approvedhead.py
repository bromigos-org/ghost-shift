"""A fix run that finds nothing to change on a commit that is approved already
(docs/how-it-works.md, "Nothing to change on an approved commit").

A runner is lost, a check goes red, a fix run starts on it and rightly commits
nothing. Until 2026-12-25 the verify job then looked for the findings that
stood, found none because the commit was approved, and wrote "changes
requested" on it: brodec#1455 took seven fix runs after that, with no finding
to fix, and eleven more commits went the same way in two days.

    NOTHING     how such a run ends now. No verdict is written: the pull
                request goes on by the approval it has (work.py
                `approval_stands`; the merge line's own checks decide)
    said_at     when a run last ended so on this very commit. Its red check
                runs once more, and red again it is the lead's (planner
                `found_right`)
    wrote_over  the old refusal is the last word on a commit approved before
                it: the merge counts the last line, so the commit gets one
                review of its own and no fix run

Standard library only.
"""

from __future__ import annotations

import re

from . import markers, nextstep, prompts

__all__ = ["NOTHING", "UNKNOWN", "HEADING", "nothing", "said_at", "wrote_over", "failing_line", "red_again"]

NOTHING = "it found nothing to change on"
# The verify job's refusal of an unchanged commit whose findings it could not tell.
UNKNOWN = "the unchanged pull request's unresolved review findings could not be established"
# How the tick's comment on such a pull request begins; VECTOR reads the reason by it (unstickplan.py RUN_SAID).
HEADING = "A fix run found nothing to change here, the commit is approved, and its checks are red again:"
_LOUD = re.compile(r"\berror\b|\bfail(?:ed|ure)?\b|panicked|exceeded|denied|refused|timed out|not found", re.I)
_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")


def nothing(head: str) -> str:
    """How the run's record and its note say it, with the commit."""
    return f"{NOTHING} {head[:12]}, which is approved as it is"


def said_at(notes: list, head: str):
    """When a run last ended so on `head`, from the ticket's notes (planner `ended_notes`; the engine's own words), or None."""
    found = [n["at"] for n in notes if len(head) == 40 and nothing(head) in n["ended"]]
    return markers.parse_time(max(found)) if found else None


def wrote_over(final: list) -> bool:
    """`final`: one commit's verdicts that say something, oldest first. Is the last word the old refusal, and the one before it an approval?"""
    old = lambda e: e.error == "checks" and len(e.reasons) == 1 and str(e.reasons[0]).rstrip(".").endswith(UNKNOWN)  # noqa: E731
    before = [e for e in final if not old(e)]
    return bool(final) and old(final[-1]) and bool(before) and before[-1].mergeable


def failing_line(text: str) -> str:
    """The line of a red check's output that says what failed: the tests it names, else its last line that speaks of a failure, else its last."""
    tests = nextstep.named(text)
    if tests:
        return ", ".join(tests[:6])
    lines = [line for raw in str(text or "").splitlines() if (line := _STAMP.sub("", raw).strip()) and not re.search(r"\bconclusion: \w+$", line)]
    return next((line for line in reversed(lines) if _LOUD.search(line)), lines[-1] if lines else "")


def red_again(what: str, line: str) -> str:
    """The tick's comment on the pull request, for the lead."""
    said = f"\n\nWhat it says:\n\n    {prompts.neutralise(prompts.one_line(line, 300))}" if line else ""
    return (f"{HEADING} {prompts.one_line(what, 400)}. What failed ran once more on the same commit after that run.{said}\n\nNo further fix run starts on it by itself: "
            "another one would find the same. The lead says what to change, or whose fault the check is.")
