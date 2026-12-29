"""An event the store can't write in time: set aside after TRIES tries, never lost, and no other session waits for it
(docs/sessions.md, "Set aside").

2026-12-24, from about 11:00 Pacific: one statement for one event of one tick passed the database's time limit. The whole batch
was answered 503, each run of the session step sent the same tick again, and no later tick was stored for hours. The store now
notes each event of the tick's whose statement was cancelled for time, and from its third try keeps it whole in `event_aside`
(migrations/127), answers `refused`, `set_aside_too_slow`, and goes on. The clock tries it again once an hour, and the shift
doctor says so while one waits (`events_aside`).

Only a statement that ran out of time leads here. What the store refuses (`conflict`, a word it doesn't know) is refused as
ever, before and after the wait: this is no way past a refusal.

Order. Most kinds are a session's story: what comes behind a waiting one in the same session waits with it, and goes in after it.
A kind of a CHAINED adapter says what is true now: it waits alone, a newer word on the same thing replaces it, and it never goes
in after one.

Functions over an open transaction that already is the company's (`as_tenant`); the store opens it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import NamedTuple

TRIES = 3                          # tries that ran out of time before an event is set aside
SLOW_A_BATCH = 2                   # so many in one batch, and the rest of it is not begun: the broker waits 30 s, one try is 15
AGAIN = timedelta(hours=1)         # between two tries of one that is set aside
MOST = 500                         # set aside at once for a company; past it the tick waits again, and the tick keeper says so
REASON = "set_aside_too_slow"
WAITS = ("tried", "aside")
LISTED = 20
REFUSED_SAID = timedelta(days=1)   # how long the doctor hears of one that was refused after its wait
_SAYS = re.compile(r"/(?:[0-9a-f]{64}|removed)\Z")
PERSONS = ("request.", "call.", "intake.")          # kinds that carry a person's words or ask a person


class Row(NamedTuple):
    adapter: str
    key: str
    digest: str
    place: int
    session: str
    about: str | None
    state: str
    tries: int
    last_at: datetime


def about(key: str) -> str:
    """What a key that names a state speaks of: the key without the fingerprint of what it says (`state/<session>`, a tracker's
    entry, a job), and all of the company's goals."""
    return "goals" if key.startswith("goals/") else _SAYS.sub("", key)


def of_a_person(event) -> bool:
    return event.actor.get("kind") == "person" or event.type.startswith(PERSONS)


def waiting(conn, tenant_id: str) -> list:
    """Every row that waits, in its place: nearly always none, never more than MOST and a few."""
    return [Row(*row) for row in conn.execute(
        "SELECT source_adapter, source_key, digest, place, session_id, about, state, tries, last_at FROM event_aside "
        "WHERE tenant_id = %s AND state IN ('tried', 'aside') ORDER BY place", (tenant_id,)).fetchall()]


def ahead(rows: list, event, key: str, says_now: bool, now: datetime) -> str | None:
    """Why this event is not tried now, or None. `tried`: one ahead of it in its session has its next try with the next batch;
    `aside`: one ahead is set aside, or this very one (or this state's key) had its try within the hour."""
    if says_now:
        return "aside" if any(r.adapter == event.adapter and r.key == key and r.state == "aside" and now - r.last_at < AGAIN for r in rows) else None
    own = next((r for r in rows if (r.adapter, r.key, r.digest) == (event.adapter, key, event.digest)), None)
    before = [r for r in rows if r.session == event.session_id and r.about is None and (own is None or r.place < own.place)]
    if before:
        return "tried" if any(r.state == "tried" for r in before) else "aside"
    return "aside" if own is not None and own.state == "aside" and own.tries and now - own.last_at < AGAIN else None


def note(conn, tenant_id: str, event, key: str, raw, now: datetime, expires_at: datetime, tried: bool, says_now: bool) -> Row | None:
    """One more try of this event that ran out of time (`tried`), or one that waits behind or beside another: its row, `tried`
    or `aside`. None when MOST wait already: its tick waits then."""
    from psycopg.types.json import Jsonb

    conn.execute("SELECT 1 FROM tenant WHERE id = %s FOR NO KEY UPDATE", (tenant_id,))
    row = conn.execute("SELECT state, tries FROM event_aside WHERE tenant_id = %s AND source_adapter = %s AND source_key = %s AND digest = %s",
                       (tenant_id, event.adapter, key, event.digest)).fetchone()
    was, tries = row if row is not None and row[0] in WAITS else (None, 0)
    tries += 1 if tried else 0
    state = "aside" if was == "aside" or not tried or tries >= TRIES else "tried"
    if state == "aside" and was != "aside" \
            and conn.execute("SELECT count(*) FROM event_aside WHERE tenant_id = %s AND state = 'aside'", (tenant_id,)).fetchone()[0] >= MOST:
        return None
    speaks_of = about(key) if says_now else None
    last_at = now
    if says_now and not tried and was is None:
        # Beside another of its key: that one's last try counts for it too.
        found = conn.execute("SELECT max(tries), max(last_at) FROM event_aside WHERE tenant_id = %s AND source_adapter = %s AND source_key = %s "
                             "AND state = 'aside'", (tenant_id, event.adapter, key)).fetchone()
        tries, last_at = found[0] or 0, found[1] or now
    kept = conn.execute(
        "INSERT INTO event_aside AS a (tenant_id, source_adapter, source_key, digest, session_id, type, about, person, occurred_at, event, state, tries, why, "
        "first_at, last_at, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (tenant_id, source_adapter, source_key, digest) DO UPDATE SET event = EXCLUDED.event, state = EXCLUDED.state, tries = EXCLUDED.tries, "
        "why = CASE WHEN %s THEN EXCLUDED.why ELSE a.why END, first_at = CASE WHEN a.state IN ('tried', 'aside') THEN a.first_at ELSE EXCLUDED.first_at END, "
        "last_at = CASE WHEN %s THEN EXCLUDED.last_at ELSE a.last_at END, expires_at = EXCLUDED.expires_at "
        "RETURNING source_adapter, source_key, digest, place, session_id, about, state, tries, last_at",
        (tenant_id, event.adapter, key, event.digest, event.session_id, event.type, speaks_of, of_a_person(event), event.occurred_at, Jsonb(raw), state, tries,
         "too_slow" if tried or says_now else "waits_its_turn", now, last_at, expires_at, tried, tried)).fetchone()
    if state == "aside" and says_now:
        _replaced(conn, tenant_id, event, speaks_of, event.digest)
    return Row(*kept)


