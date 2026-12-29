"""How many slots the system's own tickets get while too few starts end in a
merge (policy.yml `merge_share`; docs/lead.md, "The limits on self-starts").

On 2026-12-09 a count of seven days found 295 tickets started and 45 merged,
about 6% of starts, with 240 runs that ended "cannot be done honestly as
asked". Starting more of the system's own tickets then only spends the plans.
So while the share of starts that end in a merge is under `floor_pct`, the
system's own tickets get fewer slots, in proportion: at half the floor, half
the slots. Never none, so there is always work to measure by, and never fewer
for what a person asked for. It lets go by itself: the count slides with the
clock, and with fewer than `min_starts` starts in it nothing is judged.

A merge comes hours after its start (median 5 hours, 19 for the slowest tenth,
2026-12-15 to 22), so the starts are counted over a window that ended
`lag_hours` before the merges' does; without that, starting more would by
itself look like merging less.

Whose starts: the system's own tickets once they have `min_starts` of their
own in the window, else every ticket's.

Pure functions of ledger lines; no clock of their own. Standard library only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

__all__ = ["Share", "measure", "slots", "words"]


@dataclass(frozen=True)
class Share:
    starts: int          # starts in the window, less those taken back
    merges: int          # merges in the window, `lag_hours` later
    own: bool            # counted over the system's own tickets alone
    floor_pct: int
    days: int
    judged: bool         # enough starts to say anything

    @property
    def pct(self) -> float:
        return 100.0 * self.merges / self.starts if self.starts else 0.0

    @property
    def low(self) -> bool:
        return self.judged and self.pct < self.floor_pct


def _net(lines: list[dict]) -> int:
    """Starts less the ones a cancel or a refund took back, as yieldwatch counts them."""
    starts = len([l for l in lines if l.get("kind") == "start"])
    back = len([l for l in lines if l.get("kind") == "refund" or (l.get("kind") == "cancel" and not l.get("round"))])
    return max(0, starts - back)


def measure(run_lines: list[dict], merged_lines: list[dict], own: set, now: datetime, rules: dict) -> Share:
    """`run_lines`: markers.run_entries; `merged_lines`: markers.merged_entries;
    `own`: the (repo, issue) of every ticket the system started by itself;
    `rules`: policy.yml `merge_share`."""
    days, lag = timedelta(days=rules["days"]), timedelta(hours=rules["lag_hours"])

    def within(lines, end):
        return [l for l in lines if isinstance(l.get("at"), datetime) and end - days <= l["at"] < end and not l.get("trial")]

    starts, merges = within(run_lines, now - lag), within(merged_lines, now)

    def ours(lines):
        return [l for l in lines if (l.get("repo"), l.get("issue")) in own]

    mine = _net(ours(starts))
    if mine >= rules["min_starts"]:
        return Share(mine, len(ours(merges)), True, rules["floor_pct"], rules["days"], True)
    every = _net(starts)
    return Share(every, len(merges), False, rules["floor_pct"], rules["days"], every >= rules["min_starts"])


def slots(room: int, share: Share | None) -> int:
    """How many of `room` slots the system's own tickets get: all of them, or
    under the floor their part of it, at least one while there is one."""
    if room <= 0 or share is None or not share.low:
        return max(0, room)
    return max(1, int(room * share.pct / share.floor_pct))


def words(room: int, share: Share | None) -> str:
    """One plain sentence while the guard slows the system's own tickets, else ''."""
    if share is None or not share.low:
        return ""
    whose = "the system's own tickets" if share.own else "all tickets"
    return (f"The system starts fewer tickets of its own for now: over the last {share.days} days {share.merges} of {share.starts} starts on {whose} ended in "
            f"a merge ({share.pct:.0f}%), under the floor of {share.floor_pct}%, so its own tickets get {slots(room, share)} work slots instead of {room}. "
            "What a person asked for is not slowed, and this ends by itself when the share is back.")
