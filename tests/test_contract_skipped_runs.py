"""A test run's summary is read with its real counts (ticket 5379;
agentlib/contract.py `runs`).

The review of control#5320 (pull request #5497) found that a unittest summary
with more than one count, `FAILED (failures=1, skipped=1)`, was read with the
key " skipped" (the space after the comma kept), so its skipped test counted
as 0 and as executed. The summaries here are what Python's own unittest
prints: `test_a_real_red_run_with_a_skip` runs the real interpreter on a real
test file and reads its output.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import contract as C

RED_WITH_SKIP = '''import unittest


class Mixed(unittest.TestCase):
    def test_breaks(self):
        self.assertEqual(1, 2)

    @unittest.skip("not here")
    def test_skips(self):
        pass
'''


class Counts(unittest.TestCase):
    def test_skipped_after_another_count_is_counted(self):
        self.assertEqual(C.runs("Ran 2 tests in 0.001s\n\nFAILED (failures=1, skipped=1)\n"),
                         [{"executed": 1, "skipped": 1, "red": True, "complete": True}])

    def test_skipped_alone_and_first(self):
        self.assertEqual(C.runs("Ran 3 tests in 0.001s\n\nOK (skipped=2)\n"),
                         [{"executed": 1, "skipped": 2, "red": False, "complete": True}])
        self.assertEqual(C.runs("Ran 4 tests in 0.001s\n\nOK (skipped=1, expected failures=1)\n"),
                         [{"executed": 3, "skipped": 1, "red": False, "complete": True}])
        self.assertEqual(C.runs("Ran 4 tests in 0.001s\n\nFAILED (errors=1, skipped=3)\n")[0]["skipped"], 3)

    def test_a_lone_summary_is_not_complete(self):
        self.assertEqual(C.runs("FAILED (failures=1, skipped=1)\n"),
                         [{"executed": 0, "skipped": 1, "red": True, "complete": False}])

    def test_ordinary_output_is_no_run(self):
        for output in ("", "OK\n", "FAILED\n", "the build FAILED (see above)\n", "skipped=2 in prose\n"):
            self.assertEqual(C.runs(output), [], output)

    def test_a_real_red_run_with_a_skip(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "test_mixed.py"), "w") as handle:
                handle.write(RED_WITH_SKIP)
            ran = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", folder, "-p", "test_mixed.py"],
                                 capture_output=True, text=True, timeout=60, cwd=folder)
        self.assertEqual(ran.returncode, 1)
        self.assertIn("FAILED (failures=1, skipped=1)", ran.stderr)
        self.assertEqual(C.runs(ran.stderr), [{"executed": 1, "skipped": 1, "red": True, "complete": True}])


if __name__ == "__main__":
    unittest.main()
