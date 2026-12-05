"""What the broker keeps across a restart (docs/security.md, "What survives
a restart").

The broker's tickets and grants live in its memory, keyed by their hashes.
A restart used to forget them all, and a job that held one lost it in the
middle of its run (an egress grant resolved to nothing, a session grant was
refused). This module writes what the memory holds, and nothing more, to a
file only the broker reads, and reads it back at start:

  * per ticket: its hash, what it is for (business, account, run, attempt,
    workflow, purpose, session anchor, repository, issue) and its expiry;
    a redeemed ticket is gone from memory, so from the file (its spent flag
    is its absence);
  * which identity tokens were answered (their `jti`, not a secret) and
    which run attempts already had a ticket, each until it expires;
  * per media, session and egress grant: its hash, what it is bound to and
    its expiry, and the counts a grant is limited by (for a session grant
    also its transcript's lines and bytes and its replies);
  * per event a session grant sent: its key, its route, the SHA-256 of the
    body the ghost sent and when the event was built, never the body or
    the event: a retried call after a restart sends the same body, which
    builds the same event again (the store answers `duplicate`), and it
    counts nothing twice;
  * the lead's waiting requests (the text each was checked as when it came
    in: the lead's own words about a ticket, which carry no credential),
    the request ids taken, and the outcomes kept for the lead to read, so
    a request queued just before a restart is still decided after it. Each
    is checked again when it is read back.

Never a ticket, a grant, a GitHub or Claude token, a key or anything a ghost
wrote: the egress grant's minted repository token is minted again after a
restart, and a session grant's events are rebuilt from the retry's own body.

Writing never blocks serving. A thread of its own takes a snapshot of each
store under that store's lock (a copy in memory), and writes it, when it
changed, to a temporary file in the same directory that then replaces the
state file; a write that is slow (a disk that stalls) holds up that thread
alone, and the next snapshot waits for it. So at most the last second or so
of changes can be lost, which for those entries is what a restart did
before. At shutdown the broker stops taking requests and lets those in
flight be answered before the last write (broker.py `stop_serving`). One writer: a lock file is held for the life of the process, and a
broker that cannot take it serves from memory alone and says so.

Standard library only.
"""

from __future__ import annotations

import fcntl
import json
import os
import threading
import time

__all__ = ["StateFile", "STATE_NAME", "LOCK_NAME", "VERSION"]

STATE_NAME = "state.json"
LOCK_NAME = "state.lock"
VERSION = 1
WRITE_EVERY_SECONDS = 1.0
MAX_STATE_BYTES = 16 * 1024 * 1024


class StateFile:
    """The state of `stores` ({name: a store with `snapshot(now)` and
    `restore(data, now)`}) in `directory`."""

    def __init__(self, directory: str, stores: dict, clock=time.time, log=None, every: float = WRITE_EVERY_SECONDS):
        self.directory, self.stores, self.clock, self.every = directory, dict(stores), clock, every
        self.log = log or (lambda **fields: None)
        self.path = os.path.join(directory, STATE_NAME)
        self._lock_handle = None
        self._written = b""
        self._stop = threading.Event()
        self._thread = None
        self._writing = threading.Lock()

    # ----------------------------------------------------------- the lock

    def acquire(self) -> bool:
        """Take the one-writer lock for the life of this process. False when
        another broker holds it (or the directory cannot be used): then this
        broker neither reads nor writes the file."""
        try:
            os.makedirs(self.directory, mode=0o700, exist_ok=True)
            handle = os.open(os.path.join(self.directory, LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as error:
            self.log(event="state", result="off", reason=f"the state directory cannot be used ({type(error).__name__})")
            return False
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(handle)
            self.log(event="state", result="off", reason="another broker holds the state file's lock; serving from memory alone")
            return False
        self._lock_handle = handle
        return True

    # ------------------------------------------------------------ reading

    def load(self) -> dict:
        """Read the file back into the stores, dropping what has expired.
        Returns {store: entries restored}; {} when there is no file, or one
        that cannot be read (then the broker starts empty, as before)."""
        try:
            with open(self.path, "rb") as handle:
                raw = handle.read(MAX_STATE_BYTES + 1)
        except FileNotFoundError:
            return {}
        except OSError as error:
            self.log(event="state", result="unreadable", reason=type(error).__name__)
            return {}
        try:
            data = json.loads(raw) if len(raw) <= MAX_STATE_BYTES else None
        except ValueError:
            data = None
        if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("stores"), dict):
            self.log(event="state", result="unreadable", reason="not a state file of this version")
            return {}
        now, counts = self.clock(), {}
        for name, store in self.stores.items():
            part = data["stores"].get(name)
            if isinstance(part, dict):
                try:
                    counts[name] = store.restore(part, now)
                except (TypeError, ValueError, KeyError) as error:
                    counts[name] = 0
                    self.log(event="state", result="partly_unreadable", store=name, reason=type(error).__name__)
        self._written = raw
        self.log(event="state", result="restored", **{f"{name}_entries": count for name, count in counts.items()})
        return counts

    # ------------------------------------------------------------ writing

    def snapshot(self) -> bytes:
        now = self.clock()
        stores = {name: store.snapshot(now) for name, store in self.stores.items()}
        return json.dumps({"version": VERSION, "stores": stores}, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def write_once(self) -> bool:
        """Write the stores' state if it changed. True when it wrote."""
        with self._writing:
            raw = self.snapshot()
            if raw == self._written or len(raw) > MAX_STATE_BYTES:
                return False
            temporary = self.path + ".new"
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, self.path)
            except OSError:
                try:
                    os.remove(temporary)
                except OSError:
                    pass
                raise
            self._written = raw
            return True

    def _loop(self) -> None:
        while not self._stop.wait(self.every):
            try:
                self.write_once()
            except OSError as error:
                self.log(event="state", result="write_failed", reason=type(error).__name__)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="state", daemon=True)
        self._thread.start()

    def flush(self, timeout: float = 2.0) -> bool:
        """At shutdown: one last write, waited for at most `timeout` seconds
        (a stalled disk must not hold up the exit)."""
        self._stop.set()
        done = threading.Event()

        def last():
            try:
                self.write_once()
            except OSError:
                pass
            done.set()

        threading.Thread(target=last, name="state-flush", daemon=True).start()
        return done.wait(timeout)
