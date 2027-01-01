"""The scorecard's two kinds of wrong answer (ticket 4264, control#6447;
agentlib/experiments.py `errors`): how many real defects a rubric missed and
how many clean changes it blocked, for today's rubric and for the change, on
the same cases. It reports only: what keeps or drops a change is `decide`,
as before.

    python3 -m unittest discover -s tests -p test_experiment_errors.py
"""

from __future__ import annotations

import json
import os
import sys
import unittest

import fake_github as fx

from agentlib import experiments

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import replay  # noqa: E402

TODAY = "Send a real defect back.\n\nSay what you found.\n"
RULE = "Read the whole diff first."
CHANGE = {"target": "prompts/review.md", "find": "", "replace": RULE, "set": "regression", "should": "Block fewer clean changes."}


def case(n, set_):
    return {"id": f"app#{n}", "repo": "app", "issue": n, "pr": 100 + n, "set": set_, "merged_sha": "a" * 40, "base": "b" * 40,
            "first_sha": "c" * 40, "first_base": "d" * 40, "second": "", "merged_at": "2026-12-20"}


# Two changes that should have gone back (capability) and three that merged clean (regression).
CASES = [case(1, "capability"), case(2, "capability"), case(3, "regression"), case(4, "regression"), case(5, "regression")]


def scored(ask, silent=None):
    item = {"repo": fx.CONTROL, "issue": 6447, "version": experiments.fingerprint(CHANGE), "experiment": CHANGE, "today": TODAY,
            "candidate": experiments.apply(TODAY, CHANGE),
            "cases": [dict(c, shown={"title": "t", "body": "b", "diff": "d", "changed": []}) for c in CASES], "silent": silent or {}}
    return replay.score_experiment(fx.cfg(), item, "key", ask=ask)


class TheCard(unittest.TestCase):
    def test_both_numbers_for_today_and_for_the_change(self):
        # Today's rubric blocks app#3 and app#4, which merged clean; both miss app#2; app#5 got no answer, now for the third run.
        def ask(cfg, case_, shown, template, key):
            if case_["id"] == "app#5":
                return "unavailable"
            blocked = case_["id"] == "app#1" or (case_["id"] in ("app#3", "app#4") and RULE not in template)
            return "request_changes" if blocked else "approve"

        found = scored(ask, silent={"app#5": 2})
        self.assertEqual(found["outcome"], "kept", found["why"])
        self.assertIn("Missed defects (approved, should have gone back): today 1, with the change 1.", found["card"])
        self.assertIn("Unnecessary blocks (sent back, merged clean): today 2, with the change 0.", found["card"])
        self.assertEqual([c["id"] for c in CASES if c["id"] in json.dumps(found["numbers"])], [], "the ledger line names no case")

    def test_a_change_that_misses_more_defects_shows_it_and_is_dropped(self):
        def ask(cfg, case_, shown, template, key):
            return "approve" if RULE in template or case_["set"] == "regression" else "request_changes"

        found = scored(ask)
        self.assertEqual(found["outcome"], "dropped")
        self.assertIn("Missed defects (approved, should have gone back): today 0, with the change 2.", found["card"])


class TheCounts(unittest.TestCase):
    def test_wrong_answers_split_by_what_the_case_should_get(self):
        verdicts = {"app#1": "approve", "app#2": "request_changes", "app#3": "request_changes", "app#4": "approve", "app#9": "approve"}
        self.assertEqual(experiments.errors([*CASES, case(9, "outcome")], verdicts), {"missed_defects": 2, "needless_blocks": 1},
                         "app#5 has no answer and is neither; an approved case that was undone later is a missed defect")


if __name__ == "__main__":
    unittest.main()
