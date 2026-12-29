"""How we're improving: `GET /v1/improving` (docs/sessions.md, "How we're
improving").

Week against week, for the dashboards' card of that name: the same numbers
VECTOR's `flow` reads (work started, merged, live with its Done when passed,
the share of started work that ends live), the time from a ticket's first
start to live, the stuck middle at each week's end and the hours work spent
waiting at each of its steps, and each subscription's weekly use. Eight
whole weeks, each the seven local days before a midnight, newest last: the
newest week ends at today's midnight, so it is the last seven whole days
(never a part-week against a whole one).

Part of the session store's image, beside stats.py. Standard library only.
Every figure is read from events the store holds, one company at a time
under its own row-level security; a week before the store held anything of
the company is null, never a zero. Nothing here is estimated. The weekly
improvement check (docs/shift-doctor.md) names the worst bottleneck from the
same answer; nothing else decides by it. The lab's numbers (CI wait, the
merge line) come from labweeks.py.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import keeping
import overview
import stats as stats_mod

__all__ = ["improving", "WEEKS", "STUCK_STEPS", "METRICS", "LAB_METRICS", "FIX_MARK", "moved", "fix_of", "CACHE_SECONDS", "cache_slot", "weeks_of", "lost_between", "step_at"]

UTC = timezone.utc
WEEKS = 8
# The stuck middle as the card counts it: merged or in review, not yet live.
# The Done-when check is left out: it is the last look, not a wait.
STUCK_STEPS = ("review", "merge", "pin", "roll", "publish")
# The steps a card waits at before its merge; and how far back the tick's lists of living cards are read for when one left.
LEAVES, LOOK_BACK = ("review", "merge"), timedelta(days=14)
STEP_WORDS = {"review": "review", "merge": "the merge", "pin": "the lab pin", "roll": "the roll-out", "publish": "the publish"}
# Eight weeks of events is more than the minute stats keeps: ten minutes.
CACHE_SECONDS = 600
ENGINES = ("claude", "codex")

# Each number: its words, its unit, which way is better and where it comes from.
METRICS = {
    "started": ("Work started", "count", "up",
                "work sessions a ghost started in the week (an attempt.started that is not a review's), each once"),
    "merged": ("Merged", "count", "up", "pull requests merged in the week (pr.merged)"),
    "live": ("Live, Done-when passed", "count", "up",
             "of the work started in the week, the sessions whose latest state says flow_step live: the change runs where it ships "
             "and its Done when passed there"),
    "live_share": ("Started work that ends live", "share", "up",
                   "live of started, both as above: older weeks have had longer to get there"),
    "start_to_live_p50_s": ("Start to live, median", "seconds", "down",
                            "sessions that first reached live in the week: from their first work start to that state, the median"),
    "start_to_live_p90_s": ("Start to live, slowest tenth", "seconds", "down", "the same sessions, the 90th percentile"),
    "stuck": ("Stuck middle", "count", "down",
              "at the week's end, sessions whose latest state waited at review, merge, the lab pin, the roll-out or the publish"),
    "stuck_hours": ("Hours waiting in the middle", "hours", "down",
                    "hours in the week that sessions' states said they waited at review, merge, the pin, the roll-out or the publish"),
}
# Read from the lab's Prometheus (labweeks.py), not from events: null where the store is not set to read it.
LAB_METRICS = {
    "ci_wait_p50_s": ("CI wait, median", "seconds", "down",
                      "how long the company's CI jobs waited for a runner in the week, the median (the lab's ARC listener, "
                      "gha_job_startup_duration_seconds)"),
    "ci_wait_p90_s": ("CI wait, slowest tenth", "seconds", "down", "the same jobs, the 90th percentile"),
    "ci_waited_h": ("Hours CI jobs waited", "hours", "down", "every CI job's wait for a runner in the week, added up"),
    "line_merged": ("Merged by the merge line", "count", "up",
                    "pull requests the lab's merge line merged in the week (merge_queue_merged_total), every repository it drives"),
}
# A fix's number: any of the above, or one stuck step's hours (`hours.publish`).
FIX_MARK = re.compile(r"<!-- improving (\{[^<>]{1,400}\}) -->")
# A change smaller than this share either way is flat.
FLAT = 0.05


def cache_slot(now: datetime) -> str:
    """The quarter hour `now` is in: part of the answer's cache key, so an
    answer kept from before a company's midnight (every zone's midnight falls
    on a quarter hour) is not served after it."""
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:") + f"{now.minute // 15 * 15:02d}"


def weeks_of(tz, now: datetime) -> list:
    """The eight whole weeks, oldest first: [(start, end)] in UTC, each the
    seven local days before a local midnight, the newest ending at today's."""
    today = now.astimezone(tz).date()
    out = []
    for k in range(WEEKS, 0, -1):
        first = today - timedelta(days=7 * k)
        start = datetime.combine(first, datetime.min.time(), tzinfo=tz).astimezone(UTC)
        end = datetime.combine(first + timedelta(days=7), datetime.min.time(), tzinfo=tz).astimezone(UTC)
        out.append((start, end))
    return out


