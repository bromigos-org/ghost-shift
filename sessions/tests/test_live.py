"""The change streams (docs/sessions.md, "Change streams"): one company's
changes, a person's over every company they belong to, the service readers'
and the lab services' on the writers' port. Against a real Postgres, in
process and over real sockets: replay then follow, resume after a dropped
connection with Last-Event-ID, filters that still move the cursor, a reset
instead of a long replay, a viewer's metadata against a member's whole
event, and every company behind its own wall."""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, OWNER, STRANGER, VIEWER, DatabaseCase, fleet_event  # noqa: E402

_BASE_CONFIG = T.config


def live_config(token_dir: str) -> S.Config:
    """The tests' configuration, with the member of `bromigos` also a viewer
    of `example-co`: one person, whole events in one company, metadata in
    the other."""
    captured = {}
    original = S.parse_config
    try:
        S.parse_config = lambda text: captured.setdefault("data", json.loads(text))
        _BASE_CONFIG(token_dir)
    finally:
        S.parse_config = original
    cfg = captured["data"]
    cfg["tenants"]["example-co"]["members"].append({"sub": MEMBER, "role": "viewer"})
    return S.parse_config(json.dumps(cfg))


def parse(data: bytes) -> list:
    """Server-sent events as [{id, event, data, comment}], in order. A
    message with only `id:` is kept (it moves Last-Event-ID)."""
    out = []
    for block in data.decode().split("\n\n"):
        if not block.strip():
            continue
        message = {}
        for line in block.split("\n"):
            if line.startswith(":"):
                message["comment"] = line[1:].strip()
            elif ": " in line:
                name, _, value = line.partition(": ")
                message[name] = json.loads(value) if name == "data" else value
        out.append(message)
    return out


