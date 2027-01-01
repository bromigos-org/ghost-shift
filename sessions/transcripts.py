"""A session's live transcript, the store's side (docs/sessions.md,
"Transcripts"): the lines a ghost's run sends through the account broker,
checked, scrubbed again, numbered and kept; read as pages or followed live.

The run's lines arrive on the writers' port from the `ghost` writer (the
broker, for one run's session grant: `POST /v1/ghost/transcript`), for the
grant's own session only. The store writes lines of its own too (part two
and later: a note arriving, a reply, an order, the wheel), through `add`.

Imported by sessions.py; standard library and psycopg only.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone

from agentlib import scrub

# What a run may send (the store's own kinds are added with `add`).
RUN_KINDS = ("say", "run", "output", "edit", "read", "tool", "system", "trimmed")
# What a person's own ghost session sends for itself (`POST /v1/t/{t}/own/transcript`): a run's kinds, and
# `note` for what the person typed, so the session can be continued on another of their computers.
OWN_KINDS = ("note", "say", "run", "output", "edit", "read", "tool", "system")
STORE_KINDS = ("note", "reply", "order", "wheel", "system", "trimmed", "output")
MAX_LINES = 200                       # per batch
MAX_TEXT = 8000                       # per line, characters
MAX_SESSION_BYTES = 8 * 1024 * 1024   # per session, of text kept
LIVE_SECONDS = 120                    # a run that said something this recently is live
DEFAULT_DAYS = 30                     # kept this long unless the tenant says otherwise (`retention.transcript_days`)
NOTIFY_CHANNEL = "ses_transcript"

_RUN_RE = re.compile(r"[0-9]{1,15}\.[0-9]{1,4}")
_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
_TOOL_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_REF_RE = re.compile(r"t[0-9]{1,7}")
_LINE_KEYS = {"k", "at", "kind", "text", "tool", "path", "ref", "cut", "error", "end"}

TRIMMED_WORDS = ("The transcript stops here: this session reached its limit of {mb} MB of text, so nothing more of it is kept. "
                 "The run goes on; its receipt and pull request say what it did.")


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_batch(data, kinds: tuple = RUN_KINDS) -> tuple[str, list] | None:
    """(run, lines) from a run's batch `{"run", "lines"}`, every line held
    to its shape and scrubbed; None when it is not one. `kinds`: the line
    kinds this sender may use."""
    if not isinstance(data, dict) or set(data) != {"run", "lines"} or not isinstance(data["run"], str) or not _RUN_RE.fullmatch(data["run"]):
        return None
    lines = data["lines"]
    if not isinstance(lines, list) or not 1 <= len(lines) <= MAX_LINES:
        return None
    out, seen = [], set()
    for line in lines:
        if not isinstance(line, dict) or set(line) - _LINE_KEYS:
            return None
        k, at, kind = line.get("k"), line.get("at"), line.get("kind")
        if not _whole(k) or not 1 <= k <= 10 ** 9 or k in seen or not isinstance(at, str) or not _TIME_RE.fullmatch(at) or kind not in kinds:
            return None
        seen.add(k)
        text = line.get("text")
        if text is not None and (not isinstance(text, str) or len(text) > MAX_TEXT):
            return None
        tool, path, ref, cut, error, end = (line.get(name) for name in ("tool", "path", "ref", "cut", "error", "end"))
        if tool is not None and not (isinstance(tool, str) and _TOOL_RE.fullmatch(tool)):
            return None
        if path is not None and not (isinstance(path, str) and 1 <= len(path) <= 300):
            return None
        if ref is not None and not (isinstance(ref, str) and _REF_RE.fullmatch(ref)):
            return None
        if cut is not None and not (_whole(cut) and 0 <= cut <= 10 ** 9):
            return None
        if any(flag is not None and not isinstance(flag, bool) for flag in (error, end)):
            return None
        out.append({"k": k, "at": at, "kind": kind, "text": scrub.clean(text)[:MAX_TEXT] if text is not None else None, "tool": tool,
                    "path": " ".join(scrub.clean(path).split())[:300] or None if path is not None else None, "ref": ref, "cut": cut,
                    "error": error, "end": bool(end)})
    return data["run"], out


def _state(conn, tenant_id: str, session_id: str):
    conn.execute("INSERT INTO transcript_state (tenant_id, session_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (tenant_id, session_id))
    return conn.execute("SELECT last_n, bytes, trimmed_at FROM transcript_state WHERE tenant_id = %s AND session_id = %s FOR UPDATE",
                        (tenant_id, session_id)).fetchone()


def _insert(conn, tenant_id: str, session_id: str, n: int, key: str, run, at, line: dict) -> int:
    text = line.get("text")
    size = len(text.encode("utf-8")) if text else 0
    conn.execute("INSERT INTO transcript_line (tenant_id, session_id, n, key, run, at, kind, tool, path, ref, cut, error, text, bytes) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (tenant_id, session_id, n, key, run, at, line["kind"], line.get("tool"), line.get("path"), line.get("ref"), line.get("cut"),
                  line.get("error"), text, size))
    return size


def _trim(conn, tenant_id: str, session_id: str, n: int, now: datetime) -> None:
    words = TRIMMED_WORDS.format(mb=MAX_SESSION_BYTES // (1024 * 1024))
    _insert(conn, tenant_id, session_id, n, "trimmed", None, now, {"kind": "trimmed", "text": words})
    conn.execute("UPDATE transcript_state SET trimmed_at = %s WHERE tenant_id = %s AND session_id = %s", (now, tenant_id, session_id))


def append(conn, tenant_id: str, session_id: str, run: str, lines: list, now: datetime) -> dict:
    """A run's batch, inside the caller's transaction (the tenant set): each
    line once by its key, numbered on; past the session's limit, one
    `trimmed` line and nothing more. Returns the answer's fields."""
    last_n, size, trimmed_at = _state(conn, tenant_id, session_id)
    kept = duplicate = 0
    ended = False
    if trimmed_at is None:
        for line in lines:
            key = f"{run}/{line['k']}"
            if conn.execute("SELECT 1 FROM transcript_line WHERE tenant_id = %s AND session_id = %s AND key = %s", (tenant_id, session_id, key)).fetchone():
                duplicate += 1
                continue
            text = line.get("text")
            if size + (len(text.encode("utf-8")) if text else 0) > MAX_SESSION_BYTES:
                last_n += 1
                _trim(conn, tenant_id, session_id, last_n, now)
                trimmed_at = now
                break
            last_n += 1
            size += _insert(conn, tenant_id, session_id, last_n, key, run, datetime.fromisoformat(line["at"].replace("Z", "+00:00")), line)
            kept += 1
            ended = ended or (line["kind"] == "system" and line.get("end"))
    conn.execute("UPDATE transcript_state SET last_n = %s, bytes = %s, last_at = %s, live_run = %s WHERE tenant_id = %s AND session_id = %s",
                 (last_n, size, now, None if ended else run, tenant_id, session_id))
    if kept or trimmed_at == now:
        conn.execute("SELECT pg_notify(%s, %s)", (NOTIFY_CHANNEL, f"{tenant_id}:{session_id}:{last_n}"))
    return {"status": "trimmed" if trimmed_at is not None else "kept", "kept": kept, "duplicate": duplicate, "last_n": last_n}


