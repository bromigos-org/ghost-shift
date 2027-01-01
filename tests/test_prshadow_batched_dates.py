"""The pull requests' shadow judges a branch's pull requests read from the
Plan's GraphQL batch (agentlib/batchreads.py, github.parse_issue_reads),
which carries no `updated_at`, by the dates that batch does carry
(control#6375).

On 2026-12-25 tick run 51791306066 read 64 pull request events from the bus
at 13:23:51 and planned from 13:24:01. bromigOS#896, the pull request of
`agent/issue-875`, was opened in those seconds (its hand-off was written at
13:23:54). The Plan's read of that branch, answered by the batch, gained the
pull request (`+1 item`), and the tick counted it `prs_differ=1` instead of
`late`: the batch's answer gives each pull request's `created_at`,
`closed_at` and `merged_at`, but no `updated_at`, so the shadow had nothing
to date the change by. The answers here are made by the real parser from a
GraphQL answer of the query's shape (agentlib/github.py `_BRANCH_PULLS`)."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from agentlib import github  # noqa: E402
from test_prshadow import NOW, T0, bus, event, stamp, tick  # noqa: E402

BRANCH = "agent/issue-3"


def node(number=12, created=T0 - 86400, closed=None, merged=None, sha="a" * 40, state="OPEN"):
    """One pull request as the batch's GraphQL query answers it (`_BRANCH_PULLS`)."""
    return {"number": number, "state": state, "createdAt": stamp(created), "closedAt": stamp(closed) if closed else None,
            "mergedAt": stamp(merged) if merged else None, "headRefName": BRANCH, "headRefOid": sha,
            "headRepositoryOwner": {"login": "acme"}, "headRepository": {"nameWithOwner": "acme/app"},
            "author": {"__typename": "Bot", "login": "bromigos-agent"}, "labels": {"nodes": [{"name": "agent"}]}}


def batched(*nodes):
    """The branch's pull requests as the batch hands them to the planner: the real parser's output."""
    data = {"data": {"repository": {"b0": {"pageInfo": {"hasNextPage": False}, "nodes": list(nodes)}}}}
    return github.parse_issue_reads(data, "acme", [], [BRANCH])["pulls"][BRANCH]


READS = (lambda gh: gh.pulls_for_branch("acme", "app", BRANCH),)


def judged(before, after, document):
    """The tick before read `before`, this tick reads `after`: the shadow's counts."""
    carried, _client, _got = tick({("pulls_for_branch", "app", BRANCH, "all"): before}, now=T0, reads=READS)
    objects, _client, _got = tick({("pulls_for_branch", "app", BRANCH, "all"): after}, carried.dump(), document, reads=READS)
    return objects.pulls.counts


class BatchedDates(unittest.TestCase):
    def test_the_batch_carries_no_updated_at(self):
        self.assertNotIn("updated_at", batched(node())[0], "else the shadow would have had a date to judge by")

    def test_a_pull_request_opened_after_the_bus_was_read_is_late(self):
        """2026-12-25 13:24, bromigOS agent/issue-875: an empty list, then one pull request opened after the bus was read."""
        counts = judged([], batched(node(created=NOW - 30)), bus(fetched=NOW - 60))
        self.assertEqual((counts["late"], counts["differ"]), (1, 0))

    def test_closed_or_merged_after_the_bus_was_read_is_late(self):
        counts = judged(batched(node()), batched(node(state="CLOSED", closed=NOW - 30)), bus(fetched=NOW - 60))
        self.assertEqual((counts["late"], counts["differ"]), (1, 0))
        counts = judged(batched(node()), batched(node(state="MERGED", closed=NOW - 30, merged=NOW - 30)), bus(fetched=NOW - 60))
        self.assertEqual((counts["late"], counts["differ"]), (1, 0))

    def test_a_change_dated_before_the_bus_was_read_still_differs(self):
        """Opened well before the bus was read, with no event on it: that is the difference the count is for."""
        counts = judged([], batched(node(created=T0 + 60)), bus(fetched=NOW - 60))
        self.assertEqual((counts["differ"], counts["late"]), (1, 0))

    def test_a_push_the_batch_cannot_date_still_differs(self):
        """A new head commit moves none of the dates the batch carries: nothing says it came late."""
        counts = judged(batched(node()), batched(node(sha="b" * 40)), bus(fetched=NOW - 60))
        self.assertEqual((counts["differ"], counts["late"]), (1, 0))

    def test_an_event_on_the_bus_is_still_moved(self):
        counts = judged([], batched(node(created=T0 + 60)), bus([event(at=T0 + 60)]))
        self.assertEqual((counts["moved"], counts["differ"], counts["late"]), (1, 0, 0))

    def test_nothing_changed_is_same(self):
        counts = judged(batched(node()), batched(node()), bus(fetched=NOW - 60))
        self.assertEqual((counts["same"], counts["differ"]), (1, 0))


if __name__ == "__main__":
    unittest.main()
