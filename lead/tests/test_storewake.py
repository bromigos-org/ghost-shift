"""storewake.py: the lead's threads woken by the store's changes, against a
stand-in store's writers' port that answers what the real one answers (a
store from before the stream: 404 for the route)."""

import http.server
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import storewake  # noqa: E402


class Store(threading.Thread):
    def __init__(self, old=False, refuse=False, feed=()):
        super().__init__(daemon=True)
        test = self
        self.old, self.refuse, self.feed, self.seen = old, refuse, list(feed), []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                test.seen.append((self.path, dict(self.headers)))
                if test.old or not self.path.startswith("/v1/changes/stream"):
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b'{"error":{"code":"not_found","message":"not found"}}')
                    return
                if test.refuse:
                    self.send_response(403)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"retry: 5000\n\nid: 10\nevent: ready\ndata: {}\n\n")
                for chunk in test.feed:
                    self.wfile.write(chunk)
                    self.wfile.flush()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.start()

    def run(self):
        self.server.serve_forever()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"


class StoreWakeTest(unittest.TestCase):
    def test_each_event_wakes_its_thread_and_the_cursor_is_kept(self):
        store = Store(feed=[b"id: 11\nevent: request.answered\ndata: {}\n\n", b"id: 12\nevent: direction.given\ndata: {}\n\n",
                            b"id: 13\nevent: state.changed\ndata: {}\n\n", b"id: 14\n\n"])
        wake = storewake.StoreWake(store.url, lambda: "w" + "x" * 40)
        self.assertEqual(wake.once(), "ended")
        self.assertEqual(wake.once(), "ended")
        store.server.shutdown()
        self.assertTrue(all(wake.events[name].is_set() for name in ("answers", "desk", "purpose", "learning")))
        self.assertEqual(wake.cursor, "14")
        first, second = store.seen
        self.assertTrue(first[0].startswith("/v1/changes/stream?types=request.answered,"))
        self.assertEqual(first[1]["Authorization"][:8], "Bearer w")
        self.assertNotIn("Last-Event-ID", first[1])
        self.assertEqual(second[1]["Last-Event-ID"], "14")
        self.assertFalse(wake.following, "not following once the connection ended")

    def test_an_older_store_a_refusal_and_no_token(self):
        for kind, expect in (({"old": True}, "old_store"), ({"refuse": True}, "refused")):
            store = Store(**kind)
            wake = storewake.StoreWake(store.url, lambda: "x" * 40)
            self.assertEqual(wake.once(), expect)
            store.server.shutdown()
            self.assertFalse(any(e.is_set() for e in wake.events.values()))
        self.assertEqual(storewake.StoreWake("http://127.0.0.1:1", lambda: None).once(), "no_token")
        self.assertEqual(storewake.StoreWake("", lambda: "x").once(), "no_store")

    def test_a_thread_waits_its_clock_or_its_event_or_the_stop(self):
        wake = storewake.StoreWake("http://127.0.0.1:1", lambda: None)
        stop = threading.Event()
        started = time.monotonic()
        self.assertFalse(wake.wait("answers", stop, 0.2))
        self.assertGreaterEqual(time.monotonic() - started, 0.19)
        threading.Timer(0.2, wake.events["answers"].set).start()
        started = time.monotonic()
        self.assertFalse(wake.wait("answers", stop, 30))
        self.assertLess(time.monotonic() - started, 5, "woken by its event")
        self.assertFalse(wake.events["answers"].is_set(), "taken")
        threading.Timer(0.2, stop.set).start()
        self.assertTrue(wake.wait("purpose", stop, 30))
        # While the stream follows, a short clock becomes the net.
        wake.following, now = True, [0.0]
        wake._monotonic = lambda: now[0]
        wake.events["desk"].set()
        self.assertTrue(wake.take("desk"))
        self.assertFalse(wake.take("desk"))


if __name__ == "__main__":
    unittest.main()
