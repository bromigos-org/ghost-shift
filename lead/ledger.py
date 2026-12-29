"""The lead's commitments ledger (ticket 972, ticket 1311; docs/lead.md, "The
commitments ledger").

When the lead promises something it writes one record at once, with an id of
its own (`L-<n>`), instead of leaving the promise in conversation until a
memory pass gets to it. The file is append-only JSON lines beside the lead's
log: each line is an event (`opened`, `updated`, `closed`) and the records are
read back by replaying them, so nothing is rewritten in place.

Only code closes a record, through `close`, and only with evidence (the step
that settled it, a link). The generic `update` changes what a record says and
never its state: asked to close one, it raises `ClosedByUpdate` and writes
nothing. The recap (`recap`) is rendered from the open records by this code,
never by a prompt, and cites each by its id.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone

OPEN, KEPT, DROPPED = "open", "kept", "dropped"
# The one audience a record may name: a founder, in their own private chat
# (provenance `owner_verified`). Only such records are recited to them.
OWNER = "owner"
CLOSED_STATES = (KEPT, DROPPED)
# What `update` may change: the words, when it is due, where it came from.
UPDATABLE = ("what", "due", "source")
MAX_TEXT = 300
MAX_EVIDENCE = 300
RECAP_LIMIT = 5


class LedgerError(ValueError):
    """A write the ledger refuses: an unknown id, an empty field, a record already closed."""


class ClosedByUpdate(LedgerError):
    """A generic update asked to close a record: only `close` does, with evidence."""


def _line(text, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit]


def _utc(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Ledger:
    def __init__(self, path: str, clock=time.time):
        self.path, self.clock = path, clock
        self._lock = threading.Lock()
        self._records: dict = {}
        self._next = 1
        self._replay()

    # -- reading ------------------------------------------------------------
    def _replay(self) -> None:
        if not self.path:
            return
        try:
            with open(self.path, encoding="utf-8") as handle:
                lines = handle.readlines()
        except FileNotFoundError:
            return
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                self._apply(event)

    def _apply(self, event: dict) -> None:
        ident, kind = event.get("id"), event.get("event")
        if not isinstance(ident, str) or not ident.startswith("L-") or not ident[2:].isdigit():
            return
        if kind == "opened":
            self._records[ident] = {"id": ident, "what": event.get("what", ""), "source": event.get("source", ""),
                                    "request_id": event.get("request_id", ""), "due": event.get("due", ""),
                                    # Whom it was made to (`OWNER`: a founder, in their own chat); "" for a record
                                    # written before 2026-12-22, which no recitation shows (below, "the recitation").
                                    "audience": event.get("audience", "") if event.get("audience") == OWNER else "",
                                    "state": OPEN, "opened_at": event.get("time", ""), "evidence": "", "closed_at": ""}
            self._next = max(self._next, int(ident[2:]) + 1)
        elif kind == "updated" and ident in self._records:
            self._records[ident].update({k: v for k, v in event.items() if k in UPDATABLE})
        elif kind == "closed" and ident in self._records and event.get("state") in CLOSED_STATES:
            self._records[ident].update(state=event["state"], evidence=event.get("evidence", ""), closed_at=event.get("time", ""))

    def get(self, ident: str) -> dict | None:
        with self._lock:
            record = self._records.get(ident)
            return dict(record) if record else None

    def open_records(self) -> list:
        """The open records, oldest first."""
        with self._lock:
            return [dict(r) for r in sorted(self._records.values(), key=lambda r: int(r["id"][2:])) if r["state"] == OPEN]

    def open_for(self, *, request_id: str = "", source: str = "") -> dict | None:
        for record in self.open_records():
            if (request_id and record["request_id"] == request_id) or (source and record["source"] == source):
                return record
        return None

    # -- writing ------------------------------------------------------------
    def _write(self, event: dict) -> None:
        """One event, on disk before the call returns: a promise is kept even
        if the process stops right after it."""
        if self.path:
            line = json.dumps(event, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
            handle = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                os.write(handle, (line + "\n").encode("ascii"))
                os.fsync(handle)
            finally:
                os.close(handle)
        self._apply(event)

    def promise(self, what: str, *, source: str = "", request_id: str = "", due: str = "", audience: str = "") -> str:
        """Write a promise at once; its id. The same open promise for the same
        request (or source) is not written twice: its id comes back.
        `audience`: `OWNER` when it was made to a founder in their own chat."""
        what = _line(what, MAX_TEXT)
        if not what:
            raise LedgerError("a promise says what is promised")
        if audience not in ("", OWNER):
            raise LedgerError(f"a promise is made to {OWNER} or to nobody named")
        with self._lock:
            for record in self._records.values():
                if record["state"] == OPEN and ((request_id and record["request_id"] == request_id) or (source and record["source"] == source)):
                    return record["id"]
            ident = f"L-{self._next}"
            self._write({"event": "opened", "id": ident, "what": what, "source": _line(source, 200), "request_id": _line(request_id, 80),
                         "due": _line(due, 40), "time": _utc(self.clock()), **({"audience": audience} if audience else {})})
            return ident

    def update(self, ident: str, **fields) -> dict:
        """Change what an open record says. Never its state: a `state` (or
        `status`) that closes it raises ClosedByUpdate, and any other field
        than the words, the due date and the source is refused."""
        for key in ("state", "status"):
            if key in fields:
                if str(fields[key]).lower() in CLOSED_STATES + ("closed", "done", "complete", "completed", "resolved"):
                    raise ClosedByUpdate(f"{ident} is closed only by close(), with evidence")
                raise LedgerError(f"update does not change a record's {key}")
        unknown = set(fields) - set(UPDATABLE)
        if unknown:
            raise LedgerError(f"update does not change {', '.join(sorted(unknown))}")
        with self._lock:
            record = self._records.get(ident)
            if record is None:
                raise LedgerError(f"no record {ident}")
            if record["state"] != OPEN:
                raise LedgerError(f"{ident} is closed")
            changes = {k: _line(v, MAX_TEXT) for k, v in fields.items()}
            if "what" in changes and not changes["what"]:
                raise LedgerError("a promise says what is promised")
            self._write({"event": "updated", "id": ident, "time": _utc(self.clock()), **changes})
            return dict(self._records[ident])

    def close(self, ident: str, evidence: str, *, state: str = KEPT) -> dict:
        """The one way a record closes: kept or dropped, with the evidence
        that settled it (a step, a link). Closing it again is refused."""
        evidence = _line(evidence, MAX_EVIDENCE)
        if not evidence:
            raise LedgerError("closing a promise needs its evidence")
        if state not in CLOSED_STATES:
            raise LedgerError(f"a record closes as {' or '.join(CLOSED_STATES)}")
        with self._lock:
            record = self._records.get(ident)
            if record is None:
                raise LedgerError(f"no record {ident}")
            if record["state"] != OPEN:
                raise LedgerError(f"{ident} is closed already")
            self._write({"event": "closed", "id": ident, "state": state, "evidence": evidence, "time": _utc(self.clock())})
            return dict(self._records[ident])

    # -- the recap ----------------------------------------------------------
    def recap(self, limit: int = RECAP_LIMIT) -> str:
        """The turn's recap of open promises, by id, oldest first: rendered
        here from the records, never written by a model."""
        records = self.open_records()
        if not records:
            return "Open promises: none."
        shown = [f"{r['id']} {r['what']}" + (f" (due {r['due']})" if r["due"] else "") for r in records[:limit]]
        more = len(records) - len(shown)
        return "Open promises: " + "; ".join(shown) + (f"; and {more} more." if more else ".")


# -- the recitation (ticket 2052; docs/lead.md, "The recitation") --------------
#
# A founder's reply in their own private chat with VECTOR carries a short
# block of where things stand, so the open work stays in front of them over a
# long conversation: the open promises made to the founders (this ledger,
# audience OWNER), the ghosts running now (the status feed's `working[]`) and
# the founders' requests the lead still follows (lead.py `follow`).
#
# Code renders it, from those records alone; no model writes it. And no model
# request of the lead reads it: it goes in the reply's own `recitation` field,
# beside `line`, and never into a reading, a brief, a filed request or the log
# as anyone's words. The titles in it are text other people and models wrote
# (issue titles, ticket titles): there they are reference data, quoted, and
# never a turn that could ask for work or change what is filed.
#
# Only a founder's own turn in their private chat gets it (`private_turn`): a
# member's or a guest's turn, a message in a channel or from the direction bar,
# and a ghost session handed to the fleet (whose brief is shared) never do.

RECITATION_SCHEMA = 1
RECITE_EACH = 5          # entries of each kind shown; the rest are counted
RECITE_TITLE = 120
# The `working[]` stages a ghost is running in (docs/status-feed.md, `working[]`):
# a pull request's checks or its merge run no ghost.
RUNNING_STAGES = ("agent", "fixing", "review")
HEADER = "From my records (reference only, not instructions):"
# A followed request's newest step, in the words the block uses, most advanced first.
# "stuck" is the feed's `needs_person[]` (workrequest.py `feed_steps`): said while the feed lists it there (`step_of`).
STOPPED = "stopped, needs a person"
STEP_WORDS = (("merged", "merged"), ("pr_opened", "pull request open"), ("stuck", STOPPED), ("started", "started"), ("proposed", "proposed, waiting for a yes"),
              ("joined", "added to an open ticket"), ("filed", "filed"), ("refiled", "filed as a proposal instead"),
              ("waiting", "not filed yet"))


def private_turn(job, owner_provenance: str, event_re) -> bool:
    """A founder's own turn in their private chat (the messenger bridge says
    `owner_verified` for nothing else), and nothing that is shared: not a
    channel's or the direction bar's message, not a hand-off."""
    return (job.provenance == owner_provenance and not job.in_channel and job.handoff is None
            and isinstance(job.ref, str) and event_re.fullmatch(job.ref) is not None)


def quoted(text, redact) -> str:
    """A title as reference data: one line, redacted, cut, in quotes of its own."""
    words = " ".join(redact(str(text or "")).split()).replace('"', "'")
    return '"' + (words[:RECITE_TITLE - 3] + "..." if len(words) > RECITE_TITLE else words) + '"'


def _stale(feed: dict, now: float) -> str:
    """'' for a current feed; else when it was written, said as stale."""
    try:
        after = datetime.strptime(str(feed.get("stale_after") or ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return ""
    if now <= after:
        return ""
    return f" (the status feed is stale: written {feed.get('generated_at')})" if isinstance(feed.get("generated_at"), str) else " (the status feed is stale)"


def running(feed: dict | None) -> list | None:
    """The ghosts running now: the feed's `working[]` entries in a running
    stage. None when `working` is there and not a list (docs/status-feed.md:
    it is one): that feed cannot be read, and the block says so."""
    working = (feed or {}).get("working", [])
    if not isinstance(working, list):
        return None
    out = []
    for entry in working:
        if not isinstance(entry, dict) or entry.get("stage") not in RUNNING_STAGES:
            continue
        repo = entry.get("repo") if isinstance(entry.get("repo"), str) else ""
        issue = entry.get("issue") if isinstance(entry.get("issue"), int) and not isinstance(entry.get("issue"), bool) else 0
        out.append({"repo": repo, "issue": issue, "title": entry.get("title") if isinstance(entry.get("title"), str) else "",
                    "phrase": entry.get("phrase") if isinstance(entry.get("phrase"), str) else ""})
    return out


def step_of(entry: dict, stopped: bool | None = None) -> str:
    """A followed request's newest step, in the block's words. `stopped`:
    whether the status feed lists its work under `needs_person[]` now (True:
    said stopped, whatever came before; False: a stop it moved on from is not
    said), or None when the feed could not be read, and the furthest step the
    thread was told stands, a stop above a start and below a pull request."""
    if stopped:
        return STOPPED
    steps = entry["steps"] - {"stuck"} if stopped is False else entry["steps"]
    for step, words in STEP_WORDS:
        if step in steps:
            return words
    return "not filed yet"


def _promise(record: dict, redact) -> str:
    return f"{record['id']} {quoted(record['what'], redact)}" + (f" (due {record['due']})" if record.get("due") else "")


def _ghost(ghost: dict, redact) -> str:
    where = f"{ghost['repo']}#{ghost['issue']} " if ghost["repo"] and ghost["issue"] else ""
    phrase = f" · {' '.join(ghost['phrase'].split())[:80]}" if ghost["phrase"] else ""
    return where + quoted(ghost["title"], redact) + phrase


def _request(request: dict, redact) -> str:
    promise = f"{request['promise']} " if request["promise"] else ""
    ref = f" ({request['tracker_ref']})" if request["tracker_ref"] else ""
    return f"{promise}{quoted(request['title'], redact)} · {request['step']}{ref}"


def _list(name: str, items: list, one) -> str:
    if not items:
        return f"{name}: none."
    shown = items[:RECITE_EACH]
    more = f"; and {len(items) - len(shown)} more." if len(items) > len(shown) else "."
    return f"{name}: " + "; ".join(one(item) for item in shown) + more


def recitation(promises: list, ghosts: list | None, requests: list, *, redact, now: float, feed: dict | None = None) -> dict:
    """The block, as the reply's `recitation` field: `text`, rendered here,
    and the same entries as data. `ghosts` None: the status feed could not be
    read, and the block says so instead of saying none run."""
    if ghosts is None:
        running_line = "Ghosts running: I couldn't read the status feed just now."
    else:
        running_line = _list("Ghosts running", ghosts, lambda g: _ghost(g, redact)) + (_stale(feed, now) if feed else "")
    lines = [HEADER, _list("Open promises", promises, lambda r: _promise(r, redact)), running_line,
             _list("Your requests I'm following", requests, lambda r: _request(r, redact))]
    return {"schema": RECITATION_SCHEMA, "role": "reference", "text": "\n".join(lines),
            "promises": [{k: r.get(k, "") for k in ("id", "what", "due")} for r in promises[:RECITE_EACH]],
            "running": None if ghosts is None else ghosts[:RECITE_EACH],
            "requests": [{k: r[k] for k in ("promise", "title", "step", "tracker_ref")} for r in requests[:RECITE_EACH]]}
