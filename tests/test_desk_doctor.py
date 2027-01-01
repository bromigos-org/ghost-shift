"""The desk doctor (docs/desk.md, "The desk doctor"): each part's line from
desk/deskdoctor.py, the seat's account read over DevTools' WebSocket (desk/cdp.py)
against a stand-in Chrome, and deskd's `/doctor` on its status port."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # scratch.py, from any folder
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))

import cdp  # noqa: E402
import deskdoctor as doctor  # noqa: E402 - not scripts/doctor.py, which a full run may import first
import deskd  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)

ACCOUNTS = '["gaia.l.a.r",[["gaia.l.a",1,"VECTOR","agent@example.org","https://lh3/photo",1,1,0,null,1,"1234"]]]'


class StandInChrome:
    """A WebSocket server that answers DevTools commands as Chrome would, for
    the browser target: a background tab on Google's account list."""

    def __init__(self, page_text: str = ACCOUNTS, refuse: str = ""):
        self.page_text, self.refuse = page_text, refuse
        self.calls: list = []
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(4)
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/devtools/browser/abc"

    def serve(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.one, args=(conn,), daemon=True).start()

    def one(self, conn):
        head = b""
        while b"\r\n\r\n" not in head:
            head += conn.recv(1)
        key = [l.split(b": ")[1] for l in head.split(b"\r\n") if l.lower().startswith(b"sec-websocket-key")][0].decode()
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        conn.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode())
        try:
            while True:
                first, second = self.read(conn, 2)
                size = second & 0x7F
                if size == 126:
                    size = struct.unpack("!H", self.read(conn, 2))[0]
                assert second & 0x80, "a client's frames are masked"
                mask = self.read(conn, 4)
                ask = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(self.read(conn, size))))
                self.calls.append(ask)
                # An event first, which the client skips.
                self.send(conn, {"method": "Target.targetCreated", "params": {}})
                if ask["method"] == self.refuse:
                    self.send(conn, {"id": ask["id"], "error": {"message": "refused"}})
                    continue
                result = {"Target.createTarget": {"targetId": "T1"}, "Target.attachToTarget": {"sessionId": "S1"},
                          "Runtime.evaluate": {"result": {"type": "string", "value": self.page_text}}}.get(ask["method"], {})
                self.send(conn, {"id": ask["id"], "result": result})
        except (OSError, ConnectionError, IndexError):
            conn.close()

    @staticmethod
    def read(conn, size):
        data = b""
        while len(data) < size:
            chunk = conn.recv(size - len(data))
            if not chunk:
                raise ConnectionError
            data += chunk
        return data

    @staticmethod
    def send(conn, message):
        raw = json.dumps(message).encode()
        head = bytes([0x81, len(raw)]) if len(raw) < 126 else bytes([0x81, 126]) + struct.pack("!H", len(raw))
        conn.sendall(head + raw)

    def close(self):
        """Stop the thread, then close. A close alone leaves the thread inside accept() on a descriptor number the
        next test's server gets: an interrupted accept() starts again on that number and takes the other server's
        connection (test_forge_work's "Empty reply from server", twice on 2026-12-16)."""
        try:
            self.listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.thread.join(5)
        self.listener.close()


def ran(stdout="", code=0):
    return subprocess.CompletedProcess([], code, stdout=stdout, stderr="")


