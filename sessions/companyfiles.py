"""Company Files (docs/sessions.md, "Company Files"):
every company's files in one place, grouped for people.

Three kinds of item, each indexed where it lives and never copied: a Google
Drive file of a connected account (`document_index`, documents.py), a
Dossier or page of the company (`page`), and a founders' call (its standing
session `call:<date>`). The broker's files keeper reads the items without a
note (`GET /v1/documents/keep/wanted`, writers' port), reads each where the
lab may, and sends `documents.kept` into `documents:lab`: the company's smart
groups (by part of the company, project or meeting) and one note per item
(what it is in one line, its groups, important or not, an archive candidate
or not). People rename, pin and hide groups and pin, mark important, keep or
regroup an item (`POST /v1/t/{company}/files/...`); the keeper never writes
over a person's mark or name. The broker's archive job asks which candidates
are due (`GET /v1/documents/archive/due`), moves them into an "Archive"
folder of the same Drive (never a delete) and sends every result as
`documents.archived`, kept as the archive log.

`GET /v1/files` answers every company the person belongs to, each under its
own row-level security: the places files live, the groups, the items with
their notes and marks, the counts and the archive log. Who sees a Drive row
is documents.py's rule (a founder's named account: owners alone); a page
keeps its own audience; a file marked as customer data has no title and no
note, and is never sent to the keeper. Standard library only (psycopg is the
caller's).
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

import documents as D

KEPT, ARCHIVED = D.KEPT, D.ARCHIVED
SOURCES = ("google_drive", "page", "call")
GROUP_KINDS = ("part", "project", "meeting")
RESULTS = ("moved", "refused", "skipped")
VIEWS = ("everything", "important", "pinned", "new", "archive")
GROUP_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
ICON_RE = re.compile(r"[a-z]{1,20}")
PAGE_ID_RE = re.compile(r"pg_[0-9a-hjkmnp-tv-z]{26}")
CALL_ID_RE = re.compile(r"call:[0-9]{4}-[0-9]{2}-[0-9]{2}")
PLACE_RE = re.compile(r"drive:[a-z][a-z0-9-]{0,30}|dossiers|meetings|channels|claude")
MAX_GROUPS, MAX_NOTES, MAX_MOVES = 40, 40, 25
# The keeper's merges of its own groups whose meanings overlap (one into another), at most this many an event.
MAX_MERGES = 20
MAX_WANTED, DEFAULT_WANTED = 60, 40
MAX_DUE, DEFAULT_DUE = 100, 50
GRACE_DAYS = 7
MAX_ANSWER, DEFAULT_ANSWER = 2000, 500
NEW_DAYS = 7
LOG_SHOWN = 20
SAMPLES = 5            # titles the report gives per group
CREDENTIAL_WHAT = "Credential file: not opened by any agent, never archived"
PATH_DEPTH = 8
MEETINGS_FOLDER, CLAUDE_FOLDER = "Meet Recordings", "Claude conversations"
# Previews (migration 104): Drive's own thumbnail, fetched by the broker's thumbnail job with the
# company's connection and kept here; a Dossier's preview drawn by the apps from its layout.
THUMB_TYPES = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff", "image/webp": b"RIFF"}
THUMB_MAX_BYTES = 64 * 1024
MAX_THUMBS_A_POST = 5
# The route's largest valid body: each picture in base64 (4 characters for 3 bytes), with its account, file id
# (200 characters at most), digest, type and their names (under 512 bytes), and the body's own few words. 430 KiB.
MAX_THUMBS_BODY_BYTES = MAX_THUMBS_A_POST * ((THUMB_MAX_BYTES + 2) // 3 * 4 + 512) + 1024
MAX_THUMBS_WANTED, DEFAULT_THUMBS_WANTED = 60, 30
REASON_CHARS = 100
PREVIEW_WIDGETS = 8
FOLDER_RE = re.compile(r"([a-z][a-z0-9-]{0,30}):([A-Za-z0-9_-]{10,200})")

_L = lambda n: ("line", n)  # noqa: E731
_B, _I = ("bool",), ("int",)
PAYLOADS = {
    KEPT: {"pass": _L(16), "page": _I,
           "groups": ("list", MAX_GROUPS, {"id": _L(40), "kind": ("one", GROUP_KINDS), "name": _L(60), "about": _L(200), "icon": _L(20)}),
           "notes": ("list", MAX_NOTES, {"source": ("one", SOURCES), "account": _L(31), "id": _L(200), "digest": _L(64), "what": _L(160),
                                         "groups": ("lines", 3, 40), "reasons": ("list", 3, {"group": _L(40), "why": _L(REASON_CHARS)}), "important": _B, "important_why": _L(140), "archive": _B,
                                         "archive_why": _L(140)}),
           "merges": ("list", MAX_MERGES, {"from": _L(40), "into": _L(40)})},
    ARCHIVED: {"account": _L(31), "pass": _L(16), "page": _I, "folder": _L(200),
               "moves": ("list", MAX_MOVES, {"id": _L(200), "from": _L(400), "result": ("one", RESULTS), "reason": _L(80)})},
}


def _item_id_ok(source: str, account, item_id) -> bool:
    if not isinstance(item_id, str):
        return False
    if source == "google_drive":
        return isinstance(account, str) and bool(D.ACCOUNT_RE.fullmatch(account)) and bool(D.FILE_ID_RE.fullmatch(item_id))
    if account not in (None, ""):
        return False
    return bool((PAGE_ID_RE if source == "page" else CALL_ID_RE).fullmatch(item_id))


def check_payload(kind: str, payload: dict, key: str) -> str:
    """'' when a keeper's or archive job's event is its own shape, else the reason word."""
    if kind == KEPT:
        found = D.KEPT_KEY_RE.fullmatch(key or "")
        if found is None:
            return "documents_key_not_valid"
        if payload.get("pass") != found.group(1) or payload.get("page") != int(found.group(2)):
            return "documents_key_names_another_pass"
        seen = set()
        for group in payload.get("groups") or []:
            if not GROUP_RE.fullmatch(group.get("id") or "") or not group.get("name") or group.get("kind") is None:
                return "document_group_not_valid"
            if group.get("icon") is not None and not ICON_RE.fullmatch(group["icon"]):
                return "document_group_not_valid"
            if group["id"] in seen:
                return "document_group_twice"
            seen.add(group["id"])
        seen = set()
        for note in payload.get("notes") or []:
            source = note.get("source")
            if source is None or not _item_id_ok(source, note.get("account"), note.get("id")):
                return "document_note_not_valid"
            if not re.fullmatch(r"[0-9a-f]{64}", note.get("digest") or ""):
                return "document_note_not_valid"
            if not all(GROUP_RE.fullmatch(g) for g in note.get("groups") or []):
                return "document_note_not_valid"
            where = (source, note.get("account") or "", note["id"])
            if where in seen:
                return "document_note_twice"
            seen.add(where)
        merged = set()
        for merge in payload.get("merges") or []:
            if not GROUP_RE.fullmatch(merge.get("from") or "") or not GROUP_RE.fullmatch(merge.get("into") or "") or merge["from"] == merge["into"]:
                return "document_merge_not_valid"
            if merge["from"] in merged:
                return "document_merge_twice"
            merged.add(merge["from"])
        if merged & {m["into"] for m in payload.get("merges") or []}:
            return "document_merge_chain"
        return ""
    if kind == ARCHIVED:
        found = D.ARCHIVED_KEY_RE.fullmatch(key or "")
        if found is None:
            return "documents_key_not_valid"
        if payload.get("account") != found.group(1):
            return "documents_key_names_another_account"
        if payload.get("pass") != found.group(2) or payload.get("page") != int(found.group(3)):
            return "documents_key_names_another_pass"
        if not D.FILE_ID_RE.fullmatch(payload.get("folder") or ""):
            return "document_archive_folder_not_valid"
        for move in payload.get("moves") or []:
            if not D.FILE_ID_RE.fullmatch(move.get("id") or "") or move.get("result") is None:
                return "document_move_not_valid"
        return ""
    return "documents_events_need_the_documents_anchor"


def apply(conn, tenant_id: str, kind: str, payload: dict, now: datetime) -> dict:
    """The keeper's groups and notes upserted (never a person's name, pin or
    hiding, never a person's group); the archive job's moves into the log."""
    if kind == KEPT:
        for g in payload.get("groups") or []:
            conn.execute(
                "INSERT INTO document_group (tenant_id, group_id, kind, name, about, icon, proposed_by, updated_by, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, 'keeper', 'keeper', %s) ON CONFLICT (tenant_id, group_id) DO UPDATE SET "
                # Its name and kind stay as they were first shown: a rename is a person's alone.
                "about = EXCLUDED.about, icon = EXCLUDED.icon, updated_at = EXCLUDED.updated_at "
                "WHERE document_group.proposed_by = 'keeper' AND NOT document_group.hidden",
                (tenant_id, g["id"], g["kind"], g["name"], g.get("about"), g.get("icon"), now))
        for n in payload.get("notes") or []:
            # Each group with the keeper's few words for it (the label's hint), in the note's order, each group once.
            said = {r.get("group"): " ".join(str(r.get("why") or "").split())[:REASON_CHARS] for r in n.get("reasons") or [] if isinstance(r, dict)}
            pairs = dict()
            for g in n.get("groups") or []:
                pairs.setdefault(g, said.get(g) or "")
            conn.execute(
                "INSERT INTO document_note (tenant_id, source, account, item_id, digest, what, groups, reasons, important, important_why, archive, "
                "archive_why, noted_at, by) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'keeper') "
                "ON CONFLICT (tenant_id, source, account, item_id) DO UPDATE SET digest = EXCLUDED.digest, what = EXCLUDED.what, "
                "groups = EXCLUDED.groups, reasons = EXCLUDED.reasons, important = EXCLUDED.important, important_why = EXCLUDED.important_why, "
                "archive = EXCLUDED.archive, archive_why = EXCLUDED.archive_why, "
                # An archive candidate's clock starts when it first became one, not at every note.
                "noted_at = CASE WHEN document_note.archive AND EXCLUDED.archive THEN document_note.noted_at ELSE EXCLUDED.noted_at END",
                (tenant_id, n["source"], n.get("account") or "", n["id"], n["digest"], n.get("what"), list(pairs), list(pairs.values()),
                 bool(n.get("important")), n.get("important_why"), bool(n.get("archive")), n.get("archive_why"), now))
        _merge(conn, tenant_id, payload.get("merges") or [], now)
        return payload
    for move in payload.get("moves") or []:
        row = conn.execute("SELECT title FROM document_index WHERE tenant_id = %s AND account = %s AND file_id = %s",
                           (tenant_id, payload["account"], move["id"])).fetchone()
        conn.execute("INSERT INTO document_archive_log (tenant_id, account, file_id, title, from_parent, to_folder, result, reason, at) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                     (tenant_id, payload["account"], move["id"], row[0] if row else None, move.get("from"), payload["folder"], move["result"],
                      move.get("reason"), now))
    return payload


def _merge(conn, tenant_id: str, merges: list, now: datetime) -> None:
    """The keeper's own groups folded into the one whose meaning they share:
    every note and person's mark that names one names the other instead, and
    the one folded away is hidden (its row kept, its name never reused). Never
    a group a person made, renamed, pinned or hid; never into a hidden one."""
    for merge in merges:
        old, new = merge["from"], merge["into"]
        # Both ends locked, in one order, and checked under the locks: a fold running beside this one waits.
        rows = {g: (by, renamed, pinned, hidden) for g, by, renamed, pinned, hidden in conn.execute(
            "SELECT group_id, proposed_by, renamed, pinned, hidden FROM document_group WHERE tenant_id = %s AND group_id = ANY(%s) "
            "ORDER BY group_id FOR UPDATE", (tenant_id, sorted({old, new}))).fetchall()}
        row, into = rows.get(old), rows.get(new)
        if row is None or into is None or into[3] or row[0] != "keeper" or row[1] is not None or row[2] or row[3]:
            continue
        # The files already in both: a person's removal of the folded one does not take the other away from them.
        both = {(s, a, i) for s, a, i in conn.execute(
            "SELECT source, account, item_id FROM document_note WHERE tenant_id = %s AND %s = ANY(groups) AND %s = ANY(groups)",
            (tenant_id, old, new)).fetchall()}
        for source, account, item, groups, reasons in conn.execute(
                "SELECT source, account, item_id, groups, reasons FROM document_note WHERE tenant_id = %s AND %s = ANY(groups) FOR UPDATE",
                (tenant_id, old)).fetchall():
            pairs: dict = {}
            for k, g in enumerate(groups):
                g = new if g == old else g
                why = reasons[k] if k < len(reasons) else ""
                if g not in pairs or (not pairs[g] and why):
                    pairs[g] = why
            conn.execute("UPDATE document_note SET groups = %s, reasons = %s WHERE tenant_id = %s AND source = %s AND account = %s AND item_id = %s",
                         (list(pairs), list(pairs.values()), tenant_id, source, account, item))
        for source, account, item, add, remove in conn.execute(
                "SELECT source, account, item_id, groups_add, groups_remove FROM document_mark WHERE tenant_id = %s "
                "AND (%s = ANY(groups_add) OR %s = ANY(groups_remove)) FOR UPDATE", (tenant_id, old, old)).fetchall():
            add = list(dict.fromkeys(new if g == old else g for g in add))
            keep_new = (source, account, item) in both and new not in remove
            remove = [g for g in dict.fromkeys(g for g in (new if g == old and not keep_new else g for g in remove) if g != old) if g not in add]
            conn.execute("UPDATE document_mark SET groups_add = %s, groups_remove = %s WHERE tenant_id = %s AND source = %s AND account = %s AND item_id = %s",
                         (add, remove, tenant_id, source, account, item))
        conn.execute("UPDATE document_group SET hidden = true, updated_by = 'keeper', updated_at = %s WHERE tenant_id = %s AND group_id = %s",
                     (now, tenant_id, old))


# ------------------------------------------------------------------ shared reads

def _iso(moment):
    return moment.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


def _sha(*parts) -> str:
    return hashlib.sha256("|".join("" if p is None else str(p) for p in parts).encode("utf-8")).hexdigest()


def _visible_folders(conn, tenant_id: str, owners: bool) -> dict:
    """{(account, folder id): (title, parent)} for every folder the reader may
    browse: its own audience the reader's, its name not one that closes it
    (secretpaths.py `closed_folder`), and every folder above it that the
    index holds browsable too, so a folder under one the reader may not see
    never shows as a top folder of its own."""
    rows = conn.execute("SELECT account, file_id, title, parent, audience FROM document_index WHERE tenant_id = %s AND folder", (tenant_id,)).fetchall()
    every = {(a, f): (t, p, aud) for a, f, t, p, aud in rows}
    verdict: dict = {}

    def open_(key, depth=0) -> bool:
        if key in verdict:
            return verdict[key]
        title, parent, audience = every[key]
        verdict[key] = False   # a loop in Drive's parents closes it
        ok = (owners or audience == "members") and not D.secretpaths.closed_folder(title)
        if ok and parent and (key[0], parent) in every and depth < PATH_DEPTH * 4:
            ok = open_((key[0], parent), depth + 1)
        verdict[key] = ok
        return ok

    return {k: (v[0], v[1]) for k, v in every.items() if open_(k)}


def _paths(conn, tenant_id: str, owners: bool, folders: dict | None = None) -> dict:
    """{(account, folder id): "Legal › Trademarks"} for every folder the reader may see."""
    if folders is None:
        rows = conn.execute("SELECT account, file_id, title, parent FROM document_index WHERE tenant_id = %s AND folder"
                            + ("" if owners else " AND audience = 'members'"), (tenant_id,)).fetchall()
        folders = {(a, f): (t, p) for a, f, t, p in rows}
    out = {}
    for (account, fid) in folders:
        names, at, seen = [], fid, set()
        while (account, at) in folders and at not in seen and len(names) < PATH_DEPTH:
            seen.add(at)
            title, parent = folders[(account, at)]
            names.append(title or "(withheld)")
            at = parent
        out[(account, fid)] = " › ".join(reversed(names))
    return out


def _items(conn, tenant, owners: bool) -> list:
    """Every item the reader may see in one company, each with its note's and mark's fields."""
    tid = tenant.id
    browsable = _visible_folders(conn, tid, owners)
    paths = _paths(conn, tid, owners)
    every_path = paths if owners else _paths(conn, tid, True)
    notes = {(s, a, i): r for s, a, i, *r in conn.execute(
        "SELECT source, account, item_id, digest, what, groups, important, important_why, archive, archive_why, noted_at, reasons FROM document_note "
        "WHERE tenant_id = %s", (tid,)).fetchall()}
    thumbs = {(a, f): (d, sha) for a, f, d, sha in conn.execute(
        "SELECT account, file_id, digest, sha256 FROM document_thumb WHERE tenant_id = %s", (tid,)).fetchall()}
    marks = {(s, a, i): r for s, a, i, *r in conn.execute(
        "SELECT source, account, item_id, pinned, important, keep, groups_add, groups_remove FROM document_mark WHERE tenant_id = %s", (tid,)).fetchall()}
    moved = {(a, f) for a, f in conn.execute("SELECT DISTINCT account, file_id FROM document_archive_log WHERE tenant_id = %s AND result = 'moved'",
                                              (tid,)).fetchall()}
    out = []
    drive = conn.execute(
        "SELECT account, file_id, title, mime, modified_at, created_at, url, parent, customer_data, audience, digest FROM document_index "
        "WHERE tenant_id = %s AND NOT folder" + ("" if owners else " AND audience = 'members'"), (tid,)).fetchall()
    for account, fid, title, mime, modified, created, url, parent, customer, audience, digest in drive:
        path = paths.get((account, parent), "") if parent else ""
        if parent and any(map(D.secretpaths.closed_folder, every_path.get((account, parent), "").split(" › "))):
            continue   # in a folder closed by its name: the index forgets it at the broker's next pass
        place = "meetings" if path.startswith(MEETINGS_FOLDER) else "claude" if CLAUDE_FOLDER in path else f"drive:{account}"
        thumb = thumbs.get((account, fid))
        out.append({"source": "google_drive", "account": account, "id": fid, "title": title, "kind": D.kind_of(mime), "mime": mime, "modified": modified,
                    "created": created, "url": url, "path": path, "place": place, "owners_only": audience == "owners", "customer_data": customer,
                    "moved": (account, fid) in moved, "note_digest": _sha(title, mime, _iso(modified)),
                    "folder": parent if (account, parent) in browsable else None,
                    "thumb": thumb[1][:16] if thumb and thumb[1] and thumb[0] == digest and thumb_allowed(title, mime, customer) else None,
                    "preview": None})
        if D.is_credential(title):
            out[-1]["kind"] = D.CREDENTIAL
    pages = conn.execute(
        "SELECT p.id, p.title, p.version, p.home_kind, p.updated_at, p.created_at, p.audience, p.about, p.topics, v.declaration->'widgets' FROM page p "
        "LEFT JOIN page_version v ON v.tenant_id = p.tenant_id AND v.page_id = p.id AND v.number = p.version "
        "WHERE p.tenant_id = %s AND p.deleted_at IS NULL AND p.template_for IS NULL" + ("" if owners else " AND p.audience = 'members'"), (tid,)).fetchall()
    for pid, title, version, home, updated, created, audience, about, topics, widgets in pages:
        out.append({"source": "page", "account": "", "id": pid, "title": title, "kind": "dossier", "mime": None, "modified": updated, "created": created,
                    "url": None, "path": "", "place": "meetings" if home == "call" else "dossiers", "owners_only": audience == "owners",
                    "customer_data": False, "moved": False, "note_digest": _sha(title, version), "folder": None, "thumb": None,
                    "preview": _page_preview(about, topics, widgets)})
    calls = conn.execute(
        "SELECT s.anchor, w.title, s.updated_at, s.opened_at, s.audience FROM session s JOIN work w ON w.tenant_id = s.tenant_id AND w.id = s.work_id "
        "WHERE s.tenant_id = %s AND s.kind = 'call'" + ("" if owners else " AND s.audience = 'members'"), (tid,)).fetchall()
    for anchor, title, updated, opened, audience in calls:
        if not CALL_ID_RE.fullmatch(anchor or ""):
            continue
        name = title or f"Call {anchor[5:]}"
        out.append({"source": "call", "account": "", "id": anchor, "title": name, "kind": "call", "mime": None, "modified": updated, "created": opened,
                    "url": None, "path": "", "place": "meetings", "owners_only": audience == "owners", "customer_data": False, "moved": False,
                    "note_digest": _sha(name, anchor), "folder": None, "thumb": None, "preview": None})
    for item in out:
        note = notes.get((item["source"], item["account"], item["id"]))
        mark = marks.get((item["source"], item["account"], item["id"]))
        item["note"], item["mark"] = note, mark
    return out


def thumb_allowed(title, mime, customer) -> bool:
    """May a Drive file have a preview at all? Never customer data, a
    credential file, a call's notes or recording, or a folder."""
    return not customer and isinstance(title, str) and not D.is_credential(title) and not D.secretpaths.call_note(title) \
        and mime != "application/vnd.google-apps.folder"


