"""agentlib/fairturns.py: equally urgent items take turns by
repository; nothing else moves."""

import unittest
from datetime import datetime, timedelta, timezone

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from agentlib import fairturns  # noqa: E402

T0 = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)


def item(ref: str, repo: str, tier: int = 1, exempt: bool = False) -> dict:
    return {"ref": ref, "repo": repo, "tier": tier, "exempt": exempt}


def rotate(rows, last=None):
    return [r["ref"] for r in fairturns.rotate(rows, lambda r: r["tier"], lambda r: r["repo"], last or {}, exempt=lambda r: r["exempt"])]


class LastTurns(unittest.TestCase):
    def test_the_newest_line_of_each_repository_and_the_ledger_order_breaks_a_tie(self):
        lines = [{"repo": "a", "at": T0}, {"repo": "b", "at": T0}, {"repo": "a", "at": T0 - timedelta(hours=1)}]
        turns = fairturns.last_turns(lines)
        self.assertEqual(turns, {"a": (T0, 0), "b": (T0, 1)})
        self.assertLess(turns["a"], turns["b"], "written at the same moment: the earlier line is the older turn")

    def test_a_members_hand_over_and_unreadable_lines_are_no_turn_of_the_lead(self):
        lines = [{"repo": "a", "at": T0, "by": "nick"}, {"repo": "", "at": T0}, {"repo": "b", "at": None}, {"repo": "c", "at": T0}]
        self.assertEqual(fairturns.last_turns(lines), {"c": (T0, 3)})


class Rotate(unittest.TestCase):
    def test_equals_alternate_starting_with_the_repository_never_served(self):
        rows = [item("A1", "a"), item("A2", "a"), item("A3", "a"), item("B1", "b"), item("B2", "b")]
        self.assertEqual(rotate(rows), ["A1", "B1", "A2", "B2", "A3"], "both never served: the first in the order starts")
        self.assertEqual(rotate(rows, {"a": (T0, 0)}), ["B1", "A1", "B2", "A2", "A3"], "b never served goes first")
        self.assertEqual(rotate(rows, {"a": (T0, 5), "b": (T0, 4)}), ["B1", "A1", "B2", "A2", "A3"], "b served longer ago")
        self.assertEqual(rotate(rows, {"a": (T0 - timedelta(minutes=1), 9), "b": (T0, 0)}), ["A1", "B1", "A2", "B2", "A3"])

    def test_only_a_run_of_the_same_tier_is_rotated(self):
        rows = [item("A1", "a", 0), item("A2", "a", 0), item("B1", "b", 1), item("A3", "a", 1), item("B2", "b", 2), item("A4", "a", 2)]
        self.assertEqual(rotate(rows, {"b": (T0 - timedelta(hours=1), 0), "a": (T0, 1)}), ["A1", "A2", "B1", "A3", "B2", "A4"])
        self.assertEqual(rotate(rows, {"a": (T0 - timedelta(hours=1), 0), "b": (T0, 1)}), ["A1", "A2", "A3", "B1", "A4", "B2"])

    def test_an_exempt_item_keeps_its_place_and_splits_the_run(self):
        rows = [item("A1", "a"), item("A2", "a"), item("P", "a", exempt=True), item("B1", "b"), item("B2", "b"), item("A3", "a")]
        self.assertEqual(rotate(rows, {"a": (T0, 1), "b": (T0, 0)}), ["A1", "A2", "P", "B1", "A3", "B2"])

    def test_a_short_window_goes_first_and_only_for_its_size(self):
        rows = [item("A1", "a"), item("A2", "a"), item("A3", "a"), item("B1", "b"), item("B2", "b"), item("B3", "b")]
        out = fairturns.rotate(rows, lambda r: r["tier"], lambda r: r["repo"], {"a": (T0, 0)}, ahead={"a": 2})
        self.assertEqual([r["ref"] for r in out], ["A1", "A2", "B1", "A3", "B2", "B3"], "a's two first, then turns, b's first")
        split = [item("A1", "a", 0), item("B1", "b", 0), item("A2", "a", 1), item("A3", "a", 1), item("B2", "b", 1)]
        out = fairturns.rotate(split, lambda r: r["tier"], lambda r: r["repo"], {}, ahead={"a": 2})
        self.assertEqual([r["ref"] for r in out], ["A1", "B1", "A2", "A3", "B2"], "the budget is over all runs: one used in each")

    def test_two_short_windows_take_turns_too(self):
        rows = [item(f"A{k}", "a") for k in range(4)] + [item(f"B{k}", "b") for k in range(4)]
        out = fairturns.rotate(rows, lambda r: r["tier"], lambda r: r["repo"], {}, ahead={"a": 4, "b": 4})
        self.assertEqual([r["ref"] for r in out][:4], ["A0", "B0", "A1", "B1"], "one after the other, a would take every shared place")
        out = fairturns.rotate(rows, lambda r: r["tier"], lambda r: r["repo"], {}, ahead={"a": 1, "b": 3})
        self.assertEqual([r["ref"] for r in out], ["A0", "B0", "B1", "B2", "A1", "B3", "A2", "A3"], "each only for its size, then the turns")

    def test_a_lone_repository_keeps_its_own_order(self):
        rows = [item(f"A{k}", "a") for k in range(5)]
        self.assertEqual(rotate(rows, {"b": (T0 - timedelta(days=1), 0)}), [f"A{k}" for k in range(5)])

    def test_no_row_lost_or_doubled(self):
        rows = [item(f"{repo}{k}", repo, tier=k % 3, exempt=k == 7) for k in range(12) for repo in ("a", "b", "c")]
        out = fairturns.rotate(rows, lambda r: r["tier"], lambda r: r["repo"], {}, exempt=lambda r: r["exempt"])
        self.assertEqual(sorted(map(id, out)), sorted(map(id, rows)))
        self.assertEqual(rotate([]), [])


if __name__ == "__main__":
    unittest.main()
