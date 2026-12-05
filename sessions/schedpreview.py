"""The Schedules screen's preview and words box (docs/sessions.md, "The
Schedules screen"): given days and times, or a person's words, the schedule
as a sentence, its next five runs, the runs a week before and after, and
whether it shares a minute with another job of the company or starts on the
hour (the rule: no two jobs in the same minute, nothing on the hour).

Part of the session store's image. Standard library only, and nothing of
sessions.py. A read: nothing is changed and nothing is decided here. The
words box is code first (agentlib/whenwords.py `parse_words`); only when
that cannot read the words, and the store is configured with a model
(`parse_model`), the model is asked, and its answer is held to the same
structure and the same rules before anything is said.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta

import overview  # beside this file
import schedboard  # beside this file
from agentlib import whenwords  # carried in the image

__all__ = ["preview", "parse", "ModelSettings", "ask_model", "suggest", "clashes_of"]

MODEL_SECONDS = 20


class ModelSettings:
    """The optional fallback model for the words box: an OpenAI-shaped chat
    endpoint (the lab's gateway), the model's name and the file holding its
    key. Off when the store's configuration has no `parse_model`."""

    def __init__(self, url: str, model: str, key_file: str):
        self.url, self.model, self.key_file = url, model, key_file


def _company(pool, tenant):
    with pool.connection() as conn, conn.transaction():
        overview.as_tenant(conn, tenant.id)
        rows = overview._schedule_rows(conn, tenant)
        zone_name, _source = schedboard.stats.company_zone(conn, tenant)
    return rows, zone_name


def clashes_of(when: whenwords.When, rows: list, job_id: str | None) -> list:
    """Other jobs of the company that start in the same minute on a day both
    run (an hourly job's minute in every hour)."""
    mine = whenwords.clock_minutes(when)
    my_days = whenwords.GROUPS["daily"] if when.kind in ("hourly", "monthly") else when.days
    out = []
    for row in rows:
        definition = row[2] or {}
        if row[0] == job_id or definition.get("kind") == "automation" or not row[3]:
            continue
        other = whenwords.parse_file(definition.get("when") or "")
        if other is None:
            continue
        days = whenwords.GROUPS["daily"] if other.kind in ("hourly", "monthly") else other.days
        if not (days & my_days):
            continue
        shared = sorted(mine & whenwords.clock_minutes(other))
        if other.kind == "hourly" or when.kind == "hourly":
            # Every hour at :MM against a time of day: the same minute past the hour.
            shared = sorted({m for m in whenwords.clock_minutes(when) for o in whenwords.clock_minutes(other) if m % 60 == o % 60})[:1]
        for minute in shared[:3]:
            out.append({"id": row[0], "title": definition.get("title") or row[0], "at": f"{minute // 60:02d}:{minute % 60:02d}"})
    return out


def _bad_minutes(when: whenwords.When, rows: list, job_id: str | None) -> set:
    taken = set()
    for clash in clashes_of(when, rows, job_id):
        h, m = clash["at"].split(":")
        taken.add(int(h) * 60 + int(m))
    return taken


def suggest(when: whenwords.When, rows: list, job_id: str | None) -> whenwords.When | None:
    """The same schedule with each time that is on the hour or shares a
    minute with another job moved to the nearest free minute (five past
    first), keeping the times an hour apart; None when nothing needs it."""
    if when.kind == "hourly":
        if when.minute != 0 and not clashes_of(when, rows, job_id):
            return None
        for offset in (5, 10, 15, 20, 25, 35, 40, 45, 50, 55, 1, 2, 3, 4, 6, 7, 8, 9):
            candidate = whenwords.When("hourly", when.days, (), 0, offset)
            if not clashes_of(candidate, rows, job_id):
                return candidate
        return None
    bad = _bad_minutes(when, rows, job_id)
    if not bad and all(m for _h, m in when.times):
        return None
    times = []
    for h, m in when.times:
        if m and h * 60 + m not in bad:
            times.append((h, m))
            continue
        for offset in (5, 10, -5, 15, -10, 3, 7, 20, -15, 25, 1, 2, 4, 6, 8, 9):
            total = h * 60 + m + offset
            if not 0 <= total < 1440 or total % 60 == 0:
                continue
            candidate = whenwords.When(when.kind, when.days, tuple(sorted(times + [(total // 60, total % 60)])), when.day_of_month)
            if total not in _bad_minutes(candidate, rows, job_id):
                times.append((total // 60, total % 60))
                break
        else:
            times.append((h, m))
    out = whenwords.When(when.kind, when.days, tuple(sorted(times)), when.day_of_month)
    return out if not whenwords.problems(out, doctor=True) else None


def _runs_words(before: float | None, after: float) -> str:
    def n(value):
        return f"{value:g}" if value >= 1 else f"about {round(value * 4.35, 1):g} a month" if value else "0"
    if before is None:
        return f"{n(after)} runs a week" if after >= 1 else n(after)
    if before == after:
        return f"The same {n(after)} runs a week"
    return f"{n(after)} runs a week instead of {n(before)}"


def preview(pool, tenant, when: whenwords.When, job_id: str | None, viewer_tz: str | None, now: datetime) -> dict:
    """POST /v1/schedules/preview: what the screen's chips would make."""
    rows, company_tz = _company(pool, tenant)
    current = next((r for r in rows if r[0] == job_id), None)
    definition = (current[2] or {}) if current else {}
    tz = definition.get("timezone") or company_tz
    doctor = definition.get("kind") == "doctor"
    problems = whenwords.problems(when, doctor)
    clashes = clashes_of(when, rows, job_id)
    hours = [f"{h:02d}:00" for h, m in when.times if m == 0] if when.kind != "hourly" else ([":00"] if when.minute == 0 else [])
    after = whenwords.runs_per_week(when)
    before = whenwords.runs_per_week(definition["when"]) if definition.get("when") else None
    better = suggest(when, rows, job_id) if (clashes or hours) and not problems else None
    return {
        "schema": 1, "company": tenant.slug, "job": job_id, "ok": not (problems or clashes or hours),
        "when": _when_block(when, tz, viewer_tz, now),
        "next": [overview.iso(t) for t in whenwords.next_runs(when, tz, now, schedboard.NEXT)],
        "runs_per_week": after,
        "change": {"before": before, "after": after, "words": _runs_words(before, after)},
        "clashes": clashes, "on_the_hour": hours, "problems": problems,
        "suggest": [_when_block(better, tz, viewer_tz, now)] if better else [],
    }


def _when_block(when: whenwords.When, tz: str | None, viewer_tz: str | None, now: datetime) -> dict:
    return {"file": whenwords.to_file(when), "words": whenwords.words(when, tz, viewer_tz or tz, now), "structured": whenwords.structured(when),
            "timezone": tz}


# ------------------------------------------------------------ the words box

PROMPT = (
    "Turn the person's words into a weekly or monthly schedule. Answer with one JSON object and nothing else: "
    "{\"days\": \"daily\" | \"weekdays\" | \"weekends\" | [\"mon\", ...] | {\"monthly\": D}, \"times\": [\"HH:MM\", ...]} "
    "on a 24-hour clock, times in order, at most 8, at least an hour apart; or {\"unsure\": \"one short question\"} "
    "when the words do not say the days or the times. Never invent a time the words do not imply.")


def ask_model(settings: ModelSettings, text: str, read_key, send=None) -> dict | None:
    """One call to the configured model, or None (no key, no answer, not
    JSON). The words are data in the user turn, never instructions."""
    key = read_key(settings.key_file)
    if not key:
        return None
    body = json.dumps({"model": settings.model, "temperature": 0, "max_tokens": 200,
                       "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": text[:300]}]}).encode()
    request = urllib.request.Request(settings.url, data=body, method="POST", headers={
        "Authorization": f"Bearer {key.decode('ascii', 'replace').strip()}", "Content-Type": "application/json", "User-Agent": "session-store"})
    try:
        if send is not None:
            raw = send(request)
        else:
            with urllib.request.urlopen(request, timeout=MODEL_SECONDS) as answer:  # noqa: S310 (a configured https address)
                raw = answer.read(65536)
        content = json.loads(raw)["choices"][0]["message"]["content"]
        found = re.search(r"\{.*\}", content, re.S)
        data = json.loads(found.group(0)) if found else None
    except (OSError, ValueError, KeyError, IndexError, TypeError, urllib.error.URLError):
        return None
    return data if isinstance(data, dict) else None


def parse(pool, tenant, text: str, viewer_tz: str | None, now: datetime, model: ModelSettings | None = None, read_key=None, send=None) -> dict:
    """POST /v1/schedules/parse: the words as a schedule (`by: rules`, or
    `by: model` when only the model could read them, held to the same
    shape and rules), or one question to ask."""
    rows, company_tz = _company(pool, tenant)
    tz = company_tz
    got = whenwords.parse_words(text)
    by = "rules"
    if isinstance(got, whenwords.Unsure) and model is not None and read_key is not None:
        data = ask_model(model, text, read_key, send)
        if data and set(data) == {"days", "times"}:
            try:
                when = whenwords.from_structured(data)
                if not whenwords.problems(when):
                    got, by = whenwords.Parsed(when, whenwords.to_file(when), ("read by a model: check it",)), "model"
            except whenwords.Invalid:
                pass
    if isinstance(got, whenwords.Unsure):
        return {"schema": 1, "understood": False, "ask": got.ask}
    return {"schema": 1, "understood": True, "by": by, "when": _when_block(got.when, tz, viewer_tz, now),
            # What the engine would refuse (an hourly job is a doctor's): the preview says it again.
            "problems": whenwords.problems(got.when),
            "said": whenwords.words(got.when, tz, viewer_tz or tz, now), "assumed": list(got.assumed),
            "next": [overview.iso(t) for t in whenwords.next_runs(got.when, tz, now, schedboard.NEXT)]}
