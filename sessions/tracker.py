"""The tracker projection: what each company's tracker holds, as metadata
(docs/sessions.md, "The tracker").

Part of the session store's image, beside sessions.py and overview.py.
Standard library only, and nothing of sessions.py: the store hands in what
it needs (a connection inside a transaction, the tenant, the clock).

The tick's session step asks its account broker for the tracker's index
(`POST /v1/plane/index`: never a description, a comment or an address) and
sends each project's items, cycles and modules as `tracker.*` events in the
project's standing session (anchor `tracker:<kind>/<PROJECT>`, adapter
`tracker`), and a `tracker.synced` at the end of each project's pass. As for
the job catalog, a record the store already holds is answered `unchanged`
and never written again, so the log grows only with changes. Every event of
one pass carries the pass's word (`pass`); the store writes it on the entry
whether the record changed or not, and a complete `tracker.synced` removes
from the projection what that pass did not name (an item deleted, or closed
for longer than the index's window), listing what it removed in its own
payload so the projection can be rebuilt from the log.

No decision reads any of it. Display only: the Command Center, the
calendar, the crew and `/v1/tracker`.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = ["TYPES", "KINDS", "GROUPS", "PRIORITIES", "INTAKE", "ANCHOR_RE", "KEY_RE", "check_payload", "unchanged", "apply", "entries", "items_for",
           "needs", "yours", "others", "next_up", "later_count", "owner_level", "calendar_items", "plates", "tracker"]

TYPES = ("tracker.item", "tracker.cycle", "tracker.module", "tracker.synced")
KINDS = ("plane", "linear")
GROUPS = ("backlog", "unstarted", "started", "completed", "cancelled", "triage")
PRIORITIES = ("urgent", "high", "medium", "low", "none")
INTAKE = ("pending", "accepted", "declined", "snoozed", "duplicate")
ASSIGNEE_KINDS = ("person", "ghost", "bot")
WHAT = {"tracker.item": "item", "tracker.cycle": "cycle", "tracker.module": "module"}
ID_FIELD = {"item": "item", "cycle": "cycle", "module": "module"}
# A project's standing session: `tracker:<kind>/<PROJECT>` (Plane's project
# identifier, or a Linear team's key).
ANCHOR_RE = re.compile(r"tracker:(plane|linear)/([A-Z0-9]{1,12})")
# The tracker adapter's key: the project, what (an item, a cycle, a module
# and its native id, or the pass's `synced`), and the SHA-256 of the record
# without its pass word.
KEY_RE = re.compile(r"tracker/(plane|linear)/([A-Z0-9]{1,12})/(?:(item|cycle|module)/([0-9A-Za-z-]{1,64})|synced)/[0-9a-f]{64}")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
MAX_REMOVED = 300            # removed by one pass; the rest by the next
DUE_SOON_DAYS = 2
MAX_YOURS = 50
MAX_PLATE_ITEMS = 5


def iso(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def as_tenant(conn, tenant_id: str) -> None:
    conn.execute("SET LOCAL ROLE sessions_app")
    conn.execute("SELECT set_config('app.tenant', %s, true)", (tenant_id,))


def parse_date(value) -> date | None:
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def zone(name: str | None):
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def record_of(payload: dict) -> dict:
    """What the projection keeps: the payload without the pass's word."""
    return {k: v for k, v in payload.items() if k != "pass"}


def digest_of(record: dict) -> str:
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


# ---------------------------------------------------------------- writing

