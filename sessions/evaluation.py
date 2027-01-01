"""Evaluate the system: `GET /v1/evaluation` (docs/sessions.md, "Evaluate the
system").

One answer that says how a company's ghosts and machines did over the last 24
hours and the last 7 days, for every surface that shows it (ghost's `evaluate`,
the dashboards, VECTOR): what landed each day and by whom, how many ghosts were
at work each hour against the limit, the way from ready to live with the median
time of each step, how the runs ended and what they had cost, what holds the
open cards now, the machines, every plan's use, and the largest losses with the
ticket each has. Each figure stands beside the same figure of the window before
it, so two answers a day apart say what changed.

It counts nothing a second way: the slots, the held cards, the plans, the
waiting at a step and the improvement check's tickets are the other answers'
own code (stats.py, overview.py, plans.py, improving.py). What the store is not
told is null with why, never a zero and never a guess; a cause appears only as
the word a ledger wrote, with its count.

Part of the session store's image, beside stats.py. Standard library only.
Each company under its own row-level security. No decision reads any of it.
"""

from __future__ import annotations

import bisect
import re
import urllib.error
from datetime import datetime, timedelta, timezone

import improving as improving_mod
import overview
import plans as plans_mod
import stats as stats_mod

__all__ = ["evaluation", "STEPS", "RUN_WORDS", "WINDOWS", "CACHE_SECONDS"]

UTC = timezone.utc
CACHE_SECONDS = 600
DAY = timedelta(days=1)
WINDOWS = {"day": DAY, "week": 7 * DAY}
LANDED_DAYS = 7                       # whole days before today, and today
HOURS = 24
# What a tick says of the limit and of the ready tickets holds until the next one, at most this long: past it nobody knows.
TICK_HOLDS = timedelta(hours=1)
# A run's end comes with a later tick. A run this old with no end told will not get one.
NO_END_AFTER = timedelta(hours=6)
# The longest a run with its fix rounds takes (8.4 hours in the week to 2026-12-28): an end told later is no length.
LONGEST = timedelta(hours=12)
# The feed's words for a card whose run was dispatched, waits for a machine or was not found in this reading: it may go on.
MAY_GO_ON = ("No active workflow%", "Workflow status unavailable%", "Workflow waiting%", "Queued · awaiting %", "Dispatch attempted%", "Selected ·%")
# A feed this soon after a start may have been read before it.
FEED_BEHIND = timedelta(minutes=5)
MAX_HELD = 12
# The jobs of a work run (.github/workflows/work.yml), by the names the lab's runners count them under. The first is the
# ghost itself; the others are the run's own steps around it.
GHOST_JOB = "Agent"
WORK_JOBS = (GHOST_JOB, "Fetch the ledgers from the lab", "Prepare", "Look up the repository's caches", "Ticket (author)", "Check the commits",
             "Tests (sandbox, no credentials)", "Wait for the lab's checks", "Ticket (review-gate)", "Gate (pre-filter and gate reviewer)",
             "Review (record the gate's verdict)", "Ticket (second-review)", "Second review (Claude, no tools)", "Fetch the ledgers for publish",
             "Publish and record", "Ledger lines were lost", "Open the lab pull request")
UNLOCKS = 3
_MACHINE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")

# The way from ready to live: (key, plain words, what the store reads it from).
STEPS = (
    ("ready", "Ready", "first seen queued for a start"),
    ("started", "Started", "a ghost's first run on it (not a review)"),
    ("change", "Change pushed", "its first pull request, or its first run that pushed its work"),
    ("reviewed", "Reviewed", "its first verdict to approve or to send back"),
    ("approved", "Approved", "its first approval with low risk"),
    ("landed", "Landed", "its pull request merged"),
    ("live", "Live", "its change runs where it ships and its Done when passed, or cannot be checked"),
)
# How a run ended (`attempt.finished` outcome, agentlib/handoffnote.py STOP_WORDS), in plain words.
RUN_WORDS = {
    "published": "pushed its work", "ended": "ended with nothing to push", "quota": "its plan ran out of room", "cap": "hit its time, turn or token limit",
    "review": "the reviewer sent it back", "checks": "the system's checks refused its commits", "ci": "its pull request's checks stayed red",
    "signin": "a sign-in failed", "lost": "something around its work failed it", "tool": "the machine lacked a tool", "blocked": "said it cannot be done, or asked",
    "stopped": "a person stopped it", "other": "ended without finishing", "cancelled": "was called off", "no_end": "no end was ever told",
    "reviewers": "every plan that may review it was spent", "github": "GitHub's API allowance ran out",
}
# Ends the ledgers name more closely than their class does: the reason's own words (agentlib/failcause.py CAUSES).
CLOSER = {"every model that may review the change is on a spent plan": "reviewers", "GitHub's API allowance ran out": "github"}
# Ends that gave something: everything else is a run that ended without its work pushed.
GAVE = ("published", "ended")
SLOT_LOSS, WAIT_LOSS = "slot", "wait"


