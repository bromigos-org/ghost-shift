"""cache.yml's steps for the engine's MCP kit (scripts/sandbox_cache.py,
ecosystem `pip`; docs/caches.md, "The MCP kit"): the prepare job reads the
kit's two files from its own checkout, never a target repository, and keys
them by Python and architecture; the build job's pip downloads only the
pinned wheels, from PyPI, for that target; and every file the build and scan
jobs run from the hand-over exists, so the steps run where the workflow
runs them."""

import io
import json
import os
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

COMMIT = "c" * 40
# The kit's requirements as scripts/mcp-requirements.txt has them (agents
# #1841): a stand-in here, so this test does not move with every bump.
KIT = b"anyio==4.16.0 \\\n    --hash=sha256:" + b"a" * 64 + b"\nexceptiongroup==1.3.2 ; python_full_version < '3.11' \\\n    --hash=sha256:" + b"c" * 64 + b"\n"


class Prepare(unittest.TestCase):
    def run_prepare(self, **env):
        temp = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", temp], check=False))
        base = {"ECOSYSTEM": "pip", "TARGET_REPO": "agents", "LOCK_DIR": "scripts", "CACHE_ARCH": "arm64", "CACHE_PYTHON": "3.12",
                "GITHUB_REPOSITORY": "example-org/agents", "GITHUB_REPOSITORY_OWNER": "example-org", "GITHUB_SHA": COMMIT,
                "RUNNER_TEMP": temp, "GITHUB_OUTPUT": "", "GH_TOKEN": ""}
        base.update(env)
        checkout = os.path.join(temp, "checkout")
        for name in sandbox_cache.CONTROL_FILES + ("scripts/mcp-pip.txt", "scripts/media-requirements.txt"):
            os.makedirs(os.path.dirname(os.path.join(checkout, name)), exist_ok=True)
            with open(os.path.join(ROOT, name), "rb") as source, open(os.path.join(checkout, name), "wb") as target:
                target.write(source.read())
        with open(os.path.join(checkout, "scripts", "mcp-requirements.txt"), "wb") as handle:
            handle.write(KIT)
        self.checkout = checkout
        cwd = os.getcwd()
        os.chdir(checkout)
        try:
            with mock.patch.dict(os.environ, base, clear=False), mock.patch("sys.stdout", new=io.StringIO()):
                code = sandbox_cache.prepare()
        finally:
            os.chdir(cwd)
        return code, os.path.join(temp, "cache-in.tar")

    def test_the_pinned_pip_is_one_wheel_by_its_hash(self):
        with open(os.path.join(ROOT, "scripts", "mcp-pip.txt"), "rb") as handle:
            pinned = depcache.pip_requirements(handle.read())
        self.assertEqual([(e["name"], e["marker"], len(e["hashes"])) for e in pinned], [("pip", "", 1)])

    def test_the_kit_is_this_checkouts_own_files_with_no_token(self):
        code, path = self.run_prepare()
        self.assertEqual(code, 0)
        with tarfile.open(path) as archive:
            names = sorted(archive.getnames())
            plan = json.loads(archive.extractfile("plan.json").read())
            files = {n: archive.extractfile(f"lock/{n}").read() for n in depcache.LOCK_FILES["pip"]}
        self.assertEqual(names, ["control/scripts/agentlib/depcache.py", "control/scripts/agentlib/sandboxsnap.py", "control/scripts/sandbox_cache.py", "lock/mcp-pip.txt",
                                 "lock/mcp-requirements.txt", "lock/media-requirements.txt", "plan.json"])
        self.assertEqual(files["mcp-requirements.txt"], KIT)
        with open(os.path.join(ROOT, "scripts", "mcp-pip.txt"), "rb") as handle:
            self.assertEqual(files["mcp-pip.txt"], handle.read())
        self.assertEqual({k: plan[k] for k in ("repo", "ecosystem", "dir", "arch", "commit", "toolchain", "python")},
                         {"repo": "agents", "ecosystem": "pip", "dir": "scripts", "arch": "arm64", "commit": COMMIT, "toolchain": "python3.12",
                          "python": "3.12"})
        self.assertEqual(plan["key"], depcache.pip_key(files, "3.12", "arm64"))

    def test_another_repository_folder_python_or_arch_is_refused(self):
        for env in ({"TARGET_REPO": "app"}, {"LOCK_DIR": "web"}, {"CACHE_PYTHON": "3.9"}, {"CACHE_ARCH": "x86"}, {"GITHUB_SHA": ""}):
            with mock.patch("sys.stdout", new=io.StringIO()):
                self.assertEqual(self.run_prepare(**env)[0], 1, env)


