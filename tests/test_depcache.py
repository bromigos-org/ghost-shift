"""The sandbox caches' rules (scripts/agentlib/depcache.py; docs/caches.md):
the key moves with every lock file and toolchain; a lock file naming the
business's own organisation, or a package from anywhere but the public
registries, is refused before anything is fetched; and an archive holding a
module of the organisation, a link, a path out of its tree, a special file,
too much, or something shaped like a credential is refused before the broker
is asked to keep it."""

import io
import os
import sys
import tarfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import depcache, projects  # noqa: E402

ORG = "example-org"
GOMOD = b"module example.com/app\n\ngo 1.25\n\ntoolchain go1.25.4\n\nrequire golang.org/x/text v0.20.0\n"
GOSUM = b"golang.org/x/text v0.20.0 h1:abc=\ngolang.org/x/text v0.20.0/go.mod h1:def=\n"
PACKAGE = b'{"name": "site", "packageManager": "pnpm@10.12.4"}'
LOCK = b"lockfileVersion: '9.0'\npackages:\n  react@19.2.0:\n    resolution: {integrity: sha512-abc}\n"


def tar(*entries) -> bytes:
    """A tar of (name, data or a TarInfo type, mode)."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as archive:
        for name, data, *rest in entries:
            info = tarfile.TarInfo(name)
            info.mode = rest[0] if rest else 0o644
            if data not in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE, tarfile.DIRTYPE):
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            else:
                info.type = data
                info.mode = 0o755 if data == tarfile.DIRTYPE else info.mode
                if data in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                    info.linkname = "/etc/passwd"
                archive.addfile(info)
    return out.getvalue()


class Key(unittest.TestCase):
    def test_the_key_moves_with_every_input_and_nothing_else(self):
        files = {"go.mod": GOMOD, "go.sum": GOSUM}
        key = depcache.cache_key("go", ".", files, "go1.25.4", "amd64")
        self.assertEqual(key, depcache.cache_key("go", ".", dict(reversed(list(files.items()))), "go1.25.4", "amd64"))
        others = {depcache.cache_key("go", ".", {**files, "go.sum": GOSUM + b"x"}, "go1.25.4", "amd64"),
                  depcache.cache_key("go", ".", files, "go1.25.5", "amd64"), depcache.cache_key("go", ".", files, "go1.25.4", "arm64"),
                  depcache.cache_key("go", "api", files, "go1.25.4", "amd64"), depcache.cache_key("pnpm", ".", files, "go1.25.4", "amd64")}
        self.assertNotIn(key, others)
        self.assertEqual(len(others), 5)

    def test_the_toolchains_are_read_exactly(self):
        self.assertEqual(depcache.go_toolchain(GOMOD), "go1.25.4")
        self.assertEqual(depcache.go_toolchain(b"module x\n\ngo 1.24\n"), "go1.24.0")
        self.assertEqual(depcache.pnpm_toolchain(PACKAGE), "pnpm@10.12.4")
        for bad in (b'{"packageManager": "pnpm@10"}', b'{"packageManager": "npm@10.1.0"}', b"{}", b"not json"):
            with self.assertRaises(depcache.Refused, msg=bad):
                depcache.pnpm_toolchain(bad)
        with self.assertRaises(depcache.Refused):
            depcache.go_toolchain(b"module x\n")


class Lock(unittest.TestCase):
    def test_public_registry_packages_pass(self):
        depcache.check_lock("go", {"go.mod": GOMOD, "go.sum": GOSUM}, [ORG])
        depcache.check_lock("pnpm", {"pnpm-lock.yaml": LOCK + b"  '@site/ui@link:packages/ui': {}\n", "package.json": PACKAGE}, [ORG])

    def test_the_businesses_own_modules_and_packages_are_refused(self):
        """Never another repository of the company, public or private, by the back door."""
        cases = [("go", {"go.mod": GOMOD + b"require github.com/example-org/private-lib v0.1.0\n", "go.sum": GOSUM}),
                 ("go", {"go.mod": GOMOD, "go.sum": GOSUM + b"github.com/Example-Org/lib v1.0.0 h1:x=\n"}),
                 ("pnpm", {"pnpm-lock.yaml": LOCK + b"    resolution: {tarball: https://codeload.github.com/example-org/ui/tar.gz/abc}\n",
                           "package.json": PACKAGE}),
                 ("pnpm", {"pnpm-lock.yaml": LOCK, "package.json": b'{"packageManager": "pnpm@10.12.4", "dependencies": {"x": "github:example-org/x"}}'})]
        for ecosystem, files in cases:
            with self.assertRaises(depcache.Refused, msg=files):
                depcache.check_lock(ecosystem, files, [ORG])

    def test_anything_but_the_npm_registry_is_refused(self):
        for line in (b"    resolution: {tarball: https://npm.pkg.github.com/x.tgz}\n", b"    resolution: {type: git, repo: https://gitlab.com/a/b}\n",
                     b"  x@git+https://github.com/someone/x.git: {}\n", b"    resolution: {tarball: https://example.com/x.tgz}\n"):
            with self.assertRaises(depcache.Refused, msg=line):
                depcache.check_lock("pnpm", {"pnpm-lock.yaml": LOCK + line, "package.json": PACKAGE}, [ORG])
        depcache.check_lock("pnpm", {"pnpm-lock.yaml": LOCK + b"    resolution: {tarball: https://registry.npmjs.org/x/-/x-1.0.0.tgz}\n",
                                     "package.json": PACKAGE}, [ORG])

    def test_the_exact_files_and_no_more(self):
        with self.assertRaises(depcache.Refused):
            depcache.check_lock("go", {"go.mod": GOMOD}, [ORG])
        with self.assertRaises(depcache.Refused):
            depcache.check_lock("go", {"go.mod": GOMOD, "go.sum": b"x" * (depcache.MAX_LOCK_BYTES + 1)}, [ORG])


class Scan(unittest.TestCase):
    GO = [("cache/download/golang.org/x/text/@v/v0.20.0.zip", b"zip"), ("cache/download/golang.org/x/text/@v/v0.20.0.info", b'{"Version":"v0.20.0"}'),
          ("cache/download/golang.org/x/text/@v/v0.20.0.mod", b"module golang.org/x/text\n")]

    def test_a_clean_store_passes_with_its_counts(self):
        self.assertEqual(depcache.scan_bytes(tar(*self.GO), "go", [ORG]), {"files": 3, "unpacked_bytes": 3 + 21 + 25})
        store = tar(("./v10/files/ab/cdef", b"export default 1"), ("./v10/index/ab/cdef-react@19.2.0.json", b'{"name":"react"}'))
        self.assertEqual(depcache.scan_bytes(store, "pnpm", [ORG])["files"], 2)

    def test_a_module_of_the_businesss_own_organisation_is_refused(self):
        for name in ("cache/download/github.com/example-org/private-lib/@v/v0.1.0.zip",
                     "cache/download/github.com/!example-!org/lib/@v/v1.0.0.zip"):   # Go's escape for capitals
            with self.assertRaises(depcache.Refused, msg=name):
                depcache.scan_bytes(tar(*self.GO, (name, b"zip")), "go", [ORG])
        with self.assertRaises(depcache.Refused):
            depcache.scan_bytes(tar(("./v10/index/ab/x.json", b'{"resolution":"https://codeload.github.com/example-org/ui/tar.gz/1"}')), "pnpm", [ORG])
        # Another organisation's public module is a public module.
        depcache.scan_bytes(tar(*self.GO, ("cache/download/github.com/someone-else/lib/@v/v1.0.0.zip", b"zip")), "go", [ORG])

    def test_nothing_escapes_the_tree(self):
        for entry in (("../outside", b"x"), ("/etc/cron.d/x", b"x"), ("cache/../../x", b"x"), ("link", tarfile.SYMTYPE),
                      ("hard", tarfile.LNKTYPE), ("dev", tarfile.CHRTYPE), ("fifo", tarfile.FIFOTYPE), ("suid", b"x", 0o4755)):
            with self.assertRaises(depcache.Refused, msg=entry[0]):
                depcache.scan_bytes(tar(entry), "go", [ORG])

    def test_size_and_count_are_bounded(self):
        with self.assertRaises(depcache.Refused):
            depcache.scan_bytes(tar(*self.GO), "go", [ORG], max_files=2)
        with self.assertRaises(depcache.Refused):
            depcache.scan_bytes(tar(*self.GO), "go", [ORG], max_bytes=10)

    def test_metadata_shaped_like_a_credential_is_refused(self):
        with self.assertRaises(depcache.Refused):
            depcache.scan_bytes(tar(*self.GO, ("cache/download/golang.org/x/y/@v/v1.0.0.info", b'{"t":"ghp_' + b"a" * 36 + b'"}')), "go", [ORG])


PIP_HASH = "1" * 64
KIT = (b"# a comment\n"
       b"anyio==4.16.0 \\\n    --hash=sha256:" + b"a" * 64 + b" \\\n    --hash=sha256:" + b"b" * 64 + b"\n"
       b"exceptiongroup==1.3.2 ; python_full_version < '3.11' \\\n    --hash=sha256:" + b"c" * 64 + b"\n"
       b"rpds-py==2026.9.1 ; python_full_version >= '3.11' and sys_platform != 'emscripten' \\\n    --hash=sha256:" + b"d" * 64 + b"\n"
       b"pywin32==312 ; sys_platform == 'win32' \\\n    --hash=sha256:" + b"e" * 64 + b"\n")
PIP = b"# pip\npip==26.3 \\\n    --hash=sha256:" + PIP_HASH.encode() + b"\n"
MEDIA_HASH = "2" * 64
MEDIA = b"playwright==1.65.0 \\\n    --hash=sha256:" + MEDIA_HASH.encode() + b"\n"
FILES = {"mcp-requirements.txt": KIT, "mcp-pip.txt": PIP, "media-requirements.txt": MEDIA}


class PipKit(unittest.TestCase):
    """The engine's MCP kit (`pip`): hash-pinned `name==version` lines alone,
    the wheels picked for a Python and an architecture that need not be this
    machine's, and an archive of exactly those wheels."""

    def test_the_requirements_are_read_with_their_markers_and_hashes(self):
        found = depcache.pip_requirements(KIT)
        self.assertEqual([(e["name"], e["version"]) for e in found], [("anyio", "4.16.0"), ("exceptiongroup", "1.3.2"), ("rpds-py", "2026.9.1"),
                                                                       ("pywin32", "312")])
        self.assertEqual(found[0]["hashes"], ("a" * 64, "b" * 64))
        self.assertEqual(found[1]["marker"], "python_full_version < '3.11'")
        self.assertEqual(depcache.pip_hashes(FILES), {c * 64 for c in "abcde"} | {PIP_HASH, MEDIA_HASH})

    def test_anything_but_a_pinned_line_with_its_hashes_is_refused(self):
        for bad in (b"anyio==4.16.0\n", b"anyio>=4 --hash=sha256:" + b"a" * 64 + b"\n", b"--index-url https://evil.example/simple\n",
                    b"--extra-index-url https://evil.example/simple\nanyio==4.16.0 --hash=sha256:" + b"a" * 64 + b"\n",
                    b"anyio @ https://evil.example/anyio.whl --hash=sha256:" + b"a" * 64 + b"\n",
                    b"-e git+https://github.com/x/y\n", b"./local.whl --hash=sha256:" + b"a" * 64 + b"\n",
                    b"anyio==4.16.0 --hash=md5:" + b"a" * 32 + b"\n", b"# only a comment\n", b"\xff\n",
                    b"-r other.txt\nanyio==4.16.0 --hash=sha256:" + b"a" * 64 + b"\n"):
            with self.assertRaises(depcache.Refused, msg=bad):
                depcache.pip_requirements(bad)

    def test_the_lock_files_are_the_kit_and_pip_alone(self):
        depcache.check_lock("pip", FILES, [ORG])
        for files in ({"mcp-requirements.txt": KIT}, {**FILES, "mcp-pip.txt": KIT}, {**FILES, "mcp-pip.txt": PIP + PIP},
                      {**FILES, "mcp-pip.txt": b"pip==26.3 ; python_version < '3.11' --hash=sha256:" + PIP_HASH.encode() + b"\n"},
                      {**FILES, "mcp-requirements.txt": KIT + PIP},
                      # The media kit's file: never pip, never a package the MCP kit pins too.
                      {k: v for k, v in FILES.items() if k != "media-requirements.txt"}, {**FILES, "media-requirements.txt": MEDIA + PIP},
                      {**FILES, "media-requirements.txt": MEDIA + b"anyio==4.16.0 --hash=sha256:" + b"a" * 64 + b"\n"}):
            with self.assertRaises(depcache.Refused, msg=files):
                depcache.check_lock("pip", files, [ORG])

    def test_markers_are_evaluated_for_the_target_not_this_interpreter(self):
        for python, names in (("3.10", ["anyio", "exceptiongroup"]), ("3.12", ["anyio", "rpds-py"]), ("3.14", ["anyio", "rpds-py"])):
            self.assertEqual([e["name"] for e in depcache.pip_selected(KIT, python, "arm64")], names, python)
        env = depcache.pip_environment("3.11", "arm64")
        self.assertTrue(depcache.pip_marker("(sys_platform == 'linux' or sys_platform == 'darwin') and python_version >= '3.10'", env))
        self.assertTrue(depcache.pip_marker("platform_machine == 'aarch64'", env))
        self.assertFalse(depcache.pip_marker("python_full_version < '3.11'", env))
        self.assertTrue(depcache.pip_marker("'3.12' > python_version", env))
        for unreadable in ("os.system('x')", "python_version in '3.11 3.12'", "extra == 'cli'", "sys_platform < 'linux'",
                           "python_version >= '3.11' and", "(python_version >= '3.11'", "python_version >= '3.11rc1'", "'a' == 'a'"):
            with self.assertRaises(depcache.Refused, msg=unreadable):
                depcache.pip_marker(unreadable, env)

    def test_the_key_moves_with_the_files_the_python_and_the_arch(self):
        base = depcache.pip_key(FILES, "3.12", "amd64")
        self.assertEqual(base, depcache.pip_key(dict(FILES), "3.12", "amd64"))
        others = {depcache.pip_key(FILES, "3.13", "amd64"), depcache.pip_key(FILES, "3.12", "arm64"),
                  depcache.pip_key({**FILES, "mcp-pip.txt": PIP.replace(b"26.3", b"26.4")}, "3.12", "amd64"),
                  depcache.pip_key({**FILES, "mcp-requirements.txt": KIT + b"\n# a comment\n"}, "3.12", "amd64"),
                  depcache.pip_key({**FILES, "media-requirements.txt": MEDIA.replace(b"1.65.0", b"1.66.0")}, "3.12", "amd64")}
        self.assertEqual(len(others), 5)
        self.assertNotIn(base, others)
        for bad in ("3", "3.9", "2.7", "3.12.1", "py3.12", ""):
            with self.assertRaises(depcache.Refused, msg=bad):
                depcache.pip_key(FILES, bad, "amd64")

    def test_the_platforms_are_linux_wheels_for_the_arch_newest_glibc_first(self):
        tags = depcache.pip_platforms("arm64")
        self.assertEqual((tags[0], tags[-2], tags[-1]), ("manylinux_2_35_aarch64", "manylinux_2_17_aarch64", "manylinux2014_aarch64"))
        self.assertTrue(all(t.endswith("_x86_64") for t in depcache.pip_platforms("amd64")))

    def test_the_archive_holds_pinned_wheels_and_nothing_else(self):
        import hashlib
        wheel = b"PK\x03\x04 a wheel"
        allowed = {hashlib.sha256(wheel).hexdigest()}
        good = tar(("wheels", tarfile.DIRTYPE), ("wheels/anyio-4.16.0-py3-none-any.whl", wheel))
        self.assertEqual(depcache.scan_bytes(good, "pip", [ORG], allowed=allowed), {"files": 2, "unpacked_bytes": len(wheel)})
        refused = (tar(("wheels/anyio-4.16.0-py3-none-any.whl", b"another")),                 # no pinned hash
                   tar(("wheels/setup.py", wheel)), tar(("anyio-4.16.0-py3-none-any.whl", wheel)), tar(("other", tarfile.DIRTYPE)),
                   tar(("wheels/../x.whl", wheel)), tar(("wheels/a.whl", tarfile.SYMTYPE)), tar(("wheels/sub/a.whl", wheel)))
        for store in refused:
            with self.assertRaises(depcache.Refused):
                depcache.scan_bytes(store, "pip", [ORG], allowed=allowed)
        with self.assertRaises(depcache.Refused):
            depcache.scan_bytes(good, "pip", [ORG])


