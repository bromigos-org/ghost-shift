"""The model's own OS user on VECTOR's desk (docs/desk.md, "The model's own
user").

deskd holds what the model must never touch: the session and media grants,
the seat key, the model-gateway key, Chrome's profile (the seat's cookies),
the display and Chrome's DevTools. The model (the Claude CLI) and every tool
it runs (its shell, its MCP servers) run as another, unprivileged user,
`desk-model` by default (DESK_MODEL_USER), which can read none of them. What
it may do on the desk it asks deskd for, over deskd's API (an allowlist,
with an audit line per call).

How deskd starts a process as that user, without passing it a secret on a
command line (sudo logs command lines, and /proc shows them):
  * as root: `setpriv` to the user, its group, no other groups;
  * otherwise: `sudo -n -u <user>` (the workflow's runner, which has sudo);
  * on the always-on desk neither: its pod lets nothing gain a privilege, so
    the model has a container of its own there, which Kubernetes starts as the
    model's user, and deskd asks that container's host (desk/modelhost.py,
    DESK_MODEL_HOST) to start it (HostedModelUser).
In the first two the first line on the process's stdin is its environment, its
directory, its argv and any file it writes for itself, which a small
launcher reads before it becomes the real program (LAUNCHER). The rest of
stdin is the program's own.

Standard library only.
"""

from __future__ import annotations

import json
import os
import pwd
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

DEFAULT_USER = "desk-model"
SAFE_PATH = "/usr/local/bin:/usr/bin:/bin"
# The interpreter the model's user runs the launcher and probes with: the
# system's, which every user can run (deskd's own may be in a folder of its own).
PYTHON = "/usr/bin/python3" if os.access("/usr/bin/python3", os.X_OK) else sys.executable

# Runs as the model's user: reads one JSON line from fd 0 (byte by byte, so
# nothing after it is taken from the program), writes the files it names in
# its own directories, then becomes the program.
LAUNCHER = r"""
import json, os, sys
line = bytearray()
while not line.endswith(b"\n"):
    chunk = os.read(0, 1)
    if not chunk:
        sys.exit(70)
    line += chunk
    if len(line) > 8 << 20:
        sys.exit(71)
spec = json.loads(line)
os.umask(0o022)
for path, text in (spec.get("files") or {}).items():
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
os.chdir(spec["cwd"])
os.execvpe(spec["argv"][0], spec["argv"], spec["env"])
"""

# Runs as the model's user: which of the paths on stdin it can read, list,
# or (a Unix socket) connect to. deskd refuses to start the brain while any
# of its secrets is on that list.
PROBE = r"""
import json, os, socket, stat, sys
found = []
for path in json.load(sys.stdin):
    try:
        mode = os.stat(path).st_mode
        if stat.S_ISDIR(mode):
            os.listdir(path)
        elif stat.S_ISSOCK(mode):
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(2)
            s.connect(path)
            s.close()
        else:
            with open(path, "rb") as handle:
                handle.read(1)
        found.append(path)
    except OSError:
        pass
print(json.dumps(found))
"""


# Runs as the model's user: whether a WebSocket upgrade at the address on
# stdin is answered (it must not be, for Chrome's DevTools).
REACH = r"""
import base64, os, socket, sys, urllib.parse
u = urllib.parse.urlsplit(sys.stdin.read().strip())
try:
    s = socket.create_connection((u.hostname, u.port), timeout=5)
    s.settimeout(5)
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall(("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (u.path, u.hostname, u.port, key)).encode())
    print("yes" if s.recv(64).startswith(b"HTTP/1.1 101") else "no")
except OSError:
    print("no")
"""


