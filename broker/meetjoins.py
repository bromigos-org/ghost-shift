"""VECTOR joins the calls it is invited to (docs/desk.md, "Joining by the
calendar"), for the account broker.

A founder invites VECTOR's own Workspace seat (`meet.seat` in the business's
Google configuration) to a calendar event with a Meet link, as he would
invite a person. That invitation is the founders' yes for that one call.
This keeper reads the business's calendars and, `meet.join_minutes_before`
minutes before such an event starts, has the desk starter (deskstarter.py)
dispatch the business's desk workflow with the call's Meet address
(`{"date", "meet", "join"}`), the way an owner's start from the app is
dispatched. The run's prepare job takes an App's dispatch with a `join` and
no owner's record only as such a start; its ticket comes only if this broker
dispatched that very join, once (`DeskStarter.consume`).

  * **Which events.** Every account the meeting agent may use, its primary
    calendar, and the business's own calendars (`calendars`, never one
    marked as holding customers' data): an event that is not cancelled, has
    a time (not all day), has a Meet link, and lists the seat among its
    guests without the seat having declined. Nothing else of the event is
    kept: no title, no guest, no description. Read every POLL_SECONDS, every
    SOON_SECONDS while such a call is near or on, and at the minute one is
    due.
  * **Once per event.** An event's join is its calendar identity and its
    start (`dsj_` and 24 hex of a digest), kept in the broker's state
    directory (`meet_joins.json`): a restart neither loses a planned join
    nor dispatches one twice. A moved event is a new join at its new time;
    the old one is cancelled.
  * **One call at a time.** While a desk of the business is running, or a
    join dispatched for a call that has not ended, a due join waits; it is
    dispatched when the desk is free, if its call is still on.
  * **Its page first.** An always-on desk's call has its page made by a run
    (desk-prepare.yml), and that run waits for a runner like any other: on
    2026-12-26 a tenth of them waited over four minutes. So it is started
    PAGE_AHEAD_SECONDS before the desk is shown the call; when VECTOR joins
    stays as it is.
  * **Cancelled.** When an event is cancelled, moved, or the seat is taken
    off it (or declines), its join is cancelled: not dispatched if it was
    not yet; if it was, its ticket is refused, and a desk already running
    for it is told to end the call (`GET /v1/session/desk/stop`, as an
    owner's stop from the app). A read that failed for any calendar cancels
    nothing.

  * **The founders' series carry the seat.** Every SEAT_CHECK_SECONDS the
    keeper reads the same calendars SEAT_LOOKAHEAD_SECONDS ahead for the
    founders' calls (`meet.meeting_codes`). A series (its recurring event,
    else the event) none of whose copies lists the seat as a guest who has
    not declined is a decision for the founders, never a silent failure:
    one ticket for the owner (eventtickets.py, kind `message-out`, a
    question with its choices), once per series, kept in the broker's state
    directory (`meet_seat_questions.json`). A series that carries the seat
    again is forgotten, so losing it again asks again.

  * **What the shift doctor reads.** When a desk takes a join's ticket
    (`DeskStarter.consume`), the join is marked `taken`. `observed` is the
    broker's observe block (`desk_calls`): whether the business has a desk
    and a seat, whether the joins run for it (and why not), and each invited
    call of the last DOCTOR_HOURS that has begun, with whether a desk took
    it. The doctor's `desk_calls` check makes "a call VECTOR was invited to
    that no desk run joined" a ticket (2026-12-11: NORTHWIND's founders' call,
    with VECTOR's seat invited, had no desk and nothing said so, because
    the lab never set `meet.seat` and these joins never started).

Every step is one log line: the business, the join's id and what happened;
never a title, an address or a link. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

__all__ = ["MeetJoins", "join_id", "joinable", "series_id", "seat_ticket", "observed", "JOIN_RE", "POLL_SECONDS", "SOON_SECONDS", "LOOKAHEAD_SECONDS",
           "STATE_NAME", "DOCTOR_HOURS", "TAKE_GRACE_SECONDS"]

POLL_SECONDS = 300
SOON_SECONDS = 60
SOON_WINDOW = 1200              # a call within 20 minutes, or on: read every SOON_SECONDS
LOOKAHEAD_SECONDS = 6 * 3600    # how far ahead the calendars are read
BEHIND_SECONDS = 6 * 3600       # how far back (a long call still on)
PAGE_AHEAD_SECONDS = 600        # an always-on desk's call page is made this long before the desk may take the call
LAST_JOIN_SECONDS = 300         # no join in a call's last five minutes
KEEP_SECONDS = 86400
RETRY_SECONDS = 120             # a dispatch GitHub refused is tried again after this
MAX_JOINS = 60
STATE_NAME = "meet_joins.json"
SEAT_STATE_NAME = "meet_seat_questions.json"
SEAT_CHECK_SECONDS = 6 * 3600           # how often the founders' series are checked for the seat
SEAT_LOOKAHEAD_SECONDS = 8 * 86400      # a weekly series' next call is always within this
SEAT_KEEP_SECONDS = 90 * 86400          # a question asked is not asked again for this long (or until the series has the seat)
SERIES_RE = re.compile(r"dss_[0-9a-f]{24}")
STATES = ("planned", "dispatched", "cancelled", "ended", "missed")
DOCTOR_HOURS = 24               # how far back the shift doctor is told of the invited calls
TAKE_GRACE_SECONDS = 600        # a call this far past its start with no desk that took it: not joined
JOIN_RE = re.compile(r"dsj_[0-9a-f]{24}")
_MEET_RE = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}")
_DATE_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}")


def join_id(business: str, identity: str, start: float) -> str:
    """The join of one event at one start time: `dsj_` and 24 hex."""
    stamp = datetime.fromtimestamp(start, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return "dsj_" + hashlib.sha256(f"{business}\n{identity}\n{stamp}".encode("utf-8")).hexdigest()[:24]


def _moment(value) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.timestamp() if moment.tzinfo else None


def _link(event: dict) -> str:
    links = [event.get("hangoutLink")] + [p.get("uri") for p in ((event.get("conferenceData") or {}).get("entryPoints") or [])
                                          if isinstance(p, dict) and p.get("entryPointType", "video") == "video"]
    for link in links:
        if isinstance(link, str) and _MEET_RE.fullmatch(link.rstrip("/")):
            return link.rstrip("/")
    return ""


def series_id(business: str, event: dict) -> str:
    """A founders' call series, by its recurring event (else the event):
    `dss_` and 24 hex of a digest. Never the event's words."""
    identity = event.get("recurringEventId") or event.get("iCalUID") or event.get("id") or ""
    return "dss_" + hashlib.sha256(f"{business}\nseries\n{identity}".encode("utf-8")).hexdigest()[:24]