def check_payload(kind: str, payload: dict, anchor: str, key: str, ghost_ids) -> str | None:
    """What a `tracker.*` event must hold beyond the payload allowlist. The
    reason it is refused, in fixed words, or None."""
    found, keyed = ANCHOR_RE.fullmatch(anchor), KEY_RE.fullmatch(key.split("#", 1)[0])
    if found is None or keyed is None or keyed.group(1, 2) != found.group(1, 2):
        return "tracker_key_names_another_project"
    if payload.get("tracker") != found.group(1) or payload.get("project") != found.group(2):
        return "tracker_payload_names_another_project"
    if not payload.get("pass"):
        return "tracker_needs_a_pass"
    if kind == "tracker.synced":
        if keyed.group(3) is not None:
            return "tracker_key_names_another_project"
        if payload.get("removed") is not None:
            return "removed_is_the_stores"
        for field, limit in (("items", 100000), ("cycles", 1000), ("modules", 1000)):
            if payload.get(field) is not None and not 0 <= payload[field] <= limit:
                return "tracker_count_not_valid"
        return None
    what = WHAT[kind]
    if keyed.group(3) != what or payload.get(ID_FIELD[what]) != keyed.group(4):
        return "tracker_key_names_another_entry"
    for field in ("due", "start", "end", "target"):
        if payload.get(field) is not None and parse_date(payload[field]) is None:
            return "tracker_date_not_valid"
    people = list(payload.get("assignees") or []) + ([payload["lead"]] if payload.get("lead") else [])
    for person in people:
        if person.get("kind") not in ASSIGNEE_KINDS:
            return "tracker_assignee_not_valid"
        if person.get("ghost") is not None and person["ghost"] not in ghost_ids:
            return "unknown_ghost"
        if person.get("kind") != "ghost" and person.get("ghost") is not None:
            return "tracker_assignee_not_valid"
        if person.get("kind") != "person" and person.get("name") is not None:
            return "tracker_assignee_not_valid"
    for field in ("total", "done"):
        if payload.get(field) is not None and not 0 <= payload[field] <= 100000:
            return "tracker_count_not_valid"
    return None


def _entry_key(payload: dict, kind: str) -> tuple:
    what = WHAT[kind]
    return payload["tracker"], payload["project"], what, payload[ID_FIELD[what]]


def unchanged(conn, tenant_id: str, kind: str, payload: dict) -> bool:
    """An entry the projection already holds as it is now is not written
    again, whatever its key: the tick sends the whole index every tick. The
    pass's word is written on it either way, so the pass's `synced` can tell
    what the tracker still has. A `tracker.synced` that removes nothing and
    says what the last one said is unchanged too."""
    if kind == "tracker.synced":
        return False  # decided in apply_synced, which knows what it removes
    tracker, project, what, native = _entry_key(payload, kind)
    row = conn.execute("SELECT digest, removed_at FROM tracker_entry WHERE tenant_id = %s AND tracker = %s AND project = %s AND what = %s "
                       "AND native_id = %s FOR UPDATE", (tenant_id, tracker, project, what, native)).fetchone()
    if row is None or row[1] is not None or row[0] != digest_of(record_of(payload)):
        return False
    conn.execute("UPDATE tracker_entry SET pass = %s WHERE tenant_id = %s AND tracker = %s AND project = %s AND what = %s AND native_id = %s",
                 (payload["pass"], tenant_id, tracker, project, what, native))
    return True


def synced_removals(conn, tenant_id: str, payload: dict) -> tuple:
    """For a `tracker.synced`: (the entries it removes, whether it is
    unchanged). Only a complete pass removes anything: an index cut at its
    cap leaves what it did not reach alone."""
    tracker, project = payload["tracker"], payload["project"]
    removed = []
    if payload.get("complete"):
        removed = [{"what": what, "id": native} for what, native in conn.execute(
            "SELECT what, native_id FROM tracker_entry WHERE tenant_id = %s AND tracker = %s AND project = %s AND removed_at IS NULL "
            "AND pass IS DISTINCT FROM %s ORDER BY what, native_id LIMIT %s", (tenant_id, tracker, project, payload["pass"], MAX_REMOVED)).fetchall()]
    said = {k: payload.get(k) for k in ("complete", "items", "cycles", "modules", "timezone")}
    row = conn.execute("SELECT synced_digest FROM tracker_project WHERE tenant_id = %s AND tracker = %s AND project = %s FOR UPDATE",
                       (tenant_id, tracker, project)).fetchone()
    same = row is not None and row[0] == digest_of(said)
    if same and not removed:
        conn.execute("UPDATE tracker_project SET synced_at = now(), pass = %s WHERE tenant_id = %s AND tracker = %s AND project = %s",
                     (payload["pass"], tenant_id, tracker, project))
    return removed, same and not removed


