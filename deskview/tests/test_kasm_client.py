"""Kasm's own client on a KasmVNC desk (docs/desk.md, "The screen on a
KasmVNC desk"): noVNC cannot drive KasmVNC, so the page embeds the client
the desk's KasmVNC serves itself, carried same-origin by the view under
/kasm/ (the view signs in as `viewer`; the browser never sees a password).
Watching loads it view-only on the viewer's socket; the wheel loads it on
the pilot's socket with its clipboard on, swapped without reloading.

The stand-in KasmVNC web server refuses what KasmVNC's own refuses: a file
without HTTP Basic of a user in its password file (401: KasmVNC's
`-KasmPasswordFile` users, as deskd writes them, desk/deskd.py
`kasm_passwords`), and a file it does not have (404)."""

from __future__ import annotations

import base64
import http.client
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "..", "static")
sys.path.insert(0, os.path.join(HERE, ".."))

import deskview  # noqa: E402

OWNER_TOKEN = "owner-token-" + "a" * 30
ORIGIN = "https://desk.example.org"
PASSWORDS = {"viewer": "viewer-password-1", "pilot": "pilot-password-2"}
CLIENT = {"/vnc.html": b"<!doctype html><title>KasmVNC</title>", "/dist/main.bundle.js": b"export {};",
          "/api/get_screenshot": b"\x89PNG"}


