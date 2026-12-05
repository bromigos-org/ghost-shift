"""The business's own calendar on the store's calendar (docs/sessions.md,
"The business's calendar"; docs/google.md, "On the surfaces").

The tick asks the account broker for the events of the Google calendars a
business marked shareable (`POST /v1/google/calendar`: time, title, and
`call` when the event has a Meet link) and sends them every tick as one
`calendar.synced` event in the company's standing calendar session (anchor
`calendar:google`, kind `calendar`, adapter `calendar`). The store keeps the
latest list (`calendar_feed`, migration 012) and the calendar read shows
each as a `call` or a `meeting` item, so every screen can say "Founders
call, 13:00" and the founders' brief can time itself to it.

Never an attendee, a description, a link or a private event: the broker
sends none, and the payload allowlist holds no field for them. No decision
reads it. Standard library only (psycopg is the caller's).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

TYPES = ("calendar.synced",)
ANCHOR = "calendar:google"
KINDS = ("call", "meeting")
MAX_EVENTS = 200
_KEY = re.compile(r"calendar/google/[0-9A-Z-]{1,40}")
_ID = re.compile(r"[A-Za-z0-9_]{5,200}")


def _time(value):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def check_payload(kind: str, payload: dict, anchor: str, key: str) -> str:
    """'' when the event is the calendar's own shape, else the reason word."""
    if kind not in TYPES or anchor != ANCHOR:
        return "calendar_events_need_the_calendar_anchor"
    if not _KEY.fullmatch(key or ""):
        return "calendar_key_not_valid"
    events = payload.get("events") or []
    seen = set()
    for entry in events:
        start, end = _time(entry.get("start")), _time(entry.get("end"))
        if not _ID.fullmatch(entry.get("id") or "") or start is None or end is None or end < start or entry.get("kind") not in KINDS:
            return "calendar_event_not_valid"
        if entry["id"] in seen:
            return "calendar_event_twice"
        seen.add(entry["id"])
    return ""


def digest(payload: dict) -> str:
    record = {"timezone": payload.get("timezone"), "events": sorted(payload.get("events") or [], key=lambda e: (e.get("start") or "", e.get("id") or ""))}
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def unchanged(conn, tenant_id: str, payload: dict) -> bool:
    """The list the store already holds, whatever the pass: not written again."""
    row = conn.execute("SELECT digest FROM calendar_feed WHERE tenant_id = %s", (tenant_id,)).fetchone()
    return row is not None and row[0] == digest(payload)


def apply(conn, tenant_id: str, session_id: str, seq: int, payload: dict, now: datetime, jsonb) -> dict:
    events = sorted(payload.get("events") or [], key=lambda e: (e["start"], e["id"]))
    conn.execute("INSERT INTO calendar_feed (tenant_id, session_id, events, timezone, digest, seq, pass, synced_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                 "ON CONFLICT (tenant_id) DO UPDATE SET session_id = EXCLUDED.session_id, events = EXCLUDED.events, timezone = EXCLUDED.timezone, "
                 "digest = EXCLUDED.digest, seq = EXCLUDED.seq, pass = EXCLUDED.pass, synced_at = EXCLUDED.synced_at",
                 (tenant_id, session_id, jsonb(events), payload.get("timezone"), digest(payload), seq, payload.get("pass"), now))
    return dict(payload, events=events)


def calendar_items(conn, tenant, start: datetime, end: datetime, kinds) -> list:
    """The held events whose time falls in [start, end), as calendar items:
    kind `call` (it has a Meet link) or `meeting`."""
    wanted = [k for k in kinds if k in KINDS]
    if not wanted:
        return []
    row = conn.execute("SELECT events, session_id, synced_at FROM calendar_feed WHERE tenant_id = %s", (tenant.id,)).fetchone()
    if row is None:
        return []
    items = []
    for entry in row[0] or []:
        at, until = _time(entry.get("start")), _time(entry.get("end"))
        if at is None or entry.get("kind") not in wanted or not (start <= at < end):
            continue
        items.append({"company": tenant.slug, "kind": entry["kind"], "at": _iso(at), "end": _iso(until), "all_day": entry.get("all_day") is True,
                      "title": entry.get("title") or "", "state": "planned", "schedule_id": None, "session_id": row[1], "event_id": entry["id"],
                      "synced_at": _iso(row[2])})
    return items


def _iso(moment):
    return moment.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None
