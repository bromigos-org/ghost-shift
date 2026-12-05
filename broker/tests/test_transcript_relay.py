"""The live transcript's relay (docs/sessions.md, "Transcripts"): a run's
session grant posts batches of lines to `POST /v1/session/transcript` on the
grant's listener; the broker relays them to the session store's
`/v1/ghost/transcript` with the run the grant names, for the grant's own
session, only for a business the configuration lists under
`sessions.transcript`, within a grant's limits.

The store here is a double that refuses what the real one refuses: it runs
the store's own batch check (`sessions/transcripts.py` `check_batch`) on
every body, and keeps each line once by `<run>/<k>`.

Run: python3 -m unittest discover -s broker/tests -v
"""

import copy
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "sessions"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import broker  # noqa: E402
import transcripts as store_transcripts  # noqa: E402  (the session store's own check)
import test_broker  # noqa: E402
from test_session_grant import ANCHOR, APPEND, SESSIONS, FakeStore, SessionCase, config_with  # noqa: E402


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()

TRANSCRIPT = "http://session-store.session-store.svc.cluster.local:8091/v1/ghost/transcript"


def line(k, kind="say", text="hello", **more):
    return {"k": k, "at": "2026-11-30T22:00:00.000Z", "kind": kind, "text": text, **more}


class TranscriptStore(FakeStore):
    """FakeStore plus the transcript route, with the store's own rules."""

    def __init__(self):
        super().__init__()
        self.kept = {}
        self.no_session = False
        self.limit = None

    def __call__(self, method, url, headers, body, timeout):
        if url != TRANSCRIPT:
            return super().__call__(method, url, headers, body, timeout)
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body, "timeout": timeout})
        if self.down:
            raise broker.SessionsError("no_answer:ConnectionRefusedError")
        if headers.get("Authorization") != f"Bearer {self.token}" or headers.get("Session-Tenant") != "example" or not headers.get("Session-Anchor"):
            return 403, json.dumps({"error": {"code": "forbidden", "message": "x"}}).encode()
        try:
            checked = store_transcripts.check_batch(json.loads(body))
        except ValueError:
            checked = None
        if checked is None:
            return 400, json.dumps({"error": {"code": "bad_request", "message": "x"}}).encode()
        if self.no_session:
            return 409, json.dumps({"error": {"code": "no_session_yet", "message": "x"}}).encode()
        run, lines = checked
        anchor = headers["Session-Anchor"]
        kept = duplicate = 0
        for item in lines:
            key = (anchor, f"{run}/{item['k']}")
            if key in self.kept:
                duplicate += 1
                continue
            if self.limit is not None and len(self.kept) >= self.limit:
                return 200, json.dumps({"schema": 1, "status": "trimmed", "kept": kept, "duplicate": duplicate, "last_n": len(self.kept)}).encode()
            self.kept[key] = item
            kept += 1
        return 200, json.dumps({"schema": 1, "status": "kept", "kept": kept, "duplicate": duplicate, "last_n": len(self.kept)}).encode()


class TranscriptCase(SessionCase):
    LISTED = ["example"]

    def setUp(self):
        super().setUp()
        sessions = broker.SessionsConfig(SESSIONS["url"], self.ghost_file, SESSIONS["grant_seconds"], {"example": ("author",)}, tuple(self.LISTED))
        self.store = TranscriptStore()
        self.broker.ghost_sessions = broker.SessionDesk(sessions, APPEND, send=self.store)
        self.port = broker.SessionPort(desk=self.broker.ghost_sessions, clock=lambda: self.now, log=lambda **f: self.lines.append(f))

    def post(self, grant, lines):
        return self.call("POST", "/v1/session/transcript", grant, {"lines": lines})


