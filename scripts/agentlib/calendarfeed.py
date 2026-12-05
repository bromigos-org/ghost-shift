"""The business's own calendar for the session store (docs/sessions.md,
"The business's calendar"; docs/google.md, "On the surfaces").

The account broker answers the events of the Google calendars a business
marked shareable (`POST /v1/google/calendar`, by the tick's identity: id,
start, end, all-day, title, and `call` when the event has a Meet link, else
`event`). Every tick turns them into one `calendar.synced` event in the
company's standing calendar session (anchor `calendar:google`, adapter
`calendar`); the store writes it only when the list changed. Times go in
UTC; an all-day event starts at midnight in the business's time zone.

A display, like the tracker's index: it decides nothing, and the planner,
policy.py and start_check.py never import it (tests/test_sessions_boundary.py).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import sessionids, sessions

__all__ = ["ADAPTER", "ANCHOR", "events_of"]

ADAPTER = "calendar"
ANCHOR = "calendar:google"
MAX_EVENTS = 200
_ID = re.compile(r"[A-Za-z0-9_]{5,200}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _utc(value, zone) -> str | None:
    """An RFC 3339 time (or a date, at midnight in `zone`) in UTC, or None."""
    if not isinstance(value, str):
        return None
    try:
        if _DATE.fullmatch(value):
            moment = datetime.fromisoformat(value).replace(tzinfo=zone)
        else:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def events_of(tenant: str, answer: dict, word: str, now) -> list:
    """The one `calendar.synced` event of the broker's answer, for the
    store's `tenant`; [] for an answer of another shape. Anything malformed
    in it is left out."""
    if not isinstance(answer, dict) or answer.get("schema") != 1 or not isinstance(answer.get("events"), list):
        return []
    name = answer.get("time_zone") if isinstance(answer.get("time_zone"), str) else "UTC"
    try:
        zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        name, zone = "UTC", ZoneInfo("UTC")
    out, seen = [], set()
    for entry in answer["events"]:
        if not isinstance(entry, dict) or not _ID.fullmatch(str(entry.get("id") or "")) or entry["id"] in seen:
            continue
        start, end = _utc(entry.get("start"), zone), _utc(entry.get("end"), zone)
        if start is None or end is None or end < start:
            continue
        seen.add(entry["id"])
        out.append({"id": entry["id"], "start": start, "end": end, "all_day": entry.get("all_day") is True,
                    "title": sessions.line(entry.get("title"), 120) or "(no title)", "kind": "call" if entry.get("kind") == "call" else "meeting"})
        if len(out) >= MAX_EVENTS:
            break
    session = {"anchor": ANCHOR, "id": sessionids.session_id(sessionids.tenant_id(tenant), ANCHOR), "kind": "calendar", "title": "Calendar",
               "origin": "calendar"}
    payload = {"pass": word, "timezone": name, "events": sorted(out, key=lambda e: (e["start"], e["id"]))}
    return [sessions._event("calendar.synced", session, now, ("planner", "tick"), ADAPTER, f"calendar/google/{word}"[:56], payload)]
