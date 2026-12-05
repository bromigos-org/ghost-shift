"""Every company document in one index (docs/sessions.md, "Documents").

The account broker's documents reporter (broker/documents.py) reads each
connected Google account's recently changed Drive files every 15 minutes and
sends them, at most MAX_FILES a time, as `documents.synced` events in the
company's standing session `documents:lab` (kind `documents`, adapter
`documents`), as the relay writer. The store keeps the latest MAX_KEPT files
per account (`document_index`, migration 065) and answers them on
GET /v1/documents across every company the reader belongs to, each under its
own row-level security. There is no service reader's route.

Who sees a row is the store's rule, not the sender's: a file of the company's
default account is for every member; a founder's named account's files are for
the company's owners alone, and so is the standing session itself (its events
name them). A file in a folder, shared drive or label the company marked as
holding customer data comes without its title and is never found by a search.

Never a word of a file: a name, a kind, a size, a time and a link. No
decision reads it. Standard library only (psycopg is the caller's), like
connection_feed.py.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

TYPES = ("documents.synced",)
ANCHOR = "documents:lab"
ADAPTER = "documents"
KIND = "documents"
DEFAULT_ACCOUNT = "default"
ACCOUNT_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
# `documents/<account>/<pass>/<page>`: one pass of the reporter over one
# account, in pages of at most MAX_FILES files.
KEY_RE = re.compile(r"documents/([a-z][a-z0-9-]{0,30})/([0-9]{8}T[0-9]{6}Z)/([0-9]{1,3})")
FILE_ID_RE = re.compile(r"[A-Za-z0-9_-]{10,200}")
PASS_RE = re.compile(r"[0-9]{8}T[0-9]{6}Z")
# Opening a row opens the file where it lives: Google's own pages only.
URL_RE = re.compile(r"https://(?:docs|drive)\.google\.com/[A-Za-z0-9._~/%#?=&+:@!$'()*,;-]{1,280}")
MAX_FILES = 25
MAX_KEPT = 500
# The reporter sends every 15 minutes; an account not heard of in this long is stale.
STALE_SECONDS = 3600
MAX_ANSWER, DEFAULT_ANSWER = 500, 200
MAX_QUERY_CHARS = 100
SOURCES = ("google_drive",)

_L = lambda n: ("line", n)  # noqa: E731
_T, _B, _I = ("time",), ("bool",), ("int",)

# The payload allowlist (sessions.py PAYLOADS["documents.synced"]).
FILE = {"id": _L(200), "title": _L(200), "mime": _L(100), "bytes": _I, "modified": _T, "url": ("url",), "shared_drive": _B, "customer_data": _B}
PAYLOAD = {"account": _L(31), "pass": _L(16), "page": _I, "source": ("one", SOURCES), "files": ("list", MAX_FILES, FILE)}

# What a row is, for the screen, from its kind of file.
KINDS = (
    ("application/vnd.google-apps.document", "doc"), ("application/vnd.google-apps.spreadsheet", "sheet"),
    ("application/vnd.google-apps.presentation", "slides"), ("application/vnd.google-apps.form", "form"),
    ("application/vnd.google-apps.drawing", "drawing"), ("application/pdf", "pdf"), ("image/", "image"), ("video/", "video"), ("audio/", "audio"),
    ("text/", "text"), ("application/vnd.openxmlformats-officedocument.wordprocessingml", "doc"),
    ("application/vnd.openxmlformats-officedocument.spreadsheetml", "sheet"), ("application/vnd.openxmlformats-officedocument.presentationml", "slides"),
    ("application/zip", "archive"),
)


def kind_of(mime: str) -> str:
    for prefix, word in KINDS:
        if (mime or "").startswith(prefix):
            return word
    return "file"


def audience_of(account: str) -> str:
    """The company's default account is the company's; any other is a
    founder's own, for owners alone."""
    return "members" if account == DEFAULT_ACCOUNT else "owners"


def check_payload(kind: str, payload: dict, anchor: str, key: str) -> str:
    """'' when the event is the reporter's own shape, else the reason word."""
    if kind not in TYPES or anchor != ANCHOR:
        return "documents_events_need_the_documents_anchor"
    found = KEY_RE.fullmatch(key or "")
    if found is None:
        return "documents_key_not_valid"
    account = payload.get("account")
    if not isinstance(account, str) or not ACCOUNT_RE.fullmatch(account) or account != found.group(1):
        return "documents_key_names_another_account"
    if payload.get("pass") != found.group(2) or payload.get("page") != int(found.group(3)):
        return "documents_key_names_another_pass"
    seen = set()
    for item in payload.get("files") or []:
        if not FILE_ID_RE.fullmatch(item.get("id") or "") or not item.get("mime") or item.get("modified") is None:
            return "document_not_valid"
        if item["id"] in seen:
            return "document_twice"
        seen.add(item["id"])
        if item.get("url") is not None and not URL_RE.fullmatch(item["url"]):
            return "document_url_not_googles"
        if item.get("customer_data") and item.get("title") is not None:
            return "customer_document_has_no_title"
        if item.get("bytes") is not None and item["bytes"] < 0:
            return "document_not_valid"
    return ""


