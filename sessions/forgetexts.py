"""Who edited what on the lab forge (docs/sessions.md, "Who edited what on
the lab forge"; migration 112, `forge_text`): the texts of tickets, pull
requests and comments as digests, each change with who made it and when, as
the broker heard it from the forge's webhook.

Five asks, each checked here and answered inside the caller's transaction
as the one company it is for: `keep` one the forge told of, `unseen` a text
a reader found that the kept ones do not lead to, `read` some tickets', and
`words` how a ticket read by one of those digests (migration 122,
`forge_words`: of a ticket's own text alone, the newest KEPT of each), and
`forget` the words of tickets that are no longer open.
Part of the session store's image. Standard library only.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

__all__ = ["check_keep", "check_unseen", "check_read", "check_words", "check_forget", "keep", "unseen", "read", "words", "forget", "expire", "MOST_NUMBERS", "PAGE", "MOST_TEXT"]

SCHEMA = 1
MOST_NUMBERS = 50
PAGE = 2500                # rows a read: under the 1 MiB the broker takes; `next` when there are more
AHEAD = timedelta(minutes=5)
KEPT = 8                   # texts of one ticket whose words are kept
MOST_TEXT = 65536          # characters of a text kept as it read; the forge takes no longer one of GitHub's size
_REPO_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_DIGEST_RE = re.compile(r"[0-9a-f]{32}")
_LOGIN_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_DELIVERY_RE = re.compile(r"forge-[0-9a-f]{32}")
_AT_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


def _whole(value, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _said(pattern, value) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _where(data: dict) -> bool:
    """`comment` 0 is the ticket's own text."""
    return _said(_REPO_RE, data["repo"]) and _whole(data["number"], 1, 10 ** 9 - 1) and _whole(data["comment"], 0, 10 ** 15 - 1)


