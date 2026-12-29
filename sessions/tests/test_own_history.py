"""A person's own sessions' full history (docs/sessions.md, "Your own
sessions' history"; sessions/history.py): parts sent and read back by one
account, nobody else; only a stream's last part changes; a rewritten source
starts a new epoch; the store's own look for credentials; the limits; parts
forgotten and lapsed leave the storage too. Needs a Postgres
(SESSIONS_TEST_DSN); the object storage is a stand-in that checks nothing
but keeps what it is given."""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import http.server
import json
import os
import sys
import threading
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it finds agentlib)
import history  # noqa: E402
import objstore  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_requests import ANSWER, RequestCase  # noqa: E402
from test_sessions import KEYS, MEMBER, OUTSIDER, OWNER, VIEWER  # noqa: E402
from test_slice2b import EVERYTHING, MACHINE, TENANT, register_event, uuid_of  # noqa: E402

GITHUB = "ghp_" + "Q" * 36


class KeepingS3(http.server.BaseHTTPRequestHandler):
    """PUT, GET and DELETE of objects, in memory."""
    objects: dict = {}
    down = False

    def _answer(self, status, data=b""):
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_PUT(self):  # noqa: N802
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if type(self).down:
            return self._answer(503)
        type(self).objects[self.path] = data
        return self._answer(200)

    def do_GET(self):  # noqa: N802
        data = type(self).objects.get(self.path)
        return self._answer(404) if data is None else self._answer(200, data)

    def do_DELETE(self):  # noqa: N802
        type(self).objects.pop(self.path, None)
        self._answer(204)

    def log_message(self, *_args):
        pass


def part_of(*turns, label=None):
    lines = [{"history": 1, "label": label}] if label is not None else []
    return gzip.compress("\n".join(json.dumps(line) for line in [*lines, *turns]).encode(), mtime=0)


def turn(n, text="hello", role="user"):
    return {"n": n, "role": role, "text": text, "tools": []}


class Shapes(unittest.TestCase):
    def test_every_shape_told_by_its_value_is_looked_for(self):
        self.assertEqual({mask for _, mask, _ in history.SHAPES}, set(history._WORDS))
        samples = [GITHUB, "sk-ant-" + "a" * 30, "sk-proj-" + "b" * 40, "sk_live_" + "c" * 20, "AIza" + "d" * 35, "npm_" + "e" * 36, "AKIA" + "F" * 16,
                   "xoxb-" + "1" * 12, "eyJ" + "g" * 12 + ".eyJ" + "h" * 12 + "." + "i" * 12]
        raw = json.dumps(turn(1, " and ".join(samples))).encode()
        clean, found = history.masked(raw)
        self.assertEqual(found, len(samples))
        text = json.loads(clean)["text"]
        for sample in samples:
            self.assertNotIn(sample, text)

    def test_a_private_key_and_a_bomb_are_refused(self):
        kind = "OPENSSH PRIVATE" + " KEY-----"
        key = f"-----BEGIN {kind}\n" + "A" * 64 + f"\n-----END {kind}"
        with self.assertRaises(history.Refused) as caught:
            history.masked(json.dumps(turn(1, key)).encode())
        self.assertEqual(caught.exception.code, "holds_a_private_key")
        self.assertEqual(history.masked(json.dumps(turn(1, f"grep '{kind}' src")).encode())[1], 0, "words about one are only words")
        with self.assertRaises(history.Refused) as caught:
            history.unpack(gzip.compress(b"0" * (history.MAX_RAW_BYTES + 10)))
        self.assertEqual(caught.exception.status, 413)
        for bad in (b"not gzip", gzip.compress(b"{}")[:-4], gzip.compress(b"")):
            with self.assertRaises(history.Refused):
                history.unpack(bad)


