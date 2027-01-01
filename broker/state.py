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
    is checked again when it is read back;
  * the tracker items VECTOR's seat asked for over the hourly guard, with
    their title and text (seatwrites.py `SeatHeld`), until each is filed.

Never a ticket, a grant, a GitHub or Claude token, a key or anything else a
ghost wrote: the egress grant's minted repository token is minted again after a
restart, its held credentials keep their field, host and stand-in and are
read again from their files at the grant's first resolve (egress.py), and a
session grant's events are rebuilt from the retry's own body.

Writing never blocks serving. A thread of its own takes a snapshot of each
store under that store's lock (a copy in memory), and writes it, when it
changed, to a temporary file in the same directory that then replaces the
state file; a write that is slow (a disk that stalls) holds up that thread
alone, and the next snapshot waits for it. So at most the last second or so
of changes can be lost, which for those entries is what a restart did
before. At shutdown the broker stops taking requests and lets those in
flight be answered before the last write (broker.py `stop_serving`). One writer: a lock file is held for the life of the process, and a
broker that cannot take it serves from memory alone and says so.

With `log_name`, only what changed is written, not the whole file each time:
something changes every second (the tokens just used), and until 2026-12-25
the whole 4 MB went along, 285 GB a day. Beside the file is a log, one line
for each write, each on disk before the write counts as done. The whole file
is written again, and the log begun anew, every WHOLE_EVERY_SECONDS, once the
log is over LOG_MOST_BYTES, and at a clean stop. A start reads the file, then
the log's lines in order. The file names its log by a random word (`log`), so
the log of an older file is never read onto a newer one. A last line that is
cut off was never said to be kept, and is left out.

