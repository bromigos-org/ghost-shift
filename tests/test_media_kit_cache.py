"""The media kit's Playwright and greenlet from the business's sandbox cache (ticket 933; docs/caches.md,
"The media kit's wheels").

On 2026-12-17 the shells installed Playwright's 53.5 MB wheel from PyPI for every run with a media grant:
about 1,800 times a week on Bromigos's lane. The engine's MCP kit (cache.yml's `pip` ecosystem) now holds
the media kit's wheels too (scripts/media-requirements.txt, a copy of shell/requirements.txt), and
shell/ensure-media.sh installs them from that archive when this run's trusted jobs announced it: the same
pins and hashes, `--no-index`. Anything less is PyPI, as before.
"""

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)

from agentlib import depcache, mcpkit  # noqa: E402
from test_mcp_cache import FRONT, NEEDS_KIT, SCRIPTS, ROOT, archive, kit_files, this_machine  # noqa: E402

SHELL = os.path.join(ROOT, "shell")


class TheFiles(unittest.TestCase):
    def test_the_kits_copy_is_the_media_kits_own_file(self):
        with open(os.path.join(SCRIPTS, "media-requirements.txt"), "rb") as copy, open(os.path.join(SHELL, "requirements.txt"), "rb") as own:
            self.assertEqual(copy.read(), own.read(), "copy shell/requirements.txt to scripts/media-requirements.txt again")

    def test_the_kit_carries_them_and_its_key_moves_with_them(self):
        self.assertIn("media-requirements.txt", depcache.LOCK_FILES["pip"])
        files = kit_files()
        depcache.check_lock("pip", files, ["example-org"])
        media = depcache.pip_requirements(files["media-requirements.txt"])
        self.assertEqual(sorted(e["name"] for e in media), ["greenlet", "playwright"])
        self.assertTrue({h for e in media for h in e["hashes"]} <= depcache.pip_hashes(files))
        bumped = dict(files, **{"media-requirements.txt": files["media-requirements.txt"] + b"\n# bumped\n"})
        self.assertNotEqual(depcache.pip_key(files, "3.12", "amd64"), depcache.pip_key(bumped, "3.12", "amd64"))


@NEEDS_KIT
class MediaWheels(unittest.TestCase):
    def setUp(self):
        self.prefix = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.prefix, True)
        pip = depcache.pip_requirements(kit_files()["mcp-pip.txt"])[0]
        self.body = archive({f"pip-{pip['version']}-py3-none-any.whl": b"PK pip",
                             "playwright-1.65.0-py3-none-manylinux1_x86_64.whl": b"PK playwright"})
        arch, python = this_machine()
        self.environ = {mcpkit.KIT_ENV: json.dumps({"repo": "agents", "front": FRONT, "found": [
            {"arch": arch, "python": python, "key": depcache.pip_key(kit_files(), python, arch), "sha256": hashlib.sha256(self.body).hexdigest()}]})}
        self.fetched = []

    def fetch(self, body=None):
        def fetch(url, path):
            self.fetched.append(url)
            data = self.body if body is None else body
            with open(path, "wb") as handle:
                handle.write(data)
            return hashlib.sha256(data).hexdigest()
        return fetch

    def test_the_announced_archive_is_unpacked_for_the_media_kit(self):
        wheels, why = mcpkit.media_wheels(self.prefix, SCRIPTS, fetch=self.fetch(), environ=self.environ)
        self.assertEqual((wheels, why), (os.path.join(self.prefix, "kit", "wheels"), ""))
        self.assertIn("playwright-1.65.0-py3-none-manylinux1_x86_64.whl", os.listdir(wheels))
        self.assertEqual(len(self.fetched), 1)
        self.assertTrue(self.fetched[0].startswith(f"{FRONT}/agents/pip/"))
        self.assertFalse(os.path.exists(os.path.join(self.prefix, "kit.tar.zst")))

    def test_anything_but_the_announced_archive_is_nothing(self):
        wheels, why = mcpkit.media_wheels(self.prefix, SCRIPTS, fetch=self.fetch(body=self.body + b"x"), environ=self.environ)
        self.assertEqual((wheels, why), ("", "the archive is not the one announced"))
        self.assertFalse(os.path.exists(os.path.join(self.prefix, "kit")))
        wheels, why = mcpkit.media_wheels(self.prefix, SCRIPTS, fetch=self.fetch(), environ={})
        self.assertEqual((wheels, why), ("", "no kit was announced"))

    def test_the_command_prints_the_folder_or_fails(self):
        with mock.patch.object(mcpkit, "_fetch", self.fetch()), mock.patch.dict(os.environ, self.environ), \
                mock.patch("sys.stdout") as out, mock.patch("sys.stderr"):
            self.assertEqual(mcpkit.main(["media-wheels", self.prefix]), 0)
        self.assertIn(os.path.join(self.prefix, "kit", "wheels"), "".join(c.args[0] for c in out.write.call_args_list))
        with mock.patch.dict(os.environ, {mcpkit.KIT_ENV: ""}), mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            self.assertEqual(mcpkit.main(["media-wheels", self.prefix]), 1)


