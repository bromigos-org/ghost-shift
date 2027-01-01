"""Who wrote a ticket before its repository moved to the lab forge
(docs/sessions.md, "Tickets from before a move"; migration 111,
`ticket_origin`): the author, the labels' givers, the comments' authors and
the edits, as GitHub said them when the ticket was opened again on the forge.

Four asks, each checked here and answered inside the caller's transaction
as the one company it is for: `keep` one ticket's, `end` a repository's (how
many and the digest of all, held against the rows here), `read` them, and
`who` wrote one.
A row is kept once: the same again is `same`, another is `differs`, and
after the end none is taken. Part of the session store's image.
Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import re

__all__ = ["check_keep", "check_end", "check_read", "check_who", "keep", "end", "read", "who", "digest_of", "MOST_BYTES", "ANSWER_BYTES"]

SCHEMA = 1
FIRST = 100001                  # the forge's own numbers; every one below was GitHub's
MOST_BYTES = 256 * 1024         # one ticket's
ANSWER_BYTES = 600 * 1024       # a page's: under the 1 MiB the broker takes
MOST_EVENTS, MOST_COMMENTS, MOST_EDITS, MOST_OLD, MOST_TWICE = 1500, 1000, 1000, 40000, 5000
KINDS = ("issue", "pull")
EVENTS = ("labeled", "unlabeled", "renamed", "closed", "reopened")
# What became of a number that did not move: a ticket closed as done or not needed, or left open; a pull request merged, closed or left open.
BECAME = ("completed", "not_planned", "open", "merged", "closed", "open_pulls")
_REPO_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_DIGEST_RE = re.compile(r"[0-9a-f]{32}")
_WHOLE_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
_LOGIN_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}(?:\[bot\])?")
_AT_RE = re.compile(r"\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\dZ")


def _whole(value, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _said(pattern, value) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _has(value, *names) -> bool:
    return isinstance(value, dict) and set(value) == set(names)


def _list(value, most: int, check) -> bool:
    return isinstance(value, list) and len(value) <= most and all(check(item) for item in value)


def _person(value) -> bool:
    return _has(value, "id", "login") and _whole(value["id"], 1, 2 ** 53) and _said(_LOGIN_RE, value["login"])


def _event(value) -> bool:
    return (_has(value, "event", "label", "by", "at") and value["event"] in EVENTS and _said(_LOGIN_RE, value["by"]) and _said(_AT_RE, value["at"])
            and (isinstance(value["label"], str) and 0 < len(value["label"]) <= 100 if value["event"] in ("labeled", "unlabeled") else value["label"] is None))


def _edit(value) -> bool:
    """`editor` empty: GitHub says that it was edited, and not by whom."""
    return (_has(value, "editor", "at", "deleted_at") and (value["editor"] == "" or _said(_LOGIN_RE, value["editor"])) and _said(_AT_RE, value["at"])
            and (value["deleted_at"] is None or _said(_AT_RE, value["deleted_at"])))


def _comment(value) -> bool:
    return (_has(value, "id", "old", "author", "created_at", "after", "editors") and _whole(value["id"], 1, 2 ** 53) and _whole(value["old"], 1, 2 ** 53)
            and _person(value["author"]) and _said(_AT_RE, value["created_at"]) and _said(_DIGEST_RE, value["after"])
            and _list(value["editors"], MOST_EDITS, lambda login: login == "" or _said(_LOGIN_RE, login)))


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def digest_of(rows: list) -> str:
    """Of a repository's rows, each {"number", "kind", "old", "origin"}: what its end says of them."""
    return hashlib.sha256("\n".join(_canonical(row) for row in sorted(rows, key=lambda row: row["number"])).encode("utf-8")).hexdigest()


