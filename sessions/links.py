"""Links in the company's one graph (docs/sessions.md, "Card edges" and
"Links"): what relates to what, both ways.

The graph is `card_edge` (migrations 063 and 068). The tick's and a ghost's
edges on a card (waits on, blocks, part of, origin, handed off) are written
by sessions/channelwork.py; this module writes the other links, between any
two nodes, and reads one node's links both ways.

A node is `<kind>:<ref>`:

  card:ses_<26>              a card, by its session
  ticket:<repo>#<n>          a GitHub issue in the company's org
  pr:<repo>#<n>              a pull request
  tracker:<PROJECT>-<n>      a Plane or Linear item
  call:meeting/<date>/L<n>   a call item, by its identity (a founders' call's line; `desk/…`, `live/…`)
  page:pg_<26>               a Dossier (a page)
  request:req_<26>           an owner's request
  decision:<id>              a decision record (docs/decisions/)
  digest:<repo>#<n>          a scheduled job's digest
  line:<channel>/<post>      a post in a faction channel
  event:<source>/<subject>   an event on the bus (docs/events.md)
  ghost:<id>                 a ghost
  meeting:calendar/<event>@<start>   a meeting, by its calendar event's keyed link
  file:<id>                  a Drive file

A meeting's links say what a Dossier, page or file is to it:
`agenda` (what the call is for, before it) or `outcome` (what came of it).
They run only from a meeting to a page or a file (migration 091).

A ticket or tracker item the store has a card for is that card: a link from
it sits on the card (and shows among the card's edges), a link to it names
the card's session. Links carry ids, never words. Kinds: made_from,
implements, discusses, decided_by, reported_in, triggered_by, forked_from,
and a meeting's roles agenda and outcome.
Who linked it (the tick, VECTOR as `lead`, a ghost, a person) and when are
kept; a person may take a link back (`removed_at`, `removed_by`: the row
stays), and the tick never puts back a link a person took back.

Part of the session store's image, beside sessions.py; standard library
only, and nothing of sessions.py.
"""

from __future__ import annotations

import re
from datetime import datetime

__all__ = ["KINDS", "MEETING_ROLES", "ROLE_TARGETS", "NODE_KINDS", "Invalid", "check_node", "check_links", "add", "remove", "of", "MAX_LINKS", "MAX_READ"]

# What a Dossier, page or file is to a meeting: its agenda, or its outcome.
MEETING_ROLES = ("agenda", "outcome")
ROLE_TARGETS = ("page", "file")
KINDS = ("made_from", "implements", "discusses", "decided_by", "reported_in", "triggered_by", "forked_from") + MEETING_ROLES
BY_KINDS = ("tick", "lead", "ghost", "person")
MAX_LINKS = 100
MAX_READ = 200

_REPO_N = r"[A-Za-z0-9._-]{1,100}#[1-9][0-9]{0,8}"
_NODES = {
    "card": re.compile(r"ses_[0-9a-hjkmnp-tv-z]{26}"),
    "ticket": re.compile(_REPO_N),
    "pr": re.compile(_REPO_N),
    "tracker": re.compile(r"[A-Z][A-Z0-9]{0,11}-[1-9][0-9]{0,8}"),
    # A call item's identity, as sessions/calls.py keeps it: a founders' call's line, a desk run's, a live call's.
    "call": re.compile(r"meeting/20[0-9]{2}-[0-9]{2}-[0-9]{2}/L[0-9]{4,6}|desk/[0-9]{1,15}\.[0-9]{1,4}/[1-9]|live/[0-9]{1,15}\.[0-9]{1,4}/[1-9][0-9]{0,3}"),
    "page": re.compile(r"pg_[0-9a-hjkmnp-tv-z]{26}"),
    "request": re.compile(r"req_[0-9a-hjkmnp-tv-z]{26}"),
    "decision": re.compile(r"[0-9]{8}-[0-9]{6}(?:-[a-z0-9-]{1,80})?"),
    "digest": re.compile(_REPO_N),
    "line": re.compile(r"[a-z0-9][a-z0-9:_-]{0,63}/[A-Za-z0-9_-]{1,40}"),
    "event": re.compile(r"[a-z][a-z0-9-]{0,30}/[A-Za-z0-9#._:/-]{1,88}"),
    "ghost": re.compile(r"[a-z][a-z0-9_]{0,47}"),
    # A meeting by its calendar event and start, as the call-prep job keys it
    # (scripts/schedule.py `call_notes`, agentlib/schedevents.py `_CALL_REF`), the
    # event id held to what fits the graph's 120 characters.
    "meeting": re.compile(r"calendar/[A-Za-z0-9_]{5,90}@20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}Z"),
    # A Drive file by its id (sessions/documents.py FILE_ID_RE), within the same 120.
    "file": re.compile(r"[A-Za-z0-9_-]{10,120}"),
}
NODE_KINDS = tuple(_NODES)