class Reader:
    """Pulls messages from an in-process Stream until a condition holds."""

    def __init__(self, stream):
        self.stream, self.messages = stream, []

    def until(self, done, seconds=20):
        """Reads until `done(messages)` holds; the stream's keep-alive is a
        second in these tests, so a wait that never ends fails in seconds."""
        deadline = time.monotonic() + seconds
        while not done(self.messages):
            if time.monotonic() > deadline:
                raise AssertionError(f"not reached: {self.messages}")
            self.messages += parse(next(self.stream.chunks))
        return self.messages

    def events(self, kind="decision.recorded"):
        """The events of one type (a new session's first is the store's
        `session.opened`); kind None for every event."""
        return [m for m in self.messages if m.get("event") not in (None, "ready", "reset") and "data" in m and kind in (None, m["event"])]


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LiveTest(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = live_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.heartbeat, S.HEARTBEAT_SECONDS = S.HEARTBEAT_SECONDS, 1.0
        cls.writer = S.WriterPort(cls.store, cls.config, log=lambda **f: cls.logs.append(f), notifier=cls.notifier)
        cls.writer.sleep = lambda _s: None
        cls.bromigos, cls.example = cls.config.tenants["bromigos"], cls.config.tenants["example-co"]

    @classmethod
    def tearDownClass(cls):
        S.HEARTBEAT_SECONDS = cls.heartbeat
        super().tearDownClass()

    def open(self, path, token=None, headers=None):
        answer = self.reader.handle("GET", path, {"authorization": f"Bearer {token or KEYS.token()}", **(headers or {})}, "192.0.2.2")
        self.assertIsInstance(answer, S.Stream, answer)
        return Reader(answer)

    def later(self, events, tenant="bromigos", delay=0.3):
        threading.Timer(delay, lambda: DatabaseCase.post(self, events, tenant=tenant)).start()

    def decision(self, key, anchor, text="d", tenant="bromigos"):
        return fleet_event(type_="decision.recorded", key=key, anchor=anchor, payload={"text": text})

    def head(self, tenant="bromigos"):
        return self.store.live_head(self.config.tenants[tenant])

    def test_late_subscriber_starts_at_the_head_then_follows(self):
        DatabaseCase.post(self, [self.decision("5001/1", "github:42#1001")])
        head = self.head()
        reader = self.open("/v1/t/bromigos/changes/stream")
        try:
            first = reader.until(lambda m: any(x.get("event") == "ready" for x in m))
            ready = next(m for m in first if m.get("event") == "ready")
            self.assertEqual((ready["id"], ready["data"]["cursor"], ready["data"]["companies"]), (str(head), str(head), ["bromigos"]))
            self.assertEqual(reader.events(None), [], "no replay without a cursor")
            self.later([self.decision("5001/2", "github:42#1001", "live")])
            started = time.monotonic()
            reader.until(lambda m: reader.events())
            self.assertLess(time.monotonic() - started, 10)
            event = reader.events()[0]
            self.assertEqual((event["event"], event["data"]["tenant"], event["data"]["payload"]["text"]), ("decision.recorded", "bromigos", "live"))
            self.assertEqual(event["id"], str(event["data"]["tenant_seq"]))
            self.assertEqual(event["data"]["tenant_seq"], head + 1)
        finally:
            reader.stream.close()

    def test_resume_replays_in_order_then_follows(self):
        anchor = "github:42#1002"
        DatabaseCase.post(self, [self.decision(f"5002/{n}", anchor, str(n)) for n in range(1, 4)])
        cursor = self.head() - 2
        reader = self.open(f"/v1/t/bromigos/changes/stream?after={cursor}")
        try:
            reader.until(lambda m: len(reader.events()) >= 2)
            seqs = [e["data"]["tenant_seq"] for e in reader.events()]
            self.assertEqual(seqs, [cursor + 1, cursor + 2])
            self.assertEqual([e["data"]["payload"]["text"] for e in reader.events()], ["2", "3"])
        finally:
            reader.stream.close()
        # Last-Event-ID wins over `after`.
        reader = self.open("/v1/t/bromigos/changes/stream?after=0", headers={"last-event-id": str(cursor + 1)})
        try:
            reader.until(lambda m: len(reader.events()) >= 1)
            self.assertEqual(reader.events()[0]["data"]["tenant_seq"], cursor + 2)
        finally:
            reader.stream.close()

    def test_filters_by_type_and_session_and_move_the_cursor(self):
        anchor, other = "github:42#1003", "github:42#1004"
        session_id = ids.session_id(self.bromigos.id, anchor)
        start = self.head()
        status, answer = DatabaseCase.post(self, [self.decision("5003/1", anchor), fleet_event(key="5003/2", anchor=anchor), self.decision("5003/3", other)])
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended"] * 3, answer)
        reader = self.open(f"/v1/t/bromigos/changes/stream?after={start}&types=attempt.*,pr.merged")
        try:
            reader.until(lambda m: any(set(x) == {"id"} for x in m) and reader.events(None))
            self.assertEqual([e["event"] for e in reader.events(None)], ["attempt.started"])
            moved = [m for m in reader.messages if set(m) == {"id"}]
            self.assertEqual(moved[-1]["id"], str(self.head()), "the cursor passes what the filter skipped")
        finally:
            reader.stream.close()
        reader = self.open(f"/v1/t/bromigos/changes/stream?after={start}&session={session_id}")
        try:
            reader.until(lambda m: len(reader.events(None)) >= 3)
            self.assertEqual([e["event"] for e in reader.events(None)], ["session.opened", "decision.recorded", "attempt.started"])
            self.assertTrue(all(e["data"]["session_id"] == session_id for e in reader.events(None)))
        finally:
            reader.stream.close()
        for bad in ("types=attempt", "types=Attempt.started", "types=" + ",".join(f"a.b{n}" for n in range(21)), "after=-1", "session=nope",
                    "bogus=1"):
            self.assertEqual(self.reader.handle("GET", f"/v1/t/bromigos/changes/stream?{bad}", {"authorization": f"Bearer {KEYS.token()}"}, "x")[0],
                             400, bad)

    def test_far_behind_or_ahead_is_a_reset_not_a_replay(self):
        anchor = "github:42#1005"
        start = self.head()
        for page in range(6):
            status, answer = DatabaseCase.post(self, [self.decision(f"5005/{page * 1000 + n + 1}", anchor, str(n)) for n in range(200)])
            self.assertEqual(status, 200, answer)
        self.assertGreater(self.head() - start, S.LIVE_REPLAY_MAX)
        for after in (start, self.head() + 50):
            reader = self.open(f"/v1/t/bromigos/changes/stream?after={after}")
            try:
                messages = reader.until(lambda m: any(x.get("event") == "ready" for x in m))
                kinds = [m.get("event") for m in messages if m.get("event")]
                self.assertEqual(kinds[:2], ["reset", "ready"])
                reset = messages[[m.get("event") for m in messages].index("reset")]
                self.assertEqual((reset["data"]["companies"], reset["data"]["cursor"]), (["bromigos"], str(self.head())))
                self.assertEqual(reader.events(None), [])
            finally:
                reader.stream.close()

    def test_a_viewer_reads_metadata_and_a_member_the_event(self):
        anchor = "github:42#1006"
        start = self.head()
        DatabaseCase.post(self, [self.decision("5006/1", anchor, "the words")])
        seen = {}
        for who in (OWNER, MEMBER, VIEWER):
            reader = self.open(f"/v1/t/bromigos/changes/stream?after={start}", token=KEYS.token(sub=who))
            try:
                reader.until(lambda m: reader.events())
                seen[who] = reader.events()[0]["data"]
            finally:
                reader.stream.close()
        self.assertEqual(seen[OWNER]["payload"]["text"], "the words")
        self.assertEqual(seen[MEMBER]["payload"]["text"], "the words")
        self.assertEqual(set(seen[VIEWER]), {"tenant", "event_id", "session_id", "seq", "tenant_seq", "type", "occurred_at", "recorded_at", "class", "actor"})
        self.assertEqual(seen[VIEWER]["actor"], {"kind": "planner"})
        self.assertNotIn("the words", json.dumps(seen[VIEWER]))
        # Service readers read events whole, as their /events does.
        answer = self.service.handle("GET", f"/v1/t/bromigos/changes/stream?after={start}", {"authorization": f"Bearer {self.tokens['reader_board']}"},
                                     "192.0.2.3")
        reader = Reader(answer)
        try:
            reader.until(lambda m: reader.events())
            self.assertEqual(reader.events()[0]["data"]["payload"]["text"], "the words")
        finally:
            reader.stream.close()

    def test_every_company_behind_its_wall(self):
        self.assertEqual(self.reader.handle("GET", "/v1/t/example-co/changes/stream", {"authorization": f"Bearer {KEYS.token()}"}, "x")[0], 404)
        self.assertEqual(self.reader.handle("GET", "/v1/t/bromigos/changes/stream", {"authorization": f"Bearer {KEYS.token(sub=STRANGER)}"}, "x")[0], 404)
        self.assertEqual(self.reader.handle("GET", "/v1/me/stream", {"authorization": f"Bearer {KEYS.token(sub=STRANGER)}"}, "x")[0], 404)
        self.assertEqual(self.service.handle("GET", "/v1/t/example-co/changes/stream", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "x")[0],
                         404)
        # The owner's stream of every company shows only theirs, though the other company writes too.
        start = {slug: self.head(slug) for slug in ("bromigos", "example-co")}
        reader = self.open("/v1/me/stream", token=KEYS.token(sub=OWNER))
        try:
            reader.until(lambda m: any(x.get("event") == "ready" for x in m))
            self.later([self.decision("5007/1", "github:42#1007", "theirs")], tenant="example-co", delay=0.1)
            self.later([self.decision("5007/2", "github:42#1008", "ours")], delay=0.6)
            reader.until(lambda m: reader.events())
            self.assertEqual([(e["data"]["tenant"], e["data"]["payload"]["text"]) for e in reader.events()], [("bromigos", "ours")])
        finally:
            reader.stream.close()
        self.assertEqual(self.head("example-co"), start["example-co"] + 2, "the other company's session and event were written")

    def test_a_person_stream_over_two_companies_resumes_with_one_cursor(self):
        token = KEYS.token(sub=MEMBER)
        reader = self.open("/v1/me/stream", token=token)
        try:
            messages = reader.until(lambda m: any(x.get("event") == "ready" for x in m))
            ready = next(m for m in messages if m.get("event") == "ready")
            self.assertEqual(sorted(ready["data"]["companies"]), ["bromigos", "example-co"])
            vector = dict(part.split(":") for part in ready["id"].split(","))
            self.assertEqual(set(vector), {"bromigos", "example-co"})
            self.later([self.decision("5008/1", "github:42#1009", "in example")], tenant="example-co", delay=0.1)
            self.later([self.decision("5008/2", "github:42#1010", "in bromigos")], delay=0.4)
            reader.until(lambda m: len(reader.events()) >= 2)
            by = {e["data"]["tenant"]: e for e in reader.events()}
            self.assertEqual(by["bromigos"]["data"]["payload"]["text"], "in bromigos")
            self.assertNotIn("payload", by["example-co"]["data"], "a viewer there: metadata only")
            last = reader.events()[-1]["id"]
        finally:
            reader.stream.close()
        # Cut. One more in each while nobody listens; the cursor brings exactly those.
        DatabaseCase.post(self, [self.decision("5008/3", "github:42#1009", "missed one")], tenant="example-co")
        DatabaseCase.post(self, [self.decision("5008/4", "github:42#1010", "missed two")])
        reader = self.open("/v1/me/stream", token=token, headers={"last-event-id": last})
        try:
            reader.until(lambda m: len(reader.events()) >= 2)
            self.assertEqual(sorted(e["data"]["tenant"] for e in reader.events()), ["bromigos", "example-co"])
            self.assertEqual([e["data"].get("payload", {}).get("text") for e in reader.events() if e["data"]["tenant"] == "bromigos"], ["missed two"])
        finally:
            reader.stream.close()
        # A company the cursor did not name is a reset for that company; a bad cursor is 400.
        reader = self.open("/v1/me/stream", token=token, headers={"last-event-id": f"bromigos:{self.head()}"})
        try:
            messages = reader.until(lambda m: any(x.get("event") == "ready" for x in m))
            self.assertEqual(next(m for m in messages if m.get("event") == "reset")["data"]["companies"], ["example-co"])
        finally:
            reader.stream.close()
        for bad in ("bromigos", "bromigos:x", "Bromigos:1", "a:1,a:2"):
            self.assertEqual(self.reader.handle("GET", "/v1/me/stream", {"authorization": f"Bearer {token}", "last-event-id": bad}, "x")[0], 400, bad)
        self.assertEqual(self.reader.handle("GET", "/v1/me/stream?companies=example-co", {"authorization": f"Bearer {KEYS.token()}"}, "x")[0], 404)

    def test_the_service_stream_and_the_writers_stream(self):
        start = self.head()
        DatabaseCase.post(self, [fleet_event(key="5009/1", anchor="github:42#1011")])
        answer = self.service.handle("GET", f"/v1/svc/stream?after=bromigos:{start}", {"authorization": f"Bearer {self.tokens['reader_bridge']}"}, "x")
        reader = Reader(answer)
        try:
            reader.until(lambda m: reader.events("attempt.started"))
            self.assertEqual(reader.events("attempt.started")[0]["data"]["payload"]["issue"], 7)
        finally:
            reader.stream.close()
        # The lab's services: their own company only, metadata only.
        for writer, tenant in (("writer_broker", "bromigos"), ("writer_lead_bromigos", None)):
            headers = {"authorization": f"Bearer {self.tokens[writer]}"}
            if tenant:
                headers["session-tenant"] = tenant
            answer = self.writer.handle("GET", f"/v1/changes/stream?after={start}&types=attempt.started", headers, "192.0.2.1")
            reader = Reader(answer)
            try:
                reader.until(lambda m: reader.events(None))
                self.assertEqual([e["event"] for e in reader.events(None)], ["attempt.started"], "the filter leaves session.opened out")
                self.assertNotIn("payload", reader.events(None)[0]["data"])
            finally:
                reader.stream.close()
        refused = (({"authorization": f"Bearer {self.tokens['writer_broker_one']}", "session-tenant": "example-co"}, 403),
                   ({"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos"}, 403),
                   ({"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}", "session-tenant": "example-co"}, 403),
                   ({"authorization": "Bearer nobody-nobody-nobody-nobody-nobody"}, 403))
        for headers, status in refused:
            self.assertEqual(self.writer.handle("GET", "/v1/changes/stream", headers, "x")[0], status, headers)
        self.assertEqual(S.WriterPort(self.store, self.config).handle("GET", "/v1/changes/stream",
                                                                      {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                                                      "x")[0], 404)

    def test_a_stream_ends_with_its_token(self):
        reader = self.open("/v1/t/bromigos/changes/stream", token=KEYS.token(exp_in=2))
        try:
            reader.until(lambda m: any(x.get("event") == "token-expired" for x in m))
        finally:
            reader.stream.close()

    def test_a_notice_wakes_a_long_poll(self):
        """The notices' long poll is woken by the notice, not by reading the
        table every second."""
        from test_requests import ask, pass_on
        maker = S.NoticeMaker(self.config, self.pool, log=lambda **f: None)
        maker.process(self.bromigos)
        after = self.get("/v1/me/notices")[1]["next"]
        anchor = "github:42#1012"
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": anchor}
        status, answer, *_ = self.writer.handle("POST", "/v1/append", headers, "192.0.2.3", json.dumps({"schema": 1, "events": [ask(key="live-1", anchor=anchor)]}).encode())
        self.assertEqual((status, answer["receipts"][0]["status"]), (200, "appended"), answer)
        pass_on(self, answer["receipts"][0])
        result = {}

        def wait():
            result["page"] = self.get(f"/v1/me/notices?after={after}&wait=20")[1]
            result["at"] = time.monotonic()
        waiter = threading.Thread(target=wait)
        waiter.start()
        time.sleep(0.5)
        made = time.monotonic()
        maker.process(self.bromigos)
        waiter.join(25)
        self.assertTrue(result["page"]["notices"], result)
        self.assertLess(result["at"] - made, S.NOTICE_WAIT_RECHECK_SECONDS - 1, "woken by the notice, not by the next look")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LiveSocketTest(DatabaseCase):
    """Over real sockets: a stream dropped mid-way and resumed with
    Last-Event-ID loses nothing and repeats nothing; a viewer's bytes on the
    wire hold no payload."""

    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = live_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.heartbeat, S.HEARTBEAT_SECONDS = S.HEARTBEAT_SECONDS, 1.0
        cls.writer = S.WriterPort(cls.store, cls.config, log=lambda **f: cls.logs.append(f), notifier=cls.notifier)
        cls.servers = []
        for app, limits in ((cls.writer, S.WRITER_LIMITS), (cls.reader, S.READER_LIMITS), (cls.service, S.SERVICE_LIMITS)):
            server = S.Server(("127.0.0.1", 0), app, **limits)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            cls.servers.append(server)
        cls.writer_port, cls.reader_port, cls.service_port = (s.server_address[1] for s in cls.servers)

    @classmethod
    def tearDownClass(cls):
        for server in cls.servers:
            server.shutdown()
            server.server_close()
        S.HEARTBEAT_SECONDS = cls.heartbeat
        super().tearDownClass()

    def read_until(self, sock, done, timeout=20):
        """Reads the socket until `done(messages)` holds; the bytes read so
        far are kept per socket, so a second call goes on where it was."""
        sock.settimeout(timeout)
        buffers = self.__dict__.setdefault("buffers", {})
        data = buffers.get(id(sock), b"")
        deadline = time.monotonic() + timeout
        while True:
            head, _, body = data.partition(b"\r\n\r\n")
            messages = parse(body.rpartition(b"\n\n")[0] + b"\n\n") if body else []
            if done(messages):
                buffers[id(sock)] = data
                return head, messages
            if time.monotonic() >= deadline:
                raise AssertionError(f"not reached: {data[-400:]!r}")
            chunk = sock.recv(65536)
            if not chunk:
                raise AssertionError(f"closed: {data[-400:]!r}")
            data += chunk

    def test_dropped_and_resumed_over_a_socket(self):
        anchor = "github:42#1101"
        tenant = self.config.tenants["bromigos"]
        start = self.store.live_head(tenant)
        DatabaseCase.post(self, [fleet_event(type_="decision.recorded", key=f"6001/{n}", anchor=anchor, payload={"text": str(n)}) for n in range(1, 4)])
        request = (f"GET /v1/t/bromigos/changes/stream?after={start} HTTP/1.1\r\nAuthorization: Bearer {KEYS.token()}\r\n\r\n").encode()

        def got(messages):
            return [m for m in messages if m.get("event") == "decision.recorded"]
        with socket.create_connection(("127.0.0.1", self.reader_port), timeout=20) as sock:
            sock.sendall(request)
            head, messages = self.read_until(sock, lambda m: len(got(m)) >= 3)
        self.assertIn(b"Content-Type: text/event-stream", head)
        first = [int(m["id"]) for m in got(messages)]
        self.assertEqual(first, [start + 2, start + 3, start + 4], "after the store's session.opened")
        # Dropped. Two more arrive while nobody listens.
        DatabaseCase.post(self, [fleet_event(type_="decision.recorded", key=f"6001/{n + 10}", anchor=anchor, payload={"text": str(n)}) for n in range(1, 3)])
        request = (f"GET /v1/t/bromigos/changes/stream HTTP/1.1\r\nAuthorization: Bearer {KEYS.token()}\r\nLast-Event-ID: {first[-1]}\r\n\r\n").encode()
        with socket.create_connection(("127.0.0.1", self.reader_port), timeout=20) as sock:
            sock.sendall(request)
            _head, messages = self.read_until(sock, lambda m: len(got(m)) >= 2)
            second = [int(m["id"]) for m in got(messages)]
            # And it follows: one written now arrives on the open socket.
            threading.Timer(0.3, lambda: DatabaseCase.post(self, [fleet_event(type_="decision.recorded", key="6001/99", anchor=anchor,
                                                                                payload={"text": "live"})])).start()
            _head, messages = self.read_until(sock, lambda m: len(got(m)) >= 3)
            second = [int(m["id"]) for m in got(messages)]
        self.assertEqual(first + second, list(range(start + 2, start + 8)), "nothing lost, nothing repeated")

    def test_a_viewer_on_the_wire(self):
        tenant = self.config.tenants["bromigos"]
        start = self.store.live_head(tenant)
        DatabaseCase.post(self, [fleet_event(type_="decision.recorded", key="6002/1", anchor="github:42#1102", payload={"text": "secret plan words"})])
        for sub, expect in ((VIEWER, False), (MEMBER, True)):
            request = (f"GET /v1/t/bromigos/changes/stream?after={start} HTTP/1.1\r\nAuthorization: Bearer {KEYS.token(sub=sub)}\r\n\r\n").encode()
            with socket.create_connection(("127.0.0.1", self.reader_port), timeout=20) as sock:
                sock.sendall(request)
                sock.settimeout(20)
                data = b""
                while b"event: decision.recorded" not in data or not data.endswith(b"\n\n"):
                    data += sock.recv(65536)
            self.assertEqual(b"secret plan words" in data, expect, sub)

    def test_the_broker_follows_over_a_socket(self):
        tenant = self.config.tenants["bromigos"]
        start = self.store.live_head(tenant)
        request = (f"GET /v1/changes/stream?after={start}&types=choice.made,attempt.started HTTP/1.1\r\nAuthorization: Bearer {self.tokens['writer_broker']}"
                   "\r\nSession-Tenant: bromigos\r\n\r\n").encode()
        with socket.create_connection(("127.0.0.1", self.writer_port), timeout=20) as sock:
            sock.sendall(request)
            self.read_until(sock, lambda m: any(x.get("event") == "ready" for x in m))
            started = time.monotonic()
            threading.Timer(0.2, lambda: DatabaseCase.post(self, [fleet_event(key="6003/1", anchor="github:42#1103")])).start()
            _head, messages = self.read_until(sock, lambda m: any(x.get("event") == "attempt.started" for x in m))
            took = time.monotonic() - started
        event = next(m for m in messages if m.get("event") == "attempt.started")
        self.assertNotIn("payload", event["data"])
        self.assertLess(took, 5)


if __name__ == "__main__":
    unittest.main()