def _page_preview(about, topics, widgets) -> dict:
    """What the apps draw a Dossier's small picture from: its one line, its
    topics and its first widgets' kinds, sizes and titles. Never a widget's
    contents."""
    shown = []
    for w in (widgets if isinstance(widgets, list) else [])[:PREVIEW_WIDGETS]:
        if isinstance(w, dict) and isinstance(w.get("kind"), str) and re.fullmatch(r"[a-z_]{1,30}", w["kind"]):
            title = w.get("title") if isinstance(w.get("title"), str) else ""
            shown.append({"kind": w["kind"], "size": w.get("size") if w.get("size") in ("small", "standard", "large", "wide") else "standard",
                          "title": " ".join(title.split())[:40] or None})
    return {"about": " ".join(about.split())[:160] if isinstance(about, str) and about.strip() else None,
            "topics": [t for t in (topics or []) if isinstance(t, str)][:5], "widgets": shown}


# ------------------------------------------------------------------ the broker's reads (writers' port)

def wanted(conn, tenant, limit: int) -> dict:
    """The items the keeper has no current note for, newest first (never a
    customer-marked file), and the groups so far."""
    items = [i for i in _items(conn, tenant, owners=True) if not i["customer_data"] and (i["note"] is None or i["note"][0] != i["note_digest"])]
    items.sort(key=lambda i: (i["modified"] or datetime.min.replace(tzinfo=timezone.utc), i["id"]), reverse=True)
    return {"groups": _groups(conn, tenant.id), "items": [
        {"source": i["source"], "account": i["account"], "id": i["id"], "title": i["title"], "kind": i["kind"], "mime": i["mime"], "path": i["path"],
         "modified": _iso(i["modified"]), "digest": i["note_digest"]} for i in items[:limit]]}


