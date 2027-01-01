"""The draft judge and the cost of each route (agentlib/draftjudge.py;
ticket 1885, control#2223).

    python3 -m unittest test_draftjudge -v      (from tests/)
"""
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import draftjudge as dj

RATES = {"cheap": {"input": 1.0, "output": 4.0}, "strong": {"input": 15.0, "output": 75.0}}
DIFF = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a = 1\n+a = 2\n"


def adapter(answer, usage=None):
    calls = []

    def ask(diff, rubric):
        calls.append((diff, rubric))
        return answer, usage or {"model": "cheap", "input_tokens": 1000, "output_tokens": 10}
    ask.calls = calls
    return ask


class Score(unittest.TestCase):
    def test_reads_the_score_forms(self):
        for answer, want in (("4", 4), ("1\n", 1), ("Score: 5", 5), ("score = 3/5", 3),
                             ("2 / 5\nthe tests do not cover the new branch", 2)):
            self.assertEqual(dj.score(answer), want, answer)

    def test_refuses_anything_else(self):
        for answer in ("", "   ", "0", "6", "10", "4.5", "four", "3 or 4", "I think 4",
                       "\n\nnothing", None, 4, ["4"]):
            self.assertIsNone(dj.score(answer), repr(answer))

    def test_answer_past_the_limit_padded_with_spaces_is_refused(self):
        # The score parser alone would read "4": only the length check refuses it.
        within = "4" + " " * (dj.MAX_ANSWER - 1)
        self.assertEqual(dj.score(within), 4)
        self.assertIsNone(dj.score("4" + " " * dj.MAX_ANSWER))
        self.assertIsNone(dj.score(" " * dj.MAX_ANSWER + "4"))

    def test_only_the_raw_first_line_holds_the_score(self):
        # A blank or prose first line is not a score, even with one further down.
        for answer in ("\n4", "  \n4", "\n\nScore: 5", "my verdict:\n4"):
            self.assertIsNone(dj.score(answer), repr(answer))

    def test_a_second_standalone_score_is_refused(self):
        for answer in ("5\n1", "5\n\nScore: 1", "4/5\nthe tests are thin\n2", "3\n3"):
            self.assertIsNone(dj.score(answer), repr(answer))

    def test_a_score_followed_by_prose_is_read(self):
        for answer, want in (("4\nthe tests cover 3 of 5 branches", 4),
                             ("Score: 2\n\nmissing the second acceptance line", 2),
                             ("5\nscore 1 would be unfair here", 5)):
            self.assertEqual(dj.score(answer), want, repr(answer))

    def test_escalates_below_three(self):
        self.assertEqual([dj.escalate(n) for n in (1, 2, 3, 4, 5)], [True, True, False, False, False])
        self.assertTrue(dj.escalate(None))


class Judge(unittest.TestCase):
    def test_a_good_score_keeps_the_draft(self):
        ask = adapter("4")
        verdict = dj.judge(DIFF, ask)
        self.assertEqual((verdict.score, verdict.escalate), (4, False))
        self.assertEqual(ask.calls, [(DIFF, dj.RUBRIC)])
        self.assertEqual(verdict.usage["model"], "cheap")

    def test_a_low_score_escalates(self):
        verdict = dj.judge(DIFF, adapter("2"))
        self.assertEqual((verdict.score, verdict.escalate), (2, True))
        self.assertIn("below 3", verdict.reason)

    def test_an_unreadable_answer_escalates_and_keeps_its_usage(self):
        verdict = dj.judge(DIFF, adapter("looks fine to me"))
        self.assertEqual((verdict.score, verdict.escalate), (None, True))
        self.assertIsNotNone(verdict.usage)

    def test_empty_or_oversized_diff_escalates_without_a_call(self):
        for diff in ("", "  \n", None, "+" * (dj.MAX_DIFF + 1)):
            ask = adapter("5")
            verdict = dj.judge(diff, ask)
            self.assertEqual((verdict.score, verdict.escalate, verdict.usage), (None, True, None))
            self.assertEqual(ask.calls, [])

    def test_the_rubric_is_a_one_to_five_scale_as_data(self):
        self.assertEqual(sorted(n for n, _ in dj.RUBRIC), [1, 2, 3, 4, 5])
        self.assertTrue(all(isinstance(words, str) and words for _, words in dj.RUBRIC))


def attempt(ticket, role, model, tokens_in, tokens_out, merged=False):
    return {"ticket": ticket, "role": role, "model": model,
            "input_tokens": tokens_in, "output_tokens": tokens_out, "merged": merged}


