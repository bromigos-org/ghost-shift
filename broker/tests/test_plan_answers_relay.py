"""The incremental Plan's per-issue answers through the broker
(docs/sessions.md, "The incremental Plan's answers"): `POST
/v1/sessions/plan-answers` and `/read` take the tick's identity alone and
relay to the store's `/v1/plan-answers/keep` and `/read` with the relay's
writer token, for the business the identity names. They hold a company's
issue text, so no other job may read or write them.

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
import test_broker  # noqa: E402
from test_broker import claims, sessions_claims, sign, tick_claims  # noqa: E402
import test_ledger_relay  # noqa: E402
from test_session_grant import APPEND, RELAY_TOKEN, SessionCase  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


ANSWER = {"repo": "app", "number": 7, "key": "comments", "updated_at": "2026-12-14T02:00:00Z", "sha256": "0" * 64,
          "answer": [{"id": 1, "body": "a company's words"}]}


class PlanAnswers(SessionCase):
    def setUp(self):
        super().setUp()
        self.calls = []

        def send(url, headers, body, timeout, **more):
            self.calls.append({"url": url, "headers": dict(headers), "body": body})
            if url.endswith("/read"):
                return 200, json.dumps({"schema": 1, "answers": [ANSWER], "next": 1, "more": False}).encode()
            return 200, json.dumps({"schema": 1, "results": [{"result": "kept"}], "removed": 0}).encode()

        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, send)

    def post(self, path, body, token):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return self.broker.handle("POST", path, {"authorization": f"Bearer {token}"}, "192.0.2.12", raw)

    def test_the_tick_keeps_and_reads_them(self):
        status, raw = self.post("/v1/sessions/plan-answers", {"schema": 1, "answers": [ANSWER]}, sign(tick_claims()))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["results"], [{"result": "kept"}])
        call = self.calls[-1]
        self.assertTrue(call["url"].endswith("/v1/plan-answers/keep"))
        self.assertEqual((call["headers"]["Authorization"], call["headers"]["Session-Tenant"]), (f"Bearer {RELAY_TOKEN}", "example"))
        self.assertEqual(json.loads(call["body"]), {"schema": 1, "answers": [ANSWER]}, "relayed as it came")
        status, raw = self.post("/v1/sessions/plan-answers/read", {"schema": 1, "after": 0}, sign(tick_claims()))
        self.assertEqual((status, json.loads(raw)["answers"][0]["number"]), (200, 7))
        self.assertTrue(self.calls[-1]["url"].endswith("/v1/plan-answers/read"))
        logged = json.dumps([entry for entry in self.lines if str(entry.get("event", "")).startswith("sessions_plan_answers")])
        self.assertIn('"answers": 1', logged)
        self.assertNotIn("a company's words", logged, "the log has counts, never an answer")

    def test_the_pages_after_an_answer_larger_than_any_other_read_still_arrive(self):
        """22 December 2026: one kept answer over 1 MiB, alone on its page as the store gives it, stopped every tick's
        read. Over a real connection, the largest a keep may bring."""
        kept = {number: dict(ANSWER, number=number, answer=[{"body": "x" * size}]) for number, size in ((1, 10), (2, 3 * 1024 * 1024), (3, 10))}

        class Store(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                after = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["after"]
                body = json.dumps({"schema": 1, "answers": [kept[after + 1]], "next": after + 1, "more": after + 1 < len(kept)}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Store)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.broker.sessions = broker.SessionsRelay(f"http://127.0.0.1:{server.server_address[1]}/v1/append", self.relay_file)
        got, after, more = [], 0, True
        while more:
            status, raw = self.post("/v1/sessions/plan-answers/read", {"schema": 1, "after": after}, sign(tick_claims()))
            self.assertEqual(status, 200, after)
            page = json.loads(raw)
            got, after, more = got + [a["number"] for a in page["answers"]], page["next"], page["more"]
        self.assertEqual(got, [1, 2, 3])

    def test_no_other_identity(self):
        for why, token in {"an account's job": sign(claims()), "the session store's run": sign(sessions_claims()),
                           "a ledgers job": test_ledger_relay.LedgersJob.ledgers_claims(test_ledger_relay.LedgersJob)}.items():
            for route, body in (("/v1/sessions/plan-answers", {"schema": 1, "answers": [ANSWER]}), ("/v1/sessions/plan-answers/read", {"schema": 1})):
                self.assertEqual(self.post(route, body, token)[0], 403, (why, route))
        self.assertEqual(self.calls, [], "nothing reached the store")

    def test_the_shape_and_the_limits(self):
        for bad in (b"[1]", {"answers": [ANSWER]}, {"schema": 1}, {"schema": 1, "answers": "x"}):
            self.assertEqual(self.post("/v1/sessions/plan-answers", bad, sign(tick_claims()))[0], 400, bad)
        self.assertEqual(self.broker.body_limit("POST", "/v1/sessions/plan-answers"), broker.MAX_PLAN_ANSWERS_BYTES)
        self.assertEqual(self.broker.body_limit("POST", "/v1/sessions/plan-answers/read"), broker.MAX_PLAN_ANSWERS_READ_BYTES)
        self.assertEqual(self.broker.handle("GET", "/v1/sessions/plan-answers", {"authorization": f"Bearer {sign(tick_claims())}"}, "x")[0], 405)
        for route in broker.PLAN_ANSWERS_ROUTES:
            self.assertNotIn(route, broker.SESSIONS_ROUTES, "the tick's identity only, never the session store's run")

    def test_an_older_store_and_a_page_too_large(self):
        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, lambda url, headers, body, timeout: (404, b"{}"))
        status, answer = self.post("/v1/sessions/plan-answers", {"schema": 1, "answers": [ANSWER]}, sign(tick_claims()))
        self.assertEqual(status, 502)
        self.assertIn("older", answer["error"])

        def too_large(url, headers, body, timeout, **more):
            self.assertEqual(more, {"most": broker.MAX_PLAN_ANSWERS_BYTES})
            raise broker.SessionsError("answer_too_large")
        self.broker.sessions = broker.SessionsRelay(APPEND, self.relay_file, too_large)
        self.assertEqual(self.post("/v1/sessions/plan-answers/read", {"schema": 1}, sign(tick_claims())), (413, {"error": "answer_too_large"}))


if __name__ == "__main__":
    unittest.main()
