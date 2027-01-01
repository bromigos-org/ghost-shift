"""How much one pass of the lead reads (docs/lead.md, "How much one pass
reads"): as many items as fit in its time, by the time the last ones took.

Until 2026-12-22 each pass had its own number (3 cards, 6
questions, 8 tickets to size, 12 facts, 12 stopped tickets), all set by
builders, none for a failure. A card takes about 3 seconds, so a pass of 3
read for about 6 seconds and then waited five minutes: 297 of 475 passes over
the cards from 15 to 22 December ended at their number.

A pass ends when everything is read (`all`), when the next item would not fit
in PASS_SECONDS (`time`), when the broker takes nothing more (`queue_full`,
`ids_full`, `unreachable`, or REFUSALS refused in a row: reading on would only spend the models on what
cannot be handed over; `paused`: the lab is busy), or at RUNAWAY items (`runaway`), the one ceiling, for
a list that never empties. An item with nothing to read (its pass answers
'') counts for neither. One that was read and still waits (no answer, refused,
undecided) is read after the rest in the next pass, so it cannot keep the
others waiting."""

from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo

PASS_SECONDS = 300.0              # a pass's time: what every pass waited between two before
RUNAWAY = 100                     # items in one pass, whatever they take: 100 of the quickest (3 s) are 300 s
AGAIN_SECONDS = 5.0               # after a pass that ran out of time with more waiting; otherwise the pass's own wait
REFUSALS = 3                      # as many refused one after the other end the pass: the next would be too
MEASURED = 20                     # the last items the typical time is worked out from
# How long a pass waits for the lab's quick answer (`lab_seconds`); a call someone waits on keeps `model_seconds`. 90 s until
# 2026-12-23. An answer is short (half are 85 tokens, 99 in 100 under 400), so nearly all of it is the wait for the first
# token, 162 s at the 99th percentile with ten answers at once (vLLM, 13:00 to 13:35 PT). Of 1,405 quick calls in ten hours
# 46 were given up at 90 s, and of those still open at 60 s half ended within the next 30: at 180 s about 6 would be left.
LAB_SECONDS = 180.0
# What the broker says when nothing more can be handed over now, and what that is called here.
NO_ROOM = {"full": "queue_full", "queue_full": "queue_full", "ids_full": "ids_full", "unreachable": "unreachable",
           "paused": "paused"}


PACIFIC = ZoneInfo("America/Los_Angeles")


def pacific(at: float, now: float, about: str = "about ") -> str:
    """A time for the owner, in Pacific time: "about 1:59 PM Pacific" when it is
    still today there, else with its day ("Saturday, Dec 26, about 1:59 PM
    Pacific"). On 2026-12-23 "about 21:59 UTC" was read as today; it was three days on."""
    then, today = datetime.fromtimestamp(at, PACIFIC), datetime.fromtimestamp(now, PACIFIC)
    day = "" if then.date() == today.date() else f"{then:%A}, {then:%b} {then.day}, "
    return f"{day}{about}{then.hour % 12 or 12}:{then:%M} {'AM' if then.hour < 12 else 'PM'} Pacific"


def full(at: float) -> str:
    """A time with its day, for a reader that must not guess it: "Wednesday, December 23, 2026, 4:13 AM Pacific"."""
    then = datetime.fromtimestamp(at, PACIFIC)
    return f"{then:%A}, {then:%B} {then.day}, {then.year}, {then.hour % 12 or 12}:{then:%M} {'AM' if then.hour < 12 else 'PM'} Pacific"


def refused(result: str) -> bool:
    """The broker would not have this one (its words in lead.py `leave`), or
    no reading of it could be had at all, in each pass's own word."""
    return result in ("refused", "not_taken", "too_large", "no_answer", "no_reading", "unreadable", "unsure") or result.startswith("answered_")


def lab_seconds(settings) -> float:
    return max(float(settings.model_seconds), LAB_SECONDS)


class PassTime:
    """One pass's room, and what it learned for the next."""

    def __init__(self, log=None, event: str = "", clock=time.monotonic, seconds: float = PASS_SECONDS):
        self.log, self.event, self.clock, self.seconds = log, event, clock, seconds
        self._took: deque = deque(maxlen=MEASURED)
        self._lock = threading.Lock()
        self._before: dict = {}           # how often an item was read, by its key, while it waits
        self.begin()

    def begin(self) -> None:
        self._began, self.read, self.moved, self.ended, self._refused = self.clock(), 0, 0, "", 0

    @staticmethod
    def key(entry):
        return entry.get("key") if isinstance(entry, dict) else entry

    def turn(self, waiting: list) -> list:
        """The waiting items in the order to read them: those read before
        after the rest, the oftenest at the end."""
        with self._lock:
            here = {self.key(entry) for entry in waiting}
            self._before = {key: times for key, times in self._before.items() if key in here}
            return sorted(waiting, key=lambda entry: self._before.get(self.key(entry), 0))

    def typical(self) -> float:
        """The middle one of the last items' times; 0 with none yet."""
        with self._lock:
            took = sorted(self._took)
        return took[len(took) // 2] if took else 0.0

    def room(self) -> bool:
        """May the pass start one more item? The first always."""
        if self.ended:
            return False
        if self.read >= RUNAWAY:
            self.ended = "runaway"
        elif self.read and self.clock() - self._began + self.typical() > self.seconds:
            self.ended = "time"
        return not self.ended

    def start(self) -> float:
        with self._lock:
            self.read += 1
        return self.clock()

    def took(self, began: float, result: str = "", key=None) -> None:
        """One item ended: how long it took, and whether the broker still
        takes. '' is an item with nothing to read; `error` one that raised."""
        with self._lock:
            if not result:
                self.read -= 1
                return
            self._took.append(max(0.0, self.clock() - began))
            self._before[key] = self._before.get(key, 0) + 1
        if result in NO_ROOM:
            self.ended = NO_ROOM[result]
        self._refused = self._refused + 1 if refused(result) else 0
        if self._refused >= REFUSALS:
            self.ended = "refused"
        if result in ("queued", "known", "decided", "recorded"):
            self.moved += 1

    def each(self, waiting: list, handle) -> int:
        """`handle` over the waiting items while there is room; how many
        were read. Its answer is the broker's word, or the pass's own."""
        self.begin()
        left = self.turn(waiting)
        while left and self.room():
            entry = left.pop(0)
            began = self.start()
            result = "error"
            try:
                result = handle(entry)
            finally:
                self.took(began, result, self.key(entry))
        self.end(len(left))
        return self.read

    def end(self, left: int) -> None:
        """The pass is over, with `left` items it did not come to."""
        self.left = left
        self.ended = self.ended or "all"
        if self.read and self.log is not None and self.event:
            self.log.say(event=f"{self.event}_pass", read=self.read, left=self.left, ended=self.ended, seconds=round(self.clock() - self._began, 1),
                         typical=round(self.typical(), 1))

    def wait(self, otherwise: float) -> float:
        """Until the next pass: straight on only when time ended this one
        and it moved something, never a quick loop of failures."""
        return AGAIN_SECONDS if self.ended == "time" and self.left and self.moved else otherwise
