"""Every route's body limit, through the store's own listener.

On 2026-12-02 the jobs channel's posts reached the store and were refused
with 413: `/v1/job-posts` had no limit of its own, so the writers' port held
it to 1 KiB (#838). The same default held a ghost's channel post, a lead's
answer, a page comment and a dozen more to 1 KiB, whatever their own checks
allowed. Here, with no database:

- every POST route of the writers' port has its own line in
  WRITER_BODY_LIMITS (a new route without one fails here);
- each route's limit holds on a real listener (sessions.Server): a body of
  exactly the limit is read and handed on, one byte more is refused 413
  before the route sees it;
- the largest body each route's own checks allow (text at its longest, in
  characters JSON writes as twelve bytes, as the broker and the lead send
  it) is under the route's limit;
- where the broker relays a body as it came (job posts, steers, events), the
  broker's own limit for it passes the store's listener.

The other ports' POST routes (the readers' port) are held the same way.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import sys
import threading
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
import companyfiles  # noqa: E402
import meetingrequests  # noqa: E402
import pages  # noqa: E402
import runwords  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
import broker as B  # noqa: E402  (standard library only)

ID = "0123456789abcdefghjkmnpqrs"
EMOJI = "\U0001F600"          # one character the store counts; twelve bytes as the broker and the lead write JSON


def wire(data) -> bytes:
    """A body as the broker and the lead send it."""
    return json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def path_of(route: str) -> str:
    """A request path for a route, its `{id}` filled with a well-formed one."""
    if "{id}" not in route:
        return route
    kind = {"/v1/ghost/orders/": "cho_", "/v1/ghost/notes/": "msg_", "/v1/directions/": "dir_", "/v1/ghost/directions/": "dir_",
            "/v1/choices/": "cho_", "/v1/learn/lessons/": "lsn_"}
    for prefix, tag in kind.items():
        if route.startswith(prefix):
            return route.replace("{id}", tag + ID)
    if route.startswith("/v1/seat/reads/"):
        return route.replace("{id}", "srd_" + "0a" * 12)      # the coordinator's seat's reads: their own id (seatqueue.py)
    if route.startswith("/v1/seat/writes/"):
        return route.replace("{id}", "stw_" + "0a" * 12)      # VECTOR's seat's tracker writes: their own id (seattracker.py)
    if route.startswith("/v1/vector/asks/"):
        return route.replace("{id}", "vra_" + "0a" * 12)      # an ask of VECTOR's own rounds (rounds.py)
    if route.startswith("/v1/calendar/requests/"):
        return route.replace("{id}", "mtr_" + "0a" * 12)      # an owner's ask for a meeting (meetingrequests.py)
    return route.replace("{id}", "42")


ADDRESS = "a" * 64 + "@" + ".".join(["d" * 63] * 6)       # the longest address the meeting asks take
LAB = {"accounts": [{"connection": "google." + "c" * 31, "address": ADDRESS, "marked": False}] * 10, "act": False, "outside": False, "seat": ADDRESS,
       "time_zone": "z" * 64, "own_domains": [ADDRESS[65:]] * 10, "own_addresses": [ADDRESS] * 10, "people": [{"name": EMOJI * 80, "address": ADDRESS}] * 20}
AT = "2026-12-02T10:00:00+00:00"
MEETING_STATES = [{"schema": 1, "state": "done", "line": EMOJI * 200, "result": result} for result in (
    {"slots": [{"start": AT, "end": AT}] * 20, "time_zone": "z" * 64},
    {"url": "https://calendar.google.com/" + "x" * 1000, "meet": "https://meet.google.com/abc-defg-hij", "people": 100, "seat": False, "guests_waiting": 20})]


class Probe:
    """A port's own body limit in front of an app that only counts: what
    reaches it was read in full by the listener."""

    def __init__(self, port):
        self.port = port

    def body_limit(self, method: str, target: str) -> int:
        return self.port.body_limit(method, target)

    def handle(self, method, target, headers, remote="", body=b""):
        return 200, {"bytes": len(body)}


class Listener:
    def __init__(self, port):
        self.server = S.Server(("127.0.0.1", 0), Probe(port), request_seconds=20, idle_seconds=20, max_connections=8, max_per_source=8)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def post(self, path: str, size: int) -> int:
        """POST `size` bytes to `path`; the status line's code."""
        with socket.create_connection(self.server.server_address, timeout=20) as sock:
            head = f"POST {path} HTTP/1.1\r\nHost: store\r\nContent-Type: application/json\r\nContent-Length: {size}\r\n\r\n".encode("ascii")
            try:
                sock.sendall(head)
                sent = 0
                chunk = b"x" * 65536
                while sent < size:
                    sock.sendall(chunk[:size - sent])
                    sent += min(len(chunk), size - sent)
            except OSError:
                pass  # refused before the body was read: the answer is waiting
            answer = b""
            while b"\r\n" not in answer:
                part = sock.recv(4096)
                if not part:
                    break
                answer += part
        return int(answer.split(b" ", 2)[1])

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def writer_port() -> S.WriterPort:
    return S.WriterPort.__new__(S.WriterPort)   # its body_limit reads no store and no settings


