"""A Claude Team export made into company documents (docs/google.md,
"Claude's pages from the call").

When Claude was in a founders' call (a Claude Team account), what was said
to it and the pages it made stay in claude.ai unless exported. A founder
exports the Team's data (claude.ai, Organization settings > Data and
privacy > Export data) and drops the zip it mails a link to, or each of its
parts, or a loose JSON file of it, in the company's Claude folder: the Drive
folder its `google.json` names as `meet.claude_export_folder`. This keeper
looks there every POLL_SECONDS and, for each file it has not taken in that
version (Drive's checksum, else its modified time):

  * reads it in memory (claudeexport.read_export: no path is ever made from
    a member's name, every member capped), never one marked as customer
    data or outside the business's folders;
  * writes each conversation with anything said in it as a Google Doc in
    the folder's subfolder FOLDER_NAME ("Claude · <date> · <name>"): what
    was said as "Person" and "Claude", the pages Claude made as they stood
    last, secrets masked. A conversation already written in that version is
    not written again. The documents index lists them with the company's
    other documents (the Documents screen), as any file in its Drive;
  * matches each to a call: the business's calendar event with a Meet link
    (each account's primary calendar the meeting agent may use) that its
    messages fall in, or whose title its name holds within a day
    (claudeexport.belongs_span). The document names the call; the call's
    record names the document (google_desk.py `_claude_parts`, through
    `docs_for`), so the wrap-up, the call's page and its Meeting page link
    to it;
  * writes the export's artifacts list as one Doc (title, type, dates,
    link; the export has no artifact's text).

What is kept (`claude_imports.json` in the broker's state directory): per
business, the export files taken and their version, the folder made, and
per conversation its document's id and link, its first and last message
time, its name and the call it was matched to. Never a word it said. The
members' list of the export is counted and dropped: no name or address
of it reaches a document. One business's export is written to that
business's folder only, through its own sign-in. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import claudeexport

__all__ = ["ClaudeImports", "POLL_SECONDS", "FOLDER_NAME", "STATE_NAME", "MAX_EXPORT_BYTES", "MAX_DOCS_A_PASS"]

POLL_SECONDS = 900
STATE_NAME = "claude_imports.json"
FOLDER_NAME = "Claude conversations"
MAX_EXPORT_BYTES = 12 * 1024 * 1024        # google_desk.MAX_ANSWER_BYTES: a larger part is named, not read
MAX_EXPORT_FILES = 10
MAX_DOCS_A_PASS = 60                       # the rest the next pass: Drive's write quota is per user and minute
MAX_KEPT_DOCS = 20_000
CALENDAR_DAYS = 120                        # calls are looked for this far back
_ID_RE = re.compile(r"[A-Za-z0-9_-]{10,200}")
_UUID_RE = re.compile(r"[A-Za-z0-9-]{8,80}")
_LIST_KEY_RE = re.compile(r"list(?:-[0-9a-f]{16})?")
_MEET_RE = re.compile(r"https://meet\.google\.com/[a-z]{3}-[a-z]{4}-[a-z]{3}")
ZIP = "application/zip"
ZIPS = (ZIP, "application/x-zip-compressed", "application/x-zip", "application/octet-stream")


def _at(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _iso(moment: datetime | None) -> str | None:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if moment else None


class ClaudeImports:
    """The module's docstring. `google` is the broker's GoogleDesk."""

    def __init__(self, google, clock=time.time, log=None, state_dir: str = "", sleep=None, store=None):
        # `store(method, path, business, body=None) -> (status, answer)`: the
        # session store's writers' port as the relay writer, for the items a
        # founder's `bromigos import claude-export` sent (from_store). None: the folder alone.
        self.google, self.clock, self.state_dir, self.store = google, clock, state_dir, store
        self._log, self._sleep = log, sleep
        self._lock = threading.Lock()
        self.stop = threading.Event()
        # business -> {"exports": {file: version}, "folder": id, "docs": {conversation: {...}}}
        self.kept: dict = {}
        self._load()

    def log(self, **fields) -> None:
        if self._log is not None:
            self._log(time=datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), event="claude_import", **fields)

    # ---- the call's side

    def docs_for(self, business: str, start: datetime, end: datetime, title: str = "") -> list:
        """[{title, url, file}] of the conversations written as documents
        that belong to this call (by time, or by title within a day)."""
        with self._lock:
            docs = list((self.kept.get(business) or {}).get("docs", {}).values())
        out = []
        for doc in docs:
            if claudeexport.belongs_span(_at(doc.get("first")), _at(doc.get("last")), doc.get("name") or "", start, end, title):
                out.append({"title": doc.get("title") or "", "url": doc.get("url"), "file": doc.get("file")})
        return sorted(out, key=lambda d: d["title"])[: claudeexport.MAX_ITEMS]

    def new_since(self, business: str, since: str) -> list:
        """[{file, fingerprint, kind, call, taken}]: the documents written
        or rewritten at `since` or later (any, when empty), oldest first,
        for a job's `claude` read (google_desk.py): what it turns into work.
        `fingerprint` is the document and the version of what it holds."""
        with self._lock:
            held = self.kept.get(business) or {}
            docs = [dict(d, kind="conversation") for d in (held.get("docs") or {}).values()]
            docs += [dict(d, kind="artifacts") for d in (held.get("lists") or {}).values()]
        out = []
        for doc in docs:
            if not isinstance(doc.get("file"), str) or not _ID_RE.fullmatch(doc["file"]) or not isinstance(doc.get("taken"), str):
                continue
            if since and doc["taken"] < since:
                continue
            out.append({"file": doc["file"], "fingerprint": f"{doc['file']}@{str(doc.get('version') or doc.get('updated') or '')[:16]}",
                        "kind": doc["kind"], "call": doc.get("call"), "taken": doc["taken"]})
        return sorted(out, key=lambda d: d["taken"])

    # ---- the loop

    def once(self) -> None:
        for business in sorted(self.google.sites):
            site = self.google.sites[business]
            folder = getattr(site, "claude_export_folder", "")
            if not folder and self.store is None:
                continue
            try:
                if self.google.signed_in(business):
                    if folder:
                        self.check(business)
                    if self.store is not None:
                        self.from_store(business)
            except Exception as error:  # noqa: BLE001 - one business's Drive never stops another's
                self.log(result="failed", business=business, reason=str(getattr(error, "reason", "") or type(error).__name__)[:60])

    def run(self) -> None:
        while not self.stop.is_set():
            self.once()
            self.stop.wait(POLL_SECONDS) if self._sleep is None else self._sleep(POLL_SECONDS)

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=self.run, name="claude-imports", daemon=True)
        thread.start()
        return thread

    # ---- one look at the folder

    def check(self, business: str) -> dict:
        """Take in every export file of the folder not taken in its version.
        {"files", "written", "matched", "passed"}: counts for the log."""
        from google_desk import FILE_FIELDS, DRIVE  # beside this file
        google, site = self.google, self.google.sites[business]
        folder = site.claude_export_folder
        query = f"'{folder}' in parents and trashed = false and mimeType != 'application/vnd.google-apps.folder'"
        listed = google._call(business, "GET", f"{DRIVE}/files", {"q": query, "pageSize": "50", "orderBy": "modifiedTime", "supportsAllDrives": "true",
                                                                   "includeItemsFromAllDrives": "true",
                                                                   "fields": "files(" + FILE_FIELDS + ",md5Checksum,lastModifyingUser(emailAddress),owners(emailAddress))"})
        files = [f for f in listed.get("files") or [] if isinstance(f, dict) and isinstance(f.get("id"), str) and _ID_RE.fullmatch(f["id"])
                 and (str(f.get("name") or "").lower().endswith((".zip", ".json")) or f.get("mimeType") in ZIPS + ("application/json",))]
        counts = {"files": 0, "written": 0, "matched": 0, "passed": 0}
        with self._lock:
            held = self.kept.setdefault(business, {"exports": {}, "folder": "", "docs": {}})
        for meta in files[:MAX_EXPORT_FILES]:
            version = str(meta.get("md5Checksum") or meta.get("modifiedTime") or "")[:80]
            if held["exports"].get(meta["id"]) == version:
                continue
            done = self._take(business, site, meta, held, counts)
            if done:
                held["exports"][meta["id"]] = version
            self._save()
            if counts["written"] >= MAX_DOCS_A_PASS:
                break
        if counts["files"] or counts["passed"]:
            self.log(result="taken", business=business, **counts)
        return counts

    def _take(self, business: str, site, meta: dict, held: dict, counts: dict) -> bool:
        """One export file. True when all of it is written (or it is passed
        over for good); False to go on with it next pass."""
        from google_desk import DRIVE, GoogleError, Refusal  # beside this file
        google = self.google
        # Whose: a Team export holds every member's work, and a member brings in
        # their own alone. Here that is whoever put the file in the folder, as
        # Google says (its uploader's verified address); the rest is counted.
        uploader = ((meta.get("lastModifyingUser") or {}).get("emailAddress") or next(
            (o.get("emailAddress") for o in meta.get("owners") or [] if isinstance(o, dict)), "") or "").lower()
        try:
            meta, customer = google._target(business, site, meta["id"], {})
        except (Refusal, GoogleError) as error:
            self.log(result="passed", business=business, why=str(getattr(error, "reason", "") or "outside")[:40])
            counts["passed"] += 1
            return True
        size = meta.get("size")
        if customer or (isinstance(size, str) and size.isdigit() and int(size) > MAX_EXPORT_BYTES):
            self.log(result="passed", business=business, why="customer data" if customer else "too large")
            counts["passed"] += 1
            return True
        try:
            raw = google._call(business, "GET", f"{DRIVE}/files/{meta['id']}", {"alt": "media", "supportsAllDrives": "true"}, raw=True)
            if len(raw) > MAX_EXPORT_BYTES:
                raise ValueError("too large")
            export = claudeexport.read_export(raw)
        except (ValueError, GoogleError) as error:
            if isinstance(error, GoogleError) and error.reason != "too_large":
                raise
            self.log(result="passed", business=business, why="too large" if "large" in str(getattr(error, "reason", error)) else "not an export")
            counts["passed"] += 1
            return True
        counts["files"] += 1
        if not claudeexport.is_email(uploader):
            self.log(result="passed", business=business, why="whose export is not said")
            counts["passed"] += 1
            return True
        split = claudeexport.by_member(export, {uploader})
        counts["others"] = counts.get("others", 0) + split["others"]["conversations"] + split["unknown"]["conversations"]
        export = {**export, "conversations": split["conversations"], "artifacts": split["artifacts"]}
        own = tuple(site.own_domains)
        zone = ZoneInfo(site.time_zone)
        calls = self._calls(business, site, export["conversations"], zone)
        target = self._folder(business, site, held)
        complete = True
        for conversation in export["conversations"]:
            key = str(conversation.get("uuid") or "")
            if not _UUID_RE.fullmatch(key):
                continue
            changed = str(conversation.get("updated_at") or "")[:40]
            if (held["docs"].get(key) or {}).get("updated") == changed:
                continue
            if counts["written"] >= MAX_DOCS_A_PASS:
                complete = False
                break
            item = claudeexport.flatten(conversation, own)
            if item is None:
                continue
            if self._conversation(business, site, held, key, item, calls, zone, target, changed) is not None:
                counts["written"] += 1
                counts["matched"] += 1 if held["docs"][key].get("call") else 0
        if complete and export["artifacts"]:
            if self._artifacts(business, held, claudeexport.flat_artifacts(export["artifacts"], own), zone, target,
                               key="list-" + hashlib.sha256(uploader.encode()).hexdigest()[:16]) is not None:
                counts["written"] += 1
        if len(held["docs"]) > MAX_KEPT_DOCS:
            for old in sorted(held["docs"], key=lambda k: held["docs"][k].get("last") or "")[: len(held["docs"]) - MAX_KEPT_DOCS]:
                del held["docs"][old]
        return complete

    def _conversation(self, business: str, site, held: dict, key: str, item: dict, calls: list, zone, target: str, version: str) -> dict | None:
        """One conversation (an item: claudeexport.flatten's shape) written
        as its document, or rewritten in it, and matched to its call. The
        written file's answer, or None when it holds nothing."""
        first, last = claudeexport.flat_span(item)
        name = " ".join(str(item.get("name") or "").split())[:300]
        call = next((c for c in calls if claudeexport.belongs_span(first, last, name, c["start"], c["end"], c["title"])), None)
        made = claudeexport.flat_document(item, zone, call, tuple(site.own_domains))
        if made is None:
            return None
        title, text = made
        properties = {"source": "claude-export", "conversation": key[:80]}
        if call:
            properties.update(call_date=call["start"].strftime("%Y-%m-%d"), call_event=call["event"][:100])
        written = self._write(business, target, title, text, properties, (held["docs"].get(key) or {}).get("file"))
        held["docs"][key] = {"file": written.get("id"), "url": written.get("webViewLink") if str(written.get("webViewLink") or "").startswith("https://") else None,
                             "title": title, "name": name, "first": _iso(first), "last": _iso(last), "updated": version, "version": version,
                             "taken": _iso(datetime.fromtimestamp(self.clock(), timezone.utc)),
                             "call": {"date": call["start"].strftime("%Y-%m-%d"), "title": call["title"]} if call else None}
        return written

    def _artifacts(self, business: str, held: dict, artifacts: list, zone, target: str, version: str = "", key: str = "list") -> dict | None:
        """One member's artifacts list (flat_artifacts' shape; `key` is
        whose, as a hash) as its "Claude artifacts" document, rewritten in
        place by a later export."""
        label = datetime.fromtimestamp(self.clock(), zone).strftime("%Y-%m-%d")
        made = claudeexport.artifacts_document(artifacts, zone, label)
        if made is None:
            return None
        lists = held.setdefault("lists", {})
        key = key if _LIST_KEY_RE.fullmatch(key) else "list"
        wrote = self._write(business, target, "Claude artifacts", made[1], {"source": "claude-export", "list": key},
                            (lists.get(key) or {}).get("file"))
        lists[key] = {"file": wrote.get("id"), "url": wrote.get("webViewLink") if str(wrote.get("webViewLink") or "").startswith("https://") else None,
                              "title": "Claude artifacts", "version": version or label, "taken": _iso(datetime.fromtimestamp(self.clock(), timezone.utc))}
        return wrote

    # ---- what a founder sent with `bromigos import claude-export`

    def from_store(self, business: str) -> dict:
        """Each item the store holds for this business (sessions/
        claudeimports.py) written as its document, and the store told how
        it went: `written` with the document's link, or `refused` with why.
        {"written", "refused"}: counts for the log."""
        counts = {"written": 0, "refused": 0}
        status, answer = self.store("GET", "/v1/claude/imports", business)
        if status != 200 or not isinstance(answer, dict):
            return counts
        site = self.google.sites[business]
        zone = ZoneInfo(site.time_zone)
        with self._lock:
            held = self.kept.setdefault(business, {"exports": {}, "folder": "", "docs": {}})
        items = [i for i in (answer.get("imports") or [])[:50] if isinstance(i, dict) and isinstance(i.get("item"), dict)]
        conversations = [i["item"] for i in items if i.get("kind") == "conversation"]
        calls = self._calls(business, site, [{"chat_messages": [{"created_at": m.get("at")} for m in c.get("messages") or [] if isinstance(m, dict)],
                                              "created_at": c.get("created_at")} for c in conversations], zone) if conversations else []
        target = self._folder(business, site, held)
        for entry in items:
            import_id, version = entry.get("import_id"), entry.get("version")
            if not isinstance(import_id, str) or not isinstance(version, str):
                continue
            try:
                if entry.get("kind") == "conversation" and isinstance(entry.get("key"), str) and _UUID_RE.fullmatch(entry["key"]):
                    written = self._conversation(business, site, held, entry["key"], entry["item"], calls, zone, target, version)
                elif entry.get("kind") == "artifacts":
                    written = self._artifacts(business, held, [a for a in entry["item"].get("artifacts") or [] if isinstance(a, dict)], zone, target, version,
                                              key=str(entry.get("key") or "list"))
                else:
                    written = None
            except Exception as error:   # noqa: BLE001 - one item never stops the others; the store hears why
                why = str(getattr(error, "reason", "") or type(error).__name__)[:200]
                if why in ("rate_limited", "unavailable", "no_answer"):
                    continue    # Drive's quota or a blip: the item waits for the next pass
                self.store("POST", f"/v1/claude/imports/{import_id}/done", business, {"result": "refused", "why": why, "version": version})
                counts["refused"] += 1
                continue
            self._save()
            url = (written or {}).get("webViewLink")
            body = {"result": "written" if written else "refused", "why": "written" if written else "nothing said in it", "version": version}
            if isinstance(url, str) and url.startswith("https://docs.google.com/"):
                body["url"] = url[:300]
            self.store("POST", f"/v1/claude/imports/{import_id}/done", business, body)
            counts["written" if written else "refused"] += 1
        if counts["written"] or counts["refused"]:
            self.log(result="from_store", business=business, **counts)
        return counts

    def _calls(self, business: str, site, conversations: list, zone) -> list:
        """The business's calls the conversations could belong to: calendar
        events with a Meet link on each primary calendar the meeting agent
        may use, over the conversations' days (at most CALENDAR_DAYS back).
        A private or confidential event is a call without its title."""
        from google_desk import GoogleError, account_folder  # beside this file
        moments = [t for c in conversations for t in claudeexport.span(c) if t is not None]
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        if not moments:
            return []
        begin = max(min(moments), now - timedelta(days=CALENDAR_DAYS)) - timedelta(days=1)
        end = min(max(moments), now) + timedelta(days=1)
        if end <= begin:
            return []
        out, seen = [], set()
        for account in self.google.granted(business, (), meeting_agent=True):
            try:
                events = self.google._events(account_folder(business, account), "primary", begin.astimezone(zone), end.astimezone(zone))
            except GoogleError as error:
                self.log(result="calendar_unread", business=business, account=account, reason=error.reason[:40])
                continue
            for event in events:
                links = [event.get("hangoutLink")] + [p.get("uri") for p in ((event.get("conferenceData") or {}).get("entryPoints") or []) if isinstance(p, dict)]
                start, stop = _at((event.get("start") or {}).get("dateTime")), _at((event.get("end") or {}).get("dateTime"))
                if (event.get("status") == "cancelled" or start is None or stop is None
                        or not any(isinstance(x, str) and _MEET_RE.fullmatch(x.rstrip("/")) for x in links)):
                    continue
                key = (str(event.get("iCalUID") or event.get("id")), start)
                if key in seen:
                    continue
                seen.add(key)
                hidden = event.get("visibility") in ("private", "confidential")
                title = "a call" if hidden else (" ".join(str(event.get("summary") or "").split())[:200] or "a call")
                out.append({"title": title, "start": start.astimezone(zone), "end": stop.astimezone(zone), "event": str(event.get("id") or "")})
        return sorted(out, key=lambda c: c["start"])

    def _folder(self, business: str, site, held: dict) -> str:
        """FOLDER_NAME inside the export folder: found, or made once."""
        from google_desk import DRIVE, FOLDER, GoogleError  # beside this file
        # Without a Claude folder (a business whose founders only use `bromigos
        # import claude-export`), the documents go in the account's own Drive.
        google, parent = self.google, site.claude_export_folder or "root"
        if held.get("folder"):
            try:
                meta = google._call(business, "GET", f"{DRIVE}/files/{held['folder']}", {"fields": "id,trashed,mimeType", "supportsAllDrives": "true"})
                if meta.get("mimeType") == FOLDER and not meta.get("trashed"):
                    return held["folder"]
            except GoogleError as error:
                if error.reason not in ("not_found", "forbidden"):
                    raise
        query = f"'{parent}' in parents and trashed = false and mimeType = '{FOLDER}' and name = '{FOLDER_NAME}'"
        found = google._call(business, "GET", f"{DRIVE}/files", {"q": query, "pageSize": "1", "supportsAllDrives": "true",
                                                                  "includeItemsFromAllDrives": "true", "fields": "files(id)"}).get("files") or []
        if found and isinstance(found[0], dict) and _ID_RE.fullmatch(str(found[0].get("id") or "")):
            held["folder"] = found[0]["id"]
        else:
            made = google._call(business, "POST", f"{DRIVE}/files", {"supportsAllDrives": "true", "fields": "id"},
                                {"name": FOLDER_NAME, "mimeType": FOLDER, "parents": [parent]})
            held["folder"] = made.get("id") or ""
        return held["folder"]

    def _write(self, business: str, folder: str, title: str, text: str, properties: dict, existing: str | None) -> dict:
        """A Google Doc of `text` in `folder`, or that document's content
        replaced when it was written before (a conversation that went on)."""
        from google_desk import FILE_FIELDS, GOOGLE_DOC, GoogleError, UPLOAD  # beside this file
        google = self.google
        if existing and _ID_RE.fullmatch(existing):
            body, kind = google._multipart({"name": title, "appProperties": properties}, text.encode("utf-8"), "text/plain; charset=UTF-8")
            try:
                return google._call(business, "PATCH", f"{UPLOAD}/files/{existing}", {"uploadType": "multipart", "supportsAllDrives": "true",
                                                                                     "fields": FILE_FIELDS}, body, kind)
            except GoogleError as error:
                if error.reason not in ("not_found", "forbidden"):
                    raise
        body, kind = google._multipart({"name": title, "mimeType": GOOGLE_DOC, "parents": [folder], "appProperties": properties},
                                       text.encode("utf-8"), "text/plain; charset=UTF-8")
        return google._call(business, "POST", f"{UPLOAD}/files", {"uploadType": "multipart", "supportsAllDrives": "true", "fields": FILE_FIELDS}, body, kind)

    # ---- the state file

    def _path(self) -> str:
        return os.path.join(self.state_dir, STATE_NAME) if self.state_dir else ""

    def _load(self) -> None:
        path = self._path()
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            self.kept = {b: v for b, v in data.items() if isinstance(v, dict) and isinstance(v.get("exports"), dict) and isinstance(v.get("docs"), dict)}

    def _save(self) -> None:
        path = self._path()
        if not path:
            return
        try:
            with self._lock:
                data = json.dumps(self.kept, sort_keys=True)
            with open(f"{path}.tmp", "w", encoding="utf-8") as handle:
                handle.write(data)
            os.replace(f"{path}.tmp", path)
        except OSError as error:
            self.log(result="not_kept", reason=type(error).__name__)
