"""The MCP kit from the business's sandbox cache (docs/caches.md, "The MCP
kit in a run"): the ledgers job looks its archives up at the broker
(scripts/kit_lookup.py), the prepare job announces them, and the model's job
(scripts/ensure-mcp.sh, agentlib/mcpkit.py `from_cache`) fetches the one for
its own machine from the cache front, uses it only if its SHA-256 is the
announced one, and installs the SDK from it with no apt and no PyPI.
Anything less falls back to PyPI, never to an archive nobody announced.

The kit's key and archive format are agentlib/depcache.py's `pip` ecosystem
(control#1857). Until this engine has it, the tests that need a real key or
archive are skipped and the rest hold that nothing is looked up or fetched.
"""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

import shutil
import stat

import fake_github  # noqa: F401  (puts scripts/ on the path)

import kit_lookup  # noqa: E402
from agentlib import brokerclient, config, depcache, mcpkit  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
FRONT = "http://sandbox-cache-front.sandbox-cache-example.svc.cluster.local:8080"
BUILT = mcpkit.kit_built()
NEEDS_KIT = unittest.skipUnless(BUILT, "this engine builds no MCP kit yet (control#1857, cache.yml's pip ecosystem)")


def kit_files() -> dict:
    files = {}
    for name in depcache.LOCK_FILES["pip"]:
        with open(os.path.join(SCRIPTS, name), "rb") as handle:
            files[name] = handle.read()
    return files


def business_cfg(**changes):
    import dataclasses
    with open(os.path.join(ROOT, "business.yml"), encoding="utf-8") as handle:
        cfg = config.parse(handle.read(), need_timezone=False)
    return dataclasses.replace(cfg, **{"cache_front": FRONT, "accounts_source": "broker", **changes})


def broker_environ(cfg) -> dict:
    return {"AGENT_BROKER_URL": "http://agent-broker.example:8080", "GITHUB_REPOSITORY": f"{cfg.org}/{cfg.control_repo}"}


def this_machine() -> tuple:
    import platform
    return mcpkit.MACHINES.get(platform.machine().lower(), "amd64"), f"{sys.version_info[0]}.{sys.version_info[1]}"


def archive(wheels: dict) -> bytes:
    """A kit archive as cache.yml packs it: wheels/ in a stored zstd frame."""
    with tempfile.TemporaryDirectory() as root:
        os.makedirs(os.path.join(root, "wheels"))
        for name, data in wheels.items():
            with open(os.path.join(root, "wheels", name), "wb") as handle:
                handle.write(data)
        out = io.BytesIO()
        depcache.pack_stored(root, "wheels", out)
        return out.getvalue()


@NEEDS_KIT
class Announced(unittest.TestCase):
    def announcement(self, **changes) -> str:
        arch, python = this_machine()
        entry = {"arch": arch, "python": python, "key": depcache.pip_key(kit_files(), python, arch), "sha256": "e" * 64}
        data = {"repo": "agents", "front": FRONT, "found": [entry]}
        data.update(changes)
        return json.dumps(data)

    def test_the_archive_is_named_by_this_runs_own_key(self):
        arch, python = this_machine()
        key = depcache.pip_key(kit_files(), python, arch)
        url, sha = mcpkit.announced(self.announcement(), arch, python, kit_files())
        self.assertEqual((url, sha), (f"{FRONT}/agents/pip/{arch}/{key}/{'e' * 64}.tar.zst", "e" * 64))
        # Another Python, another arch or other files: not this archive.
        other = "3.10" if python != "3.10" else "3.11"
        self.assertEqual(mcpkit.announced(self.announcement(), arch, other, kit_files())[0], "")
        self.assertEqual(mcpkit.announced(self.announcement(), "arm64" if arch == "amd64" else "amd64", python, kit_files())[0], "")
        changed = {**kit_files(), "mcp-pip.txt": kit_files()["mcp-pip.txt"] + b"\n# bumped\n"}
        self.assertEqual(mcpkit.announced(self.announcement(), arch, python, changed)[0], "")

    def test_an_announcement_that_is_not_one_names_nothing(self):
        arch, python = this_machine()
        for bad in ("", "[]", "{", json.dumps({"repo": "agents", "found": []}), self.announcement(front="https://evil.example"),
                    self.announcement(front=FRONT + "/x"), self.announcement(repo=".."), self.announcement(repo="a/b"),
                    self.announcement(extra=1)):
            self.assertEqual(mcpkit.announced(bad, arch, python, kit_files())[0], "", bad)
        data = json.loads(self.announcement())
        data["found"][0]["sha256"] = "E" * 64
        self.assertEqual(mcpkit.announced(json.dumps(data), arch, python, kit_files())[0], "")


