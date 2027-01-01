"""An experiment must learn a rule, not its own test cases (control#5504,
ticket 4623; agentlib/experiments.py, docs/schedules.md "The experiments").

A candidate reviewer rule whose text names what only the replay cases have
(a changed file, an identifier, a quoted string, a case's ticket) is dropped
before the gate is asked about any case; each replayed case records whether
the rule changed the gate's outcome; and a rule can be put up for removal,
kept only when taking it out is no worse anywhere.

    python3 -m unittest discover -s tests -p test_experiment_copies.py
"""

from __future__ import annotations

import json
import os
import sys
import unittest

import fake_github as fx
from fake_github import CONTROL

from agentlib import experiments

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import replay  # noqa: E402

TODAY = ("You review a change.\n\nApprove only what the ticket asks for.\n\n"
         "Send back a change that edits `prompts/review.md` without a test.\n")
RULE = {"target": "prompts/review.md", "find": "", "replace": "Send back a change whose tests only assert that the code runs.",
        "set": "capability", "should": "catch changes whose tests prove nothing"}
REMOVE = {"target": "prompts/review.md", "find": "Send back a change that edits `prompts/review.md` without a test.\n", "replace": "",
          "set": "all", "should": "show the rule is not needed"}


def case(n, set_, changed=("app/billing.py",), diff="+def charge_card(amount):\n", body="Charge the card once."):
    return {"id": f"app#{n}", "repo": "app", "issue": n, "pr": 100 + n, "set": set_, "merged_sha": "a" * 40, "base": "b" * 40,
            "first_sha": "c" * 40, "first_base": "d" * 40, "second": "", "merged_at": "2026-11-20",
            "shown": {"title": f"Ticket {n}", "body": body, "diff": diff, "changed": list(changed)}}


CASES = [case(1, "capability"), case(2, "capability", changed=("web/cart_view.tsx",), diff="+const cartTotal = 0\n"),
         case(3, "regression"), case(4, "regression")]


def item(experiment, cases=CASES, today=TODAY):
    return {"repo": CONTROL, "issue": 40, "version": experiments.fingerprint(experiment), "experiment": experiment, "today": today,
            "candidate": experiments.apply(today, experiment), "cases": cases}


class TheCopyCheck(unittest.TestCase):
    def test_a_rule_that_copies_a_cases_file_name_is_dropped_before_any_case_is_asked(self):
        planted = dict(RULE, replace="Send back any change to app/billing.py that adds no test.")
        self.assertIn("app/billing.py", experiments.copied(planted, CASES, TODAY))
        scored = replay.score_experiment(fx.cfg(), item(planted), "key", ask=lambda *a: self.fail("the gate was asked"))
        self.assertEqual(scored["outcome"], "dropped")
        self.assertIn("app/billing.py", scored["why"])
        self.assertIn("copies", scored["why"])
        self.assertEqual(scored["numbers"]["cases"], 0)
        self.assertEqual(scored["numbers"]["copied"], 1)
        self.assertNotIn("app/billing.py", json.dumps(scored["numbers"]), "the line names no case's material")

    def test_copies_of_a_base_name_an_identifier_a_quoted_string_or_a_cases_ticket_are_found(self):
        for text, token in (("Look hard at billing.py.", "billing.py"),
                            ("A change to charge_card needs a test.", "charge_card"),
                            ("Watch cartTotal in every view.", "cartTotal"),
                            ("Refuse a change whose ticket says \"Charge the card once\".", "Charge the card once"),
                            ("Remember app#2 and refuse its kind.", "app#2")):
            self.assertIn(token, experiments.copied(dict(RULE, replace=text), CASES, TODAY), text)

    def test_an_ordinary_rule_and_one_naming_what_todays_rubric_already_names_are_not_copies(self):
        self.assertEqual(experiments.copied(RULE, CASES, TODAY), [])
        rubric_named = dict(RULE, replace="A change to `prompts/review.md` is scored on the replay suite first.")
        cases = CASES + [case(5, "capability", changed=("prompts/review.md",))]
        self.assertEqual(experiments.copied(rubric_named, cases, TODAY), [], "today's rubric names it, so it is not the cases' alone")
        self.assertEqual(experiments.copied(dict(RULE, replace="Check util_helpers.py closely."), CASES, TODAY), [],
                         "a name no case has is no copy")

    def test_an_ordinary_rule_still_replays_every_case_twice(self):
        asked = []

        def ask(cfg, case_, shown, template, key):
            asked.append(case_["id"])
            return "request_changes" if "Send back a change whose tests" in template and case_["set"] == "capability" else "approve"
        scored = replay.score_experiment(fx.cfg(), item(RULE), "key", ask=ask)
        self.assertEqual(len(asked), 8)
        self.assertEqual(scored["outcome"], "kept", scored["why"])
        self.assertEqual(scored["numbers"]["copied"], 0)


