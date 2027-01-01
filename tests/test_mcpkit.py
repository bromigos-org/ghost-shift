"""The interpreter our stdio MCP servers run under (scripts/agentlib/mcpkit.py;
docs/media.md, "The ghosts tool's protocol"): this one when it has the MCP SDK,
else the kit an image baked in (/opt/agent-mcp, or AGENT_MCP_KIT), else a venv
of the SDK's own made by scripts/ensure-mcp.sh, else none and why."""

import glob
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)

from agentlib import depcache, mcpkit

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")


class Interpreter(unittest.TestCase):
    def setUp(self):
        # No baked kit unless a test makes one (a lab runner has one at /opt/agent-mcp).
        patcher = mock.patch.dict(os.environ, {"AGENT_MCP_KIT": "/nowhere-baked"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_baked_kit_is_used_and_nothing_is_installed(self):
        with tempfile.TemporaryDirectory() as kit:
            os.makedirs(os.path.join(kit, "venv", "bin"))
            python = os.path.join(kit, "venv", "bin", "python")
            open(python, "w").close()
            checked = []

            def run(argv, **_kwargs):
                checked.append(argv[:2])
                return subprocess.CompletedProcess(argv, 0 if argv[0] == python else 1, b"", b"")
            with mock.patch.dict(os.environ, {"AGENT_MCP_KIT": kit}), \
                    mock.patch.object(importlib.metadata, "version", side_effect=importlib.metadata.PackageNotFoundError("mcp")):
                self.assertEqual(mcpkit.interpreter("/nowhere", SCRIPTS, run=run), (python, ""))
                self.assertEqual(checked, [[python, "-c"]])
                # A baked kit whose SDK is too old (its check fails): the pinned one is installed as before.
                installed = []

                def old(argv, **_kwargs):
                    installed.append(argv[0])
                    return subprocess.CompletedProcess(argv, 1, b"", b"too old")
                self.assertEqual(mcpkit.interpreter("/nowhere", SCRIPTS, run=old), ("", "too old"))
                self.assertEqual(installed, [python, "bash"])
        self.assertEqual(mcpkit.BAKED, "/opt/agent-mcp")

    def test_the_baked_check_runs_against_a_real_sdk(self):
        # The check itself, under this interpreter (CI's test venv has the SDK).
        if not mcpkit.has_sdk():
            self.skipTest("this interpreter has no MCP SDK")
        self.assertEqual(subprocess.run([sys.executable, "-c", mcpkit._CHECK], check=False).returncode, 0)

    def test_this_interpreter_when_it_has_the_sdk(self):
        with mock.patch.object(importlib.metadata, "version", return_value="2.3.0"):
            self.assertEqual(mcpkit.interpreter("/nowhere", SCRIPTS, run=self.fail), (sys.executable, ""))

    def test_an_older_sdk_or_none_installs_the_pinned_one(self):
        for version in ("1.28.1", "2.2.9", None):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as prefix:
                ran = []

                def run(argv, **_kwargs):
                    ran.append(argv)
                    os.makedirs(os.path.join(prefix, "venv", "bin"))
                    open(os.path.join(prefix, "venv", "bin", "python"), "w").close()
                    return subprocess.CompletedProcess(argv, 0, b"", b"")
                missing = importlib.metadata.PackageNotFoundError("mcp")
                with mock.patch.object(importlib.metadata, "version", **({"side_effect": missing} if version is None else {"return_value": version})):
                    self.assertEqual(mcpkit.interpreter(prefix, SCRIPTS, run=run), (os.path.join(prefix, "venv", "bin", "python"), ""))
                self.assertEqual(ran, [["bash", os.path.join(SCRIPTS, "ensure-mcp.sh"), prefix]])

    def test_a_failed_install_says_why(self):
        with mock.patch.object(importlib.metadata, "version", side_effect=importlib.metadata.PackageNotFoundError("mcp")):
            failed = mcpkit.interpreter("/nowhere", SCRIPTS, run=lambda argv, **_: subprocess.CompletedProcess(argv, 1, b"", b"pip: no network\n"))
            self.assertEqual(failed, ("", "pip: no network"))
            self.assertEqual(mcpkit.interpreter("/nowhere", "/no-scripts-here"), ("", "no scripts/ensure-mcp.sh"))

    def test_the_install_is_pinned_by_hash(self):
        with open(os.path.join(SCRIPTS, "mcp-requirements.txt"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("\nmcp==2.3.0 \\\n", text)
        pins = [line for line in text.splitlines() if line and not line.startswith((" ", "#"))]
        self.assertTrue(all("==" in line for line in pins), "every package at an exact version")
        with open(os.path.join(SCRIPTS, "ensure-mcp.sh"), encoding="utf-8") as handle:
            script = handle.read()
        self.assertIn("--require-hashes --only-binary=:all:", script)


def bundled_pip() -> str:
    """The pip wheel this machine's own Python bundles for ensurepip, or ''."""
    spec = importlib.util.find_spec("ensurepip")
    if spec is None or not spec.origin:
        return ""
    found = sorted(glob.glob(os.path.join(os.path.dirname(spec.origin), "_bundled", "pip-*-py3-none-any.whl")))
    return found[-1] if found else ""


def fake_pypi(wheel_name: str, data: bytes, served: bytes = b""):
    """PyPI's JSON for pip at the wheel's version and the wheel itself (or
    `served` in its place)."""
    version = wheel_name.split("-")[1]
    about = {"urls": [{"filename": wheel_name, "url": f"https://files.pythonhosted.org/packages/{wheel_name}",
                       "digests": {"sha256": hashlib.sha256(data).hexdigest()}}]}
    asked = []

    def get(url, limit):
        asked.append(url)
        if url == f"https://pypi.org/pypi/pip/{version}/json":
            return json.dumps(about).encode()
        return served or data
    return get, asked


class PipVenv(unittest.TestCase):
    """CI's test venv where python3 has no ensurepip (.github/workflows/ci.yml,
    on a private copy's own runner: the stock actions-runner image's Ubuntu
    python3 without python3-venv): `python3 -m agentlib.mcpkit venv <dir>`
    makes it with `--without-pip`, and pip's own wheel at mcp-pip.txt's pin,
    from PyPI by its hash, installs pip into it, as the MCP kit's venv is
    made (`without_pip`). No apt, no sudo."""

    def scripts_with_pin(self, wheel_name: str, data: bytes) -> str:
        scripts = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, scripts, True)
        version = wheel_name.split("-")[1]
        with open(os.path.join(scripts, "mcp-pip.txt"), "w", encoding="utf-8") as handle:
            handle.write(f"# pip\npip=={version} \\\n    --hash=sha256:{hashlib.sha256(data).hexdigest()}\n")
        return scripts

    def test_the_venv_is_made_without_pip_and_pip_comes_from_its_pinned_wheel(self):
        wheel = b"PK\x03\x04 pip"
        scripts = self.scripts_with_pin("pip-26.3-py3-none-any.whl", wheel)
        get, asked = fake_pypi("pip-26.3-py3-none-any.whl", wheel)
        ran, seen = [], {}

        def run(argv, **kwargs):
            ran.append(argv)
            seen.update(kwargs["env"])
            if "--find-links" in argv:
                found = argv[argv.index("--find-links") + 1]
                self.assertEqual(os.listdir(found), ["pip-26.3-py3-none-any.whl"], "the checked wheel alone")
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        with tempfile.TemporaryDirectory() as temp:
            venv = os.path.join(temp, "test-venv")
            with mock.patch.dict(os.environ, {"PIP_INDEX_URL": "https://elsewhere.example/simple"}):
                self.assertEqual(mcpkit.pip_venv(venv, scripts, run=run, get=get), "")
        self.assertEqual(asked, ["https://pypi.org/pypi/pip/26.3/json", "https://files.pythonhosted.org/packages/pip-26.3-py3-none-any.whl"])
        self.assertEqual(len(ran), 3)
        self.assertEqual(ran[0][1:], ["-m", "venv", "--without-pip", "--clear", venv])
        python = os.path.join(venv, "bin", "python")
        self.assertEqual(ran[1][0], python)
        self.assertTrue(ran[1][1].endswith(os.path.join("pip-26.3-py3-none-any.whl", "pip")), "pip run from its own wheel")
        for flag in ("--no-index", "--require-hashes", "--only-binary=:all:"):
            self.assertIn(flag, ran[1])
        self.assertEqual(ran[1][-2:], ["-r", os.path.join(scripts, "mcp-pip.txt")])
        self.assertEqual(ran[2], [python, "-m", "pip", "--version"])
        self.assertNotIn("PIP_INDEX_URL", seen)
        self.assertEqual(seen["PIP_CONFIG_FILE"], os.devnull)
        self.assertEqual(ran[:2], mcpkit.without_pip(venv, ran[1][1][:-len(os.sep + "pip")], ran[1][ran[1].index("--find-links") + 1],
                                                    os.path.join(scripts, "mcp-pip.txt")), "the kit's own way")

    def test_a_wheel_that_is_not_the_pinned_one_runs_nothing(self):
        wheel = b"PK\x03\x04 pip"
        scripts = self.scripts_with_pin("pip-26.3-py3-none-any.whl", wheel)
        get, _asked = fake_pypi("pip-26.3-py3-none-any.whl", wheel, served=b"PK\x03\x04 another")
        with tempfile.TemporaryDirectory() as temp:
            why = mcpkit.pip_venv(os.path.join(temp, "v"), scripts, run=self.fail, get=get)
        self.assertEqual(why, "no pip wheel: pip's wheel does not match mcp-pip.txt's hash")

        def offline(url, limit):
            raise OSError("no network")
        self.assertEqual(mcpkit.pip_venv("/nowhere", scripts, run=self.fail, get=offline), "no pip wheel: no network")
        self.assertEqual(mcpkit.pip_venv("/nowhere", "/no-scripts-here", run=self.fail), "no mcp-pip.txt")

    def test_a_failed_step_says_why_and_leaves_no_half_venv(self):
        wheel = b"PK\x03\x04 pip"
        scripts = self.scripts_with_pin("pip-26.3-py3-none-any.whl", wheel)
        get, _asked = fake_pypi("pip-26.3-py3-none-any.whl", wheel)
        with tempfile.TemporaryDirectory() as temp:
            venv = os.path.join(temp, "v")

            def run(argv, **_kwargs):
                os.makedirs(venv, exist_ok=True)
                return subprocess.CompletedProcess(argv, 0 if "--without-pip" in argv else 1, b"", b"ERROR: Hashes are required\n")
            self.assertEqual(mcpkit.pip_venv(venv, scripts, run=run, get=get), "ERROR: Hashes are required")
            self.assertFalse(os.path.exists(venv))

    def test_the_command_ci_runs(self):
        with mock.patch.object(mcpkit, "pip_venv", return_value="") as made, mock.patch("sys.stdout"):
            self.assertEqual(mcpkit.main(["venv", "test-venv"]), 0)
        self.assertEqual(made.call_args[0], (os.path.abspath("test-venv"), SCRIPTS))
        with mock.patch.object(mcpkit, "pip_venv", return_value="no pip wheel: no network"), mock.patch("sys.stderr") as said:
            self.assertEqual(mcpkit.main(["venv", "test-venv"]), 1)
        self.assertIn("no pip wheel: no network", "".join(call.args[0] for call in said.write.call_args_list))
        with mock.patch("sys.stderr"):
            self.assertEqual(mcpkit.main(["venv"]), 2)

    def test_the_engines_own_pin_is_one_pip_wheel_by_its_hash(self):
        with open(os.path.join(SCRIPTS, "mcp-pip.txt"), "rb") as handle:
            pins = depcache.pip_requirements(handle.read())
        self.assertEqual([pin["name"] for pin in pins], ["pip"])
        self.assertTrue(pins[0]["hashes"])

    @unittest.skipUnless(bundled_pip(), "this Python bundles no pip wheel to stand in for PyPI's")
    def test_a_real_venv_without_ensurepip_gets_a_working_pip(self):
        """For real, with this Python's own bundled pip wheel served as PyPI's:
        the venv is made with no ensurepip, and its pip runs."""
        path = bundled_pip()
        with open(path, "rb") as handle:
            wheel = handle.read()
        name = os.path.basename(path)
        scripts = self.scripts_with_pin(name, wheel)
        get, _asked = fake_pypi(name, wheel)
        with tempfile.TemporaryDirectory() as temp:
            venv = os.path.join(temp, "test-venv")
            self.assertEqual(mcpkit.pip_venv(venv, scripts, get=get), "")
            done = subprocess.run([os.path.join(venv, "bin", "python"), "-m", "pip", "--version"], capture_output=True, text=True, timeout=120,
                                  check=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(f"pip {name.split('-')[1]} from {venv}", done.stdout.replace(os.path.realpath(venv), venv))


if __name__ == "__main__":
    unittest.main()