def step_at(states: list, moment: datetime) -> str | None:
    """The step of the latest state before `moment` ([(time, step)] in time
    order), None when there is none or it named no step. A state at exactly
    `moment` belongs to the week that starts there."""
    found = None
    for at, step in states:
        if at >= moment:
            break
        found = step
    return found


def lost_between(states: list, start: datetime, end: datetime, now: datetime) -> dict:
    """Seconds of [start, end) each stuck step held: each state holds from its
    time until the next one's, the last until now."""
    out = {step: 0.0 for step in STUCK_STEPS}
    for n, (at, step) in enumerate(states):
        if step not in out:
            continue
        until = states[n + 1][0] if n + 1 < len(states) else now
        lo, hi = max(at, start), min(until, end, now)
        if hi > lo:
            out[step] += (hi - lo).total_seconds()
    return out


def _median(values: list, fraction: float = 0.5):
    return stats_mod.percentile(values, fraction)


def steps_since(conn, tenant, first: datetime, now: datetime) -> dict:
    """The steps every session's states named from `first` to `now`, with the
    one it stood at when `first` came: {session: [(time, step)]}, in time order."""
    # Carried in: each session's latest state before `first`, however
    # old, where it waited at a stuck step (a wait from long ago still waits).
    carried = {session_id: (occurred, step) for session_id, occurred, step in conn.execute(
        "SELECT DISTINCT ON (session_id) session_id, occurred_at, payload->>'flow_step' FROM event WHERE tenant_id = %s AND type = 'state.changed' "
        "AND occurred_at < %s ORDER BY session_id, occurred_at DESC, seq DESC", (tenant.id, first)).fetchall() if step in STUCK_STEPS}
    # Then every state since, of those and of every session that named a step since.
    steps: dict = {s: [(at, -1, step)] for s, (at, step) in carried.items()}
    for session_id, occurred, seq, step in conn.execute(
            "SELECT session_id, occurred_at, seq, payload->>'flow_step' FROM event WHERE tenant_id = %s AND type = 'state.changed' "
            "AND occurred_at >= %s AND occurred_at <= %s AND (session_id = ANY(%s) OR session_id IN (SELECT DISTINCT session_id FROM event "
            "WHERE tenant_id = %s AND type = 'state.changed' AND occurred_at >= %s AND occurred_at <= %s AND payload ? 'flow_step'))",
            (tenant.id, first, now, list(carried), tenant.id, first, now)).fetchall():
        steps.setdefault(session_id, []).append((occurred, seq, step))
    # A ticket that left the feed (closed, or its pull request taken back) says no last state: its wait ended then, not never.
    # On 2026-12-28 these hours meant 322 tickets at review at any moment, and the feed had 115. Only before the merge: a merged card
    # leaves the feed's short list of recent ones while its change still waits for the pin or the publish.
    found = keeping.carried(conn, tenant.id)
    last = {s: max(states, key=lambda x: (x[0], x[1])) for s, states in steps.items()}
    left = [s for s, (at, _seq, step) in last.items() if step in LEAVES and keeping.gone(found, s, at)]
    seen = dict(conn.execute(
        "SELECT c.id, max(e.occurred_at) FROM event e CROSS JOIN LATERAL jsonb_to_recordset(e.payload->'sessions') AS c(id text) WHERE e.tenant_id = %s "
        "AND e.type = %s AND e.occurred_at >= %s AND e.occurred_at <= %s AND c.id = ANY(%s) GROUP BY c.id",
        (tenant.id, keeping.CARRIED, max(first, now - LOOK_BACK), now, left)).fetchall()) if left else {}
    for s in left:
        steps[s].append((max(seen.get(s, last[s][0]), last[s][0]), last[s][1] + 1, None))
    # (A session closes at its merge, so being closed says nothing: a merged change waits at the pin or the publish.)
    # The durations go by the states' times (and their order of writing where two share a time).
    steps = {s: [(at, step) for at, _seq, step in sorted(found, key=lambda x: (x[0], x[1]))] for s, found in steps.items()}
    return steps


