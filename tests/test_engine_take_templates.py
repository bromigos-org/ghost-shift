"""The real engine take brings schedule templates into a company missing them."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fake_github import BUSINESS

ROOT = Path(__file__).resolve().parents[1]
SCHEDULE_TEMPLATES = Path("templates/schedules")


def template_bytes(directory):
    return {path.relative_to(directory): path.read_bytes()
            for path in directory.rglob("*") if path.is_file()}


class TakeTemplates(unittest.TestCase):
    def test_takes_every_schedule_template_byte_for_byte(self):
        expected = template_bytes(ROOT / SCHEDULE_TEMPLATES)
        self.assertTrue(expected, "the engine must have schedule templates")
        # The company-copy suite also runs without a Git checkout.
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                              capture_output=True, text=True, timeout=30)
        commit = head.stdout.strip() if head.returncode == 0 else "0" * 40

        with tempfile.TemporaryDirectory(prefix="engine-take-templates-") as tmp:
            control = Path(tmp) / "control"
            (control / "schedules").mkdir(parents=True)
            (control / "business.yml").write_text(BUSINESS, encoding="utf-8")
            self.assertFalse((control / "templates").exists())

            take = subprocess.run(
                [sys.executable, "scripts/engine.py", "take", "--into", str(control),
                 "--commit", commit],
                cwd=ROOT, capture_output=True, text=True, timeout=600,
            )
            self.assertEqual(take.returncode, 0, take.stdout + take.stderr)
            actual = template_bytes(control / SCHEDULE_TEMPLATES)
            self.assertEqual(set(actual), set(expected))
            for path, content in expected.items():
                with self.subTest(template=path):
                    self.assertEqual(actual[path], content)
