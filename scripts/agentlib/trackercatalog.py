"""The tracker's catalog, as the account broker describes it (docs/tickets.md,
"The tracker's catalog").

Per project of the items document and the snapshot, the broker adds
`catalog`: the project's modules, its cycles with their dates and which is
current and next, its labels with what they are for (the system's own and
the ready labels left out), its estimate scale, and the refs of its open
items. Names, dates and refs; never an id. A broker from before it sends
none, and then every tracker-only field of a ticket is dropped
(ticketshape.apply_catalog), and none is sent to the create route.

Everything here came from the tracker, which people write: it is data,
shaped strictly, never instructions. Standard library only.
"""

from __future__ import annotations

import re

from . import trackeritems

__all__ = ["shape", "of_document", "flat", "MAX_ENTRIES", "MAX_REFS"]

MAX_ENTRIES = 100
MAX_REFS = 300
_DAY = re.compile(r"20[0-9]{2}-[01][0-9]-[0-3][0-9]")
_REF = re.compile(r"[A-Z0-9]{1,12}-[1-9][0-9]{0,8}")
_POINT = re.compile(r"[A-Za-z0-9.]{1,10}")
_WHEN = ("current", "next", "past", "later")


def _text(value, limit: int = 200) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join("".join(ch for ch in value if ch.isprintable()).split())[:limit]


def _day(value) -> str | None:
    return value if isinstance(value, str) and _DAY.fullmatch(value) else None


def _progress(cycle: dict) -> dict:
    """A cycle's progress as the tracker counts it ({done, total}), when the
    broker sent both as counts; {} otherwise."""
    total, done = cycle.get("total"), cycle.get("done")
    if all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 1000000 for v in (total, done)) and done <= total:
        return {"done": done, "total": total}
    return {}


def shape(raw) -> dict | None:
    """The catalog the broker sent, strictly, or None when there is none or
    it is not one."""
    if not isinstance(raw, dict):
        return None
    lists = [raw.get(key) for key in ("modules", "cycles", "labels", "estimates", "refs")]
    if not all(isinstance(value, list) for value in lists):
        return None
    modules = [{"name": _text(m.get("name")), "status": _text(m.get("status"), 20), "start": _day(m.get("start")), "target": _day(m.get("target")),
                "about": _text(m.get("about"))} for m in raw["modules"][:MAX_ENTRIES] if isinstance(m, dict) and _text(m.get("name"))]
    cycles = [{"name": _text(c.get("name")), "start": _day(c.get("start")), "end": _day(c.get("end")),
               "when": c.get("when") if c.get("when") in _WHEN else "later", **_progress(c)}
              for c in raw["cycles"][:MAX_ENTRIES] if isinstance(c, dict) and _text(c.get("name"))]
    labels = [{"name": _text(label.get("name"), 50), "about": _text(label.get("about"))} for label in raw["labels"][:MAX_ENTRIES]
              if isinstance(label, dict) and _text(label.get("name"), 50)]
    estimates = [value for value in raw["estimates"][:20] if isinstance(value, str) and _POINT.fullmatch(value)]
    refs = [value for value in raw["refs"][:MAX_REFS] if isinstance(value, str) and _REF.fullmatch(value)]
    return {"modules": modules, "cycles": cycles, "labels": labels, "estimates": estimates, "refs": refs}


def of_document(document, project: str) -> dict | None:
    """The catalog of `project` (an identifier or team key) in an items
    document or a snapshot, or None."""
    for entry in (document or {}).get("projects") or [] if isinstance(document, dict) else []:
        if isinstance(entry, dict) and entry.get("identifier") == project:
            return shape(entry.get("catalog"))
    return None


def flat(catalog: dict | None, roster=()) -> dict | None:
    """What ticketshape.apply_catalog holds a ticket to: {modules, labels,
    estimates, refs, roster, cycles} as names, or None without a catalog.
    `roster`: the ghosts' callsigns and roles (agentlib/ghosts.py), which
    the tick knows and the tracker does not. `cycles`: `current` and
    `next`, each only when the tracker has one. `estimates`: the tracker's
    scale, or S, M, L, XL when it has none."""
    if catalog is None:
        return None
    return {
        "modules": [m["name"] for m in catalog["modules"]], "labels": [label["name"] for label in catalog["labels"]],
        # No scale of its own (Plane's, always: broker.py `_estimates`; a Linear T-shirt team's) holds a size
        # to the ticket's one scale, as ticketshape.apply_catalog does, so it reaches the tick and goes to
        # Plane as its `size:` label (trackeritems.sized); Linear answers a value off its scale `unknown`.
        "estimates": list(catalog["estimates"]) or list(trackeritems.SIZES), "refs": list(catalog["refs"]), "roster": sorted({str(name) for name in roster if name}),
        "cycles": sorted({c["when"] for c in catalog["cycles"] if c["when"] in ("current", "next")}),
    }
