"""The hub's summary: a short, fixed-format overview of the hub's data
(ticket 3017, part 3 of ticket 2361).

The hub's live sources and its weekday morning refresh (parts 1 and 2) are
not on main yet, so this module only turns hub data that is already read
into words; nothing here fetches anything. Its input is one JSON object:

    {"refreshed_at": "2026-12-17T14:00:00Z",
     "sources": [{"name": "Plane", "kind": "tickets", "status": "ok",
                  "fetched_at": "2026-12-17T13:58:00Z",
                  "items": [{"title": "...", "state": "open"}]},
                 {"name": "GitHub", "kind": "pull_requests", "status": "failed",
                  "error": "timeout", "items": []}]}

- `status` is `ok` or `failed` (a failed source carries `error`, a short
  reason code, and no items);
- an item's `state` is `open`, `done` or `blocked`;
- source names are unique.

Anything else is refused with `HubDataError` naming the field: a summary of
data the refresh got wrong would read as if all were well. A source fetched
more than `stale_after` before `now` is called stale. Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

__all__ = ["summarise", "HubDataError", "STATES", "STATUSES", "MAX_TITLE"]

STATES = ("open", "done", "blocked")
STATUSES = ("ok", "failed")
MAX_TITLE = 80
STALE_AFTER = timedelta(hours=24)
# The one time format the hub data uses: date, a literal T, time to the
# second (fraction optional), then Z or an offset. fromisoformat accepts
# other separators and normalizes out-of-range offset minutes.
_TIME_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?"
    r"(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?",
    re.ASCII,
)


class HubDataError(ValueError):
    """The hub data does not have the shape this module reads."""


def _when(value, field: str) -> datetime:
    if not isinstance(value, str):
        raise HubDataError(f"{field}: expected an ISO 8601 time, got {type(value).__name__}")
    if not _TIME_RE.fullmatch(value):
        raise HubDataError(f"{field}: not an ISO 8601 time: {value!r}")
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise HubDataError(f"{field}: not an ISO 8601 time: {value!r}") from error
    if when.tzinfo is None:
        raise HubDataError(f"{field}: the time has no zone: {value!r}")
    try:
        return when.astimezone(timezone.utc)
    except OverflowError as error:
        raise HubDataError(f"{field}: out of range in UTC: {value!r}") from error


def _text(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise HubDataError(f"{field}: expected non-empty text")
    return " ".join(value.split())


def _short(text: str) -> str:
    return text if len(text) <= MAX_TITLE else text[:MAX_TITLE - 1].rstrip() + "…"


def _counts(counts: dict) -> str:
    total = sum(counts.values())
    shown = ", ".join(f"{counts[s]} {s}" for s in STATES if counts[s])
    noun = "item" if total == 1 else "items"
    return f"{total} {noun}" + (f": {shown}" if shown else "")


def _source(raw, index: int) -> dict:
    where = f"sources[{index}]"
    if not isinstance(raw, dict):
        raise HubDataError(f"{where}: expected an object")
    name = _text(raw.get("name"), f"{where}.name")
    kind = _text(raw.get("kind"), f"{where}.kind")
    status = raw.get("status")
    if status not in STATUSES:
        raise HubDataError(f"{where}.status: expected one of {', '.join(STATUSES)}, got {status!r}")
    items = raw.get("items")
    if not isinstance(items, list):
        raise HubDataError(f"{where}.items: expected a list")
    source = {"name": name, "kind": kind, "status": status, "items": [], "fetched_at": None, "error": None}
    if status == "failed":
        source["error"] = _text(raw.get("error"), f"{where}.error")
        if items:
            raise HubDataError(f"{where}.items: a failed source carries no items")
        return source
    source["fetched_at"] = _when(raw.get("fetched_at"), f"{where}.fetched_at")
    for number, item in enumerate(items):
        at = f"{where}.items[{number}]"
        if not isinstance(item, dict):
            raise HubDataError(f"{at}: expected an object")
        state = item.get("state")
        if state not in STATES:
            raise HubDataError(f"{at}.state: expected one of {', '.join(STATES)}, got {state!r}")
        source["items"].append({"title": _text(item.get("title"), f"{at}.title"), "state": state})
    return source


def summarise(hub, now: datetime | None = None, stale_after: timedelta = STALE_AFTER) -> str:
    """The hub's summary as plain text lines: a header with the refresh
    time, one overall line, one line per source, then the blocked items.
    `now` (aware) turns on the stale mark; without it nothing is stale."""
    if not isinstance(hub, dict):
        raise HubDataError("hub: expected an object")
    refreshed = _when(hub.get("refreshed_at"), "refreshed_at")
    raw_sources = hub.get("sources")
    if not isinstance(raw_sources, list) or not raw_sources:
        raise HubDataError("sources: expected a non-empty list")
    sources = [_source(raw, index) for index, raw in enumerate(raw_sources)]
    names = [s["name"] for s in sources]
    for name in names:
        if names.count(name) > 1:
            raise HubDataError(f"sources: the name {name!r} is used twice")
    if now is not None and now.tzinfo is None:
        raise HubDataError("now: the time has no zone")

    totals = {s: 0 for s in STATES}
    lines, blocked = [], []
    failed = stale = 0
    for source in sources:
        head = f"- {source['name']} ({source['kind']}): "
        if source["status"] == "failed":
            failed += 1
            lines.append(head + f"failed ({source['error']})")
            continue
        counts = {s: 0 for s in STATES}
        for item in source["items"]:
            counts[item["state"]] += 1
            totals[item["state"]] += 1
            if item["state"] == "blocked":
                blocked.append(f"- {source['name']}: {_short(item['title'])}")
        line = head + _counts(counts)
        if now is not None and now - source["fetched_at"] > stale_after:
            stale += 1
            line += f" (stale since {source['fetched_at']:%Y-%m-%d %H:%M} UTC)"
        lines.append(line)

    health = [f"{len(sources) - failed} ok"]
    if failed:
        health.append(f"{failed} failed")
    if stale:
        health.append(f"{stale} stale")
    noun = "source" if len(sources) == 1 else "sources"
    out = [f"Hub summary, refreshed {refreshed:%Y-%m-%d %H:%M} UTC",
           f"{len(sources)} {noun}: {', '.join(health)}. {_counts(totals)}.", ""]
    out += lines
    if blocked:
        out += ["", "Blocked:"] + blocked
    return "\n".join(out) + "\n"
