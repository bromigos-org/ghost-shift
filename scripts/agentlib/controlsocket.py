"""The local control socket: a Unix socket that answers PING, and nothing else
yet (docs/control-socket.md).

It lives only in a private runtime directory, checked before anything is
made there:

- `runtime_dir`: the directory the socket goes in (`--dir`, else
  `$XDG_RUNTIME_DIR`). Refused unless it is an absolute path to a real
  directory (not a symbolic link, at that path or at any folder above it),
  owned by the user running this, with no permission bits for group or
  others (0700 or tighter).
- `socket_path`: the socket's own name in it: a plain file name (no `/`,
  no `..`, no leading `.`, nothing but letters, digits, `-`, `_` and `.`),
  and the whole path short enough for a Unix socket address.
- `ControlSocket.start`: refuses to start when anything is already at the
  socket's path (a file, a link, a socket a run left behind), and leaves it
  as it was: nothing is removed, renamed or opened. Recovering a stale socket
  is not done here on purpose. The socket is made with mode 0600 (under a
  umask of 0177 while it binds) and checked to be so.
- `ControlSocket.close`: removes the socket only when the path still names
  the socket this process made (same device and inode); anything else put
  there meanwhile is left alone.

The protocol is one line each way: `PING\\n` answers `PONG\\n`; any other
line answers `ERR unknown command\\n`. Standard library only.
"""

from __future__ import annotations

import errno
import os
import re
import socket
import stat
import threading

__all__ = [
    "UnsafePath", "SocketExists", "DEFAULT_NAME", "MAX_PATH_BYTES", "runtime_dir", "socket_path",
    "ControlSocket", "ping",
]

DEFAULT_NAME = "ghost-shift.sock"
# sun_path is 108 bytes on Linux and 104 on macOS and the BSDs, the last one
# the terminating NUL: 103 bytes is the longest path every one of them takes.
MAX_PATH_BYTES = 103
MAX_LINE = 256
_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")


class UnsafePath(ValueError):
    """The directory or the socket's path is not a safe place for the socket."""


class SocketExists(FileExistsError):
    """Something is already at the socket's path; it was left as it was."""


def runtime_dir(path: str | None = None, env: dict | None = None) -> str:
    """The checked private directory for the socket: `path`, else
    `$XDG_RUNTIME_DIR`. Raises UnsafePath, and makes nothing."""
    env = os.environ if env is None else env
    chosen = path if path else env.get("XDG_RUNTIME_DIR", "")
    if not chosen:
        raise UnsafePath("no runtime directory: give --dir or set XDG_RUNTIME_DIR")
    if "\x00" in chosen or not os.path.isabs(chosen):
        raise UnsafePath(f"runtime directory must be an absolute path: {chosen!r}")
    normal = os.path.normpath(chosen)
    # Every folder on the way, the directory itself included, is what its
    # name says: a symbolic link anywhere would let another name decide.
    parts = normal.split(os.sep)
    walked = os.sep
    for part in parts[1:]:
        if not part:
            continue
        walked = os.path.join(walked, part)
        try:
            info = os.lstat(walked)
        except FileNotFoundError:
            raise UnsafePath(f"runtime directory does not exist: {normal}") from None
        if stat.S_ISLNK(info.st_mode):
            raise UnsafePath(f"runtime directory goes through a symbolic link: {walked}")
    info = os.lstat(normal)
    if not stat.S_ISDIR(info.st_mode):
        raise UnsafePath(f"runtime directory is not a directory: {normal}")
    if info.st_uid != os.geteuid():
        raise UnsafePath(f"runtime directory is owned by another user (uid {info.st_uid}): {normal}")
    if info.st_mode & 0o077:
        raise UnsafePath(f"runtime directory is open to group or others (mode {stat.S_IMODE(info.st_mode):04o}): {normal}")
    return normal


def socket_path(directory: str, name: str = DEFAULT_NAME) -> str:
    """The socket's path in a directory `runtime_dir` checked. Raises UnsafePath."""
    if not isinstance(name, str) or not _NAME_RE.match(name) or name in (".", ".."):
        raise UnsafePath(f"socket name must be a plain file name: {name!r}")
    path = os.path.join(directory, name)
    if len(os.fsencode(path)) > MAX_PATH_BYTES:
        raise UnsafePath(f"socket path is longer than {MAX_PATH_BYTES} bytes: {path}")
    return path


class ControlSocket:
    """The server. `start()` binds and listens, `serve_forever()` answers
    until `close()`; or `start_thread()` for both in the background."""

    def __init__(self, path: str):
        self.path = path
        self._sock: socket.socket | None = None
        self._ident: tuple[int, int] | None = None
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "ControlSocket":
        # A first look gives a clear refusal; bind() itself never replaces
        # an existing path either (EADDRINUSE), so a race changes nothing.
        if os.path.lexists(self.path):
            raise SocketExists(f"refusing to start: something is already at {self.path} (left as it was)")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            sock.bind(self.path)
        except OSError as error:
            sock.close()
            if error.errno == errno.EADDRINUSE:
                raise SocketExists(f"refusing to start: something is already at {self.path} (left as it was)") from None
            raise
        finally:
            os.umask(old)
        info = os.lstat(self.path)
        self._ident = (info.st_dev, info.st_ino)
        try:
            if stat.S_IMODE(info.st_mode) & 0o177:
                raise UnsafePath(f"socket was made with mode {stat.S_IMODE(info.st_mode):04o}, not 0600: {self.path}")
            sock.listen(8)
        except (OSError, UnsafePath):
            sock.close()
            self._remove_own()
            raise
        self._sock = sock
        return self

    def serve_forever(self) -> None:
        sock = self._sock
        if sock is None:
            raise RuntimeError("start() first")
        sock.settimeout(0.2)
        while not self._closed.is_set():
            try:
                conn, _ = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._closed.is_set():
                    return
                raise
            with conn:
                conn.settimeout(2.0)
                try:
                    _answer(conn)
                except OSError:
                    pass

    def start_thread(self) -> "ControlSocket":
        if self._sock is None:
            self.start()
        self._thread = threading.Thread(target=self.serve_forever, name="control-socket", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        """Ask `serve_forever` to return (safe from a signal handler)."""
        self._closed.set()

    def close(self) -> None:
        self._closed.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        if self._sock is not None:
            self._sock.close()
            self._sock = None
        self._remove_own()

    def _remove_own(self) -> None:
        """Remove the path only while it still names the socket made here."""
        if self._ident is None:
            return
        try:
            info = os.lstat(self.path)
        except FileNotFoundError:
            self._ident = None
            return
        if stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == self._ident:
            os.unlink(self.path)
        self._ident = None

    def __enter__(self) -> "ControlSocket":
        return self.start_thread()

    def __exit__(self, *exc) -> None:
        self.close()


def _answer(conn: socket.socket) -> None:
    data = b""
    while b"\n" not in data and len(data) <= MAX_LINE:
        chunk = conn.recv(MAX_LINE)
        if not chunk:
            break
        data += chunk
    line = data.split(b"\n", 1)[0].strip()
    conn.sendall(b"PONG\n" if line == b"PING" else b"ERR unknown command\n")


def ping(path: str, timeout: float = 2.0) -> str:
    """Send PING to the socket at `path` and return the answer's line."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(b"PING\n")
        data = b""
        while b"\n" not in data and len(data) <= MAX_LINE:
            chunk = sock.recv(MAX_LINE)
            if not chunk:
                break
            data += chunk
    return data.split(b"\n", 1)[0].decode("utf-8", "replace")