def _groups(conn, tenant_id: str) -> list:
    counts = dict(conn.execute("SELECT g, count(*) FROM document_note, unnest(groups) AS g WHERE tenant_id = %s GROUP BY g", (tenant_id,)).fetchall())
    rows = conn.execute("SELECT group_id, kind, name, about, icon, renamed, pinned, hidden, proposed_by FROM document_group WHERE tenant_id = %s "
                        "ORDER BY group_id", (tenant_id,)).fetchall()
    return [{"id": g, "kind": k, "name": n, "about": a, "icon": i, "renamed": r, "pinned": p, "hidden": h, "proposed_by": by, "files": counts.get(g, 0)}
            for g, k, n, a, i, r, p, h, by in rows]


def archive_due(conn, tenant, account: str, limit: int, grace_days: int, now: datetime) -> dict:
    """An account's archive candidates the job may move now: noted as one at
    least `grace_days` ago, not important, not pinned, kept or marked
    important by a person, never customer data or a folder, and not moved
    or skipped before."""
    rows = conn.execute(
        "SELECT d.file_id, d.title, d.parent, n.noted_at, n.archive_why FROM document_note n JOIN document_index d ON d.tenant_id = n.tenant_id "
        "AND d.account = n.account AND d.file_id = n.item_id WHERE n.tenant_id = %s AND n.source = 'google_drive' AND n.account = %s AND n.archive "
        "AND NOT n.important AND n.noted_at <= %s AND NOT d.customer_data AND NOT d.folder "
        "AND NOT EXISTS (SELECT 1 FROM document_mark m WHERE m.tenant_id = n.tenant_id AND m.source = n.source AND m.account = n.account "
        "AND m.item_id = n.item_id AND (m.keep OR m.pinned OR m.important IS TRUE)) "
        "AND NOT EXISTS (SELECT 1 FROM document_archive_log l WHERE l.tenant_id = n.tenant_id AND l.account = n.account AND l.file_id = n.item_id "
        "AND l.result IN ('moved', 'skipped')) ORDER BY n.noted_at, d.file_id LIMIT %s",
        (tenant.id, account, now - timedelta(days=grace_days), MAX_DUE * 10)).fetchall()
    paths = _paths(conn, tenant.id, True)
    items = [{"id": f, "title": t, "parent": p, "path": paths.get((account, p), ""), "noted_at": _iso(at), "archive_why": why} for f, t, p, at, why in rows]
    # Never a credential file, nor one in a folder closed by its name (the broker checks both again in Drive).
    return {"folder_name": "Archive", "items": [i for i in items if not D.is_credential(i["title"])
                                                and not any(map(D.secretpaths.closed_folder, i["path"].split(" › ")))][:limit]}


