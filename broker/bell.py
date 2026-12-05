"""The tick's bell from the session store (docs/plane.md, "The early tick";
docs/sessions.md, "Change streams").

A person's choice on a card (retry, narrower, hand off, drop, accept,
decline, a proposal or a job) is carried out by the tick. Without this it
waits for the next beat, up to ten minutes. The broker follows each of its
businesses' changes on the store's writers' port (`GET /v1/changes/stream`,
its relay token, `Session-Tenant` the business, metadata only, the types in
TYPES) and rings that business's bell (webhook.py `Wakes`, reason
`choice`). The heartbeat, waiting on `POST /v1/wake`, then starts the tick
at once; the tick re-reads the choices itself and decides, as on any tick.
Nothing here reads a choice, keeps an event or passes anything on.

One thread per business. It starts at the store's head (no replay: a choice
made while the broker was down is carried out by the next beat), keeps the
cursor from each `id:` and comes back with Last-Event-ID after a dropped
connection, waiting 1, 2, 5, 10, 30, then 60 seconds between tries. A store
older than the stream (404) or a business the store does not relay for
(403) is asked again every STALE_SECONDS. Standard library only.
"""

from __future__ import annotations

import http.client
import re
import threading
import time
import urllib.parse

TYPES = ("choice.made",)
REASON = {"choice.made": "choice"}
WAITS = (1, 2, 5, 10, 30, 60)
STALE_SECONDS = 600
READ_SECONDS = 60          # the store sends a comment every 15 s; a minute of nothing is a dead connection
MAX_LINE = 1 << 20
_ID_RE = re.compile(r"(?:0|[1-9][0-9]{0,18})")
_TYPE_RE = re.compile(r"[a-z][a-z_]{0,30}\.[a-z][a-z_]{0,30}")


def store_base(sessions_url: str) -> tuple | None:
    """(scheme, host, port) of the store's writers' port, from the broker's
    append route (BROKER_SESSIONS_URL)."""
    parts = urllib.parse.urlsplit(sessions_url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def read_events(lines):
    """(id, event type) of each server-sent event in an iterator of text
    lines; (id, None) for a message that only moves the cursor."""
    ident, kind = None, None
    for line in lines:
        if line == "":
            if ident is not None or kind is not None:
                yield ident, kind
            ident, kind = None, None
        elif line.startswith("id: "):
            ident = line[4:] if _ID_RE.fullmatch(line[4:]) else None
        elif line.startswith("event: "):
            kind = line[7:] if _TYPE_RE.fullmatch(line[7:]) else None


class StoreBell:
    """Follows each business's changes in the store and rings its bell."""

    def __init__(self, sessions_url: str, token, businesses, wakes, log, connect=None, sleep=None):
        self.base = store_base(sessions_url)
        self.token = token
        self.businesses = tuple(businesses)
        self.wakes = wakes
        self.log = log
        self.stop = threading.Event()
        self._connect = connect or self._http
        self._sleep = sleep or self.stop.wait
        self.cursors: dict = {}

    def _http(self):
        scheme, host, port = self.base
        kind = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        return kind(host, port, timeout=READ_SECONDS)

    def start(self) -> list:
        if self.base is None:
            return []
        threads = [threading.Thread(target=self.follow, args=(business,), name=f"bell-{business}", daemon=True) for business in self.businesses]
        for thread in threads:
            thread.start()
        return threads

    def once(self, business: str) -> str:
        """One connection: follow until it ends. Returns why it ended, in
        fixed words: `ended`, `no_token`, `old_store`, `refused`, `status`,
        `broken`."""
        token = self.token()
        if not token:
            return "no_token"
        conn = self._connect()
        try:
            headers = {"Authorization": f"Bearer {token}", "Session-Tenant": business, "Accept": "text/event-stream"}
            if business in self.cursors:
                headers["Last-Event-ID"] = self.cursors[business]
            conn.request("GET", "/v1/changes/stream?types=" + ",".join(TYPES), headers=headers)
            response = conn.getresponse()
            if response.status == 404:
                return "old_store"
            if response.status in (401, 403):
                return "refused"
            if response.status != 200:
                return "status"
            self.log(event="bell", result="following", business=business)

            def lines():
                while not self.stop.is_set():
                    raw = response.fp.readline(MAX_LINE)
                    if not raw:
                        return
                    yield raw.decode("utf-8", "replace").rstrip("\r\n")
            for ident, kind in read_events(lines()):
                if ident is not None:
                    self.cursors[business] = ident
                if kind in REASON:
                    self.wakes.ring(business, REASON[kind])
                    self.log(event="bell", result="rang", business=business, because=REASON[kind])
            return "ended"
        except (OSError, http.client.HTTPException):
            return "broken"
        finally:
            conn.close()

    def follow(self, business: str) -> None:
        tries = 0
        while not self.stop.is_set():
            began = time.monotonic()
            why = self.once(business)
            if why == "ended" and time.monotonic() - began > 5:
                tries = 0
                continue
            if why in ("old_store", "refused", "no_token"):
                self.log(event="bell", result="waiting", business=business, reason=why)
                self._sleep(STALE_SECONDS)
                continue
            self._sleep(WAITS[min(tries, len(WAITS) - 1)])
            tries += 1
