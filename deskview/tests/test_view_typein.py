"""Type into the desk in the live view (docs/desk.md, "Type into the desk"):
the text reaches the desk's `/type` exactly, for whoever may hold the wheel,
over the page's own channel, and is never logged, kept or echoed; the page's
password box in Node."""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

import deskview  # noqa: E402
import test_deskview as base  # noqa: E402 - the stand-in store

SECRET = "correct-horse-battery-staple-9"


class Desk(http.server.BaseHTTPRequestHandler):
    typed: list = []
    answer = 200

    def log_message(self, *_a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path != "/type" or Desk.answer == 404:
            self.send_error(404)
            return
        Desk.typed.append(body)
        raw = json.dumps({"ok": True, "via": "devtools"} if Desk.answer == 200 else {"ok": False, "error": "the desk could not type it"}).encode()
        self.send_response(Desk.answer)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class TypeInTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = base.serve(base.Store)
        cls.desk = base.serve(Desk)
        cls.state = tempfile.mkdtemp()
        cls.config = deskview.Config({
            "tenant": "bromigos", "store": f"http://127.0.0.1:{cls.store.server_address[1]}", "origin": "https://desk.example",
            "desk": {"host": "127.0.0.1", "status_port": cls.desk.server_address[1]}, "state_dir": cls.state, "secure_cookie": False})
        cls.server = deskview.serve(cls.config, host="127.0.0.1", port=0)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.port = cls.server.server_address[1]
        cls.view = cls.server.RequestHandlerClass.view

    @classmethod
    def tearDownClass(cls):
        for one in (cls.server, cls.store, cls.desk):
            one.shutdown()
            one.server_close()

    request = base.ViewTest.request
    sign_in = base.ViewTest.sign_in

    def setUp(self):
        Desk.typed, Desk.answer = [], 200

    def test_an_owner_types_into_the_desk_and_nothing_keeps_it(self):
        _s, _d, owner = self.sign_in(base.OWNER_TOKEN)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status, data, _ = self.request("POST", "/api/type", {"text": SECRET, "enter": True}, cookie=owner)
        self.assertEqual((status, data), (200, {"ok": True, "via": "devtools"}))
        self.assertEqual(Desk.typed, [{"text": SECRET, "enter": True}])
        self.assertIn('"event": "type"', out.getvalue())
        self.assertNotIn(SECRET, out.getvalue(), "never logged")
        self.assertNotIn(str(len(SECRET)), out.getvalue().split('"event": "type"')[1].split("\n")[0], "not even its length")
        for name in os.listdir(self.state):
            with open(os.path.join(self.state, name), encoding="utf-8") as handle:
                self.assertNotIn(SECRET, handle.read(), "never kept")

    def test_only_whoever_may_hold_the_wheel_from_this_page(self):
        wheel = self.view.signins.add(None, "sub-owner", "owner", kind="wheel", seconds=60)
        self.assertEqual(self.request("POST", "/api/type", {"text": "123456"}, cookie=f"deskview={wheel}")[0], 200)
        view = self.view.signins.add(None, "sub-owner", "owner", kind="view", seconds=60)
        _s, _d, member = self.sign_in(base.MEMBER_TOKEN)
        _s, _d, owner = self.sign_in(base.OWNER_TOKEN)
        for cookie in (f"deskview={view}", member):
            self.assertEqual(self.request("POST", "/api/type", {"text": "123456"}, cookie=cookie)[0], 403)
        self.assertEqual(self.request("POST", "/api/type", {"text": "123456"})[0], 401)
        self.assertEqual(self.request("POST", "/api/type", {"text": "123456"}, cookie=owner, origin="https://evil.example")[0], 403)
        self.assertEqual(len(Desk.typed), 1)

    def test_what_is_refused_and_a_desk_that_cannot(self):
        _s, _d, owner = self.sign_in(base.OWNER_TOKEN)
        for body in ({"text": ""}, {"text": "a" * 513}, {"text": 5}, {"text": "x", "enter": "yes"}):
            self.assertEqual(self.request("POST", "/api/type", body, cookie=owner)[0], 400, body)
        Desk.answer = 502
        status, data, _ = self.request("POST", "/api/type", {"text": SECRET}, cookie=owner)
        self.assertEqual(status, 502)
        self.assertNotIn(SECRET, json.dumps(data))
        Desk.answer = 404
        self.assertEqual(self.request("POST", "/api/type", {"text": SECRET}, cookie=owner)[0], 501, "a desk from before")
        port = self.config.status_port
        self.config.status_port = 1
        self.addCleanup(setattr, self.config, "status_port", port)
        self.assertEqual(self.request("POST", "/api/type", {"text": SECRET}, cookie=owner)[0], 503)


@unittest.skipUnless(shutil.which("node"), "the page runs in Node here")
class PageTest(unittest.TestCase):
    def test_the_box_shows_at_the_wheel_types_and_empties_and_keeps_nothing(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        os.makedirs(os.path.join(root, "novnc", "core"))
        shutil.copy(os.path.join(HERE, "..", "static", "view.js"), os.path.join(root, "view.js"))
        shutil.copy(os.path.join(HERE, "js", "rfb_stand_in.js"), os.path.join(root, "novnc", "core", "rfb.js"))
        with open(os.path.join(root, "package.json"), "w") as handle:
            json.dump({"type": "module"}, handle)
        done = subprocess.run(["node", os.path.join(HERE, "js", "typein.mjs"), "file://" + os.path.join(root, "view.js"), SECRET],
                              capture_output=True, text=True, timeout=60, cwd=root)
        self.assertEqual(done.returncode, 0, done.stderr)
        seen = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual((seen["hidden_watching"], seen["hidden_at_wheel"], seen["hidden_after"]), (True, False, True))
        self.assertEqual(seen["sent"], [["/api/type", {"text": SECRET, "enter": True}], ["/api/type", {"text": "654321", "enter": False}]])
        self.assertEqual(seen["box_when_sent"], "", "emptied before it is sent")
        self.assertEqual(seen["said"], "Typed into the desk.")
        self.assertFalse(seen["leaked"], "nowhere in the page, its storage or its console")
        self.assertNotIn(SECRET, done.stderr)


if __name__ == "__main__":
    unittest.main()
