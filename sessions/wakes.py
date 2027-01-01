"""What wakes the system (docs/sessions.md, "What wakes the system"): every
trigger and listener of each company's engine, with when it last fired and how
often in the last day and week.

The definitions are the engine's own (scripts/agentlib/wakes.py), sent by the
tick as `wake.defined` events into the company's standing session
`wakes:engine`. How a trigger is counted is part of its definition
(`counted_by`): `fired` counts the tick's own `wake.fired` events for it (the
tick, the heartbeat, the doorbell, the shift doctor's tickets and re-runs);
the other kinds count events and runs the store already holds (a ghost's run
starting, a review starting, a verdict, a scheduled run, an answer, a choice,
a note, the owner's words, direction, feedback, a published edition, a
session registered on a computer); `outside` is listed and never counted.

Read only; metadata only. Each company under its own row-level security.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from overview import as_tenant, company_rows

__all__ = ["wakes", "COUNTS", "BY_VALUES"]

DAY, WEEK = timedelta(days=1), timedelta(days=7)
# What started a tick, as the tick says (`by` of its `wake.fired`).
BY_VALUES = ("heartbeat", "bell", "clock", "chain", "hand", "tracker", "review", "work")
# `counted_by` -> (the event type, a condition on its payload, or None). A
# review's start is told from a ghost's work by its payload (`kind: review`),
# as the statistics do, whatever session it is in.
COUNTS = {
    "work_starts": ("attempt.started", "coalesce(payload->>'kind', '') <> 'review'"),
    "review_starts": ("attempt.started", "payload->>'kind' = 'review'"),
    "verdicts": ("review.verdict", None),
    "answers": ("request.answered", None),
    "choices": ("choice.made", None),
    # A ghost's note to another is also kept on its own session (`out`): counted once, where it went.
    "notes": ("message.sent", "coalesce(payload->>'out', 'false') <> 'true'"),
    "intake": ("intake.received", None),
    "directions": ("direction.given", None),
    "feedback": ("feedback.given", None),
    "editions_published": ("edition.published", None),
    "sessions_registered": ("session.registered", None),
}
# `schedule_runs` and `wrapup_runs` count the scheduled runs themselves
# (schedule_run): every run but a missed one, a skipped one included (it woke,
# looked, and found nothing new). A wrap-up's runs count under the call's
# record and not again under a job's time.


def _definitions(conn, tenant) -> list:
    """The latest definition of each trigger, in the engine's order."""
    rows = conn.execute(
        "SELECT DISTINCT ON (payload->>'trigger') payload, occurred_at FROM event WHERE tenant_id = %s AND type = 'wake.defined' "
        "ORDER BY payload->>'trigger', occurred_at DESC, seq DESC", (tenant.id,)).fetchall()
    return [(payload or {}, at) for payload, at in rows]


def _events(conn, tenant, kind: str, condition: str | None, now: datetime) -> tuple:
    if condition is None:
        row = conn.execute(
            "SELECT max(occurred_at), count(*) FILTER (WHERE occurred_at > %s), count(*) FROM event "
            "WHERE tenant_id = %s AND type = %s AND occurred_at > %s AND occurred_at <= %s",
            (now - DAY, tenant.id, kind, now - WEEK, now)).fetchone()
        last = conn.execute("SELECT max(occurred_at) FROM event WHERE tenant_id = %s AND type = %s AND occurred_at <= %s",
                            (tenant.id, kind, now)).fetchone()[0] if row[0] is None else row[0]
        return last, row[1], row[2]
    # `condition` is one of COUNTS' fixed SQL fragments, never anything a caller gave.
    row = conn.execute(
        f"SELECT count(*) FILTER (WHERE occurred_at > %s), count(*) FROM event WHERE tenant_id = %s AND type = %s AND {condition} "
        "AND occurred_at > %s AND occurred_at <= %s", (now - DAY, tenant.id, kind, now - WEEK, now)).fetchone()
    last = conn.execute(f"SELECT max(occurred_at) FROM event WHERE tenant_id = %s AND type = %s AND {condition} AND occurred_at <= %s",
                        (tenant.id, kind, now)).fetchone()[0]
    return last, row[0], row[1]


