"""The wheel, the store's side (docs/sessions.md, "The wheel"): an owner
takes a running ghost's terminal from any screen, works in the same sandbox,
and hands it back.

The store is the meeting point and keeps the terminal in memory only:

  * one `Wheel` per live lease: the raw output ring (256 KiB) for the
    holder, a scrubbed copy on line boundaries for watchers and the
    transcript, the input queue for the run, the epoch, when the holder last
    typed and was last seen, and who is watching;
  * the lease itself in Postgres (`control_lease`): who, when, which run,
    how it ended, counts. Never a keystroke, never the terminal's bytes;
  * its own events (`wheel.requested`, `wheel.held`, `wheel.returned`,
    `wheel.finished`, `wheel.expired`) and `wheel` lines in the transcript.

The run reaches it through the account broker only (the `ghost` writer, the
grant's session): it learns of a take from its orders poll, holds the ghost,
opens the terminal and says `held`; it sends output frames in and takes input
frames out with a long poll. Nothing listens in the sandbox.

The `Reaper` gives the wheel back to the ghost when the holder stops typing
(10 minutes), their screen lets go (60 seconds), the run goes silent (90
seconds), the run's time runs out, or the ghost never reaches a safe point
(5 minutes). A store that restarts forgets every terminal and marks every
live lease expired (`store_restart`): the run's next poll is told the wheel
is gone and lets the ghost go on. Standard library and psycopg only.
"""

from __future__ import annotations

import base64
import binascii
import collections
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from agentlib import scrub

RING_BYTES = 256 * 1024             # the holder's raw output, per wheel
WATCH_RING_BYTES = 256 * 1024       # the watchers' scrubbed copy, per wheel
_LINK = re.compile(rb":\\{0,4}/\\{0,4}/")   # `://`, also as JSON escapes it (agentlib/linkpasswords.py)
MAX_LINE_BYTES = 4096               # a line longer than this is cut into pieces for watchers
IDLE_SECONDS = 600                  # no input for this long: back to the ghost
HEARTBEAT_SECONDS = 60              # the holder's screen gone this long: back to the ghost
REQUEST_SECONDS = 300               # the ghost must reach a safe point within this
HANDBACK_SECONDS = 120              # the run must close the terminal within this
RUN_GONE_SECONDS = 90               # the run's polls silent this long: it is gone
CLOSING_SECONDS = 120               # an ended wheel waits this long for the run to say it closed
MIN_LEFT_SECONDS = 600              # a take needs this much of the run's time left
READY_SECONDS = 90                  # a run's "I can hand over my terminal" lasts this long
MAX_PENDING_INPUT = 64 * 1024       # input the run has not taken yet
MAX_INPUT_FRAME = 8192              # one input frame's bytes
MAX_OUTPUT_FRAMES = 64              # per post from the run
MAX_OUTPUT_FRAME = 48 * 1024        # one output frame's bytes
MAX_TRANSCRIPT_BYTES = 2 * 1024 * 1024   # a wheel's terminal output kept in the transcript
TRANSCRIPT_CHUNK = 3800
WATCHER_SECONDS = 30
LIVE = ("requested", "held", "handback")
ENDED = ("returned", "finished", "expired")
EXPIRY_WORDS = {
    "idle": "no input for 10 minutes",
    "no_heartbeat": "the holder's screen let go for a minute",
    "run_gone": "the ghost's run stopped answering",
    "run_ending": "the ghost's run is out of time",
    "no_safe_point": "the ghost did not reach a safe point in 5 minutes",
    "ghost_finished": "the ghost finished before it reached a safe point",
    "store_restart": "the session store restarted",
    "connection_lost": "the sandbox lost its connection to the store",
    "open_failed": "the terminal could not be opened",
    "stopped": "an owner stopped the run",
    "shell_exited": "the shell was closed",
}
RUN_REASONS = ("no_safe_point", "ghost_finished", "connection_lost", "open_failed", "run_ending", "stopped", "idle")
_B64_RE = re.compile(r"[A-Za-z0-9+/]*={0,2}")


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def hhmm(moment: datetime | None) -> str:
    return moment.astimezone(timezone.utc).strftime("%H:%M UTC") if moment else "?"


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def unb64(text, limit: int) -> bytes | None:
    """The bytes of a base64 frame, or None when it is not one or too large."""
    if not isinstance(text, str) or len(text) > (limit * 4) // 3 + 4 or not _B64_RE.fullmatch(text):
        return None
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) <= limit else None


