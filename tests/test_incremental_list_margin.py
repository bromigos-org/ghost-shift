"""The since-list's margin (control#5369). Run 50971353589 of
22 December 2026 (shadow) counted "since-lists 17 same, 1 different, 0 not
compared" with no per-issue read differing. Its log does not say which
repository differed, or how (the tick logged only the cost line's counts),
so the cause is likely, not shown: the open list the tick before read was
behind a change GitHub dates more than LIST_MARGIN (then 15 minutes) before
that list began. The since-list asks for what changed since that list, less
the margin, so it did not carry the change: the merged list kept the old
row, and the whole list of this tick, caught up, had the new one. The lead's
narrowing (Q-423, "margin") widens the margin to 30 minutes.

The stand-in for the since-list is GitHub's own filter: GET
/repos/{owner}/{repo}/issues with `since` gives "only results that were last
updated after the given time" (docs.github.com/en/rest/issues/issues, "List
repository issues", API version 2022-11-28, read 2026-12-24), so an item
dated before `since` is never in it, and every item in it carries its
`number`, `state` and `updated_at` (agentlib/github.py `items_since`)."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)

from agentlib import incremental

# The tick before's whole list began at 04:16:00Z; this tick's at 04:26:00Z.
BEFORE = int(incremental.seconds("2026-12-22T04:16:00Z"))
NOW = BEFORE + 600
OLD = "2026-12-22T01:00:00Z"


def stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def since_list(changes: list[dict], since: str) -> list[dict]:
    """GitHub's since-list: the items updated at or after `since`, newest first."""
    floor = incremental.seconds(since)
    return sorted((c for c in changes if incremental.seconds(c["updated_at"]) >= floor),
                  key=lambda c: c["updated_at"], reverse=True)


def tick(before_open: dict, now_open: dict, changes: list[dict]) -> incremental.Objects:
    """The tick before listed `before_open`, this tick lists `now_open`,
    and `changes` are every item GitHub dates since the morning."""
    earlier = incremental.Objects()
    earlier.note_list("app", [{"number": n, "updated_at": u} for n, u in before_open.items()], BEFORE)
    now = incremental.Objects.load(earlier.dump())
    now.note_list("app", [{"number": n, "updated_at": u} for n, u in now_open.items()], NOW)
    now.compare_list("app", since_list(changes, now.since_for("app")))
    return now


class ListBehind(unittest.TestCase):
    """The tick before's list behind a change GitHub dates 20 minutes
    before that list began: a since-list reaching back only 15 minutes
    missed it."""

    LATE = stamp(BEFORE - 20 * 60)

    def test_a_changed_item_the_list_showed_late_is_the_same(self):
        now = tick({5: OLD, 6: OLD}, {5: self.LATE, 6: OLD}, [{"number": 5, "state": "open", "updated_at": self.LATE}])
        self.assertEqual(now.list_counts, [1, 0, 0], now.list_differing)

    def test_an_item_closed_before_the_list_caught_up_is_the_same(self):
        now = tick({5: OLD, 6: OLD}, {6: OLD}, [{"number": 5, "state": "closed", "updated_at": self.LATE}])
        self.assertEqual(now.list_counts, [1, 0, 0], now.list_differing)

    def test_an_item_opened_before_the_list_caught_up_is_the_same(self):
        now = tick({6: OLD}, {6: OLD, 7: self.LATE}, [{"number": 7, "state": "open", "updated_at": self.LATE}])
        self.assertEqual(now.list_counts, [1, 0, 0], now.list_differing)

    def test_the_since_list_reads_back_thirty_minutes(self):
        now = tick({6: OLD}, {6: OLD}, [])
        self.assertEqual(now.since_for("app"), "2026-12-22T03:46:00Z")
        self.assertEqual(incremental.LIST_MARGIN, 30 * 60)


class StillADifference(unittest.TestCase):
    """The margin hides nothing it does not reach: a list behind by more
    than it, or a change the since-list never gives, still differs."""

    def test_a_list_behind_by_more_than_the_margin_still_differs(self):
        late = stamp(BEFORE - 35 * 60)
        now = tick({5: OLD}, {5: late}, [{"number": 5, "state": "open", "updated_at": late}])
        self.assertEqual(now.list_counts, [0, 1, 0])
        self.assertEqual(now.list_differing, ["app (0 missing, 0 extra, 1 moved)"])

    def test_an_item_gone_with_no_change_still_differs(self):
        now = tick({5: OLD, 6: OLD}, {6: OLD}, [])
        self.assertEqual(now.list_counts, [0, 1, 0])
        self.assertEqual(now.list_differing, ["app (0 missing, 1 extra, 0 moved)"])


if __name__ == "__main__":
    unittest.main()
