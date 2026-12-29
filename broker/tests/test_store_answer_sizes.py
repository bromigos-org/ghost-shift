"""How near the session store's answers come to what the broker relays
(control#2870). On 2026-12-12 one read passed MAX_SESSIONS_ANSWER_BYTES and
stopped the fleet, and nothing had said it was getting close. Every answer the
relay reads is measured per business and store route; one past the warn
share, or over the limit, is a `store_answer_size` log line and counts in
/v1/observe's `store_answers` for the shift doctor.

Run: python3 -m unittest discover -s broker/tests -v
"""

import http.server
import json
import os
import sys
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import broker  # noqa: E402


class Tracker(unittest.TestCase):
    def setUp(self):
        self.now = 1_800_000_000.0
        self.lines = []
        self.sizes = broker.StoreAnswerSizes(1000, clock=lambda: self.now, log=lambda **line: self.lines.append(line))

    def test_small_answers_are_measured_and_say_nothing(self):
        self.sizes.note("bromigos", "http://store:8080/v1/ledger/read", 200)
        self.sizes.note("bromigos", "http://store:8080/v1/ledger/read", 350)
        self.assertEqual(self.lines, [])
        seen = self.sizes.observed("bromigos")
        self.assertEqual((seen["limit_bytes"], seen["warn_bytes"]), (1000, 600))
        self.assertEqual(seen["items"], [{"route": "/v1/ledger/read", "largest_bytes": 350, "near": 0, "too_large": 0, "last_at": None, "limit_bytes": 1000}])

    def test_near_the_limit_and_over_it_are_said_and_counted(self):
        self.sizes.note("bromigos", "http://store:8080/v1/ledger/read", 700)
        self.sizes.note("bromigos", "http://store:8080/v1/runs/read", 1001, too_large=True)
        self.assertEqual([(l["event"], l["decision"], l["route"], l["bytes"], l["business"]) for l in self.lines],
                         [("store_answer_size", "near_limit", "/v1/ledger/read", 700, "bromigos"),
                          ("store_answer_size", "too_large", "/v1/runs/read", 1001, "bromigos")])
        items = self.sizes.observed("bromigos")["items"]
        self.assertEqual([(i["route"], i["near"], i["too_large"]) for i in items], [("/v1/runs/read", 0, 1), ("/v1/ledger/read", 1, 0)],
                         "a refused read first")
        self.assertEqual(self.sizes.observed("northwind")["items"], [], "each business its own")

    def test_a_day_later_it_is_forgotten(self):
        self.sizes.note("bromigos", "http://store:8080/v1/ledger/read", 900)
        self.now += broker.STORE_ANSWER_KEEP_SECONDS + 1
        self.assertEqual(self.sizes.observed("bromigos")["items"], [])

    def test_ids_in_a_route_are_one_route(self):
        self.assertEqual(broker.StoreAnswerSizes.route_of("http://s:1/v1/desk/requests/req_0123456789abcdefghjkmnpqrs/state"), "/v1/desk/requests/{id}/state")
        self.assertEqual(broker.StoreAnswerSizes.route_of("http://s:1/v1/mail/sends/42/done?x=1"), "/v1/mail/sends/{id}/done")


class Sender(unittest.TestCase):
    """`_sessions_send` itself, against a real local server: what it reads is
    measured, and an answer over the limit is refused and counted."""

    def setUp(self):
        size = {"bytes": 10}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = b"x" * size["bytes"]
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.size = size
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.lines = []
        saved = broker.STORE_ANSWER_SIZES
        broker.STORE_ANSWER_SIZES = broker.StoreAnswerSizes(broker.MAX_SESSIONS_ANSWER_BYTES, log=lambda **line: self.lines.append(line))
        self.addCleanup(setattr, broker, "STORE_ANSWER_SIZES", saved)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1/ledger/read"

    def send(self):
        return broker._sessions_send(self.url, {"Session-Tenant": "bromigos", "Content-Type": "application/json"}, b"{}", 5)

    def test_a_route_with_a_limit_of_its_own_is_measured_against_that(self):
        self.size["bytes"] = 2 * broker.MAX_SESSIONS_ANSWER_BYTES
        self.assertEqual(len(broker._sessions_send(self.url, {"Session-Tenant": "bromigos"}, b"{}", 5, most=broker.MAX_PLAN_ANSWERS_BYTES)[1]), self.size["bytes"])
        self.assertEqual(self.lines, [], "half of its own limit is not near it")
        self.assertEqual(broker.STORE_ANSWER_SIZES.observed("bromigos")["items"][0]["limit_bytes"], broker.MAX_PLAN_ANSWERS_BYTES)

    def test_near_then_over(self):
        self.size["bytes"] = int(broker.MAX_SESSIONS_ANSWER_BYTES * 0.7)
        status, raw = self.send()
        self.assertEqual((status, len(raw)), (200, self.size["bytes"]))
        self.size["bytes"] = broker.MAX_SESSIONS_ANSWER_BYTES + 10
        with self.assertRaises(broker.SessionsError) as caught:
            self.send()
        self.assertEqual(caught.exception.reason, "answer_too_large")
        self.assertEqual([(l["decision"], l["route"]) for l in self.lines], [("near_limit", "/v1/ledger/read"), ("too_large", "/v1/ledger/read")])
        (item,) = broker.STORE_ANSWER_SIZES.observed("bromigos")["items"]
        self.assertEqual((item["near"], item["too_large"]), (1, 1))
        self.assertGreater(item["largest_bytes"], broker.MAX_SESSIONS_ANSWER_BYTES)


if __name__ == "__main__":
    unittest.main()
