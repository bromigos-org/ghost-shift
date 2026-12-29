"""What shipped since the founders' last call, as a page reads it
(docs/pages.md, "Sources": `store.shipped`; docs/meetings.md, "Before the
call").

The founders' call opens on what moved since the call before it: the
tracker's items that closed since then, and among them those whose state
says they are live and verified. The store answers it from its own tracker
projection (sessions/tracker.py) and its call sessions (`call:<date>`,
sessions/calls.py), for one company, when a page is read: nothing is asked
of the tracker here, and nothing is written.

- **Since when.** `since: last_call` (the default): the newest call before
  today in the company's time zone, by its call session; without one, the
  last 7 days, and the answer says so (`since_why`). `7d` and `14d` are
  plain windows.
- **When an item closed.** The projection keeps when its record last
  changed (`tracker_entry.updated_at`): for an item in a completed group,
  that is when the store saw it close (or a later change to it). A
  cancelled item is not shipped.
- **Live and verified.** A completed item whose state's name says so
  (`Live`, `Verified`, `Live and verified`): the tracker's own word that it
  runs and was checked, never a guess from a merge.
- **By feature.** Each item's first module's name (a Plane module is a
  feature), else its project.

Metadata only, as the tracker's own sources: a reference, a title, a state,
an address. Standard library only (psycopg is the caller's).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = ["WINDOWS", "LIVE_STATES", "answer", "previous_call", "is_live"]

WINDOWS = ("last_call", "7d", "14d")
FALLBACK_DAYS = 7
LIVE_STATES = frozenset({"live", "verified", "live and verified", "live & verified"})
MAX_ROWS = 60
_CALL_ANCHOR = re.compile(r"call:(20[0-9]{2}-[0-9]{2}-[0-9]{2})")


def _iso(moment) -> str | None:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(moment, datetime) else None


def _https(value) -> str | None:
    return value if isinstance(value, str) and value.startswith("https://") and len(value) <= 500 else None


def _zone(name: str | None):
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def is_live(item: dict) -> bool:
    """A completed item whose state's name says it is live and verified."""
    return item.get("group") == "completed" and str(item.get("state") or "").strip().casefold() in LIVE_STATES


def previous_call(conn, tenant_id: str, today: str) -> str | None:
    """The newest founders' call before `today` (YYYY-MM-DD), by its call
    session, or None."""
    row = conn.execute("SELECT max(substring(anchor FROM 6)) FROM session WHERE tenant_id = %s AND anchor ~ '^call:20[0-9]{2}-[0-9]{2}-[0-9]{2}$' "
                       "AND substring(anchor FROM 6) < %s", (tenant_id, today)).fetchone()
    found = row[0] if row else None
    return found if isinstance(found, str) and _CALL_ANCHOR.fullmatch("call:" + found) else None


def answer(conn, tenant, window: str, now: datetime, zone_name: str | None, hidden=frozenset()) -> dict:
    """`store.shipped` for one company (the caller set the tenant on the
    connection): {since, since_why, previous_call, closed, closed_count,
    live, live_count, features, moments}."""
    zone = _zone(zone_name)
    today = now.astimezone(zone).date()
    called = None
    if window == "last_call":
        called = previous_call(conn, tenant.id, today.isoformat())
    if called:
        start = datetime.fromisoformat(called).replace(tzinfo=zone)
        why = f"since the call of {called}"
    else:
        days = {"7d": 7, "14d": 14}.get(window, FALLBACK_DAYS)
        start = datetime.combine(today - timedelta(days=days), datetime.min.time(), zone)
        why = (f"the last {days} days" if window != "last_call" else f"the last {days} days: no earlier call is on record")
    modules = {}
    rows = conn.execute("SELECT what, native_id, record, session_id, updated_at FROM tracker_entry WHERE tenant_id = %s AND removed_at IS NULL "
                        "AND (what = 'module' OR (what = 'item' AND record->>'group' = 'completed' AND updated_at >= %s))",
                        (tenant.id, start)).fetchall()
    items = []
    for what, native, record, session_id, updated in rows:
        record = record or {}
        if what == "module":
            name = record.get("name")
            if isinstance(name, str) and name.strip():
                modules[native] = name.strip()[:80]
            continue
        if session_id in hidden:
            continue
        items.append((record, session_id, updated))
    closed, features = [], {}
    for record, session_id, updated in sorted(items, key=lambda r: r[2], reverse=True):
        names = [modules[m] for m in record.get("modules") or [] if m in modules]
        feature = names[0] if names else (record.get("project") or "Other")
        live = is_live(record)
        ref = record.get("ref") if isinstance(record.get("ref"), str) else None
        title = str(record.get("title") or ref or "")[:200]
        closed.append({"ref": ref, "title": title, "state": record.get("state"), "feature": feature, "live": live, "at": _iso(updated),
                       "link": _https(record.get("url")) or (f"/c/{tenant.slug}/s/{session_id}" if session_id else None),
                       "detail": f"{feature} · {record.get('state') or 'done'}"})
        entry = features.setdefault(feature, {"key": feature, "count": 0, "live": 0})
        entry["count"] += 1
        entry["live"] += 1 if live else 0
    live_items = [c for c in closed if c["live"]]
    moments = [{"at": c["at"], "title": (f"{c['ref']} {c['title']}" if c["ref"] and c["ref"] not in c["title"] else c["title"])[:120],
                "detail": ("Live and verified · " if c["live"] else "Closed · ") + c["feature"], "link": c["link"]} for c in closed if c["at"]]
    return {"since": start.date().isoformat(), "since_why": why, "previous_call": called, "window": window,
            "closed": closed[:MAX_ROWS], "closed_count": len(closed), "live": live_items[:MAX_ROWS], "live_count": len(live_items),
            "features": sorted(features.values(), key=lambda f: (-f["count"], f["key"]))[:MAX_ROWS], "moments": moments[:MAX_ROWS]}
