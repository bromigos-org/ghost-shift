"""A run chain's files, in and out (docs/security.md, "A run as a chain of
runs"; runchain.py): a listener of its own, so that a stream of hundreds of
megabytes never takes a place, a thread or memory from the ghosts' calls.

`GET|PUT /v1/run/files/<step>/<name>`, `Authorization: Bearer <grant>`. The
session store says what a grant opens; this only carries bytes between the
caller and the lab's object storage, a chunk at a time, and hashes them on the
way. A file counts once its bytes are in the storage and have the hash that
was said first. What a job sends is never opened here.

A place for large files (over SMALL_BYTES) and others for small ones, each
kind of its own number; no place: 503, before a byte is read. Every stream has
a time limit. The storage's login is this listener's alone, for one bucket.

Standard library only.
"""

from __future__ import annotations

import hashlib
import http.client
import http.server
import json
import re
import socket
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone

__all__ = ["LIMITS", "FileHandler", "Files", "Storage"]

CHUNK = 256 * 1024
SMALL_BYTES = 8 * 1024 * 1024
LARGE_PLACES, SMALL_PLACES = 4, 8
STREAM_SECONDS = 300.0           # the whole of one file
IDLE_SECONDS = 30.0              # between two chunks
HEAD_BYTES = 16 * 1024
HEAD_SECONDS = 10.0              # for the request's head
STORE_SECONDS = 20.0             # for the storage's answer after the last byte
# More connections than places: who finds none is told so, not cut off.
LIMITS = {"max_connections": 32, "max_per_source": 6}
_PATH_RE = re.compile(r"/v1/run/files/([a-z][a-z-]{0,30})/([a-z][a-z0-9-]{0,30})")
_BEARER_RE = re.compile(r"Bearer ([A-Za-z0-9_-]{43})")
_HASH_RE = re.compile(r"[0-9a-f]{64}")
EMPTY = hashlib.sha256(b"").hexdigest()


def way_of(name: str) -> str:
    """A result is `out`, or the `session` beside it; every other name is a file that went in."""
    return "out" if name in ("out", "session") else "in"


class StorageError(OSError):
    """The object storage did not take or give a file."""


class Storage:
    """One bucket of the lab's object storage. `sign`: broker.py
    `sigv4_headers`; `keys`: () -> (access key, secret key) or None."""

    def __init__(self, endpoint: str, bucket: str, region: str, keys, sign):
        self.endpoint, self.bucket, self.region, self.keys, self.sign = endpoint, bucket, region, keys, sign

    def _open(self, method: str, key: str, sha: str, extra: dict | None = None) -> tuple:
        """(the connection, with the request's head sent)."""
        found = self.keys()
        if found is None:
            raise StorageError("no storage key")
        path = f"/{self.bucket}/{urllib.parse.quote(key, safe='/-_.~')}"
        headers = self.sign(method, self.endpoint + path, self.region, *found, sha, datetime.now(timezone.utc), extra)
        parts = urllib.parse.urlsplit(self.endpoint)
        kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        connection = kind(parts.hostname, parts.port, timeout=IDLE_SECONDS)
        try:
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in headers.items():
                connection.putheader(name, value)
            connection.endheaders()
        except (OSError, http.client.HTTPException) as error:
            connection.close()
            raise StorageError(type(error).__name__) from None
        return connection

    def put(self, key: str, sha: str, size: int, chunks) -> None:
        """The bytes of `chunks` under `key`. The storage is told the hash and the length first: other bytes are no object there."""
        connection = self._open("PUT", key, sha, {"content-length": str(size)})
        try:
            for chunk in chunks:
                try:
                    connection.send(chunk)
                except OSError as error:
                    raise StorageError(type(error).__name__) from None
            try:
                connection.sock.settimeout(STORE_SECONDS)
                answer = connection.getresponse()
                answer.read(4096)
            except (OSError, http.client.HTTPException) as error:
                raise StorageError(type(error).__name__) from None
            if answer.status != 200:
                raise StorageError(f"storage_{answer.status}")
        finally:
            connection.close()

    def get(self, key: str, size: int):
        """(the connection, its answer) with exactly `size` bytes to read."""
        connection = self._open("GET", key, EMPTY)
        try:
            answer = connection.getresponse()
            if answer.status != 200 or answer.length != size:
                raise StorageError(f"storage_{answer.status}")
            return connection, answer
        except (OSError, http.client.HTTPException) as error:
            connection.close()
            raise error if isinstance(error, StorageError) else StorageError(type(error).__name__) from None

    def copy(self, key: str, to: str) -> bool:
        """The same bytes under another name of the bucket, made by the storage itself. True when it says so: S3 may begin its
        answer with 200 and tell of a failure in the body."""
        try:
            connection = self._open("PUT", to, EMPTY, {"content-length": "0", "x-amz-copy-source": f"/{self.bucket}/{urllib.parse.quote(key, safe='/-_.~')}"})
        except StorageError:
            return False
        try:
            connection.sock.settimeout(STORE_SECONDS)
            answer = connection.getresponse()
            said = answer.read(16384)
            return answer.status == 200 and b"<CopyObjectResult" in said and b"<Error" not in said
        except (OSError, http.client.HTTPException):
            return False
        finally:
            connection.close()

    def delete(self, key: str) -> bool:
        """True when it is there no more."""
        try:
            connection = self._open("DELETE", key, EMPTY)
        except StorageError:
            return False
        try:
            answer = connection.getresponse()
            answer.read(4096)
            return answer.status in (200, 204, 404)
        except (OSError, http.client.HTTPException):
            return False
        finally:
            connection.close()