def apply(conn, tenant_id: str, kind: str, session_id: str, seq: int, payload: dict, now: datetime, jsonb, removed: list | None = None) -> dict:
    """The projection of one `tracker.*` event, in the append's transaction.
    Returns the payload the store logs (a `synced` with what it removed)."""
    if kind == "tracker.synced":
        tracker, project = payload["tracker"], payload["project"]
        for entry in removed or []:
            conn.execute("UPDATE tracker_entry SET removed_at = %s, updated_at = %s, seq = %s WHERE tenant_id = %s AND tracker = %s AND project = %s "
                         "AND what = %s AND native_id = %s AND removed_at IS NULL", (now, now, seq, tenant_id, tracker, project, entry["what"], entry["id"]))
        said = {k: payload.get(k) for k in ("complete", "items", "cycles", "modules", "timezone")}
        conn.execute("INSERT INTO tracker_project (tenant_id, tracker, project, session_id, synced_digest, synced_at, pass, timezone) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, tracker, project) DO UPDATE SET "
                     "synced_digest = EXCLUDED.synced_digest, synced_at = EXCLUDED.synced_at, pass = EXCLUDED.pass, timezone = EXCLUDED.timezone",
                     (tenant_id, tracker, project, session_id, digest_of(said), now, payload["pass"], payload.get("timezone")))
        return {**payload, "removed": removed or []}
    tracker, project, what, native = _entry_key(payload, kind)
    record = record_of(payload)
    conn.execute(
        "INSERT INTO tracker_entry (tenant_id, tracker, project, what, native_id, session_id, record, digest, pass, seq, updated_at, removed_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NULL) ON CONFLICT (tenant_id, tracker, project, what, native_id) DO UPDATE SET "
        "record = EXCLUDED.record, digest = EXCLUDED.digest, pass = EXCLUDED.pass, seq = EXCLUDED.seq, updated_at = EXCLUDED.updated_at, removed_at = NULL",
        (tenant_id, tracker, project, what, native, session_id, jsonb(record), digest_of(record), payload["pass"], seq, now))
    if kind == "tracker.item":
        conn.execute("INSERT INTO tracker_project (tenant_id, tracker, project, session_id) VALUES (%s, %s, %s, %s) "
                     "ON CONFLICT (tenant_id, tracker, project) DO NOTHING", (tenant_id, tracker, project, session_id))
    return payload


# ---------------------------------------------------------------- reading

def entries(conn, tenant) -> dict:
    """The company's live entries: {"item": [...], "cycle": [...], "module": [...]},
    each record with its tracker, project and session."""
    out = {"item": [], "cycle": [], "module": []}
    for tracker_kind, project, what, native, record, session_id in conn.execute(
            "SELECT tracker, project, what, native_id, record, session_id FROM tracker_entry WHERE tenant_id = %s AND removed_at IS NULL "
            "ORDER BY project, what, native_id", (tenant.id,)).fetchall():
        out[what].append({**(record or {}), "tracker": tracker_kind, "project": project, "session_id": session_id})
    return out


def _route(slug: str, session_id: str | None) -> str | None:
    return f"/c/{slug}/s/{session_id}" if session_id else None


def is_open(item: dict) -> bool:
    return item.get("group") not in ("completed", "cancelled") and item.get("intake") in (None, "accepted")


def _assigned_to(item: dict, names: tuple) -> bool:
    wanted = {n.casefold() for n in names}
    return any(a.get("kind") == "person" and (a.get("name") or "").casefold() in wanted for a in item.get("assignees") or [])


def _ghosts_of(item: dict) -> list:
    return [a["ghost"] for a in item.get("assignees") or [] if a.get("kind") == "ghost" and a.get("ghost")]


