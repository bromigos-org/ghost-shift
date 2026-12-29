"""Every subscription both companies use, in one list (docs/sessions.md,
"Plans"): `GET /v1/plans?companies=` and the pages' `store.plans`
source, which the desktop's subscriptions widget draws (brodec `plans.rs`).

One row per plan, in a steady order: each Claude account, the ChatGPT plan,
each Copilot account, the lab's models. Each row says how much of its own
measure is used (a window in percent for a plan with windows, credits for
Copilot, runs for the lab, which is free) and what ran on it this week:

* the plan's reading: the latest `account.usage` the store holds for it
  (sources.py), whichever company's tick sent it (the plans are shared by
  every company, decision 20261202-170001): `claude` for each Claude
  account, `codex` for the ChatGPT plan, `copilot` for each Copilot account
  (the gateway's own count of the month's credits, an estimate), `lab` for
  the lab's models (how busy they are now);
* what ran on it in the last 7 days, from the events each company's store
  already holds: a ghost's runs (`attempt.started`, by the plan its Runs line
  names), the gate's verdicts (`review.verdict`, by the model that gave it:
  a Copilot route, a GPT model or a lab model; a Claude review names no
  account, so it is counted on none), and the scheduled runs the lab's model
  wrote (the job catalog's `last_run.wrote`);
* what fell back to it and why: a run handed over to it when another
  account's usage ran out, and a start on it because the other family's plan
  had no room or as a second try, each from the plan the session ran on
  before.

A plan the store has no reading of says so (`state: unknown`), never a zero.
Nothing here is estimated but Copilot's credits, which say so (`estimate`).
Standard library only, and nothing of sessions.py. Each company under its own
row-level security; read only; metadata only. No decision reads any of it.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone

import sources  # beside this file: the accounts' readings
from overview import as_tenant, company_rows, parse_time

__all__ = ["plans", "plan_of_attempt", "plan_of_model", "PLAN_ORDER", "WEEK"]

WEEK = timedelta(days=7)
# Far enough back to find the run before a hand-over at the week's start.
HISTORY = timedelta(days=14)
FAMILIES = ("claude", "gpt", "copilot", "lab")
PLAN_ORDER = {family: n for n, family in enumerate(FAMILIES)}
# An account.usage engine -> the family of its plan.
ENGINE_FAMILY = {"claude": "claude", "codex": "gpt", "copilot": "copilot", "lab": "lab"}
CHATGPT, LAB, COPILOT = "chatgpt-plan", "lab-model", "copilot-plan"
_CLAUDE_PLAN = re.compile(r"claude-account-([1-9][0-9]?)")
_PLAN_CODE = re.compile(r"claude-account-[1-9][0-9]?|chatgpt-plan|lab-model")
KINDS = ("writing", "review", "schedules", "vector", "other")
# Why a start fell back to its plan, from the Runs line's `why=`
# (agentlib/markers.py WHY_CODES), in fixed words.
FELL_BACK = {"plan_room": "the other plan had no room", "second_try": "a second try on another family"}
HANDED_OVER = "handed over when its usage ran out"


def plan_of_attempt(payload: dict) -> str | None:
    """The plan a ghost's run drew on: the code its Runs line names (`plan=`,
    carried as `writer.plan`), else what the line's family and account say."""
    writer = payload.get("writer") if isinstance(payload.get("writer"), dict) else {}
    code = writer.get("plan")
    if isinstance(code, str) and _PLAN_CODE.fullmatch(code):
        return code
    family = writer.get("family") or payload.get("family") or "claude"
    if family == "gpt":
        return CHATGPT
    if family == "lab":
        return LAB
    account = payload.get("account")
    return f"claude-account-{account}" if isinstance(account, str) and re.fullmatch(r"[1-9][0-9]?", account) else None


