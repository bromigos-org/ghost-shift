"""The writer's toolchains in the tests job, and the contract lines only the
writer's machine can run (agentlib/testtools.py). In the week of 2 to 9 Dec
2026, 71 of 167 test refusals were a tool or a path the tests runner lacked
(`flutter`, `rustc`, a venv under /tmp), and a contract line naming such a
venv looped 4 starts."""

import hashlib
import os
import shutil
import tempfile
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import testtools as T


class Fake:
    """A stand-in for curl, rustup-init, tar, python3 -m venv and pip: what
    each would leave, without the network."""

    def __init__(self, files=None, fail=()):
        self.files, self.fail, self.calls = files or {}, fail, []

    def __call__(self, argv, env, cwd, timeout):
        self.calls.append(list(argv))
        name = os.path.basename(argv[0])
        if any(word in " ".join(argv) for word in self.fail):
            return 1, "failed"
        if name == "curl":
            dest, url = argv[argv.index("-o") + 1], argv[-1]
            if url not in self.files:
                return 22, "404"
            with open(dest, "wb") as handle:
                handle.write(self.files[url])
        elif name == "tar":
            folder = os.path.join(argv[argv.index("-C") + 1], "flutter", "bin")
            os.makedirs(folder)
            open(os.path.join(folder, "flutter"), "w").close()
        elif argv[1:3] == ["-m", "venv"]:
            os.makedirs(os.path.join(argv[3], "bin"))
        return 0, ""


class Detection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, name, text):
        with open(os.path.join(self.tmp, name), "w", encoding="utf-8") as handle:
            handle.write(text)

    def test_a_toolchain_is_needed_only_when_a_command_runs_it_and_the_path_lacks_it(self):
        empty = {"PATH": self.tmp}
        self.assertEqual(T.needed(["cargo test -p desk", "flutter test"], empty), ["rust", "flutter"])
        self.assertEqual(T.needed(["python3 -m unittest", "ls rust-src/ cargo.lock.bak"], empty), [])
        self.assertEqual(T.needed(["./scripts/cargo-check.sh", "src/dart/x"], empty), [], "a path or a file of that name is not the tool")
        os.symlink("/bin/true", os.path.join(self.tmp, "cargo"))
        self.assertEqual(T.needed(["cargo test"], empty), [], "on the PATH already: nothing to provide")

    def test_the_rust_channel_is_the_checkouts(self):
        self.assertEqual(T.rust_channel(self.tmp), "stable")
        self.write("rust-toolchain", "1.85.0\n")
        self.assertEqual(T.rust_channel(self.tmp), "1.85.0")
        self.write("rust-toolchain.toml", '[toolchain]\nchannel = "nightly-2026-11-30"\ncomponents = ["clippy"]\n')
        self.assertEqual(T.rust_channel(self.tmp), "nightly-2026-11-30")
        self.write("rust-toolchain.toml", '[toolchain]\nchannel = "stable; curl evil"\n')
        self.assertEqual(T.rust_channel(self.tmp), "stable", "anything not a channel's shape is stable")

    def test_a_writers_venv_is_made_only_at_a_missing_path_under_tmp_with_its_parent_here(self):
        parent = tempfile.mkdtemp(dir="/tmp")
        self.addCleanup(shutil.rmtree, parent, True)
        venv = os.path.join(parent, "issue-1237-venv")
        lines = [f"{venv}/bin/python -m pytest tests/test_x.py", f"{venv}/bin/pip list",
                 f"{parent}/gone/deeper/venv/bin/python -c 1",     # its parent is not here: stays writer-only
                 "/opt/venv/bin/python -c 1",                         # not a temporary folder
                 f"{self.tmp}/bin/python -c 1"]                       # the checkout itself
        self.assertEqual(T.writer_venvs(lines, self.tmp), [venv])
        os.makedirs(venv)
        self.assertEqual(T.writer_venvs(lines, self.tmp), [], "a path that exists is left alone")

    def test_the_venv_gets_the_checkouts_own_requirements(self):
        self.assertEqual(T.python_installs(self.tmp, ["python -m unittest"]), [])
        self.write("pyproject.toml", "[tool.ruff]\nline-length = 100\n")
        self.assertEqual(T.python_installs(self.tmp, ["x/bin/pytest -q"]), [["pytest"]], "tool settings alone are no project")
        self.write("pyproject.toml", "[project]\nname = 'x'\n")
        self.assertEqual(T.python_installs(self.tmp, ["x"]), [["."]])
        self.write("requirements.txt", "requests\n")
        self.write("requirements-dev.txt", "pytest\n")
        self.assertEqual(T.python_installs(self.tmp, ["x"]), [["-r", "requirements-dev.txt"], ["-r", "requirements.txt"]])

    def test_make_venv_installs_each_and_removes_a_venv_it_could_not_finish(self):
        parent = tempfile.mkdtemp(dir="/tmp")
        self.addCleanup(shutil.rmtree, parent, True)
        self.write("requirements.txt", "requests\n")
        venv = os.path.join(parent, "v")
        fake = Fake()
        self.assertEqual(T.make_venv(venv, self.tmp, [f"{venv}/bin/pytest"], {"PATH": os.defpath}, run=fake), "")
        self.assertEqual([c[-2:] for c in fake.calls[1:]], [["-r", "requirements.txt"], ["--disable-pip-version-check", "pytest"]])
        shutil.rmtree(venv)
        why = T.make_venv(venv, self.tmp, ["x"], {"PATH": os.defpath}, run=Fake(fail=("requirements.txt",)))
        self.assertEqual(why, "pip install -r requirements.txt exited 1")
        self.assertFalse(os.path.exists(venv))


