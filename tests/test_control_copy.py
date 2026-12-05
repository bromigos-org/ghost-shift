"""The model job's copy of this repository (schedule.py `_copy_control`)
loads every schedule: on 2026-11-30 `repos: projects` read projects.yml,
which the copy did not have, and docs-keeper's model job failed. No network."""

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import schedule  # noqa: E402


class ControlCopy(unittest.TestCase):
    def test_every_schedule_loads_from_the_copy(self):
        with tempfile.TemporaryDirectory() as area:
            schedule._copy_control(area)
            control = os.path.join(area, "control")
            code = ("import sys; sys.path.insert(0, 'scripts'); from agentlib import schedules; "
                    "print(len(schedules.load_all('schedules')))")
            done = subprocess.run([sys.executable, "-c", code], cwd=control, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": ""})
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            self.assertEqual(int(done.stdout.strip()), len([n for n in os.listdir(os.path.join(ROOT, "schedules")) if n.endswith(".md")]))


if __name__ == "__main__":
    unittest.main()
