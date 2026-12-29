"""The Schedules screen's reads (docs/sessions.md, "The Schedules screen"):
the roster of every job and automation with its health, the day line of runs
and gaps, one job's page, and the clocks' side of what wakes the system.

Part of the session store's image, beside overview.py and stats.py, whose
helpers it uses. Standard library only, and nothing of sessions.py. Every
answer is a read of what the store already holds, one company at a time
under its own row-level security, side by side: never a query across
companies. Nothing here decides anything: the tick decides what is due from
the files and the ledgers.

The words a screen prints ("Every day at 6:35 AM and 10:35 AM", "No run in
its 3-hour window: the tick never started it") are the store's own, fixed
here and in agentlib/whenwords.py, never a model's and never a run's text
(a miss the store has no words for says the tick's own note, as it wrote it).
"""

from __future__ import annotations

import os
import re
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import overview  # beside this file
import stats  # beside this file
import tracker  # beside this file: the tracker's projects, for "files to"
from agentlib import whenwords  # carried in the image (sessions/Dockerfile)

__all__ = ["board", "runs", "job_page", "job_run", "check_tz", "outcome_of", "model_of", "category_of", "MAX_RUN_DAYS", "STRIP", "OUTCOMES",
           "MISSED_REASONS", "MISSED_RETRY", "STATES", "slot_cause", "late_run_due"]

UTC = timezone.utc
STRIP = 14                     # runs on a roster row's strip
NEXT = 5                       # next runs on a row
HISTORY_DAYS = 35              # how far back a job's runs are read (the silent streak)
MAX_RUN_DAYS = 14              # the day line's widest window
QUIET_RUNS, QUIET_DAYS = 4, 3  # gone quiet: this many finished runs and days since it last found something
EARLY = timedelta(minutes=10)  # a run up to this early takes its slot (the calendar's rule)
LATE_AFTER = stats.LATE_AFTER
# One outcome per run, the same five marks on every surface, plus the ones
# that are not a run's result: still going, to come, paused at the time, and
# a run from before the engine marked what it found.
OUTCOMES = ("found", "nothing", "skipped", "failed", "missed", "running", "planned", "paused", "ran")
# `late`: the tick's one late run of a slot no run was started for (docs/schedules.md, "A late run").
STARTED_BY = ("clock", "run_now", "retry", "by_hand", "event", "late")
# Which model wrote a run, as the tick says it (`wrote`), in words.
WROTE = {"claude": "Claude", "gateway": "the gateway's model", "local": "the lab's model"}
# Why an expected run did not happen, in the store's words. Each is read
# from the tick's own note for the job (the planner's `why`, carried by the
# feed's `held` into the catalog's `note`), from the ticks the store saw, or
# from the hours it heard the tick (`missed_reason`).
MISSED_REASONS = {
    "not_started": "No run in its {hours}-hour window: the tick never started it",
    "system_off": "The system was off: no tick ran in its {hours}-hour window",
    "no_account": "No account was free in its window",
    "tries_used": "Both tries had failed earlier that day",
    "overran": "Its run before was still going",
    "held_load": "Held back all through its window: other scheduled runs came first (the engine orders its own load)",
    "lab_busy": "Held back all through its window: the lab's model was busy with other runs",
    "github_down": "GitHub was down in its window, so the tick started nothing",
    "late_held": "Not started in its window, and its one late run was held back too",
    "held_forge": "Held: it has no version for the lab's forge yet",
    "tick_said": "No run in its {hours}-hour window. The tick said: {note}",
    "no_record": "No run in its {hours}-hour window; the store kept no record of the tick then, so it cannot say why",
}
NOTE_WORDS = 140                      # the tick's own note, as a miss says it
SENT_LAG = timedelta(minutes=30)      # the catalog is stamped when the store's run sends it (its backstop: every half hour)
# A job's state, most urgent first (the roster's "Needs a look" first).
STATES = ("not_known", "failing", "silent", "missed", "gone_quiet", "never_ran", "late", "paused", "on")
NEEDS_A_LOOK = ("not_known", "failing", "silent", "missed", "gone_quiet", "never_ran")
# The states that may be a look; `look_of` decides each job's (a miss the
# shift doctor is handling is not one).
# A miss that is not a look on its own (decided 2026-12-02: 8 of the 9 jobs in
# "Needs a look" had one missed slot on Monday or Tuesday): the system was off,
# or the tick never started it, after runs that went well.
# The system's own holds (its load, GitHub down, a late run held) clear the
# same way; a note it does not know, the doctor reads.
ONE_OFF_MISSES = ("system_off", "not_started", "overran", "held_load", "lab_busy", "github_down", "late_held", "no_record")
# What the shift doctor's latest check of a job found for its miss
# (control#2142): a run it can start again, a cause it can fix, or nothing it
# can rerun or fix. A miss it can rerun or fix is the doctor's in hand, not a
# look; only one it could not clear stands under "Needs a look", for a person.
DOCTOR_FOUND = ("rerun", "fix", "nothing")
# `look_of`'s `doctor` when the caller did not read the doctor's checks at all
# (the roster today: the store does not receive them yet). Then the rule from
# before them holds; once a caller reads them, a miss counts only on the
# doctor's "nothing".
DOCTOR_UNREAD = object()
LOOK_WHO = ("vector", "doctor", "founder", "nobody")
# What the system does about one missed slot (`slot_cause`): its one late run
# is still to come, a retry or a run now came after it, or no retry comes.
MISSED_RETRY = ("late", "tried", "none")
CATEGORIES = ("brief", "doctor", "watcher", "keeper", "automation")
# Parts of the day for the clocks of "what wakes the system" (the viewer's clock).
PARTS = (("night", "Night · 11 PM to 5 AM", 23, 5), ("early", "Early · 5 to 7 AM", 5, 7), ("morning", "Morning · 7 to 10 AM", 7, 10),
         ("midday", "Midday · 10 AM to 2 PM", 10, 14), ("afternoon", "Afternoon · 2 to 6 PM", 14, 18), ("evening", "Evening · 6 to 11 PM", 18, 23))
_TZ_RE = re.compile(r"UTC|[A-Za-z]{1,32}(?:/[A-Za-z0-9_+-]{1,32}){1,2}")


def iso(moment):
    return overview.iso(moment)


def check_tz(name: str | None) -> str | None:
    """A viewer's IANA time zone, or None when it is not one."""
    if not isinstance(name, str) or not _TZ_RE.fullmatch(name):
        return None
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
    except Exception:  # noqa: BLE001
        return None
    return name


# ------------------------------------------------------------ one job's words

def model_of(definition: dict) -> dict:
    """Where a job's runs are written and what they cost, in words: the
    lab's model (free), the gateway's stronger model (on the plan), or
    Claude on the company's accounts (a share of an account's week).
    `path` is the schedule file's word (`local`, `gateway`, `frontier`)."""
    tier, model = definition.get("model_tier") or "subscription", definition.get("model")
    if tier == "local":
        return {"path": "local", "tier": tier, "model": model, "label": "Lab model", "cost": "free", "cost_words": "Free", "paid": False}
    if tier == "frontier":
        return {"path": "gateway", "tier": tier, "model": model, "label": model or "The gateway's model", "cost": "plan",
                "cost_words": "On the plan", "paid": True}
    return {"path": "frontier", "tier": tier, "model": model, "label": "Claude", "cost": "account", "cost_words": "Uses a Claude account's week",
            "paid": True}


def category_of(definition: dict, job_id: str) -> str:
    """Brief, doctor, watcher, keeper or automation: the job's own
    `category` when it sends one, else from its kind and its id."""
    if definition.get("category") in CATEGORIES:
        return definition["category"]
    if definition.get("kind") == "automation":
        return "automation"
    if definition.get("kind") == "doctor" or job_id.endswith("-doctor") or "doctor" in job_id:
        return "doctor"
    if job_id.endswith("-keeper") or "keeper" in job_id:
        return "keeper"
    if any(word in job_id for word in ("watch", "scout", "triage")):
        return "watcher"
    return "brief"


_TOOL_WORDS = {"github-read": "GitHub", "web": "the web", "lab-read": "the lab's numbers", "tracker-read": "the tracker", "media-read": "the media manifests"}


def reads_of(definition: dict) -> list:
    return [_TOOL_WORDS.get(t, t) for t in definition.get("tools") or []]


