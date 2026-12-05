"""Tickets the event bus files for an alert (docs/events.md, "Subscribers":
`ticket`), until the tick says what became of each.

The router (relay.py `Router`) hands one ticket per incident here, in the
shared shape (docs/tickets.md), built by code from the event's allowlisted
facts: never a word an outsider wrote. The broker keeps it and rings the
business's bell. The tick takes the waiting tickets (`POST
/v1/events/tickets`, its identity token), writes each down as a ghost
tickets request line of source `event` and decides it by policy.yml as it
decides a ghost's (start, propose, never, every cap and lane), and reports
what became of each (`POST /v1/events/results`).

  * **One per incident.** Keyed by the source and the event's subject
    (`incident/<id>`): another alert for the same incident counts on it and
    files nothing more.
  * **Capped per source.** At most the source's `max_per_hour` and
    `max_per_day` tickets are handed to the tick; past either, a ticket
    waits (`waiting`) and goes when the window frees. Nothing is dropped.
  * **Closed by its incident.** An incident that closes before its ticket
    reached the tick is dropped (nothing to do); one already filed is
    handed to the tick to close (when nothing was started for it) or to
    note on its issue.
  * **Escalated.** A ticket not started and not closed within the source's
    `escalate_after` (default two hours) is handed to the router once, for
    the founders' channel.

Kept KEEP_SECONDS, in memory and in the broker's state file (state.py), so
a restart neither files an incident twice nor forgets an escalation.
Standard library only.
"""

from __future__ import annotations

import hashlib
import re
import threading

__all__ = ["EventTickets", "parse_results", "ticket_key", "OUTCOMES", "CLOSED", "KEEP_SECONDS", "MAX_PENDING"]

KEEP_SECONDS = 7 * 86400
MAX_PENDING = 50                 # tickets handed to the tick and not yet decided, per business
MAX_KEPT = 500                   # entries kept per business
MAX_RESULTS = 40
HOUR, DAY = 3600, 86400
# What the tick says became of a ticket (as for the desk's, desktickets.py).
OUTCOMES = ("recorded", "started", "proposed", "never")
FINAL = ("started", "proposed", "never")
# What the tick did when the incident closed: closed the ticket (nothing
# was started for it), or noted the close on it.
CLOSED = ("closed", "noted")
_KEY_RE = re.compile(r"e[0-9a-f]{24}")
_REF_RE = re.compile(r"[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}|[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}")
_RULE_RE = re.compile(r"[a-z0-9._() ,#-]{1,60}")
_URL_RE = re.compile(r"https://[^\s<>\"]{1,500}")
_MADE_RE = re.compile(r"ghost/[0-9]{1,15}/event/[1-9]")


def ticket_key(source: str, subject: str) -> str:
    """The ticket's key: one per source and subject (an incident)."""
    return "e" + hashlib.sha256(f"{source}\n{subject}".encode("utf-8")).hexdigest()[:24]


def parse_results(data) -> list | None:
    """The tick's report, `{"results": [...]}`, each entry held to its shape,
    or None. An entry is an outcome (`key`, `outcome`, `rule`, `ref`, `url`,
    `made`: `made` with `recorded` and only with it), or a close (`key`,
    `closed`: closed or noted, `ref`)."""
    if not isinstance(data, dict) or set(data) != {"results"} or not isinstance(data["results"], list) or len(data["results"]) > MAX_RESULTS:
        return None
    out = []
    for entry in data["results"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("key"), str) or not _KEY_RE.fullmatch(entry["key"]):
            return None
        if "closed" in entry:
            if set(entry) - {"key", "closed", "ref"} or entry["closed"] not in CLOSED:
                return None
            if entry.get("ref") is not None and not (isinstance(entry["ref"], str) and _REF_RE.fullmatch(entry["ref"])):
                return None
            out.append({"key": entry["key"], "closed": entry["closed"], "ref": entry.get("ref")})
            continue
        if set(entry) - {"key", "outcome", "rule", "ref", "url", "made"} or entry.get("outcome") not in OUTCOMES:
            return None
        if (entry["outcome"] == "recorded") != (isinstance(entry.get("made"), str) and bool(_MADE_RE.fullmatch(entry["made"]))):
            return None
        for name, pattern in (("rule", _RULE_RE), ("ref", _REF_RE), ("url", _URL_RE)):
            if entry.get(name) is not None and not (isinstance(entry[name], str) and pattern.fullmatch(entry[name])):
                return None
        out.append({k: entry.get(k) for k in ("key", "outcome", "rule", "ref", "url", "made")})
    return out