class HistoryCase(RequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.s3 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), KeepingS3)
        threading.Thread(target=cls.s3.serve_forever, daemon=True).start()
        for name in ("history_access", "history_secret"):
            with open(os.path.join(cls.dir.name, name), "w") as handle:
                handle.write(name * 4)
        bucket = objstore.Bucket(f"http://127.0.0.1:{cls.s3.server_address[1]}", "session-histories", "us-east-1",
                                 os.path.join(cls.dir.name, "history_access"), os.path.join(cls.dir.name, "history_secret"), timeout=5)
        cls.config = dataclasses.replace(cls.config, history=bucket)
        for holder in (cls.store, cls.reader, cls.service, cls.writer):
            holder.config = cls.config

    @classmethod
    def tearDownClass(cls):
        cls.s3.shutdown()
        super().tearDownClass()

    def setUp(self):
        KeepingS3.objects.clear()
        KeepingS3.down = False

    def call(self, method, path, body=b"", sub=MEMBER, scopes=EVERYTHING):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scopes)}"}, "x", body)
        if isinstance(answer, S.Download):
            data = b"".join(answer.chunks)
            answer.close()
            return answer.status, data
        return answer[0], answer[1]

    def send(self, anchor, body, part=1, stream="main", epoch=1, first=0, turns=1, sha=None, **kw):
        q = urllib.parse.urlencode({"anchor": anchor, "stream": stream, "epoch": epoch, "part": part, "first_turn": first, "turns": turns,
                                    "sha256": sha or hashlib.sha256(body).hexdigest()})
        return self.call("POST", f"/v1/t/bromigos/own/history?{q}", body, **kw)