class Parts(unittest.TestCase):
    def test_the_display_is_asked_for_its_size(self):
        seen = []
        ok = doctor.display(run=lambda args, **kw: seen.append(args) or ran("1920 1080\n"), env={})
        self.assertEqual((ok["ok"], ok["line"]), (True, "The desk's display is up (1920×1080)."))
        self.assertEqual(seen, [["xdotool", "getdisplaygeometry"]])
        red = doctor.display(run=lambda args, **kw: ran("", 1), env={})
        self.assertEqual(red["ok"], False)
        self.assertIn("Stop and start the desk", red["fix"])

    def test_devtools_answers_with_a_page(self):
        pages = {"/json/version": {"Browser": "Chrome/131.0"}, "/json/list": [{"type": "page"}, {"type": "service_worker"}]}
        self.assertEqual(doctor.devtools(fetch=pages.get)["line"], "Chrome/131.0 answers DevTools, 1 tab open.")
        self.assertFalse(doctor.devtools(fetch={"/json/version": {}, "/json/list": []}.get)["ok"])

        def down(_path):
            raise cdp.CDPError("no")
        red = doctor.devtools(fetch=down)
        self.assertEqual(red["ok"], False)
        self.assertIn("profile line", red["fix"])

    def test_the_profile_lock_is_this_desks_own(self):
        profile = mkdtemp()
        self.addCleanup(lambda: [os.unlink(os.path.join(profile, n)) for n in os.listdir(profile)])
        self.assertTrue(doctor.profile(profile)["ok"], "no lock")
        os.symlink("desk-pod-1-4242", os.path.join(profile, "SingletonLock"))
        self.assertTrue(doctor.profile(profile, hostname="desk-pod-1", pid_running=lambda pid: pid == 4242)["ok"])
        stale = doctor.profile(profile, hostname="desk-pod-1", pid_running=lambda pid: False)
        self.assertEqual(stale["ok"], False)
        self.assertIn("no longer running", stale["line"])
        other = doctor.profile(profile, hostname="desk-pod-2", pid_running=lambda pid: True)
        self.assertEqual(other["ok"], False)
        self.assertIn("another machine (desk-pod-1)", other["line"])
        self.assertIn("Only one desk", other["fix"])

    def test_the_seats_account(self):
        self.assertEqual(doctor.parse_accounts(ACCOUNTS), ["agent@example.org"])
        self.assertEqual(doctor.parse_accounts('["gaia.l.a.r",[]]'), [])
        self.assertIsNone(doctor.parse_accounts("<html>"))
        self.assertEqual(doctor.seat("agent@example.org", ["agent@example.org"])["line"], "Signed in as agent@example.org.")
        wrong = doctor.seat("agent@example.org", ["founder@example.org"])
        self.assertEqual(wrong["ok"], False)
        self.assertIn("not as the seat agent@example.org", wrong["line"])
        self.assertIn("sign that account out", wrong["fix"])
        none = doctor.seat("agent@example.org", [])
        self.assertEqual(none["ok"], False)
        self.assertIn("bromigos desk sign-in --company <name>", none["fix"])
        self.assertIsNone(doctor.seat("agent@example.org", None, "signed_in")["ok"], "unread: not a red line on its own")
        self.assertFalse(doctor.seat("agent@example.org", None, "signed_out")["ok"])

    def test_the_seats_account_is_read_in_a_background_tab_that_closes(self):
        chrome = StandInChrome()
        self.addCleanup(chrome.close)
        accounts = doctor.read_accounts(fetch=lambda path: {"webSocketDebuggerUrl": chrome.url}, wait=lambda s: None)
        self.assertEqual(accounts, ["agent@example.org"])
        methods = [c["method"] for c in chrome.calls]
        self.assertEqual(methods, ["Target.createTarget", "Target.attachToTarget", "Runtime.evaluate", "Target.closeTarget"])
        self.assertEqual(chrome.calls[0]["params"], {"url": doctor.ACCOUNTS_URL, "background": True})
        self.assertEqual(chrome.calls[2]["sessionId"], "S1")
        refused = StandInChrome(refuse="Target.attachToTarget")
        self.addCleanup(refused.close)
        self.assertIsNone(doctor.read_accounts(fetch=lambda path: {"webSocketDebuggerUrl": refused.url}, wait=lambda s: None))
        self.assertEqual(refused.calls[-1]["method"], "Target.closeTarget", "the tab is closed even when reading it failed")

    def test_the_stand_in_leaves_no_thread_on_a_closed_socket(self):
        for used in (False, True):
            with self.subTest(used=used):
                chrome = StandInChrome()
                if used:
                    doctor.read_accounts(fetch=lambda path: {"webSocketDebuggerUrl": chrome.url}, wait=lambda s: None)
                chrome.close()
                self.assertFalse(chrome.thread.is_alive(), "it would take the next server's connection")

    def test_only_the_desks_own_devtools(self):
        with self.assertRaises(cdp.CDPError):
            cdp.Connection("ws://chrome.example:9222/devtools/browser/x")

    def test_meet_is_reachable(self):
        class Answer:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        class Opener:
            def __init__(self, result):
                self.result = result

            def open(self, request, timeout):
                if isinstance(self.result, Exception):
                    raise self.result
                return self.result
        self.assertTrue(doctor.meet_reachable(Opener(Answer()))["ok"])
        red = doctor.meet_reachable(Opener(urllib.error.URLError("no route")))
        self.assertEqual(red["ok"], False)
        self.assertIn("network policy", red["fix"])

    def test_the_listen_only_test_join(self):
        asked = []
        ok = doctor.meet_test(lambda url, seconds: asked.append(url) or "test_joined", in_call=False)
        self.assertEqual((ok["ok"], asked), (True, ["https://meet.google.com/new"]))
        self.assertIsNone(doctor.meet_test(lambda *a: self.fail("never in a call"), in_call=True)["ok"])
        red = doctor.meet_test(lambda *a: "not_signed_in", in_call=False)
        self.assertEqual(red["ok"], False)
        self.assertIn("bromigos desk sign-in", red["fix"])
        self.assertIn("timed_out", doctor.meet_test(lambda *a: "timed_out", in_call=False)["line"])

    def test_the_test_join_reads_meet_py_until_it_is_done(self):
        script = os.path.join(mkdtemp(), "meet.py")
        with open(script, "w") as handle:
            handle.write("import json, sys\nassert sys.argv[1:] == ['--test', 'https://meet.google.com/new']\n"
                         "print(json.dumps({'event': 'state', 'state': 'opening'}))\nprint(json.dumps({'event': 'done', 'why': 'test_joined'}))\n")
        self.assertEqual(doctor.run_meet_test("https://meet.google.com/new", 20, sys.executable, script, dict(os.environ)), "test_joined")

    def test_the_sound_and_its_three_devices(self):
        def pactl(rows):
            def run(args, **_kw):
                if args[-1] == "info":
                    return ran("Server Name: pulseaudio\n")
                return ran(rows if args[-1] == "sinks" else "7\tvector_mic\tmodule-remap-source.c\n")
            return run
        self.assertTrue(doctor.audio(run=pactl("1\tmeet_out\tmodule-null-sink.c\n2\tvector_voice\tmodule-null-sink.c\n"), env={})["ok"])
        red = doctor.audio(run=pactl("1\tmeet_out\tmodule-null-sink.c\n"), env={})
        self.assertEqual(red["ok"], False)
        self.assertIn("vector_voice is missing", red["line"])

        def missing(*_a, **_kw):
            raise FileNotFoundError("pactl")
        self.assertIn("PulseAudio is not installed", doctor.audio(run=missing, env={})["line"])

    def test_the_report_is_red_only_for_a_red_line(self):
        self.assertTrue(doctor.report([doctor.line("a", True, "x"), doctor.line("b", None, "y")])["ok"])
        self.assertFalse(doctor.report([doctor.line("a", True, "x"), doctor.line("b", False, "y", "do z")])["ok"])
        self.assertNotIn("fix", doctor.line("a", True, "x", "never shown on a green line"))


