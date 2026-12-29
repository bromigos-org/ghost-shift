"""A business's connections, on every surface (docs/sessions.md,
"Connections"; docs/connections.md).

The account broker holds every credential of a business and knows how each
stands. It sends the whole catalogue (Google Workspace, mail, the tracker,
GitHub, the model accounts, the business's own tools, the budgets and the
switches, social accounts) every two minutes as one `connections.synced`
event in the company's standing session `connections:lab` (kind
`connections`, adapter `connections`), as the relay writer. The store keeps
the latest list (`connection_feed`, migration 016) and answers it on
GET /v1/connections and /v1/svc/connections, with each Claude account's
latest usage reading joined in (`account.usage`), so the phone, the watch,
the desktop, the Lab board and the command line all say the same thing.

Never a value: the broker sends none, the payload allowlist holds no field
for one, and every text is cleaned and redacted on the way in like every
event's. No decision reads it. Standard library only (psycopg is the
caller's), like calendar_feed.py.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

TYPES = ("connections.synced",)
# A founder's connect, change or disconnect, from the connections receiver
# (connect.py, the store's `connect` writer).
CHANGE_TYPES = ("connection.changed",)
CHANGE_KEY_RE = re.compile(r"connect/[a-z][a-z0-9_.-]{0,59}/[0-9a-f]{32}")
ACTIONS = ("connected", "stored", "changed", "disconnected")
MAX_CHANGES = 20
ANCHOR = "connections:lab"
ADAPTER = "connections"
KIND = "connections"
KEY_RE = re.compile(r"connections/lab/[0-9]{8}T[0-9]{6}Z")
MAX_ENTRIES = 60
# The broker sends every two minutes; a list not heard of in this long is stale.
STALE_SECONDS = 1800
# A founder's stored value no part of the lab reports (its reader is the
# model gateway, or switched off): after this long with reports that leave it
# out (the lab copies Vault into the broker within 10 minutes), the store
# shows it `stored`, "stored, not in use yet", rather than nothing.
UNREPORTED_SECONDS = 600

GROUPS = ("workspace", "mail", "tracker", "code", "models", "tools", "budgets", "social")
STATES = ("connected", "not_connected", "needs_signin", "refused", "expiring", "not_available", "on", "off", "stopped")
CONNECT = ("oauth", "token", "settings", "lab", "later")
MAY = ("read", "write", "act")
_ID = re.compile(r"[a-z][a-z0-9_.-]{0,59}")

_L = lambda n: ("line", n)  # noqa: E731
_T, _B, _I = ("time",), ("bool",), ("int",)
ON_OFF = ("on", "off")
PERIODS = ("day", "week", "month")

# The payload allowlist (sessions.py PAYLOADS["connections.synced"]).
ENTRY = {
    "id": _L(60), "group": ("one", GROUPS), "name": _L(80), "provider": _L(40), "state": ("one", STATES), "as_whom": _L(120), "since": _T,
    "may": ("words", 3, MAY), "outward": _B, "last_ok": _T, "last_refused": _T, "refused_reason": _L(40), "expires_at": _T, "detail": _L(300),
    "needs": _L(300), "connect": ("one", CONNECT), "host": _L(120), "account": _L(20), "borrowed_from": _L(40),
    "customer_data": ("one", ("marked", "not_marked")), "acts": _I, "queries": _I,
    # A Google account's row (docs/google.md, "Several accounts"): the business's default account, and who may use it.
    "default": _B, "use": ("one", ("all", "meeting")),
    "budget": ("object", {"unit": _L(10), "period": ("one", PERIODS), "period_end": _T, "budget": _L(20), "spent": _L(20), "reserved": _L(20),
                          "left": _L(20), "per_act": _L(20), "per_run": _L(20), "acts": _I, "unknown": _I, "refused_24h": _I, "held": _I}),
    "switches": ("object", {"acts": ("one", ON_OFF), "outward": ("one", ON_OFF), "stop": _B}),
    # The fleet itself (broker/connections.py, the `fleet` row): the tick's switch and when it was
    # last heard, what drives it, whether a timer pool runs its clock, the shells' egress mode,
    # and the engine commit the control repository carries; and the reviews waiting for their
    # reviewers' plan to reset, each ticket and when.
    "fleet": ("object", {"enabled": _B, "heard_at": _T, "driver": ("one", ("heartbeat", "schedule", "event")), "timer": _B,
                         "egress": ("one", ("observe", "enforce")), "engine": _L(40),
                         "review_waits": ("list", 20, {"repo": _L(100), "issue": _I, "until": _T})}),
}
PAYLOAD = {"pass": _L(40), "entries": ("list", MAX_ENTRIES, ENTRY)}
# Never a value: the connection, what was done, as whom, and the founder's sentence.
CHANGE_PAYLOAD = {"connection": _L(60), "action": ("one", ACTIONS), "as_whom": _L(120), "words": _L(200),
                  "surface": ("one", ("phone", "watch", "desktop", "tui", "cli", "board"))}


def check_payload(kind: str, payload: dict, anchor: str, key: str) -> str:
    """'' when the event is the catalogue's own shape, else the reason word."""
    if kind in CHANGE_TYPES:
        if anchor != ANCHOR:
            return "connections_events_need_the_connections_anchor"
        found = CHANGE_KEY_RE.fullmatch(key or "")
        if found is None or key.split("/")[1] != payload.get("connection") or not _ID.fullmatch(payload.get("connection") or ""):
            return "connection_change_names_another_connection"
        if not payload.get("action") or not payload.get("words"):
            return "connection_change_needs_action_and_words"
        return ""
    if kind not in TYPES or anchor != ANCHOR:
        return "connections_events_need_the_connections_anchor"
    if not KEY_RE.fullmatch(key or ""):
        return "connections_key_not_valid"
    seen = set()
    for entry in payload.get("entries") or []:
        if not _ID.fullmatch(entry.get("id") or "") or entry.get("group") is None or entry.get("state") is None or not entry.get("name"):
            return "connection_entry_not_valid"
        if entry["id"] in seen:
            return "connection_entry_twice"
        seen.add(entry["id"])
    return ""


