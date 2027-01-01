import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import unittest.mock

from test_workflows import WORKFLOWS, jobs, read, run_scripts


class TestToolchains(unittest.TestCase):
    def test_node_is_selected_for_a_node_checkout(self):
        job = jobs(read(os.path.join(WORKFLOWS, "work.yml")))["tests"]
        step = job.split("        id: test-tools\n", 1)[1].split("      - name:", 1)[0]
        script, = run_scripts(step)
        for files, expected in (((), ""), (("package.json",), "node=true\n"), (("pnpm-lock.yaml",), "node=true\n"),
                                (("package.json", "pnpm-lock.yaml"), "node=true\n")):
            with self.subTest(files=files), tempfile.TemporaryDirectory() as folder:
                area = Path(folder)
                repo = area / "agent-area/repo"
                repo.mkdir(parents=True)
                for name in files:
                    (repo / name).write_text("{}\n")
                output = area / "outputs"
                output.touch()
                completed = subprocess.run(["bash", "-euo", "pipefail", "-c", script],
                                           env={"PATH": os.defpath, "RUNNER_TEMP": folder,
                                                "GITHUB_OUTPUT": str(output)},
                                           capture_output=True, text=True, timeout=10, check=False)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(output.read_text(), expected)

    def test_the_package_manager_is_the_engines_not_an_action_at_a_fixed_version(self):
        """ticket 1720: pnpm came from pnpm/action-setup at a version the engine
        hard-coded, on a PATH only the step's environment carried, and
        northwind-admin's checks exited 127. work.py provides the version the
        project pins (agentlib/nodepm.py) and checks it before any check runs."""
        job = jobs(read(os.path.join(WORKFLOWS, "work.yml")))["tests"]
        self.assertNotIn("pnpm/action-setup@", job)
        self.assertNotIn("version: 11.5.3", job)
        step = next(part for part in job.split("      - name:") if "uses: actions/setup-node@" in part)
        self.assertIn("if: steps.test-tools.outputs.node == 'true'", step)
        self.assertIn("node-version: 24.22.1", step)


class TestToolchainsReadTheRealCheckout(unittest.TestCase):
    """The prepare job leaves the checkout with no files in it, so the Tests
    job puts the verified commits on it before it looks for go.mod and
    package.json (three runs of a Go repository exited 127: `go` was never
    set up, because detection ran on an empty tree)."""

    def test_the_checkout_step_runs_before_the_detection_and_the_setups(self):
        job = jobs(read(os.path.join(WORKFLOWS, "work.yml")))["tests"]
        order = [job.index(text) for text in ("work.py\" tests-checkout", "id: test-tools", "actions/setup-go@", "actions/setup-node@",
                                              "work.py\" tests\n")]
        self.assertEqual(order, sorted(order))

    def test_go_and_node_are_found_in_the_verified_commits(self):
        import sys
        sys.path.insert(0, str(Path(WORKFLOWS).parents[1] / "scripts"))
        import work
        from agentlib import handoff
        job = jobs(read(os.path.join(WORKFLOWS, "work.yml")))["tests"]
        script, = run_scripts(job.split("        id: test-tools\n", 1)[1].split("      - name:", 1)[0])
        script = script.replace("sudo ", "true ")
        git = lambda *a, cwd: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()
        with tempfile.TemporaryDirectory() as folder:
            src, area = Path(folder, "src"), Path(folder, "agent-area")
            src.mkdir()
            git("init", "-q", "-b", "main", cwd=src)
            (src / "README").write_text("x\n")
            git("add", ".", cwd=src)
            git("commit", "-qm", "base", cwd=src)
            checkout = area / "repo"
            checkout.mkdir(parents=True)
            git("init", "-q", cwd=checkout)
            git("fetch", "-q", str(src), "main", cwd=checkout)
            git("reset", "-q", "--soft", "FETCH_HEAD", cwd=checkout)  # no files checked out, as prepare leaves it
            git("checkout", "-q", "--orphan", "agent/x", cwd=src)
            (src / "go.mod").write_text("module x\n\ngo 1.22\n")
            (src / "package.json").write_text("{}\n")
            git("add", ".", cwd=src)
            git("commit", "-qm", "work", cwd=src)
            head = git("rev-parse", "HEAD", cwd=src)
            out = Path(folder, "out")
            out.mkdir()
            git("bundle", "create", str(out / "branch.bundle"), "agent/x", cwd=src)
            staged = Path(folder, "staged")
            staged.mkdir()
            (out / "branch.bundle").rename(staged / "branch.bundle")
            handoff.pack(str(staged), str(out / "agent-out.tar"))
            self.assertFalse((checkout / "go.mod").exists())
            env = {**os.environ, "RUNNER_TEMP": folder, "VERIFIED_HEAD": head}
            with unittest.mock.patch.dict(os.environ, env), unittest.mock.patch.object(work, "setup", lambda: (None, {"branch": "agent/x"})):
                self.assertEqual(work.tests_checkout(), 0)
            self.assertTrue((checkout / "go.mod").exists())
            output = Path(folder, "outputs")
            output.touch()
            completed = subprocess.run(["bash", "-euo", "pipefail", "-c", script], env={"PATH": os.defpath, "RUNNER_TEMP": folder, "GITHUB_OUTPUT": str(output)},
                                       capture_output=True, text=True, timeout=10, check=False)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(output.read_text(), "go=true\nnode=true\n")

    def test_a_missing_command_is_named_as_the_runners_lack(self):
        import io
        import sys
        from contextlib import redirect_stdout
        sys.path.insert(0, str(Path(WORKFLOWS).parents[1] / "scripts"))
        import work
        self.assertEqual(work.failcause.tool_missing("bash: line 1: go: command not found", 127), "go")
        text = Path(work.__file__).read_text()
        self.assertIn("the test runner lacks `{lacks}`", text)
        self.assertIn("(exit 127)", text)


