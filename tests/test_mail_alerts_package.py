"""Run the urgent mail alerts suite (agents/alerts) from CI's unit job."""

import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class UrgentMailAlerts(unittest.TestCase):
    @unittest.skipUnless((ROOT / "agents" / "alerts").is_dir(), "engine copies omit business packages")
    def test_urgent_mail_alerts_suite(self):
        run = subprocess.run(
            [sys.executable, "-m", "unittest", "agents.alerts.test_alerts"],
            cwd=ROOT, capture_output=True, text=True, timeout=240,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
