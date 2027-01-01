"""The desk doctor in the live view (docs/desk.md, "The desk doctor"): the
desk's own lines with the two screens' VNC handshakes the view makes itself,
against a stand-in desk; the page's panel in Node."""

from __future__ import annotations

import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

import deskview  # noqa: E402
import test_deskview as base  # noqa: E402 - the stand-in store and screens


class Desk(http.server.BaseHTTPRequestHandler):
    asked: list = []
    answer = 200

    def log_message(self, *_a):
        pass

    def do_GET(self):
        if not self.path.startswith("/doctor") or Desk.answer == 404:
            self.send_error(404)
            return
        Desk.asked.append(self.path)
        raw = json.dumps({"schema": 1, "ok": False, "checks": [
            {"id": "display", "ok": True, "line": "The desk's display is up (1920×1080)."},
            {"id": "seat", "ok": False, "line": "No Google account is signed in in the desk's Chrome.",
             "fix": "An owner signs it in: `bromigos desk sign-in --company <name>`."},
            {"id": "junk", "ok": "maybe", "line": "an ok that is not one", "extra": "dropped"},
            "not a line"]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def silent_screen():
    """A screen server that takes the connection and says nothing (a hung x11vnc)."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    held = []

    def run():
        while True:
            try:
                held.append(listener.accept()[0])
            except OSError:
                return
    threading.Thread(target=run, daemon=True).start()
    return listener


class DoctorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = base.serve(base.Store)
        cls.desk = base.serve(Desk)
        cls.view_vnc = base.vnc_stand_in(b"RFB 003.008\n")
        cls.control_vnc = silent_screen()
        cls.config = deskview.Config({
            "tenant": "bromigos", "store": f"http://127.0.0.1:{cls.store.server_address[1]}", "origin": "https://desk.example",
            "desk": {"host": "127.0.0.1", "status_port": cls.desk.server_address[1], "view_port": cls.view_vnc.getsockname()[1],
                     "control_port": cls.control_vnc.getsockname()[1], "seat": "seat@example.com"},
            "state_dir": tempfile.mkdtemp(), "secure_cookie": False})
        cls.server = deskview.serve(cls.config, host="127.0.0.1", port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        for one in (cls.server, cls.store, cls.desk):
            one.shutdown()
            one.server_close()
        cls.view_vnc.close()
        cls.control_vnc.close()

    request = base.ViewTest.request
    sign_in = base.ViewTest.sign_in

    def test_one_list_with_the_screens_and_a_fix_for_each_red_line(self):
        Desk.asked = []
        _s, _d, member = self.sign_in(base.MEMBER_TOKEN)
        status, report, _ = self.request("GET", "/api/doctor", cookie=member)
        self.assertEqual(status, 200)
        self.assertEqual([c["id"] for c in report["checks"]], ["desk", "view", "wheel", "display", "seat", "junk"])
        self.assertFalse(report["ok"])
        by = {c["id"]: c for c in report["checks"]}
        self.assertTrue(by["view"]["ok"], "the watching screen greets as an RFB server")
        self.assertEqual(by["wheel"]["ok"], False, "a port that is open but says nothing is red")
        self.assertIn("does not answer a VNC handshake", by["wheel"]["line"])
        self.assertIn("Stop and start the desk", by["wheel"]["fix"])
        self.assertEqual(by["seat"]["fix"], "An owner signs it in: `bromigos desk sign-in --company bromigos`.", "the company named in the fix")
        self.assertNotIn("ok", by["junk"], "an ok that is not one is dropped")
        self.assertNotIn("extra", by["junk"])
        self.assertEqual(Desk.asked, ["/doctor?seat=seat%40example.com"], "the seat from the view's settings")

    def test_the_test_join_is_an_owners(self):
        Desk.asked = []
        _s, _d, member = self.sign_in(base.MEMBER_TOKEN)
        self.assertEqual(self.request("GET", "/api/doctor?meet=test", cookie=member)[0], 403)
        _s, _d, owner = self.sign_in(base.OWNER_TOKEN)
        self.assertEqual(self.request("GET", "/api/doctor?meet=test", cookie=owner)[0], 200)
        self.assertEqual(Desk.asked, ["/doctor?seat=seat%40example.com&meet=test"])

    def test_the_apps_view_reads_it_too(self):
        sid = self.server.RequestHandlerClass.view.signins.add(None, "sub-member", "member", kind="view", seconds=60)
        status, report, _ = self.request("GET", "/api/doctor", cookie=f"deskview={sid}")
        self.assertEqual((status, report["checks"][0]["id"]), (200, "desk"))
        self.assertEqual(self.request("GET", "/api/doctor")[0], 401)

    def test_a_desk_that_is_not_running_or_from_before(self):
        _s, _d, member = self.sign_in(base.MEMBER_TOKEN)
        Desk.answer = 404
        self.addCleanup(setattr, Desk, "answer", 200)
        report = self.request("GET", "/api/doctor", cookie=member)[1]
        self.assertEqual([c["id"] for c in report["checks"]], ["desk", "view", "wheel"])
        port = self.config.status_port
        self.config.status_port = 1
        self.addCleanup(setattr, self.config, "status_port", port)
        report = self.request("GET", "/api/doctor", cookie=member)[1]
        self.assertEqual([(c["id"], c["ok"]) for c in report["checks"]], [("desk", False)])
        self.assertIn("BRODEC's Desk tab", report["checks"][0]["fix"])

    def test_the_handshake_reads_the_banner_not_just_the_port(self):
        self.assertTrue(deskview.vnc_handshake("127.0.0.1", self.view_vnc.getsockname()[1]))
        self.assertFalse(deskview.vnc_handshake("127.0.0.1", self.control_vnc.getsockname()[1], seconds=0.3))
        talker = base.vnc_stand_in(b"HTTP/1.1 400\r\n")
        self.addCleanup(talker.close)
        self.assertFalse(deskview.vnc_handshake("127.0.0.1", talker.getsockname()[1]))
        self.assertFalse(deskview.vnc_handshake("127.0.0.1", 1))


@unittest.skipUnless(shutil.which("node"), "the page runs in Node here")
class PanelTest(unittest.TestCase):
    def run_page(self, role: str) -> dict:
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        os.makedirs(os.path.join(root, "novnc", "core"))
        shutil.copy(os.path.join(HERE, "..", "static", "view.js"), os.path.join(root, "view.js"))
        shutil.copy(os.path.join(HERE, "js", "rfb_stand_in.js"), os.path.join(root, "novnc", "core", "rfb.js"))
        with open(os.path.join(root, "package.json"), "w") as handle:
            json.dump({"type": "module"}, handle)
        done = subprocess.run(["node", os.path.join(HERE, "js", "doctor.mjs"), "file://" + os.path.join(root, "view.js"), role],
                              capture_output=True, text=True, timeout=60, cwd=root)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout.strip().splitlines()[-1])

    def test_the_panel_lists_each_line_and_its_fix(self):
        seen = self.run_page("owner")
        # The guided step reads the doctor too (docs/desk.md, "Take over and hand back"); the test join is asked once.
        self.assertEqual(seen["asked"][0], "/api/doctor")
        self.assertEqual([a for a in seen["asked"] if a != "/api/doctor"], ["/api/doctor?meet=test"])
        self.assertEqual(seen["title"], "1 part of the desk needs a fix")
        self.assertEqual(seen["rows"], [["ok", "The desk's display is up (1920×1080)."],
                                        ["red", "No Google account is signed in in the desk's Chrome.", "Fix: Sign the seat in."]])
        self.assertFalse(seen["meet_hidden"], "an owner may ask for the test join")

    def test_a_member_has_no_test_join(self):
        self.assertTrue(self.run_page("member")["meet_hidden"])


if __name__ == "__main__":
    unittest.main()
