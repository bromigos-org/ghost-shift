"""CI's suite runner (tests/run_suite.sh): faulthandler on, and
the suite once more after a crash (exit 139) only, said in the summary."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "run_suite.sh")
ROOT = os.path.dirname(HERE)


class RunSuite(unittest.TestCase):
    def run_with(self, codes: list[int]) -> tuple[int, str, list[str], str]:
        """The script with a stand-in python3 that exits with `codes` in turn."""
        with tempfile.TemporaryDirectory() as tmp:
            calls, summary = os.path.join(tmp, "calls"), os.path.join(tmp, "summary.md")
            fake = os.path.join(tmp, "python3")
            with open(fake, "w") as handle:
                handle.write("#!/usr/bin/env bash\n"
                             f'if [ "$1" = "-VV" ]; then echo "Python 3.x"; exit 0; fi\n'
                             f'echo "$*" >> "{calls}"\n'
                             f'n=$(wc -l < "{calls}")\n'
                             f'codes=({" ".join(str(c) for c in codes)})\n'
                             'exit "${codes[$((n-1))]}"\n')
            os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
            env = {"PATH": f"{tmp}:{os.environ['PATH']}", "GITHUB_STEP_SUMMARY": summary}
            done = subprocess.run(["bash", SCRIPT, "tests"], capture_output=True, text=True, env=env, timeout=60)
            with open(calls) as handle:
                ran = handle.read().splitlines()
            text = open(summary).read() if os.path.exists(summary) else ""
            return done.returncode, done.stdout, ran, text

    def test_a_crash_runs_the_suite_once_more_and_says_so(self):
        code, out, ran, summary = self.run_with([139, 0])
        self.assertEqual(code, 0)
        self.assertEqual(ran, ["-X faulthandler -m unittest discover -s tests -v"] * 2)
        self.assertIn("::warning::The suite in tests crashed (exit 139", out)
        self.assertIn("crashed (exit 139, a segmentation fault) and was run once more", summary)
        self.assertIn("The second run ended with exit 0.", summary)

    def test_a_second_crash_fails(self):
        code, _out, ran, summary = self.run_with([139, 139])
        self.assertEqual((code, len(ran)), (139, 2))
        self.assertIn("The second run ended with exit 139.", summary)

    def test_a_failed_test_is_never_run_again(self):
        code, _out, ran, summary = self.run_with([1])
        self.assertEqual((code, len(ran), summary), (1, 1, ""))

    def test_every_suite_in_ci_goes_through_it(self):
        for name in ("ci.yml", "lead.yml"):
            with open(os.path.join(ROOT, ".github", "workflows", name)) as handle:
                text = handle.read()
            self.assertNotIn("-m unittest discover", text, name)
            self.assertIn("bash tests/run_suite.sh", text, name)


if __name__ == "__main__":
    unittest.main()
