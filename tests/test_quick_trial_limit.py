"""The quick lane's lab-first trial (the pilot): its stop limit
is the baseline's starts per merge raised by `keep_within_pct`, worked out
from the baseline's own starts and merges, before any rounding. Raising the
already-rounded starts per merge (2.33 for 7 starts over 3 merges) gave a
limit of 2.796 instead of 2.8, so a trial exactly at the limit was stopped.
The trial and baseline here come from quicktrial.measure on Runs ledger
lines, as the planner reads them. No network."""

from __future__ import annotations

import unittest
from datetime import timedelta

import fake_github  # noqa: F401  (puts scripts/ on the path)
from fake_github import NOW
from agentlib import quicktrial


def _ledger(first_issue: int, tickets: list, since):
    """Start and merge lines for tickets given as (starts, merged), each
    ticket's starts an hour apart, all on the quick lane."""
    runs, merged = [], []
    for n, (count, did_merge) in enumerate(tickets):
        issue = first_issue + n
        at = since + timedelta(hours=n * 10)
        for k in range(count):
            runs.append({"kind": "start", "repo": "app", "issue": issue, "at": at + timedelta(hours=k),
                         "family": "lab", "why": "lane:quick"})
        if did_merge:
            merged.append({"repo": "app", "issue": issue, "at": at + timedelta(hours=count)})
    return runs, merged


class PilotLimit(unittest.TestCase):
    def measured(self, tickets, first_issue, since):
        runs, merged = _ledger(first_issue, tickets, since)
        return quicktrial.measure(runs, merged, since, since + timedelta(days=5), NOW)

    def test_the_increase_is_applied_before_rounding(self):
        # Baseline: 7 starts over 3 merges (2.333..., shown as 2.33).
        base = self.measured([(3, True), (2, True), (2, True)], 1, NOW - timedelta(days=40))
        self.assertEqual((base["starts"], base["merged"], base["starts_per_merge"]), (7, 3, 2.33))
        # Trial: 14 starts over 5 merges, exactly 2.8 = 7/3 * 1.2.
        trial = self.measured([(3, True), (3, True), (3, True), (3, True), (2, True)], 100, NOW - timedelta(days=20))
        self.assertEqual((trial["starts"], trial["merged"], trial["starts_per_merge"]), (14, 5, 2.8))
        # The two lines above only guard the setup. What makes this case the
        # bug: the rounded baseline raised by 20% is under the trial, so a limit
        # taken from it stops the trial; the exact one (7/3 * 1.2 = 2.8) keeps it.
        self.assertLess(base["starts_per_merge"] * 1.2, trial["starts_per_merge"])
        self.assertEqual(quicktrial.verdict(trial, base, 20), "keep")

    def test_the_exact_limit_is_the_boundary(self):
        # Counts as measure records them: baseline 7/3, 20% allowed, limit 2.8.
        base = {"starts": 7, "merged": 3, "starts_per_merge": 2.33}
        self.assertEqual(quicktrial.verdict({"starts": 28, "merged": 10, "starts_per_merge": 2.8}, base, 20), "keep")
        self.assertEqual(quicktrial.verdict({"starts": 281, "merged": 100, "starts_per_merge": 2.81}, base, 20), "stop")
        self.assertEqual(quicktrial.verdict({"starts": 279, "merged": 100, "starts_per_merge": 2.79}, base, 20), "keep")
        # 0% allowed: a trial at exactly the baseline's 7/3 is kept, one over it stops.
        self.assertEqual(quicktrial.verdict({"starts": 14, "merged": 6, "starts_per_merge": 2.33}, base, 0), "keep")
        self.assertEqual(quicktrial.verdict({"starts": 15, "merged": 6, "starts_per_merge": 2.5}, base, 0), "stop")

    def test_just_over_the_exact_limit_still_stops(self):
        base = self.measured([(3, True), (2, True), (2, True)], 1, NOW - timedelta(days=40))
        # 29 starts over 10 merges: 2.9, over 2.8.
        trial = self.measured([(3, True)] * 9 + [(2, True)], 100, NOW - timedelta(days=20))
        self.assertEqual((trial["starts"], trial["merged"]), (29, 10))
        self.assertEqual(quicktrial.verdict(trial, base, 20), "stop")

    def test_a_baseline_without_its_counts_uses_its_starts_per_merge(self):
        # An older ledger line may hold only the rounded figure: it still decides.
        trial = {"starts": 3, "merged": 2, "starts_per_merge": 1.5}
        self.assertEqual(quicktrial.verdict(trial, {"starts_per_merge": 1.3}, 20), "keep")
        self.assertEqual(quicktrial.verdict(trial, {"starts_per_merge": 1.2}, 20), "stop")


if __name__ == "__main__":
    unittest.main()