def _card(slug: str, item: dict, cycles: dict) -> dict:
    cycle = cycles.get(item.get("cycle")) if item.get("cycle") else None
    return {"company": slug, "tracker": item["tracker"], "project": item["project"], "ref": item.get("ref"), "title": item.get("title") or item.get("ref"),
            "state": item.get("state"), "group": item.get("group"), "priority": item.get("priority"), "due": item.get("due"), "start": item.get("start"),
            "cycle": {"id": cycle.get("cycle"), "name": cycle.get("name"), "end": cycle.get("end")} if cycle else None,
            "modules": item.get("modules") or [], "labels": item.get("labels") or [], "assignees": item.get("assignees") or [],
            "intake": item.get("intake"), "link_only": bool(item.get("link_only")), "url": item.get("url"), "session_id": item["session_id"],
            # The external ticket a tracker hub item mirrors ({tracker, ref, url}), or None.
            "mirror_of": item.get("mirror_of") if isinstance(item.get("mirror_of"), dict) else None,
            "open": _route(slug, item["session_id"])}


def proposal_card(item: dict) -> dict:
    """A proposal for the owner as the one card shape (docs/sessions.md,
    "Cards"): the system's own ticket words when it filed it (`card` on the
    item), else its title; why it is his from where it waits; no pick (a
    screen says "no pick"); the choices are the card's `ask` (accept,
    decline), filled in by the Command Center."""
    words = item.get("card") if isinstance(item.get("card"), dict) else {}
    pending = item.get("intake") == "pending"
    why = words.get("why_you") or ("It waits in the intake: only you accept or decline a proposal there." if pending
                                   else "Triage put it in your lane: it is yours to decide.")
    return {"what": words.get("what") or item.get("title") or item.get("ref"), "why_you": why, "checked": words.get("checked"), "pick": None,
            "choices": []}


def items_for(found: dict) -> tuple:
    cycles = {c.get("cycle"): c for c in found["cycle"]}
    return found["item"], cycles


def yours(slug: str, found: dict, names: tuple) -> list:
    """Every open item assigned to the person, soonest due first."""
    if not names:
        return []
    items, cycles = items_for(found)
    out = [_card(slug, i, cycles) for i in items if is_open(i) and _assigned_to(i, names)]
    out.sort(key=lambda c: (c["due"] is None, c["due"] or "", c["ref"] or ""))
    return out


def needs(slug: str, found: dict, names: tuple, role: str | None, today: date, tz_name: str | None = None) -> list:
    """For the Command Center: the person's open items that are overdue
    (`tracker_due`, urgency 2) or due within DUE_SOON_DAYS (1), and the
    company's pending intake proposals (`intake`, 0) for owners and members,
    but not one triage made someone else's (`owner_level`). `role` None is
    the service port: proposals only, no one's items."""
    out = []
    items, cycles = items_for(found)
    tz = zone(tz_name)
    for item in items:
        due = parse_date(item.get("due"))
        if names and is_open(item) and due is not None and _assigned_to(item, names) and due <= today + timedelta(days=DUE_SOON_DAYS):
            late = due < today
            card = _card(slug, item, cycles)
            out.append({**card, "kind": "tracker_due", "urgency": 2 if late else 1,
                        "why": f"{item.get('ref')} is {'overdue' if late else 'due'}: {item.get('due')}",
                        "at": None, "due_at": iso(datetime.combine(due, time(17, 0), tzinfo=tz)), "short_id": item.get("ref"), "ghost": None,
                        "request": None, "schedule_id": None})
        # A proposal for the owner: pending in the intake (not one triage
        # made someone else's), or an ordinary item the lead handed him
        # (`needs-owner`, docs/lead.md "Triage").
        for_owner = (item.get("intake") == "pending" and owner_level(item)) or (lane_of(item) == "owner" and item.get("intake") is None and is_open(item))
        if for_owner and role in (None, "owner", "member"):
            card = _card(slug, item, cycles)
            by = next(iter(_ghosts_of(item)), None)
            card["card"] = proposal_card(item)
            out.append({**card, "kind": "intake", "urgency": 0, "why": f"{item.get('ref') or 'A proposal'} " + ("waits in intake" if item.get("intake") == "pending" else "waits for you"), "at": None, "due_at": None,
                        "short_id": item.get("ref"), "ghost": {"id": by, "roster": "public", "assigned_by": None, "identity_version": None} if by else None,
                        "request": None, "schedule_id": None})
    return out


