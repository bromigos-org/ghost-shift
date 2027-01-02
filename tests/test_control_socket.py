"""The local control socket (agentlib/controlsocket.py, docs/control-socket.md):
PING in a verified private runtime directory, unsafe paths refused, and a
start refused when the socket's path exists, leaving that path untouched."""

from __future__ import annotations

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
        self.assertFalse(os.path.lexists(path))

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
        server.terminate()
        self.assertEqual(server.wait(timeout=10), 0)
        self.assertFalse(os.path.lexists(path))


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
