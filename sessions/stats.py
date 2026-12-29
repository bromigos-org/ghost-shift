"""Statistics for the dashboards: `GET /v1/stats` (docs/sessions.md,
"Statistics").

Part of the session store's image, beside sessions.py, overview.py and
tracker.py. Standard library only, and nothing of sessions.py: the store
hands in what it needs (the pool, the tenants, the person, the clock, and
the open requests the person may answer), as for overview.py.

Every figure is computed from what the store already holds (its events,
the job catalog and the tracker projection), one company at a time, each
under that company's own row-level security (`as_tenant`): an answer that
covers several companies is several reads put side by side, never one query
across them. Nothing here is estimated. A block the store cannot fill from
what it holds says so (`state: unavailable`, with the reason and what would
have to be sent to fill it); a figure the dashboard cannot trust is worse
than a gap.

Every number carries the things behind it (`items`), so a click opens them,
and every rate carries its numerator and its denominator. The definitions
are in the docs and held by sessions/tests/test_stats.py.

No decision reads any of it. Display only.
"""

from __future__ import annotations

import threading
import time as _time
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone

import overview  # beside this file (standard library only, like this one)
import learning  # beside this file: the lead's learning of the owner's answers
import keeping  # the card keeper's verdicts (docs/sessions.md, "The card keeper")
import sources
import tracker

__all__ = ["stats", "Cache", "fleet_of", "fleet_block", "FLEET_TICKS", "MIN_DAYS", "MAX_DAYS", "DEFAULT_DAYS", "BUCKETS", "MAX_ITEMS", "MAX_CYCLE_ITEMS", "LATE_AFTER", "CACHE_SECONDS",
           "classify_wait", "passes", "decisive", "percentile"]

UTC = timezone.utc
MIN_DAYS, MAX_DAYS, DEFAULT_DAYS = 7, 90, 28
BUCKETS = ("day", "week")
# Each list of items is cut here (`truncated: true`); the number beside it is
# always the true count. The cycle-time list feeds a histogram, so it keeps more.
MAX_ITEMS = 50
MAX_CYCLE_ITEMS = 500
# A scheduled run counts as late when it started more than this after its
# time: the tick looks every ten minutes, so two ticks.
LATE_AFTER = timedelta(minutes=20)
# A run is matched to the time it was for if it started at most this before it
# (the calendar's rule, overview._calendar_one).
EARLY = timedelta(minutes=10)
CACHE_SECONDS = 60
# The fleet row's ticks: the last two hours (docs/sessions.md, "The fleet").
FLEET_TICKS = timedelta(hours=2)
MAX_FLEET_TICKS = 500
# A session's kinds that are work (the Command Center's).
WORK_KINDS = ("fleet_task", "review", "machine_job", "interactive")
# Where a session came from, by the words the store holds (the feed's `origin`
# on its states, else the work item's `origin` where a writer set it).
PERSON_ORIGINS = ("owner", "lead", "machine", "interactive")
SELF_ORIGINS = ("schedule",)
TRACKER_ORIGINS = ("plane", "linear")
# The label the system puts on everything it files (docs/tickets.md).
SYSTEM_LABEL = "agent-filed"


# ------------------------------------------------------------------ small parts

def iso(moment: datetime | None) -> str | None:
    return overview.iso(moment)