class OneAccountsHistory(HistoryCase):
    def test_sent_listed_read_and_nobody_elses(self):
        anchor = f"claude:{MACHINE}/{uuid_of(700)}"
        session_id = ids.session_id(TENANT, anchor)
        first, second = part_of(turn(0, f"fix it, token {GITHUB}"), label="Fix the footer"), part_of(turn(1, "done", "assistant"))
        status, kept = self.send(anchor, first)
        self.assertEqual((status, kept["status"], kept["session_id"], kept["masked"]), (200, "kept", session_id, 1), kept)
        self.assertEqual(self.send(anchor, second, part=2, first=1)[1]["status"], "kept")
        self.assertEqual(self.send(anchor, first)[1]["status"], "present", "the same part again costs nothing")
        self.assertEqual(self.send(anchor, part_of(turn(0, "looked around", "assistant")), stream="sub-a1b2c3")[1]["status"], "kept")
        status, listed = self.call("GET", "/v1/t/bromigos/own/history")
        (row,) = [h for h in listed["histories"] if h["session_id"] == session_id]
        self.assertEqual((row["engine"], row["label"], row["turns"], row["subagents"], row["short_id"]), ("claude", "Fix the footer", 2, 1, None))
        status, manifest = self.call("GET", f"/v1/t/bromigos/own/history/{session_id}")
        self.assertEqual({name: len(s["parts"]) for name, s in manifest["streams"].items()}, {"main": 2, "sub-a1b2c3": 1})
        there = manifest["streams"]["main"]["parts"][0]
        status, data = self.call("GET", f"/v1/t/bromigos/own/history/{session_id}/main/1")
        self.assertEqual((status, hashlib.sha256(data).hexdigest()), (200, there["kept_sha256"]))
        self.assertNotIn(GITHUB.encode(), gzip.decompress(data))
        self.assertNotIn("kept_sha256", manifest["streams"]["main"]["parts"][1])
        # It is on nobody's screen: it opened no session.
        self.assertFalse([s for s in self.call("GET", "/v1/t/bromigos/sessions?kind=interactive", sub=OWNER)[1]["sessions"] if s["session_id"] == session_id])
        # An owner, a viewer, a stranger to the company, a token that may not send.
        for path in (f"/v1/t/bromigos/own/history/{session_id}", f"/v1/t/bromigos/own/history/{session_id}/main/1"):
            self.assertEqual(self.call("GET", path, sub=OWNER)[0], 404)
            self.assertEqual(self.call("GET", path, sub=OUTSIDER)[0], 404)
        self.assertFalse([h for h in self.call("GET", "/v1/t/bromigos/own/history", sub=OWNER)[1]["histories"] if h["session_id"] == session_id])
        self.assertEqual(self.send(anchor, part_of(turn(2)), part=3, first=2, sub=OWNER)[0], 404)
        self.assertEqual(self.call("POST", f"/v1/t/bromigos/own/history/{session_id}/forget", sub=OWNER)[0], 404)
        self.assertEqual(self.send(anchor, second, part=3, first=2, sub=VIEWER)[0], 403)
        self.assertEqual(self.send(anchor, second, part=3, first=2, scopes=ANSWER)[1]["error"]["code"], "scope_missing")
        # Their VECTOR, acting for them, gets nothing either.
        token = S._VIA.set("vector")
        try:
            answer = self.reader._own_history("GET", self.config.tenants["bromigos"], [session_id], "", MEMBER, "x", "/x", b"")
        finally:
            S._VIA.reset(token)
        self.assertEqual(answer[0], 404)
        # Forgotten: rows and objects.
        status, gone = self.call("POST", f"/v1/t/bromigos/own/history/{session_id}/forget")
        self.assertEqual((status, gone["parts"], KeepingS3.objects), (200, 3, {}))
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/own/history/{session_id}")[0], 404)

    def test_a_session_someone_opened_is_theirs(self):
        anchor = f"claude:{MACHINE}/{uuid_of(701)}"
        body = json.dumps({"schema": 1, "events": [register_event(701, "%9")]}).encode()
        self.assertEqual(self.call("POST", "/v1/t/bromigos/own/append", body, sub=OWNER)[1]["receipts"][0]["status"], "appended")
        self.assertEqual(self.send(anchor, part_of(turn(0)), sub=MEMBER)[0], 404)
        self.assertEqual(self.send(anchor, part_of(turn(0)), sub=OWNER)[0], 200)
        (row,) = [h for h in self.call("GET", "/v1/t/bromigos/own/history", sub=OWNER)[1]["histories"] if h["anchor"] == anchor]
        self.assertRegex(row["short_id"], r"^GS-\d+$")

    def test_only_the_last_part_changes_and_a_new_epoch_starts_again(self):
        anchor = f"ghost:{MACHINE}/{uuid_of(702)}"
        one, two = part_of(turn(0)), part_of(turn(1))
        longer = part_of(turn(1), turn(2))
        self.assertEqual(self.send(anchor, two, part=2, first=1)[1]["error"]["code"], "part_missing")
        self.send(anchor, one)
        self.send(anchor, two, part=2, first=1)
        self.assertEqual(self.send(anchor, longer, part=2, first=1, turns=2)[1]["status"], "kept")
        self.assertEqual(len(KeepingS3.objects), 2, "the part it took the place of is gone from the storage")
        behind = self.send(anchor, two, part=2, first=1)
        self.assertEqual((behind[0], behind[1]["error"]["code"]), (409, "part_behind"))
        settled = self.send(anchor, part_of(turn(0, "other")), part=1)[1]["error"]
        self.assertEqual((settled["code"], settled["epoch"], settled["next"]), ("part_settled", 1, 3))
        self.assertEqual(self.send(anchor, part_of(turn(0, "anew")), epoch=2)[1]["status"], "kept")
        self.assertEqual(len(KeepingS3.objects), 1)
        older = self.send(anchor, two, part=2, first=1)[1]["error"]
        self.assertEqual((older["code"], older["epoch"]), ("older_epoch", 2))

    def test_the_log_says_which_part_was_refused_and_never_whose_session(self):
        anchor = f"claude:{MACHINE}/{uuid_of(709)}"
        said = lambda: {k: v for k, v in self.logs[-1].items() if k in ("reason", "kind", "stream", "epoch", "part", "turns", "kept_turns")}  # noqa: E731
        self.send(anchor, part_of(turn(0), turn(1), turn(2)), turns=3, stream="sub-a1b2c3")
        self.assertEqual(said(), {"reason": "200"}, "a part that is taken says no more than before")
        status, answer = self.send(anchor, part_of(turn(0), turn(1)), turns=2, stream="sub-a1b2c3")
        self.assertEqual((status, set(answer["error"])), (409, {"code", "message", "epoch", "next"}), "the answer is as it was")
        self.assertEqual(said(), {"reason": "part_behind", "kind": "claude", "stream": "sub", "epoch": 1, "part": 1, "turns": 2, "kept_turns": 3})
        self.assertNotIn("a1b2c3", str(self.logs[-1]))
        self.assertNotIn(uuid_of(709), str(self.logs[-1]))
        self.send(anchor, part_of(turn(0)), part=4)
        self.assertEqual(said(), {"reason": "part_missing", "kind": "claude", "stream": "main", "epoch": 1, "part": 4, "turns": 1})
        self.send("claude:somebody's words", part_of(turn(0)))
        self.assertEqual(said(), {"reason": "bad_request"}, "a place that is none is not repeated")
        self.assertNotIn("words", str(self.logs[-1]))

    def test_what_is_not_a_part(self):
        anchor = f"ghost:{MACHINE}/{uuid_of(703)}"
        good = part_of(turn(0))
        self.assertEqual(self.send(anchor, good, sha="0" * 64)[1]["error"]["code"], "sha256_differs")
        self.assertEqual(self.send(anchor, b"plain")[1]["error"]["code"], "not_a_part")
        for more in ({"anchor": "github:42#7"}, {"anchor": anchor, "stream": "../x"}, {"anchor": anchor, "part": 0}, {"anchor": anchor, "epoch": 0}):
            self.assertEqual(self.send(more.pop("anchor"), good, **more)[0], 400)
        KeepingS3.down = True
        self.assertEqual(self.send(anchor, good)[0], 503)
        KeepingS3.down = False
        self.assertEqual(self.call("GET", f"/v1/t/bromigos/own/history/{ids.session_id(TENANT, anchor)}")[0], 404, "nothing written down without its object")
        self.assertEqual(self.send(anchor, good)[0], 200)

    def test_limits_and_lapse(self):
        was = self.store.config
        small = dataclasses.replace(was, history_session_bytes=1024, history_account_bytes=1500)
        a, b = f"ghost:{MACHINE}/{uuid_of(704)}", f"ghost:{MACHINE}/{uuid_of(705)}"
        part = gzip.compress(os.urandom(600).hex().encode(), mtime=0)
        self.store.config = small
        try:
            mine = sum(h["bytes"] for h in self.call("GET", "/v1/t/bromigos/own/history", sub=OWNER)[1]["histories"])
            self.store.config = dataclasses.replace(small, history_account_bytes=mine + 1500)
            self.assertEqual(self.send(a, part, sub=OWNER)[0], 200)
            self.assertEqual(self.send(a, part_of(turn(1)) + b"", part=2, first=1, sub=OWNER)[0], 200)
            self.assertEqual(self.send(a, part, part=3, first=2, sub=OWNER)[1]["error"]["code"], "history_full")
            self.assertEqual(self.send(b, gzip.compress(os.urandom(450).hex().encode(), mtime=0) * 1, sub=OWNER)[0], 200)
            self.assertEqual(self.send(b, part, part=2, first=1, sub=OWNER)[1]["error"]["code"], "history_full")
        finally:
            self.store.config = was
        histories = self.store.histories()
        now = datetime.now(timezone.utc)
        self.assertEqual(histories.expire(TENANT, now, 90), 0)
        self.assertGreaterEqual(histories.expire(TENANT, now + timedelta(days=91), 90, limit=100), 2)
        self.assertEqual(KeepingS3.objects, {})

    def test_off_without_a_bucket(self):
        was, self.store.config = self.store.config, dataclasses.replace(self.store.config, history=None)
        try:
            self.assertEqual(self.call("GET", "/v1/t/bromigos/own/history")[1]["error"]["code"], "not_enabled")
        finally:
            self.store.config = was


if __name__ == "__main__":
    unittest.main()
