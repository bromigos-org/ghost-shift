"""The private agent job's entry point for the installer and smoke check on the
disposable VM (scripts/installer_smoke.py; ticket 4609, control#5436).

The logs under tests/fixtures/installer_smoke/ are real: ansible-core 2.21.7's
ansible-playbook, default callback, ANSIBLE_NOCOLOR=1, run on 2026-12-23 against
tests/fixtures/installer_smoke/playbook.yml (an installer task, then a smoke
task, each a command with a chosen exit status) on a local host, and on one
whose ssh port refused (unreachable). README.md there lists each and its exit
status. The stand-in ansible-playbook (fixtures/installer_smoke/fake_ansible_playbook.py)
parses its arguments as the real one does and refuses what the real one refused
(a missing playbook, an unknown option, extra vars that do not parse, an
inventory or --limit with no such host, a missing variable), each with the
recorded status and message; only then does it replay one recorded log with
the status that run really ended with. The last tests run the real
ansible-playbook, and the same refusals through both, when it is installed.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "installer_smoke"
SCRIPT = ROOT / "scripts" / "installer_smoke.py"
sys.path.insert(0, str(ROOT / "scripts"))

import installer_smoke as smoke  # noqa: E402

# Each recorded log and the status the real ansible-playbook exited with.
RECORDED = {"installer-failed": 2, "smoke-failed": 2, "passed": 0, "unreachable": 4, "ignored": 0, "no-hosts": 1}


def read(name: str, rc: int | None = None) -> dict:
    reader = smoke.Reader()
    for line in (FIXTURES / f"{name}.txt").read_text(encoding="utf-8").splitlines(keepends=True):
        reader.feed(line)
    return reader.result(RECORDED[name] if rc is None else rc)


class ReadsRealOutput(unittest.TestCase):
    def test_installer_that_exits_nonzero_fails_the_job_naming_the_installer_step(self):
        result = read("installer-failed")
        self.assertEqual(result["exit_code"], 2)
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["failed_step"], "installer")
        self.assertEqual(result["steps"], {"installer": "failed", "smoke": "not run"})
        self.assertIn('Installer step failed: task "Run the installer"', result["line"])

    def test_smoke_check_that_fails_after_a_good_install(self):
        result = read("smoke-failed")
        self.assertEqual((result["exit_code"], result["failed_step"]), (2, "smoke"))
        self.assertEqual(result["steps"], {"installer": "passed", "smoke": "failed"})
        self.assertTrue(result["line"].startswith("Smoke check failed"))

    def test_both_steps_passing(self):
        result = read("passed")
        self.assertEqual((result["exit_code"], result["outcome"], result["failed_step"]), (0, "passed", ""))
        self.assertEqual(result["steps"], {"installer": "passed", "smoke": "passed"})

    def test_unreachable_vm_keeps_ansibles_status(self):
        result = read("unreachable")
        self.assertEqual((result["exit_code"], result["failed_step"]), (4, "installer"))
        self.assertEqual(result["steps"]["installer"], "unreachable")
        self.assertIn("could not reach the VM", result["line"])

    def test_no_hosts_is_a_failure_before_any_step(self):
        result = read("no-hosts")
        self.assertEqual((result["exit_code"], result["failed_step"]), (1, "ansible"))
        self.assertEqual(result["steps"], {"installer": "not run", "smoke": "not run"})

    def test_failure_the_playbook_ignored_keeps_ansibles_pass_and_says_so(self):
        result = read("ignored")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["steps"]["installer"], "ignored")
        self.assertIn("ignored a failure of the installer step", result["line"])

    def test_ansible_zero_with_a_step_missing_is_not_a_pass(self):
        # The same green log, read with a smoke pattern that matches no task.
        reader = smoke.Reader({"installer": "install", "smoke": "no such task"})
        for line in (FIXTURES / "passed.txt").read_text(encoding="utf-8").splitlines():
            reader.feed(line)
        result = reader.result(0)
        self.assertEqual((result["exit_code"], result["failed_step"]), (1, "smoke"))
        self.assertIn("Smoke check did not run", result["line"])

    def test_a_nonzero_status_is_never_turned_into_a_pass(self):
        # The green log with a nonzero status (Ansible failed after the recap, say).
        result = read("passed", rc=3)
        self.assertEqual((result["exit_code"], result["outcome"]), (3, "failed"))

    def test_a_rescued_step_failure_still_fails(self):
        log = (FIXTURES / "installer-failed.txt").read_text(encoding="utf-8")
        log = log.replace("PLAY RECAP", "TASK [Collect the installer log] ****\nok: [disposable]\n\nPLAY RECAP")
        reader = smoke.Reader()
        for line in log.splitlines():
            reader.feed(line)
        result = reader.result(0)
        self.assertEqual((result["exit_code"], result["failed_step"]), (1, "installer"))


class Runs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.summary, self.output = self.dir / "summary.md", self.dir / "output.txt"
        self.env = {**os.environ, "GITHUB_STEP_SUMMARY": str(self.summary), "GITHUB_OUTPUT": str(self.output)}

        self.inventory = self.dir / "inventory"
        self.inventory.write_text("disposable ansible_connection=local\n")

    def replaying(self, name: str) -> Path:
        """The stand-in ansible-playbook (fixtures/installer_smoke/fake_ansible_playbook.py): it refuses
        what the real one refuses and only then replays a recorded log with its real status."""
        fake = self.dir / "ansible-playbook"
        fake.write_text(f"#!/bin/sh\nexec {sys.executable} {FIXTURES / 'fake_ansible_playbook.py'} \"$@\"\n")
        fake.chmod(0o755)
        self.env.update(FAKE_ANSIBLE_LOG=f"{name}.txt", FAKE_ANSIBLE_RC=str(RECORDED[name]), FAKE_ANSIBLE_ARGV=str(self.dir / "argv.json"))
        return fake

    def run_it(self, *extra, ansible=None, inventory=None):
        args = [sys.executable, str(SCRIPT), "run", "--playbook", str(FIXTURES / "playbook.yml"), "--inventory", str(inventory or self.inventory),
                "--installer", "ubuntu-24.04", "--smoke", "boot", "--result", str(self.dir / "result.json"), *extra]
        if ansible:
            args += ["--ansible", str(ansible)]
        return subprocess.run(args, capture_output=True, text=True, env=self.env, timeout=120)

    def test_failed_installer_fails_the_job_with_the_step_in_the_log(self):
        done = self.run_it(ansible=self.replaying("installer-failed"))
        self.assertEqual(done.returncode, 2)
        self.assertIn("TASK [Run the installer]", done.stdout)        # Ansible's own output is in the run log
        self.assertIn('::error title=Installer smoke failed::Installer step failed: task "Run the installer"', done.stdout)
        self.assertIn("outcome=failed\nfailed_step=installer\nexit_code=2\n", self.output.read_text())
        self.assertIn("| Installer step | failed |", self.summary.read_text())
        saved = json.loads((self.dir / "result.json").read_text())
        self.assertEqual((saved["installer"], saved["smoke"], saved["exit_code"]), ("ubuntu-24.04", "boot", 2))

    def test_selection_goes_to_ansible_as_one_json_extra_vars(self):
        done = self.run_it("--limit", "disposable", ansible=self.replaying("passed"))
        self.assertEqual(done.returncode, 0, done.stdout)
        argv = json.loads((self.dir / "argv.json").read_text())
        self.assertEqual(argv[:3], [str(FIXTURES / "playbook.yml"), "-i", str(self.inventory)])
        self.assertEqual(json.loads(argv[argv.index("-e") + 1]), {"installer": "ubuntu-24.04", "smoke_check": "boot"})
        self.assertEqual(argv[-2:], ["--limit", "disposable"])
        self.assertIn("outcome=passed", self.output.read_text())

    def test_names_that_are_not_plain_are_refused_before_ansible(self):
        fake = self.replaying("passed")
        for bad in ("x y=1", "", "-e", "a" * 65, "x;rm"):
            done = subprocess.run([sys.executable, str(SCRIPT), "run", "--playbook", str(FIXTURES / "playbook.yml"),
                                   "--inventory", str(self.inventory), "--installer", bad, "--smoke", "boot", "--ansible", str(fake)],
                                  capture_output=True, text=True, env=self.env, timeout=60)
            self.assertEqual(done.returncode, 2, bad)
            self.assertFalse((self.dir / "argv.json").exists(), bad)

    def test_missing_playbook_is_refused(self):
        done = subprocess.run([sys.executable, str(SCRIPT), "run", "--playbook", str(self.dir / "none.yml"),
                               "--inventory", str(self.inventory), "--installer", "a", "--smoke", "b", "--ansible", str(self.replaying("passed"))],
                              capture_output=True, text=True, env=self.env, timeout=60)
        self.assertEqual(done.returncode, 2)
        self.assertIn("no playbook", done.stdout)

    def test_ansible_not_installed_fails(self):
        done = self.run_it(ansible=self.dir / "no-such-ansible")
        self.assertEqual(done.returncode, 127)
        self.assertIn("could not start", done.stdout)

    def test_read_subcommand(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = smoke.main(["read", "--rc", "2", str(FIXTURES / "installer-failed.txt")])
        self.assertEqual(code, 2)
        self.assertIn("Installer step failed", out.getvalue())


class TheStandInRefusesWhatTheRealOneRefuses(unittest.TestCase):
    """Each case was run against the real ansible-playbook 2.21.7 on 2026-12-23 (fixtures README.md);
    RealAnsible.test_the_stand_in_matches_the_real_one runs them against both when Ansible is installed."""

    CASES = {
        # name: (arguments after the playbook's path, the real one's exit status, a line it printed)
        "no playbook": (None, 2, "the following arguments are required: playbook"),
        "unknown option": (["-i", "{inv}", "-e", '{{"installer":"a","smoke_check":"b"}}', "--bogus"], 2, "unrecognized arguments: --bogus"),
        "limit without a value": (["-i", "{inv}", "-e", '{{"installer":"a","smoke_check":"b"}}', "--limit"], 2, "expected one argument"),
        "playbook not found": ("missing", 1, "could not be found"),
        "extra vars cut short": (["-i", "{inv}", "-e", '{{"installer":'], 4, "YAML parsing failed"),
        "inventory not found": (["-i", "{dir}/no-inventory", "-e", '{{"installer":"a","smoke_check":"b"}}'], 0, "skipping: no hosts matched"),
        "limit matches no host": (["-i", "{inv}", "-e", '{{"installer":"a","smoke_check":"b"}}', "--limit", "nohost"], 1, "no hosts to target"),
        "smoke_check missing": (["-i", "{inv}", "-e", '{{"installer":"a"}}'], 2, "'smoke_check' is undefined"),
    }

    @staticmethod
    def argv(case, directory: Path, inventory: Path) -> list[str]:
        rest, _, _ = TheStandInRefusesWhatTheRealOneRefuses.CASES[case]
        if rest is None:
            return []
        if rest == "missing":
            return [str(directory / "nope.yml"), "-i", str(inventory)]
        return [str(directory / "pb.yml")] + [part.format(inv=inventory, dir=directory) for part in rest]

    @staticmethod
    def setup(directory: Path, python: str) -> Path:
        (directory / "pb.yml").write_text((FIXTURES / "playbook.yml").read_text())
        inventory = directory / "inv"
        inventory.write_text(f"disposable ansible_connection=local ansible_python_interpreter={python}\n")
        return inventory

    def test_each_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            inventory = self.setup(directory, sys.executable)
            env = {**os.environ, "FAKE_ANSIBLE_LOG": "passed.txt", "FAKE_ANSIBLE_RC": "0"}
            for case, (_, rc, said) in self.CASES.items():
                done = subprocess.run([sys.executable, str(FIXTURES / "fake_ansible_playbook.py"), *self.argv(case, directory, inventory)],
                                      capture_output=True, text=True, env=env, timeout=60)
                self.assertEqual(done.returncode, rc, case)
                self.assertIn(said, done.stdout + done.stderr, case)
                if case != "smoke_check missing":
                    self.assertNotIn("TASK [", done.stdout, f"{case}: no task runs")

    def test_the_entry_point_refuses_a_run_where_the_inventory_has_no_such_vm(self):
        # The stand-in, like the real one, answers 0 with no hosts for a missing inventory: the entry point must not pass it.
        runs = Runs()
        runs.setUp()
        try:
            done = runs.run_it(ansible=runs.replaying("passed"), inventory=runs.dir / "no-inventory")
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertIn("Installer step did not run", done.stdout)
            done = runs.run_it("--limit", "other-vm", ansible=runs.replaying("passed"))
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertIn("Ansible failed before any step ran", done.stdout)
        finally:
            runs.tmp.cleanup()


@unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook is not installed: the recorded logs above stand in for it")
class RealAnsible(unittest.TestCase):
    def test_real_ansible_installer_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            inventory = Path(tmp) / "inv"
            inventory.write_text(f"disposable ansible_connection=local ansible_python_interpreter={sys.executable}\n")
            playbook = Path(tmp) / "pb.yml"
            playbook.write_text((FIXTURES / "playbook.yml").read_text().replace(
                "default(0) }}'\"\n    - name: Run the smoke", "default(7) }}'\"\n    - name: Run the smoke", 1))
            done = subprocess.run([sys.executable, str(SCRIPT), "run", "--playbook", str(playbook), "--inventory", str(inventory),
                                   "--installer", "ubuntu-24.04", "--smoke", "boot"],
                                  capture_output=True, text=True, timeout=300, env={**os.environ, "GITHUB_OUTPUT": str(Path(tmp) / "o")})
            self.assertEqual(done.returncode, 2, done.stdout)
            self.assertIn("Installer step failed", done.stdout)

    def test_the_stand_in_matches_the_real_one(self):
        """The same arguments to the real ansible-playbook and to the stand-in: the same exit status and the same message."""
        cases = TheStandInRefusesWhatTheRealOneRefuses
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            inventory = cases.setup(directory, sys.executable)
            env = {**os.environ, "ANSIBLE_NOCOLOR": "1", "FAKE_ANSIBLE_LOG": "passed.txt", "FAKE_ANSIBLE_RC": "0"}
            for case, (_, rc, said) in cases.CASES.items():
                argv = cases.argv(case, directory, inventory)
                real = subprocess.run([shutil.which("ansible-playbook"), *argv], capture_output=True, text=True, env=env, timeout=300)
                fake = subprocess.run([sys.executable, str(FIXTURES / "fake_ansible_playbook.py"), *argv], capture_output=True, text=True, env=env, timeout=60)
                self.assertEqual((real.returncode, fake.returncode), (rc, rc), case)
                self.assertIn(said, real.stdout + real.stderr, case)
                self.assertIn(said, fake.stdout + fake.stderr, case)


if __name__ == "__main__":
    unittest.main()
