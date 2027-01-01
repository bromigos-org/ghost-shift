"""VECTOR's seat labels, links and files a company's tracker items
(docs/plane.md, "VECTOR's seat's writes"; docs/sessions.md, "The seat's
tracker writes").

The coordinator's seat (bromigOS `bromigos mcp`: a member of the company
with `seat: vector`) asks the session store for one write on its people's
port (`POST /v1/t/<company>/seat/tracker`). The store checks the seat and
the item (never an owners-only one, never one a founder question is open
on) and holds the write in memory; this writer takes it on the store's
writers' port as the relay writer (`GET /v1/seat/writes?wait=25`,
`Session-Tenant` the business), makes it through the broker's own Plane or
Linear client, by the same strict shapes as the tick's updates and creates
(`parse_plane_updates`, `parse_create_request`), and posts how it went
(`POST /v1/seat/writes/<id>/result`). Four writes:

  label  {ref, label, reason?}   the tracker's label of that name (found, never made) put on
                                 the item after a comment that says who and why
  link   {ref, url, reason?}     a GitHub issue or pull request linked to the item (Plane's
                                 link, Linear's attachment) after a comment that says so
  file   {title, text, labels}   a new item in the project the store resolved
  priority {ref, priority, reason}  the item's own priority, after a comment that says who and why;
                                 never over one a person set (it answers with who); Plane only

and one that is an owner's, never the seat's (`POST /v1/t/<company>/tickets/
<ref>/order`; docs/sessions.md, "This first, not now"):

  order  {ref, order, who, reason?}  when the item goes: `this-first`, `not-now`, `clear` or a
                                 priority (broker.py `ORDER_WORDS`), after a comment that says who; Plane only

Each is keyed by the seat's own key (`seat/<key>`): the tracker comment's
key or the item's creation key, so the same key again is the same write
(`present`), never a second. Labels and links have no count. New items go by
`SeatFiles`: never a second one of the same title in a project within the day,
and no count unless the lab sets one (`parse_file_limits`). What was filed is
known across a restart.
A new item over such a limit is kept with its text (`SeatHeld`) and filed from
here once there is room.
A new item is counted with the business's other new items too
(`Broker.creates`; a cap there is Linear's alone). A label that starts or holds work (a ready
label, a triage lane, the system's own) is refused here too. Each write is
one log line `seat_write`, `by: coordinator`, with the op, the tracker and the
result: never a label, an address, a title or a word. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time

OPS = ("label", "link", "file", "priority", "order")
PRIORITIES = ("urgent", "high", "medium", "low", "none")
ORDERS = ("this-first", "not-now", "clear", "urgent", "high", "medium", "low", "none")   # broker.py ORDER_WORDS
WAIT_SECONDS = 25
OLD_STORE_WAIT_SECONDS = 600.0
# Labels, links and priorities have no count: one of 120 a day, a builder's guess of 2026-12-14, was removed on 2026-12-23 (docs/plane.md).
# An owner's "this first", "not now" and priorities, per company. A builder set it on 2026-12-18 (#4034), not the owner, and nothing
# that went wrong is behind it. Nobody had asked for one by 2026-12-22, so it can go: with it, `self.orders` below and `Budget`.
OWNER_ORDERS_PER_DAY = 300
# New items have no count of their own unless the lab sets one (`parse_file_limits`): how many a company may need is not known here.
# 20 a day refused 6 real tickets on 2026-12-21; the 60 an hour and 200 a day after it, then 300 an hour, were a builder's guess, with no owner's
# word and no failure behind them, and were removed on 2026-12-22 by the same builder (docs/plane.md has what was measured). What
# goes wrong in a loop is the same item again, and that is refused by its title. To limit them: the lab's two settings.
MAX_FILE_LIMIT = 2000               # the largest such setting; as many of a day's items are read back after a restart
MAX_HELD_BYTES = 4 * 1024 * 1024    # the kept items together: they live in the broker's state file (state.py, 16 MiB for everything)
HELD_RETRY_SECONDS = 60             # after a kept item the tracker did not take
HELD_AGAIN_SECONDS = 3600           # after one that could not be filed anywhere: it is not lost, and holds up nobody
COMMENT_CHARS, ITEM_CHARS = 3900, 7900      # what one comment and one item hold (broker.py: 4000 and 8000)
HELD_PASS, HELD_PASS_SECONDS = 10, 20   # kept items tried in one go, and for how long: the seat's own writes come in between
HELD_TRIES = 5                      # of one the tracker will never take as it is, before it is filed where it can be
# What no later try changes: the project is gone, or the tracker says the item itself is wrong (not a sign-in or a rate limit).
_FINAL_RE = re.compile(r"unknown_(project|team)|create_4(?!01|03|08|29)[0-9]{2}")
_COVERS_RE = re.compile(r"duplicate: ([A-Z0-9]{1,12}-[1-9][0-9]{0,8}) ")
HELD_FIELDS = ("key", "title", "text", "project", "labels", "tracker")
# What refused a write, as its log line names it (`refused_by`): the words before the colon when they are one of these.
# Until 2026-12-22 only the first three were named, and nine refused items said no more than `refused`.
LIMITS = ("hourly_cap", "daily_cap", "duplicate")
RULES = LIMITS + ("gone", "reworded", "op", "key", "ref", "label", "labels", "url", "project", "order", "who", "title, text and project")
HOUR_SECONDS = 3600
DAY_SECONDS = 24 * 3600
_WRITE_ID_RE = re.compile(r"stw_[0-9a-f]{24}")
_KEY_RE = re.compile(r"[0-9a-f]{32}")
_REF_RE = re.compile(r"([A-Z0-9]{1,12})-[1-9][0-9]{0,8}")
_GITHUB_RE = re.compile(r"https://github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100})/(issues|pull)/([1-9][0-9]{0,8})")
_RESERVED_LABEL_RE = re.compile(r"(?i).*ready|queued|needs-owner|needs-founder|for:(lead|coordinator)|moved|agent-filed|shipping:.*|kind:.*|this-first|not-now|suggested:.*")
# A new item that failed and surely is not there: refused, or a list Plane is read for before it is sent
# (`get_projects`, `not_a_list`). Any other failure (a timeout, a 5xx) may have made it.
_NOT_MADE_RE = re.compile(r"unknown_(project|team)|create_4[0-9]{2}|get_[a-z/-]{1,40}|not_a_list")
# Plane has an item of this key (its 409), made by an earlier try, and only the read of it failed.
_THERE_RE = re.compile(r"lookup_[0-9]{1,3}")
WHO = "VECTOR (the coordinator's seat)"


class Refusal(Exception):
    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


class Budget:
    """How many writes of one kind each company had in the last DAY_SECONDS, in memory."""

    def __init__(self, limit: int, clock=time.time):
        self.limit, self.clock, self.lock, self.times = limit, clock, threading.Lock(), {}

    def take(self, business: str) -> bool:
        now = self.clock()
        with self.lock:
            held = [t for t in self.times.get(business, []) if 0 <= now - t < DAY_SECONDS]
            if len(held) >= self.limit:
                self.times[business] = held
                return False
            self.times[business] = held + [now]
            return True

    def give_back(self, business: str) -> None:
        with self.lock:
            held = self.times.get(business, [])
            self.times[business] = held[:-1]


def parse_file_limits(per_hour: str, per_day: str) -> tuple:
    """BROKER_SEAT_FILES_PER_HOUR and BROKER_SEAT_FILES_PER_DAY as written:
    (an hour's, a day's), None (no limit) where unset. ValueError for anything
    else, so a misspelt limit stops the start instead of being ignored."""
    limits: list = []
    for name, value in (("BROKER_SEAT_FILES_PER_HOUR", per_hour), ("BROKER_SEAT_FILES_PER_DAY", per_day)):
        value = (value or "").strip()
        if value and not (re.fullmatch(r"[0-9]{1,4}", value) and int(value) <= MAX_FILE_LIMIT):
            raise ValueError(f"{name} is a whole number from 0 to {MAX_FILE_LIMIT}")
        limits.append(int(value) if value else None)
    return tuple(limits)


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:32]


class SeatFiles:
    """The new items each company's seat had filed in the last DAY_SECONDS:
    when, a hash of the write's project and key, a hash of the project and
    title, and the item's ref (NO_REF: made, but the tracker gave none; "":
    not known to be made). It finds a title filed again, and holds an hour's and
    a day's limit where the lab set one. With a state directory it is kept
    across a restart (state.py), so a restart gives neither back."""

    NO_REF = "-"

    def __init__(self, per_hour: int | None = None, per_day: int | None = None, clock=time.time):
        self.per_hour, self.per_day, self.clock = per_hour, per_day, clock
        self.lock = threading.Lock()
        self.filed: dict = {}       # business -> [[at, key hash, title hash, ref]]

    def _held(self, business: str, now: float) -> list:
        return [f for f in self.filed.get(business, []) if 0 <= now - f[0] < DAY_SECONDS]

    def take(self, business: str, key: str, project: str, title: str, anywhere: bool = False) -> tuple:
        """(a place for one new item, whether it is new, why the item may not
        be made now or ""). A new key that may not be made is refused here
        (Refusal), with no call to the tracker, so a loop past its limit
        costs the tracker nothing; a key from before the day counts as new.
        This project's same key again has the place it had, and is
        asked for whatever the limits say, since its item may be there; it is
        made only when it is not known to be there, has the title it had and
        a new one would be allowed: whichever try made it, the place has its
        title. `anywhere`: the tracker holds a key once for the workspace
        (Linear), not once for each project (Plane)."""
        key, title = _digest("" if anywhere else project, key), self._title(project, title)
        with self.lock:
            now = self.clock()
            held = self.filed[business] = self._held(business, now)
            place = next((f for f in held if f[1] == key), None)
            if place is not None and place[3]:
                return place, False, f"gone: this key's item ({'no ref' if place[3] == self.NO_REF else place[3]}) is no longer there; a new one needs a new key"
            if place is not None and place[2] != title:
                return place, False, "reworded: this key was sent with another title or project and is not there; send those again, or use a new key"
            why = self._why_not([f for f in held if f is not place], title, now)
            if place is None:
                if why:
                    raise Refusal(why)
                place = [now, key, title, ""]
                held.append(place)
                return place, True, ""
            return place, False, why

    def last_project(self, business: str, but: str = "") -> str:
        """The project of the newest item known to be there, `but` aside; '' without one."""
        with self.lock:
            refs = [f[3] for f in sorted(self._held(business, self.clock()), key=lambda f: f[0]) if _REF_RE.fullmatch(f[3]) and f[3].rsplit("-", 1)[0] != but]
        return refs[-1].rsplit("-", 1)[0] if refs else ""

    @staticmethod
    def _title(project: str, title: str) -> str:
        return _digest(project, " ".join(title.casefold().split()).rstrip(".!?:;,\u2026 "))

    def _why_not(self, held: list, title: str, now: float) -> str:
        for at, _key, other, ref in held:
            if other == title and ref:
                return (f"duplicate: {'an item' if ref == self.NO_REF else ref} has this title, filed from the seat {int((now - at) // 60)} minutes ago. "
                        "If this is other work, say in the title how it differs")
        full = []
        for name, limit, window, words in (("hourly_cap", self.per_hour, HOUR_SECONDS, "an hour"), ("daily_cap", self.per_day, DAY_SECONDS, "a day")):
            within = [f for f in held if now - f[0] < window]
            if limit is not None and len(within) >= limit:
                wait = self._minutes(within, limit, window, now) if limit else 0
                full.append((wait or float("inf"), f"{name}: {limit} new items {words} from the seat for this company"
                             + (f"; the next fits in {wait} minutes" if limit else "")))
        # With both used up, the one that lasts longer.
        return max(full, key=lambda f: f[0])[1] if full else ""

    @staticmethod
    def _minutes(held: list, limit: int, window: int, now: float) -> int:
        """Until so many of `held` have left the window that one more fits."""
        leaves = sorted(f[0] for f in held)[len(held) - limit] + window
        return max(1, int((leaves - now) // 60) + 1)

    def give_back(self, business: str, place: list) -> None:
        with self.lock:
            self.filed[business] = [f for f in self.filed.get(business, []) if f is not place]

    def created(self, place: list, ref) -> None:
        """Its item was made now."""
        with self.lock:             # both at once: a snapshot never sees it made and not yet named
            place[0], place[3] = self.clock(), self._ref(ref)

    def unanswered(self, place: list) -> None:
        """It may have been made now: it counts from now."""
        with self.lock:
            place[0] = self.clock()

    def found(self, place: list, ref) -> None:
        """Its item is there: made by an earlier try."""
        with self.lock:
            place[3] = self._ref(ref)

    def _ref(self, ref) -> str:
        return ref if isinstance(ref, str) and _REF_RE.fullmatch(ref) else self.NO_REF

    def snapshot(self, now: float) -> dict:
        """For the state file: times, hashes and refs, never a key or a title."""
        with self.lock:
            kept = {business: [list(f) for f in self._held(business, now)] for business in self.filed}
        return {business: held for business, held in kept.items() if held}

    def restore(self, data: dict, now: float) -> int:
        if not isinstance(data, dict):
            raise ValueError("seat files")
        kept: dict = {}
        for business, values in data.items():
            if not isinstance(business, str) or not isinstance(values, list):
                raise ValueError("seat files")
            for value in values[-24 * MAX_FILE_LIMIT:]:
                if not (isinstance(value, list) and len(value) == 4 and isinstance(value[0], (int, float)) and not isinstance(value[0], bool) and 0 <= value[0] < 1e11
                        and all(isinstance(v, str) and _KEY_RE.fullmatch(v) for v in value[1:3])
                        and isinstance(value[3], str) and (value[3] in ("", self.NO_REF) or _REF_RE.fullmatch(value[3]))):
                    raise ValueError("seat files")
                if 0 <= now - value[0] < DAY_SECONDS:
                    kept.setdefault(business, []).append([float(value[0]), *value[1:]])
        with self.lock:
            self.filed = kept
        return sum(map(len, kept.values()))


class SeatHeld:
    """The new items the guard would not let through yet, whole, in the order
    they came: {business: [args]}. Kept in the broker's state file until
    each is filed, so a refused ticket is late, never lost. `save()` writes
    them down now and says whether that worked (state.py). Without a state
    file nothing is kept, since a restart would lose it."""

    def __init__(self, save=None):
        self.save = save
        self.lock = threading.Lock()
        self.held: dict = {}
        self.ended: dict = {}           # {business: [what became of one that was not filed as asked]}, until VECTOR was told

    def keep(self, business: str, args: dict) -> str:
        """`kept` (on disk; also when the very same one is there already),
        `other` (this key, or this title in the project, waits here with
        something else in it) or `no`."""
        item = {name: args.get(name) for name in HELD_FIELDS}
        with self.lock:
            mine = self.held.get(business, [])
            other = self._like(business, item)
            if other is not None:
                same = all(sorted(other[f] or []) == sorted(item[f] or []) if f == "labels" else other[f] == item[f] for f in ("text", "labels", "tracker", "project"))
                return "kept" if same and SeatFiles._title("", other["title"]) == SeatFiles._title("", item["title"]) else "other"
            if self.save is None or len(json.dumps([self.held, self.ended, item])) > MAX_HELD_BYTES:
                return "no"
            self.held[business] = mine + [item]
        if not self.save():
            self.drop(business, item["key"])
            return "no"
        return "kept"

    def _like(self, business: str, args: dict) -> dict | None:
        """The item waiting here with this key, or this title in the project."""
        title = SeatFiles._title(args["project"], args["title"])
        return next((h for h in self.held.get(business, []) if h["key"] == args["key"] or SeatFiles._title(h["project"], h["title"]) == title), None)

    def waiting(self, business: str, args: dict) -> bool:
        with self.lock:
            return isinstance(args.get("project"), str) and isinstance(args.get("title"), str) and self._like(business, args) is not None

    def first(self, business: str, but=()) -> dict | None:
        """The oldest item waiting, those with a key in `but` aside."""
        with self.lock:
            return next((h for h in self.held.get(business, []) if h["key"] not in but), None)

    def end(self, business: str, key: str, note: str) -> None:
        """This key's item is done with; `note`: how, for VECTOR, when it is not as asked."""
        self.drop(business, key)
        with self.lock:
            if not note:
                return
            self.ended[business] = self.ended.get(business, []) + [note[:200]]

    def put(self, business: str, item: dict) -> None:
        """This key's item is this one from now on, on disk before it is sent."""
        with self.lock:
            self.held[business] = [item if h["key"] == item["key"] else h for h in self.held.get(business, [])]
        if self.save is not None:
            self.save()

    def notes(self, business: str) -> list:
        """As many of the oldest notes as one answer holds (sessions/seattracker.py: 500 characters)."""
        with self.lock:
            return self.ended.get(business, [])[:2]

    def told(self, business: str, count: int) -> None:
        with self.lock:
            self.ended[business] = self.ended.get(business, [])[count:]

    def count(self, business: str) -> int:
        with self.lock:
            return len(self.held.get(business, []))

    def drop(self, business: str, key: str, back: bool = False) -> None:
        """This key's item is done with; `back`: it goes to the end instead."""
        with self.lock:
            mine = self.held.get(business, [])
            self.held[business] = [h for h in mine if h["key"] != key] + [h for h in mine if back and h["key"] == key]

    def snapshot(self, now: float) -> dict:
        with self.lock:
            return {"held": {business: [dict(h) for h in held] for business, held in self.held.items() if held},
                    "ended": {business: list(notes) for business, notes in self.ended.items() if notes}}

    def restore(self, data: dict, now: float) -> int:
        ended: dict = {}
        if isinstance(data, dict) and isinstance(data.get("held"), dict):       # the first day's file held the items alone
            data, ended = data["held"], data.get("ended")
        if not all(isinstance(part, dict) and all(isinstance(b, str) and isinstance(rows, list) for b, rows in part.items()) for part in (data, ended)) \
                or not all(isinstance(note, str) for notes in ended.values() for note in notes):
            raise ValueError("seat held")
        for held in data.values():
            for item in held:
                if not (isinstance(item, dict) and set(item) - {"meant"} == set(HELD_FIELDS) and isinstance(item.get("meant", ""), str) and isinstance(item["key"], str) and _KEY_RE.fullmatch(item["key"])
                        and all(isinstance(item[f], str) and item[f] for f in ("title", "text", "project", "tracker"))
                        and (item["labels"] is None or isinstance(item["labels"], list))):
                    raise ValueError("seat held")
        with self.lock:
            self.held = {business: list(held) for business, held in data.items()}
            self.ended = {business: list(notes) for business, notes in ended.items()}
        return sum(map(len, data.values()))