@NEEDS_KIT
class FromCache(unittest.TestCase):
    def setUp(self):
        self.prefix = tempfile.mkdtemp()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", self.prefix], check=False))
        pip = depcache.pip_requirements(kit_files()["mcp-pip.txt"])[0]
        self.body = archive({f"pip-{pip['version']}-py3-none-any.whl": b"PK pip", "anyio-4.16.0-py3-none-any.whl": b"PK anyio"})
        arch, python = this_machine()
        self.environ = {mcpkit.KIT_ENV: json.dumps({"repo": "agents", "front": FRONT, "found": [
            {"arch": arch, "python": python, "key": depcache.pip_key(kit_files(), python, arch), "sha256": hashlib.sha256(self.body).hexdigest()}]})}
        self.ran = []
        self.fetched = []

    def fetch(self, body=None):
        def fetch(url, path):
            self.fetched.append(url)
            data = self.body if body is None else body
            with open(path, "wb") as handle:
                handle.write(data)
            return hashlib.sha256(data).hexdigest()
        return fetch

    def run_(self, code=0):
        def run(argv, **kwargs):
            self.ran.append((argv, kwargs.get("env") or {}))
            return subprocess.CompletedProcess(argv, code, b"", b"no matching distribution" if code else b"")
        return run

    def test_the_announced_archive_installs_with_no_index_and_no_apt(self):
        python, why = mcpkit.from_cache(self.prefix, SCRIPTS, run=self.run_(), fetch=self.fetch(), environ=self.environ)
        self.assertEqual((python, why), (os.path.join(self.prefix, "venv", "bin", "python"), ""))
        self.assertEqual(len(self.fetched), 1)
        self.assertTrue(self.fetched[0].startswith(f"{FRONT}/agents/pip/"))
        venv, install, check = (argv for argv, _env in self.ran)
        self.assertEqual(venv[1:4], ["-m", "venv", "--without-pip"])
        self.assertRegex(install[1], r"/kit/wheels/pip-[0-9.]+-py3-none-any\.whl/pip$")
        for flag in ("--no-index", "--require-hashes", "--only-binary=:all:"):
            self.assertIn(flag, install)
        self.assertEqual(install[install.index("-r") + 1], os.path.join(SCRIPTS, "mcp-requirements.txt"))
        self.assertNotIn("--index-url", install)
        self.assertEqual(check[1], "-c")
        self.assertFalse(any("apt" in " ".join(argv) for argv, _env in self.ran))
        self.assertTrue(all(env.get("PIP_CONFIG_FILE") == os.devnull for _argv, env in self.ran))

    def test_an_archive_that_is_not_the_announced_one_is_never_used(self):
        python, why = mcpkit.from_cache(self.prefix, SCRIPTS, run=self.run_(), fetch=self.fetch(body=self.body + b"x"), environ=self.environ)
        self.assertEqual((python, why), ("", "the archive is not the one announced"))
        self.assertEqual(self.ran, [], "nothing of it runs")

    def test_no_announcement_or_no_archive_for_this_machine_fetches_nothing(self):
        for environ in ({}, {mcpkit.KIT_ENV: json.dumps({"repo": "agents", "front": FRONT, "found": []})}):
            python, why = mcpkit.from_cache(self.prefix, SCRIPTS, run=self.run_(), fetch=self.fetch(), environ=environ)
            self.assertEqual(python, "")
            self.assertTrue(why)
        self.assertEqual((self.fetched, self.ran), ([], []))

    def test_a_front_that_does_not_answer_or_a_failed_install_says_why(self):
        def down(url, path):
            raise OSError("refused")
        self.assertEqual(mcpkit.from_cache(self.prefix, SCRIPTS, run=self.run_(), fetch=down, environ=self.environ)[1],
                         "the cache front did not serve it (OSError)")
        python, why = mcpkit.from_cache(self.prefix, SCRIPTS, run=self.run_(code=1), fetch=self.fetch(), environ=self.environ)
        self.assertEqual((python, why), ("", "no matching distribution"))

    def test_a_compressed_or_foreign_archive_does_not_unpack(self):
        plain = io.BytesIO()
        with tarfile.open(fileobj=plain, mode="w") as tar:
            info = tarfile.TarInfo("wheels/pip-26.3-py3-none-any.whl")
            tar.addfile(info, io.BytesIO(b""))
        body = plain.getvalue()
        environ = json.loads(self.environ[mcpkit.KIT_ENV])
        environ["found"][0]["sha256"] = hashlib.sha256(body).hexdigest()
        python, why = mcpkit.from_cache(self.prefix, SCRIPTS, run=self.run_(), fetch=self.fetch(body=body),
                                        environ={mcpkit.KIT_ENV: json.dumps(environ)})
        self.assertEqual(python, "")
        self.assertIn("does not unpack", why)

    def test_a_failed_install_leaves_no_half_venv_for_pypi(self):
        def run(argv, **kwargs):
            if "venv" in argv:
                os.makedirs(os.path.join(self.prefix, "venv", "bin"), exist_ok=True)
                return subprocess.CompletedProcess(argv, 0, b"", b"")
            return subprocess.CompletedProcess(argv, 1, b"", b"no matching distribution")
        self.assertEqual(mcpkit.from_cache(self.prefix, SCRIPTS, run=run, fetch=self.fetch(), environ=self.environ)[0], "")
        self.assertFalse(os.path.exists(os.path.join(self.prefix, "venv")))
        self.assertFalse(os.path.exists(os.path.join(self.prefix, "kit")))