def plan_of_model(model, copilot_ids: list) -> str | None:
    """The plan a gate verdict's model is on: a Copilot route (`copilot-…`)
    on the one Copilot plan (none when there are several: which one served it
    is not on the line), a GPT model on the ChatGPT plan, a Claude model on no
    account the line names, anything else on the lab's models."""
    if not isinstance(model, str) or not model:
        return None
    low = model.lower()
    if low.startswith("copilot-"):
        return copilot_ids[0] if len(copilot_ids) == 1 else None
    if low.startswith("gpt"):
        return CHATGPT
    if "claude" in low:
        return None
    return LAB


def _iso(moment) -> str | None:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(moment, datetime) else None


def _id_of(engine: str, account: str) -> str | None:
    if engine == "claude":
        return f"claude-account-{account}" if re.fullmatch(r"[1-9][0-9]?", account or "") else None
    if engine == "codex":
        return CHATGPT
    if engine == "copilot":
        return f"copilot-{account}" if re.fullmatch(r"[0-9a-z][0-9a-z_-]{0,19}", account or "") else None
    if engine == "lab":
        return LAB
    return None


def _readings(conn, tenant) -> list:
    """Each plan's latest reading in this company: [(plan id, family, payload)]."""
    out = []
    for _session, _at, payload in sources.usage(conn, tenant):
        payload = payload or {}
        plan_id = _id_of(payload.get("engine"), str(payload.get("account") or ""))
        if plan_id:
            out.append((plan_id, ENGINE_FAMILY[payload["engine"]], payload))
    return out


def _history(conn, tenant, now: datetime) -> list:
    """Every weekly reading of a Claude account or the ChatGPT plan in the
    last week and a bit, in this company: [(plan id, when it was read, used %)]."""
    out = []
    for occurred, payload in conn.execute(
            "SELECT occurred_at, payload FROM event WHERE tenant_id = %s AND type = 'account.usage' AND occurred_at > %s AND occurred_at <= %s "
            "AND payload->>'engine' IN ('claude', 'codex') ORDER BY occurred_at, recorded_at", (tenant.id, now - WEEK - timedelta(hours=1), now)).fetchall():
        payload = payload or {}
        plan_id = _id_of(payload.get("engine"), str(payload.get("account") or ""))
        used = payload.get("used_pct")
        if plan_id and isinstance(used, (int, float)) and not isinstance(used, bool):
            out.append((plan_id, parse_time(payload.get("as_of")) or occurred, round(used)))
    return out


def readings_of(history: list, resets_at: str | None, now: datetime) -> list:
    """The week's readings of one plan for its pace (the desktop's Pace Ghost):
    from the window's start (its reset less a week) to now, the last reading
    of each hour, oldest first: [{at, used_pct}]. Empty without a reset time."""
    reset = parse_time(resets_at)
    if reset is None:
        return []
    start = reset - WEEK
    hours: dict = {}
    # in time order, a later reading at the same moment after an earlier one (a stable sort), in UTC
    for at, used in sorted(((a.astimezone(timezone.utc), u) for a, u in history), key=lambda r: r[0]):
        if start <= at <= now:
            hours[at.replace(minute=0, second=0, microsecond=0)] = (at, used)
    return [{"at": _iso(at), "used_pct": used} for at, used in (hours[h] for h in sorted(hours))]


