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
* A Plan that missed a ledger only the session store holds (`short` on its
  line) decided nothing that needs it, starts included, so its work is still
  waiting: the next round comes after MIN_GAP_SECONDS, not the gap by what
  moved. Once: with two short ones in a row the store is away for longer, and
  the gap holds as ever, so that they don't spend the allowance for nothing.
  On 2026-12-27 one such Plan read no ready ticket, and the next round yielded
  `too_soon` for it: over 20 minutes with nothing started.
* A tick a run's end or a review woke (`by` work, review or bell) runs a
  full Plan only if the allowance left, less a reserve for runs' publishes
  (`limits.plan_reserve`, 1,000), still covers this Plan and the scheduled
  Plans before the reset. Otherwise it yields (`behind_pace`), including
  when the allowance is under the reserve.
* A scheduled tick (the heartbeat, GitHub's schedule, a person's) always
  runs, unless the allowance left is under the reserve (`no_allowance`)
  or under what a Plan costs now and the runs already going still need until
  it returns (`need`: what Act keeps for them, infrahold.kept_calls). That
  Plan would run out halfway, or leave them nothing to publish with
  (2026-12-23 16:49 UTC: 1,006 left, 896 spent, nothing planned; 17:33 UTC:
  about 1,100 left, 34 runs going). What is left is read now (`live`): the
  last line's number is from before its own Act and every run since.
  A tick that waited for the reset is followed by a full Plan at once.
  A woken tick runs the same way when no full Plan ran for a whole beat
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
# The least time between full Plans when the tick knows whether anything moved since the last (`moved`:
# a work or review run ended, or the doorbell rang for a new event): MOVED_MINUTES when it did, QUIET_MINUTES
# when nothing did. A full Plan is about 1,000 of the App's 5,750 calls an hour; on 2026-12-22, back to back
# on the tick's own runner, the Plans alone took about 4,500 of them (4.6 an hour), the most of any consumer,
# and capped the work slots. Unknown (`moved` None): only MIN_GAP_SECONDS, as before.
MOVED_MINUTES = 15
# Under this much of the allowance left, few new starts fit before the reset (infrahold.ALLOWANCE_FLOOR; kept equal by a test).
START_FLOOR = 1500
QUIET_MINUTES = 20
# Those two are the price of GitHub's allowance, so they hold only while a Plan costs some: at least CHEAP_PLAN_CALLS counted
# calls (`_counted`: GitHub's alone; what the lab's forge and the store are asked is never in it), by the median of the recent
# full Plans, or with fewer than KNOWN_PLANS of them known. Under that only MIN_GAP_SECONDS holds, and what limits the rhythm
# on the lab's forge is a full Plan's own length (490 to 560 s on 25 December 2026, mostly waiting for GitHub) and one tick at a time.
CHEAP_PLAN_CALLS = 200
KNOWN_PLANS = 3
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
    # When under the reserve: the calls left and when the allowance returns (the
    # founders' channel hears it, once a reset window: agentlib/alertevents.py).
    left: int | None = None
    reset: datetime | None = None


def _counted(entry: dict) -> int:
    """What a Plan's line says the rate limit counted: its REST calls less
    the ones GitHub answered 304."""
    return max(0, int(entry.get("rest") or 0) - int(entry.get("not_modified") or 0))


