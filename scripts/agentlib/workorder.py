"""Which ticket is next: one order for what grooming promotes and for what a
ghost starts (docs/lead.md, "Which ticket is next").

Until 2026-12-17 there were two. Grooming (`groom.order_key`) read the
tracker's priority fifth, after how many items wait on it, the weekly cycle
and the owner's ask, and put the system's own unaccepted proposals in front of
every other item when they shared a word with goals.md. The start line
(`Planner.start_new_work`) did not read it at all: the oldest start label went
first. An urgent ask of the owner's, in this week's cycle with three items
waiting on it, stood behind an unmarked proposal that said "company page".

Now both sort by `Order.key`. Best first:

  0. live harm: a critical alert of the event bus confirmed it and is still
     open (code read the severity; nothing a ghost wrote makes one), or a
     doctor finds a default branch red right now (Planner.red_main);
  1. "this first": the label FIRST on its tracker item;
  2. a due date past its latest safe start (the date, less the slow-case time
     for its size, less SPARE_DAYS), the earliest first; one that passed more
     than DUE_GRACE_DAYS ago counts for nothing and is asked about;
  3. the tracker's priority: urgent, high, medium, none, low (low is a
     person's "later", so it stands behind what nobody marked). Where no
     person set one, what the system suggested (the label `suggested:...`);
  4. the system's own proposals nobody accepted: they fill writers nothing
     else can use, so they stand behind everything, whatever they say (one a
     person marked "this first" is that person's, and goes by 1).

An item a person marked "not now" (the label NOT_NOW) is in none of these: it
is not promoted, and a copy of it waits unstarted, until the label is off.

A blocker inherits the best place among the open items that wait on it, and on
them in turn; how many wait does not matter. Ties: what the owner asked for,
then this week's cycle, then next week's, then the oldest, then the name.

`Order.why` says in one plain sentence, for a founder, why a ticket is next.

business.yml `work_order: before` puts both sorts back as they were.

Pure: no clock of its own, no network, no model. Standard library only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

__all__ = ["RANKED", "BEFORE", "CHOICES", "FIRST", "NOT_NOW", "WORDS", "PRIORITY", "CYCLE", "SLOW_DAYS", "SPARE_DAYS", "DUE_GRACE_DAYS", "ALARM_HOURS", "HARM", "PICKED", "DUE", "REST", "FILLER",
           "SUGGESTED", "FROM_ALERT", "FROM_DOCTOR", "Facts", "Order", "latest_start", "size_of", "from_bus", "critical_alert", "date_passed", "alert_priority", "priority_of",
           "day_of", "capped", "reserved", "suggested_label", "suggested_in", "carried", "line", "without_line", "read_line"]

# business.yml `work_order`.
RANKED, BEFORE = "ranked", "before"
CHOICES = (RANKED, BEFORE)

# The label a person puts on a tracker item to have it done first. A filing of
# a ghost's or a job's never carries it (agentlib/ticketshape.py).
FIRST = "this-first"
# ... and the one that holds it: neither promoted nor started until it is off.
NOT_NOW = "not-now"
# What an update may say of when an item goes (trackers.update `order`; broker.py `ORDER_WORDS`).
WORDS = (FIRST, NOT_NOW, "clear", "urgent", "high", "medium", "low", "none")

# The label of a priority the system suggests: never the tracker's own field,
# which stays a person's word. A person's priority always wins over it. A
# ghost's or a job's own words make `medium` at most (`capped`); `high` and
# `urgent` come only from a severity code read (an alert's, the doctor's).
SUGGESTED = "suggested:"
FROM_ALERT = {"critical": "urgent", "warning": "medium", "info": "low"}
FROM_DOCTOR = {"block": "high", "slow": "medium"}

PRIORITY = {"urgent": 0, "high": 1, "medium": 2, "none": 3, "low": 4}
CYCLE = {"current": 0, "next": 1}

# The slow case for each size, in days, and the days kept spare after it: a
# dated ticket is late to start once fewer than these are left. Starting
# values, not measured per size yet.
SLOW_DAYS = {"S": 2, "M": 5, "L": 8}
SPARE_DAYS = 5
# A due date that passed counts this many days more; after that it is asked about.
DUE_GRACE_DAYS = 2
# An alarm's ticket counts as live harm while its incident is open. With a
# broker that does not say which are, only this long after it was filed.
ALARM_HOURS = 24

# ASKED: what VECTOR asked for on its rounds (docs/sessions.md, "VECTOR's rounds"). A person's own word, "this first" or
# a date that has to be made, goes before it.
HARM, PICKED, DUE, ASKED, REST, FILLER = range(6)

_DAY = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
# The words the broker's router writes into an alert's ticket from its facts
# (broker/relay.py `lab_alert_ticket` and the cloud's).
_CRITICAL = re.compile(r"\bThe (?:lab )?alert [^\n]{1,200}? fired \(severity critical\)")
_SEVERITY = re.compile(r"\bThe (?:lab )?alert [^\n]{1,200}? fired \(severity ([a-z]{1,20})\)")
_EVENT_KEY = re.compile(r"\Aghost/[0-9]{1,15}/event/[1-9]\Z")


def day_of(value) -> str:
    """A date as the tracker gives it (YYYY-MM-DD), or ''."""
    text = str(value or "")[:10]
    if not _DAY.match(text):
        return ""
    try:
        date.fromisoformat(text)
    except ValueError:
        return ""
    return text


def priority_of(value) -> str:
    return value if value in PRIORITY else "none"


def size_of(risk: str) -> str:
    """S, M or L, from the first word of a ticket's "Size and risk" ("Small:
    ...", "S, low risk"); M when it does not say."""
    found = re.match(r"\W*(small|medium|large|s|m|l)\b", str(risk or ""), re.I)
    return found.group(1)[0].upper() if found else "M"