def _owners_call(item: dict) -> bool:
    """A call's notes: counted for the coordinator, never named to it."""
    return bool(item["owners_only"]) and D.secretpaths.call_note(item["title"])


def check_report_query(q: dict | None) -> list | None:
    """The report's `accounts`: one to ten account names."""
    names = (q or {}).get("accounts", "").split(",")
    return names if 1 <= len(names) <= 10 and all(D.ACCOUNT_RE.fullmatch(n) for n in names) else None


def report(conn, tenant, accounts: list) -> dict:
    """Company Files in numbers, for the coordinator's check (`GET
    /v1/documents/keep/report`, writers' port): what is indexed of the
    accounts named, how many items have a note and a group, and each group
    with a few of its titles. Never a customer file's title, a link or an id."""
    items = [i for i in _items(conn, tenant, owners=True) if i["source"] != "google_drive" or i["account"] in accounts]
    shown = [_shown(i, tenant.slug, datetime.now(timezone.utc)) for i in items]
    synced = dict(conn.execute("SELECT account, max(synced_at) FROM document_index WHERE tenant_id = %s GROUP BY account", (tenant.id,)).fetchall())
    drive = [i for i in shown if i["source"] == "google_drive"]
    groups = []
    for g in _groups(conn, tenant.id):
        members = [i for i in shown if g["id"] in i["groups"]]
        if members:
            groups.append({"name": g["renamed"] or g["name"], "kind": g["kind"], "about": g["about"], "files": len(members),
                           "samples": [{"title": i["title"], "what": i["what"]} for i in members if i["title"] and not _owners_call(i)][:SAMPLES]})
    groups.sort(key=lambda g: (-g["files"], g["name"]))
    return {"accounts": [{"account": a, "files": sum(1 for i in drive if i["account"] == a), "synced_at": _iso(synced.get(a))} for a in accounts],
            "dossiers": sum(1 for i in shown if i["source"] == "page"), "calls": sum(1 for i in shown if i["source"] == "call"),
            "items": len(shown), "noted": sum(1 for i in shown if i["what"]), "grouped": sum(1 for i in shown if i["groups"]),
            "credentials": [{"title": i["title"], "account": i["account"]} for i in shown if i["kind"] == D.CREDENTIAL],
            "customer_data": sum(1 for i in shown if i["customer_data"]), "archive_candidates": sum(1 for i in shown if i["archive_candidate"]), "groups": groups}