def _one(conn, tenant, now: datetime) -> dict:
    tz_name, _source = stats_mod.company_zone(conn, tenant)
    tz = overview.zone(tz_name)
    weeks = weeks_of(tz, now)
    first, last = weeks[0][0], weeks[-1][1]
    history = conn.execute("SELECT min(occurred_at) FROM event WHERE tenant_id = %s AND type IN ('attempt.started', 'pr.merged', 'state.changed')",
                           (tenant.id,)).fetchone()[0]

    begun: list = []      # (session, when): each work start in the eight weeks
    for session_id, occurred in conn.execute(
            "SELECT e.session_id, e.occurred_at FROM event e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
            "WHERE e.tenant_id = %s AND e.type = 'attempt.started' AND e.occurred_at >= %s AND e.occurred_at < %s AND s.kind = ANY(%s) "
            "AND COALESCE(e.payload->>'mode', '') <> 'review' AND COALESCE(e.payload->>'workflow', '') <> 'review'",
            (tenant.id, first, last, list(stats_mod.WORK_KINDS))).fetchall():
        begun.append((session_id, occurred))
    merges = [row[0] for row in conn.execute(
        "SELECT occurred_at FROM event WHERE tenant_id = %s AND type = 'pr.merged' AND occurred_at >= %s AND occurred_at < %s", (tenant.id, first, last)).fetchall()]

    steps = steps_since(conn, tenant, first, now)
    # Whether a session started in a week is live: its current state, the one written last (stats.py reads it so), however old.
    begun_ids = sorted({s for s, _at in begun})
    latest = dict(conn.execute(
        "SELECT DISTINCT ON (session_id) session_id, payload->>'flow_step' FROM event WHERE tenant_id = %s AND type = 'state.changed' "
        "AND session_id = ANY(%s) ORDER BY session_id, seq DESC", (tenant.id, begun_ids)).fetchall()) if begun_ids else {}
    first_live = dict(conn.execute(
        "SELECT session_id, min(occurred_at) FROM event WHERE tenant_id = %s AND type = 'state.changed' AND session_id = ANY(%s) "
        "AND payload->>'flow_step' = 'live' GROUP BY session_id", (tenant.id, sorted(steps))).fetchall()) if steps else {}
    starts = stats_mod._first_starts(conn, tenant, sorted(s for s, at in first_live.items() if first <= at < last))

    def row(lo, hi):
        """One window's numbers ([lo, hi), wholly inside the eight weeks), or
        None when the store held nothing of the company before its end."""
        if history is None or history >= hi:
            return None
        started = {s for s, at in begun if lo <= at < hi}
        took = [int((at - starts[s]).total_seconds()) for s, at in first_live.items() if lo <= at < hi and starts.get(s) and starts[s] <= at]
        stuck = {step: 0 for step in STUCK_STEPS}
        lost = {step: 0.0 for step in STUCK_STEPS}
        for found in steps.values():
            at_end = step_at(found, hi)
            if at_end in stuck:
                stuck[at_end] += 1
            for step, seconds in lost_between(found, lo, hi, now).items():
                lost[step] += seconds
        return {"started": len(started), "merged": sum(1 for at in merges if lo <= at < hi), "live": sum(1 for s in started if latest.get(s) == "live"),
                "took": took, "stuck": stuck, "lost_s": {k: int(v) for k, v in lost.items()}}

    rows = [row(lo, hi) for lo, hi in weeks]
    # Each fix's week after: the seven local days from the first midnight after its first merge, once they have passed.
    fixes = []
    for session_id, short, title, mark, landed in _fix_rows(conn, tenant):
        window = None
        if landed is not None:
            day = landed.astimezone(tz).date() + timedelta(days=1)
            lo = datetime.combine(day, datetime.min.time(), tzinfo=tz).astimezone(UTC)
            hi = datetime.combine(day + timedelta(days=7), datetime.min.time(), tzinfo=tz).astimezone(UTC)
            if first <= lo and hi <= last:
                window = (lo, hi)
        fixes.append((session_id, short, title, mark, landed, window, row(*window) if window else None))
    active = bool(begun) or bool(merges) or any(first <= at < last for found in steps.values() for at, _step in found)
    return {"slug": tenant.slug, "tz": tz_name, "weeks": weeks, "rows": rows, "active": active, "accounts": _accounts(conn, tenant, weeks, now),
            "fixes": fixes}