class Interpreter(unittest.TestCase):
    """mcpkit.interpreter runs ensure-mcp.sh, which tries the cache first;
    its `mcp:` lines reach the run's log."""

    def test_ensure_mcp_says_where_the_sdk_came_from(self):
        prefix = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, prefix, True)
        ran = []

        def run(argv, **kwargs):
            ran.append(argv)
            os.makedirs(os.path.join(prefix, "venv", "bin"), exist_ok=True)
            open(os.path.join(prefix, "venv", "bin", "python"), "w").close()
            return subprocess.CompletedProcess(argv, 0, b"mcp: the SDK came from the sandbox cache (no apt, no PyPI)\nnoise\n", b"")
        with mock.patch.object(mcpkit, "has_sdk", return_value=False), mock.patch.object(mcpkit, "baked", return_value=""), \
                mock.patch("sys.stdout", new=io.StringIO()) as said:
            self.assertEqual(mcpkit.interpreter(prefix, SCRIPTS, run=run), (os.path.join(prefix, "venv", "bin", "python"), ""))
        self.assertEqual(ran, [["bash", os.path.join(SCRIPTS, "ensure-mcp.sh"), prefix]])
        self.assertEqual(said.getvalue(), "mcp: the SDK came from the sandbox cache (no apt, no PyPI)\n")

    def test_the_command_says_why_not_and_fails_so_pypi_follows(self):
        with mock.patch.object(mcpkit, "from_cache", return_value=("", "no archive for amd64 and Python 3.12 is kept yet")), \
                mock.patch("sys.stdout", new=io.StringIO()) as said:
            self.assertEqual(mcpkit.main(["from-cache", "/tmp/kit"]), 1)
        self.assertEqual(said.getvalue(), "mcp: not from the sandbox cache (no archive for amd64 and Python 3.12 is kept yet); installing it from PyPI\n")
        with mock.patch.object(mcpkit, "from_cache", return_value=("/tmp/kit/venv/bin/python", "")) as called, \
                mock.patch("sys.stdout", new=io.StringIO()) as said:
            self.assertEqual(mcpkit.main(["from-cache", "/tmp/kit"]), 0)
        self.assertEqual(called.call_args[0], ("/tmp/kit", SCRIPTS))
        self.assertIn("from the sandbox cache (no apt, no PyPI)", said.getvalue())
        with mock.patch("sys.stderr", new=io.StringIO()):
            self.assertEqual(mcpkit.main(["from-cache"]), 2)


