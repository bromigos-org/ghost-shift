"""Chrome's DevTools on VECTOR's desk, reachable only through deskd
(docs/desk.md, "Who can drive the browser").

The desk's Chrome is signed in as VECTOR's Workspace seat: whoever speaks
DevTools to it can read the seat's cookies. So Chrome opens no debugging port
at all. It runs with `--remote-debugging-pipe`: DevTools on two pipes (its
fds 3 and 4) that only deskd holds. deskd speaks to it in two ways:

  * itself, through `Hub.call` (open a tab, bring it to the front, list the
    tabs, read a page's state);
  * for its own helpers that drive Chrome with Playwright (desk/meet.py, the
    seat's sign-in desk/seatsso.py), through a WebSocket on 127.0.0.1 that
    `Hub.serve` opens. Each connection is checked before a byte of DevTools
    passes: the connecting socket must belong to deskd's own OS user (the
    kernel's socket table, /proc/net/tcp), the path must carry the random
    secret deskd hands only to its own children (DESK_DEVTOOLS, in their
    environment), and a browser's request (any Origin header) is refused.
    The model runs as another user (desk/modeluser.py): it can connect, and is
    closed at once.

Several clients share the one pipe. Each gets a browser session of its own
(`Target.attachToBrowserTarget`), so what one attaches to and the events it
asks for are its own; message ids are renumbered per client, and a client
can use only the sessions it made. `Browser.close` and the like are answered
here and never reach Chrome: a helper that finishes must not take the desk's
browser with it.

Standard library only.
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
import os
import secrets
import select
import socket
import struct
import subprocess
import sys
import threading

import modeluser

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 64 * 1024 * 1024
# How often the pipe's reader looks whether the hub was stopped (Hub._read).
POLL_S = 0.2
# What a client may never ask of the shared Chrome: closing or crashing it,
# or handing DevTools to a page's own script.
REFUSED = {"Browser.close", "Browser.crash", "Browser.crashGpuProcess", "Target.exposeDevToolsProtocol"}

# The two pipes become the child's fds 3 (Chrome reads) and 4 (Chrome
# writes), as --remote-debugging-pipe expects; then Chrome itself runs.
_FDS = ("import fcntl, os, sys\n"
        "a, b = int(sys.argv[1]), int(sys.argv[2])\n"
        "x, y = fcntl.fcntl(a, fcntl.F_DUPFD, 10), fcntl.fcntl(b, fcntl.F_DUPFD, 10)\n"
        "os.dup2(x, 3); os.dup2(y, 4)\n"
        "for fd in {a, b, x, y} - {3, 4}:\n"
        "    os.close(fd)\n"
        "os.set_inheritable(3, True); os.set_inheritable(4, True)\n"
        "os.execvp(sys.argv[3], sys.argv[3:])\n")


class Closed(RuntimeError):
    pass


def launch(argv: list, env: dict, log_handle) -> tuple[subprocess.Popen, int, int]:
    """Chrome (argv, with --remote-debugging-pipe) with its DevTools pipes.
    Returns (process, fd deskd writes to, fd deskd reads from)."""
    to_chrome_r, to_chrome_w = os.pipe()
    from_chrome_r, from_chrome_w = os.pipe()
    try:
        proc = subprocess.Popen([sys.executable, "-I", "-c", _FDS, str(to_chrome_r), str(from_chrome_w), *argv], env=env,
                                stdout=log_handle, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True,
                                pass_fds=(to_chrome_r, from_chrome_w))
    finally:
        os.close(to_chrome_r)
        os.close(from_chrome_w)
    return proc, to_chrome_w, from_chrome_r


class _Waiter:
    def __init__(self):
        self.event = threading.Event()
        self.answer: dict | None = None


class Hub:
    """DevTools over Chrome's pipe, shared by deskd and its helpers."""

    def __init__(self, write_fd: int, read_fd: int):
        self.write_fd, self.read_fd = write_fd, read_fd
        self.write_lock = threading.Lock()
        self.lock = threading.Lock()
        self.ids = itertools.count(1)
        self.pending: dict = {}     # our id -> _Waiter | (client, their id)
        self.owner: dict = {}       # session id -> client
        self.closed = threading.Event()
        self.server: socket.socket | None = None
        self.acceptor: threading.Thread | None = None   # the one thread that waits on `server` (stop() ends it before closing)
        self.secret = secrets.token_urlsafe(32)
        self.url = ""
        self.uid = os.geteuid()
        self.refused = 0            # connections closed for not being deskd's (a count for the log and tests)
        self.reader = threading.Thread(target=self._read, name="devtools-pipe", daemon=True)
        self.reader.start()

    # -- the pipe -----------------------------------------------------------

    def _send(self, message: dict) -> None:
        data = json.dumps(message).encode("utf-8") + b"\0"
        with self.write_lock:
            if self.closed.is_set():
                raise Closed("Chrome's DevTools pipe is closed")
            view = memoryview(data)
            while view:
                try:
                    done = os.write(self.write_fd, view)
                except OSError as error:
                    self.closed.set()
                    raise Closed(f"Chrome's DevTools pipe is closed ({type(error).__name__})") from None
                view = view[done:]

    def _read(self) -> None:
        # The read end is this thread's alone: it is closed here, after the last read, never by
        # stop(). Closed under a read that was about to start, its number went to the next pipe
        # (a Chrome started again, or the next test's) and this thread read that pipe's messages:
        # the new hub's answers never came ("Chrome did not answer ... within 10 s", control#2479's
        # queue run, 2026-12-11). It looks at `closed` between reads, at least every POLL_S.
        buffer = b""
        while not self.closed.is_set():
            try:
                ready, _, _ = select.select([self.read_fd], [], [], POLL_S)
            except (OSError, ValueError):
                break
            if not ready:
                continue
            try:
                chunk = os.read(self.read_fd, 1 << 20)
            except OSError:
                chunk = b""
            if not chunk:
                break
            buffer += chunk
            while b"\0" in buffer:
                raw, buffer = buffer.split(b"\0", 1)
                try:
                    message = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(message, dict):
                    self._dispatch(message)
            if len(buffer) > MAX_MESSAGE:
                buffer = b""
        self.closed.set()
        with self.lock:
            waiting = list(self.pending.values())
            self.pending.clear()
            clients = {c for c in self.owner.values()}
        for item in waiting:
            if isinstance(item, _Waiter):
                item.event.set()
        for client in clients:
            client.close()
        try:
            os.close(self.read_fd)
        except OSError:
            pass

    def _dispatch(self, message: dict) -> None:
        if "id" in message:
            with self.lock:
                item = self.pending.pop(message.get("id"), None)
            if isinstance(item, _Waiter):
                item.answer = message
                item.event.set()
                return
            if item is None:
                return
            client, their_id = item
            message["id"] = their_id
            session = (message.get("result") or {}).get("sessionId") if isinstance(message.get("result"), dict) else None
            if isinstance(session, str):
                with self.lock:
                    self.owner[session] = client
            if message.get("sessionId") == client.browser_session:
                message.pop("sessionId")
            client.deliver(message)
            return
        session = message.get("sessionId")
        with self.lock:
            client = self.owner.get(session) if isinstance(session, str) else None
            params = message.get("params") if isinstance(message.get("params"), dict) else {}
            if client is not None and message.get("method") == "Target.attachedToTarget" and isinstance(params.get("sessionId"), str):
                self.owner[params["sessionId"]] = client
            if message.get("method") == "Target.detachedFromTarget" and isinstance(params.get("sessionId"), str):
                gone = self.owner.get(params["sessionId"])
                if gone is not None and gone.browser_session != params["sessionId"]:
                    self.owner.pop(params["sessionId"], None)
        if client is None:
            return
        if session == client.browser_session:
            message.pop("sessionId")
        client.deliver(message)

    def call(self, method: str, params: dict | None = None, session: str | None = None, timeout: float = 10) -> dict:
        """One DevTools command of deskd's own, on the browser's root session
        (or `session`); its result, or RuntimeError with Chrome's error."""
        waiter = _Waiter()
        with self.lock:
            number = next(self.ids)
            self.pending[number] = waiter
        message = {"id": number, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        try:
            self._send(message)
        except Closed:
            with self.lock:
                self.pending.pop(number, None)
            raise
        if not waiter.event.wait(timeout):
            with self.lock:
                self.pending.pop(number, None)
            raise TimeoutError(f"Chrome did not answer {method} within {timeout:g} s")
        if waiter.answer is None:
            raise Closed("Chrome's DevTools pipe closed")
        if "error" in waiter.answer:
            raise RuntimeError(str((waiter.answer.get("error") or {}).get("message") or "DevTools error")[:200])
        return waiter.answer.get("result") or {}

    # -- what deskd does itself ----------------------------------------------

    def version(self, timeout: float = 10) -> dict:
        return self.call("Browser.getVersion", timeout=timeout)

    def new_tab(self, url: str) -> str:
        return str(self.call("Target.createTarget", {"url": url})["targetId"])

    def activate(self, target: str) -> None:
        self.call("Target.activateTarget", {"targetId": target})

    def tabs(self) -> list:
        """The browser's pages, as Chrome's old /json/list said them."""
        return [{"id": t.get("targetId"), "type": t.get("type"), "url": t.get("url", ""), "title": t.get("title", "")}
                for t in self.call("Target.getTargets").get("targetInfos") or [] if isinstance(t, dict) and t.get("type") == "page"]

    # -- deskd's helpers, over a WebSocket only deskd's user may open --------

    def serve(self, host: str = "127.0.0.1", port: int = 0) -> str:
        """Open the helpers' WebSocket and return its address (with its
        secret). Give it to deskd's own children only, in their environment."""
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((host, port))
        listener.listen(16)
        self.server = listener
        self.url = f"ws://{host}:{listener.getsockname()[1]}/devtools/browser/{self.secret}"
        self.acceptor = threading.Thread(target=self._accept, args=(listener,), name="devtools-ws", daemon=True)
        self.acceptor.start()
        return self.url

    def _accept(self, listener: socket.socket) -> None:
        while not self.closed.is_set():
            try:
                conn, _addr = listener.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def stop(self) -> None:
        if self.server is not None:
            # The accepting thread ends first, then its socket closes. A close alone leaves the thread inside
            # accept() on a descriptor number the next server gets (a Chrome started again opens one at once):
            # an interrupted accept() starts again on that number and takes the new server's connection
            # (the same fault in a test's stand-in, control#3572, 2026-12-16). `shutdown` ends the accept().
            self.closed.set()
            try:
                self.server.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            if self.acceptor is not None:
                self.acceptor.join(5)
            if self.acceptor is None or not self.acceptor.is_alive():
                self.server.close()
            # Still waiting (never seen): the socket stays open, deaf since `shutdown`, rather than give its number away.
        # The read end is the reader's to close (`_read`), which it does within POLL_S. The write
        # end under the write lock, so no send is between its check and its write, unless a send
        # is stuck on a full pipe: then after 2 s without it.
        self.closed.set()
        locked = self.write_lock.acquire(timeout=2)
        try:
            os.close(self.write_fd)
        except OSError:
            pass
        finally:
            if locked:
                self.write_lock.release()

    def _client(self, conn: socket.socket) -> None:
        conn.settimeout(10)
        if modeluser.peer_uid(conn) != self.uid:
            # Not deskd's own user (the model's, anyone's): nothing is read or said.
            self.refused += 1
            conn.close()
            return
        try:
            request = _read_request(conn)
        except (OSError, ValueError):
            conn.close()
            return
        line, headers = request
        parts = line.split(" ")
        expected = "/devtools/browser/" + self.secret
        key = headers.get("sec-websocket-key", "")
        if (len(parts) != 3 or parts[0] != "GET" or not secrets.compare_digest(parts[1].encode(), expected.encode())
                or "origin" in headers or headers.get("upgrade", "").lower() != "websocket" or not key):
            self.refused += 1
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            conn.close()
            return
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
        conn.settimeout(None)
        client = _Client(self, conn)
        try:
            client.browser_session = str(self.call("Target.attachToBrowserTarget")["sessionId"])
        except (RuntimeError, TimeoutError, KeyError):
            conn.close()
            return
        with self.lock:
            self.owner[client.browser_session] = client
        try:
            client.run()
        finally:
            with self.lock:
                for session in [s for s, c in self.owner.items() if c is client]:
                    self.owner.pop(session, None)
                for number in [n for n, item in self.pending.items() if isinstance(item, tuple) and item[0] is client]:
                    self.pending.pop(number, None)
            try:
                self._send({"id": next(self.ids), "method": "Target.detachFromTarget", "params": {"sessionId": client.browser_session}})
            except Closed:
                pass
            client.close()

    def forward(self, client: "_Client", message: dict) -> None:
        their_id = message.get("id")
        method = message.get("method")
        if not isinstance(their_id, int) or not isinstance(method, str):
            return
        if method in REFUSED:
            client.deliver({"id": their_id, "result": {}} if method.startswith("Browser.") else
                           {"id": their_id, "error": {"code": -32000, "message": "not on the desk's browser"}})
            return
        session = message.get("sessionId", client.browser_session)
        with self.lock:
            mine = self.owner.get(session) is client
            if mine:
                number = next(self.ids)
                self.pending[number] = (client, their_id)
        if not mine:
            client.deliver({"id": their_id, "error": {"code": -32001, "message": f"Session with given id not found: {session}"}})
            return
        out = {"id": number, "method": method, "params": message.get("params") or {}, "sessionId": session}
        try:
            self._send(out)
        except Closed:
            client.close()


class _Client:
    def __init__(self, hub: Hub, conn: socket.socket):
        self.hub, self.conn = hub, conn
        self.browser_session = ""
        self.send_lock = threading.Lock()
        self.gone = False

    def deliver(self, message: dict) -> None:
        if self.gone:
            return
        try:
            with self.send_lock:
                self.conn.sendall(_frame(json.dumps(message).encode("utf-8")))
        except OSError:
            self.close()

    def close(self) -> None:
        self.gone = True
        try:
            self.conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.conn.close()
        except OSError:
            pass

    def run(self) -> None:
        while not self.gone:
            try:
                kind, payload = _read_message(self.conn)
            except (OSError, ValueError, ConnectionError):
                return
            if kind == "close":
                try:
                    with self.send_lock:
                        self.conn.sendall(bytes([0x88, 0]))
                except OSError:
                    pass
                return
            if kind == "ping":
                with self.send_lock:
                    self.conn.sendall(_frame(payload, opcode=0xA))
                continue
            if kind != "text":
                continue
            try:
                message = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if isinstance(message, dict):
                self.hub.forward(self, message)


# -- a WebSocket, as small as it can be (RFC 6455) ---------------------------

def _read_request(conn: socket.socket) -> tuple[str, dict]:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            raise ValueError("closed before the request ended")
        data += chunk
        if len(data) > 16384:
            raise ValueError("request too long")
    head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
    lines = head.split("\r\n")
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return lines[0], headers


def _exactly(conn: socket.socket, n: int) -> bytes:
    data = bytearray()
    while len(data) < n:
        chunk = conn.recv(min(n - len(data), 1 << 20))
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return bytes(data)


def _read_message(conn: socket.socket) -> tuple[str, bytes]:
    parts, kind = [], None
    total = 0
    while True:
        first, second = _exactly(conn, 2)
        fin, opcode = first & 0x80, first & 0x0F
        length = second & 0x7F
        if length == 126:
            length = struct.unpack(">H", _exactly(conn, 2))[0]
        elif length == 127:
            length = struct.unpack(">Q", _exactly(conn, 8))[0]
        total += length
        if total > MAX_MESSAGE:
            raise ValueError("message too large")
        mask = _exactly(conn, 4) if second & 0x80 else b""
        payload = _exactly(conn, length)
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload)) if length < 4096 else _unmask(payload, mask)
        if opcode == 0x8:
            return "close", payload
        if opcode == 0x9:
            return "ping", payload
        if opcode == 0xA:
            continue
        if opcode in (0x1, 0x2):
            kind = "text" if opcode == 0x1 else "binary"
        parts.append(payload)
        if fin:
            return kind or "text", b"".join(parts)


def _unmask(payload: bytes, mask: bytes) -> bytes:
    key = int.from_bytes((mask * (len(payload) // 4 + 1))[:len(payload)], "big")
    return (int.from_bytes(payload, "big") ^ key).to_bytes(len(payload), "big")


def _frame(payload: bytes, opcode: int = 0x1) -> bytes:
    n = len(payload)
    if n < 126:
        head = bytes([0x80 | opcode, n])
    elif n < 1 << 16:
        head = bytes([0x80 | opcode, 126]) + struct.pack(">H", n)
    else:
        head = bytes([0x80 | opcode, 127]) + struct.pack(">Q", n)
    return head + payload
