"""VECTOR's desk keeps the model away from what only deskd holds (docs/desk.md,
"The model's own user"; docs/agent-seat-sso.md, "What the model cannot reach").

  * The model (the Claude CLI and every tool it runs) is another OS user,
    which cannot read the grants, Chrome's profile, the display's cookie or
    deskd's folder, and cannot reach Chrome's DevTools: proved for real, as
    another user, when this machine lets the test be one (root, or a user
    namespace with more than one user); skipped otherwise.
  * Chrome opens no debugging port: DevTools is a pipe deskd holds, shared
    with deskd's own helpers through a WebSocket only deskd's user may open;
    Playwright works through it (with Chrome and Playwright here).
  * deskd's API: only the model's user, only the listed actions, an audit
    line per call; `save` and `show` take only the model's own files;
    `type` and `click` keep away from the browser's developer tools; the
    ghosts tool's broker calls go through deskd, on its own routes only.
"""

from __future__ import annotations

import base64
import http.server
import json
import os
import pwd
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))

import deskd  # noqa: E402
import devtools  # noqa: E402
import ghosts_mcp  # noqa: E402
import modeluser  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def read(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


class FakeChrome:
    """Chrome's side of --remote-debugging-pipe, enough for the hub: each
    command is answered at once; attachToBrowserTarget makes a session."""

    def __init__(self):
        to_chrome_r, self.to_chrome_w = os.pipe()
        self.from_chrome_r, from_chrome_w = os.pipe()
        self.r, self.w = to_chrome_r, from_chrome_w
        self.seen: list = []
        self.sessions = 0
        threading.Thread(target=self._serve, daemon=True).start()

    def hub(self) -> devtools.Hub:
        return devtools.Hub(self.to_chrome_w, self.from_chrome_r)

    def _send(self, message: dict) -> None:
        os.write(self.w, json.dumps(message).encode() + b"\0")

    def _serve(self) -> None:
        buffer = b""
        while True:
            try:
                chunk = os.read(self.r, 65536)
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            while b"\0" in buffer:
                raw, buffer = buffer.split(b"\0", 1)
                message = json.loads(raw)
                self.seen.append(message)
                method, number, session = message["method"], message["id"], message.get("sessionId")
                if method == "Target.attachToBrowserTarget":
                    self.sessions += 1
                    result = {"sessionId": f"B{self.sessions}"}
                elif method == "Target.attachToTarget":
                    self.sessions += 1
                    result = {"sessionId": f"P{self.sessions}"}
                    # As Chrome does: the new session is also announced on the asking session.
                    event = {"method": "Target.attachedToTarget", "params": {"sessionId": result["sessionId"], "targetInfo": {}}}
                    if session:
                        event["sessionId"] = session
                    self._send(event)
                elif method == "Browser.getVersion":
                    result = {"product": "Chrome/1.0"}
                elif method == "Target.createTarget":
                    result = {"targetId": "T1"}
                elif method == "Target.getTargets":
                    result = {"targetInfos": [{"targetId": "T1", "type": "page", "url": "https://myaccount.google.com/", "title": "Account"},
                                              {"targetId": "W1", "type": "service_worker", "url": "x", "title": ""}]}
                else:
                    result = {"echo": method}
                answer = {"id": number, "result": result}
                if session:
                    answer["sessionId"] = session
                self._send(answer)


class WebSocket:
    """A minimal client: the upgrade, then text frames (masked, as a client must)."""

    def __init__(self, url: str, origin: str = ""):
        from urllib.parse import urlsplit
        parts = urlsplit(url)
        self.sock = socket.create_connection((parts.hostname, parts.port), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        extra = f"Origin: {origin}\r\n" if origin else ""
        self.sock.sendall((f"GET {parts.path} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n{extra}"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            try:
                chunk = self.sock.recv(1024)
            except ConnectionError:
                chunk = b""
            if not chunk:
                break
            head += chunk
        self.status = head.split(b" ", 2)[1].decode() if head else "closed"

    def send(self, message: dict) -> None:
        payload = json.dumps(message).encode()
        mask = os.urandom(4)
        n = len(payload)
        head = bytes([0x81, 0x80 | n]) if n < 126 else bytes([0x81, 0x80 | 126]) + n.to_bytes(2, "big")
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def recv(self) -> dict:
        kind, payload = devtools._read_message(self.sock)
        return json.loads(payload)

    def close(self) -> None:
        self.sock.close()


class DevToolsHub(unittest.TestCase):
    def setUp(self):
        self.chrome = FakeChrome()
        self.hub = self.chrome.hub()
        self.addCleanup(self.hub.stop)

    def test_deskd_itself_opens_and_lists_tabs_over_the_pipe(self):
        self.assertEqual(self.hub.version()["product"], "Chrome/1.0")
        self.assertEqual(self.hub.new_tab("https://example.org/"), "T1")
        self.assertEqual([t["id"] for t in self.hub.tabs()], ["T1"], "pages only")
        with mock.patch.object(deskd, "DEVTOOLS", self.hub):
            self.assertEqual(deskd.browser_tabs()[0]["url"], "https://myaccount.google.com/")

    def test_each_helper_has_its_own_browser_session_and_ids(self):
        url = self.hub.serve()
        one, two = WebSocket(url), WebSocket(url)
        self.addCleanup(one.close)
        self.addCleanup(two.close)
        self.assertEqual((one.status, two.status), ("101", "101"))
        one.send({"id": 1, "method": "Browser.getVersion"})
        two.send({"id": 1, "method": "Browser.getVersion"})
        self.assertEqual(one.recv(), {"id": 1, "result": {"product": "Chrome/1.0"}}, "its own id back, no session of the hub's")
        self.assertEqual(two.recv()["id"], 1)
        sent = [m for m in self.chrome.seen if m["method"] == "Browser.getVersion"]
        self.assertEqual(sorted(m["sessionId"] for m in sent), ["B1", "B2"], "each on a browser session of its own")
        self.assertEqual(len({m["id"] for m in sent}), 2, "renumbered on the pipe")
        # A page session one helper made is its own: the other cannot use it.
        one.send({"id": 2, "method": "Target.attachToTarget", "params": {"targetId": "T1", "flatten": True}})
        event = one.recv()
        self.assertEqual(event["method"], "Target.attachedToTarget")
        self.assertNotIn("sessionId", event, "on its browser session, which it sees as its root")
        page = one.recv()["result"]["sessionId"]
        two.send({"id": 2, "method": "Runtime.evaluate", "sessionId": page})
        self.assertIn("not found", two.recv()["error"]["message"])
        one.send({"id": 3, "method": "Runtime.evaluate", "sessionId": page})
        self.assertEqual(one.recv(), {"id": 3, "result": {"echo": "Runtime.evaluate"}, "sessionId": page})

    def test_a_helper_never_closes_the_desks_browser(self):
        client = WebSocket(self.hub.serve())
        self.addCleanup(client.close)
        client.send({"id": 7, "method": "Browser.close"})
        self.assertEqual(client.recv(), {"id": 7, "result": {}})
        client.send({"id": 8, "method": "Target.exposeDevToolsProtocol", "params": {"targetId": "T1"}})
        self.assertIn("error", client.recv())
        self.assertFalse([m for m in self.chrome.seen if m["method"] in ("Browser.close", "Target.exposeDevToolsProtocol")])

    def test_only_deskd_with_the_secret_and_no_browser_origin(self):
        url = self.hub.serve()
        self.assertEqual(WebSocket(url.rsplit("/", 1)[0] + "/guess").status, "403")
        self.assertEqual(WebSocket(url, origin="http://127.0.0.1:8770").status, "403", "a page's own script")
        with mock.patch.object(modeluser, "peer_uid", return_value=os.geteuid() + 1):
            self.assertEqual(WebSocket(url).status, "closed", "another OS user: closed before a word")
        self.assertEqual(self.hub.refused, 3)
        self.assertEqual(WebSocket(url).status, "101")


    def test_deskds_own_readers_go_over_the_pipe_and_never_a_port(self):
        """The desk doctor and "type into the desk" (desk/cdp.py) read DevTools through the hub:
        with no hub nothing is asked of any port, so a server another user opened is never told what is typed."""
        import cdp  # noqa: E402
        import typein  # noqa: E402
        with mock.patch.object(cdp, "HUB", None):
            with self.assertRaises(cdp.CDPError):
                cdp.http_json("/json/list")
            self.assertFalse(typein.type_text("secret", keys=lambda text, enter: False)[1].get("ok"))
        url = self.hub.serve()
        with mock.patch.object(cdp, "HUB", self.hub):
            self.assertEqual(cdp.http_json("/json/version"), {"Browser": "Chrome/1.0", "webSocketDebuggerUrl": url})
            page = cdp.front_page()
            self.assertEqual((page["id"], page["webSocketDebuggerUrl"]), ("T1", url), "pages only, on the hub's WebSocket")
            self.assertTrue(typein.by_devtools("hello", False))
        (typed,) = [m for m in self.chrome.seen if m["method"] == "Input.insertText"]
        self.assertEqual(typed["params"], {"text": "hello"})
        self.assertTrue(typed["sessionId"].startswith("P"), "on the page's own session, attached for it")
        self.assertIn("Target.detachFromTarget", [m["method"] for m in self.chrome.seen], "and let go after")

    def test_a_stopped_hubs_reader_never_reads_the_next_pipe(self):
        """control#2479's queue run (2026-12-11): stop() closed the read end while the
        reader was between two reads, the next pipe got its number, and the old reader
        read that pipe: the next hub's answers never came ("Chrome did not answer
        Target.getTargets within 10 s"). The read end is now the reader's to close."""
        real_read, go, arm, armed = os.read, threading.Event(), threading.Event(), threading.Event()
        held: dict = {}

        def read(fd, n):
            hub = held.get("hub")
            mine = hub is not None and threading.current_thread() is getattr(hub, "reader", None) and fd == hub.read_fd
            if mine and armed.is_set():
                go.wait(5)          # the reader is between two reads while the hub stops
            data = real_read(fd, n)
            if mine and arm.is_set():
                armed.set()
            return data

        with mock.patch.object(devtools.os, "read", read):
            chrome = FakeChrome()
            hub = held["hub"] = chrome.hub()
            arm.set()
            self.assertEqual(hub.version()["product"], "Chrome/1.0")
            hub.stop()
            # The next pipe's read end on the stopped hub's read end's number, if it is free.
            fillers = []
            while True:
                probe = os.open(os.devnull, os.O_RDONLY)
                if probe >= hub.read_fd:
                    os.close(probe)
                    break
                fillers.append(probe)
            r, w = os.pipe()
            self.addCleanup(lambda: [os.close(fd) for fd in fillers + [r, w]])
            os.write(w, b"for the next hub\0")
            go.set()
            hub.reader.join(5)
        self.assertFalse(hub.reader.is_alive(), "the stopped hub's reader ends")
        os.set_blocking(r, False)
        self.assertEqual(real_read(r, 100), b"for the next hub\0", "and never read the next pipe")

    def test_a_stopped_hub_leaves_no_thread_on_its_closed_socket(self):
        """stop() closed the helpers' socket with the accepting thread still inside accept(): the next
        server on that descriptor number (a Chrome started again opens one at once) could lose a
        connection to it (the fault control#3572 fixed in a test's stand-in, 2026-12-16)."""
        for used in (False, True):
            with self.subTest(used=used):
                before = set(threading.enumerate())
                hub = FakeChrome().hub()
                url = hub.serve()
                (waiting,) = [t for t in set(threading.enumerate()) - before if t.name == "devtools-ws"]
                if used:
                    client = WebSocket(url)
                    self.addCleanup(client.close)
                    self.assertEqual(client.status, "101")
                hub.stop()
                self.assertFalse(waiting.is_alive(), "it would take the next server's connection")
                self.assertEqual(hub.server.fileno(), -1, "and its socket is closed")
                hub.stop()   # again is harmless
        never = FakeChrome().hub()
        never.stop()   # one that never served

    def test_a_socket_a_thread_still_waits_on_is_not_closed(self):
        """Its number is not given away while anything could still be inside accept() on it."""
        hub = FakeChrome().hub()
        url = hub.serve()
        self.addCleanup(hub.server.close)
        stuck = mock.Mock()
        stuck.is_alive.return_value = True
        real, hub.acceptor = hub.acceptor, stuck
        hub.stop()
        stuck.join.assert_called_once_with(5)
        self.assertNotEqual(hub.server.fileno(), -1)
        with self.assertRaises(OSError, msg="deaf all the same"):
            socket.create_connection(("127.0.0.1", int(url.split(":")[2].split("/")[0])), timeout=2)
        real.join(5)
        self.assertFalse(real.is_alive())

    def test_the_check_window_reads_and_closes_its_tab_over_the_pipe(self):
        """The check before a call (DeskCheck, #2140): the check page's title and the
        seat probe's tab come from deskd's pipe, and are closed through it."""
        with mock.patch.object(deskd, "DEVTOOLS", None):
            check = deskd.DeskCheck(None, lambda: None)
            with self.assertRaises(OSError):
                check.tabs()
            with self.assertRaises(OSError):
                check.closer("T1")
        with mock.patch.object(deskd, "DEVTOOLS", self.hub):
            check = deskd.DeskCheck(None, lambda: None)
            self.assertEqual([t["title"] for t in check.tabs()], ["Account"])
            check.closer("T1")
        (closed,) = [m for m in self.chrome.seen if m["method"] == "Target.closeTarget"]
        self.assertEqual(closed["params"], {"targetId": "T1"})

class PeerUid(unittest.TestCase):
    def test_the_kernel_says_who_is_at_the_other_end(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        self.addCleanup(server.close)
        client = socket.create_connection(server.getsockname())
        self.addCleanup(client.close)
        conn, _ = server.accept()
        self.addCleanup(conn.close)
        if not os.path.exists("/proc/net/tcp"):
            self.skipTest("no /proc/net/tcp here")
        self.assertEqual(modeluser.peer_uid(conn), os.geteuid())
        self.assertEqual(modeluser.peer_uid(conn, tables=("/nonexistent",)), -1, "not told: refused")


class Api(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        os.makedirs(os.path.join(self.home, "calls"))
        call = deskd.Call(os.path.join(self.home, "calls"))
        self.board = deskd.Board(os.path.join(self.home, "shown"), call)
        self.desk = deskd.Desk(self.home, call, self.board, deskd.Artifacts(os.path.join(self.home, "out"), None, self.board), None,
                               mock.Mock(width=100, height=80, env={}))
        self.addCleanup(deskd.close_all)
        self.audit = os.path.join(self.home, "api-audit.jsonl")

    def serve(self, uids=()):
        server = deskd.serve_api(self.desk, "k" * 20, uids or (os.geteuid(),), deskd.Audit(self.audit), port=0)
        self.addCleanup(server.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def post(self, base, action, body=None, token="k" * 20):
        request = urllib.request.Request(f"{base}/v1/{action}", data=json.dumps(body or {}).encode(), method="POST",
                                         headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    def lines(self):
        with open(self.audit, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle]

    def test_the_listed_actions_with_an_audit_line_each(self):
        base = self.serve()
        self.assertEqual(self.post(base, "say", {"text": "Hello, secret words"}), (200, {"ok": True, "n": 1}))
        self.assertEqual(self.post(base, "seat_key")[0], 404, "not on the list")
        self.assertEqual(self.post(base, "say", {"text": "x"}, token="wrong")[0], 403)
        found = [(e["action"], e["outcome"], e["uid"]) for e in self.lines()]
        self.assertEqual(found, [("say", "ok", os.geteuid()), ("seat_key", "refused: not on the list", os.geteuid()),
                                 ("say", "refused: no key", os.geteuid())])
        self.assertNotIn("secret words", read(self.audit), "what was asked is never in the audit")
        self.assertEqual(oct(os.stat(self.audit).st_mode & 0o777), "0o600")

    def test_only_the_models_user(self):
        base = self.serve(uids=(os.geteuid() + 4242,))
        self.assertEqual(self.post(base, "say", {"text": "x"})[0], 403)
        self.assertEqual(self.lines()[-1]["outcome"], "refused: not the model's user")

    def test_every_tool_of_the_desk_is_on_the_list(self):
        import desk_mcp
        self.assertEqual({t["name"] for t in desk_mcp.TOOLS} - deskd.API_ACTIONS, set())

    def test_save_and_show_take_only_the_models_own_files(self):
        mine = os.path.join(self.home, "grant.json")
        with open(mine, "w") as handle:
            handle.write('{"grant": "secret"}')
        theirs = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, theirs, True)
        link = os.path.join(theirs, "notes.txt")
        os.symlink(mine, link)
        # The model is another user: a link to deskd's file opens deskd's file, which is refused.
        self.desk.model_uid = os.geteuid() + 4242
        self.assertFalse(self.desk.handle("save", {"path": link, "title": "Notes"})["ok"])
        self.assertFalse(self.desk.handle("save", {"path": mine, "title": "Notes"})["ok"])
        with mock.patch.object(deskd, "show_url", return_value={"ok": True}) as shown:
            self.assertFalse(self.desk.handle("show", {"url": "file://" + link})["ok"])
            self.assertFalse(self.desk.handle("show", {"url": "chrome://settings"})["ok"])
            self.assertEqual(shown.call_count, 0)
            self.assertTrue(self.desk.handle("show", {"url": "https://example.org/"})["ok"])
        # Its own file (here: the same user) is copied, kept and shown through the page server.
        self.desk.model_uid = os.geteuid()
        own = os.path.join(theirs, "chart.html")
        with open(own, "w") as handle:
            handle.write("<h1>chart</h1>")
        self.assertTrue(self.desk.handle("save", {"path": own, "title": "Chart"})["ok"])
        with mock.patch.object(deskd, "show_url", return_value={"ok": True}) as shown:
            self.assertTrue(self.desk.handle("show", {"url": "file://" + own})["ok"])
        self.assertEqual(shown.call_args[0][0], f"http://127.0.0.1:{deskd.BOARD_PORT}/files/chart.html")

    def test_type_and_click_keep_away_from_the_browsers_own_tools(self):
        with mock.patch.object(deskd.subprocess, "run", return_value=mock.Mock(returncode=0)) as ran:
            for key in ("ctrl+shift+i", "shift+ctrl+j", "ctrl+u", "ctrl+l", "ctrl+o", "ctrl+p", "F12", "Menu", "ctrl+shift+I"):
                self.assertFalse(self.desk.handle("type", {"key": key})["ok"], key)
            self.assertFalse(self.desk.handle("click", {"x": 100, "y": 5})["ok"], "off the screen")
            self.assertFalse(self.desk.handle("click", {"x": True, "y": 5})["ok"])
            self.assertEqual(ran.call_count, 0)
            self.assertTrue(self.desk.handle("type", {"key": "Return"})["ok"])
            self.assertTrue(self.desk.handle("type", {"text": "hello"})["ok"])
            self.assertTrue(self.desk.handle("click", {"x": 10, "y": 20, "double": True})["ok"])
        argv = [call.args[0] for call in ran.call_args_list]
        self.assertEqual(argv[0], ["xdotool", "key", "--clearmodifiers", "Return"])
        self.assertEqual(argv[1][-2:], ["--", "hello"])
        self.assertEqual(argv[2], ["xdotool", "mousemove", "--sync", "10", "20", "click", "--repeat", "2", "1"], "the left button only")


class Broker(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *_args):
        pass

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        Broker.seen.append((self.command, self.path, self.headers.get("Authorization"), body))
        raw = json.dumps({"short_id": "Q-1", "status": "asked"}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = _answer


class GhostsThroughDeskd(unittest.TestCase):
    """The ghosts tool on the desk never holds the session grant: deskd adds
    it, on that tool's own routes only."""

    def setUp(self):
        self.broker = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Broker)
        threading.Thread(target=self.broker.serve_forever, daemon=True).start()
        self.addCleanup(self.broker.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(self.broker.shutdown)
        Broker.seen.clear()
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        os.makedirs(os.path.join(self.home, "calls"))
        call = deskd.Call(os.path.join(self.home, "calls"))
        board = deskd.Board(os.path.join(self.home, "shown"), call)
        grant = {"grant": "g" * 43, "url": f"http://127.0.0.1:{self.broker.server_address[1]}", "acts": 2, "google": True}
        self.desk = deskd.Desk(self.home, call, board, deskd.Artifacts(os.path.join(self.home, "out"), None, board), grant,
                               mock.Mock(width=10, height=10, env={}))
        self.addCleanup(deskd.close_all)
        server = deskd.serve_api(self.desk, "t" * 20, (os.geteuid(),), deskd.Audit(), port=0)
        self.addCleanup(server.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(server.shutdown)
        self.relay = f"http://127.0.0.1:{server.server_address[1]}"

    def test_the_tools_calls_go_through_deskd_with_the_grant_added(self):
        with mock.patch.dict(os.environ, {"GHOSTS_RELAY": self.relay, "GHOSTS_RELAY_TOKEN": "t" * 20}):
            grant = ghosts_mcp.load_relay()
        self.assertEqual((grant["acts"], grant["google"]), (2, True))
        self.assertNotIn("g" * 43, json.dumps(grant), "the tool never sees the grant")
        status, answer = ghosts_mcp.call_broker(grant, "POST", "/v1/session/ask", {"key": "k1", "question": "Ship?"})
        self.assertEqual((status, answer["short_id"]), (200, "Q-1"))
        method, path, auth, body = Broker.seen[-1]
        self.assertEqual((method, path, auth, json.loads(body)["question"]), ("POST", "/v1/session/ask", "Bearer " + "g" * 43, "Ship?"))
        status, _ = ghosts_mcp.call_broker(grant, "GET", "/v1/session/inbox?after=0&wait=0", None)
        self.assertEqual(status, 200)

    def test_never_the_desks_own_routes(self):
        for method, path in (("POST", "/v1/session/desk/seat-key"), ("POST", "/v1/session/desk/seat-sign-in"), ("GET", "/v1/media/objects/x"),
                             ("POST", "/v1/session/ask/../desk/seat-key"), ("GET", "/v1/session/desk/stop")):
            self.assertFalse(self.desk.handle("ghosts", {"method": method, "path": path, "body": {}})["ok"], path)
        self.assertEqual(Broker.seen, [])


class XAuthority(unittest.TestCase):
    def test_one_cookie_for_the_display_on_any_host(self):
        path = os.path.join(tempfile.mkdtemp(), "Xauthority")
        self.addCleanup(shutil.rmtree, os.path.dirname(path), True)
        deskd.write_xauthority(path, ":99", b"\x01" * 16)
        with open(path, "rb") as handle:
            raw = handle.read()
        self.assertEqual(raw, b"\xff\xff" + b"\x00\x00" + b"\x00\x0299" + b"\x00\x12MIT-MAGIC-COOKIE-1" + b"\x00\x10" + b"\x01" * 16)
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        if shutil.which("xauth"):
            listed = subprocess.run(["xauth", "-f", path, "list"], capture_output=True, text=True, timeout=10).stdout
            self.assertIn("MIT-MAGIC-COOKIE-1  " + "01" * 16, listed)


class TheBrainsLaunch(unittest.TestCase):
    def test_chrome_has_no_debugging_port_and_the_brain_no_display(self):
        source = read(os.path.join(ROOT, "desk", "deskd.py"))
        self.assertIn('"--remote-debugging-pipe"', source)
        self.assertNotIn("--remote-debugging-port", source)
        self.assertNotIn("--remote-debugging-address", source)
        self.assertNotIn('"DISPLAY": DISPLAY, "DESK_OUT"', source)
        for name in ("meet.py", "seatsso.py"):
            self.assertNotIn("9222", read(os.path.join(ROOT, "desk", name)), name)

    def test_without_its_own_user_the_brain_does_not_start(self):
        args = mock.Mock(brain="claude", same_user=False)
        with mock.patch.dict(os.environ, {"DESK_MODEL_USER": "no-such-user-here"}):
            model, folder, why = deskd.prepare_model(args)
        self.assertEqual((model, folder), (None, ""))
        self.assertIn("no user no-such-user-here", why)
        self.assertEqual(deskd.prepare_model(mock.Mock(brain="none", same_user=False)), (None, "", ""))


class RealChrome(unittest.TestCase):
    """The desk's own Chrome on the pipe, and Playwright (desk/meet.py)
    through deskd: joins the stand-in meeting, reads it, chats and leaves;
    Chrome stays up. Needs Google Chrome and Playwright; headless."""

    def test_meet_joins_through_deskd_and_chrome_has_no_port(self):
        chrome = shutil.which("google-chrome-stable")
        try:
            import playwright.sync_api  # noqa: F401
        except ImportError:
            chrome = None
        if not chrome:
            self.skipTest("needs Google Chrome and Playwright")
        import functools
        import io
        import time
        import meet
        profile = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, profile, True)
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
        with open(os.path.join(profile, "chrome.log"), "ab") as log:
            proc, write_fd, read_fd = devtools.launch([chrome, "--headless=new", f"--user-data-dir={profile}", "--remote-debugging-pipe",
                                                       "--no-first-run", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                                                       "about:blank"], env, log)
        self.addCleanup(lambda: (proc.terminate(), proc.wait(10)))
        hub = devtools.Hub(write_fd, read_fd)
        self.addCleanup(hub.stop)
        self.assertIn("Chrome", hub.version(timeout=30)["product"])
        self.assertFalse(os.path.exists(os.path.join(profile, "DevToolsActivePort")), "no debugging port")
        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *_args):
                pass

        handler = functools.partial(Quiet, directory=os.path.join(ROOT, "desk", "standin"))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(server.shutdown)

        class Commands(io.StringIO):
            def __iter__(self):
                time.sleep(4)
                yield json.dumps({"chat": "VECTOR here."}) + "\n"
                time.sleep(2)
                yield json.dumps({"leave": True}) + "\n"
                while True:
                    time.sleep(1)
                    yield ""

        events = []
        with mock.patch.object(meet, "emit", lambda **e: events.append(e)), mock.patch.object(meet, "CHANGED_SECONDS", 6):
            code = meet.run(f"http://127.0.0.1:{server.server_address[1]}/meet.html?x=1", cdp=hub.serve(), stdin=Commands())
        self.assertEqual(code, 0, events[-3:])
        self.assertEqual(events[-1]["why"], "left")
        self.assertIn(("Nick", "VECTOR, what were last week's signups?"), [(e["speaker"], e["text"]) for e in events if e["event"] == "caption"])
        self.assertIn("Chrome", hub.version()["product"], "the desk's Chrome is still up after its helper")

        # Meet as on NORTHWIND's call of 2026-12-17 (no camera; the join button
        # drawn again a moment after the page is up): it joins, not page_unknown.
        events.clear()
        with mock.patch.object(meet, "emit", lambda **e: events.append(e)), mock.patch.object(meet, "CHANGED_SECONDS", 6):
            code = meet.run(f"http://127.0.0.1:{server.server_address[1]}/meet.html?nocamera=1", cdp=hub.serve(), stdin=Commands())
        self.assertEqual((code, events[-1]["why"]), (0, "left"), events[-3:])


def other_user() -> str:
    """A user of this machine that is neither root, the test's own, nor nobody."""
    me = os.geteuid()
    for entry in pwd.getpwall():
        if 0 < entry.pw_uid < 65534 and entry.pw_uid != me and entry.pw_name != "nobody":
            return entry.pw_name
    return ""


def as_root_with_other_users() -> list | None:
    """How to run the proof as root with other users to become: root
    itself, or a user namespace with this user's subordinate ids."""
    if os.geteuid() == 0:
        return []
    if not shutil.which("unshare") or not shutil.which("setpriv"):
        return None
    me = os.geteuid()
    for line in read("/etc/subuid").splitlines() if os.path.exists("/etc/subuid") else []:
        name, _, rest = line.strip().partition(":")
        start, _, count = rest.partition(":")
        if name in (pwd.getpwuid(me).pw_name, str(me)) and count.isdigit() and int(count) >= 65536:
            argv = ["unshare", "--user", "--map-root-user", f"--map-users=1:{start}:65535", f"--map-groups=1:{start}:65535", "--fork"]
            if subprocess.run(argv + ["setpriv", "--reuid=1", "--regid=1", "--clear-groups", "true"], capture_output=True, timeout=20).returncode == 0:
                return argv
    return None


class AsAnotherUser(unittest.TestCase):
    """The model's user, for real: it cannot read the grant, the profile, the
    display's cookie or deskd's folder, cannot reach Chrome's DevTools even
    with its address, and reaches deskd's API, which takes it."""

    def test_the_models_user_cannot_read_or_reach_what_is_deskds(self):
        prefix = as_root_with_other_users()
        if prefix is None:
            self.skipTest("this machine cannot run the test as another user (not root; no user namespace with subordinate ids)")
        user = other_user()
        if not user:
            self.skipTest("no other user on this machine to be the model's")
        entry = pwd.getpwnam(user)
        if subprocess.run(prefix + ["setpriv", f"--reuid={entry.pw_uid}", f"--regid={entry.pw_gid}", "--clear-groups", modeluser.PYTHON, "-c", "pass"],
                          capture_output=True, timeout=30).returncode != 0:
            self.skipTest(f"{user} cannot run {modeluser.PYTHON} on this machine")
        work = tempfile.mkdtemp(prefix="desk-model-proof.")
        self.addCleanup(subprocess.run, prefix + ["rm", "-rf", work], capture_output=True, timeout=60)
        env = {"PATH": os.environ.get("PATH", modeluser.SAFE_PATH), "DESK_MODEL_USER": user, "LANG": "C.UTF-8"}
        done = subprocess.run(prefix + [modeluser.PYTHON, "-I", os.path.join(HERE, "model_user_proof.py"), work], env=env,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        found = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(found["how"], "root")
        self.assertEqual(found["readable_secrets"], [], "the model's user reads none of deskd's")
        self.assertEqual(found["readable_public"], found["public"], "and the probe does read what it may")
        self.assertFalse(found["reaches_devtools"], "not even with the address and its secret")
        self.assertTrue(found["deskd_reaches_devtools"])
        self.assertEqual(found["api_say"], {"ok": True, "n": 1}, "the model's actions go through deskd's API")
        self.assertEqual(found["api_from_deskd"], 403, "and the API takes the model's user alone")
        self.assertEqual(found["brain_uid"], found["model_uid"], "the brain runs as the model's user")
        self.assertEqual(found["brain_token"], 32, "its environment came on stdin, not the command line")
        self.assertTrue(found["save_own"])
        self.assertFalse(found["save_link_to_grant"])


if __name__ == "__main__":
    unittest.main()
