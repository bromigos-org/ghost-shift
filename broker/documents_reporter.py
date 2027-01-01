"""Every company document in one index: the broker's documents reporter
(docs/sessions.md, "Documents"; docs/google.md, "The documents index").

Every 15 minutes, for each business whose Google configuration turns the
index on (`documents.index`), and each of its signed-in Google accounts (or
those `documents.accounts` names), the reporter asks Drive for the files
changed since its last pass (google_desk.py `recent`: oldest first, at most
100 a pass, never a folder or a trashed file, never outside `within`) and
sends them to the session store as the relay writer: `documents.synced`
events in the business's standing session `documents:lab`, at most 25 files
an event. The store keeps the newest 500 per account and decides who sees
each: the default account's files every member, a founder's named account's
the owners alone.

What it sends of a file: its id, name, kind, size, when it changed, its link
on Google's own pages, whether it lives on a shared drive, and whether it is
in a folder, shared drive or label marked as holding customer data; a
customer-marked file goes without its name. Never a word of a file, never an
owner's or a sharer's address. The log holds counts and Google's reason
words, never a name.

Where each account stands is kept in memory: a restart reads the last
BACKFILL_DAYS again, oldest first, and the store answers what it holds as
`unchanged`. Nothing here asks Google for a new scope: the sign-in's Drive
scope already reads every file the account can reach (docs/google.md,
"Scopes"). Standard library only.

Company Files (docs/google.md, "The documents index"): once a day, and first
after a start, a pass lists every file and folder the account can reach
instead (google_desk.py `listing`: pages of 1000, at most MAX_LISTED), so a
company's old files are indexed too, not only the last 30 days' changes.
Each file then also carries its first parent folder (`parent`), whether it
is a folder (`folder`; folders are sent so the store can name a file's
path) and when it was made (`created`). A store from before those fields
refuses them (`..._key_not_allowed`): the reporter then sends that business
the old shape, files only, until it restarts.
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone

import secretpaths  # beside this file: the names a call's notes have

__all__ = ["Reporter", "SYNC_TYPE", "ANCHOR", "ADAPTER", "events_for"]

SYNC_TYPE = "documents.synced"
ANCHOR = "documents:lab"
ADAPTER = "documents"
REPORT_EVERY_SECONDS = 900.0
BACKFILL_DAYS = 30
PER_PASS = 100
PER_EVENT = 25
# What is in closed folders, for the store to forget: ids an event, events a pass, and the page they start at.
CLOSED_AN_EVENT, CLOSED_EVENTS, CLOSED_FIRST_PAGE = 100, 99, 900
# The full listing: once a day per account, and first after a start.
FULL_EVERY_SECONDS = 86400.0
MAX_LISTED = 20000
# Events in one append (the store takes 512 KiB a body; an event's files are at most 16 KiB).
EVENTS_A_SEND = 10
_ID_RE = re.compile(r"[A-Za-z0-9_-]{10,200}")
_URL_RE = re.compile(r"https://(?:docs|drive)\.google\.com/[A-Za-z0-9._~/%#?=&+:@!$'()*,;-]{1,280}")
_MOMENT_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?Z")


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _seconds(moment: str) -> float:
    return datetime.strptime(moment, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def _second(moment: str) -> str:
    """Google's `modifiedTime` (milliseconds) to the second, as `recent` takes it."""
    return moment[:19] + "Z"


def _file(item: dict, extended: bool = False) -> dict | None:
    """One file as the store's allowlist takes it, or None when Google's
    answer lacks what a row needs. `extended`: with `parent`, `folder` and
    `created` (a store with Company Files); otherwise never a folder."""
    modified = item.get("modified")
    if not isinstance(item.get("id"), str) or not item.get("mime") or not isinstance(modified, str) or not _MOMENT_RE.fullmatch(modified):
        return None
    folder = bool(item.get("folder"))
    if folder and not extended:
        return None
    customer = bool(item.get("customer_data"))
    url = item.get("url")
    out = {"id": item["id"], "title": None if customer else (item.get("name") or None), "mime": item["mime"],
           "bytes": item.get("bytes") if isinstance(item.get("bytes"), int) and item["bytes"] >= 0 else None, "modified": _second(modified),
           "url": url if isinstance(url, str) and _URL_RE.fullmatch(url) else None, "shared_drive": bool(item.get("shared_drive")),
           "customer_data": customer}
    if extended:
        parent, created = item.get("parent"), item.get("created")
        out.update(parent=parent if isinstance(parent, str) and _ID_RE.fullmatch(parent) else None, folder=folder,
                   created=_second(created) if isinstance(created, str) and _MOMENT_RE.fullmatch(created) else None)
    return out


