"""The local control socket: a Unix socket that answers PING, and nothing else
yet (docs/control-socket.md).

It lives only in a private runtime directory, checked before anything is
made there:

- `runtime_dir`: the directory the socket goes in (`--dir`, else
  `$XDG_RUNTIME_DIR`). Refused unless it is an absolute path to a real
  directory (not a symbolic link, at that path or at any folder above it),
  owned by the user running this, with no permission bits for group or
  others (0700 or tighter). It is opened one folder at a time with
  O_NOFOLLOW, and the checks are made on the opened directory itself.
- `socket_path`: the socket's own name in it: a plain file name (no `/`,
  no `..` anywhere, no leading `.`, nothing but letters, digits, `-`, `_`
  and `.`, matched against the whole name), and the whole path short enough
  for a Unix socket address.
- `ControlSocket.start`: checks its own path the same way (a direct caller
  gets no less than the command line), then works only through the opened
  directory, never by its name again: the socket is bound under a random
  name in that directory (through /proc/self/fd, so a directory swapped in
  at the same name meanwhile is never used), its identity is read from
  there, and it is hard-linked to its real name, which fails when anything
  is already there. So it refuses to start when anything is at the socket's
  path (a file, a link, a socket a run left behind), and leaves that path as
  it was: nothing is removed, renamed, opened or followed. Recovering a
  stale socket is not done here on purpose. The socket is made with mode
  0600 (under a umask of 0177 while it binds) and checked to be so. Linux
  only (it needs /proc/self/fd and O_PATH).
- `ControlSocket.close`: moves the path aside to a fresh random name in the
  same directory (an atomic rename), and removes it only when it is the
  socket this process made (same device and inode); anything else is put
  back under its name.

The protocol is one line each way: `PING\\n` answers `PONG\\n`; any other
line answers `ERR unknown command\\n`. A client that hangs up or stalls is
expected and ignored; any other error on a connection is logged and counted
(`ControlSocket.errors`). Standard library only.
"""

from __future__ import annotations

import errno
import logging
import os
import re
import secrets
import socket
import stat
import threading

__all__ = [
    "UnsafePath", "SocketExists", "DEFAULT_NAME", "MAX_PATH_BYTES", "runtime_dir", "socket_path",
    "ControlSocket", "ping",
]

log = logging.getLogger(__name__)

DEFAULT_NAME = "ghost-shift.sock"
# sun_path is 108 bytes on Linux and 104 on macOS and the BSDs, the last one
# the terminating NUL: 103 bytes is the longest path every one of them takes.
MAX_PATH_BYTES = 103
MAX_LINE = 256
_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
# A client that hangs up or stalls: nothing to report.
_EXPECTED = (socket.timeout, ConnectionResetError, BrokenPipeError, ConnectionAbortedError)


class UnsafePath(ValueError):
    """The directory or the socket's path is not a safe place for the socket."""


class SocketExists(FileExistsError):
    """Something is already at the socket's path; it was left as it was."""


def _open_private_dir(path: str) -> tuple[str, int]:
    """Open the directory one folder at a time, never following a symbolic
    link, and check the opened directory: (normalised path, fd). Raises
    UnsafePath, and makes nothing."""
    if not path or "\x00" in path or not os.path.isabs(path):
        raise UnsafePath(f"runtime directory must be an absolute path: {path!r}")
    normal = os.path.normpath(path)
    flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open("/", flags)
    walked = os.sep
    try:
        for part in normal.split(os.sep):
            if not part:
                continue
            walked = os.path.join(walked, part)
            try:
                nfd = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                raise UnsafePath(f"runtime directory does not exist: {normal}") from None
            except OSError as error:
                if error.errno in (errno.ELOOP, errno.ENOTDIR):
                    info = os.lstat(walked) if os.path.lexists(walked) else None
                    if info is not None and stat.S_ISLNK(info.st_mode):
                        raise UnsafePath(f"runtime directory goes through a symbolic link: {walked}") from None
                    raise UnsafePath(f"runtime directory is not a directory: {walked}") from None
                raise UnsafePath(f"runtime directory cannot be opened ({error.strerror}): {walked}") from None
            os.close(fd)
            fd = nfd
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode):
            raise UnsafePath(f"runtime directory is not a directory: {normal}")
        if info.st_uid != os.geteuid():
            raise UnsafePath(f"runtime directory is owned by another user (uid {info.st_uid}): {normal}")
        if info.st_mode & 0o077:
            raise UnsafePath(f"runtime directory is open to group or others (mode {stat.S_IMODE(info.st_mode):04o}): {normal}")
    except BaseException:
        os.close(fd)
        raise
    return normal, fd