def thumbs_wanted(conn, tenant, limit: int) -> dict:
    """The Drive files the broker's thumbnail job should fetch a preview for:
    no row yet, or a row for an older digest; newest first. Never customer
    data, a credential file, a call's notes, a folder, or a file in a folder
    closed by its name."""
    held = {(a, f): d for a, f, d in conn.execute("SELECT account, file_id, digest FROM document_thumb WHERE tenant_id = %s", (tenant.id,)).fetchall()}
    rows = conn.execute("SELECT account, file_id, title, mime, parent, digest, modified_at FROM document_index WHERE tenant_id = %s AND NOT folder "
                        "AND NOT customer_data ORDER BY modified_at DESC, file_id", (tenant.id,)).fetchall()
    paths, out = None, []
    for account, fid, title, mime, parent, digest, modified in rows:
        if held.get((account, fid)) == digest or not thumb_allowed(title, mime, False):
            continue
        if parent:
            paths = paths if paths is not None else _paths(conn, tenant.id, True)
            if any(map(D.secretpaths.closed_folder, paths.get((account, parent), "").split(" › "))):
                continue
        out.append({"account": account, "id": fid, "mime": mime, "digest": digest, "modified": _iso(modified)})
        if len(out) >= limit:
            break
    return {"items": out}


def check_thumbs_query(q: dict | None) -> int | None:
    if q is None:
        return None
    limit = q.get("limit") or str(DEFAULT_THUMBS_WANTED)
    return int(limit) if re.fullmatch(r"[1-9][0-9]?", limit) and int(limit) <= MAX_THUMBS_WANTED else None


def thumbs_put(conn, tenant, data, now: datetime) -> dict:
    """The thumbnail job's previews: {thumbs: [{account, id, digest,
    content_type, data (base64)} or {account, id, digest, none: true}]}, at
    most MAX_THUMBS_A_POST. Each is held to its index row (the same digest,
    still allowed a preview) and its bytes to their type; a refused one is
    named in the answer, the rest are kept."""
    import base64
    if not isinstance(data, dict) or set(data) - {"schema", "thumbs"} or not isinstance(data.get("thumbs"), list) \
            or not 1 <= len(data["thumbs"]) <= MAX_THUMBS_A_POST:
        raise Refused(400, "thumbs_not_valid")
    kept, refused = 0, []
    for t in data["thumbs"]:
        if not isinstance(t, dict) or set(t) - {"account", "id", "digest", "content_type", "data", "none"} \
                or not D.ACCOUNT_RE.fullmatch(str(t.get("account") or "")) or not D.FILE_ID_RE.fullmatch(str(t.get("id") or "")) \
                or not re.fullmatch(r"[0-9a-f]{64}", str(t.get("digest") or "")):
            raise Refused(400, "thumb_not_valid")
        row = conn.execute("SELECT title, mime, customer_data, digest, folder FROM document_index WHERE tenant_id = %s AND account = %s AND file_id = %s",
                           (tenant.id, t["account"], t["id"])).fetchone()
        if row is None or row[3] != t["digest"] or row[4] or not thumb_allowed(row[0], row[1], row[2]):
            refused.append({"account": t["account"], "id": t["id"], "reason": "gone_or_changed" if row is None or row[3] != t["digest"] else "no_preview_allowed"})
            continue
        raw, kind = None, None
        if t.get("none") is not True:
            kind = t.get("content_type")
            try:
                raw = base64.b64decode(t.get("data") or "", validate=True) if isinstance(t.get("data"), str) and len(t["data"]) <= THUMB_MAX_BYTES * 4 // 3 + 8 else b""
            except ValueError:
                raw = b""
            magic = THUMB_TYPES.get(kind)
            if magic is None or not 1 <= len(raw) <= THUMB_MAX_BYTES or not raw.startswith(magic) or (kind == "image/webp" and raw[8:12] != b"WEBP"):
                refused.append({"account": t["account"], "id": t["id"], "reason": "not_an_image"})
                continue
        conn.execute("INSERT INTO document_thumb (tenant_id, account, file_id, digest, content_type, data, sha256, fetched_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
                     "ON CONFLICT (tenant_id, account, file_id) DO UPDATE SET digest = EXCLUDED.digest, content_type = EXCLUDED.content_type, "
                     "data = EXCLUDED.data, sha256 = EXCLUDED.sha256, fetched_at = EXCLUDED.fetched_at",
                     (tenant.id, t["account"], t["id"], t["digest"], kind, raw, hashlib.sha256(raw).hexdigest() if raw else None, now))
        kept += 1
    return {"kept": kept, "refused": refused}


