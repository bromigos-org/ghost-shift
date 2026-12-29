"""What a run may read of earlier runs, and who may read it (docs/sessions.md,
"What a run may read of earlier runs"; migration 121).

Three words about one attempt of one run, `may_read`, `readable` and
`read_lines`, and one rule: an earlier run's lines and a power (a site
sign-in, a lab login, a protected file the lead opened) never meet, on an
attempt or on its ticket. This module is the only place that writes the words,
and it checks the rule at each of the four places where the two could meet:
a grant is made (`open_attempt`), a power is asked for later (`power`), lines
are read (`read`), and a note or an answer is delivered (`deliver`).

Everything here is inside the caller's transaction, as the company. The
ticket's row is locked first, then the attempts' in one order, so two of these
at the same moment go one after the other. What is not known is a no: an
attempt with no row may read nothing and is shown to nobody. Whether lines are
in it, its ticket's row says, because lines come to an attempt only through
here, and each time the ticket is marked too.

Standard library only.
"""

from __future__ import annotations

import re
from datetime import datetime

REPO_RE = re.compile(r"[a-z0-9._-]{1,100}")
POWERS = ("site", "lab", "file")
# What the trusted ticket job says of an attempt. Each must be exactly true; one that is missing or anything else is a no.
FACTS = ("author", "private", "open", "never_lab", "clear_of_judge")
# Why a word was not given, or was cleared: the first reason, the only words kept.
NOT_GIVEN = {"author": "not_an_author", "private": "public", "open": "owners_only", "never_lab": "lab", "clear_of_judge": "judge"}
CLEARED = ("power", "person", "terminal", "other_run", "lab_read", "outside", "gap", "read_lines", "poisoned")
READABLE_ONLY = ("read_lines", "other_ticket")
MAX_TOOK_UP = 20

_COLUMNS = "run, attempt, session_id, repo, ticket, may_read, readable, read_lines, power"


def attempt_of(value) -> tuple | None:
    """(run, attempt) of `50959129066.1`, or None."""
    found = re.fullmatch(r"([1-9][0-9]{0,17})\.([1-9][0-9]{0,2})", value) if isinstance(value, str) else None
    return (int(found.group(1)), int(found.group(2))) if found else None


def _row(row) -> dict:
    return dict(zip(("run", "attempt", "session_id", "repo", "ticket", "may_read", "readable", "read_lines", "power"), row))


