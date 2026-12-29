"""agentlib/nodepm.py: the package manager a Node project pins,
provided on the tests job's PATH and checked, and its frozen install.

northwind-admin#500 (ticket 1971), 2026-12-04 to 12-07: the tests job's checks
(`pnpm install --frozen-lockfile && pnpm exec vitest ...`) exited 127,
`pnpm: command not found`, and the ticket sat in the infrastructure hold."""

import hashlib
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import nodepm  # noqa: E402

BASE_PATH = "/usr/bin:/bin"


def fake_tarball(name="pnpm", version="11.5.3", bins=None) -> bytes:
    """An npm tarball whose commands are sh scripts: `--version` prints the
    version, `install` writes its arguments to $HOME/installed."""
    bins = bins if bins is not None else {name: f"bin/{name}.mjs"}
    script = (f'case "$1" in --version) echo {version};; install) echo "$*" > "$HOME/installed"; echo installed;; '
              f'*) echo "{name} $*";; esac\n').encode()
    files = {"package/package.json": json.dumps({"name": name, "version": version, "bin": bins}).encode()}
    for target in set(bins.values()):
        if ".." not in target:
            files[f"package/{target}"] = script
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for path, data in files.items():
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(data), 0o644
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


def fake_toolkit(folder: str, tarball: bytes | None, fail: str = "") -> str:
    """A folder with an `npm` whose `pack` leaves `tarball` (or fails with
    `fail`) and a `node` that runs its script with sh: no network, no real
    Node. Its path, for the front of PATH."""
    bin_dir = os.path.join(folder, "fakebin")
    os.makedirs(bin_dir, exist_ok=True)
    source = os.path.join(folder, "pnpm.tgz")
    if tarball is not None:
        with open(source, "wb") as handle:
            handle.write(tarball)
    npm = ("#!/bin/sh\n"
           'echo "$@" >> "' + os.path.join(folder, "npm-calls") + '"\n'
           + (f'echo "npm error {fail}" >&2; exit 1\n' if fail else "")
           + 'dest=""; while [ $# -gt 0 ]; do [ "$1" = --pack-destination ] && dest="$2"; shift; done\n'
           f'cp "{source}" "$dest/pnpm-11.5.3.tgz"; echo "[]"\n')
    for command, body in (("npm", npm), ("node", '#!/bin/sh\nexec /bin/sh "$@"\n')):
        path = os.path.join(bin_dir, command)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(body)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return bin_dir


def write(folder: str, name: str, text: str) -> None:
    with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
        handle.write(text)


class PinTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def package(self, **fields):
        write(self.dir, "package.json", json.dumps({"name": "app", **fields}))

    def test_package_manager_is_the_pin(self):
        self.package(packageManager="pnpm@11.5.3")
        self.assertEqual(nodepm.pin(self.dir), nodepm.Pin("pnpm", "11.5.3", "", "", "packageManager"))
        digest = "a" * 128
        self.package(packageManager=f"pnpm@11.5.3+sha512.{digest}")
        self.assertEqual(nodepm.pin(self.dir), nodepm.Pin("pnpm", "11.5.3", "sha512", digest, "packageManager"))

    def test_yarn_and_npm_and_dev_engines(self):
        self.package(packageManager="yarn@4.9.2")
        self.assertEqual((nodepm.pin(self.dir).package, nodepm.pin(self.dir).spec), ("@yarnpkg/cli-dist", "@yarnpkg/cli-dist@4.9.2"))
        self.package(packageManager="yarn@1.22.22")
        self.assertEqual(nodepm.pin(self.dir).spec, "yarn@1.22.22")
        self.package(packageManager="npm@11.6.0")
        self.assertEqual(nodepm.pin(self.dir).spec, "npm@11.6.0")
        self.package(devEngines={"packageManager": {"name": "pnpm", "version": "11.5.3"}})
        self.assertEqual(nodepm.pin(self.dir), nodepm.Pin("pnpm", "11.5.3", "", "", "devEngines"))

    def test_a_pnpm_lock_with_no_pin_keeps_the_jobs_pnpm(self):
        """northwind-admin's package.json pins nothing; its pnpm-lock.yaml gets
        the pnpm the tests job installed before (11.5.3, what its CI uses)."""
        self.package()
        self.assertIsNone(nodepm.pin(self.dir))
        write(self.dir, "pnpm-lock.yaml", "lockfileVersion: '9.0'\n")
        self.assertEqual(nodepm.pin(self.dir), nodepm.Pin("pnpm", nodepm.DEFAULT_PNPM, "", "", "default"))
        self.assertEqual(nodepm.DEFAULT_PNPM, "11.5.3")

    def test_what_is_not_an_exact_pin_of_a_known_manager_is_not_one(self):
        for value in ("pnpm@^11.5.0", "pnpm@latest", "bun@1.2.0", "pnpm@11.5.3; rm -rf /", "pnpm@11.5.3+md5.abc", 11, None, "pnpm@11.5.3\n"):
            with self.subTest(value=value):
                self.package(packageManager=value)
                self.assertIsNone(nodepm.pin(self.dir))
        self.package(devEngines={"packageManager": {"name": "pnpm", "version": ">=11"}})
        self.assertIsNone(nodepm.pin(self.dir))
        write(self.dir, "package.json", "not json")
        self.assertIsNone(nodepm.pin(self.dir))

    def test_no_package_json_and_no_lock_is_no_node_project(self):
        self.assertIsNone(nodepm.pin(self.dir))