def reserved_label(name: str) -> bool:
    return bool(_RESERVED_LABEL_RE.fullmatch(name.strip()))


def refused_by(why: str) -> str:
    """The rule that refused a write, in the log's words: never a title, a
    label's name or anything else the write said."""
    said = why.split(":", 1)[0]
    if said in RULES:
        return "title" if "," in said else said
    for start, rule in (("no item ", "no_item"), ("no label ", "no_label"), ("the write is not of a shape", "shape"), ("the item is not of a shape", "shape"),
                        ("this company's tickets live in Linear", "order_linear")):
        if why.startswith(start):
            return rule
    return "refused"


def github_ref(url: str) -> str:
    match = _GITHUB_RE.fullmatch(url)
    return f"{match.group(1)}/{match.group(2)}#{match.group(4)}" if match else ""


class SeatWriter:
    """Takes VECTOR's seat's tracker writes for each business with Plane or Linear, makes them, says how each went.

    `desks`: {"plane": (desk, error type), "linear": (desk, error type)}, the broker's own clients;
    `parse_updates` and `parse_create`: the broker's `parse_plane_updates` and `parse_create_request`;
    `creates`: the broker's daily allowance of created items (`CreateBudget`);
    `files`: the seat's own (`SeatFiles`)."""

    def __init__(self, desks: dict, parse_updates, parse_create, creates, store, businesses, log, sleep=None, clock=time.time, files=None, held=None):
        self.desks = dict(desks)
        self.parse_updates, self.parse_create, self.creates = parse_updates, parse_create, creates
        self.store = store              # (method, path, business, body=None) -> (status, answer): broker.claude_store
        self.businesses = list(businesses)
        self.log = log
        self.files = files if files is not None else SeatFiles(clock=clock)
        self.held = held if held is not None else SeatHeld()
        self.clock, self._held_after = clock, {}        # {business: when its kept items are next tried}
        self._due, self._tries = {}, {}                 # {(business, key): when one kept item is next tried; how often it was refused for good}
        self._here = threading.local()                  # is this thread filing a kept item?
        self.orders = Budget(OWNER_ORDERS_PER_DAY, clock)
        self.stop = threading.Event()
        self._sleep = sleep or self.stop.wait
        self._making = 0                # writes being made now
        self._made = threading.Condition()

    # -- one write -----------------------------------------------------------------

    def answer(self, business: str, op: str, args: dict) -> dict:
        """One write: {"status": "ok", "data"} or {"status": "refused" | "failed", "why"}."""
        if op not in OPS or not isinstance(args, dict):
            return {"status": "refused", "why": "op: one of " + ", ".join(OPS)}
        tracker = args.get("tracker")
        if tracker not in self.desks or business not in getattr(self.desks[tracker][0], "sites", {}):
            return {"status": "failed", "why": f"no_{tracker if tracker in ('plane', 'linear') else 'tracker'}_for_business"}
        desk, error_type = self.desks[tracker]
        if not (isinstance(args.get("key"), str) and _KEY_RE.fullmatch(args["key"])):
            return {"status": "refused", "why": "key: the seat's 32-hex key"}
        try:
            if op == "file":
                if self.held.waiting(business, args) and not self._releasing:
                    return self._keep(business, args, "hourly_cap: it waits already")
                try:
                    return {"status": "ok", "data": self._file(business, tracker, desk, args)}
                except Refusal as refusal:
                    # Over a limit: kept, and filed from here. A limit of 0 is the lab's word that nothing is filed.
                    if refusal.why.split(":", 1)[0] not in ("hourly_cap", "daily_cap") or 0 in (self.files.per_hour, self.files.per_day):
                        raise
                    if self._releasing:
                        raise
                    return self._keep(business, args, refusal.why)
            if op == "order":
                return {"status": "ok", "data": self._order(business, tracker, desk, args)}
            if op == "priority":
                args = {**args, "was": self._priority_free(business, tracker, desk, args)}
            return {"status": "ok", "data": self._update(business, tracker, desk, op, args)}
        except Refusal as refusal:
            return {"status": "refused", "why": refusal.why[:200]}
        except _Failed as failed:
            return {"status": "failed", "why": failed.why[:60]}
        except error_type as error:
            reason = str(getattr(error, "reason", "") or type(error).__name__)
            return {"status": "failed", "why": (f"no_{tracker}_token" if reason == "no_token" else reason)[:60]}

    def _priority_free(self, business: str, tracker: str, desk, args: dict) -> str:
        """The item's priority now. One a person set stays theirs, and the refusal says whose it is. (Plane has no write
        that checks first: a person's change in the same second as the seat's is lost, and Plane's history shows both.)"""
        ref, project = args.get("ref"), args.get("project")
        if not (isinstance(ref, str) and _REF_RE.fullmatch(ref)) or not isinstance(project, str):
            raise Refusal("ref: an item of the company's tracker")
        if args.get("priority") not in PRIORITIES:
            raise Refusal("priority: " + ", ".join(PRIORITIES))
        if not isinstance(args.get("reason"), str) or not args["reason"].strip():
            raise Refusal("reason: why it has this priority")
        if tracker != "plane":
            raise Refusal("this company's tickets live in Linear: the seat sets priorities in Plane only")
        found = desk.priority_word(business, project, ref)
        if found is None:
            raise Refusal(f"no item {ref} in the business's {tracker} (moved or deleted?)")
        if found["unclear"]:
            raise Refusal(f"who set {ref}'s priority ({found['now']}) can't be told: {found['unclear']}")
        if found["who"]:
            raise Refusal(f"{found['who']} set {ref}'s priority to {found['now']}: it is theirs to change")
        return found["now"]

    def _update(self, business: str, tracker: str, desk, op: str, args: dict) -> dict:
        ref, item, project = args.get("ref"), args.get("item"), args.get("project")
        if not (isinstance(ref, str) and _REF_RE.fullmatch(ref)) or not isinstance(item, str) or not isinstance(project, str):
            raise Refusal("ref: an item of the company's tracker")
        reason = args.get("reason") or ""
        tail = f": {reason}" if reason else "."
        update = {"key": f"seat/{args['key']}", "links": [], "state": ""}
        if op == "label":
            label = args.get("label")
            if not isinstance(label, str) or not label.strip():
                raise Refusal("label: a label's name")
            if reserved_label(label):
                raise Refusal(f"label: {label} starts or holds work, the tick's and the founders' to put on")
            update.update(text=f"Labelled \"{label}\" by {WHO}{tail}", ready=label)
        elif op == "priority":
            update.update(text=f"Priority set to {args['priority']} by {WHO}{tail}", order=args["priority"])
        else:
            url = args.get("url")
            named = github_ref(url) if isinstance(url, str) else ""
            if not named:
                raise Refusal("url: a GitHub issue or pull request")
            update.update(text=f"Linked to {named} on GitHub by {WHO}{tail}", links=[{"title": f"GitHub: {named}", "url": url}])
        if tracker == "plane":
            update.update(project=project, item=f"ref:{ref}")      # found by its ref in the project of that identifier
        else:
            team = desk.team_id(business, project)
            if team is None:
                raise Refusal(f"project: no team {project} in the business's Linear")
            update.update(project=team, item=item)
        shaped = self.parse_updates(json.dumps({"updates": [update]}).encode())
        if not shaped:
            raise Refusal("the write is not of a shape the tracker client takes")
        result = desk.updates(business, shaped)[0]
        said = result.get("result")
        if said == "present":
            if op == "priority" and args["was"] != args["priority"]:
                # The comment is there and the priority isn't: that part failed then, or it changed since.
                raise _Failed(f"priority_is_{args['was']}: send it with a new key")
            return {"result": "present", "ref": ref, **({"priority": args["priority"]} if op == "priority" else {})}
        if said not in ("posted", "edited"):
            if result.get("why") == "no_item_for_key":
                raise Refusal(f"no item {ref} in the business's {tracker} (moved or deleted?)")
            raise _Failed(str(result.get("why") or said or "failed"))
        if op == "label":
            done = result.get("ready")
            if done == "no_label":
                raise Refusal(f"no label named {args['label']} in {project}: labels are found, never made (the comment is on the item)")
            if done not in ("ok", "unchanged"):
                raise _Failed(f"label_{done}")
            return {"result": "posted", "ref": ref, "label": done}
        if op == "priority":
            if result.get("order") not in ("ok", "unchanged"):
                raise _Failed(f"priority_{result.get('order')}")
            return {"result": "posted", "ref": ref, "priority": args["priority"]}
        if result.get("links") != "ok":
            raise _Failed(f"link_{result.get('links')}")
        return {"result": "posted", "ref": ref, "links": "ok"}

    def _order(self, business: str, tracker: str, desk, args: dict) -> dict:
        """An owner's word on when an item goes, as the tick's own update
        takes it (`order`), with a comment that says whose word it is."""
        ref, project, order, who = (args.get(key) for key in ("ref", "project", "order", "who"))
        if not (isinstance(ref, str) and _REF_RE.fullmatch(ref)) or not isinstance(project, str):
            raise Refusal("ref: an item of the company's tracker")
        if order not in ORDERS:
            raise Refusal("order: " + ", ".join(ORDERS))
        if tracker != "plane":
            raise Refusal("this company's tickets live in Linear: set the priority there, or its label this-first")
        if not isinstance(who, str) or not who.strip() or len(who) > 80 or "\n" in who:
            raise Refusal("who: whose word it is")
        words = {"this-first": "asked for this first. Only something an alarm says is broken goes before it.",
                 "not-now": "said not now: no ghost takes it until that is taken off.",
                 "clear": "took \"this first\" or \"not now\" off: it goes by its own place again."}
        said = words.get(order) or f"set its priority to {order}."
        reason = args.get("reason") or ""
        update = {"key": f"order/{args['key']}", "links": [], "state": "", "project": project, "item": f"ref:{ref}", "order": order,
                  "text": f"{who.strip()} {said}" + (f" Why: {reason}" if reason else "")}
        shaped = self.parse_updates(json.dumps({"updates": [update]}).encode())
        if not shaped:
            raise Refusal("order: this-first, not-now, clear or a priority")
        if not self.orders.take(business):
            raise Refusal(f"daily_cap: {OWNER_ORDERS_PER_DAY} a day for this company")
        try:
            result = desk.updates(business, shaped)[0]
        except Exception:
            self.orders.give_back(business)
            raise
        made = result.get("result")
        if made == "present":
            self.orders.give_back(business)
            return {"result": "present", "ref": ref, "order": order}
        if made not in ("posted", "edited"):
            self.orders.give_back(business)
            if result.get("why") == "no_item_for_key":
                raise Refusal(f"no item {ref} in the business's {tracker} (moved or deleted?)")
            raise _Failed(str(result.get("why") or made or "failed"))
        if result.get("order") not in ("ok", "unchanged"):
            raise _Failed(f"order_{result.get('order')}")
        return {"result": "posted", "ref": ref, "order": order}

    def _file(self, business: str, tracker: str, desk, args: dict) -> dict:
        title, text, project = args.get("title"), args.get("text"), args.get("project")
        labels = args.get("labels") if isinstance(args.get("labels"), list) else []
        if not all(isinstance(v, str) and v.strip() for v in (title, text, project)):
            raise Refusal("title, text and project: a new item's")
        for label in labels:
            if not isinstance(label, str) or reserved_label(label):
                raise Refusal(f"labels: {label} starts or holds work, the tick's and the founders' to put on")
        item = {"key": f"seat/{args['key']}", "project": project, "title": title,
                "text": f"{text}\n\nFiled directly by {WHO}.", "labels": list(labels), "assignee": "", "link": None}
        shaped = self.parse_create(json.dumps({"items": [item]}).encode())
        if not shaped:
            raise Refusal("the item is not of a shape the tracker client takes (a label of the system's namespaces, or too long)")
        place, new, held_back = self.files.take(business, args["key"], project, title, anywhere=tracker == "linear")
        # Nothing allowed: the tracker is only asked whether this key's item is there (`present`), and makes none.
        allowance = 0 if held_back else self.creates.take(business, 1)
        if not allowance:
            shaped[0]["labels"] = []        # the clients make a missing label first, and asking makes nothing
        try:
            result = desk.create(business, shaped, allowance)[0]
        except self.desks[tracker][1]:      # the client's own, raised before anything was sent (an item's is its result)
            self.creates.give_back(business, allowance)
            if new:
                self.files.give_back(business, place)
            raise
        except Exception:           # any other may come after the item was made (an answer cut short)
            if allowance > 0:
                self.files.unanswered(place)
            elif new:
                self.files.give_back(business, place)
            raise
        made = result.get("result")
        # This try may have made it, for all the tracker said.
        why = str(result.get("why") or "")
        there = bool(_THERE_RE.fullmatch(why))
        unknown = made == "failed" and allowance > 0 and not there and not _NOT_MADE_RE.fullmatch(why)
        if made != "created":
            self.creates.give_back(business, allowance)
        if made == "created":
            self.files.created(place, result.get("ref"))
        elif made == "present" and not new:
            self.files.found(place, result.get("ref"))      # a retry of one that got no answer
        elif unknown:
            self.files.unanswered(place)    # it keeps its place, and the same key again settles it
        elif new and not there:
            self.files.give_back(business, place)
        # else: this retry made nothing, and an earlier try's place stands as it was.
        if made == "refused" and held_back:
            raise Refusal(held_back)
        if made == "refused":
            raise Refusal(f"daily_cap: the business's {result.get('why') or 'daily'} allowance of new items is spent")
        if made not in ("created", "present"):
            raise _Failed(str(result.get("why") or made or "failed"))
        return {"result": made, "ref": result.get("ref"), "url": result.get("url"), "project": project}

    # -- the store -------------------------------------------------------------------

    def once(self, business: str, wait: int = WAIT_SECONDS) -> int:
        """Take the business's waiting writes, make each, post how each went.
        The number taken; -1 when the store has no such route (before it),
        -2 when it did not answer as it should."""
        status, taken = self.store("GET", f"/v1/seat/writes?wait={wait}", business)
        if status == 404:
            return -1
        if status != 200 or not isinstance(taken, dict) or not isinstance(taken.get("writes"), list):
            return -2
        count = 0
        for write in taken["writes"][:8]:
            if not isinstance(write, dict) or not isinstance(write.get("id"), str) or not _WRITE_ID_RE.fullmatch(write["id"]):
                continue
            with self._made:
                if self.stop.is_set():
                    break           # not answered: the store hands it out again, to the next broker
                self._making += 1
            count += 1
            started = time.monotonic()
            args = write.get("args") if isinstance(write.get("args"), dict) else {}
            try:
                result = self.answer(business, write.get("op"), args)
            finally:
                with self._made:
                    self._making -= 1
                    self._made.notify_all()
            # What became of a kept item that was not filed as asked, with the seat's next answer (never an owner's order's).
            notes = self.held.notes(business) if result["status"] == "ok" and write.get("op") != "order" else []
            if notes:
                result = {**result, "data": {**result["data"], "ended": ". ".join(notes)}}
            posted, _answer = self.store("POST", f"/v1/seat/writes/{write['id']}/result", business, result)
            if notes and posted == 200:
                self.held.told(business, len(notes))
            self.log(event="seat_write", by="owner" if write.get("op") == "order" else "coordinator", business=business, op=str(write.get("op"))[:10], tracker=str(args.get("tracker"))[:10],
                     result=result["status"], outcome=str((result.get("data") or {}).get("result") or "")[:10],
                     why=result.get("why", "")[:60] if result["status"] == "failed" else (refused_by(result.get("why", "")) if result["status"] == "refused" else ""),
                     posted=posted, seconds=round(time.monotonic() - started, 1))
        return count

    def _keep(self, business: str, args: dict, why: str) -> dict:
        """The answer to one over the guard: whether it is kept, and what to do."""
        kept = self.held.keep(business, args)
        if kept == "other":
            return {"status": "refused", "why": "duplicate: a kept ticket has this title or key, and is not the same. If this is other work, say in the title how it differs, with a new key"}
        return {"status": "refused", "why": why + (". KEPT with its text: it is filed by itself when there is room, do not send it again" if kept == "kept"
                                                   else ". NOT KEPT: no room to write it down, keep the text and send it again")}

    @property
    def _releasing(self) -> bool:
        return getattr(self._here, "releasing", False)

    def release(self, business: str) -> int:
        """File the kept items there is room for now, the first first; how
        many were. One leaves the list when the tracker has it, or when its
        text is where it can be read (`_ended`); until then it waits, and
        holds up neither the others nor the seat's new writes."""
        filed, tried, began = 0, set(), self.clock()
        while len(tried) < HELD_PASS and self.clock() - began < HELD_PASS_SECONDS and self.clock() >= self._held_after.get(business, 0.0):
            now = self.clock()
            item = self.held.first(business, tried | {key for (whose, key), due in self._due.items() if whose == business and now < due})
            if item is None:
                break
            with self._made:
                if self.stop.is_set():
                    break
                self._making += 1
            ref = ""
            tried.add(item["key"])
            try:
                result = self._again(business, item)
                why = result.get("why", "")
                kind = why.split(":", 1)[0]
                if kind in ("hourly_cap", "daily_cap"):
                    self._held_after[business] = self.clock() + HELD_RETRY_SECONDS
                    break
                mine = (business, item["key"])
                if result["status"] == "ok" or kind == "gone":      # filed now, or by an earlier try and taken away since
                    self.held.end(business, item["key"], f"\"{item['meant']}\" is filed as {(result.get('data') or {}).get('ref')}, not as it was asked: the ticket says why"
                                  if item.get("meant") and result["status"] == "ok" else "")
                else:
                    if result["status"] == "refused" or _FINAL_RE.fullmatch(why):
                        self._tries[mine] = self._tries.get(mine, 0) + 1
                        ref = self._ended(business, item, why)
                        moved = None if ref else self._moved(business, item, why)
                        if moved is not None:
                            self.held.put(business, moved)
                            self._tries.pop(mine, None)
                    if not ref:
                        self.held.drop(business, item["key"], back=True)
                        self._due[mine] = self.clock() + (HELD_AGAIN_SECONDS if self._tries.get(mine, 0) >= HELD_TRIES else HELD_RETRY_SECONDS)
                if ref or result["status"] == "ok" or kind == "gone":
                    self._due.pop(mine, None)
                    self._tries.pop(mine, None)
            finally:
                with self._made:
                    self._making -= 1
                    self._made.notify_all()
            self.log(event="seat_held", by="vector", business=business, result="ended" if ref else result["status"], why=kind[:60],
                     **({"ref": ref} if ref else {}), left=self.held.count(business))
            filed += result["status"] == "ok"
        return filed

    def _again(self, business: str, item: dict) -> dict:
        self._here.releasing = True
        try:
            return self.answer(business, "file", item)
        except Exception as error:   # noqa: BLE001 - an answer cut short: the same key again finds the item
            return {"status": "failed", "why": type(error).__name__}
        finally:
            self._here.releasing = False

    def _ended(self, business: str, item: dict, why: str) -> str:
        """The end of a kept item whose title the seat filed meanwhile: its
        text goes on that ticket as a comment. That ticket's ref, or '' while
        the text is not all there. The other ends are filings: `_moved`."""
        covers = _COVERS_RE.match(why)
        if not covers or item["tracker"] != "plane":
            return ""
        ref, title = covers.group(1), " ".join(item["title"].split())[:80]
        text = f"{WHO} asked for this again as its own ticket, \"{title}\":\n\n{item['text']}"
        updates = [{"key": f"seat/{item['key']}" + (f"/{at}" if at else ""), "project": ref.rsplit("-", 1)[0], "item": f"ref:{ref}", "links": [],
                    "state": "", "text": text[at:at + COMMENT_CHARS]} for at in range(0, len(text), COMMENT_CHARS) if text[at:at + COMMENT_CHARS].strip()]
        shaped = self.parse_updates(json.dumps({"updates": updates}).encode())
        try:
            said = [done.get("result") for done in self.desks["plane"][0].updates(business, shaped)] if shaped else []
        except Exception:   # noqa: BLE001 - no comment yet: tried again later
            said = []
        if len(said) != len(updates) or not set(said) <= {"posted", "present", "edited"}:
            return ""           # not all of it is there: the same keys again add what is missing
        self.held.end(business, item["key"], f"\"{title}\" is not a ticket of its own: {ref} covers it, and has its text")
        return ref

    def _moved(self, business: str, item: dict, why: str) -> dict | None:
        """The item as it can be filed, or None: without its labels and in
        the project the seat last filed in, once its own refused it for good
        HELD_TRIES times. In Linear, whose client takes no item by its ref
        for a comment, one whose title is there says so in its own. It takes
        the kept item's place, so each later try is the same key in the same
        project, and an answer that was lost makes no second one."""
        covers = _COVERS_RE.match(why)
        if covers:
            return {**item, "title": f"{item['title'][:150]} (beside {covers.group(1)})", "meant": item["title"][:80]} if item["tracker"] != "plane" else None
        if self._tries.get((business, item["key"]), 0) < HELD_TRIES:
            return None
        project = self.files.last_project(business, but="" if item["labels"] else item["project"])
        if not project:
            return None
        labels = ", ".join(map(str, item["labels"] or []))
        text = (f"{item['text']}\n\nAsked for in {item['project']}" + (f", with the labels {labels}" if labels else "")
                + f". The tracker did not take it there ({why[:120]}).")
        return {**item, "project": project, "labels": [], "text": text if len(text) < ITEM_CHARS else item["text"], "meant": item.get("meant") or item["title"][:80]}

    def follow(self, business: str) -> None:
        while not self.stop.is_set():
            try:
                self.release(business)
                taken = self.once(business)
            except Exception as error:   # noqa: BLE001 - one bad write never stops the writer
                self.log(event="seat_write", by="coordinator", business=business, result="error", why=type(error).__name__)
                taken = 0
            if taken == -1:
                self._sleep(OLD_STORE_WAIT_SECONDS)
            elif taken == -2:
                self._sleep(10)
            elif taken == 0:
                self._sleep(1)

    def stopping(self) -> None:
        """No write is begun from now on."""
        with self._made:
            self.stop.set()

    def drain(self, timeout: float) -> bool:
        """Wait for the writes being made, so the last state written has them."""
        with self._made:
            return self._made.wait_for(lambda: not self._making, timeout)

    def start(self) -> list:
        threads = [threading.Thread(target=self.follow, args=(b,), name=f"seat-writes-{b}", daemon=True) for b in self.businesses]
        for thread in threads:
            thread.start()
        return threads


class _Failed(Exception):
    """The tracker did not do it (not a refusal): said as `failed`."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why