def thumb(conn, tenant, role: str | None, account: str, file_id: str):
    """One preview for a person: (content type, bytes, sha256) or None, under
    the index's own rule (a founder's account's files: owners alone), for the
    file as it is now, and never one in a folder closed by its name."""
    if not D.ACCOUNT_RE.fullmatch(account or "") or not D.FILE_ID_RE.fullmatch(file_id or ""):
        return None
    row = conn.execute(
        "SELECT t.content_type, t.data, t.sha256, d.title, d.mime, d.customer_data, d.audience, d.parent FROM document_thumb t JOIN document_index d "
        "ON d.tenant_id = t.tenant_id AND d.account = t.account AND d.file_id = t.file_id AND d.digest = t.digest "
        "WHERE t.tenant_id = %s AND t.account = %s AND t.file_id = %s AND t.data IS NOT NULL AND NOT d.folder", (tenant.id, account, file_id)).fetchone()
    if row is None:
        return None
    kind, data, sha, title, mime, customer, audience, parent = row
    if (audience == "owners" and role != "owner") or not thumb_allowed(title, mime, customer):
        return None
    if parent and any(map(D.secretpaths.closed_folder, _paths(conn, tenant.id, True).get((account, parent), "").split(" › "))):
        return None
    return kind, bytes(data), sha


def check_wanted_query(q: dict | None) -> int | None:
    if q is None:
        return None
    limit = q.get("limit") or str(DEFAULT_WANTED)
    return int(limit) if re.fullmatch(r"[1-9][0-9]?", limit) and int(limit) <= MAX_WANTED else None


def check_due_query(q: dict | None) -> dict | None:
    if q is None or not D.ACCOUNT_RE.fullmatch(q.get("account") or ""):
        return None
    limit, grace = q.get("limit") or str(DEFAULT_DUE), q.get("grace_days") or str(GRACE_DAYS)
    if not re.fullmatch(r"[1-9][0-9]{0,2}", limit) or int(limit) > MAX_DUE or not re.fullmatch(r"0|[1-9][0-9]?", grace) or int(grace) > 90:
        return None
    return {"account": q["account"], "limit": int(limit), "grace_days": int(grace)}


# ------------------------------------------------------------------ people's read

def check_query(q: dict | None) -> dict | None:
    """`GET /v1/files`'s `q`, `group`, `place`, `view` and `limit`; None when not valid."""
    if q is None:
        return None
    text = (q.get("q") or "").strip()
    if len(text) > D.MAX_QUERY_CHARS or re.search(r"[\x00-\x1f\x7f]", text):
        return None
    group, place, view = q.get("group") or None, q.get("place") or None, q.get("view") or "everything"
    if (group is not None and not GROUP_RE.fullmatch(group)) or (place is not None and not PLACE_RE.fullmatch(place)) or view not in VIEWS:
        return None
    folder = None
    if q.get("folder"):
        found = FOLDER_RE.fullmatch(q["folder"])
        if found is None:
            return None
        folder = (found.group(1), found.group(2))
    limit = q.get("limit") or str(DEFAULT_ANSWER)
    if not re.fullmatch(r"[1-9][0-9]{0,3}", limit) or int(limit) > MAX_ANSWER:
        return None
    return {"q": text, "group": group, "place": place, "view": view, "limit": int(limit), "folder": folder}


def _labels(groups: list, note_groups, reasons, add, known: dict) -> list:
    """The item's groups as labels: name (a person's rename first), kind,
    icon, the keeper's few words for it and who put it there."""
    why = dict(zip(note_groups or [], reasons or []))
    out = []
    for g in groups:
        info = known.get(g)
        if info is None or info["hidden"]:
            continue
        keeper = g in (note_groups or []) and g not in (add or [])
        out.append({"id": g, "name": info["renamed"] or info["name"], "kind": info["kind"], "icon": info["icon"],
                    "why": (why.get(g) or None) if keeper else None, "by": "keeper" if keeper else "person"})
    return out


def _shown(item: dict, company: str, now: datetime, known: dict | None = None) -> dict:
    note, mark = item["note"], item["mark"]
    digest, what, note_groups, important, important_why, archive, archive_why, noted_at, reasons = note or (None, None, [], False, None, False, None, None, [])
    groups = note_groups
    pinned, m_important, keep, add, remove = mark or (False, None, False, [], [])
    customer = item["customer_data"]
    important = m_important if m_important is not None else important
    if item["kind"] == D.CREDENTIAL:
        what, important, important_why, archive = CREDENTIAL_WHAT, True, "Keep it safe: its place is the company's vault, not a Drive", False
    groups = [g for g in list(dict.fromkeys(list(groups or []) + list(add or []))) if g not in (remove or [])]
    candidate = bool(archive) and not keep and not pinned and not important and not item["moved"]
    return {"company": company, "source": item["source"], "account": item["account"] or None, "id": item["id"], "title": item["title"],
            "kind": item["kind"], "mime": item["mime"], "modified": _iso(item["modified"]), "created": _iso(item["created"]), "url": item["url"],
            "path": item["path"], "place": item["place"], "owners_only": item["owners_only"], "customer_data": customer,
            "what": None if customer else what, "groups": groups, "important": bool(important), "important_why": important_why if important else None,
            "pinned": bool(pinned), "keep": bool(keep), "archive_candidate": candidate, "archive_why": archive_why if candidate else None,
            "archive_due": (noted_at + timedelta(days=GRACE_DAYS)).date().isoformat() if candidate and noted_at else None,
            "archived": item["moved"], "new": bool(item["modified"] and item["modified"] >= now - timedelta(days=NEW_DAYS)),
            "folder": item.get("folder"), "preview": item.get("preview"),
            "thumb": f"/v1/t/{company}/files/thumb/{item['account']}/{item['id']}?v={item['thumb']}" if item.get("thumb") and not customer else None,
            "labels": _labels(groups, note_groups, reasons, add, known or {})}


def _label(tenant, account: str) -> str:
    name = tenant.name or tenant.slug
    if account == D.DEFAULT_ACCOUNT:
        return f"{name} · company"
    return f"{name} · " + ("VECTOR" if account == "vector" else account.replace("-", " ").title())