def _accounts(conn, tenant, weeks: list, now: datetime) -> list:
    """Each model account's weekly use: the binding window's used share in
    its last reading of each week (null for a week with none, or whose last
    reading had none), and its latest reading now (sources.usage, however
    old: `age_s` says), with when it resets."""
    by: dict = {}
    for occurred, payload in conn.execute(
            "SELECT occurred_at, payload FROM event WHERE tenant_id = %s AND type = 'account.usage' AND occurred_at >= %s AND occurred_at < %s "
            "ORDER BY occurred_at, recorded_at", (tenant.id, weeks[0][0], weeks[-1][1])).fetchall():
        payload = payload or {}
        if payload.get("engine") in ENGINES:
            by.setdefault((payload["engine"], str(payload.get("account"))), []).append((occurred, payload))
    out = []
    for _session, _occurred, payload in stats_mod.sources.usage(conn, tenant):
        payload = payload or {}
        engine, account = payload.get("engine"), str(payload.get("account"))
        if engine not in ENGINES:
            continue
        readings = by.get((engine, account), [])
        week = []
        for lo, hi in weeks:
            inside = [p for at, p in readings if lo <= at < hi]
            week.append(inside[-1].get("used_pct") if inside else None)
        out.append({"company": tenant.slug, "engine": engine, "account": payload.get("account"),
                    "label": payload.get("label") or f"account {payload.get('account')}", "weeks": week,
                    **stats_mod.sources.windows_of(payload, now)})
    out.sort(key=lambda a: (a["engine"], str(a["account"]).zfill(4)))
    return out


def _sum(values: list):
    known = [v for v in values if v is not None]
    return sum(known) if known else None


def _values(rows: list) -> dict:
    """The card's numbers for one set of rows (one company's, or each week's
    rows of every company together): {metric: [per week]}."""
    out = {key: [] for key in METRICS}
    for week in rows:
        if not week:
            for key in out:
                out[key].append(None)
            continue
        started, live = _sum([r["started"] for r in week]), _sum([r["live"] for r in week])
        took = [t for r in week for t in r["took"]]
        out["started"].append(started)
        out["merged"].append(_sum([r["merged"] for r in week]))
        out["live"].append(live)
        out["live_share"].append(stats_mod.rate(live, started) if started else None)
        out["start_to_live_p50_s"].append(_median(took))
        out["start_to_live_p90_s"].append(_median(took, 0.9))
        out["stuck"].append(sum(sum(r["stuck"].values()) for r in week))
        out["stuck_hours"].append(round(sum(sum(r["lost_s"].values()) for r in week) / 3600, 1))
    return out


def _by_step(rows: list, key: str, hours: bool = False) -> list:
    out = []
    for week in rows:
        if not week:
            out.append(None)
            continue
        found = {step: sum(r[key][step] for r in week) for step in STUCK_STEPS}
        out.append({k: round(v / 3600, 1) for k, v in found.items()} if hours else found)
    return out


def moved(before, after, good: str) -> str | None:
    """better, worse or flat: by which way is good, never by up or down."""
    if before is None or after is None:
        return None
    if before == 0:
        return "flat" if after == 0 else ("better" if (after > 0) == (good == "up") else "worse")
    change = (after - before) / abs(before)
    if abs(change) < FLAT:
        return "flat"
    return "better" if (change > 0) == (good == "up") else "worse"


def fix_of(body: str | None) -> dict | None:
    """The improvement check's mark in a ticket's text: {metric, before,
    week_to}, or None."""
    found = FIX_MARK.search(body or "")
    if not found:
        return None
    try:
        mark = json.loads(found.group(1))
    except ValueError:
        return None
    metric = mark.get("metric") if isinstance(mark, dict) else None
    known = set(METRICS) | set(LAB_METRICS) | {f"hours.{step}" for step in STUCK_STEPS}
    before = mark.get("before") if isinstance(mark, dict) else None
    if (not isinstance(metric, str) or metric not in known or not isinstance(before, (int, float)) or isinstance(before, bool)
            or not 0 <= before <= 1e9):
        return None
    return {"metric": metric, "before": mark["before"], "week_to": overview.parse_time(mark.get("week_to"))}


