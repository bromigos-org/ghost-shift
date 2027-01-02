"""The local control socket (agentlib/controlsocket.py, docs/control-socket.md):
PING in a verified private runtime directory, unsafe paths refused, and a
start refused when the socket's path exists, leaving that path untouched."""

from __future__ import annotations

import errno
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import controlsocket
from agentlib.controlsocket import ControlSocket, SocketExists, UnsafePath

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "control_socket.py")


def private_dir(test: unittest.TestCase) -> str:
    # A short base, so the socket's path stays under the address limit.
    base = tempfile.mkdtemp(prefix="cs", dir="/tmp")
    test.addCleanup(shutil.rmtree, base, True)
    os.chmod(base, 0o700)
    return base


def snapshot(path: str) -> tuple:
    info = os.lstat(path)
    extra = None
    if stat.S_ISLNK(info.st_mode):
        extra = os.readlink(path)
    elif stat.S_ISREG(info.st_mode):
        with open(path, "rb") as handle:
            extra = handle.read()
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, extra)


class Ping(unittest.TestCase):
    def test_answers_ping_in_a_private_runtime_directory(self):
        directory = controlsocket.runtime_dir(private_dir(self))
        path = controlsocket.socket_path(directory)
        with ControlSocket(path):
            info = os.lstat(path)
            self.assertTrue(stat.S_ISSOCK(info.st_mode))
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
            self.assertEqual(controlsocket.ping(path), "PONG")
            self.assertEqual(controlsocket.ping(path), "PONG")
            made = snapshot(path)
        # Nothing is removed by name at close: the socket's file stays, the
        # same one, and no longer answers.
        self.assertEqual(snapshot(path)[:2], made[:2])
        with self.assertRaises(ConnectionRefusedError):
            controlsocket.ping(path)

    def test_the_runtime_directory_comes_from_xdg_runtime_dir(self):
        directory = private_dir(self)
        self.assertEqual(controlsocket.runtime_dir(env={"XDG_RUNTIME_DIR": directory}), directory)

    def test_anything_but_ping_is_an_error(self):
        path = controlsocket.socket_path(controlsocket.runtime_dir(private_dir(self)))
        with ControlSocket(path):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(2)
                sock.connect(path)
                sock.sendall(b"SHUTDOWN\n")
                self.assertEqual(sock.recv(64), b"ERR unknown command\n")

    def test_close_leaves_a_path_replaced_meanwhile(self):
        path = controlsocket.socket_path(controlsocket.runtime_dir(private_dir(self)))
        server = ControlSocket(path).start_thread()
        os.unlink(path)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("not ours")
        server.close()
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "not ours")

    def test_the_command_line_serves_and_pings(self):
        directory = private_dir(self)
        env = dict(os.environ, XDG_RUNTIME_DIR=directory)
        server = subprocess.Popen([sys.executable, SCRIPT, "serve"], env=env, stderr=subprocess.DEVNULL)
        self.addCleanup(server.kill)
        path = os.path.join(directory, controlsocket.DEFAULT_NAME)
        for _ in range(100):
            if os.path.exists(path):
                break
            time.sleep(0.05)
        done = subprocess.run([sys.executable, SCRIPT, "ping"], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "PONG"))
        made = snapshot(path)
        server.terminate()
        self.assertEqual(server.wait(timeout=10), 0)
        self.assertEqual(snapshot(path)[:2], made[:2])  # left where it was
        again = subprocess.run([sys.executable, SCRIPT, "serve"], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(again.returncode, 2)  # no stale-socket recovery
        self.assertEqual(snapshot(path)[:2], made[:2])


class UnsafePaths(unittest.TestCase):
    def assertUnsafe(self, directory, **kwargs):
        with self.assertRaises(UnsafePath):
            controlsocket.runtime_dir(directory, **kwargs)

    def test_unsafe_no_directory_at_all(self):
        self.assertUnsafe(None, env={})

    def test_unsafe_relative_directory(self):
        self.assertUnsafe("run/user")

    def test_unsafe_missing_directory(self):
        self.assertUnsafe(os.path.join(private_dir(self), "gone"))

    def test_unsafe_directory_open_to_group_or_others(self):
        for mode in (0o750, 0o705, 0o770, 0o777, 0o701):
            directory = private_dir(self)
            os.chmod(directory, mode)
            self.assertUnsafe(directory)

    def test_unsafe_symlinked_directory(self):
        real = private_dir(self)
        link = os.path.join(private_dir(self), "link")
        os.symlink(real, link)
        self.assertUnsafe(link)

    def test_unsafe_symlink_above_the_directory(self):
        outer = private_dir(self)
        os.mkdir(os.path.join(outer, "real"), 0o700)
        os.mkdir(os.path.join(outer, "real", "run"), 0o700)
        os.symlink(os.path.join(outer, "real"), os.path.join(outer, "link"))
        self.assertUnsafe(os.path.join(outer, "link", "run"))

    def test_unsafe_file_instead_of_directory(self):
        path = os.path.join(private_dir(self), "file")
        open(path, "w").close()
        os.chmod(path, 0o600)
        self.assertUnsafe(path)

    def test_unsafe_directory_of_another_user(self):
        directory = private_dir(self)
        real = os.geteuid()
        original = os.geteuid
        controlsocket.os.geteuid = lambda: real + 1
        try:
            self.assertUnsafe(directory)
        finally:
            controlsocket.os.geteuid = original

    def test_unsafe_socket_names(self):
        directory = private_dir(self)
        for name in ("../x.sock", "a/b.sock", "..", ".", ".hidden", "", "x\x00y", "sp ace", "x" * 65):
            with self.assertRaises(UnsafePath, msg=name):
                controlsocket.socket_path(directory, name)

    def test_unsafe_path_too_long_for_a_socket(self):
        directory = private_dir(self)
        deep = os.path.join(directory, "d" * 90)
        os.mkdir(deep, 0o700)
        with self.assertRaises(UnsafePath):
            controlsocket.socket_path(controlsocket.runtime_dir(deep))

    def test_unsafe_command_line_exits_2_and_makes_nothing(self):
        directory = private_dir(self)
        os.chmod(directory, 0o755)
        env = dict(os.environ, XDG_RUNTIME_DIR=directory)
        done = subprocess.run([sys.executable, SCRIPT, "serve"], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(done.returncode, 2)
        self.assertEqual(os.listdir(directory), [])


class ExistingPath(unittest.TestCase):
    def refused_untouched(self, path):
        before = snapshot(path)
        with self.assertRaises(SocketExists):
            ControlSocket(path).start()
        self.assertEqual(snapshot(path), before)

    def test_exists_regular_file_refused_and_untouched(self):
        path = controlsocket.socket_path(controlsocket.runtime_dir(private_dir(self)))
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("keep me")
        os.chmod(path, 0o640)
        self.refused_untouched(path)

    def test_exists_symlink_refused_and_untouched(self):
        directory = controlsocket.runtime_dir(private_dir(self))
        path = controlsocket.socket_path(directory)
        os.symlink(os.path.join(directory, "elsewhere"), path)
        self.refused_untouched(path)
        self.assertFalse(os.path.lexists(os.path.join(directory, "elsewhere")))

    def test_exists_leftover_socket_refused_and_untouched(self):
        path = controlsocket.socket_path(controlsocket.runtime_dir(private_dir(self)))
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(path)
        stale.close()  # a socket file nobody listens on
        self.refused_untouched(path)

    def test_exists_live_socket_refused_and_still_answers(self):
        path = controlsocket.socket_path(controlsocket.runtime_dir(private_dir(self)))
        with ControlSocket(path):
            self.refused_untouched(path)
            self.assertEqual(controlsocket.ping(path), "PONG")

    def test_exists_command_line_exits_2_and_leaves_it(self):
        directory = private_dir(self)
        path = os.path.join(directory, controlsocket.DEFAULT_NAME)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("keep me")
        before = snapshot(path)
        env = dict(os.environ, XDG_RUNTIME_DIR=directory)
        done = subprocess.run([sys.executable, SCRIPT, "serve"], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(done.returncode, 2)
        self.assertIn("already", done.stderr)
        self.assertEqual(snapshot(path), before)


if __name__ == "__main__":
    unittest.main()


class DirectCallers(unittest.TestCase):
    """ControlSocket checks its own path: a caller that skips runtime_dir
    gets the same refusals as the command line."""

    def test_unsafe_direct_start_in_an_open_directory(self):
        directory = private_dir(self)
        os.chmod(directory, 0o755)
        with self.assertRaises(UnsafePath):
            ControlSocket(os.path.join(directory, controlsocket.DEFAULT_NAME)).start()
        self.assertEqual(os.listdir(directory), [])

    def test_unsafe_direct_start_through_a_symlink(self):
        real = private_dir(self)
        link = os.path.join(private_dir(self), "link")
        os.symlink(real, link)
        with self.assertRaises(UnsafePath):
            ControlSocket(os.path.join(link, controlsocket.DEFAULT_NAME)).start()
        self.assertEqual(os.listdir(real), [])

    def test_unsafe_direct_start_with_a_bad_name_or_a_relative_path(self):
        directory = private_dir(self)
        for path in (os.path.join(directory, ".hidden"), os.path.join(directory, "a..b"), "relative.sock"):
            with self.assertRaises(UnsafePath, msg=path):
                ControlSocket(path).start()
        self.assertEqual(os.listdir(directory), [])


class Races(unittest.TestCase):
    """What changes under the server between its checks and its acts."""

    def test_a_directory_swapped_after_the_check_is_not_used(self):
        outer = private_dir(self)
        checked = os.path.join(outer, "run")
        os.mkdir(checked, 0o700)
        moved = os.path.join(outer, "moved")
        real_open = controlsocket._open_private_dir

        def swap_after_check(path):
            opened = real_open(path)
            os.rename(checked, moved)
            os.mkdir(checked, 0o700)  # another directory at the checked name
            return opened

        controlsocket._open_private_dir = swap_after_check
        self.addCleanup(setattr, controlsocket, "_open_private_dir", real_open)
        server = ControlSocket(os.path.join(checked, controlsocket.DEFAULT_NAME)).start_thread()
        self.addCleanup(server.close)
        self.assertEqual(os.listdir(checked), [])
        self.assertEqual(os.listdir(moved), [controlsocket.DEFAULT_NAME])
        self.assertEqual(controlsocket.ping(os.path.join(moved, controlsocket.DEFAULT_NAME)), "PONG")
        server.close()
        self.assertEqual(os.listdir(checked), [])

    def test_exists_a_file_appearing_after_the_check_is_refused_and_untouched(self):
        path = controlsocket.socket_path(controlsocket.runtime_dir(private_dir(self)))
        real_lexists = controlsocket._lexists_at

        def appear_after_check(fd, name):
            answer = real_lexists(fd, name)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("arrived late")
            return answer

        controlsocket._lexists_at = appear_after_check
        self.addCleanup(setattr, controlsocket, "_lexists_at", real_lexists)
        with self.assertRaises(SocketExists):
            ControlSocket(path).start()
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "arrived late")
        self.assertEqual(os.listdir(os.path.dirname(path)), [os.path.basename(path)])  # nothing else made

    def test_close_leaves_another_socket_put_in_its_place(self):
        path = controlsocket.socket_path(controlsocket.runtime_dir(private_dir(self)))
        server = ControlSocket(path).start_thread()
        os.unlink(path)
        other = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(other.close)
        other.bind(path)
        before = snapshot(path)
        server.close()
        self.assertEqual(snapshot(path)[:3], before[:3])
        self.assertEqual(os.listdir(os.path.dirname(path)), [os.path.basename(path)])


class NothingRemoved(unittest.TestCase):
    """No name is ever removed or renamed: Linux removes a name only by name,
    so what holds it at that moment may not be the socket made here."""

    def test_start_serve_refuse_and_close_never_remove_or_rename(self):
        directory = private_dir(self)  # its cleanup must run with the real os
        path = controlsocket.socket_path(controlsocket.runtime_dir(directory))
        calls = []

        def refuse(fn):
            def call(*args, **kwargs):
                calls.append((fn, args))
                raise AssertionError(f"os.{fn} called")
            return call

        names = ("unlink", "remove", "rename", "replace", "rmdir")
        real = {fn: getattr(os, fn) for fn in names}
        for fn in names:
            setattr(os, fn, refuse(fn))
        try:
            with ControlSocket(path):
                self.assertEqual(controlsocket.ping(path), "PONG")
                with self.assertRaises(SocketExists):
                    ControlSocket(path).start()
            with self.assertRaises(SocketExists):
                ControlSocket(path).start()
        finally:
            for fn in names:
                setattr(os, fn, real[fn])
        self.assertEqual(calls, [])
        self.assertTrue(stat.S_ISSOCK(os.lstat(path).st_mode))

    def test_a_socket_substituted_while_running_survives_close(self):
        path = controlsocket.socket_path(controlsocket.runtime_dir(private_dir(self)))
        server = ControlSocket(path).start_thread()
        os.unlink(path)  # someone else swaps in their own socket
        other = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(other.close)
        other.bind(path)
        other.listen(1)
        before = snapshot(path)
        server.close()
        self.assertEqual(snapshot(path)[:3], before[:3])
        other.settimeout(2)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(path)  # still theirs and still reachable


class ParentTraversal(unittest.TestCase):
    def test_unsafe_dotdot_after_a_symlink_is_refused_and_makes_nothing(self):
        outer = private_dir(self)
        elsewhere = private_dir(self)
        os.mkdir(os.path.join(elsewhere, "deep"), 0o700)
        os.symlink(os.path.join(elsewhere, "deep"), os.path.join(outer, "link"))
        # The kernel would resolve link/.. to `elsewhere`; normpath to `outer`.
        tricky = os.path.join(outer, "link", "..")
        with self.assertRaises(UnsafePath):
            controlsocket.runtime_dir(tricky)
        with self.assertRaises(UnsafePath):
            ControlSocket(os.path.join(tricky, controlsocket.DEFAULT_NAME)).start()
        env = dict(os.environ, XDG_RUNTIME_DIR=tricky)
        done = subprocess.run([sys.executable, SCRIPT, "serve"], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(done.returncode, 2)
        self.assertEqual(sorted(os.listdir(outer)), ["link"])
        self.assertEqual(sorted(os.listdir(elsewhere)), ["deep"])

    def test_unsafe_dotdot_anywhere_in_the_directory(self):
        directory = private_dir(self)
        os.mkdir(os.path.join(directory, "a"), 0o700)
        with self.assertRaises(UnsafePath):
            controlsocket.runtime_dir(os.path.join(directory, "a", "..", "a"))


class Names(unittest.TestCase):
    def test_unsafe_embedded_dots_and_trailing_newline(self):
        directory = private_dir(self)
        for name in ("a..b", "x.sock\n", "ghost-shift.sock\n"):
            with self.assertRaises(UnsafePath, msg=repr(name)):
                controlsocket.socket_path(directory, name)


class ConnectionErrors(unittest.TestCase):
    def test_a_client_hanging_up_is_not_an_error(self):
        path = controlsocket.socket_path(controlsocket.runtime_dir(private_dir(self)))
        with ControlSocket(path) as server:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.connect(path)
            self.assertEqual(controlsocket.ping(path), "PONG")
            self.assertEqual(server.errors, 0)

    def test_an_unexpected_error_is_logged_and_counted_and_serving_goes_on(self):
        path = controlsocket.socket_path(controlsocket.runtime_dir(private_dir(self)))
        real_answer = controlsocket._answer
        calls = []

        def fail_once(conn):
            if not calls:
                calls.append(1)
                raise OSError(errno.EIO, "input/output error")
            return real_answer(conn)

        controlsocket._answer = fail_once
        self.addCleanup(setattr, controlsocket, "_answer", real_answer)
        with ControlSocket(path) as server:
            with self.assertLogs("agentlib.controlsocket", level="WARNING") as logs:
                try:
                    first = controlsocket.ping(path)
                except ConnectionResetError:
                    first = ""  # the server closed the failed connection unread
                self.assertEqual(first, "")
                self.assertEqual(controlsocket.ping(path), "PONG")
            self.assertEqual(server.errors, 1)
            self.assertIn("input/output error", "\n".join(logs.output))
