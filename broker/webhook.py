"""Plane's webhooks: a doorbell for the tick (docs/plane.md, "The early
tick"; docs/security.md, "Plane's webhooks").

Plane's Celery worker POSTs an event to the webhook listener (its own port,
BROKER_WEBHOOK_PORT, 8086, which the lab lets in from Plane's worker pods
only) at `/v1/plane/webhook/<business>`. The listener takes it only when

  * the business has a Plane here and a webhook secret
    (`<plane dir>/<business>/webhook_secret`, which the lab's secret store
    fills, and which the lab's Plane setup job gives the webhook row);
  * `X-Plane-Signature` is the HMAC-SHA256 (hex) of the body with that
    secret (compared in constant time), as Plane's webhook_task.py signs it;
  * `X-Plane-Event` is a work item's (`issue`) or a comment's
    (`issue_comment`); any other event is answered 200 and ignored, so Plane
    does not switch the webhook off for it;
  * `X-Plane-Delivery` (a UUID) has not been taken in the last day (a
    replay is answered 200 and does nothing);
  * the body is one JSON object whose `workspace_slug` is the business's
    workspace.

Then it does one thing: it rings the business's doorbell (`Wakes.ring`).
Nothing in the event is read further, kept or passed on: the tick re-reads
Plane with its own route and decides, exactly as on a regular tick. The
heartbeat, while it sleeps between beats, asks the broker's main port
whether the bell rang (`POST /v1/wake`, with its own identity token), and
starts the tick early when it did. `Wakes.take` hands a ring out at most
once every WAKE_MIN_SECONDS per business, however many events arrive, so a
burst of events cannot spin ticks.

Every decision is one log line: never the body, the signature or the
secret."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass, field

WEBHOOK_SECRET_FILE = "webhook_secret"
WEBHOOK_EVENTS = ("issue", "issue_comment")
MAX_WEBHOOK_BYTES = 512 * 1024
DELIVERY_SECONDS = 86400
MAX_DELIVERIES = 20000
# The bell is handed out at most this often per business: a burst of events
# is one early tick, never many.
WAKE_MIN_SECONDS = 120
# A ring nobody takes within this long is forgotten (the regular beat has
# come and gone by then).
WAKE_KEEP_SECONDS = 3600
WEBHOOK_LIMITS = {"request_seconds": 10.0, "idle_seconds": 5.0, "max_connections": 16, "max_per_source": 8}

_ROUTE_RE = re.compile(r"/v1/plane/webhook/([a-z0-9][a-z0-9-]{0,40})")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SIGNATURE_RE = re.compile(r"[0-9a-f]{64}")
_SECRET_RE = re.compile(r"[!-~]{16,256}")

OK = (200, {"status": "ok"})
IGNORED = (200, {"status": "ignored"})
FORBIDDEN = (403, {"error": "forbidden"})
NOT_FOUND = (404, {"error": "not found"})
NOT_ALLOWED = (405, {"error": "method not allowed"})


class Wakes:
    """Per business: whether something rang the bell (with why, in fixed
    words: REASONS), and when the bell was last handed out. In memory: a
    restart forgets a ring, and the regular beat still comes.

    Rung by Plane's webhook (`plane`), by the lead's start request
    (`lead`, broker.py), by a person's choice on a card in the session
    store (`choice`, bell.py), and by VECTOR's desk handing over a ticket
    from a call or recording what came of one (`desk`, broker.py), and by
    the event bus for an event whose source's rule says `tick` (`event`,
    relay.py; docs/events.md). `take` answers at once; `wait` holds the
    heartbeat's question until a ring can be handed out or the time is up,
    so a ring reaches the tick in about a second instead of at the next
    ask.

    Each ring is kept for every listener apart (LISTENERS): the heartbeat's,
    the shift controller's (docs/shift-controller.md) and the clock's of a
    tick on the forge (tickclock.py), so a ring one of
    them takes is never one the other misses."""

    REASONS = ("plane", "lead", "choice", "desk", "event")
    LISTENERS = ("heartbeat", "controller", "clock")

    def __init__(self, clock=time.time, min_seconds: float = WAKE_MIN_SECONDS):
        self._clock = clock
        self._min = min_seconds
        self._lock = threading.Condition()
        self._rung: dict = {}
        self._why: dict = {}
        self._given: dict = {}

    def ring(self, business: str, why: str = "plane") -> None:
        if why not in self.REASONS:
            raise ValueError(f"not a reason: {why!r}")
        with self._lock:
            now = self._clock()
            for listener in self.LISTENERS:
                self._rung.setdefault((business, listener), now)
                self._why.setdefault((business, listener), set()).add(why)
            self._lock.notify_all()

    def _take(self, business: str, now: float, listener: str = "heartbeat") -> tuple:
        """(True, reasons) once for a ring, never twice within the minimum;
        (False, (), seconds until it could be) otherwise. Under the lock."""
        if listener not in self.LISTENERS:
            raise ValueError(f"not a listener: {listener!r}")
        key = (business, listener)
        rung = self._rung.get(key)
        if rung is None or now - rung > WAKE_KEEP_SECONDS:
            self._rung.pop(key, None)
            self._why.pop(key, None)
            return False, (), None
        left = self._min - (now - self._given.get(key, -math.inf))
        if left > 0:
            return False, (), left
        del self._rung[key]
        self._given[key] = now
        return True, tuple(sorted(self._why.pop(key, ()))), None

    def take(self, business: str, listener: str = "heartbeat") -> bool:
        """True once for a ring, and never twice within WAKE_MIN_SECONDS."""
        with self._lock:
            return self._take(business, self._clock(), listener)[0]

    def wait(self, business: str, seconds: float, monotonic=time.monotonic, listener: str = "heartbeat") -> tuple:
        """(woken, reasons): as `take`, but waits up to `seconds` for a ring
        that can be handed out."""
        deadline = monotonic() + max(0.0, seconds)
        with self._lock:
            while True:
                woken, why, later = self._take(business, self._clock(), listener)
                left = deadline - monotonic()
                if woken or left <= 0:
                    return woken, why
                self._lock.wait(min(left, later) if later is not None else left)


class Deliveries:
    """The delivery ids taken in the last DELIVERY_SECONDS."""

    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: dict = {}

    def take(self, delivery: str) -> bool:
        now = self._clock()
        with self._lock:
            if len(self._seen) >= MAX_DELIVERIES:
                for old in [d for d, at in self._seen.items() if now - at >= DELIVERY_SECONDS] or sorted(self._seen, key=self._seen.get)[:MAX_DELIVERIES // 10]:
                    del self._seen[old]
            if now - self._seen.get(delivery, -math.inf) < DELIVERY_SECONDS:
                return False
            self._seen[delivery] = now
            return True


def signed(secret: str, body: bytes, signature: str) -> bool:
    """Is `signature` the HMAC-SHA256 of the body Plane signed? Plane signs
    `json.dumps(payload)` and sends the payload as JSON: the raw body is
    checked, and so is the body as Python's default dumps writes it again
    (the same bytes Plane signed, whatever the sender's spacing)."""
    key = secret.encode("utf-8")
    if hmac.compare_digest(hmac.new(key, body, hashlib.sha256).hexdigest(), signature):
        return True
    try:
        again = json.dumps(json.loads(body.decode("utf-8"))).encode("utf-8")
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    return again != body and hmac.compare_digest(hmac.new(key, again, hashlib.sha256).hexdigest(), signature)


@dataclass
class WebhookPort:
    """What the webhook listener serves: POST /v1/plane/webhook/<business>,
    and nothing else. `sites` are the Plane desk's (business -> site, for
    its workspace), `secret_dir` its token directory."""
    sites: dict
    secret_dir: str
    wakes: Wakes
    log: object
    clock: object = time.time
    deliveries: Deliveries = field(default=None)
    # The lab's alerts (labalerts.py): POST /v1/alertmanager/<business>, from
    # Alertmanager's pods (the lab's network policy). None: not served.
    alerts: object = None

    def __post_init__(self):
        if self.deliveries is None:
            self.deliveries = Deliveries(self.clock)

    def body_limit(self, method: str, target: str) -> int:
        return MAX_WEBHOOK_BYTES

    def secret(self, business: str) -> str | None:
        if not self.secret_dir:
            return None
        try:
            with open(os.path.join(self.secret_dir, business, WEBHOOK_SECRET_FILE), "rb") as handle:
                value = handle.read(1024).decode("ascii").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return value if _SECRET_RE.fullmatch(value) else None

    def _audit(self, remote: str, decision: str, reason: str, **more) -> None:
        self.log(time=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())), event="plane_webhook", decision=decision, reason=reason,
                 remote=remote, **more)

    def handle(self, method: str, target: str, headers: dict, remote: str = "", body: bytes = b"") -> tuple:
        if self.alerts is not None:
            from labalerts import ROUTE_RE as ALERTS_ROUTE_RE  # beside this file
            alerts = ALERTS_ROUTE_RE.fullmatch(target.split("?", 1)[0])
            if alerts is not None:
                return self.alerts.handle(method, alerts.group(1), headers, remote, body)
        match = _ROUTE_RE.fullmatch(target.split("?", 1)[0])
        if match is None:
            return NOT_FOUND
        if method != "POST":
            return NOT_ALLOWED
        business = match.group(1)
        site = self.sites.get(business)
        secret = self.secret(business) if site is not None else None
        if secret is None:
            self._audit(remote, "refused", "no_webhook_for_business", business=business if site is not None else None)
            return NOT_FOUND
        signature = (headers.get("x-plane-signature") or "").strip().lower()
        if not _SIGNATURE_RE.fullmatch(signature) or not signed(secret, body, signature):
            self._audit(remote, "refused", "bad_signature", business=business, bytes=len(body))
            return FORBIDDEN
        event = headers.get("x-plane-event") or ""
        delivery = (headers.get("x-plane-delivery") or "").strip().lower()
        if not _UUID_RE.fullmatch(delivery):
            self._audit(remote, "refused", "no_delivery", business=business)
            return FORBIDDEN
        if event not in WEBHOOK_EVENTS:
            self._audit(remote, "ignored", "other_event", business=business, plane_event=event[:30] if re.fullmatch(r"[a-z_]{1,30}", event) else None)
            return IGNORED
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            data = None
        if not isinstance(data, dict) or data.get("workspace_slug") != site.workspace:
            self._audit(remote, "refused", "other_workspace", business=business)
            return FORBIDDEN
        if not self.deliveries.take(delivery):
            self._audit(remote, "ignored", "replayed_delivery", business=business)
            return IGNORED
        self.wakes.ring(business, "plane")
        self._audit(remote, "rang", "ok", business=business, plane_event=event)
        return OK
