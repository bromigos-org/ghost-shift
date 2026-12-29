"""The always-on desk (docs/desk-always-on.md): the supervisor's parts and
probes (desk/supervise.py), the lease and its renewals, a call taken from the
broker's offer against a stand-in broker, the drain that never cuts a call,
and the workflow's `run` handing its call to the same code."""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))

from agentlib import desk as desklib, transcript  # noqa: E402
import deskd  # noqa: E402
import ghosts_mcp  # noqa: E402
import supervise  # noqa: E402

GRANT = "g" * 43
CALL_GRANT = "c" * 43
MEDIA_GRANT = "m" * 43


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


# ------------------------------------------------------------------ the supervisor

class Supervisor(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.lines = []
        self.healthy = {"display": True, "chrome": True, "sound": True}
        self.restarted = []
        self.parts = [supervise.Part(name, (lambda n=name: self.healthy[n]), (lambda n=name: self.restarted.append(n)),
                                     every=15, misses=2 if name == "chrome" else 1, after=("chrome",) if name == "display" else ())
                      for name in ("display", "chrome", "sound")]
        self.sup = supervise.Supervisor(self.parts, log=self.lines.append, clock=self.clock)

    def test_a_failed_part_is_restarted_alone(self):
        self.assertEqual(self.sup.round(), {"display": "ok", "chrome": "ok", "sound": "ok"})
        self.healthy["sound"] = False
        self.clock.now += 15
        self.assertEqual(self.sup.round(), {"display": "ok", "chrome": "ok", "sound": "restarted"})
        self.assertEqual(self.restarted, ["sound"], "nothing else was touched")
        self.assertEqual(self.sup.status()["restarts"], {"display": 0, "chrome": 0, "sound": 1})
        self.assertEqual(len(self.lines), 1)
        self.assertIn("sound did not answer its probe; restarted it alone", self.lines[0])

    def test_a_part_with_misses_waits_for_them(self):
        self.healthy["chrome"] = False
        self.assertEqual(self.sup.check("chrome"), "missed")
        self.assertEqual(self.restarted, [])
        self.assertEqual(self.sup.check("chrome"), "restarted")
        self.assertEqual(self.restarted, ["chrome"])

    def test_the_display_takes_what_runs_on_it(self):
        self.healthy["display"] = False
        self.assertEqual(self.sup.check("display"), "restarted")
        self.assertEqual(self.restarted, ["display"])
        self.assertEqual(self.sup.status()["restarts"], {"display": 1, "chrome": 1, "sound": 0})
        self.assertIn("(with chrome)", self.lines[0])

    def test_backoff_between_restarts_of_one_part(self):
        self.healthy["sound"] = False
        waits = []
        for _ in range(4):
            self.assertEqual(self.sup.check("sound"), "restarted")
            part = self.sup.parts["sound"]
            waits.append(part.not_before - self.clock.now)
            self.assertEqual(self.sup.check("sound"), "waiting", "not again within its backoff")
            self.clock.now = part.not_before
        self.assertEqual(waits, [1, 2, 4, 8])

    def test_five_failures_in_ten_minutes_is_degraded_and_no_longer_restarted(self):
        self.healthy["sound"] = False
        for _ in range(4):
            self.assertEqual(self.sup.check("sound"), "restarted")
            self.clock.now += 30
        self.assertEqual(self.sup.check("sound"), "degraded")
        self.assertEqual(self.restarted, ["sound"] * 4)
        self.assertEqual(self.sup.degraded(), ["sound"])
        self.assertEqual(self.sup.check("sound"), "degraded")
        status = self.sup.status()
        self.assertEqual(status["degraded"][0]["part"], "sound")
        self.assertIn("5 times in 10 minutes", status["degraded"][0]["why"])
        self.sup.ready = True
        self.assertFalse(status["ready"] or self.sup.status()["ready"], "a degraded desk is not ready")

    def test_failures_spread_over_more_than_ten_minutes_are_not_degraded(self):
        self.healthy["sound"] = False
        for _ in range(8):
            self.assertEqual(self.sup.check("sound"), "restarted")
            self.clock.now += 200
        self.assertEqual(self.sup.degraded(), [])

    def test_calm_resets_the_backoff(self):
        self.healthy["sound"] = False
        for _ in range(3):
            self.sup.check("sound")
            self.clock.now = self.sup.parts["sound"].not_before
        self.healthy["sound"] = True
        self.clock.now += supervise.CALM_SECONDS
        self.assertEqual(self.sup.check("sound"), "ok")
        self.assertEqual(self.sup.parts["sound"].backoff, 0)

    def test_a_restart_that_fails_and_a_probe_that_throws(self):
        def boom():
            raise RuntimeError("no display")
        part = supervise.Part("x", lambda: 1 / 0, boom)
        sup = supervise.Supervisor([part], log=self.lines.append, clock=self.clock)
        self.assertEqual(sup.check("x"), "restart_failed")
        self.assertIn("its restart failed (RuntimeError: no display)", self.lines[-1])

    def test_the_thread_runs_rounds_and_stops(self):
        self.healthy["sound"] = False
        sup = supervise.Supervisor(self.parts, log=self.lines.append)
        for part in self.parts:
            part.every = 0.05
        sup.start(tick=0.02)
        deadline = time.time() + 5
        while "sound" not in self.restarted and time.time() < deadline:
            time.sleep(0.02)
        sup.close()
        self.assertIn("sound", self.restarted)
        self.assertFalse(sup.thread.is_alive())


class Probes(unittest.TestCase):
    def test_a_still_picture_is_not_moving(self):
        moves = []
        self.assertFalse(supervise.picture_moves(lambda: b"same", moves.append, wait=lambda s: None))
        self.assertEqual(moves, [1, -1], "the pointer is moved back")
        shots = iter([b"one", b"two"])
        self.assertTrue(supervise.picture_moves(lambda: next(shots), moves.append, wait=lambda s: None))
        self.assertFalse(supervise.picture_moves(lambda: b"", moves.append, wait=lambda s: None), "no shot is a still picture")

    def test_a_web_server_that_answers_and_one_that_does_not(self):
        class Refuses(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_GET(self):
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Refuses)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.assertTrue(supervise.http_answers("127.0.0.1", server.server_address[1], "/websockify", 2, upgrade=True),
                        "a 401 to an upgrade without credentials says it answers")
        with socket.socket() as silent:
            silent.bind(("127.0.0.1", 0))
            silent.listen(4)
            started = time.time()
            self.assertFalse(supervise.http_answers("127.0.0.1", silent.getsockname()[1], "/", 0.5))
            self.assertLess(time.time() - started, 3)
        self.assertFalse(supervise.http_answers("127.0.0.1", free_port(), "/", 0.5))

    def test_chrome_answers_an_evaluate_or_not(self):
        def serve(answer: bool):
            listener = socket.socket()
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)

            def one():
                conn, _ = listener.accept()
                with conn:
                    data = b""
                    while b"\r\n\r\n" not in data:
                        data += conn.recv(4096)
                    key = [line.split(b": ", 1)[1] for line in data.split(b"\r\n") if line.lower().startswith(b"sec-websocket-key")][0]
                    accept = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
                    conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
                    conn.recv(4096)
                    if answer:
                        payload = b'{"id":7,"result":{"result":{"type":"number","value":2}}}'
                        conn.sendall(bytes([0x81, len(payload)]) + payload)
                    time.sleep(1.5)
                listener.close()
            threading.Thread(target=one, daemon=True).start()
            return listener.getsockname()[1]
        self.assertTrue(supervise.ws_evaluate(f"ws://127.0.0.1:{serve(True)}/devtools/page/1", "1+1", 3))
        started = time.time()
        self.assertFalse(supervise.ws_evaluate(f"ws://127.0.0.1:{serve(False)}/devtools/page/1", "1+1", 0.8), "a hung renderer")
        self.assertLess(time.time() - started, 3)
        self.assertFalse(supervise.ws_evaluate("ws://example.org:9222/devtools/page/1"), "this machine's Chrome only")

    def test_chrome_pids_reads_this_pods_process_table(self):
        proc = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, proc, True)
        for pid, argv in (("10", [b"/opt/google/chrome/chrome", b"--user-data-dir=/p"]), ("11", [b"/usr/bin/xterm"]),
                          ("12", [b"/opt/google/chrome/chrome", b"--user-data-dir=/other"]), ("self", [b"x"])):
            os.makedirs(os.path.join(proc, pid))
            with open(os.path.join(proc, pid, "cmdline"), "wb") as handle:
                handle.write(b"\0".join(argv) + b"\0")
        self.assertEqual(supervise.chrome_pids("/p", proc), [10])