class StoredZstd(unittest.TestCase):
    """The kit's archive: a real zstd frame of raw blocks, which the standard
    library writes and reads (a sandbox has no zstd binary or module)."""

    def store(self, data: bytes) -> bytes:
        out = io.BytesIO()
        self.assertEqual(depcache.zstd_store(io.BytesIO(data), out), len(out.getvalue()))
        return out.getvalue()

    def test_it_round_trips_every_size(self):
        for size in (0, 1, depcache.ZSTD_BLOCK - 1, depcache.ZSTD_BLOCK, depcache.ZSTD_BLOCK + 1, 3 * depcache.ZSTD_BLOCK):
            data = os.urandom(size)
            frame = self.store(data)
            self.assertEqual(depcache.zstd_stored_reader(io.BytesIO(frame)).read(), data, size)

    def test_any_zstd_reads_it(self):
        import shutil
        import subprocess
        data = os.urandom(300_000)
        frame = self.store(data)
        try:
            from compression import zstd  # Python 3.14 and later
        except ImportError:
            zstd = None
        if zstd is not None:
            self.assertEqual(zstd.decompress(frame), data)
        if shutil.which("zstd"):
            self.assertEqual(subprocess.run(["zstd", "-q", "-dc"], input=frame, capture_output=True, check=True).stdout, data)
        if zstd is None and not shutil.which("zstd"):
            self.skipTest("no zstd here to read it with")

    def test_a_compressed_truncated_or_second_frame_is_refused(self):
        frame = self.store(b"x" * 1000)
        compressed = bytearray(frame)
        compressed[6] |= 0b100                           # the first block's type: compressed
        for bad in (b"PK\x03\x04", frame[:-1], frame[:5], frame + frame, bytes(compressed),
                    frame[:4] + bytes([frame[4] | 1]) + frame[5:]):    # a dictionary
            with self.assertRaises(depcache.Refused):
                depcache.zstd_stored_reader(io.BytesIO(bad)).read()

    def test_a_packed_store_is_a_tar_of_its_folder(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "wheels"))
            for name, data in (("b.whl", b"bb"), ("a.whl", b"a")):
                with open(os.path.join(root, "wheels", name), "wb") as handle:
                    handle.write(data)
            first, second = io.BytesIO(), io.BytesIO()
            depcache.pack_stored(root, "wheels", first)
            depcache.pack_stored(root, "wheels", second)
            self.assertEqual(first.getvalue(), second.getvalue(), "the same bytes for the same files")
            first.seek(0)
            with tarfile.open(fileobj=depcache.zstd_stored_reader(first), mode="r|") as archive:
                self.assertEqual([(m.name, m.isdir()) for m in archive], [("wheels", True), ("wheels/a.whl", False), ("wheels/b.whl", False)])
            os.symlink("/etc/passwd", os.path.join(root, "wheels", "c.whl"))
            with self.assertRaises(depcache.Refused):
                depcache.pack_stored(root, "wheels", io.BytesIO())


class Schema(unittest.TestCase):
    BASE = "projects:\n  app:\n    status: paused\n    about: \"The company's web app.\"\n    visibility: private\n"

    def test_a_cache_entry_is_read_strictly(self):
        good = projects.parse(self.BASE + "    cache:\n      go: \".\"\n      pnpm: web\n")
        self.assertEqual(good.get("app").cache, (("go", "."), ("pnpm", "web")))
        self.assertEqual(projects.parse(self.BASE).get("app").cache, ())
        for bad in ("npm: \".\"", "go: ../x", "go: /abs", "go: \"a b\""):
            with self.assertRaises(projects.ProjectsError, msg=bad):
                projects.parse(self.BASE + f"    cache:\n      {bad}\n")


if __name__ == "__main__":
    unittest.main()