def latest_start(due: str, size: str) -> str:
    """The last day a ticket due on `due` can start and still be safe, or ''."""
    if not day_of(due):
        return ""
    return (date.fromisoformat(day_of(due)) - timedelta(days=SLOW_DAYS.get(size, SLOW_DAYS["M"]) + SPARE_DAYS)).isoformat()


def date_passed(due: str, today: str) -> bool:
    """Did this due date pass longer ago than DUE_GRACE_DAYS? Then it is a
    question ("is it still true?"), not a reason to go first: 11 of the 12
    dates on tickets nobody had started on 2026-12-17 were the ends of weeks
    long over."""
    return bool(day_of(due) and day_of(today)) and date.fromisoformat(day_of(due)) < date.fromisoformat(day_of(today)) - timedelta(days=DUE_GRACE_DAYS)


def from_bus(key) -> bool:
    """Did the event bus file it? Its key says so, and only the tick writes one."""
    return bool(_EVENT_KEY.match(str(key or "")))


def critical_alert(key, text: str) -> bool:
    """Is this the ticket the event bus filed for a critical alert? Its key
    says the bus filed it (only the tick writes one), and its words, built by
    code from the alert's facts, say the severity."""
    return from_bus(key) and bool(_CRITICAL.search(str(text or "")))


def alert_priority(text: str) -> str:
    """What an alert's severity suggests, from the words the event bus wrote
    into its ticket, or ''. Only for a ticket the bus filed."""
    found = _SEVERITY.search(str(text or ""))
    return FROM_ALERT.get(found.group(1), "") if found else ""


def capped(value) -> str:
    """A priority a model asked for, as it may count: medium at most, ''
    for none or a word that is not one."""
    return {"urgent": "medium", "high": "medium", "medium": "medium", "low": "low"}.get(value, "") if isinstance(value, str) else ""


def reserved(label) -> bool:
    """A label only a person (`this-first`, `not-now`) or code (`suggested:...`) gives."""
    name = str(label or "").casefold().strip()
    return name in (FIRST, NOT_NOW) or name.startswith(SUGGESTED)


def suggested_label(value: str) -> list:
    return [SUGGESTED + value] if value in PRIORITY and value != "none" else []