class TheEffectRecord(unittest.TestCase):
    def test_each_case_says_whether_the_rule_changed_its_effect(self):
        def ask(cfg, case_, shown, template, key):
            changed = "Send back a change whose tests" in template
            if case_["id"] == "app#1":
                return "request_changes" if changed else "approve"
            return "approve"
        scored = replay.score_experiment(fx.cfg(), item(RULE), "key", ask=ask)
        self.assertEqual(scored["effects"], {"app#1": "fixed", "app#2": "none", "app#3": "none", "app#4": "none"})
        self.assertIn("| Effect |", scored["card"])
        self.assertIn("| app#1 | capability | request_changes | approve | request_changes | fixed |", scored["card"])
        self.assertIn("| app#3 | regression | approve | approve | approve | none |", scored["card"])
        self.assertEqual(scored["numbers"]["changed"], 1)
        self.assertFalse([c["id"] for c in CASES if c["id"] in json.dumps(scored["numbers"])], "the line names no case")

    def test_a_case_the_rule_breaks_says_broke(self):
        self.assertEqual(experiments.effects(CASES, {"app#3": "approve", "app#1": "approve"}, {"app#3": "request_changes", "app#1": "approve"}),
                         {"app#3": "broke", "app#1": "none"})


class TheRemoval(unittest.TestCase):
    def test_a_removal_parses_and_takes_the_text_out(self):
        text = "## Experiment\n\n```json\n" + json.dumps(REMOVE) + "\n```\n"
        self.assertEqual(experiments.parse(text), REMOVE)
        self.assertTrue(experiments.removes(REMOVE))
        self.assertFalse(experiments.removes(RULE))
        self.assertNotIn("without a test", experiments.apply(TODAY, REMOVE))
        self.assertIsNone(experiments.parse(text.replace(json.dumps(REMOVE), json.dumps(dict(REMOVE, find="")))),
                          "nothing to find and nothing to add is no experiment")

    def test_removal_is_kept_when_it_is_no_worse_anywhere_and_dropped_when_it_loses_a_case(self):
        same = {c["id"]: ("request_changes" if c["set"] == "capability" else "approve") for c in CASES}
        outcome, why = experiments.decide(CASES, same, dict(same), "all", removal=True)
        self.assertEqual(outcome, "kept", why)
        self.assertEqual(experiments.decide(CASES, same, dict(same), "all")[0], "dropped", "an addition must still get more right")
        lost = dict(same, **{"app#1": "approve"})
        self.assertEqual(experiments.decide(CASES, same, lost, "all", removal=True)[0], "dropped")

    def test_the_replay_of_a_removal_is_scored_as_one(self):
        templates = []

        def ask(cfg, case_, shown, template, key):
            templates.append(template)
            return "request_changes" if case_["set"] == "capability" else "approve"
        scored = replay.score_experiment(fx.cfg(), item(REMOVE), "key", ask=ask)
        # Every case was asked with today's rubric and with the rule taken out.
        self.assertEqual(len(templates), 2 * len(CASES))
        self.assertEqual(sum(1 for t in templates if "without a test" in t), len(CASES))
        self.assertEqual(sum(1 for t in templates if "without a test" not in t), len(CASES))
        # The same verdicts on both sides: an addition would be dropped for gaining nothing; the removal is kept.
        self.assertEqual(scored["outcome"], "kept", scored["why"])
        self.assertTrue(scored["numbers"]["removal"])
        self.assertEqual(scored["numbers"]["changed"], 0)
        addition = dict(RULE, set="all")
        self.assertEqual(replay.score_experiment(fx.cfg(), item(addition), "key", ask=ask)["outcome"], "dropped")

    def test_a_removal_that_loses_a_case_in_the_replay_is_dropped(self):
        def ask(cfg, case_, shown, template, key):
            if case_["id"] == "app#1" and "without a test" not in template:
                return "approve"
            return "request_changes" if case_["set"] == "capability" else "approve"
        scored = replay.score_experiment(fx.cfg(), item(REMOVE), "key", ask=ask)
        self.assertEqual(scored["outcome"], "dropped", scored["why"])
        self.assertEqual(scored["effects"]["app#1"], "broke")


if __name__ == "__main__":
    unittest.main()
