"""The links the tick knows (docs/sessions.md, "Links"): what
relates to what in the company's graph, read from this tick's own events,
sent through the broker's `/v1/sessions/links` to the store's `/v1/links`.

- A pull request implements its ticket (`pr.opened`: `pr:<repo>#<pr>` to
  `ticket:<repo>#<issue>`).
- A ticket implements its tracker item (`ticket.filed` from Plane or Linear:
  `ticket:<repo>#<issue>` to `tracker:<REF>`).

Ids only, never words. The store keeps each standing link once (`already`),
never puts back one a person took back (`taken_back`), and makes a ticket the
store has a card for that card. Where a card came from (a call's line, a
request) is its card edge (`workposts.edges_of`), not a link here.
"""

from __future__ import annotations

import re

__all__ = ["links_of", "MAX_LINKS"]

MAX_LINKS = 100           # a call (the store's limit); a tick's go in as many calls as they need
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
_TRACKER = re.compile(r"[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}")


def _number(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 < value < 10**9 else None


def links_of(events: list) -> list:
    """This tick's links, each once, every one of them (cut at the first 100 until 2026-12-24: the oldest, again each tick)."""
    out = []
    for event in events or ():
        payload = event.get("payload") if isinstance(event, dict) else None
        if not isinstance(payload, dict):
            continue
        repo = payload.get("repo")
        issue = _number(payload.get("issue"))
        if not isinstance(repo, str) or not _REPO.fullmatch(repo) or issue is None:
            continue
        ticket = f"ticket:{repo}#{issue}"
        if event.get("type") == "pr.opened" and _number(payload.get("pr")):
            out.append({"from": f"pr:{repo}#{payload['pr']}", "to": ticket, "kind": "implements"})
        elif event.get("type") == "ticket.filed" and payload.get("source") in ("plane", "linear"):
            ref = payload.get("ref")
            if isinstance(ref, str) and _TRACKER.fullmatch(ref):
                out.append({"from": ticket, "to": f"tracker:{ref}", "kind": "implements"})
    return list({(l["from"], l["to"], l["kind"]): l for l in out}.values())
