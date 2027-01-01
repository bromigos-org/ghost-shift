"""agentlib/clarity.py: a ticket the system files by itself with no "Done
when", or a blank one, never starts a ghost (control#2265)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import clarity, ticketshape  # noqa: E402
from test_ghost_tickets import proposal  # noqa: E402


class MissingDoneWhen(unittest.TestCase):
    def test_no_done_when_at_all_is_missing(self):
        for item in ({}, {"title": "Parser drops the last line"}, {"acceptance": None}, {"acceptance": 7}, {"acceptance": ["a test"]}, None, "text"):
            self.assertTrue(clarity.missing_done_when(item), item)

    def test_a_blank_done_when_is_missing(self):
        for text in ("", " ", "\n\t  \n", "-", " — ", "…", "...", "__", "*", "`` ``"):
            self.assertTrue(clarity.missing_done_when({"acceptance": text}), repr(text))

    def test_any_done_when_that_says_something_is_not(self):
        for text in ("A file without a final newline parses all its lines; a test says so.", "x", "0", "`pytest -q` passes", " Fertig ",
                     "Готово", "完成"):
            self.assertFalse(clarity.missing_done_when({"acceptance": text}), repr(text))

    def test_the_rule_is_named_after_the_tickets_family(self):
        self.assertEqual(clarity.rule(), "ghost.no-done-when")
        self.assertEqual(clarity.rule(family="ghost"), "ghost.no-done-when")
        self.assertEqual(clarity.rule(scheduled=True, family="schedule"), "schedule.no-done-when")
        self.assertEqual(clarity.rule(family="split"), "split.no-done-when")

    def test_only_intake_may_normalize_missing_and_blank_acceptance(self):
        missing = proposal()
        del missing["acceptance"]
        for entry in (missing, proposal(acceptance=""), proposal(acceptance=" \t\n")):
            with self.subTest(entry=entry):
                self.assertIsNone(ticketshape.check(entry)[0])
                shaped, why, notes = ticketshape.check(entry, allow_empty_acceptance=True)
                self.assertEqual((why, notes), ("", []))
                self.assertEqual(shaped["acceptance"], "")

    def test_intake_normalizes_placeholders_after_validating_text(self):
        for text in ("-", " ... ", "__"):
            with self.subTest(text=text):
                entry = proposal(acceptance=text)
                self.assertEqual(ticketshape.check(entry)[0]["acceptance"], text.strip())
                shaped, why, notes = ticketshape.check(entry, allow_empty_acceptance=True)
                self.assertEqual((why, notes), ("", []))
                self.assertEqual(shaped["acceptance"], "")

    def test_intake_still_refuses_malformed_acceptance_and_other_required_fields(self):
        missing_why = proposal(acceptance="")
        del missing_why["why"]
        for entry in (proposal(acceptance=None), proposal(acceptance=7),
                      proposal(acceptance="x" * (ticketshape.MAX_ACCEPTANCE + 1)),
                      proposal(acceptance="-" * (ticketshape.MAX_ACCEPTANCE + 1)),
                      proposal(acceptance="-\x00-"),
                      missing_why):
            with self.subTest(entry=entry):
                self.assertIsNone(ticketshape.check(entry, allow_empty_acceptance=True)[0])


if __name__ == "__main__":
    unittest.main()