def percentile(values: list, fraction: float) -> int | None:
    """The nearest-rank percentile of whole seconds (p50 is the median's
    lower middle for an even count): a value that occurred, never one
    interpolated between two."""
    values = sorted(values)
    if not values:
        return None
    rank = max(1, -(-len(values) * fraction // 1))
    return int(values[int(rank) - 1])


def _short(short) -> str | None:
    return f"GS-{short}" if short is not None else None


def session_item(slug: str, session_id: str, short, title: str | None = None, kind: str | None = None) -> dict:
    """What a click opens: every item has `company`, `session_id`,
    `short_id` and `title` (the plain title the store serves elsewhere, or
    what the session is and its number), and `open`, its route."""
    return {"kind": "session", "company": slug, "session_id": session_id, "short_id": _short(short),
            "title": title or overview.untitled(kind or "fleet_task", short), "open": f"/c/{slug}/s/{session_id}"}


def listed(items: list, cap: int = MAX_ITEMS) -> dict:
    """A number and the things behind it: the true count, the first `cap`."""
    return {"count": len(items), "items": items[:cap], "truncated": len(items) > cap}


def rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 3) if denominator else None


def classify_wait(payload: dict) -> str:
    """What a session's state says it waits on, as cycle time counts it:
    `person` (a person must act: Needs you, Proposed, or waiting on the
    owner), `review` (the review model reviewing, or waiting for it to
    answer), `queue` (no free slot, an account's usage window, a scheduled
    time), else `ghost` (the ghost is on it, or nothing says otherwise)."""
    lane, actor, on = payload.get("lane"), payload.get("next_actor"), payload.get("waiting_on")
    phrase = str(payload.get("phrase") or "")
    if lane in ("needs_you", "lead", "proposed") or actor == "owner" or on == "owner":
        return "person"
    if actor == "reviewer" or on == "reviewer":
        return "review"
    if actor in ("quota", "schedule") or on in ("free_slot", "account_reset", "schedule") or (lane == "waiting" and phrase.startswith("Queued")):
        return "queue"
    return "ghost"


def decisive(payload: dict) -> bool:
    """A verdict that is a review's outcome: the gate's or the second
    reviewer's approve or request for changes. Not `unavailable` (the review
    model did not answer), not the system's own checks."""
    return (payload.get("reviewer") in ("gate", "second") and payload.get("verdict") in ("approve", "request_changes")
            and payload.get("error") != "checks")


def passes(payload: dict) -> bool:
    """The engine's own rule for a verdict that lets the change through
    (markers.ReviewEntry.mergeable): approve with risk low. Anything else
    decisive starts a fix round."""
    return payload.get("verdict") == "approve" and payload.get("risk") == "low"


def rounds_of(verdicts: list) -> list:
    """A session's review rounds, in order: its decisive verdicts grouped by
    the commit they judged (the gate and a second reviewer on one commit are
    one round). [(first verdict's time, passed)]."""
    rounds: dict = {}
    order = []
    for n, (at, payload) in enumerate(verdicts):
        if not decisive(payload):
            continue
        key = payload.get("sha") or f"#{n}"
        if key not in rounds:
            rounds[key] = [at, True]
            order.append(key)
        rounds[key][1] = rounds[key][1] and passes(payload)
    return [tuple(rounds[k]) for k in order]


def project_of(payload: dict) -> str | None:
    display = payload.get("display")
    if isinstance(display, str) and "#" in display:
        return display.split("#", 1)[0]
    return payload.get("repo")


# ------------------------------------------------------------------ the company

def company_zone(conn, tenant) -> tuple:
    """The company's time zone and where it came from, as the store's other
    answers have it: the one its tick sends with the tracker's index (the
    Command Center's "today"), else the one its scheduled jobs name most,
    else UTC."""
    tz = tracker.timezone_of(tracker.projects_of(conn, tenant))
    if tz:
        return tz, "tracker"
    named = Counter((row[2] or {}).get("timezone") for row in overview._schedule_rows(conn, tenant))
    named.pop(None, None)
    if named:
        return named.most_common(1)[0][0], "schedules"
    return "UTC", "default"


class Window:
    """One company's window: whole local days, from midnight `days` days
    before today to now, bucketed by day or by week (Monday to Sunday), in
    the company's time zone."""

    def __init__(self, tz_name: str, now: datetime, days: int, bucket: str):
        self.tz_name, self.tz = tz_name, overview.zone(tz_name)
        self.now, self.bucket = now, bucket
        self.today = now.astimezone(self.tz).date()
        self.first = self.today - timedelta(days=days)
        self.start = self.midnight(self.first)

    def midnight(self, day: date) -> datetime:
        return datetime.combine(day, time(0, 0), tzinfo=self.tz).astimezone(UTC)

    def day_of(self, moment: datetime) -> date:
        return moment.astimezone(self.tz).date()

    def key_of(self, moment: datetime) -> date:
        day = self.day_of(moment)
        return day if self.bucket == "day" else day - timedelta(days=day.weekday())

    def keys(self) -> list:
        out, day = [], self.first if self.bucket == "day" else self.first - timedelta(days=self.first.weekday())
        step = timedelta(days=1 if self.bucket == "day" else 7)
        while day <= self.today:
            out.append(day)
            day += step
        return out

    def partial(self, key: date) -> bool:
        if self.bucket == "day":
            return key == self.today
        return key < self.first or key + timedelta(days=6) >= self.today

    def inside(self, moment: datetime | None) -> bool:
        return moment is not None and self.start <= moment <= self.now


# ------------------------------------------------------------------ one company

def _first_starts(conn, tenant, session_ids: list) -> dict:
    """Each session's first work start (an `attempt.started` that is not a
    review's): {session_id: time}."""
    if not session_ids:
        return {}
    return dict(conn.execute(
        "SELECT session_id, min(occurred_at) FROM event WHERE tenant_id = %s AND session_id = ANY(%s) AND type = 'attempt.started' "
        "AND COALESCE(payload->>'mode', '') <> 'review' AND COALESCE(payload->>'workflow', '') <> 'review' GROUP BY session_id",
        (tenant.id, session_ids)).fetchall())


STATE_FIELDS = ("lane", "next_actor", "waiting_on", "flow_step", "origin", "phrase")


def _states(conn, tenant, session_ids: list) -> dict:
    """Each session's states in order: {session_id: [(time, what it said)]}, with only what is read here of it
    (STATE_FIELDS; of its phrase, whether it is queued). Whole payloads of a week's states, twice for one answer, were
    most of what this answer took of the store's memory (2026-12-22). One dict for all states that said the same."""
    out: dict = {}
    said: dict = {}
    if not session_ids:
        return out
    for session_id, occurred, *fields in conn.execute(
            "SELECT session_id, occurred_at, payload->>'lane', payload->>'next_actor', payload->>'waiting_on', payload->>'flow_step', "
            "payload->>'origin', CASE WHEN starts_with(payload->>'phrase', 'Queued') THEN 'Queued' END "
            "FROM event WHERE tenant_id = %s AND session_id = ANY(%s) AND type = 'state.changed' "
            "ORDER BY session_id, seq", (tenant.id, session_ids)):
        key = tuple(fields)
        if key not in said:
            said[key] = {name: value for name, value in zip(STATE_FIELDS, key) if value is not None}
        out.setdefault(session_id, []).append((occurred, said[key]))
    return out


def waits_between(states: list, start: datetime, end: datetime) -> dict | None:
    """Seconds of [start, end] each kind of wait took, from the session's
    states (each holds from its time until the next one's). None when the
    store holds no state of the session at or before `end`."""
    if not any(at <= end for at, _p in states):
        return None
    out = {"queue": 0.0, "review": 0.0, "person": 0.0, "ghost": 0.0}
    for n, (at, payload) in enumerate(states):
        until = states[n + 1][0] if n + 1 < len(states) else end
        lo, hi = max(at, start), min(until, end)
        if hi > lo:
            out[classify_wait(payload)] += (hi - lo).total_seconds()
    covered = min((at for at, _p in states), default=end)
    if covered > start:
        # Before the first state the store holds: nothing says what it waited on.
        out["ghost"] += (min(covered, end) - start).total_seconds()
    return {k: int(v) for k, v in out.items()}


def _sessions(conn, tenant, session_ids: list) -> dict:
    """{session_id: (short_id, kind, title, ghost id, work origin)}."""
    if not session_ids:
        return {}
    return {row[0]: row[1:] for row in conn.execute(
        "SELECT s.id, s.short_id, s.kind, w.title, s.ghost->>'id', w.origin FROM session s "
        "JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id WHERE s.tenant_id = %s AND s.id = ANY(%s)", (tenant.id, session_ids)).fetchall()}


def _landed(conn, tenant, window: Window) -> tuple:
    merged, closed = [], []
    for session_id, seq, kind, occurred, payload in conn.execute(
            "SELECT session_id, seq, type, occurred_at, payload FROM event WHERE tenant_id = %s AND type IN ('pr.merged', 'pr.closed') "
            "AND occurred_at >= %s AND occurred_at <= %s ORDER BY occurred_at, session_id, seq", (tenant.id, window.start, window.now)).fetchall():
        (merged if kind == "pr.merged" else closed).append((session_id, seq, occurred, payload or {}))
    return merged, closed


# Where a card stands between worked on and fully done (sessions.py FLOW_STEPS):
# the stuck middle's steps, in the order a change meets them, and the end.
FLOW_MIDDLE = ("review", "merge", "pin", "roll", "publish", "check")


def _flow(conn, tenant, window: Window, item) -> dict:
    """Worked on -> fully done (docs/sessions.md, "Statistics", `flow`): for
    each bucket, the work sessions a ghost started in it (an `attempt.started`
    that is not a review's) and, of those, the ones whose latest state says
    `flow_step` live (their change runs and its Done when passed, or cannot be
    checked); and the stuck middle, the sessions of the window whose latest
    state waits at a step. `known`: whether any state here carried a step."""
    worked: dict = {}
    for session_id, occurred in conn.execute(
            "SELECT e.session_id, e.occurred_at FROM event e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
            "WHERE e.tenant_id = %s AND e.type = 'attempt.started' AND e.occurred_at >= %s AND e.occurred_at <= %s AND s.kind = ANY(%s) "
            "AND COALESCE(e.payload->>'mode', '') <> 'review' AND COALESCE(e.payload->>'workflow', '') <> 'review'",
            (tenant.id, window.start, window.now, list(WORK_KINDS))).fetchall():
        worked.setdefault(window.key_of(occurred), set()).add(session_id)
    merged = [row[0] for row in conn.execute(
        "SELECT DISTINCT session_id FROM event WHERE tenant_id = %s AND type = 'pr.merged' AND occurred_at >= %s AND occurred_at <= %s",
        (tenant.id, window.start, window.now)).fetchall()]
    everyone = sorted({s for found in worked.values() for s in found} | set(merged))
    states_of = _states(conn, tenant, everyone)
    latest = {s: found[-1][1] for s, found in states_of.items() if found}
    step = {s: p.get("flow_step") for s, p in latest.items()}
    known = any(v for v in step.values())
    series = []
    for key in window.keys():
        found = sorted(worked.get(key, set()))
        series.append({"at": key.isoformat(), "company": tenant.slug, "partial": window.partial(key), "worked_on": listed([item(s) for s in found]),
                       "fully_done": listed([item(s) for s in found if step.get(s) == "live"])})
    middle = {name: [item(s) for s in everyone if step.get(s) == name] for name in FLOW_MIDDLE}
    # Since when each waits at its step: the first of its latest states that all say that step.
    since: dict = {}
    for s, found in states_of.items():
        here = step.get(s)
        if here not in FLOW_MIDDLE:
            continue
        for occurred, payload in reversed(found):
            if payload.get("flow_step") != here:
                break
            since[s] = occurred
    oldest = {}
    for name in FLOW_MIDDLE:
        waiting = [(since[s], s) for s in everyone if step.get(s) == name and s in since]
        if waiting:
            at, s = min(waiting)
            # `_at` keeps the full time for comparing across companies; the answer drops it
            oldest[name] = {"since": iso(at), "item": item(s), "_at": at}
    every_worked = sorted({s for found in worked.values() for s in found})
    return {"known": known, "series": series, "middle": middle, "oldest": oldest, "worked_on": [item(s) for s in every_worked],
            "fully_done": [item(s) for s in every_worked if step.get(s) == "live"]}


def _one(conn, tenant, role, sub, now: datetime, days: int, bucket: str, request_rows: list) -> dict:
    slug = tenant.slug
    tz_name, tz_source = company_zone(conn, tenant)
    window = Window(tz_name, now, days, bucket)
    history = conn.execute("SELECT min(occurred_at) FROM event WHERE tenant_id = %s AND type IN ('attempt.started', 'pr.merged', 'review.verdict')",
                           (tenant.id,)).fetchone()[0]

    # -- what landed -------------------------------------------------------
    merged, closed = _landed(conn, tenant, window)
    # -- who started what in the window -----------------------------------
    candidates = [row[0] for row in conn.execute(
        "SELECT DISTINCT session_id FROM event WHERE tenant_id = %s AND type = 'attempt.started' AND occurred_at >= %s AND occurred_at <= %s "
        "AND COALESCE(payload->>'mode', '') <> 'review' AND COALESCE(payload->>'workflow', '') <> 'review'",
        (tenant.id, window.start, window.now)).fetchall()]
    verdict_sessions = [row[0] for row in conn.execute(
        "SELECT DISTINCT session_id FROM event WHERE tenant_id = %s AND type = 'review.verdict' AND occurred_at >= %s AND occurred_at <= %s",
        (tenant.id, window.start, window.now)).fetchall()]
    finished = sorted({m[0] for m in merged} | {c[0] for c in closed})
    every = sorted(set(candidates) | set(verdict_sessions) | set(finished))
    info = _sessions(conn, tenant, every)
    starts = _first_starts(conn, tenant, sorted(set(candidates) | set(finished)))
    started = sorted(s for s in candidates if window.inside(starts.get(s)) and info.get(s, (None, None))[1] in WORK_KINDS)
    states = _states(conn, tenant, sorted(set(started) | set(finished)))

    def item(session_id: str) -> dict:
        short, kind, title = (info.get(session_id) or (None, "fleet_task", None))[:3]
        return session_item(slug, session_id, short, title, kind or "fleet_task")

    keys = window.keys()
    by_bucket = {k: [] for k in keys}
    by_project: dict = {}
    by_ghost: dict = {}
    for session_id, _seq, occurred, payload in merged:
        it = {**item(session_id), "at": iso(occurred), "pr": payload.get("display")}
        by_bucket.setdefault(window.key_of(occurred), []).append(it)
        by_project.setdefault(project_of(payload), []).append(it)
        by_ghost.setdefault((info.get(session_id) or (None,) * 4)[3], []).append(it)
    landed = {
        "series": [{"at": k.isoformat(), "company": slug, "partial": window.partial(k), **listed(by_bucket.get(k, []))} for k in keys],
        "by_project": [{"company": slug, "project": p, **listed(v)} for p, v in sorted(by_project.items(), key=lambda x: (-len(x[1]), x[0] or ""))],
        "by_ghost": [{"company": slug, "ghost": g, **listed(v)} for g, v in sorted(by_ghost.items(), key=lambda x: (-len(x[1]), x[0] or ""))],
        "merged": listed([{**item(s), "at": iso(o), "pr": p.get("display")} for s, _q, o, p in merged]),
        "closed": listed([{**item(s), "at": iso(o), "pr": p.get("display")} for s, _q, o, p in closed]),
    }

    # -- cycle time: first work start to merge ----------------------------
    cycle, no_start = [], []
    for session_id, _seq, occurred, _payload in merged:
        first = starts.get(session_id)
        if first is None or first > occurred:
            no_start.append(item(session_id))
            continue
        waits = waits_between(states.get(session_id, []), first, occurred)
        elapsed = int((occurred - first).total_seconds())
        entry = {**item(session_id), "started_at": iso(first), "merged_at": iso(occurred), "elapsed_s": elapsed}
        if waits is None:
            entry.update(active_s=elapsed, waits=None)
        else:
            entry.update(active_s=max(0, elapsed - waits["queue"] - waits["review"] - waits["person"]),
                         waits={"queue_s": waits["queue"], "review_s": waits["review"], "person_s": waits["person"]})
        cycle.append(entry)

    # -- review: first pass, rounds after the first -------------------------
    verdicts: dict = {}
    looked = sorted(set(verdict_sessions) | set(finished))
    if looked:
        for session_id, occurred, payload in conn.execute(
                "SELECT session_id, occurred_at, payload FROM event WHERE tenant_id = %s AND session_id = ANY(%s) AND type = 'review.verdict' "
                "ORDER BY session_id, occurred_at, seq", (tenant.id, looked)).fetchall():
            verdicts.setdefault(session_id, []).append((occurred, payload or {}))
    rounds = {s: rounds_of(v) for s, v in verdicts.items()}
    first_passed, first_failed = [], []
    for session_id in sorted(rounds, key=lambda s: rounds[s][0][0] if rounds[s] else now):
        found = rounds[session_id]
        if found and window.inside(found[0][0]):
            (first_passed if found[0][1] else first_failed).append(item(session_id))
    fix: dict = {}
    for session_id in finished:
        found = rounds.get(session_id) or []
        if found:
            fix.setdefault(len(found) - 1, []).append(item(session_id))

    # -- stuck and origin, over the work started in the window -------------
    stuck = [item(s) for s in started if any(p.get("lane") in ("needs_you", "lead") and at >= starts[s] for at, p in states.get(s, []))]
    origins = _origins(conn, tenant, started, info, states)

    return {
        "slug": slug, "window": window, "tz_source": tz_source, "history_from": history,
        "landed": landed, "cycle": cycle, "no_start": no_start,
        "first_passed": first_passed, "first_failed": first_failed, "fix": fix,
        "started": [item(s) for s in started], "stuck": stuck, "origins": origins,
        "schedules": _schedules(conn, tenant, window, role),
        "projects": _projects(conn, tenant, role),
        "roadmap": _roadmap(conn, tenant, window),
        "quota": _quota(conn, tenant, now),
        "accounts": _accounts(conn, tenant, now),
        "fleet": _fleet(conn, tenant, now),
        "shipped": _shipped(conn, tenant, window, merged, item),
        "waiting": _waiting(conn, tenant, role, sub, now, request_rows),
        "learning": [{"company": slug, **k} for k in learning.kinds(conn, tenant.id)],
        "keeper": {"company": slug, **keeping.summary(conn, tenant.id, window.start, window.now, now)},
        "flow": _flow(conn, tenant, window, item),
    }


def _origins(conn, tenant, started: list, info: dict, states: dict) -> dict:
    """Who started each piece of work: `person`, `self` or `unknown`, each
    with the store's reason."""
    out = {"person": [], "self": [], "unknown": []}
    refs: dict = {}
    if started:
        for entity, native in conn.execute(
                "SELECT entity_id, native_id FROM provider_ref WHERE tenant_id = %s AND entity_id = ANY(%s) AND provider IN ('plane', 'linear') "
                "AND native_kind = 'ref'", (tenant.id, started)).fetchall():
            refs.setdefault(entity, native)
    by_ref = {}
    if refs:
        for item_ in tracker.entries(conn, tenant)["item"]:
            if item_.get("ref"):
                by_ref[item_["ref"]] = item_
    for session_id in started:
        short, kind, title, _ghost, work_origin = info[session_id]
        said = next((p.get("origin") for _at, p in reversed(states.get(session_id, [])) if p.get("origin")), None)
        origin = said or (work_origin if work_origin != "owner" else None)
        entry = session_item(tenant.slug, session_id, short, title, kind)
        if origin in PERSON_ORIGINS:
            out["person"].append({**entry, "why": origin})
        elif origin in SELF_ORIGINS:
            out["self"].append({**entry, "why": origin})
        elif origin in TRACKER_ORIGINS:
            found = by_ref.get(refs.get(session_id))
            if found is None:
                out["unknown"].append({**entry, "why": f"{origin}: item not in the index"})
            elif SYSTEM_LABEL in (found.get("labels") or []) or found.get("intake") is not None:
                out["self"].append({**entry, "why": f"{origin}: filed by the system", "ref": found.get("ref")})
            else:
                out["person"].append({**entry, "why": f"{origin}: written by a person", "ref": found.get("ref")})
        else:
            out["unknown"].append({**entry, "why": origin or "not said"})
    return out


def _schedules(conn, tenant, window: Window, role=None) -> list:
    """Each job's runs in the window, from the runs the catalog saw: how many,
    failed, late (started more than LATE_AFTER after its time), missed (the
    calendar's rule: a time whose window passed with no run, once the job was
    in the catalog), and its last run."""
    rows = [r for r in overview._schedule_rows(conn, tenant, include_removed=True, role=role) if (r[8] is None or r[8] >= window.start)
            and (r[2] or {}).get("kind") != "automation"]
    if not rows:
        return []
    runs: dict = {}
    words_of: dict = {}
    for job, at, result, words, tickets in conn.execute(
            "SELECT schedule_id, at, result, words, tickets FROM schedule_run WHERE tenant_id = %s AND at >= %s AND at <= %s ORDER BY at",
            (tenant.id, window.start - timedelta(hours=24), window.now)).fetchall():
        runs.setdefault(job, []).append((at, result))
        words_of[(job, at)] = (words, tickets)
    shorts = dict(conn.execute("SELECT id, short_id FROM session WHERE tenant_id = %s AND id = ANY(%s)", (tenant.id, [r[1] for r in rows])).fetchall())
    wrote = _wrote(conn, tenant, window.now)
    out = []
    for job, session_id, definition, enabled, _next, last, registered, _updated, removed in rows:
        definition = definition or {}
        when, tz_name = definition.get("when") or "", definition.get("timezone")
        hold = timedelta(hours=definition.get("window_hours") or overview.DEFAULT_WINDOW_HOURS)
        mine = [(at, result) for at, result in runs.get(job, []) if window.start <= at <= window.now and result != "missed"]
        late = []
        for at, result in mine:
            times = overview.occurrences(when, tz_name, at - hold, at + EARLY + timedelta(seconds=1))
            if times and at - times[-1] > LATE_AFTER:
                late.append({"at": iso(at), "result": result, "for": iso(times[-1]), "late_s": int((at - times[-1]).total_seconds())})
        # Missed, as the calendar has it: a run the feed itself reported
        # missed, and (not for an hourly job, whose run is due any time in its
        # hour) a time whose window passed with no run at all.
        missed = [iso(at) for at, result in runs.get(job, []) if window.start <= at <= window.now and result == "missed"]
        hourly = (overview.parse_when(when) or ("",))[0] == "hourly"
        if enabled and not hourly:
            since = max(window.start, registered)
            started_at = [at for at, _r in runs.get(job, [])]
            for moment in overview.occurrences(when, tz_name, since, min(window.now, (removed or window.now), window.now - hold)):
                if not any(moment - EARLY <= at <= moment + hold for at in started_at):
                    missed.append(iso(moment))
        missed.sort()
        failed = [{"at": iso(at), "result": result} for at, result in mine if result == "failed"]
        # What each finished run came to, from the engine's fixed words
        # (agentlib/feed.py): found something, a repeat, or checked with
        # nothing new (no model ran); unknown for a run from before the marks.
        outcome = Counter(found_of(r, *words_of.get((job, at), (None, None))) for at, r in mine if r in ("filed", "nothing"))
        finished = sum(outcome.values())
        counted = max(window.now - max(window.start, registered), timedelta(hours=1))
        out.append({
            "company": tenant.slug, "id": job, "title": definition.get("title") or job, "kind": definition.get("kind") or "digest",
            "when": when, "enabled": bool(enabled), "removed_at": iso(removed), "counted_from": iso(max(window.start, registered)),
            "runs": len(mine), "filed": sum(1 for _a, r in mine if r == "filed"), "nothing": sum(1 for _a, r in mine if r == "nothing"),
            "running": sum(1 for _a, r in mine if r == "running"),
            "failed": {"count": len(failed), "at": [f["at"] for f in failed][:MAX_ITEMS], "truncated": len(failed) > MAX_ITEMS},
            "late": {"count": len(late), "runs": late[:MAX_ITEMS], "truncated": len(late) > MAX_ITEMS},
            "missed": {"count": len(missed), "at": missed[:MAX_ITEMS], "truncated": len(missed) > MAX_ITEMS, "times_checked": bool(enabled) and not hourly},
            "last": {"at": (last or {}).get("at"), "result": (last or {}).get("result"), "words": (last or {}).get("words")} if last else None,
            # For the dashboard: how often it runs, how much of that found
            # something, how much was skipped as unchanged, on which model.
            "runs_per_day": round(len(mine) / (counted.total_seconds() / 86400), 2),
            "planned_per_day": round(planned_per_day(when), 2),
            "found": {"found": outcome["found"], "repeat": outcome["repeat"], "skipped": outcome["skipped"], "unknown": outcome["unknown"], "of": finished,
                      "rate": rate(outcome["found"], finished - outcome["unknown"]), "skipped_rate": rate(outcome["skipped"], finished)},
            "model": definition.get("model"), "model_tier": definition.get("model_tier"),
            # Which model actually wrote each run of the last week (Claude, the
            # gateway's or the lab's), newest first, and the shares.
            "wrote": _wrote_of(wrote.get(job, [])),
            "items": [{"kind": "schedule", "company": tenant.slug, "schedule_id": job, "session_id": session_id, "short_id": _short(shorts.get(session_id)),
                       "title": definition.get("title") or job, "open": f"/c/{tenant.slug}/s/{session_id}"}],
        })
    return out


WROTE = ("claude", "gateway", "local")


def _wrote(conn, tenant, now: datetime) -> dict:
    """{job: [(at, which model wrote it)]} for the last week's runs, from the
    catalog's records (each run once, by its time)."""
    out: dict = {}
    for job, at, by in conn.execute(
            "SELECT DISTINCT payload->>'id', payload->'last_run'->>'at', payload->'last_run'->>'wrote' FROM event WHERE tenant_id = %s "
            "AND type IN ('schedule.registered', 'schedule.changed') AND occurred_at > %s AND occurred_at <= %s "
            "AND payload->'last_run'->>'wrote' IS NOT NULL", (tenant.id, now - timedelta(days=7), now)).fetchall():
        moment = overview.parse_time(at)
        if moment is not None and moment > now - timedelta(days=7) and by in WROTE:
            out.setdefault(job, []).append((moment, by))
    return out


def _wrote_of(runs: list) -> dict:
    runs = sorted(set(runs), reverse=True)
    counts = Counter(by for _at, by in runs)
    return {"runs": [{"at": iso(at), "by": by} for at, by in runs[:MAX_ITEMS]], "of": len(runs), "counts": {by: counts[by] for by in WROTE},
            "share": {by: rate(counts[by], len(runs)) for by in WROTE} if runs else None}


def found_of(result: str, words: str | None, tickets: int | None) -> str:
    """`found`, `repeat`, `skipped` or `unknown` for one finished run, from
    the engine's fixed words (agentlib/feed.py `schedules`)."""
    words = words or ""
    if result == "nothing":
        return "skipped" if words == "checked, nothing new" else "unknown"
    if (tickets or 0) > 0 or words.startswith("filed a digest and ") and not words.startswith("filed a digest and 0 ") or words == "a new digest":
        return "found"
    if words == "a digest that repeats the last one":
        return "repeat"
    return "unknown"


def planned_per_day(when: str) -> float:
    """How many runs a day `when` plans, on average over a week."""
    parsed = overview.parse_when(when)
    if parsed is None:
        return 0.0
    if parsed[0] == "hourly":
        return 24.0
    if parsed[0] == "monthly":
        return 12 / 365
    return len(parsed[1]) * len(overview.times_of(when)) / 7


PROJECT_FIELDS = ("status", "overall", "ci", "open_bugs", "untriaged_bugs", "days_since_release", "unreleased_commits", "docs_gaps", "checks")


def _projects(conn, tenant, role=None) -> dict:
    """Each project's health as the project keeper (a rota job) last read it,
    from the job catalog. A field it does not report is null, never a guess."""
    out = []
    rows = overview._schedule_rows(conn, tenant, role=role)
    shorts = dict(conn.execute("SELECT id, short_id FROM session WHERE tenant_id = %s AND id = ANY(%s)", (tenant.id, [r[1] for r in rows])).fetchall()) if rows else {}
    for job, session_id, definition, _enabled, _next, _last, _reg, _upd, _rem in rows:
        definition = definition or {}
        for reading in definition.get("projects") or []:
            if not isinstance(reading, dict) or not reading.get("project"):
                continue
            out.append({"company": tenant.slug, "project": reading["project"], **{f: reading.get(f) for f in PROJECT_FIELDS},
                        "as_of": reading.get("checked_at"), "source": definition.get("title") or job, "schedule_id": job,
                        "items": [{"kind": "schedule", "company": tenant.slug, "schedule_id": job, "session_id": session_id,
                                   "short_id": _short(shorts.get(session_id)), "title": definition.get("title") or job,
                                   "open": f"/c/{tenant.slug}/s/{session_id}"}]})
    return {"projects": out, "keeper": bool(out)}


def _tracker_item(slug: str, entry: dict) -> dict:
    """A tracker item: no session of its own (its `session_id` is null), its
    ref as its `short_id`, and its address in the tracker."""
    return {"kind": "tracker", "company": slug, "session_id": None, "short_id": entry.get("ref"), "ref": entry.get("ref"),
            "title": entry.get("title") or entry.get("ref"), "url": entry.get("url"), "done": entry.get("group") == "completed"}


def _roadmap(conn, tenant, window: Window) -> dict:
    """The tracker's cycles that overlap the window, with a daily burn-up
    rebuilt from the `tracker.cycle` events (the store writes one each time a
    cycle's numbers change), and its modules."""
    found = tracker.entries(conn, tenant)
    if not found["cycle"] and not found["module"] and not tracker.projects_of(conn, tenant):
        return {"tracker": False, "cycles": [], "modules": []}
    history: dict = {}
    if found["cycle"]:
        for occurred, payload in conn.execute(
                "SELECT occurred_at, payload FROM event WHERE tenant_id = %s AND type = 'tracker.cycle' AND occurred_at <= %s ORDER BY occurred_at, seq",
                (tenant.id, window.now)).fetchall():
            payload = payload or {}
            history.setdefault((payload.get("tracker"), payload.get("project"), payload.get("cycle")), []).append(
                (occurred, payload.get("done"), payload.get("total")))
    items = found["item"]
    cycles = []
    for cycle in found["cycle"]:
        start, end = tracker.parse_date(cycle.get("start")), tracker.parse_date(cycle.get("end"))
        if start is None or end is None or end < window.first or start > window.today:
            continue
        mine = [_tracker_item(tenant.slug, i) for i in items if i.get("cycle") == cycle.get("cycle") and i.get("project") == cycle["project"]]
        mine.sort(key=lambda i: (i["done"], i["ref"] or ""))
        records = history.get((cycle["tracker"], cycle["project"], cycle.get("cycle")), [])
        burnup, day = [], max(start, window.first)
        while day <= min(end, window.today):
            cut = window.midnight(day + timedelta(days=1)) if day < window.today else window.now
            known = [r for r in records if r[0] < cut]
            if known:
                burnup.append({"at": day.isoformat(), "done": known[-1][1], "total": known[-1][2], "partial": day == window.today})
            day += timedelta(days=1)
        cycles.append({"company": tenant.slug, "tracker": cycle["tracker"], "project": cycle["project"], "id": cycle.get("cycle"),
                       "name": cycle.get("name"), "start": cycle.get("start"), "end": cycle.get("end"), "total": cycle.get("total"), "done": cycle.get("done"),
                       "known_from": iso(records[0][0]) if records else None, "burnup": burnup,
                       "items": listed(mine), "items_done": sum(1 for i in mine if i["done"])})
    cycles.sort(key=lambda c: (c["end"] or "", c["name"] or ""))
    modules = []
    for module in found["module"]:
        names = {module.get("module"), module.get("name")} - {None}
        mine = [_tracker_item(tenant.slug, i) for i in items if i.get("project") == module["project"] and names & set(i.get("modules") or [])]
        mine.sort(key=lambda i: (i["done"], i["ref"] or ""))
        modules.append({"company": tenant.slug, "tracker": module["tracker"], "project": module["project"], "id": module.get("module"),
                        "name": module.get("name"), "status": module.get("status"), "start": module.get("start"), "target": module.get("target"),
                        "total": module.get("total"), "done": module.get("done"), "items": listed(mine)})
    modules.sort(key=lambda m: (m["project"], m["target"] is None, m["target"] or "", m["name"] or ""))
    return {"tracker": True, "cycles": cycles, "modules": modules}


def _accounts(conn, tenant, now: datetime) -> list:
    """Each model account's latest reading the store received (sources.py):
    whether it rests and until when, how much of its binding window it used,
    when that resets, and when the reading was taken."""
    out = []
    shorts = {}
    for session_id, received, payload in sources.usage(conn, tenant):
        if payload.get("engine") not in ("claude", "codex"):
            continue  # Copilot's credits and the lab's load are the plans' (sessions/plans.py), not an account's window
        if session_id not in shorts:
            row = conn.execute("SELECT short_id FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, session_id)).fetchone()
            shorts[session_id] = row[0] if row else None
        until = overview.parse_time(payload.get("until"))
        resting = payload.get("state") == "resting"
        label = payload.get("label") or f"account {payload.get('account')}"
        out.append({"company": tenant.slug, "engine": payload.get("engine"), "account": payload.get("account"), "label": label,
                    "state": payload.get("state"), "benched_until": iso(until) if resting and until is not None else None,
                    "used_pct": payload.get("used_pct"), "window": payload.get("window"), "resets_at": payload.get("resets_at"),
                    "as_of": payload.get("as_of"), "received_at": iso(received),
                    # How much of the window went to scheduled jobs and to
                    # coding, in percent of the week (estimates; None when unknown).
                    "scheduled_pct": payload.get("scheduled_pct"), "coding_pct": payload.get("coding_pct"),
                    # Both windows, each with how old its reading is (`age_s`): a number from
                    # nine hours ago is shown as nine hours old, never as current.
                    **sources.windows_of(payload, now),
                    "items": [{**session_item(tenant.slug, session_id, shorts[session_id], f"{label}'s usage", "accounts"), "kind": "accounts"}]})
    out.sort(key=lambda a: (a["engine"] or "", (a["account"] or "").zfill(4)))
    return out


def _fleet(conn, tenant, now: datetime) -> dict:
    """The company's fleet row from its ticks' readings (`fleet.tick`): the
    last two hours of ticks (each tick once: its latest reading), and the
    newest reading that had the slots, however old (`age_s` says)."""
    ticks = conn.execute(
        "SELECT DISTINCT ON (payload->>'run_id') occurred_at, payload FROM event WHERE tenant_id = %s AND type = 'fleet.tick' "
        "AND occurred_at >= %s AND occurred_at <= %s ORDER BY payload->>'run_id', recorded_at DESC, seq DESC",
        (tenant.id, now - FLEET_TICKS, now)).fetchall()
    latest = conn.execute(
        "SELECT occurred_at, payload FROM event WHERE tenant_id = %s AND type = 'fleet.tick' AND payload->'slots' IS NOT NULL AND occurred_at <= %s "
        "ORDER BY occurred_at DESC, recorded_at DESC, seq DESC LIMIT 1", (tenant.id, now)).fetchone()
    return fleet_of(tenant.slug, now, [(at, payload or {}) for at, payload in ticks], (latest[0], latest[1] or {}) if latest else None)


def _whole(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def fleet_of(slug: str, now: datetime, ticks: list, latest) -> dict:
    """One company's fleet row: `slots` and `runners` from its newest
    reading with slots (`as_of`, `age_s`: how old), `ticks` oldest first.
    A number the store has no reading for is null, never a zero."""
    slots, runners, as_of = {"in_use": None, "capacity": None}, [], None
    if latest is not None:
        at, payload = latest
        found = payload.get("slots") if isinstance(payload.get("slots"), dict) else {}
        slots = {"in_use": _whole(found.get("in_use")), "capacity": _whole(found.get("capacity"))}
        as_of = at
        for row in payload.get("runners") or []:
            if isinstance(row, dict):
                runners.append({"set": row.get("set"), "label": row.get("label"), "running": _whole(row.get("running")),
                                "queued": _whole(row.get("queued")), "max": _whole(row.get("max")), "max_as_of": row.get("max_as_of")})
    rows = []
    for at, payload in sorted(ticks, key=lambda t: t[0]):
        ok = payload.get("ok")
        rows.append({"company": slug, "at": iso(at), "ok": ok if isinstance(ok, bool) else None, "act": payload.get("act"),
                     "started": _whole(payload.get("started")), "ready": _whole(payload.get("ready"))})
    return {"company": slug, "as_of": iso(as_of), "age_s": max(0, int((now - as_of).total_seconds())) if as_of else None,
            "slots": slots, "runners": runners, "ticks": rows[-MAX_FLEET_TICKS:]}


def _sum(values: list) -> int | None:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def fleet_block(rows: list, now: datetime) -> dict:
    """The fleet row over every company in the answer: each company's
    (`by_company`), and their sum: the slots added up over the companies
    that sent them, each runner set (by label) with its runs added up and
    its size, and every company's ticks, oldest first."""
    sent = [r for r in rows if r["as_of"] is not None]
    by_label: dict = {}
    for row in sent:
        for runner in row["runners"]:
            entry = by_label.setdefault(runner["label"], {"set": runner["set"], "label": runner["label"], "running": [], "queued": [], "max": [],
                                                          "max_as_of": [], "companies": []})
            entry["running"].append(runner["running"])
            entry["queued"].append(runner["queued"])
            entry["max"].append(runner["max"])
            entry["max_as_of"].append(runner["max_as_of"])
            entry["companies"].append(row["company"])
    runners = []
    for label in sorted(by_label, key=lambda k: (FLEET_SET_ORDER.get(by_label[k]["set"], 9), k or "")):
        entry = by_label[label]
        sizes = [m for m in entry["max"] if m is not None]
        times = [t for t, m in zip(entry["max_as_of"], entry["max"]) if m is not None and t]
        runners.append({"set": entry["set"], "label": label, "running": _sum(entry["running"]), "queued": _sum(entry["queued"]),
                        # One pool, whichever company runs on it: its size, the newest reading's.
                        "max": max(sizes) if sizes else None, "max_as_of": max(times) if times else None, "companies": sorted(set(entry["companies"]))})
    ticks = sorted((t for r in rows for t in r["ticks"]), key=lambda t: (t["at"] or "", t["company"]))
    block = {
        "state": "ok" if sent or ticks else "unavailable",
        "since": iso(now - FLEET_TICKS),
        "slots": {"in_use": _sum([r["slots"]["in_use"] for r in sent]), "capacity": _sum([r["slots"]["capacity"] for r in sent])},
        "runners": runners,
        "ticks": ticks[-MAX_FLEET_TICKS:],
        "by_company": rows,
        "missing": [{"company": r["company"], "reason": "no fleet reading received from its tick"} for r in rows if r["as_of"] is None and not r["ticks"]],
        "basis": "each tick's own reading (fleet.tick), sent with the tick's other records. slots: the work slots in use of max_parallel_work "
                 "when the tick planned (the Ready tickets line's count). runners: each runner set the company starts runs on, with its work, "
                 "review and scheduled runs GitHub listed when the tick read them, started (running) or not yet (queued): runs, not runner pods "
                 "(a run's model job goes to the shell pool, not counted here); max: the set's size from the lab repository's files as the "
                 "shift doctor last read them (max_as_of). ticks: every tick of the last two hours; ok: its plan was made and its Act went "
                 "through or had nothing to do; false: it failed; ready: the ready tickets it saw; started: how many of them it started",
        "nulls": {
            "slots": "no tick of the company has sent its slots yet",
            "max": "the shift doctor has not read that set's size from the lab repository's files (an amd64 or public set is not in them)",
            "ok": "the tick was kept before the tick said whether its Act went through",
            "ready": "the tick could not read the tickets (its ledgers did not read), or failed before it planned",
            "started": "the tick failed before it planned",
        },
    }
    if block["state"] == "unavailable":
        block.update(reason="No company here has sent a fleet reading yet: the tick sends one with each tick, from the engine version with the fleet row.",
                     needs="a tick from an engine that sends fleet.tick")
    return block


FLEET_SET_ORDER = {"lane": 0, "amd64": 1, "public": 2}


def with_pools(block: dict, reader, now: datetime) -> dict:
    """Each company's row of the fleet block gains `pools` (docs/sessions.md,
    "The fleet"): its runner pools now, jobs running and waiting for a machine,
    from the lab (labpools.py); `state: unavailable` with a reason when the
    store does not read them, never zeros."""
    rows = block.get("by_company") or []
    # Every company's pools at once: one wait for all of them (labpools.READ_SECONDS), never one after another.
    read = reader.read_all([row["company"] for row in rows], now) if reader is not None else {}
    for row in rows:
        row["pools"] = read.get(row["company"]) or {
            "state": "unavailable", "reason": "This store is not set to read the lab's runner pools (`lab_pools` in its configuration).", "pools": []}
    return block


def _shipped(conn, tenant, window: Window, merged: list, item) -> dict:
    """Of the work merged in the window, what reached people: each merged
    pull request's first release or deploy (sources.py) that carried it, by
    the repository's number and the pull request's. A repository the store
    has no release or deploy of at all is not tracked: nothing it holds can
    say whether its merges shipped."""
    found, tracked = sources.releases(conn, tenant, window.start)
    first: dict = {}
    for _session_id, payload in found:
        for entry in payload.get("prs") or []:
            first.setdefault((payload.get("repo_id"), entry.get("pr")), payload)
    shipped, waiting, untracked = [], [], []
    for session_id, _seq, occurred, payload in merged:
        it = {**item(session_id), "merged_at": iso(occurred), "pr": payload.get("display")}
        release = first.get((payload.get("repo_id"), payload.get("pr")))
        if release is not None and overview.parse_time(release.get("at")) and overview.parse_time(release["at"]) >= occurred:
            at = overview.parse_time(release["at"])
            shipped.append({**it, "shipped_at": iso(at), "via": release.get("kind"), "release": release.get("id"), "name": release.get("name"),
                            "prerelease": release.get("prerelease"), "where": release.get("where"), "url": release.get("url"),
                            "bucket": window.key_of(at)})
        elif payload.get("repo_id") in tracked:
            waiting.append(it)
        else:
            untracked.append(it)
    return {"shipped": shipped, "waiting": waiting, "untracked": untracked, "tracked": bool(tracked)}


def _quota(conn, tenant, now: datetime) -> list:
    """What the store does know of the accounts: open sessions held until an
    account's usage window resets (`next_actor` quota, with `until`)."""
    out = []
    for session_id, short, kind, title, snapshot in conn.execute(
            "SELECT s.id, s.short_id, s.kind, w.title, s.snapshot FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
            "WHERE s.tenant_id = %s AND s.closed_at IS NULL AND s.snapshot->>'next_actor' = 'quota'", (tenant.id,)).fetchall():
        until = overview.parse_time((snapshot or {}).get("until"))
        out.append({**session_item(tenant.slug, session_id, short, title, kind), "until": iso(until) if until and until > now else None})
    out.sort(key=lambda i: (i["until"] is None, i["until"] or ""))
    return out


def _lane_since(states: list, lane: str) -> datetime | None:
    """When the session's current stretch in `lane` began: the first of the
    trailing run of its states in that lane."""
    since = None
    for at, payload in reversed(states):
        if payload.get("lane") != lane:
            break
        since = at
    return since


def _waiting(conn, tenant, role, sub, now: datetime, request_rows: list) -> list:
    """What needs the person now, exactly as the Command Center's `needs_you`
    has it (the same code, uncut), with how long each has waited."""
    part = overview._command_one(conn, tenant, role, sub, now, 1, request_rows, overview.SESSIONS_SQL, 1)
    needs = part["needs"]
    lanes = [n["session_id"] for n in needs if n["kind"] in ("stuck", "proposal") and n.get("session_id")]
    states = _states(conn, tenant, lanes)
    snaps = dict(conn.execute("SELECT id, snapshot FROM session WHERE tenant_id = %s AND id = ANY(%s)", (tenant.id, lanes)).fetchall()) if lanes else {}
    pending = [n.get("ref") for n in needs if n["kind"] == "intake" and n.get("ref")]
    first_seen = {}
    if pending:
        natives = {i.get("ref"): i.get("item") for i in tracker.entries(conn, tenant)["item"] if i.get("ref") in pending}
        for native, at in conn.execute(
                "SELECT payload->>'item', min(occurred_at) FROM event WHERE tenant_id = %s AND type = 'tracker.item' AND payload->>'intake' = 'pending' "
                "AND payload->>'item' = ANY(%s) GROUP BY payload->>'item'", (tenant.id, [n for n in natives.values() if n])).fetchall():
            first_seen[native] = at
        first_seen = {ref: first_seen.get(native) for ref, native in natives.items()}
    out = []
    for need in needs:
        kind = need["kind"]
        since, basis = None, None
        if need.get("request"):
            since, basis = overview.parse_time(need["request"].get("created_at")), "since the request was opened"
        elif kind in ("stuck", "proposal"):
            if (snaps.get(need["session_id"]) or {}).get("owner_level") is False:
                continue   # triage made it someone else's (docs/lead.md, "Triage")
            lane = "needs_you" if kind == "stuck" else "proposed"
            since = _lane_since(states.get(need["session_id"], []), lane)
            basis = "since it came to Needs you" if kind == "stuck" else "since it was proposed"
        elif kind == "failed_run":
            since, basis = overview.parse_time(need.get("at")), "since the failed run started"
        elif kind == "intake":
            since, basis = first_seen.get(need.get("ref")), "since the store first saw it in intake"
        elif kind == "tracker_due":
            due = overview.parse_time(need.get("due_at"))
            if due is not None and due <= now:
                since, basis = due, "since it fell due"
            else:
                basis = "not due yet"
        entry = {"company": tenant.slug, "kind": kind, "urgency": need.get("urgency"), "title": need.get("title"), "short_id": need.get("short_id"),
                 "session_id": need.get("session_id"), "request_id": (need.get("request") or {}).get("request_id"),
                 "request_short_id": (need.get("request") or {}).get("short_id"), "schedule_id": need.get("schedule_id"), "ref": need.get("ref"),
                 "due_at": need.get("due_at"), "since": iso(since), "waited_s": int((now - since).total_seconds()) if since else None,
                 "since_basis": basis, "open": need.get("open")}
        out.append(entry)
    return out


# ------------------------------------------------------------------ the answer

def _merge_waits(entries: list) -> dict:
    total = {"queue_s": 0, "review_s": 0, "person_s": 0}
    for e in entries:
        for k in total:
            total[k] += (e.get("waits") or {}).get(k, 0)
    return total


def stats(pool, tenants: list, sub: str | None, now: datetime, days: int, bucket: str, requests_of, lab_pools=None) -> dict:
    """`GET /v1/stats` over `tenants` ([(Tenant, role)]): each company read
    under its own row-level security, side by side."""
    parts = []
    for tenant, role in tenants:
        request_rows = requests_of(tenant, role)
        with pool.connection() as conn, conn.transaction():
            overview.as_tenant(conn, tenant.id)
            parts.append(_one(conn, tenant, role, sub, now, days, bucket, request_rows))
    windows = {p["slug"]: {"from": iso(p["window"].start), "to": iso(now), "timezone": p["window"].tz_name, "timezone_source": p["tz_source"],
                           "history_from": iso(p["history_from"])} for p in parts}
    zones = {w["timezone"] for w in windows.values()}

    def gather(key):
        return [x for p in parts for x in p[key]]

    landed = {k: gather_landed(parts, k) for k in ("series", "by_project", "by_ghost")}
    merged = [x for p in parts for x in p["landed"]["merged"]["items"]]
    merged_count = sum(p["landed"]["merged"]["count"] for p in parts)
    closed_count = sum(p["landed"]["closed"]["count"] for p in parts)
    landed.update(
        merged={"count": merged_count, "items": merged[:MAX_ITEMS], "truncated": merged_count > MAX_ITEMS,
                "basis": "pull requests merged in the window (pr.merged), each once, on its local day"},
        closed={"count": closed_count, "items": [x for p in parts for x in p["landed"]["closed"]["items"]][:MAX_ITEMS],
                "truncated": closed_count > MAX_ITEMS, "basis": "pull requests closed without a merge in the window (pr.closed)"},
        merge_rate={"merged": merged_count, "finished": merged_count + closed_count, "rate": rate(merged_count, merged_count + closed_count),
                    "basis": "merged of merged and closed-without-merge pull requests in the window"},
        shipped=_shipped_block(parts),
    )

    cycle = gather("cycle")
    active, elapsed = [c["active_s"] for c in cycle], [c["elapsed_s"] for c in cycle]
    by_company = []
    for p in parts:
        mine = p["cycle"]
        by_company.append({"company": p["slug"], "count": len(mine), "p50_s": percentile([c["active_s"] for c in mine], 0.5),
                           "p90_s": percentile([c["active_s"] for c in mine], 0.9),
                           "elapsed_p50_s": percentile([c["elapsed_s"] for c in mine], 0.5), "elapsed_p90_s": percentile([c["elapsed_s"] for c in mine], 0.9)})
    no_start = gather("no_start")
    cycle_time = {
        "basis": "merged work only: from the session's first work start (attempt.started, not a review's) to its merge. `active` leaves out "
                 "the stretches its states said it waited for a free slot, an account or a scheduled time (queue), for the review model "
                 "(review), or for a person (Needs you, Proposed, the owner); `elapsed` is the whole time",
        "count": len(cycle), "p50_s": percentile(active, 0.5), "p90_s": percentile(active, 0.9),
        "elapsed_p50_s": percentile(elapsed, 0.5), "elapsed_p90_s": percentile(elapsed, 0.9),
        "waits_total": _merge_waits(cycle), "without_states": sum(1 for c in cycle if c["waits"] is None),
        "by_company": by_company,
        "items": sorted(cycle, key=lambda c: c["merged_at"])[:MAX_CYCLE_ITEMS], "truncated": len(cycle) > MAX_CYCLE_ITEMS,
        "no_start": listed(no_start),
    }

    passed, failed = gather("first_passed"), gather("first_failed")
    fix: dict = {}
    for p in parts:
        for n, items in p["fix"].items():
            fix.setdefault(n, []).extend(items)
    started, stuck = gather("started"), gather("stuck")
    review = {
        "first_pass": {"passed": listed(passed), "failed": listed(failed), "reviewed": len(passed) + len(failed),
                       "rate": rate(len(passed), len(passed) + len(failed)),
                       "basis": "sessions whose first review round was in the window: passed when every verdict of that round (the gate's, and a "
                                "second reviewer's on the same commit) was approve with risk low, the engine's rule for letting a change through. "
                                "A verdict of `unavailable` (the review model did not answer) and the system's own checks are not rounds"},
        "rounds_after_first": [{"rounds": n, **listed(fix[n])} for n in sorted(fix)],
        "rounds_basis": "work merged or closed in the window that was reviewed: how many review rounds it took after the first (0: passed or "
                        "ended at the first), counted across restarts",
        "stuck": {"stuck": listed(stuck), "started": listed(started), "rate": rate(len(stuck), len(started)),
                  "basis": "work started in the window (its first work start in the window) that reached the Needs you lane at any time since"},
    }
    origins = {"person": [], "self": [], "unknown": []}
    for p in parts:
        for k in origins:
            origins[k].extend(p["origins"][k])
    origin = {
        "self_started": {**listed(origins["self"]), "basis": "filed by the system: for a scheduled job or a ghost (the issue's agent-filed label), "
                                                            "or a tracker item the system filed or a proposal a ghost made"},
        "person_started": {**listed(origins["person"]), "basis": "a person opened the issue, the lead filed it from the owner's words, a tracker "
                                                                "item a person wrote, or a person's own session"},
        "unknown": {**listed(origins["unknown"]), "basis": "the store holds nothing that says who started it"},
        "started": len(started),
    }

    jobs = gather("schedules")
    with_last = [j for j in jobs if j["last"] and j["last"]["result"] not in (None, "running") and j["removed_at"] is None]
    ok = [j for j in with_last if j["last"]["result"] in ("filed", "nothing")]
    schedules = {
        "jobs": jobs,
        "last_run_ok": {"ok": len(ok), "of": len(with_last), "rate": rate(len(ok), len(with_last)),
                        "basis": "jobs in the catalog whose last finished run filed or found nothing, of those that have finished a run"},
        "never_run": [{"company": j["company"], "id": j["id"]} for j in jobs if not j["last"] and j["removed_at"] is None],
        "totals": {
            "planned_per_day": round(sum(j["planned_per_day"] for j in jobs if j["enabled"] and j["removed_at"] is None), 1),
            "found": sum(j["found"]["found"] for j in jobs), "repeat": sum(j["found"]["repeat"] for j in jobs),
            "skipped": sum(j["found"]["skipped"] for j in jobs), "unknown": sum(j["found"]["unknown"] for j in jobs),
            "of": sum(j["found"]["of"] for j in jobs),
            # Which model wrote the last week's runs, all jobs together.
            "wrote": {by: sum(j["wrote"]["counts"][by] for j in jobs) for by in WROTE},
            "basis": "finished runs in the window: found something (filed or asked for something, a report new in substance, a doctor's "
                     "changed findings), repeated the last report, or checked with nothing new and ran no model; unknown for runs from "
                     "before the engine marked them",
        },
        "basis": f"the runs the job catalog saw in the window; late: started more than {int(LATE_AFTER.total_seconds() // 60)} minutes after its "
                 "time; missed: a time whose window passed with no run, counted from when the job was in the catalog",
    }

    projects = [x for p in parts for x in p["projects"]["projects"]]
    projects_block = {"state": "ok" if projects else "unavailable", "projects": projects,
                      "missing": [{"company": p["slug"], "reason": "no project keeper in its job catalog"} for p in parts if not p["projects"]["keeper"]],
                      "basis": "the project keeper's last reading of each project, from the job catalog; a field it does not report is null"}
    if not projects:
        projects_block["reason"] = "No company here has a project keeper (a rota job with `projects`) in its job catalog."

    roadmap = {"state": "ok" if any(p["roadmap"]["tracker"] for p in parts) else "unavailable",
               "cycles": [c for p in parts for c in p["roadmap"]["cycles"]], "modules": [m for p in parts for m in p["roadmap"]["modules"]],
               "missing": [{"company": p["slug"], "reason": "no tracker index in the store"} for p in parts if not p["roadmap"]["tracker"]],
               "basis": "the tracker's cycles that overlap the window and its modules, from the tracker index; burn-up: each day's last numbers "
                        "the store received (it writes a cycle again only when they change), from `known_from` on"}
    if roadmap["state"] == "unavailable":
        roadmap["reason"] = "No company here sends its tracker's index to the store."

    quota = gather("quota")
    readings = gather("accounts")
    accounts = {
        "state": "ok" if readings else "unavailable",
        "accounts": readings,
        "missing": [{"company": p["slug"], "reason": "no account usage received from its tick"} for p in parts if not p["accounts"]],
        "basis": "each account's latest reading from the Accounts ledger, as the tick's status feed has it: resting (benched) until when, the "
                 "binding window's used share in whole percent, when it resets, and `as_of`, when the reading was taken",
        "waiting_for_reset": {**listed(quota), "basis": "open work held until an account's usage window resets (next_actor quota), with `until` "
                                                       "where the feed said when"},
    }
    if not readings:
        accounts["reason"] = "No company here has sent its accounts' usage yet (the tick sends it with the status feed)."

    # Sorted by how long each has waited, oldest first; an unknown wait (a
    # ticket not due yet) last.
    waiting = sorted(gather("waiting"), key=lambda w: (w["waited_s"] is None, -(w["waited_s"] or 0)))
    known = [w for w in waiting if w["waited_s"] is not None]
    oldest = max(known, key=lambda w: w["waited_s"]) if known else None
    waiting_on_you = {
        "count": len(waiting), "items": waiting[:MAX_ITEMS], "truncated": len(waiting) > MAX_ITEMS,
        "by_kind": dict(sorted(Counter(w["kind"] for w in waiting).items())),
        "oldest": {k: oldest[k] for k in ("company", "kind", "title", "short_id", "session_id", "request_id", "since", "waited_s", "open")} if oldest else None,
        "without_since": len(waiting) - len(known),
        "basis": "exactly the Command Center's Needs you (what the owner must decide, however long ago it last changed), with how long each has waited, oldest first",
    }

    return {
        "schema": 1, "generated_at": iso(now),
        "window": {"from": min((w["from"] for w in windows.values()), default=None), "to": iso(now), "days": days, "bucket": bucket,
                   "timezone": zones.pop() if len(zones) == 1 else None, "by_company": windows},
        "companies": overview.company_rows(tenants),
        "landed": landed, "cycle_time": cycle_time, "review": review, "origin": origin, "schedules": schedules, "projects": projects_block,
        "roadmap": roadmap, "accounts": accounts, "waiting_on_you": waiting_on_you,
        # VECTOR learning the owner's answers (docs/sessions.md, "Learning"): per kind of card.
        "learning": {"kinds": gather("learning"),
                     "basis": "for each kind of card the owner is asked: how many of his answers the lead had predicted, how many of the most recent "
                              "matched, and whether the lead answers that kind by itself (on: his switch)"},
        # The fleet row (docs/sessions.md, "The fleet"): the work slots, the
        # runs on each runner set and the last two hours of ticks, per company and summed.
        # With each company's runner pools now (labpools.py), when the store reads the lab's.
        "fleet": with_pools(fleet_block([p["fleet"] for p in parts], now), lab_pools, now),
        # The card keeper (docs/sessions.md, "The card keeper"): the owner's
        # cards opened, resolved as already done, taken by someone else,
        # truly his, parked, and how long a true owner card waits.
        "keeper": _keeper_block(parts),
        # Worked on -> fully done, and the stuck middle by step.
        "flow": _flow_block(parts),
    }


def _flow_block(parts: list) -> dict:
    worked = [x for p in parts for x in p["flow"]["worked_on"]]
    done = [x for p in parts for x in p["flow"]["fully_done"]]
    out = {
        "state": "ok" if any(p["flow"]["known"] for p in parts) else "unavailable",
        "series": [x for p in parts for x in p["flow"]["series"]],
        "worked_on": listed(worked), "fully_done": listed(done),
        "rate": {"fully_done": len(done), "worked_on": len(worked), "rate": rate(len(done), len(worked)),
                 "basis": "of the work sessions a ghost started in the window, how many are fully done now"},
        "middle": {name: listed([x for p in parts for x in p["flow"]["middle"][name]]) for name in FLOW_MIDDLE},
        # The longest wait at each step, every company's together: since when, and which.
        "oldest": {name: {k: v for k, v in min(found, key=lambda o: o["_at"]).items() if k != "_at"} for name in FLOW_MIDDLE
                   if (found := [p["flow"]["oldest"][name] for p in parts if name in p["flow"].get("oldest", {})])},
        "basis": "worked on: a work session a ghost started in the bucket (an attempt.started that is not a review's), each once per bucket; "
                 "fully done: of those, the ones whose latest state says flow_step live: the change runs where its repository's release flow "
                 "puts it and its Done when passed there, or cannot be checked. The middle: the sessions of the window whose latest state "
                 "waits at review, merge, the lab pin, the roll-out, the publish or the Done-when check. Merged is never called done",
    }
    if out["state"] == "unavailable":
        out["reason"] = "No company here has sent where its work stands between merged and done: the tick's status feed carries each card's flow_step."
        out["needs"] = "state.changed events with flow_step (the tick's session step, from its status feed)"
    return out


def _keeper_block(parts: list) -> dict:
    found = [p["keeper"] for p in parts]
    waits = [p["owner_wait_median_seconds"] for p in found if p["owner_wait_median_seconds"] is not None]
    total = {k: sum(p[k] for p in found) for k in ("opened", "resolved_done", "taken", "owners", "parked", "owner_wait_cards")}
    return {**total, "cleared_by": {k: sum(p["cleared_by"][k] for p in found) for k in ("lead", "fact", "settles")},
            # The companies' medians, not a median of everything: each company's own cards.
            "owner_wait_median_seconds": sorted(waits)[len(waits) // 2] if waits else None, "by_company": found,
            "basis": "the card keeper's verdicts in the window (the Keeper ledger's lines as keeper.verdict events); a true owner card waits "
                     "from when it first asked him to when it stopped asking, or now"}


def _shipped_block(parts: list) -> dict:
    def clean(x):
        return {k: v for k, v in x.items() if k != "bucket"}

    shipped = [clean(x) for p in parts for x in p["shipped"]["shipped"]]
    waiting = [x for p in parts for x in p["shipped"]["waiting"]]
    untracked = [x for p in parts for x in p["shipped"]["untracked"]]
    series = []
    for p in parts:
        window, by_bucket = p["window"], {}
        for x in p["shipped"]["shipped"]:
            by_bucket.setdefault(x["bucket"], []).append(clean(x))
        series.extend({"at": k.isoformat(), "company": p["slug"], "partial": window.partial(k), **listed(by_bucket.get(k, []))} for k in window.keys())
    out = {
        "state": "ok" if any(p["shipped"]["tracked"] for p in parts) else "unavailable",
        "shipped": listed(shipped), "waiting": listed(waiting), "not_tracked": listed(untracked),
        "rate": {"shipped": len(shipped), "of": len(shipped) + len(waiting), "rate": rate(len(shipped), len(shipped) + len(waiting)),
                 "basis": "of the work merged in the window in a project whose releases or deploys the store receives, how much went out"},
        "series": series,
        "basis": "a merged pull request is shipped when a published release or a successful deploy of its project carried it (its merge commit "
                 "between that release and the one before), on that release's local day; merged is never called shipped",
    }
    if out["state"] == "unavailable":
        out["reason"] = ("No project here has a release or deploy the store received: the tick sends them for the projects whose "
                         "projects.yml says how they ship.")
    return out


def gather_landed(parts: list, key: str) -> list:
    return [x for p in parts for x in p["landed"][key]]


# ------------------------------------------------------------------ the cache

class Cache:
    """The answers of the last CACHE_SECONDS, per reader and company set, so
    a screen may poll: at most `size` kept, the oldest dropped first."""

    def __init__(self, seconds: float = CACHE_SECONDS, size: int = 256, clock=_time.monotonic):
        self.seconds, self.size, self.clock = seconds, size, clock
        self._kept: dict = {}
        self._lock = threading.Lock()

    def get(self, key, seconds: float | None = None):
        """The answer kept for `key` if younger than `seconds` (the cache's
        own age when not given): a slower read may keep its answer longer."""
        with self._lock:
            found = self._kept.get(key)
            if found is None or self.clock() - found[0] >= (self.seconds if seconds is None else seconds):
                return None
            return found[1]

    def put(self, key, value) -> None:
        with self._lock:
            self._kept[key] = (self.clock(), value)
            while len(self._kept) > self.size:
                self._kept.pop(next(iter(self._kept)))

    def clear(self) -> None:
        with self._lock:
            self._kept.clear()