def tests_job_steps():
    job = jobs(read(os.path.join(WORKFLOWS, "work.yml")))["tests"]
    return job, {part.split("\n", 1)[0].strip(): part for part in job.split("      - name:")[1:]}


def run_bash(script, folder, env=None):
    output = Path(folder, "outputs")
    output.write_text("")
    paths = Path(folder, "paths")
    paths.write_text("")
    completed = subprocess.run(["bash", "-euo", "pipefail", "-c", script],
                               env={"PATH": os.defpath, "RUNNER_TEMP": folder, "RUNNER_TOOL_CACHE": str(Path(folder, "tools")),
                                    "GITHUB_OUTPUT": str(output), "GITHUB_PATH": str(paths), **(env or {})},
                               capture_output=True, text=True, timeout=60, check=False)
    return completed, output.read_text(), paths.read_text()


class TestFlutter(unittest.TestCase):
    """brodec#740 and #742 (2026-12-09) exited 127 with `flutter` not found:
    the tests job set up Go and Node but never Flutter, and the planner held
    brodec. A Flutter checkout now gets the Flutter it pins."""

    APP = "name: app\nenvironment:\n  sdk: ^3.12.2\ndependencies:\n  flutter:\n    sdk: flutter\n"

    def detect(self, files, machine="x86_64", warnings=None):
        """The step on a machine of the given kind, whatever this one is: the
        unit tests also run on the arm64 pool (control#2170), where Flutter is
        rightly not set up."""
        _job, steps = tests_job_steps()
        script, = run_scripts(next(step for step in steps.values() if "id: test-tools" in step))
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder, "agent-area/repo")
            repo.mkdir(parents=True)
            for name, text in files.items():
                Path(repo, name).parent.mkdir(parents=True, exist_ok=True)
                Path(repo, name).write_text(text)
            uname = Path(folder, "bin/uname")
            uname.parent.mkdir()
            uname.write_text(f"#!/bin/sh\necho {machine}\n")
            uname.chmod(0o755)
            completed, output, _paths = run_bash(script.replace("sudo ", "true "), folder,
                                                 {"PATH": f"{uname.parent}:{os.defpath}"})
            self.assertEqual(completed.returncode, 0, completed.stderr)
            if warnings is not None:
                warnings.append(completed.stdout)
            return output

    def test_a_flutter_checkout_is_found_with_the_version_it_pins(self):
        brodec_ci = {".github/actions/flutter/action.yml": "inputs:\n  version:\n    default: \"3.44.7\"\n",
                     ".github/workflows/release.yml": "      - uses: subosito/flutter-action@v2\n        with:\n          flutter-version: 3.44.7\n",
                     ".github/workflows/old.yml": "          flutter-version: '3.38.1'\n          flutter-version: ${{ inputs.version }}\n"}
        for files, expected in (({}, ""),
                                ({"pubspec.yaml": "name: tool\nenvironment:\n  sdk: ^3.5.0\n"}, ""),
                                ({"pubspec.yaml": self.APP}, "flutter=true\nflutter_version=\n"),
                                ({"app/pubspec.yaml": self.APP}, "flutter=true\nflutter_version=\n"),
                                ({"pubspec.yaml": self.APP, **brodec_ci}, "flutter=true\nflutter_version=3.44.7\n"),
                                ({"pubspec.yaml": self.APP, ".fvmrc": '{\n  "flutter": "3.41.0"\n}\n', **brodec_ci}, "flutter=true\nflutter_version=3.41.0\n"),
                                ({"pubspec.yaml": self.APP, ".fvm/fvm_config.json": '{"flutterSdkVersion": "3.40.2"}'}, "flutter=true\nflutter_version=3.40.2\n"),
                                ({"pubspec.yaml": self.APP, ".flutter-version": "3.39.0\n"}, "flutter=true\nflutter_version=3.39.0\n"),
                                ({"pubspec.yaml": self.APP.replace("  sdk: ^3.12.2\n", "  sdk: ^3.12.2\n  flutter: \"3.44.1\"\n")},
                                 "flutter=true\nflutter_version=3.44.1\n"),
                                ({"pubspec.yaml": self.APP.replace("  sdk: ^3.12.2\n", "  sdk: ^3.12.2\n  flutter: \">=3.44.0\"\n")},
                                 "flutter=true\nflutter_version=\n"),
                                # The change's own files: anything but an exact stable version is passed over.
                                ({"pubspec.yaml": self.APP, ".flutter-version": "3.44.7\nflutter_version=evil\n", ".fvmrc": '{"flutter": "stable"}'},
                                 "flutter=true\nflutter_version=3.44.7\n"),
                                ({"pubspec.yaml": self.APP, ".flutter-version": "3.44.7;id\n"}, "flutter=true\nflutter_version=\n"),
                                ({"pubspec.yaml": self.APP, "go.mod": "module x\n"}, "go=true\nflutter=true\nflutter_version=\n")):
            with self.subTest(files=sorted(files)):
                self.assertEqual(self.detect(files), expected)

    def test_an_arm64_machine_sets_up_no_flutter_and_says_so(self):
        """Flutter ships Linux SDKs for x64 only: on arm64 a Flutter checkout
        gets no Flutter, and the step warns rather than failing."""
        warnings = []
        self.assertEqual(self.detect({"pubspec.yaml": self.APP, ".flutter-version": "3.44.7\n"}, "aarch64", warnings), "")
        self.assertIn("::warning::Flutter ships no Linux SDK for aarch64", warnings[0])
        self.assertEqual(self.detect({"pubspec.yaml": self.APP, "go.mod": "module x\n"}, "aarch64"), "go=true\n")

    def test_flutter_is_installed_from_its_checked_archive_before_the_tests(self):
        import io
        import json
        import tarfile
        import hashlib
        _job, steps = tests_job_steps()
        find, = run_scripts(steps["Find the repository's Flutter release"])
        install, = run_scripts(steps["Install Flutter and put it on PATH"])
        with tempfile.TemporaryDirectory() as folder:
            mirror = Path(folder, "mirror/flutter_infra_release/releases")
            (mirror / "stable/linux").mkdir(parents=True)
            payload = io.BytesIO()
            with tarfile.open(fileobj=payload, mode="w:xz") as archive:
                tool = b"#!/bin/sh\necho 'Flutter 3.44.7 \xe2\x80\xa2 channel stable'\n"
                info = tarfile.TarInfo("flutter/bin/flutter")
                info.size, info.mode = len(tool), 0o755
                archive.addfile(info, io.BytesIO(tool))
            name = "stable/linux/flutter_linux_3.44.7-stable.tar.xz"
            (mirror / name).write_bytes(payload.getvalue())
            digest = hashlib.sha256(payload.getvalue()).hexdigest()
            (mirror / "releases_linux.json").write_text(json.dumps({
                "current_release": {"stable": "new"},
                "releases": [{"hash": "new", "channel": "stable", "version": "3.45.0", "dart_sdk_arch": "x64", "archive": "stable/linux/flutter_linux_3.45.0-stable.tar.xz", "sha256": "1" * 64},
                             {"hash": "old", "channel": "stable", "version": "3.44.7", "dart_sdk_arch": "x64", "archive": name, "sha256": digest},
                             {"hash": "beta", "channel": "beta", "version": "3.44.7", "dart_sdk_arch": "x64", "archive": "beta/x.tar.xz", "sha256": "2" * 64}]}))
            mirror_env = {"FLUTTER_STORAGE_BASE_URL": Path(folder, "mirror").as_uri()}

            completed, output, _ = run_bash(find, folder, {**mirror_env, "WANTED": ""})
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("version=3.45.0\n", output)
            completed, _, _ = run_bash(find, folder, {**mirror_env, "WANTED": "3.44.7\nsha256=evil"})
            self.assertNotEqual(completed.returncode, 0)
            completed, output, _ = run_bash(find, folder, {**mirror_env, "WANTED": "3.44.7"})
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(output, f"version=3.44.7\narchive={name}\nsha256={digest}\n")

            found = {"VERSION": "3.44.7", "ARCHIVE": name, "SHA256": digest}
            completed, output, paths = run_bash(install, folder, {**mirror_env, **found})
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("Flutter 3.44.7", completed.stdout)
            self.assertEqual(paths, f"{Path(folder, 'tools/flutter/3.44.7-x64/flutter/bin')}\n")
            self.assertFalse(Path(folder, "flutter_linux_3.44.7-stable.tar.xz").exists())
            # An archive that is not the manifest's is never unpacked.
            completed, _, paths = run_bash(install, folder, {**mirror_env, **found, "SHA256": "3" * 64})
            self.assertNotEqual(completed.returncode, 0)
            self.assertEqual(paths, "")

    def test_flutter_is_set_up_before_the_tests_and_never_decides_the_job(self):
        job, steps = tests_job_steps()
        order = [job.index(text) for text in ("id: test-tools", "id: flutter\n", "Install Flutter and put it on PATH", "work.py\" tests\n")]
        self.assertEqual(order, sorted(order))
        self.assertIn("if: steps.flutter.outcome == 'success'", steps["Install Flutter and put it on PATH"])
        # A Flutter that cannot be set up leaves the tests to say `flutter` is
        # missing: a held path (infrahold), never the writer's findings.
        for name in ("Find the repository's Flutter release", "Install Flutter and put it on PATH"):
            self.assertIn("continue-on-error: true", steps[name])