def _hours(seconds: float) -> float:
    return round(seconds / 3600, 1)


def _unavailable(reason: str) -> dict:
    return {"state": "unavailable", "reason": reason}


def _pair(now_value, before_value, good: str) -> dict:
    return {"now": now_value, "before": before_value, "good": good, "moved": improving_mod.moved(before_value, now_value, good)}


# ------------------------------------------------------------------ what the store holds

def _landed(conn, tenant, window) -> tuple:
    """({local day: {repository: [ghosts' merges, others']}} of the pull requests the store was told of, {(repository,
    number)} of the ghosts')."""
    merged, _closed = stats_mod._landed(conn, tenant, window)
    info = stats_mod._sessions(conn, tenant, sorted({m[0] for m in merged}))
    out, mine = {}, set()
    for session_id, _seq, occurred, payload in merged:
        repo = str(stats_mod.project_of(payload) or "").rsplit("/", 1)[-1]
        found = out.setdefault(window.key_of(occurred), {}).setdefault(repo, [0, 0])
        ghosts = bool((info.get(session_id) or (None,) * 4)[3])
        found[0 if ghosts else 1] += 1
        if ghosts and payload.get("pr") is not None:
            mine.add((repo, str(payload["pr"])))
    return out, mine


def _ticks(conn, tenant, start: datetime, now: datetime) -> list:
    """Every tick's reading since `start`, each tick once: [(at, in use, limit, ready, started)]."""
    rows = conn.execute(
        "SELECT DISTINCT ON (payload->>'run_id') occurred_at, payload FROM event WHERE tenant_id = %s AND type = 'fleet.tick' "
        "AND occurred_at >= %s AND occurred_at <= %s ORDER BY payload->>'run_id', recorded_at DESC, seq DESC", (tenant.id, start, now)).fetchall()
    out = []
    for at, payload in rows:
        slots = payload.get("slots") if isinstance((payload or {}).get("slots"), dict) else {}
        whole = stats_mod._whole
        out.append((at, whole(slots.get("in_use")), whole(slots.get("capacity")), whole(payload.get("ready")), whole(payload.get("started"))))
    return sorted(out, key=lambda t: t[0])


class AtWork:
    """How many work runs were going, from each run's start to its end, never
    from a tick's own count: a tick writes its slots down when it has just
    filled them, with the starts it only plans (in the night to 2026-12-24 it
    said 39 of 40 where 25 were at work). A run whose end was never told
    counts to where the feed shows it gone (`_starts`), or else for the mean
    length of the others: an estimate, and `untold` says of how many. With
    neither, nothing is known."""

    def __init__(self, runs: list, now: datetime, guessed=()):
        """`runs`: [(started, ended or None)]; `guessed`: the starts of those whose end nobody told, only the feed showed."""
        # An end told a day late (a cancel written the next day) says nothing of how long it ran.
        runs = [(began, ended if ended is not None and began <= ended <= began + LONGEST else None) for began, ended in runs]
        ends = [(ended - began).total_seconds() for began, ended in runs if ended is not None]
        self.usual = sum(ends) / len(ends) if ends else None
        self.known = bool(ends) or not runs
        self.untold = sorted([began for began, ended in runs if ended is None] + list(guessed))
        moves: dict = {}
        for began, ended in runs if self.known else ():
            if ended is None:
                ended = began + timedelta(seconds=self.usual)
            ended = min(ended, now)
            if began < ended:
                moves[began], moves[ended] = moves.get(began, 0) + 1, moves.get(ended, 0) - 1
        self.at, self.level, self.area = sorted(moves), [], []
        level, area = 0, 0.0
        for n, moment in enumerate(self.at):
            area += level * (moment - self.at[n - 1]).total_seconds() if n else 0.0
            level += moves[moment]
            self.level.append(level)
            self.area.append(area)

    def until(self, moment: datetime) -> float:
        """The seconds of work before `moment`, all runs together."""
        n = bisect.bisect_right(self.at, moment) - 1
        return self.area[n] + self.level[n] * (moment - self.at[n]).total_seconds() if n >= 0 else 0.0

    def between(self, lo: datetime, hi: datetime) -> float:
        return self.until(hi) - self.until(lo)

    def now(self, moment: datetime) -> int | None:
        """How many are going at `moment`."""
        n = bisect.bisect_left(self.at, moment) - 1
        return (self.level[n] if n >= 0 else 0) if self.known else None


