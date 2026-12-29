"""Task hand-overs: one ghost or line of work gives a task to another, with
notes on what was done, what was learned and what is left, linked to the
work so far (control#560, part 1).

A task keeps one identity for life (`repo#n` or a tracker key such as
`ABC-12`). Each hand-over is one record, numbered from 1 along the task's
chain; it is given by whoever holds the task now (the previous record's
`to`), and it links the work done under that holder (runs, pull requests,
commits, issues, tracker items) and the hand-over before it. Reading the
chain back gives who holds the task now and its whole work history.

    {"schema": 1, "task": "app#7", "seq": 2,
     "from": {"kind": "ghost", "id": "nova"}, "to": {"kind": "line", "id": "design"},
     "at": "2026-12-10T09:00:00Z",
     "notes": {"done": [...], "learned": [...], "left": [...]},
     "links": [{"kind": "handover", "ref": "app#7/1"}, {"kind": "pull", "ref": "app#9"}]}

A record may also carry `"reason"`: one line on why the task changes hands
(control#2935: a hand-over is an act with a reason). It is optional, and a
record without one is written and read exactly as before.

A party is a ghost (a roster id, config.GHOST_ID_RE) or a line of work (a
name as page items use, sessions/pages.py NAME_RE). People are not parties
here: a person takes a page item through the page (sessions/pages.py
`set_owner`), never through this record.

Every string in a record is checked for a credential's shape (sanitizer.py),
when a record is made and again when a stored one is read back: a record is
text other ghosts and people read, and never holds a secret. Every function
returns fresh dictionaries; nothing returned shares state with its input.

The tracker side (Plane, Linear) and the channel display are the other
parts of control#560, not this module.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from . import sanitizer
from .config import GHOST_ID_RE

__all__ = ["SCHEMA", "PARTY_KINDS", "NOTE_KEYS", "LINK_KINDS", "Invalid", "party", "notes", "links", "create", "verify", "chain",
           "holder", "history", "render"]

SCHEMA = 1
PARTY_KINDS = ("ghost", "line")
NOTE_KEYS = ("done", "learned", "left")
LINK_KINDS = ("handover", "run", "pull", "commit", "issue", "item")
MAX_NOTES = 8          # entries a key
MAX_NOTE = 300         # characters an entry
MAX_LINKS = 40
MAX_CHAIN = 200

LINE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,59}")
TASK_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,99}#[1-9][0-9]{0,9}|[A-Z][A-Z0-9]{1,9}-[1-9][0-9]{0,9}")
REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./#:@-]{0,199}")
AT_RE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})Z")
# Control characters, and the line breaks Unicode adds (NEL, LS, PS): a note
# stays one line wherever it is shown.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")
RECORD_KEYS = {"schema", "task", "seq", "from", "to", "at", "notes", "links"}
OPTIONAL_KEYS = {"reason"}


class Invalid(ValueError):
    """A hand-over that may not be made, or a stored one that may not be read."""


def _text(value, what: str, pattern=None, limit: int = MAX_NOTE) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Invalid(f"{what}: a non-empty string")
    if len(value) > limit or _CONTROL_RE.search(value):
        raise Invalid(f"{what}: at most {limit} characters on one line")
    if sanitizer.has_secret_shape(value):
        raise Invalid(f"{what}: shaped like a credential")
    if pattern is not None and not pattern.fullmatch(value):
        raise Invalid(f"{what}: not a valid value")
    return value


def _int(value, what: str, most: int) -> int:
    if type(value) is not int or not 1 <= value <= most:
        raise Invalid(f"{what}: a whole number from 1 to {most}")
    return value


def _task(value) -> str:
    return _text(value, "task", TASK_RE, 112)


def party(kind, ident) -> dict:
    """A ghost by its roster id, or a line of work by its name."""
    if kind not in PARTY_KINDS:
        raise Invalid(f"party kind: one of {', '.join(PARTY_KINDS)}")
    return {"kind": kind, "id": _text(ident, f"{kind} id", GHOST_ID_RE if kind == "ghost" else LINE_RE, 60)}


def _party(value, what: str) -> dict:
    if not isinstance(value, dict) or set(value) != {"kind", "id"}:
        raise Invalid(f"{what}: an object with kind and id")
    return party(value["kind"], value["id"])


def notes(done=(), learned=(), left=()) -> dict:
    """What was done, what was learned and what is left: lists of short lines,
    at least one line in all."""
    out = {}
    for key, value in zip(NOTE_KEYS, (done, learned, left)):
        if isinstance(value, str) or not isinstance(value, (list, tuple)):
            raise Invalid(f"notes {key}: a list of lines")
        if len(value) > MAX_NOTES:
            raise Invalid(f"notes {key}: at most {MAX_NOTES} lines")
        out[key] = [_text(line, f"notes {key}").strip() for line in value]
    if not any(out.values()):
        raise Invalid("notes: say at least what was done, learned or left")
    return out


def _notes(value) -> dict:
    if not isinstance(value, dict) or set(value) != set(NOTE_KEYS):
        raise Invalid(f"notes: an object with {', '.join(NOTE_KEYS)}")
    return notes(*(value[k] for k in NOTE_KEYS))


def links(items) -> list:
    """The work this hand-over links: `{"kind", "ref"}` each, in order, without
    repeats."""
    if isinstance(items, (str, dict)) or not isinstance(items, (list, tuple)):
        raise Invalid("links: a list")
    out, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or set(item) != {"kind", "ref"} or item["kind"] not in LINK_KINDS:
            raise Invalid(f"link: an object with kind (one of {', '.join(LINK_KINDS)}) and ref")
        ref = _text(item["ref"], f"{item['kind']} link", REF_RE, 200)
        if (item["kind"], ref) not in seen:
            seen.add((item["kind"], ref))
            out.append({"kind": item["kind"], "ref": ref})
    if len(out) > MAX_LINKS:
        raise Invalid(f"links: at most {MAX_LINKS}")
    return out


def _stamp(at) -> str:
    # A tzinfo whose utcoffset() is None is naive all the same: astimezone()
    # would read it as the machine's local time.
    if not isinstance(at, datetime) or at.utcoffset() is None:
        raise Invalid("at: a datetime with a time zone")
    at = at.astimezone(timezone.utc)
    # Written by hand: strftime("%Y") drops the leading zeros of a year below
    # 1000 on Linux, and the reader wants four digits.
    return f"{at.year:04d}-{at.month:02d}-{at.day:02d}T{at.hour:02d}:{at.minute:02d}:{at.second:02d}Z"


def _parse_at(value) -> datetime:
    match = AT_RE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise Invalid("at: a UTC time as YYYY-MM-DDTHH:MM:SSZ")
    try:
        return datetime(*(int(part) for part in match.groups()), tzinfo=timezone.utc)
    except ValueError:
        raise Invalid("at: not a real time") from None


def create(task, by, to, done=(), learned=(), left=(), work=(), previous=None, at=None, reason=None) -> dict:
    """The record of `by` handing `task` to `to`. The first hand-over of a task
    has no `previous`; each later one is given by the holder `previous` named,
    for the same task, and links it. `reason`, when given, is one line on why
    the task changes hands."""
    task = _task(task)
    by, to = _party(by, "from"), _party(to, "to")
    if by == to:
        raise Invalid("to: a task is handed to someone else")
    seq = 1
    linked = []
    if previous is not None:
        previous = verify(previous)
        if previous["task"] != task:
            raise Invalid("task: a task keeps one identity across its hand-overs")
        if previous["to"] != by:
            raise Invalid("from: only the task's holder hands it over")
        seq = previous["seq"] + 1
        linked.append({"kind": "handover", "ref": f"{task}/{previous['seq']}"})
    when = _stamp(at if at is not None else datetime.now(timezone.utc))
    if previous is not None and _parse_at(when) < _parse_at(previous["at"]):
        raise Invalid("at: not before the hand-over it follows")
    record = {"schema": SCHEMA, "task": task, "seq": seq, "from": by, "to": to, "at": when,
              "notes": notes(done, learned, left), "links": links(linked + list(links(work)))}
    if reason is not None:
        record["reason"] = reason
    return verify(record)


def verify(record) -> dict:
    """A stored record checked whole, as a fresh copy; Invalid otherwise."""
    if not isinstance(record, dict) or not RECORD_KEYS <= set(record) <= RECORD_KEYS | OPTIONAL_KEYS:
        raise Invalid(f"record: an object with {', '.join(sorted(RECORD_KEYS))}, and optionally {', '.join(sorted(OPTIONAL_KEYS))}")
    if type(record["schema"]) is not int or record["schema"] != SCHEMA:
        raise Invalid(f"schema: {SCHEMA}")
    out = {"schema": SCHEMA, "task": _task(record["task"]), "seq": _int(record["seq"], "seq", MAX_CHAIN), "from": _party(record["from"], "from"),
           "to": _party(record["to"], "to"), "at": record["at"], "notes": _notes(record["notes"]), "links": links(record["links"])}
    if "reason" in record:
        out["reason"] = _text(record["reason"], "reason").strip()
    _parse_at(out["at"])
    if out["from"] == out["to"]:
        raise Invalid("to: a task is handed to someone else")
    handovers = [link["ref"] for link in out["links"] if link["kind"] == "handover"]
    expected = [f"{out['task']}/{out['seq'] - 1}"] if out["seq"] > 1 else []
    if handovers != expected:
        raise Invalid("links: a hand-over links the one before it, and only that one")
    return out


def chain(records) -> list:
    """A task's hand-overs in order, each checked and linked to the one before:
    one task, numbered 1, 2, 3 …, each given by the holder before it, never
    earlier in time. Fresh copies."""
    if isinstance(records, (str, dict)) or not isinstance(records, (list, tuple)):
        raise Invalid("chain: a list of records")
    if len(records) > MAX_CHAIN:
        raise Invalid(f"chain: at most {MAX_CHAIN} hand-overs")
    out = []
    for record in records:
        record = verify(record)
        if out:
            before = out[-1]
            if record["task"] != before["task"]:
                raise Invalid("chain: a task keeps one identity across its hand-overs")
            if record["from"] != before["to"]:
                raise Invalid("chain: only the task's holder hands it over")
            if _parse_at(record["at"]) < _parse_at(before["at"]):
                raise Invalid("chain: a hand-over is not earlier than the one before")
        if record["seq"] != len(out) + 1:
            raise Invalid("chain: hand-overs numbered 1, 2, 3 … in order")
        out.append(record)
    return out


def holder(records) -> dict | None:
    """Who holds the task now (a copy), or None before its first hand-over."""
    records = chain(records)
    return dict(records[-1]["to"]) if records else None


def history(records) -> list:
    """The task's work history, oldest first: each hand-over's own work links,
    with the hand-over that brought them and who did the work."""
    out = []
    for record in chain(records):
        for link in record["links"]:
            if link["kind"] != "handover":
                out.append({"seq": record["seq"], "by": dict(record["from"]), "kind": link["kind"], "ref": link["ref"]})
    return out


def render(record) -> str:
    """One hand-over as plain text for a reader."""
    record = verify(record)
    who = lambda p: f"{p['kind']} {p['id']}"  # noqa: E731
    lines = [f"Hand-over {record['seq']} of {record['task']}: {who(record['from'])} to {who(record['to'])}, {record['at']}"]
    if record.get("reason"):
        lines.append(f"Reason: {record['reason']}")
    for key, title in zip(NOTE_KEYS, ("Done", "Learned", "Left")):
        if record["notes"][key]:
            lines.append(f"{title}:")
            lines.extend(f"- {line}" for line in record["notes"][key])
    if record["links"]:
        lines.append("Work: " + ", ".join(f"{link['kind']} {link['ref']}" for link in record["links"]))
    return "\n".join(lines)