def _ticket(conn, tenant_id: str, repo: str, ticket: int) -> dict:
    """The ticket's row, made when there is none, and locked."""
    conn.execute("INSERT INTO run_words_ticket (tenant_id, repo, ticket) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (tenant_id, repo, ticket))
    row = conn.execute("SELECT read_lines, power FROM run_words_ticket WHERE tenant_id = %s AND repo = %s AND ticket = %s FOR UPDATE",
                       (tenant_id, repo, ticket)).fetchone()
    return {"read_lines": row[0], "power": row[1]}


def _attempts(conn, tenant_id: str, wanted) -> dict:
    """{(run, attempt): row} of those there are, locked in one order."""
    out = {}
    for run, attempt in sorted(set(wanted)):
        row = conn.execute(f"SELECT {_COLUMNS} FROM run_words WHERE tenant_id = %s AND run = %s AND attempt = %s FOR UPDATE",
                           (tenant_id, run, attempt)).fetchone()
        if row is not None:
            out[(run, attempt)] = _row(row)
    return out


def _where(conn, tenant_id: str, who: tuple) -> tuple | None:
    """The attempt's (repo, ticket), which never change, read without a lock."""
    return conn.execute("SELECT repo, ticket FROM run_words WHERE tenant_id = %s AND run = %s AND attempt = %s", (tenant_id, *who)).fetchone()


def _words(row: dict) -> dict:
    return {name: row[name] for name in ("may_read", "readable", "read_lines", "power")}


def _change(conn, tenant_id: str, who: tuple, now: datetime, may_read: str = "", readable: str = "", read_lines: bool = False, power: bool = False) -> None:
    """Clear words (each with its reason, the first one stays) and set the
    other two. Nothing here ever gives a word back."""
    conn.execute("UPDATE run_words SET may_read = may_read AND %s, may_read_closed = COALESCE(may_read_closed, NULLIF(%s, '')), "
                 "readable = readable AND %s, readable_closed = COALESCE(readable_closed, NULLIF(%s, '')), "
                 "read_lines = read_lines OR %s, power = power OR %s, changed_at = %s WHERE tenant_id = %s AND run = %s AND attempt = %s",
                 (not may_read, may_read, not readable, readable, read_lines, power, now, tenant_id, *who))


def open_attempt(conn, tenant_id: str, who: tuple, session_id: str, repo: str, ticket: int, facts: dict, powers, took_up, now: datetime) -> dict:
    """An attempt's words, when its grant is made: {may_read, readable,
    read_lines, power, why it is not readable}. `power` says whether the grant may carry the powers it
    asked for (`powers`): it may not when lines are in this attempt or were
    ever read on its ticket. `took_up`: the attempts of this ticket whose
    handoff note, session, saved work or unreviewed commits it starts from;
    [] for a clean start, None when that is not known. Asked again, the same
    answer: words are given once."""
    held = _ticket(conn, tenant_id, repo, ticket)
    before = _attempts(conn, tenant_id, [who, *(took_up or [])])
    if who in before:
        return _words(before[who])
    earlier = [before.get(one) for one in took_up or []]
    if any(one is not None and (one["repo"], one["ticket"]) != (repo, ticket) for one in earlier):
        raise ValueError("took up another ticket's attempt")
    # One with no row (from before the words, or the store was away) has lines when its ticket does.
    lines = held["read_lines"] if took_up is None else any(held["read_lines"] if one is None else one["read_lines"] for one in earlier)
    power = bool(powers) and not lines and not held["read_lines"]
    why = next((NOT_GIVEN[name] for name in FACTS if facts.get(name) is not True), "")
    if not why and power:
        why = "power"
    may_read = why or ("" if took_up is not None and all(one and one["may_read"] for one in earlier) else "took_up")
    readable = why or ("" if took_up is not None and all(one and one["readable"] for one in earlier) else "took_up")
    if not may_read and held["power"]:
        may_read = "power"          # the ticket had one: lines can't be read on it
    conn.execute("INSERT INTO run_words (tenant_id, run, attempt, session_id, repo, ticket, may_read, readable, read_lines, power, may_read_closed, "
                 "readable_closed, opened_at, changed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (tenant_id, *who, session_id, repo, ticket, not may_read, not readable, lines, power, may_read or None, readable or None, now, now))
    if lines or power:
        conn.execute("UPDATE run_words_ticket SET read_lines = read_lines OR %s, power = power OR %s WHERE tenant_id = %s AND repo = %s AND ticket = %s",
                     (lines, power, tenant_id, repo, ticket))
    return {"may_read": not may_read, "readable": not readable, "read_lines": lines, "power": power, **({"why": readable} if readable else {})}


def power(conn, tenant_id: str, who: tuple, now: datetime) -> bool:
    """A power asked for after the grant: may it be given? Then both words
    are cleared before it is."""
    at = _where(conn, tenant_id, who)
    if at is None:
        return False
    held = _ticket(conn, tenant_id, *at)
    row = _attempts(conn, tenant_id, [who])[who]
    if held["read_lines"] or row["read_lines"]:
        return False
    _change(conn, tenant_id, who, now, may_read="power", readable="power", power=True)
    conn.execute("UPDATE run_words_ticket SET power = true WHERE tenant_id = %s AND repo = %s AND ticket = %s", (tenant_id, *at))
    return True


def ticket_may_have_power(conn, tenant_id: str, repo: str, ticket: int) -> bool:
    """May the lead be offered to open a file on this ticket?"""
    row = conn.execute("SELECT read_lines FROM run_words_ticket WHERE tenant_id = %s AND repo = %s AND ticket = %s", (tenant_id, repo, ticket)).fetchone()
    return row is None or not row[0]


def close(conn, tenant_id: str, who: tuple, why: str, now: datetime) -> bool:
    """Clear an attempt's words before `why` reaches it. False when it has
    no row: there is nothing to clear, and it had neither."""
    if why not in CLEARED + READABLE_ONLY:
        raise ValueError(f"not a reason: {why!r}")
    if who not in _attempts(conn, tenant_id, [who]):
        return False
    _change(conn, tenant_id, who, now, may_read="" if why in READABLE_ONLY else why, readable=why)
    return True


def read(conn, tenant_id: str, who: tuple, whose: tuple, now: datetime) -> bool:
    """May `who` be given the lines of `whose`? Then `read_lines` is set and
    its own `readable` cleared before they are released."""
    at = _where(conn, tenant_id, who)
    if at is None or who == whose:
        return False
    held = _ticket(conn, tenant_id, *at)
    rows = _attempts(conn, tenant_id, [who, whose])
    mine, other = rows[who], rows.get(whose)
    if other is None or not other["readable"] or other["repo"] != mine["repo"] or not mine["may_read"] or mine["power"] or held["power"]:
        return False
    _lines_reach(conn, tenant_id, who, at, now)
    return True


def _lines_reach(conn, tenant_id: str, who: tuple, at: tuple, now: datetime, may_read: str = "") -> None:
    _change(conn, tenant_id, who, now, may_read=may_read, readable="read_lines", read_lines=True)
    conn.execute("UPDATE run_words_ticket SET read_lines = true WHERE tenant_id = %s AND repo = %s AND ticket = %s", (tenant_id, *at))


def _of_session(conn, tenant_id: str, session_id: str | None) -> list:
    """The tickets this session's attempts were opened for (one, as a session
    is its ticket's), read without a lock. []: none of them ever was, so no
    lines can have come to it."""
    return conn.execute("SELECT DISTINCT repo, ticket FROM run_words WHERE tenant_id = %s AND session_id = %s ORDER BY repo, ticket", (tenant_id, session_id)).fetchall()


def deliver(conn, tenant_id: str, writer: tuple, writer_session: str | None, reader: tuple, now: datetime) -> bool:
    """May a note or an answer that the attempt `writer` wrote reach `reader`?
    `reader`'s words are cleared as the writer's allow before it does. A
    writer with no row has lines when one of its session's tickets does
    (`_of_session`); with no session known either, it counts as one that
    has. A person's words, and VECTOR's, are not a run's: `close` is for
    those."""
    if writer == reader:
        return True
    at, wrote_at = _where(conn, tenant_id, reader), _where(conn, tenant_id, writer)
    theirs = [wrote_at] if wrote_at else _of_session(conn, tenant_id, writer_session)
    held = {one: _ticket(conn, tenant_id, *one) for one in sorted({one for one in (at, *theirs) if one})}
    rows = _attempts(conn, tenant_id, [reader, writer])
    mine, other = rows.get(reader), rows.get(writer)
    lines = other["read_lines"] if other else any(held[one]["read_lines"] for one in theirs) if writer_session else True
    if mine is None:
        return not lines            # it may hold a power nobody wrote down
    if lines:
        if mine["power"] or held[at]["power"]:
            return False
        _lines_reach(conn, tenant_id, reader, at, now, may_read="other_run")
        return True
    same = other is not None and other["readable"] and other["repo"] == mine["repo"]
    _change(conn, tenant_id, reader, now, may_read="" if same else "other_run", readable="other_run")
    return True


def arriving(conn, tenant_id: str, who: tuple, person: bool, notes: list, now: datetime) -> tuple:
    """What an inbox answer brings to the attempt `who`, before it is given:
    (the ids of the notes it may not have, the words cleared). `person`: an
    answer of a person's own words is in it. `notes`: (id, the sender's kind,
    the attempt that wrote it or None, the session it wrote from) each."""
    writers = {wrote: session for _id, kind, wrote, session in notes if kind == "ghost" and wrote}
    # Every lock of this answer at once, in the module's order.
    at = {_where(conn, tenant_id, who)}
    for wrote, session in writers.items():
        at.update([_where(conn, tenant_id, wrote)] if _where(conn, tenant_id, wrote) else _of_session(conn, tenant_id, session))
    for one in sorted(at - {None}):
        _ticket(conn, tenant_id, *one)
    _attempts(conn, tenant_id, [who, *writers])
    before, refused = _state(conn, tenant_id, who), []
    said = person
    for note_id, kind, wrote, session in notes:
        if kind != "ghost":
            said = True             # a person's, or VECTOR's, who passes a person's on
        elif wrote is None:
            close(conn, tenant_id, who, "other_run", now)       # queued before the words, when no run could have read lines
        elif not deliver(conn, tenant_id, wrote, session, who, now):
            refused.append(note_id)
    if said:
        close(conn, tenant_id, who, "person", now)
    return refused, _cleared(before, _state(conn, tenant_id, who))


def _state(conn, tenant_id: str, who: tuple) -> tuple | None:
    return conn.execute("SELECT may_read, readable FROM run_words WHERE tenant_id = %s AND run = %s AND attempt = %s", (tenant_id, *who)).fetchone()


def _cleared(before: tuple | None, after: tuple | None) -> list:
    return [name for name, was, is_ in zip(("may_read", "readable"), before or (), after or ()) if was and not is_]


def check(data) -> tuple | None:
    """The broker's request, checked: ("open", repo, ticket, facts, powers,
    took_up), ("close", why) or ("power",); None for anything else."""
    if not isinstance(data, dict) or data.get("schema") != 1 or isinstance(data["schema"], bool) or len(data) != 2:
        return None
    if data.get("power") is True:
        return ("power",)
    if isinstance(data.get("close"), str) and data["close"] in CLEARED + READABLE_ONLY and data["close"] not in ("power", "read_lines"):
        return "close", data["close"]
    made = data.get("open")
    if not isinstance(made, dict) or set(made) != {"repo", "ticket", "facts", "powers", "took_up"}:
        return None
    facts, powers, took_up = made["facts"], made["powers"], made["took_up"]
    if (not isinstance(made["repo"], str) or not REPO_RE.fullmatch(made["repo"].lower()) or not isinstance(made["ticket"], int)
            or isinstance(made["ticket"], bool) or not 0 < made["ticket"] < 2 ** 31 or not isinstance(facts, dict) or set(facts) - set(FACTS)
            or not isinstance(powers, list) or any(one not in POWERS for one in powers)
            or not (took_up is None or isinstance(took_up, list) and len(took_up) <= MAX_TOOK_UP)):
        return None
    earlier = None if took_up is None else [attempt_of(one) for one in took_up]
    if earlier is not None and None in earlier:
        return None
    return "open", made["repo"].lower(), made["ticket"], facts, powers, earlier
