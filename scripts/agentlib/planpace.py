"""When each plan runs out, at the pace it is used (the shift doctor's
`plan_pace` check; docs/shift-doctor.md).

A plan is a week (a Claude account, the ChatGPT plan) or a calendar month (the
Copilot plan's credits, the paid Gemini cap) with a share used so far. The
pace is the last day's where the readings reach back that far, else the
window's average so far. A plan that would be empty well before its reset is
reported with the date, while there is still time to move work off it: on
2026-12-16 the Copilot plan was on course to end around the 23rd and nothing
said so.

Pure: no clock of its own, no network. Standard library only."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

WEEK = timedelta(days=7)
RECENT = timedelta(hours=36)        # how far back the last day's pace looks
RECENT_LEAST = timedelta(hours=20)  # and the least it must span, so a busy afternoon is not a day's pace
ELAPSED_LEAST = 0.1                 # of the window, before its average says anything
USED_LEAST = 0.1                    # a plan hardly touched is not reported
KEEP = timedelta(days=4)            # a month's readings kept between runs
STEP = timedelta(hours=3)           # one kept reading each
# An account filling from outside this company's runs (`outside`): a session on
# somebody's own computer signed in to it, or another company's ghosts. It shows
# only as a rise with no run of ours behind it.
OUTSIDE_WINDOW = timedelta(hours=6)     # how far back the rise is measured
OUTSIDE_LEAST = timedelta(minutes=75)   # and the least it must span
OUTSIDE_FRESH = timedelta(hours=2)      # an older last reading says nothing about now
OUTSIDE_RISE = 0.04                     # of the week, not ours, before it is worth a word
OUTSIDE_STEP = timedelta(minutes=20)    # an account's kept readings are closer together than a month's
OUTSIDE_MARGIN = timedelta(hours=12)    # full this long before its reset, or it is too near the reset to act on
# What our runs spend of an account's week: dollars of work at the model's list
# price for each hundredth. Account 1 moved 6 points for $89 of runs on
# 2026-12-16. A low figure: it counts more as ours, so this never cries wolf.
DOLLARS_A_POINT = 15.0


def month(at: datetime) -> tuple[datetime, datetime]:
    """The calendar month `at` is in, UTC: (its start, the next one's)."""
    start = at.astimezone(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start, (start + timedelta(days=32)).replace(day=1)


def margin(start: datetime, resets: datetime) -> timedelta:
    """How long before its reset a plan must run out to be worth a ticket:
    half a day of a week, two days of a month."""
    return timedelta(days=2) if resets - start > timedelta(days=8) else timedelta(hours=12)


def project(readings, start: datetime, resets: datetime) -> dict | None:
    """`readings`: [(when, share used)] of one window, any order. {used, at,
    start, resets, average, recent, pace (share a day), runs_out}, with
    `runs_out` None when the plan lasts. None when it is too early to say."""
    kept = sorted((at, float(used)) for at, used in readings if start <= at < resets)
    if not kept:
        return None
    at, used = kept[-1]
    days = (at - start) / timedelta(days=1)
    average = used / days if (at - start) >= ELAPSED_LEAST * (resets - start) else None
    recent = None
    for when, before in kept:
        if at - when <= RECENT:
            if at - when >= RECENT_LEAST and used >= before:
                recent = (used - before) / ((at - when) / timedelta(days=1))
            break
    pace = recent if recent is not None else average
    if pace is None:
        return None
    out = {"used": used, "at": at, "start": start, "resets": resets, "average": average, "recent": recent, "pace": pace, "runs_out": None}
    if used >= 1:
        out["runs_out"] = at
    elif pace > 0 and used >= USED_LEAST:
        ends = at + timedelta(days=min((1 - used) / pace, 400))
        out["runs_out"] = ends if ends < resets else None
    return out


def early(found: dict | None) -> bool:
    """Does it run out far enough before its reset to act on?"""
    return bool(found) and found["runs_out"] is not None and found["resets"] - found["runs_out"] >= margin(found["start"], found["resets"])


def none_left(projections) -> tuple | None:
    """For a pool of accounts: the first time when none of them has room,
    (from, until), or None. An account without a projection has room."""
    projections = list(projections)
    if not projections or any(p is None or p["runs_out"] is None for p in projections):
        return None
    begins = max(p["runs_out"] for p in projections)
    ends = min(p["resets"] for p in projections)
    return (begins, ends) if ends - begins >= timedelta(hours=12) else None


def outside(readings, spent, start: datetime, resets: datetime, now: datetime) -> dict | None:
    """An account's recent rise and how much of it was not ours: {used, at,
    hours, rise, ours, outside, runs, dollars, per_hour, full_at}, or None
    when the readings say nothing yet. `readings`: [(when, share used)] of
    this window; `spent`: [(when a run of ours on it ended, its dollars at
    list price)]. A run's whole cost counts when it ended in the stretch;
    `runs` and `dollars` are those run records, what `ours` comes from."""
    rows = sorted((at, float(used)) for at, used in readings if start <= at < resets)
    if len(rows) < 2 or now - rows[-1][0] > OUTSIDE_FRESH:
        return None
    at, used = rows[-1]
    rows = [(when, share) for when, share in rows if at - when <= OUTSIDE_WINDOW]
    first, before = rows[0]
    if at - first < OUTSIDE_LEAST:
        return None
    hours, rise = (at - first) / timedelta(hours=1), max(0.0, used - before)
    records = [dollars for when, dollars in spent if first < when <= at]
    ours = min(rise, sum(records) / DOLLARS_A_POINT / 100)
    pace = rise / hours
    return {"used": used, "at": at, "hours": hours, "rise": rise, "ours": ours, "outside": rise - ours, "runs": len(records), "dollars": sum(records),
            "per_hour": pace, "resets": resets,
            "full_at": at + timedelta(hours=min((1 - used) / pace, 24 * 8)) if pace > 0 else None}


def from_outside(found: dict | None) -> bool:
    """Is the account filling mostly from outside, to be full well before its reset?"""
    return (bool(found) and found["outside"] >= OUTSIDE_RISE and found["outside"] >= found["rise"] / 2 and found["full_at"] is not None
            and found["resets"] - found["full_at"] >= OUTSIDE_MARGIN)


def keep(history, at: datetime, used: float, step: timedelta = STEP) -> list:
    """The kept readings of a plan with this one: [[when, share]], one for
    each `step`, KEEP back."""
    rows = [r for r in history if isinstance(r, (list, tuple)) and len(r) == 2] if isinstance(history, list) else []
    stamp = at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    for row in rows:
        when = parse(row[0])
        if when is not None and at - KEEP <= when < at and isinstance(row[1], (int, float)) and not isinstance(row[1], bool):
            out.append([row[0], row[1]])
    if out and at - parse(out[-1][0]) < step:
        return out
    return [*out, [stamp, round(used, 5)]]


def parse(text) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None