def _replaced(conn, tenant_id: str, event, speaks_of: str, but: str) -> None:
    """The older words on the same thing that wait say what was."""
    conn.execute("UPDATE event_aside SET state = 'replaced', event = NULL WHERE tenant_id = %s AND source_adapter = %s AND session_id = %s AND about = %s "
                 "AND digest <> %s AND state IN ('tried', 'aside') AND occurred_at <= %s",
                 (tenant_id, event.adapter, event.session_id, speaks_of, but, event.occurred_at))


def stored(conn, tenant_id: str, event, key: str) -> bool:
    """Whether the log has this key: what is sent again is answered as ever, whatever waits in its session."""
    return conn.execute("SELECT 1 FROM event WHERE tenant_id = %s AND source_adapter = %s AND source_key = %s", (tenant_id, event.adapter, key)).fetchone() is not None


def ends(rows: list, event, key: str, says_now: bool) -> bool:
    """Whether a wait ends once this event is in the log: its own, or an older word's on the same thing."""
    return any((r.adapter, r.key, r.digest) == (event.adapter, key, event.digest) or says_now and r.adapter == event.adapter and r.about == about(key) for r in rows)


def passed(conn, tenant_id: str, event, key: str, says_now: bool) -> None:
    """The store has this event now; what waited with an older word on the same thing says what was."""
    conn.execute("UPDATE event_aside SET state = 'stored', event = NULL WHERE tenant_id = %s AND source_adapter = %s AND source_key = %s AND digest = %s "
                 "AND state IN ('tried', 'aside')", (tenant_id, event.adapter, key, event.digest))
    if says_now:
        _replaced(conn, tenant_id, event, about(key), "")


def lapse(conn, tenant_id: str, now: datetime) -> int:
    """Past its class's days its words go, as they would from the log."""
    return conn.execute("UPDATE event_aside SET state = 'lapsed', event = NULL WHERE tenant_id = %s AND state IN ('tried', 'aside', 'refused') "
                        "AND expires_at <= %s", (tenant_id, now)).rowcount


def due(rows: list, tried: set, now: datetime) -> Row | None:
    """The next one to try: the first of its session's story, or a state, not tried within the hour, and not in this pass already."""
    held = set()
    for row in rows:
        if row.about is None and row.session in held:
            continue
        if (row.tries == 0 or now - row.last_at >= AGAIN) and row.place not in tried:
            return row
        if row.about is None:
            held.add(row.session)
    return None


def words(conn, tenant_id: str, row: Row) -> dict | None:
    found = conn.execute("SELECT event FROM event_aside WHERE tenant_id = %s AND source_adapter = %s AND source_key = %s AND digest = %s "
                         "AND state IN ('tried', 'aside')", (tenant_id, row.adapter, row.key, row.digest)).fetchone()
    return found[0] if found else None


def refused(conn, tenant_id: str, row: Row, why: str, now: datetime) -> None:
    """Tried again, and the store refuses it, as it would have without the wait: it waits no more, and nothing behind it either.
    Its words stay until its days are over, for whoever the doctor sends."""
    conn.execute("UPDATE event_aside SET state = 'refused', why = %s, last_at = %s WHERE tenant_id = %s AND source_adapter = %s AND source_key = %s "
                 "AND digest = %s AND state IN ('tried', 'aside')", (why[:80] or "refused", now, tenant_id, row.adapter, row.key, row.digest))


def read(conn, tenant_id: str, iso, now: datetime) -> dict:
    """What waits, and what was refused after its wait since yesterday, for the shift doctor: how many, since when, how many of a
    person's, and the oldest by kind and source. Never an event's words or its key."""
    of = "FROM event_aside WHERE tenant_id = %s AND (state = 'aside' OR state = 'refused' AND last_at > %s)"
    values = (tenant_id, now - REFUSED_SAID)
    count, gone, persons, oldest = conn.execute("SELECT count(*) FILTER (WHERE state = 'aside'), count(*) FILTER (WHERE state = 'refused'), "
                                                f"count(*) FILTER (WHERE person), min(first_at) {of}", values).fetchone()
    rows = conn.execute(f"SELECT type, source_adapter, why, count(*), max(tries), min(first_at) {of} GROUP BY 1, 2, 3 ORDER BY 6, 1, 2, 3 LIMIT {LISTED}",
                        values).fetchall()
    return {"schema": 1, "waiting": count, "refused": gone, "persons": persons, "since": iso(oldest) if oldest else None,
            "items": [{"type": r[0], "adapter": r[1], "why": r[2], "count": r[3], "tries": r[4], "since": iso(r[5])} for r in rows]}
