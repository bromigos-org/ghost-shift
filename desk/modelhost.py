#!/usr/bin/env python3
"""The model's own container on the always-on desk (docs/desk.md, "The
model's own user"; docs/desk-always-on.md, "The brain's container").

The desk's pod lets nothing in it gain a privilege: no root, no capability,
`no_new_privs`. So deskd cannot become the model's user there (sudo and
setpriv both need that), and the model never runs in deskd's container at
all: it runs in a second container of the same pod, from the same image,
which Kubernetes itself starts as the model's user. This program is that
container's first process. It starts what deskd asks for, as the user it
already is, and nothing else runs there.

    modelhost.py            serve (the container's command)
    modelhost.py ping       is it up? (the container's startup probe)
    modelhost.py attach J   deskd's side of the terminal people see: a shell
                            of the model's, on this terminal (J: {argv, env, cwd})

How they talk: a Unix socket in the pod's own network namespace (an abstract
name: no file, no shared folder, nothing outside the pod can reach it). The
kernel says who is at each end (SO_PEERCRED): this serves deskd's user alone
(DESK_USER, `desk`) and deskd takes only the model's user as its host
(modeluser.HostedModelUser). A process's stdin, stdout and stderr are deskd's
own pipes, handed over the socket (SCM_RIGHTS). Its environment (the Claude
token among it) comes over the socket too: never on a command line or in a file.

What holds here:
  * this holds nothing of deskd's: the container has no grant, no profile, no
    broker token and no display, and its root filesystem is the image's own;
  * the model runs as the same user as this process, and still cannot take it
    over: it is process 1 of its own process namespace, which no signal from
    inside can stop, and it is not dumpable, so no debugger attaches to it;
  * when deskd's connection for a process ends, that process ends;
    `stop_all` ends everything that runs here but this;
  * the socket's name is this process's while it lives. A container started
    again beside one that still runs (the node's agent restarted on 2026-12-24
    and lost sight of it) asks that one to leave. It leaves only for a process
    of its own user in another container, which the kernel says as "a pid you
    cannot see" (0): what the model runs here always has a pid here, and has
    ended before the name is free.

One connection is one request: a length and a JSON object (with the three
descriptors of a spawn), then JSON lines back. Standard library only.
"""

from __future__ import annotations

import ctypes
import errno
import fcntl
import json
import os
import pwd
import select
import signal
import socket
import struct
import subprocess
import sys
import termios
import threading
import time

DEFAULT_SOCKET = "vector-desk-model"
DEFAULT_CLIENT = "desk"
MAX_REQUEST = 8 << 20
LEAVE_SECONDS = 30          # how long a new host waits for the name of the one before it
PR_SET_DUMPABLE = 4

# Makes the terminal it was given its own (a new session's controlling terminal), then becomes the program.
ON_A_TERMINAL = "import os, sys; os.login_tty(0); os.execvp(sys.argv[1], sys.argv[1:])"


def address(name: str = "") -> bytes:
    """The socket's address: an abstract name, which lives in the network namespace the pod's containers share."""
    return b"\0" + (name or os.environ.get("DESK_MODEL_HOST") or DEFAULT_SOCKET).encode("ascii")


def peer(conn: socket.socket) -> int:
    """The OS user at the other end, as the kernel says it."""
    return struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[1]


def elsewhere(conn: socket.socket) -> bool:
    """Whether the other end runs in another container: its pid is none of this process's namespace, so the kernel
    says 0. A process started from here is seen with its pid, in a namespace of its own and after its end too."""
    return struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[0] == 0


def send_request(conn: socket.socket, request: dict, fds: tuple = ()) -> None:
    data = json.dumps(request).encode("utf-8")
    head = struct.pack(">I", len(data))
    if fds:
        socket.send_fds(conn, [head], list(fds))
    else:
        conn.sendall(head)
    conn.sendall(data)


def recv_fds(conn: socket.socket, size: int, most: int) -> tuple[bytes, list]:
    """Up to `size` bytes and the descriptors that came with them, closed on exec."""
    data, ancillary, _flags, _addr = conn.recvmsg(size, socket.CMSG_SPACE(most * 4), socket.MSG_CMSG_CLOEXEC)
    fds: list = []
    for level, kind, raw in ancillary:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            fds += [f for (f,) in struct.iter_unpack("i", raw[:len(raw) - len(raw) % 4])]
    return data, fds


