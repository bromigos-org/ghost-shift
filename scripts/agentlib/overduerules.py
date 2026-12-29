"""The overdue-rules report: rules past their renewal date, for the lead's
triage (control#4432, ticket 3697; the narrowed part of control#3866).

Two kinds of rule carry a renewal date and a fire count:

- **shift-doctor checks**: the doctor's saved state keeps, for each check
  registered since renewal tracking began, `check_renewals[<name>] =
  {added_on, renew_by, fire_count}` (agentlib/doctor.py `check_renewals`;
  `renew_by` is 30 days after `added_on`, `fire_count` the snapshots it
  fired in).
- **lesson entries**: the owner's lessons in the session store carry
  `renew_by` and `fire_count` (sessions/learning.py `add_lesson`,
  `lessons_for`), as the owners' learning view shows them (`GET
  /v1/t/{t}/learning`: `kinds[].lessons[]`). A lesson from before renewal
  tracking has neither and is not tracked, so it is never overdue.

A rule is overdue when its `renew_by` day is before the report's day: the
renewal day itself is still in date. Rules still in date and untracked
lessons are left out; an entry whose date or count cannot be read is not
guessed at but counted under `unreadable`, so the report says it skipped
it. A renewal day is read only in the exact `YYYY-MM-DD` form both stores
write.

The report is read-only: it copies what it reads and writes nothing back,
so the stored entries are unchanged. Its findings go to the lead for triage
(`for:lead`, schedroute.route on the lead's lane), never to the owner: one
tracker entry a week (split into parts when the list overflows one item's
text, never cut), keyed by the whole set of overdue rules and the week's
Monday, so the same set is asked for once a week. Every overdue rule is
named; none is dropped for room. Scheduling it weekly
belongs to scripts/schedule.py, which this ticket did not open; the command
is scripts/overdue_rules_report.py.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta

from . import schedroute, trackeritems

__all__ = ["JOB", "overdue_checks", "overdue_lessons", "report", "markdown", "lead_entries", "set_key"]

JOB = "overdue-rules report"
MAX_WORDS = 160               # characters of a lesson's words shown in a line; the row keeps them whole
MAX_NAME = 200                # characters of a check's name shown in a line; the row keeps it whole
_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")   # what both stores write: date.isoformat()
_ENTRY_ROOM = 1500            # characters kept free in each lead entry for schedroute.text's own sections


def _day(value) -> date | None:
    """A renewal day, only in the exact form both stores write (YYYY-MM-DD);
    anything else (a time after it, trailing text) is not read."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not _DAY_RE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def overdue_checks(doctor_state: dict | None, today: date) -> tuple[list[dict], int]:
    """(the shift-doctor checks past `renew_by`, most overdue first; how many
    entries could not be read)."""
    entries = (doctor_state or {}).get("check_renewals") if isinstance(doctor_state, dict) else None
    out, unreadable = [], 0
    for name, entry in sorted(entries.items()) if isinstance(entries, dict) else []:
        renew_by = _day(entry.get("renew_by")) if isinstance(entry, dict) else None
        fires = _count(entry.get("fire_count")) if isinstance(entry, dict) else None
        if renew_by is None or fires is None or not isinstance(name, str) or not name:
            unreadable += 1
            continue
        if renew_by < today:
            out.append({"kind": "check", "name": name, "added_on": str(entry.get("added_on") or "")[:10] or None,
                        "renew_by": renew_by.isoformat(), "days_overdue": (today - renew_by).days, "fire_count": fires})
    out.sort(key=lambda r: (r["renew_by"], r["name"]))
    return out, unreadable


def overdue_lessons(learning_view: dict | None, today: date) -> tuple[list[dict], int]:
    """(the tracked lessons past `renew_by`, most overdue first; how many
    tracked entries could not be read). An untracked lesson (no `renew_by`
    and no `fire_count`) is neither."""
    kinds = (learning_view or {}).get("kinds") if isinstance(learning_view, dict) else None
    out, unreadable = [], 0
    for kind in kinds if isinstance(kinds, list) else []:
        if not isinstance(kind, dict) or not isinstance(kind.get("lessons"), list):
            continue
        for lesson in kind["lessons"]:
            if not isinstance(lesson, dict) or ("renew_by" not in lesson and "fire_count" not in lesson):
                continue
            renew_by, fires = _day(lesson.get("renew_by")), _count(lesson.get("fire_count"))
            if renew_by is None or fires is None:
                unreadable += 1
                continue
            if renew_by < today:
                words = lesson.get("words") if isinstance(lesson.get("words"), str) else ""
                out.append({"kind": "lesson", "card_kind": str(kind.get("kind") or "")[:100], "label": str(kind.get("label") or kind.get("kind") or "")[:100],
                            "at": str(lesson.get("at") or "")[:20] or None, "words": " ".join(words.split()),
                            "renew_by": renew_by.isoformat(), "days_overdue": (today - renew_by).days, "fire_count": fires})
    out.sort(key=lambda r: (r["renew_by"], r["card_kind"], r["at"] or ""))
    return out, unreadable


