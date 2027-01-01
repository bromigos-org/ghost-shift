"""Folding a ghost's request into its sibling's, never across companies
(docs/sessions.md, "Requests", "Sibling requests fold within one company").

Two parts of one split ticket (two cards with a `part_of` edge to the same
ticket) sometimes ask a person the same question, and both stood in Needs you.
This is the rule that decides when the second is folded into the first, and
who receives the one answer:

  - only an open request of a sibling: another card of the same company
    whose `part_of` edges name a ticket this card's own edges name too;
  - only the same question exactly: the question, its detail, its options and
    whether several may be picked, compared as written (a case or a space can
    change a path or a command's argument);
  - the answer reaches the asker and the siblings folded into it, and only
    those of the asker's company.

A ticket's reference (`app#20`) is not unique across companies: each company
has its own repositories, and two of them can both split a ticket called
`app#20`. So an edge counts only beside the card of its own company, and a
fold or an answer never crosses a company, even when every other field
matches. Standard library only; it reads no database and writes nothing.
"""

from __future__ import annotations

__all__ = ["match_key", "parents", "siblings", "fold_into", "receivers"]


def match_key(request: dict) -> tuple:
    """What two requests must share, exactly, to be the same question."""
    options = tuple((o.get("id"), o.get("label"), o.get("effect"), o.get("kind")) for o in request.get("options") or ())
    return (request.get("question"), request.get("detail"), options, bool(request.get("multi")))


def parents(tenant: str, session: str, edges) -> set:
    """The tickets this card is a part of: its own live `part_of` edges, in
    its own company only."""
    return {(e.get("to") or {}).get("ref") for e in edges
            if e.get("tenant") == tenant and e.get("session") == session and e.get("kind") == "part_of"
            and e.get("removed_at") is None and (e.get("to") or {}).get("ref")}


def siblings(a: dict, b: dict, edges) -> bool:
    """Are these two requests' cards parts of one ticket of one company?"""
    if not a.get("tenant") or a.get("tenant") != b.get("tenant") or a.get("session") == b.get("session"):
        return False
    return bool(parents(a["tenant"], a["session"], edges) & parents(b["tenant"], b["session"], edges))


def fold_into(new: dict, open_requests, edges) -> dict | None:
    """The open request `new` folds into: the oldest of a sibling's that asks
    the same question exactly. None when it stands on its own."""
    key = match_key(new)
    for request in open_requests:     # oldest first, as the store lists them
        if (request.get("state") == "open" and request.get("id") != new.get("id")
                and siblings(new, request, edges) and match_key(request) == key):
            return request
    return None


def receivers(answered: dict, requests, folds: dict) -> list:
    """Whose cards get the answer to `answered`: its asker, then each request
    folded into it (`folds`: request id -> the id it folded into), each card
    once, and none of another company's, whatever a fold says."""
    out = [(answered["tenant"], answered["session"])]
    for request in requests:
        if folds.get(request.get("id")) != answered["id"] or request.get("tenant") != answered["tenant"]:
            continue
        card = (request["tenant"], request["session"])
        if card not in out:
            out.append(card)
    return out
