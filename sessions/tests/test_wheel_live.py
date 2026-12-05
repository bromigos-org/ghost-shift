"""The wheel end to end over real sockets (docs/sessions.md, "The wheel"):
a person's screen on the store's people's port, the store's writers' port,
the account broker's real grant listener and relay, and in the "sandbox" the
engine's own order supervisor, wheel and hold hook, with a real shell on a
real pseudo-terminal in a git checkout. Only the model is missing (CI has
none): the ghost is the hold hook itself, waiting at its next tool call.

And what matters most: a store that restarts, or a broker that goes away,
in the middle of a wheel gives the wheel back and never leaves the ghost
held.

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import base64
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import sessions as S  # noqa: E402
import wheels  # noqa: E402
from agentlib import claude_cli, orders  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from agentlib import wheel as wheel_mod  # noqa: E402
from test_requests import RequestCase  # noqa: E402
from test_sessions import KEYS, MEMBER, OWNER, fleet_event  # noqa: E402

TENANT = ids.tenant_id("bromigos")
WHEEL_ON = {"terminal": {"state": "available", "say": "Take the wheel.", "open": None},
            "control": {"state": "available", "say": "Stop, pause, resume.", "open": None}}
EVERYTHING = ("openid", "lab:read", "ghosts:answer", "ghosts:send", "ghosts:share")
ACCOUNT_TOKEN = "sk-ant-oat01-" + "k" * 40
PASTED = "ghp_" + "P" * 36
HOOK = os.path.join(ROOT, "scripts", "ghosts_hold_hook.py")


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@example.invalid"})


def until(check, seconds=20.0, what="it"):
    deadline = time.time() + seconds
    while time.time() < deadline:
        found = check()
        if found:
            return found
        time.sleep(0.05)
    raise AssertionError(f"waited {seconds} s for {what}")


class Screen:
    """A person's screen: the people's port over a real socket."""

    def __init__(self, port: int, sub: str):
        self.port, self.sub = port, sub
        self.frames: list = []
        self.events: list = []
        self.done = threading.Event()

    def headers(self):
        return {"Authorization": f"Bearer {KEYS.token(sub=self.sub, scp=EVERYTHING, exp_in=600)}", "Content-Type": "application/json"}

    def call(self, method, path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=json.dumps(body).encode() if body is not None else None,
                                         method=method, headers=self.headers())
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.loads(error.read())

    def watch(self, path):
        def follow():
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
            conn.request("GET", path, headers=self.headers())
            response = conn.getresponse()
            name = None
            while True:
                line = response.fp.readline()
                if not line:
                    break
                line = line.decode().rstrip("\n")
                if line.startswith("event: "):
                    name = line[7:]
                elif line.startswith("data: "):
                    data = json.loads(line[6:])
                    self.events.append((name, data))
                    if name == "frame":
                        self.frames.append(base64.b64decode(data["data"]))
                    if name == "end":
                        break
            self.done.set()
            conn.close()

        threading.Thread(target=follow, daemon=True).start()

    def seen(self) -> bytes:
        return b"".join(list(self.frames))


class Live(RequestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sys.path.insert(0, os.path.join(ROOT, "broker"))
        import broker  # noqa: E402
        cls.broker = broker
        cls.servers = []
        writer = S.Server(("127.0.0.1", 0), cls.writer, **S.WRITER_LIMITS)
        people = S.Server(("127.0.0.1", 0), cls.reader, **S.READER_LIMITS)
        for server in (writer, people):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            cls.servers.append(server)
        cls.people_port = people.server_address[1]
        config = broker.SessionsConfig("http://127.0.0.1:1", os.path.join(cls.dir.name, "writer_broker_ghosts"), 3600, {"bromigos": ("author",)},
                                       ("bromigos",), ("bromigos",))
        cls.desk = broker.SessionDesk(config, f"http://127.0.0.1:{writer.server_address[1]}/v1/append")
        cls.start_broker()

    @classmethod
    def start_broker(cls, port=0):
        broker = cls.broker
        session_port = broker.SessionPort(desk=cls.desk, log=lambda **f: None)
        media = type("Media", (), {"log": staticmethod(lambda **f: None), "body_limit": staticmethod(lambda m, t: 1024),
                                   "handle": staticmethod(lambda *a, **k: (404, {"error": "not_found"}))})()
        server = broker.Server(("127.0.0.1", port), broker.GrantPort(media, session_port), **broker.MEDIA_LIMITS)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.broker_server = server
        cls.broker_url = f"http://127.0.0.1:{server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        for server in cls.servers + [cls.broker_server]:
            server.shutdown()
            server.server_close()
        super().tearDownClass()

    def sandbox(self, n):
        """A run of GS-n's ghost: its grant, checkout, supervisor and wheel."""
        anchor = f"github:42#{n}"
        event = fleet_event(key=f"{n}/1", anchor=anchor)
        event["session"]["capabilities"] = WHEEL_ON
        self.assertEqual(self.post([event])[1]["receipts"][0]["status"], "appended")
        session = ids.session_id(TENANT, anchor)
        now = time.time()
        grant = self.desk.grants.issue("bromigos", str(n), "1", anchor, now + 3600, now)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        checkout, grant_dir, home = (os.path.join(tmp.name, part) for part in ("checkout", "grant", "home"))
        for path in (checkout, grant_dir, home):
            os.makedirs(path)
        git("init", "-q", "-b", "main", cwd=checkout)
        with open(os.path.join(checkout, "app.py"), "w") as handle:
            handle.write("print('hi')\n")
        git("add", "app.py", cwd=checkout)
        git("commit", "-q", "-m", "start", cwd=checkout)
        grant_file = os.path.join(grant_dir, "grant.json")
        with open(grant_file, "w") as handle:
            json.dump({"grant": grant, "url": self.broker_url}, handle)
        grant_doc = {"grant": grant, "url": self.broker_url}
        supervisor = orders.Supervisor(grant_doc, grant_dir, tmp.name, now + 3000)
        env = claude_cli.tools_env(home, {"AGENT_OUT": tmp.name})
        supervisor.wheel = wheel_mod.Wheel(grant_doc, grant_dir, checkout, {**env, "CLAUDE_CODE_OAUTH_TOKEN": ACCOUNT_TOKEN}, now + 3000,
                                           exact=[ACCOUNT_TOKEN, grant], shell=["/bin/sh", "-i"], alive=supervisor.alive,
                                           on_finish=lambda s: supervisor.finish_by_person(s.holder))
        supervisor.start()
        self.addCleanup(supervisor.close)
        # The run's orders poll says it can hand over its terminal.
        until(lambda: self.store.wheels.ready_run(TENANT, session), what="the run's orders poll")
        return session, supervisor, grant_file, checkout

    def take(self, session, screen):
        status, taken = screen.call("POST", f"/v1/t/bromigos/sessions/{session}/wheel",
                                    {"schema": 1, "key": os.urandom(16).hex(), "device": {"id": "desk", "surface": "desktop"}, "cols": 80, "rows": 24})
        self.assertEqual(status, 202, taken)
        return taken

    def ghost_at_its_next_tool_call(self, grant_file, wheel):
        """The ghost reaches its next tool call: its PreToolUse hook runs."""
        until(lambda: os.path.exists(wheel.hold_path), what="the wheel's hold")
        hook = subprocess.Popen([sys.executable, HOOK, grant_file], stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        hook.stdin.write(json.dumps({"tool_name": "Bash", "tool_input": {"command": "pytest"}}))
        hook.stdin.close()
        self.addCleanup(lambda: hook.poll() is None and hook.kill())
        return hook

    def type_(self, screen, session, epoch, seq, text=None, resize=None):
        body = {"schema": 1, "epoch": epoch, "seq": seq, **({"data": base64.b64encode(text.encode()).decode()} if text is not None else {"resize": resize})}
        status, answer = screen.call("POST", f"/v1/t/bromigos/sessions/{session}/wheel/in", body)
        self.assertEqual(status, 200, answer)

    def lease(self, session, epoch):
        conn = self.connect()
        try:
            with conn.transaction():
                S.as_tenant(conn, TENANT)
                return conn.execute("SELECT state, reason, mode, changes, input_frames FROM control_lease WHERE tenant_id = %s AND session_id = %s "
                                    "AND epoch = %s", (TENANT, session, epoch)).fetchone()
        finally:
            conn.close()

    def test_a_person_takes_the_wheel_types_watches_and_hands_it_back(self):
        session, supervisor, grant_file, checkout = self.sandbox(6201)
        owner, member = Screen(self.people_port, OWNER), Screen(self.people_port, MEMBER)
        taken = self.take(session, owner)
        self.assertIn("with the ghost's reach and nothing more", taken["line"])
        hook = self.ghost_at_its_next_tool_call(grant_file, supervisor.wheel)
        until(lambda: owner.call("GET", f"/v1/t/bromigos/sessions/{session}/wheel")[1]["state"] == "held", what="the terminal to open")
        epoch = taken["epoch"]
        owner.watch(f"/v1/t/bromigos/sessions/{session}/wheel/out")
        member.watch(f"/v1/t/bromigos/sessions/{session}/wheel/out")
        self.type_(owner, session, epoch, 1, "echo hello-$((6*7))\n")
        until(lambda: b"hello-42" in owner.seen(), what="the command's output on the holder's screen")
        self.type_(owner, session, epoch, 2, resize={"cols": 100, "rows": 40})
        self.type_(owner, session, epoch, 3, "stty size\n")
        until(lambda: b"40 100" in owner.seen(), what="the resize")
        self.type_(owner, session, epoch, 4, f"echo {PASTED}; echo {ACCOUNT_TOKEN}\n")
        until(lambda: owner.seen().count(PASTED.encode()) >= 2, what="the pasted secret on the holder's screen")
        until(lambda: b"[REDACTED_GITHUB_TOKEN]" in member.seen(), what="the scrubbed copy on a watcher's screen")
        self.assertNotIn(PASTED.encode(), member.seen(), "a watcher never sees what the holder pasted")
        self.assertNotIn(ACCOUNT_TOKEN.encode(), owner.seen(), "the account's token never leaves the sandbox, even for the holder")
        self.type_(owner, session, epoch, 5, "echo made > made.txt; echo token-count-$(env | grep -c CLAUDE_CODE_OAUTH_TOKEN)\n")
        until(lambda: b"token-count-" in owner.seen().replace(b"token-count-$", b""), what="the environment check")
        self.assertIn(b"token-count-0", owner.seen(), "the terminal's environment has no account token")
        view = owner.call("GET", f"/v1/t/bromigos/sessions/{session}/wheel")[1]
        self.assertEqual(len(view["watchers"]), 1, "the holder is told who is watching")
        status, back = owner.call("POST", f"/v1/t/bromigos/sessions/{session}/wheel/handback",
                                  {"schema": 1, "epoch": epoch, "mode": "ghost", "note": "Added made.txt."})
        self.assertEqual(status, 202, back)
        self.assertEqual(hook.wait(20), 2, "the ghost goes on, and its next tool call is replaced by the note")
        note = hook.stderr.read()
        hook.stderr.close()
        self.assertIn("had the wheel of this work", note)
        self.assertIn("made.txt", note)
        self.assertIn("They left a note: Added made.txt.", note)
        self.assertIn("Keep their changes unless they break the ticket's acceptance", note)
        until(lambda: self.lease(session, epoch)[0] == "returned", what="the lease to end")
        row = self.lease(session, epoch)
        self.assertEqual(row[:3], ("returned", "handback", "ghost"))
        self.assertIn("made.txt", row[3])
        self.assertEqual(row[4], 4, "counts only: four frames of keys")
        until(lambda: owner.done.is_set() and member.done.is_set(), what="the streams to end")
        self.assertIsNotNone(supervisor.wheel.sessions[0].process.poll(), "the terminal does not outlive the wheel")
        self.assertFalse(os.path.exists(supervisor.wheel.hold_path))
        transcript = json.dumps(owner.call("GET", f"/v1/t/bromigos/sessions/{session}/transcript")[1])
        self.assertNotIn(PASTED, transcript)
        self.assertNotIn(ACCOUNT_TOKEN, transcript)
        self.assertIn("hello-42", transcript)

    def test_a_store_restart_mid_wheel_lets_the_ghost_go(self):
        session, supervisor, grant_file, _checkout = self.sandbox(6202)
        owner = Screen(self.people_port, OWNER)
        taken = self.take(session, owner)
        hook = self.ghost_at_its_next_tool_call(grant_file, supervisor.wheel)
        until(lambda: owner.call("GET", f"/v1/t/bromigos/sessions/{session}/wheel")[1]["state"] == "held", what="the terminal to open")
        before = self.store.wheels
        try:
            self.store.wheels = wheels.Wheels()                   # the new store's memory: no terminals
            self.assertGreaterEqual(self.store.expire_all_wheels(), 1)
            self.assertEqual(hook.wait(40), 2, "the ghost is let go")
            self.assertIn("had the wheel of this work", hook.stderr.read())
            hook.stderr.close()
            self.assertEqual(self.lease(session, taken["epoch"])[:2], ("expired", "store_restart"))
            until(lambda: supervisor.wheel.current is None, what="the sandbox to close the terminal")
            self.assertIsNotNone(supervisor.wheel.sessions[0].process.poll(), "no terminal outlives the wheel")
            self.assertEqual(supervisor.wheel.sessions[0].reason, "store_ended")
        finally:
            self.store.wheels = before

    def test_a_broker_that_goes_away_mid_wheel_lets_the_ghost_go(self):
        session, supervisor, grant_file, _checkout = self.sandbox(6203)
        owner = Screen(self.people_port, OWNER)
        taken = self.take(session, owner)
        hook = self.ghost_at_its_next_tool_call(grant_file, supervisor.wheel)
        until(lambda: owner.call("GET", f"/v1/t/bromigos/sessions/{session}/wheel")[1]["state"] == "held", what="the terminal to open")
        port = self.broker_server.server_address[1]
        with mock.patch.object(wheel_mod, "LOST_SECONDS", 3):
            self.broker_server.shutdown()
            self.broker_server.server_close()
            try:
                self.assertEqual(hook.wait(40), 2, "no word from the store through the broker: the ghost is let go")
                hook.stderr.close()
                self.assertEqual(supervisor.wheel.sessions[0].reason, "connection_lost")
                # And the store, hearing nothing from the run, gives the wheel back too.
                wheel = self.store.wheels.get(TENANT, session)
                wheel.last_run -= wheels.RUN_GONE_SECONDS + 1
                self.assertIn((session, "run_gone"), wheels.Reaper(self.store).tick())
                self.assertEqual(self.lease(session, taken["epoch"])[:2], ("expired", "run_gone"))
            finally:
                self.start_broker(port)


if __name__ == "__main__":
    unittest.main()
