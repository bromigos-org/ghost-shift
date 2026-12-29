"""A founders' call, as the session store's events (docs/sessions.md, "Where
work came from"; the store's sessions/calls.py): each call's standing
session `call:<YYYY-MM-DD>`, with

- `call.item`: every action, automation ask and open question the call's
  wrap-up carries forward (agentlib/wrapup.py `block`, written by the wrap-up
  run's file job, never by its model), with where it stands: proposed for a
  person, already ticketed, the founders' own (an outward action), or said;
- `call.quote`: each such item's exact words, its line and who said them
  (at most 300 characters), class `sensitive`: the store empties them after
  the company's `sensitive_days` (90), and only the company's desk and the
  ghost whose work came from that call read them (docs/meetings.md, "Memory
  of calls");
- `call.page.made`: every page VECTOR made in the call and kept (the desk's
  artifacts line on the call's page, agentlib/desk.py `artifacts_entries`);
- `call.missed`: the founders the call's event invited who were not in it,
  by Meet's own list of who joined (the wrap-up's missed line, agentlib/
  wrapup.py `missed_line`), by name; the store tells each of them once that
  the call's page is its recap.

Never a page's content; the call's words only in `call.quote`. Keyed by what
each says, so the same fact every tick is one event (`duplicate`) and a new
state is a new one. Pure functions; session_tick.py reads.
"""

from __future__ import annotations

import hashlib
import json

from . import sessionids, thread, wrapup

__all__ = ["item_events", "page_events", "missed_events", "TYPES", "OLDER_STORE_REASONS"]

TYPES = ("call.item", "call.page.made", "call.page.updated", "call.quote", "call.missed")
MAX_QUOTE = 300
# A store from before calls (migration 025) refuses them so: the tick then
# sends none of them again this run and says so once.
OLDER_STORE_REASONS = ("type_not_known", "anchor_not_valid", "anchor_not_for_this_writer", "session_kind_not_for_this_writer")
ACTOR = {"kind": "planner", "id": "tick"}


def _digest(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def _event(tenant: str, date: str, kind: str, what: str, name: str, payload: dict, at: str, url: str | None = None, cls: str = "index") -> dict:
    anchor = f"call:{date}"
    return {"type": kind, "session": {"anchor": anchor, "id": sessionids.session_id(sessionids.tenant_id(tenant), anchor), "kind": "call",
                                      "title": f"Founders' call of {date}"},
            "occurred_at": at, "actor": dict(ACTOR), "source": {"adapter": "call", "key": f"call/{date}/{what}/{name}/{_digest(payload)}",
                                                                **({"url": url} if url else {})},
            "class": cls, "payload": payload}


def item_events(tenant: str, digests: list) -> list:
    """`call.item` for each item a wrap-up digest carries forward:
    `digests` are [(its body, when it was written, its address)] of
    github-actions[bot]'s wrap-up digests. The newest digest of a call
    stands for it."""
    out, seen = [], set()
    for body, at, url in sorted(digests, key=lambda d: d[1], reverse=True):
        block = wrapup.parse_block(body)
        if block is None or block["date"] in seen:
            continue
        seen.add(block["date"])
        for item in block["items"]:
            state = "ticketed" if item["ticket"] else "founders" if item["outward"] else "proposed" if item["proposed"] else "said"
            payload = {"identity": item["identity"], "type": item["type"], "title": item["title"], "owner": item["owner"], "due": item["due"],
                       "outward": item["outward"], "state": state, "ref": item["ticket"]}
            out.append(_event(tenant, block["date"], "call.item", "item", item["identity"].replace("/", "-"), payload, at, url))
            words = " ".join(str(item.get("quote") or "").split())[:MAX_QUOTE]
            if words:
                quote = {"identity": item["identity"], "line": thread.parse(item["identity"])[1], "speaker": item.get("speaker"), "quote": words}
                out.append(_event(tenant, block["date"], "call.quote", "quote", item["identity"].replace("/", "-"),
                                  {k: v for k, v in quote.items() if v is not None}, at, url, cls="sensitive"))
    return out


def page_events(tenant: str, pages: list) -> list:
    """`call.page.made` for each page an artifacts line on a call page lists
    (`pages`: [(the call's date, artifacts_entries(...) of its page, when)]),
    each page once, at its first version."""
    out = []
    for date, entries, at in pages:
        named: dict = {}
        for entry in entries:
            for item in entry["items"]:
                if item.get("kind") == "page":
                    named.setdefault(item["name"], item)
        for name, item in sorted(named.items()):
            payload = {"name": name, "title": item.get("title") or name, "key": item["key"], "version": 1, "sha256": item["sha256"], "kind": "page"}
            out.append(_event(tenant, date, "call.page.made", "page", name, payload, at))
    return out


def missed_events(tenant: str, digests: list) -> list:
    """`call.missed` for each wrap-up digest with a missed line (`digests`
    as for `item_events`): the call's record and who missed it, its source
    the digest (the call's page). One event per call and list of names."""
    out, seen = [], set()
    for body, at, url in sorted(digests, key=lambda d: d[1], reverse=True):
        found = wrapup.parse_missed_line(body)
        if found is None or found["record"] in seen:
            continue
        seen.add(found["record"])
        payload = {"record": found["record"], "whom": found["whom"]}
        out.append(_event(tenant, found["date"], "call.missed", "missed", found["record"][:80], payload, at, url))
    return out
