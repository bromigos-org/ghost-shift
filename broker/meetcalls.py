"""Calls whose notes are written, waiting for the tick (docs/google.md, "Within
minutes of a call").

Meet writes a call's "Take notes with Gemini" Doc and its transcript a few
minutes after the call ends. The wrap-up should start then, not at its daily
time. This keeper is how the tick hears of it:

  * **Pushed, when the company has it.** Google Workspace Events sends Meet's
    events (a conference ended, a transcript or smart notes file written) to
    the company's Pub/Sub topic; the lab's puller (pubsub.py, kind `meet`)
    writes each down on the bus and calls `heard`, which checks the
    business's calls at once and keeps checking for WATCH_SECONDS.
  * **Checked, as the safety net.** Without events, or when one is lost,
    the keeper checks only around calls: it reads each account's own
    calendar every CALENDAR_SECONDS for an event with a Meet link that is on
    now, starts within BEFORE_SECONDS or ended within WATCH_SECONDS, and
    while there is one it lists the calls every POLL_SECONDS. Outside those
    windows Meet is not asked for them (only the on-the-spot look below, and
    only for a business with a `calls` calendar).

A check is the desk's `calls` read over today and yesterday (the business's
time zone): every call the business's accounts organised, each with whether
its notes and transcript are written. A call is **ready** when every part
Meet is still writing is written, or GRACE_SECONDS after its first part was
(notes and transcript come minutes apart; one run reads both). A ready call
is held until the tick takes it (`pending`, `POST /v1/meet/calls`) and says
what it did (`record`, `POST /v1/meet/results`); a part written later (the
transcript after the notes) makes the call ready again. Each new ready call
rings the business's bell. Metadata only: the record's id, the account, the
local date and which parts are written; never a title or a word.

A call started on the spot (docs/google.md, "A call started on the spot"):
every SPOT_SECONDS, and at once when a Meet event is heard, the desk's
`spot_calls` puts each call of the last hours that no calendar event holds
on the company's `calls` calendar, so it shows there within minutes of
starting. Counts only in the log.

Kept KEEP_SECONDS in the broker's state directory (`meet_calls.json`), so a
restart neither loses a ready call nor hands one over twice. Standard
library only.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

__all__ = ["MeetCalls", "parse_results", "POLL_SECONDS", "SPOT_SECONDS", "CALENDAR_SECONDS", "WATCH_SECONDS", "GRACE_SECONDS", "KEEP_SECONDS", "STATE_NAME"]

POLL_SECONDS = 300
SPOT_SECONDS = 300
CALENDAR_SECONDS = 900
WATCH_SECONDS = 3 * 3600
BEFORE_SECONDS = 900
GRACE_SECONDS = 600
KEEP_SECONDS = 3 * 86400
MAX_PENDING = 40
STATE_NAME = "meet_calls.json"
PARTS = ("notes", "transcript")
OUTCOMES = ("started", "waiting", "skipped")
_RECORD_RE = re.compile(r"[A-Za-z0-9_-]{1,200}")
_DATE_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}")
_MEET_RE = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}")


def parse_results(data) -> list | None:
    """The tick's `{"results": [{"record", "outcome"}]}`, held to its shape,
    or None."""
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list) or len(results) > MAX_PENDING:
        return None
    out = []
    for item in results:
        if not (isinstance(item, dict) and isinstance(item.get("record"), str) and _RECORD_RE.fullmatch(item["record"])
                and item.get("outcome") in OUTCOMES):
            return None
        out.append({"record": item["record"], "outcome": item["outcome"]})
    return out


class MeetCalls:
    """The module's docstring. `google` is the broker's GoogleDesk, `wakes`
    its bell (webhook.Wakes)."""

    def __init__(self, google, wakes, clock=time.time, log=None, state_dir: str = "", sleep=None):
        self.google, self.wakes, self.clock, self.state_dir = google, wakes, clock, state_dir
        self._log = log
        self._lock = threading.Lock()
        self.stop = threading.Event()
        self.nudge = threading.Event()
        self._sleep = sleep
        # business -> record -> {account, date, parts: {part: first seen written}, waiting: [parts], given: [parts handed over]}
        self.calls: dict = {}
        self.watch_until: dict = {}
        self.next_calendar: dict = {}
        self.next_spot: dict = {}
        self._load()

    def log(self, **fields) -> None:
        if self._log is not None:
            self._log(time=datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), event="meet_calls", **fields)

    # ---- what the bus heard

    def heard(self, business: str, kind: str = "") -> None:
        """A Meet event for the business (pubsub.py): check now, and keep
        checking for WATCH_SECONDS."""
        with self._lock:
            self.watch_until[business] = max(self.watch_until.get(business, 0), self.clock() + WATCH_SECONDS)
            self.next_spot[business] = 0
        self.log(result="heard", business=business, kind=kind[:30])
        self.nudge.set()

    # ---- when to look

    def in_window(self, business: str, now: float) -> bool:
        """Whether a call is on, about to be or just over: an event heard,
        or a calendar event with a Meet link (read at most every
        CALENDAR_SECONDS per business, each account's own calendar)."""
        if now < self.watch_until.get(business, 0):
            return True
        if now < self.next_calendar.get(business, 0):
            return False
        self.next_calendar[business] = now + CALENDAR_SECONDS
        site = self.google.sites[business]
        begin = datetime.fromtimestamp(now - WATCH_SECONDS, ZoneInfo(site.time_zone))
        end = datetime.fromtimestamp(now + BEFORE_SECONDS, ZoneInfo(site.time_zone))
        latest = 0.0
        from google_desk import GoogleError, account_folder  # beside this file
        for account in self.google.granted(business, (), meeting_agent=True):
            try:
                events = self.google._events(account_folder(business, account), "primary", begin, end)
            except GoogleError as error:
                self.log(result="calendar_unread", business=business, account=account, reason=error.reason[:40])
                continue
            for event in events:
                links = [event.get("hangoutLink")] + [p.get("uri") for p in ((event.get("conferenceData") or {}).get("entryPoints") or [])
                                                      if isinstance(p, dict)]
                ends = (event.get("end") or {}).get("dateTime")
                if event.get("status") == "cancelled" or not any(isinstance(x, str) and _MEET_RE.fullmatch(x.rstrip("/")) for x in links):
                    continue
                try:
                    latest = max(latest, datetime.fromisoformat(ends.replace("Z", "+00:00")).timestamp()) if isinstance(ends, str) else max(latest, now)
                except ValueError:
                    latest = max(latest, now)
        if latest:
            with self._lock:
                self.watch_until[business] = max(self.watch_until.get(business, 0), latest + WATCH_SECONDS)
        return now < self.watch_until.get(business, 0)

    # ---- one look

    def check(self, business: str, now: float) -> int:
        """List the business's calls of today and yesterday and note each
        that became ready. The number of calls newly ready."""
        site = self.google.sites[business]
        today = datetime.fromtimestamp(now, ZoneInfo(site.time_zone)).date()
        answer = self.google.read(business, "calls", {"since": (today - timedelta(days=1)).isoformat()},
                                  self.google.granted(business, (), meeting_agent=True))
        new = 0
        with self._lock:
            held = self.calls.setdefault(business, {})
            for call in answer.get("calls") or []:
                record = call.get("record")
                if not isinstance(record, str) or not _RECORD_RE.fullmatch(record):
                    continue
                entry = held.setdefault(record, {"account": call.get("account") or "default", "date": call.get("date"), "parts": {},
                                                 "given": [], "seen": now})
                entry["seen"] = now
                for part in PARTS:
                    if call.get(part) == "ready":
                        entry["parts"].setdefault(part, now)
                entry["waiting"] = [p for p in PARTS if call.get(p) == "pending"]
                if self._ready(entry, now) and set(entry["parts"]) - set(entry["given"]) and not entry.get("rang"):
                    entry["rang"] = True
                    new += 1
            self._forget(now)
        if new:
            self.wakes.ring(business, "event")
            self._save()
        self.log(result="checked", business=business, calls=len(answer.get("calls") or []), ready=new)
        return new

    def spot(self, business: str) -> dict:
        """Calls started on the spot onto the company calendar (the desk's
        `spot_calls`); logged as counts when one was added or moved."""
        done = self.google.spot_calls(business)
        if done.get("added") or done.get("moved"):
            self.log(result="spot_calls", business=business, added=done["added"], moved=done["moved"])
        return done

    @staticmethod
    def _ready(entry: dict, now: float) -> bool:
        if not entry["parts"]:
            return False
        first = min(entry["parts"].values())
        return not entry.get("waiting") or now - first >= GRACE_SECONDS

    def _forget(self, now: float) -> None:
        for business in list(self.calls):
            for record in [r for r, e in self.calls[business].items() if now - e.get("seen", now) > KEEP_SECONDS]:
                del self.calls[business][record]

    # ---- the tick's side

    def pending(self, business: str) -> list:
        """The calls ready and not handed over with every part they have
        now, oldest date first: {record, account, date, parts}."""
        now = self.clock()
        with self._lock:
            out = [{"record": record, "account": entry["account"], "date": entry["date"], "parts": sorted(entry["parts"])}
                   for record, entry in self.calls.get(business, {}).items()
                   if self._ready(entry, now) and set(entry["parts"]) - set(entry["given"]) and _DATE_RE.fullmatch(str(entry.get("date") or ""))]
        return sorted(out, key=lambda c: (c["date"], c["record"]))[:MAX_PENDING]

    def record(self, business: str, results: list) -> int:
        """What the tick did with each call: `started` (or `skipped`: the
        wrap-up's own ledger says it is done) hands it over with the parts it
        has now; `waiting` keeps it."""
        changed = 0
        with self._lock:
            held = self.calls.get(business, {})
            for result in results:
                entry = held.get(result["record"])
                if entry is None or result["outcome"] == "waiting":
                    continue
                entry["given"] = sorted(entry["parts"])
                entry["rang"] = False
                changed += 1
        if changed:
            self._save()
        return changed

    # ---- the loop

    def once(self) -> None:
        now = self.clock()
        for business in sorted(self.google.sites):
            try:
                if not self.google.signed_in(business):
                    continue
                if now >= self.next_spot.get(business, 0):
                    self.next_spot[business] = now + SPOT_SECONDS
                    self.spot(business)
                if self.in_window(business, now):
                    self.check(business, now)
            except Exception as error:  # noqa: BLE001 - one business's Google never stops another's
                self.log(result="failed", business=business, reason=str(getattr(error, "reason", "") or type(error).__name__)[:60],
                         detail=str(getattr(error, "detail", "") or "")[:160] or None)

    def run(self) -> None:
        while not self.stop.is_set():
            self.once()
            self.nudge.wait(POLL_SECONDS) if self._sleep is None else self._sleep(POLL_SECONDS)
            self.nudge.clear()

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=self.run, name="meet-calls", daemon=True)
        thread.start()
        return thread

    # ---- the state file

    def _path(self) -> str:
        return os.path.join(self.state_dir, STATE_NAME) if self.state_dir else ""

    def _load(self) -> None:
        path = self._path()
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for business, calls in data.items():
            if isinstance(calls, dict):
                self.calls[business] = {r: e for r, e in calls.items() if isinstance(r, str) and _RECORD_RE.fullmatch(r) and isinstance(e, dict)
                                        and isinstance(e.get("parts"), dict) and isinstance(e.get("given"), list)}

    def _save(self) -> None:
        path = self._path()
        if not path:
            return
        try:
            with self._lock:
                data = json.dumps(self.calls, sort_keys=True)
            with open(f"{path}.tmp", "w", encoding="utf-8") as handle:
                handle.write(data)
            os.replace(f"{path}.tmp", path)
        except OSError as error:
            self.log(result="not_kept", reason=type(error).__name__)
