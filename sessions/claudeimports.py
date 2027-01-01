"""A Claude Team export handed to the lab (docs/sessions.md, "A Claude Team
export"; docs/google.md, "Claude's pages from the call").

A founder runs `bromigos import claude-export <zip> --company X` on his own
computer. A Team export holds every member's conversations; a member brings
in their own alone. The command reads the zip there, in memory, by each
file's shape; keeps the conversations and artifacts of the member it runs
for and only counts the rest; redacts secrets and customers' contact details
(an address at the company's own domains stays); and sends each
conversation, then that member's artifacts list, as one item:

    GET  /v1/t/{tenant}/imports/claude   (owners, an interactive sign-in)
      -> {"addresses": the caller's own (each Google account they connected
          for the company, as Google verified it), "own_domains": the
          company's (its connected accounts' domains, public mail left out),
          "counts"}
    POST /v1/t/{tenant}/imports/claude/check   {"conversations": [{key, name, first, last}]}
      -> {"calls": {key: {"title", "at"}}}: the company's calls each would be
         matched to (the calendar's, by time or by title within a day)
    POST /v1/t/{tenant}/imports/claude   (owners, an interactive sign-in)
      {"schema": 1, "kind": "conversation", "key": "<the conversation's uuid>", "member": "<whose>",
       "item": {"name", "created_at", "updated_at",
                "messages": [{"who": "person"|"claude", "at", "text"}],
                "pages": [{"title", "text"}], "redacted"?: {"email", "phone", "address"}}}
      {"schema": 1, "kind": "artifacts", "key": "list", "member": "<whose>",
       "item": {"artifacts": [{"title", "type", "created", "updated", "description", "link"}], "redacted"?}}
      -> {"status": queued|unchanged|replaced, "import_id", "version"}

`member` is the export member's address the item is from, and it must be
one of the caller's own addresses (403 `not_your_conversations` else): no
one hands in another member's work. A key another person sent before is
theirs (403 `another_persons`). The address itself is never kept; an
artifacts list is kept per member, keyed by a hash of it.

The store keeps it (`claude_import`, migration 081) until the account broker,
as the relay writer, takes it (`GET /v1/claude/imports`: the items not
written yet, oldest first, at most MAX_PENDING) and writes it as a company
document in the company's Google Drive (broker/claudeimport.py), then says
how it went (`POST /v1/claude/imports/{id}/done {result: written|refused,
why, url?}`). The item's text is dropped then: the store keeps its key, its
version (a SHA-256 of the item), who sent it and when, and where it went.

Once per version: the same key with the same item again is `unchanged`; a
changed item (a conversation that went on) replaces the one held and is
written again into the same document. The store executes nothing and reads
no word of an item; no decision reads it. Standard library only, like
mailstore.py.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta

KINDS = ("conversation", "artifacts")
IMPORT_ID_RE = re.compile(r"cim_[0-9a-f]{24}")
UUID_RE = re.compile(r"[A-Za-z0-9-]{8,80}")
LINK_RE = re.compile(r"https://claude\.ai/[A-Za-z0-9._~/%?=&#-]{1,300}")
DRIVE_URL_RE = re.compile(r"https://(?:docs|drive)\.google\.com/[A-Za-z0-9._~/%#?=&+:@!$'()*,;-]{1,280}")
WHO = ("person", "claude")
MAX_ITEM_BYTES = 400 * 1024      # what the route takes (sessions.py `body_limit`)
MAX_MESSAGES = 2000
MAX_MESSAGE_CHARS = 20_000
MAX_PAGES = 40
MAX_PAGE_CHARS = 120_000
MAX_ARTIFACTS = 2000
MAX_HELD = 5000                  # items waiting at once, per company
MAX_PENDING = 20                 # handed to the broker at once
MAX_PENDING_BYTES = 900 * 1024   # and at most this much of them, as the answer writes them (the broker reads 1 MiB); one always
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
EMAIL_RE = re.compile(r"[a-z0-9._%+-]{1,64}@[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63})+")
REDACTED = ("email", "phone", "address")
# Mail any person may hold: never a company's own domain.
PUBLIC_MAIL = frozenset({"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com", "icloud.com", "me.com",
                         "mac.com", "aol.com", "proton.me", "protonmail.com", "gmx.com", "gmx.de", "yandex.com", "zoho.com", "fastmail.com", "hey.com"})
MAX_CHECK = 5000                 # conversations one check matches to calls
MATCH_BEFORE, MATCH_AFTER, TITLE_WINDOW = timedelta(minutes=15), timedelta(hours=2), timedelta(days=1)   # broker/claudeexport.py's


def _iso(moment) -> str | None:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def _line(value, most: int) -> bool:
    return isinstance(value, str) and len(value) <= most and "\n" not in value and not _CONTROL.search(value)


def _text(value, most: int) -> bool:
    return isinstance(value, str) and len(value) <= most and not _CONTROL.search(value)


def _time(value) -> bool:
    if value is None:
        return True
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def check(data) -> str | None:
    """None for an item the route takes, else why not (one word)."""
    if not isinstance(data, dict) or set(data) - {"schema", "kind", "key", "item", "member"} or data.get("schema", 1) != 1:
        return "fields"
    kind, key, item = data.get("kind"), data.get("key"), data.get("item")
    if kind not in KINDS or not isinstance(item, dict):
        return "kind"
    if not isinstance(data.get("member"), str) or len(data["member"]) > 254 or not EMAIL_RE.fullmatch(data["member"]):
        return "member"
    taken = item.get("redacted", {})
    if not isinstance(taken, dict) or set(taken) - set(REDACTED) or not all(isinstance(v, int) and 0 <= v <= 1_000_000 for v in taken.values()):
        return "redacted"
    if kind == "conversation":
        if not isinstance(key, str) or not UUID_RE.fullmatch(key):
            return "key"
        if set(item) - {"name", "created_at", "updated_at", "messages", "pages", "redacted"}:
            return "item"
        if not _line(item.get("name", ""), 300) or not _time(item.get("created_at")) or not _time(item.get("updated_at")):
            return "item"
        messages, pages = item.get("messages", []), item.get("pages", [])
        if not isinstance(messages, list) or len(messages) > MAX_MESSAGES or not isinstance(pages, list) or len(pages) > MAX_PAGES:
            return "item"
        for message in messages:
            if (not isinstance(message, dict) or set(message) - {"who", "at", "text"} or message.get("who") not in WHO
                    or not _time(message.get("at")) or not _text(message.get("text"), MAX_MESSAGE_CHARS)):
                return "message"
        for page in pages:
            if not isinstance(page, dict) or set(page) - {"title", "text"} or not _line(page.get("title"), 200) or not _text(page.get("text"), MAX_PAGE_CHARS):
                return "page"
        if not messages and not pages:
            return "empty"
        return None
    if key != "list" or set(item) - {"artifacts", "redacted"} or not isinstance(item.get("artifacts"), list) or not 1 <= len(item["artifacts"]) <= MAX_ARTIFACTS:
        return "item"
    for found in item["artifacts"]:
        if (not isinstance(found, dict) or set(found) - {"title", "type", "created", "updated", "description", "link"}
                or not _line(found.get("title"), 200) or not _line(found.get("type", ""), 40) or not _line(found.get("description", ""), 300)
                or not _time(found.get("created")) or not _time(found.get("updated"))
                or (found.get("link") is not None and not (isinstance(found["link"], str) and LINK_RE.fullmatch(found["link"])))):
            return "artifact"
    return None


def version(data: dict) -> str:
    """The item's SHA-256, over its canonical JSON."""
    return hashlib.sha256(json.dumps(data["item"], sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def own_addresses(conn, tenant_id: str, sub: str) -> list:
    """The addresses this person connected for the company, as Google
    verified them at the sign-in (`connection.changed`, connect.py): theirs."""
    rows = conn.execute("SELECT DISTINCT lower(e.payload->>'as_whom') FROM event e JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
                        "WHERE e.tenant_id = %s AND s.anchor = 'connections:lab' AND e.type = 'connection.changed' "
                        "AND e.payload->>'action' = 'connected' AND e.actor->>'kind' = 'person' AND e.actor->>'id' = %s "
                        "AND e.payload->>'as_whom' IS NOT NULL", (tenant_id, sub[:80])).fetchall()
    return sorted(r[0] for r in rows if r[0] and EMAIL_RE.fullmatch(r[0]))


def own_domains(conn, tenant_id: str) -> list:
    """The company's own domains: those of every account connected for it,
    public mail left out. An address there is its own people's and stays."""
    rows = conn.execute("SELECT DISTINCT lower(split_part(e.payload->>'as_whom', '@', 2)) FROM event e "
                        "JOIN session s ON s.tenant_id = e.tenant_id AND s.id = e.session_id "
                        "WHERE e.tenant_id = %s AND s.anchor = 'connections:lab' AND e.type = 'connection.changed' "
                        "AND e.payload->>'action' = 'connected' AND e.payload->>'as_whom' LIKE '%%@%%'", (tenant_id,)).fetchall()
    return sorted(r[0] for r in rows if r[0] and r[0] not in PUBLIC_MAIL and re.fullmatch(r"[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+", r[0]))


def item_key(data: dict) -> str:
    """Where an item is kept: its conversation, or its member's artifacts list
    (a hash of the address: the address itself is never kept)."""
    if data["kind"] == "artifacts":
        return "artifacts:list-" + hashlib.sha256(data["member"].encode("utf-8")).hexdigest()[:16]
    return f"conversation:{data['key']}"


def offer(conn, tenant_id: str, data, sub: str, now: datetime) -> tuple:
    """An owner's item, their own: (status, answer). Kept once per key and version."""
    why = check(data)
    if why is not None:
        return 400, {"error": "bad_request", "reason": f"claude_import_{why}_not_valid"}
    if data["member"] not in own_addresses(conn, tenant_id, sub):
        return 403, {"error": "not_your_conversations",
                     "reason": "a member brings in their own conversations alone: this sign-in has not connected that address for the company"}
    key, made = item_key(data), version(data)
    held = conn.execute("SELECT id, version, result, sent_by FROM claude_import WHERE tenant_id = %s AND item_key = %s", (tenant_id, key)).fetchone()
    body = json.dumps(data["item"], separators=(",", ":"), ensure_ascii=False)
    taken = json.dumps({k: v for k, v in (data["item"].get("redacted") or {}).items() if v}, separators=(",", ":"))
    if held:
        if held[3] != sub:
            return 403, {"error": "another_persons", "reason": "another person brought this in: theirs alone"}
        if held[1] == made:
            return 200, {"status": "unchanged", "import_id": held[0], "version": made, "state": held[2] or "queued"}
        conn.execute("UPDATE claude_import SET version = %s, body = %s::jsonb, redacted = %s::jsonb, sent_at = %s, result = NULL, why = NULL, done_at = NULL "
                     "WHERE tenant_id = %s AND id = %s", (made, body, taken, now, tenant_id, held[0]))
        return 200, {"status": "replaced", "import_id": held[0], "version": made}
    waiting = conn.execute("SELECT count(*) FROM claude_import WHERE tenant_id = %s AND result IS NULL", (tenant_id,)).fetchone()[0]
    if waiting >= MAX_HELD:
        return 429, {"error": "busy", "reason": f"{MAX_HELD} items wait for the broker already"}
    import_id = "cim_" + secrets.token_hex(12)
    conn.execute("INSERT INTO claude_import (tenant_id, id, item_key, kind, version, body, redacted, sent_by, sent_at) "
                 "VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s)", (tenant_id, import_id, key, data["kind"], made, body, taken, sub, now))
    return 200, {"status": "queued", "import_id": import_id, "version": made}


def pending(conn, tenant_id: str) -> list:
    """The items the broker has not written yet, oldest first, each whole."""
    rows = conn.execute("SELECT id, item_key, kind, version, body, sent_at FROM claude_import WHERE tenant_id = %s AND result IS NULL AND body IS NOT NULL "
                        "ORDER BY sent_at, id LIMIT %s", (tenant_id, MAX_PENDING)).fetchall()
    out, size = [], 0
    for r in rows:
        size += len(json.dumps(r[4], separators=(",", ":"), ensure_ascii=True)) + 300
        if out and size > MAX_PENDING_BYTES:
            break
        out.append({"import_id": r[0], "kind": r[2], "key": r[1].split(":", 1)[1], "version": r[3], "item": r[4], "sent_at": _iso(r[5])})
    return out


def done(conn, tenant_id: str, import_id: str, data, now: datetime) -> tuple:
    """How the broker's write went; the item's text is dropped either way."""
    if not isinstance(data, dict) or set(data) - {"schema", "result", "why", "url", "version"}:
        return 400, {"error": "bad_request"}
    result, why, url, made = data.get("result"), data.get("why"), data.get("url"), data.get("version")
    if (not isinstance(import_id, str) or not IMPORT_ID_RE.fullmatch(import_id) or result not in ("written", "refused")
            or not _line(why, 200) or not why or (url is not None and not (isinstance(url, str) and DRIVE_URL_RE.fullmatch(url)))
            or not (isinstance(made, str) and re.fullmatch(r"[0-9a-f]{64}", made))):
        return 400, {"error": "bad_request", "reason": "{result: written|refused, why: 1 to 200 characters, version, url?: a Google Docs link}"}
    # Only the version the broker read: an item replaced meanwhile waits for its own write.
    row = conn.execute("UPDATE claude_import SET result = %s, why = %s, url = %s, done_at = %s, body = NULL "
                       "WHERE tenant_id = %s AND id = %s AND version = %s AND result IS NULL RETURNING id",
                       (result, why, url, now, tenant_id, import_id, made)).fetchone()
    if row is None:
        held = conn.execute("SELECT result, version FROM claude_import WHERE tenant_id = %s AND id = %s", (tenant_id, import_id)).fetchone()
        if held is None:
            return 404, {"error": "not_found"}
        return 200, {"status": held[0] or "replaced_meanwhile", "again": held[0] is not None and held[1] == made}
    return 200, {"status": result}


def view(conn, tenant_id: str) -> dict:
    """Counts for the import command's answer: waiting, written, refused,
    and how much of customers' personal data was taken out before it came."""
    rows = conn.execute("SELECT coalesce(result, 'queued'), count(*) FROM claude_import WHERE tenant_id = %s GROUP BY 1", (tenant_id,)).fetchall()
    taken = conn.execute("SELECT coalesce(sum((redacted->>'email')::int), 0), coalesce(sum((redacted->>'phone')::int), 0), "
                         "coalesce(sum((redacted->>'address')::int), 0) FROM claude_import WHERE tenant_id = %s", (tenant_id,)).fetchone()
    return {"counts": {r[0]: r[1] for r in rows}, "redacted": dict(zip(REDACTED, (int(n) for n in taken)))}


def _when(value) -> datetime | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def check_spans(data) -> list | None:
    """[(key, name, first, last)] of a check's conversations, or None."""
    if not isinstance(data, dict) or set(data) - {"schema", "conversations"} or not isinstance(data.get("conversations"), list) \
            or len(data["conversations"]) > MAX_CHECK:
        return None
    out = []
    for row in data["conversations"]:
        if not isinstance(row, dict) or set(row) - {"key", "name", "first", "last"} or not isinstance(row.get("key"), str) \
                or not UUID_RE.fullmatch(row["key"]) or not _line(row.get("name", ""), 300):
            return None
        out.append((row["key"], row.get("name") or "", _when(row.get("first")), _when(row.get("last"))))
    return out


def match_calls(spans: list, calls: list) -> dict:
    """{key: {"title", "at"}}: the call each conversation belongs to, by its
    messages' time (from MATCH_BEFORE before the call to MATCH_AFTER after)
    or by the call's title in its name within a day: claudeexport.py's rule.
    `calls`: [{"title", "start", "end"}], times aware."""
    out = {}
    for key, name, first, last in spans:
        folded = " ".join(name.split()).casefold()
        for call in calls:
            start, end, title = call["start"], call["end"], call.get("title") or ""
            wanted = " ".join(title.split()).casefold()
            if (first is not None and last is not None and first <= end + MATCH_AFTER and last >= start - MATCH_BEFORE) or \
                    (wanted and wanted in folded and first is not None and start - TITLE_WINDOW <= first <= end + TITLE_WINDOW):
                out[key] = {"title": title[:200] or "a call", "at": _iso(start)}
                break
    return out