def _digest(item: dict) -> str:
    shown = {k: item.get(k) for k in ("title", "mime", "bytes", "modified", "url", "shared_drive", "customer_data")}
    return hashlib.sha256(json.dumps(shown, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()


def unchanged(conn, tenant_id: str, payload: dict) -> bool:
    """Every file of the event is held already as it is: not written again
    (the reporter reads an overlapping window each pass). An empty pass too."""
    files = payload.get("files") or []
    if not files:
        return True
    rows = conn.execute("SELECT file_id, digest FROM document_index WHERE tenant_id = %s AND account = %s AND file_id = ANY(%s)",
                        (tenant_id, payload["account"], [f["id"] for f in files])).fetchall()
    held = dict(rows)
    return all(held.get(f["id"]) == _digest(f) for f in files)


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def apply(conn, tenant_id: str, session_id: str, seq: int, payload: dict, now: datetime) -> dict:
    """Each file into the index, then the account trimmed to its newest MAX_KEPT."""
    account = payload["account"]
    audience = audience_of(account)
    for item in payload.get("files") or []:
        customer = bool(item.get("customer_data"))
        conn.execute(
            "INSERT INTO document_index (tenant_id, account, file_id, source, title, mime, bytes, modified_at, url, shared_drive, customer_data, audience, "
            "digest, session_id, seq, synced_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, account, file_id) DO UPDATE SET source = EXCLUDED.source, title = EXCLUDED.title, mime = EXCLUDED.mime, "
            "bytes = EXCLUDED.bytes, modified_at = EXCLUDED.modified_at, url = EXCLUDED.url, shared_drive = EXCLUDED.shared_drive, "
            "customer_data = EXCLUDED.customer_data, audience = EXCLUDED.audience, digest = EXCLUDED.digest, session_id = EXCLUDED.session_id, "
            "seq = EXCLUDED.seq, synced_at = EXCLUDED.synced_at",
            (tenant_id, account, item["id"], payload.get("source") or SOURCES[0], None if customer else item.get("title"), item["mime"], item.get("bytes"),
             _time(item["modified"]), item.get("url"), bool(item.get("shared_drive")), customer, audience, _digest(item), session_id, seq, now))
    conn.execute("DELETE FROM document_index WHERE tenant_id = %s AND account = %s AND file_id NOT IN ("
                 "SELECT file_id FROM document_index WHERE tenant_id = %s AND account = %s ORDER BY modified_at DESC, file_id LIMIT %s)",
                 (tenant_id, account, tenant_id, account, MAX_KEPT))
    return payload


# ------------------------------------------------------------------ reading

def _iso(moment):
    return moment.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def check_query(q: dict) -> dict | None:
    """The route's `q`, `account` and `limit`, checked; None when not valid."""
    text = (q.get("q") or "").strip()
    if len(text) > MAX_QUERY_CHARS or re.search(r"[\x00-\x1f\x7f]", text):
        return None
    account = q.get("account") or None
    if account is not None and not ACCOUNT_RE.fullmatch(account):
        return None
    limit = q.get("limit") or str(DEFAULT_ANSWER)
    if not re.fullmatch(r"[1-9][0-9]{0,2}", limit) or int(limit) > MAX_ANSWER:
        return None
    return {"q": text, "account": account, "limit": int(limit)}


def one(conn, tenant, role: str | None, wanted: dict) -> tuple:
    """(documents, accounts) of one company as `role` may see them."""
    where, values = ["tenant_id = %s"], [tenant.id]
    if role != "owner":
        # A founder's named account: owners alone (fail closed: any other role, or none).
        where.append("audience = 'members'")
    # Every account the reader may see, whatever the filter, so the screen can offer them.
    accounts = conn.execute("SELECT account, count(*), max(synced_at), bool_or(audience = 'owners') FROM document_index WHERE " + " AND ".join(where)
                            + " GROUP BY account ORDER BY account", tuple(values)).fetchall()
    if wanted["account"]:
        where.append("account = %s")
        values.append(wanted["account"])
    if wanted["q"]:
        # Title search, case ignored; a customer-marked file has no title and is never found.
        where.append("title ILIKE %s")
        values.append("%" + wanted["q"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    rows = conn.execute(
        "SELECT account, file_id, source, title, mime, bytes, modified_at, url, shared_drive, customer_data, audience, synced_at FROM document_index WHERE "
        + " AND ".join(where) + " ORDER BY modified_at DESC, file_id LIMIT %s", tuple(values) + (wanted["limit"] + 1,)).fetchall()
    documents = [{"company": tenant.slug, "account": r[0], "id": r[1], "source": r[2], "title": r[3], "kind": kind_of(r[4]), "mime": r[4], "bytes": r[5],
                  "modified": _iso(r[6]), "url": r[7], "shared_drive": r[8], "customer_data": r[9], "owners_only": r[10] == "owners",
                  "synced_at": _iso(r[11])} for r in rows]
    listed = [{"company": tenant.slug, "account": a, "documents": n, "synced_at": _iso(at), "owners_only": bool(o)} for a, n, at, o in accounts]
    return documents, listed


def view(pool, tenants: list, wanted: dict, now: datetime, as_tenant) -> dict:
    """Every company the reader may read, each under its own row-level
    security, merged newest first; `truncated` when more matched than `limit`."""
    documents, accounts = [], []
    for tenant, role in tenants:
        with pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            found, listed = one(conn, tenant, role, wanted)
        documents += found
        accounts += listed
    documents.sort(key=lambda d: (d["modified"] or "", d["company"], d["id"]), reverse=True)
    truncated = len(documents) > wanted["limit"]
    return {"companies": [{"slug": t.slug, "name": t.name or t.slug, "role": role, "color": t.color} for t, role in tenants],
            "accounts": accounts, "documents": documents[:wanted["limit"]], "shown": min(len(documents), wanted["limit"]), "truncated": truncated,
            "query": {"q": wanted["q"] or None, "account": wanted["account"], "limit": wanted["limit"]}, "generated_at": _iso(now)}
