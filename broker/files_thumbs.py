"""Company Files' previews (docs/google.md, "Previews"; docs/sessions.md,
"Previews"): a small picture of every Drive file in the index, for BRODEC's
Files screens.

Every THUMBS_EVERY_SECONDS, for each business whose Google configuration
has the documents index on (`documents.index`), the job:

1. asks the session store which Drive files have no preview yet, or changed
   since theirs (`GET /v1/documents/thumbs/wanted` on the writers' port, as
   the relay writer): never customer data, a credential file, a call's
   notes, a folder or a file in a folder closed by its name (the store's
   rule);
2. fetches each one's own thumbnail from Drive with that account's own
   connection (google_desk.py `thumbnail`, which checks the file again in
   Drive: customer-marked, a credential's or a call's name, a closed folder,
   outside `within` or trashed gets none), at most THUMB_MAX_BYTES;
3. sends them, MAX_A_POST at a time, to the store
   (`POST /v1/documents/thumbs/keep`), with "Drive has none" for a file
   without one so it is not asked again until it changes.

The pictures are served to people only by the store, under the index's own
rule (a founder's own account's to the owners alone); no Google token or
address reaches an app. Nothing reads a picture: no model, no agent. The log
holds counts and reason words, never a title. Standard library only.
"""

from __future__ import annotations

import base64
import threading
import time
from datetime import datetime, timezone

__all__ = ["Thumbs"]

THUMBS_EVERY_SECONDS = 300.0
OLD_STORE_WAIT_SECONDS = 1800.0
PER_PASS = 60
MAX_A_POST = 5
PER_DAY = 20000


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Thumbs:
    """`store(method, path, business, body=None) -> (status, answer)` is the
    store's writers' port as the relay writer (broker.py `claude_store`)."""

    def __init__(self, google, store, log, clock=time.time, every: float = THUMBS_EVERY_SECONDS):
        self.google, self.store, self.log, self.clock, self.every = google, store, log, clock, every
        self._old_store_until: dict = {}
        self._day: dict = {}
        self._stop = threading.Event()

    def businesses(self) -> list:
        return sorted(name for name, site in (getattr(self.google, "sites", {}) or {}).items() if getattr(site, "documents_index", False))

    def _left_today(self, business: str, now: float) -> int:
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        seen, count = self._day.get(business, (day, 0))
        if seen != day:
            count = 0
        self._day[business] = (day, count)
        return max(0, PER_DAY - count)

    def once(self, business: str) -> dict:
        """One pass for one business: {kept, none, skipped, refused, sent} or why not."""
        now = self.clock()
        if self._old_store_until.get(business, 0) > now:
            return {"skipped": "store_without_previews"}
        left = min(PER_PASS, self._left_today(business, now))
        if not left:
            return {"skipped": "day_spent"}
        status, wanted = self.store("GET", f"/v1/documents/thumbs/wanted?limit={left}", business)
        if status in (403, 404):
            # A store from before previews: its writers' port does not know the route.
            self._old_store_until[business] = now + OLD_STORE_WAIT_SECONDS
            self.log(time=_iso(now), event="files_thumbs", business=business, result="store_without_previews")
            return {"skipped": "store_without_previews"}
        if status != 200 or not isinstance(wanted, dict) or not isinstance(wanted.get("items"), list):
            return {"failed": f"wanted_{status}"}
        signed = {}
        thumbs, counts, cache = [], {"kept": 0, "none": 0, "skipped": 0, "refused": 0, "failed": 0}, {}
        for item in wanted["items"][:left]:
            if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("account", "id", "digest")):
                continue
            account = item["account"]
            if account not in signed:
                try:
                    signed[account] = bool(self.google.signed_in(business, account))
                except Exception:   # noqa: BLE001 - an account the broker cannot use is left for the next pass
                    signed[account] = False
            if not signed[account]:
                counts["skipped"] += 1
                continue
            try:
                found = self.google.thumbnail(business, account, item["id"], cache)
            except Exception:   # noqa: BLE001 - Google's refusal of one file never stops the pass
                counts["failed"] += 1
                continue
            if found is None:
                counts["skipped"] += 1
                continue
            kind, data = found
            if kind == "none":
                thumbs.append({"account": account, "id": item["id"], "digest": item["digest"], "none": True})
                counts["none"] += 1
            else:
                thumbs.append({"account": account, "id": item["id"], "digest": item["digest"], "content_type": kind,
                               "data": base64.b64encode(data).decode("ascii")})
        words = set()
        for start in range(0, len(thumbs), MAX_A_POST):
            status, answer = self.store("POST", "/v1/documents/thumbs/keep", business, {"schema": 1, "thumbs": thumbs[start:start + MAX_A_POST]})
            if status != 200 or not isinstance(answer, dict):
                words.add(f"http_{status}")
                continue
            counts["kept"] += int(answer.get("kept") or 0)
            counts["refused"] += len(answer.get("refused") or [])
            words.add("kept")
        if counts["kept"]:
            day, count = self._day[business]
            self._day[business] = (day, count + counts["kept"])
        sent = ",".join(sorted(words)) or "nothing_to_send"
        self.log(time=_iso(now), event="files_thumbs", business=business, result=sent, asked=len(wanted["items"]), **counts)
        return {**counts, "sent": sent}

    def _loop(self) -> None:
        while True:
            for business in self.businesses():
                try:
                    self.once(business)
                except Exception as error:   # noqa: BLE001 - one business's failure never stops the job
                    self.log(time=_iso(time.time()), event="files_thumbs", business=business, result="failed", why=type(error).__name__[:40])
            if self._stop.wait(self.every):
                return

    def start(self) -> None:
        threading.Thread(target=self._loop, name="files-thumbs", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