def _activity(conn, tenant, now: datetime) -> list:
    """What ran in this company in the last week, oldest first: [(plan id or
    a Copilot route's marker, kind, at, fell back from, why)]."""
    since = now - WEEK
    out = []
    last: dict = {}
    for session_id, at, payload in conn.execute(
            "SELECT session_id, occurred_at, payload FROM event WHERE tenant_id = %s AND type = 'attempt.started' AND occurred_at > %s "
            "AND occurred_at <= %s AND coalesce(payload->>'kind', '') <> 'review' ORDER BY occurred_at, seq",
            (tenant.id, now - HISTORY, now)).fetchall():
        payload = payload or {}
        plan_id = plan_of_attempt(payload)
        before = last.get(session_id)
        if plan_id:
            last[session_id] = plan_id
        if plan_id is None or at <= since:
            continue
        writer = payload.get("writer") if isinstance(payload.get("writer"), dict) else {}
        why = HANDED_OVER if payload.get("kind") == "handover" else FELL_BACK.get(writer.get("why"))
        fell = before if why and before and before != plan_id else None
        out.append((plan_id, "writing", at, fell, why if fell else None))
    for at, model, engine in conn.execute(
            "SELECT occurred_at, payload->>'model', payload->>'engine' FROM event WHERE tenant_id = %s AND type = 'review.verdict' "
            "AND occurred_at > %s AND occurred_at <= %s", (tenant.id, since, now)).fetchall():
        if engine in (None, "", "gate") and model:
            out.append((("model", model), "review", at, None, None))
    for at, wrote in conn.execute(
            "SELECT DISTINCT payload->'last_run'->>'at', payload->'last_run'->>'wrote' FROM event WHERE tenant_id = %s "
            "AND type IN ('schedule.registered', 'schedule.changed') AND occurred_at > %s AND occurred_at <= %s "
            "AND payload->'last_run'->>'wrote' = 'local'", (tenant.id, since, now + timedelta(minutes=1))).fetchall():
        moment = parse_time(at)
        if moment is not None and since < moment <= now:
            out.append((LAB, "schedules", moment, None, None))
    return out


def _windows(family: str, payload: dict | None) -> list:
    """A plan's windows in its own measure."""
    if not payload:
        return []
    if family in ("claude", "gpt"):
        out = []
        if payload.get("used_pct") is not None:
            out.append({"kind": "week", "unit": "%", "used_pct": payload.get("used_pct"), "resets_at": payload.get("resets_at")})
        if payload.get("five_hour_pct") is not None:
            out.append({"kind": "five_hour", "unit": "%", "used_pct": payload["five_hour_pct"], "resets_at": payload.get("five_hour_resets_at")})
        return out
    if family == "copilot" and payload.get("used") is not None:
        limit = payload.get("limit")
        share = round(100 * payload["used"] / limit) if isinstance(limit, int) and limit > 0 else None
        return [{"kind": "month", "unit": "credits", "used": payload["used"], "limit": limit, "used_pct": share, "resets_at": payload.get("resets_at")}]
    return []


def _state(family: str, payload: dict | None, now: datetime) -> tuple:
    """(state, until): benched until a time, spent (its window is full),
    available, or unknown (no reading)."""
    if family == "lab":
        return "available", None
    if not payload:
        return "unknown", None
    until = parse_time(payload.get("until"))
    if payload.get("state") == "resting" and (until is None or until > now):
        return "benched", _iso(until)
    used = payload.get("used_pct")
    if family == "copilot" and payload.get("used") is not None and isinstance(payload.get("limit"), int) and payload["limit"] > 0:
        used = 100 * payload["used"] / payload["limit"]
    if isinstance(used, (int, float)) and used >= 100:
        return "spent", None
    return "available", None


def _name(plan_id: str, family: str, payload: dict | None) -> str:
    found = _CLAUDE_PLAN.fullmatch(plan_id)
    if found:
        return f"Claude, account {found.group(1)}"
    if family == "gpt":
        return "ChatGPT plan"
    if family == "lab":
        return "The lab's models"
    label = (payload or {}).get("label")
    return f"Copilot, {label}" if isinstance(label, str) and label and plan_id != COPILOT else "Copilot plan"


def _share(counter: Counter, total: int) -> list:
    return [{"key": k, "share_pct": round(100 * v / total)} for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))] if total else []