def check_keep(data) -> dict | None:
    """{"schema", "repo", "number", "kind", "old", "origin": {"author", "created_at", "after" (the digest of the text as it was opened on
    the forge), "seen" (when GitHub said it had last changed), "last_event" (the newest entry of its timeline there when it was read back: all up to it is the move's own), "events",
    "edits", "comments"}}, or None when off."""
    if not _has(data, "schema", "repo", "number", "kind", "old", "origin") or data["schema"] != SCHEMA:
        return None
    origin = data["origin"]
    if (not _said(_REPO_RE, data["repo"]) or not _whole(data["number"], FIRST, 10 ** 9 - 1) or data["kind"] not in KINDS or not _whole(data["old"], 1, FIRST - 2)
            or not _has(origin, "author", "created_at", "after", "seen", "last_event", "events", "edits", "comments") or not _person(origin["author"])
            or not _said(_AT_RE, origin["created_at"]) or not _said(_AT_RE, origin["seen"]) or not _said(_DIGEST_RE, origin["after"]) or not _whole(origin["last_event"], 0, 2 ** 53)
            or not _list(origin["events"], MOST_EVENTS, _event) or not _list(origin["edits"], MOST_EDITS, _edit) or not _list(origin["comments"], MOST_COMMENTS, _comment)):
        return None
    comments = origin["comments"]
    if any(len({comment[name] for comment in comments}) != len(comments) for name in ("id", "old")) or len(_canonical(origin)) > MOST_BYTES:
        return None
    return dict(data)


def _old(value) -> bool:
    """Each number once, whatever became of it."""
    if not _has(value, *BECAME) or not all(isinstance(numbers, list) for numbers in value.values()):
        return False
    every = [number for numbers in value.values() for number in numbers]
    return len(every) <= MOST_OLD and all(_whole(number, 1, FIRST - 2) for number in every) and len(set(every)) == len(every)


def check_end(data) -> dict | None:
    """{"schema", "repo", "count", "digest", "at", "old": {BECAME: [numbers]}, "twice": [numbers]}: `old`, what had become of each number
    of GitHub's that did not move, `at` that time; `twice`, the forge's numbers of what the move made and made again, since it changed on
    GitHub meanwhile. None of those is a ticket."""
    if (not _has(data, "schema", "repo", "count", "digest", "at", "old", "twice") or data["schema"] != SCHEMA or not _said(_REPO_RE, data["repo"])
            or not _whole(data["count"], 0, 10 ** 6) or not _said(_WHOLE_DIGEST_RE, data["digest"]) or not _said(_AT_RE, data["at"]) or not _old(data["old"])
            or not _list(data["twice"], MOST_TWICE, lambda number: _whole(number, FIRST, 10 ** 9 - 1)) or len(set(data["twice"])) != len(data["twice"])):
        return None
    return dict(data)


def check_read(data) -> dict | None:
    """{"schema", "repo", "after"? (the `next` of the page before)}."""
    if not isinstance(data, dict) or set(data) - {"after"} != {"schema", "repo"} or data["schema"] != SCHEMA:
        return None
    after = data.get("after", 0)
    return {"repo": data["repo"], "after": after} if _said(_REPO_RE, data["repo"]) and _whole(after, 0, 10 ** 9 - 1) else None


def check_who(data) -> dict | None:
    """{"schema", "repo", "number"}."""
    if not _has(data, "schema", "repo", "number") or data["schema"] != SCHEMA or not _said(_REPO_RE, data["repo"]) or not _whole(data["number"], 1, 10 ** 9 - 1):
        return None
    return dict(data)


def _alone(conn, tenant_id: str, repo: str) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"ticket_origin:{tenant_id}:{repo}",))


def _ended(conn, tenant_id: str, repo: str):
    row = conn.execute("SELECT origin FROM ticket_origin WHERE tenant_id = %s AND repo = %s AND number = 0", (tenant_id, repo)).fetchone()
    return row[0] if row else None


