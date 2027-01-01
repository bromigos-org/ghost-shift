"""The BRODEC bridge's event stream (docs/sessions.md, "Change streams" and
"Service readers"): `GET /v1/svc/stream` on the service port is what the
bridge follows to forward the company's events to the owner's phone. This
test holds the store's side of that contract without a database: the real
ServicePort routes, the real `live_stream` builds the stream and the real
Notifier wakes it, and only the event table is a stand-in (EventTable,
below), modelled on `Store.live_head`, `Store.live_page` and the
`pg_notify('ses_events', ...)` of `Store._insert_event`.

The relay to the phone itself is brodec's (control#3615, narrowed)."""

from __future__ import annotations

import base64
import os
import queue
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
from test_sessions import TOKEN_FILES, config  # noqa: E402

# Within this, an event appended after `ready` reaches the bridge. The stream's
# own keep-alive poll is set far above it in these tests, so only the store's
# NOTIFY can deliver an event in time.
DELIVERED_WITHIN = 5.0


class EventTable:
    """The event table and its NOTIFY, in memory. Each method mirrors the
    Store method of the same name (sessions/sessions.py, "the change
    streams"): `live_head` the newest `tenant_seq` or 0; `live_page` the
    events after the cursor and at or below the head, oldest first, that
    match `kinds` (exact types and `prefix.*`) and `session_id`, at most
    `limit`, with the cursor to go on from (the last one's when the page is
    full, else the head, so the cursor passes what the filter skipped);
    nothing for a company the table has no rows of, as row-level security
    gives. `append` takes the next gapless `tenant_seq` and then wakes the
    company's streams with the payload `Store._insert_event` notifies,
    `<tenant id>:<session id>:<seq>`."""

    def __init__(self, notifier: S.Notifier):
        self.notifier = notifier
        self.rows: dict = {}
        self.lock = threading.Lock()

    def append(self, tenant: S.Tenant, anchor: str, kind: str, payload: dict) -> dict:
        session_id = S.ids.session_id(tenant.id, anchor)
        with self.lock:
            rows = self.rows.setdefault(tenant.id, [])
            seq = sum(1 for row in rows if row["session_id"] == session_id) + 1
            at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            event = {"event_id": f"evt-{tenant.slug}-{len(rows) + 1}", "session_id": session_id, "seq": seq, "tenant_seq": len(rows) + 1,
                     "type": kind, "occurred_at": at, "recorded_at": at, "actor": {"kind": "system", "id": "tick"}, "attempt_id": None,
                     "parent_seq": None, "source": {"adapter": "gh-tick", "key": f"{anchor}/{len(rows) + 1}", "url": None}, "class": "operational",
                     "expires_at": at, "payload": payload, "evidence": None}
            rows.append(event)
        self.notifier.wake(f"{tenant.id}:{session_id}:{seq}")
        return event

    def live_head(self, tenant: S.Tenant) -> int:
        with self.lock:
            return len(self.rows.get(tenant.id, []))

    def live_page(self, tenant: S.Tenant, after: int, kinds: tuple = (), session_id: str | None = None, limit: int = S.LIVE_PAGE) -> tuple:
        exact = [k for k in kinds if not k.endswith(".*")]
        prefixes = [k[:-1] for k in kinds if k.endswith(".*")]
        with self.lock:
            rows = list(self.rows.get(tenant.id, []))
        head = len(rows)
        if head <= after:
            return [], after
        found = [dict(row) for row in rows if after < row["tenant_seq"] <= head
                 and (not kinds or row["type"] in exact or any(row["type"].startswith(p) for p in prefixes))
                 and (not session_id or row["session_id"] == session_id)][:limit]
        return found, (found[-1]["tenant_seq"] if len(found) == limit else head)

    def hidden_sessions(self, tenant: S.Tenant, role) -> frozenset:
        # No owners-only job in these companies: nothing is hidden (overview.hidden_sessions).
        return frozenset()

    live_meta = staticmethod(S.Store.live_meta)


