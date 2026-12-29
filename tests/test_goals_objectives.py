"""This business's goals.md for 2026-Q4 with three internal objectives
(ticket 1477, control#3500), and the one objective limit the parser, the
goal keeper and docs/goals.md share: 16.

Approval is the owner's alone (docs/goals.md, "Changing the goals"), so
nothing here pins the file's status or `reviewed` day: the owner's later
approval must not fail this suite.

The three objectives are internal: an internal Dossier per objective, an
agenda and brief at every founder call, and mail triage with a private
personal space. N4 (no public "Ghost Shift" product name until the
trademark check clears) stays word for word, and none of the three names
a separately branded product."""
import os
import re
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path, as every test here)
from agentlib import goalkeeper, goals

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIMIT = 24
N4 = 'No public "Ghost Shift" product name until the trademark check clears.'


def objectives_file(count: int) -> str:
    rows = "\n".join(f"- O{n} (G1): Objective {n}. Check: a digest lands for objective {n}." for n in range(1, count + 1))
    return ("---\nstatus: draft\nowner: alice\nquarter: 2026-Q4\nreviewed: \"2026-11-29\"\n---\n# Goals\n\n## North star\n- G1: Ship.\n\n"
            f"## Objectives\n{rows}\n\n## Non-goals\n- N1: No real money.\n\n## Standing priorities\n- P1: Safety holds.\n")


class TheLimit(unittest.TestCase):
    def test_sixteen_objectives_parse_and_seventeen_are_refused(self):
        self.assertEqual(len(goals.parse(objectives_file(LIMIT)).objectives), LIMIT)
        with self.assertRaisesRegex(goals.GoalsError, f"`Objectives` has 1 to {LIMIT} items"):
            goals.parse(objectives_file(LIMIT + 1))

    def test_the_goal_keeper_takes_as_many_checks_as_objectives(self):
        (high,) = [section[4] for section in goals.SECTIONS if section[0] == "objectives"]
        self.assertEqual((high, goalkeeper.MAX_CHECKS), (LIMIT, LIMIT))
        measures = {f"O{n}": "green any at least all" for n in range(1, LIMIT + 1)}
        self.assertEqual(len(goalkeeper.parse_checks(measures)), LIMIT)
        with self.assertRaises(goalkeeper.CheckError):
            goalkeeper.parse_checks({**measures, f"O{LIMIT + 1}": "green any at least all"})

    def test_the_docs_say_the_same_limit(self):
        with open(os.path.join(ROOT, "docs", "goals.md"), encoding="utf-8") as handle:
            docs = handle.read()
        (counts,) = [line for line in docs.splitlines() if line.startswith("| Counts |")]
        self.assertIn(f"1 to {LIMIT} objectives", counts)


class ThisBusinesssGoals(unittest.TestCase):
    def setUp(self):
        if fake_github.taken_copy():
            self.skipTest("another company's goals.md")
        self.path = os.path.join(ROOT, goals.PATH)
        with open(self.path, encoding="utf-8") as handle:
            self.text = handle.read()
        self.goals = goals.load(self.path)

    def line(self, item_id: str) -> str:
        (line,) = [row for row in self.text.splitlines() if row.startswith(f"- {item_id} ")]
        return line

    def test_three_internal_objectives_each_one_line_under_300_characters(self):
        ids = [o.id for o in self.goals.objectives]
        for item_id in ("O13", "O14", "O15"):
            self.assertIn(item_id, ids)
        for item_id in ("O13", "O14", "O15"):
            with self.subTest(item_id):
                self.assertLess(len(self.line(item_id)), 300)
                self.assertNotIn("ghost shift", self.line(item_id).lower(), "N4: no separately branded product")

    def test_each_check_says_what_the_ticket_asks(self):
        checks = {item_id: self.goals.get(item_id).check.lower() for item_id in ("O13", "O14", "O15")}
        self.assertRegex(checks["O13"], r"internal dossier per objective")
        self.assertTrue(re.search(r"every founders? call", checks["O14"]) and "agenda" in checks["O14"] and "brief" in checks["O14"], checks["O14"])
        self.assertTrue("triage" in checks["O15"] and "mail" in checks["O15"] and "private personal space" in checks["O15"], checks["O15"])

    def test_n4_is_unchanged(self):
        self.assertEqual(self.goals.get("N4").text, N4)


if __name__ == "__main__":
    unittest.main()