class ServiceParts(unittest.TestCase):
    def desktop(self, screen):
        desktop = mock.Mock(screen=screen, width=10, height=10, env={})
        desktop.proc.side_effect = lambda name: mock.Mock(poll=lambda: None) if name in ("openbox", "xterm", "pulseaudio") else None
        return desktop

    def test_kasm_has_its_screen_part_and_x11vnc_keeps_its_own_watchdog(self):
        run = mock.Mock(return_value=mock.Mock(returncode=0, stdout=b"x"))
        kasm = [p.name for p in deskd.service_parts(self.desktop("kasm"), "http://127.0.0.1:8770/", run=run)]
        x11 = [p.name for p in deskd.service_parts(self.desktop("x11vnc"), "http://127.0.0.1:8770/", run=run)]
        self.assertEqual(kasm, ["display", "screen", "picture", "chrome", "window manager", "terminal", "sound"])
        self.assertEqual(x11, ["display", "picture", "chrome", "window manager", "terminal", "sound"])

    def test_a_still_picture_restarts_the_screen_then_the_display(self):
        desktop = self.desktop("x11vnc")
        run = mock.Mock(return_value=mock.Mock(returncode=0, stdout=b"still"))
        picture = {p.name: p for p in deskd.service_parts(desktop, "http://127.0.0.1:8770/", run=run)}["picture"]
        self.assertEqual(picture.misses, 3)
        self.assertEqual(picture.every, 60)
        with mock.patch.object(supervise, "picture_moves", return_value=False):
            self.assertFalse(picture.probe())
            picture.restart()
            desktop.restart_screen.assert_called_once()
            desktop.restart_display.assert_not_called()
            self.assertFalse(picture.probe())
            picture.restart()
            desktop.restart_display.assert_called_once()
        with mock.patch.object(supervise, "picture_moves", return_value=True):
            self.assertTrue(picture.probe())
        with mock.patch.object(supervise, "picture_moves", return_value=False):
            picture.restart()
        self.assertEqual(desktop.restart_screen.call_count, 2, "a moving picture starts the escalation over")


class ChromeRestart(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.profile = os.path.join(self.home, "profile")
        os.makedirs(self.profile)
        with open(os.path.join(self.profile, "Cookies"), "w") as handle:
            handle.write("the seat's sign-in")
        os.symlink("another-host-123", os.path.join(self.profile, "SingletonLock"))
        self.desktop = deskd.Desktop(self.home, 10, 10)
        self.desktop.chrome_url = "http://127.0.0.1:8770/"
        # A Chrome stand-in with a renderer child in its process group.
        self.chrome = self.desktop._start("chrome", [sys.executable, "-c",
                                                     "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)']); time.sleep(600)"])
        self.other = self.desktop._start("openbox", [sys.executable, "-c", "import time; time.sleep(600)"])
        self.addCleanup(self.kill_all)

    def kill_all(self):
        for _name, proc in self.desktop.procs:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, 9)
                except OSError:
                    pass
            proc.wait(5)

    def test_chrome_alone_on_the_same_profile(self):
        started = []
        with mock.patch.dict(os.environ, {"DESK_PROFILE": self.profile}), \
                mock.patch.object(deskd.Desktop, "start_chrome", lambda d, url: started.append(url) or deskd.clear_stale_profile_lock(self.profile)):
            self.desktop.restart_chrome(pids=lambda p: [])
        self.assertIsNotNone(self.chrome.poll(), "the old Chrome is gone")
        self.assertEqual(started, ["http://127.0.0.1:8770/"], "back on the board")
        self.assertIsNone(self.other.poll(), "the window manager is untouched")
        self.assertFalse(os.path.lexists(os.path.join(self.profile, "SingletonLock")), "the stale lock is cleared")
        with open(os.path.join(self.profile, "Cookies")) as handle:
            self.assertEqual(handle.read(), "the seat's sign-in", "the rest of the profile is kept")

    def test_a_chrome_still_on_the_profile_keeps_its_lock(self):
        started = []
        with mock.patch.dict(os.environ, {"DESK_PROFILE": self.profile}), mock.patch.object(deskd.Desktop, "start_chrome", lambda d, url: started.append(url)), \
                mock.patch.object(deskd.time, "sleep"):
            with self.assertRaises(RuntimeError) as caught:
                self.desktop.restart_chrome(pids=lambda p: [4242])
        self.assertIn("its lock is left alone", str(caught.exception))
        self.assertEqual(started, [])
        self.assertTrue(os.path.lexists(os.path.join(self.profile, "SingletonLock")))


# ------------------------------------------------------------------ the broker

class StandInBroker(http.server.BaseHTTPRequestHandler):
    """The broker's routes as the always-on desk uses them (docs/desk-always-on.md, "Credentials")."""
    seen: list = []
    offers: list = []
    renew_status = 200
    lease_status = 200
    finished: list = []
    profile: list = []
    call_answer: dict = {}

    def log_message(self, *_a):
        pass

    def _send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")

    def do_POST(self):
        body = self._body()
        auth = self.headers.get("Authorization", "")
        StandInBroker.seen.append(("POST", self.path, auth, body))
        if self.path == "/v1/desk/lease":
            if StandInBroker.lease_status != 200 or auth != "Bearer projected-token-abcdefghijklmnop":
                return self._send(403, {"error": "forbidden"})
            return self._send(200, {"grant": GRANT, "expires_at": int(time.time()) + 900})
        if self.path == "/v1/desk/renew":
            # As broker.py `desk_renew`: on the stand-by grant, with the pod's projected token, and the call's
            # grants (session?, media?) in the body; every successor in one answer.
            if StandInBroker.renew_status != 200:
                return self._send(StandInBroker.renew_status, {"error": "forbidden"})
            if body.get("token") != "projected-token-abcdefghijklmnop" or set(body) - {"schema", "token", "session", "media"}:
                return self._send(400, {"error": "bad_request"})
            old = auth.split(" ", 1)[1]
            if old in (CALL_GRANT, MEDIA_GRANT) or old.startswith(("c", "m")):
                return self._send(403, {"error": "forbidden"})
            answer = {"grant": old[:-1] + ("x" if old[-1] != "x" else "y"), "expires_at": int(time.time()) + 900}
            for name in ("session", "media"):
                if name in body:
                    answer[name] = {"grant": body[name][:-1] + ("x" if body[name][-1] != "x" else "y"), "expires_at": int(time.time()) + 900}
            return self._send(200, answer)
        if self.path == "/v1/desk/call":
            if auth != f"Bearer {GRANT}" or "error" in StandInBroker.call_answer:
                return self._send(403, {"error": "forbidden"})
            return self._send(200, StandInBroker.call_answer)
        if self.path == "/v1/session/desk/finished":
            StandInBroker.finished.append(body)
            return self._send(200, {"status": "started"})
        return self._send(200, {"status": "appended"})

    def do_GET(self):
        StandInBroker.seen.append(("GET", self.path, self.headers.get("Authorization", ""), None))
        if self.path == "/v1/desk/offer":
            return self._send(200, {"offer": StandInBroker.offers.pop(0) if StandInBroker.offers else None})
        if self.path.startswith("/v1/session/inbox"):
            return self._send(200, {"resolutions": [], "next": 1, "notes": []})
        if self.path == "/v1/session/desk/stop":
            return self._send(200, {"stop": False})
        if self.path == "/v1/desk/profile" and StandInBroker.profile:
            return self._send(*StandInBroker.profile.pop(0))
        return self._send(404, {})