def slot_hours(ticks: list, work: AtWork, lo: datetime, hi: datetime) -> dict:
    """Over [lo, hi): the hours of slots at work, of slots there were, and of
    free slots while a ready ticket had not started; `known_h`, how many of
    the window's hours a tick's word on the limit covers, `untold`, the
    starts in it whose end was never told."""
    used = limit = free = known = 0.0
    for n, (at, _in_use, capacity, ready, started) in enumerate(ticks):
        if capacity is None or not work.known:
            continue
        until = min(at + TICK_HOLDS, ticks[n + 1][0]) if n + 1 < len(ticks) else at + TICK_HOLDS
        a, b = max(at, lo), min(until, hi)
        seconds = (b - a).total_seconds()
        if seconds <= 0:
            continue
        busy = work.between(a, b)
        known, used, limit = known + seconds, used + busy, limit + seconds * capacity
        if ready is not None and started is not None and ready > started:
            free += max(0.0, seconds * capacity - busy)
    return {"known_h": _hours(known), "used_h": _hours(used) if known else None, "limit_h": _hours(limit) if known else None,
            "free_while_ready_h": _hours(free) if known else None, "at_work": round(used / known, 1) if known else None,
            "limit": round(limit / known, 1) if known else None,
            "untold": bisect.bisect_left(work.untold, hi) - bisect.bisect_left(work.untold, lo)}


def by_hour(ticks: list, work: AtWork, now: datetime, begun: list) -> list:
    """The last 24 clock hours and this one, oldest first: the mean at work
    in each and the runs started (`begun`: when each did, in order), null for
    an hour no tick was heard in."""
    first = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=HOURS)
    out = []
    for n in range(HOURS + 1):
        lo = first + timedelta(hours=n)
        hi = min(lo + timedelta(hours=1), now)
        found = [t for t in ticks if lo <= t[0] < lo + timedelta(hours=1) and t[2] is not None]
        out.append({"at": overview.iso(lo), "partial": n == HOURS,
                    "at_work": round(work.between(lo, hi) / (hi - lo).total_seconds(), 1) if found and work.known and hi > lo else None,
                    "limit": max(t[2] for t in found) if found else None, "started": bisect.bisect_left(begun, hi) - bisect.bisect_left(begun, lo) if found else None})
    return out


def _reached(conn, tenant, start: datetime, now: datetime) -> list:
    """When each piece of work first reached each step: one row per session
    that has an event of a step since `start`, its whole history read, so a
    first is a first ever."""
    return conn.execute(
        "SELECT min(e.occurred_at) FILTER (WHERE e.type = 'state.changed' AND starts_with(e.payload->>'phrase', 'Queued')), "
        "min(e.occurred_at) FILTER (WHERE e.type = 'attempt.started'), "
        "min(e.occurred_at) FILTER (WHERE e.type IN ('pr.opened', 'attempt.finished')), "
        "min(e.occurred_at) FILTER (WHERE e.type = 'review.verdict'), "
        "min(e.occurred_at) FILTER (WHERE e.type = 'review.verdict' AND e.payload->>'verdict' = 'approve' AND e.payload->>'risk' = 'low'), "
        "min(e.occurred_at) FILTER (WHERE e.type = 'pr.merged'), "
        "min(e.occurred_at) FILTER (WHERE e.type = 'state.changed' AND e.payload->>'flow_step' = 'live') "
        "FROM event e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id WHERE e.tenant_id = %s AND s.kind = ANY(%s) "
        "AND e.occurred_at <= %s AND e.session_id IN (SELECT DISTINCT session_id FROM event WHERE tenant_id = %s AND occurred_at >= %s AND occurred_at <= %s "
        "AND type IN ('state.changed', 'attempt.started', 'pr.opened', 'attempt.finished', 'review.verdict', 'pr.merged')) AND CASE e.type "
        "WHEN 'state.changed' THEN starts_with(e.payload->>'phrase', 'Queued') OR e.payload->>'flow_step' = 'live' "
        "WHEN 'attempt.started' THEN COALESCE(e.payload->>'mode', '') <> 'review' AND COALESCE(e.payload->>'workflow', '') <> 'review' "
        "WHEN 'attempt.finished' THEN e.payload->>'outcome' = 'published' "
        "WHEN 'review.verdict' THEN e.payload->>'reviewer' IN ('gate', 'second') AND e.payload->>'verdict' IN ('approve', 'request_changes') "
        "AND COALESCE(e.payload->>'error', '') <> 'checks' "
        "ELSE e.type IN ('pr.opened', 'pr.merged') END GROUP BY e.session_id",
        (tenant.id, list(stats_mod.WORK_KINDS), now, tenant.id, start, now)).fetchall()


def funnel(rows: list, lo: datetime, hi: datetime) -> list:
    """Per step: how much work first reached it in [lo, hi), and the median
    time since the step before it, of the work that has both in that order."""
    out = []
    for n, (key, _label, _basis) in enumerate(STEPS):
        here = [r for r in rows if r[n] is not None and lo <= r[n] < hi]
        took = [int((r[n] - r[n - 1]).total_seconds()) for r in here if n and r[n - 1] is not None and r[n - 1] <= r[n]]
        out.append({"step": key, "count": len(here), "p50_s": stats_mod.percentile(took, 0.5), "timed": len(took) if n else None})
    return out