class Invalid(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def check_node(node) -> tuple:
    """`<kind>:<ref>` as (kind, ref), or Invalid."""
    if not isinstance(node, str) or ":" not in node or len(node) > 130:
        raise Invalid("node_not_valid")
    kind, ref = node.split(":", 1)
    pattern = _NODES.get(kind)
    if pattern is None or not pattern.fullmatch(ref):
        raise Invalid("node_not_valid")
    if kind == "meeting":
        # A start the calendar producer could write: a real minute of a real
        # day (agentlib/schedevents.py writes it with strftime), never 30 February.
        try:
            datetime.strptime(ref.rsplit("@", 1)[1], "%Y-%m-%dT%H:%MZ")
        except ValueError:
            raise Invalid("node_not_valid") from None
    return kind, ref


def check_links(data, most: int = MAX_LINKS) -> list:
    """The `links` of a body: [{from, to, kind}], 1 to `most`, each end a
    node, never the same one, the kind from KINDS."""
    links = data.get("links") if isinstance(data, dict) else None
    if not isinstance(links, list) or not 1 <= len(links) <= most:
        raise Invalid("links_not_a_list")
    out = []
    for item in links:
        if not isinstance(item, dict) or set(item) - {"from", "to", "kind"}:
            raise Invalid("link_not_valid")
        source, target = check_node(item.get("from")), check_node(item.get("to"))
        if source == target:
            raise Invalid("link_to_itself")
        if item.get("kind") not in KINDS:
            raise Invalid("kind_not_known")
        if item["kind"] in MEETING_ROLES and (source[0] != "meeting" or target[0] not in ROLE_TARGETS):
            raise Invalid("role_not_meeting_to_item")
        out.append({"from": source, "to": target, "kind": item["kind"]})
    return out


def _card(conn, tenant_id: str, node: tuple, card_of) -> str | None:
    """The card a node is, when the store has it: a card by its session, a
    ticket or a tracker item by `card_of(conn, kind, ref)`."""
    kind, ref = node
    if kind == "card":
        found = conn.execute("SELECT 1 FROM session WHERE tenant_id = %s AND id = %s", (tenant_id, ref)).fetchone()
        return ref if found else None
    if kind in ("ticket", "tracker"):
        return card_of(conn, kind, ref)
    return None


def _own(sid: str | None, node: tuple) -> tuple:
    """The WHERE of a link's own end, and its values."""
    if sid:
        return "session_id = %s", (sid,)
    return "session_id IS NULL AND from_kind = %s AND from_ref = %s", node


def _node(node: tuple) -> str:
    return f"{node[0]}:{node[1]}"


def add(conn, tenant_id: str, links: list, by_kind: str, by_id: str | None, now: datetime, card_of) -> list:
    """Each link kept (`linked`), `already` when it stands, or, for the
    tick, `taken_back` when a person took it back. Inside the caller's
    transaction, under the company's row-level policy."""
    if by_kind not in BY_KINDS:
        raise ValueError("bad linker")
    results = []
    for link in links:
        source, target = link["from"], link["to"]
        sid = _card(conn, tenant_id, source, card_of)
        if source[0] == "card" and sid is None:
            results.append({"from": _node(source), "to": _node(target), "kind": link["kind"], "result": "no_card"})
            continue
        other_session = _card(conn, tenant_id, target, card_of)
        where, values = _own(sid, source)
        row = conn.execute(f"SELECT id, removed_at, removed_by FROM card_edge WHERE tenant_id = %s AND {where} AND kind = %s AND other_kind = %s "
                           "AND other_ref = %s", (tenant_id, *values, link["kind"], *target)).fetchone()
        if row is not None and row[1] is None:
            result = "already"
        elif row is not None and row[2] is not None and by_kind == "tick":
            result = "taken_back"
        elif row is not None:
            conn.execute("UPDATE card_edge SET removed_at = NULL, removed_by = NULL, by_kind = %s, by_id = %s, other_session = %s, created_at = %s, "
                         "seen_at = %s WHERE tenant_id = %s AND id = %s", (by_kind, by_id, other_session, now, now, tenant_id, row[0]))
            result = "linked"
        else:
            conn.execute("INSERT INTO card_edge (tenant_id, session_id, from_kind, from_ref, kind, other_kind, other_ref, other_session, by_kind, by_id, "
                         "created_at, seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (tenant_id, sid, None if sid else source[0], None if sid else source[1], link["kind"], target[0], target[1], other_session,
                          by_kind, by_id, now, now))
            result = "linked"
        results.append({"from": _node(source), "to": _node(target), "kind": link["kind"], "result": result})
    return results


