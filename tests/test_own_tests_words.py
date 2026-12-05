"""The writer's instructions say what the checks do. A ghost
stopped as blocked on test files its own ticket had added, because every
work prompt called "existing test files" read-only, while the checks
(scripts/work.py `check_bundle`, `own_tests`) hold read-only only the test
files on the default branch: one this ticket's own work added is the
change's own (docs/security.md).

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import glob
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class OwnTestsWords(unittest.TestCase):
    def prompts(self):
        found = sorted(glob.glob(os.path.join(ROOT, "prompts", "work-*.md")))
        self.assertGreaterEqual(len(found), 5)
        return {os.path.basename(p): open(p, encoding="utf-8").read() for p in found}

    def test_every_work_prompt_says_a_tickets_own_tests_are_its_own(self):
        for name, text in self.prompts().items():
            self.assertNotIn("existing test file", text, name)
            self.assertIn("test files on the default branch", text, name)
            self.assertIn("this ticket's own work added", text, name)
            self.assertIn("yours to change", text, name)

    def test_the_checks_still_do_what_the_words_say(self):
        with open(os.path.join(ROOT, "scripts", "work.py"), encoding="utf-8") as handle:
            code = handle.read()
        self.assertIn('if kind == "tests" and not on_main(path):', code, "a test file not on the default branch is the change's own")
        self.assertIn('result["own_tests"].append(path)', code)


if __name__ == "__main__":
    unittest.main()
