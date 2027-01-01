"""The desk's end-to-end check, the view's side (docs/desk-always-on.md,
"The check before every call"): the check identity's sign-in on the
in-cluster origin, its window on the desk, the wheel inside that window and
never outside it, the seat probe, the calendar read and the report to the
lead; and that nobody else gets any of it."""

from __future__ import annotations

import base64
import http.client
import http.server
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import deskview  # noqa: E402

CHECK_TOKEN = "check-token-" + "d" * 30
OWNER_TOKEN = "owner-token-" + "a" * 30
MEMBER_TOKEN = "member-token-" + "b" * 30
CHECK_SUB = "subdeskcheck0001"
CHECK_ORIGIN = "http://deskview.deskview-bromigos.svc.cluster.local:8095"
OWN_ORIGIN = "https://desk.example.org"


class Store(http.server.BaseHTTPRequestHandler):
    directions: list = []
    calendars: list = []

    def log_message(self, *_a):
        pass

    def _who(self):
        token = (self.headers.get("Authorization") or "")[len("Bearer "):]
        return {CHECK_TOKEN: (CHECK_SUB, "member"), OWNER_TOKEN: ("sub-owner", "owner"), MEMBER_TOKEN: ("sub-member", "member")}.get(token)

    def _send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        who = self._who()
        if who is None:
            return self._send(401, {})
        if self.path == "/v1/me":
            return self._send(200, {"schema": 1, "sub": who[0], "tenants": [{"slug": "bromigos", "role": who[1]}]})
        if self.path.startswith("/v1/calendar?"):
            Store.calendars.append(self.path)
            return self._send(200, {"items": [{"company": "bromigos", "kind": "call", "at": "2026-12-09T21:00:00Z", "title": "Founders call"},
                                              {"company": "bromigos", "kind": "due", "at": "2026-12-09T00:00:00Z", "title": "3 tickets due"}]})
        return self._send(404, {})

    def do_POST(self):
        who = self._who()
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if who is None:
            return self._send(401, {})
        if self.path == "/v1/t/bromigos/direction":
            Store.directions.append((who[0], body))
            return self._send(202, {"schema": 1, "status": "queued", "direction_id": "dir_1", "at": "2026-12-09T03:00:00Z"})
        return self._send(404, {})


class Desk(http.server.BaseHTTPRequestHandler):
    """The desk's status port, as far as the check uses it."""
    asked: list = []
    window = 90
    busy = ""

    def log_message(self, *_a):
        pass

    def _send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        Desk.asked.append(("GET", self.path))
        if self.path == "/status":
            return self._send(200, {"state": "ready", "mode": "service"})
        if self.path == "/check/read":
            return self._send(200, {"ok": True, "text": "deskcheck-abc"})
        return self._send(404, {})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        Desk.asked.append(("POST", self.path))
        if self.path == "/check/open":
            if Desk.busy:
                return self._send(409, {"ok": False, "error": Desk.busy})
            return self._send(200, {"ok": True, "window_s": Desk.window})
        if self.path == "/check/close":
            return self._send(200, {"ok": True})
        if self.path == "/check/seat":
            return self._send(200, {"ok": True, "seat": "signed_in"})
        return self._send(404, {})