def paired(rows: list) -> tuple:
    """Each start of a work run with its end, from `rows`, one ticket's after
    the other's and each in time order: [(session, "start", at, None) or
    (session, "handover", ...) or (session, "end", at, how)].
    ([[session, began, ended or None, how or None, the next start or None]],
    [(at, how)] of the ends no start here goes with).

    A start's record carries the run that wrote its ledger line (the tick) and
    its end's the work run, so no id ties them. A ticket has one work run at a
    time (of 855 pairs on 2026-12-27, one overlapped), so the end after a start
    and before the next is its own. The rounds a run asks for itself are no
    starts: the end is the last one's. A hand-over goes on with the same run."""
    out, loose, going = [], [], None
    for session, what, at, how in rows:
        if going is not None and going[0] != session:
            going = None
        if what == "end":
            if going is None:
                loose.append((at, how))
            else:
                going[2], going[3], going = at, how, None
            continue
        if going is not None:
            if what == "handover":
                continue
            going[4] = at
        going = [session, at, None, None, None]
        out.append(going)
    return out, loose


def _starts(conn, tenant, start: datetime, now: datetime) -> tuple:
    """(AtWork, every end of a work run since `start` as [(at, how, seconds it had run or None)], when each run began). A run
    whose end nobody told ended where the feed first shows it gone, up to a tick late, and before its ticket's next start; one
    the feed does not show gone is still going, or, past NO_END_AFTER, nobody knows."""
    rows = []
    for session, kind, at, how_started, outcome, reason in conn.execute(
            "SELECT session_id, type, occurred_at, payload->>'kind', payload->>'outcome', payload->>'stop_reason' FROM event WHERE tenant_id = %s "
            "AND type IN ('attempt.started', 'attempt.finished', 'attempt.cancelled') AND occurred_at >= %s AND occurred_at <= %s "
            "AND COALESCE(payload->>'mode', '') <> 'review' AND COALESCE(payload->>'workflow', '') <> 'review' ORDER BY session_id, occurred_at, seq",
            (tenant.id, start - LONGEST, now)).fetchall():
        if kind == "attempt.started":
            rows.append((session, "handover" if how_started == "handover" else "start", at, None))
        else:
            rows.append((session, "end", at, "cancelled" if kind == "attempt.cancelled" else CLOSER[reason] if reason in CLOSER
                         else outcome if outcome in RUN_WORDS else "other"))
    runs, loose = paired(rows)
    open_ = [run for run in runs if run[2] is None]
    gone = {(session, began): at for session, began, at in conn.execute(
        "SELECT u.session, u.began, (SELECT min(e.occurred_at) FROM event e WHERE e.tenant_id = %s AND e.session_id = u.session AND e.type = 'state.changed' "
        "AND e.occurred_at > u.began + %s AND e.occurred_at <= %s AND COALESCE(e.payload->>'lane', '') <> 'working' "
        "AND NOT COALESCE(e.payload->>'phrase', '') LIKE ANY(%s)) FROM unnest(%s::text[], %s::timestamptz[]) AS u(session, began)",
        (tenant.id, FEED_BEHIND, now, list(MAY_GO_ON), [run[0] for run in open_], [run[1] for run in open_])).fetchall()} if open_ else {}
    spans, guessed, ends = [], [], [(at, how, None) for at, how in loose if at >= start]
    for session, began, ended, how, following in runs:
        if ended is not None:
            spans.append((began, ended))
            if ended >= start:
                ends.append((ended, how, (ended - began).total_seconds() if ended <= began + LONGEST else None))
            continue
        shown = min((at for at in (gone.get((session, began)), following) if at is not None), default=None)
        if shown is not None:
            guessed.append(began)
            spans.append((began, min(shown, began + LONGEST)))
        else:
            spans.append((began, now if began > now - NO_END_AFTER else None))
        if began >= start and (shown is not None or began <= now - NO_END_AFTER):
            ends.append((began, "no_end", None))
    return AtWork(spans, now, guessed), ends, sorted(run[1] for run in runs)


def run_ends(runs: list, lo: datetime, hi: datetime) -> list:
    """How the runs of [lo, hi) ended, the most hours first."""
    by: dict = {}
    for at, how, seconds in runs:
        if lo <= at < hi:
            found = by.setdefault(how, [0, 0.0, 0])
            found[0] += 1
            if seconds is not None:
                found[1], found[2] = found[1] + seconds, found[2] + 1
    return sorted(({"how": how, "words": RUN_WORDS[how], "gave": how in GAVE, "runs": n, "hours": _hours(seconds) if timed else None, "timed": timed}
                   for how, (n, seconds, timed) in by.items()), key=lambda r: (-(r["hours"] or 0), -r["runs"], r["how"]))


