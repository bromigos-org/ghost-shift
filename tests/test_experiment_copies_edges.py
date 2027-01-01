"""The copy check, the effect record and removals at their edges (control#5504;
agentlib/experiments.py): a removal that trades one right case for another
is dropped; a case's changed file is a copy whatever its name looks like;
a PascalCase name from a case's code and a short quoted string are copies;
and a scorecard row without both verdicts still renders.

    python3 -m unittest discover -s tests -p test_experiment_copies_edges.py
"""

from __future__ import annotations

import os
import sys
import unittest

import fake_github as fx

from test_experiment_copies import CASES, REMOVE, RULE, TODAY, case, item

from agentlib import experiments

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import replay  # noqa: E402


class ARemovalMayNotTradeCases(unittest.TestCase):
    def test_a_removal_that_fixes_one_case_and_breaks_another_is_dropped(self):
        today = {"app#1": "request_changes", "app#2": "approve", "app#3": "approve", "app#4": "approve"}
        without = dict(today, **{"app#1": "approve", "app#2": "request_changes"})   # app#1 broke, app#2 fixed: same total
        outcome, why = experiments.decide(CASES, today, without, "all", removal=True)
        self.assertEqual(outcome, "dropped", why)
        self.assertIn("app#1", why)

    def test_the_trade_through_the_replay_is_dropped_too(self):
        def ask(cfg, case_, shown, template, key):
            removed = "without a test" not in template
            if case_["id"] == "app#1":
                return "approve" if removed else "request_changes"
            if case_["id"] == "app#2":
                return "request_changes" if removed else "approve"
            return "approve"
        scored = replay.score_experiment(fx.cfg(), item(REMOVE), "key", ask=ask)
        self.assertEqual(scored["outcome"], "dropped", scored["why"])
        self.assertEqual((scored["effects"]["app#1"], scored["effects"]["app#2"]), ("broke", "fixed"))


class ChangedFilesAreCopiesByName(unittest.TestCase):
    CASES = CASES + [case(5, "capability", changed=("deploy/Dockerfile", "lib/a.py"), diff="+FROM base\n")]

    def test_an_extensionless_or_short_changed_file_name_is_a_copy(self):
        for text, token in (("Send back any change to a Dockerfile that pins nothing.", "Dockerfile"),
                            ("Look hard at a.py in every change.", "a.py"),
                            ("Refuse edits under deploy/Dockerfile.", "deploy/Dockerfile")):
            self.assertIn(token, experiments.copied(dict(RULE, replace=text), self.CASES, TODAY), text)

    def test_a_short_name_inside_another_word_is_no_copy(self):
        self.assertEqual(experiments.copied(dict(RULE, replace="Check data.pyc caches and the main branch."), self.CASES, TODAY), [])

    def test_a_rule_naming_a_changed_dockerfile_is_dropped_before_any_case_is_asked(self):
        planted = dict(RULE, replace="Send back any change to a Dockerfile that pins nothing.")
        scored = replay.score_experiment(fx.cfg(), item(planted, cases=self.CASES), "key", ask=lambda *a: self.fail("the gate was asked"))
        self.assertEqual(scored["outcome"], "dropped")
        self.assertIn("Dockerfile", scored["why"])


class LowercaseToolsAndTheRubricsOwnNames(unittest.TestCase):
    CASES = CASES + [case(8, "capability", changed=("bin/ledgerctl", "lib/a.py"), diff="+exec ledger\n")]

    def test_a_lowercase_extensionless_changed_file_is_a_copy(self):
        planted = dict(RULE, replace="Send back any change to ledgerctl without a test.")
        self.assertIn("ledgerctl", experiments.copied(planted, self.CASES, TODAY))
        scored = replay.score_experiment(fx.cfg(), item(planted, cases=self.CASES), "key", ask=lambda *a: self.fail("the gate was asked"))
        self.assertEqual(scored["outcome"], "dropped")
        self.assertIn("ledgerctl", scored["why"])

    def test_a_two_letter_changed_file_is_a_copy_before_replay(self):
        cases = CASES + [case(9, "capability", changed=("bin/uv",), diff="+exec uv sync\n")]
        planted = dict(RULE, replace="Send back a change that calls uv without pinning it.")
        self.assertIn("uv", experiments.copied(planted, cases, TODAY))
        scored = replay.score_experiment(fx.cfg(), item(planted, cases=cases), "key", ask=lambda *a: self.fail("the gate was asked"))
        self.assertEqual(scored["outcome"], "dropped")
        self.assertIn("`uv`", scored["why"])

    def test_the_rubric_exempts_a_file_only_when_it_names_that_file(self):
        rubric = TODAY + "\nNever commit data.pyc caches.\n"
        planted = dict(RULE, replace="Look hard at a.py in every change.")
        self.assertIn("a.py", experiments.copied(planted, self.CASES, rubric), "data.pyc does not name a.py")
        named = TODAY + "\nLook at a.py whenever it changes.\n"
        self.assertNotIn("a.py", experiments.copied(planted, self.CASES, named), "a rubric that names a.py already has it")


class DistinctiveNamesAndShortQuotes(unittest.TestCase):
    CASES = CASES + [case(6, "regression", diff="+class InvoiceRetrier:\n", body='The log said "E1042" twice.')]

    def test_a_pascalcase_name_from_a_cases_code_is_a_copy(self):
        self.assertIn("InvoiceRetrier", experiments.copied(dict(RULE, replace="Watch any InvoiceRetrier change."), self.CASES, TODAY))

    def test_a_short_quoted_string_from_a_case_is_a_copy(self):
        self.assertIn("E1042", experiments.copied(dict(RULE, replace='Refuse a change that logs "E1042".'), self.CASES, TODAY))

    def test_a_pascalcase_word_only_in_a_cases_prose_is_no_copy(self):
        cases = CASES + [case(7, "regression", body="Pushed to GitHub after review.")]
        self.assertEqual(experiments.copied(dict(RULE, replace="A change GitHub cannot build is sent back."), cases, TODAY), [])


class TheScorecardWithoutAVerdict(unittest.TestCase):
    def test_a_case_without_both_verdicts_renders_with_a_dash(self):
        card = experiments.scorecard("agents", 40, RULE, "dropped", "why", CASES[:2], {"app#1": "approve"}, {"app#1": "approve", "app#2": "approve"})
        self.assertIn("| app#2 | capability | request_changes | - | approve | - |", card)
        self.assertIn("| app#1 | capability | request_changes | approve | approve | none |", card)


if __name__ == "__main__":
    unittest.main()