# Triage (docs/lead.md, agentlib/triage.py `LABELS`): the label that says a
# proposal is someone else's to decide than the owner's. An item without one
# (filed before triage, or by a business without it) stays the owner's.
TRIAGE_LABELS = {"queued": "queued", "for:lead": "lead", "for:coordinator": "coordinator", "needs-owner": "owner", "moved": "moved"}


def lane_of(item: dict) -> str:
    """An item's triage lane by its label; `moved`: an intake copy kept after
    its proposal moved to an ordinary item (its own lane is there), in no
    one's Needs you and no one's queue."""
    found = {TRIAGE_LABELS[name] for name in item.get("labels") or [] if name in TRIAGE_LABELS}
    if "moved" in found:
        return "moved"
    return "owner" if "owner" in found else (found.pop() if len(found) == 1 else "")


def owner_level(item: dict) -> bool:
    return lane_of(item) in ("", "owner")


def others(slug: str, found: dict) -> list:
    """For the Command Center: the open items and the proposals that wait on
    someone other than the owner (`for`: the coordinator or the lead), so a
    screen can show their queues apart from "Needs you". Queued items wait
    for nobody and are not listed."""
    items, cycles = items_for(found)
    out = []
    for item in items:
        lane = lane_of(item)
        if lane not in ("coordinator", "lead") or not (is_open(item) or item.get("intake") == "pending"):
            continue
        out.append({**_card(slug, item, cycles), "kind": "intake" if item.get("intake") == "pending" else "tracker_item", "for": lane,
                    "short_id": item.get("ref"), "schedule_id": None})
    return out


PRIORITY_ORDER = {"urgent": 0, "high": 1, "medium": 2, "low": 3, "none": 4}


def _not_started(item: dict) -> bool:
    return is_open(item) and item.get("intake") is None and item.get("group") in ("backlog", "unstarted")


def _ref_number(item: dict) -> int:
    ref = str(item.get("ref") or "")
    tail = ref.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def next_up(slug: str, found: dict) -> list:
    """For the Command Center's "next": the open items the lead's grooming
    found decision-ready that wait for a free place (the `queued` lane on an
    item not started; docs/lead.md, "Grooming the backlog"), the owner's
    priority first, then the oldest. They start by themselves, so none is
    in "Needs you"."""
    items, cycles = items_for(found)
    out = [{**_card(slug, item, cycles), "kind": "tracker_item", "short_id": item.get("ref"), "schedule_id": None}
           for item in items if _not_started(item) and lane_of(item) == "queued"]
    out.sort(key=lambda c: (PRIORITY_ORDER.get(c.get("priority") or "none", 4), _ref_number(c)))
    return out


def later_count(found: dict) -> int:
    """For the Command Center's "later": how many open items not started
    wait in no one's lane (not next, not anyone's decision)."""
    items, _cycles = items_for(found)
    return sum(1 for item in items if _not_started(item) and lane_of(item) == "")


MAX_FOLDED_REFS = 5