class BrokerCase(unittest.TestCase):
    def setUp(self):
        StandInBroker.seen, StandInBroker.offers, StandInBroker.finished = [], [], []
        StandInBroker.renew_status, StandInBroker.lease_status = 200, 200
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StandInBroker)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.token_file = os.path.join(self.home, "token")
        with open(self.token_file, "w") as handle:
            handle.write("projected-token-abcdefghijklmnop\n")
        StandInBroker.call_answer = {"session": {"grant": CALL_GRANT, "url": self.url, "expires_at": int(time.time()) + 900, "anchor": "github:1#2"},
                                     "media": {"grant": MEDIA_GRANT, "url": self.url, "expires_at": int(time.time()) + 900},
                                     "token": "sk-ant-oat01-" + "t" * 40, "gateway_key": "sk-gateway-key",
                                     "run": "912345678901234", "attempt": 3,
                                     "call": {"date": "2026-12-09", "business": "example", "meet": "https://meet.google.com/abc-defg-hij",
                                              "repo": "example/control", "issue": 12, "url": "https://github.example/i/12"},
                                     "records": [{"date": "2026-12-02", "text": "Last call's notes"}]}


class Lease(BrokerCase):
    def test_a_lease_with_the_pods_token_and_renewals(self):
        clock = Clock(time.time())
        lease = deskd.Lease(self.url, self.token_file, clock=clock)
        self.assertTrue(lease.keep())
        self.assertEqual(lease.grant["grant"], GRANT)
        self.assertEqual(StandInBroker.seen[-1][:3], ("POST", "/v1/desk/lease", "Bearer projected-token-abcdefghijklmnop"))
        self.assertTrue(lease.keep())
        self.assertEqual(len(StandInBroker.seen), 1, "not renewed before five minutes")
        clock.now += deskd.GRANT_RENEW_SECONDS
        self.assertTrue(lease.keep())
        self.assertEqual(StandInBroker.seen[-1][1], "/v1/desk/renew")
        self.assertNotEqual(lease.grant["grant"], GRANT, "the successor replaced it")
        # A renewal the broker refuses: a fresh lease (a fresh review of the pod's token).
        StandInBroker.renew_status = 403
        clock.now += deskd.GRANT_RENEW_SECONDS
        self.assertTrue(lease.keep())
        self.assertEqual([s[1] for s in StandInBroker.seen[-2:]], ["/v1/desk/renew", "/v1/desk/lease"])
        self.assertEqual(lease.grant["grant"], GRANT)

    def test_no_token_or_a_refusal_is_no_lease(self):
        self.assertFalse(deskd.Lease(self.url, os.path.join(self.home, "none")).keep())
        StandInBroker.lease_status = 403
        lease = deskd.Lease(self.url, self.token_file)
        self.assertFalse(lease.keep())
        self.assertIsNone(lease.grant)
        self.assertIn("did not lease", lease.why)

    def test_a_renewal_carries_the_pods_token_and_the_calls_grants(self):
        lease = deskd.Lease(self.url, self.token_file)
        lease.keep()
        session = {"grant": CALL_GRANT, "url": self.url, "expires_at": 1}
        media = {"grant": MEDIA_GRANT, "url": self.url, "expires_at": 1}
        path = os.path.join(self.home, "session-grant.json")
        self.assertTrue(lease.renew({"session": (session, path), "media": (media, "")}))
        method, route, auth, body = StandInBroker.seen[-1]
        self.assertEqual((route, auth), ("/v1/desk/renew", f"Bearer {GRANT}"), "on the stand-by grant, never a call's own")
        self.assertEqual(body, {"schema": 1, "token": "projected-token-abcdefghijklmnop", "session": CALL_GRANT, "media": MEDIA_GRANT})
        self.assertNotEqual(lease.grant["grant"], GRANT)
        self.assertNotEqual(session["grant"], CALL_GRANT, "the call's grant replaced in place")
        self.assertNotEqual(media["grant"], MEDIA_GRANT)
        self.assertGreater(session["expires_at"], 1)
        with open(path) as handle:
            self.assertEqual(json.load(handle)["grant"], session["grant"], "and in its file, for the call's tools")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    def test_a_calls_grants_live_past_fifteen_minutes(self):
        """2026-12-16: each call grant was renewed on its own grant, which the broker refuses; the call ended at 15 minutes."""
        lease = deskd.Lease(self.url, self.token_file)
        lease.keep()
        session = {"grant": CALL_GRANT, "url": self.url, "expires_at": time.time() + 0.4}
        stop, lost = threading.Event(), threading.Event()
        with mock.patch.object(deskd, "GRANT_RENEW_SECONDS", 0.05):
            renewer = threading.Thread(target=deskd.keep_renewing, args=([(lease.grant, "")], stop, lost),
                                       kwargs={"every": 0.05, "retry": 0.05, "renew": lambda _g, _p: lease.renew({"session": (session, "")})})
            renewer.start()
            time.sleep(0.6)
            stop.set()
            renewer.join(5)
        self.assertFalse(lost.is_set())
        self.assertNotEqual(session["grant"], CALL_GRANT)
        self.assertTrue(all(s[2].startswith("Bearer g") for s in StandInBroker.seen if s[1] == "/v1/desk/renew"))

    def test_the_end_of_a_call_is_told(self):
        lease = deskd.Lease(self.url, self.token_file)
        self.assertFalse(lease.end(), "no lease, nothing to end")
        lease.keep()
        self.assertTrue(lease.end())
        self.assertEqual(StandInBroker.seen[-1][:3], ("POST", "/v1/desk/end", f"Bearer {GRANT}"))

    def test_a_sign_in_request_keeps_its_mode(self):
        lease = deskd.Lease(self.url, self.token_file)
        lease.keep()
        StandInBroker.offers = [{"request": "dsr_" + "b" * 24, "mode": "sign_in"},
                                {"join": "dsj_" + "a" * 24, "mode": "sign_in", "meet": "https://meet.google.com/abc-defg-hij"},
                                {"request": "dsr_" + "c" * 24, "mode": "anything"}]
        self.assertEqual(lease.offer(), {"request": "dsr_" + "b" * 24, "mode": "sign_in"})
        self.assertEqual(lease.offer(), {"join": "dsj_" + "a" * 24, "meet": "https://meet.google.com/abc-defg-hij"}, "a join is always a call")
        self.assertEqual(lease.offer(), {"request": "dsr_" + "c" * 24})

    def test_offers_are_read_strictly(self):
        lease = deskd.Lease(self.url, self.token_file)
        lease.keep()
        StandInBroker.offers = [{"join": "dsj_" + "a" * 24, "date": "2026-12-09", "meet": "https://meet.google.com/abc-defg-hij"},
                                {"join": "dsj_nope", "date": "2026-12-09"}, {"request": "dsr_" + "b" * 24, "meet": "https://evil.example/x"}]
        self.assertEqual(lease.offer(), {"join": "dsj_" + "a" * 24, "date": "2026-12-09", "meet": "https://meet.google.com/abc-defg-hij"})
        self.assertIsNone(lease.offer())
        self.assertEqual(lease.offer(), {"request": "dsr_" + "b" * 24}, "an address that is not Meet's is dropped")
        self.assertIsNone(lease.offer())
        self.assertEqual(StandInBroker.seen[-1][2], f"Bearer {GRANT}", "offers are asked on the stand-by grant")