def decide(entries: list, by: str, now: datetime, tick_minutes: int, reserve: int, moved: bool | None = None,
           refused: list | None = None, need: int = 0, live: dict | None = None) -> Pace:
    """The pace for a tick woken by `by` at `now`, from the Plan cost
    ledger's lines (plancost.entries, any order). `moved`: whether a work or
    review run ended, or a new event rang the doorbell, since the last full
    Plan began (None: not known). `refused`: the starts Act refused
    (agentlib/refusedstarts.py `entries`). `need`: what the runs going still
    need of the allowance before it returns. `live`: {remaining, reset}, what
    GitHub says is left now; without it, the last line's."""
    lines = sorted((e for e in entries if e.get("at")), key=lambda e: e["at"])
    full = [e for e in lines if e.get("outcome") == "ok" and not e.get("yielded")]
    if full and now - full[-1]["at"] < timedelta(seconds=MIN_GAP_SECONDS):
        ago = int((now - full[-1]["at"]).total_seconds())
        return Pace(False, "too_soon", f"the last full Plan began {ago} s ago (less than {MIN_GAP_SECONDS // 60} minutes): the next tick picks this up")
    known = [e for e in lines if (e.get("rate") or {}).get("core") and e["rate"]["core"].get("reset")]
    core = live or (known[-1]["rate"]["core"] if known else None)
    reset = core["reset"] if core else None
    costs = [_counted(e) for e in [e for e in full if not e.get("short")][-RECENT_PLANS:]]       # a short one asks less than a round costs
    cost = statistics.median(costs) if costs else 0
    # The least a Plan may begin with: its own cost and the runs' share, or the reserve when that is more.
    least = max(reserve, int(cost) + need)
    # The gap by what moved (MOVED_MINUTES, QUIET_MINUTES), whether or not the allowance is known or just reset; but
    # under the reserve the allowance decides first, whatever moved (Astra on #4845).
    under_reserve = bool(core) and reset > now and int(core["remaining"]) < least
    # The allowance reset since a Plan that read it under the start floor (infrahold.ALLOWANCE_FLOOR: every start held
    # until the reset): the next Plan starts the held work now, not a gap later. On 2026-12-22 06:28-06:51 UTC 106 ready
    # tickets were held that way with 20 slots free, and the tick after the reset yielded `too_soon` for 15 minutes more.
    # The last full Plan's own reading, not a later yielded tick's: was the hold on when it ran?
    last = ((full[-1].get("rate") or {}).get("core") or {}) if full else {}
    held_until_reset = (isinstance(last.get("remaining"), int) and last.get("reset") is not None and last["reset"] <= now
                        and last["remaining"] < START_FLOOR)
    # Or its Act refused starts for the allowance, whatever it read: they go now, by a Plan that judges each one anew.
    held_until_reset = held_until_reset or bool(full) and any(entry["run"] == full[-1].get("run") and entry["causes"].get("allowance") and entry["reset"] is not None
                                                              and entry["reset"] <= now for entry in refused or [])
    # Or a tick since then waited for the reset: the round it put off begins now, not a gap later.
    held_until_reset = held_until_reset or any(e["at"] > full[-1]["at"] and e.get("yielded") in ("no_allowance", "behind_pace") and e["rate"]["core"]["reset"] <= now for e in known if full)
    cheap = len(costs) >= KNOWN_PLANS and cost < CHEAP_PLAN_CALLS
    # The last Plan missed a ledger that only the session store holds, and the one before it didn't: this round does what it left.
    again = bool(full) and bool(full[-1].get("short")) and not (len(full) > 1 and full[-2].get("short"))
    if full and moved is not None and not cheap and not under_reserve and not held_until_reset and not again:
        gap = MOVED_MINUTES if moved else QUIET_MINUTES
        ago = now - full[-1]["at"]
        if ago < timedelta(minutes=gap):
            what = "work moved since" if moved else "nothing ended and no new event since"
            return Pace(False, "too_soon", f"the last full Plan began {int(ago.total_seconds() // 60)} min ago and {what}: the next "
                                           f"after {gap} minutes (MOVED_MINUTES, QUIET_MINUTES)")
    if core is None:
        return Pace(True, "", "no Plan cost line says the allowance yet: a full Plan")
    if reset <= now:
        return Pace(True, "", f"the allowance was reset at {reset:%H:%M} UTC: a full Plan")
    left = int(core["remaining"])
    # A woken tick when no full Plan ran for a whole beat is the beat's Plan:
    # GitHub keeps one tick waiting, and a wake that comes after the
    # heartbeat's dispatch takes its place, so the heartbeat's own tick may
    # never come while runs keep ending. So is the one after a short Plan.
    beat_due = not full or now - full[-1]["at"] >= timedelta(minutes=tick_minutes) or again
    if left < least:
        why = "behind_pace" if by in WOKEN and not beat_due else "no_allowance"
        kept = f"the {reserve} kept for runs' publishes" if left < reserve else f"the {int(cost)} a Plan costs and the {need} the runs going still need"
        return Pace(False, why, f"{left} of the allowance left, under {kept}, until {reset:%H:%M} UTC; the next full Plan begins with the first tick after that",
                    left, reset)
    if by not in WOKEN:
        return Pace(True, "", f"a scheduled tick, {left} of the allowance left: a full Plan")
    if beat_due:
        return Pace(True, "", f"woken ({by}), and no full Plan ran in the last {tick_minutes} minutes: the beat's Plan, {left} of the allowance left")
    if not costs:
        return Pace(True, "", "no full Plan's cost is known yet: a full Plan")
    scheduled = int((reset - now).total_seconds() // (tick_minutes * 60))
    needed = cost * (scheduled + 1)
    if left - reserve >= needed:
        return Pace(True, "", f"woken ({by}): {left} left covers this Plan and the {scheduled} scheduled before {reset:%H:%M} UTC "
                              f"({cost:.0f} each) and the {reserve} kept for publishes")
    return Pace(False, "behind_pace", f"woken ({by}): {left} left would not cover this Plan and the {scheduled} scheduled before "
                                       f"{reset:%H:%M} UTC ({cost:.0f} each) and the {reserve} kept for publishes; the scheduled tick does the work")


def since(now: datetime) -> datetime:
    return (now - LOOK_BACK).astimezone(timezone.utc)