def check_keep(data, now: datetime | None = None) -> dict | None:
    """{"schema", "repo", "number", "comment", "at", "editor": {"id", "login"}, "before" (null: as it was opened),
    "after", "delivery", "text"? (the words `after` is the digest of; a ticket's own text only)}, or None when off. A time
    ahead of the store's is not kept."""
    if not isinstance(data, dict) or set(data) - {"text"} != {"schema", "repo", "number", "comment", "at", "editor", "before", "after", "delivery"}:
        return None
    editor = data["editor"]
    if (data["schema"] != SCHEMA or not _where(data) or not isinstance(editor, dict) or set(editor) != {"id", "login"}
            or not _whole(editor["id"], 1, 2 ** 62) or not _said(_LOGIN_RE, editor["login"]) or not _said(_DIGEST_RE, data["after"])
            or not (data["before"] is None or _said(_DIGEST_RE, data["before"])) or not _said(_DELIVERY_RE, data["delivery"]) or not _said(_AT_RE, data["at"])):
        return None
    text = data.get("text")
    if "text" in data and (data["comment"] or not isinstance(text, str) or len(text) > MOST_TEXT or "\x00" in text
                           or hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:32] != data["after"]):
        return None
    try:
        at = datetime.strptime(data["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return dict(data, at=at) if at <= (now or datetime.now(timezone.utc)) + AHEAD else None


def check_unseen(data) -> dict | None:
    """{"schema", "repo", "number", "comment", "now"}: the digest a reader found."""
    if not isinstance(data, dict) or set(data) != {"schema", "repo", "number", "comment", "now"} or data["schema"] != SCHEMA:
        return None
    return dict(data) if _where(data) and _said(_DIGEST_RE, data["now"]) else None


def check_read(data) -> dict | None:
    """{"schema", "repo", "numbers": [1 to MOST_NUMBERS of them], "after"? (the `next` of the page before)}."""
    if not isinstance(data, dict) or set(data) - {"after"} != {"schema", "repo", "numbers"} or not _whole(data.get("after", 0), 0, 2 ** 62) or data["schema"] != SCHEMA or not _said(_REPO_RE, data["repo"]):
        return None
    numbers = data["numbers"]
    if not isinstance(numbers, list) or not 1 <= len(numbers) <= MOST_NUMBERS or not all(_whole(n, 1, 10 ** 9 - 1) for n in numbers):
        return None
    return {"repo": data["repo"], "numbers": sorted(set(numbers)), "after": data.get("after", 0)}


def check_words(data) -> dict | None:
    """{"schema", "repo", "number", "digest"}."""
    if not isinstance(data, dict) or set(data) != {"schema", "repo", "number", "digest"} or data["schema"] != SCHEMA or not _said(_DIGEST_RE, data["digest"]):
        return None
    return {k: data[k] for k in ("repo", "number", "digest")} if _where({**data, "comment": 0}) else None


def check_forget(data) -> dict | None:
    """{"schema", "repo" (null: only which repositories have words), "open": [the numbers still open], "before"}."""
    if not isinstance(data, dict) or set(data) != {"schema", "repo", "open", "before"} or data["schema"] != SCHEMA or not _said(_AT_RE, data["before"]):
        return None
    if not (data["repo"] is None or _said(_REPO_RE, data["repo"])) or not isinstance(data["open"], list) or not all(_whole(n, 1, 10 ** 9 - 1) for n in data["open"]):
        return None
    try:
        before = datetime.strptime(data["before"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return {"repo": data["repo"], "open": data["open"], "before": before}


def _alone(conn, tenant_id: str, ask: dict) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"forge_text:{tenant_id}:{ask['repo']}:{ask['number']}:{ask['comment']}",))


def keep(conn, tenant_id: str, ask: dict) -> dict:
    """`kept`, or `same` when that delivery is held already."""
    _alone(conn, tenant_id, ask)
    row = conn.execute(
        "INSERT INTO forge_text (tenant_id, repo, number, comment, at, editor_id, editor_login, before, after, delivery) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, delivery) WHERE delivery IS NOT NULL DO NOTHING RETURNING seq",
        (tenant_id, ask["repo"], ask["number"], ask["comment"], ask["at"], ask["editor"]["id"], ask["editor"]["login"], ask["before"], ask["after"],
         ask["delivery"])).fetchone()
    if row and "text" in ask:
        whose = (tenant_id, ask["repo"], ask["number"])
        conn.execute("INSERT INTO forge_words (tenant_id, repo, number, digest, at, body) VALUES (%s, %s, %s, %s, %s, %s) "
                     "ON CONFLICT (tenant_id, repo, number, digest) DO UPDATE SET at = greatest(forge_words.at, EXCLUDED.at)", (*whose, ask["after"], ask["at"], ask["text"]))
        conn.execute("DELETE FROM forge_words WHERE tenant_id = %s AND repo = %s AND number = %s AND digest NOT IN "
                     "(SELECT digest FROM forge_words WHERE tenant_id = %s AND repo = %s AND number = %s ORDER BY at DESC, digest LIMIT %s)", (*whose, *whose, KEPT))
    return {"schema": SCHEMA, "result": "kept" if row else "same"}


def unseen(conn, tenant_id: str, ask: dict) -> dict:
    """The text is so and nobody saw who made it so: `kept` at the store's own time, the next whole second. `same`
    when the last row of it says that already: the first time stands, or a ticket labelled anew since would be held again."""
    _alone(conn, tenant_id, ask)
    last = conn.execute("SELECT editor_id, after FROM forge_text WHERE tenant_id = %s AND repo = %s AND number = %s AND comment = %s "
                        "ORDER BY seq DESC LIMIT 1", (tenant_id, ask["repo"], ask["number"], ask["comment"])).fetchone()
    if last is not None and last[0] is None and last[1] == ask["now"]:
        return {"schema": SCHEMA, "result": "same"}
    conn.execute("INSERT INTO forge_text (tenant_id, repo, number, comment, at, after) VALUES (%s, %s, %s, %s, date_trunc('second', now()) + interval '1 second', %s)",
                 (tenant_id, ask["repo"], ask["number"], ask["comment"], ask["now"]))
    return {"schema": SCHEMA, "result": "kept"}


def words(conn, tenant_id: str, ask: dict) -> dict:
    """The ticket's text of that digest: `{"text"}`, null when it isn't kept."""
    row = conn.execute("SELECT body FROM forge_words WHERE tenant_id = %s AND repo = %s AND number = %s AND digest = %s",
                       (tenant_id, ask["repo"], ask["number"], ask["digest"])).fetchone()
    return {"schema": SCHEMA, "text": row[0] if row else None}


def forget(conn, tenant_id: str, ask: dict) -> dict:
    """The words of that repository's tickets kept before then go, but for the open ones: `{"count", "repos"}`, what went and
    which repositories have words left."""
    count = 0 if ask["repo"] is None else conn.execute(
        "DELETE FROM forge_words WHERE tenant_id = %s AND repo = %s AND at < %s AND NOT (number = ANY(%s))", (tenant_id, ask["repo"], ask["before"], ask["open"])).rowcount
    repos = [row[0] for row in conn.execute("SELECT DISTINCT repo FROM forge_words WHERE tenant_id = %s ORDER BY repo", (tenant_id,)).fetchall()]
    return {"schema": SCHEMA, "result": "forgotten", "count": count, "repos": repos}


def expire(conn, tenant_id: str, before: datetime) -> None:
    conn.execute("DELETE FROM forge_words WHERE tenant_id = %s AND at < %s", (tenant_id, before))


def read(conn, tenant_id: str, ask: dict) -> dict:
    """The rows of those tickets, in the order they came, a page at a time (`next` null: that was all): `{"texts": [{number, comment (null: the ticket's own),
    at, editor ({id, login}, or null: nobody saw), before, after}], "next"}`."""
    rows = conn.execute("SELECT seq, number, comment, at, editor_id, editor_login, before, after FROM forge_text "
                        "WHERE tenant_id = %s AND repo = %s AND number = ANY(%s) AND seq > %s ORDER BY seq LIMIT %s",
                        (tenant_id, ask["repo"], ask["numbers"], ask["after"], PAGE + 1)).fetchall()
    more, rows = len(rows) > PAGE, rows[:PAGE]
    return {"schema": SCHEMA, "next": rows[-1][0] if more else None, "texts": [
        {"number": number, "comment": comment or None, "at": at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
         "editor": {"id": editor, "login": login} if editor is not None else None, "before": before, "after": after}
        for _seq, number, comment, at, editor, login, before, after in rows]}
