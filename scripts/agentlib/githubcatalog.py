"""A repository's catalog, for a ticket filed as a GitHub issue (docs/tickets.md,
"The tracker's catalog", GitHub).

GitHub has labels and milestones. A ticket's `labels` may name the
repository's own labels (never the engine's: `agent-ready`, `agent-filed`
and the rest, nor any `*ready`), and its milestone comes from the ticket's
`module` (a milestone of that title) or else its `cycle` (`current`: the
open milestone due first, today or later; `next`: the one due after it).
Nothing is made: a label or milestone the repository does not have is left
out and said. Standard library only.
"""

from __future__ import annotations

__all__ = ["catalog", "labels_for", "milestone_for"]


def _usable(name, engine_labels) -> bool:
    if not isinstance(name, str) or not name.strip() or len(name) > 50:
        return False
    folded = name.casefold()
    return folded not in {label.casefold() for label in engine_labels} and not folded.rstrip().endswith("ready") and not folded.startswith("from:")


def _dated(milestones, today: str) -> list:
    """The open milestones due today or later, soonest first."""
    dated = [m for m in milestones if isinstance(m.get("due_on"), str) and m["due_on"][:10] >= today and isinstance(m.get("number"), int)]
    return sorted(dated, key=lambda m: (m["due_on"][:10], m["number"]))


def catalog(repo_labels, milestones, engine_labels, today: str, roster=()) -> dict:
    """What ticketshape.apply_catalog holds a GitHub ticket to: the
    repository's labels (not the engine's), its open milestones' titles as
    `modules`, `current`/`next` where milestones with due dates make them,
    and the ghost roster. No estimate scale (any S/M/L/XL stays, as text)
    and no refs (a GitHub issue names no parent)."""
    dated = _dated(milestones, today)
    return {
        "labels": sorted({label["name"] for label in repo_labels if _usable(label.get("name"), engine_labels)}),
        "modules": sorted({m["title"] for m in milestones if isinstance(m.get("title"), str) and m["title"].strip()}),
        "estimates": [], "refs": [], "roster": sorted({str(name) for name in roster if name}),
        "cycles": ["current", "next"][:len(dated)],
    }


def labels_for(wanted, repo_labels, engine_labels) -> tuple[list, list]:
    """(the ticket's labels the repository has, by its own spelling; the
    ones it does not)."""
    have = {label["name"].casefold(): label["name"] for label in repo_labels if _usable(label.get("name"), engine_labels)}
    kept, left = [], []
    for name in wanted or []:
        (kept if isinstance(name, str) and name.casefold() in have else left).append(have.get(str(name).casefold(), name))
    return list(dict.fromkeys(kept)), left


def milestone_for(ticket: dict, milestones, today: str) -> int | None:
    """The milestone's number: the one titled as the ticket's module, else
    the current or next one by due date, else None."""
    module = (ticket.get("module") or "").casefold()
    if module:
        found = next((m["number"] for m in milestones if isinstance(m.get("title"), str) and m["title"].casefold() == module
                      and isinstance(m.get("number"), int)), None)
        if found:
            return found
    dated = _dated(milestones, today)
    index = {"current": 0, "next": 1}.get(ticket.get("cycle") or "")
    return dated[index]["number"] if index is not None and index < len(dated) else None
