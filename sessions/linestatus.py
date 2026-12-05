"""A line of work's Status (docs/sessions.md, "A line's Status"; the desktop's
per-line Status tab, brodec's status.rs).

`GET /v1/t/{t}/lines/{key}/status` for a repository's line (`repo:<name>`,
the key a company channel uses for a repository): from what the store holds
of the line's work, its open tickets and where each stands, its open pull
requests, what merged this week, who works on it and on which model, its
decision records, its last release, and the repository's address. Each is a
read of the store's own events and sessions; nothing is asked of GitHub here.
CI on the default branch and a pull request's checks are not in the store
yet: they are left out (the desktop says they come later).

Sessions a reader may not see (an owners-only job's, for anyone but an
owner) are left out. Standard library only (psycopg is the caller's).
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

__all__ = ["status", "repo_of_key", "WINDOW_DAYS", "MERGED_DAYS"]

WINDOW_DAYS = 60          # a line's work: sessions with an event naming the repository in this window
MERGED_DAYS = 7
DECISION_DAYS = 90
MAX_SESSIONS = 400
MAX_ITEMS = 50
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_LINE_KINDS = ("state.changed", "pr.opened", "pr.merged", "pr.closed", "attempt.started", "ghost.assigned")
_PR_STATES = {"pr.opened": "open", "pr.merged": "merged", "pr.closed": "closed"}


def repo_of_key(key: str) -> str | None:
    """The repository of a line's key (`repo:<name>`), or None."""
    if not isinstance(key, str) or not key.startswith("repo:"):
        return None
    name = key[5:]
    return name if _REPO_RE.fullmatch(name) else None


def _iso(moment) -> str | None:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(moment, datetime) else None


def _https(value) -> str | None:
    return value if isinstance(value, str) and value.startswith("https://") and len(value) <= 500 else None