def read_line(conn: socket.socket, most: int = 65536) -> bytes:
    line = bytearray()
    while not line.endswith(b"\n"):
        byte = conn.recv(1)
        if not byte or len(line) > most:
            return b""
        line += byte
    return bytes(line)


class Host:
    def __init__(self, client_uid: int, log=None, leave=None):
        self.client_uid = client_uid
        self.leave = leave          # ends this host: another container's asked for its place
        self.leaving = False
        self.log = log or (lambda line: print(f"modelhost: {line}", flush=True))
        self.lock = threading.Lock()
        self.running: dict = {}     # pid -> threading.Event, set when it ended
        self.ended: dict = {}       # pid -> its exit code

    # -- processes ----------------------------------------------------------

    def start(self, argv: list, env: dict, cwd: str, stdio: tuple, terminal: bool) -> tuple[int, threading.Event]:
        if terminal:
            argv = [sys.executable, "-I", "-c", ON_A_TERMINAL, *argv]
        # Under the lock, so the reaper never sees an exit of a process that is not listed yet.
        with self.lock:
            if self.leaving:
                raise OSError("another container has this one's place now")
            # Every descriptor here is closed on exec (Python's own, and recv_fds'), so the child gets its three alone.
            proc = subprocess.Popen(argv, env=env, cwd=cwd, stdin=stdio[0], stdout=stdio[1], stderr=stdio[2],
                                    start_new_session=True, close_fds=False)
            done = self.running[proc.pid] = threading.Event()
            proc.returncode = 0     # the reaper's to wait for, never this object's
        return proc.pid, done

    def reap(self) -> None:
        """Every child that ended, our own and any it left behind (this is process 1)."""
        while True:
            with self.lock:
                try:
                    pid, status = os.waitpid(-1, os.WNOHANG)
                except ChildProcessError:
                    return
                if pid == 0:
                    return
                done = self.running.pop(pid, None)
                if done is not None:
                    self.ended[pid] = os.waitstatus_to_exitcode(status)
                    done.set()

    def stop_group(self, pid: int, number: int = signal.SIGKILL) -> None:
        with self.lock:
            if pid not in self.running:
                return      # ended and reaped: the number may be another's by now
            try:
                os.killpg(pid, number)
            except (ProcessLookupError, PermissionError):
                pass

    def stop_all(self, wait: float = 5.0) -> bool:
        if os.getpid() == 1:
            # Process 1 of a namespace of its own: this reaches everything in the container but process 1.
            # Anywhere else it would reach everything the user runs on the machine, so there only what was started here.
            try:
                os.kill(-1, signal.SIGKILL)
            except ProcessLookupError:
                pass
        with self.lock:
            left = dict(self.running)
        for pid in left:
            self.stop_group(pid)
        until = time.monotonic() + wait
        return all(done.wait(max(0.0, until - time.monotonic())) for done in left.values())

    # -- one connection -----------------------------------------------------

    def serve(self, conn: socket.socket) -> None:
        fds: list = []
        pid = 0
        try:
            who = peer(conn)
            conn.settimeout(20)
            head, fds = recv_fds(conn, 4, 3)
            while len(head) < 4:
                more = conn.recv(4 - len(head))
                if not more:
                    return
                head += more
            size = struct.unpack(">I", head)[0]
            if not 0 < size <= MAX_REQUEST:
                return self.say(conn, ok=False, error="the request is too long")
            data = bytearray()
            while len(data) < size:
                more = conn.recv(min(size - len(data), 1 << 16))
                if not more:
                    return
                data += more
            request = json.loads(data.decode("utf-8"))
            op = request.get("op") if isinstance(request, dict) else None
            if op == "ping" and who in (self.client_uid, os.geteuid()):
                return self.say(conn, ok=True)
            if op == "leave" and who == os.geteuid() and elsewhere(conn) and os.getpid() == 1 and self.leave is not None:
                # Nothing of the model's may be left to take the name: none starts from here on, and what runs ends
                # (`stop_all` reaches all of it as process 1 alone).
                with self.lock:
                    self.leaving = True
                self.log("another container has this one's place: ending what runs here, then leaving")
                try:
                    self.say(conn, ok=True, ended=self.stop_all())
                finally:
                    self.leave()    # also when the one that asked is gone: this host starts nothing any more
                return None
            if who != self.client_uid:
                # The model's own processes, or anyone's: only deskd is served.
                self.log(f"refused uid {who}")
                return self.say(conn, ok=False, error="only deskd is served")
            if op == "stop_all":
                return self.say(conn, ok=self.stop_all())
            if op != "spawn":
                return self.say(conn, ok=False, error="no such request")
            pid, done = self.spawn(conn, request, fds)
            if not pid:
                return
            conn.settimeout(None)
            threading.Thread(target=self.listen, args=(conn, pid), daemon=True).start()
            done.wait()
            with self.lock:
                code = self.ended.pop(pid, -1)
            try:
                self.say(conn, exit=code)
            except OSError:
                pass        # deskd let go of it first
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.log(f"a request failed ({type(error).__name__})")
            try:
                self.say(conn, ok=False, error=f"{type(error).__name__}: {str(error)[:200]}")
            except OSError:
                pass
        finally:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            # Only wakes `listen`, which still reads it: the descriptor itself is closed with its last reference.
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def spawn(self, conn: socket.socket, request: dict, fds: list) -> tuple:
        argv, env, cwd = request["argv"], request["env"], request["cwd"]
        if not (isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv)
                and isinstance(env, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())):
            raise ValueError("argv is a list of words, env a map of words")
        for path, text in (request.get("files") or {}).items():
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
        if request.get("terminal"):
            size = request.get("size")
            # Absent is the host's default; anything given, null included, must be rows and columns.
            if "size" in request and not (isinstance(size, list) and len(size) == 2
                                          and all(type(n) is int and 0 <= n <= 0xFFFF for n in size)):
                raise ValueError("a terminal's size is two whole numbers, rows and columns")
            mine, theirs = os.openpty()
            try:
                if size is not None:
                    # Before the shell starts, so its first look at the terminal sees the size people see.
                    fcntl.ioctl(mine, termios.TIOCSWINSZ, struct.pack("HHHH", size[0], size[1], 0, 0))
                pid, done = self.start(argv, env, cwd, (theirs, theirs, theirs), True)
                socket.send_fds(conn, [(json.dumps({"ok": True, "pid": pid}) + "\n").encode("ascii")], [mine])
            finally:
                os.close(mine)
                os.close(theirs)
            return pid, done
        if len(fds) != 3:
            self.say(conn, ok=False, error="a process takes three descriptors")
            return 0, None
        pid, done = self.start(argv, env, cwd, tuple(fds), False)
        # deskd's pipes are the process's alone from here: it ends for deskd when the process does.
        while fds:
            os.close(fds.pop())
        self.say(conn, ok=True, pid=pid)
        return pid, done

    def listen(self, conn: socket.socket, pid: int) -> None:
        """deskd's signals for this process; and its going away, which ends it."""
        while True:
            try:
                line = read_line(conn)
            except OSError:
                line = b""
            if not line:
                return self.stop_group(pid)
            try:
                number = int(json.loads(line)["signal"])
            except (ValueError, KeyError, TypeError):
                continue
            if number in (signal.SIGTERM, signal.SIGKILL, signal.SIGINT):
                self.stop_group(pid, number)

    @staticmethod
    def say(conn: socket.socket, **answer) -> None:
        conn.sendall((json.dumps(answer) + "\n").encode("utf-8"))