def plans(pool, tenants: list, now: datetime) -> dict:
    """/v1/plans over `tenants` ([(Tenant, role)]): every plan, each company
    read on its own under its row-level security."""
    readings: dict = {}
    activity = []
    history: dict = {}
    for tenant, _role in tenants:
        with pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            for plan_id, family, payload in _readings(conn, tenant):
                held = readings.get(plan_id)
                if held is None or str(payload.get("as_of") or "") > str(held[1].get("as_of") or ""):
                    readings[plan_id] = (family, payload)
            activity += [(tenant, *row) for row in _activity(conn, tenant, now)]
            for plan_id, at, used in _history(conn, tenant, now):
                history.setdefault(plan_id, []).append((at, used))
    # Every plan both companies use is listed, read or not; a Claude account
    # appears once anything names it.
    rows = {CHATGPT: "gpt", LAB: "lab"}
    copilot_ids = sorted(p for p, (family, _payload) in readings.items() if family == "copilot") or [COPILOT]
    rows.update({p: "copilot" for p in copilot_ids})
    rows.update({p: family for p, (family, _payload) in readings.items()})
    resolved = []
    for tenant, plan_id, kind, at, fell, why in activity:
        if isinstance(plan_id, tuple):
            plan_id = plan_of_model(plan_id[1], copilot_ids)
        if plan_id is None:
            continue
        if _CLAUDE_PLAN.fullmatch(plan_id):
            rows.setdefault(plan_id, "claude")
        resolved.append((tenant, plan_id, kind, at, fell, why))
    names = {t.slug: t.name or t.slug for t, _role in tenants}
    days = [(now - timedelta(days=n)).date() for n in range(6, -1, -1)]
    out = []
    for plan_id, family in sorted(rows.items(), key=lambda kv: (PLAN_ORDER[kv[1]], int(_CLAUDE_PLAN.fullmatch(kv[0]).group(1))
                                                                   if _CLAUDE_PLAN.fullmatch(kv[0]) else 0, kv[0])):
        payload = readings.get(plan_id, (family, None))[1]
        mine = [r for r in resolved if r[1] == plan_id]
        kinds = Counter(r[2] for r in mine)
        state, until = _state(family, payload, now)
        row = {"id": plan_id, "family": family, "name": _name(plan_id, family, payload), "state": state, "until": until,
               "free": family == "lab", "estimate": family == "copilot",
               "as_of": (payload or {}).get("as_of"), "windows": _windows(family, payload),
               "week": {"writes": kinds["writing"], "reviews": kinds["review"], "schedules": kinds["schedules"]},
               "by_day": [{"day": d.isoformat(), "used": sum(1 for r in mine if r[3].date() == d)} for d in days],
               "by_company": [{"company": s["key"], "name": names.get(s["key"], s["key"]), "share_pct": s["share_pct"]}
                              for s in _share(Counter(r[0].slug for r in mine), len(mine))],
               "by_kind": [{"kind": s["key"], "share_pct": s["share_pct"]} for s in _share(kinds, len(mine))],
               "fallbacks": [{"from": _name(source, rows.get(source, "claude"), readings.get(source, (None, None))[1]), "why": why, "count": count}
                             for (source, why), count in
                             sorted(Counter((r[4], r[5]) for r in mine if r[4]).items(), key=lambda kv: (-kv[1], kv[0]))]}
        # the week's readings, for its pace against an even week (both companies' ticks read the same account)
        for window in row["windows"]:
            if window["kind"] == "week" and family in ("claude", "gpt"):
                window["readings"] = readings_of(history.get(plan_id, []), window.get("resets_at"), now)
        if family == "lab":
            row["windows"] = [{"kind": "week", "unit": "runs", "used": len(mine)}]
            if isinstance((payload or {}).get("load_pct"), int):
                row["load_pct"] = payload["load_pct"]
        if isinstance((payload or {}).get("plan"), str):
            row["plan"] = payload["plan"]
        out.append({k: v for k, v in row.items() if v is not None})
    return {"schema": 1, "as_of": _iso(now), "companies": company_rows(tenants), "plans": out}