class KeptProfile(BrokerCase):
    """docs/desk.md, "The profile's backup": the always-on desk asks for it before its first Chrome, with no call's grant."""

    def ask(self, *answers, **more):
        StandInBroker.profile = list(answers)
        stop = mock.Mock(is_set=lambda: False)
        return deskd.kept_profile(deskd.Lease(self.url, self.token_file), stop, **more), stop

    def test_on_the_stand_by_grant_and_asked_again_while_the_storage_is_away(self):
        (status, raw), stop = self.ask((502, {"error": "company storage did not answer"}), (200, {"the": "bundle"}))
        self.assertEqual((status, json.loads(raw)), (200, {"the": "bundle"}))
        self.assertEqual(stop.wait.call_count, 1)
        self.assertEqual([s[:3] for s in StandInBroker.seen[-2:]], [("GET", "/v1/desk/profile", f"Bearer {GRANT}")] * 2)

    def test_none_kept_is_not_the_same_as_a_broker_that_cannot_say(self):
        self.assertEqual(self.ask((404, {"error": "not found", "reason": "no_backup"}))[0][0], 404)
        self.assertEqual(self.ask()[0], (501, b""), "a broker from before the route")
        self.assertEqual(self.ask((503, {}))[0][0], 503)
        self.assertEqual(self.ask(*[(502, {})] * 3, seconds=0)[0], (502, b""), "the wait has an end")
        StandInBroker.lease_status = 403
        self.assertEqual(self.ask((200, {}), seconds=0)[0], (0, b""))

    def test_the_service_restores_before_chrome_and_holds_no_backup_after(self):
        """The order in `service`: the lease's read is there while the desktop comes up, and gone at stand-by."""
        with open(os.path.join(ROOT, "desk", "deskd.py"), encoding="utf-8") as handle:
            source = handle.read()
        body = source[source.index("def service(args)"):]
        up = body.index("desktop.up(board_url")
        self.assertLess(body.index("return kept_profile(lease, stop)"), up)
        self.assertLess(body.index("svc.begins(THE_WAIT_FOR_ITS_SIGN_IN)"), body.index("return kept_profile(lease, stop)"))
        self.assertLess(up, body.index("desktop.backup = None"))

    def test_status_says_what_the_desk_waits_for(self):
        svc = deskd.Service(deskd.Board(os.path.join(self.home, "shown"), deskd.Call(os.path.join(self.home, "standby"))))
        svc.begins(deskd.THE_WAIT_FOR_ITS_SIGN_IN)
        said = svc.status()
        self.assertEqual((said["ready"], said["busy"]["what"], said["busy"]["long"]), (False, deskd.THE_WAIT_FOR_ITS_SIGN_IN, False))
        svc.begins("")
        self.assertNotIn("busy", svc.status())

    def test_the_whole_wait_has_an_end_and_the_log_its_reason(self):
        """A question asked at the last moment gets ten seconds more, never the two minutes again."""
        clock, asked, said = Clock(), [], []

        class Away:
            grant, why = {"grant": GRANT}, ""

            def keep(self):
                clock.now += 20         # as long as a lease may take
                return True

            def call(self, _grant, _method, _path, timeout=0, max_bytes=0):
                asked.append(timeout)
                clock.now += timeout
                return 0, b""
        stop = mock.Mock(is_set=lambda: False, wait=lambda s: setattr(clock, "now", clock.now + s))
        began = clock.now
        with mock.patch.object(deskd, "log", said.append):
            self.assertEqual(deskd.kept_profile(Away(), stop, clock=clock), (0, b""))
        self.assertLessEqual(clock.now - began, deskd.RESTORE_WAIT_SECONDS + 30)
        self.assertEqual(asked, [100])
        self.assertIn("120 s went by (the broker did not answer)", said[-1])


class Renewing(unittest.TestCase):
    def test_a_grant_renewed_in_place_and_in_its_file(self):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        grant = {"grant": "a" * 43, "url": "http://127.0.0.1:1", "expires_at": 1}
        path = os.path.join(home, "grant.json")
        holder = grant
        ok = deskd.renew_grant(grant, path, call=lambda g, m, p, b, timeout: (200, json.dumps({"grant": "b" * 43, "expires_at": 99}).encode()))
        self.assertTrue(ok)
        self.assertEqual(holder["grant"], "b" * 43, "every holder of the dict sees it")
        with open(path) as handle:
            self.assertEqual(json.load(handle)["grant"], "b" * 43)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertFalse(deskd.renew_grant(grant, call=lambda *a, **k: (403, b"{}")))

    def test_a_grant_that_runs_out_unrenewed_ends_the_call(self):
        grant = {"grant": "a" * 43, "url": "x", "expires_at": time.time() + 0.4}
        stop, lost = threading.Event(), threading.Event()
        calls = []
        thread = threading.Thread(target=deskd.keep_renewing, args=([(grant, "")], stop, lost),
                                  kwargs={"every": 0.1, "retry": 0.05, "renew": lambda g, p: calls.append(1) and False})
        thread.start()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertTrue(lost.is_set())
        self.assertGreaterEqual(len(calls), 2, "tried again before giving up")

    def test_renewed_grants_keep_the_call(self):
        grant = {"grant": "a" * 43, "url": "x", "expires_at": time.time() + 0.2}
        stop, lost = threading.Event(), threading.Event()

        def renew(g, p):
            g["expires_at"] = time.time() + 0.2
            return True
        thread = threading.Thread(target=deskd.keep_renewing, args=([(grant, "")], stop, lost), kwargs={"every": 0.05, "retry": 0.05, "renew": renew})
        thread.start()
        time.sleep(0.6)
        stop.set()
        thread.join(5)
        self.assertFalse(lost.is_set())

    def test_the_ghosts_tool_and_the_transcript_take_the_renewed_grant(self):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        path = os.path.join(home, "grant.json")
        with open(path, "w") as handle:
            json.dump({"grant": "a" * 43, "url": "http://127.0.0.1:1"}, handle)
        grant = ghosts_mcp.load_grant(path)
        sender = transcript.Sender.from_grant_file(path, post=lambda body: (200, {}))
        self.addCleanup(sender.close, "", 1)
        self.assertIs(ghosts_mcp.fresh_grant(grant, path), grant)
        self.assertEqual(grant["grant"], "a" * 43)
        time.sleep(0.01)
        deskd.write_private(path, {"grant": "b" * 43, "url": "http://127.0.0.1:1"})
        ghosts_mcp.fresh_grant(grant, path)
        self.assertEqual(grant["grant"], "b" * 43)
        sender._fresh()
        self.assertEqual(sender.grant["grant"], "b" * 43)


# ------------------------------------------------------------------ a call at the always-on desk

def settings(hours=1):
    return desklib.parse(f"hours: {hours}\n")