def calendar_items(slug: str, found: dict, start: datetime, end: datetime, tz_name: str | None, kinds=("due", "cycle_start", "cycle_end"),
                   now: datetime | None = None, names: tuple = (), members: tuple = ()) -> list:
    """The calendar's tracker items: an open item's due date (`due`, all
    day in the company's time zone) and a cycle's start and end. The
    person's own tickets (`names`, their names in the tracker) and overdue
    ones are a line each; the rest of a day's due dates are folded into one
    line per company and day (`folded`, with `count` and the first `refs`),
    as an hourly job's runs are. With no person (the service port) but the
    tenant's `members` ((sub, tracker names), ...), a ticket assigned to a
    member is a line of its own with `for`: those members' subs, so a
    reader that knows who is looking (the Lab board, by its own sign-in)
    can show it as theirs; the store never learns who that is."""
    tz, out = zone(tz_name), []
    items, cycles = items_for(found)
    today = now.astimezone(tz).date() if now is not None else None

    def at_of(day: date) -> datetime:
        return datetime.combine(day, time(0, 0), tzinfo=tz)

    if "due" in kinds:
        folds: dict = {}
        for item in items:
            due = parse_date(item.get("due"))
            if due is None or not is_open(item):
                continue
            moment = at_of(due)
            if not start <= moment < end:
                continue
            late = today is not None and due < today
            owners = [] if names else sorted({sub for sub, their in members if _assigned_to(item, their)})
            if late or _assigned_to(item, names) or owners:
                card = _card(slug, item, cycles)
                out.append({**card, "kind": "due", "at": iso(moment), "all_day": True, "date": item.get("due"), "title": card["title"],
                            "state": "overdue" if late else "due", "schedule_id": None, "short_id": item.get("ref"), "ghost": None,
                            "folded": False, "count": None, "refs": [item.get("ref")] if item.get("ref") else [], "yours": _assigned_to(item, names),
                            "for": owners})
            else:
                folds.setdefault(item.get("due"), []).append(item)
        for day_text, rows in sorted(folds.items()):
            rows.sort(key=lambda i: (i.get("ref") is None, i.get("ref") or ""))
            refs = [i["ref"] for i in rows if i.get("ref")]
            n = len(rows)
            out.append({"company": slug, "kind": "due", "at": iso(at_of(parse_date(day_text))), "all_day": True, "date": day_text,
                        "title": f"{n} ticket{'' if n == 1 else 's'} due", "state": "due", "folded": True, "count": n, "refs": refs[:MAX_FOLDED_REFS],
                        "yours": False, "for": [], "ref": None, "tracker": rows[0]["tracker"], "project": rows[0]["project"] if len({r["project"] for r in rows}) == 1 else None,
                        "schedule_id": None, "short_id": None, "ghost": None, "url": None, "session_id": rows[0]["session_id"],
                        "open": _route(slug, rows[0]["session_id"])})
    for cycle in cycles.values():
        for word, field in (("cycle_start", "start"), ("cycle_end", "end")):
            day = parse_date(cycle.get(field))
            if word not in kinds or day is None:
                continue
            moment = at_of(day)
            if start <= moment < end:
                out.append({"company": slug, "kind": word, "at": iso(moment), "all_day": True, "date": cycle.get(field),
                            "title": f"{cycle.get('name') or 'Cycle'} {'starts' if word == 'cycle_start' else 'ends'}", "state": "planned",
                            "tracker": cycle["tracker"], "project": cycle["project"], "cycle": cycle.get("cycle"), "total": cycle.get("total"),
                            "done": cycle.get("done"), "schedule_id": None, "short_id": None, "ghost": None, "url": None,
                            "session_id": cycle["session_id"], "open": _route(slug, cycle["session_id"])})
    return out


def plates(slug: str, found: dict, today: date) -> dict:
    """Each ghost's plate: its open items, how many are started and due
    soon, and the first few (soonest due first)."""
    out: dict = {}
    items, cycles = items_for(found)
    for item in items:
        if not is_open(item):
            continue
        for ghost in _ghosts_of(item):
            plate = out.setdefault(ghost, {"open": 0, "started": 0, "due_soon": 0, "items": []})
            plate["open"] += 1
            plate["started"] += item.get("group") == "started"
            due = parse_date(item.get("due"))
            plate["due_soon"] += due is not None and due <= today + timedelta(days=DUE_SOON_DAYS)
            plate["items"].append({"ref": item.get("ref"), "title": item.get("title") or item.get("ref"), "due": item.get("due"),
                                   "state": item.get("state"), "url": item.get("url")})
    for plate in out.values():
        plate["items"].sort(key=lambda i: (i["due"] is None, i["due"] or "", i["ref"] or ""))
        plate["items"] = plate["items"][:MAX_PLATE_ITEMS]
    return out


