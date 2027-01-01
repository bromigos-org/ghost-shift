"""The lead's desk woken by the store's change stream instead of its 5 s
clock (lead/scheduling.py `Desk.run`, lead/storewake.py; docs/lead.md,
"Woken by the store"): one `direction.given` event on the stream makes the
desk read the direction and answer it within about a second, and while the
stream and the broker's held results question both follow, the desk asks
nothing on a 5- or 15-second clock. While the stream is down the 5 s clock
holds, and a wake left queued is taken once, never again and again.

The stand-in store answers as the real writers' port does
(sessions/sessions.py): `GET /v1/directions` and `GET /v1/feedback` take
only `after` (0..2^62) and `limit` (1..500) and answer 400 to anything else
(sessions.py:12141-12148); `POST /v1/directions/{id}/outcome` takes only
`state` (read|answered), `outcome`, `line`, `request_id`
(sessions.py:12149-12159); `GET /v1/changes/stream` takes only `after` and
`types` (sessions.py:12336-12350), with the lead's writer token, as
text/event-stream. Stand-in servers on 127.0.0.1 only.

    python3 -m unittest discover -s lead/tests -p test_desk_stream.py
"""

import hashlib
import json
import os
import re
import sys
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lead  # noqa: E402
from test_lead import Base  # noqa: E402

WRITER = "w" * 40
TEXT = "Add a job that sums up stale tickets every Monday at 9, just a digest, from the tracker."
_TYPE = re.compile(r"[a-z][a-z_]{0,30}\.[a-z][a-z_]{0,30}")


def _number(value, low, high):
    if value is None:
        return None
    return int(value) if re.fullmatch(r"(?:0|[1-9][0-9]{0,18})", value) and low <= int(value) <= high else False


class Store:
    """The store's writers' port as the lead sees it: the change stream and
    the desk's reads and outcomes."""

    def __init__(self, case):
        self.seen, self.directions, self.feedback, self.outcomes = [], [], [], []
        self.events = []                      # what the open stream still has to send
        self.pushed = threading.Condition()
        self.drop = False                     # end the open stream now
        self.streams_left = 1                 # later connections: 503 (a store that went away)
        self.closed = threading.Event()
        self.hold = None                      # a threading.Event: hold the next directions read until set
        self.holding = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def reply(self, status, payload=b"{}"):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                path, _, query = self.path.partition("?")
                outer.seen.append(("GET", path, query, time.monotonic()))
                if self.headers.get("Authorization") != f"Bearer {WRITER}":
                    return self.reply(401)
                q = urllib.parse.parse_qs(query, keep_blank_values=True)
                if path == "/v1/changes/stream":
                    return self.stream(q)
                if path in ("/v1/directions", "/v1/feedback"):
                    if set(q) - {"after", "limit"} or any(len(v) != 1 for v in q.values()):
                        return self.reply(400)
                    after = _number((q.get("after") or ["0"])[0], 0, 2 ** 62)
                    limit = _number((q.get("limit") or ["100"])[0], 1, 500)
                    if after is False or limit is False:
                        return self.reply(400)
                    key = path.rsplit("/", 1)[1]
                    if key == "directions" and outer.hold is not None:
                        hold, outer.hold = outer.hold, None
                        outer.holding.set()
                        hold.wait(10)
                    items = [i for i in (outer.directions if key == "directions" else outer.feedback) if i["tenant_seq"] > after][:limit]
                    return self.reply(200, json.dumps({"schema": 1, key: items, "next": 0}).encode())
                return self.reply(404)

            def do_POST(self):
                path = self.path
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.seen.append(("POST", path, "", time.monotonic()))
                if self.headers.get("Authorization") != f"Bearer {WRITER}":
                    return self.reply(401)
                if re.fullmatch(r"/v1/directions/dir_[0-9a-hjkmnp-tv-z]{26}/outcome", path):
                    data = json.loads(body)
                    if set(data) - {"state", "outcome", "line", "request_id"} or data.get("state") not in ("read", "answered"):
                        return self.reply(400)
                    outer.outcomes.append((path, data, time.monotonic()))
                    return self.reply(200, b'{"schema":1,"status":"recorded"}')
                return self.reply(404)

            def stream(self, q):
                types = (q.get("types") or [""])[0].split(",")
                if set(q) - {"after", "types"} or not all(_TYPE.fullmatch(t) for t in types):
                    return self.reply(400)
                with outer.pushed:
                    if outer.streams_left <= 0:
                        return self.reply(503)
                    outer.streams_left -= 1
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(b"retry: 5000\n\nid: 10\nevent: ready\ndata: {}\n\n")
                self.wfile.flush()
                self.close_connection = True
                while not outer.closed.is_set():
                    with outer.pushed:
                        outer.pushed.wait(0.2)
                        chunks, outer.events = outer.events, []
                        drop = outer.drop
                    for chunk in chunks:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    if drop:
                        return
                    if not chunks:
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        case.addCleanup(self.closed.set)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def push(self, seq: int, kind: str, drop: bool = False) -> None:
        with self.pushed:
            self.events.append(f"id: {seq}\nevent: {kind}\ndata: {{}}\n\n".encode())
            self.drop = drop
            self.pushed.notify_all()

    def reads(self, since: float = 0.0) -> list:
        return [(path, at) for method, path, _q, at in self.seen if method == "GET" and path in ("/v1/directions", "/v1/feedback") and at >= since]