def may_file_words(definition: dict) -> str:
    n = definition.get("may_file") or 0
    if not n:
        return "Files nothing: a digest only"
    where = "tracker items" if (definition.get("file_to") or "") == "tracker" else ("tickets" if n != 1 else "ticket")
    if where == "tracker items" and n == 1:
        where = "tracker item"
    much = "Everything new it finds, as " + where if n >= overview.MAY_FILE_ALL else f"Up to {n} {where} a run"
    return much + (", and they start ghosts" if definition.get("auto_start") else ", for a person to start")


def outcome_of(result: str | None, words: str | None, tickets) -> str:
    """One run's mark from the catalog's result and the engine's fixed words
    (stats.found_of): found, nothing (a repeat), skipped (unchanged, free),
    failed, running, missed, or ran (from before the marks)."""
    if result in ("running", "failed", "missed"):
        return result
    found = stats.found_of(result or "", words, tickets)
    return {"found": "found", "repeat": "nothing", "skipped": "skipped"}.get(found, "ran")


# The engine's failed steps in plain words (schedule.yml's jobs; the run's
# `failed_step`); another step reads "Failed in the <step> step".
FAILED_WORDS = {"prepare": "It could not gather what it reads (its prepare step failed)",
                "model": "The model did not finish (its model step failed)",
                "file": "It could not file what it found (its file step failed)",
                "observe": "It could not read the lab's numbers (its observe step failed)",
                "keep": "It could not keep its digest (its keep step failed)"}
_RUN_ID = re.compile(r"/actions/runs/([1-9][0-9]{0,19})")


def failed_words(step) -> str | None:
    if not isinstance(step, str) or not step:
        return None
    return FAILED_WORDS.get(step) or f"Failed in the {step} step"


def summary_of(outcome: str, words: str | None, tickets, detail: dict, definition: dict) -> str:
    """One line for a run, from the engine's fixed words and counts, never a
    model's text."""
    if outcome == "found":
        if tickets:
            filed = f"filed {tickets} {'ticket' if tickets == 1 else 'tickets'}"
            return f"Found something: {filed}" + (" that started ghosts" if definition.get("auto_start") else "")
        return "Found something: a new digest"
    if outcome == "nothing":
        return "Nothing new: the digest repeats the last one"
    if outcome == "skipped":
        return "Skipped: inputs unchanged, no model call, free"
    if outcome == "failed":
        step = detail.get("failed_step")
        return f"Failed in the {step} step" if step else "Failed"
    if outcome == "running":
        return "Running now"
    return "Ran: " + (words or "a digest")


# ------------------------------------------------------------------ the runs

def _slots(definition: dict, start: datetime, end: datetime) -> list:
    return whenwords.occurrences(definition.get("when") or "", definition.get("timezone"), start, end)


def _slot_for(definition: dict, at: datetime, hold: timedelta) -> datetime | None:
    found = _slots(definition, at - hold, at + EARLY + timedelta(seconds=1))
    return found[-1] if found else None


class Company:
    """What one company's reads need, read once under its own row-level
    security: its jobs, their runs, the catalog's history, the hours its
    tick was heard, and the run-now choices."""

    def __init__(self, conn, tenant, now: datetime, since: datetime, role=None):
        self.tenant, self.now, self.since = tenant, now, since
        # An owners-only job is read for an owner alone (docs/schedules.md, "Owners only").
        self.rows = [r for r in overview._schedule_rows(conn, tenant, role=role)]
        # The company's tracker by its name, for "files to" (its first project, as the store holds it).
        projects = tracker.projects_of(conn, tenant)
        self.tracker_name = next((str(p.get("name") or p.get("identifier") or "") for p in projects if isinstance(p, dict)), "") or "the tracker"
        self.runs: dict = {}
        for job, at, result, words, url, digest_url, tickets, detail, seq in conn.execute(
                "SELECT schedule_id, at, result, words, url, digest_url, tickets, detail, seq FROM schedule_run WHERE tenant_id = %s AND at >= %s "
                "ORDER BY at", (tenant.id, since)).fetchall():
            self.runs.setdefault(job, []).append({"at": at, "result": result, "words": words, "url": url, "digest_url": digest_url,
                                                  "tickets": tickets, "detail": detail or {}, "seq": seq})
        sessions = [r[1] for r in self.rows]
        # The catalog's history of each job: what it said of `enabled` and
        # the tick's note (why a due job was held), over time.
        self.history: dict = {}
        for session_id, at, payload in conn.execute(
                "SELECT session_id, occurred_at, payload FROM event WHERE tenant_id = %s AND session_id = ANY(%s) "
                "AND type IN ('schedule.registered', 'schedule.changed') AND occurred_at >= %s ORDER BY session_id, seq",
                (tenant.id, sessions, since - timedelta(days=1))).fetchall():
            self.history.setdefault(session_id, []).append((at, payload or {}))
        self.heard = {row[0] for row in conn.execute("SELECT hour FROM tick_heard WHERE tenant_id = %s AND hour >= %s",
                                                    (tenant.id, since - timedelta(hours=1))).fetchall()}
        self.heard_from = min(self.heard) if self.heard else None
        # When each tick began, by its marker (`wakes/tick/<run id>`, sent once
        # the tick's plan is in the store). Ticks run one at a time, so two
        # starts in a window mean one tick finished in it.
        self.ticks = sorted(row[0] for row in conn.execute(
            "SELECT occurred_at FROM event WHERE tenant_id = %s AND type = 'wake.fired' AND payload->>'trigger' = 'tick' AND occurred_at >= %s",
            (tenant.id, since - timedelta(hours=1))).fetchall())
        self.run_now: dict = {}
        for target, sub, at, state in conn.execute(
                "SELECT target, sub, created_at, state FROM choice WHERE tenant_id = %s AND kind = 'run_again' AND created_at >= %s",
                (tenant.id, since)).fetchall():
            self.run_now.setdefault(target, []).append((at, sub, state))

    def enabled_at(self, session_id: str, moment: datetime, now_enabled: bool) -> bool:
        said = now_enabled
        for at, payload in self.history.get(session_id, []):
            if at <= moment:
                said = payload.get("enabled", True) is not False
        return said

    def notes_in(self, session_id: str, start: datetime, end: datetime) -> list:
        return [str(payload["note"]) for at, payload in self.history.get(session_id, []) if start <= at <= end and payload.get("note")]

    def note_in(self, session_id: str, start: datetime, end: datetime) -> str | None:
        notes = self.notes_in(session_id, start, end)
        return notes[-1] if notes else None

    def since_when(self, session_id: str, definition: dict, registered: datetime) -> datetime:
        """When the job's current `when` and time zone took effect: the
        planner's `effective_at` for them when the catalog carried it, else
        the first catalog record that said them after the last one that said
        otherwise (`timing_history`, as the roster counts slots from);
        `registered` when every record the store holds says them. A slot from
        before then belongs to a time the job no longer has."""
        periods = self.timing_history(session_id)
        if len(periods) > 1 and periods[-1][1] == (definition.get("when"), definition.get("timezone")):
            return max(registered, periods[-1][0])
        return registered

    def time_before(self, session_id: str, definition: dict):
        """The `when` and time zone the catalog said last before the job's
        current ones, as a definition; None when every record the store
        holds says the current ones (never retimed, or too long ago)."""
        current, before = (definition.get("when"), definition.get("timezone")), None
        for _at, payload in self.history.get(session_id, []):
            if "when" in payload and (payload.get("when"), payload.get("timezone")) != current:
                before = payload
        return {**definition, "when": before.get("when"), "timezone": before.get("timezone")} if before is not None else None

    def timing_history(self, session_id: str) -> list:
        """One entry per timing rule, with the planner's observation when available."""
        periods = []
        for recorded, payload in self.history.get(session_id, []):
            if "when" not in payload:
                continue
            timing = (payload.get("when"), payload.get("timezone"))
            if periods and periods[-1][1] == timing:
                continue
            effective = overview.parse_time(payload.get("effective_at"))
            known = effective is not None and effective <= recorded and (not periods or effective >= periods[-1][0])
            periods.append((effective if known else recorded, timing, known))
        return periods

    def tick_heard(self, start: datetime, end: datetime) -> bool | None:
        """Did a tick run in [start, end]? By the ticks' markers, when the
        store holds them: two starts in it, so one tick finished there (a
        tick that started and stalled is not one). Else by the hours the
        store heard the catalog. None before the store kept either (it
        cannot say)."""
        if self.ticks and start >= self.ticks[0]:
            return sum(1 for at in self.ticks if start <= at <= end) >= 2
        if self.heard_from is None or start < self.heard_from:
            return None
        hour = start.replace(minute=0, second=0, microsecond=0)
        while hour <= end:
            if hour in self.heard:
                return True
            hour += timedelta(hours=1)
        return False