def seat_invited(event: dict, seat: str) -> bool:
    guests = event.get("attendees") if isinstance(event.get("attendees"), list) else []
    invited = [g for g in guests if isinstance(g, dict) and isinstance(g.get("email"), str) and g["email"].strip().lower() == seat]
    return bool(invited) and not any(g.get("responseStatus") == "declined" for g in invited)


def seat_ticket(seat: str, code: str, repo: str, link: str) -> dict:
    """The owner's question when a founders' call series does not carry
    VECTOR's seat (docs/desk.md, "Joining by the calendar"): the shared
    ticket shape (docs/tickets.md), its words fixed here, never an event's."""
    meet = f"https://meet.google.com/{code}"
    return {
        "title": "Invite VECTOR's seat to the founders' call series",
        "why": (f"The founders' call {meet} is a recurring series without VECTOR's seat ({seat}) among its guests. Since Meet's 2026 lobby, "
                "an invited signed-in account comes straight in, and an uninvited one waits or is turned away, so VECTOR cannot join this "
                "series by itself."),
        "acceptance": f"Done when every upcoming call of the series lists {seat} as a guest who has not declined.",
        "kind": "message-out",
        "repo": repo,
        "size": 1,
        "evidence": [link if link.startswith("https://www.google.com/calendar/event?eid=") else "https://calendar.google.com/calendar/r"],
        "question": "Should VECTOR attend the founders' call series?",
        "options": [{"choice": "Invite the seat", "leads_to": f"The organiser adds {seat} as a guest to the whole series; VECTOR joins each call by itself."},
                    {"choice": "Leave it off", "leads_to": "VECTOR does not attend this series; the question is not asked again for 90 days."}],
        "recommendation": "Invite the seat: the founders' call is the one VECTOR is built for, and an invitation is how Meet lets it in honestly.",
        "what": f"The founders' recurring call ({meet}) does not invite VECTOR's own seat, so VECTOR cannot join it by itself.",
        "if_accepted": (f"The organiser opens the series in Google Calendar, adds {seat} under guests, saves for all events; the broker sees "
                        "the seat on the next read and VECTOR joins each call a few minutes before it starts."),
        "if_declined": "Nothing changes: VECTOR stays out of this series' calls, and a founder can still ask it in by sharing the link.",
        "risk": "None to the code: one guest added to a calendar series by its organiser.",
        "risk_level": "low",
        "not_in_scope": "Any other calendar event, and anyone outside the company.",
    }