def _plain(files: list, account: str) -> list:
    """An extended pass as a store from before Company Files takes it: files
    only, the old fields. It shows the default account's rows to every
    member, so a call's notes, which are the owners', are left out of them."""
    return [{k: v for k, v in f.items() if k not in ("parent", "folder", "created")} for f in files
            if not f.get("folder") and not (account == "default" and secretpaths.call_note(f.get("title")))]


def events_for(account: str, files: list, now: float, first: int = 0) -> list:
    """One pass over one account as store events: PER_EVENT files each, and
    one empty event when nothing changed (the store answers `unchanged` and
    hears the account is alive). `first`: the page number this part of a
    longer pass starts at."""
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    pages = [files[i:i + PER_EVENT] for i in range(0, len(files), PER_EVENT)] or [[]]
    return [{"type": SYNC_TYPE, "session": {"anchor": ANCHOR, "kind": "documents", "title": "Documents"}, "occurred_at": _iso(now),
             "actor": {"kind": "system", "id": "broker"}, "source": {"adapter": ADAPTER, "key": f"documents/{account}/{stamp}/{first + n}"}, "class": "index",
             "payload": {"account": account, "pass": stamp, "page": first + n, "source": "google_drive", "files": page}} for n, page in enumerate(pages)]


def closed_events(account: str, closed: list, now: float) -> list:
    """The ids the store must not hold: what is in a folder closed by its name
    (google_desk.py `closed_ids`). Ids alone; their pages come after any listing's."""
    out = []
    for n in range(0, min(len(closed), CLOSED_AN_EVENT * CLOSED_EVENTS), CLOSED_AN_EVENT):
        event = events_for(account, [], now, first=CLOSED_FIRST_PAGE + n // CLOSED_AN_EVENT)[0]
        event["payload"]["closed"] = closed[n:n + CLOSED_AN_EVENT]
        out.append(event)
    return out


def _taken(words: str) -> bool:
    return bool(words) and all(w in ("appended", "unchanged", "duplicate") for w in words.split(","))


def _old_store(words: str) -> bool:
    """The store refused a field it does not know: one from before Company Files."""
    return "key_not_allowed" in (words or "")


class Reporter:
    """Sends each indexed account's changed files to the session store every
    REPORT_EVERY_SECONDS, as the relay writer."""

    def __init__(self, broker, every: float = REPORT_EVERY_SECONDS, timeout: float = 30.0):
        self.broker, self.every, self.timeout = broker, every, timeout
        # (business, account) -> the ISO second the next pass reads from.
        self.since: dict = {}
        # (business, account) -> when its last full listing was taken whole.
        self.listed: dict = {}
        # Businesses whose store is from before Company Files: the old shape.
        self.plain: set = set()
        # (business, account) -> the closed ids the store has forgotten.
        self.forgotten: dict = {}
        self._stop = threading.Event()

    def businesses(self) -> list:
        google = getattr(self.broker, "google", None)
        sites = getattr(google, "sites", {}) or {}
        return sorted(name for name, site in sites.items() if getattr(site, "documents_index", False))

    def accounts(self, business: str) -> list:
        google = self.broker.google
        named = google.sites[business].documents_accounts
        return [a for a in google.accounts(business) if (not named or a in named) and google.signed_in(business, a)]

    def read(self, business: str, account: str, now: float) -> tuple:
        """(the account's files changed since its last pass, oldest first;
        where its next pass reads from): the newest file read when the pass
        was full (more to come), else the start of this pass, a minute early.
        The caller moves the account there only once the store took them."""
        since = self.since.get((business, account)) or _iso(now - BACKFILL_DAYS * 86400)
        found = self.broker.google.recent(business, account, since, PER_PASS)
        files = [f for f in (_file(item, business not in self.plain) for item in found) if f]
        newest = max((f["modified"] for f in files), default=None)
        if business in self.plain:
            files = _plain(files, account)
        if len(found) >= PER_PASS and newest:
            following = newest
            # A full pass whose files all share one second: step past it rather than read it for ever.
            if following == since:
                following = _iso(_seconds(following) + 1)
        else:
            # A minute's overlap: a file Google lists late is read next time; the store dedupes.
            following = _iso(max(now - 60, _seconds(since)))
        return files, following

    def send_once(self) -> dict:
        """{"<business>/<account>": the store's receipts' words, or the reason none came}."""
        relay = self.broker.sessions
        out = {}
        if not relay.url:
            return out
        for business in self.businesses():
            for account in self.accounts(business):
                self.forget(business, account)
                where = f"{business}/{account}"
                now = self.broker.clock()
                if now - self.listed.get((business, account), -FULL_EVERY_SECONDS) >= FULL_EVERY_SECONDS:
                    out[where] = self.list_once(business, account, now)
                    continue
                try:
                    files, following = self.read(business, account, now)
                except Exception as error:   # noqa: BLE001 - one account's refusal never stops the others
                    out[where] = "google:" + str(getattr(error, "reason", "") or getattr(error, "why", "") or type(error).__name__)[:40]
                    continue
                words = self._post(business, events_for(account, files, now))
                if _old_store(words) and business not in self.plain:
                    self.plain.add(business)
                    files = _plain(files, account)
                    words = self._post(business, events_for(account, files, now))
                if _taken(words):
                    self.since[(business, account)] = following
                out[where] = f"{words}:{len(files)}"
        return out

    def forget(self, business: str, account: str) -> None:
        """Has the store drop what it holds of folders closed by their name,
        whenever that changed: a folder renamed "Founders only" today had its
        files' names in the index until now."""
        if business in self.plain:
            return
        try:
            closed = self.broker.google.closed_ids(business)[0]
        except Exception:   # noqa: BLE001 - asked again at the next pass
            return
        if not closed - self.forgotten.get((business, account), frozenset()):
            return
        words = self._post(business, closed_events(account, sorted(closed), self.broker.clock()))
        if _old_store(words):
            self.plain.add(business)
        elif _taken(words):
            self.forgotten[(business, account)] = closed

    def list_once(self, business: str, account: str, now: float) -> str:
        """The full listing of one account: every file and folder it reaches,
        page by page, at most MAX_LISTED, sent as one pass. Taken whole, the
        account's changed passes go on from a minute before it began; a
        refusal anywhere leaves it to be tried again at the next pass."""
        google, sent, page, token, words = self.broker.google, 0, 0, None, ""
        while sent < MAX_LISTED:
            try:
                found, token = google.listing(business, account, token)
            except Exception as error:   # noqa: BLE001 - one account's refusal never stops the others
                return "google:" + str(getattr(error, "reason", "") or getattr(error, "why", "") or type(error).__name__)[:40]
            files = [f for f in (_file(item, business not in self.plain) for item in found) if f][:MAX_LISTED - sent]
            if business in self.plain:
                files = _plain(files, account)
            if not files and (token is not None or page):
                # Nothing kept from this page of Drive's: no event (an empty pass still sends one, below).
                if token is None:
                    break
                continue
            events = events_for(account, files, now, first=page)
            page += len(events)
            for i in range(0, len(events), EVENTS_A_SEND):
                words = self._post(business, events[i:i + EVENTS_A_SEND])
                if _old_store(words) and business not in self.plain:
                    # A store from before Company Files: this pass again from its start, in the old shape.
                    self.plain.add(business)
                    return self.list_once(business, account, now)
                if not _taken(words):
                    return f"{words}:listed:{sent}"
            sent += len(files)
            if token is None:
                break
        self.listed[(business, account)] = now
        self.since[(business, account)] = _iso(now - 60)
        return f"{words or 'unchanged'}:listed:{sent}"

    def _post(self, business: str, events: list) -> str:
        relay = self.broker.sessions
        token = relay.token()
        if token is None:
            return "no_writer_token"
        headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json",
                   "Accept": "application/json", "User-Agent": "agent-broker"}
        body = json.dumps({"schema": 1, "events": events}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        return self._send(relay, headers, body)

    def _send(self, relay, headers: dict, body: bytes) -> str:
        try:
            status, raw = relay.send(relay.url, headers, body, self.timeout)
        except Exception as error:   # noqa: BLE001 - a store that is away is a log line, never a crash
            return type(error).__name__[:40]
        if status not in (200, 409):
            return f"http_{status}"
        try:
            receipts = json.loads(raw).get("receipts") or []
        except (ValueError, AttributeError):
            return "store_answer_not_json"
        words = sorted({str(r.get("status")) + (":" + str(r.get("reason"))[:40] if r.get("status") == "refused" else "")
                        for r in receipts if isinstance(r, dict)})
        return ",".join(words) or f"http_{status}"

    def _loop(self) -> None:
        while True:
            result = self.send_once()
            if result:
                self.broker.log(time=_iso(time.time()), event="documents", result="sent", stores=result)
            if self._stop.wait(self.every):
                return

    def start(self) -> None:
        threading.Thread(target=self._loop, name="documents", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