def add(conn, tenant_id: str, session_id: str, key: str, kind: str, text: str, now: datetime, run: str | None = None,
        tool: str | None = None) -> int | None:
    """One line the store writes itself (a note arriving, a reply, an order,
    the wheel, and the wheel's terminal output as `output` lines of tool
    `terminal`), once by its key; None when it was there already or the
    session's transcript is full."""
    if kind not in STORE_KINDS:
        raise ValueError(kind)
    last_n, size, trimmed_at = _state(conn, tenant_id, session_id)
    if trimmed_at is not None or conn.execute("SELECT 1 FROM transcript_line WHERE tenant_id = %s AND session_id = %s AND key = %s",
                                              (tenant_id, session_id, key)).fetchone():
        return None
    text = scrub.clean(text)[:MAX_TEXT]
    if size + len(text.encode("utf-8")) > MAX_SESSION_BYTES:
        _trim(conn, tenant_id, session_id, last_n + 1, now)
        conn.execute("UPDATE transcript_state SET last_n = %s WHERE tenant_id = %s AND session_id = %s", (last_n + 1, tenant_id, session_id))
        return None
    size += _insert(conn, tenant_id, session_id, last_n + 1, key, run, now, {"kind": kind, "text": text, "tool": tool})
    conn.execute("UPDATE transcript_state SET last_n = %s, bytes = %s WHERE tenant_id = %s AND session_id = %s", (last_n + 1, size, tenant_id, session_id))
    conn.execute("SELECT pg_notify(%s, %s)", (NOTIFY_CHANNEL, f"{tenant_id}:{session_id}:{last_n + 1}"))
    return last_n + 1