class _SeatSource:
    """The event tickets' source for a series without the seat: one an hour,
    three a day. It is the owner's question in Needs you (and the brief's
    when it waits); the founders' channel hears of it after two weeks."""
    name = "meet-seat"
    escalate_after = 14 * 86400
    max_per_hour = 1
    max_per_day = 3


def joinable(event, seat: str) -> dict | None:
    """{identity, start, end, meet} of a calendar event VECTOR's seat is to
    join, or None: not cancelled, a time of day (not all day), a Meet link,
    the seat among its guests and not declined."""
    if not isinstance(event, dict) or event.get("status") == "cancelled" or not seat:
        return None
    start, end = _moment((event.get("start") or {}).get("dateTime")), _moment((event.get("end") or {}).get("dateTime"))
    if start is None or end is None or end <= start:
        return None
    meet = _link(event)
    if not meet:
        return None
    guests = event.get("attendees") if isinstance(event.get("attendees"), list) else []
    invited = [g for g in guests if isinstance(g, dict) and isinstance(g.get("email"), str) and g["email"].strip().lower() == seat]
    if not invited or any(g.get("responseStatus") == "declined" for g in invited):
        return None
    identity = event.get("iCalUID") if isinstance(event.get("iCalUID"), str) and event.get("iCalUID") else event.get("id")
    if not isinstance(identity, str) or not identity:
        return None
    # A recurring call's instances share one iCalUID: each instance is its own start.
    return {"identity": identity[:1024], "start": start, "end": end, "meet": meet}