class ServiceCall(BrokerCase):
    def setUp(self):
        super().setUp()
        self.board = deskd.Board(os.path.join(self.home, "shown"), deskd.Call(os.path.join(self.home, "standby")))
        self.lease = deskd.Lease(self.url, self.token_file)
        self.lease.keep()
        self.svc = deskd.Service(self.board)
        self.args = types.SimpleNamespace(brain="claude", cli="", brain_home="", max_turns=5)
        self.offer = {"join": "dsj_" + "a" * 24, "date": "2026-12-09", "meet": "https://meet.google.com/abc-defg-hij", "end": 1796800000}
        self.desktop = types.SimpleNamespace(backup=None)

    def test_the_status_says_how_long_this_desk_has_been_up(self):
        now = [1000.0]
        svc = deskd.Service(self.board, clock=lambda: now[0])
        self.assertEqual(svc.status()["up_s"], 0)
        now[0] += 185.4
        self.assertEqual(svc.status()["up_s"], 185, "the live view's check looks once after every start")

    def test_an_offer_becomes_a_call_and_leaves_nothing_behind(self):
        seen = {}

        def take(args, home, out, settings_, call, board, desktop, session, media, stop, deadline, servers, broken=None, ending=None):
            seen.update(ends=deskd.call_end(), work=self.svc.work()["what"])
            ending()
            seen.update(after=self.svc.work()["what"],
                        token=os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"), meet=os.environ.get("DESK_MEET_URL"),
                        run=(os.environ.get("GITHUB_RUN_ID"), os.environ.get("GITHUB_RUN_ATTEMPT")),
                        session=session["grant"], media=media["grant"], date=call.date, records=[r["date"] for r in call.records],
                        record=open(call.record_path("2026-12-02")).read(), live=self.svc.live.is_set(),
                        status=self.svc.status()["in_call"], cap=round(deadline - time.time()),
                        mode=oct(os.stat(os.environ["DESK_SESSION_GRANT_FILE"]).st_mode & 0o777), home=home)
            board.say("Hello from the call")
            with open(os.path.join(out, "desk.json"), "w") as handle:
                json.dump({"schema": 1, "date": call.date}, handle)
            with open(os.path.join(out, "media.json"), "w") as handle:
                json.dump({"schema": 1, "items": []}, handle)
            return 0
        backup = mock.Mock()
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(deskd, "ProfileBackup", return_value=backup) as made:
            os.environ.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
            outcome = deskd.service_call(self.args, self.home, settings(2), self.board, self.desktop, self.lease, self.svc, self.offer,
                                         threading.Event(), take=take)
            self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", os.environ, "the token lives only while the call does")
            self.assertNotIn("DESK_SESSION_GRANT_FILE", os.environ)
        self.assertEqual(outcome, "handed")
        self.assertEqual(made.call_args.args[0]["grant"], MEDIA_GRANT, "the seat's sign-in is backed up through the call's media grant")
        backup.save.assert_called_once_with("call ended")
        self.assertIsNone(self.desktop.backup, "no backup between calls: the media grant ended with the call")
        self.assertEqual(seen["token"], "sk-ant-oat01-" + "t" * 40)
        self.assertEqual(seen["meet"], "https://meet.google.com/abc-defg-hij")
        self.assertEqual(seen["run"], ("912345678901234", "3"))
        self.assertEqual((seen["session"], seen["media"]), (CALL_GRANT, MEDIA_GRANT))
        self.assertEqual((seen["date"], seen["records"], seen["record"]), ("2026-12-09", ["2026-12-02"], "Last call's notes"))
        self.assertTrue(seen["live"] and seen["status"])
        self.assertAlmostEqual(seen["cap"], 7200, delta=5, msg="hours caps one call")
        self.assertEqual((seen["ends"], seen["work"], seen["after"], self.svc.work()), (1796800000.0, "a call", "a call's end", None))
        self.assertEqual(deskd.call_end(), 0.0, "gone with the call")
        self.assertEqual(seen["mode"], "0o600")
        self.assertFalse(os.path.exists(seen["home"]), "the call's directory, its grants and the brain's home are removed")
        self.assertFalse(self.svc.live.is_set())
        call_post = [s for s in StandInBroker.seen if s[1] == "/v1/desk/call"][0]
        self.assertEqual((call_post[2], call_post[3]), (f"Bearer {GRANT}", {"schema": 1, "join": "dsj_" + "a" * 24}))
        finished = StandInBroker.finished[0]
        self.assertEqual(sorted(finished["files"]), ["desk.json", "media.json"])
        self.assertEqual(json.loads(base64.b64decode(finished["files"]["desk.json"])), {"schema": 1, "date": "2026-12-09"})
        handed = [s for s in StandInBroker.seen if s[1] == "/v1/session/desk/finished"][0]
        self.assertEqual(handed[2], f"Bearer {CALL_GRANT}", "the outputs go back on the call's own grant")
        self.assertEqual(self.board.state, "ready")
        self.assertEqual(self.board.says, [], "stand-by again: the call's words are off the board")
        self.assertEqual(self.board.call.date, time.strftime("%Y-%m-%d"))
        ended = [s for s in StandInBroker.seen if s[1] == "/v1/desk/end"]
        self.assertEqual([s[2] for s in ended], [f"Bearer {GRANT}"], "the call is ended at the broker, so the next one can be taken")
        self.assertLess(StandInBroker.seen.index(handed), StandInBroker.seen.index(ended[0]), "after its outputs are handed back")

    def test_a_calls_whole_answer_is_read(self):
        """Its records alone may be 900 KiB (broker/deskcalls.py), over broker_call's usual 1 MiB once they are JSON."""
        StandInBroker.call_answer = {**StandInBroker.call_answer, "records": [{"date": "2026-12-02", "text": '"' * (900 * 1024)}]}
        answer, why = self.lease.call_grants(self.offer)
        self.assertEqual(why, "")
        self.assertEqual(len(answer["records"][0]["text"]), 900 * 1024)
        sys.path.insert(0, os.path.join(ROOT, "broker"))
        import deskcalls
        self.assertGreaterEqual(deskd.MAX_CALL_ANSWER_BYTES, deskcalls.MAX_PREPARED_BYTES + (1 << 20))

    def test_a_refused_offer_starts_nothing(self):
        StandInBroker.call_answer = {"error": "forbidden"}
        take = mock.Mock()
        self.assertEqual(deskd.service_call(self.args, self.home, settings(), self.board, self.desktop, self.lease, self.svc, self.offer,
                                            threading.Event(), take=take), "refused")
        take.assert_not_called()
        self.assertIn("A call was offered but not taken", self.board.says[-1]["text"])

    def test_the_api_listens_on_the_port_the_desk_tool_is_told(self):
        """API_PORT is read when the API starts. As a default argument it was fixed when the file loaded, so the call below listened on the real
        8771 whatever port the test chose, and two suites on one machine could not run side by side (2026-12-16)."""
        with mock.patch.object(deskd, "API_PORT", free_port()):
            server = deskd.serve_api(mock.Mock(), "k" * 20)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            self.assertEqual(server.server_address[1], deskd.API_PORT)

    def test_the_real_call_code_runs_at_the_service_desk(self):
        """take_call itself (the workflow's code), with no brain, against the stand-in broker."""
        self.args.brain = "none"
        stop = threading.Event()
        threading.Timer(1.5, stop.set).start()
        with mock.patch.object(deskd, "API_PORT", free_port()), mock.patch.object(deskd, "INBOX_WAIT_SECONDS", 0), \
                mock.patch.object(deskd, "live_call", return_value=None):
            outcome = deskd.service_call(self.args, self.home, settings(), self.board, self.desktop, self.lease, self.svc, self.offer, stop)
        self.assertEqual(outcome, "handed")
        files = StandInBroker.finished[0]["files"]
        self.assertIn("desk.json", files)
        self.assertIn(desklib.NOTES_FILE, files)
        desk_json = json.loads(base64.b64decode(files["desk.json"]))
        self.assertEqual((desk_json["date"], desk_json["mode"]), ("2026-12-09", "call"))
        reports = [s[3]["key"] for s in StandInBroker.seen if s[1] == "/v1/session/report"]
        self.assertIn("desk-up", reports)
        self.assertIn("desk-down", reports)


