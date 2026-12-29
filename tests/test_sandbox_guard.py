"""Ghosts run targeted checks; full builds, end-to-end tests and ISO,
package and image builds are CI's (ticket 1364, control#1286): the house rule
`targeted-checks`, projects.yml `targeted_test` in the writer's brief, and
the sandbox guard (agentlib/sandboxguard.py) that refuses a full build on
the writer's PATH."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
import work
from agentlib import houserules, prompts, projects, sandboxguard as guard

REFUSED = {
    "npm run build": guard.FULL,
    "npm run-script build --workspace web": guard.FULL,
    "npm run test:e2e": guard.E2E,
    "npm exec -- next build": guard.FULL,
    "pnpm build": guard.FULL,
    "pnpm -r build": guard.FULL,
    "pnpm --filter web build": guard.FULL,
    "pnpm --filter web exec next build": guard.FULL,
    "pnpm e2e": guard.E2E,
    "yarn build": guard.FULL,
    "yarn workspace web build": guard.FULL,
    "bun run build": guard.FULL,
    "npx next build": guard.FULL,
    "npx --yes playwright test": guard.E2E,
    "npx @playwright/test@1.50 test": guard.E2E,
    "next build": guard.FULL,
    "vite build": guard.FULL,
    "playwright test tests/e2e": guard.E2E,
    "cypress run": guard.E2E,
    "cargo build --release": guard.FULL,
    "cargo build -p app --profile release": guard.FULL,
    "cargo tauri build": guard.PACKAGE,
    "flutter build apk": guard.PACKAGE,
    "flutter test integration_test/app_test.dart": guard.E2E,
    "flutter drive --target test_driver/app.dart": guard.E2E,
    "docker build -t x .": guard.IMAGE,
    "docker buildx build .": guard.IMAGE,
    "podman build .": guard.IMAGE,
    "makepkg -si": guard.PACKAGE,
    "mkarchiso -v -w /tmp/w profile": guard.ISO,
    "gradle assembleRelease": guard.PACKAGE,
    "make iso": guard.ISO,
    "make -j4 release": guard.PACKAGE,
}
ALLOWED = (
    "npm ci", "npm install", "npm test", "npm test -- src/a.test.ts", "npm run lint", "npm run typecheck", "npm run build:css",
    "pnpm install --frozen-lockfile", "pnpm test", "pnpm --filter web test", "pnpm exec vitest run src/a.test.ts", "yarn test", "yarn lint",
    "npx tsc --noEmit", "npx eslint src/a.ts", "npx vitest run src/a.test.ts", "next lint", "playwright install chromium",
    "cargo check -p app", "cargo test -p app", "cargo build -p app", "cargo clippy", "flutter test test/a_test.dart", "flutter analyze",
    "docker ps", "makepkg --printsrcinfo", "make test", "make lint", "gradle test",
)


class TheGuardReadsCommands(unittest.TestCase):
    def test_full_builds_are_refused_with_their_kind(self):
        for command, kind in REFUSED.items():
            program, *args = command.split()
            self.assertEqual(guard.refusal(program, args), kind, command)

    def test_targeted_checks_and_installs_run(self):
        for command in ALLOWED:
            program, *args = command.split()
            self.assertEqual(guard.refusal(program, args), "", command)

    def test_every_program_it_judges_has_a_shim(self):
        for command in REFUSED:
            self.assertIn(command.split()[0], guard.PROGRAMS, command)

    def test_the_refusal_says_ci_runs_it_and_what_to_run(self):
        said = guard.message("npm", ["run", "build"], guard.FULL)
        self.assertIn("`npm run build` is a full build", said)
        self.assertIn("runs in CI on the pushed branch", said)
        self.assertIn("tests for what you changed", said)
        self.assertLessEqual(len(guard.message("npm", ["run", "build", "x" * 500], guard.FULL)), 420, "a long command is clipped")


class TheShims(unittest.TestCase):
    """The shims on a real PATH: a refused command never reaches the real
    program; any other runs it, with the shims off PATH."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.real = os.path.join(self.tmp.name, "real")
        os.makedirs(self.real)
        self.ran = os.path.join(self.tmp.name, "ran.txt")
        fake = os.path.join(self.real, "npm")
        with open(fake, "w", encoding="utf-8") as handle:
            handle.write(f'#!/bin/sh\necho "$PATH" > {self.ran}\necho "$@" >> {self.ran}\n')
        os.chmod(fake, 0o755)
        self.shims = guard.install(os.path.join(self.tmp.name, "guard"), python=sys.executable)
        self.env = dict(os.environ, PATH=guard.path_with(self.shims, self.real + os.pathsep + "/usr/bin:/bin"))

    def npm(self, *args):
        return subprocess.run(["npm", *args], env=self.env, capture_output=True, text=True, timeout=60)

    def test_a_full_build_is_refused_and_logged_without_its_arguments(self):
        done = self.npm("run", "build", "--token=abc")
        self.assertEqual(done.returncode, guard.REFUSED)
        self.assertIn("runs in CI on the pushed branch", done.stderr)
        self.assertFalse(os.path.exists(self.ran), "the real program never ran")
        self.assertEqual(guard.refusals(self.shims), [("npm", guard.FULL)])
        with open(os.path.join(self.shims, guard.LOG), encoding="utf-8") as handle:
            self.assertNotIn("abc", handle.read())

    def test_a_targeted_check_runs_the_real_program_without_the_shims_on_path(self):
        done = self.npm("test", "--", "src/a.test.ts")
        self.assertEqual(done.returncode, 0, done.stderr)
        with open(self.ran, encoding="utf-8") as handle:
            path, args = handle.read().splitlines()
        self.assertEqual(args, "test -- src/a.test.ts")
        self.assertNotIn(self.shims, path.split(os.pathsep))
        self.assertIn(self.real, path.split(os.pathsep))
        self.assertEqual(guard.refusals(self.shims), [])

    def test_a_program_that_is_not_installed_is_not_found(self):
        done = subprocess.run(["cargo", "test"], env=dict(self.env, PATH=guard.path_with(self.shims, self.real)), capture_output=True, text=True,
                              timeout=60)
        self.assertEqual((done.returncode, done.stderr.strip()), (127, "cargo: command not found"))


