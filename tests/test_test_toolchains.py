import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_workflows import WORKFLOWS, jobs, read, run_scripts


class TestToolchains(unittest.TestCase):
    def test_pnpm_is_selected_only_for_a_pnpm_checkout(self):
        job = jobs(read(os.path.join(WORKFLOWS, "work.yml")))["tests"]
        step = job.split("        id: test-tools\n", 1)[1].split("      - name:", 1)[0]
        script, = run_scripts(step)
        for files, expected in (((), ""), (("package.json",), ""),
                                (("package.json", "pnpm-lock.yaml"), "pnpm=true\n")):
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

    def test_tool_install_does_not_run_repository_install_scripts(self):
        job = jobs(read(os.path.join(WORKFLOWS, "work.yml")))["tests"]
        step = next(part for part in job.split("      - name:") if "uses: pnpm/action-setup@" in part)
        self.assertIn("if: steps.test-tools.outputs.pnpm == 'true'", step)
        self.assertIn("run_install: false", step)
        self.assertIn("version: 11.5.3", step)
        self.assertIn("dest: ${{ runner.temp }}/test-pnpm", step)
