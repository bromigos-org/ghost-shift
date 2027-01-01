"""Check the two check modules in fresh interpreters, as either first import."""

import subprocess
import sys
import unittest
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


class FrictionImports(unittest.TestCase):
    def assert_independent_import(self, first, other):
        code = (
            f"import agentlib.{first}\n"
            "import sys\n"
            f"if 'agentlib.{other}' in sys.modules:\n"
            f"    raise SystemExit('{first} loaded {other}')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=SCRIPTS, capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_doctor_imports_independently(self):
        self.assert_independent_import("doctor", "friction")

    def test_friction_imports_independently(self):
        self.assert_independent_import("friction", "doctor")
