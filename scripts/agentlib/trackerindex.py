"""The tracker for the session store (docs/sessions.md, "The tracker"): each
project of the company's tracker, as the account broker's index has it
(`POST /v1/plane/index`: metadata only, never a description, a comment or
anyone's address), turned into `tracker.*` events in the project's standing
session (anchor `tracker:<kind>/<PROJECT>`, adapter `tracker`).

Every tick sends the whole index; the store writes an entry only when it
changed and answers `unchanged` otherwise, so the log grows only with
changes. Each event of one pass carries the pass's word (`pass`), and each
project's pass ends with a `tracker.synced`: when the index was complete,
the store takes out of its projection what the pass did not name.

A display, like the job catalog: it decides nothing, and the planner,
policy.py and start_check.py never import it (tests/test_sessions_boundary.py).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date

from . import sessionids, sessions

__all__ = ["ADAPTER", "projects_of", "policy_of", "index_events", "pass_word", "parts_of"]

ADAPTER = "tracker"
GROUPS = ("backlog", "unstarted", "started", "completed", "cancelled")
PRIORITIES = ("urgent", "high", "medium", "low", "none")
INTAKE = ("pending", "accepted", "declined", "snoozed", "duplicate")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_IDENT = re.compile(r"[A-Z0-9]{1,12}")
_REF = re.compile(r"[A-Z0-9]{1,12}-[0-9]{1,9}")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_URL = re.compile(r"https://[!-~]{1,600}")
_STATUS = re.compile(r"[a-z-]{1,20}")


def projects_of(cfg) -> list:
    """(kind, project identifiers) to index: business.yml's `tickets.plane`
    projects, and the business's internal ghost project (`hub.plane.project`,
    docs/hub.md) in the same Plane, where its ghosts are assigned; and
    `tickets.linear`'s teams, Linear's own tickets in the one place."""
    plane, hub, linear = getattr(cfg, "plane", None), getattr(cfg, "hub", None), getattr(cfg, "linear", None)
    projects = [p.identifier for p in plane.projects] if plane else []
    if hub is not None and hub.project not in projects:
        projects.append(hub.project)
    out = [("plane", tuple(projects[:10]))] if projects else []
    teams = [p.identifier for p in linear.projects] if linear else []
    if teams:
        out.append(("linear", tuple(teams[:10])))
    return out


def policy_of(cfg) -> dict:
    """The privacy rule Linear's index is read under (docs/hub.md, "The
    privacy rule"): the hub's titles and trusted authors; with no hub,
    neutral titles for every issue."""
    hub = getattr(cfg, "hub", None)
    if hub is None:
        return {"titles": "neutral", "trusted": []}
    return {"titles": hub.titles, "trusted": list(hub.trusted_authors)}


def pass_word(run_id: str, now) -> str:
    """One pass's word: this tick's run and time (at most 40 characters)."""
    return f"{sessions.iso(now).replace('-', '').replace(':', '')}-{re.sub(r'[^0-9]', '', str(run_id or ''))[:20] or '0'}"[:40]


def _digest(payload: dict) -> str:
    record = {k: v for k, v in payload.items() if k != "pass" and v is not None}
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def _session(tenant: str, kind: str, project: str) -> dict:
    anchor = f"tracker:{kind}/{project}"
    return {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(tenant), anchor), "kind": "tracker",
            "title": f"Tracker: {project}", "origin": "tracker"}


def _date(value):
    return value if isinstance(value, str) and _DATE.fullmatch(value) else None


def _filed(value) -> dict:
    """`filed` for a day there is: a wrong one would have the store refuse the whole ticket."""
    try:
        return {"filed": date.fromisoformat(value).isoformat()} if _date(value) else {}
    except ValueError:
        return {}


def _url(value):
    return value if isinstance(value, str) and _URL.fullmatch(value) else None


def _id(value):
    return value if isinstance(value, str) and _UUID.fullmatch(value) else None


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 100000 else None


def parts_of(item: dict) -> dict:
    """`parts` for an item with sub-items (the broker's count, GS-909):
    {"total", "done"}, done never more than total; {} for any other."""
    found = item.get("parts")
    if not isinstance(found, dict) or set(found) != {"total", "done"}:
        return {}
    total, done = _count(found["total"]), _count(found["done"])
    return {"parts": {"total": total, "done": done}} if total and done is not None and done <= total else {}


def _who(entry, known_ghost) -> dict | None:
    """An assignee as the store takes it: a person by display name, a ghost
    by its roster id (one the store does not know is any ghost), a bot."""
    if not isinstance(entry, dict) or entry.get("kind") not in ("person", "ghost", "bot"):
        return None
    if entry["kind"] == "person":
        name = sessions.line(entry.get("name"), 80)
        return {"kind": "person", "ghost": None, "name": name} if name else None
    if entry["kind"] == "ghost":
        ghost = entry.get("ghost") if known_ghost(entry.get("ghost")) else None
        return {"kind": "ghost", "ghost": ghost, "name": None}
    return {"kind": "bot", "ghost": None, "name": None}


def _people(entries, known_ghost) -> list:
    out, seen = [], set()
    for entry in entries if isinstance(entries, list) else []:
        who = _who(entry, known_ghost)
        key = json.dumps(who, sort_keys=True)
        if who and key not in seen:
            seen.add(key)
            out.append(who)
    return out[:10]


def _lines(values, count: int, limit: int) -> list:
    out = []
    for value in values if isinstance(values, list) else []:
        line = sessions.line(value, limit)
        if line and line not in out:
            out.append(line)
    return out[:count]


def card_words(cards) -> dict:
    """The plan's `owner_cards` (agentlib/planner.py `owner_cards`) by
    (project, title): the card words of the tickets the system filed, held
    to their shape."""
    out = {}
    for card in cards if isinstance(cards, list) else []:
        if not isinstance(card, dict) or not isinstance(card.get("project"), str) or not isinstance(card.get("title"), str):
            continue
        what = sessions.line(card.get("what"), 200)
        if not what:
            continue
        out[(card["project"], sessions.line(card["title"], 120))] = {
            "what": what, "why_you": sessions.line(card.get("why_you"), 300) or None, "checked": sessions.line(card.get("checked"), 300) or None}
    return out


def mirror_of(item: dict, refs: dict | None, urls: dict | None) -> dict:
    """`mirror_of` and `link_only` for an item the tracker hub mirrors
    (docs/hub.md): the broker names the external ticket by its tracker's
    id; the ticket's reference and address come from the tick's own ledger
    lines (`refs`: {kind: {id: ref}}, the plan's `<kind>_refs`; `urls`:
    {kind: ref -> address}). A mirror the ledger does not name keeps its
    link-only mark and no reference."""
    found = item.get("mirror_of")
    if not isinstance(found, dict) or found.get("tracker") not in ("linear",) or not isinstance(found.get("item"), str):
        return {}
    kind = found["tracker"]
    ref = ((refs or {}).get(kind) or {}).get(found["item"])
    ref = ref if isinstance(ref, str) and _REF.fullmatch(ref) else None
    url = (urls or {}).get(kind)
    out = {"link_only": item.get("link_only") is True}
    if ref:
        out["mirror_of"] = {"tracker": kind, "ref": ref, **({"url": _url(url(ref))} if url and _url(url(ref)) else {})}
    return out


# A broker from before 2026-12-17 read at most 2,500 of a project's items, the newest changes
# first, and called that the whole: the store then took every older open item for deleted. Such
# a broker (it does not say `listed`) is believed only well under that.
UNSAID_MOST = 2000
MAX_NEXT = 20                # the tickets a pass says come next (sessions/tracker.py MAX_NEXT)
MAX_DECIDED = 300            # the ones the Lead has decided, which their tickets don't say yet (sessions/tracker.py MAX_DECIDED)


def whole(project: dict) -> bool:
    """Does this index name everything the project has? Only then may the store remove what it does not name."""
    if project.get("complete") is not True:
        return False
    return isinstance(project.get("listed"), int) or len(project.get("items") or []) < UNSAID_MOST


def index_events(tenant: str, kind: str, document: dict, word: str, timezone: str | None, now, known_ghost=lambda g: False, cards=None,
                 refs=None, urls=None, coming=None, decided=None) -> list:
    """The events of one index answer, for the store's `tenant`: per project
    its items and intake proposals (`tracker.item`), cycles, modules, and a
    closing `tracker.synced`. Anything malformed is left out; a project the
    tracker does not have (no id) sends nothing. An item the tracker hub
    mirrors says so (`mirror_of`, `link_only`). `coming`: {project: [{ref,
    why}]}, what the tick says comes next (planner.py `next_up`), on the
    closing event."""
    events = []
    words = card_words(cards)
    for project in document.get("projects") or []:
        ident = project.get("identifier") if isinstance(project, dict) else None
        if not isinstance(ident, str) or not _IDENT.fullmatch(ident) or not project.get("id"):
            continue
        session = _session(tenant, kind, ident)
        common = {"tracker": kind, "project": ident, "pass": word}
        mine, counts = [], {"items": 0, "cycles": 0, "modules": 0}

        def add(what: str, native: str, payload: dict) -> None:
            payload = {**common, **payload}
            card = words.get((ident, payload.get("title"))) if what == "item" else None
            if card:
                # The card's words, from the system's own ticket (docs/sessions.md, "Cards").
                payload["card"] = card
            key = f"tracker/{kind}/{ident}/{what}/{native}/{_digest(payload)}"
            mine.append(sessions._event(f"tracker.{what}", session, now, ("planner", "tick"), ADAPTER, key, payload))

        cycles = set()
        for cycle in project.get("cycles") or []:
            native = _id((cycle or {}).get("cycle"))
            if native is None:
                continue
            cycles.add(native)
            counts["cycles"] += 1
            add("cycle", native, {"cycle": native, "name": sessions.line(cycle.get("name"), 80), "start": _date(cycle.get("start")),
                                  "end": _date(cycle.get("end")), "total": _count(cycle.get("total")), "done": _count(cycle.get("done"))})
        modules = set()
        for module in project.get("modules") or []:
            native = _id((module or {}).get("module"))
            if native is None:
                continue
            modules.add(native)
            counts["modules"] += 1
            status = module.get("status") if isinstance(module.get("status"), str) and _STATUS.fullmatch(module["status"]) else None
            add("module", native, {"module": native, "name": sessions.line(module.get("name"), 80), "status": status,
                                   "start": _date(module.get("start")), "target": _date(module.get("target")), "total": _count(module.get("total")),
                                   "done": _count(module.get("done")), "lead": _who(module.get("lead"), known_ghost)})
        seen = set()
        for item in project.get("items") or []:
            native = _id((item or {}).get("item"))
            if native is None or native in seen:
                continue
            seen.add(native)
            counts["items"] += 1
            ref = item.get("ref") if isinstance(item.get("ref"), str) and _REF.fullmatch(item["ref"]) else None
            add("item", native, {
                "item": native, "ref": ref, "title": sessions.line(item.get("title"), 120) or ref, "state": sessions.line(item.get("state"), 60),
                "group": item.get("group") if item.get("group") in GROUPS else None,
                "priority": item.get("priority") if item.get("priority") in PRIORITIES else None,
                "assignees": _people(item.get("assignees"), known_ghost), "due": _date(item.get("due")), "start": _date(item.get("start")),
                "cycle": item.get("cycle") if item.get("cycle") in cycles else None,
                "modules": [m for m in item.get("modules") or [] if m in modules][:5], "labels": _lines(item.get("labels"), 10, 50),
                "url": _url(item.get("url")),
                # the day it was filed (UTC)
                **_filed(item.get("filed")),
                # on the shared "any ghost" account: whether a person put it there (the broker's activity log read)
                **({"handed": item["handed"]} if isinstance(item.get("handed"), bool) else {}),
                # Linear's index: an issue shown with its neutral title, under the privacy rule.
                **({"link_only": True} if item.get("link_only") is True else {}),
                # The tracker hub's mirror: the external ticket it is (overrides link_only for a mirror).
                **mirror_of(item, refs, urls),
                # A parent's parts: how many, how many done ("2 of 4 parts done" on its card).
                **parts_of(item),
            })
        for proposal in project.get("intake") or []:
            native = _id((proposal or {}).get("item"))
            if native is None or native in seen or proposal.get("status") not in INTAKE:
                continue
            seen.add(native)
            counts["items"] += 1
            ref = proposal.get("ref") if isinstance(proposal.get("ref"), str) and _REF.fullmatch(proposal["ref"]) else None
            by = _who(proposal.get("by"), known_ghost)
            add("item", native, {"item": native, "ref": ref, "title": sessions.line(proposal.get("title"), 120) or ref, "state": "Intake",
                                 "group": "triage", "intake": proposal["status"], "assignees": [by] if by else [], "url": _url(proposal.get("url")),
                                 **_filed(proposal.get("filed"))})
        payload = {**common, "complete": whole(project), **counts, "timezone": timezone}
        # The project's display name, as the broker's index puts it on the envelope: a Plane
        # project's name, a Linear team's. None from a broker from before, and none is sent.
        name = sessions.line(project["name"], 80) if isinstance(project.get("name"), str) else None
        if name:
            payload["name"] = name
        listed = [{"ref": entry["ref"], "why": sessions.line(entry.get("why"), 300)} for entry in (coming or {}).get(ident) or []
                  if isinstance(entry, dict) and isinstance(entry.get("ref"), str) and _REF.fullmatch(entry["ref"])][:MAX_NEXT]
        if isinstance((coming or {}).get(ident), list):
            payload["next"] = listed            # empty too: nothing waits for a place alone, which is not "this tick says none"
        if isinstance((decided or {}).get(ident), list):
            payload["decided"] = [{"ref": one["ref"], "at": one["at"]} for one in decided[ident] if isinstance(one, dict) and isinstance(one.get("at"), str)
                                  and isinstance(one.get("ref"), str) and _REF.fullmatch(one["ref"])][:MAX_DECIDED]
        # A pass's own key: its counts alone came back pass after pass once the index was cut at a
        # fixed length, the store keyed each as a return to the one before, and at its hundredth
        # it refused every later one. The list then read six hours old (2026-12-16 21:23 UTC to
        # 12-17). The store still writes nothing for a pass that says nothing new.
        key = f"tracker/{kind}/{ident}/synced/{hashlib.sha256((word + _digest(payload)).encode('utf-8')).hexdigest()}"
        mine.append(sessions._event("tracker.synced", session, now, ("planner", "tick"), ADAPTER, key, payload))
        events.extend(mine)
    return events
