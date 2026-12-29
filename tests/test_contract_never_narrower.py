"""A contract is never narrower than the issue (control#1456, GS-548;
docs/how-it-works.md, "The contract's checks").

From 2026-12-03 to 2026-12-10 the shift doctor filed "the contract narrows
the issue" as friction 15 times: writers delivered one repository's part of
a two-repository ticket, or left a closed file's part out of the contract,
and the gate turned each down round after round. Every writer's brief now
says the same thing: a closed file's part is a line the ready patch
delivers; a part this run cannot deliver stops the run with "Needs a split:"
for VECTOR; only the system's record narrows an issue. The gate is told a
ready-patch line is not narrowing, and to name the part a narrower contract
leaves out."""

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def prompt(name: str) -> str:
    with open(os.path.join(ROOT, "prompts", name), encoding="utf-8") as handle:
        return handle.read()


class EveryWriter(unittest.TestCase):
    def test_a_first_run_never_writes_a_narrower_contract(self):
        for name in ("work-new.md", "work-new.gpt.md"):
            text = prompt(name)
            with self.subTest(name):
                self.assertIn("never narrower than the issue", text)
                self.assertIn("`delivered by: ready patch for <path>`", text)
                self.assertIn('"Needs a split:"', text)
                # Its own ask is not a record that narrows the issue (brodec#738: Q-119, Q-130).
                self.assertIn("`ask` or `consult`", text)

    def test_a_fix_stops_for_a_split_instead_of_arguing_it(self):
        for name in ("work-round.md", "work-fix.md"):
            text = prompt(name)
            with self.subTest(name):
                self.assertIn("the contract narrows the issue", text)
                self.assertIn('"Needs a split:"', text)
                self.assertIn("do not amend the part away", text)

    def test_the_rule_comes_before_any_code(self):
        # The first run finds the part before it changes code: a pull request
        # with half the issue costs review rounds and lands nothing.
        text = prompt("work-new.md")
        self.assertLess(text.index("never narrower than the issue"), text.index("1. Read the repository's own instructions first"))


class TheGate(unittest.TestCase):
    def test_a_ready_patch_line_is_not_narrowing_and_a_narrower_contract_names_the_part(self):
        text = prompt("review.md")
        self.assertIn("A contract line that says a ready patch delivers it is not narrower", text)
        self.assertIn("name the part of the issue it leaves out and where that part belongs", text)


if __name__ == "__main__":
    unittest.main()