def remove(conn, tenant_id: str, link: dict, by_id: str, now: datetime, card_of) -> str:
    """A person takes a link back: `removed`, or `not_found`. The row stays.
    Only the kinds this module writes: a card's own edges are the tick's."""
    source, target = link["from"], link["to"]
    where, values = _own(_card(conn, tenant_id, source, card_of), source)
    row = conn.execute(f"UPDATE card_edge SET removed_at = %s, removed_by = %s WHERE tenant_id = %s AND {where} AND kind = %s AND other_kind = %s "
                       "AND other_ref = %s AND removed_at IS NULL RETURNING id",
                       (now, by_id[:80], tenant_id, *values, link["kind"], *target)).fetchone()
    return "removed" if row else "not_found"


# A neighbour that is a Dossier is shown only when the reader may open it: the store has the page, it is not
# deleted, and its audience is in `readable`. A page ref no page was saved under, a deleted page and
# one of an audience the reader may not open are all left out.
_HIDDEN_PAGE = ("NOT EXISTS (SELECT 1 FROM page p WHERE p.tenant_id = e.tenant_id AND p.id = e.{ref} "
                "AND p.deleted_at IS NULL AND p.audience = ANY(%s))")


def start_readable(conn, tenant_id: str, node: tuple, readable) -> bool:
    """Whether a reader may start from this node: a page only when the
    store has it, not deleted, of an audience in `readable`; any other kind
    of node, yes."""
    if node[0] != "page":
        return True
    row = conn.execute("SELECT audience FROM page WHERE tenant_id = %s AND id = %s AND deleted_at IS NULL", (tenant_id, node[1])).fetchone()
    return row is not None and row[0] in readable


def of(conn, tenant_id: str, node: tuple, card_of, readable) -> dict | None:
    """A node's links both ways, every kind of the graph: what it links to
    (`out`) and what links to it (`in`), newest first, at most MAX_READ of
    each, standing ones only. A node that is a card brings the card's edges
    too. The other end of each by its kind and ref, and a card also by its
    short number and title. `readable` is the page audiences the reader may
    open: a start page outside it (or missing, or deleted) gives None, and a
    neighbour page outside it (or missing, or deleted) is left out before
    the limit is counted."""
    readable = list(readable)
    if not start_readable(conn, tenant_id, node, readable):
        return None
    sid = _card(conn, tenant_id, node, card_of)
    at = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    own = "(e.from_kind = %s AND e.from_ref = %s)" + (" OR e.session_id = %s" if sid else "")
    rows = conn.execute(
        "SELECT e.kind, e.other_kind, e.other_ref, e.other_session, s.short_id, coalesce(e.title, w.title), e.why, e.by_kind, e.source, e.created_at "
        "FROM card_edge e LEFT JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.other_session "
        "LEFT JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
        f"WHERE e.tenant_id = %s AND e.removed_at IS NULL AND ({own}) "
        f"AND NOT (e.other_kind = 'page' AND {_HIDDEN_PAGE.format(ref='other_ref')}) ORDER BY e.created_at DESC, e.id DESC LIMIT %s",
        (tenant_id, *node, *((sid,) if sid else ()), readable, MAX_READ)).fetchall()
    out = [{"kind": r[0], "to": {"kind": r[1], "ref": r[2], "session_id": r[3], "short_id": r[4], "title": r[5]}, "why": r[6], "by": r[7],
            "source": r[8], "since": at(r[9])} for r in rows]
    other = "(e.other_kind = %s AND e.other_ref = %s)" + (" OR e.other_session = %s" if sid else "")
    rows = conn.execute(
        "SELECT e.kind, e.session_id, e.from_kind, e.from_ref, s.short_id, w.title, e.why, e.by_kind, e.source, e.created_at "
        "FROM card_edge e LEFT JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
        "LEFT JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
        f"WHERE e.tenant_id = %s AND e.removed_at IS NULL AND ({other}) "
        f"AND NOT (e.session_id IS NULL AND e.from_kind = 'page' AND {_HIDDEN_PAGE.format(ref='from_ref')}) "
        "ORDER BY e.created_at DESC, e.id DESC LIMIT %s",
        (tenant_id, *node, *((sid,) if sid else ()), readable, MAX_READ)).fetchall()
    into = [{"kind": r[0], "from": ({"kind": "card", "ref": r[1], "session_id": r[1], "short_id": r[4], "title": r[5]} if r[1]
                                    else {"kind": r[2], "ref": r[3], "session_id": None, "short_id": None, "title": None}),
             "why": r[6], "by": r[7], "source": r[8], "since": at(r[9])} for r in rows]
    return {"node": {"kind": node[0], "ref": node[1], "session_id": sid}, "out": out, "in": into}
