"""The company's goals on the store (docs/sessions.md, "Lines of work",
"Goals"): the objectives of the control repository's goals.md (agentlib/
goals.py), sent by the tick as one `goals.synced` event in the company's
standing goals session (anchor `goals:company`, kind `goals`, adapter
`goals`), keyed by what they say and the day, at the tick's own time. The
store answers `unchanged` when its latest goals say the same words, so the
same file every tick is no new row and no conflict, and a file changed back
to an earlier text the same day is a new event there, the latest again.

The store keeps the latest and answers them on the lines read (`goals:
[{id, text, check, north_star}]`), so a channel can stand for a goal and
show its words. Only the goals' own words: no tracker item, no person.
Standard library only.
"""
from __future__ import annotations

import hashlib
import json

from . import goals as goals_mod, sessionids, sessions

TYPES = ("goals.synced",)
ANCHOR = "goals:company"
ADAPTER = "goals"
MAX_OBJECTIVES = 40


def events_of(tenant: str, held, now) -> list:
    """The one `goals.synced` event of a loaded goals file (goals.load), for
    the store's `tenant`; [] when there is none."""
    if held is None:
        return []
    objectives = []
    for item in held.items():
        if not getattr(item, "goal", None):
            continue                                   # a north star, a non-goal or a priority: not an objective
        objectives.append({"id": item.id, "north_star": item.goal, "text": sessions.line(item.text, 300), "check": sessions.line(item.check, 300)})
        if len(objectives) >= MAX_OBJECTIVES:
            break
    payload = {"quarter": held.quarter, "status": held.status, "objectives": objectives}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:24]
    session = {"anchor": ANCHOR, "id": sessionids.session_id(sessionids.tenant_id(tenant), ANCHOR), "kind": "goals", "title": "Goals",
               "origin": "goals"}
    return [sessions._event("goals.synced", session, now, ("planner", "tick"), ADAPTER, f"goals/{digest}/{now.strftime('%Y%m%d')}", payload)]


def load_events(tenant: str, now, warnings: list, path: str | None = None) -> list:
    """The event for the control repository's goals.md as it is now; a file
    that does not load is a warning and sends nothing."""
    try:
        held = goals_mod.load(path) if path else goals_mod.load()
    except goals_mod.GoalsError as error:
        warnings.append(f"goals.md does not load, so the store's goals were not sent: {error}")
        return []
    return events_of(tenant, held, now)
