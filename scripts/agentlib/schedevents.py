"""A scheduled job that starts when something happens (docs/schedules.md,
"Starting on an event").

A job's file may add `on:`, at most one trigger of each kind:

    on:
      merged:              # a pull request carrying this label was merged
        label: release-note
        repos: [app, site]
      released:            # a release was published
        repos: [app]
      tracker:             # an item moved into this state (or state group)
        project: ENG
        to: done
      admin:               # the answer of one of the job's `admin_reads` changed
        read: funnel_health
      call:                # the founders' call or one the seat is on starts within this many minutes
        before: 60
      call_ended:          # such a call ended this many minutes ago (Meet's time to write its notes)
        grace: 60

`call` is the one hook for work that must be ready before a call
(docs/schedules.md, "Before a call"): the agenda and the demo pages
, the brief before a founders' sync, a check of the connections.
It counts a Meet event that VECTOR's seat is invited to (and has not
declined) or that is the founders' own call (its Meet code is one of
`meet.meeting_codes`), from the broker's calendar answer the tick already
reads: the shareable calendars' calls and the broker's `calls`, found by the
code or the seat through the connection that has them, shareable or not. It starts the job once per refresh slot
(`every` minutes, 20 by default) from `before` minutes ahead until the call
starts, so what the job makes stays current; its key is the event, its
start and the slot, and its reference the event's id and start, never a
title.

`call_ended` is its counterpart after the call (docs/schedules.md, "After a
call"): the same calls, from the same answer, each once its event's end has
passed by `grace` minutes (60 by default, agentlib/meetingread.py
DESK_GRACE_MINUTES: Meet writes its notes and transcript a while after the
call). Its key is the event and its start (`call_ended/<event>@<start>`), so
a call starts one run, never more; a moved call is a new key. A wrap-up
started too early reads nothing Meet has not written, and a part Meet writes
later still makes the call due (agentlib/meetingread.py `wrapped`).

The tick decides every start, from the engine's own sources: GitHub (the
named repositories' recently closed pull requests and their releases), the
broker's tracker index, and the broker's fingerprint of a named admin read
(a hash, never the numbers). The session store only rings the tick's bell;
the clock is the fall-back, since every tick checks. Nothing outside the
company can start work: a pull request or a release counts only when an
allowed actor or the company's App wrote it, never from a fork; a tracker
item counts only as a work item of the project, never a pending or declined
intake proposal; comments are never events.

One start per event key, written in the `Schedule events <yyyy-mm>` ledger
before the run is started; at most `max_per_hour` and `max_per_day` event
starts a job; events past the cap wait and go together into the next run
that may start. The run gets the events' references (`_events.json`), never
a title, a body or a comment. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

__all__ = ["KINDS", "TITLE", "BODY", "MONTHS", "parse", "words", "merged", "released", "tracker", "admin", "call", "call_ended", "call_ref", "line", "lines", "decide", "pack", "unpack",
           "DEFAULT_PER_HOUR", "MAX_PER_HOUR", "DEFAULT_PER_DAY", "MAX_PER_DAY", "MAX_PER_RUN", "LOOKBACK", "FILE"]

KINDS = ("merged", "released", "tracker", "admin", "call", "call_ended")
TITLE = "Schedule events"
BODY = ("What started a scheduled job besides its clock, one line each, written by the tick before it starts the run: the event's key, so each "
        "starts at most one run (docs/schedules.md, \"Starting on an event\").")
MONTHS = 2
FILE = "_events.json"
MAX_REPOS = 5
DEFAULT_PER_HOUR, MAX_PER_HOUR = 2, 6
DEFAULT_PER_DAY, MAX_PER_DAY = 12, 24
# The most events one run is told of; more wait for the next.
MAX_PER_RUN = 20
# How far back an event may be: a job that was off longer picks up from here.
LOOKBACK = timedelta(days=2)
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
_LABEL = re.compile(r"[^\x00-\x1f\x7f]{1,50}")
_PROJECT = re.compile(r"[A-Z0-9]{1,12}")
_STATE = re.compile(r"[A-Za-z][A-Za-z0-9 _-]{0,59}")
_READ = re.compile(r"[a-z][a-z0-9_]{0,47}")
# A calendar event's id as the broker answers it (agentlib/calendarfeed.py), and a call's start in UTC, to the minute.
_EVENT_ID = re.compile(r"[A-Za-z0-9_]{5,200}")
CALL_BEFORE = (15, 180, 60)       # minutes ahead a call starts the job: least, most, default
CALL_EVERY = (10, 60, 20)         # minutes between refreshes until the call starts
CALL_GRACE = (10, 180, 60)        # minutes after a call's end before it starts the job (meetingread.DESK_GRACE_MINUTES)
_CALL_REF = re.compile(r"([A-Za-z0-9_]{5,200})@(20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z)")
_KEY = re.compile(r"(merged/[A-Za-z0-9._-]{1,100}#[0-9]{1,9}|released/[A-Za-z0-9._-]{1,100}@[A-Za-z0-9._+-]{1,100}"
                  r"|tracker/[A-Z0-9]{1,12}/[A-Z0-9]{1,12}-[0-9]{1,9}/[a-z0-9-]{1,60}|admin/[a-z][a-z0-9_]{0,47}/[0-9a-f]{16}|baseline/[0-9a-f]{16}"
                  r"|call/[A-Za-z0-9_]{5,200}/[0-9]{8}T[0-9]{4}Z/r[0-9]{1,2}|call_ended/[A-Za-z0-9_]{5,200}@[0-9]{8}T[0-9]{4}Z)")
_LINE = re.compile(r"\A<!-- agent-schedule-event job=([a-z0-9][a-z0-9-]{0,48}) run=([0-9]{1,15}) -->\n```json\n(\{[^\n]{1,20000}\})\n```")
_CANCEL = re.compile(r"\A<!-- agent-schedule-event-cancel job=([a-z0-9][a-z0-9-]{0,48}) run=([0-9]{1,15}) nonce=([0-9a-f]{16}) -->")
GROUPS = ("backlog", "unstarted", "started", "completed", "cancelled")


class EventError(ValueError):
    pass


def parse(schedule_id: str, raw, admin_reads=()) -> dict:
    """The job's triggers, strictly: {kind: spec}. Raises EventError."""
    if not isinstance(raw, dict) or not raw or set(raw) - set(KINDS):
        raise EventError(f"{schedule_id}: `on` names 1 to {len(KINDS)} of {', '.join(KINDS)}, each once")
    out = {}
    for kind, spec in raw.items():
        where = f"{schedule_id}: `on.{kind}`"
        if not isinstance(spec, dict):
            raise EventError(f"{where} is a mapping")
        if kind in ("merged", "released"):
            repos = spec.get("repos")
            wanted = {"repos", "label"} if kind == "merged" else {"repos"}
            if set(spec) != wanted or not isinstance(repos, list) or not 1 <= len(repos) <= MAX_REPOS or len(set(map(str, repos))) != len(repos) \
                    or not all(isinstance(r, str) and _REPO.fullmatch(r) and r not in (".", "..") for r in repos):
                raise EventError(f"{where} names `repos` (1 to {MAX_REPOS} of the business's repositories)" + (" and one `label`" if kind == "merged" else ""))
            entry = {"repos": tuple(repos)}
            if kind == "merged":
                if not isinstance(spec.get("label"), str) or not _LABEL.fullmatch(spec["label"].strip()):
                    raise EventError(f"{where}.label is a label's name")
                entry["label"] = spec["label"].strip()
        elif kind == "tracker":
            if set(spec) != {"project", "to"} or not isinstance(spec.get("project"), str) or not _PROJECT.fullmatch(spec["project"]) \
                    or not isinstance(spec.get("to"), str) or not _STATE.fullmatch(spec["to"]):
                raise EventError(f"{where} names a `project` (its identifier) and `to` (a state, or one of {', '.join(GROUPS)})")
            entry = {"project": spec["project"], "to": spec["to"]}
        elif kind == "call":
            if set(spec) - {"before", "every"}:
                raise EventError(f"{where} takes `before` (minutes ahead of the call) and `every` (minutes between refreshes)")
            entry = {}
            for name, (low, high, default) in (("before", CALL_BEFORE), ("every", CALL_EVERY)):
                value = spec.get(name, default)
                if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
                    raise EventError(f"{where}.{name} is whole minutes, {low} to {high}")
                entry[name] = value
            if entry["every"] > entry["before"]:
                raise EventError(f"{where}.every is at most `before`")
        elif kind == "call_ended":
            low, high, default = CALL_GRACE
            grace = spec.get("grace", default)
            if set(spec) - {"grace"} or isinstance(grace, bool) or not isinstance(grace, int) or not low <= grace <= high:
                raise EventError(f"{where} takes `grace`, whole minutes after the call's end, {low} to {high}")
            entry = {"grace": grace}
        else:
            read = spec.get("read")
            if set(spec) != {"read"} or not isinstance(read, str) or not _READ.fullmatch(read):
                raise EventError(f"{where} names one `read`")
            if read not in admin_reads:
                # A trigger never widens what the job reads.
                raise EventError(f"{where}.read is one of the job's own `admin_reads`")
            entry = {"read": read}
        out[kind] = entry
    return out


