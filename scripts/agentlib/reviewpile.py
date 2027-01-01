"""The reviews that piled up while no second company could answer, let go in
turns (docs/how-it-works.md, "A review waits for its reviewers' reset").

From 24 December 2026 every model the second seat may ask was on a spent plan.
On 27 December 182 finished changes waited for the same minute, 2027-01-01
00:00 UTC, when the Copilot plan's month starts, and dozens more came a day.
Let go together they take every free ghost for half a day and up to half of
the month's Copilot credits in one evening. So this pile, and nothing after
it, goes in turns:

  * one review first, to see that a plan answers again; the rest once it did;
  * then at most A_ROUND a planning round;
  * at most A_DAY Copilot credits in 24 hours, and A_DAY_LARGE when the pile
    is larger than LARGE;
  * what a person or VECTOR put first goes first, then the pile (the control
    repository's changes, then the oldest), then new work, then the system's
    own proposals nobody accepted. There are always more tickets ready than
    places, so what stood behind new work would never start; the pace above
    is what leaves room for it.

A change belongs to it when its newest review line written before ENDS says
that the second seat had only spent plans. A line written later never does,
so the pace ends with the pile. It holds back a start and nothing else: who
approves is as it was, and nothing here changes the plan's budgets.

Pure; standard library only.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import spentplans

__all__ = ["ENDS", "A_ROUND", "CREDITS", "A_DAY", "A_DAY_LARGE", "LARGE", "members", "waiting", "most", "failed", "turn"]

ENDS = datetime(2027, 1, 1, tzinfo=timezone.utc)
A_ROUND = 6
# One second review on Gemini 4 Neon: 12 to 17 credits (docs/copilot.md, "What it may cost").
CREDITS = 15
A_DAY, A_DAY_LARGE, LARGE = 1500, 3000, 300
# After a first review that found the plans still spent.
AGAIN = timedelta(hours=1)


def members(entries) -> dict:
    """{(repo, issue): when its review was held} from the Reviews ledger's lines, oldest first."""
    newest: dict = {}
    for entry in entries or ():
        if entry.at is not None and entry.at < ENDS and entry.issue:
            newest[(entry.repo, entry.issue)] = entry
    return {key: entry.at for key, entry in newest.items() if spentplans.ours(entry) and getattr(entry, "engine", "") == "second"}


def waiting(entries, pile) -> dict:
    """Of the pile, those nobody has answered yet: their newest line still says so."""
    newest = {(entry.repo, entry.issue): entry for entry in entries or () if entry.at is not None and (entry.repo, entry.issue) in pile}
    return {key: at for key, at in pile.items() if spentplans.ours(newest[key])}


def most(size: int) -> int:
    """How many of the pile may start in 24 hours."""
    return (A_DAY_LARGE if size > LARGE else A_DAY) // CREDITS


def failed(entries, pile, since: datetime) -> datetime | None:
    """When a change of the pile last found the second seat's plans still spent, after `since`, or None."""
    return max((entry.at for entry in entries or () if entry.at is not None and entry.at > since and (entry.repo, entry.issue) in pile
                and spentplans.ours(entry) and getattr(entry, "engine", "") == "second"), default=None)


def turn(size: int, day: int, now_started: int, going: int, answered: bool, last_failed: datetime | None, now: datetime) -> str:
    """Why a change of the pile does not start now, or ''. `day`: how many
    started in the last 24 hours, this round's too; `now_started`: this
    round's; `going`: how many of the pile have a run; `answered`: a plan of
    the second seat answered since the pile was let go."""
    if not answered:
        if now_started or going:
            return spentplans.TURN + "one review goes first, to see that the plans answer again"
        if last_failed is not None and now < last_failed + AGAIN:
            return spentplans.TURN + f"the last one found its plans still spent, and one more is asked at {spentplans._iso(last_failed + AGAIN)}"
        return ""
    if now_started >= A_ROUND:
        return spentplans.TURN + f"{A_ROUND} of the {size} that waited start in one round"
    if day >= most(size):
        return spentplans.TURN + f"{day} of the {size} that waited started in the last 24 hours, the most a day"
    return ""