def keep(conn, tenant_id: str, ask: dict) -> dict:
    _alone(conn, tenant_id, ask["repo"])
    held = conn.execute("SELECT number, kind, old, origin FROM ticket_origin WHERE tenant_id = %s AND repo = %s AND number = %s",
                        (tenant_id, ask["repo"], ask["number"])).fetchall()
    if held:
        return {"schema": SCHEMA, "result": "same" if held == [(ask["number"], ask["kind"], ask["old"], ask["origin"])] else "differs"}
    if _ended(conn, tenant_id, ask["repo"]) is not None:
        return {"schema": SCHEMA, "result": "ended"}
    conn.execute("INSERT INTO ticket_origin (tenant_id, repo, number, kind, old, origin) VALUES (%s, %s, %s, %s, %s, %s::jsonb)",
                 (tenant_id, ask["repo"], ask["number"], ask["kind"], ask["old"], json.dumps(ask["origin"])))
    return {"schema": SCHEMA, "result": "kept"}


def end(conn, tenant_id: str, ask: dict) -> dict:
    """`kept` when the rows here are as many as it says and have its digest."""
    _alone(conn, tenant_id, ask["repo"])
    says, held = {name: ask[name] for name in ("count", "digest", "at", "old", "twice")}, _ended(conn, tenant_id, ask["repo"])
    if held is not None:
        return {"schema": SCHEMA, "result": "same" if held == says else "differs"}
    rows = [{"number": number, "kind": kind, "old": old, "origin": origin} for number, kind, old, origin in conn.execute(
        "SELECT number, kind, old, origin FROM ticket_origin WHERE tenant_id = %s AND repo = %s", (tenant_id, ask["repo"])).fetchall()]
    if len(rows) != ask["count"] or digest_of(rows) != ask["digest"]:
        return {"schema": SCHEMA, "result": "differs"}
    conn.execute("INSERT INTO ticket_origin (tenant_id, repo, number, kind, origin) VALUES (%s, %s, 0, 'end', %s::jsonb)", (tenant_id, ask["repo"], json.dumps(says)))
    return {"schema": SCHEMA, "result": "kept"}


def read(conn, tenant_id: str, ask: dict) -> dict:
    """`{"end" (null: not all are here yet), "rows": [{"number", "kind", "old", "origin"}], "next"}`, by number, a page at a time (`next` null: that was all)."""
    sizes = conn.execute("SELECT number, octet_length(origin::text) FROM ticket_origin WHERE tenant_id = %s AND repo = %s AND number > %s ORDER BY number",
                         (tenant_id, ask["repo"], ask["after"])).fetchall()
    last, total = 0, 0
    for number, size in sizes:
        total += size + 100
        if last and total > ANSWER_BYTES:
            break
        last = number
    rows = conn.execute("SELECT number, kind, old, origin FROM ticket_origin WHERE tenant_id = %s AND repo = %s AND number > %s AND number <= %s ORDER BY number",
                        (tenant_id, ask["repo"], ask["after"], last)).fetchall() if sizes else []
    return {"schema": SCHEMA, "end": _ended(conn, tenant_id, ask["repo"]), "next": last if sizes and last != sizes[-1][0] else None,
            "rows": [{"number": number, "kind": kind, "old": old, "origin": origin} for number, kind, old, origin in rows]}


def who(conn, tenant_id: str, ask: dict) -> dict:
    """`{"whole", "origin": {"kind", "old", "author"} or null}`. Whole and null: it was written on the forge, by who the
    forge says. Not whole: a null says nothing: a ticket opened again may not have its row yet, or it is one made twice."""
    # The end first: nothing is kept after it, so a row not there then is none. The other way round one could be kept in between.
    end = _ended(conn, tenant_id, ask["repo"])
    row = conn.execute("SELECT kind, old, origin -> 'author' FROM ticket_origin WHERE tenant_id = %s AND repo = %s AND number = %s",
                       (tenant_id, ask["repo"], ask["number"])).fetchone()
    if end is not None and ask["number"] in end["twice"]:
        return {"schema": SCHEMA, "whole": False, "origin": None}
    return {"schema": SCHEMA, "whole": end is not None, "origin": {"kind": row[0], "old": row[1], "author": row[2]} if row else None}
