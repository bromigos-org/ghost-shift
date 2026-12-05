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
            if data not in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE):
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            else:
                info.type = data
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
        store = tar(("./v10/files/ab/cdef", b"export default 1"), ("./v10/index/ab/cdef-react@" + "19.2.0.json", b'{"name":"react"}'))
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