class Providing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.checkout = os.path.join(self.tmp, "repo")
        os.makedirs(self.checkout)
        self.tools = os.path.join(self.tmp, "tools")

    def test_rust_is_rustups_checked_installer_at_the_checkouts_channel(self):
        with open(os.path.join(self.checkout, "rust-toolchain"), "w") as handle:
            handle.write("1.85.0\n")
        init = b"#!/bin/sh\n"
        fake = Fake({T.RUSTUP_INIT: init, T.RUSTUP_INIT + ".sha256": (hashlib.sha256(init).hexdigest() + "  rustup-init\n").encode()})
        extra = T.provide_rust(self.checkout, self.tools, {"PATH": os.defpath}, run=fake)
        self.assertEqual(extra["PATH"], os.path.join(self.tools, "cargo", "bin"))
        self.assertEqual(extra["RUSTUP_HOME"], os.path.join(self.tools, "rustup"))
        install = fake.calls[-1]
        self.assertEqual(install[install.index("--default-toolchain") + 1], "1.85.0")
        self.assertIn("--no-modify-path", install)

    def test_rust_refuses_an_installer_that_does_not_match_its_sha256(self):
        fake = Fake({T.RUSTUP_INIT: b"tampered", T.RUSTUP_INIT + ".sha256": (hashlib.sha256(b"real").hexdigest() + "\n").encode()})
        with self.assertRaisesRegex(T.Unavailable, "does not match"):
            T.provide_rust(self.checkout, self.tools, {"PATH": os.defpath}, run=fake)
        self.assertEqual(len(fake.calls), 2, "nothing ran after the check")

    def test_flutter_is_the_workflows_step_and_missing_here_is_writer_only(self):
        # control#2181 sets Flutter up before the tests run; still missing means that step could not.
        with self.assertRaisesRegex(T.Unavailable, "workflow's Flutter step"):
            T.provide_flutter(self.checkout, self.tools, {"PATH": os.defpath})

if __name__ == "__main__":
    unittest.main()


class CompilerNamedWithItsVersion(unittest.TestCase):
    """brodec#1513 and #1549 (2026-12-25): the lab's shell has clang-21 and no `c++`, and its image says a build sets
    CC=clang-21 CXX=clang++-21. The checks get the same (`cxx_env`), so a line that only needs a compiler runs."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def tool(self, *names, folder=""):
        folder = folder or self.dir
        os.makedirs(folder, exist_ok=True)
        for name in names:
            path = os.path.join(folder, name)
            with open(path, "w") as handle:
                handle.write("#!/bin/sh\nexit 0\n")
            os.chmod(path, 0o755)
        return folder

    def test_the_newest_pair_is_named(self):
        other = self.tool("clang-18", "clang++-18", folder=os.path.join(self.dir, "old"))
        self.tool("clang-21", "clang++-21")
        self.assertEqual(T.cxx_env({"PATH": f"{other}{os.pathsep}{self.dir}"}), {"CC": "clang-21", "CXX": "clang++-21"})

    def test_nothing_when_there_is_a_plain_compiler_or_a_choice_already(self):
        self.tool("clang-21", "clang++-21")
        self.assertEqual(T.cxx_env({"PATH": self.dir, "CXX": "g++"}), {})
        self.assertEqual(T.cxx_env({"PATH": self.dir, "CC": "gcc"}), {})
        for plain in ("c++", "clang++"):
            folder = self.tool(plain, folder=os.path.join(self.dir, plain.replace("+", "p")))
            self.assertEqual(T.cxx_env({"PATH": f"{folder}{os.pathsep}{self.dir}"}), {}, plain)

    def test_nothing_without_a_whole_pair(self):
        self.tool("clang++-21")
        self.assertEqual(T.cxx_env({"PATH": self.dir}), {}, "no clang-21 to go with it")
        self.assertEqual(T.cxx_env({"PATH": os.path.join(self.dir, "none")}), {})