class ServiceSignIn(BrokerCase):
    """`bromigos desk sign-in` at the always-on desk: the broker's offer with `mode: sign_in`."""

    def setUp(self):
        super().setUp()
        self.board = deskd.Board(os.path.join(self.home, "shown"), deskd.Call(os.path.join(self.home, "standby")))
        self.board.set_seat_email("vector@example.org")
        self.lease = deskd.Lease(self.url, self.token_file)
        self.lease.keep()
        self.svc = deskd.Service(self.board)
        self.offer = {"request": "dsr_" + "b" * 24, "mode": "sign_in"}
        self.opened = []
        self.backup = mock.Mock()

    def sign_in(self, watch, opener=None, stop=None):
        return deskd.service_sign_in(self.home, self.board, self.lease, self.svc, self.offer, stop or threading.Event(),
                                     opener=opener or (lambda url: self.opened.append(url) or {"ok": True}), watch=watch,
                                     backup=lambda media, profile: self.backup(media["grant"], profile))

    def test_the_owner_signs_the_seat_in_and_the_desk_stays(self):
        seen = {}

        def watch(board, stop, seconds):
            seen.update(live=self.svc.live.is_set(), state=board.state, seconds=seconds)
            board.set_seat("signed_in")
            return "signed_in"
        self.assertEqual(self.sign_in(watch), "signed_in")
        self.assertEqual(len(self.opened), 1)
        self.assertIn("accounts.google.com", self.opened[0])
        self.assertIn("vector%40example.org", self.opened[0], "the seat's address filled in")
        self.assertEqual(seen, {"live": True, "state": "signing in", "seconds": deskd.SIGN_IN_SECONDS},
                         "a sign-in holds the desk like a call: no call is offered meanwhile, and a rollout waits")
        self.backup.assert_called_once()
        self.assertEqual(self.backup.call_args.args[0], MEDIA_GRANT, "the fresh sign-in kept through the media grant")
        self.backup.return_value.save.assert_called_once_with("signed in")
        call_post = [s for s in StandInBroker.seen if s[1] == "/v1/desk/call"][0]
        self.assertEqual(call_post[3], {"schema": 1, "request": "dsr_" + "b" * 24}, "taken once, so the owner's start is answered")
        self.assertEqual([s[1] for s in StandInBroker.seen if s[1] == "/v1/desk/end"], ["/v1/desk/end"])
        self.assertFalse(StandInBroker.finished, "no call's outputs: nothing to hand back")
        self.assertFalse(self.svc.live.is_set())
        self.assertEqual(self.board.state, "ready")

    def test_the_command_and_the_view_see_a_sign_in_and_never_a_call(self):
        """`bromigos desk sign-in` waits for `mode: sign_in` and the seat, asking every five seconds."""
        now = [1000.0]
        self.svc.clock = lambda: now[0]
        self.assertNotIn("mode", self.svc.status(), "at rest: the board's own")
        seen = []

        def watch(board, stop, seconds):
            seen.append({**board.status(), **self.svc.status()})
            board.set_seat("signed_in")
            return "signed_in"
        self.sign_in(watch)
        self.assertEqual((seen[0]["mode"], seen[0]["seat"], seen[0]["state"]), ("sign_in", "signing_in", "signing in"))
        after = {**self.board.status(), **self.svc.status()}
        self.assertEqual((after["mode"], after["seat"], after["in_call"]), ("sign_in", "signed_in", False), "still said, so the next ask hears it")
        self.svc.call_started(2000)
        self.assertNotIn("mode", self.svc.status(), "a call is a call at once")
        self.svc.call_ended()
        self.assertNotIn("mode", self.svc.status())
        self.board.set_seat("signed_out")
        self.sign_in(lambda board, stop, seconds: "timed_out")
        after = {**self.board.status(), **self.svc.status()}
        self.assertEqual((after["mode"], after["state"]), ("sign_in", "not signed in"), "the command ends instead of waiting on")
        now[0] += 31
        self.assertNotIn("mode", self.svc.status(), "and one started again doesn't read the last one's end")

    def test_a_sign_in_has_no_session_grant(self):
        """A sign-in has no call's page, so the broker answers it with no session grant (agents #3590)."""
        StandInBroker.call_answer = {k: v for k, v in StandInBroker.call_answer.items() if k != "session"}

        def watch(board, stop, seconds):
            board.set_seat("signed_in")
            return "signed_in"
        self.assertEqual(self.sign_in(watch), "signed_in")
        self.backup.return_value.save.assert_called_once_with("signed in")
        call = deskd.Lease(self.url, self.token_file)
        call.keep()
        self.assertEqual(call.call_grants({"join": "dsj_" + "a" * 24}), (None, "the broker's answer had no session grant"),
                         "a call still needs one")

    def test_not_signed_in_in_time(self):
        self.assertEqual(self.sign_in(lambda board, stop, seconds: "timed_out"), "timed_out")
        self.assertIn("Run `bromigos desk sign-in` again", self.board.says[-1]["text"])
        self.backup.assert_not_called()
        self.assertTrue([s for s in StandInBroker.seen if s[1] == "/v1/desk/end"])

    def test_a_seat_already_signed_in_opens_nothing(self):
        self.board.set_seat("signed_in")
        watch = mock.Mock()
        self.assertEqual(self.sign_in(watch), "signed_in")
        watch.assert_not_called()
        self.assertEqual(self.opened, [])

    def test_a_refused_offer_opens_nothing(self):
        StandInBroker.call_answer = {"error": "forbidden"}
        watch = mock.Mock()
        self.assertEqual(self.sign_in(watch), "refused")
        watch.assert_not_called()
        self.assertEqual(self.opened, [])
        self.assertIn("asked for but not taken", self.board.says[-1]["text"])
        self.assertEqual((self.svc.status()["mode"], self.svc.status()["state"]), ("sign_in", "not signed in"), "the command hears it, though the broker had said it began")

    def test_a_browser_that_does_not_open_it(self):
        watch = mock.Mock()
        self.assertEqual(self.sign_in(watch, opener=lambda url: {"ok": False, "error": "no browser"}), "not_opened")
        watch.assert_not_called()
        self.assertTrue([s for s in StandInBroker.seen if s[1] == "/v1/desk/end"])


class DailySeat(unittest.TestCase):
    """The always-on desk's log says once a day where its seat stands."""

    def look(self, answer, held=False, seat="signed_in"):
        board = mock.Mock(status=lambda: {"wheel": {"held": held}, "seat": seat})
        check = mock.Mock(seat=mock.Mock(side_effect=[answer]))
        with mock.patch.object(deskd, "log") as said:
            due = deskd.daily_seat(board, check, 1000)
        return due - 1000, [c.args[0] for c in said.call_args_list], check.seat.called

    def test_signed_in_and_signed_out_are_said_in_those_words(self):
        for seat, words in (("signed_in", "signed in on this desk"), ("signed_out", "signed out on this desk")):
            wait, said, _ = self.look((200, {"ok": True, "seat": seat}))
            self.assertEqual(wait, 86400)
            self.assertEqual(len(said), 1)
            self.assertIn(words, said[0])

    def test_a_look_that_told_nothing_says_so_and_comes_again(self):
        for answer in ((200, {"ok": True, "seat": "unknown"}), (409, {"ok": False, "error": "a call is on"}), (502, {"ok": False, "error": "no browser"}), RuntimeError("gone")):
            wait, said, _ = self.look(answer)
            self.assertEqual(wait, 3600)
            self.assertIn("told nothing", said[0])
            self.assertNotIn("signed in", said[0])

    def test_nobody_at_the_wheel_gets_a_page_opened_under_their_hands(self):
        self.assertEqual(self.look((200, {"seat": "signed_in"}), held=True), (600, [], False))
        self.assertEqual(self.look((200, {"seat": "signed_in"}), seat="signing_in"), (600, [], False), "nor under a sign-in from the live view")

    def test_a_desk_without_a_grant_says_so_at_once_once_a_day_and_when_it_has_one(self):
        """2026-12-23: the broker did not name the desk yet, and four hours of its log held no word of it."""
        with tempfile.TemporaryDirectory() as folder:
            token = os.path.join(folder, "token")
            with open(token, "w", encoding="ascii") as handle:
                handle.write("t" * 40)
            lease = deskd.Lease("http://broker:8090", token, call=lambda *args, **more: (404, b'{"error": "not_found"}'))
            self.assertFalse(lease.keep())
        with mock.patch.object(deskd, "log") as said:
            due = deskd.grant_word(False, lease.why, 0.0, 1000)
            self.assertEqual(due, 1000 + 86400)
            self.assertEqual(deskd.grant_word(False, lease.why, due, 1015), due)
            self.assertEqual(said.call_count, 1)
            self.assertIn("no grant from the broker: the broker did not lease (404: not_found)", said.call_args.args[0])
            self.assertNotIn("t" * 40, said.call_args.args[0])
            self.assertEqual(deskd.grant_word(False, "", due, due), due + 86400)
            self.assertEqual(said.call_count, 2)
            self.assertEqual(deskd.grant_word(True, "", due, due + 15), 0.0)
            self.assertIn("has its grant", said.call_args.args[0])
            self.assertEqual(deskd.grant_word(True, "", 0.0, due + 30), 0.0)
            self.assertEqual(said.call_count, 3, "nothing to say while it holds one")


