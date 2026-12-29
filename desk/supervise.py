"""The always-on desk's supervisor (docs/desk-always-on.md, "deskd as the
supervisor"): every part of the desk with its probe, and a restart of that
part alone when its probe fails.

A part is a name, a probe (True when the part answers), how many misses in
a row count as a failure, and a restart. The supervisor asks each part on
its own interval and restarts one that failed, with a backoff between
restarts of the same part (1, 2, 4, 8, 16 s). A part that fails
DEGRADED_FAILS times within DEGRADED_WINDOW seconds is no longer restarted:
it is `degraded`, which `/status` says and the shift doctor's `desk_check`
reads. Each restart is one log line and a count.

Nothing here starts a process by itself: `deskd.py` gives each part its
probe and its restart (desk/deskd.py `service_parts`), so the supervisor is
tested with plain functions (tests/test_desk_service.py).

Standard library only.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import socket
import struct
import threading
import time
import urllib.parse

BACKOFF_SECONDS = (1, 2, 4, 8, 16)
DEGRADED_FAILS = 5
DEGRADED_WINDOW = 600
# A part that has answered this long since its last restart starts its backoff again from 1 s.
CALM_SECONDS = 120


class Part:
    """One part of the desk. `probe()` -> bool; `restart()` does the restart
    (and may raise: that counts as a failed restart). `every`: seconds
    between probes; `misses`: probes in a row that must fail before it is
    restarted. `after`: the parts restarted with it (the display's restart
    takes Chrome and the window manager with it), named so the counts say so."""

    def __init__(self, name: str, probe, restart, every: float = 15, misses: int = 1, after: tuple = ()):
        self.name, self.probe, self.restart = name, probe, restart
        self.every, self.misses, self.after = every, misses, tuple(after)
        self.missed = 0
        self.restarts = 0
        self.failures: list = []        # times of restarts, for the degraded window
        self.backoff = 0                # index into BACKOFF_SECONDS
        self.not_before = 0.0
        self.last_restart = 0.0
        self.next_probe = 0.0
        self.degraded = False
        self.reason = ""


class Supervisor:
    def __init__(self, parts: list, log=print, clock=time.monotonic):
        self.parts = {p.name: p for p in parts}
        self.order = [p.name for p in parts]
        self.log, self.clock = log, clock
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.ready = False

    def check(self, name: str, now: float | None = None) -> str:
        """Probe one part now and act on it. Returns what happened: `ok`,
        `missed`, `waiting` (failed, within its backoff), `restarted`,
        `restart_failed` or `degraded`."""
        part = self.parts[name]
        now = self.clock() if now is None else now
        if part.degraded:
            return "degraded"
        try:
            ok = bool(part.probe())
        except Exception:  # noqa: BLE001 - a probe that throws is a miss
            ok = False
        if ok:
            part.missed = 0
            if part.backoff and now - part.last_restart >= CALM_SECONDS:
                part.backoff = 0
            return "ok"
        part.missed += 1
        if part.missed < part.misses:
            return "missed"
        if now < part.not_before:
            return "waiting"
        part.failures = [t for t in part.failures if now - t < DEGRADED_WINDOW] + [now]
        if len(part.failures) >= DEGRADED_FAILS:
            part.degraded = True
            part.reason = f"failed {len(part.failures)} times in {DEGRADED_WINDOW // 60} minutes"
            self.log(f"supervisor: {name} {part.reason}; it is no longer restarted (degraded)")
            return "degraded"
        part.missed = 0
        part.restarts += 1
        part.last_restart = now
        part.not_before = now + BACKOFF_SECONDS[min(part.backoff, len(BACKOFF_SECONDS) - 1)]
        part.backoff += 1
        with self.lock:
            try:
                part.restart()
            except Exception as error:  # noqa: BLE001 - the next probe decides
                self.log(f"supervisor: {name} did not answer its probe; its restart failed ({type(error).__name__}: {str(error)[:200]})")
                return "restart_failed"
        for other in part.after:
            if other in self.parts:
                self.parts[other].restarts += 1
                self.parts[other].missed = 0
        with_it = f" (with {', '.join(part.after)})" if part.after else ""
        self.log(f"supervisor: {name} did not answer its probe; restarted it alone{with_it}, restart {part.restarts}")
        return "restarted"

    def round(self, now: float | None = None) -> dict:
        """Every part whose probe is due, once. {name: what happened}."""
        now = self.clock() if now is None else now
        done = {}
        for name in self.order:
            part = self.parts[name]
            if now >= part.next_probe:
                part.next_probe = now + part.every
                done[name] = self.check(name, now)
        return done

    def degraded(self) -> list:
        return [n for n in self.order if self.parts[n].degraded]

    def status(self) -> dict:
        return {"ready": self.ready and not self.degraded(),
                "restarts": {n: self.parts[n].restarts for n in self.order},
                "degraded": [{"part": n, "why": self.parts[n].reason} for n in self.degraded()]}

    def start(self, tick: float = 1.0) -> None:
        def loop():
            while not self.stop.wait(tick):
                try:
                    self.round()
                except Exception as error:  # noqa: BLE001 - the supervisor never takes the desk down
                    self.log(f"supervisor: {type(error).__name__}: {error}")
        self.thread = threading.Thread(target=loop, name="supervisor", daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.stop.set()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(30)


# ------------------------------------------------------------------ probes

def http_answers(host: str, port: int, path: str = "/", wait: float = 5.0, upgrade: bool = False) -> bool:
    """Whether a web server on `port` answers a request with any status
    line within `wait` seconds. With `upgrade`, the request is a WebSocket
    upgrade (KasmVNC's screen): a 101, or a 401 for a request without its
    credentials, both say the server is answering; silence does not."""
    deadline = time.monotonic() + wait
    headers = [f"GET {path} HTTP/1.1", f"Host: {host}:{port}", "User-Agent: vector-desk-probe"]
    if upgrade:
        headers += ["Upgrade: websocket", "Connection: Upgrade", "Sec-WebSocket-Version: 13",
                    "Sec-WebSocket-Key: " + base64.b64encode(secrets.token_bytes(16)).decode("ascii")]
    try:
        with socket.create_connection((host, port), timeout=wait) as sock:
            sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
            data = b""
            while b"\r\n" not in data and len(data) < 256:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                sock.settimeout(left)
                chunk = sock.recv(256)
                if not chunk:
                    break
                data += chunk
            return data.startswith(b"HTTP/1.") and len(data.split(b" ", 2)) >= 2 and data.split(b" ", 2)[1][:3].isdigit()
    except OSError:
        return False


def picture_moves(shoot, nudge, wait=time.sleep, gap: float = 2.0) -> bool:
    """Whether the picture the screen server sends still changes: a shot,
    the pointer moved one pixel (`nudge(1)`), `gap` seconds, a second shot,
    and the pointer moved back. Two equal shots (or no shot) are a still
    picture. The pointer's move is one pixel and is undone, so a person at
    the wheel does not feel it."""
    first = shoot()
    try:
        nudge(1)
        wait(gap)
        second = shoot()
    finally:
        try:
            nudge(-1)
        except Exception:  # noqa: BLE001 - only the probe's own move
            pass
    return bool(first) and bool(second) and hashlib.sha256(first).digest() != hashlib.sha256(second).digest()


def ws_evaluate(ws_url: str, expression: str = "1+1", wait: float = 5.0) -> bool:
    """Chrome answers a trivial `Runtime.evaluate` on a page's DevTools
    WebSocket within `wait` seconds (a hung renderer answers /json/version
    but not this). A minimal client: one masked text frame out, frames in
    until the answer to our id."""
    parts = urllib.parse.urlsplit(ws_url)
    if parts.scheme != "ws" or parts.hostname not in ("127.0.0.1", "localhost"):
        return False
    deadline = time.monotonic() + wait
    key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
    request = (f"GET {parts.path or '/'} HTTP/1.1\r\nHost: {parts.hostname}:{parts.port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
    try:
        with socket.create_connection((parts.hostname, parts.port or 80), timeout=wait) as sock:
            sock.sendall(request.encode("ascii"))
            head = b""
            while b"\r\n\r\n" not in head:
                sock.settimeout(max(0.01, deadline - time.monotonic()))
                chunk = sock.recv(4096)
                if not chunk:
                    return False
                head += chunk
            if not head.startswith(b"HTTP/1.1 101"):
                return False
            rest = head.split(b"\r\n\r\n", 1)[1]
            payload = ('{"id":7,"method":"Runtime.evaluate","params":{"expression":%s,"returnByValue":true}}'
                       % _json_str(expression)).encode("utf-8")
            mask = secrets.token_bytes(4)
            header = bytes([0x81]) + (bytes([0x80 | len(payload)]) if len(payload) < 126 else bytes([0x80 | 126]) + struct.pack(">H", len(payload)))
            sock.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
            buffer = rest
            while time.monotonic() < deadline:
                frame, buffer = _read_frame(sock, buffer, deadline)
                if frame is None:
                    return False
                if b'"id":7' in frame:
                    return b'"result"' in frame and b'"exceptionDetails"' not in frame
            return False
    except OSError:
        return False


def _json_str(text: str) -> str:
    import json
    return json.dumps(text)


def _read_frame(sock, buffer: bytes, deadline: float) -> tuple:
    def need(n):
        nonlocal buffer
        while len(buffer) < n:
            sock.settimeout(max(0.01, deadline - time.monotonic()))
            chunk = sock.recv(65536)
            if not chunk:
                raise OSError("closed")
            buffer += chunk
    need(2)
    length = buffer[1] & 0x7F
    start = 2
    if length == 126:
        need(4)
        length = struct.unpack(">H", buffer[2:4])[0]
        start = 4
    elif length == 127:
        need(10)
        length = struct.unpack(">Q", buffer[2:10])[0]
        start = 10
    if length > 16 * 1024 * 1024:
        return None, b""
    need(start + length)
    return buffer[start:start + length], buffer[start + length:]


def chrome_pids(profile: str, proc_root: str = "/proc") -> list:
    """The pids of Chrome processes in this pod (this machine's process
    table) that run on `profile`: a stale lock is cleared only when this is
    empty."""
    found = []
    wanted = f"--user-data-dir={profile}".encode("utf-8")
    try:
        names = os.listdir(proc_root)
    except OSError:
        return found
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(os.path.join(proc_root, name, "cmdline"), "rb") as handle:
                argv = handle.read(65536).split(b"\0")
        except OSError:
            continue
        if argv and b"chrom" in os.path.basename(argv[0]) and wanted in argv:
            found.append(int(name))
    return found
