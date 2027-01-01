"""A meeting's agenda and outcome links, as the desk asks for
them (docs/meetings.md, "A meeting's agenda and outcome").

The store keeps them as links in the company's graph (sessions/links.py): from a `meeting:calendar/<event>@<start>` node to a `page:pg_…`
or `file:<id>` node, of the kind `agenda` (what the call is for, before it)
or `outcome` (what came of it). The desk holds a session grant, not the
tick's relay, so it asks through the broker's session port:

    POST /v1/session/page/meeting-link {"meeting": "calendar/<event>@<start>",
                                        "item": "page:pg_…" | "file:<id>",
                                        "role": "agenda" | "outcome"}

The broker sends it on to the store's `/v1/ghost/page/meeting-link`. A broker
or a store from before that route answers 404, and the caller says the link is
not on this lab yet.
Shapes here match sessions/links.py's nodes, so a body this module makes is
one the store's link check takes (tests/test_desk_meeting_links.py holds the
two together). Ids only, never words.

Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime

__all__ = ["ROUTE", "ROLES", "Invalid", "node", "body", "send"]

ROUTE = "/v1/session/page/meeting-link"
ROLES = ("agenda", "outcome")

# As sessions/links.py `_NODES["meeting"]`, `["page"]` and `["file"]`.
_MEETING = re.compile(r"calendar/[A-Za-z0-9_]{5,90}@20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z")
_PAGE = re.compile(r"pg_[0-9a-hjkmnp-tv-z]{26}")
_FILE = re.compile(r"[A-Za-z0-9_-]{10,120}")


class Invalid(ValueError):
    pass


def node(item) -> str:
    """The item as the store's node: `page:pg_…` (a bare page id gains its
    prefix) or `file:<id>`; Invalid otherwise."""
    if not isinstance(item, str):
        raise Invalid("the item is a Dossier (page:pg_…) or a Drive file (file:<id>)")
    if _PAGE.fullmatch(item):
        item = "page:" + item
    kind, _, ref = item.partition(":")
    if not ((kind == "page" and _PAGE.fullmatch(ref)) or (kind == "file" and _FILE.fullmatch(ref))):
        raise Invalid("the item is a Dossier (page:pg_…) or a Drive file (file:<id>)")
    return item


def body(meeting, item, role) -> dict:
    """The route's body, or Invalid saying what is wrong. `meeting` is the
    calendar occurrence (`calendar/<event>@<start>`, with or without its
    `meeting:` prefix); `item` a node (`page:pg_…`, `file:<id>`) or a bare
    page id."""
    if not isinstance(meeting, str) or not isinstance(item, str) or not isinstance(role, str):
        raise Invalid("a meeting, an item and a role, each a string")
    meeting = meeting[len("meeting:"):] if meeting.startswith("meeting:") else meeting
    if not _MEETING.fullmatch(meeting):
        raise Invalid("the meeting is its calendar occurrence: calendar/<event>@<YYYY-MM-DDTHH:MMZ>")
    try:
        datetime.strptime(meeting.rsplit("@", 1)[1], "%Y-%m-%dT%H:%MZ")
    except ValueError:
        raise Invalid("the meeting's start is not a real minute") from None
    item = node(item)
    if role not in ROLES:
        raise Invalid("the role is agenda or outcome")
    return {"meeting": meeting, "item": item, "role": role}


def send(call, meeting, item, role) -> dict:
    """Ask for one link through the session port. `call(path, body)` is the
    grant's own call and answers (status, answer dict); 0 for no answer.
    Never raises: {"ok", "status", "why"}."""
    try:
        data = body(meeting, item, role)
    except Invalid as error:
        return {"ok": False, "status": None, "why": str(error)}
    try:
        status, answer = call(ROUTE, data)
    except Exception as error:  # noqa: BLE001 - the caller's transport; said, never raised
        return {"ok": False, "status": 0, "why": f"no answer ({type(error).__name__})"}
    answer = answer if isinstance(answer, dict) else {}
    if status == 200:
        return {"ok": True, "status": answer.get("status") or "linked", "why": ""}
    if status == 404:
        return {"ok": False, "status": 404, "why": "linking pages to meetings is not on this lab yet"}
    reason = answer.get("reason") or answer.get("error")
    if isinstance(reason, dict):
        reason = reason.get("message") or reason.get("code")
    return {"ok": False, "status": status, "why": f"not linked ({status or 'no answer'}): {reason or 'no reason given'}"[:200]}
