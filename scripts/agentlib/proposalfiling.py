"""A scheduled job's validated proposals queued for filing, with declines
that last (ticket 3065, part 2 of ticket 1386; the validator is
agentlib/proposalgate.py, part 1).

The gate decides which of one run's proposals may be filed; it keeps no
memory. This keeps the memory between runs, in one JSON file the caller
names:

  * `queued`: every proposal waiting to be filed, as the gate returned it
    ({key, ticket}, keyed by the job's run, trackeritems.schedule_key).
  * `declined`: every queued proposal a person or the lead declined, by
    its key, title, title fingerprint (schedroute.fingerprint), reason and
    when. A declined idea is never queued again, on any later run, in the
    same words or in others that schedroute.similar counts as the same
    finding (as ownfollow.drop_declined drops a repeat of a cancelled
    ticket).

  * `load(path)`: the state; an empty one when the file does not exist. A
    file that cannot be read whole, or is not in this shape, raises
    StateError: an unreadable state is never taken as "nothing declined".
  * `save(path, state)`: checks under a lock that the loaded snapshot is
    current, then replaces it atomically. On a conflict, reload and retry
    the operation.
  * `queue(state, proposals, job, evidence, control_repo)`: the gate first
    (proposalgate.eligible); then each eligible proposal is queued unless
    it repeats a declined idea or one already queued. Returns (queued now,
    skipped), each skipped {title, reason, why}.
  * `decline(state, key, reason, when)`: moves a queued proposal to
    `declined`. An unknown key, an empty reason or a time that is not ISO
    8601 raises ValueError.
  * `file_run(path, ...)`: load, queue, save: the one call a nightly job
    makes. The hookup into scripts/schedule.py is tracked separately.

It reads no network and creates no tracker item. Standard library only.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime

from . import proposalgate, schedroute, trackeritems

__all__ = ["VERSION", "REASONS", "StateError", "State", "load", "save", "queue", "decline", "file_run"]

VERSION = 1

# Why an eligible proposal was not queued, in fixed words (the gate's own
# reasons, proposalgate.REASONS, come through as the gate wrote them).
REASONS = {
    "declined": "the same idea was declined before",
    "declined_key": "the replay key already belongs to a declined proposal",
    "queued": "the same idea is already queued for filing",
}

_QUEUED_KEYS = {"key", "ticket"}
_DECLINED_KEYS = {"key", "title", "fingerprint", "reason", "when"}


class StateError(Exception):
    """The state file cannot be read or safely updated."""


@dataclass
class State:
    queued: list = field(default_factory=list)
    declined: list = field(default_factory=list)
    _snapshot: bytes | None = field(default=None, init=False, repr=False, compare=False)

    def as_json(self) -> dict:
        return {"version": VERSION, "queued": self.queued, "declined": self.declined}


def _iso(value) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _check(data, path: str) -> State:
    if not isinstance(data, dict) or set(data) != {"version", "queued", "declined"}:
        raise StateError(f"{path}: not a proposal filing state")
    if data["version"] != VERSION:
        raise StateError(f"{path}: version {data['version']!r}, this reads {VERSION}")
    queued, declined = data["queued"], data["declined"]
    if not isinstance(queued, list) or not isinstance(declined, list):
        raise StateError(f"{path}: queued and declined must be lists")
    for entry in queued:
        if (not isinstance(entry, dict) or set(entry) != _QUEUED_KEYS or not isinstance(entry["key"], str)
                or not trackeritems.KEY_RE.fullmatch(entry["key"]) or not isinstance(entry["ticket"], dict)
                or not isinstance(entry["ticket"].get("title"), str) or not entry["ticket"]["title"]):
            raise StateError(f"{path}: a queued entry is not {{key, ticket}}: {str(entry)[:120]}")
    for entry in declined:
        if (not isinstance(entry, dict) or set(entry) != _DECLINED_KEYS
                or not all(isinstance(entry[k], str) and entry[k] for k in _DECLINED_KEYS) or not _iso(entry["when"])):
            raise StateError(f"{path}: a declined entry is not {{{', '.join(sorted(_DECLINED_KEYS))}}}: {str(entry)[:120]}")
    keys = [e["key"] for e in queued] + [e["key"] for e in declined]
    if len(keys) != len(set(keys)):
        raise StateError(f"{path}: a key is listed twice")
    return State(list(queued), list(declined))


def _read_snapshot(path: str) -> bytes | None:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise StateError(f"{path}: cannot be read: {error}") from error


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields: dict = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError(f"duplicate JSON field {name!r}")
        fields[name] = value
    return fields


def load(path: str) -> State:
    """The saved state, or an empty one when no file exists yet."""
    snapshot = _read_snapshot(path)
    if snapshot is None:
        return State()
    try:
        data = json.loads(snapshot.decode("utf-8"), object_pairs_hook=_unique_fields)
    except ValueError as error:
        raise StateError(f"{path}: not JSON: {error}") from error
    state = _check(data, path)
    state._snapshot = snapshot
    return state


def save(path: str, state: State) -> None:
    """Replace the loaded snapshot, or raise StateError if it has changed."""
    path = os.path.realpath(path)
    data = state.as_json()
    _check(data, path)
    snapshot = (json.dumps(data, indent=1, sort_keys=True) + "\n").encode("utf-8")
    # The sidecar keeps the lock on the same inode across state replacements.
    with open(path + ".lock", "ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if _read_snapshot(path) != state._snapshot:
            raise StateError(f"{path}: state changed since load; reload and retry")
        _replace(path, snapshot)
        state._snapshot = snapshot


def _replace(path: str, snapshot: bytes) -> None:
    folder = os.path.dirname(path)
    handle, partial = tempfile.mkstemp(prefix=".proposalfiling-", dir=folder)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(snapshot)
        os.replace(partial, path)
    except BaseException:
        if os.path.exists(partial):
            os.unlink(partial)
        raise


def _declined_as(state: State, title: str) -> dict | None:
    fingerprint = schedroute.fingerprint(title)
    return next((d for d in state.declined if d["fingerprint"] == fingerprint or schedroute.similar(title, d["title"])), None)


def queue(state: State, proposals, job, evidence, control_repo: str, goal_ids=None) -> tuple[list[dict], list[dict]]:
    """(queued now, skipped). Changes `state` in place; saves nothing."""
    kept, skipped = proposalgate.eligible(proposals, job, evidence, control_repo, goal_ids)
    added: list[dict] = []
    declined_keys = {entry["key"] for entry in state.declined}
    for entry in kept:
        title = entry["ticket"]["title"]
        before = _declined_as(state, title)
        if before is not None:
            skipped.append({"title": title, "reason": "declined", "why": f"{REASONS['declined']} ({before['key']}: {before['reason']})"})
            continue
        if entry["key"] in declined_keys:
            skipped.append({"title": title, "reason": "declined_key", "why": f"{REASONS['declined_key']} ({entry['key']})"})
            continue
        same = next((q for q in state.queued if q["key"] == entry["key"] or schedroute.similar(title, q["ticket"]["title"])), None)
        if same is not None:
            skipped.append({"title": title, "reason": "queued", "why": f"{REASONS['queued']} ({same['key']})"})
            continue
        state.queued.append({"key": entry["key"], "ticket": entry["ticket"]})
        added.append(state.queued[-1])
    return added, skipped


def decline(state: State, key: str, reason: str, when: str) -> dict:
    """Move the queued proposal `key` to `declined`, for good."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("a decline needs a reason")
    if not _iso(when):
        raise ValueError(f"not an ISO 8601 time: {when!r}")
    found = next((q for q in state.queued if q["key"] == key), None)
    if found is None:
        raise ValueError(f"no queued proposal has the key {key!r}")
    state.queued.remove(found)
    title = found["ticket"]["title"]
    record = {"key": key, "title": title, "fingerprint": schedroute.fingerprint(title), "reason": reason.strip(), "when": when}
    state.declined.append(record)
    return record


def file_run(path: str, proposals, job, evidence, control_repo: str, goal_ids=None) -> dict:
    """One run's filing: load the state, queue what the gate allows and no
    decline excludes, save. {queued: [...], skipped: [...]}; a state that
    cannot be read raises StateError and nothing is queued."""
    state = load(path)
    added, skipped = queue(state, proposals, job, evidence, control_repo, goal_ids)
    save(path, state)
    return {"queued": added, "skipped": skipped}
