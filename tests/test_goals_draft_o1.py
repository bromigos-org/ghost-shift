"""The owner's draft for O1: count every filing after the first for the same
finding as one O1 engine failure.

goals.md is the owner's alone (docs/goals.md, "Changing the goals"), so the
draft lives in docs/goal-drafts/o1-repeat-filings.md: the one line to add,
O1 as it would read, and the `goals_edit` the owner's yes would apply. Held
here to goals.md through the engine's own goals-draft code
(agentlib/goalsdraft.py): the file it makes parses, and only O1's check
changes, by exactly the line the draft proposes.

Every check holds both for goals.md as it stands and for goals.md once the
owner's yes has landed the line, so approving the draft never breaks this
test. When the spent draft is deleted, this test skips: the two retire
together."""
import json
import os
import re
import unittest
from datetime import date

from fake_github import own_business, taken_copy
from agentlib import goals, goalsdraft

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DRAFT = os.path.join(ROOT, "docs", "goal-drafts", "o1-repeat-filings.md")
LINE = "Count every filing after the first for the same finding as one O1 engine failure."
TODAY = date(2026, 12, 15)


def blocks(text: str, kind: str) -> list[str]:
    return [body.strip() for body in re.findall(rf"^```{kind}\n(.*?)^```$", text, re.S | re.M)]


def o1_check(text: str) -> str:
    """O1's check as goals.md's own line says it."""
    (line,) = [row for row in text.splitlines() if row.startswith("- O1 (")]
    return line.split(" Check: ", 1)[1]


class O1RepeatFilingsDraft(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.path.exists(DRAFT):
            raise unittest.SkipTest("the O1 draft is spent and deleted; this test goes with it")
        if own_business().org != "bromigos-org" or taken_copy():
            raise unittest.SkipTest("the O1 draft is for this business's goals.md")

    def setUp(self):
        with open(DRAFT, encoding="utf-8") as handle:
            self.draft = handle.read()
        with open(os.path.join(ROOT, goals.PATH), encoding="utf-8") as handle:
            current = handle.read()
        (body,) = blocks(self.draft, "json")
        self.edit = goalsdraft.parse_edit(body)
        (self.added, self.o1) = blocks(self.draft, "text")
        # goals.md as it stands, and as it reads once the owner's yes lands the draft.
        self.states = {"as it stands": current, "after the owner's yes": goalsdraft.apply(self.edit, current, TODAY)}

    def base(self, text: str) -> str:
        """O1's check without the draft's line: the check the draft was written against."""
        check = goals.parse(text).get("O1").check
        return check[: -len(self.added)].rstrip() if check.endswith(self.added) else check

    def gains_exactly(self, edit: dict, text: str, added: str) -> bool:
        return o1_check(goalsdraft.apply(edit, text, TODAY)) == f"{self.base(text)} {added}"

    def test_the_proposed_addition_is_the_lead_s_line_on_one_line(self):
        self.assertEqual(self.added, LINE)
        self.assertNotIn("\n", self.added)

    def test_the_edit_changes_only_o1s_check(self):
        self.assertEqual(self.edit, {"action": "change", "id": "goals", "item": "O1", "check": self.edit["check"]})
        for state, text in self.states.items():
            with self.subTest(state):
                before = {item.id: item for item in goals.parse(text).items()}
                after = {item.id: item for item in goals.parse(goalsdraft.apply(self.edit, text, TODAY)).items()}
                self.assertEqual(set(before), set(after))
                for item_id, item in before.items():
                    if item_id != "O1":
                        self.assertEqual(after[item_id], item, item_id)
                self.assertEqual((after["O1"].text, after["O1"].goal), (before["O1"].text, before["O1"].goal))

    def test_o1s_check_gains_exactly_the_line(self):
        # The draft's stated line (its first text block), not the edit's own
        # string, is held to what the engine makes from goals.md.
        for state, text in self.states.items():
            with self.subTest(state):
                self.assertTrue(self.gains_exactly(self.edit, text, self.added))
                self.assertLessEqual(len(o1_check(goalsdraft.apply(self.edit, text, TODAY))), goals.MAX_TEXT)

    def test_an_edit_that_does_not_add_exactly_the_line_is_caught(self):
        for state, text in self.states.items():
            base = self.base(text)
            for wrong in (base, f"{base} {LINE[:-1]}", f"{LINE} {base}", f"{base} Repeat filings count as engine failures.", LINE):
                with self.subTest(state, wrong=wrong):
                    edit = goalsdraft.parse_edit(json.dumps({"goals_edit": 1, "action": "change", "id": "O1", "check": wrong}))
                    self.assertFalse(self.gains_exactly(edit, text, LINE))

    def test_o1_as_it_would_read_is_what_the_edit_makes(self):
        for state, text in self.states.items():
            with self.subTest(state):
                made = goals.parse(goalsdraft.apply(self.edit, text, TODAY))
                self.assertEqual(self.o1, made.get("O1").line())


if __name__ == "__main__":
    unittest.main()