def serve() -> int:
    name = os.environ.get("DESK_USER") or DEFAULT_CLIENT
    client = pwd.getpwnam(name).pw_uid
    if client == os.geteuid() or 0 in (client, os.geteuid()):
        print(f"modelhost: the model's user must be neither root nor {name}", file=sys.stderr, flush=True)
        return 2
    return run(client)


def take_place(listener: socket.socket, log, stopped=lambda: False, wait: float = LEAVE_SECONDS) -> None:
    """The socket's name, from a host before this one too: the node's agent may start this container again while the
    one before still runs, and then nobody else ends that. An error when it does not let go in time."""
    until, asked = time.monotonic() + wait, False
    while True:
        try:
            return listener.bind(address())
        except OSError as error:
            if error.errno != errno.EADDRINUSE or time.monotonic() >= until or stopped():
                raise
        if not asked:
            log("a host before this one still has the socket: asking it to leave")
            asked = True
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(10)
            try:
                conn.connect(address())
                send_request(conn, {"op": "leave"})
                read_line(conn)
            except OSError:
                pass        # it is just gone, or does not answer: the name says which
        time.sleep(1)


def run(client: int) -> int:
    """Serve `client`'s user until stopped."""
    os.umask(0o022)
    # The model is this same user: not dumpable, so nothing it runs may trace this process or read its memory
    # (where a call's token passes). Its children become dumpable again when they start their own program.
    ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)
    # A signal wakes this thread through a pipe: the kernel may hand it to any thread, and then nothing else would.
    told, tell = os.pipe()
    os.set_blocking(told, False)
    os.set_blocking(tell, False)
    signal.set_wakeup_fd(tell, warn_on_full_buffer=False)
    stopped = threading.Event()
    signal.signal(signal.SIGCHLD, lambda *_: None)
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stopped.set())

    def leave() -> None:
        stopped.set()
        os.write(tell, b"\0")

    host = Host(client, leave=leave)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    take_place(listener, host.log, stopped.is_set)
    listener.listen(16)

    def accept() -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            threading.Thread(target=host.serve, args=(conn,), daemon=True).start()
    threading.Thread(target=accept, name="accept", daemon=True).start()
    host.log(f"up as uid {os.geteuid()}, for uid {client} alone")
    while not stopped.is_set():
        select.select([told], [], [])
        try:
            os.read(told, 4096)
        except BlockingIOError:
            pass
        host.reap()
    host.log("stopping")
    return 0


