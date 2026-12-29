"""The overview across companies: the job catalog, the calendar, the crew and
the Command Center (docs/sessions.md, "Schedules and the calendar" and
"Command Center").

Part of the session store's image, beside sessions.py, which imports it.
Standard library only, and nothing of sessions.py: the store hands in what
it needs (a connection inside a transaction, the tenant, the clock), so this
module can be read and tested on its own.

Everything here is a read of what the store already holds, one company at a
time, each under that company's own row-level security (`as_tenant`): an
answer that covers several companies is several reads put side by side,
never one query across them. The one write is the catalog's projection
(`apply`), inside the append transaction of a `schedule.*` event.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import asks  # beside this file: who holds a ghost's question (standard library only)
import tracker  # beside this file: the tracker projection (standard library only, like this one)
import calendar_feed  # beside this file: the business's own calendar (standard library only)
import attention  # beside this file: when a session notifies, its card and its purpose line (standard library only)
import keeping  # beside this file: the card keeper's verdicts (standard library only)
import waitwords  # beside this file: what a card waits for and who moves it (standard library only)
import questions  # beside this file: the question a waiting card asks (standard library only)

_KIND_WORDS = {"fleet_task": "A ghost's task", "schedule": "A scheduled job", "review": "A review", "machine_job": "A job on a machine",
               "interactive": "A working session", "assistant": "VECTOR", "tracker": "A tracker's index"}


def untitled(kind: str, short: int) -> str:
    """A session's title when its writers gave none (sessions.py `untitled`,
    the same words): never "(untitled)" on a screen."""
    words = _KIND_WORDS.get(kind, "A session")
    return words if kind == "assistant" else f"{words}, GS-{short}"

__all__ = ["SCHEDULE_TYPES", "ID_RE", "KEY_RE", "TIERS", "RESULTS", "parse_when", "cron_of", "occurrences", "check_payload", "unchanged", "apply",
           "schedules", "calendar", "crew", "command", "company_rows", "tracker_view", "CALENDAR_KINDS"]

SCHEDULE_TYPES = ("schedule.registered", "schedule.changed", "schedule.removed")
# A job's id is its file's name in the control repository (scripts/agentlib/
# schedules.py allows 49 characters; a little room here).
ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
# The catalog adapter's key: the job, and the SHA-256 of what the tick says
# of it (or `removed`). A job that comes back to a state it was in before is
# stored under the key followed by `#<seq of the one before>`, as the feed's.
KEY_RE = re.compile(r"schedule/([a-z0-9][a-z0-9-]{0,62})/(?:[0-9a-f]{64}|removed)")
# An owners-only page job's own issue (docs/pages.md, "A job's own page"): the
# anchor its run's session grant is on, `github:<repository number>#<issue>`,
# the same shape as any issue's session here (agentlib/sessionids.py).
PAGE_SESSION_RE = re.compile(r"github:[1-9][0-9]{0,18}#[1-9][0-9]{0,9}")
TOOLS = ("github-read", "web", "lab-read", "tracker-read", "media-read")
KINDS = ("digest", "doctor", "automation")
# Keys a record may carry since the Schedules screen; kept only when sent, so
# a record from before them keeps its digest (and is not written again).
MAY_FILE_ALL = 50      # a job's `may_file: all` (scripts/agentlib/schedcatalog.py `STORE_MOST`); a number in a job's file is 10 at most
SCREEN_KEYS = ("purpose", "category", "skip_unchanged", "quiet_hours", "runner", "note", "template", "trigger", "state", "fired_24h", "failed_24h",
               "last_fired", "page", "page_title")
# What a run's record keeps beyond its result (schedule_run.detail).
RUN_DETAIL = ("started_by", "model", "duration_s", "failed_step", "reason", "choice_id", "wrote", "filed", "plan", "late")
VISIBILITY = ("any", "private", "public")
# What a job costs to run: a lab model, a frontier model through the
# gateway (metered), or Claude on the company's accounts (plan tokens).
TIERS = ("local", "frontier", "subscription")
TIER_ORDER = {"local": 0, "subscription": 1, "frontier": 2}
RESULTS = ("running", "filed", "failed", "missed", "nothing")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_GROUPS = {"daily": frozenset(range(7)), "weekdays": frozenset(range(5)), "weekends": frozenset((5, 6))}
_WHEN = re.compile(r"(\S+)\s+((?:[01][0-9]|2[0-3]):[0-5][0-9](?:,(?:[01][0-9]|2[0-3]):[0-5][0-9]){0,7})")
_HOURLY = re.compile(r"hourly\s+:([0-5][0-9])")
_MONTHLY = re.compile(r"monthly\s+([1-9]|1[0-9]|2[0-8])\s+([01][0-9]|2[0-3]):([0-5][0-9])")
MAX_CALENDAR_ITEMS = 2000
# The calendar's kinds: a job's runs to come and done, deadlines, and the
# tracker's due dates and cycles (docs/sessions.md, "The tracker"), and the
# business's own calendar: a call (with a Meet link) or a meeting
# (docs/sessions.md, "The business's calendar").
CALENDAR_KINDS = ("run", "ran", "deadline", "due", "cycle_start", "cycle_end", "call", "meeting")
MAX_CALENDAR_DAYS = 62
# A job's run is looked for this long after its time before the calendar
# calls the time missed (business.yml's schedule_window_hours, 3 by default).
DEFAULT_WINDOW_HOURS = 3


def iso(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value) -> datetime | None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", value):
        return None
    try:
        return datetime.fromisoformat(value[:-1]).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def as_tenant(conn, tenant_id: str) -> None:
    """The request role and the one tenant it may see (sessions.as_tenant)."""
    conn.execute("SET LOCAL ROLE sessions_app")
    conn.execute("SELECT set_config('app.tenant', %s, true)", (tenant_id,))


# ------------------------------------------------------------------ `when`

def parse_when(when: str):
    """`weekdays 07:00` -> ("daily", days, hour, minute); `hourly :20` ->
    ("hourly", None, None, minute); `monthly 1 09:00` -> ("monthly", 1,
    hour, minute), the day of the month in the second place; anything else
    None. Several times a day (`daily 06:35,10:35`): the first time's hour
    and minute (`times_of` gives them all). The grammar of
    scripts/agentlib/schedules.py."""
    if not isinstance(when, str):
        return None
    text = " ".join(when.split()).lower()
    match = _HOURLY.fullmatch(text)
    if match:
        return ("hourly", None, None, int(match.group(1)))
    match = _MONTHLY.fullmatch(text)
    if match:
        return ("monthly", int(match.group(1)), int(match.group(2)), int(match.group(3)))
    match = _WHEN.fullmatch(text)
    if not match:
        return None
    spec, slots = match.group(1), [(int(t[:2]), int(t[3:])) for t in match.group(2).split(",")]
    if any(b[0] * 60 + b[1] - a[0] * 60 - a[1] < 60 for a, b in zip(slots, slots[1:])):
        return None
    hour, minute = slots[0]
    if spec in _GROUPS:
        days = _GROUPS[spec]
    else:
        names = spec.split(",")
        if not names or any(n not in DAYS for n in names) or len(set(names)) != len(names):
            return None
        days = frozenset(DAYS.index(n) for n in names)
    return ("daily", days, hour, minute)


def times_of(when: str) -> list:
    """Every (hour, minute) of a job with times of day; [] for an hourly one."""
    parsed = parse_when(when)
    if parsed is None or parsed[0] == "hourly":
        return []
    if parsed[0] == "monthly":
        return [(parsed[2], parsed[3])]
    match = _WHEN.fullmatch(" ".join(when.split()).lower())
    return [(int(t[:2]), int(t[3:])) for t in match.group(2).split(",")]


def cron_of(when: str) -> str | None:
    """The same as a five-field cron line (in the job's time zone)."""
    parsed = parse_when(when)
    if parsed is None:
        return None
    kind, days, hour, minute = parsed
    if kind == "hourly":
        return f"{minute} * * * *"
    if kind == "monthly":
        return f"{minute} {hour} {days} * *"
    slots = times_of(when)
    if len({m for _h, m in slots}) == 1:
        hour = ",".join(str(h) for h, _m in slots)
    elif len(slots) > 1:
        # Times on different minutes: one cron line each, `; ` between them.
        return "; ".join(cron_of(f"{when.split()[0]} {h:02d}:{m:02d}") for h, m in slots)
    if days == _GROUPS["daily"]:
        dow = "*"
    elif days == _GROUPS["weekdays"]:
        dow = "1-5"
    else:
        # cron counts Sunday as 0.
        dow = ",".join(str((d + 1) % 7) for d in sorted(days, key=lambda d: (d + 1) % 7))
    return f"{minute} {hour} * * {dow}"


def zone(name: str | None):
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def occurrences(when: str, tz_name: str | None, start: datetime, end: datetime) -> list:
    """Every time `when` comes round in [start, end), in UTC, on the local
    clock of `tz_name`: a time the spring change skips comes right after the
    jump, a time the autumn change repeats comes once (zoneinfo's fold 0),
    as the tick's own due rule has it."""
    parsed = parse_when(when)
    if parsed is None or end <= start:
        return []
    tz = zone(tz_name)
    kind, days, hour, minute = parsed
    out = []
    day = start.astimezone(tz).date() - timedelta(days=1)
    last = end.astimezone(tz).date() + timedelta(days=1)
    while day <= last:
        if kind == "hourly":
            for h in range(24):
                local = datetime.combine(day, time(h, minute), tzinfo=tz)
                moment = local.astimezone(timezone.utc)
                if start <= moment < end:
                    out.append(moment)
        elif (day.day == days) if kind == "monthly" else (day.weekday() in days):
            for slot_hour, slot_minute in times_of(when) or [(hour, minute)]:
                moment = datetime.combine(day, time(slot_hour, slot_minute), tzinfo=tz).astimezone(timezone.utc)
                if start <= moment < end:
                    out.append(moment)
        day += timedelta(days=1)
    return sorted(set(out))


# ------------------------------------------------------------ the catalog

def check_payload(kind: str, payload: dict, anchor: str, key: str, ghost_ids) -> str | None:
    """What a `schedule.*` event must hold beyond the payload allowlist. The
    reason it is refused, in fixed words, or None."""
    job = anchor.split(":", 1)[1] if anchor.startswith("schedule:") else None
    match = KEY_RE.fullmatch(key.split("#", 1)[0])
    if job is None or match is None or match.group(1) != job:
        return "catalog_key_names_another_job"
    if payload.get("id") != job:
        return "catalog_id_is_not_the_anchors"
    if kind == "schedule.removed":
        return None if set(k for k, v in payload.items() if v is not None) <= {"id"} else "removed_takes_the_id_only"
    if key.endswith("/removed"):
        return "catalog_key_names_another_job"
    if payload.get("kind") == "automation":
        # Runs on something other than a clock: a title and what sets it off, no `when`.
        if not payload.get("title") or payload.get("when") is not None or not (payload.get("trigger") or {}).get("words"):
            return "automation_needs_title_and_trigger"
    elif not payload.get("title") or not payload.get("when") or parse_when(payload["when"]) is None:
        return "schedule_needs_title_and_when"
    if payload.get("timezone") is not None:
        try:
            ZoneInfo(payload["timezone"])
        except (ZoneInfoNotFoundError, ValueError):
            return "schedule_timezone_not_known"
    if payload.get("ghost") is not None and payload["ghost"] not in ghost_ids:
        return "unknown_ghost"
    if payload.get("may_file") is not None and not 0 <= payload["may_file"] <= 50:
        return "schedule_may_file_not_valid"
    last = payload.get("last_run") or {}
    if last.get("tickets") is not None and not 0 <= last["tickets"] <= 50:
        return "schedule_last_run_not_valid"
    if payload.get("page_session") is not None:
        # Only an owners-only job that keeps a page names its page's session, and only an issue's.
        if (payload.get("audience") != "owners" or payload.get("page") is not True or not isinstance(payload["page_session"], str)
                or not PAGE_SESSION_RE.fullmatch(payload["page_session"])):
            return "schedule_page_session_not_valid"
    return None


def definition_of(payload: dict) -> dict:
    """What the catalog keeps of a job, with `cron` the store's own."""
    out = {k: payload.get(k) for k in ("id", "title", "when", "timezone", "kind", "ghost_role", "ghost", "tools", "may_file", "auto_start",
                                       "visibility", "file_to", "model_tier", "model", "enabled", "next_run", "last_run", "window_hours")}
    if payload.get("projects") is not None:
        # Only a rota job has it; the others' definitions (and digests) stay as they were.
        out["projects"] = payload["projects"]
    for key in SCREEN_KEYS:
        if payload.get(key) is not None:
            out[key] = payload[key]
    if payload.get("audience") == "owners":
        # Owners only (docs/schedules.md, "Owners only"). Left out for a
        # members job, so the definitions written before it stay the same.
        out["audience"] = "owners"
        if payload.get("page") is True and isinstance(payload.get("page_session"), str) and PAGE_SESSION_RE.fullmatch(payload["page_session"]):
            # Its page's session (its own issue's): marked the owners' with the job's own.
            out["page_session"] = payload["page_session"]
    if payload.get("keep_days"):
        # Its digests are kept this many days (docs/schedules.md, "Kept only so long").
        out["keep_days"] = payload["keep_days"]
    out["cron"] = cron_of(payload.get("when") or "")
    if out["enabled"] is None:
        out["enabled"] = True
    if out["model_tier"] is None:
        out["model_tier"] = "subscription"
    return out


def digest_of(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def unchanged(conn, tenant_id: str, kind: str, job: str, payload: dict) -> bool:
    """A job's state that the catalog already holds is not written again,
    whatever its key: the tick sends every job every tick."""
    row = conn.execute("SELECT digest, removed_at FROM schedule WHERE tenant_id = %s AND id = %s FOR UPDATE", (tenant_id, job)).fetchone()
    if row is None:
        return False
    if kind == "schedule.removed":
        return row[1] is not None
    return row[1] is None and row[0] == digest_of(definition_of(payload))


def stored_type(conn, tenant_id: str, kind: str, job: str) -> str:
    """The writer says `schedule.changed` (or `registered`): it does not know
    what the store holds. The first record of a job, or the first after it
    was removed, is stored as `schedule.registered`; any later one as
    `schedule.changed`."""
    if kind == "schedule.removed":
        return kind
    row = conn.execute("SELECT removed_at FROM schedule WHERE tenant_id = %s AND id = %s", (tenant_id, job)).fetchone()
    return "schedule.registered" if row is None or row[0] is not None else "schedule.changed"


def mark_page_session(conn, tenant_id: str, payload: dict, session_of, told=None) -> str | None:
    """An owners-only page job's page session made the owners', idempotently,
    on every record of the job, written or `unchanged` alike: a record first
    sent before the session existed is sent again, identical, every tick, and
    the session is marked the tick it exists (2026-12-03, NORTHWIND's
    money-check). Returns what it did (`marked`, `already`, `not_open`,
    `none_named`) or None for a job it does not concern; `told` hears it."""
    definition = definition_of(payload)
    job = payload.get("id")
    page_session = definition.get("page_session")
    if page_session:
        marked = conn.execute("UPDATE session SET audience = 'owners' WHERE tenant_id = %s AND id = %s AND audience <> 'owners'",
                              (tenant_id, session_of(page_session))).rowcount
        held = conn.execute("SELECT audience FROM session WHERE tenant_id = %s AND id = %s", (tenant_id, session_of(page_session))).fetchone()
        # `marked`: this made it the owners'; `already`: it was; `not_open`: no session yet (it opens as the owners').
        result = "marked" if marked else ("already" if held and held[0] == "owners" else "not_open")
        if told is not None:
            told(job=job, page_session=page_session, session=session_of(page_session), result=result)
        return result
    if definition.get("audience") == "owners" and payload.get("page") is True:
        # An owners-only job that keeps a page but names no page session: its page is refused until it does.
        if told is not None:
            told(job=job, page_session=None, session=None, result="none_named")
        return "none_named"
    return None


def owners_page_anchor(conn, tenant_id: str, anchor: str | None) -> bool:
    """Whether a session about to open is an owners-only job's page session
    (a live job of the catalog names it): it then opens as the owners'."""
    if not anchor or not PAGE_SESSION_RE.fullmatch(anchor):
        return False
    return conn.execute("SELECT 1 FROM schedule WHERE tenant_id = %s AND removed_at IS NULL AND definition->>'audience' = 'owners' "
                        "AND definition->>'page_session' = %s LIMIT 1", (tenant_id, anchor)).fetchone() is not None


def apply(conn, tenant_id: str, kind: str, session_id: str, seq: int, payload: dict, occurred: datetime, now: datetime, jsonb,
          session_of=None, told=None) -> dict:
    """The catalog's projection of one `schedule.*` event, in the append's
    transaction. Returns what the store adds to the session (its ghost, the
    first time) or {}. `session_of`: an anchor's session id in this tenant
    (agentlib/sessionids.py), for an owners-only job's page session. `told`:
    called with what this did to a page session (ids only), for the log."""
    job = payload["id"]
    if kind == "schedule.removed":
        conn.execute("UPDATE schedule SET removed_at = %s, updated_at = %s WHERE tenant_id = %s AND id = %s AND removed_at IS NULL",
                     (occurred, now, tenant_id, job))
        return {}
    definition = definition_of(payload)
    # Who may see the job's session: its whole standing session follows the job.
    audience = definition.get("audience") or "members"
    conn.execute("UPDATE session SET audience = %s WHERE tenant_id = %s AND id = %s AND audience <> %s", (audience, tenant_id, session_id, audience))
    # And its page's session (docs/pages.md, "A job's own page"): an owners-only job's page is
    # written through a grant on its own issue, so that session is the owners' too. One the
    # job named before and names no longer follows it back to the members.
    before = conn.execute("SELECT definition->>'page_session' FROM schedule WHERE tenant_id = %s AND id = %s AND removed_at IS NULL",
                          (tenant_id, job)).fetchone()
    before = before[0] if before else None
    page_session = definition.get("page_session")
    if session_of is not None:
        mark_page_session(conn, tenant_id, payload, session_of, told)
        if before and before != page_session and PAGE_SESSION_RE.fullmatch(before):
            conn.execute("UPDATE session SET audience = 'members' WHERE tenant_id = %s AND id = %s AND audience <> 'members'",
                         (tenant_id, session_of(before)))
            if told is not None:
                told(job=job, page_session=before, session=session_of(before), result="given_back")
    next_run = parse_time(definition.get("next_run"))
    last = definition.get("last_run") or None
    found = conn.execute("SELECT 1 FROM schedule WHERE tenant_id = %s AND id = %s", (tenant_id, job)).fetchone()
    conn.execute(
        "INSERT INTO schedule (tenant_id, id, session_id, definition, digest, enabled, next_run, last_run, registered_at, updated_at, removed_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NULL) "
        "ON CONFLICT (tenant_id, id) DO UPDATE SET definition = EXCLUDED.definition, digest = EXCLUDED.digest, enabled = EXCLUDED.enabled, "
        "next_run = EXCLUDED.next_run, last_run = EXCLUDED.last_run, updated_at = EXCLUDED.updated_at, removed_at = NULL, "
        "registered_at = CASE WHEN schedule.removed_at IS NULL THEN schedule.registered_at ELSE EXCLUDED.registered_at END",
        (tenant_id, job, session_id, jsonb(definition), digest_of(definition), bool(definition["enabled"]), next_run, jsonb(last) if last else None,
         occurred, now))
    at = parse_time((last or {}).get("at"))
    if at is not None and (last or {}).get("result") in RESULTS:
        conn.execute(
            "INSERT INTO schedule_run (tenant_id, schedule_id, at, result, words, url, digest_url, tickets, seq, updated_at, detail) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, schedule_id, at) DO UPDATE SET result = EXCLUDED.result, "
            "words = EXCLUDED.words, url = EXCLUDED.url, digest_url = EXCLUDED.digest_url, tickets = EXCLUDED.tickets, seq = EXCLUDED.seq, "
            "updated_at = EXCLUDED.updated_at, detail = EXCLUDED.detail WHERE (schedule_run.result, schedule_run.words, schedule_run.url, "
            "schedule_run.digest_url, schedule_run.tickets, schedule_run.detail) IS DISTINCT FROM (EXCLUDED.result, EXCLUDED.words, EXCLUDED.url, "
            "EXCLUDED.digest_url, EXCLUDED.tickets, EXCLUDED.detail)",
            (tenant_id, job, at, last["result"], last.get("words"), last.get("url"), last.get("digest_url"), last.get("tickets"), seq, now,
             jsonb({k: last[k] for k in RUN_DETAIL if last.get(k) is not None}) if any(last.get(k) is not None for k in RUN_DETAIL) else None))
    if found is None and definition.get("ghost"):
        return {"ghost": {"id": definition["ghost"], "roster": "public", "assigned_by": "role" if definition.get("ghost_role") else "pin",
                          "identity_version": "unknown"}}
    return {}


# ------------------------------------------------------------- reading

def company_rows(tenants: list) -> list:
    """`tenants`: [(Tenant, role)] in configuration order."""
    return [{"slug": t.slug, "name": t.name or t.slug, "role": role, "color": t.color} for t, role in tenants]


def _route(slug: str, session_id: str | None, request_id: str | None = None) -> str | None:
    if not session_id:
        return None
    return f"/c/{slug}/s/{session_id}" + (f"/request/{request_id}" if request_id else "")


def owner_sees(role) -> bool:
    """Only an owner of the company sees what is for owners: never a member,
    a viewer or a service reader (docs/schedules.md, "Owners only")."""
    return role == "owner"


def hidden_jobs(conn, tenant_id: str, role) -> frozenset:
    """The owners-only jobs this role may not see (none for an owner)."""
    if owner_sees(role):
        return frozenset()
    return frozenset(r[0] for r in conn.execute("SELECT id FROM schedule WHERE tenant_id = %s AND definition->>'audience' = 'owners'",
                                                (tenant_id,)).fetchall())


def hidden_sessions(conn, tenant_id: str, role) -> frozenset:
    """The owners-only sessions this role may not see (none for an owner)."""
    if owner_sees(role):
        return frozenset()
    return frozenset(r[0] for r in conn.execute("SELECT id FROM session WHERE tenant_id = %s AND audience = 'owners'", (tenant_id,)).fetchall())


def _schedule_rows(conn, tenant, include_removed: bool = False, role=None) -> list:
    """The company's jobs. An owners-only job only for an owner: `role` left
    out sees none of them (fail closed)."""
    where = "" if include_removed else " AND removed_at IS NULL"
    if not owner_sees(role):
        where += " AND (definition->>'audience') IS DISTINCT FROM 'owners'"
    return conn.execute("SELECT id, session_id, definition, enabled, next_run, last_run, registered_at, updated_at, removed_at FROM schedule "
                        f"WHERE tenant_id = %s{where} ORDER BY id", (tenant.id,)).fetchall()


def _next_run(definition: dict, stored: datetime | None, now: datetime) -> datetime | None:
    if not definition.get("enabled", True):
        return None
    if stored is not None and stored > now:
        return stored
    found = occurrences(definition.get("when") or "", definition.get("timezone"), now, now + timedelta(days=8))
    return found[0] if found else stored


def filed_output(filed) -> list | None:
    """Schedule records can outlive a change to a Dossier's audience."""
    if not isinstance(filed, list):
        return None
    return [dict(item, title="Dossier") if isinstance(item, dict) and item.get("kind") == "page" else item for item in filed]


def run_output(run: dict | None) -> dict | None:
    if run is None or "filed" not in run:
        return run
    return dict(run, filed=filed_output(run["filed"]))


def _schedule(slug: str, row, now: datetime) -> dict:
    definition = row[2] or {}
    out = {"company": slug, **{k: definition.get(k) for k in ("id", "title", "when", "cron", "timezone", "kind", "ghost_role", "ghost", "tools",
                                                             "may_file", "auto_start", "visibility", "file_to", "model_tier", "model")}}
    out.update(enabled=bool(row[3]), next_run=iso(_next_run(definition, row[4], now)), last_run=run_output(row[5]), session_id=row[1], updated_at=iso(row[7]),
               removed_at=iso(row[8]))
    out["kind"] = out["kind"] or "digest"
    out["tools"] = out["tools"] or []
    # A paused job's card offers Resume, an enabled one Pause, so a pause is
    # never a dead end (docs/sessions.md, "Choices").
    out["ask"] = (_ask("Resume this job?", ("resume_job",)) if not row[3] else _ask("Pause this job?", ("pause_job",))) if row[8] is None else None
    if definition.get("projects") is not None:
        out["projects"] = definition["projects"]
    return out


def schedules(pool, tenants: list, now: datetime, include_removed: bool = False) -> dict:
    out = []
    for tenant, role in tenants:
        with pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            out.extend(_schedule(tenant.slug, row, now) for row in _schedule_rows(conn, tenant, include_removed, role))
    return {"schema": 1, "companies": company_rows(tenants), "schedules": out}


def _calendar_one(conn, tenant, start: datetime, end: datetime, now: datetime, kinds=CALENDAR_KINDS, sub: str | None = None, role=None) -> list:
    slug, items = tenant.slug, []
    tracked = [k for k in kinds if k in ("due", "cycle_start", "cycle_end")]
    if tracked:
        found = tracker.entries(conn, tenant)
        tz = tracker.timezone_of(tracker.projects_of(conn, tenant))
        # The people's port knows the person (`yours`); the service port knows none, and gives the
        # members' own tickets apart with `for` (their subs) for a reader that knows who looks.
        items.extend(tracker.calendar_items(slug, found, start, end, tz, tuple(tracked), now, tenant.names_of(sub),
                                            () if sub else tuple(tenant.tracker_names)))
    if "call" in kinds or "meeting" in kinds:
        items.extend(calendar_feed.calendar_items(conn, tenant, start, end, kinds))
    rows = _schedule_rows(conn, tenant, role=role)
    hidden = hidden_sessions(conn, tenant.id, role)
    runs = {}
    if "ran" in kinds:
        for sid, at, result, words, url, digest_url, tickets in conn.execute(
                "SELECT schedule_id, at, result, words, url, digest_url, tickets FROM schedule_run WHERE tenant_id = %s AND at >= %s AND at < %s "
                "ORDER BY at", (tenant.id, start - timedelta(hours=24), end)).fetchall():
            runs.setdefault(sid, []).append((at, result, words, url, digest_url, tickets))
    for row in rows:
        definition, job, session_id = row[2] or {}, row[0], row[1]
        common = {"company": slug, "title": definition.get("title") or job, "schedule_id": job, "ghost": definition.get("ghost"),
                  "ghost_role": definition.get("ghost_role"), "model_tier": definition.get("model_tier") or "subscription",
                  "tools": definition.get("tools") or [], "may_file": definition.get("may_file"), "session_id": session_id,
                  "open": _route(slug, session_id)}
        hourly = (parse_when(definition.get("when") or "") or ("",))[0] == "hourly"
        tz = zone(definition.get("timezone"))
        window = timedelta(hours=definition.get("window_hours") or DEFAULT_WINDOW_HOURS)
        if "run" in kinds:
            ahead = occurrences(definition.get("when") or "", definition.get("timezone"), max(start, now), end)
            state = "planned" if row[3] else "paused"
            if hourly:
                by_day = {}
                for moment in ahead:
                    by_day.setdefault(moment.astimezone(tz).date(), []).append(moment)
                for moments in by_day.values():
                    items.append({**common, "kind": "run", "at": iso(moments[0]), "state": state, "count": len(moments), "every": definition.get("when"),
                                  "url": None})
            else:
                items.extend({**common, "kind": "run", "at": iso(moment), "state": state, "url": None} for moment in ahead)
        if "ran" in kinds:
            mine = [r for r in runs.get(job, []) if start <= r[0] < end]
            if hourly:
                by_day = {}
                for run in mine:
                    by_day.setdefault(run[0].astimezone(tz).date(), []).append(run)
                for day_runs in by_day.values():
                    failed = sum(1 for r in day_runs if r[1] == "failed")
                    last = day_runs[-1]
                    items.append({**common, "kind": "ran", "at": iso(day_runs[0][0]), "state": "failed" if failed else last[1], "count": len(day_runs),
                                  "failed": failed, "every": definition.get("when"), "url": last[3], "digest_url": last[4]})
            else:
                for at, result, words, url, digest_url, tickets in mine:
                    items.append({**common, "kind": "ran", "at": iso(at), "state": result, "words": words, "url": url, "digest_url": digest_url,
                                  "tickets": tickets})
                # A time whose window passed with no run is a miss, once the
                # job was in the catalog by then.
                past = occurrences(definition.get("when") or "", definition.get("timezone"), max(start, row[6]), min(end, now - window))
                started = [r[0] for r in runs.get(job, [])]
                for moment in past if row[3] else ():
                    if not any(moment - timedelta(minutes=10) <= at <= moment + window for at in started):
                        items.append({**common, "kind": "ran", "at": iso(moment), "state": "missed", "url": None, "digest_url": None})
    if "deadline" in kinds:
        for request_id, short, session_id, question, expires in conn.execute(
                "SELECT id, short_id, session_id, question, expires_at FROM request WHERE tenant_id = %s AND state = 'open' AND expires_at >= %s "
                "AND expires_at < %s ORDER BY expires_at", (tenant.id, start, end)).fetchall():
            if session_id in hidden:
                continue
            items.append({"company": slug, "kind": "deadline", "at": iso(expires), "title": f"Q-{short} expires: {question}", "state": "due",
                          "request_id": request_id, "short_id": f"Q-{short}", "schedule_id": None, "session_id": session_id,
                          "open": _route(slug, session_id, request_id)})
        for session_id, short, title, snapshot in conn.execute(
                "SELECT s.id, s.short_id, w.title, s.snapshot FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                "WHERE s.tenant_id = %s AND s.closed_at IS NULL AND s.snapshot ? 'until' AND s.snapshot->>'until' IS NOT NULL", (tenant.id,)).fetchall():
            until = parse_time((snapshot or {}).get("until"))
            if until is not None and start <= until < end and session_id not in hidden:
                waits = {"quota": "an account's usage window resets", "schedule": "its next scheduled time"}.get((snapshot or {}).get("next_actor"),
                                                                                                              "its wait ends")
                items.append({"company": slug, "kind": "deadline", "at": iso(until), "title": f"GS-{short} {title}: {waits}", "state": "due",
                              "short_id": f"GS-{short}", "schedule_id": None, "session_id": session_id, "open": _route(slug, session_id)})
    return items


def calendar(pool, tenants: list, start: datetime, end: datetime, now: datetime, kinds=CALENDAR_KINDS, limit: int = MAX_CALENDAR_ITEMS,
             sub: str | None = None) -> dict:
    items, lists = [], []
    for tenant, role in tenants:
        with pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            items.extend(_calendar_one(conn, tenant, start, end, now, kinds, sub, role))
            lists.extend(tracker.lists_of(conn, tenant, now))
    items.sort(key=lambda i: (i["at"], i["company"], i.get("schedule_id") or "", i["kind"]))
    return {"schema": 1, "companies": company_rows(tenants), "from": iso(start), "to": iso(end), "items": items[:limit], "truncated": len(items) > limit,
            "ticket_lists": lists}


def _crew_one(conn, tenant, now: datetime, days: int, viewer_role=None) -> list:
    since, month = now - timedelta(days=days), now - timedelta(days=30)
    members: dict = {}

    def member(ghost: str) -> dict:
        return members.setdefault(ghost, {"company": tenant.slug, "ghost": ghost, "roles": [], "schedules": [], "tiers": set(),
                                          "week": {"sessions": 0, "attempts": 0, "merged": 0, "closed": 0, "reviews": 0, "runs": 0, "runs_failed": 0},
                                          "month": {"merged": 0, "closed": 0, "filed": 0, "failed": 0}, "last_seen_at": None, "now": 0})

    def seen(entry: dict, moment) -> None:
        if moment is not None and (entry["last_seen_at"] is None or moment > entry["last_seen_at"]):
            entry["last_seen_at"] = moment

    def role(entry: dict, name: str | None) -> None:
        if name and name not in entry["roles"]:
            entry["roles"].append(name)

    for ghost, kind, updated, closed, snapshot in conn.execute(
            "SELECT ghost->>'id', kind, updated_at, closed_at, snapshot FROM session WHERE tenant_id = %s AND ghost IS NOT NULL AND updated_at >= %s"
            + ("" if owner_sees(viewer_role) else " AND audience = 'members'"), (tenant.id, month)).fetchall():
        if not ghost:
            continue
        entry = member(ghost)
        seen(entry, updated)
        if kind == "assistant":
            role(entry, "lead")
            entry["tiers"].add("frontier")
            continue
        if kind == "schedule":
            continue
        role(entry, "coder")
        entry["tiers"].add("subscription")
        if updated >= since:
            entry["week"]["sessions"] += 1
        snap = snapshot or {}
        if closed is None and (snap.get("next_actor") in ("ghost", "reviewer", "planner") or snap.get("lane") == "working"):
            entry["now"] += 1
    for ghost, kind, occurred in conn.execute(
            "SELECT s.ghost->>'id', e.type, e.occurred_at FROM event e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
            "WHERE e.tenant_id = %s AND e.occurred_at >= %s AND e.type IN ('pr.merged', 'pr.closed', 'attempt.started') AND s.ghost IS NOT NULL "
            "AND s.kind <> 'schedule'", (tenant.id, month)).fetchall():
        if not ghost:
            continue
        entry = member(ghost)
        seen(entry, occurred)
        word = {"pr.merged": "merged", "pr.closed": "closed", "attempt.started": "attempts"}[kind]
        if word != "attempts":
            entry["month"][word] += 1
        if occurred >= since:
            entry["week"][word] += 1
    for ghost, occurred in conn.execute(
            "SELECT payload->>'ghost', occurred_at FROM event WHERE tenant_id = %s AND type = 'review.verdict' AND occurred_at >= %s "
            "AND payload->>'ghost' IS NOT NULL", (tenant.id, since)).fetchall():
        entry = member(ghost)
        role(entry, "reviewer")
        entry["tiers"].add("frontier")
        entry["week"]["reviews"] += 1
        seen(entry, occurred)
    by_job = {}
    for row in _schedule_rows(conn, tenant, role=viewer_role):
        definition = row[2] or {}
        ghost = definition.get("ghost")
        if not ghost:
            continue
        by_job[row[0]] = ghost
        entry = member(ghost)
        role(entry, definition.get("ghost_role"))
        entry["schedules"].append(row[0])
        entry["tiers"].add(definition.get("model_tier") or "subscription")
        if (row[5] or {}).get("result") == "running":
            entry["now"] += 1
    if by_job:
        for job, at, result in conn.execute("SELECT schedule_id, at, result FROM schedule_run WHERE tenant_id = %s AND at >= %s AND schedule_id = ANY(%s)",
                                            (tenant.id, month, list(by_job))).fetchall():
            entry = member(by_job[job])
            seen(entry, at)
            if result in ("filed", "failed"):
                entry["month"][result] += 1
            if at >= since and result != "missed":
                entry["week"]["runs"] += 1
                entry["week"]["runs_failed"] += result == "failed"
    # Whom each ghost talks with (docs/sessions.md, "Ghost-to-ghost
    # messages"): the notes and asks between two ghosts' sessions in the
    # window, each side counted, the newest first. Metadata only, never a
    # word of a message.
    talks: dict = {}
    for frm, to, frm_kind, to_kind, count, last in conn.execute(
            "SELECT fs.ghost->>'id', ts.ghost->>'id', fs.kind, ts.kind, count(*), max(m.created_at) FROM message m "
            "JOIN session fs ON fs.tenant_id = m.tenant_id AND fs.id = m.from_session "
            "JOIN session ts ON ts.tenant_id = m.tenant_id AND ts.id = m.to_session "
            "WHERE m.tenant_id = %s AND m.created_at >= %s AND m.from_actor->>'kind' = 'ghost' AND m.state NOT IN ('refused', 'declined') "
            + ("" if owner_sees(viewer_role) else "AND fs.audience = 'members' AND ts.audience = 'members' ")
            + "GROUP BY 1, 2, 3, 4", (tenant.id, since)).fetchall():
        for me, other, other_kind, word in ((frm, to, to_kind, "sent"), (to, frm, frm_kind, "received")):
            if not me:
                continue
            row = talks.setdefault(me, {}).setdefault((other, other_kind if not other else None),
                                                      {"ghost": other, "kind": other_kind, "sent": 0, "received": 0, "last_at": None})
            row[word] += count
            if row["last_at"] is None or last > row["last_at"]:
                row["last_at"] = last
    for ghost, rows in talks.items():
        member(ghost)["talks_with"] = [{**r, "last_at": iso(r["last_at"])} for r in sorted(rows.values(), key=lambda r: r["last_at"], reverse=True)][:12]
    # Each ghost's plate in the tracker: what it is assigned and has not
    # finished. A ghost with a plate and nothing else this month is crew too.
    found = tracker.entries(conn, tenant)
    for ghost, plate in tracker.plates(tenant.slug, found, now.date()).items():
        member(ghost)["plate"] = plate
    out = []
    for entry in members.values():
        entry.setdefault("plate", {"open": 0, "started": 0, "due_soon": 0, "items": []})
        entry.setdefault("talks_with", [])
        month = entry.pop("month")
        tiers = entry.pop("tiers")
        if month["merged"] + month["closed"]:
            total = month["merged"] + month["closed"]
            entry["success_rate"] = round(month["merged"] / total, 3)
            entry["success_basis"] = f"{month['merged']} of {total} pull requests merged, last 30 days"
        elif month["filed"] + month["failed"]:
            total = month["filed"] + month["failed"]
            entry["success_rate"] = round(month["filed"] / total, 3)
            entry["success_basis"] = f"{month['filed']} of {total} runs filed, last 30 days"
        else:
            entry["success_rate"], entry["success_basis"] = None, None
        entry["cost_tier"] = max(tiers, key=lambda t: TIER_ORDER.get(t, 1)) if tiers else None
        entry["last_seen_at"] = iso(entry["last_seen_at"])
        entry["schedules"].sort()
        out.append(entry)
    out.sort(key=lambda e: ("lead" not in e["roles"], -e["now"], -(e["week"]["sessions"] + e["week"]["runs"] + e["week"]["reviews"]), -e["plate"]["open"],
                            e["ghost"]))
    return out


def crew(pool, tenants: list, now: datetime, days: int = 7) -> dict:
    """The crew, and each company's tickets on the shared "any ghost"
    account (`any_ghost`: one plate per company that has some)."""
    out, shared, lists = [], [], []
    for tenant, role in tenants:
        with pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            out.extend(_crew_one(conn, tenant, now, days, role))
            plate = tracker.pool(tenant.slug, tracker.entries(conn, tenant), now.date())
            if plate:
                shared.append(plate)
            lists.extend(tracker.lists_of(conn, tenant, now))
    return {"schema": 1, "companies": company_rows(tenants), "since": iso(now - timedelta(days=days)), "crew": out, "any_ghost": shared,
            "ticket_lists": lists}


# --------------------------------------------------------- Command Center

URGENCY = {"request": 2, "schedule_draft": 2, "feedback_change": 2, "failed_run": 2, "stuck": 1, "proposal": 0, "tracker_due": 1, "intake": 0}
MAX_NEEDS, MAX_NOW = 50, 30


def _ghost(value, fallback: str | None = None):
    if value:
        return value
    return {"id": fallback, "roster": "public", "assigned_by": None, "identity_version": None} if fallback else None


# How far back the owner's messages that wait for a plan are looked for: the
# lead's longest wait (lead.py PLAN_WAIT_MAX_SECONDS, a week) and a day.
PLAN_WAIT_DAYS = 8


def plan_waits(conn, tenant_id: str, now: datetime) -> int:
    """How many of the owner's messages wait for a plan to be back (docs/lead.md,
    "One reading is not two"): those whose newest `intake.outcome` is `kept`
    on `one-reading`. Read again later, a message has a newer outcome."""
    row = conn.execute(
        "SELECT count(*) FROM (SELECT DISTINCT ON (e.payload->>'intake_id') e.payload->>'outcome' AS outcome, e.payload->>'agreement' AS agreement "
        "FROM event e WHERE e.tenant_id = %s AND e.type = 'intake.outcome' AND e.occurred_at >= %s AND e.payload->>'intake_id' IS NOT NULL "
        "ORDER BY e.payload->>'intake_id', e.occurred_at DESC, e.seq DESC) newest WHERE newest.outcome = 'kept' AND newest.agreement = 'one-reading'",
        (tenant_id, now - timedelta(days=PLAN_WAIT_DAYS))).fetchone()
    return int(row[0]) if row else 0


def _command_one(conn, tenant, role, sub, now: datetime, days: int, request_rows, sessions_sql: str, done_limit: int) -> dict:
    slug = tenant.slug
    lead = waitwords.lead_words(slug)   # the tenant's lead in words: "VECTOR", or its business's own name (P1-7)
    needs, live, done, others, parked, gone = [], [], [], [], [], []
    # The last two ticks' carried sessions (docs/sessions.md, "Gone from the
    # feed"): a Needs-you or proposed card neither carried is gone.
    carried = keeping.carried(conn, tenant.id)
    # An owners-only job's session and runs reach owners alone (docs/schedules.md, "Owners only").
    hidden = hidden_sessions(conn, tenant.id, role)
    request_rows = [r for r in request_rows if r.get("session_id") not in hidden]
    for row in request_rows:
        due = parse_time(row.get("expires_at"))
        urgent = row.get("reserved") or (due is not None and due - now <= timedelta(hours=24))
        kind = "schedule_draft" if row.get("schedule") else "request"
        if kind == "schedule_draft" and (row.get("schedule") or {}).get("because") == "feedback":
            kind = "feedback_change"
        why_due = f", expires {iso(due)}" if due else ""
        needs.append({"company": slug, "kind": kind, "urgency": 3 if urgent else URGENCY[kind], "title": row.get("question"), "card": row.get("card"),
                      "why": f"{row.get('short_id')} needs you: {row.get('category')}{why_due}", "at": row.get("created_at"),
                      "due_at": row.get("expires_at"), "session_id": row.get("session_id"), "short_id": row.get("short_session"),
                      "ghost": row.get("ghost"), "request": row, "schedule": row.get("schedule"), "schedule_id": None,
                      # Reserved, or asked of this person by name: the two kinds that are truly theirs.
                      "names_me": bool(row.get("names_me")), "reserved": bool(row.get("reserved")),
                      "open": _route(slug, row.get("session_id"), row.get("request_id")), "held": questions.for_request(row)})
    # What is going on now: open work changed in the last 14 days. What needs a
    # person: every open session in those lanes, however long ago it last
    # changed (a stuck session gets no event while it stays stuck).
    rows = conn.execute(sessions_sql, (sub, tenant.id, now - timedelta(days=14))).fetchall()
    rows += conn.execute(NEEDS_SQL, (sub, tenant.id)).fetchall()
    rows = [r for r in rows if r[0] not in hidden]
    # Which model writes and reviews each (docs/sessions.md, "Which model").
    models = waitwords.models_of(conn, tenant.id, [r[0] for r in rows])
    # The cards an open builder is on (docs/sessions.md, "VECTOR's builders"): "A builder is on it".
    building = open_builder_cards(conn, tenant.id)
    for session_id, short, kind, title, snapshot, ghost, updated, last_seq, seen_seq, attempt_started, attempt_number, attempt_mode, purpose in rows:
        snap = snapshot or {}
        lane = snap.get("lane")
        base = {"company": slug, "session_id": session_id, "short_id": f"GS-{short}", "title": title or untitled(kind, short), "ghost": ghost,
                "schedule_id": None, "open": _route(slug, session_id),
                # For people (docs/ticket-style.md): the everyday sentence and, when
                # a person must choose, the question and the choices.
                "plain": snap.get("plain"), "ask": snap.get("ask"),
                # docs/sessions.md, "Purpose" and "Cards".
                "purpose": attention.public(purpose, lead), "card": attention.card_for_session(snap, purpose, lead),
                **({"writer": models[session_id]["writer"]} if (models.get(session_id) or {}).get("writer") else {}),
                **({"reviewer": models[session_id]["reviewer"]} if (models.get(session_id) or {}).get("reviewer") else {})}
        if lane == "not_yet" and keeping.gone(carried, session_id, updated):
            # Parked once, and its ticket left the feed a full tick ago: the
            # GitHub-anchored twin of a Plane ticket's own session (made by a
            # tick that could not read the tracker's ledger), or a ticket
            # closed since. Gone, never "Waits for" (2026-12-16: 7 of the 25
            # split cards were such twins, each its ticket's second card).
            gone.append({**base, "kind": "gone", "why": "Gone from the fleet's feed: nothing waits on anyone here", "at": iso(updated),
                         "due_at": None, "request": None, "was": lane, "waits_for": waitwords.GONE[0], "mover": waitwords.GONE[1]})
        elif lane == "not_yet":
            # The card keeper parked it (docs/sessions.md, "The card keeper"):
            # it says what it waits for, listed apart from Needs you.
            words = waitwords.not_yet(snap.get("plain"))
            parked.append({**base, "kind": "not_yet", "why": snap.get("phrase") or "Not yet", "at": iso(updated), "due_at": None, "request": None,
                           "waits_for": words[0], "mover": words[1], "held": questions.held_of(lane, snap, words[1])})
        elif lane in PERSON_LANES and keeping.gone(carried, session_id, updated):
            # Its ticket left the feed a full tick ago (closed, taken off the
            # ghosts, or moved somewhere the feed does not follow): listed
            # apart, never as waiting on anyone.
            gone.append({**base, "kind": "gone", "why": "Gone from the fleet's feed: nothing waits on anyone here", "at": iso(updated),
                         "due_at": None, "request": None, "was": lane, "waits_for": waitwords.GONE[0], "mover": waitwords.GONE[1]})
        elif lane in PERSON_LANES:
            word = "proposal" if lane == "proposed" else "stuck"
            card = {**base, "kind": word, "urgency": URGENCY[word], "why": snap.get("phrase") or ("Proposed" if word == "proposal" else "Needs you"),
                    "at": iso(updated), "due_at": None, "request": None}
            if lane == "lead" or snap.get("owner_level") is False:
                # Triage made it someone else's (docs/lead.md, "Triage"):
                # never in the owner's "Needs you" (the feed's `lead` lane, or
                # a state from before it). The lead when it moves stopped work
                # (docs/lead.md, "Moving stopped work on").
                whose = ("lead" if snap.get("triage_lane") == "lead" else "coordinator") if word == "stuck" else None
                words = waitwords.other({**card, "for": whose}, snap, lead)
                if words[1] == "builder" and session_id in building:
                    words = (waitwords.BUILDER_ON, "builder")
                others.append({**card, "for": whose, "waits_for": words[0], "mover": words[1], "held": questions.held_of(lane, snap, words[1])})
            else:
                needs.append({**card, "held": questions.held_of(lane, snap)})
        elif snap.get("next_actor") in ("ghost", "reviewer", "planner") or lane == "working":
            words = waitwords.live(snap, kind)
            live.append({**base, "kind": kind, "lane": lane, "phrase": snap.get("phrase"), "next_actor": snap.get("next_actor"), "waiting_on": snap.get("waiting_on"),
                         "waits_for": words[0], "mover": words[1], **({"held": questions.held_of(lane, snap, words[1])} if lane in questions.WAITING_LANES else {}),
                         "since": iso(attempt_started or parse_time(snap.get("updated_at")) or updated),
                         "attempt": {"number": attempt_number, "mode": attempt_mode, "started_at": iso(attempt_started)} if attempt_started else None})
    # A ghost's question nobody answered in an hour (docs/sessions.md, "A question is answered"): the coordinator's.
    for _mid, words, since, sid, short, title, ghost, asked_short, asked_title in asks.cards(conn, tenant.id):
        if sid in hidden:
            continue
        others.append({"company": slug, "session_id": sid, "short_id": f"GS-{short}", "schedule_id": None, "ghost": ghost, "open": _route(slug, sid),
                       "kind": "ghost_ask", "for": "coordinator", "title": f"A ghost's question waits: {title}"[:200],
                       "plain": f"It asked GS-{asked_short} ({asked_title}): {' '.join((words or '').split())}"[:600],
                       "why": f"Nobody answered it. A note to GS-{short} answers it", "at": iso(since), "due_at": None, "request": None,
                       "waits_for": "Waits for the coordinator to answer a ghost's question", "mover": "builder"})
    for row in _schedule_rows(conn, tenant, role=role):
        definition, last = row[2] or {}, row[5] or {}
        base = {"company": slug, "session_id": row[1], "title": definition.get("title") or row[0], "ghost": _ghost(None, definition.get("ghost")),
                "schedule_id": row[0], "open": _route(slug, row[1]), **waitwords.job_model(definition, last)}
        short = conn.execute("SELECT short_id FROM session WHERE tenant_id = %s AND id = %s", (tenant.id, row[1])).fetchone()
        base["short_id"] = f"GS-{short[0]}" if short else None
        if not row[3]:
            continue
        if last.get("result") == "failed" and last.get("for") == "system":
            # A failed run the system runs again (docs/lead.md, "The owner's lane"): nobody's card.
            live.append({**base, "kind": "schedule", "lane": "waiting", "phrase": "Failed; running again", "next_actor": "schedule",
                         "since": last.get("at"), "attempt": None, "waits_for": "Failed once: it runs again by itself", "mover": "schedule"})
        elif last.get("result") == "failed" and last.get("for") == "coordinator":
            # It keeps failing: the coordinator's, with the cause, never the owner's.
            item = {**base, "kind": "failed_run", "for": "coordinator", "title": f"{base['title']} keeps failing",
                    "why": last.get("words") or "Its runs keep failing", "at": last.get("at"), "due_at": None, "request": None,
                    "failures": last.get("failures"), "waits_for": waitwords.other({"kind": "failed_run"})[0], "mover": "doctor"}
            item["card"] = _failed_run_card(item)
            others.append(item)
        elif last.get("result") == "failed":
            needs.append({**base, "kind": "failed_run", "urgency": URGENCY["failed_run"], "title": f"{base['title']} failed",
                          "why": last.get("words") or "Its last run failed", "at": last.get("at"), "due_at": None, "request": None})
        elif last.get("result") == "running":
            live.append({**base, "kind": "schedule", "lane": "working", "phrase": "Running", "next_actor": "schedule", "since": last.get("at"),
                         "attempt": None, "waits_for": "Running now", "mover": "schedule"})
    # Done since you last looked: what finished after the person's read
    # place in each session, in the last 7 days (the last day, for a
    # service, which has no read place).
    window = now - (timedelta(days=7) if sub else timedelta(days=1))
    for session_id, seq, kind, occurred, payload, short, title, ghost, seen_seq in conn.execute(
            "SELECT e.session_id, e.seq, e.type, e.occurred_at, e.payload, s.short_id, w.title, s.ghost, rc.seen_seq FROM event e "
            "JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
            "LEFT JOIN reader_cursor rc ON rc.tenant_id = s.tenant_id AND rc.session_id = s.id AND rc.sub = %s "
            "WHERE e.tenant_id = %s AND e.type IN ('pr.merged', 'pr.closed') AND e.occurred_at >= %s AND e.seq > COALESCE(rc.seen_seq, 0) "
            "ORDER BY e.occurred_at DESC LIMIT %s", (sub, tenant.id, window, done_limit)).fetchall():
        if session_id in hidden:
            continue
        done.append({"company": slug, "kind": "merged" if kind == "pr.merged" else "closed", "title": (payload or {}).get("title") or title,
                     "project": (payload or {}).get("repo") or None,
                     "at": iso(occurred), "session_id": session_id, "short_id": f"GS-{short}", "seq": seq, "seen_seq": seen_seq if sub else None,
                     "ghost": ghost, "url": (payload or {}).get("url"), "schedule_id": None, "open": _route(slug, session_id)})
    for job, at, result, words, url, digest_url, tickets, seq, session_id, definition, short, seen_seq in conn.execute(
            "SELECT r.schedule_id, r.at, r.result, r.words, r.url, r.digest_url, r.tickets, r.seq, sc.session_id, sc.definition, s.short_id, rc.seen_seq "
            "FROM schedule_run r JOIN schedule sc ON sc.tenant_id = r.tenant_id AND sc.id = r.schedule_id "
            "JOIN session s ON s.tenant_id = sc.tenant_id AND s.id = sc.session_id "
            "LEFT JOIN reader_cursor rc ON rc.tenant_id = s.tenant_id AND rc.session_id = s.id AND rc.sub = %s "
            "WHERE r.tenant_id = %s AND r.at >= %s AND r.result IN ('filed', 'failed') AND r.seq > COALESCE(rc.seen_seq, 0) "
            "ORDER BY r.at DESC LIMIT %s", (sub, tenant.id, window, done_limit)).fetchall():
        definition = definition or {}
        if session_id in hidden or (definition.get("audience") == "owners" and not owner_sees(role)):
            continue
        word = "failed" if result == "failed" else ("finding" if definition.get("kind") == "doctor" else "digest")
        done.append({"company": slug, "kind": word, "title": definition.get("title") or job, "at": iso(at), "session_id": session_id,
                     "short_id": f"GS-{short}", "seq": seq, "seen_seq": seen_seq if sub else None, "ghost": _ghost(None, definition.get("ghost")),
                     "url": digest_url or url, "words": words, "schedule_id": job, "open": _route(slug, session_id),
                     # How many findings the run filed as tickets, as the Schedules
                     # screen says it (null when the tick did not know).
                     "tickets": tickets})
    # The person's own last rating of each finished thing (a session, or a
    # job's session), so a card shows the thumb they gave. Never on the
    # service port, never anyone else's.
    if sub and done:
        ratings = {}
        for session_id, rating, at in conn.execute(
                "SELECT DISTINCT ON (session_id) session_id, rating, created_at FROM feedback WHERE tenant_id = %s AND sub = %s AND session_id = ANY(%s) "
                "AND rating IS NOT NULL ORDER BY session_id, created_at DESC", (tenant.id, sub, [d["session_id"] for d in done])).fetchall():
            ratings[session_id] = {"rating": rating, "at": iso(at)}
        for item in done:
            item["feedback"] = ratings.get(item["session_id"])
    # The tracker: the person's open items that are due or overdue, the
    # company's proposals waiting in intake, and every open item that is theirs.
    found = tracker.entries(conn, tenant)
    names = tenant.names_of(sub)
    tz = tracker.timezone_of(tracker.projects_of(conn, tenant))
    today = now.astimezone(tracker.zone(tz)).date()
    kept = keeping.latest(conn, tenant.id, now - timedelta(days=30))
    for card in tracker.needs(slug, found, names, role if sub else None, today, tz):
        # A tracker card the keeper read (docs/sessions.md, "The card keeper"):
        # parked, its words made exact, or gone from the list while the
        # tracker catches up with a settled or handed-on item.
        verdict = kept.get(card.get("short_id") or "") if card.get("kind") == "intake" else None
        if verdict is None:
            needs.append(card)
        elif verdict["verdict"] == "not_yet":
            words = waitwords.not_yet(verdict.get("line"))
            parked.append({**card, "kind": "not_yet", "plain": verdict.get("line"), "keeper": _kept(verdict), "waits_for": words[0], "mover": words[1]})
        elif verdict["verdict"] == "owner":
            needs.append({**card, "plain": verdict.get("line"), "keeper": _kept(verdict)})
    # A tracker item parked on a line code checks every tick (another
    # ticket done, a pull request merged, a pin, a date) is no one's to
    # decide: listed apart as "Parked", never in anyone's queue (decided
    # 2026-12-01, when eleven such items were counted as the coordinator's).
    waits = keeping.waiting(conn, tenant.id, now)
    held = keeping.parked(waits)
    for card in tracker.others(slug, found):
        line = held.get(card.get("short_id") or "") if card.get("kind") == "tracker_item" else None
        if line is None:
            words = waitwords.other(card, None, lead)
            if words[1] == "builder" and card.get("short_id") in building:
                words = (waitwords.BUILDER_ON, "builder")
            others.append({**card, "waits_for": words[0], "mover": words[1]})
        else:
            words = waitwords.parked(line)
            parked.append({**card, "kind": "not_yet", "for": None, "plain": f"Parked · waits on {line}", "why": f"Parked · waits on {line}",
                           "at": card.get("at"), "due_at": card.get("due_at"), "waits_for": words[0], "mover": words[1]})
    # VECTOR's own decisions of the last two days (docs/sessions.md, "The lead answers"): each
    # says what it decided and why, and an owner can overrule it from the card, once.
    decided = []
    if role == "owner" or sub is None:
        for request_id, short, session_id, question, options, payload, occurred in conn.execute(
                "SELECT r.id, r.short_id, r.session_id, r.question, r.options, e.payload, e.occurred_at FROM event e JOIN request r "
                "ON r.tenant_id = e.tenant_id AND r.id = e.payload->>'request_id' WHERE e.tenant_id = %s AND e.type = 'request.answered' "
                "AND e.occurred_at >= %s AND e.payload->'evidence'->>'decided' = 'true' AND NOT EXISTS (SELECT 1 FROM event o "
                "WHERE o.tenant_id = e.tenant_id AND o.type = 'request.answered' AND o.payload->>'request_id' = r.id AND o.seq > e.seq) "
                "ORDER BY e.occurred_at DESC LIMIT 20", (tenant.id, now - timedelta(days=2))).fetchall():
            if session_id in hidden:
                continue
            payload = payload or {}
            card = attention.decided_card(question, options or [], payload.get("choice"), (payload.get("evidence") or {}).get("why"), lead)
            decided.append({"company": slug, "kind": "vector_decided", "title": question, "card": card, "why": card["decided"]["line"], "at": iso(occurred),
                            "session_id": session_id, "short_id": f"Q-{short}", "request_id": request_id, "waits_for": card["decided"]["line"],
                            "mover": "vector", "open": _route(slug, session_id, request_id)})
    said = tracker.next_said(conn, tenant.id)
    coming, later = tracker.next_up(slug, found, said), tracker.later_count(found, said)
    yours = tracker.yours(slug, found, names)
    choice_cards(conn, tenant, needs)
    with_project(conn, tenant.id, needs, live, done, others, parked, gone, decided)
    seen = conn.execute("SELECT adapter, last_ok_at, last_event_at FROM source_seen WHERE tenant_id = %s ORDER BY adapter", (tenant.id,)).fetchall()
    cleared = keeping.cleared(conn, tenant.id, now - timedelta(days=1)) if sub is None or role in ("owner", "member") else []
    lane = keeping.waiting_line(waits, now) if sub is None or role in ("owner", "member") else None
    if sub is None or role in ("owner", "member"):
        # Why the system starts fewer tickets of its own now (docs/lead.md, "The limits on self-starts"): the newest tick's sentence, for as long as ticks say it.
        slowed = keeping.slowed_line(conn, tenant.id, now)
        lane = " ".join(part for part in (slowed, lane) if part) or None
    return {"lane": lane, "needs": needs, "now": live, "done": done, "sources": seen, "yours": yours, "others": others, "next": coming, "later": later,
            "gone": gone, "decided": decided, "plan_waits": plan_waits(conn, tenant.id, now),
            "not_yet": parked, "cleared": [{"company": slug, **{k: (iso(v) if k == "at" else v) for k, v in item.items()},
                                            "open": _route(slug, item["session_id"])} for item in cleared]}


def open_builder_cards(conn, tenant_id: str) -> set:
    """Every card ref and card session an open builder is on (builders.py; migration 097)."""
    out = set()
    for card, session in conn.execute("SELECT card, card_session FROM builder WHERE tenant_id = %s AND ended_at IS NULL", (tenant_id,)).fetchall():
        out.add(card)
        if session:
            out.add(session)
    return out


def repos_of(conn, tenant_id: str, session_ids: list) -> dict:
    """Each session's repository: the `repo` of its newest event that names one
    (the fleet's events all carry it), {session_id: repo}."""
    ids_ = sorted({s for s in session_ids if s})
    if not ids_:
        return {}
    return dict(conn.execute(
        "SELECT DISTINCT ON (session_id) session_id, payload->>'repo' FROM event WHERE tenant_id = %s AND session_id = ANY(%s) "
        "AND COALESCE(payload->>'repo', '') <> '' ORDER BY session_id, seq DESC", (tenant_id, ids_)).fetchall())


def with_project(conn, tenant_id: str, *lists) -> None:
    """Every Command Center row says where it belongs (`project`): a tracker
    card its tracker project (as the tracker keeps it), any other row the
    repository of its session's work, else None (a job's own run, which
    belongs to no one project). A row that already says it keeps its own."""
    rows = [row for rows in lists for row in rows]
    repos = repos_of(conn, tenant_id, [row.get("session_id") for row in rows if not row.get("project")])
    for row in rows:
        if not row.get("project"):
            row["project"] = repos.get(row.get("session_id"))


def _kept(verdict: dict) -> dict:
    return {"verdict": verdict["verdict"], "by": verdict.get("by"), "line": verdict.get("line"), "at": iso(verdict.get("at"))}


# The choices a card offers that the store has a route for (docs/sessions.md,
# "Choices"), the same words every surface draws, and what came of the last.
CHOICE_WORDS = {
    "accept": ("Accept", "It goes to the backlog, where a ghost or a person picks it up."),
    "decline": ("Decline", "It is cancelled, with your reason if you give one; the proposal stays readable."),
    "run_again": ("Run it again", "The job runs once more now."),
    "pause_job": ("Pause the job", "It won't run again until you resume it."),
    "resume_job": ("Resume the job", "It runs on its schedule again."),
}


def _ask(question: str, kinds) -> dict:
    return {"question": question, "choices": [{"id": k, "label": CHOICE_WORDS[k][0], "does": CHOICE_WORDS[k][1], "kind": k} for k in kinds]}


def _failed_run_card(item: dict) -> dict:
    why_you = ("The coordinator looks into repeated failures." if item.get("for") == "coordinator"
               else "You can run the job again or pause it.")
    return {"what": item["title"], "why_you": why_you, "checked": item["why"], "pick": None,
            "choices": (item.get("ask") or {}).get("choices", [])}


def choice_cards(conn, tenant, needs: list) -> None:
    """A proposal in intake offers accept and decline, a failed job offers
    run it again and pause it; each card that had a choice made carries its
    latest `outcome` {state, line, at} ("Your choice is in" until the tick
    answers: state `queued`)."""
    for card in needs:
        if card.get("kind") == "intake" and not card.get("ask"):
            card["ask"] = _ask("Accept this proposal?", ("accept", "decline"))
        if card.get("kind") == "intake" and isinstance(card.get("card"), dict) and card.get("ask"):
            # The card's choices are the ones its `ask` offers (docs/sessions.md, "Cards").
            card["card"] = {**card["card"], "choices": card["ask"]["choices"]}
        elif card.get("kind") == "failed_run":
            if not card.get("ask"):
                card["ask"] = _ask("What should happen with this job?", ("run_again", "pause_job"))
            card["card"] = _failed_run_card(card)
    targets = {card.get("short_id") if card.get("kind") == "intake" else card.get("schedule_id") for card in needs if card.get("kind") in ("intake", "failed_run")}
    targets.discard(None)
    if not targets:
        return
    latest = {row[0]: {"state": row[1], "line": row[2], "at": iso(row[3])} for row in conn.execute(
        "SELECT DISTINCT ON (target) target, state, line, updated_at FROM choice WHERE tenant_id = %s AND target = ANY(%s) "
        "ORDER BY target, created_at DESC", (tenant.id, sorted(targets))).fetchall()}
    for card in needs:
        target = card.get("short_id") if card.get("kind") == "intake" else card.get("schedule_id") if card.get("kind") == "failed_run" else None
        if target in latest:
            card["outcome"] = latest[target]


_SESSION_COLUMNS_SQL = (
    "SELECT s.id, s.short_id, s.kind, w.title, s.snapshot, s.ghost, s.updated_at, s.last_seq, rc.seen_seq, a.started_at, a.number, a.mode, s.purpose "
    "FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
    "LEFT JOIN reader_cursor rc ON rc.tenant_id = s.tenant_id AND rc.session_id = s.id AND rc.sub = %s "
    "LEFT JOIN LATERAL (SELECT started_at, mode, (SELECT count(*) FROM attempt b WHERE b.tenant_id = s.tenant_id AND b.session_id = s.id "
    "AND b.created_at <= x.created_at) AS number FROM attempt x WHERE x.tenant_id = s.tenant_id AND x.session_id = s.id AND x.ended_at IS NULL "
    "ORDER BY x.created_at DESC LIMIT 1) a ON true "
    "WHERE s.tenant_id = %s AND s.closed_at IS NULL AND s.kind IN ('fleet_task', 'review', 'machine_job', 'interactive') "
)
# The lanes where a person must act (docs/sessions.md, "Command Center"):
# the owner's, and `lead`, a stop triage made VECTOR's or the coordinator's
# (listed under `others`, never under Needs you).
PERSON_LANES = ("needs_you", "lead", "proposed")
# Open work changed in the last 14 days that is not waiting on a person: `now`.
SESSIONS_SQL = (
    _SESSION_COLUMNS_SQL + "AND s.updated_at >= %s AND COALESCE(s.snapshot->>'lane', '') NOT IN ('needs_you', 'lead', 'proposed', 'not_yet') "
    "ORDER BY s.updated_at DESC LIMIT 200"
)
# Open work waiting on a person: every one, however old, oldest first.
NEEDS_SQL = (
    _SESSION_COLUMNS_SQL + "AND s.snapshot->>'lane' IN ('needs_you', 'lead', 'proposed', 'not_yet') ORDER BY s.updated_at, s.id"
)


def command(pool, tenants: list, sub: str | None, now: datetime, days: int, done_limit: int, requests_of, stale_after: dict) -> dict:
    """The Command Center: what needs the person, what is going on now,
    what is coming up and what was done since they last looked, across
    `tenants` ([(Tenant, role)]). `requests_of(tenant, role)` gives the
    open requests the person may answer, as the requests route has them."""
    needs, live, done, sources, yours, others, coming, later = [], [], [], {}, [], [], [], 0
    parked, cleared, lanes, gone, decided, findings, waits = [], [], [], [], [], {}, []
    for tenant, role in tenants:
        request_rows = requests_of(tenant, role)
        with pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            part = _command_one(conn, tenant, role, sub, now, days, request_rows, SESSIONS_SQL, done_limit)
        needs.extend(part["needs"])
        live.extend(part["now"])
        done.extend(part["done"])
        yours.extend(part["yours"])
        others.extend(part["others"])
        coming.extend(part["next"])
        later += part["later"]
        parked.extend(part["not_yet"])
        gone.extend(part["gone"])
        decided.extend(part["decided"])
        cleared.extend(part["cleared"])
        waits.append({"company": tenant.slug, "count": part["plan_waits"]})
        if part.get("lane"):
            lanes.append(f"{tenant.slug}: {part['lane']}" if len(tenants) > 1 else part["lane"])
        sources[tenant.slug] = [{"adapter": a, "last_ok_at": iso(ok), "last_event_at": iso(ev),
                                 "stale_after": iso(ok + timedelta(seconds=stale_after[a])) if stale_after.get(a) else None} for a, ok, ev in part["sources"]]
        findings[tenant.slug] = findings_feed(part["sources"], now, stale_after.get(FINDINGS_ADAPTER))
    ahead = calendar(pool, tenants, now, now + timedelta(days=days), now, kinds=("run", "deadline", "due", "cycle_end", "call", "meeting"), limit=MAX_CALENDAR_ITEMS,
                     sub=sub)
    upcoming = ahead["items"]
    # Most urgent first; then the soonest due; then the newest (two stable sorts).
    needs.sort(key=lambda n: n["at"] or "", reverse=True)
    needs.sort(key=lambda n: (-n["urgency"], n["due_at"] is None, n["due_at"] or ""))
    live.sort(key=lambda n: n["since"] or "", reverse=True)
    done.sort(key=lambda d: d["at"] or "", reverse=True)
    yours.sort(key=lambda c: (c["due"] is None, c["due"] or "", c["company"], c["ref"] or ""))
    tomorrow = now + timedelta(days=1)
    return {
        "schema": 1, "generated_at": iso(now), "companies": company_rows(tenants),
        "needs_you": needs[:MAX_NEEDS], "now": live[:MAX_NOW], "upcoming": upcoming[:50], "done": done[:done_limit], "yours": yours[:tracker.MAX_YOURS],
        # What waits on the coordinator or the lead (triage), never in Needs you.
        "others": others[:MAX_NEEDS],
        # The cards the card keeper parked: each says what it waits for
        # (docs/sessions.md, "The card keeper"), never in Needs you.
        "not_yet": sorted(parked, key=lambda n: n["at"] or "", reverse=True)[:MAX_NEEDS],
        # Cards whose ticket left the fleet's feed a full tick ago (docs/sessions.md,
        # "Gone from the feed"): nobody's to decide, listed apart.
        "gone": sorted(gone, key=lambda n: n["at"] or "", reverse=True)[:MAX_NEEDS],
        # What VECTOR decided itself in the last two days, each overrulable once by an owner
        # (docs/sessions.md, "The lead answers"): never in Needs you.
        "decided": sorted(decided, key=lambda n: n["at"] or "", reverse=True)[:MAX_NEEDS],
        # What it took off the owner's list in the last day, and the one line
        # that says so ("3 cards cleared for you: ...").
        "cleared": sorted(cleared, key=lambda c: c["at"] or "", reverse=True)[:MAX_NEEDS],
        "cleared_line": keeping.digest_line(sorted(cleared, key=lambda c: c["at"] or "", reverse=True)),
        # The day's line on what waits on the coordinator's lane, and what the
        # system handed back or closed by itself (docs/lead.md, "What a ticket
        # waits on"), each company's.
        "waiting_line": " ".join(lanes) or None,
        # The owner's messages the lead keeps until a plan is back, each company's: their decision would have rested on one
        # reading (docs/lead.md, "One reading is not two"), and they are read again by themselves then.
        "waits_for_plan": waits,
        # What starts next by itself (the lead's grooming found it ready; it
        # waits for a free place), and how many items wait in no one's lane.
        "next": coming[:MAX_NEEDS],
        "counts": {"needs_you": len(needs), "now": len(live), "upcoming_today": sum(1 for u in upcoming if parse_time(u["at"]) < tomorrow), "done": len(done),
                   "yours": len(yours), "others": len(others), "next": len(coming), "later": later, "not_yet": len(parked), "cleared": len(cleared),
                   "gone": len(gone), "decided": len(decided), "waits_for_plan": sum(w["count"] for w in waits)},
        "sources": sources,
        # Whether each company's scheduler findings feed reaches the store at
        # all (docs/sessions.md, "Command Center"): with none, `done` holds no
        # job's findings because nothing was heard, and clients get an
        # explicit "Findings feed unavailable" line.
        "findings": findings,
        # How old each project's ticket list is (docs/sessions.md, "The tracker"): a screen says so once it is `stale`.
        "ticket_lists": ahead["ticket_lists"],
        # Cards waiting on the same person for the same decision, one group each with its count
        # (docs/sessions.md, "The question a card asks"); the cards above stay as they are.
        "held_groups": questions.groups(needs[:MAX_NEEDS] + others[:MAX_NEEDS] + parked[:MAX_NEEDS] + live[:MAX_NOW]),
        # Every open card counted by who moves it next and what it waits for, over the whole
        # lists, not the 50 shown: on 2026-12-16 `others` held 50 cards of which 17 were the
        # builders', while 113 tracker items waited on the coordinator's lane.
        "held_counts": held_counts({"now": live, "others": others, "not_yet": parked, "gone": gone}),
    }


# The scheduler's findings feed is the tick's job catalog (`schedule.changed`
# events, adapter `catalog`): a job's runs, and the findings each filed, reach
# the Command Center's `done` only through it (control#4459).
FINDINGS_ADAPTER = "catalog"
FINDINGS_UNAVAILABLE = "Findings feed unavailable"


def findings_feed(seen, now: datetime, stale_seconds: int | None) -> dict:
    """The findings feed's state for one company, from its `source_seen` rows
    (adapter, last_ok_at, last_event_at): `unavailable` when the catalog was
    never heard, `stale` when it was
    last heard longer ago than its stale line, else `live`. The first two
    carry `line` "Findings feed unavailable"; `live` carries none."""
    last_ok = next((ok for adapter, ok, _event in seen if adapter == FINDINGS_ADAPTER), None)
    if last_ok is None:
        state = "unavailable"
    elif stale_seconds and last_ok + timedelta(seconds=stale_seconds) < now:
        state = "stale"
    else:
        state = "live"
    return {"state": state, "line": None if state == "live" else FINDINGS_UNAVAILABLE, "last_ok_at": iso(last_ok)}


def held_counts(sections: dict) -> list:
    """`{company, section, mover, waits_for, count, oldest}` for every card of
    each section (its whole list, before any cut), the largest first.
    `oldest`: the longest-waiting card's time, when it is working its own
    `since`, else its last change (a held card gets no event while it waits),
    for the desktop's Station Rings; left out when no card says."""
    counts: dict = {}
    oldest: dict = {}
    for section, cards in sections.items():
        for card in cards or []:
            if not isinstance(card, dict):
                continue
            key = (card.get("company"), section, card.get("mover") or "unknown", card.get("waits_for") or card.get("plain") or "")
            counts[key] = counts.get(key, 0) + 1
            at = card.get("since") or card.get("at")
            if isinstance(at, str) and at and (key not in oldest or at < oldest[key]):
                oldest[key] = at
    return [{"company": c, "section": sec, "mover": m, "waits_for": w, "count": n, **({"oldest": oldest[(c, sec, m, w)]} if (c, sec, m, w) in oldest else {})}
            for (c, sec, m, w), n in sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))]


def tracker_view(pool, tenants: list, sub: str | None, assignee: str | None, open_only: bool) -> dict:
    """`GET /v1/tracker`: each company's tracker as the store holds it, side
    by side (each under its own row-level security): items, cycles and
    modules with their progress and grouped items, and each project's last pass. The roadmap
    read for VECTOR and the screens. `assignee` `me` needs a person."""
    out = {"items": [], "cycles": [], "modules": [], "projects": [], "module_groups": []}
    for tenant, _role in tenants:
        with pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            part = tracker.tracker(tenant.slug, tracker.entries(conn, tenant), tracker.projects_of(conn, tenant), tenant.names_of(sub), assignee, open_only)
        for key in out:
            out[key].extend(part[key])
    return {"schema": 1, "companies": company_rows(tenants), **out}


def counts_only(answer: dict) -> dict:
    """`GET /v1/command?view=counts`: what the bar and Peek show, without the
    lists: the counts, each company's, and the most urgent item (its
    title, company, kind, urgency, due time and route)."""
    by_company = {c["slug"]: {"needs_you": 0, "urgent": 0, "now": 0, "done": 0} for c in answer["companies"]}
    for item in answer["needs_you"]:
        entry = by_company.get(item["company"])
        if entry is not None:
            entry["needs_you"] += 1
            entry["urgent"] += item["urgency"] >= 3
    for key, items in (("now", answer["now"]), ("done", answer["done"])):
        for item in items:
            if item["company"] in by_company:
                by_company[item["company"]][key] += 1
    top = answer["needs_you"][0] if answer["needs_you"] else None
    return {"schema": 1, "generated_at": answer["generated_at"], "companies": answer["companies"], "counts": answer["counts"],
            "by_company": by_company, "top": {k: top.get(k) for k in ("company", "kind", "urgency", "title", "due_at", "short_id", "open")} if top else None,
            "sources": answer["sources"], "ticket_lists": answer["ticket_lists"]}
