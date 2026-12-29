"""The model's own container on the always-on desk (docs/desk-always-on.md, "The
brain's container"): desk/modelhost.py and deskd's side of it, modeluser.HostedModelUser.

Here the host runs as this test's own user, as another process; the pod itself (two
users, two containers, the pod's limits, the real Claude CLI) is desk/pod-check.sh's,
which the image's workflow runs on the image it built."""

from __future__ import annotations

import errno
import gc
import json
import os
import pty
import secrets
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import types
import unittest
import warnings
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))

import deskd  # noqa: E402
import modelhost  # noqa: E402
import modeluser  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)


# How long a test waits for something to happen before it says it never did. Only a failing test waits this long, so
# it is no measure of speed: five seconds were too few on a full machine (agents' merge line, 2026-12-18).
NEVER = 60.0


def hosted() -> modeluser.HostedModelUser:
    """deskd's side, with this test's own user as the model's (the constructor refuses that, rightly)."""
    model = modeluser.HostedModelUser.__new__(modeluser.HostedModelUser)
    model.host, model.name, model.uid, model.gid = modelhost, "the-model", os.geteuid(), os.getegid()
    model.home, model.how, model.why = "", "its own container", ""
    return model


def read(path: str) -> str:
    with open(path) as handle:
        return handle.read()


def alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


class HostCase(unittest.TestCase):
    client = "os.geteuid()"

    def setUp(self):
        self.dir = mkdtemp()
        patch = mock.patch.dict(os.environ, {"DESK_MODEL_HOST": "test-desk-model-" + secrets.token_hex(8)})
        patch.start()
        self.addCleanup(patch.stop)
        self.start_host()
        self.model = hosted()

    def start_host(self):
        code = f"import os, sys; sys.path.insert(0, {os.path.join(ROOT, 'desk')!r}); import modelhost; sys.exit(modelhost.run({self.client}))"
        self.host = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(self.host.stdout.close)
        self.addCleanup(self.host.wait)
        self.addCleanup(self.host.kill)
        self.assertTrue(self.line(self.host.stdout).endswith(b"\n"), "the host is up")

    def spawn(self, *args, **kwargs):
        """The model's process, its pipes closed when the test ends: left to the collector they were
        finalized during another test and counted as its own ("unclosed file <_io.BufferedReader
        name=8>" in test_github_client, control#5235 on 2026-12-22)."""
        proc = self.model.spawn(*args, **kwargs)
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe is not None:
                self.addCleanup(pipe.close)
        return proc

    def until(self, what, wait=NEVER):
        end = time.monotonic() + wait
        while time.monotonic() < end and not what():
            time.sleep(0.02)
        return what()

    def line(self, pipe) -> bytes:
        """A process's output up to the end of its line; what came of it by NEVER, if it stalled."""
        return self.read_until(pipe.fileno(), b"\n")

    def read_until(self, mine: int, what: bytes, shown: bytes = b"") -> bytes:
        """What the terminal showed (or a process said), until `what` or NEVER: a silent one never blocks the test."""
        end = time.monotonic() + NEVER
        while what not in shown:
            left = end - time.monotonic()
            if left <= 0 or not select.select([mine], [], [], left)[0]:
                break
            try:
                more = os.read(mine, 4096)
            except OSError as error:
                if error.errno != errno.EIO:    # only the other side closing (EIO on Linux) ends the reading
                    raise
                break
            if not more:
                break
            shown += more
        return shown