class StateReport(unittest.TestCase):
    """deskd's word to the broker (`POST /v1/desk/state`) in the shape the broker takes (deskservice.parse_state)."""

    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, "broker"))
        import deskservice
        self.parse = deskservice.parse_state

    def test_the_supervisors_status_is_said_as_the_broker_reads_it(self):
        status = {"ready": False, "restarts": {"display": 0, "window manager": 2, "chrome": 1},
                  "degraded": [{"part": "window manager", "why": "5 failures in 10 minutes"}]}
        said = deskd.state_report("signed_in", status)
        self.assertEqual(said, {"seat": "signed_in", "health": "degraded", "degraded": ["window_manager"],
                                "restarts": {"display": 0, "window_manager": 2, "chrome": 1}})
        self.assertEqual(self.parse(json.dumps({"schema": 1, **said}).encode()), said)

    def test_ready_starting_and_an_unknown_seat(self):
        self.assertEqual(deskd.state_report("", {"ready": True, "restarts": {}, "degraded": []})["seat"], "unknown")
        self.assertEqual(deskd.state_report("", {"ready": True, "restarts": {}, "degraded": []})["health"], "ready")
        said = deskd.state_report("signing_in", {"ready": False})
        self.assertEqual(said["health"], "starting")
        self.assertIsNotNone(self.parse(json.dumps(said).encode()))


class Drain(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.board = deskd.Board(os.path.join(self.home, "shown"), deskd.Call(os.path.join(self.home, "standby")))
        self.svc = deskd.Service(self.board)

    def test_no_call_drains_at_once(self):
        self.assertEqual(self.svc.drain(), (200, {"drained": True, "waited_s": 0}))
        self.assertTrue(self.svc.draining, "no new call is taken after a drain")

    def test_a_live_call_holds_the_restart_until_it_ends(self):
        self.svc.call_started(time.time() + 3600)
        answers = []
        thread = threading.Thread(target=lambda: answers.append(self.svc.drain()))
        thread.start()
        time.sleep(0.3)
        self.assertEqual(answers, [], "the restart waits")
        self.assertEqual(self.board.says[-1]["text"], deskd.DRAIN_SAY)
        self.svc.call_ended()
        thread.join(5)
        self.assertEqual(answers[0][0], 200)
        self.assertTrue(answers[0][1]["drained"])

    def test_the_cap_bounds_the_wait(self):
        self.svc.call_started(time.time() + 0.2)
        started = time.time()
        code, answer = self.svc.drain(wait_slack=0.3)
        self.assertLess(time.time() - started, 3)
        self.assertFalse(answer["drained"])

    def test_what_the_desk_is_busy_with_and_when_that_is_too_long(self):
        now = [1000.0]
        svc = deskd.Service(self.board, clock=lambda: now[0])
        self.assertIsNone(svc.work())
        self.assertNotIn("busy", svc.status())
        svc.call_started(1000 + 7200)
        now[0] += 7000
        self.assertEqual(svc.status()["busy"], {"what": "a call", "since": 1000, "minutes": 116, "long": False}, "a call may last to its cap")
        svc.begins(deskd.A_CALLS_END)
        now[0] += 599
        self.assertEqual((svc.work()["long"], svc.stuck()), (False, ""))
        now[0] += 2
        self.assertTrue(svc.work()["long"])
        self.assertIn("busy with a call's end for 10 minutes", svc.stuck())
        svc.call_ended()
        # 2026-12-26: signed in at 09:33, and until 10:48 the desk could take no call while every line of its doctor was green.
        svc.sign_in_begins()
        svc.call_started(now[0] + 1800, sign_in=True)
        self.assertEqual(svc.work()["what"], "the seat's sign-in")
        now[0] += 601
        self.assertTrue(svc.stuck())
        svc.sign_in_over("signed_in")
        svc.call_ended()
        self.assertEqual(svc.stuck(), "")

    def test_a_restart_waits_for_no_desk_that_is_stuck(self):
        now = [1000.0]
        svc = deskd.Service(self.board, clock=lambda: now[0])
        for what, waits in ((deskd.A_SIGN_INS_END, deskd.DRAIN_SIGN_IN_END_SECONDS), (deskd.A_CALLS_END, deskd.BUSY_SECONDS), (deskd.A_SIGN_IN, deskd.BUSY_SECONDS)):
            svc.call_started(now[0] + 18000)
            svc.begins(what)
            began = now[0]
            svc.idle = mock.Mock(is_set=lambda: False, clear=lambda: None, wait=lambda seconds: now.__setitem__(0, now[0] + seconds) or False)
            self.assertFalse(svc.drain()[1]["drained"], what)
            self.assertLessEqual(now[0] - began, waits + 5, what)
        # And from the stop signal on: under a minute with the drain's part, but a call's end has its ten minutes.
        self.assertLess(deskd.DRAIN_SIGN_IN_END_SECONDS + 5 + deskd.STOP_SECONDS, 61)
        svc.begins(deskd.A_SIGN_INS_END)
        self.assertEqual(svc.patience(now[0]), now[0] + deskd.STOP_SECONDS)
        svc.begins(deskd.A_CALLS_END)
        self.assertEqual(svc.patience(now[0]), now[0] + deskd.BUSY_SECONDS)
        now[0] += 3600
        self.assertEqual(svc.patience(now[0]), now[0] + deskd.STOP_SECONDS)

    def test_a_desk_stuck_in_one_step_still_obeys_the_stop(self):
        """The case itself: SQLite's own backup of a file another connection holds never returns, and no Python handler runs meanwhile."""
        code = f"""
import os, signal, sqlite3, sys, types
sys.path[:0] = [{os.path.join(ROOT, 'desk')!r}, {os.path.join(ROOT, 'scripts')!r}]
import deskd
deskd.STOP_SECONDS = 1
path = {os.path.join(self.home, "Cookies")!r}
held = sqlite3.connect(path); held.execute("create table c(x)"); held.commit(); held.execute("begin exclusive")
svc = types.SimpleNamespace(patience=lambda at: at + 1, work=lambda: {{"what": "the end of the seat's sign-in", "minutes": 75}})
desktop = types.SimpleNamespace(stop_part=lambda name, **how: print("closed", name, flush=True))
signal.signal(signal.SIGTERM, lambda *_: print("heard", flush=True))
deskd.watch_stop(svc, desktop)
print("stuck", flush=True)
sqlite3.connect(path, timeout=0).backup(sqlite3.connect(":memory:"))
"""
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        self.assertEqual(proc.stdout.readline(), "stuck\n")
        time.sleep(0.5)
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(20), 1)
        said = proc.stdout.read()
        self.assertIn("closed chrome", said)
        self.assertIn("busy with the end of the seat's sign-in for 75 minutes", said)
        self.assertNotIn("heard", said, "Python's own handler never ran: without the watch it would still be there")

    def test_the_status_port_drains_only_from_inside_the_pod(self):
        port = free_port()
        server = deskd.serve_status(self.board, "0.0.0.0", port=port, extra=self.svc.status, drain=self.svc.drain)
        self.addCleanup(server.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(server.shutdown)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=5) as response:
            status = json.load(response)
        self.assertEqual((status["service"], status["in_call"], status["draining"]), (True, False, False))
        self.assertIn("restarts", status)
        # From another address (the live view's pod): refused, and nothing drained.
        with socket.create_connection(("127.0.0.2", port), timeout=5, source_address=("127.0.0.3", 0)) as sock:
            sock.sendall(b"POST /drain HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\n{}")
            self.assertIn(b" 403 ", sock.recv(200))
        self.assertFalse(self.svc.draining)
        with mock.patch.object(deskd, "STATUS_PORT", port):
            code = deskd.drain(None)
        self.assertEqual(code, 0)
        self.assertTrue(self.svc.draining)

    def test_drain_with_no_desk_answering_returns(self):
        with mock.patch.object(deskd, "STATUS_PORT", free_port()):
            self.assertEqual(deskd.drain(None), 0)