def until(check, seconds=3.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.05)
    return check()


class DeskStream(Base):
    def setUp(self):
        super().setUp()
        self.store = Store(self)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write(WRITER + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url,
                                                                           sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.lead = self.make(self.settings)
        self.stop = threading.Event()
        self.addCleanup(self.stop.set)
        threading.Thread(target=self.lead.work, args=(self.stop,), daemon=True).start()

    def direction(self, seq=7, text=TEXT) -> dict:
        direction_id = "dir_" + "a" * 26
        receipt = {"v": 1, "tenant": "example-co", "direction_id": direction_id, "given_by": "uid-owner", "role": "owner", "via": "desktop",
                   "voice": False, "text_sha256": hashlib.sha256(text.encode()).hexdigest(), "given_at": "2027-01-15T08:00:00Z",
                   "event": {"session_id": "ses_" + "b" * 26, "seq": 3}}
        return {"tenant_seq": seq, "direction_id": direction_id, "text": text, "receipt": receipt, "sig": "ed25519:" + "A" * 86 + "==",
                "state": "queued"}

    def follow(self):
        """The stream followed and the broker holding the results question
        (what `follow_results` sets when the broker takes `wait`)."""
        threading.Thread(target=self.lead.wake.run, args=(self.stop,), daemon=True).start()
        self.assertTrue(until(lambda: self.lead.wake.following), "the lead follows the store's stream")
        self.lead.results_following = True

    def results_asked(self) -> int:
        return sum(1 for s in self.broker.seen if s["path"].startswith("/v1/lead/results"))

    def test_one_stream_event_is_acted_on_within_a_second_and_nothing_asks_on_a_clock(self):
        self.follow()
        threading.Thread(target=self.lead.desk.run, args=(self.stop,), daemon=True).start()
        # On start the desk looks once (what came while it was down), then rests on the stream.
        self.assertTrue(until(lambda: len(self.store.reads()) >= 2, seconds=6.0), "the desk looks once on start")
        time.sleep(0.5)
        settled = len(self.store.reads())
        self.assertEqual(self.results_asked(), 0, "no results question from the desk while the broker holds one")
        self.store.directions = [self.direction()]
        pushed = time.monotonic()
        self.store.push(11, "direction.given")
        self.assertTrue(until(lambda: self.store.outcomes, seconds=5.0), "the direction was acted on")
        ((path, said, at),) = self.store.outcomes
        self.assertEqual((path, said["state"]), (f"/v1/directions/{'dir_' + 'a' * 26}/outcome", "answered"))
        first_read = min(when for p, when in self.store.reads(pushed) if p == "/v1/directions")
        self.assertLess(first_read - pushed, 1.5, "read within about a second of the event, not on a clock")
        self.assertLess(at - pushed, 1.5, "the outcome posted within about a second of the event")
        # It counts the direction as read once the store has answered its post: a moment after the outcome is seen here.
        self.assertTrue(until(lambda: self.lead.desk.directions.after == 7), "the direction counts as read")
        until(lambda: len(self.store.reads()) >= settled + 2)   # the same pass reads the feedback after the direction's outcome
        woken = len(self.store.reads())
        self.assertEqual(woken - settled, 2, "one look (directions and feedback) for the one event")
        # Processing the owner's words reads what the tick reported since (lead.py `earlier`): once, for this message.
        asked = self.results_asked()
        self.assertLessEqual(asked, 1)
        # No 5- or 15-second clock: nothing more is asked of the store or of the broker's results for 16 s.
        time.sleep(16.0)
        self.assertEqual(len(self.store.reads()), woken, "no store read on a clock while the stream follows")
        self.assertEqual(self.results_asked(), asked, "no results question on a clock while the broker holds one")
        self.assertIn({"event": "desk", "result": "woken", "reason": "stream"},
                      [{k: e.get(k) for k in ("event", "result", "reason")} for e in self.log_entries_or_lines()])

    def log_entries_or_lines(self) -> list:
        out = []
        for line in self.lines:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    def test_fallback_clock_a_queued_wake_is_taken_once_while_the_stream_is_down(self):
        """A store without the stream: the desk keeps its 5 s clock. A wake
        left queued (an event that came just before the stream went away)
        brings one look, and is then taken: it cannot cut the clock short
        again and again."""
        self.assertFalse(self.lead.wake.following)
        self.lead.wake.events["desk"].set()
        began = time.monotonic()
        threading.Thread(target=self.lead.desk.run, args=(self.stop,), daemon=True).start()
        time.sleep(3.0)
        self.assertLessEqual(len(self.store.reads(began)), 4, "at most the start's look and the queued wake's (2 reads each)")
        self.assertLessEqual(self.results_asked(), 2)
        self.assertFalse(self.lead.wake.events["desk"].is_set(), "the queued wake was taken")
        before = len(self.store.reads(began))
        time.sleep(3.0)
        after = len(self.store.reads(began))
        self.assertEqual(after - before, 2, "the 5 s clock still looks while the stream is down, once")

    def test_fallback_clock_an_event_then_a_dropped_stream_does_not_spin(self):
        """The reviewer's case: one desk event, then the stream drops (and
        the store answers 503 after). The desk looks for the event and for
        the drop, then keeps its 5 s clock: no look every half second."""
        self.follow()
        threading.Thread(target=self.lead.desk.run, args=(self.stop,), daemon=True).start()
        self.assertTrue(until(lambda: len(self.store.reads()) >= 2, seconds=6.0))
        time.sleep(0.3)
        dropped = time.monotonic()
        self.store.push(11, "feedback.given", drop=True)
        self.assertTrue(until(lambda: not self.lead.wake.following))
        self.lead.results_following = False      # and the broker went quiet with it
        time.sleep(3.5)
        self.assertLessEqual(len(self.store.reads(dropped)), 4, "the event's look and the drop's, no more")
        self.assertLessEqual(self.results_asked(), 2, "no results question every half second")


    def test_fallback_clock_the_broker_dropping_during_the_drops_look_is_not_another_look(self):
        """The CI case of the test above, made certain: the stream drops,
        and the broker stops holding the results question while the desk is
        reading for that drop. One look for the drop, and the broker's drop
        is taken by the 5 s clock after it, not by a second look at once."""
        self.follow()
        threading.Thread(target=self.lead.desk.run, args=(self.stop,), daemon=True).start()
        self.assertTrue(until(lambda: len(self.store.reads()) >= 2, seconds=6.0))
        time.sleep(0.3)
        release = threading.Event()
        self.store.hold = release
        asked = self.results_asked()
        dropped = time.monotonic()
        self.store.push(11, "state.changed", drop=True)
        self.assertTrue(self.store.holding.wait(3.0), "the drop's look is reading")
        # The look began while the broker still held the question, so it asked
        # the broker nothing: the broker's drop below is not yet covered by it.
        self.assertEqual(self.results_asked(), asked, "the drop's look began with the broker following")
        self.lead.results_following = False
        release.set()
        time.sleep(3.0)
        self.assertEqual(len(self.store.reads(dropped)), 2, "one look (directions and feedback) for the two drops")
        self.assertLessEqual(self.results_asked(), 1)
        self.assertEqual(self.results_asked(), asked, "no second look at once for the broker's drop")
        time.sleep(3.0)
        self.assertEqual(len(self.store.reads(dropped)), 4, "then the 5 s clock, once")
        self.assertEqual(self.results_asked(), asked + 1, "and the clock's look asks the broker: its drop is taken, not lost")

    def test_a_broker_only_drop_makes_the_desk_look_at_once(self):
        """The stream still follows, but the broker stops holding the results
        question: the desk looks at once (results, direction and feedback),
        not on its next 5 s tick."""
        self.follow()
        threading.Thread(target=self.lead.desk.run, args=(self.stop,), daemon=True).start()
        self.assertTrue(until(lambda: len(self.store.reads()) >= 2, seconds=6.0))
        time.sleep(0.5)
        dropped = time.monotonic()
        self.lead.results_following = False
        self.assertTrue(until(lambda: any(p == "/v1/directions" for p, _at in self.store.reads(dropped)), seconds=1.5),
                        "the desk read the direction within about a second of the broker's drop")
        self.assertTrue(self.lead.wake.following, "the stream itself still follows")

    def test_a_drop_during_a_pass_is_not_missed(self):
        """The stream and the broker drop while the desk is reading (its
        pass began while both followed): it looks again at once after the
        pass, not on the 5 s clock."""
        self.follow()
        threading.Thread(target=self.lead.desk.run, args=(self.stop,), daemon=True).start()
        self.assertTrue(until(lambda: len(self.store.reads()) >= 2, seconds=6.0))
        time.sleep(0.5)
        release = threading.Event()
        self.store.hold = release
        self.store.push(11, "direction.given")
        self.assertTrue(self.store.holding.wait(3.0), "the event's pass is reading")
        self.store.push(12, "state.changed", drop=True)
        self.assertTrue(until(lambda: not self.lead.wake.following))
        self.lead.results_following = False
        released = time.monotonic()
        release.set()
        self.assertTrue(until(lambda: sum(1 for p, at in self.store.reads(released) if p == "/v1/directions") >= 1, seconds=1.5),
                        "a look right after the pass, for the drop it saw")

    def test_a_desk_started_after_shutdown_reads_nothing(self):
        self.follow()
        self.stop.set()
        self.lead.wake.events["desk"].set()
        desk = threading.Thread(target=self.lead.desk.run, args=(self.stop,), daemon=True)
        desk.start()
        desk.join(3.0)
        self.assertFalse(desk.is_alive())
        self.assertEqual(self.store.reads(), [], "no store read once shutdown was asked")

    def test_shutdown_racing_a_stream_wake_reads_nothing(self):
        """A wake that comes together with the stop ends the desk; it does
        not start a pass."""
        self.follow()
        threading.Thread(target=self.lead.desk.run, args=(self.stop,), daemon=True).start()
        self.assertTrue(until(lambda: len(self.store.reads()) >= 2, seconds=6.0))
        time.sleep(0.6)
        settled = len(self.store.reads())
        self.stop.set()
        self.lead.wake.events["desk"].set()
        time.sleep(1.5)
        self.assertEqual(len(self.store.reads()), settled, "no pass after the stop")


    def test_a_stream_drop_while_the_broker_is_already_in_fallback_makes_the_desk_look_at_once(self):
        """Each follower is watched on its own: with the broker already
        asked on the 5 s clock (it does not hold the results question), the
        store's stream dropping still brings a look at once, not on the
        next 5 s tick."""
        threading.Thread(target=self.lead.wake.run, args=(self.stop,), daemon=True).start()
        self.assertTrue(until(lambda: self.lead.wake.following))
        self.lead.results_following = False
        threading.Thread(target=self.lead.desk.run, args=(self.stop,), daemon=True).start()
        self.assertTrue(until(lambda: len(self.store.reads()) >= 2, seconds=6.0))
        # Right after the start's look, so the next 5 s tick is about 4.5 s away.
        time.sleep(0.3)
        dropped = time.monotonic()
        self.store.push(11, "state.changed", drop=True)
        self.assertTrue(until(lambda: not self.lead.wake.following))
        self.assertTrue(until(lambda: any(p == "/v1/directions" for p, _at in self.store.reads(dropped)), seconds=1.5),
                        "the desk read the direction within about a second of the stream's drop")


if __name__ == "__main__":
    unittest.main()
