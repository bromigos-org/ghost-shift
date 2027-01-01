"""Free when nothing moved (docs/schedules.md, "Free when nothing moved").

One rule for every scheduled job that may skip its model, the shift
doctor's write-up included: a run whose inputs are exactly what the last
written run's were, and comes within `hours` of that write-up, does not ask
the model. It still records that it checked ("checked, nothing new"), so a
schedule that runs often stays visibly healthy and costs nothing.

* `fingerprint(parts)`: one short digest of a run's inputs. Times of day,
  "N hours ago" ages and the run's own clock are left out, so the same
  facts read at 10:35 and at 14:35 give the same fingerprint; a date is kept,
  so a day's change still counts.
* `due(previous, current, written_at, now, hours)`: (ask the model?, why).
* `substance(text)` and `same_substance(a, b)`: whether a report says, in
  substance, what the one before it said (its claim lines, with the same
  times left out), for "found something" on a report and so a brief that
  repeats yesterday's is visible as such.

Standard library only. It decides nothing about work: it only says whether a
display job's model call would repeat itself.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta

__all__ = ["failed_marker", "read_failed", "failed_words", "fingerprint", "due", "substance", "same_substance", "normalise", "SAME_SHARE", "inputs_marker", "found_marker", "checked_marker",
           "read_inputs", "read_found", "read_checked", "with_checked"]

# Times of day (with or without seconds and zone), ISO date-times' time parts,
# and relative ages: read at another hour, the same facts.
_CLOCK = re.compile(r"(?<![0-9])(?:[01]?[0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9](?:\.[0-9]+)?)?(?:\s*(?:am|pm|AM|PM))?(?:Z|[+-][0-9]{2}:?[0-9]{2}|\s*[A-Z]{2,4}T)?")
_ISO_T = re.compile(r"(?<=[0-9]{4}-[0-9]{2}-[0-9]{2})T")
_AGE = re.compile(r"\b[0-9]+(?:\.[0-9]+)?\s*(?:s|sec|secs|seconds?|m|min|mins|minutes?|h|hr|hrs|hours?)\b(?:\s+ago)?", re.I)
_SPACE = re.compile(r"\s+")
# Dates, for a report's substance only (the inputs' fingerprint keeps them):
# yesterday's brief restated today is the same in substance.
_DATE = re.compile(r"\b[0-9]{4}-[0-9]{2}-[0-9]{2}\b|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? [0-9]{1,2}(?:, [0-9]{4})?\b"
                   r"|\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*day\b|\b(?:today|yesterday|this morning|this afternoon|tonight)\b", re.I)
# Two reports are the same in substance when this share of their claim lines
# (the larger one's) are the same after normalising.
SAME_SHARE = 0.9


def normalise(text: str) -> str:
    """Text with the clock left out: times of day, ISO times and ages."""
    text = _ISO_T.sub(" ", text)
    text = _CLOCK.sub("", text)
    text = _AGE.sub("", text)
    return _SPACE.sub(" ", text).strip()


def fingerprint(parts) -> str:
    """One digest of a run's inputs, in order: each part is text (a file's
    content, a feed, a prompt section) normalised as above."""
    digest = hashlib.sha256()
    for part in parts:
        digest.update(normalise(part if isinstance(part, str) else json.dumps(part, sort_keys=True)).encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()[:16]


def due(previous: str | None, current: str, written_at: datetime | None, now: datetime, hours: int) -> tuple[bool, str]:
    """(ask the model and write?, why): yes when there is no earlier
    fingerprint, when the inputs differ from it in any way, or when nothing
    was written for `hours`; no when they are the same within that time."""
    if not previous:
        return True, "no earlier run to compare with"
    if previous != current:
        return True, "the inputs changed"
    if written_at is None or now - written_at >= timedelta(hours=hours):
        return True, f"nothing written in {hours} h"
    return False, "the same inputs as the last written run"


def substance(text: str) -> list[str]:
    """A report's claim lines, normalised: what it says, not how it is laid
    out or when it was written. Headings, rules and empty lines left out."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "---", "<!--", "|---", "| ---")):
            continue
        line = _SPACE.sub(" ", _DATE.sub("", normalise(re.sub(r"[*_`]", "", line)))).strip().lower()
        if line:
            out.append(line)
    return out


def same_substance(a: str, b: str) -> bool:
    """Does report `a` say, in substance, what report `b` said?"""
    left, right = substance(a), substance(b)
    if not left or not right:
        return False
    shared = len(set(left) & set(right))
    return shared >= SAME_SHARE * max(len(set(left)), len(set(right)))


# ------------------------------------------------------------ in a digest
#
# A written run's digest carries its inputs' fingerprint and whether it
# found something new; a run that skipped marks the latest digest "checked,
# nothing new" (the newest such mark only), so the next run, the status feed
# and the session store can tell a quiet schedule from a stopped one.