class EnsureMcp(unittest.TestCase):
    """scripts/ensure-mcp.sh, run for real with a stand-in `python3` and
    `sudo` that only say what they were asked: the cache first when a kit was
    announced (even an empty announcement, so the log says why not), PyPI
    only after it failed, and no cache step at all outside a ghost's run (the
    desk)."""

    def run_script(self, environ: dict, cache_ok: bool) -> tuple:
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        bin_dir, log = os.path.join(root, "bin"), os.path.join(root, "log")
        os.makedirs(bin_dir)
        for name, body in (("python3", f"""#!/bin/sh
echo "python3 $*" >> {log}
case "$*" in
  "-m agentlib.mcpkit from-cache "*) echo "mcp: cache said {'yes' if cache_ok else 'no'}; cwd $(pwd)"; exit {0 if cache_ok else 1} ;;
  "-c import ensurepip") exit 0 ;;
  "-m venv "*) exit 7 ;;
esac
exit 0
"""), ("sudo", f"#!/bin/sh\necho \"sudo $*\" >> {log}\nexit 0\n"), ("apt-get", f"#!/bin/sh\necho \"apt-get $*\" >> {log}\nexit 0\n")):
            path = os.path.join(bin_dir, name)
            with open(path, "w") as handle:
                handle.write(body)
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": root, **environ}
        done = subprocess.run(["bash", os.path.join(SCRIPTS, "ensure-mcp.sh"), os.path.join(root, "kit")], capture_output=True, text=True, env=env,
                              timeout=60, check=False)
        with open(log) as handle:
            return done, [line.strip() for line in handle]

    def test_the_cache_first_and_pypi_only_after_it(self):
        done, calls = self.run_script({mcpkit.KIT_ENV: '{"repo":"agents"}'}, cache_ok=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(calls), 1)
        self.assertRegex(calls[0], r"^python3 -m agentlib\.mcpkit from-cache /.+/kit$")
        self.assertIn(f"cwd {SCRIPTS}", done.stdout)
        done, calls = self.run_script({mcpkit.KIT_ENV: ""}, cache_ok=False)
        self.assertEqual(done.returncode, 7, "it went on to PyPI's venv")
        self.assertTrue(calls[0].startswith("python3 -m agentlib.mcpkit from-cache"))
        self.assertIn("python3 -c import ensurepip", calls)
        self.assertTrue(calls[-1].startswith("python3 -m venv "))

    def test_no_announcement_at_all_is_no_cache_step(self):
        done, calls = self.run_script({}, cache_ok=True)
        self.assertEqual(done.returncode, 7)
        self.assertFalse(any("agentlib.mcpkit" in call for call in calls))


class NotBuilt(unittest.TestCase):
    """An engine whose depcache has no `pip` ecosystem yet (before
    control#1857): nothing is looked up or fetched, and the SDK comes from
    PyPI."""

    def test_nothing_is_fetched_or_looked_up(self):
        prefix = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, prefix, True)
        fetched = []
        announcement = json.dumps({"repo": "agents", "front": FRONT, "found": [{"arch": "amd64", "key": "0" * 64, "sha256": "e" * 64}]})
        with mock.patch.object(mcpkit, "kit_built", return_value=False):
            self.assertEqual(mcpkit.from_cache(prefix, SCRIPTS, fetch=lambda url, path: fetched.append(url), environ={mcpkit.KIT_ENV: announcement}),
                             ("", mcpkit.NOT_BUILT))
            cfg = business_cfg()
            with mock.patch.object(brokerclient, "identity_token") as minted, self.assertRaises(kit_lookup.NotDone) as said:
                kit_lookup.announce(broker_environ(cfg), cfg, answer=lambda request, max_bytes, timeout: (200, {"found": []}))
        self.assertEqual(str(said.exception), mcpkit.NOT_BUILT)
        self.assertEqual((fetched, minted.call_count), ([], 0))

    def test_the_real_depcache_says_whether_it_builds_the_kit(self):
        self.assertEqual(mcpkit.kit_built(), "pip" in depcache.LOCK_FILES and hasattr(depcache, "pip_key"))


