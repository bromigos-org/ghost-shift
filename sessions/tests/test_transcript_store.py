"""A session's live transcript, the store's side (docs/sessions.md,
"Transcripts"; sessions/transcripts.py): the `ghost` writer's batches for
its grant's own session, each line once, scrubbed again, numbered without
gaps; a limit with one plain `trimmed` line; pages and a live stream for
the company's people only (a viewer without the words, the service readers
and other companies not at all); the clock emptying old lines.

And end to end over real sockets: a stand-in CLI's `stream-json` through
the engine's own `run_print`, its line maker and sender, the account
broker's real grant listener and relay, into this store, read back by a
person. The model is a stand-in (CI has no model account); everything
between it and the person's screen is the real code.

Needs a Postgres (SESSIONS_TEST_DSN), like the other database tests."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402
import transcripts  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_requests import RequestCase, tenant_of  # noqa: E402
from test_sessions import KEYS, MEMBER, OUTSIDER, VIEWER, fleet_event  # noqa: E402

ANCHOR = "github:42#7301"
TENANT = ids.tenant_id("bromigos")
SESSION = ids.session_id(TENANT, ANCHOR)
GITHUB = "ghp_" + "Q" * 36


def line(k, kind="say", text="hello", **more):
    # An hour old by the clock: a fixed date here expired the "new" line after 30 days (tests/clock_ahead, 2026-12-17).
    at = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return {"k": k, "at": at, "kind": kind, "text": text, **more}


class TranscriptCase(RequestCase):
    def setUp(self):
        status, answer = self.post([fleet_event(key=f"7301/{time.time_ns()}", anchor=ANCHOR)])
        self.assertEqual(status, 200, answer)

    def send(self, lines, run="8123.1", anchor=ANCHOR, tenant="bromigos", raw=None):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": tenant, "session-anchor": anchor}
        body = raw if raw is not None else json.dumps({"run": run, "lines": lines}).encode()
        status, answer, *_ = self.writer.handle("POST", "/v1/ghost/transcript", headers, "192.0.2.3", body)
        return status, answer

    def page(self, after=0, sub=None, session=SESSION):
        return self.get(f"/v1/t/bromigos/sessions/{session}/transcript?after={after}", token=KEYS.token(sub=sub) if sub else None)


class Writing(TranscriptCase):
    def test_kept_once_numbered_and_scrubbed(self):
        first = self.page()[1]["state"]["lines"]
        status, answer = self.send([line(1, text=f"token {GITHUB}"), line(2, "run", "pytest -q", tool="Bash", ref="t1"),
                                    line(3, "output", "\x1b[32m3 passed\x1b[0m", tool="Bash", ref="t1")])
        self.assertEqual((status, answer["status"], answer["kept"]), (200, "kept", 3), answer)
        again = self.send([line(1, text=f"token {GITHUB}"), line(4)])[1]
        self.assertEqual((again["kept"], again["duplicate"]), (1, 1))
        page = self.page(after=first)[1]
        ns = [item["n"] for item in page["lines"]]
        self.assertEqual(ns, list(range(first + 1, first + 5)), "gapless")
        self.assertNotIn(GITHUB, json.dumps(page))
        self.assertEqual(page["lines"][2]["text"], "3 passed", "terminal codes out")
        self.assertEqual((page["lines"][1]["kind"], page["lines"][1]["ref"]), ("run", "t1"))
        self.assertTrue(page["state"]["live"])
        self.assertEqual(page["state"]["live_run"], "8123.1")

    def test_only_the_grants_own_session(self):
        other = "github:42#7302"
        status, answer = self.send([line(1)], anchor=other)
        self.assertEqual((status, answer["error"]["code"]), (409, "no_session_yet"), "a session not open yet: send again later")
        self.post([fleet_event(key="7302/1", anchor=other)])
        self.assertEqual(self.send([line(1)], anchor=other)[0], 200)
        self.assertEqual(self.page(session=ids.session_id(TENANT, other))[1]["state"]["lines"], 1)
        # Another writer's token, or no anchor: refused.
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos", "session-anchor": ANCHOR}
        self.assertEqual(self.writer.handle("POST", "/v1/ghost/transcript", headers, "x", json.dumps({"run": "1.1", "lines": [line(1)]}).encode())[0], 403)
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos"}
        self.assertEqual(self.writer.handle("POST", "/v1/ghost/transcript", headers, "x", json.dumps({"run": "1.1", "lines": [line(1)]}).encode())[0], 403)

    def test_what_is_not_a_batch(self):
        for body in ({"run": "x", "lines": [line(1)]}, {"run": "1.1", "lines": []}, {"run": "1.1", "lines": [line(1), line(1)]},
                     {"run": "1.1", "lines": [line(1, kind="note")]}, {"run": "1.1", "lines": [line(1, text="x" * 8001)]},
                     {"run": "1.1", "lines": [dict(line(1), anchor="github:1#1")]}, {"run": "1.1", "lines": [line(1, ref="../x")]},
                     {"run": "1.1", "lines": [line(1)], "session": SESSION}):
            self.assertEqual(self.send(None, raw=json.dumps(body).encode())[0], 400, body)
        self.assertEqual(self.send(None, raw=b"x" * (S.MAX_TRANSCRIPT_BODY_BYTES + 1))[0], 413)

    def test_the_limit_is_one_plain_line(self):
        anchor = "github:42#7303"
        self.post([fleet_event(key="7303/1", anchor=anchor)])
        old = transcripts.MAX_SESSION_BYTES
        transcripts.MAX_SESSION_BYTES = 30
        try:
            answer = self.send([line(1, text="a" * 20), line(2, text="b" * 20), line(3)], anchor=anchor)[1]
            self.assertEqual((answer["status"], answer["kept"]), ("trimmed", 1))
            self.assertEqual(self.send([line(4)], anchor=anchor)[1]["status"], "trimmed", "nothing more")
            page = self.page(session=ids.session_id(TENANT, anchor))[1]
        finally:
            transcripts.MAX_SESSION_BYTES = old
        self.assertEqual([item["kind"] for item in page["lines"]], ["say", "trimmed"])
        self.assertIn("reached its limit", page["lines"][-1]["text"])
        self.assertTrue(page["state"]["trimmed"])

    def test_the_end_of_a_run(self):
        self.send([line(1, "system", "The ghost's part is over.", end=True)], run="9001.1")
        self.assertFalse(self.page()[1]["state"]["live"], "a run that said it ended is not live")


class Reading(TranscriptCase):
    def test_people_of_the_company_only(self):
        self.send([line(1, text="the words"), line(2, "edit", "+1 −0", path="app/x.py")], run="8200.1")
        status, page = self.page(sub=MEMBER)
        self.assertEqual(status, 200)
        self.assertIn("the words", json.dumps(page))
        status, page = self.page(sub=VIEWER)
        self.assertEqual(status, 200)
        self.assertTrue(page["lines"])
        self.assertTrue(all(item["text"] is None and item["path"] is None for item in page["lines"]), "a viewer: what and when, never the words")
        self.assertEqual(self.page(sub=OUTSIDER)[0], 404, "another company: as if it did not exist")
        board = {"authorization": f"Bearer {self.tokens['reader_board']}"}
        self.assertEqual(self.service.handle("GET", f"/v1/t/bromigos/sessions/{SESSION}/transcript", board, "x")[0], 404, "never the service readers")
        self.assertEqual(self.get(f"/v1/t/bromigos/sessions/ses_{'0' * 26}/transcript")[0], 404)
        self.assertEqual(self.get(f"/v1/t/bromigos/sessions/{SESSION}/transcript?after=x")[0], 400)

    def test_the_session_detail_says_where_it_stands(self):
        self.send([line(1)], run="8300.1")
        detail = self.get(f"/v1/t/bromigos/sessions/{SESSION}")[1]
        self.assertGreaterEqual(detail["transcript"]["lines"], 1)
        self.assertEqual(detail["transcript"]["kept_days"], 30)
        self.assertNotIn("text", detail["transcript"])

    def test_paging(self):
        self.send([line(k, text=str(k)) for k in range(1, 121)], run="8400.1")
        first = self.get(f"/v1/t/bromigos/sessions/{SESSION}/transcript?after=0&limit=50")[1]
        self.assertEqual(len(first["lines"]), 50)
        self.assertEqual(first["next"], first["lines"][-1]["n"])
        last = self.get(f"/v1/t/bromigos/sessions/{SESSION}/transcript?after={first['state']['lines'] - 1}")[1]
        self.assertIsNone(last["next"])

    def test_the_stream_replays_then_follows(self):
        before = self.page()[1]["state"]["lines"]
        self.send([line(1), line(2)], run="8500.1")
        status, stream = self.get(f"/v1/t/bromigos/sessions/{SESSION}/transcript/stream", headers={"last-event-id": str(before)})
        self.assertEqual(status, 200)
        chunks = stream.chunks
        try:
            self.assertEqual(next(chunks), b"retry: 5000\n\n")
            got = []
            while len(got) < 2:
                chunk = next(chunks).decode()
                if chunk.startswith("id: "):
                    got.append(int(chunk.split("\n")[0][4:]))
            self.assertEqual(got, [before + 1, before + 2])
            threading.Timer(0.3, lambda: self.send([line(3, text="later")], run="8500.1")).start()
            started = time.monotonic()
            while True:
                chunk = next(chunks).decode()
                if chunk.startswith("id: "):
                    break
            self.assertTrue(chunk.startswith(f"id: {before + 3}\nevent: line\n"), chunk)
            self.assertLess(time.monotonic() - started, 10)
        finally:
            stream.close()


class Keeping(TranscriptCase):
    def test_the_clock_empties_old_lines(self):
        anchor = "github:42#7304"
        self.post([fleet_event(key="7304/1", anchor=anchor)])
        old = (datetime.now(timezone.utc) - timedelta(days=31)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        self.send([dict(line(1, text="old words"), at=old), line(2, text="new words")], anchor=anchor, run="8600.1")
        S.Clock(self.store, self.connect).tick()
        page = self.page(session=ids.session_id(TENANT, anchor))[1]
        self.assertEqual([item["kind"] for item in page["lines"]], ["expired", "say"])
        self.assertIsNone(page["lines"][0]["text"])
        self.assertEqual(page["lines"][1]["text"], "new words")

    def test_row_level_security(self):
        conn = self.connect()
        try:
            with conn.transaction():
                conn.execute("SET LOCAL ROLE sessions_app")
                self.assertEqual(conn.execute("SELECT count(*) FROM transcript_line").fetchone()[0], 0, "no tenant set: nothing")
                S.as_tenant(conn, ids.tenant_id("example-co"))
                self.assertEqual(conn.execute("SELECT count(*) FROM transcript_line").fetchone()[0], 0, "another company sees none of these")
        finally:
            conn.close()


class EndToEnd(TranscriptCase):
    """A stand-in CLI, the engine's real streaming, line maker and sender,
    the broker's real grant listener and relay, this store, a person's read."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sys.path.insert(0, os.path.join(ROOT, "broker"))
        import broker  # noqa: E402
        cls.broker = broker
        cls.servers = []
        store_server = S.Server(("127.0.0.1", 0), cls.writer, **S.WRITER_LIMITS)
        threading.Thread(target=store_server.serve_forever, daemon=True).start()
        cls.servers.append(store_server)
        store_url = f"http://127.0.0.1:{store_server.server_address[1]}/v1/append"
        config = broker.SessionsConfig("http://127.0.0.1:1", os.path.join(cls.dir.name, "writer_broker_ghosts"), 3600, {"bromigos": ("author",)},
                                       ("bromigos",))
        cls.desk = broker.SessionDesk(config, store_url)
        port = broker.SessionPort(desk=cls.desk, log=lambda **f: None)
        media = types.SimpleNamespace(log=lambda **f: None, body_limit=lambda m, t: 1024, handle=lambda *a, **k: (404, {"error": "not_found"}))
        broker_server = broker.Server(("127.0.0.1", 0), broker.GrantPort(media, port), **broker.MEDIA_LIMITS)
        threading.Thread(target=broker_server.serve_forever, daemon=True).start()
        cls.servers.append(broker_server)
        cls.broker_url = f"http://127.0.0.1:{broker_server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        for server in cls.servers:
            server.shutdown()
            server.server_close()
        super().tearDownClass()

    def test_a_run_reaches_a_persons_screen(self):
        from agentlib import claude_cli
        from agentlib import transcript as engine

        anchor = "github:42#7310"
        self.post([fleet_event(key="7310/1", anchor=anchor)])
        now = time.time()
        grant = self.desk.grants.issue("bromigos", "8700", "1", anchor, now + 3600, now)
        account_token = "sk-ant-oat01-" + "z" * 40
        with tempfile.TemporaryDirectory() as tmp:
            cli = os.path.join(tmp, "claude")
            messages = [
                {"type": "system", "subtype": "init", "model": "stand-in"},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "Running the tests."},
                                                              {"type": "tool_use", "id": "u1", "name": "Bash",
                                                               "input": {"command": f"GH_TOKEN={GITHUB} pytest -q"}}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "u1",
                                                          "content": f"3 passed\nAuthorization: Bearer {account_token}"}]}},
                {"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "result": "done"},
            ]
            with open(cli, "w") as handle:
                handle.write(f"#!{sys.executable}\nimport sys, time\nsys.stdin.read()\n")
                for message in messages:
                    handle.write(f"print({json.dumps(json.dumps(message))}, flush=True)\ntime.sleep(0.2)\n")
            os.chmod(cli, 0o755)
            sender = engine.Sender({"grant": grant, "url": self.broker_url})
            maker = engine.Lines(tmp, exact=[account_token, grant])
            result = claude_cli.run_print(cli, "the prompt", token=account_token, workdir=tmp, home=os.path.join(tmp, "home"), max_turns=5,
                                          on_message=lambda m: [sender.add(item) for item in maker.of(m)])
            counts = sender.close("The ghost's part of this run is over.")
        self.assertTrue(result["ok"], result)
        self.assertEqual(counts["kept"], 6, counts)
        session = ids.session_id(TENANT, anchor)
        page = self.get(f"/v1/t/bromigos/sessions/{session}/transcript", token=KEYS.token(sub=MEMBER))[1]
        kinds = [item["kind"] for item in page["lines"]]
        self.assertEqual(kinds, ["system", "say", "run", "output", "system", "system"])
        text = json.dumps(page)
        self.assertNotIn(GITHUB, text)
        self.assertNotIn(account_token, text)
        self.assertNotIn(grant, text)
        self.assertEqual(page["lines"][2]["text"], "GH_TOKEN=[REDACTED_GITHUB_TOKEN] pytest -q")
        self.assertFalse(page["state"]["live"], "the run said it ended")
        self.assertEqual({item["run"] for item in page["lines"]}, {"8700.1"})


if __name__ == "__main__":
    unittest.main()
