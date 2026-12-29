"""A fix round answers the whole of each finding (prompts/fix-points.md;
docs/how-it-works.md, "Review rounds"): the split that measures it.

From 2026-12-25 22:50Z on, 77 of 267 later reviews still held a point of the
review before (`[prior]`). Of 27 such points read against the code, 12 had
been fixed for the case the finding named and for no other. control#6058 found
the same in 59 turned-down tickets, and why: the brief asked for "the
smallest change that answers it".

Until ENDS half the tickets get the text and half the brief as it was, by a
stable hash of repository and number, so all of a ticket's rounds are in one
half. After ENDS everyone has the old brief again: a split nobody counted
ends by itself. To count: the later reviews (`round` 2 and up) in the
Reviews ledger that hold a `[prior]` point, in each half. Then the text goes
into the two briefs for everyone, or goes, and this file with it.

Only a business that already splits its tickets for the self-check
(`limits.selfcheck_percent`) takes part; anyone else's briefs do not change.

Standard library only.
"""

from __future__ import annotations

from datetime import datetime, timezone

from . import prompts, selfcheck

__all__ = ["SHARE", "ENDS", "on", "words"]

SHARE = 50
ENDS = datetime(2026, 12, 30, 8, tzinfo=timezone.utc)      # the end of December 29, Pacific
SMALLEST = ": the smallest change that answers it"


def on(cfg, repo: str, issue, now: datetime) -> bool:
    return now < ENDS and bool(cfg.limit("selfcheck_percent")) and selfcheck.on(SHARE, repo, issue, "fixpoints")


def words(cfg, repo: str, issue, now: datetime) -> dict:
    """What the two briefs' places say for this ticket: POINTS in both, and
    SMALLEST in the fix round's, which the text takes the place of."""
    if not on(cfg, repo, issue, now):
        return {"POINTS": "", "SMALLEST": SMALLEST}
    return {"POINTS": "\n" + prompts.load_template("fix-points.md").strip("\n"), "SMALLEST": ""}
