"""One company's lead asks another's, the whole way (docs/lead-questions.md,
"Proof before it is on"): the store's two listeners on a real Postgres and two
real lead processes (lead/lead.py), one a company, each with its own token.
Stand-ins: the models, and the broker with each company's status feed."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import test_lead_questions as P  # (first: it puts the store and agentlib on the path)
import test_sessions as T

S, A, B = P.S, P.A, P.B
LEAD = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "lead")
# The lead as its image starts it, but its passes come within a second.
START = ("import sys; sys.path.insert(0, sys.argv.pop()); import factasking, scheduling, lead; "
         "factasking.START_SECONDS = factasking.PASS_SECONDS = scheduling.POLL_SECONDS = 0.5; sys.exit(lead.main())")
COMMITS = {A: "a1" * 20, B: "b2" * 20}
NAMES = {A: "Bromigos", B: "Partner"}
NOTHING = "Noted, nothing to start."


class StandIn:
    """One company's models and broker: what each was asked, and the answers a lead gets."""

    def __init__(self, company: str):
        self.company, self.prompts, self.started = company, [], []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def handle_one(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                status, kind, answer = outer.answer(self.command, self.path.split("?")[0], body)
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            do_GET = do_POST = handle_one

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def answer(self, method, path, body):
        reading = json.dumps({"intent": "question", "kind": "fix", "repo": None, "title": "A question", "paths": [], "size": 0, "quote": "", "done": ""})
        if path == "/v1/chat/completions":
            self.prompts.append(body)
            text = json.dumps({"facts": [f for f in ("engine", "fleet", "flow") if f in body.split("QUESTION", 2)[-1].lower()]}) if "which facts would answer it" in body else reading
            return 200, "application/json", json.dumps({"model": "hive", "choices": [{"message": {"content": text}, "finish_reason": "stop"}]}).encode()
        if path == "/v1/responses":
            self.prompts.append(body)
            done = {"type": "response.completed", "response": {"status": "completed", "model": json.loads(body)["model"], "output": [{"type": "message", "content": [{"type": "output_text", "text": reading}]}]}}
            return 200, "text/event-stream", b"event: response.completed\ndata: " + json.dumps(done).encode() + b"\n\ndata: [DONE]\n\n"
        if path == "/v1/lead/feed":
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            counts = {"started": 3, "merged": 2, "stuck": 0, "blocked": 1}
            feed = {"schema": 1, "generated_at": now, "repos": ["app"], "engine": {"commit": COMMITS[self.company], "taken_at": now}, "enabled": True, "driver": "event",
                    "timezone": "America/Los_Angeles", "counts": {"today": counts, "seven_days": counts}}
            return 200, "application/json", json.dumps({"schema": 1, "feeds": [{"business": self.company, "received_at": now, "feed": feed}]}).encode()
        if path == "/v1/lead/results":
            return 200, "application/json", b'{"schema":1,"results":[],"next":0}'
        if method == "POST":
            self.started.append((path, body))
        return 404, "application/json", b"{}"


@unittest.skipUnless(T.DSN, "SESSIONS_TEST_DSN is not set")
class TwoLeads(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        with mock.patch.object(T, "config", P.pair_config):
            super().setUpClass()
        cls.ports, cls.servers = {}, []
        for name, app, limits in (("writer", cls.writer, S.WRITER_LIMITS), ("reader", cls.reader, S.READER_LIMITS)):
            server = S.Server(("127.0.0.1", 0), app, **limits)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            cls.servers.append(server)
            cls.ports[name] = server.server_address[1]
        cls.stands, cls.leads, cls.folders = {A: StandIn(A), B: StandIn(B)}, {}, {}
        for company, other in ((A, B), (B, A)):
            cls.start_lead(company, {other: NAMES[other]})

    @classmethod
    def start_lead(cls, company, asks):
        folder = cls.folders[company] = tempfile.TemporaryDirectory()
        at = lambda name: os.path.join(folder.name, name)          # noqa: E731
        for name in ("intake", "broker", "gateway"):
            with open(at(name), "w") as handle:
                handle.write(f"{name}-token-" + "x" * 40 + "\n")
        url = cls.stands[company].url
        settings = {"business": company, "broker_url": url, "gateway_url": url, "local_model": "hive", "frontier_models": ["gpt-6.2-sol"], "max_changed_lines": 400,
                    "intake_token_file": at("intake"), "broker_token_file": at("broker"), "gateway_key_file": at("gateway"), "log_path": at("lead.log"),
                    "model_seconds": 10, "answer_seconds": 5, "sessions_url": f"http://127.0.0.1:{cls.ports['writer']}",
                    "sessions_token_file": os.path.join(cls.dir.name, P.LEADS[company]), "lead_questions": asks}
        with open(at("config.json"), "w") as handle:
            json.dump(settings, handle)
        with T.socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        with open(at("out"), "w") as out:
            cls.leads[company] = subprocess.Popen([sys.executable, "-B", "-c", START, LEAD], stdout=out, stderr=subprocess.STDOUT,
                                                  env={"PATH": os.environ.get("PATH", ""), "LEAD_CONFIG": at("config.json"), "LEAD_BIND": "127.0.0.1", "LEAD_PORT": str(port), "TZ": "UTC"})

    @classmethod
    def tearDownClass(cls):
        for lead in cls.leads.values():
            lead.send_signal(signal.SIGTERM)
        for lead in cls.leads.values():
            try:
                lead.wait(20)
            except subprocess.TimeoutExpired:
                lead.kill()
                lead.wait()
        for server in cls.servers + [stand.server for stand in cls.stands.values()]:
            server.shutdown()
            server.server_close()
        for folder in cls.folders.values():
            folder.cleanup()
        super().tearDownClass()

    # --- what a person does, over the people's port ---

    def call(self, company, method, path, body=None, sub=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.ports['reader']}/v1/t/{company}/{path}", method=method, data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Authorization": f"Bearer {P.KEYS.token(sub=sub or P.OWNERS[company], scp=P.ANSWER)}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.loads(error.read())

    def say(self, company, text) -> str:
        status, answer = self.call(company, "POST", "direction", {"schema": 1, "key": os.urandom(16).hex(), "text": text, "voice": False, "device": {"id": "desk", "surface": "desktop"}})
        self.assertEqual(status, 202, answer)
        return answer["direction_id"]

    def out(self, company) -> str:
        """What that company's lead printed: its log."""
        with open(os.path.join(self.folders[company].name, "out")) as handle:
            return handle.read()

    def told(self, company, direction, state="answered", seconds=40) -> str:
        """The line on that owner's screen once the message is in `state`."""
        until, row = time.monotonic() + seconds, None
        while time.monotonic() < until:
            row = self.rows(company, "SELECT state, line FROM direction WHERE id = %s", (direction,))[0]
            if row[0] == state:
                return row[1]
            time.sleep(0.1)
        self.fail(f"{direction} is {row}, not {state}: {self.out(company)[-3000:]}")

    def ask(self, company, text):
        return self.told(company, self.say(company, text))

    def allow(self, company, other, facts, was):
        status, answer = self.call(company, "PUT", "lead-questions", {"schema": 1, "company": other, "facts": facts, "was": was})
        self.assertEqual(status, 200, answer)

    def rows(self, company, query, values=()):
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants[company].id)
            return conn.execute(query, values).fetchall()

    def everything(self, company) -> str:
        """Every row of every table that this company can read, as text."""
        tables = [row[0] for row in self.rows(company, "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind = 'r' "
                                                       "AND c.relrowsecurity AND has_table_privilege(c.oid, 'SELECT')")]
        self.assertIn("lead_question", tables)
        return "\n".join(str(row[0]) for table in tables for row in self.rows(company, f"SELECT to_jsonb(t) FROM {table} t"))

    def sheets(self):
        until = time.monotonic() + 40
        while time.monotonic() < until:
            held = {company: self.rows(company, "SELECT facts FROM lead_facts") for company in (A, B)}
            if all(held.values()):
                return held
            time.sleep(0.1)
        self.fail("a lead did not keep its sheet: " + self.out(A)[-1500:] + self.out(B)[-1500:])

    def test_two_leads_and_their_owners(self):
        for company, held in self.sheets().items():
            self.assertEqual(held[0][0]["engine"]["commit"], COMMITS[company], "each lead keeps its own company's sheet")

        # Both ways: nothing without that company's owner, then what the owner chose and no more, then taken back.
        for company, other in ((A, B), (B, A)):
            with self.subTest(company=company):
                them, us = NAMES[other], company
                before = self.rows(other, "SELECT count(*) FROM lead_question WHERE side = 'in'")
                self.assertEqual(self.ask(company, f"Which engine does {them} run? marker-{us}"),
                                 f"I can't tell: {them} does not let us ask for that. One of its owners can, signed in, with `bromigos ghosts facts allow {us} engine`.")
                self.assertEqual(self.rows(other, "SELECT count(*) FROM lead_question WHERE side = 'in'"), before, "nothing in the space of a company that did not allow it")
                self.allow(other, company, ["engine"], [])
                self.assertIn(f"{them} runs the engine at `{COMMITS[other][:8]}`", self.ask(company, f"Which engine does {them} run? marker-{us}"))
                self.assertIn(f"facts allow {us} fleet`", self.ask(company, f"Is the fleet of {them} on? marker-{us}"), "a fact that owner did not choose")
                self.allow(other, company, [], ["engine"])
                self.assertIn("does not let us ask", self.ask(company, f"Which engine does {them} run? marker-{us}"))

        # No words cross: the other company's space, its lead and its models have neither the question nor who asked it.
        for company, other in ((A, B), (B, A)):
            theirs = self.everything(other) + self.out(other) + "\n".join(self.stands[other].prompts)
            self.assertIn(f"marker-{other}", theirs, "its own words are there")
            self.assertNotIn(f"marker-{company}", theirs)
            asked = self.rows(company, "SELECT ask_key, origin_ref FROM lead_question WHERE side = 'out'")
            self.assertEqual(len(asked), 4)
            for private in [value for row in asked for value in row]:
                self.assertNotIn(private, theirs)
            # The values: in the asking owner's reply and record alone. No prompt and no log of its lead has them, and nothing was started.
            ours = self.out(company)
            self.assertIn('"lead_question"', ours, "it logs that a question was asked")
            self.assertNotIn(COMMITS[other][:8], ours + "\n".join(self.stands[company].prompts))
            self.assertEqual([path for path, _body in self.stands[company].started if path == "/v1/lead/requests"], [])

        self.the_days_answers()
        self.one_that_hangs()

    def the_days_answers(self):
        """20 answers a day from one company to another, said to the owner as it is."""
        self.allow(B, A, ["engine"], [])
        given = self.rows(B, "SELECT count(*) FROM lead_question WHERE side = 'in'")[0][0]
        token = {"authorization": f"Bearer {self.tokens[P.LEADS[A]]}", "session-tenant": A}
        direction = self.rows(A, "SELECT id FROM direction LIMIT 1")[0][0]
        for _ in range(P.Q.A_DAY - given):
            body = {"schema": 1, "key": os.urandom(16).hex(), "to": B, "facts": ["engine"], "origin": {"kind": "owner", "direction": direction}}
            self.assertEqual(self.writer.handle("POST", "/v1/leads/questions", token, "192.0.2.1", json.dumps(body).encode())[0], 200)
        self.assertEqual(self.ask(A, "Which engine does Partner run?"), "I can't ask Partner again today: I asked as often as I may in a day. Ask me again tomorrow.")
        self.assertEqual(self.rows(B, "SELECT count(*) FROM lead_question WHERE side = 'in'")[0][0], P.Q.A_DAY)

    def one_that_hangs(self):
        """A question that gets no answer holds nothing up: its owner has today's reply, and the next message gets its own."""
        held, reached = threading.Event(), threading.Event()
        self.addCleanup(held.set)

        def hang(*_args):
            reached.set()
            held.wait(60)
            return 503, {"error": {"code": "busy"}}
        with mock.patch.object(self.store, "lead_question", hang):
            first = self.say(A, "Which engine does Partner run?")
            self.assertEqual(self.told(A, first, "read"), NOTHING)
            self.assertTrue(reached.wait(20))
            self.assertEqual(self.ask(A, "How is the weather?"), NOTHING, "the message after it")
            self.assertEqual(self.rows(A, "SELECT state FROM direction WHERE id = %s", (first,))[0][0], "read", "and the first is still being asked")
            held.set()
            self.assertEqual(self.told(A, first), NOTHING, "it ends as today, with nothing made up")


if __name__ == "__main__":
    unittest.main()