def words_for(minutes: float) -> str:
    whole = max(1, int(round(minutes)))
    return f"{whole} minute" + ("" if whole == 1 else "s")


class Scrubbed:
    """The watchers' copy of the terminal: whole lines only, escape codes out,
    every secret shape scrubbed. A line is never sent in pieces by time (a
    secret echoed one key at a time would slip through in halves), only at
    its end or past MAX_LINE_BYTES."""

    def __init__(self):
        self.partial = b""

    def feed(self, raw: bytes) -> list:
        self.partial += raw
        lines = []
        while True:
            cut = self.partial.find(b"\n")
            if cut < 0:
                if len(self.partial) > MAX_LINE_BYTES + 10:   # a `://` that starts before the cut is whole
                    # A run of output without a line end: cut at a space if there is one.
                    space = self.partial.rfind(b" ", 0, MAX_LINE_BYTES)
                    cut = space if space > MAX_LINE_BYTES // 2 else MAX_LINE_BYTES
                    if cut == MAX_LINE_BYTES:   # never inside a link that could go whole into the next piece: it may hold a password
                        starts = [m.start() for m in _LINK.finditer(self.partial, MAX_LINE_BYTES // 2, MAX_LINE_BYTES + 10)]
                        cut = max([s for s in starts if s < MAX_LINE_BYTES], default=cut)
                    lines.append(self._one(self.partial[:cut]))
                    self.partial = self.partial[cut:]
                    continue
                break
            lines.append(self._one(self.partial[:cut]))
            self.partial = self.partial[cut + 1:]
        return lines

    def rest(self) -> list:
        """What is left at the end: the last line, even without its end."""
        left, self.partial = self.partial, b""
        return [self._one(left)] if left.strip() else []

    @staticmethod
    def _one(line: bytes) -> str:
        line = line.rstrip(b"\r")
        # What a terminal leaves visible after a carriage return.
        line = line.rsplit(b"\r", 1)[-1]
        return scrub.clean(line.decode("utf-8", "replace")).replace("\n", " ")


class Wheel:
    """One live lease, in memory."""

    def __init__(self, tenant_id: str, session_id: str, short: str, epoch: int, holder: dict, holder_name: str, run: str, until: float,
                 cols: int, rows: int, key: str, mono: float, at: datetime):
        self.tenant_id, self.session_id, self.short, self.epoch = tenant_id, session_id, short, epoch
        self.holder, self.holder_name, self.run, self.until = holder, holder_name, run, until
        self.cols, self.rows, self.key = cols, rows, key
        self.state = "requested"
        self.mode = None
        self.note = None
        self.reason = None
        self.taken_at, self.held_at = at, None
        self.requested_mono = mono
        self.handback_mono = None
        self.ended_mono = None
        self.last_typed = mono
        self.last_holder = mono
        self.last_run = mono
        # Output: the run's own numbering, the raw ring for the holder.
        self.out_last = 0
        self.ring: collections.deque = collections.deque()
        self.ring_bytes = 0
        # The watchers' copy, numbered on its own.
        self.scrubbed = Scrubbed()
        self.watch_seq = 0
        self.watch_ring: collections.deque = collections.deque()
        self.watch_bytes = 0
        self.transcript: list = []
        self.transcript_kept = 0
        self.transcript_k = 0
        # Input: the holder's frames, renumbered for the run.
        self.in_last_person = 0
        self.in_seq = 0
        self.inputs: collections.deque = collections.deque()
        self.pending_input = 0
        self.input_frames = 0
        self.input_bytes = 0
        self.watchers: dict = {}
        self.watched: set = set()
        self.told = None            # the state the run's orders poll last ended early for
        self.version = 0
        self.cond = threading.Condition()

    def bump(self) -> None:
        """Something a stream or a poll waits for changed."""
        with self.cond:
            self.version += 1
            self.cond.notify_all()

    def out(self, seq: int, raw: bytes) -> bool:
        """One frame from the run, once by its number."""
        if seq <= self.out_last:
            return False
        self.out_last = seq
        self.ring.append((seq, raw))
        self.ring_bytes += len(raw)
        while self.ring_bytes > RING_BYTES and len(self.ring) > 1:
            self.ring_bytes -= len(self.ring.popleft()[1])
        for line in self.scrubbed.feed(raw):
            self._watch_line(line)
        return True

    def _watch_line(self, line: str) -> None:
        data = (line + "\r\n").encode("utf-8")
        self.watch_seq += 1
        self.watch_ring.append((self.watch_seq, data))
        self.watch_bytes += len(data)
        while self.watch_bytes > WATCH_RING_BYTES and len(self.watch_ring) > 1:
            self.watch_bytes -= len(self.watch_ring.popleft()[1])
        if self.transcript_kept < MAX_TRANSCRIPT_BYTES and line.strip():
            self.transcript.append(line)
            self.transcript_kept += len(line) + 1

    def finish_output(self) -> None:
        for line in self.scrubbed.rest():
            self._watch_line(line)

    def frames_after(self, after: int, raw: bool) -> tuple:
        """(frames after `after`, whether some were lost from the ring)."""
        ring = self.ring if raw else self.watch_ring
        frames = [(seq, data) for seq, data in ring if seq > after]
        lost = bool(ring) and ring[0][0] > after + 1
        return frames, lost

    def take_input(self, frame: dict) -> None:
        self.in_seq += 1
        self.inputs.append((self.in_seq, frame))
        if "data" in frame:
            self.pending_input += len(frame["data"])

    def inputs_after(self, after: int) -> list:
        while self.inputs and self.inputs[0][0] <= after:
            _seq, frame = self.inputs.popleft()
            if "data" in frame:
                self.pending_input -= len(frame["data"])
        return list(self.inputs)

    def watcher_names(self, now: float, names) -> list:
        return sorted({names(sub) for sub, seen in self.watchers.items() if now - seen < WATCHER_SECONDS})


class Wheels:
    """The live wheels and the runs that can hand over their terminal, by
    (tenant id, session id). One lock for the maps; each wheel's condition
    for what streams and polls wait on."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.live: dict = {}
        self.ready: dict = {}       # key -> (run, until (wall), seen (mono))
        self.changed = threading.Condition()

    def mark_ready(self, tenant_id: str, session_id: str, run: str, until: float) -> None:
        with self.lock:
            self.ready[(tenant_id, session_id)] = (run, until, self.clock())

    def ready_run(self, tenant_id: str, session_id: str) -> tuple | None:
        with self.lock:
            found = self.ready.get((tenant_id, session_id))
        if found is None or self.clock() - found[2] > READY_SECONDS:
            return None
        return found[0], found[1]

    def get(self, tenant_id: str, session_id: str) -> Wheel | None:
        with self.lock:
            return self.live.get((tenant_id, session_id))

    def put(self, wheel: Wheel) -> bool:
        with self.lock:
            if (wheel.tenant_id, wheel.session_id) in self.live:
                return False
            self.live[(wheel.tenant_id, wheel.session_id)] = wheel
        self.poke()
        return True

    def drop(self, wheel: Wheel) -> None:
        with self.lock:
            if self.live.get((wheel.tenant_id, wheel.session_id)) is wheel:
                del self.live[(wheel.tenant_id, wheel.session_id)]
        wheel.bump()
        self.poke()

    def all(self) -> list:
        with self.lock:
            return list(self.live.values())

    def poke(self) -> None:
        with self.changed:
            self.changed.notify_all()

    def wait(self, seconds: float) -> None:
        with self.changed:
            self.changed.wait(seconds)

    def first_telling(self, tenant_id: str, session_id: str, epoch: int, state: str) -> bool:
        """Whether the run's orders poll should end now for this state: once
        per state, so a run already at work on it is not woken again and again."""
        wheel = self.get(tenant_id, session_id)
        if wheel is None or wheel.epoch != epoch:
            return False
        with wheel.cond:
            if wheel.told == state:
                return False
            wheel.told = state
            return True

    def for_run(self, tenant_id: str, session_id: str, run: str | None) -> dict | None:
        """What the run sees of the wheel in its orders poll; `act` says it
        must do something now (open, close)."""
        wheel = self.get(tenant_id, session_id)
        if wheel is None or (run is not None and wheel.run != run):
            return None
        return run_view(wheel)


def run_view(wheel: Wheel) -> dict:
    act = wheel.state in ("requested", "handback") or wheel.state in ENDED
    return {"epoch": wheel.epoch, "state": wheel.state, "mode": wheel.mode, "note": wheel.note, "reason": wheel.reason, "cols": wheel.cols,
            "rows": wheel.rows, "holder": wheel.holder_name, "since": wheel.taken_at.strftime("%Y-%m-%dT%H:%M:%SZ"), "act": act}


class Reaper:
    """Gives the wheel back to the ghost when it should go back, every two
    seconds, and keeps the transcript's copy of the terminal flowing. `store`
    is the session store (its `wheels`, `expire_wheel`, `flush_wheel`)."""

    def __init__(self, store, log=None, every: float = 2.0, wall=time.time):
        self.store, self.log, self.every, self.wall = store, log, every, wall
        self.stop = threading.Event()

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception as error:  # noqa: BLE001 - the next tick tries again
                if self.log:
                    self.log(event="wheel", result="reaper_failed", reason=type(error).__name__)
            self.stop.wait(self.every)

    def why(self, wheel: Wheel, mono: float, wall: float) -> str | None:
        """Why this wheel goes back to the ghost now, or None."""
        state = wheel.state
        if mono - wheel.last_run > RUN_GONE_SECONDS:
            return "run_gone"
        if wall >= wheel.until - 30:
            return "run_ending"
        if state == "requested" and mono - wheel.requested_mono > REQUEST_SECONDS:
            return "no_safe_point"
        if state == "held" and mono - wheel.last_typed > IDLE_SECONDS:
            return "idle"
        if state == "held" and mono - wheel.last_holder > HEARTBEAT_SECONDS:
            return "no_heartbeat"
        if state == "handback" and wheel.handback_mono is not None and mono - wheel.handback_mono > HANDBACK_SECONDS:
            return "run_gone"
        return None

    def tick(self) -> list:
        wheels, done = self.store.wheels, []
        mono, wall = wheels.clock(), self.wall()
        for wheel in wheels.all():
            with wheel.cond:
                ended = wheel.state in ENDED
                reason = None if ended else self.why(wheel, mono, wall)
            if ended:
                if wheel.ended_mono is not None and mono - wheel.ended_mono > CLOSING_SECONDS:
                    wheels.drop(wheel)
                    done.append((wheel.session_id, "dropped"))
                continue
            if reason:
                self.store.expire_wheel(wheel, reason)
                done.append((wheel.session_id, reason))
                if self.log:
                    self.log(event="wheel", result="expired", reason=reason, epoch=wheel.epoch)
            elif wheel.transcript:
                self.store.flush_wheel(wheel)
        with wheels.lock:
            for key, (_run, _until, seen) in list(wheels.ready.items()):
                if mono - seen > 2 * READY_SECONDS:
                    del wheels.ready[key]
        return done
