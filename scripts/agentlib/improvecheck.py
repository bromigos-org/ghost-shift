"""The weekly improvement check (docs/shift-doctor.md, "How we're improving:
the weekly check"): the system names its own worst bottleneck by the time it
cost in the last whole week, files the fix as a decision-ready ticket for
the lead and the ghosts, and keeps it open until that number has halved.

It reads the same numbers as the Dashboard's "How we're improving" card (the
session store's `/v1/improving`, this business's, fetched by the run's
`ledgers` job), never its own. The time lost it compares, in hours a week:

  - waiting at each step of the stuck middle (review, merge, the lab pin, the
    roll-out, the publish): the hours sessions' states said they waited there;
  - CI jobs waiting for a runner: every job's wait added up (the lab's
    Prometheus, through the store).

The largest of those at or over FLOOR_HOURS is named. Its ticket carries the
number it targets and its value that week (the mark the store reads to show
"fixes this month and what each moved"); its target is half that value. It
stays a finding while the newest week is still over the target, so its
ticket closes itself once the fix holds (agentlib/doctorclose.py: a rebound
or a run without numbers before then holds it again); a fixed one rests REST_DAYS (two whole weeks: the store measures the fix in the
first whole week after its merge) before it may be named again. At most
MAX_OPEN at once: a new bottleneck waits until one of those is fixed.

Code decides; no model reads the numbers. Standard library only.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

__all__ = ["FLOOR_HOURS", "MAX_OPEN", "REST_DAYS", "MARK_RE", "split_mark", "STEPS", "candidates", "plan", "mark", "body", "title"]

FLOOR_HOURS = 24.0
MAX_OPEN = 3
REST_DAYS = 14
STEPS = ("review", "merge", "pin", "roll", "publish")
STEP_WORDS = {"review": "review", "merge": "the merge", "pin": "the lab pin", "roll": "the roll-out", "publish": "the publish"}
# What each bottleneck is, in the ticket's words, and where to start looking.
WORDS = {
    "hours.review": ("waits at review", "the review model's queue and its answers: the Reviews ledger's waits, and why a verdict is late"),
    "hours.merge": ("waits at the merge", "the merge lines: what holds an approved change before it merges (the line's red or held entries, "
                                         "a required check that is slow or missing)"),
    "hours.pin": ("waits for the lab pin", "the pin bot and the image workflows (projects.yml `lab_charts`, the `pins` check)"),
    "hours.roll": ("waits for the roll-out", "the lab's sync of pinned digests (the `argo` and `failed_workloads` checks, lab/verify)"),
    "hours.publish": ("waits for the publish", "the release and package runs: what cancels or delays them (newer merges, a slow job, the cadence)"),
    "ci_waited_h": ("waits for a CI runner", "the runner pools: their size, what holds a runner (stuck pods, memory), which jobs wait longest"),
}


def _newest(values) -> float | None:
    if not isinstance(values, list) or not values:
        return None
    value = values[-1]
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def candidates(answer: dict | None) -> dict:
    """{bottleneck: hours lost in the newest whole week} from one company's
    answer; a bottleneck the answer has no number for is left out."""
    if not isinstance(answer, dict):
        return {}
    out = {}
    by_step = (answer.get("hours_by_step") or {}).get("all")
    week = by_step[-1] if isinstance(by_step, list) and by_step and isinstance(by_step[-1], dict) else {}
    for step in STEPS:
        value = week.get(step)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out[f"hours.{step}"] = float(value)
    ci = _newest(((answer.get("metrics") or {}).get("ci_waited_h") or {}).get("all"))
    if ci is not None:
        out["ci_waited_h"] = ci
    return out


def _week_to(answer: dict) -> str | None:
    for weeks in ((answer.get("weeks") or {}).get("by_company") or {}).values():
        if isinstance(weeks, list) and weeks and isinstance(weeks[-1], dict):
            return weeks[-1].get("to")
    return None


def plan(answer: dict | None, seen: dict | None, now: datetime) -> tuple[list, dict]:
    """(the bottlenecks to hold a ticket for, the state to keep). Each is
    {key, hours, before, target, week_to, filed_at}.

    A named bottleneck is held while its newest week is over its target, and
    also while the store could not be read (nothing says it is fixed). Under
    its target it is clearing: no finding, so the doctor counts its passes
    towards closing the ticket (agentlib/doctorclose.py); a rebound, or a run
    with no number, holds it again and so resets that count. After
    CLOSE_AFTER_PASSES runs in a row under target the ticket closes and the
    bottleneck rests REST_DAYS before it may be named again. The worst of
    this week, alone, is named when it is at or over FLOOR_HOURS, neither
    held, clearing nor resting, and fewer than MAX_OPEN are held or clearing."""
    from .doctor import CLOSE_AFTER_PASSES
    seen = {k: v for k, v in (seen or {}).items() if isinstance(v, dict) and k in WORDS}
    found = candidates(answer)
    held, clearing, resting = {}, {}, {}
    for key, entry in seen.items():
        if entry.get("fixed_at"):
            fixed = _time(entry["fixed_at"])
            if fixed is not None and (now - fixed).days < REST_DAYS:
                resting[key] = {"fixed_at": entry["fixed_at"]}
            continue
        base = {f: entry.get(f) for f in ("before", "target", "week_to", "filed_at")}
        hours, target = found.get(key), entry.get("target")
        if hours is None or not isinstance(target, (int, float)) or hours > target:
            held[key] = {**base, "hours": hours}
            continue
        passes = (entry.get("passes") or 0) + 1 if isinstance(entry.get("passes"), int) else 1
        if passes >= CLOSE_AFTER_PASSES:
            resting[key] = {"fixed_at": _iso(now)}
        else:
            clearing[key] = {**base, "passes": passes}
    busy = set(held) | set(clearing) | set(resting)
    # Only the week's one worst is ever named: while it is held, clearing or resting, nothing new is.
    over = sorted(((hours, key) for key, hours in found.items() if hours >= FLOOR_HOURS), reverse=True)
    if over and over[0][1] not in busy and len(held) + len(clearing) < MAX_OPEN:
        hours, key = over[0]
        # The target is exactly half of the number named (rounded only where it is shown).
        held[key] = {"hours": hours, "before": round(hours, 1), "target": round(hours, 1) / 2, "week_to": _week_to(answer or {}), "filed_at": _iso(now)}
    state = {k: {f: v[f] for f in ("before", "target", "week_to", "filed_at")} for k, v in held.items()}
    state.update(clearing)
    state.update(resting)
    return [{"key": key, **entry} for key, entry in sorted(held.items())], state


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _time(value) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


# The mark exactly as `mark` writes it, at the very end of a ticket's text:
# the one HTML comment a filed body keeps (schedule.py neutralises the rest).
MARK_RE = re.compile(r'\n*(<!-- improving \{"metric": "(?:hours\.(?:review|merge|pin|roll|publish)|ci_waited_h)", "before": [0-9]{1,9}(?:\.[0-9]{1,3})?, '
                     r'"week_to": (?:"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z"|null)\} -->)\s*\Z')


def split_mark(body: str) -> tuple[str, str]:
    """(the text before the mark, the mark) of a ticket body, or (body, '')
    when it does not end with a mark of exactly this shape."""
    found = MARK_RE.search(body or "")
    if not found:
        return body or "", ""
    return (body or "")[:found.start()], found.group(1)


def mark(entry: dict) -> str:
    """The line the store reads (sessions/improving.py `fix_of`)."""
    return "<!-- improving " + json.dumps({"metric": entry["key"], "before": entry["before"], "week_to": entry.get("week_to")},
                                          separators=(", ", ": ")) + " -->"


def _hours(value) -> str:
    return "no number" if value is None else f"{value:,.1f}".removesuffix(".0") + " hours"


def _exact(value) -> str:
    """A target as it is held: never rounded up past it (12.75, not 13)."""
    return f"{value:,.2f}".rstrip("0").rstrip(".") + " hours"


def title(entry: dict) -> str:
    what, _where = WORDS[entry["key"]]
    return f"Work {what} {_hours(entry['before'])} a week: halve it"


def body(entry: dict, answer: dict | None) -> str:
    """A decision-ready ticket (docs/ticket-style.md): why, the numbers,
    what done looks like, its size; the machine mark last."""
    what, where = WORDS[entry["key"]]
    found = candidates(answer)
    others = ", ".join(f"{WORDS[k][0]} {_hours(v)}" for k, v in sorted(found.items(), key=lambda x: -x[1]) if k != entry["key"]) or "none"
    trend = []
    if isinstance(answer, dict):
        if entry["key"] == "ci_waited_h":
            series = ((answer.get("metrics") or {}).get("ci_waited_h") or {}).get("all") or []
        else:
            step = entry["key"].split(".", 1)[1]
            series = [(w or {}).get(step) if isinstance(w, dict) else None for w in (answer.get("hours_by_step") or {}).get("all") or []]
        trend = ["-" if v is None else f"{v:,.0f}" for v in series]
    return (f"Of the time work lost last week, the most went here: work {what}, {_hours(entry['before'])} in the week to "
            f"{entry.get('week_to') or 'the last midnight'} (the Dashboard's \"How we're improving\", the session store's numbers).\n\n"
            f"## Why\n\nEvery hour here is merged or nearly finished work that is not yet on anyone's screen. It is the largest wait "
            f"this week; the others: {others}.\n\n"
            f"## The numbers\n\n- Hours a week, oldest to newest: {', '.join(trend) or 'not read'}.\n"
            f"- Where to start: {where}.\n\n"
            f"## Done when\n\nA whole week after the fix lands, this number is at most {_exact(entry['target'])} (half of "
            f"{_hours(entry['before'])}), with no line moved to make it so. The ticket closes itself when the shift doctor sees that.\n\n"
            f"## Size\n\nMedium: find the cause in the engine or the lab's code, fix it so the next change flows by itself; never move "
            f"work by hand. A ticket split from this one keeps the line below, so the Dashboard can show what the fix moved.\n\n{mark(entry)}")