class TheWorkRun(unittest.TestCase):
    def test_the_writer_gets_the_shims_first_on_path_and_its_record_says_what_they_stopped(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(work, "temp", lambda name: os.path.join(tmp, name)):
            env, directory = work.sandbox_guard("/usr/bin:/bin")
            self.assertEqual(env["PATH"], directory + os.pathsep + "/usr/bin:/bin")
            self.assertTrue(os.access(os.path.join(directory, "pnpm"), os.X_OK))
            self.assertEqual(work.guard_line(directory), "")
            with open(os.path.join(directory, guard.LOG), "w", encoding="utf-8") as handle:
                handle.write("pnpm\ta full build\nplaywright\tan end-to-end test run\nnot-ours\tx\n")
            self.assertEqual(work.guard_line(directory), "The sandbox guard stopped 2 command(s) that CI runs on the pushed branch "
                                                         "(a full build; an end-to-end test run): playwright, pnpm.")

    def test_a_guard_that_cannot_be_written_leaves_the_run_as_it_was(self):
        with mock.patch.object(guard, "install", side_effect=PermissionError()):
            self.assertEqual(work.sandbox_guard("/usr/bin"), ({}, ""))

    def test_the_brief_names_the_repositorys_targeted_test_command(self):
        registry = projects.parse(PROJECTS.replace("#TARGETED", 'targeted_test: "npx vitest run {path}"'))
        with mock.patch.object(projects, "load", return_value=registry):
            words = work.targeted_words("app")
            self.assertIn("## Targeted checks in app", words)
            self.assertIn("`npx vitest run {path}`", words)
            self.assertEqual(work.targeted_words("other"), "")
        with mock.patch.object(projects, "load", side_effect=projects.ProjectsError("bad")):
            self.assertEqual(work.targeted_words("app"), "")


PROJECTS = """projects:
  app:
    status: active
    about: "The company's web app."
    visibility: private
    healthy: [ci-green]
    release_by: none
    #TARGETED
"""


class TheRegistry(unittest.TestCase):
    def test_targeted_test_is_one_short_line(self):
        self.assertEqual(projects.parse(PROJECTS.replace("#TARGETED", 'targeted_test: "go test ./{package}"')).targeted_test("app"), "go test ./{package}")
        self.assertEqual(projects.parse(PROJECTS).targeted_test("app"), "")
        with self.assertRaisesRegex(projects.ProjectsError, "targeted_test must be one line"):
            projects.parse(PROJECTS.replace("#TARGETED", 'targeted_test: "' + "x" * 301 + '"'))


class TheRule(unittest.TestCase):
    def test_every_writer_is_told_to_leave_full_builds_to_ci(self):
        (rule,) = [r for r in houserules.parse(prompts.load_template("house-rules.md")) if r["id"] == "targeted-checks"]
        self.assertEqual(rule["area"], "code")
        text = prompts.house_rules()
        self.assertIn("Run only the checks for what you changed; CI runs the rest.", text)
        self.assertIn("the sandbox refuses them", text)
        for template in ("work-new.md", "work-new.gpt.md"):
            self.assertIn("CI", prompts.load_template(template))
            self.assertNotIn("tests, linters and builds", prompts.load_template(template), template)


if __name__ == "__main__":
    unittest.main()