def _waited(steps: dict, lo: datetime, hi: datetime, now: datetime) -> dict:
    total = {step: 0.0 for step in improving_mod.STUCK_STEPS}
    for states in steps.values():
        for step, seconds in improving_mod.lost_between(states, lo, hi, now).items():
            total[step] += seconds
    return {step: _hours(seconds) for step, seconds in total.items()}


def _one(conn, tenant, now: datetime) -> dict:
    tz_name, _source = stats_mod.company_zone(conn, tenant)
    window = stats_mod.Window(tz_name, now, LANDED_DAYS, "day")
    start = now - 2 * WINDOWS["week"]
    tickets = {}
    for session_id, short, title, mark, landed in improving_mod._fix_rows(conn, tenant):
        if landed is None:            # one that landed was the last fix's: it is no longer the way forward
            tickets.setdefault(mark["metric"], stats_mod.session_item(tenant.slug, session_id, short, title))
    history = conn.execute("SELECT min(occurred_at) FROM event WHERE tenant_id = %s AND type IN ('attempt.started', 'pr.merged', 'state.changed')",
                           (tenant.id,)).fetchone()[0]
    landed, mine = _landed(conn, tenant, window)
    work, runs, begun = _starts(conn, tenant, start, now)
    return {"work": work, "begun": begun, "tz": tz_name, "window": window, "history": history, "landed": landed, "mine": mine, "ticks": _ticks(conn, tenant, start, now),
            "reached": _reached(conn, tenant, start, now), "runs": runs,
            "steps": improving_mod.steps_since(conn, tenant, start, now), "tickets": tickets}


# ------------------------------------------------------------------ what the lab counts

def _ask(lab, query: str, at: datetime) -> list | None:
    try:
        return lab.fetch(query, at)
    except (OSError, urllib.error.URLError, ValueError, TimeoutError, KeyError, TypeError):
        return None


def _value(row: dict) -> float | None:
    try:
        number = float((row.get("value") or [None, None])[1])
    except (TypeError, ValueError, IndexError):
        return None
    return number if 0 <= number < 1e15 else None


def _line(lab, days: list, now: datetime) -> dict | None:
    """{(start of day): {repository: merges}} as the lab's merge line counts them, or None when it could not be read."""
    out = {}
    for lo, hi in days:
        end = min(hi, now)
        merged = out.setdefault(lo, {})
        # The line on GitHub, and the line of a repository whose main is on the lab's own Git server (docs/forge-main.md).
        for counter in ("merge_queue_merged_total", "merge_queue_main_landed_total"):
            rows = _ask(lab, f"sum by (repo) (increase({counter}[{max(60, int((end - lo).total_seconds()))}s]))", end)
            if rows is None:
                return None           # one read that failed is enough: no answer waits for sixteen of them
            for row in rows:
                repo, count = (row.get("metric") or {}).get("repo"), _value(row)
                # `app:forge` counts what the lab landed first and GitHub's line merges again: once is enough.
                if isinstance(repo, str) and ":" not in repo and count is not None:
                    name = repo.rsplit("/", 1)[-1]
                    merged[name] = merged.get(name, 0) + round(count)
    return out


def _job_hours(lab, slug: str, lo: datetime, hi: datetime) -> tuple | None:
    """(hours of the ghosts themselves, of their runs' other jobs) over [lo, hi), from what the lab's runners count of each
    job; None when it cannot be read. Only a repository that ran ghosts counts: "Prepare" is a common name."""
    orgs = sorted(org for org, company in (getattr(lab, "orgs", None) or {}).items() if company == slug)
    if not orgs:
        return None
    rows = _ask(lab, f'sum by (organization, repository, job_name) (increase(gha_job_execution_duration_seconds_sum{{organization=~"{"|".join(orgs)}"}}'
                     f"[{int((hi - lo).total_seconds())}s]))", hi)
    by: dict = {}
    for row in rows or ():
        metric, seconds = row.get("metric") or {}, _value(row)
        if metric.get("job_name") in WORK_JOBS and seconds is not None:
            by.setdefault((metric.get("organization"), metric.get("repository")), {})[metric["job_name"]] = seconds
    mine = [jobs for jobs in by.values() if GHOST_JOB in jobs]
    if not mine:
        return None
    ghosts = sum(jobs[GHOST_JOB] for jobs in mine)
    return ghosts / 3600, (sum(sum(jobs.values()) for jobs in mine) - ghosts) / 3600