Standard library only.
"""

from __future__ import annotations

import fcntl
import json
import os
import threading
import time

__all__ = ["StateFile", "STATE_NAME", "LOG_FILE", "LOCK_NAME", "VERSION"]

STATE_NAME = "state.json"
LOCK_NAME = "state.lock"
VERSION = 1
WRITE_EVERY_SECONDS = 1.0
MAX_STATE_BYTES = 16 * 1024 * 1024
LOG_FILE = "state.log"
WHOLE_EVERY_SECONDS = 600.0
LOG_MOST_BYTES = 8 * 1024 * 1024
LOG_WORD = "0" * 16             # as long as the word by which a file names its log


def _text(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def changes(old, new, path: tuple = ()) -> list:
    """What makes `new` of `old` (both as JSON gives them), a list of `[path, what, ...]`: `set` and the value, `gone`,
    or for a list `rows`: the places that went, and what came at its end."""
    if isinstance(old, dict) and isinstance(new, dict):
        out = [[[*path, key], "gone"] for key in old if key not in new]
        for key, value in new.items():
            if key not in old:
                out.append([[*path, key], "set", value])
            elif old[key] != value or type(old[key]) is not type(value):
                out += changes(old[key], value, (*path, key))
        return out
    if isinstance(old, list) and isinstance(new, list):
        went, kept = [], 0
        for place, row in enumerate(old):
            if kept < len(new) and row == new[kept]:
                kept += 1
            else:
                went.append(place)
        if len(new) - kept < len(new) / 2:
            return [[list(path), "rows", went, new[kept:]]]
    return [[list(path), "set", new]]


def changed(value, steps: list):
    """`value` after `changes`: what a start makes of the file and its log. ValueError when a step does not fit it."""
    for path, what, *more in steps:
        *way, last = path or [None]
        holder = value if path else {None: value}
        for key in way:
            holder = holder[key] if isinstance(holder, dict) and key in holder else None
        if not isinstance(holder, dict) or what != "set" and last not in holder:
            raise ValueError("a step that does not fit")
        if what == "set":
            holder[last] = more[0]
        elif what == "gone":
            del holder[last]
        elif what == "rows" and isinstance(holder[last], list):
            went = set(more[0])
            holder[last] = [row for place, row in enumerate(holder[last]) if place not in went] + more[1]
        else:
            raise ValueError("a step of no kind known here")
        if not path:
            value = holder[None]
    return value


class StateFile:
    """The state of `stores` ({name: a store with `snapshot(now)` and
    `restore(data, now)`}) in `directory`."""

    def __init__(self, directory: str, stores: dict, clock=time.time, log=None, every: float = WRITE_EVERY_SECONDS,
                 name: str = STATE_NAME, max_bytes: int | None = None, log_name: str | None = None, monotonic=time.monotonic):
        self.directory, self.stores, self.clock, self.every = directory, dict(stores), clock, every
        self.log = log or (lambda **fields: None)
        # Another file of the same kind beside it (`name`, its own `max_bytes`; None: MAX_STATE_BYTES as it is when
        # read): one that is written only when its owner says (`write_once`, `flush`), never by the loop (broker.py `texts_file`).
        self.name, self._max_bytes = name, max_bytes
        self.path = os.path.join(directory, name)
        # Only what changed, line by line, in `log_name` beside the file (None: the whole file each time).
        self.log_path, self.monotonic = os.path.join(directory, log_name) if log_name else None, monotonic
        self._parts: dict = {}          # {a store's name: its JSON as it is on disk, the file and its log together}
        # {the name of a store that changed since the last whole write: what `_parts` says of it, read from that JSON here
        # and shown to nobody, so that only the new one is read at the next change. Never a store's own snapshot, which may hold what it goes on changing.}
        self._read: dict = {}
        self._log_handle, self._log_bytes, self._whole_at = None, 0, 0.0
        self._too_large = None          # (bytes, hash) of the last snapshot too large to write: said once
        self._lock_handle = None
        self._written = b""
        self._stop = threading.Event()
        self._thread = None
        self._writing = threading.Lock()

    @property
    def max_bytes(self) -> int:
        return MAX_STATE_BYTES if self._max_bytes is None else self._max_bytes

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
                raw = handle.read(self.max_bytes + 1)
        except FileNotFoundError:
            # No file, but one set aside as unreadable: a start after that, before a new file
            # was written, has lost the history too.
            try:
                aside = any(name.startswith(self.name + ".unreadable-") for name in os.listdir(self.directory))
            except OSError:
                aside = False
            if aside:
                self.log(event="state", result="unreadable", reason="only a set-aside unreadable file")
                self._lost("")
            return {}
        except OSError as error:
            self.log(event="state", result="unreadable", reason=type(error).__name__)
            self._lost()
            return {}
        try:
            data = json.loads(raw) if len(raw) <= self.max_bytes else None
        except ValueError:
            data = None
        if not isinstance(data, dict) or data.get("version") != VERSION or not isinstance(data.get("stores"), dict):
            self.log(event="state", result="unreadable", reason="not a state file of this version")
            self._lost()
            return {}
        whole = self.log_path is None or self._read_log(data)
        now, counts = self.clock(), {}
        for name, store in self.stores.items():
            part = data["stores"].get(name)
            if name in data["stores"] and not isinstance(part, dict):
                counts[name] = 0
                self.log(event="state", result="partly_unreadable", store=name, reason="not an object")
                self._lost(name)
            if isinstance(part, dict):
                try:
                    counts[name] = store.restore(part, now)
                except (TypeError, ValueError, KeyError) as error:
                    counts[name] = 0
                    self._lost(name)
                    self.log(event="state", result="partly_unreadable", store=name, reason=type(error).__name__)
        if not whole:
            self._lost("")
        if self.log_path is None:
            self._written = raw
        else:
            self._parts = {name: _text(part) for name, part in data["stores"].items()}
        self.log(event="state", result="restored", **{f"{name}_entries": count for name, count in counts.items()})
        return counts

    def _read_log(self, data: dict) -> bool:
        """The log's lines onto `data`, the file as read. Only of the log this file names; a cut-off last line is left out.
        False when any other does not fit: the reading ends there, is said, and the stores that must know are told."""
        try:
            with open(self.log_path, "rb") as handle:
                first = handle.readline(200)
                if not data.get("log") or first != _text({"log": data["log"]}) + b"\n":
                    return True
                lines = handle.read().split(b"\n")
        except FileNotFoundError:
            return True
        except OSError as error:
            self.log(event="state", result="log_unreadable", reason=type(error).__name__)
            return False
        lines.pop()                     # what follows the last end of line: nothing, or a line cut off
        stores, fits = data["stores"], True
        for number, line in enumerate(lines):
            try:
                stores = changed(stores, json.loads(line))
            except (ValueError, TypeError, KeyError) as error:
                self.log(event="state", result="log_unreadable", reason=type(error).__name__, line=number, lines=len(lines))
                fits = False
                break
            self._log_bytes += len(line)
        data["stores"] = json.loads(_text(stores))      # in the order a whole file has
        return fits

    def _lost(self, name: str | None = None) -> None:
        """Tell each store (or the one named) whose history could not be read back,
        when it must know (a store with `lost`: it fails closed, forgewrites.py).
        A whole file that could not be read is set aside beside it first
        (`state.json.unreadable-<time>`), never written over, for a person to read."""
        if name is None and os.path.exists(self.path):     # "" tells every store without setting anything aside
            try:
                os.replace(self.path, f"{self.path}.unreadable-{int(self.clock())}")
                self.log(event="state", result="set_aside", reason="the unreadable state file was kept beside it")
            except OSError as error:
                self.log(event="state", result="set_aside_failed", reason=type(error).__name__)
        for store_name, store in self.stores.items():
            if (not name or name == store_name) and callable(getattr(store, "lost", None)):
                store.lost(self.clock())

    # ------------------------------------------------------------ writing

    def snapshot(self) -> bytes:
        now = self.clock()
        stores = {name: store.snapshot(now) for name, store in self.stores.items()}
        return json.dumps({"version": VERSION, "stores": stores}, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def write_once(self) -> bool:
        """Write the stores' state if it changed. True when it wrote."""
        return self._write()[0]

    def _write(self) -> tuple[bool, bool]:
        """(did it write, is what the stores hold now on disk)."""
        if self.log_path is not None:
            return self._write_changes()
        with self._writing:
            raw = self.snapshot()
            if self._over(len(raw), lambda: hash(raw)):
                return False, False
            if raw == self._written:
                return False, True
            self._replace(raw)
            self._written = raw
            return True, True

    def _over(self, size: int, seen) -> bool:
        """Too large, so not written at all and nothing of any store is saved: said, once for each such state (2026-12-22:
        nobody would have known)."""
        if size <= self.max_bytes:
            self._too_large = None
            return False
        if (size, seen()) != self._too_large:
            self._too_large = (size, seen())
            self.log(event="state", result="too_large", file=self.name, bytes=size, limit=self.max_bytes)
        return True

    def _write_changes(self, whole: bool = False) -> tuple[bool, bool]:
        """`_write` with a log: one line of what changed, or the whole file when it is time for it (or `whole`)."""
        with self._writing:
            now = self.clock()
            parts = {name: _text(store.snapshot(now)) for name, store in self.stores.items()}
            # The file's own length: a start refuses a longer one, so none is written, and no line that would make one.
            if self._over(len(self._whole(LOG_WORD, dict.fromkeys(parts, b""))) + sum(map(len, parts.values())), lambda: hash(tuple(parts.values()))):
                return False, False
            if parts == self._parts and not (whole and self._log_bytes):
                return False, True
            if not whole and self._log_handle is not None and parts.keys() == self._parts.keys() and self._log_bytes < LOG_MOST_BYTES and self.monotonic() - self._whole_at < WHOLE_EVERY_SECONDS:
                read = {name: json.loads(part) for name, part in parts.items() if part != self._parts[name]}
                line = _text([step for name, new in read.items()
                              for step in changes(self._read[name] if name in self._read else json.loads(self._parts[name]), new, (name,))]) + b"\n"
                try:
                    self._append(line)
                except OSError:
                    # The log may end in this line or a part of it: nothing goes after that, and the next write is a whole one.
                    self._close_log()
                    self._parts, self._read = {}, {}
                    raise
                self._log_bytes += len(line)
                self._read.update(read)
            else:
                self._close_log()
                word = os.urandom(len(LOG_WORD) // 2).hex()
                self._replace(self._whole(word, parts))
                self._parts, self._read, self._whole_at = parts, {}, self.monotonic()
                self._begin_log(word)
            self._parts = parts
            return True, True

    @staticmethod
    def _whole(word: str, parts: dict) -> bytes:
        """The file, naming its log by `word`."""
        return b'{"log":"%s","stores":{%s},"version":%d}' % (word.encode(), b",".join(_text(name) + b":" + parts[name] for name in sorted(parts)), VERSION)

    def _append(self, line: bytes) -> None:
        view = memoryview(line)
        while view:
            view = view[os.write(self._log_handle, view):]
        os.fdatasync(self._log_handle)

    def _begin_log(self, word: str) -> None:
        """A new log for the file just written, over the old one. Without one, each write is a whole one, as before."""
        try:
            self._log_handle = os.open(self.log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_APPEND, 0o600)
            self._append(_text({"log": word}) + b"\n")
            self._sync_folder()
        except OSError as error:
            self._close_log()
            self.log(event="state", result="log_off", reason=type(error).__name__)

    def _close_log(self) -> None:
        handle, self._log_handle, self._log_bytes = self._log_handle, None, 0
        if handle is not None:
            os.close(handle)

    def _sync_folder(self) -> None:
        folder = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)

    def _replace(self, raw: bytes) -> None:
        temporary = self.path + ".new"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            self._sync_folder()     # the rename itself on disk too: a machine that stops now keeps the new file
        except OSError:
            try:
                os.remove(temporary)
            except OSError:
                pass
            raise

    def save(self) -> bool:
        """Written now: is what the stores hold on disk? For a store that may
        only say it kept something once a restart cannot lose it."""
        try:
            return self._write()[1]
        except OSError as error:
            self.log(event="state", result="write_failed", reason=type(error).__name__)
            return False

    def durable(self) -> bool:
        """Write now if anything changed: True when the file on disk holds the
        stores as they are (written now, or already), False when it cannot (a
        snapshot over the size limit, a disk that fails). For a caller that
        must not act before its entry is on disk (forgewrites.py)."""
        try:
            return self._write()[1]
        except OSError:
            return False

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
                # The whole file, so that an older broker, which knows no log, starts from all of it.
                self._write_changes(whole=True) if self.log_path is not None else self.write_once()
            except OSError:
                pass
            done.set()

        threading.Thread(target=last, name="state-flush", daemon=True).start()
        return done.wait(timeout)