class ModelUser:
    """The model's OS user, and how deskd starts processes as it."""

    def __init__(self, name: str = "", runner=subprocess.run):
        self.name = name or os.environ.get("DESK_MODEL_USER") or DEFAULT_USER
        self.run_ = runner
        self.uid = self.gid = -1
        self.home = ""
        self.how = ""
        self.why = ""
        try:
            entry = pwd.getpwnam(self.name)
            self.uid, self.gid, self.home = entry.pw_uid, entry.pw_gid, entry.pw_dir
        except KeyError:
            self.why = f"there is no user {self.name} on this machine (desk/ensure-desk.sh makes it)"
            return
        if self.uid == 0 or self.uid == os.geteuid():
            self.why = f"{self.name} is root or deskd's own user"
            self.uid = -1
            return
        if os.geteuid() == 0:
            self.how = "root"
        else:
            try:
                done = self.run_(["sudo", "-n", "-u", self.name, "--", "/bin/true"], capture_output=True, timeout=20)
                if done.returncode == 0:
                    self.how = "sudo"
                else:
                    self.why = f"deskd may not run commands as {self.name} (sudo said: {done.stderr.decode('utf-8', 'replace').strip()[:160]})"
            except (OSError, subprocess.SubprocessError) as error:
                self.why = f"deskd may not run commands as {self.name} ({type(error).__name__})"

    @staticmethod
    def default_name() -> str:
        return os.environ.get("DESK_MODEL_USER") or DEFAULT_USER

    @property
    def ready(self) -> bool:
        return bool(self.how) and self.uid > 0

    def prefix(self) -> list:
        """The command line that runs what follows it as the model's user."""
        if self.how == "root":
            return ["setpriv", f"--reuid={self.uid}", f"--regid={self.gid}", "--clear-groups", "--"]
        if self.how == "sudo":
            return ["sudo", "-n", "-u", self.name, "--"]
        raise RuntimeError(self.why or "the model's user is not ready")

    def command(self, argv: list, env: dict | None = None) -> list:
        """argv as the model's user, with a clean environment (only `env`;
        never put a secret in it: it is on the command line)."""
        clean = {"PATH": SAFE_PATH, "LANG": "C.UTF-8", **(env or {})}
        return self.prefix() + ["/usr/bin/env", "-i"] + [f"{k}={v}" for k, v in clean.items()] + argv

    def run(self, argv: list, stdin: bytes = b"", timeout: float = 30) -> subprocess.CompletedProcess:
        return self.run_(self.command(argv), input=stdin, capture_output=True, timeout=timeout)

    def spawn(self, argv: list, env: dict, cwd: str, files: dict | None = None, **popen) -> subprocess.Popen:
        """Start argv as the model's user with exactly `env`, in `cwd`.
        Secrets (the Claude token) go in `env`: they travel on the process's
        stdin, never on a command line or in a file of deskd's."""
        proc = subprocess.Popen(self.command([PYTHON, "-I", "-c", LAUNCHER]), stdin=subprocess.PIPE, **popen)
        spec = {"argv": argv, "env": env, "cwd": cwd, "files": files or {}}
        proc.stdin.write((json.dumps(spec) + "\n").encode("utf-8"))
        proc.stdin.flush()
        return proc

    def make_dir(self, parent: str, prefix: str) -> str:
        """A new directory of the model's own under `parent` (0755: deskd
        reads what the model saves, after checking the file is the model's)."""
        done = self.run([PYTHON, "-I", "-c",
                         "import os, sys, tempfile; d = tempfile.mkdtemp(prefix=sys.argv[1], dir=sys.argv[2]); os.chmod(d, 0o755); "
                         "[os.mkdir(os.path.join(d, n), 0o755) for n in ('home', 'work', 'out')]; print(d)", prefix, parent])
        path = done.stdout.decode("utf-8", "replace").strip()
        if done.returncode != 0 or not path.startswith(parent):
            raise RuntimeError(f"the model's user could not make its directory in {parent}: {done.stderr.decode('utf-8', 'replace')[:200]}")
        return path

    def readable(self, paths: list) -> list:
        """Which of `paths` the model's user can read, list or connect to."""
        done = self.run([PYTHON, "-I", "-c", PROBE], stdin=json.dumps([p for p in paths if p]).encode("utf-8"))
        if done.returncode != 0:
            raise RuntimeError(f"the probe as {self.name} failed: {done.stderr.decode('utf-8', 'replace')[:200]}")
        found = json.loads(done.stdout.decode("utf-8") or "[]")
        return [p for p in found if isinstance(p, str)]

    def reaches(self, url: str) -> bool:
        """Whether the model's user gets a WebSocket at `url` (deskd's
        DevTools for its helpers: it must not). The address goes on stdin."""
        done = self.run([PYTHON, "-I", "-c", REACH], stdin=url.encode("utf-8"))
        return done.stdout.decode("utf-8", "replace").strip() != "no"

    def stop_all(self) -> None:
        """Every process of the model's user ends (its brain, its tools,
        anything they left running). Only ever the model's own processes:
        `kill -1` as that user reaches no one else's."""
        if not self.ready:
            return
        try:
            self.run(["/bin/kill", "-KILL", "-1"], timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass

    def remove(self, path: str) -> None:
        """Remove a directory of the model's own (as the model)."""
        if self.ready and path and os.path.isabs(path):
            try:
                self.run(["/bin/rm", "-rf", "--one-file-system", "--", path], timeout=60)
            except (OSError, subprocess.SubprocessError):
                pass


class Hosted:
    """A process in the model's container, as deskd's code uses a
    subprocess.Popen: its stdin and stdout are deskd's own pipes, its end and
    its signals go over the connection that started it."""

    def __init__(self, conn: socket.socket, pid: int, argv: list, stdin=None, stdout=None, stderr=None):
        self.conn, self.pid, self.args = conn, pid, argv
        self.stdin, self.stdout, self.stderr = stdin, stdout, stderr
        self.returncode: int | None = None
        self.ended = threading.Event()
        threading.Thread(target=self._watch, name="model-process", daemon=True).start()

    def _watch(self) -> None:
        import modelhost  # beside this file
        code = -signal.SIGKILL      # no word of its end: its container is gone, and it with it
        try:
            line = modelhost.read_line(self.conn)
            code = int(json.loads(line)["exit"]) if line else code
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.returncode = code
        self.ended.set()
        self.conn.close()

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if not self.ended.wait(timeout):
            raise subprocess.TimeoutExpired(self.args, timeout)
        return self.returncode

    def send_signal(self, number: int) -> None:
        if not self.ended.is_set():
            try:
                self.conn.sendall((json.dumps({"signal": int(number)}) + "\n").encode("ascii"))
            except OSError:
                pass

    def terminate(self) -> None:
        self.send_signal(signal.SIGTERM)

    def kill(self) -> None:
        self.send_signal(signal.SIGKILL)


class HostedModelUser(ModelUser):
    """The model's user in a container of its own (the always-on desk's pod;
    desk/modelhost.py). deskd never becomes that user: it asks the
    container's host, a process of that user, which the kernel vouches for."""

    def __init__(self, name: str = "", wait: float = 0.0):
        import modelhost  # beside this file
        self.host = modelhost
        self.name = name or self.default_name()
        self.uid = self.gid = -1
        self.home = self.how = self.why = ""
        try:
            entry = pwd.getpwnam(self.name)
        except KeyError:
            self.why = f"there is no user {self.name} in this image"
            return
        if entry.pw_uid in (0, os.geteuid()):
            self.why = f"{self.name} is root or deskd's own user"
            return
        self.uid, self.gid, self.home, self.how = entry.pw_uid, entry.pw_gid, entry.pw_dir, "its own container"
        until = time.monotonic() + wait
        while not self.ready and time.monotonic() < until:
            time.sleep(0.5)

    @property
    def ready(self) -> bool:
        """Asked each time: the container can stop and start again under a desk that stays up."""
        if self.uid <= 0:
            return False
        found = self.host.ping()
        self.why = ("" if found == self.uid else f"{self.name}'s container does not answer" if found < 0 else
                    f"the model's container runs as uid {found}, not as {self.name} ({self.uid})")
        return not self.why

    def prefix(self) -> list:
        raise RuntimeError("the model's user has a container of its own: there is no command line that becomes it")

    def command(self, argv: list, env: dict | None = None) -> list:
        """For the terminal alone: deskd's side of a shell in the model's container (no secret in `env`: it is
        on a command line)."""
        clean = {"PATH": SAFE_PATH, "LANG": "C.UTF-8", **(env or {})}
        return [PYTHON, "-I", os.path.abspath(self.host.__file__), "attach", json.dumps({"argv": argv, "env": clean, "cwd": "/"})]

    def request(self, request: dict, fds: tuple = (), take: int = 0, timeout: float = 20) -> tuple:
        """(the connection, the process's number, the descriptors it handed back) of one spawn; RuntimeError
        with the host's word when it did not start."""
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        got: list = []
        try:
            conn.settimeout(timeout)
            conn.connect(self.host.address())
            if self.host.peer(conn) != self.uid:
                raise RuntimeError(f"the model's container is not {self.name}'s")
            self.host.send_request(conn, request, fds)
            if take:
                head, got = self.host.recv_fds(conn, 1, take)
                line = head + self.host.read_line(conn)
            else:
                line = self.host.read_line(conn)
            answer = json.loads(line or b"{}")
            if answer.get("ok") is not True or (take and len(got) != take):
                raise RuntimeError(str(answer.get("error") or "the model's container did not start it")[:300])
            conn.settimeout(None)
            return conn, int(answer["pid"]), tuple(got)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
            conn.close()
            for fd in got:
                os.close(fd)
            raise error if isinstance(error, RuntimeError) else RuntimeError(
                f"{self.name}'s container did not answer ({type(error).__name__})") from None

    def _start(self, argv: list, env: dict, cwd: str, files: dict, stdout, stderr) -> Hosted:
        """argv there, its stdin a pipe of deskd's; `stdout` and `stderr` as subprocess says them (PIPE, or nothing kept)."""
        theirs_in, mine_in = os.pipe()
        mine: dict = {}
        theirs = [theirs_in]
        try:
            for which, kind in (("stdout", stdout), ("stderr", stderr)):
                if kind == subprocess.PIPE:
                    mine[which], write = os.pipe()
                else:
                    write = os.open(os.devnull, os.O_WRONLY | os.O_CLOEXEC)
                theirs.append(write)
            conn, pid, _ = self.request({"op": "spawn", "argv": argv, "env": env, "cwd": cwd, "files": files}, tuple(theirs))
        except BaseException:
            for fd in (mine_in, *mine.values()):
                os.close(fd)
            raise
        finally:
            for fd in theirs:
                os.close(fd)
        return Hosted(conn, pid, argv, stdin=os.fdopen(mine_in, "wb"),
                      **{which: os.fdopen(fd, "rb") for which, fd in mine.items()})

    def run(self, argv: list, stdin: bytes = b"", timeout: float = 30) -> subprocess.CompletedProcess:
        try:
            proc = self._start(argv, {"PATH": SAFE_PATH, "LANG": "C.UTF-8"}, "/", {}, subprocess.PIPE, subprocess.PIPE)
        except RuntimeError as error:
            return subprocess.CompletedProcess(argv, 127, b"", str(error).encode("utf-8"))
        kept: dict = {}
        readers = [threading.Thread(target=lambda n=name, h=handle: kept.__setitem__(n, h.read()), daemon=True)
                   for name, handle in (("out", proc.stdout), ("err", proc.stderr))]
        for reader in readers:
            reader.start()
        try:
            proc.stdin.write(stdin)
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise
        finally:
            # Its pipes are closed here on a timeout too: left to the readers' threads, they were
            # finalized whenever those ended, as "unclosed file <_io.BufferedReader name=8>" in
            # whatever ran then (control#5235, 2026-12-22).
            for reader, handle in zip(readers, (proc.stdout, proc.stderr)):
                reader.join(5)
                if not reader.is_alive():
                    handle.close()
        return subprocess.CompletedProcess(argv, proc.returncode, kept.get("out", b""), kept.get("err", b""))

    def spawn(self, argv: list, env: dict, cwd: str, files: dict | None = None, **popen) -> Hosted:
        """argv there with exactly `env`. It is a session of its own there, whatever `popen` says."""
        return self._start(argv, env, cwd, files or {}, popen.get("stdout"), popen.get("stderr"))

    def stop_all(self) -> None:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(15)
                conn.connect(self.host.address())
                if self.host.peer(conn) == self.uid:
                    self.host.send_request(conn, {"op": "stop_all"})
                    self.host.read_line(conn)
        except OSError:
            pass


def current(wait: float = 0.0) -> ModelUser:
    """The model's user on this desk: in its own container when the desk's pod has one (DESK_MODEL_HOST)."""
    return HostedModelUser(wait=wait) if os.environ.get("DESK_MODEL_HOST") else ModelUser()


def owned_by(fd: int, uid: int) -> bool:
    """The open file is a regular file of `uid`'s (what deskd checks before
    it keeps or shows a file the model names: a link to deskd's own files
    opens one of deskd's, which this refuses)."""
    info = os.fstat(fd)
    return uid >= 0 and info.st_uid == uid and (info.st_mode & 0o170000) == 0o100000


def open_as_theirs(path: str, uid: int, most: int = 1 << 30) -> bytes | None:
    """The bytes of a file the model named, only when it is the model's own
    regular file (opened first, checked after, so a swapped link cannot
    slip a file of deskd's in between)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not owned_by(fd, uid) or os.fstat(fd).st_size > most:
            return None
        with os.fdopen(os.dup(fd), "rb") as handle:
            return handle.read(most + 1)
    finally:
        os.close(fd)


def _hex4(ip: str) -> str:
    return "%08X" % struct.unpack("=I", socket.inet_aton(ip))[0]


def peer_uid(conn: socket.socket, tables: tuple = ("/proc/net/tcp", "/proc/net/tcp6")) -> int:
    """The OS user of the process at the other end of a TCP connection on
    this machine (127.0.0.1), from the kernel's own socket table; -1 when it
    cannot be told (then refuse)."""
    try:
        peer_ip, peer_port = conn.getpeername()[:2]
        my_ip, my_port = conn.getsockname()[:2]
    except OSError:
        return -1
    if not peer_ip.startswith("127.") or not my_ip.startswith("127."):
        return -1
    want4 = (f"{_hex4(peer_ip)}:{peer_port:04X}", f"{_hex4(my_ip)}:{my_port:04X}")
    want6 = ("0000000000000000FFFF0000" + want4[0], "0000000000000000FFFF0000" + want4[1])
    for table in tables:
        try:
            with open(table, encoding="ascii") as handle:
                next(handle, None)
                for line in handle:
                    fields = line.split()
                    if len(fields) < 8:
                        continue
                    if (fields[1], fields[2]) in (want4, want6):
                        return int(fields[7])
        except (OSError, ValueError):
            continue
    return -1