def digest(payload: dict) -> str:
    entries = sorted(payload.get("entries") or [], key=lambda e: e.get("id") or "")
    return hashlib.sha256(json.dumps(entries, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def unchanged(conn, tenant_id: str, payload: dict) -> bool:
    """The list the store already holds, whatever the pass: not written again."""
    row = conn.execute("SELECT digest FROM connection_feed WHERE tenant_id = %s", (tenant_id,)).fetchone()
    return row is not None and row[0] == digest(payload)


def apply(conn, tenant_id: str, session_id: str, seq: int, payload: dict, now: datetime, jsonb) -> dict:
    entries = sorted(payload.get("entries") or [], key=lambda e: e["id"])
    conn.execute("INSERT INTO connection_feed (tenant_id, session_id, entries, digest, seq, pass, synced_at) VALUES (%s, %s, %s, %s, %s, %s, %s) "
                 "ON CONFLICT (tenant_id) DO UPDATE SET session_id = EXCLUDED.session_id, entries = EXCLUDED.entries, digest = EXCLUDED.digest, "
                 "seq = EXCLUDED.seq, pass = EXCLUDED.pass, synced_at = EXCLUDED.synced_at",
                 (tenant_id, session_id, jsonb(entries), digest(payload), seq, payload.get("pass"), now))
    return dict(payload, entries=entries)


# ------------------------------------------------------------------ reading

ORDER = {group: n for n, group in enumerate(GROUPS)}


def _iso(moment):
    return moment.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def _usage(conn, tenant_id: str) -> dict:
    """Each Claude account's latest reading (`account.usage`), by number."""
    rows = conn.execute(
        "SELECT DISTINCT ON (payload->>'account') payload FROM event WHERE tenant_id = %s AND type = 'account.usage' "
        "AND payload->>'engine' = 'claude' ORDER BY payload->>'account', occurred_at DESC, recorded_at DESC", (tenant_id,)).fetchall()
    return {str((r[0] or {}).get("account")): r[0] or {} for r in rows}


def _newer(own: dict | None, lent: dict | None) -> tuple:
    """(the reading to show, whose) for a borrowed account: its own company's
    latest reading or the lender's, whichever was taken last (`as_of`). One
    account has one usage: each company's tick reads it only from its own
    runs, so a limit met on the lender's runs is in the lender's reading
    alone (bromigOS #406). Readings without a time are older than any with one."""
    def at(r):
        return str((r or {}).get("as_of") or "")
    if lent and (not own or at(lent) > at(own)):
        return lent, "lender"
    return own, "own" if own else None


def lenders(conn, tenant_id: str) -> set:
    """The companies this company's feed says it borrows Claude accounts from."""
    row = conn.execute("SELECT entries FROM connection_feed WHERE tenant_id = %s", (tenant_id,)).fetchone()
    return {str(e.get("borrowed_from")) for e in (row[0] or []) if isinstance(e, dict) and e.get("group") == "models"
            and e.get("borrowed_from")} if row else set()


def _windows(reading: dict, now: datetime) -> dict:
    import sources  # beside this file (standard library only, like this one)
    return sources.windows_of(reading, now)


def one(conn, tenant, role: str | None, now: datetime, lent: dict | None = None) -> dict:
    """One company's connections, as the read routes answer them. `lent`:
    {lender slug: {account number: reading}}, the lenders' own latest readings
    of the accounts this company borrows (view() reads them)."""
    row = conn.execute("SELECT entries, session_id, synced_at FROM connection_feed WHERE tenant_id = %s", (tenant.id,)).fetchone()
    seen = conn.execute("SELECT last_ok_at FROM source_seen WHERE tenant_id = %s AND adapter = %s", (tenant.id, ADAPTER)).fetchone()
    heard = seen[0] if seen else None
    out = {"company": tenant.slug, "role": role, "can_change": role == "owner", "session_id": row[1] if row else None,
           "synced_at": _iso(row[2]) if row else None, "heard_at": _iso(heard),
           "stale": heard is None or now - heard > timedelta(seconds=STALE_SECONDS), "entries": [], "changes": [], "says": None}
    if row is None:
        out["says"] = "The lab hasn't reported this business's connections yet."
        return out
    usage = _usage(conn, tenant.id)
    changes = conn.execute(
        "SELECT occurred_at, actor, payload FROM event WHERE tenant_id = %s AND type = 'connection.changed' ORDER BY occurred_at DESC, recorded_at DESC LIMIT %s",
        (tenant.id, MAX_CHANGES)).fetchall()
    out["changes"] = [{"at": _iso(at), "by": (actor or {}).get("id") if role is not None else None, **{k: (p or {}).get(k) for k in CHANGE_PAYLOAD}}
                      for at, actor, p in changes]
    latest = {}
    for c in out["changes"]:
        latest.setdefault(c["connection"], c)
    entries = []
    for entry in sorted(row[0] or [], key=lambda e: (ORDER.get(e.get("group"), 99), e.get("id") or "")):
        entry = dict(entry)
        reading = usage.get(str(entry.get("account"))) if entry.get("group") == "models" and entry.get("account") else None
        whose = "own" if reading else None
        if entry.get("group") == "models" and entry.get("account") and entry.get("borrowed_from"):
            # A borrowed account is the lender's: its reading when that is the newer one.
            reading, whose = _newer(reading, (lent or {}).get(str(entry["borrowed_from"]), {}).get(str(entry["account"])))
        entry["usage"] = None
        if reading:
            entry["usage"] = {"state": reading.get("state"), "used_pct": reading.get("used_pct"), "window": reading.get("window"),
                              "resets_at": reading.get("resets_at"), "until": reading.get("until"), "as_of": reading.get("as_of"),
                              # Both windows with each reading's age (sources.py `windows_of`).
                              **_windows(reading, now),
                              # Whose reading it is: the lender's for a borrowed account that was used there last.
                              **({"from": str(entry["borrowed_from"])} if whose == "lender" else {})}
            if reading.get("state") == "resting" and entry.get("state") == "connected":
                entry["state"] = "benched"
        change = latest.get(entry.get("id"))
        # A founder's change the broker hasn't reported yet: the lab copies
        # Vault into the broker within 10 minutes (ESO every 5, the kubelet, the
        # broker's 2-minute report).
        entry["changed"] = change
        entry["pending"] = bool(change and row[2] and change["at"] >= _iso(row[2]) and (
            change["action"] == "connected" and entry.get("state") in ("not_connected", "needs_signin", "refused")
            or change["action"] == "disconnected" and entry.get("state") != "not_connected"))
        entries.append(entry)
    entries += stored_rows(latest, {e.get("id") for e in entries}, row[2])
    out["entries"] = entries
    return out


def stored_rows(latest: dict, reported: set, synced_at) -> list:
    """A row for each value a founder stored that no report names: `stored`
    at once when the receiver recorded it so (its settings say what reads it,
    and that nothing reports it), or a `connected` change the broker's reports
    still leave out UNREPORTED_SECONDS after it. A disconnect, or a row the
    broker reports, ends it."""
    out = []
    synced = _iso(synced_at) if synced_at else None
    for ident, change in sorted(latest.items()):
        if not isinstance(ident, str) or not _ID.fullmatch(ident) or ident in reported or not ident.startswith(("tool.", "admin")):
            continue
        at = change.get("at")
        late = at and synced and _iso(datetime.fromisoformat(at.replace("Z", "+00:00")) + timedelta(seconds=UNREPORTED_SECONDS)) <= synced
        if change.get("action") == "stored" or change.get("action") == "connected" and late:
            name = ident.split(".", 1)[1] if "." in ident else "admin system"
            out.append({"id": ident, "group": "tools", "name": name, "provider": None, "state": "stored", "since": at, "connect": "token",
                        "detail": "Stored by a founder, not in use yet: nothing in the lab reports its use (its reader is switched off, or "
                                  "is one the lab does not report on).", "changed": change, "pending": False, "usage": None})
    return out


def view(pool, tenants: list, now: datetime, as_tenant, tenant_of=None) -> dict:
    """Every company the caller may read, each under its own row-level
    security, side by side (as the Command Center). `tenant_of(slug)`: a
    configured company, for the lenders of borrowed accounts, whose own
    readings of those accounts (and nothing else of theirs) are read under
    the lender's row-level security."""
    out = []
    readings: dict = {}
    for tenant, role in tenants:
        with pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            wanted = lenders(conn, tenant.id) if tenant_of is not None else set()
        lent = {}
        for slug in sorted(wanted - {tenant.slug}):
            lender = tenant_of(slug)
            if lender is None:
                continue
            if slug not in readings:
                with pool.connection() as conn, conn.transaction():
                    as_tenant(conn, lender.id)
                    readings[slug] = _usage(conn, lender.id)
            lent[slug] = readings[slug]
        with pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            out.append(one(conn, tenant, role, now, lent))
    return {"companies": [{"slug": t.slug, "name": t.name or t.slug, "role": role, "color": t.color} for t, role in tenants],
            "connections": out, "generated_at": _iso(now)}