@dataclass
class Files:
    """What the listener's requests share. `ask(do, **fields)`: the session
    store's answer for the one business, or None; `kept(done)`: called when a file
    made a step due."""
    storage: Storage
    ask: object
    log: object
    kept: object
    grant_hash: object
    most: dict                          # a result's name -> its most bytes
    clock: object = time.time
    large: int = LARGE_PLACES
    small: int = SMALL_PLACES
    busy: dict = field(default_factory=lambda: {"large": 0, "small": 0})
    counts: dict = field(default_factory=lambda: {"in": 0, "out": 0, "bytes": 0, "refused_busy": 0, "failed": 0})
    lock: threading.Lock = field(default_factory=threading.Lock)

    def enter(self, size: int) -> str:
        kind = "large" if size > SMALL_BYTES else "small"
        with self.lock:
            if self.busy[kind] >= (self.large if kind == "large" else self.small):
                self.counts["refused_busy"] += 1
                return ""
            self.busy[kind] += 1
            return kind

    def leave(self, kind: str) -> None:
        with self.lock:
            self.busy[kind] -= 1

    def count(self, name: str, more: int = 1) -> None:
        with self.lock:
            self.counts[name] += more

    def observed(self) -> dict:
        with self.lock:
            return {**self.counts, "large_now": self.busy["large"], "small_now": self.busy["small"], "large_most": self.large, "small_most": self.small}


class _Slow(OSError):
    """The stream ran past its time."""


class _Head:
    """The connection's reader while the request's head comes in: the whole head at most, not each line of it."""

    def __init__(self, inner, left: int = HEAD_BYTES):
        self.inner, self.left = inner, left

    def readline(self, limit: int = -1) -> bytes:
        if self.left <= 0:
            raise http.client.LineTooLong("the head")          # answered 431
        line = self.inner.readline(self.left if limit < 0 else min(limit, self.left))
        self.left -= len(line)
        return line

    def __getattr__(self, name):
        return getattr(self.inner, name)


