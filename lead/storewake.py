"""The lead's wake from the session store (docs/lead.md, "Woken by the
store"; docs/sessions.md, "Change streams").

The lead's threads used to ask the store on a clock: the answers to
requests every 15 seconds, the owner's direction and feedback every 5, the
purpose lines every minute, the learning every two. Now one thread follows
the company's changes on the store's writers' port (`GET
/v1/changes/stream`, the lead's own writer token, metadata only, the types
in WAKES) and wakes the thread an event is for. Each thread still reads
through its own route exactly as before: an event says only that it is
worth looking now.

While the stream follows, each thread's clock becomes a net (NET_SECONDS);
while it does not (a store from before the stream answers 404, a dropped
connection), the threads keep their own intervals, exactly as before.
Standard library only.
"""

from __future__ import annotations

import http.client
import re
import threading
import time
import urllib.parse

# What wakes whom: an event's type -> the threads it is for.
WAKES = {
    "request.answered": ("answers",),
    "direction.given": ("desk",),
    "feedback.given": ("desk",),
    "state.changed": ("purpose", "learning"),
    "pr.opened": ("purpose",),
    "pr.merged": ("purpose",),
    "pr.closed": ("purpose",),
    "request.opened": ("learning",),
    "request.revised": ("learning",),
}
NAMES = ("answers", "desk", "purpose", "learning")
# A thread's clock while the stream follows: it still looks this often.
NET_SECONDS = 600.0
WAITS = (1, 2, 5, 10, 30, 60)
STALE_SECONDS = 600
READ_SECONDS = 60          # the store sends a comment every 15 s
MAX_LINE = 1 << 20
_ID_RE = re.compile(r"(?:0|[1-9][0-9]{0,18})")
_TYPE_RE = re.compile(r"[a-z][a-z_]{0,30}\.[a-z][a-z_]{0,30}")


class StoreWake:
    def __init__(self, sessions_url: str, token, log=None, connect=None, sleep=None, monotonic=time.monotonic):
        parts = urllib.parse.urlsplit(sessions_url or "")
        self.base = (parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)) \
            if parts.scheme in ("http", "https") and parts.hostname else None
        self.token = token
        self.log = log or (lambda **_fields: None)
        self.events = {name: threading.Event() for name in NAMES}
        self.following = False
        self.cursor: str | None = None
        self._connect = connect or self._http
        self._sleep = sleep
        self._monotonic = monotonic

    def _http(self):
        scheme, host, port = self.base
        kind = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        return kind(host, port, timeout=READ_SECONDS)

    # -- the threads' side -------------------------------------------------------

    def wait(self, name: str, stop: threading.Event, seconds: float) -> bool:
        """Wait `seconds` (while the stream follows, NET_SECONDS at least),
        or until an event for `name` arrives, or until `stop`. True when
        stopping, as `stop.wait` answers."""
        if self.following:
            seconds = max(seconds, NET_SECONDS)
        event = self.events[name]
        deadline = self._monotonic() + seconds
        while not stop.is_set():
            left = deadline - self._monotonic()
            if left <= 0 or event.wait(min(left, 1.0)):
                break
        event.clear()
        return stop.is_set()

    def take(self, name: str) -> bool:
        """Did an event for `name` arrive since it was last taken?"""
        if self.events[name].is_set():
            self.events[name].clear()
            return True
        return False

    # -- following the store -----------------------------------------------------

    def once(self, stop: threading.Event | None = None) -> str:
        """One connection, followed until it ends: `ended`, `no_token`,
        `old_store`, `refused`, `status` or `broken`."""
        if self.base is None:
            return "no_store"
        token = self.token()
        if not token:
            return "no_token"
        conn = self._connect()
        try:
            headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}
            if self.cursor is not None:
                headers["Last-Event-ID"] = self.cursor
            conn.request("GET", "/v1/changes/stream?types=" + ",".join(WAKES), headers=headers)
            response = conn.getresponse()
            if response.status == 404:
                return "old_store"
            if response.status in (401, 403):
                return "refused"
            if response.status != 200:
                return "status"
            self.following = True
            self.log(event="storewake", result="following")
            ident = kind = None
            while stop is None or not stop.is_set():
                raw = response.fp.readline(MAX_LINE)
                if not raw:
                    return "ended"
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line == "":
                    if ident is not None:
                        self.cursor = ident
                    for name in WAKES.get(kind or "", ()):
                        self.events[name].set()
                    ident = kind = None
                elif line.startswith("id: "):
                    ident = line[4:] if _ID_RE.fullmatch(line[4:]) else None
                elif line.startswith("event: "):
                    kind = line[7:] if _TYPE_RE.fullmatch(line[7:]) else None
            return "ended"
        except (OSError, http.client.HTTPException):
            return "broken"
        finally:
            self.following = False
            conn.close()

    def run(self, stop: threading.Event) -> None:
        sleep = self._sleep or stop.wait
        tries = 0
        while not stop.is_set():
            began = self._monotonic()
            why = self.once(stop)
            if why == "ended" and self._monotonic() - began > 5:
                tries = 0
                continue
            if why in ("old_store", "refused", "no_token", "no_store"):
                self.log(event="storewake", result="waiting", reason=why)
                sleep(STALE_SECONDS)
                continue
            sleep(WAITS[min(tries, len(WAITS) - 1)])
            tries += 1