def suggested_in(labels) -> str:
    """The priority an item's labels suggest: the highest, or ''."""
    found = {str(label).casefold().removeprefix(SUGGESTED) for label in labels or () if str(label).casefold().startswith(SUGGESTED)} & set(PRIORITY)
    return min(found - {"none"}, key=PRIORITY.get, default="")


def carried(f: "Facts") -> tuple[dict, list]:
    """(tracker fields, labels) a ticket hands to the one that replaces it or
    to its parts: what people and code said of it."""
    fields = {**({"priority": f.priority} if priority_of(f.priority) != "none" else {}), **({"due": f.due} if day_of(f.due) else {}),
              **({"cycle": f.cycle} if f.cycle in CYCLE else {})}
    return fields, ([FIRST] if f.first else []) + (suggested_label(f.suggested) if priority_of(f.priority) == "none" else [])


_LINE = re.compile(r"(?m)^Order when filed: (.{1,200})\.$")


def line(f: "Facts") -> str:
    """The line of a GitHub copy's footer that says what its item was marked
    when it was filed, or ''. The start line reads the item itself; this is
    for a person, and for a tick that could not read the tracker."""
    said = ([f"marked {f.priority}"] if priority_of(f.priority) != "none" else [f"suggested {f.suggested}"] if f.suggested in PRIORITY else []) \
        + (["this first"] if f.first else []) + ([f"due {f.due}"] if day_of(f.due) else []) \
        + ([f"{'this' if f.cycle == 'current' else 'next'} week's cycle"] if f.cycle in CYCLE else [])
    return f"Order when filed: {', '.join(said)}." if said else ""


def without_line(body: str) -> str:
    return re.sub(r"(?m)^Order when filed: .{1,200}\.\n?", "", body).rstrip("\n")


def read_line(footer: str) -> dict:
    """`line` read back, as Facts' fields; {} without one. The caller hands it
    only the footer the system wrote, never the words above it."""
    found = _LINE.findall(str(footer or ""))
    if not found:
        return {}
    out: dict = {}
    for part in found[-1].split(", "):
        word, _, value = part.partition(" ")
        if word == "marked" and value in PRIORITY:
            out["priority"] = value
        elif word == "suggested" and value in PRIORITY:
            out["suggested"] = value
        elif part == "this first":
            out["first"] = True
        elif word == "due" and day_of(value):
            out["due"] = day_of(value)
        elif part in ("this week's cycle", "next week's cycle"):
            out["cycle"] = "current" if word == "this" else "next"
    return out


@dataclass(frozen=True)
class Facts:
    """What the order reads of one ticket. `ref` names it in words (ACME-12,
    app#7); `created_at` is an ISO time, `number` the last tie-break."""
    ref: str
    priority: str = "none"
    suggested: str = ""
    harm: bool = False
    first: bool = False
    due: str = ""
    size: str = "M"
    asked: bool = False
    cycle: str = ""
    created_at: str = ""
    number: int = 0
    filler: bool = False
    not_now: bool = False
    # Its place among what VECTOR asked for now, from 0; None when it asked for nothing here.
    vector: int | None = None
    # A founder proposed it in a channel, as the session store signed (never the item's own words, which anyone may write).
    founder: bool = False
    # VECTOR's seat accepted it when it filed it (docs/lead.md, "Accepted when it is filed").
    filed_yes: bool = False

    @property
    def picked(self) -> bool:
        """A person said this one first: marked so, or a founder's own ask. It goes ahead of the pile, past the
        counts that keep the pile small (`open_at_once`, `per_tick`), and past no check."""
        return (self.first or self.founder) and not self.not_now

    @property
    def soon(self) -> bool:
        """The owner asked for it, or VECTOR's seat filed it with its own yes, and nobody marked it low: a few of these a round
        go first (`few`)."""
        return (self.asked or self.filed_yes) and not self.not_now and not self.filler and self.priority != "low"