def places(slots: dict | None, work: AtWork, jobs: tuple | None, lo: datetime, hi: datetime) -> dict | None:
    """Where the hours of the places went, over the hours a tick's limit covers: the ghost at work, its run's other steps,
    the run waiting for a machine, the place empty while a ticket was ready, and empty with none. What a run held and no
    job of it used is the wait. The lab counts whole windows, so its hours are taken in the share the ticks cover."""
    if not slots or slots["limit_h"] is None:
        return None
    held = work.between(lo, hi) / 3600
    out = {"places_h": slots["limit_h"], "ghost_h": None, "other_steps_h": None, "waiting_machine_h": None, "held_h": slots["used_h"],
           "empty_ready_h": slots["free_while_ready_h"], "empty_h": round(max(0.0, slots["limit_h"] - slots["used_h"] - slots["free_while_ready_h"]), 1)}
    if jobs is not None and held:
        part = min(1.0, slots["used_h"] / held)
        out.update(ghost_h=round(jobs[0] * part, 1), other_steps_h=round(jobs[1] * part, 1),
                   waiting_machine_h=round(max(0.0, held - jobs[0] - jobs[1]) * part, 1))
    return out


def _machines(lab, now: datetime) -> dict:
    """Each machine of the lab over the last 24 hours: the share of its processor and memory in use, and now the share booked."""
    booked = ("sum by (node) (kube_pod_container_resource_requests{{resource=\"{0}\"}} * on (namespace, pod) group_left () "
              "(kube_pod_status_phase{{phase=\"Running\"}} == 1)) / on (node) kube_node_status_allocatable{{resource=\"{0}\"}}")
    names = _ask(lab, "kube_node_info", now)
    if names is None:
        return _unavailable("The lab's Prometheus did not answer.")
    name_of = {(row.get("metric") or {}).get("internal_ip"): (row.get("metric") or {}).get("node") for row in names}
    out: dict = {}
    for key, query in (("cpu", 'avg by (instance, host) (1 - rate(node_cpu_seconds_total{mode="idle"}[24h]))'),
                       ("memory", "max by (instance, host) (1 - avg_over_time(node_memory_MemAvailable_bytes[24h]) / node_memory_MemTotal_bytes)"),
                       ("cpu_booked", booked.format("cpu")), ("memory_booked", booked.format("memory"))):
        for row in _ask(lab, query, now) or []:
            metric = row.get("metric") or {}
            name = metric.get("node") or name_of.get(str(metric.get("instance") or "").rsplit(":", 1)[0]) or metric.get("host")
            if isinstance(name, str) and _MACHINE_RE.fullmatch(name) and _value(row) is not None:      # one with no name but its address is left out
                out.setdefault(name, dict.fromkeys(("cpu", "memory", "cpu_booked", "memory_booked")))[key] = round(_value(row), 3)
    if not out:
        return _unavailable("The lab's Prometheus knows no machine.")
    return {"state": "ok", "as_of": overview.iso(now), "machines": [{"name": n, **v} for n, v in sorted(out.items(), key=lambda kv: (-(kv[1]["cpu"] or 0), kv[0]))],
            "basis": "cpu and memory: the share in use, the mean of the last 24 hours; booked: the share of what the cluster may give that "
                     "running pods asked for, now. A share of 1 is all of it; null where the lab does not say"}


# ------------------------------------------------------------------ the answer

def _others(who: dict, mine: set, window) -> dict:
    """{local day: [ghosts' merges the ledgers do not have, people's, apps']} of what landed, less the ghosts' the ledgers
    have. What the engine or the line itself opened is a ghost's; of the rest an app's name ends in `[bot]` (a version
    update), and anyone else is a person, or a builder working with that person's sign-in."""
    out: dict = {}
    for repo, found in who.items():
        for at, by, engine, number in found["merges"]:
            if window.start <= at <= window.now and (repo, str(number)) not in mine:
                out.setdefault(window.key_of(at), [0, 0, 0])[0 if engine else 2 if by.endswith("[bot]") else 1] += 1
    return out


def _landed_block(part: dict, slug: str, lab, line_reader, now: datetime) -> dict:
    window, days = part["window"], []
    spans = [(window.midnight(k), window.midnight(k + DAY)) for k in window.keys()]
    who = line_reader.landed(now) if line_reader is not None and line_reader.company == slug else None
    others = _others(who, part["mine"], window) if who is not None else None
    # Without the names, the line's counter still says how many: everyone's, less the ghosts'.
    mine = lab is not None and lab.line_company == slug
    line = _line(lab, spans, now) if mine and who is None else None
    for key, (lo, _hi) in zip(window.keys(), spans):
        found = part["landed"].get(key, {})
        row = {"at": key.isoformat(), "partial": window.partial(key), "ghosts": sum(v[0] for v in found.values()), "builders": None, "updates": None, "others": None}
        if others is not None:
            more, row["builders"], row["updates"] = others.get(key, [0, 0, 0])
            row["ghosts"] += more
            row["others"] = row["builders"] + row["updates"]
        elif line is not None:
            merged = line[lo]
            # Of the line's own repositories alone: a ghost's merge elsewhere is not in its count.
            row["others"] = max(0, sum(merged.values()) - sum(v[0] for repo, v in found.items() if repo in merged))
        days.append(row)
    if others is not None:
        split = {"state": "ok", "repos": sorted(who), "behind": sorted(repo for repo, found in who.items() if found["behind"])}
    else:
        split = _unavailable("The merge line does not say who opened what landed: builders and version updates are one number." if line is not None
                             else "The merge line could not be read." if mine else "This store reads no merge line of this company.")
        split["repos"] = sorted({repo for merged in line.values() for repo in merged}) if line is not None else None
    return {"state": "ok", "days": days, "others_split": split,
            "basis": "local days, today last and not over. ghosts: pull requests of work a ghost had, merged that day, in any repository, and what the engine "
                     "or the merge line opened that the ledgers were not told of. builders: what landed "
                     "in the merge line's repositories under a person's name, builders working with it included. updates: under an app's name and no "
                     "ghost's (version updates). others: both; without the names, the line's counter less the ghosts'. behind: repositories whose "
                     "newest merges may be missing. repos: the repositories the others are counted in, null when none were"}