def status(conn, tenant_id: str, repo: str, hidden, now: datetime) -> dict:
    """The line's Status as the desktop reads it (`schema` 1)."""
    since = now - timedelta(days=WINDOW_DAYS)
    rows = conn.execute("SELECT DISTINCT session_id FROM event WHERE tenant_id = %s AND payload->>'repo' = %s AND type = ANY(%s) AND occurred_at >= %s "
                        "LIMIT %s", (tenant_id, repo, list(_LINE_KINDS), since, MAX_SESSIONS)).fetchall()
    ids = [r[0] for r in rows if r[0] not in hidden]
    out = {"schema": 1, "line": f"repo:{repo}", "tickets": [], "prs": [], "merged_week": {"count": 0, "items": []}, "working": [], "pages": [],
           "decisions": [], "release": None, "repo_url": None}
    sessions = {}
    if ids:
        for sid, kind, snapshot, ghost, closed_at, title in conn.execute(
                "SELECT s.id, s.kind, s.snapshot, s.ghost, s.closed_at, w.title FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
                "WHERE s.tenant_id = %s AND s.id = ANY(%s) AND s.kind = 'fleet_task'", (tenant_id, ids)).fetchall():
            sessions[sid] = {"snapshot": snapshot or {}, "ghost": (ghost or {}).get("id") if isinstance(ghost, dict) else None, "closed": closed_at,
                             "title": title}
    ids = list(sessions)
    states, writers, pulls = {}, {}, {}
    if ids:
        for sid, payload in conn.execute("SELECT DISTINCT ON (session_id) session_id, payload FROM event WHERE tenant_id = %s AND session_id = ANY(%s) "
                                         "AND type = 'state.changed' ORDER BY session_id, seq DESC", (tenant_id, ids)).fetchall():
            states[sid] = payload or {}
        # Who works on it: the session's ghost, else its newest `ghost.assigned`.
        for sid, payload in conn.execute("SELECT DISTINCT ON (session_id) session_id, payload FROM event WHERE tenant_id = %s AND session_id = ANY(%s) "
                                         "AND type = 'ghost.assigned' ORDER BY session_id, seq DESC", (tenant_id, ids)).fetchall():
            if not sessions[sid]["ghost"] and isinstance((payload or {}).get("id"), str):
                sessions[sid]["ghost"] = payload["id"]
        for sid, engine, model, account in conn.execute("SELECT DISTINCT ON (session_id) session_id, engine, model, account FROM attempt "
                                                        "WHERE tenant_id = %s AND session_id = ANY(%s) ORDER BY session_id, started_at DESC NULLS LAST",
                                                        (tenant_id, ids)).fetchall():
            writers[sid] = {"family": engine, "model": model, "plan": account}
        for sid, kind, payload, occurred in conn.execute(
                "SELECT session_id, type, payload, occurred_at FROM event WHERE tenant_id = %s AND session_id = ANY(%s) AND type = ANY(%s) ORDER BY seq",
                (tenant_id, ids, list(_PR_STATES))).fetchall():
            payload = payload or {}
            number = payload.get("pr")
            if not isinstance(number, int):
                continue
            pulls[(sid, number)] = {"number": number, "title": payload.get("title") or "", "state": _PR_STATES[kind], "url": _https(payload.get("url")),
                                    "session_id": sid, "who": sessions[sid]["ghost"], "at": _iso(occurred)}
    for sid, row in sessions.items():
        state = states.get(sid) or {}
        lane = (row["snapshot"] or {}).get("lane") or state.get("lane")
        if row["closed"] is None and lane != "done":
            issue = state.get("issue")
            out["tickets"].append({"ref": f"{repo}#{issue}" if isinstance(issue, int) else (row["title"] or sid)[:120], "title": row["title"] or "",
                                   "state": state.get("phrase") or lane or "", "who": row["ghost"], "url": _https(state.get("url")), "session_id": sid})
        if lane == "working" and row["ghost"]:
            writer = writers.get(sid)
            out["working"].append({"ghost": row["ghost"], "session_id": sid, "title": row["title"] or "",
                                   **({"writer": writer} if writer and writer.get("family") else {})})
    week = now - timedelta(days=MERGED_DAYS)
    for pull in pulls.values():
        if pull["state"] == "open":
            out["prs"].append(pull)
        elif pull["state"] == "merged" and pull["at"] and pull["at"] >= _iso(week):
            out["merged_week"]["items"].append(pull)
        if out["repo_url"] is None and pull["url"] and "/pull/" in pull["url"]:
            out["repo_url"] = pull["url"].split("/pull/", 1)[0]
    out["merged_week"]["count"] = len(out["merged_week"]["items"])
    for key in ("tickets", "prs", "working"):
        out[key] = out[key][:MAX_ITEMS]
    out["merged_week"]["items"] = sorted(out["merged_week"]["items"], key=lambda p: p["at"] or "", reverse=True)[:MAX_ITEMS]
    for event_id, payload, occurred in conn.execute(
            "SELECT event_id, payload, occurred_at FROM event WHERE tenant_id = %s AND type = 'decision.recorded' AND payload->>'repo' = %s "
            "AND occurred_at >= %s ORDER BY occurred_at DESC LIMIT %s", (tenant_id, repo, now - timedelta(days=DECISION_DAYS), MAX_ITEMS)).fetchall():
        payload = payload or {}
        out["decisions"].append({"id": event_id, "title": payload.get("what") or "", "path": payload.get("path") or "", "at": _iso(occurred)})
    found = conn.execute("SELECT payload, occurred_at FROM event WHERE tenant_id = %s AND type = 'release.published' AND payload->>'repo' = %s "
                         "ORDER BY occurred_at DESC LIMIT 1", (tenant_id, repo)).fetchone()
    if found:
        payload = found[0] or {}
        out["release"] = {"tag": payload.get("name") or payload.get("id") or "", "at": _iso(found[1]), "url": _https(payload.get("url"))}
        if out["repo_url"] is None and out["release"]["url"] and "/releases/" in out["release"]["url"]:
            out["repo_url"] = out["release"]["url"].split("/releases/", 1)[0]
    return out