class NeededTest(unittest.TestCase):
    def test_only_commands_that_run_the_javascript_tooling(self):
        for line in ("pnpm install --frozen-lockfile && pnpm exec vitest run", "cd web && npm test", "npx playwright test", "yarn test",
                     "node --test", "./node_modules/.bin/vitest run", "make && pnpx tsc"):
            with self.subTest(line=line):
                self.assertTrue(nodepm.needed([line]))
        for line in ("python3 -m unittest discover -s tests", "go test ./...", "make pnpm-check", "cat docs/npm.md", "", None):
            with self.subTest(line=line):
                self.assertFalse(nodepm.needed([line]))
        self.assertTrue(nodepm.needed(["go test ./...", "pnpm exec vitest run"]))


class ProvideTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.tools = os.path.join(self.dir, "tools")
        self.home = os.path.join(self.dir, "home")
        os.makedirs(self.home)
        self.pin = nodepm.Pin("pnpm", "11.5.3", "", "", "packageManager")

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, fakebin: str) -> dict:
        return {"PATH": f"{fakebin}:{BASE_PATH}", "HOME": self.home, "LANG": "C.UTF-8"}

    def test_the_pinned_manager_is_on_path_and_says_its_version(self):
        env = self.env(fake_toolkit(self.dir, fake_tarball(bins={"pnpm": "bin/pnpm.mjs", "pnpx": "bin/pnpx.mjs"})))
        folder = nodepm.provide(self.pin, self.tools, env)
        self.assertEqual(sorted(os.listdir(folder)), ["pnpm", "pnpx"])
        with open(os.path.join(self.dir, "npm-calls"), encoding="utf-8") as handle:
            self.assertIn("pack pnpm@11.5.3 --json --pack-destination", handle.read())
        on_path = dict(env, PATH=folder + os.pathsep + env["PATH"])
        self.assertEqual(nodepm.check(self.pin, on_path, self.dir), "")
        self.assertNotEqual(nodepm.check(self.pin, env, self.dir), "", "not on PATH: whatever else answers does not pass")

    def test_the_pins_own_hash_is_checked(self):
        data = fake_tarball()
        env = self.env(fake_toolkit(self.dir, data))
        good = nodepm.Pin("pnpm", "11.5.3", "sha512", hashlib.sha512(data).hexdigest(), "packageManager")
        self.assertTrue(os.path.isdir(nodepm.provide(good, self.tools, env)))
        bad = nodepm.Pin("pnpm", "11.5.3", "sha512", "0" * 128, "packageManager")
        with self.assertRaisesRegex(nodepm.Unavailable, "does not match the sha512"):
            nodepm.provide(bad, self.tools, env)

    def test_what_cannot_be_provided_is_unavailable(self):
        with self.assertRaisesRegex(nodepm.Unavailable, "npm pack pnpm@11.5.3 exited 1: npm error network"):
            nodepm.provide(self.pin, self.tools, self.env(fake_toolkit(os.path.join(self.dir, "a"), None, fail="network")))
        with self.assertRaisesRegex(nodepm.Unavailable, "another version"):
            nodepm.provide(self.pin, self.tools, self.env(fake_toolkit(os.path.join(self.dir, "b"), fake_tarball(version="11.25.0"))))
        with self.assertRaisesRegex(nodepm.Unavailable, "declares no `pnpm` command"):
            nodepm.provide(self.pin, self.tools, self.env(fake_toolkit(os.path.join(self.dir, "c"), fake_tarball(bins={"other": "bin/x.mjs"}))))
        with self.assertRaisesRegex(nodepm.Unavailable, "no node and npm"):
            nodepm.provide(self.pin, self.tools, {"PATH": os.path.join(self.dir, "empty"), "HOME": self.home})

    def test_a_bin_outside_the_package_is_not_linked(self):
        env = self.env(fake_toolkit(self.dir, fake_tarball(bins={"pnpm": "bin/pnpm.mjs", "evil": "../../outside.sh", "Bad Name": "bin/pnpm.mjs"})))
        self.assertEqual(os.listdir(nodepm.provide(self.pin, self.tools, env)), ["pnpm"])

    def test_a_wrong_version_on_path_does_not_pass(self):
        env = self.env(fake_toolkit(self.dir, fake_tarball()))
        folder = nodepm.provide(self.pin, self.tools, env)
        said = nodepm.check(nodepm.Pin("pnpm", "11.6.0", "", "", "packageManager"), dict(env, PATH=folder + os.pathsep + env["PATH"]), self.dir)
        self.assertIn("printed '11.5.3', not 11.6.0", said)


class InstallCommandTest(unittest.TestCase):
    def test_each_managers_frozen_install_for_its_own_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            pnpm = nodepm.Pin("pnpm", "11.5.3", "", "", "default")
            self.assertEqual(nodepm.install_command(pnpm, folder), "", "no lock file: nothing to install")
            for name, version, lock, expected in (("pnpm", "11.5.3", "pnpm-lock.yaml", "pnpm install --frozen-lockfile"),
                                                  ("yarn", "4.9.2", "yarn.lock", "yarn install --immutable"),
                                                  ("yarn", "1.22.22", "yarn.lock", "yarn install --frozen-lockfile"),
                                                  ("npm", "11.6.0", "package-lock.json", "npm ci")):
                with self.subTest(name=name, version=version):
                    write(folder, lock, "")
                    self.assertEqual(nodepm.install_command(nodepm.Pin(name, version, "", "", "packageManager"), folder), expected)


if __name__ == "__main__":
    unittest.main()
