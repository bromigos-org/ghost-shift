"""Take over and hand back in the live view (docs/desk.md, "Take over and
hand back"): an owner's take and hand-back reach the desk with who they are
and the outcome; nobody else's do; a wheel whose last control screen closed
is handed back by itself, as "left"."""

from __future__ import annotations

import http.server
import json
import os
import sys
import tempfile
import threading
import time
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

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if not self.path.startswith("/wheel/") or Desk.answer == 404:
            self.send_error(404)
            return
        Desk.asked.append((self.path, body))
        raw = json.dumps({"ok": True, "held": self.path == "/wheel/take", **({"seat": "signed_in"} if self.path == "/wheel/done" else {})}).encode()
        self.send_response(Desk.answer)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class HandBackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = base.serve(base.Store)
        cls.desk = base.serve(Desk)
        cls.view_vnc = base.vnc_stand_in(b"RFB 003.008\n")
        cls.control_vnc = base.vnc_stand_in(b"RFB 003.008\n")
        cls.config = deskview.Config({
            "tenant": "bromigos", "store": f"http://127.0.0.1:{cls.store.server_address[1]}", "origin": "https://desk.example",
            "desk": {"host": "127.0.0.1", "status_port": cls.desk.server_address[1], "view_port": cls.view_vnc.getsockname()[1],
                     "control_port": cls.control_vnc.getsockname()[1]},
            "state_dir": tempfile.mkdtemp(), "secure_cookie": False})
        cls.server = deskview.serve(cls.config, host="127.0.0.1", port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_address[1]
        cls.view = cls.server.RequestHandlerClass.view

    @classmethod
    def tearDownClass(cls):
        for one in (cls.server, cls.store, cls.desk):
            one.shutdown()
            one.server_close()
        cls.view_vnc.close()
        cls.control_vnc.close()

    request = base.ViewTest.request
    sign_in = base.ViewTest.sign_in
    websocket = base.ViewTest.websocket

    def setUp(self):
        Desk.asked, Desk.answer = [], 200
        self.view.wheel_held = False

    def test_an_owner_takes_over_and_hands_back(self):
        _s, _d, owner = self.sign_in(base.OWNER_TOKEN)
        self.assertEqual(self.request("POST", "/api/wheel/take", {}, cookie=owner)[:2], (200, {"ok": True}))
        self.assertTrue(self.view.wheel_held)
        status, data, _ = self.request("POST", "/api/wheel/done", {"outcome": "failed"}, cookie=owner)
        self.assertEqual((status, data), (200, {"ok": True, "seat": "signed_in"}))
        self.assertEqual(Desk.asked, [("/wheel/take", {"by": "An owner"}), ("/wheel/done", {"outcome": "failed"})])
        self.assertFalse(self.view.wheel_held)
        self.assertEqual(self.request("POST", "/api/wheel/done", {"outcome": "timed_out"}, cookie=owner)[0], 400, "done or failed only")

    def test_an_apps_wheel_grant_may_and_nobody_else(self):
        wheel = self.view.signins.add(None, "sub-owner", "owner", kind="wheel", seconds=60)
        self.assertEqual(self.request("POST", "/api/wheel/take", {}, cookie=f"deskview={wheel}")[0], 200)
        view = self.view.signins.add(None, "sub-owner", "owner", kind="view", seconds=60)
        _s, _d, member = self.sign_in(base.MEMBER_TOKEN)
        _s, _d, owner = self.sign_in(base.OWNER_TOKEN)
        for cookie in (f"deskview={view}", member):
            self.assertEqual(self.request("POST", "/api/wheel/take", {}, cookie=cookie)[0], 403)
        self.assertEqual(self.request("POST", "/api/wheel/take", {})[0], 401)
        self.assertEqual(self.request("POST", "/api/wheel/take", {}, cookie=owner, origin="https://evil.example")[0], 403)
        self.assertEqual(len(Desk.asked), 1)

    def test_a_desk_from_before_or_away(self):
        _s, _d, owner = self.sign_in(base.OWNER_TOKEN)
        Desk.answer = 404
        self.assertEqual(self.request("POST", "/api/wheel/take", {}, cookie=owner)[0], 501)
        self.assertFalse(self.view.wheel_held)
        port = self.config.status_port
        self.config.status_port = 1
        self.addCleanup(setattr, self.config, "status_port", port)
        self.assertEqual(self.request("POST", "/api/wheel/take", {}, cookie=owner)[0], 503)

    def test_a_wheel_left_open_is_handed_back_once_its_screen_closes(self):
        saved = deskview.WHEEL_LEFT_SECONDS
        deskview.WHEEL_LEFT_SECONDS = 0.3
        self.addCleanup(setattr, deskview, "WHEEL_LEFT_SECONDS", saved)
        _s, _d, owner = self.sign_in(base.OWNER_TOKEN)
        self.request("POST", "/api/wheel/take", {}, cookie=owner)
        ticket = self.request("POST", "/api/wheel/ticket", {}, cookie=owner)[1]["ticket"]
        sock, head, _k = self.websocket(owner, f"control&ticket={ticket}")
        self.assertIn("101", head.split("\r\n")[0])
        time.sleep(0.6)
        self.assertEqual([p for p, _b in Desk.asked], ["/wheel/take"], "not while the screen is open")
        sock.close()
        deadline = time.time() + 5
        while time.time() < deadline and len(Desk.asked) < 2:
            time.sleep(0.05)
        self.assertEqual(Desk.asked[-1], ("/wheel/done", {"outcome": "left"}))
        self.assertFalse(self.view.wheel_held)

    def test_a_wheel_handed_back_is_not_handed_back_again(self):
        saved = deskview.WHEEL_LEFT_SECONDS
        deskview.WHEEL_LEFT_SECONDS = 0.2
        self.addCleanup(setattr, deskview, "WHEEL_LEFT_SECONDS", saved)
        _s, _d, owner = self.sign_in(base.OWNER_TOKEN)
        self.request("POST", "/api/wheel/take", {}, cookie=owner)
        ticket = self.request("POST", "/api/wheel/ticket", {}, cookie=owner)[1]["ticket"]
        sock, head, _k = self.websocket(owner, f"control&ticket={ticket}")
        self.assertIn("101", head.split("\r\n")[0])
        self.request("POST", "/api/wheel/done", {"outcome": "done"}, cookie=owner)
        sock.close()
        time.sleep(0.8)
        self.assertEqual([b for _p, b in Desk.asked], [{"by": "An owner"}, {"outcome": "done"}])


if __name__ == "__main__":
    unittest.main()