class KasmScreen(unittest.TestCase):
    """KasmVNC as the always-on desk runs it: as the desk's own user, with no STUN, the image's
    CLI, and the password file made from the lane's two generated passwords."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)

    def test_the_x11_socket_dir_is_made_sticky_for_a_non_root_xvnc(self):
        path = os.path.join(self.home, ".X11-unix")
        deskd.x11_socket_dir(path)
        self.assertEqual(os.stat(path).st_mode & 0o7777, 0o1777)
        os.chmod(path, 0o755)
        deskd.x11_socket_dir(path)
        self.assertEqual(os.stat(path).st_mode & 0o7777, 0o1777, "set again on a restart")
        with mock.patch.object(deskd.os, "chmod", side_effect=PermissionError):
            deskd.x11_socket_dir(path)  # root's directory: used as it is, never a crash

    def test_xvnc_starts_after_its_socket_dir_and_passwords_and_never_asks_stun(self):
        desktop = deskd.Desktop(self.home, 1280, 720)
        desktop.screen = "kasm"
        order = []
        with mock.patch.dict(os.environ, {"DESK_KASM_DIR": "/var/run/desk/kasm"}), \
                mock.patch.object(deskd, "kasm_passwords", side_effect=lambda d, p: order.append(("passwords", d, p))), \
                mock.patch.object(deskd, "x11_socket_dir", side_effect=lambda: order.append(("socket dir",))), \
                mock.patch.object(deskd.Desktop, "_start", side_effect=lambda name, args: order.append(("start", name, args)) or mock.Mock()), \
                mock.patch.object(deskd.Desktop, "_wait_for"), mock.patch.object(deskd.subprocess, "run"):
            desktop.start_display()
        self.assertEqual([o[0] for o in order], ["passwords", "socket dir", "start"])
        self.assertEqual(order[0][1:], ("/var/run/desk/kasm", os.path.join(self.home, ".kasmpasswd")))
        args = order[2][2]
        self.assertEqual(order[2][1], "display")
        self.assertEqual(args[args.index("-publicIP") + 1], "127.0.0.1")
        self.assertEqual(args[args.index("-websocketPort") + 1], "8444")
        self.assertEqual(args[args.index("-KasmPasswordFile") + 1], os.path.join(self.home, ".kasmpasswd"))

    def test_the_password_file_has_a_viewer_and_a_pilot_with_the_keyboard(self):
        secrets = os.path.join(self.home, "kasm")
        os.makedirs(secrets)
        for user, value in (("viewer", "a" * 32), ("pilot", "b" * 32)):
            with open(os.path.join(secrets, user), "w") as handle:
                handle.write(value + "\n")
        path = os.path.join(self.home, ".kasmpasswd")
        with open(path, "w") as handle:
            handle.write("old:stale:w\n")
        calls = []

        def run(args, input, **_kw):
            calls.append((args, input))
            with open(args[-1], "a") as handle:
                handle.write(f"{args[2]}:hash:{'w' if '-w' in args else ''}\n")
            return mock.Mock(returncode=0)
        self.assertEqual(deskd.kasm_passwords(secrets, path, run=run), ["viewer", "pilot"])
        self.assertEqual(calls, [(["kasmvncpasswd", "-u", "viewer", path], f"{'a' * 32}\n{'a' * 32}\n"),
                                 (["kasmvncpasswd", "-u", "pilot", "-w", path], f"{'b' * 32}\n{'b' * 32}\n")])
        with open(path) as handle:
            self.assertEqual(handle.read(), "viewer:hash:\npilot:hash:w\n", "written afresh: an old user is gone")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        # A missing secret makes no user, and no secrets directory makes none at all.
        os.unlink(os.path.join(secrets, "pilot"))
        self.assertEqual(deskd.kasm_passwords(secrets, path, run=run), ["viewer"])
        self.assertEqual(deskd.kasm_passwords("", path, run=run), [])

    def test_the_cli_defaults_to_the_images(self):
        seen = []
        with mock.patch.dict(os.environ, {"DESK_CLAUDE": "/opt/claude/bin/claude"}), \
                mock.patch.object(deskd, "run", side_effect=lambda a: seen.append(("run", a.cli)) or 0), \
                mock.patch.object(deskd, "service", side_effect=lambda a: seen.append(("service", a.cli)) or 0):
            deskd.main(["run"])
            deskd.main(["service"])
            deskd.main(["service", "--cli", "/x/claude"])
        self.assertEqual(seen, [("run", "/opt/claude/bin/claude"), ("service", "/opt/claude/bin/claude"), ("service", "/x/claude")])
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DESK_CLAUDE", None)
            with mock.patch.object(deskd, "run", side_effect=lambda a: seen.append(("run", a.cli)) or 0):
                deskd.main(["run"])
        self.assertEqual(seen[-1], ("run", ""), "the workflow's desk still fetches the pinned CLI")


class RunIsTheWorkflowsDesk(unittest.TestCase):
    """`run` (the workflow's desk) hands its call to take_call, bringing the
    desktop up inside it and down after it, as before."""

    def test_run_brings_the_desktop_up_and_down_around_its_call(self):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        seen = {}

        def take(args, home_, out, settings_, call, board, desktop, session, media, stop, deadline, servers, bring_up=None, broken=None, status=None):
            seen.update(bring_up=bring_up, broken=broken, status=status, cap=round(deadline - time.time()), servers=list(servers))
            bring_up()
            status()
            return 0
        with mock.patch.dict(os.environ, {"DESK_HOME": home, "DESK_OUT": os.path.join(home, "out"), "DESK_HOURS": "1",
                                          "DESK_SETTINGS": os.path.join(ROOT, "desk.yml"), "DESK_CALLS": os.path.join(home, "calls")}), \
                mock.patch.object(deskd, "take_call", side_effect=take), \
                mock.patch.object(deskd.Desktop, "up") as up, mock.patch.object(deskd.Desktop, "down") as down, \
                mock.patch.object(deskd, "serve_board", return_value=mock.Mock()) as board_server, \
                mock.patch.object(deskd, "serve_status", return_value=mock.Mock()) as status_server, \
                mock.patch.object(deskd.signal, "signal"):
            self.assertEqual(deskd.main(["run", "--brain", "none"]), 0)
        up.assert_called_once_with("http://127.0.0.1:8770/")
        down.assert_called_once()
        status_server.assert_called_once()
        board_server.return_value.shutdown.assert_called_once()
        status_server.return_value.shutdown.assert_called_once()
        # The deadline is taken before the desktop comes up, the cap read inside the
        # call: a slow runner passes a second boundary between them (3599 != 3600,
        # 2026-12-12). DESK_HOURS=1 is an hour, give or take the time it took.
        self.assertAlmostEqual(seen["cap"], 3600, delta=5, msg="DESK_HOURS caps the call")
        self.assertIsNotNone(seen["broken"])


if __name__ == "__main__":
    unittest.main()
