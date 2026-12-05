"""Whether this tick runs a full Plan, by the pace of GitHub's allowance
(docs/how-it-works.md, "GitHub's rate limit", "The pace").

Every run that ends wakes a tick (scripts/wake_tick.py), and each full Plan
spends hundreds of the App installation's hourly allowance: on 2 December
2026, 8 Plans in 37 minutes spent the whole hour's 5,650. So, before a
Plan, the tick looks at the last Plan cost lines (agentlib/plancost.py):
what was left of the allowance and when it resets, and what a Plan costs
(the median of the recent full Plans' counted calls).

* Never two full Plans within MIN_GAP_SECONDS of each other, whatever woke
  them: a tick that comes sooner yields (`too_soon`), and the next one picks
  up what woke it.
* A tick a run's end or a review woke (`by` work, review or bell) runs a
  full Plan only if the allowance left, less a reserve for runs' publishes
  (`limits.plan_reserve`, 1,000), still covers this Plan and the scheduled
  Plans before the reset. Otherwise it yields (`behind_pace`): the
  scheduled tick does the work.
* A scheduled tick (the heartbeat, GitHub's schedule, a person's) always
  runs, unless the allowance left is under the reserve (`no_allowance`).
  So does a woken tick when no full Plan ran for a whole beat
  (`limits.tick_minutes`): GitHub keeps one tick waiting, and a wake that
  comes after the heartbeat's dispatch takes its place, so while runs keep
  ending the heartbeat's own tick may never come (on 2 December, 00:20 to
  01:20 UTC, every tick was a wake).

A yielded tick writes no plan and acts on nothing (scripts/plan.py), at the
cost of the few calls that read the lines. When the lines cannot be read or
say nothing yet, the tick runs, as before. It decides nothing else.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

__all__ = ["Pace", "decide", "MIN_GAP_SECONDS", "WOKEN", "RECENT_PLANS", "LOOK_BACK"]

MIN_GAP_SECONDS = 240
# The `by` of a tick a run's end, a review or the doorbell woke (tick.yml's input).
WOKEN = ("work", "review", "bell")
# Full Plans whose median is a Plan's cost; how far back the lines are read.
RECENT_PLANS = 12
LOOK_BACK = timedelta(hours=3)


@dataclass(frozen=True)
class Pace:
    go: bool
    why: str          # '' when it goes; behind_pace, too_soon or no_allowance
    words: str


def _counted(entry: dict) -> int:
    """What a Plan's line says the rate limit counted: its REST calls less
    the ones GitHub answered 304."""
    return max(0, int(entry.get("rest") or 0) - int(entry.get("not_modified") or 0))


def decide(entries: list, by: str, now: datetime, tick_minutes: int, reserve: int) -> Pace:
    """The pace for a tick woken by `by` at `now`, from the Plan cost
    ledger's lines (plancost.entries, any order)."""
    lines = sorted((e for e in entries if e.get("at")), key=lambda e: e["at"])
    full = [e for e in lines if e.get("outcome") == "ok" and not e.get("yielded")]
    if full and now - full[-1]["at"] < timedelta(seconds=MIN_GAP_SECONDS):
        ago = int((now - full[-1]["at"]).total_seconds())
        return Pace(False, "too_soon", f"the last full Plan began {ago} s ago (less than {MIN_GAP_SECONDS // 60} minutes): the next tick picks this up")
    known = [e for e in lines if (e.get("rate") or {}).get("core") and e["rate"]["core"].get("reset")]
    if not known:
        return Pace(True, "", "no Plan cost line says the allowance yet: a full Plan")
    core = known[-1]["rate"]["core"]
    reset = core["reset"]
    if reset <= now:
        return Pace(True, "", f"the allowance was reset at {reset:%H:%M} UTC: a full Plan")
    left = int(core["remaining"])
    if left < reserve:
        return Pace(False, "no_allowance", f"{left} of the allowance left, under the {reserve} kept for runs' publishes, until {reset:%H:%M} UTC")
    if by not in WOKEN:
        return Pace(True, "", f"a scheduled tick, {left} of the allowance left: a full Plan")
    # A woken tick when no full Plan ran for a whole beat is the beat's Plan:
    # GitHub keeps one tick waiting, and a wake that comes after the
    # heartbeat's dispatch takes its place, so the heartbeat's own tick may
    # never come while runs keep ending.
    if not full or now - full[-1]["at"] >= timedelta(minutes=tick_minutes):
        return Pace(True, "", f"woken ({by}), and no full Plan ran in the last {tick_minutes} minutes: the beat's Plan, {left} of the allowance left")
    costs = [_counted(e) for e in full[-RECENT_PLANS:]]
    if not costs:
        return Pace(True, "", "no full Plan's cost is known yet: a full Plan")
    cost = statistics.median(costs)
    scheduled = int((reset - now).total_seconds() // (tick_minutes * 60))
    needed = cost * (scheduled + 1)
    if left - reserve >= needed:
        return Pace(True, "", f"woken ({by}): {left} left covers this Plan and the {scheduled} scheduled before {reset:%H:%M} UTC "
                              f"({cost:.0f} each) and the {reserve} kept for publishes")
    return Pace(False, "behind_pace", f"woken ({by}): {left} left would not cover this Plan and the {scheduled} scheduled before "
                                       f"{reset:%H:%M} UTC ({cost:.0f} each) and the {reserve} kept for publishes; the scheduled tick does the work")


def since(now: datetime) -> datetime:
    return (now - LOOK_BACK).astimezone(timezone.utc)