def _fix_rows(conn, tenant) -> list:
    """Work whose ticket carries the improvement check's mark: (session, its
    title, short id, the mark, when it first merged, when it first went live)."""
    out = []
    for session_id, short, title, body in conn.execute(
            "SELECT DISTINCT ON (t.session_id) t.session_id, s.short_id, w.title, t.body FROM ticket_text t JOIN session s ON s.tenant_id = t.tenant_id "
            "AND s.id = t.session_id JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id WHERE t.tenant_id = %s "
            "AND t.body LIKE '%%<!-- improving {%%' ORDER BY t.session_id, t.created_at DESC", (tenant.id,)).fetchall():
        mark = fix_of(body)
        if mark is None:
            continue
        landed = conn.execute("SELECT min(occurred_at) FROM event WHERE tenant_id = %s AND session_id = %s AND type = 'pr.merged'",
                              (tenant.id, session_id)).fetchone()[0]
        out.append((session_id, short, title, mark, landed))
    return out


def _series(values: dict, hours: list, lab: dict) -> dict:
    """Every number a fix may target, for these rows: the card's, each step's hours, the lab's."""
    out = dict(values)
    for step in STUCK_STEPS:
        out[f"hours.{step}"] = [(week or {}).get(step) if week else None for week in hours]
    out.update(lab)
    return out