def digest(triggers: dict) -> str:
    return hashlib.sha256(json.dumps(triggers, sort_keys=True, default=list, separators=(",", ":")).encode("ascii")).hexdigest()[:16]


def words(triggers: dict, per_hour: int, per_day: int) -> str:
    """The card's line: what starts the job, in plain words, how often it is
    checked, and its caps (at most 120 characters, the store's limit)."""
    parts = []
    if "merged" in triggers:
        parts.append(f"a merged pull request labelled {triggers['merged']['label']}")
    if "released" in triggers:
        parts.append("a published release")
    if "tracker" in triggers:
        parts.append(f"{triggers['tracker']['project']} items moving to {triggers['tracker']['to']}")
    if "admin" in triggers:
        parts.append(f"a change in {triggers['admin']['read']}")
    if "call" in triggers:
        parts.append(f"a call within {triggers['call']['before']} minutes")
    if "call_ended" in triggers:
        parts.append(f"a call ended {triggers['call_ended']['grace']} minutes ago")
    text = "On " + ", or ".join(parts) + f"; checked every 10 minutes; at most {per_hour} an hour"
    return text if len(text) <= 120 else text[:117] + "..."


def _time(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _author_ok(user, allowed: frozenset) -> bool:
    login = (user or {}).get("login")
    return isinstance(login, str) and login in allowed


def merged(spec: dict, pulls_by_repo: dict, allowed: frozenset, since: datetime) -> list:
    """Each pull request of the named repositories merged after `since`
    carrying the label, written by an allowed actor or the company's App,
    from the repository itself (never a fork)."""
    out = []
    for repo in spec["repos"]:
        for pull in pulls_by_repo.get(repo) or []:
            at = _time(pull.get("merged_at"))
            number = pull.get("number")
            if at is None or at <= since or not isinstance(number, int) or isinstance(number, bool):
                continue
            if not _author_ok(pull.get("user"), allowed):
                continue
            head, base = ((pull.get("head") or {}).get("repo") or {}), ((pull.get("base") or {}).get("repo") or {})
            if not head or head.get("full_name") != base.get("full_name") or head.get("fork"):
                continue
            if spec["label"] not in {label.get("name") for label in pull.get("labels") or [] if isinstance(label, dict)}:
                continue
            out.append({"kind": "merged", "key": f"merged/{repo}#{number}", "ref": f"{repo}#{number}", "at": at})
    return out


def released(spec: dict, releases_by_repo: dict, allowed: frozenset, since: datetime) -> list:
    """Each release of the named repositories published after `since` by an
    allowed actor or the company's App (never a draft)."""
    out = []
    for repo in spec["repos"]:
        for release in releases_by_repo.get(repo) or []:
            at = _time(release.get("published_at"))
            tag = release.get("tag_name")
            if at is None or at <= since or release.get("draft") or not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z0-9._+-]{1,100}", tag):
                continue
            if not _author_ok(release.get("author"), allowed):
                continue
            out.append({"kind": "released", "key": f"released/{repo}@{tag}", "ref": f"{repo}@{tag}", "at": at})
    return out


