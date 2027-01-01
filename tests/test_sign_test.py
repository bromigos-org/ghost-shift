"""The paired sign test (agentlib/signtest.py; control#5493):
from the wins and losses of a change over today's prompt on the same cases
(ties dropped), the one-sided binomial p-value that the change is no better
than a coin flip, and how many pairs differed.

    python3 -m unittest discover -s tests -p test_sign_test.py
"""

import sys
import unittest
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agentlib.signtest import sign_test  # noqa: E402


def tail(wins: int, losses: int) -> Fraction:
    """P(X >= wins) for X ~ Binomial(wins + losses, 1/2), by brute force over
    every outcome sequence: an independent reference for small n."""
    n = wins + losses
    hits = sum(1 for seq in range(2 ** n) if bin(seq).count("1") >= wins)
    return Fraction(hits, 2 ** n)


class Values(unittest.TestCase):
    def test_all_wins_is_one_over_two_to_the_n(self):
        result = sign_test(6, 0)
        self.assertEqual(result["differing"], 6)
        self.assertEqual(result["p_value"], 1 / 64)

    def test_textbook_tail(self):
        # 8 wins and 2 losses: (C(10,8) + C(10,9) + C(10,10)) / 1024 = 56/1024.
        result = sign_test(8, 2)
        self.assertEqual(result["differing"], 10)
        self.assertAlmostEqual(result["p_value"], 56 / 1024, places=15)

    def test_even_split_is_above_a_half(self):
        # Equal wins and losses is no evidence: the tail includes the middle term.
        result = sign_test(5, 5)
        self.assertAlmostEqual(result["p_value"], 638 / 1024, places=15)  # (252+210+120+45+10+1)/1024
        self.assertGreater(result["p_value"], 0.5)

    def test_all_losses_is_one(self):
        self.assertEqual(sign_test(0, 7)["p_value"], 1.0)

    def test_no_differing_pairs_proves_nothing(self):
        self.assertEqual(sign_test(0, 0), {"wins": 0, "losses": 0, "differing": 0, "p_value": 1.0})

    def test_five_clean_wins_still_under_alpha(self):
        # Why a minimum of differing pairs is needed beside alpha: 5 of 5 gives p = 1/32 < 0.05.
        self.assertEqual(sign_test(5, 0)["p_value"], 1 / 32)

    def test_matches_brute_force_for_small_counts(self):
        for wins in range(0, 9):
            for losses in range(0, 9):
                with self.subTest(wins=wins, losses=losses):
                    self.assertAlmostEqual(sign_test(wins, losses)["p_value"], float(tail(wins, losses)), places=15)

    def test_more_wins_never_raises_the_p_value(self):
        for n in range(1, 30):
            values = [sign_test(w, n - w)["p_value"] for w in range(n + 1)]
            self.assertEqual(values, sorted(values, reverse=True), n)

    def test_large_counts_match_an_independent_reference(self):
        # Reference values from SciPy 1.18.1, scipy.stats.binom.sf(wins - 1, n, 0.5), computed
        # once outside this repository on 2026-12-24 (SciPy is not a dependency here):
        #   binom.sf(59, 100, 0.5)   = 0.028443966820490448
        #   binom.sf(599, 1000, 0.5) = 1.364232078032974e-10
        # SciPy works in floating point, so agreement is held to a relative 1e-12, not exactly.
        for wins, losses, scipy_sf in ((60, 40, 0.028443966820490448), (600, 400, 1.364232078032974e-10)):
            with self.subTest(wins=wins, losses=losses):
                result = sign_test(wins, losses)
                self.assertEqual(result["differing"], wins + losses)
                self.assertAlmostEqual(result["p_value"] / scipy_sf, 1.0, delta=1e-12)

    def test_large_counts_match_a_pmf_recurrence(self):
        # A second, exact reference that uses no binomial coefficients: walk the
        # probability mass down from P(X = n) = 1/2^n with P(X = k-1) = P(X = k) * k / (n-k+1).
        n, wins = 1000, 600
        mass, total = Fraction(1, 2 ** n), Fraction(0)
        for k in range(n, wins - 1, -1):
            total += mass
            mass = mass * k / (n - k + 1)
        self.assertEqual(sign_test(wins, n - wins)["p_value"], float(total))

    def test_three_wins_one_loss_and_its_mirror(self):
        # Asymmetric on purpose: swapped arguments would give 15/16, not 5/16.
        result = sign_test(3, 1)
        self.assertEqual(set(result), {"wins", "losses", "differing", "p_value"})
        self.assertEqual((result["differing"], result["p_value"]), (4, 5 / 16))
        mirror = sign_test(1, 3)
        self.assertEqual((mirror["differing"], mirror["p_value"]), (4, 15 / 16))


class Refusals(unittest.TestCase):
    def test_negative_counts(self):
        for wins, losses in ((-1, 3), (3, -1)):
            with self.subTest(wins=wins, losses=losses), self.assertRaises(ValueError):
                sign_test(wins, losses)

    def test_non_integers(self):
        for wins, losses in ((2.5, 1), (2, "1"), (None, 0), (True, 0), (1, False)):
            with self.subTest(wins=wins, losses=losses), self.assertRaises(TypeError):
                sign_test(wins, losses)


if __name__ == "__main__":
    unittest.main()