class Build(unittest.TestCase):
    def test_pip_downloads_the_pinned_binaries_for_the_target_from_pypi_alone(self):
        command = sandbox_cache.pip_download_command("/t/pip-26.3-py3-none-any.whl", "3.11", "arm64", "/t/selected.txt", "/t/wheels")
        self.assertEqual(command[:3], ["python3", "/t/pip-26.3-py3-none-any.whl/pip", "download"])
        for flag in ("--no-deps", "--only-binary=:all:", "--require-hashes", "--no-cache-dir", "--no-input"):
            self.assertIn(flag, command)
        pairs = dict(zip(command, command[1:]))
        self.assertEqual((pairs["--index-url"], pairs["--python-version"], pairs["--implementation"], pairs["--abi"], pairs["-r"], pairs["-d"]),
                         ("https://pypi.org/simple/", "3.11", "cp", "cp311", "/t/selected.txt", "/t/wheels"))
        platforms = [command[i + 1] for i, part in enumerate(command) if part == "--platform"]
        self.assertEqual(platforms, depcache.pip_platforms("arm64"))
        self.assertNotIn("--extra-index-url", command)
        self.assertNotIn("--find-links", command)

    def test_pips_own_wheel_is_pypis_by_the_pinned_hash(self):
        import hashlib
        wheel = b"PK\x03\x04 pip"
        pin = b"pip==26.3 --hash=sha256:" + hashlib.sha256(wheel).hexdigest().encode() + b"\n"

        def pypi(answer_url, data):
            about = {"urls": [{"filename": "pip-26.3.tar.gz", "url": "https://files.pythonhosted.org/p/pip-26.3.tar.gz", "digests": {"sha256": "0" * 64}},
                              {"filename": "pip-26.3-py3-none-any.whl", "url": answer_url, "digests": {"sha256": hashlib.sha256(wheel).hexdigest()}}]}
            return lambda url, limit: json.dumps(about).encode() if url.startswith("https://pypi.org/pypi/pip/26.3/json") else data
        with tempfile.TemporaryDirectory() as temp:
            with mock.patch.object(sandbox_cache, "_get", pypi("https://files.pythonhosted.org/packages/pip-26.3-py3-none-any.whl", wheel)):
                path = sandbox_cache._pip_wheel(pin, temp)
            self.assertEqual(os.path.basename(path), "pip-26.3-py3-none-any.whl")
            for url, data in (("https://evil.example/pip-26.3-py3-none-any.whl", wheel),
                              ("https://files.pythonhosted.org/packages/pip-26.3-py3-none-any.whl", b"another")):
                with mock.patch.object(sandbox_cache, "_get", pypi(url, data)), self.assertRaises(depcache.Refused, msg=url):
                    sandbox_cache._pip_wheel(pin, temp)

    def test_the_hand_over_carries_every_file_the_sandbox_steps_import(self):
        for name in sandbox_cache.CONTROL_FILES:
            self.assertTrue(os.path.isfile(os.path.join(ROOT, name)), name)
        # Run from the hand-over alone, as the build and scan jobs do.
        with tempfile.TemporaryDirectory() as temp:
            for name in sandbox_cache.CONTROL_FILES:
                os.makedirs(os.path.dirname(os.path.join(temp, name)), exist_ok=True)
                with open(os.path.join(ROOT, name), "rb") as source, open(os.path.join(temp, name), "wb") as target:
                    target.write(source.read())
            done = subprocess.run([sys.executable, "-I", os.path.join(temp, "scripts", "sandbox_cache.py")], cwd=temp, capture_output=True,
                                  text=True, timeout=60)
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("usage", done.stderr)


if __name__ == "__main__":
    unittest.main()