def improving(pool, tenants: list, now: datetime, lab=None) -> dict:
    """`GET /v1/improving` over `tenants` ([(Tenant, role)])."""
    parts = []
    for tenant, _role in tenants:
        with pool.connection() as conn, conn.transaction():
            overview.as_tenant(conn, tenant.id)
            parts.append(_one(conn, tenant, now))
    together = [[p["rows"][n] for p in parts if p["rows"][n]] for n in range(WEEKS)]
    together = [week or None for week in together]
    mine = {p["slug"]: [[row] if row else None for row in p["rows"]] for p in parts}
    values_all, values_by = _values(together), {slug: _values(rows) for slug, rows in mine.items()}
    zones = {p["tz"] for p in parts}
    # The lab's readings, outside any transaction: each company's own, and every company's here together.
    slugs = {p["slug"] for p in parts}
    lab_by, lab_all = {}, {key: [None] * WEEKS for key in LAB_METRICS}
    lines_all: list = [None] * WEEKS
    for p in parts:
        mine_lab = {key: [None] * WEEKS for key in LAB_METRICS}
        for n, (lo, hi) in enumerate(p["weeks"]):
            week = lab.company_week(p["slug"], lo, hi, now) if lab is not None else None
            for key in LAB_METRICS:
                mine_lab[key][n] = (week or {}).get(key)
        lab_by[p["slug"]] = mine_lab
    if lab is not None and parts:
        # Quantiles are never added up: every company's together only when this answer covers every company the lab's CI is for,
        # and they all count the same weeks (one time zone).
        whole = set(lab.orgs.values()) <= slugs and len({tuple(p["weeks"]) for p in parts}) == 1
        line_part = next((p for p in parts if p["slug"] == lab.line_company), None)
        for n, (lo, hi) in enumerate(parts[0]["weeks"]):
            mine_n = [lab_by[p["slug"]] for p in parts]
            for key in ("ci_waited_h", "line_merged"):
                known = [m[key][n] for m in mine_n if m[key][n] is not None]
                lab_all[key][n] = round(sum(known), 1) if known else None
            if len(parts) == 1:
                for key in ("ci_wait_p50_s", "ci_wait_p90_s"):
                    lab_all[key][n] = mine_n[0][key][n]
            elif whole:
                week = lab.all_week(lo, hi, now)
                for key in ("ci_wait_p50_s", "ci_wait_p90_s"):
                    lab_all[key][n] = (week or {}).get(key)
            if line_part is not None:
                week = lab.company_week(lab.line_company, *line_part["weeks"][n], now)
                lines_all[n] = (week or {}).get("lines")
    metrics = {}
    for key, (label, unit, good, basis) in METRICS.items():
        metrics[key] = {"label": label, "unit": unit, "good": good, "basis": basis, "all": values_all[key],
                        "by_company": {slug: v[key] for slug, v in values_by.items()}}
    for key, (label, unit, good, basis) in LAB_METRICS.items():
        metrics[key] = {"label": label, "unit": unit, "good": good, "basis": basis, "all": lab_all[key],
                        "by_company": {slug: v[key] for slug, v in lab_by.items()}}

    # Fixes: work filed by the improvement check, once merged, with its number before and in its week after.
    words = {**METRICS, **LAB_METRICS, **{f"hours.{step}": (f"Hours waiting at {STEP_WORDS[step]}", "hours", "down",
                                                            f"hours sessions waited at {STEP_WORDS[step]}") for step in STUCK_STEPS}}
    fixes = []
    for p in parts:
        for session_id, short, title, mark, landed, window, after_row in p["fixes"]:
            label, unit, good, _basis = words[mark["metric"]]
            after = None
            if window is not None:
                if mark["metric"] in LAB_METRICS:
                    after = ((lab.company_week(p["slug"], window[0], window[1], now) if lab is not None else None) or {}).get(mark["metric"])
                elif after_row is not None:
                    after = _series(_values([[after_row]]), _by_step([[after_row]], "lost_s", True), {})[mark["metric"]][0]
            fixes.append({**stats_mod.session_item(p["slug"], session_id, short, title), "metric": mark["metric"], "label": label, "unit": unit,
                          "good": good, "before": mark["before"], "before_week_to": overview.iso(mark["week_to"]), "after": after,
                          "after_from": overview.iso(window[0]) if window else None, "after_to": overview.iso(window[1]) if window else None,
                          "landed_at": overview.iso(landed), "moved": moved(mark["before"], after, good)})
    fixes.sort(key=lambda f: (f["landed_at"] is None, f["landed_at"] or ""))
    accounts = [a for p in parts for a in p["accounts"]]
    answer = {
        "schema": 1, "generated_at": overview.iso(now), "companies": overview.company_rows(tenants),
        "state": "ok" if any(p["active"] for p in parts) else "unavailable",
        "weeks": {"count": WEEKS, "timezone": zones.pop() if len(zones) == 1 else None,
                  "by_company": {p["slug"]: [{"from": overview.iso(lo), "to": overview.iso(hi)} for lo, hi in p["weeks"]] for p in parts},
                  "basis": "each week is the seven local days before a midnight in the company's time zone, oldest first; the newest ends at "
                           "today's midnight, so today is in none of them"},
        "metrics": metrics,
        "stuck_by_step": {"all": _by_step(together, "stuck"), "by_company": {s: _by_step(r, "stuck") for s, r in mine.items()},
                          "basis": "at each week's end, the sessions whose latest state waited at that step"},
        "hours_by_step": {"all": _by_step(together, "lost_s", True), "by_company": {s: _by_step(r, "lost_s", True) for s, r in mine.items()},
                          "basis": "hours in each week sessions' states said they waited at that step (a state holds until the next one)"},
        "lines_by_repo": {"all": lines_all, "basis": "what the lab's merge line merged in each week, by repository (merge_queue_merged_total)"},
        "lab": {"state": "ok" if lab is not None else "unavailable",
                **({} if lab is not None else {"reason": "This store is not set to read the lab's Prometheus (`lab_weeks` in its configuration)."})},
        "fixes": {"items": fixes, "basis": "work the weekly improvement check filed (its ticket carries the check's mark: the number it targets "
                                            "and its value the week it was filed), once merged: that number in the first whole week after the "
                                            "merge, and whether it moved the good way (a change under 5% is flat). Work done outside the "
                                            "ghosts has no ticket text here and is not listed"},
        "subscriptions": {"state": "ok" if accounts else "unavailable", "accounts": accounts,
                          "basis": "each model account's weekly window: the share used in its last reading of each week (null: no reading that "
                                   "week), and its latest reading with when it resets and how old it is"},
    }
    if answer["state"] == "unavailable":
        answer["reason"] = "No company here has sent work to the store in the last eight weeks."
    if not accounts:
        answer["subscriptions"]["reason"] = "No company here has sent its accounts' usage yet (the tick sends it with the status feed)."
    return answer
