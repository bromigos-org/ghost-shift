"""Tickets VECTOR's desk files while the call is still on (docs/desk.md,
"File tickets and start ghosts"; docs/meetings.md, "What starts by itself").

The desk holds no GitHub credential and starts nothing. Its brain hands a
ticket, in the shared shape (docs/tickets.md), to the broker on its session
grant (`POST /v1/session/ticket`); the broker keeps it here, in memory, and
rings the business's bell so the tick comes now rather than on its clock.
The tick takes the waiting tickets (`POST /v1/desk/tickets`, its identity
token), decides each by policy.yml exactly as it decides a ghost's, and
reports what became of each (`POST /v1/desk/results`); the desk reads its
own tickets' state back (`GET /v1/session/tickets`) and shows it on the
shared screen.

Limits: MAX_PER_RUN tickets a desk run, MAX_PENDING waiting per business,
each kept KEEP_SECONDS. A restart forgets them (the desk sees its ticket
never got an outcome, and the call's end hands its tickets.json to the
finish job as before). The broker checks only the envelope; the tick holds
the ticket to its shape (agentlib/ticketshape.py). The ticket is the people's
words in the call: data, never instructions, and never logged.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading

__all__ = ["DeskTickets", "parse_ticket", "parse_results", "MAX_PER_RUN", "MAX_TICKET_BYTES", "OUTCOMES"]

MAX_PER_RUN = 3
MAX_PENDING = 20
KEEP_SECONDS = 12 * 3600
MAX_TICKET_BYTES = 8 * 1024
MAX_RESULTS = 40
# What the tick says became of a ticket: written down (its line is in the
# ledger, the next tick decides it), started (an issue with the start
# label), proposed (an issue or tracker item waiting for a person), never
# (not filed, with the rule).
OUTCOMES = ("recorded", "started", "proposed", "never")
_KEY_RE = re.compile(r"[1-9]")
_REF_RE = re.compile(r"[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}|[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}")
_RULE_RE = re.compile(r"[a-z0-9._-]{1,60}")
_URL_RE = re.compile(r"https://[^\s<>\"]{1,500}")
_ENTRY_KEY_RE = re.compile(r"[0-9]{1,15}\.[0-9]{1,4}/[1-9]")
_ANCHOR_RE = re.compile(r"github:[0-9]{1,20}#[0-9]{1,9}")
_MADE_RE = re.compile(r"ghost/[0-9]{1,15}/call/[1-9]")


def parse_ticket(body: bytes) -> tuple[str, dict] | None:
    """(its number in this run, "1" to "3"; the ticket as sent) from
    `{"key": "1", "ticket": {...}}`, or None. The ticket is an object of at
    most MAX_TICKET_BYTES; its fields are the tick's to check."""
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != {"key", "ticket"} or not isinstance(data["ticket"], dict):
        return None
    if not isinstance(data["key"], str) or not _KEY_RE.fullmatch(data["key"]) or int(data["key"]) > MAX_PER_RUN:
        return None
    if len(json.dumps(data["ticket"], separators=(",", ":"), ensure_ascii=True)) > MAX_TICKET_BYTES:
        return None
    return data["key"], data["ticket"]


def parse_results(body: bytes) -> list | None:
    """The tick's report: `{"results": [{"key", "outcome", "rule", "ref",
    "url", "made"}]}`, each held to its shape, or None. `made`, the key of
    the line the tick wrote it down under, comes with `recorded` and only
    with it."""
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != {"results"} or not isinstance(data["results"], list) or len(data["results"]) > MAX_RESULTS:
        return None
    out = []
    for entry in data["results"]:
        if (not isinstance(entry, dict) or set(entry) - {"key", "outcome", "rule", "ref", "url", "made"} or not isinstance(entry.get("key"), str)
                or not _ENTRY_KEY_RE.fullmatch(entry["key"]) or entry.get("outcome") not in OUTCOMES):
            return None
        if (entry["outcome"] == "recorded") != (isinstance(entry.get("made"), str) and bool(_MADE_RE.fullmatch(entry["made"]))):
            return None
        for field, pattern in (("rule", _RULE_RE), ("ref", _REF_RE), ("url", _URL_RE)):
            if entry.get(field) is not None and not (isinstance(entry[field], str) and pattern.fullmatch(entry[field])):
                return None
        out.append({"key": entry["key"], "outcome": entry["outcome"], "rule": entry.get("rule"), "ref": entry.get("ref"), "url": entry.get("url"),
                    "made": entry.get("made")})
    return out