class MeetJoins:
    """The module's docstring. `google` is the broker's GoogleDesk, `starter`
    its DeskStarter (None: nothing is dispatched, and the log says why once)."""

    def __init__(self, google, starter, clock=time.time, log=None, state_dir: str = "", sleep=None, tickets=None, wakes=None):
        self.google, self.starter, self.clock, self.state_dir = google, starter, clock, state_dir
        # The founders' series check (the module's docstring): the event bus's
        # tickets (eventtickets.EventTickets) and the bell (webhook.Wakes).
        self.tickets, self.wakes = tickets, wakes
        self.asked: dict = {}           # business -> series -> when asked
        self.next_seat: dict = {}
        self._log = log
        self._lock = threading.Lock()
        self.stop = threading.Event()
        self._sleep = sleep
        # business -> join -> {start, end, meet, date, state, seen, retry}
        self.joins: dict = {}
        self.next_read: dict = {}
        self._said: set = set()
        self.why: dict = {}             # business -> why its joins do not run (not_signed_in, no_desk_starter), for the doctor
        self._load()
        self._load_asked()
        if starter is not None:
            starter.on_taken = self.taken

    def log(self, **fields) -> None:
        if self._log is not None:
            self._log(time=datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), event="meet_joins", **fields)

    def _once_said(self, business: str, result: str) -> None:
        if (business, result) not in self._said:
            self._said.add((business, result))
            self.log(result=result, business=business)

    # ---- which businesses

    def businesses(self) -> list:
        """The businesses with a seat for VECTOR, signed in to Google, whose
        desk the starter can dispatch."""
        out = []
        for business in sorted(self.google.sites):
            site = self.google.sites[business]
            if not getattr(site, "seat", ""):
                continue
            if not self.google.signed_in(business):
                self._once_said(business, "not_signed_in")
                self.why[business] = "not_signed_in"
                continue
            if self.starter is None or business not in getattr(self.starter, "repos", {}):
                self._once_said(business, "no_desk_starter")
                self.why[business] = "no_desk_starter"
                continue
            self.why.pop(business, None)
            out.append(business)
        return out

    # ---- what the shift doctor reads

    def taken(self, business: str, key: str) -> None:
        """A desk took this join's ticket (DeskStarter.consume): VECTOR's desk is in that call."""
        with self._lock:
            entry = self.joins.get(business, {}).get(key)
            if entry is None:
                return
            entry["taken"] = self.clock()
        self.log(result="taken", business=business, join=key)
        self._save()

    def report(self, business: str, now: float) -> list:
        """The invited calls of the last DOCTOR_HOURS that have begun, soonest
        first: {join, start, end, state, taken}. No link, no title."""
        with self._lock:
            items = [{"join": k, "start": _stamp(e["start"]), "end": _stamp(e["end"]), "state": e["state"], "taken": bool(e.get("taken"))}
                     for k, e in self.joins.get(business, {}).items() if now - DOCTOR_HOURS * 3600 <= e["start"] <= now]
        return sorted(items, key=lambda i: (i["start"], i["join"]))

    # ---- reading the calendars

    def read(self, business: str, now: float) -> tuple:
        """({join: {start, end, meet, date}}, whether every calendar was read)."""
        from google_desk import DEFAULT_ACCOUNT, GoogleError, account_folder  # beside this file
        site = self.google.sites[business]
        zone = ZoneInfo(site.time_zone)
        begin = datetime.fromtimestamp(now - BEHIND_SECONDS, zone)
        end = datetime.fromtimestamp(now + LOOKAHEAD_SECONDS, zone)
        wanted = [(account, "primary") for account in self.google.granted(business, (), meeting_agent=True)]
        wanted += [(DEFAULT_ACCOUNT, calendar) for name, calendar in sorted(site.calendars.items())
                   if calendar != "primary" and name not in site.customer_calendars]
        found, whole = {}, True
        for account, calendar in wanted:
            try:
                events = self.google._events(account_folder(business, account), calendar, begin, end)
            except GoogleError as error:
                whole = False
                self.log(result="calendar_unread", business=business, account=account, reason=error.reason[:40])
                continue
            for event in events:
                got = joinable(event, site.seat)
                if got is None or got["end"] <= now:
                    continue
                key = join_id(business, got["identity"], got["start"])
                found[key] = {"start": got["start"], "end": got["end"], "meet": got["meet"],
                              "date": datetime.fromtimestamp(got["start"], zone).strftime("%Y-%m-%d")}
        return found, whole

    # ---- the founders' series carry the seat

    def seat_check(self, business: str, now: float) -> int:
        """Read the founders' calls ahead and ask the owner, once per series,
        about each that does not invite the seat. The number asked now."""
        from google_desk import DEFAULT_ACCOUNT, GoogleError, account_folder  # beside this file
        site = self.google.sites[business]
        codes = {c.lower() for c in getattr(site, "meeting_codes", ()) or ()}
        if not codes or self.tickets is None:
            return 0
        zone = ZoneInfo(site.time_zone)
        begin, end = datetime.fromtimestamp(now, zone), datetime.fromtimestamp(now + SEAT_LOOKAHEAD_SECONDS, zone)
        wanted = [(account, "primary") for account in self.google.granted(business, (), meeting_agent=True)]
        wanted += [(DEFAULT_ACCOUNT, calendar) for name, calendar in sorted(site.calendars.items())
                   if calendar != "primary" and name not in site.customer_calendars]
        series: dict = {}               # series -> {seat, code, link}
        for account, calendar in wanted:
            try:
                events = self.google._events(account_folder(business, account), calendar, begin, end)
            except GoogleError as error:
                self.log(result="calendar_unread", business=business, account=account, reason=error.reason[:40], check="seat")
                continue
            for event in events:
                if not isinstance(event, dict) or event.get("status") == "cancelled" or not (event.get("start") or {}).get("dateTime"):
                    continue
                link = _link(event)
                code = link.rsplit("/", 1)[-1] if link else ""
                if code not in codes:
                    continue
                key = series_id(business, event)
                held = series.setdefault(key, {"seat": False, "code": code, "link": ""})
                held["seat"] = held["seat"] or seat_invited(event, site.seat)
                html = event.get("htmlLink")
                if not held["link"] and isinstance(html, str) and len(html) <= 400:
                    held["link"] = html
        asked = self.asked.setdefault(business, {})
        changed, new = False, 0
        for key, held in sorted(series.items()):
            if held["seat"]:
                if asked.pop(key, None) is not None:
                    changed = True
                    self.log(result="seat_back", business=business, series=key)
                continue
            if key in asked:
                continue
            repo = str(self.starter.repos[business][0]).rsplit("/", 1)[-1] if self.starter is not None and business in getattr(self.starter, "repos", {}) else ""
            if not repo:
                self._once_said(business, "seat_missing_no_repo")
                continue
            word, _entry = self.tickets.add(business, _SeatSource, key, key, seat_ticket(site.seat, held["code"], repo, held["link"]), now)
            self.log(result="seat_missing", business=business, series=key, ticket=word)
            if word in ("queued", "waiting", "known"):
                asked[key] = now
                changed = True
                new += word != "known"
            if word == "queued" and self.wakes is not None:
                self.wakes.ring(business, "event")
        if changed:
            self._save_asked()
        return new

    # ---- one pass

    def check(self, business: str, now: float) -> None:
        found, whole = self.read(business, now)
        changed = False
        with self._lock:
            held = self.joins.setdefault(business, {})
            for key, event in found.items():
                entry = held.get(key)
                if entry is None:
                    if len(held) >= MAX_JOINS:
                        continue
                    held[key] = dict(event, state="planned", seen=now, retry=0)
                    self.log(result="planned", business=business, join=key, starts=_stamp(event["start"]))
                    changed = True
                else:
                    entry.update(end=event["end"], meet=event["meet"], seen=now)
            if whole:
                for key, entry in held.items():
                    if key in found or entry["state"] not in ("planned", "dispatched") or entry["end"] <= now:
                        continue
                    # Read whole, and it is not there: cancelled, moved, or the seat taken off it.
                    was = entry["state"]
                    entry["state"] = "cancelled"
                    changed = True
                    told = self.starter.cancel_join(business, key) if was == "dispatched" and self.starter is not None else False
                    self.log(result="cancelled", business=business, join=key, was=was, told_the_desk=told)
        if self.act(business, now) or changed:
            self._save()

    def act(self, business: str, now: float) -> bool:
        """Dispatch the join that is due, if the desk is free. Whether
        anything changed."""
        changed = False
        with self._lock:
            held = self.joins.get(business, {})
            for key, entry in held.items():
                if entry["state"] == "dispatched" and entry["end"] <= now:
                    entry["state"] = "ended"
                    changed = True
                elif entry["state"] == "planned" and now >= entry["end"] - LAST_JOIN_SECONDS:
                    entry["state"] = "missed"
                    changed = True
                    self.log(result="missed", business=business, join=key)
            # A join dispatched whose desk has not taken its ticket yet, or a desk running: one call at a time.
            busy = any(e["state"] == "dispatched" and e["end"] > now and self.starter.awaiting(business, k) for k, e in held.items())
            due = sorted(((k, e) for k, e in held.items() if e["state"] == "planned" and now >= e["start"] - self._ahead(business, e["meet"])
                          and now >= e.get("retry", 0)), key=lambda item: (item[1]["start"], item[0]))
        if not due:
            return changed
        key, entry = due[0]
        if busy or self.starter.desk_running(business):
            with self._lock:
                first, entry["waited"] = not entry.get("waited"), True
            if first:
                self.log(result="waiting", business=business, join=key, reason="a call is already on the desk")
            return changed
        outcome = self.starter.start_join(business, key, entry["date"], entry["meet"], entry["end"], entry["start"] - self._before(business))
        with self._lock:
            # `offered`: the business's desk is an always-on service (deskservice.py), which takes it itself.
            # `preparing`: the same, its page being made first (desk-prepare.yml). Started, so never started
            # again (until 2026-12-16 it was, every two minutes), and taken back when its event is cancelled.
            if outcome in ("dispatched", "offered", "preparing"):
                entry["state"] = "dispatched"
            else:
                entry["retry"] = now + RETRY_SECONDS
        self.log(result=outcome, business=business, join=key, starts=_stamp(entry["start"]))
        return True

    def _before(self, business: str) -> int:
        return 60 * int(getattr(self.google.sites[business], "join_before", 3))

    def _ahead(self, business: str, meet: str) -> int:
        """How long before its start a join is due: when VECTOR joins, and the page's time before that where one is made."""
        makes = getattr(self.starter, "makes_the_page", None)
        return self._before(business) + (PAGE_AHEAD_SECONDS if makes is not None and makes(business, meet) else 0)

    def once(self) -> float:
        """One pass over every business; the seconds until the next."""
        now = self.clock()
        wait = POLL_SECONDS
        for business in self.businesses():
            try:
                if now >= self.next_read.get(business, 0):
                    self.check(business, now)
                    self.next_read[business] = now + self._cadence(business, now)
                elif self.act(business, now):
                    self._save()
                if now >= self.next_seat.get(business, 0):
                    self.next_seat[business] = now + SEAT_CHECK_SECONDS
                    self.seat_check(business, now)
            except Exception as error:  # noqa: BLE001 - one business's calendar never stops another's
                self.next_read[business] = now + SOON_SECONDS
                self.log(result="failed", business=business, reason=str(getattr(error, "reason", "") or type(error).__name__)[:60])
            wait = min(wait, max(1.0, self.next_read.get(business, now + POLL_SECONDS) - now), self._until_due(business, now))
        return wait

    def _cadence(self, business: str, now: float) -> float:
        with self._lock:
            near = any(e["state"] in ("planned", "dispatched") and e["start"] - SOON_WINDOW <= now < e["end"]
                       for e in self.joins.get(business, {}).values())
        return SOON_SECONDS if near else POLL_SECONDS

    def _until_due(self, business: str, now: float) -> float:
        with self._lock:
            times = [e["start"] - self._ahead(business, e["meet"]) - now for e in self.joins.get(business, {}).values() if e["state"] == "planned"]
        ahead = [t for t in times if t > 0]
        return max(1.0, min(ahead)) if ahead else POLL_SECONDS

    def run(self) -> None:
        while not self.stop.is_set():
            wait = self.once()
            self.stop.wait(wait) if self._sleep is None else self._sleep(wait)

    def start(self) -> threading.Thread | None:
        if not any(getattr(site, "seat", "") for site in self.google.sites.values()):
            return None
        thread = threading.Thread(target=self.run, name="meet-joins", daemon=True)
        thread.start()
        return thread

    # ---- what a surface may show

    def upcoming(self, business: str) -> list:
        """The joins of the business, soonest first: {join, start, end, state}.
        No link, no title."""
        with self._lock:
            items = [{"join": k, "start": _stamp(e["start"]), "end": _stamp(e["end"]), "state": e["state"]}
                     for k, e in self.joins.get(business, {}).items()]
        return sorted(items, key=lambda i: (i["start"], i["join"]))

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
        now = self.clock()
        for business, joins in data.items():
            if not isinstance(joins, dict):
                continue
            kept = {}
            for key, entry in joins.items():
                if (JOIN_RE.fullmatch(str(key)) and isinstance(entry, dict) and entry.get("state") in STATES
                        and all(isinstance(entry.get(f), (int, float)) and not isinstance(entry.get(f), bool) for f in ("start", "end"))
                        and isinstance(entry.get("meet"), str) and _MEET_RE.fullmatch(entry["meet"])
                        and isinstance(entry.get("date"), str) and _DATE_RE.fullmatch(entry["date"]) and entry["end"] > now - KEEP_SECONDS):
                    kept[key] = entry
            self.joins[business] = kept
            # Offered to the always-on desk, whose offers are in memory (deskstarter.py), and taken by no desk: this broker
            # starts it again. A join its workflow was dispatched for stays as it was.
            service = getattr(self.starter, "_on_the_service", None)
            for key, entry in kept.items():
                if entry["state"] == "dispatched" and not entry.get("taken") and entry["end"] > now and service is not None and service(business, entry["meet"]):
                    entry["state"] = "planned"
                    self.log(result="again", business=business, join=key)

    def _save(self) -> None:
        path = self._path()
        if not path:
            return
        now = self.clock()
        try:
            with self._lock:
                for business in self.joins:
                    self.joins[business] = {k: e for k, e in self.joins[business].items() if e["end"] > now - KEEP_SECONDS}
                data = json.dumps(self.joins, sort_keys=True)
            with open(f"{path}.tmp", "w", encoding="utf-8") as handle:
                handle.write(data)
            os.replace(f"{path}.tmp", path)
        except OSError as error:
            self.log(result="not_kept", reason=type(error).__name__)


    def _asked_path(self) -> str:
        return os.path.join(self.state_dir, SEAT_STATE_NAME) if self.state_dir else ""

    def _load_asked(self) -> None:
        path = self._asked_path()
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        now = self.clock()
        for business, asked in (data.items() if isinstance(data, dict) else ()):
            if isinstance(asked, dict):
                self.asked[business] = {k: v for k, v in asked.items() if SERIES_RE.fullmatch(str(k)) and isinstance(v, (int, float))
                                        and not isinstance(v, bool) and v > now - SEAT_KEEP_SECONDS}

    def _save_asked(self) -> None:
        path = self._asked_path()
        if not path:
            return
        now = self.clock()
        try:
            with self._lock:
                data = json.dumps({b: {k: v for k, v in a.items() if v > now - SEAT_KEEP_SECONDS} for b, a in self.asked.items()}, sort_keys=True)
            with open(f"{path}.tmp", "w", encoding="utf-8") as handle:
                handle.write(data)
            os.replace(f"{path}.tmp", path)
        except OSError as error:
            self.log(result="not_kept", reason=type(error).__name__)


def observed(joins, google, business: str, desk: bool, now: float) -> dict:
    """The broker's observe block for the shift doctor's `desk_calls` check
    (the module's docstring): `desk`, the business has VECTOR's desk here
    (its `desk` purpose); `seat`, its Google configuration names the seat
    (`meet.seat`); `joins`, `on` when the joins run for it, else why not
    (`off`: no keeper at all, `not_signed_in`, `no_desk_starter`); `items`,
    the invited calls that have begun (`report`)."""
    site = getattr(google, "sites", {}).get(business) if google is not None else None
    seat = bool(str(getattr(site, "seat", "") or ""))
    if joins is None or not seat:
        state = "off"
    else:
        state = joins.why.get(business, "on")
    items = joins.report(business, now) if joins is not None and seat else []
    return {"schema": 1, "desk": bool(desk), "seat": seat, "joins": state, "grace_minutes": TAKE_GRACE_SECONDS // 60, "items": items}


def _stamp(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

