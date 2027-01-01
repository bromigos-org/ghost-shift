"""docs/schedules.md tells one story about where the guide and blog writers' plan is written.

"Lab only" says a `lab_only` job's input too long for the lab's model fails the run,
never the gateway's model (scripts/schedule.py, `lab_only_too_long`); the guide and
blog writers' section once said such a plan fell back to another model.
"""

import re
import unittest
from pathlib import Path

from fake_github import taken_copy

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs" / "schedules.md"
JOBS = ("guide-writer", "blog-writer")
# This business's own checkout, decided as tests/test_first_pass_shadow.py does and never from the job files
# themselves: a copy for another business (tests/make_copy.py) drops tests/test_this_business.py and this
# business's schedules/, while here a missing or renamed writer file must fail.
CONTROL_CHECKOUT = (ROOT / "tests" / "test_this_business.py").is_file() and not taken_copy()


def section(text: str, title: str) -> str:
    return text.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


class WritersPlanStaysOnTheLab(unittest.TestCase):
    def setUp(self):
        self.doc = DOC.read_text(encoding="utf-8")
        self.writers = section(self.doc, "The guide and blog writers")

    @unittest.skipUnless(CONTROL_CHECKOUT, "a copy of the engine for another business, without this business's schedules/")
    def test_the_jobs_the_section_describes_are_lab_only(self):
        for job in JOBS:
            head = (ROOT / "schedules" / f"{job}.md").read_text(encoding="utf-8").split("\n---", 1)[0]
            self.assertRegex(head, r"(?m)^lab_only:\s*true\s*$", job)
            self.assertRegex(head, r"(?m)^writer:\s*lab\s*$", job)

    def test_lab_only_section_names_both_writers(self):
        lab_only = section(self.doc, "Lab only")
        for job in JOBS:
            self.assertIn(f"`{job}`", lab_only)

    def test_no_fall_back_for_the_plan(self):
        para = next(ln for ln in self.writers.splitlines() if ln.startswith("What stays lab-only"))
        # Nothing in it may hand the plan to another model when it does not fit.
        self.assertNotRegex(para, r"unless its first request cannot fit")
        self.assertNotRegex(para, r"names the model that wrote it")
        # It says what does happen, and points at the rule.
        self.assertIn("(#lab-only)", para)
        self.assertRegex(para, r"cannot fit the lab model's context fails the run")
        self.assertRegex(para, r"never sent to the gateway's model")

    def test_the_plan_step_says_lab_only(self):
        step = next(ln for ln in self.writers.splitlines() if ln.startswith("1. **Plan, on the lab's model.**"))
        self.assertIn("`lab_only: true`", step)

    def test_the_code_fails_rather_than_routes(self):
        code = (ROOT / "scripts" / "schedule.py").read_text(encoding="utf-8")
        self.assertRegex(code, r"if lab_only and not fits\(first\):\s*\n\s*said = lab_only_too_long")
        self.assertRegex(code, re.escape("if not lab_only and not gateway and cfg.schedule_gateway_model"))


if __name__ == "__main__":
    unittest.main()