class StatusPort(unittest.TestCase):
    def test_deskd_serves_the_doctor_and_keeps_it_a_moment(self):
        board = deskd.Board(mkdtemp(), deskd.Call(mkdtemp()))
        runs = []

        class Probe(deskd.Doctor):
            def report(self, seat_email="", meet_test=False):
                runs.append((seat_email, meet_test))
                return doctor.report([doctor.line("display", True, "up")])
        server = deskd.serve_status(board, "127.0.0.1", port=0, doctor=Probe(board, mkdtemp()))
        self.addCleanup(server.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/doctor?seat=agent%40example.org&meet=test", timeout=10) as answer:
            data = json.loads(answer.read())
        self.assertEqual((data["ok"], data["checks"][0]["id"]), (True, "display"))
        self.assertEqual(runs, [("agent@example.org", True)])
        bare = deskd.serve_status(board, "127.0.0.1", port=0)
        self.addCleanup(bare.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(bare.shutdown)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(f"http://127.0.0.1:{bare.server_address[1]}/doctor", timeout=10)
        self.assertEqual(caught.exception.code, 404, "a desk with no doctor says so")

    def test_the_display_and_the_sound_are_asked_as_the_desktop_itself_asks(self):
        """2026-12-24: made before the desktop was up, with a copy of the environment, the doctor asked without the
        display's cookie and outside the desktop's home, and called both red."""
        desktop = deskd.Desktop(mkdtemp(), 1280, 720)
        probe = deskd.Doctor(deskd.Board(mkdtemp(), deskd.Call(mkdtemp())), mkdtemp(), env=desktop.env)
        desktop.env["XAUTHORITY"] = "/made/when/it/came/up"
        asked = {}
        for name in ("display", "audio"):
            patch = mock.patch.object(doctor, name, lambda env=None, name=name: asked.update({name: dict(env)}) or doctor.line(name, True, name))
            patch.start()
            self.addCleanup(patch.stop)
        for name, made in (("devtools", lambda: doctor.line("devtools", True, "c")), ("read_accounts", lambda: []),
                           ("meet_reachable", lambda: doctor.line("meet", True, "m"))):
            patch = mock.patch.object(doctor, name, made)
            patch.start()
            self.addCleanup(patch.stop)
        probe.report()
        for name in ("display", "audio"):
            self.assertEqual((asked[name]["XAUTHORITY"], asked[name]["HOME"]), ("/made/when/it/came/up", desktop.home), name)
        with open(deskd.__file__, encoding="utf-8") as handle:
            made = [line for line in handle if " Doctor(board" in line]
        self.assertEqual((len(made), [line for line in made if "env=desktop.env" not in line]), (3, []), "every desk's doctor")

    def test_what_an_always_on_desk_is_busy_with_is_its_first_line(self):
        work = {"what": "the end of the seat's sign-in", "since": 1798306380, "minutes": 75, "long": True}
        probe = deskd.Doctor(deskd.Board(mkdtemp(), deskd.Call(mkdtemp())), mkdtemp(), work=lambda: work)
        with mock.patch.multiple(doctor, display=lambda env=None: doctor.line("display", True, "d"), devtools=lambda: doctor.line("devtools", True, "c"),
                                 read_accounts=lambda: ["agent@example.org"], meet_reachable=lambda: doctor.line("meet", True, "m"),
                                 audio=lambda env=None: doctor.line("audio", True, "a")):
            report = probe.report()
        first = report["checks"][0]
        self.assertEqual((report["ok"], first["id"], first["ok"]), (False, "busy", False), "every other line was green on 2026-12-26")
        self.assertTrue(first["line"].startswith("Busy with the end of the seat's sign-in since 17:33 UTC, 75 minutes: "), first["line"])
        self.assertIn("Restart the desk", first["fix"])
        self.assertEqual(doctor.busy(None), {"id": "busy", "ok": True, "line": "The desk is free to take a call."})
        self.assertEqual(doctor.busy({**work, "what": "a call", "minutes": 1, "long": False}), {"id": "busy", "ok": True, "line": "Busy with a call since 17:33 UTC, 1 minute."})

    def test_the_doctor_runs_every_part_and_keeps_its_answer(self):
        board = deskd.Board(mkdtemp(), deskd.Call(mkdtemp()))
        board.set_seat("signed_in")
        probe = deskd.Doctor(board, mkdtemp(), in_call=lambda: True)
        calls = []
        patches = {"display": lambda env=None: calls.append("display") or doctor.line("display", True, "d"),
                   "devtools": lambda: doctor.line("devtools", True, "c"), "read_accounts": lambda: ["agent@example.org"],
                   "meet_reachable": lambda: doctor.line("meet", True, "m"), "audio": lambda env=None: doctor.line("audio", True, "a")}
        saved = {k: getattr(doctor, k) for k in patches}
        self.addCleanup(lambda: [setattr(doctor, k, v) for k, v in saved.items()])
        for k, v in patches.items():
            setattr(doctor, k, v)
        first = probe.report("agent@example.org")
        self.assertEqual([c["id"] for c in first["checks"]], ["display", "devtools", "profile", "seat", "meet", "audio"])
        self.assertEqual(first["checks"][3]["line"], "Signed in as agent@example.org.")
        self.assertIs(probe.report("agent@example.org"), first, "kept for a few seconds")
        self.assertEqual(calls, ["display"])
        tested = probe.report("agent@example.org", meet_test=True)
        self.assertEqual(tested["checks"][5]["id"], "meet_test")
        self.assertIsNone(tested["checks"][5]["ok"], "never a test join while VECTOR is in a call")
        self.assertNotIn("busy", [c["id"] for c in tested["checks"]], "a desk that is there for its one call has no such line")
        self.assertEqual(probe.report("Not An Address")["checks"][3]["ok"], True, "a bad address is ignored for the board's")


class MeetTestMode(unittest.TestCase):
    def test_the_test_join_takes_only_a_new_meeting_or_a_real_one(self):
        import meet
        ran_with = []
        saved = meet.run
        meet.run = lambda url, test=False: ran_with.append((url, test)) or 0
        self.addCleanup(setattr, meet, "run", saved)
        self.assertEqual(meet.main(["--test", "https://meet.google.com/new"]), 0)
        self.assertEqual(meet.main(["https://meet.google.com/new"]), 2, "a real join needs a real meeting")
        self.assertEqual(meet.main(["--test", "https://evil.example/new"]), 2)
        self.assertEqual(ran_with, [("https://meet.google.com/new", True)])

    def test_the_test_join_leaves_and_closes_its_tab(self):
        import meet

        class Page:
            closed = False

            def close(self):
                Page.closed = True

        class FakeMeet(meet.Meet):
            def __init__(self, state, in_call):
                self.state, self.in_call, self.clicked = state, in_call, []

            def visible(self, words):
                return self.in_call

            def click(self, words):
                self.clicked.append(words.pattern)
                return True

            def done(self, why, say):
                return why
        joined = FakeMeet("joining", True)
        self.assertEqual(meet.test_join(joined, Page(), wait=lambda s: None), "test_joined")
        self.assertEqual(joined.clicked, [meet.LEAVE.pattern])
        self.assertTrue(Page.closed)
        self.assertEqual(meet.test_join(FakeMeet("waiting", False), Page(), wait=lambda s: None), "test_waiting")
        ticks = iter(range(0, 1000, 10))
        self.assertEqual(meet.test_join(FakeMeet("joining", False), Page(), wait=lambda s: None, clock=lambda: next(ticks)), "page_changed")


if __name__ == "__main__":
    unittest.main()
