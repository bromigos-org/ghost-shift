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
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone

__all__ = ["Reporter", "SYNC_TYPE", "ANCHOR", "ADAPTER", "events_for"]

SYNC_TYPE = "documents.synced"
ANCHOR = "documents:lab"
ADAPTER = "documents"
REPORT_EVERY_SECONDS = 900.0
BACKFILL_DAYS = 30
PER_PASS = 100
PER_EVENT = 25
_URL_RE = re.compile(r"https://(?:docs|drive)\.google\.com/[A-Za-z0-9._~/%#?=&+:@!$'()*,;-]{1,280}")
_MOMENT_RE = re.compile(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?Z")


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _seconds(moment: str) -> float:
    return datetime.strptime(moment, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def _second(moment: str) -> str:
    """Google's `modifiedTime` (milliseconds) to the second, as `recent` takes it."""
    return moment[:19] + "Z"


def _file(item: dict) -> dict | None:
    """One file as the store's allowlist takes it, or None when Google's
    answer lacks what a row needs."""
    modified = item.get("modified")
    if not isinstance(item.get("id"), str) or not item.get("mime") or not isinstance(modified, str) or not _MOMENT_RE.fullmatch(modified):
        return None
    customer = bool(item.get("customer_data"))
    url = item.get("url")
    return {"id": item["id"], "title": None if customer else (item.get("name") or None), "mime": item["mime"],
            "bytes": item.get("bytes") if isinstance(item.get("bytes"), int) and item["bytes"] >= 0 else None, "modified": _second(modified),
            "url": url if isinstance(url, str) and _URL_RE.fullmatch(url) else None, "shared_drive": bool(item.get("shared_drive")),
            "customer_data": customer}


def events_for(account: str, files: list, now: float) -> list:
    """One pass over one account as store events: PER_EVENT files each, and
    one empty event when nothing changed (the store answers `unchanged` and
    hears the account is alive)."""
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    pages = [files[i:i + PER_EVENT] for i in range(0, len(files), PER_EVENT)] or [[]]
    return [{"type": SYNC_TYPE, "session": {"anchor": ANCHOR, "kind": "documents", "title": "Documents"}, "occurred_at": _iso(now),
             "actor": {"kind": "system", "id": "broker"}, "source": {"adapter": ADAPTER, "key": f"documents/{account}/{stamp}/{n}"}, "class": "index",
             "payload": {"account": account, "pass": stamp, "page": n, "source": "google_drive", "files": page}} for n, page in enumerate(pages)]


class Reporter:
    """Sends each indexed account's changed files to the session store every
    REPORT_EVERY_SECONDS, as the relay writer."""

    def __init__(self, broker, every: float = REPORT_EVERY_SECONDS, timeout: float = 30.0):
        self.broker, self.every, self.timeout = broker, every, timeout
        # (business, account) -> the ISO second the next pass reads from.
        self.since: dict = {}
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
        files = [f for f in (_file(item) for item in found) if f]
        if len(found) >= PER_PASS and files:
            following = max(f["modified"] for f in files)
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
                where = f"{business}/{account}"
                now = self.broker.clock()
                try:
                    files, following = self.read(business, account, now)
                except Exception as error:   # noqa: BLE001 - one account's refusal never stops the others
                    out[where] = "google:" + str(getattr(error, "reason", "") or getattr(error, "why", "") or type(error).__name__)[:40]
                    continue
                token = relay.token()
                if token is None:
                    out[where] = "no_writer_token"
                    continue
                headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Content-Type": "application/json",
                           "Accept": "application/json", "User-Agent": "agent-broker"}
                body = json.dumps({"schema": 1, "events": events_for(account, files, now)}, separators=(",", ":"), ensure_ascii=True).encode("ascii")
                words = self._send(relay, headers, body)
                if words and all(w in ("appended", "unchanged", "duplicate") for w in words.split(",")):
                    self.since[(business, account)] = following
                out[where] = f"{words}:{len(files)}"
        return out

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
