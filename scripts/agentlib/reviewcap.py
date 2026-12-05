"""The review cap: how many times the gate has reviewed one ticket, over all
its attempts (docs/how-it-works.md, "Kept work and the review cap").

Re-labelling does not start the count again; kept work resumed in a new
attempt does not either. Only a person in `allowed_actors` does, with one
line of their own in a comment on the issue:

    agent-reviews-reset: <why, in their own words>

Reviews counted: the gate's verdicts in the `Reviews` ledger for the issue
(approve or request_changes; never a check's refusal, an unavailable
reviewer, or the second reviewer's verdict on the same commit), after the
latest such reset line.
"""

from __future__ import annotations

import re
from datetime import datetime

from . import markers

RESET = re.compile(r"^agent-reviews-reset:[ \t]*(\S.{2,300}?)[ \t]*$", re.M)


def reset(comments: list[dict], people, bot: str) -> tuple[datetime, str, str] | None:
    """The latest reset line a person in `people` (never the bot) wrote:
    (when, who, why), or None."""
    found = None
    for comment in comments or []:
        who = (comment.get("user") or {}).get("login") or ""
        if who not in set(people or ()) or who == bot:
            continue
        match = RESET.search(str(comment.get("body") or ""))
        if not match or not comment.get("created_at"):
            continue
        try:
            at = markers.parse_time(comment["created_at"])
        except (TypeError, ValueError):
            continue
        if found is None or at > found[0]:
            found = (at, who, match.group(1).strip())
    return found


def counted(entry: markers.ReviewEntry) -> bool:
    """Is this ledger line one of the gate's reviews?"""
    return entry.verdict in ("approve", "request_changes") and entry.error not in markers.PRE_GATE_ERRORS and entry.engine in ("gate", "")


def used(entries: list[markers.ReviewEntry], repo: str, issue: int, since: datetime | None = None) -> int:
    """The gate's reviews of repo#issue after `since` (a reset), one per
    reviewed commit and run."""
    seen = set()
    for entry in entries:
        if entry.repo != repo or entry.issue != issue or not counted(entry):
            continue
        if since is not None and entry.at is not None and entry.at <= since:
            continue
        seen.add((entry.run, entry.sha))
    return len(seen)


def findings_rounds(entries: list[markers.ReviewEntry], repo: str, issue: int, since: datetime | None = None) -> tuple[int, bool]:
    """(the gate's reviews of repo#issue after `since` that asked for changes,
    one per reviewed commit and run; whether the latest of its reviews did):
    once that count reaches `max_findings_rounds` with findings
    left, the ticket goes to the lead's moves, not to more rounds."""
    asked, latest = set(), None
    for entry in entries:
        if entry.repo != repo or entry.issue != issue or not counted(entry):
            continue
        if since is not None and entry.at is not None and entry.at <= since:
            continue
        latest = entry
        if entry.verdict == "request_changes":
            asked.add((entry.run, entry.sha))
    return len(asked), latest is not None and latest.verdict == "request_changes"


def words(n: int, cap: int) -> str:
    """"review 5 of 6", for cards and run records."""
    return f"review {int(n)} of {int(cap)}"