class Cost(unittest.TestCase):
    def test_prices_a_call_from_its_usage(self):
        self.assertAlmostEqual(dj.cost(attempt("t", "draft", "strong", 1_000_000, 100_000), RATES), 22.5)
        self.assertIsNone(dj.cost(attempt("t", "draft", "unknown", 1, 1), RATES))
        self.assertIsNone(dj.cost(attempt("t", "draft", "cheap", -1, 1), RATES))
        self.assertIsNone(dj.cost(attempt("t", "draft", "cheap", True, 1), RATES))
        self.assertIsNone(dj.cost({"model": "cheap", "input_tokens": 1}, RATES))

    def test_an_invalid_rate_leaves_the_call_unpriced(self):
        for bad in (-1.0, float("nan"), float("inf"), float("-inf"), "nan", "inf", True, None, "x"):
            for side in ("input", "output"):
                rates = {"cheap": {"input": 1.0, "output": 4.0}}
                rates["cheap"][side] = bad
                self.assertIsNone(dj.cost(attempt("t", "draft", "cheap", 1000, 100), rates),
                                  f"{side}={bad!r}")
        self.assertEqual(dj.cost(attempt("t", "draft", "free", 1000, 100),
                                 {"free": {"input": 0, "output": 0}}), 0.0)

    def test_compares_cost_per_merged_change_with_the_judge_and_failures_counted(self):
        before = [attempt("a", "draft", "strong", 100_000, 10_000, merged=True),    # 2.25
                  attempt("b", "draft", "strong", 100_000, 10_000),                 # 2.25, not merged
                  attempt("b", "draft", "strong", 100_000, 10_000, merged=True)]    # 2.25
        after = [attempt("a", "draft", "cheap", 100_000, 10_000),                   # 0.14
                 attempt("a", "judge", "cheap", 100_000, 1_000),                    # 0.104
                 attempt("a", "repair", "strong", 100_000, 10_000, merged=True),    # 2.25
                 attempt("b", "draft", "cheap", 100_000, 10_000, merged=True),      # 0.14
                 attempt("b", "judge", "cheap", 100_000, 1_000)]                    # 0.104
        report = dj.compare(before, after, RATES)
        self.assertEqual(report["before"]["merged"], 2)
        self.assertAlmostEqual(report["before"]["per_merged_usd"], 3.375)
        self.assertAlmostEqual(report["after"]["total_usd"], 2.738)
        self.assertAlmostEqual(report["after"]["judge_usd"], 0.208)
        self.assertAlmostEqual(report["after"]["per_merged_usd"], 1.369)
        self.assertAlmostEqual(report["after"]["judge_share"], round(0.208 / 2.738, 4))
        self.assertAlmostEqual(report["saving"], round(1 - 1.369 / 3.375, 4))

    def test_an_unpriced_attempt_leaves_the_route_without_a_figure(self):
        before = [attempt("a", "draft", "strong", 1000, 100, merged=True)]
        after = [attempt("a", "draft", "mystery", 1000, 100, merged=True),
                 attempt("a", "review", "cheap", 1000, 100)]
        report = dj.compare(before, after, RATES)
        self.assertEqual(report["after"]["unpriced"], 2)
        self.assertIsNone(report["after"]["per_merged_usd"])
        self.assertIsNone(report["saving"])

    def test_a_merged_ticket_counts_even_when_its_attempt_cannot_be_priced(self):
        after = [attempt("a", "draft", "cheap", 1000, 100, merged=True),
                 attempt("b", "draft", "mystery", 1000, 100, merged=True)]
        route = dj.compare([], after, RATES)["after"]
        self.assertEqual((route["merged"], route["unpriced"]), (2, 1))
        self.assertIsNone(route["per_merged_usd"])

    def test_the_saving_comes_from_unrounded_costs(self):
        # Before: 0.4 microdollars per merge, which rounds to 0.0 at six places.
        before = [attempt("a", "draft", "strong", 0, 0, merged=True),
                  attempt("a", "judge", "tiny", 4, 0)]
        after = [attempt("a", "draft", "tiny", 1, 0, merged=True)]
        rates = {"strong": {"input": 15.0, "output": 75.0}, "tiny": {"input": 0.1, "output": 0.1}}
        report = dj.compare(before, after, rates)
        self.assertEqual(report["before"]["per_merged_usd"], 0.0)
        self.assertAlmostEqual(report["saving"], 0.75)
        # Small costs that round differently: 1.4e-6 against 0.6e-6 per merge.
        before = [attempt("a", "draft", "tiny", 14, 0, merged=True)]
        after = [attempt("a", "draft", "tiny", 6, 0, merged=True)]
        self.assertAlmostEqual(dj.compare(before, after, rates)["saving"], round(1 - 6 / 14, 4))

    def test_no_merged_change_has_no_cost_per_merge(self):
        report = dj.compare([attempt("a", "draft", "cheap", 10, 10)], [], RATES)
        self.assertIsNone(report["before"]["per_merged_usd"])
        self.assertIsNone(report["after"]["per_merged_usd"])
        self.assertIsNone(report["saving"])


if __name__ == "__main__":
    unittest.main()