class Processes(HostCase):
    def test_a_command_with_its_input_output_and_code(self):
        self.assertTrue(self.model.ready)
        done = self.model.run(["/bin/sh", "-c", "cat; echo said >&2; exit 3"], stdin=b"given" * 50_000)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (3, b"given" * 50_000, b"said\n"))
        self.assertEqual(self.model.run(["/no/such/program"]).returncode, 127)
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always", ResourceWarning)
            with self.assertRaises(subprocess.TimeoutExpired):
                self.model.run(["/bin/sleep", "30"], timeout=0.3)
            gc.collect()
        self.assertEqual([str(w.message) for w in seen if issubclass(w.category, ResourceWarning)], [],
                         "a timed-out command's pipes are closed, not left to its readers' threads")

    def test_the_brains_process_as_deskd_uses_it(self):
        secret = os.path.join(self.dir, "mcp.json")
        proc = self.spawn(["/bin/sh", "-c", 'while read line; do echo "$TOKEN $PWD $line"; done; exit 5'], {"TOKEN": "t0ken", "PATH": "/bin"},
                                self.dir, {secret: "{}"}, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        self.assertIsNone(proc.poll())
        proc.stdin.write(b"one\n")
        proc.stdin.flush()
        self.assertEqual(self.line(proc.stdout).decode(), f"t0ken {self.dir} one\n", "turn by turn, with exactly its environment")
        self.assertEqual(os.stat(secret).st_mode & 0o777, 0o600)
        with open(f"/proc/{proc.pid}/cmdline", "rb") as handle:
            self.assertNotIn(b"t0ken", handle.read(), "the token is on no command line")
        self.assertEqual(os.getsid(proc.pid), proc.pid, "a session of its own")
        proc.stdin.close()
        self.assertEqual(proc.wait(NEVER), 5)
        self.assertTrue(select.select([proc.stdout], [], [], NEVER)[0], "nothing holds its output open")
        self.assertEqual(os.read(proc.stdout.fileno(), 4096), b"")
        proc.stdout.close()

    def test_it_gets_its_three_descriptors_and_no_other(self):
        done = self.model.run(["/bin/sh", "-c", "ls /proc/self/fd | wc -l"])
        self.assertEqual(done.stdout.strip(), b"4", "0, 1, 2 and ls's own: none of the host's sockets")

    def test_signals_and_deskd_going_away_end_it_and_its_children(self):
        for how in ("kill", "gone"):
            with self.subTest(how=how):
                note = os.path.join(self.dir, how)
                proc = self.spawn(["/bin/sh", "-c", f"sleep 300 & echo $! > {note}; wait"], {"PATH": "/bin:/usr/bin"}, self.dir, stdout=subprocess.PIPE)
                self.assertTrue(self.until(lambda: os.path.exists(note) and read(note).strip()))
                child = int(read(note))
                if how == "kill":
                    proc.kill()
                    self.assertEqual(proc.wait(NEVER), -signal.SIGKILL)
                else:
                    proc.conn.shutdown(socket.SHUT_RDWR)
                self.assertTrue(self.until(lambda: not alive(child)), "its children with it")

    def test_stop_all_ends_everything_started_here_and_nothing_else_of_the_users(self):
        """Process 1 of the container ends every process there; anywhere else (this test, as the machine's own
        user) it must end only what it started."""
        bystander = subprocess.Popen(["/bin/sleep", "300"])
        self.addCleanup(bystander.wait)
        self.addCleanup(bystander.kill)
        procs = [self.spawn(["/bin/sleep", "300"], {}, "/") for _ in range(3)]
        self.model.stop_all()
        self.assertEqual([p.wait(NEVER) for p in procs], [-signal.SIGKILL] * 3)
        self.assertIsNone(bystander.poll())
        self.assertTrue(self.model.ready, "the host itself stays")
        with mock.patch.object(modelhost.os, "getpid", return_value=1), mock.patch.object(modelhost.os, "kill") as kill:
            self.assertTrue(modelhost.Host(1).stop_all())
        kill.assert_called_once_with(-1, signal.SIGKILL)

    def test_the_container_gone_is_the_process_gone(self):
        proc = self.spawn(["/bin/sleep", "300"], {}, "/")
        pid = proc.pid
        self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
        self.host.kill()
        self.assertEqual(proc.wait(NEVER), -signal.SIGKILL)
        self.assertFalse(self.model.ready)
        self.assertIn("does not answer", self.model.why)
        self.model.stop_all()       # harmless
        self.assertEqual(self.model.run(["/bin/true"]).returncode, 127)
        with self.assertRaises(RuntimeError):
            self.model.spawn(["/bin/true"], {}, "/")
        self.start_host()
        self.assertTrue(self.model.ready, "and back, for the same desk")

    def test_a_folder_of_its_own(self):
        made = self.model.make_dir(self.dir, "desk-model.")
        self.assertEqual(sorted(os.listdir(made)), ["home", "out", "work"])
        self.model.remove(made)
        self.assertFalse(os.path.exists(made))

    def test_the_hosts_memory_is_closed_to_its_own_user(self):
        self.assertFalse(os.access(f"/proc/{self.host.pid}/environ", os.R_OK), "not dumpable: the token passes through it")

    def test_the_terminal_is_a_shell_of_the_models(self):
        shell = self.model.command(["/bin/sh", "-c", "test -t 0 && stty size && echo $MARK && read x && echo got $x"], {"MARK": "here"})
        self.assertEqual(shell[:2], [modeluser.PYTHON, "-I"])
        # `attach` finds the model's user by name: here, by this test's stand-in.
        code = ("import json, sys; sys.path[:0] = [%r, %r]; import modelhost, modeluser, test_desk_model_host as t; "
                "made = t.hosted(); modeluser.HostedModelUser = lambda: made; sys.exit(modelhost.attach(json.loads(sys.argv[1])))"
                % (os.path.join(ROOT, "desk"), os.path.dirname(os.path.abspath(__file__))))
        mine, theirs = pty.openpty()
        import fcntl, struct, termios
        fcntl.ioctl(mine, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 160, 0, 0))
        side = subprocess.Popen([sys.executable, "-c", code, shell[-1]], stdin=theirs, stdout=theirs, stderr=subprocess.DEVNULL)
        os.close(theirs)
        self.addCleanup(os.close, mine)
        self.addCleanup(side.wait)
        self.addCleanup(side.kill)
        shown = self.read_until(mine, b"here")
        self.assertIn(b"here", shown, "its environment")
        self.assertIn(b"40 160", shown, "a terminal, of the size people see")
        os.write(mine, b"typed\r")
        self.assertIn(b"got typed", self.read_until(mine, b"got typed", shown))
        self.assertEqual(side.wait(NEVER), 0, "and it ends with the shell")