# How many of `Facts.soon` go before the rest in one round, once into the waiting room (past `open_at_once`) and once to a
# writer. Two, by the 70 rounds of 27 December 2026: half of them started 7 new tickets or more (512 in all), the seat filed
# 15 to 43 tickets a day that week (0.6 a round at most; 12 in its busiest hour, which two a round take in two hours), and at
# most 9 of the owner's own asks waited for room at once. So of seven starts at most two go this way, on most rounds none.
# The number itself is policy.yml's `watchdog.owner_ask_per_tick` (planner.soon_places); this is its default.
SOON_PLACES = 2


# What holds a ready ticket that no free place would start, by the planner's rule for its wait, in the words of `out_of_count`.
BEYOND = {"wait_for_second": "for a second company's approval", "finished_before": "for the pull request of a change that is written already"}
NOT_THERE = "until work may start on our own Git server"


def beyond_places(wait: dict, not_there: str) -> str:
    """What this wait of a ready ticket is for when no free place ends it, else ''. `not_there`: forgestarts.HELD. A read to
    try again, an account or an infrastructure hold ends within hours and is not one."""
    if wait.get("kind") != "queued":
        return ""
    return BEYOND.get(wait.get("rule") or "") or (NOT_THERE if not_there in str(wait.get("why") or "") else "")


def out_of_count(tracker: str, held: dict, places: int) -> str:
    """The plan's sentence on them. `held`: {repository: {why: count}}."""
    def one(name: str) -> str:
        whys = sorted(held[name].items(), key=lambda kv: (-kv[1], kv[0]))
        return f"{sum(held[name].values())} in {name} (" + ", ".join(f"{n} wait {why}" for why, n in whys) + ")"
    names = sorted(held, key=lambda name: (-sum(held[name].values()), name))
    return (f"Ready tickets from {tracker} that no free place would start, so each counts against the {places} places (open_at_once) of its own repository "
            f"only: {'; '.join(map(one, names))}.")


def few(keys: list, facts, group, places: int) -> list:
    """The first `places` of `keys`, in their order, that are `soon` and that nothing puts in front already.
    `facts(key)` -> Facts, `group(key)` -> its group in the one order."""
    return [k for k in keys if group(k) not in (HARM, PICKED) and facts(k).soon][:places]


def few_first(keys: list, chosen: list, group) -> list:
    """`keys` in their order, but `chosen` right behind live harm and what a person said first."""
    ahead, mine = [k for k in keys if group(k) in (HARM, PICKED)], {id(k) for k in chosen}
    return ahead + chosen + [k for k in keys if id(k) not in mine and group(k) not in (HARM, PICKED)]