class Store(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        token = (self.headers.get("Authorization") or "")[len("Bearer "):]
        ok = token == OWNER_TOKEN and self.path == "/v1/me"
        raw = json.dumps({"schema": 1, "sub": "sub-owner", "tenants": [{"slug": "bromigos", "role": "owner"}]} if ok else {}).encode()
        self.send_response(200 if ok else 401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_POST = do_GET


class KasmWeb(http.server.BaseHTTPRequestHandler):
    """KasmVNC's web server, as the desk's Xvnc serves its client (-httpd)."""
    asked: list = []

    def log_message(self, *_a):
        pass

    def do_GET(self):
        basic = self.headers.get("Authorization") or ""
        user = ""
        if basic.startswith("Basic "):
            name, _, password = base64.b64decode(basic[6:]).decode().partition(":")
            user = name if PASSWORDS.get(name) == password else ""
        KasmWeb.asked.append((self.path, user))
        body = CLIENT.get(self.path)
        status = 401 if not user else 200 if body is not None else 404
        raw = body if status == 200 else b""
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def view_on(kasm_port: int, secrets: str, screen: str = "kasm"):
    store = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Store)
    threading.Thread(target=store.serve_forever, daemon=True).start()
    config = deskview.Config({
        "tenant": "bromigos", "store": f"http://127.0.0.1:{store.server_address[1]}", "origin": ORIGIN, "state_dir": tempfile.mkdtemp(),
        "secure_cookie": False,
        "desk": {"host": "127.0.0.1", "status_port": 1, "screen": screen, "kasm_port": kasm_port, "kasm_dir": secrets}})
    server = deskview.serve(config, host="127.0.0.1", port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return store, server


class Files(unittest.TestCase):
    """One view on the stand-in KasmVNC (the view's handler is shared: one view at a time)."""
    screen = "kasm"
    viewer_password = PASSWORDS["viewer"]

    @classmethod
    def setUpClass(cls):
        cls.kasm = http.server.ThreadingHTTPServer(("127.0.0.1", 0), KasmWeb)
        threading.Thread(target=cls.kasm.serve_forever, daemon=True).start()
        cls.secrets = tempfile.mkdtemp()
        for user, password in {**PASSWORDS, "viewer": cls.viewer_password}.items():
            with open(os.path.join(cls.secrets, user), "w", encoding="utf-8") as handle:
                handle.write(password + "\n")
        cls.store, cls.server = view_on(cls.kasm.server_address[1], cls.secrets, cls.screen)

    @classmethod
    def tearDownClass(cls):
        for server in (cls.server, cls.store, cls.kasm):
            server.shutdown()
            server.server_close()

    def setUp(self):
        KasmWeb.asked.clear()

    def call(self, path, cookie="", method="GET", body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        headers = {"Origin": ORIGIN, "Content-Type": "application/json", **({"Cookie": cookie} if cookie else {})}
        conn.request(method, path, body, headers)
        answer = conn.getresponse()
        raw = answer.read()
        conn.close()
        return answer, raw

    def sign_in(self):
        answer, _ = self.call("/api/signin", method="POST", body=json.dumps({"token": OWNER_TOKEN}))
        cookie = (answer.getheader("Set-Cookie") or "").split(";")[0]
        self.assertTrue(cookie)
        return cookie


class KasmClientFiles(Files):
    def test_the_client_comes_from_the_desk_signed_in_as_viewer(self):
        answer, raw = self.call("/kasm/vnc.html", self.sign_in())
        self.assertEqual(answer.status, 200)
        self.assertEqual(raw, CLIENT["/vnc.html"])
        self.assertEqual(answer.getheader("Content-Type"), "text/html; charset=utf-8")
        self.assertEqual(KasmWeb.asked, [("/vnc.html", "viewer")])
        # Framed by the view's own page alone; no password in what the browser gets.
        self.assertIn("frame-ancestors 'self'", answer.getheader("Content-Security-Policy"))
        self.assertNotIn(PASSWORDS["viewer"].encode(), raw)
        answer, raw = self.call("/kasm/dist/main.bundle.js", self.sign_in())
        self.assertEqual((answer.status, answer.getheader("Content-Type")), (200, "text/javascript; charset=utf-8"))

    def test_signed_out_gets_nothing_and_the_desk_is_not_asked(self):
        answer, _ = self.call("/kasm/vnc.html")
        self.assertEqual(answer.status, 401)
        self.assertEqual(KasmWeb.asked, [])

    def test_never_kasmvnc_api_a_folder_up_or_an_unknown_kind(self):
        cookie = self.sign_in()
        for path in ("/kasm/api/get_screenshot", "/kasm/websockify", "/kasm/../index.html", "/kasm/dist/../api/x.json",
                     "/kasm/Downloads/a.txt", "/kasm/vnc.exe", "/kasm/a%2f..%2fb.js"):
            answer, _ = self.call(path, cookie)
            self.assertEqual(answer.status, 404, path)
        self.assertEqual(KasmWeb.asked, [])

    def test_a_file_the_desk_lacks_is_not_found(self):
        answer, _ = self.call("/kasm/nothing.js", self.sign_in())
        self.assertEqual(answer.status, 404)

    def test_the_page_is_told_to_load_kasm_client(self):
        answer, raw = self.call("/api/desk", self.sign_in())
        self.assertEqual(answer.status, 200)
        self.assertEqual(json.loads(raw)["screen"], "kasm")


class KasmClientRefused(Files):
    viewer_password = "not-the-password"

    def test_a_password_the_desk_refuses_is_said(self):
        answer, raw = self.call("/kasm/vnc.html", self.sign_in())
        self.assertEqual(answer.status, 502)
        self.assertIn(b"refused the view's sign-in", raw)
        self.assertEqual(KasmWeb.asked, [("/vnc.html", "")])


class X11vncDesk(Files):
    screen = "x11vnc"

    def test_an_x11vnc_desk_has_no_kasm_client(self):
        answer, _ = self.call("/kasm/vnc.html", self.sign_in())
        self.assertEqual(answer.status, 404)
        self.assertEqual(KasmWeb.asked, [])

    def test_the_page_is_told_to_load_novnc(self):
        answer, raw = self.call("/api/desk", self.sign_in())
        self.assertEqual(json.loads(raw)["screen"], "x11vnc")


@unittest.skipUnless(shutil.which("node"), "the page runs in Node here")
class KasmClientPage(unittest.TestCase):
    seen: dict = {}

    @classmethod
    def setUpClass(cls):
        root = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(root, "novnc", "core"))
            shutil.copy(os.path.join(STATIC, "view.js"), os.path.join(root, "view.js"))
            shutil.copy(os.path.join(HERE, "js", "rfb_stand_in.js"), os.path.join(root, "novnc", "core", "rfb.js"))
            with open(os.path.join(root, "package.json"), "w") as handle:
                json.dump({"type": "module"}, handle)
            done = subprocess.run(["node", os.path.join(HERE, "js", "kasm_client.mjs"), "file://" + os.path.join(root, "view.js")],
                                  capture_output=True, text=True, timeout=60, cwd=root)
        finally:
            shutil.rmtree(root, ignore_errors=True)
        assert done.returncode == 0, done.stderr
        cls.seen = json.loads(done.stdout.strip().splitlines()[-1])

    def test_kasm_client_in_place_of_novnc(self):
        s = self.seen
        self.assertEqual(s["novnc_screens"], 0, s)
        self.assertEqual(s["novnc_screens_after"], 0, s)
        self.assertEqual(s["watch_src_path"], "/kasm/vnc.html")
        self.assertTrue(s["in_screen"], "the frame is in the page's screen area")

    def test_watching_is_view_only_on_the_viewer_socket_without_clipboard(self):
        w = self.seen["watch"]
        self.assertEqual(w["path"], "ws?mode=view")
        self.assertEqual((w["view_only"], w["autoconnect"], w["encrypt"], w["reconnect"], w["resize"]), ("1", "1", "1", "0", "scale"))
        self.assertEqual((w["clipboard_up"], w["clipboard_down"], w["clipboard_seamless"]), ("0", "0", "0"))
        self.assertEqual(self.seen["watch_allow"], "")
        self.assertEqual(self.seen["written_watching"], [])

    def test_the_picture_shows_only_on_its_own_frames_word(self):
        s = self.seen
        self.assertFalse(s["shown_before"], s)
        self.assertFalse(s["shown_after_stranger"], "a message from another origin is not heard")
        self.assertFalse(s["shown_after_other_window"], "nor one from another window")
        self.assertTrue(s["shown_after_connected"], s)

    def test_the_wheel_swaps_to_the_pilot_without_reloading(self):
        s = self.seen
        self.assertTrue(s["watch_removed"], s)
        self.assertEqual(s["frames_at_wheel"], 1, s)
        p = s["pilot"]
        self.assertEqual(p["path"], "ws?mode=control&ticket=tk1")
        self.assertEqual((p["view_only"], p["clipboard_up"], p["clipboard_down"], p["clipboard_seamless"]), ("0", "1", "1", "1"))
        self.assertEqual(s["pilot_allow"], "clipboard-read; clipboard-write")

    def test_clipboard_both_ways_at_the_wheel(self):
        s = self.seen
        self.assertEqual(s["written_at_wheel"], ["copied on the desk"], "the old frame is no longer heard")
        self.assertEqual(s["pilot_posted"], [[{"action": "clipboardsnd", "value": "from the clipboard"}, "https://desk.example"]])
        self.assertEqual(s["watch_posted"], [])

    def test_a_closed_pilot_socket_comes_back_with_a_fresh_ticket(self):
        a = self.seen["again"]
        self.assertIsNotNone(a)
        self.assertEqual(a["path"], "ws?mode=control&ticket=tk2")

    def test_handing_back_watches_again(self):
        s = self.seen
        self.assertEqual(s["frames_after"], 1, s)
        self.assertEqual(s["back"]["path"], "ws?mode=view")
        self.assertEqual((s["back"]["view_only"], s["back"]["clipboard_seamless"]), ("1", "0"))
        self.assertEqual(s["back_allow"], "")


if __name__ == "__main__":
    unittest.main()
