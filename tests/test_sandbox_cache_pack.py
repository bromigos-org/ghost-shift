"""cache.yml's build and scan steps pack and read a store with what GitHub's
runner image has (scripts/sandbox_cache.py; docs/caches.md, "What a cache
is"): Python's standard library alone, no zstd binary and no zstd module.
Each test runs the real steps, for go and pnpm, with an empty PATH; only
the download itself is a stand-in, which writes the store as the package
manager would."""

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import sandbox_cache  # noqa: E402
from agentlib import depcache  # noqa: E402

GOMOD = b"module example.com/app\n\ngo 1.25\n\ntoolchain go1.25.4\n"
GOSUM = b"golang.org/x/text v0.20.0 h1:abc=\n"
STORES = {
    "go": {"cache/download/golang.org/x/text/@v/v0.20.0.zip": b"PK zip", "cache/download/golang.org/x/text/@v/v0.20.0.mod": b"module golang.org/x/text\n",
           "cache/download/golang.org/x/text/@v/v0.20.0.info": b'{"Version":"v0.20.0"}'},
    "pnpm": {"v10/files/ab/cdef": b"export default 1", "v10/files/ab/cdef-exec": b"#!/bin/sh\n", "v10/index/ab/cdef-react@19.2.0.json": b'{"name":"react"}'},
}


class StockImage(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.empty_path = os.path.join(self.temp, "no-tools")
        os.makedirs(self.empty_path)

    def hand_over(self, ecosystem: str) -> dict:
        files = {"go": {"go.mod": GOMOD, "go.sum": GOSUM},
                 "pnpm": {"pnpm-lock.yaml": b"lockfileVersion: '9.0'\n", "package.json": b'{"packageManager": "pnpm@10.12.4"}'}}[ecosystem]
        toolchain = "go1.25.4" if ecosystem == "go" else "pnpm@10.12.4"
        plan = {"repo": "app", "ecosystem": ecosystem, "dir": ".", "arch": "amd64", "commit": "c" * 40, "toolchain": toolchain,
                "key": depcache.cache_key(ecosystem, ".", files, toolchain, "amd64")}
        cwd = os.getcwd()
        os.chdir(ROOT)
        try:
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.temp, "GITHUB_OUTPUT": ""}), mock.patch("sys.stdout", new=io.StringIO()):
                self.assertEqual(sandbox_cache._hand_over(plan, files), 0)
        finally:
            os.chdir(cwd)
        return plan

    def download(self, ecosystem: str):
        """The package manager's download, writing STORES into the store."""
        def run(argv, cwd=None, env=None, check=False, timeout=None, **_kwargs):
            store = env["GOMODCACHE"] if ecosystem == "go" else argv[argv.index("--store-dir") + 1]
            for name, data in STORES[ecosystem].items():
                path = os.path.join(store, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as handle:
                    handle.write(data)
                if name.endswith("-exec"):
                    os.chmod(path, 0o755)
            return subprocess.CompletedProcess(argv, 0)
        return run

    def build_and_scan(self, ecosystem: str) -> dict:
        plan = self.hand_over(ecosystem)
        environ = {"RUNNER_TEMP": self.temp, "GITHUB_OUTPUT": "", "PATH": self.empty_path, "GITHUB_REPOSITORY_OWNER": "example-org"}
        with mock.patch.dict(os.environ, environ), mock.patch.object(sandbox_cache.subprocess, "run", self.download(ecosystem)), \
                mock.patch.object(sandbox_cache.subprocess, "Popen", side_effect=AssertionError("no program runs")), \
                mock.patch.object(sandbox_cache, "_go", return_value=self.empty_path), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(sandbox_cache.build(), 0)
            self.assertEqual(sandbox_cache.scan(), 0)
        with tarfile.open(os.path.join(self.temp, "cache-ok.tar")) as bundle:
            manifest = json.loads(bundle.extractfile("manifest.json").read())
            archive = bundle.extractfile("store.tar.zst").read()
        self.assertEqual({k: manifest[k] for k in ("repo", "ecosystem", "key")}, {k: plan[k] for k in ("repo", "ecosystem", "key")})
        return {"manifest": manifest, "archive": archive}

    def unpacked(self, archive: bytes) -> dict:
        with tarfile.open(fileobj=depcache.zstd_stored_reader(io.BytesIO(archive)), mode="r|") as members:
            return {m.name: (members.extractfile(m).read(), m.mode) for m in members if m.isfile()}

    def test_go_packs_and_scans_with_no_zstd_on_the_machine(self):
        got = self.build_and_scan("go")
        files = self.unpacked(got["archive"])
        self.assertEqual({name: data for name, (data, _mode) in files.items()}, STORES["go"])
        self.assertEqual(got["manifest"]["files"], 3 + 5, "the three files and their five folders from cache/download down")

    def test_pnpm_packs_and_scans_with_no_zstd_and_keeps_the_execute_bit(self):
        got = self.build_and_scan("pnpm")
        files = self.unpacked(got["archive"])
        self.assertEqual({name: data for name, (data, _mode) in files.items()}, STORES["pnpm"])
        self.assertEqual({name: mode for name, (_data, mode) in files.items()},
                         {"v10/files/ab/cdef": 0o644, "v10/files/ab/cdef-exec": 0o755, "v10/index/ab/cdef-react@19.2.0.json": 0o644})

    def test_the_archive_is_real_zstd_any_reader_takes(self):
        archive = self.build_and_scan("go")["archive"]
        try:
            from compression import zstd  # Python 3.14 and later
        except ImportError:
            zstd = None
        checked = False
        if zstd is not None:
            self.assertEqual(zstd.decompress(archive)[:1], archive[9:10])
            checked = True
        if shutil.which("zstd"):
            subprocess.run(["zstd", "-q", "-t"], input=archive, check=True)
            checked = True
        if not checked:
            self.skipTest("no zstd here to read it with")

    def test_nothing_calls_a_zstd_program(self):
        for path in ("scripts/sandbox_cache.py", ".github/workflows/cache.yml"):
            with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
                text = handle.read()
            self.assertNotRegex(text, r"""["' ]zstd["' ]|\| *zstd\b|apt-get install[^\n]*zstd""", path)


if __name__ == "__main__":
    unittest.main()