def runtime_dir(path: str | None = None, env: dict | None = None) -> str:
    """The checked private directory for the socket: `path`, else
    `$XDG_RUNTIME_DIR`. Raises UnsafePath, and makes nothing."""
    env = os.environ if env is None else env
    chosen = path if path else env.get("XDG_RUNTIME_DIR", "")
    if not chosen:
        raise UnsafePath("no runtime directory: give --dir or set XDG_RUNTIME_DIR")
    normal, fd = _open_private_dir(chosen)
    os.close(fd)
    return normal


def socket_path(directory: str, name: str = DEFAULT_NAME) -> str:
    """The socket's path in a directory `runtime_dir` checked. Raises UnsafePath."""
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name) or ".." in name:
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
        self.errors = 0
        self._sock: socket.socket | None = None
        self._dir_fd: int | None = None
        self._name = ""
        self._ident: tuple[int, int] | None = None
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "ControlSocket":
        if not os.path.isdir("/proc/self/fd"):
            raise OSError(errno.ENOSYS, "the control socket needs Linux's /proc/self/fd")
        directory, name = os.path.split(self.path)
        if not directory:
            raise UnsafePath(f"runtime directory must be an absolute path: {self.path!r}")
        normal, fd = _open_private_dir(directory)
        try:
            if socket_path(normal, name) != os.path.normpath(self.path):
                raise UnsafePath(f"socket path is not in its checked directory: {self.path}")
            self._bind(fd, name)
        except BaseException:
            os.close(fd)
            raise
        self._dir_fd, self._name = fd, name
        return self

    def _bind(self, fd: int, name: str) -> None:
        # A first look gives a clear refusal; the hard link below is what
        # holds, since link() never replaces an existing path.
        if _lexists_at(fd, name):
            raise SocketExists(f"refusing to start: something is already at {self.path} (left as it was)")
        temp = f".{name}.{secrets.token_hex(8)}"
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            sock.bind(f"/proc/self/fd/{fd}/{temp}")
        except BaseException:
            sock.close()
            raise
        finally:
            os.umask(old)
        try:
            info = os.stat(temp, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISSOCK(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o177:
                raise UnsafePath(f"socket was made with mode {stat.S_IMODE(info.st_mode):04o}, not 0600: {self.path}")
            try:
                os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            except FileExistsError:
                raise SocketExists(f"refusing to start: something is already at {self.path} (left as it was)") from None
            self._ident = (info.st_dev, info.st_ino)
            sock.listen(8)
        except BaseException:
            sock.close()
            self._dir_fd, self._name = fd, name
            self._remove_own()
            self._dir_fd, self._name = None, ""
            raise
        finally:
            try:
                os.unlink(temp, dir_fd=fd)
            except FileNotFoundError:
                pass
        self._sock = sock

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
                except _EXPECTED:
                    pass
                except OSError as error:
                    self.errors += 1
                    log.warning("control socket: a connection failed: %s", error)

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
        if self._dir_fd is not None:
            os.close(self._dir_fd)
            self._dir_fd = None

    def _remove_own(self) -> None:
        """Remove the socket's name only while it names the socket made here.
        The name is first renamed to a fresh random name in the same directory
        (atomic, and nothing else can be there), so what is checked is what
        is removed; anything else is put back."""
        fd, name, ident = self._dir_fd, self._name, self._ident
        self._ident = None
        if fd is None or ident is None:
            return
        aside = f".{name}.gone.{secrets.token_hex(8)}"
        try:
            os.rename(name, aside, src_dir_fd=fd, dst_dir_fd=fd)
        except FileNotFoundError:
            return
        info = os.stat(aside, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISSOCK(info.st_mode) and (info.st_dev, info.st_ino) == ident:
            os.unlink(aside, dir_fd=fd)
            return
        # Not ours: put it back without replacing anything that appeared since.
        try:
            if stat.S_ISDIR(info.st_mode):
                if _lexists_at(fd, name):
                    raise FileExistsError(name)
                os.rename(aside, name, src_dir_fd=fd, dst_dir_fd=fd)
            else:
                os.link(aside, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                os.unlink(aside, dir_fd=fd)
        except FileExistsError:
            log.warning("control socket: %s was replaced twice while closing; the replacement is kept as %s", self.path, aside)

    def __enter__(self) -> "ControlSocket":
        return self.start_thread()

    def __exit__(self, *exc) -> None:
        self.close()


def _lexists_at(fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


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