class DeskTickets:
    """The desk's tickets per business, until the tick reports what became
    of each and a while after (for the desk to show)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict = {}           # business -> {key: entry}

    def _sweep(self, now: float) -> None:
        for business in list(self._items):
            self._items[business] = {k: e for k, e in self._items[business].items() if now - e["at"] < KEEP_SECONDS}

    def add(self, business: str, run_id: str, run_attempt: str, anchor: str, number: str, ticket: dict, now: float) -> tuple[str, dict | None]:
        """("queued" | "duplicate" | "conflict" | "full" | "not_a_call", the
        entry). The same number with the same ticket again is the same
        entry; with another ticket, a conflict."""
        if not _ANCHOR_RE.fullmatch(anchor or ""):
            return "not_a_call", None
        key = f"{run_id}.{run_attempt}/{number}"
        digest = hashlib.sha256(json.dumps(ticket, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        with self._lock:
            self._sweep(now)
            mine = self._items.setdefault(business, {})
            if key in mine:
                return ("duplicate" if mine[key]["digest"] == digest else "conflict"), dict(mine[key])
            if sum(1 for e in mine.values() if e["outcome"] is None) >= MAX_PENDING:
                return "full", None
            entry = {"key": key, "anchor": anchor, "ticket": ticket, "digest": digest, "at": now, "outcome": None, "rule": None, "ref": None, "url": None,
                     "made": None}
            mine[key] = entry
            return "queued", dict(entry)

    def pending(self, business: str, now: float) -> dict:
        """For the tick: the tickets with no final outcome yet, oldest first.
        A `recorded` one is listed again, with the key of the line it was
        written down under (`made`): the tick answers it from that line."""
        with self._lock:
            self._sweep(now)
            entries = sorted((e for e in self._items.get(business, {}).values() if e["outcome"] in (None, "recorded")), key=lambda e: e["at"])
            return {"schema": 1, "tickets": [{"key": e["key"], "anchor": e["anchor"], "ticket": e["ticket"], **({"made": e["made"]} if e["made"] else {})}
                                             for e in entries]}

    def record(self, business: str, results: list, now: float) -> int:
        """The tick's outcomes. A final one (started, proposed, never) is
        kept for the desk to show until the entry is swept."""
        count = 0
        with self._lock:
            mine = self._items.get(business, {})
            for result in results:
                entry = mine.get(result["key"])
                if entry is None or entry["outcome"] in ("started", "proposed", "never") or (entry["outcome"] == "recorded" and result["outcome"] == "recorded"):
                    continue
                entry.update(outcome=result["outcome"], rule=result["rule"], ref=result["ref"], url=result["url"], made=result["made"] or entry["made"])
                count += 1
        return count

    def of_run(self, business: str, run_id: str, run_attempt: str) -> list:
        """One desk run's tickets and where each stands, for its screen."""
        prefix = f"{run_id}.{run_attempt}/"
        with self._lock:
            return [{"key": e["key"].split("/", 1)[1], "title": str(e["ticket"].get("title") or "")[:120], "state": e["outcome"] or "waiting",
                     "rule": e["rule"], "ref": e["ref"], "url": e["url"]}
                    for e in sorted(self._items.get(business, {}).values(), key=lambda e: e["key"]) if e["key"].startswith(prefix)]