def pool(slug: str, found: dict, today: date) -> dict | None:
    """The tickets handed to the shared "any ghost" account (assigned to a
    ghost, none in particular, by a person): the crew's "any ghost" card,
    as a plate. None when there are none."""
    items = items_for(found)[0]
    # Once the index says who put the shared account on (`handed`, a person, from Plane's
    # activity log), only those count: a project's default assignee is nobody's hand-over. An
    # index from before `handed` says nothing, and then every item on the account counts.
    told = any("handed" in i for i in items)
    rows = [i for i in items if is_open(i) and any(a.get("kind") == "ghost" and not a.get("ghost") for a in i.get("assignees") or [])
            and (i.get("handed") is True or not told)]
    if not rows:
        return None
    rows.sort(key=lambda i: (parse_date(i.get("due")) is None, i.get("due") or "", i.get("ref") or ""))
    return {"company": slug, "open": len(rows), "started": sum(1 for i in rows if i.get("group") == "started"),
            "due_soon": sum(1 for i in rows if (parse_date(i.get("due")) or date.max) <= today + timedelta(days=DUE_SOON_DAYS)),
            "items": [{"ref": i.get("ref"), "title": i.get("title") or i.get("ref"), "due": i.get("due"), "state": i.get("state"), "url": i.get("url")}
                      for i in rows[:MAX_PLATE_ITEMS]]}


def _percent(done, total):
    return round(100 * done / total) if isinstance(done, int) and isinstance(total, int) and total > 0 else None


def tracker(slug: str, found: dict, projects: list, names: tuple | None, assignee: str | None, open_only: bool) -> dict:
    """`/v1/tracker` for one company: items (open, or all within the index's
    window), cycles and modules with their progress, and each project's
    last pass. `assignee`: `me` (the caller's names), `ghost:<id>`, or a
    person's display name."""
    items, cycles = items_for(found)
    chosen = []
    for item in items:
        if open_only and not is_open(item):
            continue
        if assignee == "me" and not _assigned_to(item, names or ()):
            continue
        if assignee and assignee.startswith("ghost:") and assignee[6:] not in _ghosts_of(item):
            continue
        if assignee and assignee not in ("me",) and not assignee.startswith("ghost:") and not _assigned_to(item, (assignee,)):
            continue
        chosen.append(_card(slug, item, cycles))
    chosen.sort(key=lambda c: (c["project"], not (c["group"] == "started"), c["due"] is None, c["due"] or "", c["ref"] or ""))
    out_cycles = [{"company": slug, "tracker": c["tracker"], "project": c["project"], "id": c.get("cycle"), "name": c.get("name"),
                   "start": c.get("start"), "end": c.get("end"), "total": c.get("total"), "done": c.get("done"),
                   "percent": _percent(c.get("done"), c.get("total"))} for c in cycles.values()]
    out_cycles.sort(key=lambda c: (c["end"] or "", c["name"] or ""))
    out_modules = [{"company": slug, "tracker": m["tracker"], "project": m["project"], "id": m.get("module"), "name": m.get("name"),
                    "status": m.get("status"), "start": m.get("start"), "target": m.get("target"), "total": m.get("total"), "done": m.get("done"),
                    "percent": _percent(m.get("done"), m.get("total")), "lead": m.get("lead")} for m in found["module"]]
    out_modules.sort(key=lambda m: (m["project"], m["target"] is None, m["target"] or "", m["name"] or ""))
    return {"items": chosen, "cycles": out_cycles, "modules": out_modules, "projects": projects}


def projects_of(conn, tenant) -> list:
    return [{"company": tenant.slug, "tracker": t, "project": p, "synced_at": iso(at), "timezone": tz, "session_id": s} for t, p, at, tz, s in conn.execute(
        "SELECT tracker, project, synced_at, timezone, session_id FROM tracker_project WHERE tenant_id = %s ORDER BY tracker, project",
        (tenant.id,)).fetchall()]


def timezone_of(projects: list) -> str | None:
    """The company's time zone, as its tick last said it."""
    return next((p["timezone"] for p in projects if p.get("timezone")), None)