class Terminal(HostCase):
    """The size of the terminal people see goes with the request: the shell never starts at 0 by 0."""

    def attached(self, script: str, prelude: str = ""):
        """`attach` on a terminal of 40 by 160, running `script` in the model's shell: (its process, our end)."""
        shell = self.model.command(["/bin/sh", "-c", script], {"MARK": "here"})
        code = ("import json, sys; sys.path[:0] = [%r, %r]; import modelhost, modeluser, test_desk_model_host as t; %s"
                "made = t.hosted(); modeluser.HostedModelUser = lambda: made; sys.exit(modelhost.attach(json.loads(sys.argv[1])))"
                % (os.path.join(ROOT, "desk"), os.path.dirname(os.path.abspath(__file__)), prelude))
        mine, theirs = pty.openpty()
        import fcntl, struct, termios
        fcntl.ioctl(mine, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 160, 0, 0))
        side = subprocess.Popen([sys.executable, "-c", code, shell[-1]], stdin=theirs, stdout=theirs, stderr=subprocess.DEVNULL)
        os.close(theirs)
        self.addCleanup(os.close, mine)
        self.addCleanup(side.wait)
        self.addCleanup(side.kill)
        return side, mine

    def test_reading_ends_quietly_only_when_the_other_side_closed(self):
        mine, theirs = pty.openpty()
        self.addCleanup(os.close, mine)
        os.write(theirs, b"shown")
        os.close(theirs)
        self.assertEqual(self.read_until(mine, b"never"), b"shown", "EIO after the other side closed ends the reading")
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        os.write(writer, b"x")
        with mock.patch("os.read", side_effect=OSError(errno.EBADF, "bad")), self.assertRaises(OSError) as raised:
            self.read_until(reader, b"never")
        self.assertEqual(raised.exception.errno, errno.EBADF, "any other read error is the test's failure, not an end")

    def test_the_size_is_there_before_the_shell_starts(self):
        # attach's own resize comes late, as on a busy machine: the shell has started and asked by then.
        late = ("import fcntl, termios, time; real = fcntl.ioctl; "
                "fcntl.ioctl = lambda fd, op, *a: (time.sleep(1.5) if op == termios.TIOCSWINSZ else None) or real(fd, op, *a); ")
        side, mine = self.attached("stty size; echo $MARK; read x", late)
        shown = self.read_until(mine, b"here")
        self.assertIn(b"here", shown)
        self.assertIn(b"40 160", shown, "the size went with the request")
        self.assertNotIn(b"0 0\r", shown)
        os.write(mine, b"\r")
        self.assertEqual(side.wait(NEVER), 0)

    def test_later_window_changes_still_reach_the_shell(self):
        import fcntl, struct, termios
        side, mine = self.attached("stty size; echo $MARK; while read x; do stty size; done")
        shown = self.read_until(mine, b"here")
        self.assertIn(b"here", shown)
        self.assertIn(b"40 160", shown)
        fcntl.ioctl(mine, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        os.kill(side.pid, signal.SIGWINCH)
        shown = b""
        end = time.monotonic() + NEVER
        while b"30 100" not in shown and time.monotonic() < end:
            os.write(mine, b"\r")
            shown = self.read_until(mine, b"\n", b"")
        self.assertIn(b"30 100", shown, "a window change after the start reaches the model's terminal")

    def test_a_terminal_whose_size_cannot_be_read_starts_no_shell(self):
        # The window's size fails to read (EIO, not "not a terminal"): attach fails loudly, never a shell at 0 by 0.
        broken = ("import errno, fcntl, termios; real = fcntl.ioctl; "
                  "fcntl.ioctl = lambda fd, op, *a: real(fd, op, *a) if op != termios.TIOCGWINSZ else "
                  "(_ for _ in ()).throw(OSError(errno.EIO, 'broken')); ")
        side, mine = self.attached("echo $MARK", broken)
        self.assertNotEqual(side.wait(NEVER), 0)
        self.assertNotIn(b"here", self.read_until(mine, b"here"), "no shell started")

    def test_a_size_that_is_not_two_numbers_is_refused(self):
        for size in (None, "40x160", [40], [40, -1], [40, 70000], [40.5, 160], [True, 160]):
            with self.subTest(size=size), self.assertRaisesRegex(RuntimeError, "size"):
                self.model.request({"op": "spawn", "terminal": True, "argv": ["/bin/true"], "env": {}, "cwd": self.dir,
                                    "files": {}, "size": size}, take=1)


class WhoIsServed(HostCase):
    client = "os.geteuid() + 1"

    def test_only_deskd(self):
        self.assertEqual(modelhost.ping(), os.geteuid(), "the model's own user may ask whether it is up (the startup probe)")
        with self.assertRaisesRegex(RuntimeError, "only deskd is served"):
            self.model.spawn(["/bin/true"], {}, "/")

    def test_a_host_of_another_user_is_not_the_models(self):
        self.model.uid += 1
        self.assertFalse(self.model.ready)
        self.assertIn("runs as uid", self.model.why)
        with self.assertRaisesRegex(RuntimeError, "is not the-model's"):
            self.model.spawn(["/bin/true"], {}, "/")


OWN_PIDS = ["unshare", "--user", "--map-current-user", "--pid", "--fork", "--kill-child"]


def own_pids() -> bool:
    """Whether a process here may have a process namespace of its own, as a container has."""
    try:
        return subprocess.run([*OWN_PIDS, "/bin/true"], capture_output=True, timeout=20).returncode == 0
    except OSError:
        return False


class OnePlace(HostCase):
    """2026-12-24: the node's agent restarted, lost sight of the brain's container and started it again beside the
    one that still ran. The new one found the name taken and stopped, each time; the desk was down until its pod was."""
    client = "os.geteuid() + 1"
    LEAVE = ("import os, socket, sys; sys.path.insert(0, sys.argv[1]); import modelhost; c = socket.socket(socket.AF_UNIX); "
             "c.connect(modelhost.address()); modelhost.send_request(c, {'op': 'leave'}); print(modelhost.read_line(c).decode().strip())")

    def start_host(self, own=False):
        if not own:
            return super().start_host()
        code = f"import os, sys; sys.path.insert(0, {os.path.join(ROOT, 'desk')!r}); import modelhost; sys.exit(modelhost.run({self.client}))"
        host = subprocess.Popen([*OWN_PIDS, sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        for clean in (host.stdout.close, host.wait, host.kill):
            self.addCleanup(clean)
        return host

    def test_what_the_model_runs_never_makes_the_host_leave(self):
        """The same user, seen with its pid. It would take the name next, and a call's token with it."""
        said = subprocess.run([sys.executable, "-c", self.LEAVE, os.path.join(ROOT, "desk")], capture_output=True, text=True, timeout=NEVER)
        self.assertIn("only deskd is served", said.stdout, said.stderr)
        self.assertEqual(modelhost.ping(), os.geteuid())
        self.assertIsNone(self.host.poll())

    def test_a_host_that_does_not_let_go_is_an_error_after_a_while(self):
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        log = mock.Mock()
        with self.assertRaises(OSError) as raised:
            modelhost.take_place(listener, log, wait=1.5)
        self.assertEqual((raised.exception.errno, log.call_count), (errno.EADDRINUSE, 1))
        with self.assertRaises(OSError):
            modelhost.take_place(listener, log, stopped=lambda: True)     # told to stop: at once
        self.assertIsNone(self.host.poll())

    def test_a_host_told_to_leave_leaves_though_nobody_reads_its_answer(self):
        """It takes no more work by then: staying would be a desk without a brain."""
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        left = mock.Mock()
        host = modelhost.Host(os.geteuid() + 1, log=mock.Mock(), leave=left)
        modelhost.send_request(theirs, {"op": "leave"})
        with mock.patch.object(modelhost, "elsewhere", return_value=True), mock.patch.object(modelhost.os, "getpid", return_value=1), \
                mock.patch.object(host, "stop_all", return_value=True), mock.patch.object(host, "say", side_effect=BrokenPipeError):
            host.serve(ours)
        left.assert_called_once_with()
        with self.assertRaisesRegex(OSError, "has this one's place"):
            host.start(["/bin/true"], {}, "/", (0, 1, 2), False)

    @unittest.skipUnless(own_pids(), "no process namespaces for this user here (desk/pod-check.sh has two containers)")
    def test_the_container_started_again_takes_the_place_of_the_one_still_running(self):
        self.host.kill()
        self.host.wait()
        os.environ["DESK_MODEL_HOST"] += "-pair"
        self.client = "os.geteuid()"    # served as deskd, so that the first one runs something
        first = self.start_host(own=True)
        self.line(first.stdout)
        model = self.spawn(["/bin/sh", "-c", "sleep 300 & echo $!; wait"], {"PATH": "/usr/bin:/bin"}, "/", stdout=subprocess.PIPE)
        self.line(model.stdout)
        # What the model runs, also in one more process namespace of its own, is below the host's: seen with its pid.
        for wrap in ([], OWN_PIDS):
            asks = self.spawn([*wrap, sys.executable, "-c", self.LEAVE, os.path.join(ROOT, "desk")],
                              {"PATH": "/usr/bin:/bin", "DESK_MODEL_HOST": os.environ["DESK_MODEL_HOST"]}, "/", stdout=subprocess.PIPE)
            self.assertIn(b"no such request", self.line(asks.stdout), wrap)
            self.assertIsNone(first.poll())
        second = self.start_host(own=True)
        said = self.read_until(second.stdout.fileno(), b"alone\n")
        self.assertIn(b"asking it to leave", said)
        self.assertIn(b"up as uid", said)
        self.assertEqual(first.wait(NEVER), 0)
        self.assertNotEqual(model.wait(NEVER), None, "what ran in the first one ended with it")
        self.assertEqual(modelhost.ping(), os.geteuid())
        self.assertIsNone(second.poll())


class Chosen(unittest.TestCase):
    def test_by_the_pods_setting_alone(self):
        with mock.patch.dict(os.environ, {"DESK_MODEL_HOST": "nobody-there", "DESK_MODEL_USER": "nobody"}):
            found = modeluser.current()
            self.assertIsInstance(found, modeluser.HostedModelUser)
            self.assertFalse(found.ready)
            with self.assertRaises(RuntimeError):
                found.prefix()
        with mock.patch.dict(os.environ, {"DESK_MODEL_USER": "no-such-user"}):
            os.environ.pop("DESK_MODEL_HOST", None)
            self.assertNotIsInstance(modeluser.current(), modeluser.HostedModelUser)
        with mock.patch.dict(os.environ, {"DESK_MODEL_HOST": "x", "DESK_MODEL_USER": "root"}):
            self.assertIn("is root", modeluser.current().why)

    def test_the_host_never_runs_as_root_or_as_deskd(self):
        import pwd
        with mock.patch.dict(os.environ, {"DESK_USER": pwd.getpwuid(os.geteuid()).pw_name}), mock.patch.object(modelhost, "run") as run:
            self.assertEqual(modelhost.serve(), 2)
            run.assert_not_called()


class TheDesk(unittest.TestCase):
    def desktop(self, model=None, problem=""):
        home = mkdtemp()
        desktop = deskd.Desktop(home, 1280, 720, model, "/model/dir")
        desktop.model_problem = problem
        return desktop

    def test_a_desk_whose_brain_cannot_start_is_not_ready(self):
        well = {"ready": True, "restarts": {}, "degraded": []}
        self.assertEqual(deskd.with_brain(well, self.desktop()), well, "a desk that runs no model")
        self.assertEqual(deskd.with_brain(well, self.desktop(types.SimpleNamespace(ready=True))), well)
        for desktop in (self.desktop(problem="sudo said no"), self.desktop(types.SimpleNamespace(ready=False, why="its container does not answer"))):
            said = deskd.with_brain(well, desktop)
            self.assertFalse(said["ready"])
            self.assertEqual(deskd.state_report("signed_in", said)["degraded"], ["brain"], "as the broker and the shift doctor read it")
        svc = deskd.Service(mock.Mock(), supervisor=mock.Mock(status=lambda: dict(well)))
        svc.desktop = self.desktop(problem="sudo said no")
        self.assertEqual([d["part"] for d in svc.status()["degraded"]], ["brain"])

    def test_the_terminal_never_opens_as_deskd(self):
        ready = types.SimpleNamespace(ready=True, command=lambda argv, env: ["as-the-model", *argv[:1]])
        ran: list = []

        def run(argv, **_k):
            ran.append(argv)
            return types.SimpleNamespace(returncode=1 if "has-session" in argv else 0, stdout=b"", stderr=b"")
        for desktop, shell in ((self.desktop(ready), "as-the-model"), (self.desktop(problem="no user"), "/bin/sh")):
            ran.clear()
            desktop.stop_part = desktop.start_terminal = lambda *_a: None
            with mock.patch.object(deskd.subprocess, "run", run):
                desktop.restart_terminal()
            (opened,) = [a for a in ran if "new-session" in a]
            self.assertIn(shell, opened, "opened again as it was at the start: tmux's own default is deskd's shell")
            if shell == "/bin/sh":
                self.assertIn("exec sleep infinity", opened[opened.index("-c") + 1], "words, and no shell")

    def test_the_records_folder_the_model_only_reads(self):
        with mock.patch.dict(os.environ, {"DESK_MODEL_RECORDS": "/desk-model/records"}):
            self.assertEqual(deskd.model_records_dir("/desk-model/work/desk-model.ab"), "/desk-model/records/desk-model.ab")
        with mock.patch.dict(os.environ, {}):
            os.environ.pop("DESK_MODEL_RECORDS", None)
            self.assertEqual(deskd.model_records_dir("/tmp/desk-model.ab"), "/tmp/desk-model.ab.records")

    def test_inside_the_pod_only_deskds_user_acts_on_the_status_port(self):
        import urllib.error
        import urllib.request
        drained = []
        board = deskd.Board(mkdtemp(), deskd.Call(mkdtemp()))
        server = deskd.serve_status(board, "127.0.0.1", port=0, drain=lambda: drained.append(1) or (200, {"drained": True}),
                                    type_in=lambda text, enter: drained.append(text) or (200, {}))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        post = lambda path, body=b"{}": urllib.request.urlopen(urllib.request.Request(url + path, data=body, method="POST"), timeout=NEVER).status  # noqa: E731
        self.assertEqual(post("/drain"), 200)
        with mock.patch.object(modeluser, "peer_uid", return_value=os.geteuid() + 1):
            for path in ("/drain", "/type"):
                with self.assertRaises(urllib.error.HTTPError) as refused:
                    post(path, json.dumps({"text": "x"}).encode())
                self.assertEqual(refused.exception.code, 403)
                refused.exception.close()
        self.assertEqual(drained, [1])


if __name__ == "__main__":
    unittest.main()