def _fired(conn, tenant, trigger: str, now: datetime) -> tuple:
    row = conn.execute(
        "SELECT count(*) FILTER (WHERE occurred_at > %s), count(*) FROM event "
        "WHERE tenant_id = %s AND type = 'wake.fired' AND payload->>'trigger' = %s AND occurred_at > %s AND occurred_at <= %s",
        (now - DAY, tenant.id, trigger, now - WEEK, now)).fetchone()
    last = conn.execute("SELECT max(occurred_at) FROM event WHERE tenant_id = %s AND type = 'wake.fired' AND payload->>'trigger' = %s "
                        "AND occurred_at <= %s", (tenant.id, trigger, now)).fetchone()[0]
    by = {}
    for value, count in conn.execute(
            "SELECT payload->>'by', count(*) FROM event WHERE tenant_id = %s AND type = 'wake.fired' AND payload->>'trigger' = %s "
            "AND occurred_at > %s AND occurred_at <= %s GROUP BY 1", (tenant.id, trigger, now - DAY, now)).fetchall():
        if value in BY_VALUES:
            by[value] = count
    return last, row[0], row[1], by


def _runs(conn, tenant, jobs: list | None, exclude: list, now: datetime) -> tuple:
    where, params = "tenant_id = %s AND result <> 'missed' AND at <= %s", [tenant.id, now]
    if jobs is not None:
        where += " AND schedule_id = ANY(%s)"
        params.append(jobs)
    elif exclude:
        where += " AND NOT (schedule_id = ANY(%s))"
        params.append(exclude)
    row = conn.execute(f"SELECT max(at), count(*) FILTER (WHERE at > %s), count(*) FILTER (WHERE at > %s) FROM schedule_run WHERE {where}",
                       [now - DAY, now - WEEK, *params]).fetchone()
    return row[0], row[1], row[2]


def _iso(moment) -> str | None:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment is not None else None


def _one(conn, tenant, now: datetime) -> list:
    definitions = _definitions(conn, tenant)
    wrapups = sorted({job for payload, _at in definitions if payload.get("counted_by") == "wrapup_runs" for job in payload.get("jobs") or []})
    out = []
    for payload, defined_at in definitions:
        trigger, counted = payload.get("trigger"), payload.get("counted_by")
        item = {"company": tenant.slug, "id": trigger, "name": payload.get("name") or trigger, "listens_for": payload.get("listens_for"),
                "starts": payload.get("starts"), "where": payload.get("where"), "counted_by": counted, "defined_at": _iso(defined_at),
                "last_fired": None, "last_24h": None, "last_7d": None}
        if payload.get("jobs"):
            item["jobs"] = list(payload["jobs"])
        if counted == "fired":
            last, day, week, by = _fired(conn, tenant, trigger, now)
            if by:
                item["by_24h"] = by
        elif counted == "schedule_runs":
            last, day, week = _runs(conn, tenant, None, wrapups, now)
        elif counted == "wrapup_runs":
            last, day, week = _runs(conn, tenant, list(payload.get("jobs") or []), [], now)
        elif counted in COUNTS:
            last, day, week = _events(conn, tenant, *COUNTS[counted], now)
        else:
            out.append(item)   # `outside`: listed, never counted here
            continue
        item.update(last_fired=_iso(last), last_24h=day, last_7d=week)
        out.append(item)
    return out


def wakes(pool, tenants: list, now: datetime) -> dict:
    """/v1/wakes: per company, every trigger and listener, and its counts."""
    out = []
    for tenant, _role in tenants:
        with pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            out.extend(_one(conn, tenant, now))
    return {"schema": 1, "as_of": _iso(now), "companies": company_rows(tenants), "wakes": out}