class Order:
    """The order of one tick. `waits`: {ref: the refs it waits on}, of every
    open item read; `facts`: {ref: Facts} of the same items. `today`: the
    business's day, YYYY-MM-DD. `score` ({ref} -> number; agentlib/worth.py
    `Line.score`): the rest goes by worth, higher first, where a person's
    urgent still goes before it and their low after it. Tickets worth the same
    go by the priority they carry, as without a score: until the lead has read
    what a ticket is worth, a person's high still goes before an unmarked one.
    `known` (ref -> bool; `Line.known`): whether its worth was read at all."""

    def __init__(self, today: str, facts: dict | None = None, waits: dict | None = None, score=None, known=None):
        self.today = day_of(today)
        self.score = score
        self.known = known or (lambda _ref: True)
        self.plain = Order(today, facts, waits) if score is not None else None
        self.facts = dict(facts or {})
        self.waiting: dict[str, list] = {}
        for ref, blockers in (waits or {}).items():
            for blocker in blockers or ():
                if blocker != ref:
                    self.waiting.setdefault(blocker, []).append(ref)

    @staticmethod
    def mark(f: Facts) -> str:
        """What it counts as: a person's priority, else the system's suggestion."""
        return priority_of(f.priority) if priority_of(f.priority) != "none" else priority_of(f.suggested)

    def own(self, f: Facts) -> tuple:
        """Its place by its own facts: (group, the latest safe start in the
        dates' group, else '', its priority)."""
        rank = PRIORITY[self.mark(f)]
        if f.filler and not f.picked and f.vector is None:
            return (FILLER, "", rank)
        if f.harm:
            return (HARM, "", rank)
        if f.picked:
            return (PICKED, "", rank)
        start = latest_start(f.due, f.size)
        if start and self.today and start <= self.today and not date_passed(f.due, self.today):
            return (DUE, start, rank)
        if f.vector is not None:
            return (ASKED, "", f.vector)
        if self.score is not None:
            own = priority_of(f.priority)
            return (REST, "", 0 if own == "urgent" else 2 if own == "low" else 1)
        return (REST, "", rank)

    def group(self, f: Facts) -> int:
        """HARM to FILLER: which of the order's groups it stands in."""
        return self.lifted(f)[0][0]

    def lifted(self, f: Facts) -> tuple:
        """(its place, the item that gave it): its own, or the best among the
        open items that wait on it, and on them in turn ('' when its own is as
        good). A proposal nobody accepted is not lifted."""
        best, by = self.own(f), ""
        if best[0] == FILLER:
            return best, by
        seen, ahead = {f.ref}, sorted(self.waiting.get(f.ref, ()))
        while ahead:
            ref = ahead.pop(0)
            if ref in seen:
                continue
            seen.add(ref)
            other = self.facts.get(ref)
            if other is None or other.not_now or (other.filler and not other.picked and other.vector is None):
                continue
            place = self.own(other)
            if place < best:
                best, by = place, ref
            ahead += sorted(self.waiting.get(ref, ()))
        return best, by

    def key(self, f: Facts) -> tuple:
        return (*self.lifted(f)[0], -self.score(f.ref) if self.score is not None else 0,
                self.plain.lifted(f)[0] if self.plain is not None else (), 0 if f.asked else 1, CYCLE.get(f.cycle, 2), f.created_at or "~", f.ref.rstrip("0123456789"), f.number)

    def why(self, f: Facts, behind: int = 0, soon: bool = False) -> str:
        """One plain sentence for a founder: why this ticket is next, with
        `behind` other ready tickets after it. No reference, no rule's name.
        `soon`: it had one of the round's few places (`few`)."""
        (group, _start, rank), by = self.lifted(f)
        soon = soon and group not in (HARM, PICKED)
        if self.plain is not None and group == REST and rank == 1 and not self.known(f.ref) and not soon:
            return self.plain.why(f, behind)      # nobody has read its worth yet: it goes by its marks
        who = self.facts[by] if by else f
        tie = ("the owner asked for it" if f.asked else "it is planned for this week" if f.cycle == "current" else "it is planned for next week" if f.cycle == "next"
               else "")
        if soon:
            said = "the owner asked for it" if f.asked else "it was accepted when it was filed"
        elif group == FILLER:
            said = "a writer was free and nothing accepted could use it"
        elif group == HARM:
            said = "another ticket waits on it, one for something an alarm says is broken right now" if by else "an alarm says what it fixes is broken right now"
        elif group == PICKED:
            said = "another ticket waits on it, one that was asked for first" if by else "it was asked for first"
        elif group == DUE:
            day = date.fromisoformat(who.due)
            when = f"{'was' if who.due < self.today else 'is'} due {day.day} {day:%B}"
            said = (f"another ticket waits on it, one that {when}" if by else f"it {when}") + ("" if who.due < self.today else " and has to start now to make it")
        elif group == ASKED:
            said = "another ticket waits on it, one VECTOR asked for now" if by else "VECTOR asked for it now"
        elif self.score is not None and rank == 1:
            said = "it is worth the most for its size of what is ready"
        elif rank != PRIORITY["none"] or self.score is not None:
            name = self.mark(who)
            how = f"marked {name}" if priority_of(who.priority) != "none" else f"the system suggests is {name}"
            said = f"another ticket waits on it, one {how}" if by else f"{f'it is marked {name}' if priority_of(who.priority) != 'none' else f'the system suggests it is {name}'}, and {tie or 'it has waited longest of those'}"
        elif by:
            said = "another ticket waits on it"
        else:
            said = tie or "it has waited longest of the tickets no one has marked"
        after = f" {behind} other ready ticket{'s' if behind != 1 else ''} come{'s' if behind == 1 else ''} after it." if behind > 0 else ""
        return f"Next because {said}.{after}"
