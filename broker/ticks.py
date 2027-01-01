"""Which of a business's two ticks counts: GitHub's or its own forge's
(docs/security.md, "Whose tick counts").

A business whose engine moves to the lab's forge has a tick on both sides for
a while. One switch in the configuration, `tick`, says whose counts:

  github   GitHub's tick. The forge's is refused everywhere. Also what no
           switch means, and any value that is not one of these three or
           cannot work (`said` then says why).
  shadow   GitHub's tick. The forge's shadow (`tick_shadow`, a file of its
           own) may ask the reads in SHADOW_READS, and nothing else.
  forge    The forge's tick (`tick`) and its session run (`sessions`).
           GitHub's two are refused, from the moment the switch is read: a
           tick that began before it too.

When the side that counts changes, neither side's tick is let in for
HANDOVER_SECONDS: one of the other side that was told yes (TURN_ROUTE) just
before may still be acting. That run alone may go on with its routes, so what
it did is said here, and the new side is not given it again. The moment of the
change is kept over a restart (`Doors`).

There is no value for both, and no route changes it: it is the lab's
configuration, a merged change there.

The two sides' files are apart: on the forge the tick, its session run and
the shadow are three workflow files (forgeid.py ROUTES), so a switch lets in
the runs of one side's files and nobody else's. Being the tick opens no other
right: a run's ticket and a run's ledger lines are routes of their own, and
no file may be listed for one of those and be a tick too (forgeid.py `parse`).

Pure but for the counts in memory: no network. Standard library only.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

__all__ = ["SWITCHES", "SHADOW_READS", "TURN_ROUTE", "GITHUB_ROUTE", "SHADOW_GITHUB_SECONDS", "LEFTOVER_SECONDS", "NOT_TO_FINISH", "Switch", "ForgeClaims", "Doors", "HANDOVER_SECONDS", "HANDOVER", "read_switch", "allows"]

SWITCHES = ("github", "shadow", "forge")
# Asked by a tick before it acts: is it still the one that counts? Reads nothing and changes nothing.
TURN_ROUTE = "/v1/tick/turn"
# The forge's tick, and its shadow: one token that reads the repositories still at GitHub (broker.py `tick_github`).
GITHUB_ROUTE = "/v1/tick/github"
# A Plan reads GitHub 700 to 900 times, of the 5,000 an hour the scheduled jobs' App has. GitHub's tick has an App of its own; a
# shadow beside it at six an hour would leave the scheduled jobs nothing. So a business's shadow gets one token in this time.
SHADOW_GITHUB_SECONDS = 55 * 60
# A scheduled run that began at GitHub before the switch files its digest there. For so long after the switch the tick may
# still look for one, in the business's own control repository, though that has moved (broker.py `tick_github`).
LEFTOVER_SECONDS = 48 * 3600
# What a tick of the side that has just been switched off can't have, though it may still say what it did (`Doors.may_finish`).
NOT_TO_FINISH = (TURN_ROUTE, GITHUB_ROUTE)
# What a shadow tick may ask: the ledgers, the kept runs and the Plan's kept answers in the session store, the lab
# forge's repositories with who wrote and who edited their tickets, and a token that reads those still at GitHub. Each only reads, in the broker and behind it. A route not here is refused, whatever it is called:
# `/v1/lead/pending` looks like a read and is not one (a request it serves goes to the back of the line, so a shadow's
# ask would cost the real tick its turn).
# Without the origins the engine reads no ticket of a repository that moved (control#5595), and a shadow then proves nothing: seen
# in the sandbox, December 27, 2026. `texts/unseen`, `origins/keep` and `origins/end` write, and stay out.
# Without what runs on the forge now (`chain/show`) a plan starts nothing that runs there, so a shadow could never be held
# against the tick that counts. `chain/kept` lets kept work go as well as listing it, and stays out.
# The bus's pull request events (GitHub's and the lab forge's) and the shells' free places: read by a cursor the asker brings, and
# from one fixed query. Without them a shadow plans from other facts than the tick that counts (agents' first, December 28, 2026).
SHADOW_READS = ("/v1/sessions/ledger/read", "/v1/sessions/runs/read", "/v1/sessions/plan-answers/read", "/v1/forge/read",
                "/v1/sessions/forge/origins/read", "/v1/sessions/forge/texts", "/v1/sessions/forge/texts/words", "/v1/chain/show",
                "/v1/sessions/bus/pull-requests", "/v1/sessions/bus/lab-pulls", "/v1/shell-places", GITHUB_ROUTE)

KEEP_SECONDS = 86400
# A tick's job ends within 30 minutes (tick.yml), and a cancelled one within five more.
HANDOVER_SECONDS = 35 * 60
HANDOVER = "the_other_sides_tick_may_still_act"


@dataclass(frozen=True)
class Switch:
    side: str = "github"
    # Why the configuration's word was not taken, or ''.
    said: str = ""


class ForgeClaims(dict):
    """The claims the broker writes for a tick on the forge, in the words of
    GitHub's (which the routes read and the log shows). Only the broker makes
    one, after `forgeid.check`: a token's own claims are a plain dict, so
    none can pass for this. `kind` is the forgeid.py route it came by."""

    def __init__(self, kind: str, **claims):
        super().__init__(claims)
        self.kind = kind


def read_switch(raw, routes: set, named: bool = True, ledgers_ready: bool = False) -> Switch:
    """The switch a configuration's value means. `named`: there was one.
    `routes`: the forgeid.py routes the business's forge is configured for.
    `ledgers_ready`: the store can tell a forge run's number from GitHub's."""
    if not named:
        return Switch()
    if not isinstance(raw, str) or raw not in SWITCHES:
        return Switch(said=f"`tick` is {str(raw)[:40]!r}, which is none of {', '.join(SWITCHES)}: GitHub's tick counts")
    if raw == "shadow" and "tick_shadow" not in routes:
        return Switch(said="`tick` is shadow and the forge has no workflow file for `tick_shadow`: GitHub's tick counts, and no shadow is let in")
    for needed in ("tick", "sessions"):
        if raw == "forge" and needed not in routes:
            return Switch(said=f"`tick` is forge and the forge has no workflow file for `{needed}`: GitHub's tick counts")
    if raw == "forge" and not ledgers_ready:
        return Switch(said="`tick` is forge and the session store cannot tell a forge run's number from GitHub's yet: GitHub's tick counts")
    return Switch(raw)


def allows(switch: str, side: str, kind: str, route: str, session_routes=()) -> str:
    """'' when a tick of this side (`github`, `forge`) and kind (`tick`,
    `sessions`, `tick_shadow`) may use `route` now, else why not. The reason
    names the side that is refused."""
    if side == "github":
        return "githubs_tick_is_off" if switch == "forge" else ""
    if kind == "tick_shadow":
        if switch != "shadow":
            return "forges_shadow_is_off"
        return "" if route in SHADOW_READS else "forges_shadow_only_reads"
    if switch != "forge":
        return "forges_tick_is_off"
    if kind == "sessions":
        return "" if route in session_routes else "forges_session_run_has_no_such_route"
    return "" if kind == "tick" else "forges_run_is_no_tick"


def _utc(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Doors:
    """Who was let in as a business's tick and who was not, since this broker
    started: for `/v1/observe` and the shift doctor's `tick_switch`."""

    def __init__(self, clock=time.time):
        self.clock, self.since = clock, clock()
        self._lock = threading.Lock()
        self._in: dict = {}        # (business, side) -> when last
        self._out: dict = {}       # (business, side, why) -> [first, last, count, run]
        self._tried: dict = {}     # business -> [when the broker started a dead tick, what it did, told], over restarts (tickclock.py)
        self._turned: dict = {}    # business -> (the side that counts, since when; 0.0 for GitHub's from the first), over restarts (`counting`)
        self.not_on_disk = 0       # yeses given that a restart would forget: while this grows nobody turns the switch
        self._yes: dict = {}       # (business, side, run) -> when it was told to act
        self._shadow_read: dict = {}   # business -> when its shadow last had a token for GitHub, over restarts
        self._shadow_from = self.since     # no shadow's token is known to have been given before then, over restarts

    def let_in(self, business: str, side: str) -> None:
        with self._lock:
            self._in[(business, side)] = self.clock()

    def refused(self, business: str, side: str, why: str, run: str = "") -> None:
        now = self.clock()
        with self._lock:
            entry = self._out.get((business, side, why))
            if entry is None or now - entry[1] > KEEP_SECONDS:
                entry = self._out[(business, side, why)] = [now, now, 0, ""]
            entry[1], entry[2], entry[3] = now, entry[2] + 1, run

    def counting(self, business: str, side: str) -> None:
        """At the start, after `restore`: the business's switch says this. Since when its side counts is kept over a restart.
        A broker that never heard of the business starts a hand-over for the forge's side, not for GitHub's: that is how it always was."""
        acting = "forge" if side == "forge" else "github"
        with self._lock:
            before = self._turned.get(business)
            if before is None or before[0] != acting:
                self._turned[business] = (acting, 0.0 if before is None and acting == "github" else self.clock())

    def handover(self, business: str) -> float:
        """Seconds until the side that counts may act: 0.0 but after a change of sides."""
        with self._lock:
            return max(0.0, self._turned.get(business, ("", 0.0))[1] + HANDOVER_SECONDS - self.clock())

    def leftovers(self, business: str) -> bool:
        """The forge's side counts, and hasn't for longer than LEFTOVER_SECONDS."""
        with self._lock:
            side, at = self._turned.get(business, ("", 0.0))
            return side == "forge" and self.clock() - at < LEFTOVER_SECONDS

    def told_yes(self, business: str, side: str, run: str) -> None:
        now = self.clock()
        with self._lock:
            self._yes = {key: at for key, at in self._yes.items() if now - at < HANDOVER_SECONDS}
            self._yes[(business, side, run)] = now

    def may_finish(self, business: str, side: str, run: str) -> bool:
        """This run was told to act, and may still be at it."""
        with self._lock:
            return self.clock() - self._yes.get((business, side, run), -1e12) < HANDOVER_SECONDS

    def shadow_reads(self, business: str) -> float:
        """The business's shadow takes its one token for GitHub of this
        while: when it did, for `shadow_got_none`; 0.0 when it had it. A
        broker that lost what the one before it knew counts from its start."""
        now = self.clock()
        with self._lock:
            if now - self._shadow_read.get(business, self._shadow_from) < SHADOW_GITHUB_SECONDS:
                return 0.0
            self._shadow_read[business] = now
            return now

    def shadow_got_none(self, business: str, at: float) -> None:
        """The token taken at `at` was not made: only that one is given back, never a later one's."""
        with self._lock:
            if self._shadow_read.get(business) == at:
                del self._shadow_read[business]

    def heard(self, business: str, side: str) -> float:
        """When this side's tick was last let in, or, when none was, since when it counts."""
        with self._lock:
            switch, since = self._turned.get(business, (side, self.since))
            return max(since if switch == side else self.since, self._in.get((business, side), 0))

    def tried(self, business: str, *entry) -> list | None:
        """What the clock did about a dead tick: (when, what, told) sets it, (None,) forgets it."""
        with self._lock:
            if entry:
                self._tried.pop(business, None)
                if entry[0] is not None:
                    self._tried[business] = list(entry)
            return self._tried.get(business)

    def snapshot(self, now: float) -> dict:
        """What survives a restart (state.py): when each side's tick last came, since when the switch says what it says, and what was done about a dead tick."""
        with self._lock:
            return {"shadow_from": self._shadow_from, "shadow_read": sorted([b, at] for b, at in self._shadow_read.items()), "yes": [[*key, at] for key, at in sorted(self._yes.items())], "tried": [[b, *entry] for b, entry in sorted(self._tried.items())], "in": [[b, side, at] for (b, side), at in sorted(self._in.items())], "turned": [[b, side, at] for b, (side, at) in sorted(self._turned.items())]}

    def restore(self, data: dict, now: float) -> int:
        kept, turned = {}, {}
        for part, out in (("in", kept), ("turned", turned)):
            for b, side, at in data.get(part) or []:
                if not isinstance(b, str) or side not in SWITCHES or isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 <= at <= now + 60:
                    raise ValueError("not a tick's time")
                if part == "in":
                    out[(b, side)] = at
                else:           # `shadow` is GitHub's side, and was written as itself once: no change of sides
                    out[b] = ("github", 0.0) if side == "shadow" else (side, at)
        tried = {}
        for b, at, did, told in data.get("tried") or []:
            if (not isinstance(b, str) or isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 < at <= now + 60
                    or not isinstance(did, str) or len(did) > 100 or not isinstance(told, bool)):
                raise ValueError("not a dead tick's start")
            tried[b] = [at, did, told]
        yes = {}
        for b, side, run, at in data.get("yes") or []:
            if not all(isinstance(text, str) and len(text) <= 100 for text in (b, side, run)) or isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 < at <= now + 60:
                raise ValueError("not a tick's yes")
            yes[(b, side, run)] = at
        # What is not whole here costs the shadow its wait from this start, and the ticks that count nothing.
        reads, since = data.get("shadow_read"), data.get("shadow_from")
        whole = (isinstance(reads, list) and all(isinstance(r, list) and len(r) == 2 and isinstance(r[0], str) for r in reads)
                 and all(isinstance(at, (int, float)) and not isinstance(at, bool) and 0 < at <= now + 60 for at in [r[1] for r in reads] + [since]))
        with self._lock:
            if whole:
                self._shadow_from = since
                self._shadow_read.update(dict(reads))
            self._yes.update(yes)
            self._tried.update(tried)
            self._in.update(kept)
            self._turned.update(turned)
        return len(kept)

    def observed(self, business: str, switch: Switch) -> dict:
        now, wait = self.clock(), self.handover(business)
        with self._lock:
            entered = {side: _utc(at) for (owner, side), at in self._in.items() if owner == business and at >= self.since}
            out = [{"side": side, "why": why, "count": entry[2], "first_at": _utc(entry[0]), "last_at": _utc(entry[1]), "run": entry[3]}
                   for (owner, side, why), entry in sorted(self._out.items()) if owner == business and now - entry[1] <= KEEP_SECONDS]
        return {"schema": 1, "now": _utc(now), "since": _utc(self.since), "switch": switch.side, "said": switch.said, "handover_seconds": int(wait), "yes_not_on_disk": self.not_on_disk, "let_in": entered, "refused": out}