def _cleaned(note: str) -> str:
    words = " ".join(note.split()).rstrip(" .;:")
    if len(words) > NOTE_WORDS:
        words = words[:NOTE_WORDS].rsplit(" ", 1)[0].rstrip(" .,;:") + "…"
    return words[:1].upper() + words[1:]


def held_on_forge(note) -> bool:
    """Whether the tick's own note says the job is held on the lab's forge (scripts/agentlib/forgejobs.py `HELD`)."""
    return str(note or "").lower().startswith("held: it has no version for the lab's forge")


def missed_reason(company: Company, session_id: str, definition: dict, slot: datetime, hold: timedelta) -> tuple:
    """(reason, the tick's note or None) for a slot whose window passed with
    no run (docs/sessions.md, "Why a run is missing"). The note is the
    planner's own word on the job in the window; a note on events waiting
    (an extra run) or on another slot's late run is not about this slot."""
    end = slot + hold
    late = "run was missed; it runs once, late, but"
    # The catalog is stamped when the store's run sent it, a little after the tick: up to SENT_LAG, never into its next slot.
    following = _slots(definition, slot + timedelta(seconds=1), end + SENT_LAG + EARLY)
    until = min([end + SENT_LAG] + [s - EARLY for s in following])
    notes = [n for n in company.notes_in(session_id, slot - EARLY, until) if "event(s) waiting" not in n and late not in n]
    note = notes[-1] if notes else ""
    low = note.lower()
    if low.startswith("due, but it waits:") and "lab's model" in low:
        return "lab_busy", None
    if low.startswith("due, but it waits:"):
        return "held_load", None
    if low.startswith("due, but"):
        return "no_account", None
    if "without filing a digest" in low:
        return "tries_used", None
    if "in progress" in low:
        return "overran", None
    if low.startswith("not started while"):
        return "github_down", None
    if held_on_forge(low):
        return "held_forge", None
    if note:
        return "tick_said", _cleaned(note)
    heard = company.tick_heard(slot, end)
    if heard is False:
        return "system_off", None
    # Its one late run (docs/schedules.md, "A late run") names the slot by its time on the job's clock.
    try:
        at = slot.astimezone(ZoneInfo(definition.get("timezone") or "UTC")).strftime("%H:%M")
    except (ZoneInfoNotFoundError, ValueError):
        at = None
    if at and any(f"its {at} {late}" in n for n in company.notes_in(session_id, end, end + timedelta(days=1))):
        return "late_held", None
    return ("no_record" if heard is None else "not_started"), None


def late_run_due(definition: dict, slot: datetime, now: datetime, hold: timedelta, enabled: bool) -> bool:
    """Whether the tick's one late run (docs/schedules.md, "A late run";
    agentlib/schedules.py `missed_slot`, planner.py `late_run`) is still to
    come for this missed slot: the job is on and not hourly, the slot is its
    latest of the last 24 hours, and its next slot is more than its window
    away. The same rule as the tick's, on the store's clock; a slot it
    already made up is not missed at all (`job_runs`)."""
    if not enabled or (whenwords.parse_file(definition.get("when") or "") or whenwords.When("none")).kind == "hourly":
        return False
    passed = _slots(definition, now - timedelta(hours=24), now)
    if not passed or passed[-1] != slot:
        return False
    coming = _slots(definition, now + timedelta(seconds=1), now + timedelta(days=32))
    return not (coming and coming[0] - now <= hold)


def slot_cause(definition: dict, run: dict, now: datetime, hold: timedelta, enabled: bool) -> dict:
    """One missed slot's cause record (docs/sessions.md, "A missed slot's
    cause record"): the slot, why no run was started in its window
    (`reason`, one of MISSED_REASONS, and its `words`), and what the system
    does about it (`retry`, one of MISSED_RETRY): its one late run is still
    to come (`late`), a retry or a run now came after it (`tried`), or no
    retry comes (`none`: the job runs at its next time)."""
    if run.get("followed_by"):
        retry = "tried"
    else:
        slot = overview.parse_time(run.get("scheduled_for") or run["at"])
        retry = "late" if late_run_due(definition, slot, now, hold, enabled) else "none"
    return {"slot": run.get("scheduled_for") or run["at"], "reason": run.get("missed_reason"), "words": run.get("summary"), "retry": retry}


