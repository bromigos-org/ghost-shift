"""Did the tick carry out the closings a doctor ordered? (docs/shift-doctor.md, "An order is not a closed ticket")

2026-12-24: a doctor counted a ticket as closed the moment it wrote the order into its run's record. The record held 20
orders, so 53 of 499 were cut away in five days, and nothing noticed: the state had let them go. Now each order is kept
in the state until the tick's plan no longer lists its ticket as open:

  told      the orders this run wrote, kept
  follow    which of them are carried out, which are not after LATE, and which are ordered again
  from_records  the same memory, read once from the doctor's own records, for a state from before it
  at_home   an order names the ticket that is open: a finding back on a later day keeps the ticket of its first day

An open ticket that list marks `kept` (the owner asked for it, it is on the owner's list or a person's) is never ordered
again; one marked `busy` (a ghost works on it, or its pull request is open) waits until that ends. Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from . import schedroute
from .markers import iso, parse_time

LATE = timedelta(hours=2)          # a doctor runs every hour and the tick every ten minutes: an order takes less than this
AGAIN = timedelta(days=1)          # and once it was ordered again, the next time is a day later
RUNS_DAYS = 7                      # how long a run's count is kept
MOST = 40                          # ordered again by one run; the oldest first
RECORD_DAYS = 30                   # how far back `from_records` is asked for
_DONE = re.compile(r"(?m)^- (finding/[0-9a-f]{16}/20[0-9]{6}): done, its check passes again$")


def _at(value):
    try:
        return parse_time(value) if isinstance(value, str) and value else None
    except (TypeError, ValueError):
        return None


def _clean(seen) -> tuple[dict, dict]:
    """(orders, runs) of a saved state, without what is not in their shape."""
    seen = seen if isinstance(seen, dict) else {}
    orders = {key: {"finding": str(e.get("finding") or "")[:200], "title": str(e.get("title") or "")[:200], "at": e["at"],
                    "times": e["times"] if isinstance(e.get("times"), int) and not isinstance(e.get("times"), bool) and e["times"] > 0 else 1}
              for key, e in (seen.get("orders") or {}).items() if schedroute.fp_of(key) and isinstance(e, dict) and _at(e.get("at"))} \
        if isinstance(seen.get("orders"), dict) else {}
    runs = {at: [int(n) for n in counts[:2]] for at, counts in (seen.get("runs") or {}).items()
            if _at(at) and isinstance(counts, list) and len(counts) == 2 and all(isinstance(n, int) and not isinstance(n, bool) for n in counts)} \
        if isinstance(seen.get("runs"), dict) else {}
    return orders, runs


def of_job(github: dict, job: str) -> dict | None:
    """The plan's open tickets this doctor filed, or None when it didn't say."""
    listed = (github.get("schedule_filing") or {}).get("open_findings")
    return {key: row for key, row in listed.items() if isinstance(row, dict) and row.get("job") == job} if isinstance(listed, dict) else None


def held(state: dict, job: str) -> set:
    """The fingerprints of what this doctor finds now, or found until its check has passed often enough."""
    out = {schedroute.finding_fp(job, key) for key in (state.get("findings") or {})}
    entries = [*(state.get("findings") or {}).values(), *(state.get("clearing") or {}).values()]
    return (out | {schedroute.fp_of(str(e.get("ticket") or "").removeprefix("tracker:")) for e in entries if isinstance(e, dict)}) - {""}


def from_records(records: list, job: str) -> dict:
    """{key: when it was last ordered} of a doctor's own run records, or the parts a long one was posted in: each says
    every order it wrote, also those that were cut out of the block the tick reads."""
    out: dict = {}
    for record in records:
        at, body = _at(record.get("created_at")), str(record.get("body") or "").replace("\r\n", "\n")
        for key in _DONE.findall(body) if at and f"<!-- agent-tracker-update schedule={job} run=" in body else ():
            out[key] = max(out.get(key, ""), iso(at))
    return out


def _home(key: str, listed) -> str:
    """The key of the open ticket for this finding: its own, or that of another day (the newest), when no ticket was ever
    made under its own as that one was open; its own when neither is listed."""
    if not isinstance(listed, dict) or key in listed or not schedroute.fp_of(key):
        return key
    return max((other for other in listed if schedroute.fp_of(other) == schedroute.fp_of(key)), key=lambda k: k.rsplit("/", 1)[-1], default=key)


def at_home(orders: list, listed) -> list:
    """These words for tickets ({key, close, ...}), each under the key its open ticket has. 2026-12-24: a finding came back
    on another day while its ticket was open, so the tick made no second one, but the doctor kept the new day's key. Its
    order to close named that, the tick knew no such ticket, and the doctor took it for carried out as it was not listed."""
    out, closing = [], set()
    for order in orders:
        order = {**order, "key": _home(order["key"], listed)}
        if order["close"]:
            if order["key"] in closing:
                continue
            closing.add(order["key"])
        out.append(order)
    return out


def follow(seen, listed, held: set, now: datetime, before: dict | None = None) -> tuple[dict | None, list, list]:
    """(the memory to keep, the orders to write again, those not carried out). `seen`: the saved memory, or None in a
    state from before it: then `before` (`from_records`) stands in, and None is returned until that was read.
    `listed`: the plan's open tickets of this doctor, or None when it said nothing: then nothing is concluded.
    `held`: the fingerprints of what is found now, or whose check has not passed often enough since."""
    if not isinstance(seen, dict):
        if before is None:
            return None, [], []
        seen = {"orders": {key: {"at": at, "times": 1} for key, at in before.items()}, "runs": {}}
        for at in before.values():
            seen["runs"].setdefault(at, [0, 0])[0] += 1
    orders, runs = _clean(seen)
    again, open_still = [], []
    if isinstance(listed, dict):
        for key in [k for k in orders if _home(k, listed) != k]:        # written under a day that has no ticket
            order = orders.pop(key)
            orders.setdefault(_home(key, listed), order)
        for key, order in list(orders.items()):
            row = listed.get(key)
            age = now - _at(order["at"])
            if isinstance(row, dict) and not row.get("kept") and schedroute.fp_of(key) not in held:
                if age < LATE:
                    continue
                found = {"key": key, **order, "ref": str(row.get("ref") or "")[:40], "title": order["title"] or str(row.get("title") or "")[:200], "busy": str(row.get("busy") or "")[:200]}
                open_still.append(found)
                if not found["busy"] and (order["times"] == 1 or age >= AGAIN):
                    again.append(found)
                continue
            # Closed: carried out. Open for a reason of its own, a person's or because the problem is back: no order any more.
            del orders[key]
            if order["at"] in runs:
                runs[order["at"]][1 if row is None else 0] += 1 if row is None else -1
    open_still.sort(key=lambda o: (o["at"], o["key"]))
    again.sort(key=lambda o: (o["at"], o["key"]))
    runs = {at: counts for at, counts in sorted(runs.items()) if now - _at(at) <= timedelta(days=RUNS_DAYS)}
    return {"orders": orders, "runs": runs}, again[:MOST], open_still


def told(memory, orders: list, now: datetime) -> dict:
    """The memory after a run wrote these orders ({key, finding, title}): each kept until it is carried out. One ordered
    again counts for this run too; the earlier run's count stays short of it, as that order was never carried out."""
    kept, runs = _clean(memory)
    at = iso(now)
    for order in orders:
        times = kept[order["key"]]["times"] + 1 if order["key"] in kept else 1
        kept[order["key"]] = {"finding": str(order.get("finding") or "")[:200], "title": str(order.get("title") or "")[:200], "at": at, "times": times}
    if orders:
        runs[at] = [len({o["key"] for o in orders}), 0]
    return {"orders": kept, "runs": runs}


def again_text(order: dict, job: str, when: str) -> str:
    """What the ticket is told the second time. The day is in it: the broker writes the same words only once."""
    return (f"Closing: the {job}'s check passed again and the finding is no longer found. It ordered this ticket closed on "
            f"{order['at'][:16].replace('T', ' ')} UTC and the ticket stayed open, so it orders it again ({when}).\n\n"
            f"If it comes back, the {job} files it again. If this was closed in error, reopen it.")


def counts(runs: dict) -> list:
    """The runs whose orders were not all carried out, the newest first: [(when, written, carried out)]."""
    return [(at, wrote, did) for at, (wrote, did) in sorted((runs or {}).items(), reverse=True) if did < wrote]
