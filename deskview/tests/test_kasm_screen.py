"""The live view against KasmVNC (docs/desk-always-on.md, "The screen"): the
view opens KasmVNC's one WebSocket as its `viewer` to watch and its `pilot`
for the wheel, with HTTP Basic and an Origin (KasmVNC refuses an upgrade
without one), and carries the screen's bytes both ways. A stand-in KasmVNC
holds it to that."""

from __future__ import annotations

import base64
import hashlib
import http.client
import http.server
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import deskview  # noqa: E402

OWNER_TOKEN = "owner-token-" + "a" * 30
MEMBER_TOKEN = "member-token-" + "b" * 30
ORIGIN = "https://desk.example.org"
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
PASSWORDS = {"viewer": "viewer-password-1", "pilot": "pilot-password-2"}


class Store(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        token = (self.headers.get("Authorization") or "")[len("Bearer "):]
        who = {OWNER_TOKEN: ("sub-owner", "owner"), MEMBER_TOKEN: ("sub-member", "member")}.get(token)
        raw = json.dumps({"schema": 1, "sub": who[0], "tenants": [{"slug": "bromigos", "role": who[1]}]} if who else {}).encode()
        self.send_response(200 if who and self.path == "/v1/me" else 401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        self.do_GET()


def server_frame(payload: bytes, opcode: int = 0x2, fin: bool = True) -> bytes:
    size = len(payload)
    head = bytes([(0x80 if fin else 0) | opcode])
    if size < 126:
        head += bytes([size])
    elif size < 1 << 16:
        head += bytes([126]) + struct.pack("!H", size)
    else:
        head += bytes([127]) + struct.pack("!Q", size)
    return head + payload


def read_masked(sock) -> tuple[int, bytes]:
    first, second = sock.recv(1)[0], sock.recv(1)[0]
    assert second & 0x80, "a client's frame is masked"
    size = second & 0x7F
    if size == 126:
        size = struct.unpack("!H", sock.recv(2))[0]
    elif size == 127:
        size = struct.unpack("!Q", sock.recv(8))[0]
    mask = sock.recv(4)
    data = b""
    while len(data) < size:
        data += sock.recv(size - len(data))
    return first & 0x0F, bytes(b ^ mask[i % 4] for i, b in enumerate(data))


class Kasm:
    """A stand-in KasmVNC: upgrades only with an Origin and a known user's
    Basic, then says the RFB banner (in two fragments, after a ping) and
    echoes each frame back with the user's name in front."""

    def __init__(self):
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        self.seen: list = []
        self.pongs: list = []
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                head += conn.recv(4096)
            lines = head.split(b"\r\n\r\n")[0].decode().split("\r\n")
            headers = {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l}
            self.seen.append((lines[0], headers))
            user = ""
            if headers.get("authorization", "").startswith("Basic "):
                name, _, password = base64.b64decode(headers["authorization"][6:]).decode().partition(":")
                user = name if PASSWORDS.get(name) == password else ""
            if not headers.get("origin"):
                conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            if not user:
                conn.sendall(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n")
                return
            accept = base64.b64encode(hashlib.sha1((headers["sec-websocket-key"] + GUID).encode()).digest()).decode()
            conn.sendall((f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Accept: {accept}\r\nSec-WebSocket-Protocol: binary\r\n\r\n").encode()
                         + server_frame(b"hi", 0x9) + server_frame(b"RFB 003", 0x2, fin=False) + server_frame(b".008\n", 0x0))
            while True:
                opcode, payload = read_masked(conn)
                if opcode == 0xA:
                    self.pongs.append(payload)
                    continue
                if opcode == 0x8:
                    return
                conn.sendall(server_frame(user.encode() + b":" + payload))
        except (OSError, AssertionError, IndexError):
            pass
        finally:
            conn.close()

    def close(self):
        self.listener.close()


class KasmView(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Store)
        threading.Thread(target=cls.store.serve_forever, daemon=True).start()
        cls.kasm = Kasm()
        cls.secrets = tempfile.mkdtemp()
        for user, password in PASSWORDS.items():
            with open(os.path.join(cls.secrets, user), "w", encoding="utf-8") as handle:
                handle.write(password + "\n")
        config = deskview.Config({
            "tenant": "bromigos", "store": f"http://127.0.0.1:{cls.store.server_address[1]}", "origin": ORIGIN, "state_dir": tempfile.mkdtemp(),
            "secure_cookie": False,
            "desk": {"host": "127.0.0.1", "status_port": 1, "screen": "kasm", "kasm_port": cls.kasm.port, "kasm_dir": cls.secrets}})
        cls.server = deskview.serve(config, host="127.0.0.1", port=0)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.store.shutdown()
        cls.kasm.close()

    def sign_in(self, token):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/signin", json.dumps({"token": token}), {"Origin": ORIGIN, "Content-Type": "application/json"})
        answer = conn.getresponse()
        answer.read()
        cookie = (answer.getheader("Set-Cookie") or "").split(";")[0]
        conn.close()
        self.assertTrue(cookie, "signed in")
        return cookie

    def ticket(self, cookie):
        """A control screen's ticket, as the page asks for one (POST /api/wheel/ticket)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/wheel/ticket", "{}", {"Origin": ORIGIN, "Content-Type": "application/json", "Cookie": cookie})
        answer = conn.getresponse()
        body = json.loads(answer.read() or b"{}")
        conn.close()
        return answer.status, body.get("ticket", "")

    def websocket(self, cookie, mode, ticket=""):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f"GET /ws?mode={mode}{'&ticket=' + ticket if ticket else ''} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                      f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: binary\r\nOrigin: {ORIGIN}\r\nCookie: {cookie}\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(4096)
            if not chunk:
                break
            head += chunk
        head, _, rest = head.partition(b"\r\n\r\n")
        return sock, int(head.split(b" ")[1]), rest

    def read_server_frame(self, sock, rest=b""):
        buffer = bytearray(rest)

        def take(n):
            while len(buffer) < n:
                buffer.extend(sock.recv(4096))
            out = bytes(buffer[:n])
            del buffer[:n]
            return out
        first, second = take(2)
        size = second & 0x7F
        if size == 126:
            size = struct.unpack("!H", take(2))[0]
        return first & 0x0F, take(size), bytes(buffer)

    def client_frame(self, payload: bytes) -> bytes:
        mask = os.urandom(4)
        return bytes([0x82, 0x80 | len(payload)]) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

    def test_watching_is_the_viewer_and_the_wheel_the_pilot(self):
        for token, mode, user in ((MEMBER_TOKEN, "view", "viewer"), (OWNER_TOKEN, "control", "pilot")):
            cookie = self.sign_in(token)
            ticket = ""
            if mode == "control":
                status, ticket = self.ticket(cookie)
                self.assertEqual(status, 200, "the wheel's ticket")
            sock, status, rest = self.websocket(cookie, mode, ticket)
            self.assertEqual(status, 101, mode)
            opcode, banner, rest = self.read_server_frame(sock, rest)
            self.assertEqual((opcode, banner), (0x2, b"RFB 003.008\n"), "a fragmented message arrives whole")
            sock.sendall(self.client_frame(b"RFB 003.008\n"))
            _opcode, echoed, _ = self.read_server_frame(sock, rest)
            self.assertEqual(echoed, user.encode() + b":RFB 003.008\n")
            sock.close()
            line, headers = self.kasm.seen[-1]
            self.assertEqual(line, "GET /websockify HTTP/1.1")
            self.assertEqual(headers["origin"], f"http://127.0.0.1:{self.kasm.port}", "KasmVNC refuses an upgrade without an Origin")
            self.assertEqual(headers["sec-websocket-protocol"], "binary")
        self.assertIn(b"hi", self.kasm.pongs, "KasmVNC's ping is answered")

    def test_a_member_never_gets_the_pilot(self):
        sock, status, _ = self.websocket(self.sign_in(MEMBER_TOKEN), "control")
        sock.close()
        self.assertEqual(status, 403)

    def test_a_refused_password_is_said(self):
        with open(os.path.join(self.secrets, "viewer"), "w", encoding="utf-8") as handle:
            handle.write("wrong")
        try:
            sock, status, _ = self.websocket(self.sign_in(MEMBER_TOKEN), "view")
            sock.close()
            self.assertEqual(status, 502)
        finally:
            with open(os.path.join(self.secrets, "viewer"), "w", encoding="utf-8") as handle:
                handle.write(PASSWORDS["viewer"])

    def test_the_passwords_never_reach_the_browser(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", "/api/me", headers={"Origin": ORIGIN, "Cookie": self.sign_in(OWNER_TOKEN)})
        body = conn.getresponse().read().decode()
        conn.close()
        for password in PASSWORDS.values():
            self.assertNotIn(password, body)


class KasmConfig(unittest.TestCase):
    BASE = {"tenant": "bromigos", "store": "http://s", "origin": ORIGIN, "state_dir": "/tmp"}

    def test_x11vnc_by_default(self):
        config = deskview.Config({**self.BASE, "desk": {"host": "desk"}})
        self.assertEqual((config.screen, config.kasm_port, config.kasm_dir), ("x11vnc", 8444, "/kasm"))

    def test_only_the_two_screens(self):
        with self.assertRaises(SystemExit):
            deskview.Config({**self.BASE, "desk": {"host": "desk", "screen": "vnc"}})


if __name__ == "__main__":
    unittest.main()