class EventTickets:
    """The event bus's tickets per business (the module's docstring)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._items: dict = {}       # business -> {key: entry}

    # ---- in

    def add(self, business: str, source, subject: str, delivery: str, ticket: dict, now: float, start: bool = True) -> tuple:
        """("queued" | "waiting" | "known" | "full", the entry). `source` is
        the registry's (its name, caps and escalate_after)."""
        key = ticket_key(source.name, subject)
        with self._lock:
            self._sweep(now)
            mine = self._items.setdefault(business, {})
            if key in mine:
                entry = mine[key]
                entry["alerts"] += 1
                return "known", dict(entry)
            if sum(1 for e in mine.values() if e["state"] in ("pending", "waiting")) >= MAX_PENDING or len(mine) >= MAX_KEPT:
                return "full", None
            entry = {"key": key, "source": source.name, "subject": subject, "delivery": delivery, "ticket": ticket, "start": bool(start),
                     "at": now, "released": None, "state": "waiting", "alerts": 1, "outcome": None, "rule": None, "ref": None, "url": None,
                     "made": None, "closed": None, "close": None, "escalated": False, "escalate_after": int(source.escalate_after),
                     "max_per_hour": int(source.max_per_hour), "max_per_day": int(source.max_per_day), "direct": None}
            mine[key] = entry
            self._release(business, now)
            return ("queued" if entry["state"] == "pending" else "waiting"), dict(entry)

    def close(self, business: str, source_name: str, subject: str, delivery: str, now: float) -> tuple:
        """The incident closed. ("dropped" | "closing" | "already" |
        "unknown", the entry): `dropped`, its ticket never reached the tick
        (nothing to do); `closing`, the tick will close or note it."""
        key = ticket_key(source_name, subject)
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is None:
                return "unknown", None
            if entry["closed"] is not None:
                return "already", dict(entry)
            entry["closed"] = {"delivery": delivery, "at": now}
            if entry["state"] in ("waiting", "pending") and entry["made"] is None:
                entry["state"] = "dropped"
                return "dropped", dict(entry)
            return "closing", dict(entry)

    def _release(self, business: str, now: float) -> list:
        """Hand waiting tickets to the tick as each source's caps allow,
        oldest first. Returns the entries released now."""
        mine = self._items.get(business, {})
        released = []
        for entry in sorted((e for e in mine.values() if e["state"] == "waiting"), key=lambda e: e["at"]):
            gone = [e["released"] for e in mine.values() if e["source"] == entry["source"] and e["released"] is not None]
            if (sum(1 for t in gone if now - t < HOUR) >= entry["max_per_hour"]
                    or sum(1 for t in gone if now - t < DAY) >= entry["max_per_day"]):
                continue
            entry["state"], entry["released"] = "pending", now
            released.append(dict(entry))
        return released

    # ---- the tick's side

    def pending(self, business: str, now: float) -> dict:
        """For the tick: the tickets handed over with no final outcome yet
        (a `recorded` one again, with its line's key), and the closes it has
        to carry out on tickets it filed."""
        with self._lock:
            self._sweep(now)
            self._release(business, now)
            mine = list(self._items.get(business, {}).values())
        tickets = [{"key": e["key"], "source": e["source"], "subject": e["subject"], "delivery": e["delivery"], "start": e["start"],
                    "ticket": e["ticket"], **({"made": e["made"]} if e["made"] else {})}
                   for e in sorted(mine, key=lambda e: e["at"]) if e["state"] == "pending" and e["outcome"] in (None, "recorded")]
        closes = [{"key": e["key"], "made": e["made"], "ref": e["ref"], "outcome": e["outcome"]}
                  for e in sorted(mine, key=lambda e: e["at"]) if e["closed"] is not None and e["close"] is None and e["outcome"] in FINAL]
        waiting = sum(1 for e in mine if e["state"] == "waiting")
        return {"schema": 1, "tickets": tickets, "closes": closes, "waiting": waiting}

    def record(self, business: str, results: list, now: float) -> list:
        """The tick's word on each ticket. Returns the entries it changed
        (each with what changed: `outcome` or `closed`), for the record."""
        changed = []
        with self._lock:
            mine = self._items.get(business, {})
            for result in results:
                entry = mine.get(result["key"])
                if entry is None:
                    continue
                if "closed" in result:
                    if entry["close"] is None and entry["closed"] is not None:
                        entry["close"] = result["closed"]
                        entry["state"] = "closed"
                        changed.append(dict(entry, change="closed"))
                    continue
                if entry["outcome"] in FINAL or (entry["outcome"] == "recorded" and result["outcome"] == "recorded"):
                    continue
                entry.update(outcome=result["outcome"], rule=result["rule"], ref=result["ref"], url=result["url"], made=result["made"] or entry["made"])
                changed.append(dict(entry, change="outcome"))
        return changed

    # ---- direct acts (directacts.py), planned on the incident's ticket

    def set_direct(self, business: str, key: str, plan: dict) -> None:
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is not None and entry.get("direct") is None:
                entry["direct"] = dict(plan, state="due")

    def direct_due(self, business: str, now: float) -> list:
        """Planned acts whose time came: each returned once, marked running.
        One whose alert closed meanwhile is returned marked `closed`."""
        out = []
        with self._lock:
            for entry in self._items.get(business, {}).values():
                plan = entry.get("direct")
                if not plan or plan.get("state") != "due" or plan.get("due", 0) > now:
                    continue
                plan["state"] = "running"
                out.append(dict(entry, closed_first=entry["closed"] is not None))
        return out

    def direct_done(self, business: str, key: str, result: dict, now: float) -> None:
        """What the act did; the ticket, if the tick has not taken it yet,
        says so, so the ghost carries on from there."""
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is None or not entry.get("direct"):
                return
            entry["direct"].update(state=result["result"], reason=result.get("reason") or "", at=now)
            if result.get("undo_at"):
                entry["direct"]["undo_at"] = result["undo_at"]
            if entry["outcome"] is None:
                verb = entry["direct"]["verb"].replace("_", " ")
                said = (f" The lab already acted: {result.get('did') or verb}. Check that it holds and fix the cause."
                        if result["result"] == "done" else f" The lab did not {verb} by itself: {result.get('reason') or result['result']}.")
                entry["ticket"] = dict(entry["ticket"], why=(entry["ticket"].get("why", "") + said)[:1000])

    def restore_due(self, business: str, now: float) -> list:
        """Snoozed alert policies whose time is up: each returned once."""
        out = []
        with self._lock:
            for entry in self._items.get(business, {}).values():
                plan = entry.get("direct")
                if plan and plan.get("undo_at") and not plan.get("restored") and plan["undo_at"] <= now:
                    plan["restored"] = "running"
                    out.append(dict(entry))
        return out

    def restored(self, business: str, key: str, result: dict) -> None:
        with self._lock:
            entry = self._items.get(business, {}).get(key)
            if entry is not None and entry.get("direct"):
                # A restore that failed is tried again next pass, at most until the entry is swept.
                entry["direct"]["restored"] = result["result"] if result["result"] == "done" else None
                if result["result"] != "done":
                    entry["direct"]["undo_at"] = entry["direct"]["undo_at"] + 600

    # ---- escalation

    def overdue(self, business: str, now: float) -> list:
        """Tickets not started and not closed within their source's
        `escalate_after`: each returned once, marked escalated."""
        out = []
        with self._lock:
            for entry in self._items.get(business, {}).values():
                if entry["escalated"] or entry["closed"] is not None or entry["outcome"] == "started" or entry["state"] == "dropped":
                    continue
                if now - entry["at"] >= entry["escalate_after"]:
                    entry["escalated"] = True
                    out.append(dict(entry))
        return out

    def businesses(self) -> list:
        with self._lock:
            return sorted(self._items)

    # ---- keeping

    def _sweep(self, now: float) -> None:
        for business in list(self._items):
            self._items[business] = {k: e for k, e in self._items[business].items() if now - e["at"] < KEEP_SECONDS}

    def snapshot(self, now: float) -> dict:
        """What survives a restart (state.py): the entries, built by code
        from allowlisted facts; no outsider's words, no credential."""
        with self._lock:
            self._sweep(now)
            return {b: {k: dict(e) for k, e in items.items()} for b, items in self._items.items() if items}

    def restore(self, data: dict, now: float) -> int:
        count = 0
        if not isinstance(data, dict):
            return 0
        kept = {}
        for business, items in data.items():
            if not isinstance(business, str) or not isinstance(items, dict):
                continue
            for key, entry in list(items.items())[:MAX_KEPT]:
                if (not isinstance(key, str) or not _KEY_RE.fullmatch(key) or not isinstance(entry, dict) or entry.get("key") != key
                        or not isinstance(entry.get("at"), (int, float)) or now - entry["at"] >= KEEP_SECONDS
                        or not isinstance(entry.get("ticket"), dict) or entry.get("state") not in ("waiting", "pending", "dropped", "closed")):
                    continue
                kept.setdefault(business, {})[key] = entry
                count += 1
        with self._lock:
            self._items.update(kept)
        return count