class Lookup(unittest.TestCase):
    def cfg(self, **changes):
        return business_cfg(**changes)

    def environ(self, cfg):
        return broker_environ(cfg)

    @NEEDS_KIT
    def test_every_arch_and_python_is_asked_once_and_the_kept_ones_announced(self):
        cfg = self.cfg()
        asked = []
        wanted = kit_lookup.entries(kit_files())
        self.assertEqual(len(wanted), len(depcache.ARCHES) * len(depcache.PIP_PYTHONS))
        self.assertLessEqual(len(wanted), 16, "the broker's limit")
        kept = wanted[2]

        def answer(request, max_bytes, timeout):
            asked.append((request.full_url, json.loads(request.data), request.headers.get("Authorization")))
            return 200, {"found": [{"arch": kept[0], "key": kept[2], "sha256": "f" * 64, "bytes": 10},
                                   {"arch": "amd64", "key": "0" * 64, "sha256": "f" * 64, "bytes": 10}]}   # never asked: left out
        with mock.patch.object(brokerclient, "identity_token", return_value="id-token") as minted:
            line = kit_lookup.announce(self.environ(cfg), cfg, answer=answer)
        self.assertEqual(minted.call_count, 1)
        url, body, auth = asked[0]
        self.assertEqual((url, auth), ("http://agent-broker.example:8080/v1/cache/lookup", "Bearer id-token"))
        self.assertEqual((body["repo"], body["ecosystem"], len(body["entries"])), (cfg.control_repo, "pip", len(wanted)))
        self.assertEqual(json.loads(line), {"repo": cfg.control_repo, "front": FRONT, "found": [
            {"arch": kept[0], "python": kept[1], "key": kept[2], "sha256": "f" * 64}]})
        # What the model's job reads back from it is that one archive.
        self.assertEqual(mcpkit.announced(line, kept[0], kept[1], kit_files()), (f"{FRONT}/{cfg.control_repo}/pip/{kept[0]}/{kept[2]}/{'f' * 64}.tar.zst",
                                                                                    "f" * 64))

    @NEEDS_KIT
    def test_no_front_no_broker_another_repository_or_nothing_kept_is_no_announcement(self):
        cfg = self.cfg()
        nothing = lambda request, max_bytes, timeout: (200, {"found": []})  # noqa: E731
        cases = ((self.cfg(cache_front=""), self.environ(cfg), nothing), (cfg, {**self.environ(cfg), "AGENT_BROKER_URL": ""}, nothing),
                 (cfg, {**self.environ(cfg), "GITHUB_REPOSITORY": "someone/else"}, nothing), (cfg, self.environ(cfg), nothing),
                 (cfg, self.environ(cfg), lambda request, max_bytes, timeout: (404, {})),
                 (cfg, self.environ(cfg), lambda request, max_bytes, timeout: (403, {})))
        for config_, environ, answer in cases:
            with mock.patch.object(brokerclient, "identity_token", return_value="id-token"), self.assertRaises(kit_lookup.NotDone):
                kit_lookup.announce(environ, config_, answer=answer)

    def test_the_step_never_fails_the_run(self):
        with mock.patch.object(kit_lookup, "announce", side_effect=kit_lookup.NotDone("no archive")), \
                mock.patch("sys.stdout", new=io.StringIO()) as said:
            self.assertEqual(kit_lookup.main(), 0)
        self.assertIn("installs the SDK from PyPI", said.getvalue())
        with mock.patch.object(kit_lookup, "announce", side_effect=OSError("x")), mock.patch("sys.stdout", new=io.StringIO()):
            self.assertEqual(kit_lookup.main(), 0)


class Front(unittest.TestCase):
    def test_the_front_is_read_strictly(self):
        import re
        with open(os.path.join(ROOT, "business.yml"), encoding="utf-8") as handle:
            # Without this business's own block, if it has one (a copy may not).
            text = re.sub(r"(?m)^caches:\n(?:[ #].*\n|\n)*", "", handle.read())
        self.assertEqual(config.parse(text, need_timezone=False).cache_front, "")
        good = config.parse(text + f"\ncaches:\n  front: {FRONT}/\n", need_timezone=False)
        self.assertEqual(good.cache_front, FRONT)
        for bad in ("  front: https://front.example:8080", "  front: http://front.example", "  front: http://front.example:8080/path",
                    "  front: http://user@front.example:8080", "  other: 1"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(text + "\ncaches:\n" + bad + "\n", need_timezone=False)

if __name__ == "__main__":
    unittest.main()
