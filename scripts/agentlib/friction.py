"""The shift doctor's friction pass (docs/shift-doctor.md, "The
friction pass").

Factory's Signals reads each day's sessions for friction and files a ticket
when a pattern passes a threshold; Cursor's review bot learned from its own
repeated findings. Ours, by code over the engine's own ledgers since the last
FRICTION_HOURS:

- `finding`: the reviewer gave the same finding (its heading, agentlib/
  repeats.py) on FRICTION_TICKETS different tickets or more: one fix in the
  brief, the engine or a check would answer them all;
- `stop`: the system stopped FRICTION_TICKETS different tickets or more for
  the same reason (an Unstick ledger class: their starts, their reviews,
  checks that never ran ...): ghosts stuck on the same step.

Each pattern is one decision-ready engine ticket on VECTOR's lane (the
doctor files it, once a day per pattern), with the tickets and counts as
evidence, never a finding's body. Standard library only.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from . import markers, repeats

__all__ = ["FRICTION_HOURS", "FRICTION_TICKETS", "KINDS", "reviews_of", "stops_of", "evaluate", "STOP_WORDS"]

FRICTION_HOURS = 48
FRICTION_TICKETS = 3
KINDS = ("finding", "stop")
MAX_LISTED = 8
# The Unstick ledger's classes, in words (agentlib/unstick.py CLASSES).
STOP_WORDS = {
    "review_cap": "used up its reviews", "turned_down": "was turned down by the reviewer until its rounds ran out",
    "starts": "used up its starts", "checks": "used its fix rounds and a clean restart with its checks still red",
    "blocked": "stopped on a question", "declined": "had its question declined", "too_large": "was too large for one change",
    "aged": "waited with no mover", "free_wait": "waited on words no one in the system owns", "needs_file": "needed a protected file",
    "no_checks": "got no checks run on its pull request",
}


def reviews_of(entries: list) -> list[dict]:
    """The Reviews ledger's verdicts that found something (markers.ReviewEntry),
    as the doctor collects them: {repo, issue, at, headings}. A request for
    changes or an approval at a risk above low; never a check's refusal."""
    out = []
    for entry in entries:
        if entry.at is None or entry.error in markers.PRE_GATE_ERRORS:
            continue
        if not (entry.verdict == "request_changes" or (entry.verdict == "approve" and entry.risk != "low")):
            continue
        headings = sorted({repeats.heading(r) for r in entry.reasons} - {""})
        if headings:
            out.append({"repo": entry.repo, "issue": entry.issue, "at": entry.at, "headings": headings})
    return out


def stops_of(lines: list) -> list[dict]:
    """The Unstick ledger's lines (agentlib/unstick.py `lines`): {card, class, at}."""
    return [{"card": line["card"], "class": line["class"], "at": line["at"]} for line in lines if line.get("at") is not None]


def evaluate(reviews: list[dict], stops: list[dict], now: datetime, hours: int = FRICTION_HOURS, tickets: int = FRICTION_TICKETS,
             clusters: list[dict] | None = None) -> list[dict]:
    """The patterns over the window: [{kind, key, words, tickets, count}],
    the most tickets first. `reviews`/`stops` as `reviews_of`/`stops_of`
    give them (their `at` a datetime). `clusters` (agentlib/labreads.py):
    groups of headings the lab's model found to name one problem, each then
    counted as one finding under its label (`wordings` says how many)."""
    since = now - timedelta(hours=hours)
    label_of = {h: c["label"] for c in clusters or [] for h in c["headings"]}
    wordings = {c["label"]: len(c["headings"]) for c in clusters or []}
    found: dict = {}
    for review in reviews:
        if review["at"] < since:
            continue
        for heading in dict.fromkeys(label_of.get(h, h) for h in review["headings"]):
            entry = found.setdefault(("finding", heading), {"tickets": set(), "count": 0})
            entry["tickets"].add(f"{review['repo']}#{review['issue']}")
            entry["count"] += 1
    for stop in stops:
        if stop["at"] < since or stop["class"] not in STOP_WORDS:
            continue
        entry = found.setdefault(("stop", stop["class"]), {"tickets": set(), "count": 0})
        entry["tickets"].add(stop["card"])
        entry["count"] += 1
    out = []
    for (kind, key), entry in found.items():
        if len(entry["tickets"]) < tickets:
            continue
        said = f" (in {wordings[key]} wordings)" if kind == "finding" and key in wordings else ""
        words = (f"The reviewer found \"{key}\"{said} on {len(entry['tickets'])} tickets" if kind == "finding"
                 else f"{len(entry['tickets'])} tickets {STOP_WORDS[key]}")
        out.append({"kind": kind, "key": key, "words": words, "tickets": sorted(entry["tickets"])[:MAX_LISTED], "count": entry["count"],
                    "how_many": len(entry["tickets"]), **({"wordings": wordings[key]} if said else {})})
    out.sort(key=lambda p: (-p["how_many"], p["kind"], p["key"]))
    return out