def job_runs(company: Company, row, start: datetime, end: datetime, viewer_sub: str | None = None, planned: bool = True) -> list:
    """Every run of one job in [start, end), time-ordered: the runs the
    catalog saw, each slot whose window passed with none (missed, with the
    reason, or paused at the time), and, with `planned`, the runs still to
    come."""
    job, session_id, definition, enabled, _next, _last, registered = row[0], row[1], row[2] or {}, row[3], row[4], row[5], row[6]
    hold = timedelta(hours=definition.get("window_hours") or overview.DEFAULT_WINDOW_HOURS)
    hourly = (whenwords.parse_file(definition.get("when") or "") or whenwords.When("none")).kind == "hourly"
    out = []
    runs = company.runs.get(job, [])
    previous = None
    made_up = []
    periods = company.timing_history(session_id)
    current = (definition.get("when"), definition.get("timezone"))
    changed, known = registered, False
    if len(periods) > 1 and periods[-1][1] == current:
        effective, _, known = periods[-1]
        changed = max(registered, effective)
    started = []
    for run in runs:
        at = run["at"]
        period = next((p for p in reversed(periods) if p[0] <= at), None)
        rule = definition
        if period and period[1] != current:
            _, (when, zone), _ = period
            rule = {**definition, "when": when, "timezone": zone}
        slot = _slot_for(rule, at, hold)
        if rule is not definition and not known and changed - SENT_LAG <= at < changed:
            # Older catalog records carry no planner timestamp.
            fresh = _slot_for(definition, at, hold)
            if fresh is not None and (slot is None or abs(at - fresh) <= abs(at - slot)):
                slot, rule = fresh, definition
        if not known or at >= changed:
            started.append(at)
        is_late = run["detail"].get("late") is True
        if is_late:
            # A late run makes up for the latest slot of the day before it: that slot is not missed.
            before = _slots(rule, at - timedelta(hours=24), at)
            slot = before[-1] if before else None
        if period and period[2] and slot is not None and slot < period[0]:
            slot = None
        elif is_late and period and period is not periods[0] and slot is not None and slot < period[0] - SENT_LAG:
            # A late run makes up for nothing from before its time changed,
            # even when the change's time is only the catalog's record (less
            # its lag): the tick reads the job's file as it is now, so a job
            # moved to a time that had passed that day gets a late run of a
            # slot that was never in force.
            slot = None
        if is_late and slot is not None and (not known or (at >= changed and slot >= changed)):
            made_up.append(slot)
        if not start <= at < end:
            previous = (slot, run)
            continue
        detail = run["detail"]
        outcome = outcome_of(run["result"], run["words"], run["tickets"])
        started_by, by = ("late" if detail.get("late") is True and detail.get("started_by") != "by_hand" else detail.get("started_by")), None
        asked = [(t, sub) for t, sub, _state in company.run_now.get(job, []) if t <= at <= t + timedelta(minutes=30)]
        if started_by not in STARTED_BY:
            if asked:
                started_by = "run_now"
            elif previous and previous[0] == slot and slot is not None and previous[1]["result"] == "failed":
                started_by = "retry"
            else:
                started_by = "clock" if slot is not None else "by_hand"
        if started_by == "run_now" and asked:
            by = "you" if viewer_sub and asked[-1][1] == viewer_sub else "an owner"
        late = (int((at - slot).total_seconds()) if slot is not None and (started_by == "late" or (at - slot > LATE_AFTER and started_by == "clock"))
                else None)
        github_run = _RUN_ID.search(str(run.get("url") or ""))
        out.append({"run_id": f"{job}/{iso(at)}", "github_run": int(github_run.group(1)) if github_run else None,
                    # Where the run's record sits in the job's own session, so "open this run" lands on it.
                    "record": {"session_id": session_id, "seq": run.get("seq")},
                    "failed_step": detail.get("failed_step") if outcome == "failed" else None,
                    "failed_words": failed_words(detail.get("failed_step")) if outcome == "failed" else None,
                    # Why, one line the engine made (scripts/agentlib/runreason.py); None from an engine before it.
                    "reason": detail.get("reason") if outcome == "failed" else None,
                    "filed": overview.filed_output(detail.get("filed")), "plan": detail.get("plan"),
                    "at": iso(at), "scheduled_for": iso(slot) if started_by in ("clock", "retry", "late") else None, "outcome": outcome,
                    "started_by": started_by, "by": by, "summary": summary_of(outcome, run["words"], run["tickets"], detail, definition),
                    "words": run["words"], "url": run["url"], "digest_url": run["digest_url"], "tickets": run["tickets"],
                    "model": detail.get("model") or WROTE.get(detail.get("wrote")) or definition.get("model"), "duration_s": detail.get("duration_s"), "late_s": late})
        previous = (slot, run)
    if not hourly:
        # Only the slots of the job's current time: a job retimed today missed nothing at its old one.
        for slot in _slots(definition, max(start, changed), min(end, company.now - hold)):
            if any(slot - EARLY <= at <= slot + hold for at in started) or slot in made_up:
                continue
            if not company.enabled_at(session_id, slot, bool(enabled)):
                out.append({"at": iso(slot), "scheduled_for": iso(slot), "outcome": "paused", "started_by": None, "summary": "Paused at the time"})
                continue
            reason, note = missed_reason(company, session_id, definition, slot, hold)
            words = MISSED_REASONS[reason].format(hours=int(hold.total_seconds() // 3600), note=note)
            out.append({"at": iso(slot), "scheduled_for": iso(slot), "outcome": "missed", "started_by": None, "missed_reason": reason,
                        "summary": words})
    # What came of a failed or missed run: a retry of the same slot, or an owner's run now.
    done = sorted(out, key=lambda r: r["at"])
    for n, run in enumerate(done):
        if run["outcome"] not in ("failed", "missed"):
            continue
        after = next((r for r in done[n + 1:] if r.get("started_by") in ("retry", "run_now") and r["outcome"] not in ("missed", "paused", "planned")
                      and (r.get("started_by") == "run_now" or r.get("scheduled_for") == run.get("scheduled_for"))), None)
        run["followed_by"] = ({"kind": after["started_by"], "at": after["at"], "by": after.get("by"), "words": after.get("summary"),
                               "outcome": after["outcome"]} if after else None)
        if run["outcome"] == "missed":
            run["cause"] = slot_cause(definition, run, company.now, hold, bool(enabled))
    if planned and enabled:
        running = any(r["result"] == "running" for r in runs)
        for slot in _slots(definition, max(start, company.now), end):
            if running and slot - EARLY <= company.now:
                continue
            out.append({"at": iso(slot), "scheduled_for": iso(slot), "outcome": "planned", "started_by": "clock", "summary": "To come"})
        # The slot whose window is still open and has no run yet.
        for slot in _slots(definition, max(start, changed, company.now - hold), min(end, company.now)):
            if not any(slot - EARLY <= at <= slot + hold for at in started):
                out.append({"at": iso(slot), "scheduled_for": iso(slot), "outcome": "planned", "started_by": "clock",
                            "summary": "Due now: its window is open"})
    out.sort(key=lambda r: r["at"])
    return out


# ---------------------------------------------------------------- the roster

def _silent_streak(runs: list, now: datetime) -> dict:
    """Finished runs since the last one that found something, and the days
    since: a job that runs green and says nothing."""
    finished = [r for r in runs if r["result"] in ("filed", "nothing")]
    last_found = next((r["at"] for r in reversed(finished) if outcome_of(r["result"], r["words"], r["tickets"]) == "found"), None)
    since = [r for r in finished if last_found is None or r["at"] > last_found]
    first = finished[0]["at"] if finished else None
    days = (now - (last_found or first)).days if (last_found or first) else 0
    return {"runs": len(since), "days": days, "last_found": iso(last_found), "known_from": iso(first), "longer": last_found is None}


def _state(definition: dict, enabled: bool, scheduled_since: datetime, strip: list, streak: dict, now: datetime, hold: timedelta) -> tuple:
    """(state, the words a row says), most urgent first."""
    if not enabled:
        return "paused", "Paused: it won't run until you resume it"
    done = [r for r in strip if r["outcome"] not in ("planned",)]
    if held_on_forge(definition.get("note")) or (done and done[-1].get("missed_reason") == "held_forge"):
        # Held on purpose: never "stopped", failing or "never ran", whatever came before.
        return "missed", MISSED_REASONS["held_forge"]
    finished = [r for r in done if r["outcome"] in ("found", "nothing", "skipped", "failed", "ran")]
    if not done:
        if now - scheduled_since > hold + timedelta(days=1) and _slots(definition, scheduled_since, now - hold):
            return "never_ran", "Never ran since it was added"
        return "on", "Not run yet"
    last = done[-1]
    if finished and finished[-1]["outcome"] == "failed":
        return "failing", "Last run failed"
    week = [r for r in done if r["outcome"] == "missed"]
    if last["outcome"] == "missed":
        # Nothing ran for longer than twice its widest gap: it stopped.
        ran = [r for r in done if r["outcome"] not in ("missed", "paused")]
        if len(week) >= 3 and (not ran or week[-3]["at"] > ran[-1]["at"]):
            return "silent", "Stopped: its last 3 runs did not happen"
        return "missed", "Last run missed"
    if definition.get("kind") != "doctor" and streak["runs"] >= QUIET_RUNS and streak["days"] >= QUIET_DAYS:
        return "gone_quiet", f"Ran {streak['runs']}×, nothing new for {streak['days']} days"
    # A late run of a slot no run was started for (docs/schedules.md, "A late
    # run"). `job_runs` says `scheduled_for: None` for a late run that made up
    # no slot in force (its job was moved to a time that had passed that day):
    # nothing was missed, so it is not said.
    if last.get("started_by") == "late" and ("scheduled_for" not in last or last["scheduled_for"] is not None):
        return "late", "Last run ran late: its slot was missed, so it ran once when the system was back"
    if last.get("late_s"):
        return "late", f"Last run started {last['late_s'] // 60} min late"
    return "on", "On"


def doctor_found(check, missed_at: str | None) -> str | None:
    """What the shift doctor's latest check of a job found for its latest
    miss: one of DOCTOR_FOUND, or None when there is no such check, it is
    not of a shape the store knows, or it was taken before the miss (it
    did not see this one)."""
    if not isinstance(check, dict) or check.get("found") not in DOCTOR_FOUND:
        return None
    try:
        at, missed = datetime.fromisoformat(check.get("at")), datetime.fromisoformat(missed_at)
    except (TypeError, ValueError):
        return None
    if at.tzinfo is None or missed.tzinfo is None or at < missed:
        return None
    return check["found"]


def look_of(state: str, state_words: str, strip: list, registered=None, doctor=DOCTOR_UNREAD) -> dict:
    """Whether a job needs a look, why in one plain line, who moves it next
    and since when (docs/sessions.md, "Schedules"): a failure, a job gone
    silent, one that never ran, or a miss the system cannot clear by itself
    (no account, both tries used) is a look, the shift doctor's; one miss
    while the system was off or the tick did not start it, after runs that
    went well, is not: it runs at its next time. One miss whose late run is
    still to come (its cause record's `retry: late`) is not a look either:
    the system recovers it by itself. A job gone silent is a look even then.

    `doctor`: the shift doctor's latest check of this job, `{"at", "found"}`
    (DOCTOR_FOUND), or None when it has none. Once given, a miss counts only
    when that check, taken at or after the miss, found nothing it can rerun
    or fix: then it is a look, VECTOR's to move on (the doctor's word holds
    over the one-off rule). Any other miss is the doctor's in hand and not a
    look: a check that can rerun or fix it, and no check, one from before the
    miss or one of a shape the store does not know (the doctor has not
    judged this miss yet). Not given (DOCTOR_UNREAD: the caller did not read
    the doctor's checks), the rule above holds."""
    done = [r for r in strip if r.get("outcome") not in ("planned",)]
    last = done[-1] if done else {}
    if state == "failing":
        failed = [r for r in done if r.get("outcome") == "failed"]
        return {"needs": True, "why": f"{state_words}: the shift doctor finds the cause and files the fix", "who": "doctor",
                "since": failed[-1]["at"] if failed else None}
    # The tick's one late run is still to come for the latest miss (its cause record, `slot_cause`).
    late = (last.get("cause") or {}).get("retry") == "late"
    if state == "silent":
        # A stop is a look even while a late run is to come: one late run makes up one slot, not why it stopped.
        misses = [r for r in done if r.get("outcome") == "missed"]
        coming = "; its one late run is still to come, but" if late else ":"
        return {"needs": True, "why": f"{state_words}{coming} the shift doctor finds why", "who": "doctor",
                "since": misses[-3]["at"] if len(misses) >= 3 else None}
    if state == "never_ran":
        return {"needs": True, "why": f"{state_words}: the shift doctor finds why", "who": "doctor", "since": iso(registered) if registered else None}
    if state == "not_known":
        return {"needs": True, "why": "Its record could not be read: the shift doctor looks", "who": "doctor", "since": None}
    if state == "missed":
        reason = last.get("missed_reason")
        if reason == "held_forge" or state_words == MISSED_REASONS["held_forge"]:    # an hourly job has no missed slots
            return {"needs": False, "why": f"{last.get('summary') or state_words}; it runs once when it has one", "who": "nobody", "since": last.get("at")}
        ran_before = any(r.get("outcome") in ("found", "nothing", "skipped", "ran") for r in done[:-1])
        found = doctor_found(doctor, last.get("at"))
        if found in ("rerun", "fix"):
            doing = "it runs it again" if found == "rerun" else "it fixes the cause"
            return {"needs": False, "why": f"{last.get('summary') or state_words}: the shift doctor is on it ({doing})", "who": "doctor",
                    "since": last.get("at")}
        if found == "nothing":
            return {"needs": True, "why": f"{last.get('summary') or state_words}: the shift doctor found nothing it can rerun or fix",
                    "who": "vector", "since": last.get("at")}
        if doctor is not DOCTOR_UNREAD:
            return {"needs": False, "why": f"{last.get('summary') or state_words}: the shift doctor is on it (its check of this miss is to come)",
                    "who": "doctor", "since": last.get("at")}
        if late:
            # Pending automatic recovery: the tick makes this slot up by itself.
            return {"needs": False, "why": f"{last.get('summary') or state_words}; its one late run is still to come", "who": "nobody",
                    "since": last.get("at")}
        if reason in ONE_OFF_MISSES and ran_before:
            return {"needs": False, "why": f"{last.get('summary') or state_words}; it runs at its next time", "who": "nobody", "since": last.get("at")}
        return {"needs": True, "why": f"{last.get('summary') or state_words}: the shift doctor finds why", "who": "doctor", "since": last.get("at")}
    return {"needs": False, "why": state_words, "who": "nobody", "since": None}


def _health(done: list, planned_week: int, state_words: str, streak: dict, state: str) -> dict:
    ran = [r for r in done if r["outcome"] in ("found", "nothing", "skipped", "failed", "ran", "running")]
    found = [r for r in ran if r["outcome"] == "found"]
    known = [r for r in ran if r["outcome"] in ("found", "nothing", "skipped")]
    missed = [r for r in done if r["outcome"] == "missed"]
    failed = [r for r in ran if r["outcome"] == "failed"]
    if state in ("missed", "silent"):
        line = f"{state_words} · {len(missed)} missed this week"
    elif state == "failing":
        line = f"{state_words} · {len(ran) - len(failed)} of {len(ran)} ran this week"
    elif state == "gone_quiet":
        line = state_words
    elif ran:
        line = f"Ran {len(ran)} of {max(planned_week, len(ran))}" + (f" · found something {len(found)}× ({round(100 * len(found) / len(known))}%)"
                                                                      if known else "")
    else:
        line = state_words
    return {"ran": len(ran), "planned": planned_week, "found": len(found), "found_rate": stats.rate(len(found), len(known)),
            "missed": len(missed), "failed": len(failed), "silent": streak, "line": line}


def _cost(model: dict, runs_week: int, done: list) -> dict:
    minutes = sum((r.get("duration_s") or 0) for r in done) // 60 if any(r.get("duration_s") for r in done) else None
    return {"cost": model["cost"], "words": model["cost_words"], "runs_week": runs_week, "lane_minutes_week": minutes,
            # A paid model's share of an account's week is the engine's to
            # send per run; until it does, null rather than a guess.
            "week_pct": None}


def _moment_words(moment: datetime, tz: str | None) -> str:
    """Thu 10 Dec at 6:35 PM, on the clock of `tz`."""
    local = moment.astimezone(whenwords.zone(tz))
    return f"{local:%a} {local.day} {local:%b} at {whenwords.time_words(local.hour, local.minute)}"


def changed_at(company: Company, row) -> datetime | None:
    """When the job's current time took effect (`since_when`); None when the
    store holds no record of a time before it (never retimed, or too long
    ago). The row's `time_changed_at`, whatever the week."""
    session_id, definition, registered = row[1], row[2] or {}, row[6]
    at = company.since_when(session_id, definition, registered)
    if company.time_before(session_id, definition) is None or at <= registered:
        return None
    return at


def time_changed(company: Company, row, now: datetime, viewer_tz: str | None, nexts: list, week_start: datetime) -> dict | None:
    """The notice that a job's time changed in the last week (docs/sessions.md,
    "A time that changed"): when, from what to what, and its next run, so a
    run at its old time is not read as missed. None when its time did not
    change in the week, or the store holds no record of the time before."""
    session_id, definition = row[1], row[2] or {}
    at = changed_at(company, row)
    if at is None or at < week_start:
        return None
    before = company.time_before(session_id, definition)
    clock = viewer_tz or definition.get("timezone")

    def said(d):
        # Both times on one clock, the next run's: a change of time zone alone still shows.
        words = whenwords.words(d.get("when") or "", d.get("timezone"), clock, now) or d.get("when") or "its old time"
        return words[:1].lower() + words[1:]

    nxt = nexts[0] if nexts else None
    then = f"Next run {_moment_words(nxt, clock)}." if nxt else "Paused: no run until it is resumed."
    return {"at": iso(at), "from": before.get("when"), "to": definition.get("when"),
            "from_timezone": before.get("timezone"), "to_timezone": definition.get("timezone"), "next": iso(nxt),
            "words": f"Its time changed on {_moment_words(at, clock)}, from {said(before)} to {said(definition)}: "
                     f"runs at its old time are not missed. {then}"}


def _row(company: Company, row, now: datetime, viewer_tz: str | None, sub: str | None, role: str | None, week_start: datetime) -> dict:
    job, session_id, definition, enabled, _next, last, registered = row[0], row[1], row[2] or {}, bool(row[3]), row[4], row[5], row[6]
    slug = company.tenant.slug
    hold = timedelta(hours=definition.get("window_hours") or overview.DEFAULT_WINDOW_HOURS)
    when = definition.get("when") or ""
    parsed = whenwords.parse_file(when)
    tz = definition.get("timezone")
    history = job_runs(company, row, company.since, now + timedelta(seconds=1), sub, planned=False)
    done = [r for r in history if r["outcome"] != "planned"]
    strip = done[-STRIP:]
    week = [r for r in done if r["at"] >= iso(week_start)]
    planned_week = sum(1 for r in week if r["outcome"] not in ("paused",) and r.get("started_by") in ("clock", "late", None))
    streak = _silent_streak(company.runs.get(job, []), now)
    changed = changed_at(company, row)
    state, state_words = _state(definition, enabled, changed or registered, strip, streak, now, hold)
    model = model_of(definition)
    nexts = whenwords.next_runs(parsed, tz, now, NEXT) if (parsed and enabled) else []
    latest = next((r for r in reversed(done) if r["outcome"] not in ("paused",)), None)
    out = {
        "company": slug, "id": job, "title": definition.get("title") or job, "purpose": definition.get("purpose"),
        "kind": definition.get("kind") or "digest", "category": category_of(definition, job), "template": definition.get("template"),
        "enabled": enabled, "state": state, "state_words": state_words,
        "when": {"file": when, "words": whenwords.words(parsed, tz, viewer_tz, now) if parsed else None,
                 "structured": whenwords.structured(parsed) if parsed else None, "timezone": tz,
                 "runs_per_week": whenwords.runs_per_week(parsed) if parsed else 0},
        "next": [iso(n) for n in nexts],
        "where": {"runs_on": model["path"], "lane": definition.get("runner"), "model": model["model"], "label": model["label"], "tier": model["tier"]},
        "reads": reads_of(definition), "may_file": definition.get("may_file") or 0, "may_file_words": may_file_words(definition),
        "auto_start": bool(definition.get("auto_start")), "skip_unchanged": definition.get("skip_unchanged"),
        "strip": strip, "latest": latest, "health": _health(week, planned_week, state_words, streak, state),
        "cost": _cost(model, planned_week, week),
        "session_id": session_id, "open": f"/c/{slug}/s/{session_id}",
        "can_change": role == "owner",
        # One line beside the copy button (the owner's call, 2026-12-01).
        "copy_words": copy_words(model, whenwords.runs_per_week(parsed) if parsed else 0),
        "ask": overview._ask("Resume this job?", ("resume_job",)) if not enabled else overview._ask("Pause this job?", ("pause_job",)),
        # What else starts it (docs/schedules.md, "Starting on an event"): the
        # engine's plain words, how often that is checked and its caps, and
        # how many events wait under them (`note`).
        "starts_on": (definition.get("trigger") or {}).get("words") if (definition.get("trigger") or {}).get("kind") == "event" else None,
        "note": definition.get("note"),
        # The job's own screen (docs/sessions.md, "Schedules"): its page, what it reads and
        # pays with, where it files, and whether it says what it is for. Names, never ids.
        "page": {"name": "Dossier", "id": job} if definition.get("page") else None,
        "connections": [{"name": name, "kind": "reads"} for name in reads_of(definition)]
                       + [{"name": model["label"], "kind": "model"}] + ([{"name": (last or {}).get("plan"), "kind": "plan"}] if (last or {}).get("plan") else []),
        "files_to": {"where": "tracker" if definition.get("file_to") == "tracker" else "github" if definition.get("may_file") else "none",
                     "name": company.tracker_name if definition.get("file_to") == "tracker" else ("GitHub" if definition.get("may_file") else None)},
        "purpose_missing": not definition.get("purpose"),
        # Its time changed this week: from what to what, and its next run.
        "time_changed": time_changed(company, row, now, viewer_tz, nexts, week_start),
        # The two labels of the Schedules screen, on every row:
        # when its time last changed (null: no earlier time held) and its next
        # run (null while paused).
        "time_changed_at": iso(changed),
        "next_run": iso(nexts[0]) if nexts else None,
    }
    # Whether it needs a look, why, who moves it and since when; `needs_a_look`
    # kept for older screens, from the same rule.
    out["look"] = look_of(state, state_words, strip, registered) if enabled else {"needs": False, "why": state_words, "who": "nobody", "since": None}
    out["needs_a_look"] = out["look"]["needs"]
    return out


def copy_words(model: dict, runs_per_week: float) -> str:
    """What a copy of the job costs and does, in one line: it keeps the
    model and the schedule; it never starts work or files by itself."""
    runs = f"{runs_per_week:g} runs a week" if runs_per_week >= 1 else "a few runs a month"
    cost = (f"free on the lab's model, {runs}" if not model["paid"] else
            f"so it costs as much again: {model['cost_words'].lower()}, {runs}")
    return f"A copy keeps the model and the schedule, {cost}. It does not start work or file tickets by itself."


NOT_KNOWN = "The store could not read all of this job: only what is known is shown."
# Where a job the store could not read is said (sessions.py sets it to its
# log line); the log has the type, the file and line and the job's company,
# never its values.
LOG = None


def _guarded(build, fallback, company: str):
    """`build()`, or `fallback()` when it fails: one odd job never fails a
    whole answer. The failure is logged where it happened."""
    try:
        return build()
    except Exception as error:  # noqa: BLE001  (one job's shape must not fail every job's screen)
        if LOG is not None:
            LOG(event="schedule_row_unread", reason=type(error).__name__, where=where_of(error), company=company)
        return fallback()


def where_of(error: BaseException) -> str:
    """`file.py:line in function` of the innermost frame of the store's own
    code (this directory and agentlib), for a log line that says where."""
    import traceback

    frames = traceback.extract_tb(error.__traceback__)
    here = os.path.dirname(os.path.abspath(__file__))
    ours = [f for f in frames if os.path.abspath(f.filename).startswith(here)] or frames
    if not ours:
        return "unknown"
    frame = ours[-1]
    return f"{os.path.basename(frame.filename)}:{frame.lineno} in {frame.name}"


def _unknown_row(company: Company, row, now: datetime, viewer_tz: str | None, role: str | None) -> dict:
    """A job the store could not read all of: what is known (its name, its
    schedule in words, where it runs), "not known" for the rest. Every step
    here is one that cannot fail on a record's shape."""
    definition = row[2] if isinstance(row[2], dict) else {}
    slug = company.tenant.slug
    when = definition.get("when") if isinstance(definition.get("when"), str) else ""
    parsed = whenwords.parse_file(when)
    tz = definition.get("timezone") if isinstance(definition.get("timezone"), str) else None
    try:
        words = whenwords.words(parsed, tz, viewer_tz, now) if parsed else None
        nexts = [iso(n) for n in whenwords.next_runs(parsed, tz, now, NEXT)] if (parsed and row[3]) else []
    except Exception:  # noqa: BLE001
        words, nexts = None, []
    try:
        model = model_of(definition)
    except Exception:  # noqa: BLE001
        model = {"path": None, "tier": None, "model": None, "label": "Not known", "cost": None, "cost_words": "Not known", "paid": None}
    title = definition.get("title") if isinstance(definition.get("title"), str) else row[0]
    return {
        "company": slug, "id": row[0], "title": title or row[0], "purpose": definition.get("purpose") if isinstance(definition.get("purpose"), str) else None,
        "kind": definition.get("kind") if isinstance(definition.get("kind"), str) else "digest", "category": "brief", "template": None,
        "enabled": bool(row[3]), "state": "not_known", "state_words": "Not known", "needs_a_look": True, "not_known": NOT_KNOWN,
        "look": look_of("not_known", "Not known", []),
        "when": {"file": when or None, "words": words, "structured": whenwords.structured(parsed) if parsed else None, "timezone": tz,
                 "runs_per_week": whenwords.runs_per_week(parsed) if parsed else 0},
        "next": nexts,
        "where": {"runs_on": model["path"], "lane": None, "model": model["model"], "label": model["label"], "tier": model["tier"]},
        "reads": [], "may_file": None, "may_file_words": "Not known", "auto_start": None, "skip_unchanged": None,
        "strip": [], "latest": None,
        "health": {"ran": 0, "planned": 0, "found": 0, "found_rate": None, "missed": 0, "failed": 0, "silent": None, "line": "Not known"},
        "cost": {"cost": model["cost"], "words": model["cost_words"], "runs_week": None, "lane_minutes_week": None, "week_pct": None},
        "session_id": row[1], "open": f"/c/{slug}/s/{row[1]}", "can_change": role == "owner",
        "copy_words": None, "ask": None, "time_changed": None,
        "time_changed_at": None, "next_run": nexts[0] if nexts else None,
    }


def _automation(slug: str, row, now: datetime) -> dict:
    definition = row[2] or {}
    trigger = definition.get("trigger") or {}
    return {"company": slug, "id": row[0], "title": definition.get("title") or row[0], "purpose": definition.get("purpose"), "category": "automation",
            "trigger": {"kind": trigger.get("kind"), "words": trigger.get("words")}, "state": definition.get("state") or "unknown",
            "fired_24h": definition.get("fired_24h"), "failed_24h": definition.get("failed_24h"), "last_fired": definition.get("last_fired"),
            "session_id": row[1], "open": f"/c/{slug}/s/{row[1]}", "updated_at": iso(row[7])}


def _part(local_hour: int) -> str:
    for name, _words, start, end in PARTS:
        if (start <= local_hour < end) if start < end else (local_hour >= start or local_hour < end):
            return name
    return "night"


def board(pool, tenants: list, now: datetime, viewer_tz: str | None, sub: str | None = None) -> dict:
    """GET /v1/schedules/board: every job and automation of every company
    the caller reads, a row each, the most urgent first; the week's summary;
    and the clocks' side of what wakes the system, today on the viewer's
    clock."""
    jobs, automations, companies = [], [], []
    tz = whenwords.zone(viewer_tz)
    today = now.astimezone(tz).date()
    day_start = datetime.combine(today, time(0, 0), tzinfo=tz).astimezone(UTC)
    day_end = datetime.combine(today + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(UTC)
    week_start = now - timedelta(days=7)
    clocks = {name: {"part": name, "words": words, "runs": 0, "ran": 0, "to_come": 0, "jobs": set()} for name, words, _s, _e in PARTS}
    hourly = {"part": "hourly", "words": "Every hour", "runs": 0, "ran": 0, "to_come": 0, "jobs": set()}
    outcomes = Counter()
    for tenant, role in tenants:
        with pool.connection() as conn, conn.transaction():
            overview.as_tenant(conn, tenant.id)
            company = Company(conn, tenant, now, now - timedelta(days=HISTORY_DAYS), role)
            zone_name, _source = stats.company_zone(conn, tenant)
        companies.append({"slug": tenant.slug, "timezone": zone_name})
        for row in company.rows:
            definition = row[2] or {}
            if definition.get("kind") == "automation":
                automations.append(_automation(tenant.slug, row, now))
                continue
            entry = _guarded(lambda: _row(company, row, now, viewer_tz or definition.get("timezone"), sub, role, week_start),
                             lambda: _unknown_row(company, row, now, viewer_tz or definition.get("timezone"), role), tenant.slug)
            jobs.append(entry)
            parsed = whenwords.parse_file(definition.get("when") or "")
            todays = _guarded(lambda: job_runs(company, row, day_start, day_end, sub, planned=True), lambda: [], tenant.slug)
            for run in todays:
                at = overview.parse_time(run["at"])
                bucket = hourly if parsed is not None and parsed.kind == "hourly" else clocks[_part(at.astimezone(tz).hour)]
                bucket["runs"] += 1
                bucket["jobs"].add(f"{tenant.slug}/{row[0]}")
                if run["outcome"] == "planned":
                    bucket["to_come"] += 1
                    outcomes["to_come"] += 1
                elif run["outcome"] != "paused":
                    bucket["ran"] += run["outcome"] != "missed"
                    outcomes[run["outcome"]] += 1
    order = {state: n for n, state in enumerate(STATES)}
    jobs.sort(key=lambda j: (order[j["state"]], j["company"], j["title"].lower()))
    week = [r for j in jobs for r in j["strip"] if r["at"] >= iso(week_start)]
    planned = sum(j["health"]["planned"] for j in jobs)
    went_off = sum(j["health"]["ran"] for j in jobs)
    known = [r for j in jobs for r in j["strip"] if r["at"] >= iso(week_start) and r["outcome"] in ("found", "nothing", "skipped")]
    # Two jobs may have the same next minute (two companies' jobs often do):
    # the job's company and id order them, never the rows themselves.
    upcoming = sorted(((n, j) for j in jobs for n in j["next"][:1]), key=lambda pair: (pair[0], pair[1]["company"], pair[1]["id"]))
    per_day = Counter()
    for j in jobs:
        if j["enabled"]:
            per_day[j["cost"]["cost"]] += j["when"]["runs_per_week"] / 7
    look = [j for j in jobs if j["needs_a_look"]]
    summary = {
        "jobs": len(jobs), "automations": len(automations), "by_company": dict(Counter(j["company"] for j in jobs + automations)),
        "week": {"planned": planned, "went_off": min(went_off, planned) if planned else went_off, "rate": stats.rate(min(went_off, planned), planned),
                 "found": sum(1 for r in known if r["outcome"] == "found"), "of": len(known),
                 "found_rate": stats.rate(sum(1 for r in known if r["outcome"] == "found"), len(known)),
                 "missed": sum(1 for r in week if r["outcome"] == "missed"),
                 "missed_today": sum(1 for j in jobs for r in j["strip"] if r["outcome"] == "missed" and r["at"] >= iso(day_start))},
        "need_a_look": {"count": len(look), "by_state": dict(Counter(j["state"] for j in look))},
        "runs_a_day": {"total": round(sum(per_day.values()), 1), "free": round(per_day["free"], 1), "plan": round(per_day["plan"], 1),
                       "account": round(per_day["account"], 1)},
        "next": [{"company": j["company"], "id": j["id"], "title": j["title"], "at": n} for n, j in upcoming[:3]],
    }
    wake = {"clocks": [{**c, "jobs": sorted(c["jobs"])} for c in list(clocks.values()) + [hourly] if c["runs"] or c is hourly],
            "outcomes": {k: outcomes.get(k, 0) for k in ("found", "nothing", "skipped", "failed", "missed", "running", "ran", "to_come")},
            "day": today.isoformat(), "timezone": viewer_tz,
            # What events wake (a ticket marked ready, a pull request, a card
            # answered) is the trigger catalogue's, beside this read.
            "events": None}
    return {"schema": 1, "companies": [{**c, **{"color": t.color, "name": t.name or t.slug, "role": role}} for c, (t, role) in zip(companies, tenants)],
            "timezone": viewer_tz, "generated_at": iso(now), "summary": summary, "jobs": jobs, "automations": automations, "wake": wake}


def runs(pool, tenants: list, start: datetime, end: datetime, now: datetime, viewer_tz: str | None, sub: str | None = None) -> dict:
    """GET /v1/schedules/runs: the day line. Each job a lane of time-ordered
    runs in [start, end) (ran, missed with the reason, paused, to come), and
    per local day how many were expected and how many ran."""
    tz = whenwords.zone(viewer_tz)
    lanes = []
    for tenant, role in tenants:
        with pool.connection() as conn, conn.transaction():
            overview.as_tenant(conn, tenant.id)
            company = Company(conn, tenant, now, start - timedelta(days=1), role)
        for row in company.rows:
            definition = row[2] or {}
            if definition.get("kind") == "automation":
                continue
            items = _guarded(lambda: job_runs(company, row, start, end, sub, planned=True), lambda: None, tenant.slug)
            if items is None:
                # One job the store cannot read is a lane that says so, never a failed day line.
                lanes.append({"company": tenant.slug, "id": row[0], "title": definition.get("title") or row[0], "purpose": definition.get("purpose"),
                              "category": "brief", "enabled": bool(row[3]), "when_words": None, "hourly": False, "model": None, "runs": [],
                              "days": [], "expected": 0, "ran": 0, "words": "Not known", "not_known": NOT_KNOWN,
                              "session_id": row[1], "open": f"/c/{tenant.slug}/s/{row[1]}"})
                continue
            days: dict = {}
            for run in items:
                key = overview.parse_time(run["at"]).astimezone(tz).date().isoformat()
                day = days.setdefault(key, {"date": key, "expected": 0, "ran": 0, "missed": 0, "to_come": 0})
                if run.get("started_by") in ("clock", "late", None) and run["outcome"] != "paused":
                    day["expected"] += 1
                if run["outcome"] in ("found", "nothing", "skipped", "failed", "ran", "running"):
                    day["ran"] += 1
                day["missed"] += run["outcome"] == "missed"
                day["to_come"] += run["outcome"] == "planned"
            expected = sum(d["expected"] - d["to_come"] for d in days.values())
            ran = sum(d["ran"] for d in days.values())
            parsed = whenwords.parse_file(definition.get("when") or "")
            lanes.append({"company": tenant.slug, "id": row[0], "title": definition.get("title") or row[0], "purpose": definition.get("purpose"),
                          "category": category_of(definition, row[0]), "enabled": bool(row[3]),
                          "when_words": whenwords.words(parsed, definition.get("timezone"), viewer_tz, now) if parsed else None,
                          "hourly": bool(parsed and parsed.kind == "hourly"), "model": model_of(definition), "runs": items,
                          "days": sorted(days.values(), key=lambda d: d["date"]),
                          "expected": expected, "ran": ran, "words": f"expected {expected}, ran {ran}",
                          "session_id": row[1], "open": f"/c/{tenant.slug}/s/{row[1]}"})
    lanes.sort(key=lambda l: (l["hourly"], min((r["at"] for r in l["runs"]), default="~"), l["company"], l["id"]))
    return {"schema": 1, "companies": overview.company_rows(tenants), "from": iso(start), "to": iso(end), "timezone": viewer_tz,
            "now": iso(now), "lanes": lanes}


def _changes(company: Company, row) -> list:
    """What changed in the job's file over time, from the catalog's own
    records (a change through the screen adds who and its pull request:
    the `changes` of the acting routes)."""
    out, before = [], None
    for at, payload in company.history.get(row[1], []):
        if before is not None:
            for key, word in (("when", "when"), ("model", "model"), ("model_tier", "model tier"), ("enabled", "on"),
                              ("skip_unchanged", "skip when unchanged"), ("may_file", "may file")):
                if before.get(key) != payload.get(key):
                    out.append({"at": iso(at), "what": word, "from": before.get(key), "to": payload.get(key), "state": "applied", "via": "file",
                                "actor": None, "pr": None})
        before = payload
    return out[::-1]


def job_page(pool, tenant, role: str | None, job_id: str, now: datetime, viewer_tz: str | None, sub: str | None = None) -> dict | None:
    """GET /v1/t/{t}/schedules/{id}: the roster's row, its last 30 runs,
    its next five, and what changed."""
    with pool.connection() as conn, conn.transaction():
        overview.as_tenant(conn, tenant.id)
        company = Company(conn, tenant, now, now - timedelta(days=HISTORY_DAYS), role)
        found = next((r for r in company.rows if r[0] == job_id), None)
        if found is None:
            return None
        definition = found[2] or {}
        if definition.get("kind") == "automation":
            return {"schema": 1, "automation": _automation(tenant.slug, found, now)}
        entry = _guarded(lambda: _row(company, found, now, viewer_tz or definition.get("timezone"), sub, role, now - timedelta(days=7)),
                         lambda: _unknown_row(company, found, now, viewer_tz or definition.get("timezone"), role), tenant.slug)
        history = _guarded(lambda: job_runs(company, found, company.since, now + timedelta(seconds=1), sub, planned=False), lambda: [], tenant.slug)
        entry["runs"] = history[-30:][::-1]
        # The changes asked for from the screen (pending first, then what
        # came of them, with their pull requests), then what the catalog saw.
        import schedact  # beside this file; it imports this one
        asked = conn.execute("SELECT id, kind, state, line, detail, url, sub, created_at, updated_at, target FROM choice WHERE tenant_id = %s "
                             "AND target = %s AND kind = ANY(%s) ORDER BY (state = 'queued') DESC, created_at DESC LIMIT 50",
                             (tenant.id, job_id, list(schedact.KINDS) + ["pause_job", "resume_job", "run_again"])).fetchall()
        entry["changes"] = [schedact.change_row(tenant.slug, r, sub, viewer_tz or definition.get("timezone")) for r in asked]
        entry["file_changes"] = _changes(company, found)
        if role == "owner":
            # What it does outside the company, and the yes that covers it or that it needs (docs/sessions.md, "A yes that lasts").
            import yeses  # beside this file
            entry["outside"] = yeses.of(conn, tenant.id, f"schedule:{job_id}", now)
        if definition.get("audience") == "owners" and overview.owner_sees(role):
            # An owners-only job's digests: their text is here, not in its
            # issue, which holds a stub (docs/schedules.md, "Owners only").
            entry["audience"] = "owners"
            entry["digests"] = owners_digests(conn, tenant.id, job_id)
        elif definition.get("audience") != "owners" and definition.get("keep_days") and role in ("owner", "member", "service"):
            # A members job that keeps its digests only so long (docs/schedules.md,
            # "Kept only so long"): for the company's members, as pages for members are.
            entry["digests"] = owners_digests(conn, tenant.id, job_id)
        if definition.get("keep_days") and "digests" in entry:
            entry["keep_days"] = definition["keep_days"]
    return {"schema": 1, "job": entry}


OWNERS_DIGESTS = 10


def owners_digests(conn, tenant_id: str, job_id: str, limit: int = OWNERS_DIGESTS) -> list:
    """An owners-only job's newest digests, newest first: the whole text of
    each, for the job's page on an owner's screen."""
    return [{"run_id": r[0], "run_attempt": r[1], "title": r[2], "body": r[3], "digest_url": r[4], "written_at": iso(r[5]), "kept_until": iso(r[6])}
            for r in conn.execute("SELECT run_id, run_attempt, title, body, digest_url, written_at, keep_until FROM schedule_digest WHERE tenant_id = %s "
                                  "AND schedule_id = %s AND (keep_until IS NULL OR keep_until > now()) ORDER BY written_at DESC, run_id DESC LIMIT %s",
                                  (tenant_id, job_id, limit)).fetchall()]


# ---------------------------------------------------------------- one run by its GitHub run id

GITHUB_RUN_RE = re.compile(r"[1-9][0-9]{0,17}")


def dossier_of(conn, tenant_id: str, job_id: str, definition: dict, role: str | None, github_run: int) -> str | None:
    """The id of the page this GitHub run of the job wrote (docs/pages.md,
    "A job's own page") when it resolves in the store and `role` may open it
    by the page's own audience; else None. Never the job's audience in its
    stead, and never another page of the job's name: a page made for
    owners, a page deleted, one the store never got, or one another run
    wrote is no Dossier for this run's reader.

    The run is known by the store's own record of the save: a ghost's save
    goes through its run's grant, and the store marks each version with the
    run the broker named (`page_version.checkpoint`, `run:<run>.<attempt>`,
    sessions.py `_pages`), so no run can claim another's page. The page is
    named after the job and homed in the run's session; for an owners-only
    job that is also the `page_session` the catalog names, exactly."""
    import pages  # beside this file
    from agentlib import sessionids  # carried in the image (sessions/Dockerfile)

    anchor = definition.get("page_session")
    home = None
    if anchor:
        if not isinstance(anchor, str) or not overview.PAGE_SESSION_RE.fullmatch(anchor):
            return None
        home = sessionids.session_id(tenant_id, anchor)
    row = conn.execute("SELECT p.id, p.audience FROM page p WHERE p.tenant_id = %s AND p.name = %s AND p.home_kind = 'session' "
                       "AND (%s::text IS NULL OR p.home_ref = %s) AND p.deleted_at IS NULL AND p.made_by->>'kind' = 'ghost' "
                       "AND EXISTS (SELECT 1 FROM page_version v WHERE v.tenant_id = p.tenant_id AND v.page_id = p.id "
                       "AND v.by_who->>'kind' = 'ghost' AND v.checkpoint ~ %s) ORDER BY p.updated_at DESC, p.id LIMIT 1",
                       (tenant_id, job_id, home, home, f"^run:{int(github_run)}\\.[0-9]{{1,4}}$")).fetchone()
    if row is None or not pages.may_read(row[1], role):
        return None
    return row[0]


def run_filed(filed, dossier: str | None) -> list | None:
    """What a run filed, as a reader may see it: its tickets and digest as
    they are, its page as "Dossier" with the page's id only when `dossier`
    (dossier_of) resolved, else left out. Never the page's title."""
    if not isinstance(filed, list):
        return None
    out = []
    for item in filed:
        if isinstance(item, dict) and item.get("kind") == "page":
            if dossier:
                out.append({"kind": "page", "title": "Dossier", "page_id": dossier})
            continue
        out.append(item)
    return out


def job_run(pool, tenant, role: str | None, job_id: str, github_run: int, now: datetime) -> dict | None:
    """GET /v1/t/{t}/schedules/{id}/runs/{github_run}: every record the
    store holds of one GitHub run of a job, at any age, oldest first. A
    re-run of the same run is a new attempt with its own record; every
    attempt but the newest is `superseded` by the newest. None when
    the reader may not see the job or the store holds no such run."""
    with pool.connection() as conn, conn.transaction():
        overview.as_tenant(conn, tenant.id)
        # An owners-only job for an owner alone, as on the job's page.
        found = next((r for r in overview._schedule_rows(conn, tenant, role=role) if r[0] == job_id), None)
        if found is None:
            return None
        definition = found[2] or {}
        if definition.get("kind") == "automation":
            return None
        rows = conn.execute("SELECT at, result, words, url, digest_url, tickets, detail, seq FROM schedule_run WHERE tenant_id = %s "
                            "AND schedule_id = %s AND github_run = %s ORDER BY at, seq", (tenant.id, job_id, github_run)).fetchall()
        if not rows:
            return None
        filed_page = any(isinstance(item, dict) and item.get("kind") == "page"
                         for row in rows if isinstance((row[6] or {}).get("filed"), list) for item in row[6]["filed"])
        dossier = dossier_of(conn, tenant.id, job_id, definition, role, github_run) if filed_page else None
    attempts = []
    newest = rows[-1][0]
    for n, (at, result, words, url, digest_url, tickets, detail, seq) in enumerate(rows):
        detail = detail or {}
        outcome = outcome_of(result, words, tickets)
        # Every earlier attempt is superseded by the latest one, not by the one after it.
        later = newest if n + 1 < len(rows) else None
        attempts.append({
            "attempt": n + 1, "at": iso(at), "outcome": outcome, "summary": summary_of(outcome, words, tickets, detail, definition),
            "superseded": later is not None, "superseded_by": iso(later),
            "record": {"session_id": found[1], "seq": seq},
            "words": words, "url": url, "digest_url": digest_url, "tickets": tickets, "filed": run_filed(detail.get("filed"), dossier),
            "failed_step": detail.get("failed_step") if outcome == "failed" else None,
            "reason": detail.get("reason") if outcome == "failed" else None,
            "model": detail.get("model") or WROTE.get(detail.get("wrote")) or definition.get("model"), "duration_s": detail.get("duration_s")})
    return {"schema": 1, "company": tenant.slug, "job": job_id, "title": definition.get("title") or job_id, "github_run": github_run,
            "latest": attempts[-1], "attempts": attempts}
