"""The Experiments job asks each case with and without the change, and keeps
nothing that makes another measure worse (control#5434, ticket 4471, as VECTOR
narrowed it on 2026-12-24).

The job (schedules/experiments.md, kind `experiments`) scores each experiment
through `replay.score_experiment`, which asks the gate on every case twice,
with today's rubric and with the change, and decides by
`agentlib/experiments.decide`. These tests drive that path whole and hold it
to two promises:

- paired runs: every case is asked once each way, and a case either answer is
  missing for is left out of both sides, so the two scores are always over the
  same cases;
- a fixed no-regression margin of zero: a change is dropped when it gets even
  one case of the other set wrong that today's rubric gets right, or agrees
  less often with the second reviewer, however much it gains on its own set.

The gate stand-in answers exactly what `replay.ask_gate` can return
(scripts/replay.py:80-96): "approve", "request_changes" or "unavailable".

    python3 -m unittest discover -s tests -p test_experiment_no_regression.py
"""

from __future__ import annotations

import os
import sys
import unittest

import fake_github as fx
from fake_github import CONTROL

from agentlib import experiments, replaycases

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import replay  # noqa: E402

RULE = {"target": "prompts/review.md", "find": "", "replace": "Send back a change whose tests only assert that the code runs.",
        "set": "capability", "should": "catch changes whose tests prove nothing"}
TODAY = "You review a change.\n\nApprove only what the ticket asks for.\n"
GATE_ANSWERS = ("approve", "request_changes", "unavailable")   # replay.ask_gate's only answers


def case(n, set_, second=""):
    return {"id": f"app#{n}", "repo": "app", "issue": n, "pr": 100 + n, "set": set_, "merged_sha": "a" * 40, "base": "b" * 40,
            "first_sha": "c" * 40, "first_base": "d" * 40, "second": second, "merged_at": "2026-11-20"}


def right(c):
    return replaycases.expected(c)[2]


def wrong(c):
    return "approve" if right(c) == "request_changes" else "request_changes"


# Six capability cases and two regression ones: the eight a run replays (experiments.MAX_CASES).
CASES = [case(n, "capability") for n in range(1, 7)] + [case(7, "regression"), case(8, "regression")]


def item(cases, experiment=RULE):
    return {"repo": CONTROL, "issue": 40, "version": experiments.fingerprint(experiment), "experiment": experiment, "today": TODAY,
            "candidate": experiments.apply(TODAY, experiment),
            "cases": [dict(c, shown={"title": "t", "body": "b", "diff": "d", "changed": []}) for c in cases]}


def gate(today: dict, change: dict, asked: list | None = None):
    """A gate that answers `today[id]` with today's rubric and `change[id]`
    with the changed one, and records each question."""
    def ask(cfg, case_, shown, template, key):
        with_change = template != TODAY
        if asked is not None:
            asked.append((case_["id"], with_change))
        answer = (change if with_change else today)[case_["id"]]
        assert answer in GATE_ANSWERS, answer
        return answer
    return ask


def score(cases, today, change, experiment=RULE, asked=None, silent=None):
    return replay.score_experiment(fx.cfg(), {**item(cases, experiment), "silent": silent or {}}, "key", ask=gate(today, change, asked))


def today_misses_own_set(cases, set_="capability"):
    """Today's rubric: every case of `set_` wrong, every other case right."""
    return {c["id"]: wrong(c) if c["set"] == set_ else right(c) for c in cases}


def change_gets_all_right(cases):
    return {c["id"]: right(c) for c in cases}


class EachCaseIsPaired(unittest.TestCase):
    def test_every_case_is_asked_once_with_and_once_without_the_change(self):
        asked = []
        scored = score(CASES, today_misses_own_set(CASES), change_gets_all_right(CASES), asked=asked)
        self.assertEqual(sorted(asked), sorted([(c["id"], False) for c in CASES] + [(c["id"], True) for c in CASES]))
        for c in CASES:
            self.assertLess(asked.index((c["id"], False)), asked.index((c["id"], True)), "today's answer first, then the change's")
        self.assertEqual(scored["numbers"]["cases"], len(CASES))
        self.assertEqual(scored["numbers"]["today"]["answered"], scored["numbers"]["change"]["answered"])

    def test_a_case_missing_either_answer_is_left_out_of_both_sides(self):
        today, change = today_misses_own_set(CASES), change_gets_all_right(CASES)
        today["app#1"] = "unavailable"          # only today's answer is missing
        change["app#8"] = "unavailable"          # only the change's answer is missing
        self.assertEqual(sorted(score(CASES, today, change)["numbers"]["answers"]), [f"app#{n}" for n in range(2, 8)], "neither side keeps a lone answer")
        scored = score(CASES, today, change, silent={"app#1": 2, "app#8": 2})      # the third run without them decides on the rest
        numbers = scored["numbers"]
        self.assertEqual(numbers["cases"], len(CASES) - 2)
        self.assertEqual((numbers["today"]["answered"], numbers["change"]["answered"]), (6, 6))
        self.assertEqual(sum(numbers["four"].values()), 6, "the four paired counts cover the same six cases")
        self.assertNotIn("| app#1 |", scored["card"])
        self.assertNotIn("| app#8 |", scored["card"])


class NothingElseGetsWorse(unittest.TestCase):
    def test_the_control_a_gain_that_breaks_nothing_is_kept(self):
        scored = score(CASES, today_misses_own_set(CASES), change_gets_all_right(CASES))
        self.assertEqual(scored["outcome"], "kept", scored["why"])

    def test_one_other_set_case_lost_drops_it_whatever_it_gains(self):
        change = change_gets_all_right(CASES)
        change["app#7"] = wrong(case(7, "regression"))      # six gained, one regression case newly wrong
        scored = score(CASES, today_misses_own_set(CASES), change)
        self.assertEqual(scored["outcome"], "dropped", scored["why"])
        self.assertEqual(scored["numbers"]["four"]["change"], 6, "it did gain on all six of its own set")
        self.assertIn("1 regression case(s) wrong that today's prompt gets right", scored["why"])
        self.assertIn("**Dropped**", scored["card"])

    def test_a_regression_experiment_that_breaks_a_capability_case_is_dropped(self):
        own = dict(RULE, set="regression")
        cases = [case(n, "regression") for n in range(1, 7)] + [case(7, "capability"), case(8, "capability")]
        change = change_gets_all_right(cases)
        change["app#8"] = wrong(case(8, "capability"))
        scored = score(cases, today_misses_own_set(cases, "regression"), change, experiment=own)
        self.assertEqual(scored["outcome"], "dropped", scored["why"])
        self.assertIn("capability case(s) wrong that today's prompt gets right", scored["why"])

    def test_agreeing_less_with_the_second_reviewer_drops_it(self):
        # The second reviewer sent app#8 back; today's rubric agreed. The change gets
        # its whole set right and app#8 too, but now disagrees with the second reviewer.
        cases = CASES[:7] + [case(8, "regression", second="request_changes")]
        today = today_misses_own_set(cases)
        today["app#8"] = "request_changes"
        scored = score(cases, today, change_gets_all_right(cases))
        self.assertGreater(scored["numbers"]["change"]["right"], scored["numbers"]["today"]["right"])
        self.assertLess(scored["numbers"]["change"]["second_agreed"], scored["numbers"]["today"]["second_agreed"])
        self.assertEqual(scored["outcome"], "dropped", scored["why"])
        self.assertIn("it scores worse on the replayed cases", scored["why"])


if __name__ == "__main__":
    unittest.main()
