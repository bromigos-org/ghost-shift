"""Chrome's DevTools protocol over its WebSocket, from the standard library
(docs/desk.md): the desk's own Chrome, through deskd's DevTools pipe and
nothing else.

The desk's Chrome opens no debugging port (desk/devtools.py, "Who can drive
the browser"): DevTools is a pipe only deskd holds. deskd sets HUB to it once
Chrome runs; the endpoints Chrome's old port answered (/json/version,
/json/list) are answered from it, and the WebSocket they name is the hub's,
which only deskd's own user may open. With no hub nothing is asked of any
port: a server another user opened on 127.0.0.1 is never told what is typed.

deskd uses it for what its own calls do not cover: type into the focused
field (`Input.insertText`, the live view's "type into the desk") and read one
Google page in a background tab (the desk doctor's signed-in account). One
request at a time, one answer per request; events Chrome sends in between
are skipped. Nothing here logs what it sends.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import urllib.parse

MAX_MESSAGE = 8 * 1024 * 1024
# deskd's DevTools hub (devtools.Hub), set by deskd once its Chrome runs; None elsewhere.
HUB = None


class CDPError(RuntimeError):
    """DevTools did not answer, or answered with an error."""


def http_json(path: str, timeout: float = 5) -> object:
    """What Chrome's old DevTools endpoints answered (/json/version,
    /json/list), from deskd's pipe. /json/list: the pages, the one people
    see first; each names the hub's WebSocket and is reached by attaching to
    it (`page_session`)."""
    hub = HUB
    if hub is None or hub.closed.is_set() or not hub.url:
        raise CDPError("DevTools did not answer (the desk's Chrome is not running here)")
    try:
        if path == "/json/version":
            version = hub.version(timeout=timeout)
            return {"Browser": str(version.get("product") or "Chrome"), "webSocketDebuggerUrl": hub.url}
        if path == "/json/list":
            return _pages(hub, timeout)
    except (RuntimeError, TimeoutError, OSError, KeyError, TypeError) as error:
        raise CDPError(f"DevTools did not answer ({type(error).__name__})") from None
    raise CDPError(f"not one of the endpoints deskd answers: {path[:40]}")


def _pages(hub, timeout: float) -> list:
    pages = []
    for tab in hub.tabs():
        visible = False
        try:
            session = hub.call("Target.attachToTarget", {"targetId": tab["id"], "flatten": True}, timeout=timeout)["sessionId"]
            try:
                answer = hub.call("Runtime.evaluate", {"expression": "document.visibilityState", "returnByValue": True},
                                  session=session, timeout=timeout)
                visible = (answer.get("result") or {}).get("value") == "visible"
            finally:
                hub.call("Target.detachFromTarget", {"sessionId": session}, timeout=timeout)
        except (RuntimeError, TimeoutError, KeyError, TypeError):
            pass
        pages.append({**tab, "webSocketDebuggerUrl": hub.url, "attach": True, "visible": visible})
    return sorted(pages, key=lambda page: not page["visible"])


def front_page() -> dict | None:
    """The tab in front: the page people see (its document visible)."""
    tabs = http_json("/json/list")
    pages = [t for t in tabs if isinstance(t, dict) and t.get("type") == "page" and t.get("webSocketDebuggerUrl")] if isinstance(tabs, list) else []
    return pages[0] if pages else None


def page_session(connection, page: dict) -> str:
    """The session a page's commands go on: its own, attached on the hub's
    browser connection, for a page /json/list gave from the pipe; '' for a
    page with a WebSocket of its own."""
    if not page.get("attach"):
        return ""
    return str(connection.call("Target.attachToTarget", {"targetId": page["id"], "flatten": True})["sessionId"])


class Connection:
    """One WebSocket to a DevTools target (a page, or the browser itself)."""

    def __init__(self, url: str, timeout: float = 5):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "ws" or parts.hostname not in ("127.0.0.1", "localhost"):
            raise CDPError("not the desk's own DevTools")
        self.timeout = timeout
        self.next_id = 0
        try:
            self.sock = socket.create_connection((parts.hostname, parts.port or 80), timeout=timeout)
        except OSError as error:
            raise CDPError(f"DevTools did not answer ({type(error).__name__})") from None
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (f"GET {parts.path or '/'} HTTP/1.1\r\nHost: {parts.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        try:
            self.sock.sendall(request.encode("ascii"))
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = self.sock.recv(1)
                if not chunk or len(head) > 8192:
                    raise CDPError("DevTools closed the connection")
                head += chunk
        except OSError as error:
            self.close()
            raise CDPError(f"DevTools did not answer ({type(error).__name__})") from None
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            self.close()
            raise CDPError("DevTools refused the connection")

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    def _send_frame(self, payload: bytes) -> None:
        # A client's frames are masked (RFC 6455, 5.3).
        head = bytes([0x81])
        size = len(payload)
        if size < 126:
            head += bytes([0x80 | size])
        elif size < 1 << 16:
            head += bytes([0x80 | 126]) + struct.pack("!H", size)
        else:
            head += bytes([0x80 | 127]) + struct.pack("!Q", size)
        mask = os.urandom(4)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def _read_exact(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = self.sock.recv(size - len(data))
            if not chunk:
                raise CDPError("DevTools closed the connection")
            data += chunk
        return data

    def _read_message(self) -> bytes:
        message = b""
        while True:
            first, second = self._read_exact(2)
            opcode, size = first & 0x0F, second & 0x7F
            if size == 126:
                size = struct.unpack("!H", self._read_exact(2))[0]
            elif size == 127:
                size = struct.unpack("!Q", self._read_exact(8))[0]
            if size > MAX_MESSAGE or len(message) + size > MAX_MESSAGE:
                raise CDPError("a DevTools message larger than allowed")
            mask = self._read_exact(4) if second & 0x80 else b""
            data = self._read_exact(size)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:
                raise CDPError("DevTools closed the connection")
            if opcode in (0x9, 0xA):
                continue
            message += data
            if first & 0x80:
                return message

    def call(self, method: str, params: dict | None = None, session: str = "") -> dict:
        """One command and its answer (`result`), or CDPError."""
        self.next_id += 1
        ask = {"id": self.next_id, "method": method, "params": params or {}}
        if session:
            ask["sessionId"] = session
        try:
            self.sock.settimeout(self.timeout)
            self._send_frame(json.dumps(ask).encode("utf-8"))
            while True:
                try:
                    answer = json.loads(self._read_message().decode("utf-8", "replace"))
                except ValueError:
                    continue
                if isinstance(answer, dict) and answer.get("id") == self.next_id:
                    break
        except OSError as error:
            raise CDPError(f"DevTools did not answer ({type(error).__name__})") from None
        if "error" in answer:
            message = answer["error"].get("message") if isinstance(answer["error"], dict) else ""
            raise CDPError(f"DevTools refused {method}: {str(message)[:120]}")
        return answer.get("result") if isinstance(answer.get("result"), dict) else {}
