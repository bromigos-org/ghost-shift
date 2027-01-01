"""A low score is not a handoff: the draft judge's route report counts low
scores, repairs started and low scores still waiting apart
(agentlib/draftjudge.py; ticket 1967, control#2742).

    python3 -m unittest test_draftjudge_handoff -v      (from tests/)
"""
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import draftjudge as dj

RATES = {"cheap": {"input": 1.0, "output": 4.0}, "strong": {"input": 15.0, "output": 75.0}}
DIFF = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a = 1\n+a = 2\n"


def attempt(ticket, role, model="cheap", merged=False, **extra):
    return dict({"ticket": ticket, "role": role, "model": model,
                 "input_tokens": 1000, "output_tokens": 100, "merged": merged}, **extra)


def handoffs(route):
    return route["low_scores"], route["repairs_started"], route["awaiting_repair"]


class LowScoreIsNotAHandoff(unittest.TestCase):
    def test_a_low_score_with_no_repair_is_waiting_not_handed_off(self):
        after = [attempt("a", "draft"), attempt("a", "judge", score=2)]
        route = dj.compare([], after, RATES)["after"]
        self.assertEqual(handoffs(route), (1, 0, 1))

    def test_a_repair_attempt_is_what_starts_the_handoff(self):
        after = [attempt("a", "draft"), attempt("a", "judge", score=1),
                 attempt("a", "repair", "strong", merged=True)]
        route = dj.compare([], after, RATES)["after"]
        self.assertEqual(handoffs(route), (1, 1, 0))

    def test_an_unreadable_judgement_is_a_low_score(self):
        # judge() escalates a None score, so the report counts it with the low ones.
        after = [attempt("a", "judge", score=None), attempt("b", "judge", score="4"),
                 attempt("c", "judge", score=True)]
        route = dj.compare([], after, RATES)["after"]
        self.assertEqual(handoffs(route), (3, 0, 3))

    def test_a_kept_draft_or_a_judge_record_without_a_score_is_no_low_score(self):
        after = [attempt("a", "draft", merged=True), attempt("a", "judge", score=4),
                 attempt("b", "draft", merged=True), attempt("b", "judge"),
                 attempt("c", "draft", merged=True), attempt("c", "judge", score=3)]
        route = dj.compare([], after, RATES)["after"]
        self.assertEqual(handoffs(route), (0, 0, 0))

    def test_counts_are_per_ticket(self):
        after = [attempt("a", "judge", score=2), attempt("a", "judge", score=1),
                 attempt("a", "repair", "strong"), attempt("a", "repair", "strong"),
                 attempt("b", "judge", score=2),
                 attempt("c", "repair", "strong")]   # repaired without a recorded judgement
        route = dj.compare([], after, RATES)["after"]
        self.assertEqual(handoffs(route), (2, 2, 1))

    def test_a_low_score_on_a_record_with_no_ticket_is_not_counted(self):
        after = [{"role": "judge", "model": "cheap", "input_tokens": 1, "output_tokens": 1, "score": 1}]
        route = dj.compare([], after, RATES)["after"]
        self.assertEqual(handoffs(route), (0, 0, 0))


class VerdictWording(unittest.TestCase):
    def test_a_low_score_verdict_says_no_repair_has_started(self):
        verdict = dj.judge(DIFF, lambda diff, rubric: ("2", {"model": "cheap", "input_tokens": 1, "output_tokens": 1}))
        self.assertTrue(verdict.escalate)
        self.assertIn("below 3", verdict.reason)
        self.assertIn("no repair started", verdict.reason)

    def test_an_unreadable_score_verdict_says_no_repair_has_started(self):
        verdict = dj.judge(DIFF, lambda diff, rubric: ("looks fine", {"model": "cheap", "input_tokens": 1, "output_tokens": 1}))
        self.assertEqual((verdict.score, verdict.escalate), (None, True))
        self.assertIn("no readable score", verdict.reason)
        self.assertIn("no repair started", verdict.reason)

    def test_an_unjudged_diff_verdict_says_no_repair_has_started(self):
        for diff in ("", "+" * (dj.MAX_DIFF + 1)):
            verdict = dj.judge(diff, lambda d, rubric: ("5", None))
            self.assertTrue(verdict.escalate)
            self.assertIn("no repair started", verdict.reason)


if __name__ == "__main__":
    unittest.main()