_INPUTS = re.compile(r"<!-- agent-schedule-inputs fp=([0-9a-f]{16}) -->")
_FOUND = re.compile(r"<!-- agent-schedule-found (yes|no) why=([a-z_]{1,40}) -->")
_CHECKED = re.compile(r"<!-- agent-schedule-checked run=([0-9]{1,20}) at=([0-9TZ:-]{20}) -->")
# Which model wrote a digest (docs/schedules.md, "Claude, in order"): Claude,
# the gateway's model, or the lab's.
WROTE = ("claude", "gateway", "local")
_WROTE = re.compile(r"<!-- agent-schedule-wrote by=(claude|gateway|local) -->")


def inputs_marker(fp: str) -> str:
    return f"<!-- agent-schedule-inputs fp={fp} -->" if re.fullmatch(r"[0-9a-f]{16}", fp or "") else ""


def found_marker(found: bool, why: str) -> str:
    """`why`: `filed` (it filed items), `new` (a report that differs in
    substance from the one before), `repeat` (one that does not), `nothing`."""
    return f"<!-- agent-schedule-found {'yes' if found else 'no'} why={why} -->"


# A run whose model did not answer (scripts/schedule.py `file`): which model,
# which route and what the gateway said, for the job's card. No words of it
# are anyone's but the system's: fixed codes and a model's name.
_FAILED = re.compile(r"<!-- agent-schedule-failed id=([a-z0-9][a-z0-9-]{0,48}) model=([A-Za-z0-9._:/-]{1,80}) route=(lab|gateway|claude) "
                     r"status=([a-z0-9_]{1,30})(?: retry=([0-9TZ:-]{20}))? -->")


def failed_marker(job: str, model: str, route: str, status: str, retry_at: str = "") -> str:
    model = model if re.fullmatch(r"[A-Za-z0-9._:/-]{1,80}", model or "") else "unknown"
    route = route if route in ("lab", "gateway", "claude") else "lab"
    status = status if re.fullmatch(r"[a-z0-9_]{1,30}", status or "") else "failed"
    retry = f" retry={retry_at}" if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", retry_at or "") else ""
    return f"<!-- agent-schedule-failed id={job} model={model} route={route} status={status}{retry} -->"


def read_failed(body: str) -> dict | None:
    found = _FAILED.search(body or "")
    if not found:
        return None
    return {"id": found.group(1), "model": found.group(2), "route": found.group(3), "status": found.group(4), "retry_at": found.group(5)}


def failed_words(failed: dict) -> str:
    """The card's line for a run whose model did not answer: which model, by
    which route, and what the gateway said."""
    route = {"lab": "the lab's model", "gateway": "through the gateway", "claude": "Claude"}[failed["route"]]
    status = failed["status"]
    if status.startswith("http_"):
        what = {"http_401": "refused the key (HTTP 401)", "http_403": "refused it (HTTP 403)", "http_404": "does not know the model (HTTP 404)",
                "http_429": "is over its limit (HTTP 429)"}.get(status, f"answered HTTP {status[5:]}")
    else:
        what = {"timeout": "did not answer in time", "unreachable": "could not be reached", "not_a_completion": "answered something else",
                "too_long": "refused it as too long", "out_of_time": "ran out of the job's time", "empty_answer": "gave an empty answer",
                "cut_off": "was cut off at its length limit", "too_many_turns": "was still calling tools at its last turn",
                "limited": "is over its usage limit", "unknown": "failed for a reason the engine does not know"}.get(status, "failed")
    until = f", until {failed['retry_at'][11:16]} UTC" if failed.get("retry_at") else ""
    return f"failed: {failed['model']} ({route}) {what}{until}"[:200]


def wrote_marker(by: str) -> str:
    return f"<!-- agent-schedule-wrote by={by} -->" if by in WROTE else ""


def read_wrote(body: str) -> str | None:
    found = _WROTE.search(body or "")
    return found.group(1) if found else None


# The ledgers a run had no copy of while it worked, for the shift doctor (`silent_schedules`): the run is green all the same.
_LOST = re.compile(r"<!-- agent-schedule-lost ledgers=([a-z_]{1,40}(?:,[a-z_]{1,40}){0,99}) -->")


def lost_marker(names) -> str:
    names = sorted({name for name in names if re.fullmatch(r"[a-z_]{1,40}", str(name))})[:100]
    return f"<!-- agent-schedule-lost ledgers={','.join(names)} -->" if names else ""


def read_lost(body: str) -> list[str]:
    found = _LOST.search(body or "")
    return found.group(1).split(",") if found else []


def checked_marker(run: int, at: str) -> str:
    return f"<!-- agent-schedule-checked run={int(run)} at={at} -->"


def read_inputs(body: str) -> str | None:
    found = _INPUTS.search(body or "")
    return found.group(1) if found else None


def read_found(body: str) -> tuple[bool, str] | None:
    found = _FOUND.search(body or "")
    return (found.group(1) == "yes", found.group(2)) if found else None


def read_checked(body: str) -> tuple[int, str] | None:
    """The newest "checked, nothing new" mark: (the run, when)."""
    found = _CHECKED.search(body or "")
    return (int(found.group(1)), found.group(2)) if found else None


def with_checked(body: str, run: int, at: str) -> str:
    """A digest's body with its "checked, nothing new" mark set to this
    run (one mark only: the newest)."""
    body = _CHECKED.sub("", body or "").rstrip()
    return body + "\n" + checked_marker(run, at) + "\n"
