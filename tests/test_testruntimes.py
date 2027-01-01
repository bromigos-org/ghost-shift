"""Go, Node.js and Flutter for tests in the room: which release, held to its maker's hash, and what happens without one (agentlib/testruntimes.py)."""

import contextlib
import hashlib
import http.client
import io
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from agentlib import testruntimes as rt  # noqa: E402

A = "a" * 64


def go_file(version, sha=A, arch="amd64"):
    return {"filename": f"go{version}.linux-{arch}.tar.gz", "os": "linux", "arch": arch, "kind": "archive", "sha256": sha}


def release(version, stable=True, **more):
    return {"version": "go" + version, "stable": stable, "files": [{"filename": "src", "os": "", "arch": "", "kind": "source", "sha256": A}, go_file(version, **more), go_file(version, arch="arm64")]}


def packed(path, text, mode="w:gz"):
    """(an archive with one program, its hash)"""
    body, data = io.BytesIO(), text.encode()
    with tarfile.open(fileobj=body, mode=mode) as archive:
        entry = tarfile.TarInfo(path)
        entry.size, entry.mode = len(data), 0o755
        archive.addfile(entry, io.BytesIO(data))
    return body.getvalue(), hashlib.sha256(body.getvalue()).hexdigest()


class Case(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.checkout = os.path.join(self.root, "repo")
        os.makedirs(self.checkout)

    def put(self, name, text=""):
        path = os.path.join(self.checkout, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path


class Which(Case):
    def test_go(self):
        for text, wanted in (("module x\n\ngo 1.24\n", "1.24"), ("go 1.24.3 // why\n", "1.24.3"), ("go 1.24\ntoolchain go1.25.1\n", "1.25.1"), ("module x\n", "")):
            self.put("go.mod", text)
            self.assertEqual(rt.go_wanted(self.checkout), wanted, text)
        listed = [release("1.26rc1", stable=False), release("1.25.2"), release("1.25.1"), release("1.24.10"), release("1.24.9")]
        self.assertEqual(rt.go_release("1.24", listed, "amd64")[0], "go1.24.10.linux-amd64.tar.gz")
        self.assertEqual(rt.go_release("1.24.9", listed, "arm64")[0], "go1.24.9.linux-arm64.tar.gz")
        self.assertEqual(rt.go_release("1.26rc1", listed, "amd64")[0], "go1.26rc1.linux-amd64.tar.gz")
        for wanted, found in (("1.26", listed), ("1.2", listed), ("1", listed), ("1.25", [release("1.25.2", sha="")]), ("1.25", None)):
            with self.assertRaises(rt.Unavailable, msg=wanted):
                rt.go_release(wanted, found, "amd64")

    def test_flutter(self):
        self.assertEqual(rt.flutter_pubspec(self.checkout), "")
        self.put("pubspec.yaml", "name: tool\ndependencies:\n  path: any\n")
        self.assertEqual(rt.flutter_pubspec(self.checkout), "", "a Dart package needs no Flutter")
        pubspec = self.put("app/pubspec.yaml", "name: app\nenvironment:\n  sdk: ^3.6.0\n  flutter: 3.35.1\ndependencies:\n  flutter:\n    sdk: flutter\n")
        self.assertEqual(rt.flutter_pubspec(self.checkout), pubspec)
        self.assertEqual(rt.flutter_pin(self.checkout, pubspec), "3.35.1")
        for text, pin in (("3.35.2 # why\n", "3.35.1"), ("\n3.35.2\n", "3.35.1"), (" 3.35.2 \r\n9.9.9\n", "3.35.2")):
            self.put(".flutter-version", text)
            self.assertEqual(rt.flutter_pin(self.checkout, pubspec), pin, text)
        self.assertEqual(rt.flutter_pin(self.checkout, pubspec), "3.35.2")
        self.put(".fvmrc", '{"flutter": "stable"}')
        self.assertEqual(rt.flutter_pin(self.checkout, pubspec), "3.35.2", "a channel is no pin")
        self.put(".fvmrc", '{"flutter": "3.35.4"}')
        self.assertEqual(rt.flutter_pin(self.checkout, pubspec), "3.35.4")

    def test_flutter_from_the_workflows(self):
        pubspec = self.put("pubspec.yaml", "environment:\n  flutter: '>=3.1.0'\n")
        self.assertEqual(rt.flutter_pin(self.checkout, pubspec), "")
        self.put(".github/workflows/a.yml", "flutter-version: '3.9.10'\n")
        self.put(".github/workflows/b.yml", "flutter-version: 3.10.2\n")
        self.assertEqual(rt.flutter_pin(self.checkout, pubspec), "3.10.2", "the newest, by number")

    def test_flutter_release(self):
        def one(version, channel="stable", archive=None):
            return {"version": version, "channel": channel, "hash": "h" + version, "dart_sdk_arch": "x64", "sha256": A, "archive": archive or f"stable/linux/flutter_linux_{version}-stable.tar.xz"}
        manifest = {"current_release": {"stable": "h3.35.4"}, "releases": [one("3.36.0", "beta"), one("3.35.4"), one("3.35.1")]}
        self.assertEqual(rt.flutter_release("", manifest)[0], "3.35.4")
        self.assertEqual(rt.flutter_release("3.35.1", manifest)[0], "3.35.1")
        for wanted, found in (("3.36.0", manifest), ("3.35.4", {**manifest, "releases": [one("3.35.4", archive="../../elsewhere.tar.xz")]}), ("", {})):
            with self.assertRaises(rt.Unavailable):
                rt.flutter_release(wanted, found)


class Provide(Case):
    def provide(self, served, listed=None, machine="x86_64", path=os.environ["PATH"]):
        """`served`: {the end of an address: its bytes}."""
        def fetch(url, path):
            body = next((body for end, body in served.items() if url.endswith(end)), None)
            if body is None:
                raise http.client.IncompleteRead(b"")
            with open(path, "wb") as handle:
                handle.write(body)
        said = io.StringIO()
        with mock.patch.object(rt, "fetch", fetch), mock.patch.object(rt, "read_json", lambda url: listed), mock.patch.object(rt.platform, "machine", lambda: machine), \
                mock.patch.object(rt, "read_text", lambda url: "".join(f"{hashlib.sha256(body).hexdigest()}  {end}\n" for end, body in served.items())), contextlib.redirect_stdout(said):
            return rt.provide(self.checkout, os.path.join(self.root, "runtimes"), {"PATH": path}), said.getvalue()

    def test_nothing_asked_for(self):
        self.put("check.py")
        self.assertEqual(self.provide({}), ({}, ""))

    def test_node(self):
        self.put("package.json", "{}")
        name = f"node-v{rt.NODE_VERSION}-linux-x64"
        body, _sha = packed(f"{name}/bin/node", "#!/bin/sh\necho ours\n")
        found, said = self.provide({name + ".tar.gz": body})
        self.assertIn("Node.js is on PATH", said)
        self.assertTrue(shutil.which("node", path=found["PATH"]).endswith(f"/runtimes/node/{name}/bin/node"))

    def test_go(self):
        self.put("go.mod", "go 1.24\n")
        body, sha = packed("go/bin/go", "#!/bin/sh\necho ours\n")
        found, _said = self.provide({"go1.24.10.linux-arm64.tar.gz": body}, [{"version": "go1.24.10", "stable": True, "files": [go_file("1.24.10", sha, "arm64")]}], machine="aarch64")
        self.assertTrue(shutil.which("go", path=found["PATH"]).endswith("/runtimes/go/go/bin/go"))

    def test_flutter_with_xz_and_without(self):
        self.put("pubspec.yaml", "name: app\ndependencies:\n  flutter:\n    sdk: flutter\n")
        body, sha = packed("flutter/bin/flutter", "#!/bin/sh\n[ \"$1\" = --version ]\n", "w:xz")
        listed = {"current_release": {"stable": "h"}, "releases": [{"version": "3.35.4", "channel": "stable", "hash": "h", "sha256": sha, "archive": "stable/linux/flutter_linux_3.35.4-stable.tar.xz"}]}
        bare = os.path.join(self.root, "bin")
        os.makedirs(bare)
        for name in ("sh", "tar"):
            os.symlink(shutil.which(name), os.path.join(bare, name))
        for path in (os.environ["PATH"], bare):
            shutil.rmtree(os.path.join(self.root, "runtimes"), True)
            found, said = self.provide({"flutter_linux_3.35.4-stable.tar.xz": body}, listed, path=path)
            self.assertTrue(found, said)
            self.assertTrue(shutil.which("flutter", path=found["PATH"]).endswith("/runtimes/flutter/flutter/bin/flutter"))

    def test_another_archive_than_the_maker_lists_is_never_unpacked(self):
        self.put("go.mod", "go 1.24\n")
        body, _sha = packed("go/bin/go", "#!/bin/sh\necho theirs\n")
        found, said = self.provide({"go1.24.10.linux-amd64.tar.gz": body}, [release("1.24.10")])
        self.assertEqual(found, {})
        self.assertIn("::warning::Go could not be set up", said)
        self.assertEqual(os.listdir(os.path.join(self.root, "runtimes", "go")), [])

    def test_one_missing_leaves_the_other(self):
        self.put("package.json", "{}")
        self.put("go.mod", "go 1.24\n")
        name = f"node-v{rt.NODE_VERSION}-linux-x64"
        for listed in (None, {}, [None], [{"version": None, "files": 3}], []):
            shutil.rmtree(os.path.join(self.root, "runtimes"), True)
            found, said = self.provide({name + ".tar.gz": packed(f"{name}/bin/node", "x")[0]}, listed)
            self.assertIn("::warning::Go could not be set up", said, listed)
            self.assertIn("/runtimes/node/", found["PATH"])

    def test_a_machine_nobody_makes_it_for(self):
        self.put("package.json", "{}")
        self.assertEqual(self.provide({}, machine="riscv64")[0], {})


if __name__ == "__main__":
    unittest.main()
