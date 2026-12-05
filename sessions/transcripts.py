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
from datetime import datetime, timedelta, timezone

from agentlib import scrub

# What a run may send (the store's own kinds are added with `add`).
RUN_KINDS = ("say", "run", "output", "edit", "read", "tool", "system", "trimmed")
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


def check_batch(data) -> tuple[str, list] | None:
    """(run, lines) from a run's batch `{"run", "lines"}`, every line held
    to its shape and scrubbed; None when it is not one."""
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
        if not _whole(k) or not 1 <= k <= 10 ** 9 or k in seen or not isinstance(at, str) or not _TIME_RE.fullmatch(at) or kind not in RUN_KINDS:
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
