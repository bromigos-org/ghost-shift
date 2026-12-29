"""Stop re-starting the same failing ticket (yield audit, 2026-12-14).

The caps on a ticket's starts (`start_cap`: the first run, the fix rounds
and one clean restart) and on its reviewer's rejections count one
labelling: a new `agent-ready` label is a fresh count. In the week to
2026-12-14, 248 of 401 tickets were labelled more than once and took 906
of the week's 1,183 starts, so the caps rarely bound: control#2371 was
started 11 times over 5 labellings in two days, another ticket 10, while
979 starts made about 44 merges (21.8 a merge against a ceiling of 8).

`spent` counts a ticket's starts over every labelling of the last
`DAYS` days, as the run ledger counts them (a start a cancel or a refund
took back does not count). From `limit(start_cap)` on, the planner holds
the ticket as `cannot-pass` ("re-groom it") and hands it to the lead to
narrow, split or close (the unstick class `cannot_pass`), never to another
writer: the same ticket as written has had its chances. A narrowing by
VECTOR, or a person's `agent-preflight: start` line, lets it start again.

Standard library only.
"""

from __future__ import annotations

from datetime import datetime, timedelta

__all__ = ["DAYS", "limit", "spent", "words", "MARK"]

DAYS = 7
MARK = "backoff"


def limit(start_cap: int) -> int:
    """Starts over every labelling of DAYS days after which a ticket is
    re-groomed: one and a half labellings' worth, at least two more than
    one labelling may use (4 starts a labelling: 6)."""
    return int(start_cap) + max(2, int(start_cap) // 2)


def spent(lines: list[dict], repo: str, issue: int, now: datetime, counted) -> tuple[int, int]:
    """(starts, labellings) of this ticket in the last DAYS days. `lines`:
    the run ledger's lines; `counted(epoch)`: the starts that count in one
    labelling (the planner's `item(...).starts`, which takes back cancelled
    and refunded ones). A labelling counts when one of its start lines is
    newer than DAYS days."""
    since = now - timedelta(days=DAYS)
    epochs = []
    for line in lines:
        if line.get("repo") != repo or line.get("issue") != issue or line.get("kind") != "start":
            continue
        at = line.get("at")
        if isinstance(at, datetime) and at < since:
            continue
        if line.get("epoch") not in epochs:
            epochs.append(line.get("epoch"))
    total = 0
    for epoch in epochs:
        total += len([s for s in counted(epoch) if not isinstance(s.get("at"), datetime) or s["at"] >= since])
    return total, len(epochs)


def words(starts: int, labellings: int, most: int) -> str:
    """Why it is held, in the card's and the comment's words."""
    over = f" over {labellings} labellings" if labellings > 1 else ""
    return (f"{starts} starts{over} in {DAYS} days without a pull request that passed (the line is {most}): the ticket as written is "
            "re-groomed (narrowed, split or closed) before another writer is spent on it")