def one(conn, tenant, role: str | None, wanted_q: dict, now: datetime) -> dict:
    owners = role == "owner"
    company = tenant.slug
    found = _items(conn, tenant, owners)
    every_group = _groups(conn, tenant.id)
    known = {g["id"]: g for g in every_group}
    items = [_shown(i, company, now, known) for i in found]
    accounts = conn.execute("SELECT account, count(*) FILTER (WHERE NOT folder), max(synced_at), bool_or(audience = 'owners') FROM document_index "
                            "WHERE tenant_id = %s" + ("" if owners else " AND audience = 'members'") + " GROUP BY account ORDER BY account",
                            (tenant.id,)).fetchall()
    places = [{"company": company, "place": f"drive:{a}", "label": _label(tenant, a), "account": a,
               "documents": sum(1 for i in items if i["place"] == f"drive:{a}"), "synced_at": _iso(at), "owners_only": bool(o)} for a, _n, at, o in accounts]
    for place, label in (("dossiers", "Dossiers and pages"), ("meetings", "Meeting notes"), ("claude", "Claude imports"), ("channels", "Shared in channels")):
        places.append({"company": company, "place": place, "label": label, "account": None, "documents": sum(1 for i in items if i["place"] == place),
                       "synced_at": None, "owners_only": False})
    groups = []
    for g in every_group:
        members = [i for i in items if g["id"] in i["groups"]]
        # The keeper names a group and says why from every file in it, owners' ones too: a reader who does not see them
        # all gets no `about`, and one who sees none of them does not learn the group is there.
        hides = not owners and g["files"] > sum(1 for i in found if i["note"] and g["id"] in (i["note"][2] or []))
        if not owners and not members and g["proposed_by"] == "keeper":
            continue
        groups.append({"company": company, "id": g["id"], "kind": g["kind"], "name": g["renamed"] or g["name"], "about": None if hides else g["about"], "icon": g["icon"],
                       "pinned": g["pinned"], "hidden": g["hidden"], "proposed_by": g["proposed_by"], "files": len(members),
                       "by_company": {company: len(members)}, "important": sum(1 for i in members if i["important"])})
    log = conn.execute("SELECT l.account, l.title, l.result, l.reason, l.at FROM document_archive_log l WHERE l.tenant_id = %s"
                       + ("" if owners else " AND l.account = %s") + " ORDER BY l.at DESC, l.id DESC LIMIT %s",
                       (tenant.id, LOG_SHOWN) if owners else (tenant.id, D.DEFAULT_ACCOUNT, LOG_SHOWN)).fetchall()
    noted = [i for i in items if i["what"] is not None or i["groups"]]
    last = conn.execute("SELECT max(noted_at) FROM document_note WHERE tenant_id = %s", (tenant.id,)).fetchone()[0]
    keeper = {"company": company, "noted": len(noted), "waiting": sum(1 for i in items if not i["customer_data"]) - len(noted), "last_pass": _iso(last)}
    return {"items": items, "places": places, "groups": groups, "keeper": keeper, "folders": _folder_list(conn, tenant, owners, items),
            "log": [{"company": company, "account": a, "title": t if owners or not D.secretpaths.call_note(t) else None, "result": r, "reason": why, "at": _iso(at)} for a, t, r, why, at in log]}


def _folder_list(conn, tenant, owners: bool, items: list) -> list:
    """Every Drive folder the reader may browse, each with its parent, its
    path and how many of the reader's files and folders sit directly in it."""
    browsable = _visible_folders(conn, tenant.id, owners)
    paths = _paths(conn, tenant.id, owners, browsable)
    files: dict = {}
    for i in items:
        if i["source"] == "google_drive" and i["folder"]:
            files[(i["account"], i["folder"])] = files.get((i["account"], i["folder"]), 0) + 1
    under: dict = {}
    for (account, _fid), (_title, parent) in browsable.items():
        if parent and (account, parent) in browsable:
            under[(account, parent)] = under.get((account, parent), 0) + 1
    rows = conn.execute("SELECT account, file_id, audience FROM document_index WHERE tenant_id = %s AND folder", (tenant.id,)).fetchall()
    audience = {(a, f): aud for a, f, aud in rows}
    out = [{"company": tenant.slug, "account": account, "id": fid, "name": title or "(no name)",
            "parent": parent if parent and (account, parent) in browsable else None, "path": paths.get((account, fid), title or ""),
            "files": files.get((account, fid), 0), "folders": under.get((account, fid), 0), "owners_only": audience.get((account, fid)) == "owners"}
           for (account, fid), (title, parent) in browsable.items()]
    out.sort(key=lambda f: (f["account"], f["path"].lower(), f["id"]))
    return out


def _keep(item: dict, wanted_q: dict) -> bool:
    view = wanted_q["view"]
    if view == "important" and not item["important"] or view == "pinned" and not item["pinned"]:
        return False
    if view == "new" and not item["new"] or view == "archive" and not (item["archive_candidate"] or item["archived"]):
        return False
    if wanted_q["group"] and wanted_q["group"] not in item["groups"]:
        return False
    if wanted_q["place"] and item["place"] != wanted_q["place"]:
        return False
    if wanted_q.get("folder") and (item["source"] != "google_drive" or (item["account"], item["folder"]) != wanted_q["folder"]):
        return False
    if wanted_q["q"]:
        words = wanted_q["q"].lower()
        if not item["title"] or (words not in item["title"].lower() and words not in (item["what"] or "").lower()):
            return False
    return True


def view(pool, tenants: list, wanted_q: dict, now: datetime, as_tenant) -> dict:
    """Every company the reader may read, each under its own row-level
    security; items newest first, `truncated` when more matched than `limit`.
    Places, groups and counts cover every item the reader may see, whatever
    the filters."""
    items, places, groups, keeper, log, folders = [], [], [], [], [], []
    for tenant, role in tenants:
        with pool.connection() as conn, conn.transaction():
            as_tenant(conn, tenant.id)
            found = one(conn, tenant, role, wanted_q, now)
        items += found["items"]
        places += found["places"]
        folders += found["folders"]
        groups += found["groups"]
        keeper.append(found["keeper"])
        log += found["log"]
    counts = {"everything": len(items), "important": sum(i["important"] for i in items), "pinned": sum(i["pinned"] for i in items),
              "new": sum(i["new"] for i in items), "archive": sum(i["archive_candidate"] for i in items)}
    matched = [i for i in items if _keep(i, wanted_q)]
    matched.sort(key=lambda i: (i["modified"] or "", i["company"], i["id"]), reverse=True)
    log.sort(key=lambda e: e["at"] or "", reverse=True)
    return {"companies": [{"slug": t.slug, "name": t.name or t.slug, "role": role, "color": t.color} for t, role in tenants],
            "places": places, "groups": groups, "folders": folders, "items": matched[:wanted_q["limit"]], "counts": counts, "archive_log": log[:LOG_SHOWN],
            "keeper": keeper, "shown": min(len(matched), wanted_q["limit"]), "truncated": len(matched) > wanted_q["limit"],
            "query": {**{k: (wanted_q[k] or None) if k != "limit" else wanted_q[k] for k in ("q", "group", "place", "view", "limit")},
                      "folder": ":".join(wanted_q["folder"]) if wanted_q.get("folder") else None},
            "generated_at": _iso(now)}