def serve(handler) -> tuple[http.server.ThreadingHTTPServer, int]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def vnc_port() -> tuple[socket.socket, int]:
    """A stand-in screen server: the RFB banner, then it reads until closed."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)

    def serve_one(conn):
        try:
            conn.sendall(b"RFB 003.008\n")
            while conn.recv(4096):
                pass
        except OSError:
            pass
        conn.close()

    def accept():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=serve_one, args=(conn,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return listener, listener.getsockname()[1]


class CheckView(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store, store_port = serve(Store)
        cls.desk, desk_port = serve(Desk)
        cls.vnc, vnc = vnc_port()
        cls.dir = tempfile.mkdtemp()
        config = deskview.Config({
            "tenant": "bromigos", "store": f"http://127.0.0.1:{store_port}", "origin": OWN_ORIGIN, "state_dir": cls.dir,
            "desk": {"host": "127.0.0.1", "status_port": desk_port, "view_port": vnc, "control_port": vnc},
            "check": {"subs": [CHECK_SUB], "origin": CHECK_ORIGIN}})
        cls.server = deskview.serve(config, host="127.0.0.1", port=0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for server in (cls.server, cls.store, cls.desk):
            server.shutdown()
        cls.vnc.close()

    def setUp(self):
        Desk.asked.clear()
        Desk.window, Desk.busy = 90, ""
        Store.directions.clear()

    def request(self, method, path, body=None, origin=CHECK_ORIGIN, cookie=""):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Origin": origin} if origin else {}
        if cookie:
            headers["Cookie"] = cookie
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        conn.request(method, path, data, headers)
        answer = conn.getresponse()
        raw = answer.read()
        result = (answer.status, json.loads(raw) if raw.strip().startswith(b"{") else {}, answer.getheader("Set-Cookie") or "")
        conn.close()
        return result

    def sign_in(self, token=CHECK_TOKEN, origin=CHECK_ORIGIN):
        status, body, cookie = self.request("POST", "/api/signin", {"token": token}, origin=origin)
        return status, body, cookie.split(";")[0]

    def ticket(self, cookie, origin=CHECK_ORIGIN):
        """A control screen's ticket, as the page asks for one (POST /api/wheel/ticket)."""
        status, answer, _ = self.request("POST", "/api/wheel/ticket", {}, cookie=cookie, origin=origin)
        return status, answer.get("ticket", "")

    def websocket(self, cookie, mode, origin=CHECK_ORIGIN, ticket=""):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f"GET /ws?mode={mode}{'&ticket=' + ticket if ticket else ''} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                      f"Sec-WebSocket-Version: 13\r\nOrigin: {origin}\r\nCookie: {cookie}\r\n\r\n").encode())
        head = sock.recv(4096)
        return sock, int(head.split(b" ")[1])

    # -- the sign-in

    def test_the_check_signs_in_on_its_origin_with_a_cookie_for_http(self):
        status, body, cookie = self.request("POST", "/api/signin", {"token": CHECK_TOKEN})
        self.assertEqual((status, body.get("role")), (200, "member"))
        self.assertNotIn("Secure", cookie, "the in-cluster address is http: a Secure cookie would never come back")
        status, me, _ = self.request("GET", "/api/me", cookie=cookie.split(";")[0])
        self.assertEqual((status, me.get("check"), me.get("role")), (200, True, "member"))

    def test_nobody_else_signs_in_on_the_check_origin(self):
        for token in (OWNER_TOKEN, MEMBER_TOKEN):
            status, body, cookie = self.sign_in(token)
            self.assertEqual(status, 403, token)
            self.assertEqual(cookie, "")

    def test_only_the_checks_routes_answer_on_its_origin(self):
        _, _, cookie = self.sign_in()
        status, _, _ = self.request("POST", "/api/chat", {"text": "hello"}, cookie=cookie)
        self.assertEqual(status, 404)

    def test_a_person_on_the_page_is_not_the_check(self):
        _, _, cookie = self.sign_in(MEMBER_TOKEN, origin=OWN_ORIGIN)
        status, me, _ = self.request("GET", "/api/me", cookie=cookie, origin=OWN_ORIGIN)
        self.assertEqual(status, 200)
        self.assertNotIn("check", me)
        self.assertEqual(self.request("GET", "/api/check/calendar?from=2026-12-09T00:00:00Z&to=2026-12-10T00:00:00Z", cookie=cookie)[0], 403)
        _, _, owner = self.sign_in(OWNER_TOKEN, origin=OWN_ORIGIN)
        self.assertEqual(self.request("GET", "/api/check/read", cookie=owner)[0], 403, "an owner is not the check either")

    # -- the window and the wheel

    def test_the_wheel_only_inside_a_window_the_desk_opened(self):
        _, _, cookie = self.sign_in()
        self.assertEqual(self.ticket(cookie)[0], 403, "no window: no ticket")
        sock, status = self.websocket(cookie, "control")
        sock.close()
        self.assertEqual(status, 403, "no window: no wheel")
        sock, status = self.websocket(cookie, "view")
        sock.close()
        self.assertEqual(status, 101, "watching is a member's")
        self.assertEqual(self.request("GET", "/api/check/read", cookie=cookie)[0], 409)
        status, opened, _ = self.request("POST", "/api/check/open", {}, cookie=cookie)
        self.assertEqual((status, opened.get("ok")), (200, True))
        sock, status = self.websocket(cookie, "control")
        sock.close()
        self.assertEqual(status, 403, "inside the window, each control screen still needs its ticket")
        status, ticket = self.ticket(cookie)
        self.assertEqual(status, 200)
        sock, status = self.websocket(cookie, "control", ticket=ticket)
        sock.close()
        self.assertEqual(status, 101)
        sock, status = self.websocket(cookie, "control", ticket=ticket)
        sock.close()
        self.assertEqual(status, 403, "a ticket opens one control screen, once")
        status, read, _ = self.request("GET", "/api/check/read", cookie=cookie)
        self.assertEqual((status, read.get("text")), (200, "deskcheck-abc"))
        self.request("POST", "/api/check/close", {}, cookie=cookie)
        self.assertEqual(self.ticket(cookie)[0], 403, "closed: no ticket")
        sock, status = self.websocket(cookie, "control")
        sock.close()
        self.assertEqual(status, 403, "closed: no wheel")
        self.assertIn(("POST", "/check/open"), Desk.asked)
        self.assertIn(("POST", "/check/close"), Desk.asked)

    def test_the_wheel_ends_with_the_window(self):
        Desk.window = 1
        _, _, cookie = self.sign_in()
        self.request("POST", "/api/check/open", {}, cookie=cookie)
        sock, status = self.websocket(cookie, "control", ticket=self.ticket(cookie)[1])
        self.assertEqual(status, 101)
        sock.settimeout(6)
        started, ended = time.time(), False
        try:
            while time.time() - started < 6:
                if not sock.recv(4096):
                    ended = True
                    break
        except OSError:
            ended = True
        sock.close()
        self.assertTrue(ended, "the control connection is closed when the window ends")
        self.assertLess(time.time() - started, 5)

    def test_a_busy_desk_says_why(self):
        Desk.busy = "a call is on"
        _, _, cookie = self.sign_in()
        status, answer, _ = self.request("POST", "/api/check/open", {}, cookie=cookie)
        self.assertEqual((status, answer.get("error")), (409, "a call is on"))
        sock, status = self.websocket(cookie, "control")
        sock.close()
        self.assertEqual(status, 403)

    def test_the_wheel_is_still_an_owners_on_the_page(self):
        _, _, owner = self.sign_in(OWNER_TOKEN, origin=OWN_ORIGIN)
        status, ticket = self.ticket(owner, origin=OWN_ORIGIN)
        self.assertEqual(status, 200)
        sock, status = self.websocket(owner, "control", origin=OWN_ORIGIN, ticket=ticket)
        sock.close()
        self.assertEqual(status, 101)
        _, _, member = self.sign_in(MEMBER_TOKEN, origin=OWN_ORIGIN)
        self.assertEqual(self.ticket(member, origin=OWN_ORIGIN)[0], 403)
        sock, status = self.websocket(member, "control", origin=OWN_ORIGIN)
        sock.close()
        self.assertEqual(status, 403)

    # -- the seat, the calendar, the report

    def test_the_seat_probe(self):
        _, _, cookie = self.sign_in()
        status, answer, _ = self.request("POST", "/api/check/seat", {}, cookie=cookie)
        self.assertEqual((status, answer.get("seat")), (200, "signed_in"))

    def test_the_calendar_is_calls_and_meetings_only(self):
        _, _, cookie = self.sign_in()
        status, answer, _ = self.request("GET", "/api/check/calendar?from=2026-12-09T00:00:00Z&to=2026-12-10T02:00:00Z", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(answer["items"], [{"kind": "call", "at": "2026-12-09T21:00:00Z", "title": "Founders call"}])
        self.assertIn("companies=bromigos", Store.calendars[-1])
        self.assertEqual(self.request("GET", "/api/check/calendar?from=yesterday&to=now", cookie=cookie)[0], 400)

    def test_the_report_goes_to_the_lead_in_the_companys_channel(self):
        _, _, cookie = self.sign_in()
        status, _, _ = self.request("POST", "/api/check/report", {"key": "a" * 32, "text": "VECTOR's desk check failed.\n- seat: signed_out"},
                                    cookie=cookie)
        self.assertEqual(status, 202)
        sub, body = Store.directions[-1]
        self.assertEqual(sub, CHECK_SUB)
        self.assertEqual(body["target"], {"kind": "company"})
        self.assertNotIn("to", body, "for the lead")
        self.assertEqual(body["device"], {"id": "desk-check", "surface": "board"})
        self.assertEqual(self.request("POST", "/api/check/report", {"key": "nope", "text": "x"}, cookie=cookie)[0], 400)
        self.assertEqual(self.request("POST", "/api/check/report", {"key": "a" * 32, "text": "x" * 1501}, cookie=cookie)[0], 400)


class CheckConfig(unittest.TestCase):
    BASE = {"tenant": "bromigos", "store": "http://s", "origin": OWN_ORIGIN, "state_dir": "/tmp", "desk": {"host": "desk"}}

    def test_off_by_default(self):
        config = deskview.Config(dict(self.BASE))
        self.assertEqual((config.check_subs, config.check_origin), (frozenset(), ""))

    def test_refuses_what_is_not_a_check(self):
        for check in ({"subs": "one"}, {"subs": ["bad sub!"]}, {"origin": "https://desk.example.org"}, {"origin": "javascript:x"},
                      {"channel": {"kind": "goal", "goal": "O1"}}):
            with self.assertRaises(SystemExit, msg=check):
                deskview.Config({**self.BASE, "check": check})


if __name__ == "__main__":
    unittest.main()
