"""What a Claude Code run says about its account's subscription usage.

Run with `--output-format stream-json --verbose`, the pinned CLI prints one
JSON message per line, and among them, whenever the account's usage changes,
a `rate_limit_event`:

    {"type": "rate_limit_event", "rate_limit_info": {
        "status": "allowed" | "allowed_warning" | "rejected",
        "resetsAt": <unix seconds>, "rateLimitType": "seven_day", "utilization": 0.62,
        "unifiedWindows": {"five_hour": {"utilization": 0.31, "resetsAt": ..., "status": "allowed"},
                           "seven_day": {"utilization": 0.62, "resetsAt": ..., "status": "allowed_warning"}}}}

`utilization` is the fraction of a window used (usually 0 to 1; above 1 when
usage runs past a window's cap). Seen on 2026-11-28 with a setup-token, and
in the CLI's own schema (2.1.332).

Two sides use this module, and they trust different things:

  * the model's job (`summary`, `rejected_reset`, `reset_from_text`) reads
    the CLI's output and writes what it found into its small report file;
  * the trusted jobs (`checked`, `checked_reset`) read that file as the
    untrusted data it is: exact keys, known window names, numbers in range,
    times not too far ahead. Anything else is dropped, never repaired.

The reset time of a limit message ("You've hit your limit · resets 3pm
(America/Los_Angeles)", "resets Feb 8 at 10am") is read the way Marcus
Vorwaller's nightshift reads Claude's /usage screen (`parseClaudeResetTimes`,
`parseWeeklyResetTime`; MIT, THIRD_PARTY_NOTICES.md).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

__all__ = ["WINDOWS", "STATUSES", "latest_info", "summary", "rejected_reset", "reset_from_text", "checked", "checked_reset"]

# The window names the CLI knows (its schema's `rateLimitType`). A name not
# in this list is not recorded.
WINDOWS = ("five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet", "seven_day_overage_included", "overage")
STATUSES = ("allowed", "allowed_warning", "rejected")
MAX_UTILIZATION = 5.0              # past a window's cap is possible; more than this is not a measurement
MAX_AHEAD = timedelta(days=8)      # the longest window is seven days
MAX_BEHIND = timedelta(hours=1)    # a run's report reaches the trusted job minutes after it was written


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    try:
        return float(value)
    except OverflowError:           # a whole number longer than a float holds
        return None


def _epoch(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 < value < 10 ** 11 else None


def first_info(messages) -> dict | None:
    """The `rate_limit_info` of the first `rate_limit_event` in a run's
    messages, or None: the windows as the run began."""
    for message in list(messages or []):
        if isinstance(message, dict) and message.get("type") == "rate_limit_event" and isinstance(message.get("rate_limit_info"), dict):
            return message["rate_limit_info"]
    return None


def latest_info(messages) -> dict | None:
    """The `rate_limit_info` of the last `rate_limit_event` in a run's
    messages, or None."""
    for message in reversed(list(messages or [])):
        if isinstance(message, dict) and message.get("type") == "rate_limit_event" and isinstance(message.get("rate_limit_info"), dict):
            return message["rate_limit_info"]
    return None


def _windows(info: dict) -> list[tuple[str, float, int, str]]:
    """(window, utilization, resets at, status) for every window the event
    reports with a utilization and a reset time."""
    out: dict[str, tuple[str, float, int, str]] = {}
    unified = info.get("unifiedWindows")
    for name in WINDOWS:
        window = unified.get(name) if isinstance(unified, dict) else None
        if not isinstance(window, dict):
            continue
        used, resets = _number(window.get("utilization")), _epoch(window.get("resetsAt"))
        if used is not None and resets is not None:
            status = window.get("status") if window.get("status") in STATUSES else ""
            out[name] = (name, used, resets, status)
    name = info.get("rateLimitType")
    used, resets = _number(info.get("utilization")), _epoch(info.get("resetsAt"))
    if name in WINDOWS and name not in out and used is not None and resets is not None:
        out[name] = (name, used, resets, info.get("status") if info.get("status") in STATUSES else "")
    return list(out.values())


def summary(info, now: datetime) -> dict | None:
    """The binding window of a rate limit event: the one most used of those
    that reset in the future. {window, utilization, resets_at, status}, or
    None if the event names none."""
    if not isinstance(info, dict):
        return None
    stamp = int(now.timestamp())
    live = [w for w in _windows(info) if w[2] > stamp]
    if not live:
        return None
    name, used, resets, _status = max(live, key=lambda w: (w[1], w[2]))
    status = info.get("status") if info.get("status") in STATUSES else "allowed"
    return {"window": name, "utilization": round(min(max(used, 0.0), MAX_UTILIZATION), 4), "resets_at": resets, "status": status}


def every_window(info, now: datetime) -> list:
    """Every window of a rate limit event that resets in the future, each
    shaped as `summary`'s ({window, utilization, resets_at, status}), most
    used first: the five-hour window that coding fills as well as the week
    (docs/schedules.md, "Claude, in order")."""
    if not isinstance(info, dict):
        return []
    stamp = int(now.timestamp())
    status = info.get("status") if info.get("status") in STATUSES else "allowed"
    live = sorted((w for w in _windows(info) if w[2] > stamp), key=lambda w: (-w[1], w[2]))
    return [{"window": name, "utilization": round(min(max(used, 0.0), MAX_UTILIZATION), 4), "resets_at": resets,
             "status": own or status} for name, used, resets, own in live]


def checked_all(value, now: datetime) -> list:
    """`every_window`'s list as a trusted job checks it: each entry as
    `checked`, at most one per window, at most len(WINDOWS)."""
    out, seen = [], set()
    for entry in value if isinstance(value, list) else []:
        found = checked(entry, now)
        if found and found["window"] not in seen:
            seen.add(found["window"])
            out.append(found)
    return out[:len(WINDOWS)]


def rejected_reset(info, now: datetime) -> int | None:
    """When a limit that refused the run lifts, from the event: its own
    `resetsAt` when the event as a whole says `rejected`, else the latest
    reset of a window that says `rejected`. None if neither is known."""
    if not isinstance(info, dict):
        return None
    stamp = int(now.timestamp())
    candidates = []
    if info.get("status") == "rejected" and _epoch(info.get("resetsAt")):
        candidates.append(info["resetsAt"])
    candidates += [resets for _name, _used, resets, status in _windows(info) if status == "rejected"]
    future = [c for c in candidates if c > stamp]
    return max(future) if future else None


# ------------------------------------------------- the limit message's reset
#
# Ported from github.com/marcus/nightshift (MIT): internal/tmux/scraper.go
# `parseClaudeResetTimes` takes the text after "Resets" up to the end of the
# line; internal/stats/stats.go `parseWeeklyResetTime` reads a time zone
# suffix in parentheses, tries the layouts "Jan 2 at 3:04pm" and "Jan 2 at
# 3pm", moves a date seen in late December into the next year, and moves a
# time that has passed forward by a week. Added here: a time of day alone
# ("9pm", "8:59pm": the next one), a weekday and a time ("Mon 9am"), and the
# older "usage limit reached|<unix seconds>" form.

_RESETS = re.compile(r"(?i)\bresets?\s+(?:at\s+)?(.+?)(?:\n|$)")
_ZONE = re.compile(r"\s*\(([^)]+)\)\s*$")
_EPOCH_SUFFIX = re.compile(r"(?i)limit reached\|([0-9]{9,11})\b")
_CLOCK = re.compile(r"^(1[0-2]|0?[1-9])(?::([0-5][0-9]))?\s*([ap])\.?m\.?$", re.I)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _zone(name: str):
    try:
        from zoneinfo import ZoneInfo  # the runner may lack time zone data: then UTC
        return ZoneInfo(name.strip())
    except Exception:  # noqa: BLE001 - an unknown or unreadable zone is no zone
        return None


def _clock(text: str) -> tuple[int, int] | None:
    match = _CLOCK.match(text.strip())
    if not match:
        return None
    hour = int(match.group(1)) % 12 + (12 if match.group(3).lower() == "p" else 0)
    return hour, int(match.group(2) or 0)


def reset_from_text(text, now: datetime) -> datetime | None:
    """When the limit a CLI message names lifts, as an aware UTC time, or
    None. Only a time between now and eight days ahead is returned."""
    if not isinstance(text, str):
        return None
    now = now.astimezone(timezone.utc)
    found = None
    epoch = _EPOCH_SUFFIX.search(text)
    if epoch:
        found = datetime.fromtimestamp(int(epoch.group(1)), timezone.utc)
    else:
        match = _RESETS.search(text)
        if match:
            found = _parse_reset(match.group(1).strip().rstrip("."), now)
    if found is None or not now < found <= now + MAX_AHEAD:
        return None
    return found


def _parse_reset(raw: str, now: datetime) -> datetime | None:
    zone = timezone.utc
    suffix = _ZONE.search(raw)
    if suffix:
        zone = _zone(suffix.group(1)) or timezone.utc
        raw = raw[:suffix.start()].strip()
    local = now.astimezone(zone)
    words = raw.replace(",", " ").split()
    if not words:
        return None
    # "9pm", "8:59pm"
    clock = _clock(raw)
    if clock:
        candidate = local.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        if candidate <= local:
            candidate += timedelta(days=1)
        return candidate.astimezone(timezone.utc)
    # "Mon 9am"
    if words[0][:3].lower() in _DAYS and len(words) >= 2:
        clock = _clock(" ".join(words[1:]).replace("at ", ""))
        if clock:
            day = _DAYS.index(words[0][:3].lower())
            candidate = local.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0) + timedelta(days=(day - local.weekday()) % 7)
            if candidate <= local:
                candidate += timedelta(days=7)
            return candidate.astimezone(timezone.utc)
    # "Feb 8 at 10am", "Feb 8 at 9:59am", "Feb 8, 10am"
    if words[0][:3].lower() in _MONTHS and len(words) >= 3 and words[1].isdigit():
        rest = [w for w in words[2:] if w.lower() != "at"]
        clock = _clock(" ".join(rest))
        if not clock:
            return None
        month, day = _MONTHS.index(words[0][:3].lower()) + 1, int(words[1])
        try:
            candidate = local.replace(month=month, day=day, hour=clock[0], minute=clock[1], second=0, microsecond=0)
        except ValueError:
            return None
        # A January date seen from late December is next year's.
        if candidate < local - timedelta(days=31):
            try:
                candidate = candidate.replace(year=candidate.year + 1)
            except ValueError:
                return None
        while candidate <= local:
            candidate += timedelta(days=7)
        return candidate.astimezone(timezone.utc)
    return None


# ------------------------------------------------------- the trusted side

def checked(value, now: datetime) -> dict | None:
    """A usage summary from a model job's report, as the trusted job takes
    it: exactly the keys `summary` writes, a known window and status, a
    utilization between 0 and MAX_UTILIZATION, and a reset time ahead of now
    (an hour's leeway) by at most eight days. Anything else is None."""
    if not isinstance(value, dict) or set(value) != {"window", "utilization", "resets_at", "status"}:
        return None
    used, resets = _number(value["utilization"]), _epoch(value["resets_at"])
    if value["window"] not in WINDOWS or value["status"] not in STATUSES or used is None or resets is None:
        return None
    if not 0.0 <= used <= MAX_UTILIZATION:
        return None
    at = datetime.fromtimestamp(resets, timezone.utc)
    if not now - MAX_BEHIND < at <= now + MAX_AHEAD:
        return None
    return {"window": value["window"], "utilization": round(used, 4), "resets_at": at, "status": value["status"]}


def checked_reset(value, now: datetime) -> datetime | None:
    """A limit's reset time from a model job's report (unix seconds), as the
    trusted job takes it: ahead of now by at most eight days, else None."""
    resets = _epoch(value)
    if resets is None:
        return None
    at = datetime.fromtimestamp(resets, timezone.utc)
    return at if now < at <= now + MAX_AHEAD else None