def _unlocks(part: dict, runs: list, slots: dict, waited: dict, machine_h: float | None = None) -> dict:
    """What cost the most in the last 7 days. Two measures that are never
    added up or ranked against each other: a slot that gave nothing is a
    ghost's hour, finished work that waits is a change's."""
    found = [{"key": f"runs.{r['how']}", "label": f"Runs that ended with \"{r['words']}\"", "loss": SLOT_LOSS, "hours": r["hours"], "count": r["runs"]}
             for r in runs if not r["gave"] and r["hours"]]
    if slots["free_while_ready_h"]:
        found.append({"key": "slots.free", "label": "Free slots while ready tickets had not started", "loss": SLOT_LOSS, "hours": slots["free_while_ready_h"], "count": None})
    if machine_h:
        found.append({"key": "slots.machine", "label": "Runs waiting for a machine", "loss": SLOT_LOSS, "hours": machine_h, "count": None})
    found += [{"key": f"hours.{step}", "label": f"Work waiting at {improving_mod.STEP_WORDS[step]}", "loss": WAIT_LOSS, "hours": hours, "count": None}
              for step, hours in waited.items() if hours]
    for one in found:
        one["ticket"] = part["tickets"].get(one["key"])
    found.sort(key=lambda o: (-o["hours"], o["key"]))
    slot, wait = [o for o in found if o["loss"] == SLOT_LOSS], [o for o in found if o["loss"] == WAIT_LOSS]
    # The two largest of the ghosts' hours and the largest wait; where one measure has too few, the other fills up.
    first = (slot[:UNLOCKS - 1] + wait)[:UNLOCKS]
    first += [o for o in slot if o not in first][:UNLOCKS - len(first)]
    return {"next": first, "all": found,
            "basis": "hours lost in the last 7 days. slot: a ghost's place that gave nothing (a run that ended without its work pushed, a run that "
                     "waited for a machine, which may be one of the first too, or a free slot while a ready ticket had not started; why it had not "
                     "is not told). wait: hours finished work stood at a step, one ticket "
                     "each. The two are different hours, so next takes the two largest of the first and the largest of the second. ticket: the "
                     "improvement check's open one for that number; null when it has none"}