class FileHandler(http.server.BaseHTTPRequestHandler):
    """One request a connection. `self.server.app` is Files."""
    server_version, sys_version = "agent-broker", ""
    protocol_version = "HTTP/1.1"
    timeout = IDLE_SECONDS

    def setup(self) -> None:
        super().setup()
        self.rfile = _Head(self.rfile)
        # A head that trickles in would hold its connection for ever: cut off, unless it is there in time.
        self._head = threading.Timer(HEAD_SECONDS, self._cut)
        self._head.daemon = True
        self._head.start()

    def _cut(self) -> None:
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def parse_request(self) -> bool:
        try:
            return super().parse_request()
        finally:
            self.rfile = self.rfile.inner
            self._head.cancel()

    def finish(self) -> None:
        self._head.cancel()
        try:
            super().finish()
        except OSError:             # the caller went away before its answer
            pass

    def handle_expect_100(self) -> bool:
        return True                 # `do_PUT` says "go on", once the file may come

    def log_message(self, *_args) -> None:
        pass

    def _answer(self, status: int, document: dict, more: dict | None = None) -> None:
        raw = json.dumps(document, separators=(",", ":")).encode()
        self.close_connection = True
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", "Content-Length": str(len(raw)), "Connection": "close", "Cache-Control": "no-store", **(more or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def _said(self, result: str, **more) -> None:
        self.server.app.log(event="run_files", result=result, remote=self.client_address[0], **more)

    def _asked(self) -> tuple | None:
        """(step, name, the grant's hash), or None when it was answered."""
        found = _PATH_RE.fullmatch(self.path)
        if found is None:
            self._answer(404, {"error": "not found"})
            return None
        grant = _BEARER_RE.fullmatch(self.headers.get("Authorization") or "")
        if grant is None:
            self._said("refused", reason="no_grant")
            self._answer(403, {"error": "forbidden"})
            return None
        return found.group(1), found.group(2), self.server.app.grant_hash(grant.group(1))

    def _refused(self, answer: dict | None, step: str, name: str) -> None:
        """What the store said no to. Nothing of a grant is told apart."""
        if answer is None:
            self._said("unavailable", step=step, name=name)
            return self._answer(503, {"error": "unavailable"}, {"Retry-After": "10"})
        why = answer["refused"]
        self._said("refused", reason=why, step=step, name=name)
        status, word = {"no_such_file": (404, "no_such_file"), "other_bytes": (409, "other_bytes"), "too_many": (429, "too_many")}.get(why, (403, "forbidden"))
        return self._answer(status, {"error": word})

    def do_GET(self) -> None:
        asked, app = self._asked(), self.server.app
        if asked is None:
            return
        step, name, grant = asked
        found = app.ask("file", grant=grant, step=step, way=way_of(name), name=name)
        if found is None or "refused" in found:
            return self._refused(found, step, name)
        kind = app.enter(found["bytes"])
        if not kind:
            return self._answer(503, {"error": "busy"}, {"Retry-After": "5"})
        began, connection = time.monotonic(), None
        try:
            connection, answer = app.storage.get(found["key"], found["bytes"])
            self.close_connection = True
            self.send_response(200)
            for header, value in {"Content-Type": "application/octet-stream", "Content-Length": str(found["bytes"]), "X-Sha256": found["sha256"],
                                  "Connection": "close", "Cache-Control": "no-store"}.items():
                self.send_header(header, value)
            self.end_headers()
            left = found["bytes"]
            while left:
                if time.monotonic() - began > STREAM_SECONDS:
                    raise _Slow("too slow")
                chunk = answer.read(min(CHUNK, left))
                if not chunk:
                    raise StorageError("ended_early")
                self.wfile.write(chunk)
                left -= len(chunk)
        except StorageError as error:
            app.count("failed")
            self._said("failed", reason=str(error)[:60], step=step, name=name)
            if connection is None:          # nothing was sent yet; later, the short answer says it
                self._answer(503, {"error": "unavailable"}, {"Retry-After": "10"})
            return
        except (OSError, http.client.HTTPException) as error:
            app.count("failed")
            self._said("broken", reason=type(error).__name__, step=step, name=name)
            return
        finally:
            app.leave(kind)
            if connection is not None:
                connection.close()
        app.count("out")
        app.count("bytes", found["bytes"])
        self._said("given", step=step, name=name, bytes=found["bytes"], seconds=round(time.monotonic() - began, 2))

    def do_PUT(self) -> None:
        asked, app = self._asked(), self.server.app
        if asked is None:
            return
        step, name, grant = asked
        size, sha = self.headers.get("Content-Length") or "", self.headers.get("X-Sha256") or ""
        if self.headers.get("Transfer-Encoding") or not re.fullmatch(r"[1-9][0-9]{0,11}", size) or not _HASH_RE.fullmatch(sha):
            return self._answer(400, {"error": "bad_request"})
        size = int(size)
        if name in app.most and size > app.most[name]:
            self._said("too_big", step=step, name=name, bytes=size)
            return self._answer(413, {"error": "too_big", "bytes": size, "limit": app.most[name]})
        if way_of(name) == "out" and name not in app.most:
            return self._answer(403, {"error": "forbidden"})
        kind = app.enter(size)
        if not kind:
            return self._answer(503, {"error": "busy"}, {"Retry-After": "5"})
        began = time.monotonic()
        try:
            place = app.ask("put", grant=grant, step=step, name=name, sha256=sha, bytes=size)
            if place is None or "refused" in place or place["way"] != way_of(name):
                return self._refused(place if place is None or "refused" in place else {"refused": "not_yours"}, step, name)
            if place["kept"]:
                return self._answer(200, {"stored": True})
            seen = hashlib.sha256()
            if self.headers.get("Expect", "").lower() == "100-continue":
                self.send_response_only(100)
                self.end_headers()
            app.storage.put(place["key"], sha, size, self._body(size, seen, began))
            if seen.hexdigest() != sha:         # the storage refused it already, if it checks; here it is checked whatever that does
                self._said("other_hash", step=step, name=name)
                return self._answer(400, {"error": "other_hash"})
            answer = None
            for _ in range(3):
                answer = app.ask("kept", grant=grant, step=step, name=name, key=place["key"], sha256=sha)
                if answer is not None:
                    break
            if answer is None or "refused" in answer:
                return self._refused(answer, step, name)
        except StorageError as error:
            app.count("failed")
            self._said("failed", reason=str(error)[:60], step=step, name=name)
            return self._answer(503, {"error": "unavailable"}, {"Retry-After": "10"})
        except OSError as error:                # the caller went away, or was too slow
            app.count("failed")
            self._said("broken", reason=type(error).__name__, step=step, name=name)
            self.close_connection = True
            return
        finally:
            app.leave(kind)
        app.count("in")
        app.count("bytes", size)
        self._said("stored", step=step, name=name, bytes=size, seconds=round(time.monotonic() - began, 2), state=answer["state"])
        self._answer(200, {"stored": True})
        if answer.get("done"):
            app.kept(answer["done"])

    def _body(self, size: int, seen, began: float):
        left = size
        while left:
            if time.monotonic() - began > STREAM_SECONDS:
                raise _Slow("too slow")
            chunk = self.rfile.read1(min(CHUNK, left))
            if not chunk:
                raise _Slow("ended early")
            seen.update(chunk)
            left -= len(chunk)
            yield chunk