def post_routes() -> set:
    return {route for route, method in {**S.WRITER_ROUTES, **S.WRITER_TEMPLATES}.items() if method == "POST"}


class EveryRouteHasItsOwnLine(unittest.TestCase):
    def test_every_post_route_of_the_writers_port(self):
        self.assertEqual(set(S.WRITER_BODY_LIMITS) - post_routes(), set(), "a limit for a route the port does not serve")
        self.assertEqual(post_routes() - set(S.WRITER_BODY_LIMITS), set(), "a POST route with no limit of its own")

    def test_a_path_names_its_route(self):
        port = writer_port()
        for route in post_routes():
            with self.subTest(route=route):
                self.assertEqual(S.writer_route(path_of(route)), route)
                self.assertEqual(port.body_limit("POST", path_of(route) + "?x=1"), S.WRITER_BODY_LIMITS[route], "a query changes nothing")
        self.assertEqual(port.body_limit("GET", "/v1/job-posts"), S.MAX_BODY_BYTES)
        self.assertEqual(port.body_limit("POST", "/v1/not-a-route"), S.MAX_BODY_BYTES)


class ThroughTheListener(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.listener = Listener(writer_port())

    @classmethod
    def tearDownClass(cls):
        cls.listener.close()

    def test_each_routes_limit_holds_on_the_wire(self):
        for route in sorted(post_routes()):
            limit = S.WRITER_BODY_LIMITS[route]
            with self.subTest(route=route, limit=limit):
                self.assertEqual(self.listener.post(path_of(route), limit), 200)
                self.assertEqual(self.listener.post(path_of(route), limit + 1), 413)

    def test_a_ticks_job_posts_as_the_broker_relays_them(self):
        # #838: the broker passes the tick's body on as it came, up to its own limit.
        self.assertEqual(self.listener.post("/v1/job-posts", B.MAX_JOB_POSTS_BYTES), 200)
        posts = [{"key": f"run-{n}", "line": "job", "text": EMOJI * S.MAX_POST_CHARS, "links": []} for n in range(2)]
        self.assertLessEqual(len(wire({"schema": 1, "posts": posts})), B.MAX_JOB_POSTS_BYTES, "two full posts fit the relay")

    def test_what_the_broker_relays_as_it_came_fits(self):
        for broker_route, store_route in (("/v1/sessions/job-posts", "/v1/job-posts"), ("/v1/sessions/steers", "/v1/steers"),
                                          ("/v1/sessions/events", "/v1/append")):
            relayed = B.Broker.body_limit(B.Broker.__new__(B.Broker), "POST", broker_route)
            with self.subTest(route=store_route, broker=relayed):
                self.assertGreater(relayed, B.MAX_BODY_BYTES, "the broker's own line for it")
                self.assertEqual(self.listener.post(store_route, relayed), 200)

    def test_the_largest_valid_body_of_each_text_route_fits(self):
        page = "pg_" + ID
        post = {"schema": 1, "key": "k" * 64, "target": {"kind": "line", "line": "L" * 64}, "text": EMOJI * S.MAX_POST_CHARS,
                "attachments": [{"kind": "page", "page": page}] * S.MAX_ATTACHMENTS, "reply_to": "dir_" + ID, "unless_same": True}
        answer = {"schema": 1, "key": "k" * 64, "text": EMOJI * S.MAX_ANSWER_CHARS, "did": {"kind": "ticket", "ref": "r" * 120, "title": EMOJI * 200}}
        words = {"schema": 1, "open": {"repo": "r" * 100, "ticket": 2 ** 31 - 1, "facts": {name: False for name in runwords.FACTS},
                                       "powers": list(runwords.POWERS), "took_up": [f"{10 ** 18 - 1}.999"] * runwords.MAX_TOOK_UP}}
        largest = {
            "/v1/posts": post, "/v1/ghost/post": post, "/v1/ghost/words": words,
            "/v1/directions/{id}/answer": answer, "/v1/ghost/directions/{id}/answer": answer,
            "/v1/ghost/page/comment": {"page": page, "body": EMOJI * pages.MAX_COMMENT, "parent": 1000, "widget": "w" * 60},
            "/v1/ghost/page/item": {"page": page, "title": EMOJI * 200},
            "/v1/ghost/page/owner": {"page": page, "position": 99, "owner": {"kind": "person", "id": EMOJI * 80}, "note": EMOJI * 300},
            "/v1/ghost/page/group": {"schema": 1, "key": "k" * 60, "name": "n" * 60, "title": EMOJI * 120, "kind": "set", "about": EMOJI * 200,
                                     "pinned": True, "match": {"topics": ["t" * 30] * 8}, "pages": [page] * 50},
            "/v1/ghost/pages": {"q": EMOJI * 80, "call": "2026-12-02", "since": "2026-12-01", "until": "2026-12-02"},
            "/v1/ghost/page/live": {"page": page, "keep": {"occasion": "call", "label": EMOJI * 120}},
            "/v1/choices/{id}/outcome": {"state": "done", "line": EMOJI * 200, "url": "https://github.com/" + "o" * 200},
            "/v1/purpose": {"session_id": "ses_" + ID, "source_seq": 10 ** 9, "goal": EMOJI * 200, "state": EMOJI * 200, "stage": "s" * 40},
            "/v1/relay/answer": {"schema": 1, "tenant": "t" * 63, "on_behalf_of": "s" * 128, "request_id": "req_" + ID, "version": 10 ** 6, "choice": "c" * 24,
                                 "choices": ["c" * 24] * 5, "answer_key": "a" * 32, "via": "phone", "device": "d" * 64, "note": EMOJI * S.MAX_ANSWER_NOTE,
                                 "evidence": {"room": "r" * 255, "event_id": "e" * 255}},
            "/v1/yeses/use": {"schema": 1, "what": "gateway:" + "a" * 100, "by": "schedule:" + "j" * 100, "task": "t" * 100, "says": EMOJI * 200,
                              "asks": "money", "yes": "yes_" + ID, "refused": True},
            "/v1/learn/predictions": {"card_key": "c" * 120, "choice": "x" * 40, "why": EMOJI * 300},
            "/v1/documents/thumbs/keep": {"schema": 1, "thumbs": [
                {"account": "a" * 31, "id": "f" * 200, "digest": "0" * 64, "content_type": "image/jpeg",
                 "data": base64.b64encode(b"x" * companyfiles.THUMB_MAX_BYTES).decode()}] * companyfiles.MAX_THUMBS_A_POST},
        }
        self.assertTrue(meetingrequests.check_lab(LAB))
        self.assertTrue(meetingrequests._slots_ok(MEETING_STATES[0]["result"]) and meetingrequests._made_ok(MEETING_STATES[1]["result"]))
        largest["/v1/calendar/requests/take"] = {"schema": 1, "lab": LAB}
        largest["/v1/calendar/requests/{id}/state"] = max(MEETING_STATES, key=lambda body: len(wire(body)))
        self.assertEqual(set(largest) - post_routes(), set())
        for route, body in largest.items():
            size = len(wire(body))
            with self.subTest(route=route, bytes=size, limit=S.WRITER_BODY_LIMITS[route]):
                self.assertLessEqual(size, S.WRITER_BODY_LIMITS[route])
                self.assertEqual(self.listener.post(path_of(route), size), 200)
        # The checks themselves take those bodies: the text routes' figures are theirs, not guesses.
        self.assertIsNotNone(S.check_post(post))
        self.assertIsNotNone(S.check_answer(answer))
        self.assertIsNotNone(runwords.check(words))


class TheReadersPort(unittest.TestCase):
    """The readers' port's own lines, held the same way on a listener."""

    def test_its_lines_hold_on_the_wire(self):
        port = S.ReaderPort.__new__(S.ReaderPort)
        listener = Listener(port)
        self.addCleanup(listener.close)
        for path in ("/v1/t/acme/own/append", "/v1/t/acme/own/transcript", "/v1/t/acme/pages", "/v1/t/acme/sessions/ses_x/messages", "/v1/t/acme/sessions/ses_x/editions",
                     "/v1/t/acme/direction", "/v1/t/acme/requests/Q-1/answer", "/v1/t/acme/emoji", "/v1/t/acme/emoji-packs", "/v1/t/acme/feedback",
                     "/v1/t/acme/calendar/requests"):
            limit = port.body_limit("POST", path)
            with self.subTest(path=path, limit=limit):
                self.assertEqual(listener.post(path, limit), 200)
                self.assertEqual(listener.post(path, limit + 1), 413)

    def test_the_largest_ask_for_a_meeting_fits(self):
        now = datetime(2026, 12, 2, tzinfo=timezone.utc)
        ask = {"schema": 1, "key": "0" * 32, "kind": "meeting", "account": ADDRESS, "title": EMOJI * 200, "start": AT, "minutes": 480,
               "guests": [ADDRESS] * meetingrequests.MAX_GUESTS}
        self.assertIsNone(meetingrequests.check_ask(ask, now))
        self.assertLessEqual(len(wire(ask)), S.ReaderPort.__new__(S.ReaderPort).body_limit("POST", "/v1/t/acme/calendar/requests"))


if __name__ == "__main__":
    unittest.main()