def evaluation(pool, tenants: list, now: datetime, requests_of, stale_after: dict, lab=None, line=None) -> dict:
    """`GET /v1/evaluation` over `tenants` ([(Tenant, role)])."""
    companies = []
    for tenant, role in tenants:
        with pool.connection() as conn, conn.transaction():
            overview.as_tenant(conn, tenant.id)
            part = _one(conn, tenant, now)
        out = {"company": tenant.slug, "timezone": part["tz"], "history_from": overview.iso(part["history"])}
        if part["history"] is None:
            companies.append({**out, **_unavailable("The store holds no work of this company yet.")})
            continue
        spans = {name: ((now - long, now + timedelta(microseconds=1)), (now - 2 * long, now - long)) for name, long in WINDOWS.items()}
        # A window the store's record does not reach back to is not known, never a small number.
        known = {name: part["history"] <= before[0] for name, (_this, before) in spans.items()}
        slots = {name: (slot_hours(part["ticks"], part["work"], *this), slot_hours(part["ticks"], part["work"], *before) if known[name] else None) for name, (this, before) in spans.items()}
        steps = {name: (funnel(part["reached"], *this), funnel(part["reached"], *before) if known[name] else None) for name, (this, before) in spans.items()}
        ends = {name: (run_ends(part["runs"], *this), run_ends(part["runs"], *before) if known[name] else None) for name, (this, before) in spans.items()}
        waited = {name: (_waited(part["steps"], *this, now), _waited(part["steps"], *before, now) if known[name] else None) for name, (this, before) in spans.items()}
        where = {name: tuple(places(found, part["work"], _job_hours(lab, tenant.slug, *span) if found and lab is not None else None, *span)
                             for found, span in zip(slots[name], spans[name])) for name in WINDOWS}
        held = [{k: v for k, v in row.items() if k != "company"}
                for row in overview.command(pool, [(tenant, role)], None, now, 1, 1, requests_of, stale_after)["held_counts"] if row["section"] != "gone"]

        def count_of(rows, step):
            return next(r["count"] for r in rows if r["step"] == step) if rows is not None else None

        def lost(rows):
            return round(sum(r["hours"] or 0 for r in rows if not r["gave"]), 1) if rows is not None else None

        changes = {}
        for name in WINDOWS:
            changes[name] = {
                **{step: _pair(count_of(steps[name][0], step), count_of(steps[name][1], step), "up") for step in ("started", "approved", "landed", "live")},
                "at_work": _pair(slots[name][0]["at_work"], (slots[name][1] or {}).get("at_work"), "up"),
                "free_while_ready_h": _pair(slots[name][0]["free_while_ready_h"], (slots[name][1] or {}).get("free_while_ready_h"), "down"),
                "lost_run_h": _pair(lost(ends[name][0]), lost(ends[name][1]), "down"),
                "waited_h": _pair(round(sum(waited[name][0].values()), 1), round(sum(waited[name][1].values()), 1) if waited[name][1] else None, "down"),
            }
        latest = next((t for t in reversed(part["ticks"]) if t[1] is not None), None)
        companies.append({
            **out, "state": "ok",
            "places": {**{name: {"now": where[name][0], "before": where[name][1]} for name in WINDOWS},
                       "basis": "hours of the places the limit gives, over the hours a tick covers. ghost: the ghost's own job ran. other_steps: another "
                                "job of its run did. waiting_machine: the run held the place and no job of it ran, nearly all of it waiting for a "
                                "machine. empty_ready: nobody held it and a ready ticket had not started. empty: nobody did and none was ready. The "
                                "first three are the lab's runners' count and null where the lab does not say; held is their sum"},
            "landed": _landed_block(part, tenant.slug, lab, line, now),
            "at_work": {"state": "ok" if latest else "unavailable", **({} if latest else {"reason": "No tick of this company told its slots yet."}),
                        "as_of": overview.iso(latest[0]) if latest else None, "now": part["work"].now(now) if latest else None, "limit": latest[2] if latest else None,
                        "ready": latest[3] if latest else None, "hours": by_hour(part["ticks"], part["work"], now, part["begun"]),
                        **{name: {"now": slots[name][0], "before": slots[name][1]} for name in WINDOWS},
                        "usual_run_s": round(part["work"].usual) if part["work"].usual is not None else None,
                        "basis": "work runs from their start to their end, also while the model waits for a machine, of the most there may be. "
                                 "It can pass the limit: a run's own fix rounds ask for no place. untold: starts whose end was never told; each "
                                 "counts until the feed shows its run gone, up to a tick late, or else for usual_run_s, the mean of the others, so the "
                                 "number is an estimate. The limit and the ready tickets are the ticks' words, which hold at most an hour"},
            "funnel": {**{name: {"now": steps[name][0], "before": steps[name][1]} for name in WINDOWS},
                       "steps": [{"step": k, "label": label, "basis": basis} for k, label, basis in STEPS],
                       "basis": "work that first reached each step in the window, each piece once; so the counts of one window are not one set "
                                "of tickets. p50_s: the median time since the step before, of the `timed` that have both"},
            "runs": {**{name: {"now": ends[name][0], "before": ends[name][1]} for name in WINDOWS},
                     "basis": "work runs by how the ledgers say they ended. gave: it pushed its work, or had none to push. hours: from its start "
                              "to its end, of the `timed` the store knows both of"},
            "waiting": {**{name: {"now": waited[name][0], "before": waited[name][1]} for name in WINDOWS},
                        "basis": "hours work stood at each step after it was written, one ticket each; at review and the merge until its ticket left the feed"},
            "held": {"now": held[:MAX_HELD], "more": max(0, len(held) - MAX_HELD), "largest": next((h for h in held if h["section"] != "now"), None),
                     "basis": "the open cards now, by who moves each next and what it waits for. How many starts a hold costs is not known: "
                              "a tick says how many tickets were ready, not why each did not start"},
            "machines": _machines(lab, now) if lab is not None and lab.line_company == tenant.slug
            else _unavailable("This store reads no machines of this company."),
            "changes": changes,
            "unlocks": _unlocks(part, ends["week"][0], slots["week"][0], waited["week"][0], (where["week"][0] or {}).get("waiting_machine_h")),
        })
    plans = [{k: p.get(k) for k in ("id", "family", "name", "state", "until", "as_of", "windows")} for p in plans_mod.plans(pool, tenants, now)["plans"]]
    return {"schema": 1, "generated_at": overview.iso(now), "companies": overview.company_rows(tenants), "by_company": companies, "plans": plans,
            "windows": {"day": 24, "week": 168, "basis": "hours up to now; before: as many hours before them"}}