def _slug(state: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", state.lower()).strip("-")[:60] or "state"


def tracker(spec: dict, index: dict | None, since: datetime) -> list:
    """Each work item of the project now in the state (or state group) that
    changed after `since`, once per item and state. Intake proposals are not
    work items and never count, pending or declined."""
    out = []
    projects = (index or {}).get("projects") or []
    project = next((p for p in projects if isinstance(p, dict) and p.get("identifier") == spec["project"]), None)
    if project is None:
        return out
    intake = {i.get("ref") for i in project.get("intake") or [] if isinstance(i, dict)}
    wanted = spec["to"]
    for item in project.get("items") or []:
        if not isinstance(item, dict):
            continue
        ref, state, group = item.get("ref"), item.get("state"), item.get("group")
        if not isinstance(ref, str) or not re.fullmatch(r"[A-Z0-9]{1,12}-[0-9]{1,9}", ref) or ref in intake:
            continue
        if not (state == wanted or (wanted in GROUPS and group == wanted)):
            continue
        at = _time(item.get("updated_at"))
        if at is None or at <= since:
            continue
        out.append({"kind": "tracker", "key": f"tracker/{spec['project']}/{ref}/{_slug(state)}", "ref": f"{ref} to {wanted}"[:80], "at": at})
    return out


def admin(spec: dict, fingerprints: dict, last: str | None, now: datetime) -> list:
    """The named read's answer changed since the fingerprint last seen
    (`last`; None: the first seen is the baseline, not an event)."""
    found = (fingerprints or {}).get(spec["read"])
    if not isinstance(found, str) or not re.fullmatch(r"[0-9a-f]{64}", found):
        return []
    if last is None or found[:16] == last:
        return []
    return [{"kind": "admin", "key": f"admin/{spec['read']}/{found[:16]}", "ref": spec["read"], "at": now, "fingerprint": found[:16]}]


def _start(value) -> datetime | None:
    """A timed event's start as an aware time, or None (an all-day event has no start time)."""
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def call_ref(ref: str) -> tuple | None:
    """(event id, start as `YYYY-MM-DDTHH:MMZ`) of a `call` event's reference, or None."""
    found = _CALL_REF.fullmatch(ref or "") if isinstance(ref, str) else None
    return found.group(1, 2) if found else None


def call(spec: dict, calendar: dict | None, now: datetime) -> list:
    """Each call the tick found (shareable calendars and `calls`) that starts within
    `before` minutes, once per `every`-minute slot until it starts: a Meet
    event (`kind: call`) its seat is invited to (`seat`) or that is the
    founders' own call (`founders`). An all-day event, a cancelled one (the
    broker leaves it out) and one already started never count."""
    out = []
    for event in (calendar or {}).get("events") or []:
        if not isinstance(event, dict) or event.get("kind") != "call" or not (event.get("seat") is True or event.get("founders") is True):
            continue
        ident, start = event.get("id"), _start(event.get("start"))
        if not isinstance(ident, str) or not _EVENT_ID.fullmatch(ident) or start is None:
            continue
        ahead = (start - now).total_seconds() / 60
        if not 0 < ahead <= spec["before"]:
            continue
        slot = int((spec["before"] - ahead) // spec["every"])
        stamp = start.astimezone(timezone.utc)
        out.append({"kind": "call", "key": f"call/{ident}/{stamp.strftime('%Y%m%dT%H%MZ')}/r{slot}", "ref": f"{ident}@{stamp.strftime('%Y-%m-%dT%H:%MZ')}",
                    "at": now})
    return out


def call_ended(spec: dict, calendar: dict | None, now: datetime, since: datetime) -> list:
    """Each call the tick found (the same calls as `call`: a Meet event its
    seat is on or the founders' own) whose end passed `grace` minutes ago,
    after `since` (the job's baseline, at most LOOKBACK back), once per call:
    keyed by the event and its start. One still on (by its end), one with
    no Meet link, an all-day one and one with no end never count."""
    out = []
    for event in (calendar or {}).get("events") or []:
        if not isinstance(event, dict) or event.get("kind") != "call" or not (event.get("seat") is True or event.get("founders") is True):
            continue
        ident, start, end = event.get("id"), _start(event.get("start")), _start(event.get("end"))
        if not isinstance(ident, str) or not _EVENT_ID.fullmatch(ident) or start is None or end is None or end < start:
            continue
        due = end + timedelta(minutes=spec["grace"])
        if not since < due <= now:
            continue
        stamp = start.astimezone(timezone.utc)
        out.append({"kind": "call_ended", "key": f"call_ended/{ident}@{stamp.strftime('%Y%m%dT%H%MZ')}",
                    "ref": f"{ident}@{stamp.strftime('%Y-%m-%dT%H:%MZ')}", "at": due})
    return out


def line(job: str, run: int, entry: dict) -> str:
    """A ledger line: the job, the tick's run, and {keys, started, at, refs,
    baseline, fingerprints, nonce}. Never a title or a body."""
    payload = json.dumps(entry, separators=(",", ":"), ensure_ascii=True, sort_keys=True).replace("--", "-\\u002d")
    return f"<!-- agent-schedule-event job={job} run={int(run)} -->\n```json\n{payload}\n```"


def cancel(job: str, run: int, nonce: str) -> str:
    return f"<!-- agent-schedule-event-cancel job={job} run={int(run)} nonce={nonce} -->\nThe run was not started: its events wait for the next tick."


def lines(comments: list, author: str) -> list:
    """The ledger's lines by the bot, cancelled ones left out: [{job, run,
    keys, started, at, baseline, fingerprints}]."""
    cancelled, out = set(), []
    for item in comments:
        if (item.get("user") or {}).get("login") != author:
            continue
        found = _CANCEL.match(item.get("body") or "")
        if found:
            cancelled.add((found.group(1), found.group(3)))
    for item in comments:
        if (item.get("user") or {}).get("login") != author:
            continue
        match = _LINE.match(item.get("body") or "")
        if not match:
            continue
        try:
            data = json.loads(match.group(3))
        except ValueError:
            continue
        keys = data.get("keys") if isinstance(data, dict) else None
        if not isinstance(keys, list) or not all(isinstance(k, str) and _KEY.fullmatch(k) for k in keys):
            continue
        if (match.group(1), data.get("nonce")) in cancelled:
            continue
        at = _time(data.get("at"))
        if at is None:
            continue
        prints = data.get("fingerprints") if isinstance(data.get("fingerprints"), dict) else {}
        out.append({"job": match.group(1), "run": int(match.group(2)), "keys": keys, "started": data.get("started") is True, "at": at, "nonce": str(data.get("nonce") or ""),
                    "baseline": data.get("baseline") if isinstance(data.get("baseline"), str) else None,
                    "fingerprints": {k: v for k, v in prints.items() if isinstance(k, str) and isinstance(v, str) and re.fullmatch(r"[0-9a-f]{16}", v)}})
    return out


def decide(events: list, starts: list, now: datetime, per_hour: int, per_day: int) -> tuple:
    """(start now?, the events this run covers (at most MAX_PER_RUN, oldest
    first), how many wait, when the next start may be or None). `starts`:
    the times of this job's earlier event starts."""
    events = sorted(events, key=lambda e: (e["at"], e["key"]))
    hour = sorted(t for t in starts if t > now - timedelta(hours=1))
    day = [t for t in starts if t > now - timedelta(days=1)]
    if not events:
        return False, [], 0, None
    if len(day) >= per_day:
        oldest = min(day)
        return False, [], len(events), oldest + timedelta(days=1)
    if len(hour) >= per_hour:
        return False, [], len(events), hour[0] + timedelta(hours=1)
    chosen = events[:MAX_PER_RUN]
    return True, chosen, len(events) - len(chosen), None


def pack(events: list) -> str:
    """The run's input `events`: kind and reference of each, compact."""
    return json.dumps([{"kind": e["kind"], "ref": e["ref"]} for e in events][:MAX_PER_RUN], separators=(",", ":"), ensure_ascii=True)


def unpack(text: str) -> list:
    try:
        data = json.loads(text or "[]")
    except ValueError:
        return []
    if not isinstance(data, list):
        return []
    # A call's reference ends in its start's HH:MM: until 2026-12-11 the colon
    # was refused, so a run started on a call never saw its event.
    return [{"kind": e["kind"], "ref": e["ref"]} for e in data[:MAX_PER_RUN]
            if isinstance(e, dict) and e.get("kind") in KINDS and isinstance(e.get("ref"), str) and re.fullmatch(r"[A-Za-z0-9._#@+: -]{1,80}", e["ref"])]