class Follower:
    """Reads a stream on its own thread, as the bridge's HTTP client would,
    and hands over each server-sent message as {id, event, data}."""

    def __init__(self, stream: S.Stream):
        self.stream = stream
        self.messages: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for chunk in self.stream.chunks:
            text = chunk.decode()
            message = {}
            for line in text.strip("\n").split("\n"):
                key, _, value = line.partition(": ")
                if key in ("id", "event", "data"):
                    message[key] = S.json.loads(value) if key == "data" else value
            self.messages.put(message)

    def next(self, timeout: float, event: str | None = None) -> dict:
        """The next message with an `event:` (of that type, when named)."""
        deadline = time.monotonic() + timeout
        while True:
            message = self.messages.get(timeout=max(0.0, deadline - time.monotonic()))
            if "event" in message and (event is None or message["event"] == event):
                return message

    def nothing_within(self, seconds: float) -> list:
        """The messages with an `event:` that arrive within `seconds`."""
        seen, deadline = [], time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            try:
                message = self.messages.get(timeout=left)
            except queue.Empty:
                break
            if "event" in message:
                seen.append(message)
        return seen


class BridgeStreamTest(unittest.TestCase):
    def setUp(self):
        self.heartbeat, S.HEARTBEAT_SECONDS = S.HEARTBEAT_SECONDS, 60.0
        self.dir = tempfile.TemporaryDirectory()
        self.tokens = {}
        for name in TOKEN_FILES:
            self.tokens[name] = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
            with open(os.path.join(self.dir.name, name), "w") as handle:
                handle.write(self.tokens[name] + "\n")
        self.config = config(self.dir.name)
        self.notifier = S.Notifier(connect=None, log=lambda **f: None)
        self.table = EventTable(self.notifier)
        self.logs = []
        self.port = S.ServicePort(self.table, self.config, self.notifier, log=lambda **f: self.logs.append(f))
        self.bromigos, self.example = self.config.tenants["bromigos"], self.config.tenants["example-co"]
        self.opened = []

    def tearDown(self):
        for stream in self.opened:
            stream.stop("test_over")
            stream.close()
        S.HEARTBEAT_SECONDS = self.heartbeat
        self.dir.cleanup()

    def ask(self, target: str, token: str | None = "reader_bridge", method: str = "GET", headers: dict | None = None):
        sent = dict(headers or {})
        if token:
            sent["authorization"] = f"Bearer {self.tokens[token]}"
        answer = self.port.handle(method, target, sent, "192.0.2.9")
        if isinstance(answer, S.Stream):
            self.opened.append(answer)
        return answer

    def follow(self, target: str = "/v1/svc/stream", **kw) -> Follower:
        answer = self.ask(target, **kw)
        self.assertIsInstance(answer, S.Stream, answer)
        return Follower(answer)

    def test_a_live_event_reaches_the_bridge_whole_within_seconds(self):
        self.table.append(self.bromigos, "github:42#6", "session.opened", {"title": "before the bridge came"})
        bridge = self.follow()
        ready = bridge.next(DELIVERED_WITHIN)
        self.assertEqual((ready["event"], ready["id"], ready["data"]["companies"]), ("ready", "bromigos:1", ["bromigos"]))
        self.assertEqual(bridge.nothing_within(0.3), [], "no cursor: it starts at the head and replays nothing")
        written = threading.Timer(0.2, self.table.append, (self.bromigos, "github:42#7", "attempt.started", {"issue": 7, "ghost": "nova"}))
        started = time.monotonic()
        written.start()
        event = bridge.next(DELIVERED_WITHIN)
        took = time.monotonic() - started
        self.assertLess(took, DELIVERED_WITHIN)
        self.assertEqual(event["event"], "attempt.started")
        self.assertEqual(event["id"], "bromigos:2")
        self.assertEqual(event["data"]["tenant"], "bromigos")
        self.assertEqual(event["data"]["payload"], {"issue": 7, "ghost": "nova"}, "the bridge reads events whole, as /events gives them")
        self.assertEqual(event["data"]["session_id"], S.ids.session_id(self.bromigos.id, "github:42#7"))
        self.assertTrue(any(f.get("decision") == "streaming" and f.get("who") == "reader:bridge" for f in self.logs), self.logs)

    def test_only_the_bridges_own_companies(self):
        bridge = self.follow()
        bridge.next(DELIVERED_WITHIN, "ready")
        # The bridge serves bromigos alone (its `tenants`): example-co's event wakes nothing and is never forwarded.
        self.table.append(self.example, "github:42#8", "attempt.started", {"issue": 8})
        self.assertEqual(bridge.nothing_within(0.5), [])
        self.table.append(self.bromigos, "github:42#9", "attempt.started", {"issue": 9})
        event = bridge.next(DELIVERED_WITHIN)
        self.assertEqual((event["data"]["tenant"], event["data"]["payload"]["issue"]), ("bromigos", 9))
        self.assertEqual(self.ask("/v1/svc/stream?companies=example-co")[0], 404)
        self.assertIsInstance(self.ask("/v1/svc/stream?companies=bromigos"), S.Stream)

    def test_a_dropped_bridge_resumes_with_exactly_what_it_missed(self):
        for n in range(1, 4):
            self.table.append(self.bromigos, f"github:42#{n}", "attempt.started", {"issue": n})
        # Last-Event-ID wins over `after`.
        bridge = self.follow("/v1/svc/stream?after=bromigos:0", headers={"last-event-id": "bromigos:1"})
        # The very first event is `ready` at the cursor given: nothing replayed before it, and no reset.
        first = bridge.next(DELIVERED_WITHIN)
        self.assertEqual((first["event"], first["id"]), ("ready", "bromigos:1"))
        got = [bridge.next(DELIVERED_WITHIN) for _ in range(2)]
        self.assertEqual([(m["id"], m["data"]["payload"]["issue"]) for m in got], [("bromigos:2", 2), ("bromigos:3", 3)])
        self.assertEqual(bridge.nothing_within(0.3), [])
        # A cursor from the future (a restored database): a reset to the head, then ready, never an old event.
        ahead = self.follow(headers={"last-event-id": "bromigos:99"})
        reset = ahead.next(DELIVERED_WITHIN)
        self.assertEqual((reset["event"], reset["data"]["companies"], reset["id"]), ("reset", ["bromigos"], "bromigos:3"))
        self.assertEqual(ahead.next(DELIVERED_WITHIN)["event"], "ready")

    def test_a_types_filter_forwards_only_matches_and_moves_the_cursor(self):
        bridge = self.follow("/v1/svc/stream?types=request.*,choice.made")
        bridge.next(DELIVERED_WITHIN, "ready")
        self.table.append(self.bromigos, "github:42#10", "attempt.started", {"issue": 10})
        self.table.append(self.bromigos, "github:42#10", "request.opened", {"question": "Which track?"})
        event = bridge.next(DELIVERED_WITHIN)
        self.assertEqual((event["event"], event["id"]), ("request.opened", "bromigos:2"))
        self.table.append(self.bromigos, "github:42#10", "attempt.finished", {"issue": 10})
        # Skipped by the filter, yet the cursor passes it: an `id:` line alone.
        deadline = time.monotonic() + DELIVERED_WITHIN
        while True:
            message = bridge.messages.get(timeout=max(0.0, deadline - time.monotonic()))
            self.assertNotIn("event", message, "attempt.finished is not forwarded")
            if message.get("id") == "bromigos:3":
                break
        # The exact type in the list is forwarded too, not only the prefix.
        self.table.append(self.bromigos, "github:42#10", "choice.made", {"choice": "house"})
        event = bridge.next(DELIVERED_WITHIN)
        self.assertEqual((event["event"], event["id"], event["data"]["payload"]), ("choice.made", "bromigos:4", {"choice": "house"}))

    def test_what_is_refused(self):
        self.assertEqual(self.ask("/v1/svc/stream", token=None)[0], 401)
        self.assertEqual(self.ask("/v1/svc/stream", token="writer_bridge")[0], 401, "the bridge's writer token is not a reader's")
        self.assertEqual(self.ask("/v1/svc/stream", method="POST")[0], 405)
        for bad in ("/v1/svc/stream?after=bromigos", "/v1/svc/stream?after=bromigos:x", "/v1/svc/stream?types=" + ",".join(f"t{n}.x" for n in range(21)),
                    "/v1/svc/stream?companies=Bromigos!", "/v1/svc/stream?session=ses_x"):
            self.assertEqual(self.ask(bad)[0], 400, bad)
        self.assertEqual(self.ask("/v1/svc/stream", headers={"last-event-id": "a:1,a:2"})[0], 400)
        # The service port holds 16 streams; the 17th is refused until one closes.
        for _ in range(16):
            self.assertIsInstance(self.ask("/v1/svc/stream"), S.Stream)
        refused = self.ask("/v1/svc/stream")
        self.assertEqual(refused[0], 503)
        self.assertTrue(any(f.get("reason") == "too_many_streams" for f in self.logs))
        self.opened.pop().close()
        self.assertIsInstance(self.ask("/v1/svc/stream"), S.Stream)


if __name__ == "__main__":
    unittest.main()
