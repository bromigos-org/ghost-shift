"""A company's capability card (docs/capabilities.md).

What a company has for its agents, in one list the broker builds from its
own configuration and desks, never from a prompt: each connection and how it
stands (the Connections screen's rows, connections.py `catalogue`), each
named read of the business's admin system with a plain sentence on what it
reads, each act with what it changes and what it costs, and the reads of its
Google Workspace. A read or an act added to the lab's configuration is on
the card at the broker's next start, with no prompt edited anywhere.

Who reads it:

  * a scheduled job's observe job, `POST /v1/capabilities` with its identity
    (as `/v1/admin/read`); the model job puts it in the prompt, each entry
    marked as given to this run or as existing but not given
    (scripts/agentlib/capcard.py);
  * a ghost's run and VECTOR's desk, `GET /v1/session/capabilities` with the
    run's session grant; the answer also says what this grant was given.

Never a value, a host, a tool's real name or a fixed argument: names, plain
sentences, field names, states and costs only. Standard library only.
"""

from __future__ import annotations

import re

__all__ = ["card", "SCHEMA", "MAX_ENTRIES", "GOOGLE_READS"]

SCHEMA = 1
MAX_ENTRIES = 120
MAX_SAYS = 300
# The Google Workspace reads a schedule may name (docs/google.md), with what each reads.
GOOGLE_READS = (
    ("calendar-read", "The business's calendars: each event's time, title, attendees and links, for the days the job names."),
    ("drive-read", "The business's Drive and Docs: files' names and, for the files the job names, their text."),
    ("meeting-read", "A call's record: the notes and transcript Meet wrote, every line numbered."),
)
_PLAIN = re.compile(r"[^\x00-\x1f\x7f]*")


def _line(text, most: int = MAX_SAYS) -> str:
    """One plain line, at most `most` characters; control characters dropped."""
    text = " ".join(str(text or "").split())
    text = "".join(c for c in text if _PLAIN.fullmatch(c))
    return text if len(text) <= most else text[:most - 1].rstrip() + "…"


def _money(hundredths: int, unit: str) -> str:
    return f"{hundredths / 100:g} {unit}".strip()


def _fields(query) -> list:
    """The field names a read's answer may hold, dimensions first."""
    return sorted(query.dimensions) + sorted(k for k in query.keys if k not in query.dimensions)


def read_entry(query) -> dict:
    """One admin read on the card."""
    fields = _fields(query)
    says = getattr(query, "about", "") or (
        f"Reads `{query.name}` from the business's admin system: aggregates only"
        + (f" ({', '.join(fields[:10])}{', …' if len(fields) > 10 else ''})" if fields else "") + ".")
    who = "owners" if query.audience == "owners" else "any_job" if query.any_job else "named"
    return {"id": f"read.{query.name}", "kind": "read", "name": query.name, "says": _line(says), "reads": fields[:40],
            "who": who, "lead": bool(query.lead), "page": query.page is not None,
            "cost": "free: no budget; counted only in the admin system's own limits",
            "how": "a scheduled job with `admin-read` that names it in `admin_reads`"
                   + (" (or names none: it is read for every such job)" if query.any_job else "")
                   + (", owners-only jobs alone" if query.audience == "owners" else "")}


def act_entry(act, site, catalog_entry: dict | None, spend: dict | None) -> dict:
    """One act on the card: what it changes and what it costs."""
    fields = sorted(act.fields.fields) if act.fields is not None else []
    where = act.connection or "the admin system"
    says = (f"Makes `{act.name}` through {where}"
            + (f", from the fields {', '.join(fields[:10])}" if fields else "")
            + ("; it goes outward (seen outside the business)" if act.outward else "; it stays inside the business") + ".")
    budget = site.budgets.get(act.connection)
    if act.free:
        cost = "free: no budget"
    else:
        parts = []
        if act.per_call:
            parts.append(f"{_money(act.per_call, budget.unit if budget else '')} a call")
        if act.cost_field or act.estimate:
            parts.append("the product reports its cost")
        if budget is not None:
            parts.append(f"from the {act.connection or 'reading'} budget of {_money(budget.amount, budget.unit)} a {budget.period}")
            if spend and spend.get("left") is not None:
                parts.append(f"{spend['left']} {budget.unit} left this {budget.period}")
            if budget.per_act:
                parts.append(f"at most {_money(budget.per_act, budget.unit)} an act")
        cost = "; ".join(parts) or "costs; no budget listed, so it cannot run"
    available = (catalog_entry or {}).get("available") or "unknown"
    return {"id": f"act.{act.name}", "kind": "act", "name": act.name, "says": _line(says), "changes": "outward" if act.outward else "inside",
            "fields": fields[:40], "cost": _line(cost, 200), "available": _line(available, 60),
            "how": "a ticket or a job that a person allowed acts (docs/tools.md)"}


def connection_entry(row: dict) -> dict:
    """A Connections row on the card: the screen's own words."""
    out = {"id": f"connection.{row['id']}", "kind": "connection", "name": _line(row.get("name"), 80), "state": row.get("state"),
           "may": list(row.get("may") or []), "says": _line(row.get("detail") or "", MAX_SAYS)}
    if row.get("needs"):
        out["needs"] = _line(row["needs"], MAX_SAYS)
    return out


def card(broker, business: str, rows: list | None = None) -> dict:
    """The business's card. `broker` is the running Broker (broker.py);
    `rows` the Connections catalogue when the caller has it already.
    Nothing here calls a service: it reads what the desks already know."""
    if rows is None:
        from connections import catalogue  # beside this file
        rows = catalogue(broker, business, getattr(broker, "connections_config", None))
    entries = [connection_entry(row) for row in rows if row.get("group") != "budgets"]
    admin = getattr(broker, "admin", None)
    site = getattr(admin, "sites", {}).get(business) if admin is not None else None
    for query in (site.queries if site is not None else ()):
        entries.append(read_entry(query))
    google = getattr(broker, "google", None)
    if google is not None and business in getattr(google, "sites", {}):
        for name, says in GOOGLE_READS:
            entries.append({"id": f"google.{name}", "kind": "read", "name": name, "says": says, "who": "named",
                            "cost": "free: no budget", "how": f"a scheduled job whose `tools` lists `{name}`"})
    acts = getattr(broker, "acts", None)
    acts_site = acts.site(business) if acts is not None else None
    if acts_site is not None:
        catalog = acts.catalog(business) or {}
        by_name = {entry["act"]: entry for entry in catalog.get("acts") or []}
        spend = {total.get("connection"): total for total in catalog.get("spend") or []}
        for act in acts_site.acts.values():
            entries.append(act_entry(act, acts_site, by_name.get(act.name), spend.get(act.connection)))
    # Other kinds a module adds (`extra_capabilities(business)`: the Google Analytics reports, GS-395).
    for more in getattr(broker, "capability_sources", ()) or ():
        entries.extend(more(business))
    return {"schema": SCHEMA, "business": business, "entries": entries[:MAX_ENTRIES],
            **({"left_out": len(entries) - MAX_ENTRIES} if len(entries) > MAX_ENTRIES else {})}
