"""A review's verdict given to the session store by a run on the lab's forge (agentlib/forgeverdict.py): the same words as the
comment GitHub would get, and nothing about whose they are."""
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(os.path.dirname(HERE), "scripts"), os.path.join(os.path.dirname(HERE), "sessions")]

import review  # noqa: E402
import verdicts  # noqa: E402  (the store's own rule for what a run may say)
from agentlib import forgeverdict, markers, verdict  # noqa: E402

SHA, BASE, PASS = "a" * 40, "b" * 40, "p" * 43
APPROVED = {"verdict": "approve", "risk": "low", "reasons": ["It does what it says.", "Tests cover it."], "error": "", "note": "",
            "coverage": {"reviewed": 2, "omitted": 0, "changed": 2, "complete": True}, "records": ["20261222-120000"], "tokens": {"input": 9, "output": 3, "cached": 1}}
KINDS = {
    "approved": (APPROVED, "gate", "big-model"), "its rule": ({**APPROVED, "by": verdict.ROUND_RULE}, "gate", "big-model"),
    "changes": ({**APPROVED, "verdict": "request_changes", "risk": "high"}, "gate", "big-model"), "away": (verdict.evaluate("", "error", "no answer"), "gate", ""),
    "no engine": (verdict.evaluate("", "oversize", "the diff is too large"), "none", ""), "turned down": (review.refusal("a secret"), "checks", ""),
    "waits": (verdict.evaluate("", "awaits_claude", "waits for Claude"), "gate", "big-model"), "no answer of its shape": (verdict.evaluate("yes!", "ok"), "gate", "big-model"),
}


def comment(result, engine, model, **more):
    return verdict.render_ledger_comment(result, "app", 7, SHA, engine, "", BASE, 5, model=model, scope_digest="none", **more)


class Said(unittest.TestCase):
    def test_every_verdict_says_what_its_comment_says(self):
        about = {"repo": "app", "issue": 7, "subject": "", "sha": SHA, "family": "claude"}
        for name, (result, engine, model) in KINDS.items():
            for gate in (None, {"model": "gate-model", "own": True}, {"model": "gate-model", "own": False}):
                engine_now = "second" if gate else engine
                if gate and engine != "gate":
                    continue
                text = comment({**result, **({"gate_model": gate["model"], "review_context": "fresh", "gate_own": gate["own"]} if gate else {})}, engine_now, model)
                body = forgeverdict.said(text, engine_now, gate)
                self.assertEqual(set(body) & {"repo", "issue", "subject", "sha", "run", "pull", "writer"}, set(), name)
                line = verdicts.line_of(body, about, 5)
                theirs, ours = markers.parse_review_marker(line), markers.parse_review_marker(text)
                self.assertEqual({key: value for key, value in theirs.items() if key != "writer"}, ours, name)
                self.assertEqual(line.split("\n")[2:], text.split("\n")[2:], name)
                with self.subTest(name):
                    self.assertTrue(verdicts._fits(body, "review"), body)

    def test_a_field_the_store_isn_t_told_is_an_error(self):
        text = comment(*KINDS["approved"]).replace(" risk=low", " risk=low novel=1", 1)
        with self.assertRaisesRegex(ValueError, "novel"):
            forgeverdict.said(text, "gate")
        for text in ("", "hello", "<!-- agent-run x=1 -->"):
            with self.assertRaises(ValueError):
                forgeverdict.said(text, "gate")

    def test_the_gate_s_own_approval_is_said_as_the_line_says_it(self):
        text = comment({**APPROVED, "gate_model": "gate-model", "review_context": "fresh", "gate_own": True}, "second", "other-model")
        self.assertEqual(forgeverdict.said(text, "second", {"model": "gate-model", "own": True})["gate"], {"model": "gate-model", "own": True})
        for gate in (None, {"model": "gate-model", "own": False}, {"model": "another", "own": True}):
            with self.assertRaisesRegex(ValueError, "own approval"):
                forgeverdict.said(text, "second", gate)
        with self.assertRaisesRegex(ValueError, "own approval"):
            forgeverdict.said(text.replace(" gateown=yes", ""), "second", {"model": "gate-model", "own": True})

    def test_long_words_are_cut_and_say_so(self):
        for letter in ("x", "\u00e9", "\U0001f642", '"'):
            body = forgeverdict.said(comment({**APPROVED, "reasons": [letter * 3000 for _ in range(30)]}, "gate", "m"), "gate")
            self.assertLessEqual(len(body["words"]), forgeverdict.MOST_WORDS)
            self.assertLessEqual(len(json.dumps(body).encode()), forgeverdict.MOST_BYTES)
            self.assertTrue(body["words"].endswith(forgeverdict.CUT))
            self.assertGreater(len(body["words"]), 10_000)
        short = forgeverdict.said(comment(*KINDS["approved"]), "gate")
        self.assertFalse(short["words"].endswith(forgeverdict.CUT))


class Broker(http.server.BaseHTTPRequestHandler):
    status, answer, seen = 200, {}, []

    def do_POST(self):
        type(self).seen.append((self.path, self.headers["Authorization"], json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        raw = json.dumps(self.answer).encode()
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *_a):
        pass


class Kept(unittest.TestCase):
    def setUp(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Broker)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.file = os.path.join(folder, "pass")
        with open(self.file, "w", encoding="ascii") as handle:
            handle.write(PASS)
        self.enterContext(mock.patch.dict(os.environ, {"AGENT_BROKER_URL": f"http://127.0.0.1:{server.server_address[1]}", forgeverdict.PASS: self.file}))
        Broker.seen, Broker.status, Broker.answer = [], 200, {"schema": 1, "result": "kept", "key": "forge:app!100007", "sha": SHA}

    def keep(self):
        return forgeverdict.keep({"schema": 1}, "app", SHA, 100007)

    def test_it_goes_with_the_run_s_pass(self):
        self.assertEqual(self.keep()["result"], "kept")
        self.assertEqual(Broker.seen, [(forgeverdict.ROUTE, f"Bearer {PASS}", {"schema": 1})])
        Broker.answer = dict(Broker.answer, result="duplicate")
        self.keep()
        Broker.answer = dict(Broker.answer, key=None)
        forgeverdict.keep({"schema": 1}, "app", SHA)

    def test_what_isn_t_kept_for_this_commit_is_an_error(self):
        for status, answer in ((200, {"sha": "c" * 40}), (200, {"key": "forge:app!100008"}), (200, {"key": "forge:web!100007"}), (200, {"key": None}), (200, {"result": "differs"}), (200, {"result": None}),
                               (409, {"error": "differs"}), (409, {"error": "not_here"}), (403, {"error": "forbidden"}), (404, {}), (400, {})):
            Broker.status, Broker.answer = status, {"schema": 1, "result": "kept", "key": "forge:app!100007", "sha": SHA, **answer}
            with self.subTest(status=status, answer=answer), self.assertRaises(forgeverdict.NotKept):
                self.keep()

    def test_without_a_pass_nothing_is_asked(self):
        for value in ("", "short", PASS + "x"):
            with open(self.file, "w", encoding="ascii") as handle:
                handle.write(value)
            with self.assertRaises(forgeverdict.NotKept):
                self.keep()
        self.assertEqual(Broker.seen, [])


if __name__ == "__main__":
    unittest.main()
