"""A ghost's question to another ghost's work is answered (docs/sessions.md,
"A question is answered"; migration 099).

A question went to the mailbox of the work it named, and only that work's
next run ever read it. On 2026-12-17 two ghosts asked a ticket that was
split into parts, which no ghost works on; nobody saw either question, and
both ghosts stopped. Now each question has a holder until it is answered:

  1. `ghost`: the ghost on the work it names. When none is on it and it is
     split, the ghost on the part that fits the question best (`best_part`).
  2. `lead`: no ghost is on that work or on a part of it. The lead reads it
     with the work's context (`for_lead`) and answers in the thread.
  3. `coordinator`: nobody answered in HOLD_SECONDS, or the lead said it
     cannot. It stands in the coordinator's list (overview.py), and the ghost
     that asked is told who has it and to go on with the rest of its work.

Whether a question is answered is the message's own state: this table only
says who holds it. An answer is information, as every note is: it starts
nothing, approves nothing and changes no ticket.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

__all__ = ["HOLD_SECONDS", "OPEN", "ended", "unread", "best_part", "keep", "for_lead", "pass_on", "settle", "overdue", "cards", "fit"]

HOLD_SECONDS = 3600
OPEN = ("queued", "delivered", "read", "held")          # the message states of a question nobody answered
MAX_PARTS, MAX_BODY = 8, 6000
_WORD = re.compile(r"[a-z0-9]{3,}")
_PATH = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.*-]+)+")
_COMMON = frozenset("the and for with from this that which what where when does has have are was were will can need needs its into not but you your our "
                    "ticket part issue pull request commit merged work ghost repository agents github com org".split())


def _words(text) -> set:
    return {w for w in _WORD.findall(str(text or "").lower()) if w not in _COMMON}


def fit(question: str, title: str, body: str) -> int:
    """How well a part fits a question: a file of the part named in it
    counts most, then a word of its title, then one of its text."""
    asked, named = _words(question), {p.strip("*/") for p in _PATH.findall(str(question or ""))}
    files = {p.strip("*/") for p in _PATH.findall(str(body or ""))}
    paths = sum(1 for p in named if p and any(p.startswith(f) or f.startswith(p) for f in files if f))
    return 10 * paths + 3 * len(asked & _words(title)) + len(asked & _words(body))


def ended(closed_at, snapshot) -> bool:
    """Has this work ended? Its session closed, or its state says done: a
    ticket closed on GitHub keeps its session open, lane `done` (2026-12-18:
    two questions from finished tickets went to the coordinator)."""
    return closed_at is not None or (snapshot or {}).get("lane") == "done"


def unread(to) -> bool:
    """Is no ghost on this work, so nothing there will read a question?
    `to`: the row _session_by_ref gives, with its closed_at and snapshot last."""
    return not (to[4] or {}).get("id") or ended(to[5], to[6])


def _parts(conn, tenant_id: str, session_id: str) -> list:
    """The parts of a split work, oldest first: (id, short_id, kind,
    opened_by, ghost, closed_at, title, the ticket text, its issue, snapshot)."""
    return conn.execute(
        "SELECT s.id, s.short_id, s.kind, s.opened_by, s.ghost, s.closed_at, w.title, "
        "(SELECT t.body FROM ticket_text t WHERE t.tenant_id = s.tenant_id AND t.session_id = s.id AND t.body IS NOT NULL ORDER BY t.created_at DESC LIMIT 1), "
        "(SELECT p.display FROM provider_ref p WHERE p.tenant_id = s.tenant_id AND p.entity_type = 'session' AND p.entity_id = s.id "
        "AND p.provider = 'github' AND p.native_kind = 'issue' ORDER BY p.created_at LIMIT 1), s.snapshot "
        "FROM card_edge e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
        "WHERE e.tenant_id = %s AND e.kind = 'part_of' AND e.other_session = %s AND e.removed_at IS NULL ORDER BY s.opened_at, s.short_id LIMIT %s",
        (tenant_id, session_id, MAX_PARTS)).fetchall()


def best_part(conn, tenant_id: str, session_id: str, sender_session: str, question: str):
    """The part of this work whose ghost gets the question: an open one a
    ghost is on, never the asker's own, the one that fits best (the
    earliest when several fit the same). None when no part has a ghost."""
    able = [p for p in _parts(conn, tenant_id, session_id) if p[0] != sender_session and (p[4] or {}).get("id") and not ended(p[5], p[9])]
    return max(able, key=lambda p: fit(question, p[6], p[7]))[:6] if able else None


def keep(conn, tenant_id: str, message_id: str, from_session: str, asked_session: str, holder: str, now: datetime) -> None:
    conn.execute("INSERT INTO ghost_ask (tenant_id, message_id, from_session, asked_session, holder, held_since, created_at) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING", (tenant_id, message_id, from_session, asked_session, holder, now, now))


_OPEN_ROWS = ("FROM ghost_ask a JOIN message m ON m.tenant_id = a.tenant_id AND m.id = a.message_id "
              "JOIN session f ON f.tenant_id = a.tenant_id AND f.id = a.from_session JOIN work fw ON fw.tenant_id = f.tenant_id AND fw.id = f.work_id "
              "JOIN session s ON s.tenant_id = a.tenant_id AND s.id = a.asked_session JOIN work sw ON sw.tenant_id = s.tenant_id AND sw.id = s.work_id "
              "WHERE a.tenant_id = %(t)s AND m.state = ANY(%(open)s) AND f.closed_at IS NULL AND coalesce(f.snapshot->>'lane', '') <> 'done' ")


def _issue(conn, tenant_id: str, session_id: str) -> str | None:
    row = conn.execute("SELECT display FROM provider_ref WHERE tenant_id = %s AND entity_type = 'session' AND entity_id = %s AND provider = 'github' "
                       "AND native_kind = 'issue' ORDER BY created_at LIMIT 1", (tenant_id, session_id)).fetchone()
    return row[0] if row else None


def _body(conn, tenant_id: str, session_id: str) -> str | None:
    row = conn.execute("SELECT body FROM ticket_text WHERE tenant_id = %s AND session_id = %s AND body IS NOT NULL ORDER BY created_at DESC LIMIT 1",
                       (tenant_id, session_id)).fetchone()
    return row[0][:MAX_BODY] if row else None


def _pulls(conn, tenant_id: str, session_id: str) -> list:
    """What became of the work's pull requests: [{pr, what}], oldest first."""
    return [{"pr": r[0], "what": r[1].split(".", 1)[1], "at": r[2].strftime("%Y-%m-%dT%H:%M:%SZ")} for r in conn.execute(
        "SELECT payload->>'pr', type, occurred_at FROM event WHERE tenant_id = %s AND session_id = %s AND type IN ('pr.opened', 'pr.merged', 'pr.closed') "
        "ORDER BY seq DESC LIMIT 6", (tenant_id, session_id)).fetchall()][::-1]