# ------------------------------------------------------------------ people's marks

class Refused(Exception):
    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status, self.reason = status, reason


def _name(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 60 or re.search(r"[\x00-\x1f\x7f]", value):
        raise Refused(400, f"{where}_not_valid")
    return " ".join(value.split())


def group_new(conn, tenant, data: dict, sub: str, now: datetime) -> dict:
    """A person's own group: its id from its name, `proposed_by: person`."""
    if set(data) - {"schema", "name", "kind"} or data.get("kind", "part") not in GROUP_KINDS:
        raise Refused(400, "bad_request")
    name = _name(data.get("name"), "name")
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "group"
    group_id, n = slug, 1
    while conn.execute("SELECT 1 FROM document_group WHERE tenant_id = %s AND group_id = %s", (tenant.id, group_id)).fetchone():
        n += 1
        group_id = f"{slug[:36]}-{n}"
    conn.execute("INSERT INTO document_group (tenant_id, group_id, kind, name, proposed_by, updated_by, updated_at) VALUES (%s, %s, %s, %s, 'person', %s, %s)",
                 (tenant.id, group_id, data.get("kind", "part"), name, sub, now))
    return {"company": tenant.slug, "id": group_id, "name": name, "kind": data.get("kind", "part"), "proposed_by": "person"}


def group_change(conn, tenant, group_id: str, data: dict, sub: str, now: datetime) -> dict:
    """Rename (null gives back the keeper's name), pin or hide a group."""
    if not GROUP_RE.fullmatch(group_id) or set(data) - {"schema", "name", "pinned", "hidden"} or not set(data) - {"schema"}:
        raise Refused(400, "bad_request")
    for flag in ("pinned", "hidden"):
        if flag in data and not isinstance(data[flag], bool):
            raise Refused(400, f"{flag}_not_true_or_false")
    row = conn.execute("SELECT name, renamed, pinned, hidden, proposed_by FROM document_group WHERE tenant_id = %s AND group_id = %s FOR UPDATE",
                       (tenant.id, group_id)).fetchone()
    if row is None:
        raise Refused(404, "not_found")
    name, renamed, pinned, hidden, by = row
    if "name" in data:
        if data["name"] is None:
            renamed = None
        elif by == "person":
            name, renamed = _name(data["name"], "name"), None
        else:
            renamed = _name(data["name"], "name")
    pinned, hidden = data.get("pinned", pinned), data.get("hidden", hidden)
    conn.execute("UPDATE document_group SET name = %s, renamed = %s, pinned = %s, hidden = %s, updated_by = %s, updated_at = %s "
                 "WHERE tenant_id = %s AND group_id = %s", (name, renamed, pinned, hidden, sub, now, tenant.id, group_id))
    return {"company": tenant.slug, "id": group_id, "name": renamed or name, "pinned": pinned, "hidden": hidden}


def item_mark(conn, tenant, role: str, data: dict, sub: str, now: datetime) -> dict:
    """A person's pin, important, keep or group change on one item. An item
    only the owners see takes an owner's mark alone."""
    if set(data) - {"schema", "source", "account", "id", "pinned", "important", "keep", "add_group", "remove_group"}:
        raise Refused(400, "bad_request")
    source, account, item_id = data.get("source"), data.get("account") or "", data.get("id")
    if source not in SOURCES or not _item_id_ok(source, account, item_id):
        raise Refused(400, "item_not_valid")
    for flag in ("pinned", "keep"):
        if flag in data and not isinstance(data[flag], bool):
            raise Refused(400, f"{flag}_not_true_or_false")
    if "important" in data and data["important"] is not None and not isinstance(data["important"], bool):
        raise Refused(400, "important_not_true_or_false")
    for key in ("add_group", "remove_group"):
        if key in data and not (isinstance(data[key], str) and GROUP_RE.fullmatch(data[key])):
            raise Refused(400, f"{key}_not_valid")
    if source == "google_drive":
        row = conn.execute("SELECT audience FROM document_index WHERE tenant_id = %s AND account = %s AND file_id = %s AND NOT folder",
                           (tenant.id, account, item_id)).fetchone()
    elif source == "page":
        row = conn.execute("SELECT audience FROM page WHERE tenant_id = %s AND id = %s AND deleted_at IS NULL", (tenant.id, item_id)).fetchone()
    else:
        row = conn.execute("SELECT audience FROM session WHERE tenant_id = %s AND anchor = %s AND kind = 'call'", (tenant.id, item_id)).fetchone()
    if row is None or (row[0] == "owners" and role != "owner"):
        raise Refused(404, "not_found")
    current = conn.execute("SELECT pinned, important, keep, groups_add, groups_remove FROM document_mark WHERE tenant_id = %s AND source = %s "
                           "AND account = %s AND item_id = %s FOR UPDATE", (tenant.id, source, account, item_id)).fetchone()
    pinned, important, keep, add, remove = current or (False, None, False, [], [])
    pinned, keep = data.get("pinned", pinned), data.get("keep", keep)
    important = data["important"] if "important" in data else important
    add, remove = list(add or []), list(remove or [])
    if data.get("add_group"):
        add = list(dict.fromkeys(add + [data["add_group"]]))[-10:]
        remove = [g for g in remove if g != data["add_group"]]
    if data.get("remove_group"):
        remove = list(dict.fromkeys(remove + [data["remove_group"]]))[-10:]
        add = [g for g in add if g != data["remove_group"]]
    conn.execute("INSERT INTO document_mark (tenant_id, source, account, item_id, pinned, important, keep, groups_add, groups_remove, by, at) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, source, account, item_id) DO UPDATE SET "
                 "pinned = EXCLUDED.pinned, important = EXCLUDED.important, keep = EXCLUDED.keep, groups_add = EXCLUDED.groups_add, "
                 "groups_remove = EXCLUDED.groups_remove, by = EXCLUDED.by, at = EXCLUDED.at",
                 (tenant.id, source, account, item_id, pinned, important, keep, add, remove, sub, now))
    return {"company": tenant.slug, "source": source, "account": account or None, "id": item_id, "pinned": pinned, "important": important,
            "keep": keep, "groups_add": add, "groups_remove": remove}