def _iso(moment) -> str | None:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def state_of(conn, tenant_id: str, session_id: str, now: datetime, days: int) -> dict:
    row = conn.execute("SELECT last_n, bytes, trimmed_at, last_at, live_run FROM transcript_state WHERE tenant_id = %s AND session_id = %s",
                       (tenant_id, session_id)).fetchone()
    last_n, size, trimmed_at, last_at, live_run = row or (0, 0, None, None, None)
    live = bool(live_run and last_at and last_at > now - timedelta(seconds=LIVE_SECONDS))
    if trimmed_at is not None:
        say = TRIMMED_WORDS.format(mb=MAX_SESSION_BYTES // (1024 * 1024))
    elif live:
        say = "Live from the ghost's run."
    elif last_n:
        say = "The ghost is not running now. This is what its runs did."
    else:
        say = "Nothing yet: the transcript starts when a ghost's run starts."
    return {"lines": last_n, "bytes": size, "max_bytes": MAX_SESSION_BYTES, "trimmed": trimmed_at is not None, "live": live,
            "live_run": live_run if live else None, "last_at": _iso(last_at), "kept_days": days, "say": say}


def line_view(row, body: bool) -> dict:
    """A kept line as a reader sees it. `body`: owners and members; a viewer
    gets what happened and when, never the words or the path."""
    n, run, at, kind, tool, path, ref, cut, error, text, expired = row
    out = {"n": n, "at": _iso(at), "run": run, "kind": "expired" if expired else kind, "tool": tool, "ref": ref,
           "path": path if body and not expired else None, "text": text if body and not expired else None}
    if cut:
        out["cut"] = cut
    if error:
        out["error"] = True
    return out


def page(conn, tenant_id: str, session_id: str, after: int, limit: int, body: bool) -> list:
    rows = conn.execute("SELECT n, run, at, kind, tool, path, ref, cut, error, text, expired FROM transcript_line "
                        "WHERE tenant_id = %s AND session_id = %s AND n > %s ORDER BY n LIMIT %s", (tenant_id, session_id, after, limit)).fetchall()
    return [line_view(row, body) for row in rows]


def expire(conn, tenant_id: str, now: datetime, days: int) -> int:
    """Empty the words of lines older than the tenant's keep time."""
    return conn.execute("UPDATE transcript_line SET text = NULL, path = NULL, expired = true WHERE tenant_id = %s AND NOT expired AND at < %s",
                        (tenant_id, now - timedelta(days=days))).rowcount


# -- searching what runs said (docs/sessions.md, "Searching transcripts") -----

# How a search runs, both measured on a million lines (2026-12-27). No parallel workers: a container has 64 MB of shared memory for them,
# and six searches of a common word at once ran out of it, an error and no answer. And room to remember each matching line of a common
# word: with the usual 4 MB Postgres remembers only pages past 75,000 of them and parses every line there again (over 60 s, not 1).
SEARCH_SETTINGS = {"jit": "off", "max_parallel_workers_per_gather": "0", "work_mem": "16MB"}
SEARCH_INDEX = "transcript_line_terms_idx"
SEARCH_MIGRATION = 133         # its number: since then the search waits for its index
INDEX_BUSY = 2                 # a moment is quiet with at most this many of the store's other statements at work
INDEX_LOOKS = 15               # looks at that, a second apart; most of them must be quiet
INDEX_AT_LATEST = timedelta(hours=6)     # after its migration the index is made in a busy hour too
SEARCH_WORDS = 6               # the first six words of a search, like the pages' search
SEARCH_SESSIONS = 20           # sessions in one answer, at most
SEARCH_HITS = 3                # matching lines shown per session
SEARCH_SCAN = 2000             # matching lines read at most, the newest first
SEARCH_SNIPPET = 240           # characters of a line around the first word found
SEARCH_STATEMENT_MS = 5000     # the search's own limit; past it the answer says `timed_out`, never a silent empty list
GHOST_KINDS = ("fleet_task", "schedule", "review")   # a ghost or VECTOR finds the fleet's own runs, never a person's session


def search_words(q) -> list:
    """The words searched for: lower case, each once, the first SEARCH_WORDS."""
    out = []
    for word in (q or "").lower().split():
        if word not in out:
            out.append(word)
    return out[:SEARCH_WORDS]


def who_reads(role, sub) -> tuple | None:
    """The conditions on the session (`s`) under which `role` finds a transcript's words, with their values; None when it
    finds none. The same reach as reading a transcript (docs/sessions.md, "Transcripts"): owners and members, a person's own
    interactive session only its opener, an owners-only session owners alone; a viewer and anyone else none. A ghost (or
    VECTOR) finds the fleet's own runs (GHOST_KINDS) that are not owners-only."""
    if role in ("owner", "member"):
        where = ["(s.kind <> 'interactive' OR s.opened_by IS NULL OR s.opened_by = %s)"]
        values = [sub or ""]
        if role != "owner":
            where.append("s.audience <> 'owners'")
        return where, values
    if role == "ghost":
        return ["s.kind = ANY(%s)", "s.audience <> 'owners'"], [list(GHOST_KINDS)]
    return None


def _snippet(text: str, word: str) -> str:
    flat = " ".join((text or "").split())
    at = flat.lower().find(word)
    start = max(0, at - SEARCH_SNIPPET // 3) if at >= 0 else 0
    piece = flat[start:start + SEARCH_SNIPPET]
    return ("…" if start else "") + piece + ("…" if start + SEARCH_SNIPPET < len(flat) else "")


def _set(conn, settings) -> None:
    for name, value in settings:
        conn.execute("SELECT set_config(%s, %s, true)", (name, value))


def index_ready(conn) -> bool:
    return bool(conn.execute("SELECT (SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(%s))", (SEARCH_INDEX,)).fetchone()[0])


def index_missing_since(conn):
    """Since when the search waits for its index: when its migration was applied; None once the index is there. As the owner."""
    if index_ready(conn):
        return None
    row = conn.execute("SELECT applied_at FROM schema_migrations WHERE version = %s", (SEARCH_MIGRATION,)).fetchone()
    return row[0] if row else None


def quiet(conn, looks: int = INDEX_LOOKS, pause: float = 1.0, wait=time.sleep) -> bool:
    """No more than INDEX_BUSY of the store's other statements at work in most of `looks` looks, a `pause` apart."""
    seen = []
    for look in range(looks):
        if look:
            wait(pause)
        seen.append(conn.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND state = 'active' "
                                 "AND pid <> pg_backend_pid()").fetchone()[0])
    return sorted(seen)[len(seen) // 2] <= INDEX_BUSY


def make_index(connect, log, now: datetime | None = None, is_quiet=quiet) -> bool:
    """The search's index, made once beside the running store, as the owner; True when it is there. CONCURRENTLY, so no
    writer waits. It waits for a quiet moment (False: ask again), but not past INDEX_AT_LATEST after its migration. One store
    at a time makes it. When the store goes away Postgres ends the build within seconds, so it never stands in the way of the
    next start's migrations; what a cut-off build leaves is INVALID, serves nothing, and is dropped and made again here."""
    conn = connect()
    try:
        since = index_missing_since(conn)
        if since is None:
            return index_ready(conn)
        if (now or datetime.now(timezone.utc)) - since < INDEX_AT_LATEST and not is_quiet(conn):
            return False
        if not conn.execute("SELECT pg_try_advisory_lock(7461523)").fetchone()[0]:
            return False
        if index_ready(conn):            # another store made it between the look and the lock
            return True
        conn.execute("SET statement_timeout = 0")
        conn.execute("SET client_connection_check_interval = '5s'")
        started = time.monotonic()
        conn.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {SEARCH_INDEX}")
        conn.execute(f"CREATE INDEX CONCURRENTLY {SEARCH_INDEX} ON transcript_line USING gin (to_tsvector('pg_catalog.simple', "
                     "transcript_search_terms(coalesce(text, '') || ' ' || coalesce(path, '')))) WHERE NOT expired")
        conn.execute("ANALYZE transcript_line")
        log(event="transcript_search", result="index_made", seconds=round(time.monotonic() - started))
        return True
    finally:
        conn.close()                     # and with it the lock


def search(conn, tenant_id: str, q: str, role, sub, limit: int = SEARCH_SESSIONS) -> dict:
    """The sessions whose kept transcript lines hold every word of `q` in one line (its words or its path), the most matching
    lines first, then the latest; each with its newest matching lines. Lines whose words the clock emptied are never found.
    `searched`: `all`, `none` (nothing to search, or a reader who finds no words) or `timed_out` (the search ran past
    SEARCH_STATEMENT_MS, or its index is still being made: the sessions found are none, and the answer says so). Run it in a transaction of its own."""
    import psycopg

    words = search_words(q)
    reach = who_reads(role, sub)
    if not words or reach is None:
        return {"sessions": [], "searched": "none"}
    where, values = reach
    if not index_ready(conn):            # still being made (make_index): every search would read every line
        return {"sessions": [], "searched": "timed_out"}
    names = ("statement_timeout", *SEARCH_SETTINGS)
    before = conn.execute("SELECT " + ", ".join("current_setting(%s)" for _ in names), names).fetchone()
    try:
        with conn.transaction():          # a savepoint: a search cut off by its limit leaves the caller's transaction usable
            # Its own limit and settings, inside the savepoint: a cancel rolls them back with it, and success sets the caller's back.
            _set(conn, zip(names, (str(SEARCH_STATEMENT_MS), *SEARCH_SETTINGS.values())))
            # The lines come from the owner's function (133): under row-level security no index serves a text match. The reach
            # is asked there, so the newest SEARCH_SCAN are lines this reader may read, and again here, where they are read.
            rows = conn.execute("SELECT l.session_id, s.short_id, w.title, s.kind, l.n, l.at, l.run, l.kind, l.tool, l.path, l.text "
                                "FROM transcript_lines_saying(%s, %s, %s, %s, %s) f "
                                "JOIN transcript_line l ON l.tenant_id = %s AND l.session_id = f.session_id AND l.n = f.n "
                                "JOIN session s ON s.tenant_id = l.tenant_id AND s.id = l.session_id "
                                "JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                                f"WHERE NOT l.expired AND {' AND '.join(where)} ORDER BY l.at DESC, l.n DESC",
                                (" ".join(words), list(GHOST_KINDS) if role == "ghost" else None, sub or "", role == "owner", SEARCH_SCAN,
                                 tenant_id, *values)).fetchall()
            _set(conn, zip(names, before))
    except psycopg.errors.QueryCanceled:
        return {"sessions": [], "searched": "timed_out"}
    found: dict = {}
    for session_id, short_id, title, kind, n, at, run, line_kind, tool, path, text in rows:
        entry = found.setdefault(session_id, {"session_id": session_id, "short_id": short_id, "title": title or "Unnamed session",
                                              "kind": kind, "lines": 0, "last_at": _iso(at), "hits": []})
        entry["lines"] += 1
        if len(entry["hits"]) < SEARCH_HITS:
            said = text or ""
            entry["hits"].append({"n": n, "at": _iso(at), "run": run, "kind": line_kind, "tool": tool, "path": path,
                                  "text": _snippet(said, words[0]) if said else None})
    ranked = sorted(found.values(), key=lambda e: e["last_at"] or "", reverse=True)
    ranked.sort(key=lambda e: -e["lines"])
    return {"sessions": ranked[:limit], "searched": "all"}
