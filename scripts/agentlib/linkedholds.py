"""A public issue waits on private work without naming it (ticket 621,
control#2310, and its three parts control#2561, #2562, #2563).

An issue the system filed from a tracker item is held by the `waits-on:`
lines of that item's own text, as if they were in the issue: a person
writes the wait once, in the private item, and the public issue's text
names nothing private.

What the tick knows of an item's waits is written down first, in the
private Plane ledger of the control repository, as a hold line per issue:

    <!-- agent-linked-hold repo=<repo> issue=<n> item=<uuid> run=<run> -->
    waits-on: ticket ticket 63 done
    waits-on: pr lab-infra#12 merged

(no `waits-on:` line: a release). The newest line for an issue is its hold.
The tick reads the item's text when the tracker lists it this tick (and
everyone who wrote it is a member); a hold line is planned when what the
text says differs from the hold. When the text is not listed, the ledger
link is absent, or the tracker label is gone, the saved hold still holds:
each tick checks its lines again (`Planner.waits_met`) without the item,
and the issue starts by itself once they all hold.

Three rules keep a verified hold from slipping (the reviewer's findings on
control#2310):

  * the hold line is written before the note on the issue, and a note that
    fails leaves the line (act.py `linked_hold`), so the next tick holds it
    without the item's text (control#2561);
  * a hold is read from its own line, whatever this tick's snapshot lacks:
    the ledger link to the item, the item, or the issue's tracker label
    (control#2562, control#2563);
  * a line that holds work back counts from the bot alone (it can only hold
    back); a release must also pass the run check, else the line before it
    stands. An issue never held starts as before.

The note on the issue names nothing private (`NOTE`). Standard library only.
"""

from __future__ import annotations

import re

from . import groom, markers

__all__ = ["MARKER_RE", "NOTE", "comment", "lines", "current"]

MARKER_RE = re.compile(r"\A<!-- agent-linked-hold repo=([A-Za-z0-9._-]{1,100}) issue=([1-9][0-9]{0,8}) "
                       r"item=([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}) run=([0-9]{1,15}) -->(?:\n|\Z)")
# What the issue says, once, when a hold begins: nothing private, no item, no number.
NOTE = ("This issue waits on work tracked internally. It starts by itself once that work is done, "
        "so nothing here needs doing until then.\n\n<!-- agent-linked-hold-note -->")
MAX_LINES = 10


def comment(repo: str, issue: int, item: str, waits: list, run: int) -> str:
    """The hold line for the Plane ledger: the marker, then each of the
    item's `waits-on:` lines as `groom.waits_on` read them (none: a release)."""
    head = f"<!-- agent-linked-hold repo={repo} issue={int(issue)} item={item} run={int(run)} -->"
    if not MARKER_RE.match(head):
        raise ValueError("bad linked hold line")
    said = [f"waits-on: {w}" for w in list(dict.fromkeys(str(w) for w in waits))[:MAX_LINES]]
    if any(not groom.waits_on(line) for line in said):
        raise ValueError("a wait no check reads")
    return "\n".join([head, *said])


def lines(comments: list, author: str) -> list[dict]:
    """Every well-formed hold line `author` wrote and never edited, oldest
    first: {repo, issue, item, run, at, waits (groom.waits_on), release}.
    Whether its run counts is the caller's to ask."""
    from . import trackers
    out = []
    for entry in comments or []:
        if (entry.get("user") or {}).get("login") != author or trackers._edited(entry):
            continue
        body = str(entry.get("body") or "").replace("\r\n", "\n")
        match = MARKER_RE.match(body)
        if not match:
            continue
        try:
            at = markers.parse_time(entry["created_at"])
        except (KeyError, TypeError, ValueError):
            continue
        waits = groom.waits_on(body[match.end():])
        out.append({"repo": match.group(1), "issue": int(match.group(2)), "item": match.group(3), "run": int(match.group(4)), "at": at,
                    "waits": waits, "release": not waits})
    out.sort(key=lambda e: e["at"])
    return out


def current(entries: list, repo: str, issue: int, run_ok) -> dict | None:
    """The issue's hold: its newest line, a release only when `run_ok(line)`
    (else the line before it stands), or None when it never had one."""
    for line in reversed(entries):
        if line["repo"] != repo or line["issue"] != int(issue):
            continue
        if line["release"] and not run_ok(line):
            continue
        return line
    return None