def report(doctor_state: dict | None, learning_view: dict | None, today: date) -> dict:
    """The report for `today`: {schema, day, route, checks, lessons, counts,
    unreadable}. `route` is the lead's lane; nothing here is the owner's."""
    checks, bad_checks = overdue_checks(doctor_state, today)
    lessons, bad_lessons = overdue_lessons(learning_view, today)
    return {"schema": 1, "day": today.isoformat(), "route": {"to": "lead", "for": "triage", "labels": ["for:lead"]},
            "checks": checks, "lessons": lessons,
            "counts": {"checks": len(checks), "lessons": len(lessons)},
            "unreadable": {"checks": bad_checks, "lessons": bad_lessons}}


def _short(text: str, most: int) -> str:
    """At most `most` characters, an ellipsis saying it was shortened."""
    return text if len(text) <= most else text[: most - 1].rstrip() + "…"


def _check_line(row: dict) -> str:
    """One check, bounded: its name is shortened, never its date or fire count."""
    return (f"- shift-doctor check `{_short(row['name'], MAX_NAME)}`: renew by {row['renew_by']} ({row['days_overdue']} days overdue), "
            f"fired {row['fire_count']} times since {row['added_on'] or 'it was added'}")


def _lesson_line(row: dict) -> str:
    """One lesson, bounded: its words are shortened, never its date or fire count."""
    said = f" \"{_short(row['words'], MAX_WORDS)}\"" if row["words"] else ""
    return (f"- lesson for {row['label'] or row['card_kind']}{said} (written {str(row['at'] or '?')[:10]}): renew by {row['renew_by']} "
            f"({row['days_overdue']} days overdue), fired {row['fire_count']} times")


def markdown(result: dict) -> str:
    """The report in words, for the lead."""
    counts, bad = result["counts"], result["unreadable"]
    lines = [f"Overdue rules on {result['day']}: {counts['checks']} shift-doctor checks and {counts['lessons']} lessons past their renewal date.",
             "For the lead's triage: renew each (a fresh renewal date), merge or trim it, or retire it; a rule that never fired is the first "
             "to question. Nothing here is the owner's.", ""]
    lines += ["Shift-doctor checks:"] + ([_check_line(r) for r in result["checks"]] or ["- none overdue"])
    lines += ["", "Lessons:"] + ([_lesson_line(r) for r in result["lessons"]] or ["- none overdue"])
    if bad["checks"] or bad["lessons"]:
        lines += ["", f"Not read (a renewal date or fire count missing or malformed): {bad['checks']} check entries, {bad['lessons']} lesson entries."]
    return "\n".join(lines)


def set_key(result: dict) -> str:
    """16 hex characters for the whole set of overdue rules: every check's
    name and every lesson's kind, time, words and renewal day, so any rule
    added, dropped or changed gives another key."""
    rows = sorted(json.dumps([r["kind"], r.get("name"), r.get("card_kind"), r.get("at"), r.get("words"), r["renew_by"]])
                  for r in result["checks"] + result["lessons"])
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()[:16]


def _parts(lines: list[str], room: int) -> list[list[str]]:
    """The lines in groups of at most `room` characters, in order. A line is
    never cut: the line builders bound each one (MAX_NAME, MAX_WORDS), so a
    longer one is a fault, said, not hidden."""
    parts, cur, used = [], [], 0
    for line in lines:
        if len(line) + 1 > room:
            raise ValueError(f"an overdue-rule line of {len(line)} characters does not fit a tracker item ({room})")
        if cur and used + len(line) + 1 > room:
            parts.append(cur)
            cur, used = [], 0
        cur.append(line)
        used += len(line) + 1
    return parts + ([cur] if cur else [])


def lead_entries(result: dict, control_repo: str, run_url: str = "") -> list[dict]:
    """The `for:lead` tracker entries for the week's overdue rules, or []
    when none is overdue. Every overdue rule is named with its fire count:
    when the list does not fit one tracker item's text, it is split over
    several, "part n of m". Keyed by the whole set of rules (`set_key`),
    the part and the week's Monday, so the same set is asked for once a
    week and a changed set again."""
    counts = result["counts"]
    if not counts["checks"] and not counts["lessons"]:
        return []
    day = date.fromisoformat(result["day"])
    monday = day - timedelta(days=day.weekday())
    full = set_key(result)
    rows = [_check_line(r) for r in result["checks"]] + [_lesson_line(r) for r in result["lessons"]]
    head = markdown({**result, "checks": [], "lessons": []}).split("\n\n")[0]
    room = trackeritems.MAX_TEXT_CHARS - _ENTRY_ROOM - len(head)
    parts = _parts(rows, room)
    _where, labels = schedroute.route("", head, control_repo, "lead")
    out = []
    for n, lines in enumerate(parts, 1):
        fp = full if len(parts) == 1 else hashlib.sha256(f"{full} {n} {len(parts)}".encode()).hexdigest()[:16]
        key = schedroute.identity(fp, monday.isoformat())
        title = (f"Triage {counts['checks']} shift-doctor checks and {counts['lessons']} lessons past their renewal date"
                 + (f" (part {n} of {len(parts)})" if len(parts) > 1 else ""))
        body = head + "\n\n" + "\n".join(lines)
        if result["unreadable"]["checks"] or result["unreadable"]["lessons"]:
            body += "\n\n" + markdown(result).rsplit("\n\n", 1)[1]
        out.append({"title": title, "text": schedroute.text(title, body, JOB, "lead", key, run_url, size="S"), "labels": labels,
                    "assignee": "", "identity": key})
    return out