def _state(closed, snapshot) -> str:
    snapshot = snapshot or {}
    return ("closed" if closed is not None else str(snapshot.get("phrase") or snapshot.get("lane") or "not started"))[:200]


def for_lead(conn, tenant_id: str, limit: int) -> list:
    """The questions the lead holds, oldest first, each with what it needs to
    answer: the asker's ticket, the work it asked, and that work's parts
    with their state and pull requests. The words are data."""
    out = []
    for mid, text, at, from_id, from_short, from_title, asked_id, asked_short, asked_title, closed, snapshot in conn.execute(
            "SELECT a.message_id, m.text, a.created_at, f.id, f.short_id, fw.title, s.id, s.short_id, sw.title, s.closed_at, s.snapshot " + _OPEN_ROWS
            + "AND a.holder = 'lead' ORDER BY a.created_at LIMIT %(limit)s", {"t": tenant_id, "open": list(OPEN), "limit": limit}).fetchall():
        parts = [{"session": f"GS-{p[1]}", "issue": p[8], "title": p[6], "ghost": (p[4] or {}).get("id"), "state": _state(p[5], p[9]),
                  "asker": p[0] == from_id, "pulls": _pulls(conn, tenant_id, p[0])} for p in _parts(conn, tenant_id, asked_id)]
        out.append({"message_id": mid, "question": text, "asked_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "asker": {"session": f"GS-{from_short}", "issue": _issue(conn, tenant_id, from_id), "title": from_title, "ticket": _body(conn, tenant_id, from_id)},
                    "asked": {"session": f"GS-{asked_short}", "issue": _issue(conn, tenant_id, asked_id), "title": asked_title, "state": _state(closed, snapshot),
                              "ticket": _body(conn, tenant_id, asked_id), "pulls": _pulls(conn, tenant_id, asked_id)},
                    "parts": parts})
    return out


def pass_on(conn, tenant_id: str, message_id: str, now: datetime) -> tuple | None:
    """To the coordinator: (the asker's session, the work it asked), or None
    when the question is answered or the coordinator has it already."""
    row = conn.execute("UPDATE ghost_ask a SET holder = 'coordinator', held_since = %(now)s FROM message m WHERE a.tenant_id = %(t)s AND a.message_id = %(m)s "
                       "AND a.holder <> 'coordinator' AND m.tenant_id = a.tenant_id AND m.id = a.message_id AND m.state = ANY(%(open)s) "
                       "RETURNING a.from_session, a.asked_session", {"now": now, "t": tenant_id, "m": message_id, "open": list(OPEN)}).fetchone()
    return tuple(row) if row else None


def settle(conn, tenant_id: str, asker_session: str) -> list:
    """A person wrote to the ghost that asked: what the coordinator holds of
    its questions is answered. [(message id, the work it went to)]."""
    return conn.execute("UPDATE message m SET state = 'answered', updated_at = now() FROM ghost_ask a WHERE a.tenant_id = %s AND a.from_session = %s "
                        "AND a.holder = 'coordinator' AND m.tenant_id = a.tenant_id AND m.id = a.message_id AND m.state = ANY(%s) "
                        "RETURNING m.id, m.to_session", (tenant_id, asker_session, list(OPEN))).fetchall()


def overdue(conn, tenant_id: str, now: datetime) -> list:
    """The questions a ghost or the lead has held for HOLD_SECONDS unanswered."""
    return [r[0] for r in conn.execute("SELECT a.message_id " + _OPEN_ROWS + "AND a.holder <> 'coordinator' AND a.held_since <= %(before)s "
                                       "ORDER BY a.created_at LIMIT 20",
                                       {"t": tenant_id, "open": list(OPEN), "before": now - timedelta(seconds=HOLD_SECONDS)}).fetchall()]


def cards(conn, tenant_id: str) -> list:
    """The coordinator's open questions, oldest first: (message id, words,
    since, the asker's session id, short id, title and ghost, the asked
    work's short id and title)."""
    return conn.execute("SELECT a.message_id, m.text, a.held_since, f.id, f.short_id, fw.title, f.ghost, s.short_id, sw.title " + _OPEN_ROWS
                        + "AND a.holder = 'coordinator' ORDER BY a.created_at LIMIT 50", {"t": tenant_id, "open": list(OPEN)}).fetchall()
