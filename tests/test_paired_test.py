"""The paired test for a scout's experiment (agentlib/pairedtest.py): at least 6 replay cases where the two prompts differ, an exact
one-sided sign test at p < 0.05 on the experiment's own set, and no
significant loss on the rest; reported, never deciding the job's outcome.

    python3 -m unittest discover -s tests -p test_paired_test.py
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import pairedtest  # noqa: E402


def four(both=0, today=0, change=0, neither=0):
    return {"both": both, "today": today, "change": change, "neither": neither}


class SignTest(unittest.TestCase):
    def test_exact_binomial_tail(self):
        # P(X >= k) for X ~ Binomial(n, 1/2), worked by hand.
        self.assertAlmostEqual(pairedtest.sign_p(6, 0), 1 / 64)
        self.assertAlmostEqual(pairedtest.sign_p(5, 0), 1 / 32)
        self.assertAlmostEqual(pairedtest.sign_p(6, 1), 8 / 128)
        self.assertAlmostEqual(pairedtest.sign_p(7, 1), 9 / 256)
        self.assertAlmostEqual(pairedtest.sign_p(0, 3), 1.0)
        self.assertEqual(pairedtest.sign_p(0, 0), 1.0)

    def test_refuses_a_negative_count(self):
        with self.assertRaises(ValueError):
            pairedtest.sign_p(-1, 2)


class Gates(unittest.TestCase):
    def test_fewer_than_six_differing_is_dropped_however_lopsided(self):
        found = pairedtest.judge(four(both=3, change=5))
        self.assertEqual((found["outcome"], found["differing"]), ("drop", 5))
        self.assertIn("fewer than 6", found["why"])

    def test_six_differing_but_not_significant_is_dropped(self):
        found = pairedtest.judge(four(change=5, today=1, both=2))
        self.assertEqual(found["differing"], 6)
        self.assertEqual(found["outcome"], "drop")
        self.assertAlmostEqual(found["p"], 7 / 64)

    def test_six_of_six_is_kept(self):
        found = pairedtest.judge(four(change=6, both=2))
        self.assertEqual(found["outcome"], "keep")
        self.assertAlmostEqual(found["p"], 1 / 64)

    def test_a_significant_loss_on_the_other_cases_drops_it(self):
        found = pairedtest.judge(four(change=7), four(today=5))
        self.assertEqual(found["outcome"], "drop")
        self.assertIn("loses significantly", found["why"])
        self.assertEqual(pairedtest.judge(four(change=7), four(today=4))["outcome"], "keep")


class Basis(unittest.TestCase):
    def test_the_own_set_split_is_preferred_over_the_whole(self):
        numbers = {"four": four(change=7), "paired": {"own": four(change=4), "other": four(change=3)}}
        found = pairedtest.rescore(numbers)
        self.assertEqual((found["basis"], found["differing"], found["outcome"]), ("own set", 4, "drop"))

    def test_the_whole_counts_when_no_split(self):
        found = pairedtest.rescore({"four": four(change=7, both=1)})
        self.assertEqual((found["basis"], found["outcome"]), ("all replayed cases", "keep"))

    def test_malformed_counts_are_not_trusted(self):
        self.assertIsNone(pairedtest.four_of({"both": 1, "today": 0, "change": True, "neither": 0}))
        self.assertIsNone(pairedtest.four_of({"both": 1, "today": 0, "change": 2}))
        self.assertEqual(pairedtest.rescore({"four": {"change": 9}})["basis"], "scores")

    def test_scores_alone_decide_when_every_split_agrees(self):
        # 5 against 3 of 8: at most 2 more right, so fewer than 6 could ever differ in its favour enough.
        found = pairedtest.rescore({"cases": 8, "today": {"right": 3, "answered": 8}, "change": {"right": 5, "answered": 8}})
        self.assertEqual((found["basis"], found["outcome"]), ("scores", "drop"))

    def test_scores_alone_keep_when_every_split_keeps(self):
        # 7 against 0 of 7: the only split is 7 gained, none lost.
        found = pairedtest.rescore({"cases": 7, "today": {"right": 0, "answered": 7}, "change": {"right": 7, "answered": 7}})
        self.assertEqual((found["outcome"], found["differing"]), ("keep", 7))

    def test_scores_alone_say_cant_tell_when_splits_disagree(self):
        # 8 against 2 of 10 allows 6 gained / 0 lost (keep), 7/1 (p = 9/256, keep) and 8/2 (p = 56/1024, drop).
        found = pairedtest.rescore({"cases": 10, "today": {"right": 2, "answered": 10}, "change": {"right": 8, "answered": 10}})
        self.assertEqual(found["outcome"], "can't tell")

    def test_unreadable_numbers(self):
        found = pairedtest.rescore({})
        self.assertEqual((found["outcome"], found["differing"]), ("can't tell", None))


class DigestLine(unittest.TestCase):
    def test_digest_line_names_the_differing_cases_and_p(self):
        line = pairedtest.digest_line({"four": four(change=4, today=1, both=3)})
        self.assertIn("5 differing case(s)", line)
        self.assertIn("p = 0.1875", line)
        self.assertIn("would drop it", line)

    def test_digest_line_without_numbers_says_so(self):
        self.assertIn("not computed", pairedtest.digest_line({}))


if __name__ == "__main__":
    unittest.main()