def ping(timeout: float = 5) -> int:
    """The user of the model's host, or -1 when none answers."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        try:
            conn.connect(address())
            send_request(conn, {"op": "ping"})
            return peer(conn) if json.loads(read_line(conn) or b"{}").get("ok") is True else -1
        except (OSError, ValueError):
            return -1


def attach(request: dict) -> int:
    """This terminal, joined to a shell in the model's container until either ends. Runs as deskd, beside no
    shell of deskd's: when it ends, the terminal has nothing in it."""
    import tty
    import modeluser  # beside this file
    model = modeluser.HostedModelUser()
    if not model.ready:
        print(f"The terminal is closed: {model.why}.", flush=True)
        time.sleep(5)       # the supervisor starts it again; not in a tight loop
        return 1
    spawn = {"op": "spawn", "terminal": True, "argv": request["argv"], "env": request["env"], "cwd": request["cwd"], "files": {}}
    if os.isatty(0):
        # The size goes with the request: the host sets it before the shell starts (a resize after may come too late).
        # A terminal whose size cannot be read is an error, not a shell at 0 by 0.
        spawn["size"] = list(struct.unpack("HHHH", fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8))[:2])
    # Not a terminal: no size to give, and the shell starts at the host's default, as before.
    conn, _pid, (screen,) = model.request(spawn, take=1)

    def resize(*_):
        try:
            fcntl.ioctl(screen, termios.TIOCSWINSZ, fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8))
        except OSError:
            pass
    resize()
    signal.signal(signal.SIGWINCH, resize)
    before = termios.tcgetattr(0)
    tty.setraw(0)
    try:
        while True:
            readable, _, _ = select.select([0, screen, conn], [], [])
            if screen in readable:
                try:
                    data = os.read(screen, 65536)
                except OSError:
                    data = b""
                if not data:
                    return 0
                while data:
                    data = data[os.write(1, data):]
            elif conn in readable:
                return 0        # the shell ended, or the model's container did
            if 0 in readable:
                data = os.read(0, 4096)
                if not data:
                    return 0
                while data:
                    data = data[os.write(screen, data):]
    except OSError:
        return 0
    finally:
        termios.tcsetattr(0, termios.TCSADRAIN, before)
        conn.close()


def main(argv: list) -> int:
    if argv[1:] == ["ping"]:
        return 0 if ping() >= 0 else 1
    if len(argv) == 3 and argv[1] == "attach":
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        return attach(json.loads(argv[2]))
    if len(argv) == 1:
        return serve()
    print("modelhost.py [ping | attach JSON]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