class Relay(TranscriptCase):
    def test_lines_go_to_the_grants_own_session_with_its_run(self):
        grant = self.grant()
        status, answer = self.post(grant, [line(1), line(2, "run", "pytest -q", tool="Bash", ref="t1")])
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["status"], answer["kept"]), ("kept", 2))
        call = [c for c in self.store.calls if c["url"] == TRANSCRIPT][-1]
        self.assertEqual(call["headers"]["Session-Anchor"], ANCHOR)
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {self.store.token}", "the ghost writer's token, never the relay's")
        sent = json.loads(call["body"])
        self.assertRegex(sent["run"], r"^[0-9]+\.[0-9]+$", "the run comes from the grant")
        # A resend keeps nothing twice.
        status, answer = self.post(grant, [line(1), line(2, "run", "pytest -q", tool="Bash", ref="t1")])
        self.assertEqual((status, answer["kept"], answer["duplicate"]), (200, 0, 2))
        self.assertIn("transcript", self.call("GET", "/v1/session/grant", grant)[1]["routes"])

    def test_the_shell_cannot_name_the_run_or_the_session(self):
        grant = self.grant()
        for body in ({"lines": [line(1)], "run": "1.1"}, {"lines": [line(1)], "anchor": "github:1#1"}, {"lines": []}, {"lines": [line(1)] * 201}, ["x"]):
            status, _ = self.call("POST", "/v1/session/transcript", grant, body)
            self.assertEqual(status, 400, body)
        self.assertFalse([c for c in self.store.calls if c["url"] == TRANSCRIPT])

    def test_a_line_the_store_would_not_take_is_its_refusal(self):
        grant = self.grant()
        status, answer = self.post(grant, [line(1, kind="note")])     # a kind only the store writes
        self.assertEqual((status, answer["reason"]), (400, "bad_request"))

    def test_no_grant_or_another_grants_body_size(self):
        self.assertEqual(self.post(None, [line(1)])[0], 403)
        self.assertEqual(self.post("x" * 43, [line(1)])[0], 403)
        grant = self.grant()
        big = {"lines": [line(1, text="x" * 70000)]}
        self.assertEqual(self.call("POST", "/v1/session/transcript", grant, big)[0], 413)
        self.assertEqual(self.port.body_limit("POST", "/v1/session/transcript"), broker.MAX_TRANSCRIPT_BODY_BYTES)
        self.assertEqual(self.port.body_limit("POST", "/v1/session/report"), broker.MAX_SESSION_BODY_BYTES)

    def test_the_store_away_or_not_ready_is_try_again(self):
        grant = self.grant()
        self.store.down = True
        self.assertEqual(self.post(grant, [line(1)])[0], 503)
        self.store.down = False
        self.store.no_session = True
        status, answer = self.post(grant, [line(1)])
        self.assertEqual((status, answer["reason"]), (409, "no_session_yet"))
        self.store.no_session = False
        self.assertEqual(self.post(grant, [line(1)])[1]["kept"], 1)

    def test_trimmed_is_passed_on(self):
        grant = self.grant()
        self.store.limit = 1
        status, answer = self.post(grant, [line(1), line(2)])
        self.assertEqual((status, answer["status"]), (200, "trimmed"))

    def test_a_grant_has_limits(self):
        grant = self.grant()
        old = broker.MAX_TRANSCRIPT_LINES
        broker.MAX_TRANSCRIPT_LINES = 3
        try:
            self.assertEqual(self.post(grant, [line(1), line(2)])[0], 200)
            status, answer = self.post(grant, [line(3), line(4)])
            self.assertEqual((status, answer["reason"]), (429, "transcript_limit"))
        finally:
            broker.MAX_TRANSCRIPT_LINES = old

    def test_the_log_never_holds_a_line(self):
        grant = self.grant()
        self.post(grant, [line(1, text="the secret words of the run")])
        self.assertNotIn("the secret words", json.dumps(self.lines))
        self.assertNotIn(grant, json.dumps(self.lines))


class Off(TranscriptCase):
    LISTED = []

    def test_a_business_not_listed_sends_nothing(self):
        grant = self.grant()
        status, answer = self.post(grant, [line(1)])
        self.assertEqual((status, answer["error"]), (404, "not_enabled"))
        self.assertFalse([c for c in self.store.calls if c["url"] == TRANSCRIPT])
        self.assertNotIn("transcript", self.call("GET", "/v1/session/grant", grant)[1]["routes"])


class Configuration(unittest.TestCase):
    def test_transcript_lists_businesses_of_purposes(self):
        good = config_with(dict(copy.deepcopy(SESSIONS), transcript=["example"]))
        self.assertEqual(broker.parse_config(json.dumps(good)).sessions.transcript, ("example",))
        self.assertEqual(broker.parse_config(json.dumps(config_with())).sessions.transcript, (), "off when left out")
        for bad in (["other"], "example", ["example", "example"]):
            with self.assertRaises(broker.ConfigError):
                broker.parse_config(json.dumps(config_with(dict(copy.deepcopy(SESSIONS), transcript=bad))))


if __name__ == "__main__":
    unittest.main()
