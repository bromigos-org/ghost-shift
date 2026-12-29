"""The archive job: old material moved into an Archive folder, never deleted
(docs/google.md, "The archive job"; docs/sessions.md, "Documents").

Once a day, at ARCHIVE_AT (03:30) in the business's own time zone, for each
business whose Google configuration turns it on (`documents.archive`, with
`documents.index`), and each account the index reads, the job:

1. asks the session store which of the account's files are due
   (`GET /v1/documents/archive/due` on the writers' port, as the relay
   writer): those the files keeper marked as archive candidates at least
   `documents.archive_grace_days` ago (7 by default) that no person marked
   to keep, pin or important, never a customer-marked file or a folder,
   never one already moved;
2. finds the folder "Archive" at the top of the account's My Drive, or
   makes it (google_desk.py `archive_folder`);
3. moves each file there, at most PER_DAY an account a day
   (google_desk.py `archive_move`): its parents change and nothing else.
   Never the trash, never a delete, never a share. A file on a shared drive,
   one the account does not own, one named like a credential's, one in a
   folder closed by its name ("Founders only"), one already there or
   gone is `skipped` with the reason. What a run would do can be read first,
   with nothing moved (seatreads.py `archive_plan`, the same checks);
4. sends every result to the store as `documents.archived` events in the
   standing session `documents:lab`: the log the Company Files view shows,
   with where each file was (its old folder), so a person can move it back.

The grace days are the people's time to say keep: the Company Files view
shows each candidate with the day it moves. A business co-owned with other
founders (NORTHWIND) turns `archive` on only after its own lead has been told
what the job will do to its Drive. A store from before Company Files
answers 404: the job says so once and tries again the next day. The log
holds counts and reason words, never a title. Standard library only.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

__all__ = ["Archiver", "ARCHIVED_TYPE", "events_for", "FOLDER_NAME"]

ARCHIVED_TYPE = "documents.archived"
ANCHOR = "documents:lab"
ADAPTER = "documents"
FOLDER_NAME = "Archive"
ARCHIVE_AT = (3, 30)
CHECK_EVERY_SECONDS = 900.0
PER_DAY = 50
MOVES_AN_EVENT = 25
RESULTS = ("moved", "skipped", "refused")


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def events_for(account: str, folder: str, moves: list, now: float) -> list:
    """One run over one account as `documents.archived` events, MOVES_AN_EVENT moves each."""
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    pages = [moves[i:i + MOVES_AN_EVENT] for i in range(0, len(moves), MOVES_AN_EVENT)]
    return [{"type": ARCHIVED_TYPE, "session": {"anchor": ANCHOR, "kind": "documents", "title": "Documents"}, "occurred_at": _iso(now),
             "actor": {"kind": "system", "id": "broker"}, "source": {"adapter": ADAPTER, "key": f"documents-archived/{account}/{stamp}/{n}"}, "class": "index",
             "payload": {"account": account, "pass": stamp, "page": n, "folder": folder, "moves": page}} for n, page in enumerate(pages)]


class Archiver:
    """`store(method, path, business, body=None) -> (status, answer)`: the
    store's writers' port as the relay writer (broker.py `claude_store`)."""

    def __init__(self, google, store, log, clock=time.time, every: float = CHECK_EVERY_SECONDS):
        self.google, self.store, self.log, self.clock, self.every = google, store, log, clock, every
        self.done: dict = {}   # business -> the local date of its last run
        self._stop = threading.Event()

    def businesses(self) -> list:
        return sorted(name for name, site in (getattr(self.google, "sites", {}) or {}).items()
                      if getattr(site, "documents_index", False) and getattr(site, "documents_archive", False))

    def accounts(self, business: str) -> list:
        """The indexed accounts every agent of the business may use: one a
        founder keeps for the meeting agent alone is never moved in."""
        named = self.google.sites[business].documents_accounts
        return [a for a in self.google.granted(business) if (not named or a in named) and self.google.signed_in(business, a)]

    def due_now(self, business: str, now: float) -> str | None:
        """The business's local date when today's run is due (past ARCHIVE_AT, not run yet), else None."""
        site = self.google.sites[business]
        try:
            local = datetime.fromtimestamp(now, ZoneInfo(site.time_zone))
        except Exception:   # noqa: BLE001 - a zone the system lacks: UTC
            local = datetime.fromtimestamp(now, timezone.utc)
        day = local.date().isoformat()
        if (local.hour, local.minute) < ARCHIVE_AT or self.done.get(business) == day:
            return None
        return day

    def run(self, business: str) -> dict:
        """One run for one business: {account: result words}."""
        now = self.clock()
        grace = getattr(self.google.sites[business], "documents_grace_days", 7)
        out = {}
        for account in self.accounts(business):
            status, due = self.store("GET", f"/v1/documents/archive/due?account={account}&limit={PER_DAY}&grace_days={grace}", business)
            if status == 404:
                out[account] = "store_without_archive"
                break
            if status != 200 or not isinstance(due, dict) or not isinstance(due.get("items"), list):
                out[account] = f"due_{status}"
                continue
            items = [i for i in due["items"][:PER_DAY] if isinstance(i, dict) and isinstance(i.get("id"), str)]
            if not items:
                out[account] = "nothing_due"
                continue
            name = due.get("folder_name") if isinstance(due.get("folder_name"), str) else FOLDER_NAME
            try:
                folder = self.google.archive_folder(business, account, name)
            except Exception as error:   # noqa: BLE001 - one account's refusal never stops the others
                out[account] = "folder:" + str(getattr(error, "reason", "") or getattr(error, "why", "") or type(error).__name__)[:40]
                continue
            moves = []
            for item in items:
                done = self.google.archive_move(business, account, item["id"], folder)
                result = done.get("result") if done.get("result") in RESULTS else "refused"
                moves.append({"id": item["id"], "from": done.get("from"), "result": result, "reason": done.get("reason")})
            status, answer = self.store("POST", "/v1/append", business, {"schema": 1, "events": events_for(account, folder, moves, now)})
            receipts = answer.get("receipts") if isinstance(answer, dict) else None
            words = ",".join(sorted({str(r.get("status")) for r in receipts or [] if isinstance(r, dict)})) or f"http_{status}"
            counts = {r: sum(1 for m in moves if m["result"] == r) for r in RESULTS}
            out[account] = f"{words}:moved {counts['moved']}, skipped {counts['skipped']}, refused {counts['refused']}"
        self.log(time=_iso(now), event="files_archive", business=business, result=out)
        return out

    def check_once(self) -> dict:
        now = self.clock()
        ran = {}
        for business in self.businesses():
            day = self.due_now(business, now)
            if day is None:
                continue
            try:
                ran[business] = self.run(business)
            except Exception as error:   # noqa: BLE001 - one business's failure never stops the job
                self.log(time=_iso(now), event="files_archive", business=business, result="failed", why=type(error).__name__[:40])
            self.done[business] = day
        return ran

    def _loop(self) -> None:
        while True:
            self.check_once()
            if self._stop.wait(self.every):
                return

    def start(self) -> None:
        threading.Thread(target=self._loop, name="files-archive", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