class EnsureMedia(unittest.TestCase):
    """shell/ensure-media.sh run for real, every tool a stand-in that only says what it was asked: the
    cached wheels with --no-index when a kit was announced and it serves them, PyPI otherwise or when they
    do not install, and no cache step at all outside a ghost's run (the shell image's build)."""

    def run_script(self, environ: dict, cache_ok: bool, cached_install_ok: bool = True) -> tuple:
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        bin_dir, log, prefix = os.path.join(root, "bin"), os.path.join(root, "log"), os.path.join(root, "kit")
        os.makedirs(bin_dir)
        venv_pip = f"""#!/bin/sh
echo "pip $*" >> {log}
case "$*" in *--no-index*) exit {0 if cached_install_ok else 1} ;; esac
exit 0
"""
        stubs = {
            "python3": f"""#!/bin/sh
echo "python3 $*" >> {log}
case "$*" in
  "-m agentlib.mcpkit media-wheels "*) [ "{int(cache_ok)}" = 1 ] && {{ echo "$4/kit/wheels"; echo "media: cache said yes, cwd $(pwd)" >&2; exit 0; }}; exit 1 ;;
  "-m venv "*) mkdir -p "$3/bin"; cat > "$3/bin/pip" <<'EOF'
{venv_pip}EOF
    printf '#!/bin/sh\\necho "venv-python $*" >> {log}\\nexit 0\\n' > "$3/bin/python"; chmod +x "$3/bin/pip" "$3/bin/python"; exit 0 ;;
esac
exit 0
""",
            "sudo": f"#!/bin/sh\necho \"sudo $*\" >> {log}\nexit 0\n",
            "ldconfig": "#!/bin/sh\necho 'libatomic.so.1 (libc6,x86-64) => /lib/libatomic.so.1'\n",
        }
        for tool in ("ffmpeg", "Xvfb", "xclock", "fc-match"):
            stubs[tool] = "#!/bin/sh\nexit 0\n"
        for name, body in stubs.items():
            path = os.path.join(bin_dir, name)
            with open(path, "w") as handle:
                handle.write(body)
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": root, **environ}
        done = subprocess.run(["bash", os.path.join(SHELL, "ensure-media.sh"), prefix], capture_output=True, text=True, env=env,
                              timeout=120, check=False)
        with open(log) as handle:
            return done, [line.strip() for line in handle], prefix

    def pip_installs(self, calls):
        return [c for c in calls if c.startswith("pip install")]

    def test_the_cached_wheels_with_no_index(self):
        done, calls, prefix = self.run_script({mcpkit.KIT_ENV: '{"repo":"agents"}'}, cache_ok=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"cwd {SCRIPTS}", done.stderr)
        [install] = self.pip_installs(calls)
        self.assertIn(f"--no-index --find-links {prefix}/cache/kit/wheels", install)
        for flag in ("--require-hashes", "--only-binary=:all:", f"-r {SHELL}/requirements.txt"):
            self.assertIn(flag, install)
        self.assertFalse(os.path.exists(os.path.join(prefix, "cache")), "the unpacked wheels are removed")

    def test_pypi_when_the_cache_has_none_or_they_do_not_install(self):
        for cache_ok, installs_ok in ((False, True), (True, False)):
            with self.subTest(cache_ok=cache_ok, installs_ok=installs_ok):
                done, calls, _prefix = self.run_script({mcpkit.KIT_ENV: '{"repo":"agents"}'}, cache_ok=cache_ok, cached_install_ok=installs_ok)
                self.assertEqual(done.returncode, 0, done.stderr)
                installs = self.pip_installs(calls)
                self.assertNotIn("--no-index", installs[-1])
                self.assertIn(f"-r {SHELL}/requirements.txt", installs[-1])

    def test_no_announcement_is_no_cache_step(self):
        done, calls, _prefix = self.run_script({}, cache_ok=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(any("agentlib.mcpkit" in c for c in calls))
        [install] = self.pip_installs(calls)
        self.assertNotIn("--no-index", install)


if __name__ == "__main__":
    unittest.main()
