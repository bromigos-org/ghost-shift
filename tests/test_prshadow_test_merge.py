"""A pull request's test merge commit moves without a `pull_request` event
(ticket 3441, control#4335).

GitHub's REST reference for "Get a pull request"
(https://docs.github.com/en/rest/pulls/pulls#get-a-pull-request, API
version 2022-11-28, read 2026-12-19): "When you get, create, or edit a pull
request, GitHub creates a merge commit to test whether the pull request can
be automatically merged into the base branch", and "Before merging a pull
request, the merge_commit_sha attribute holds the SHA of the test merge
commit". When the default branch moves, the next read of the pull request
rebuilds that commit and `merge_commit_sha` changes. A push to the base
branch sends a `push` event, never a `pull_request` one, so the bus has
nothing for it. On 2026-12-17 the tick's shadow counted two such `pull`
reads as `differ` (runs 49990388857 and 49981050180)."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from agentlib import prshadow  # noqa: E402
from test_prshadow import T0, answers, bus, pull, tick  # noqa: E402

BEFORE = "1" * 40
AFTER = "2" * 40


def open_pull(test_merge=BEFORE, **more):
    """An open pull request as GitHub gives it: its test merge commit, not yet mergeable-checked."""
    return pull(merge_commit_sha=test_merge, merged_at=None, merged=False, **more)


class TestMerge(unittest.TestCase):
    def test_the_test_merge_commit_is_left_out_of_the_digest(self):
        projected = prshadow.project(open_pull(BEFORE))
        self.assertNotIn("merge_commit_sha", projected, "the test merge commit is not part of what is compared")
        self.assertEqual(projected["head"]["sha"], "abc", "the head commit (a push) still is")
        self.assertEqual(prshadow.digest(open_pull(BEFORE)), prshadow.digest(open_pull(AFTER)))

    def test_what_a_pull_request_event_says_still_counts(self):
        self.assertNotEqual(prshadow.digest(open_pull()), prshadow.digest(open_pull(sha="def")), "a push (synchronize)")
        self.assertNotEqual(prshadow.digest(open_pull()), prshadow.digest(open_pull(title="Another")), "an edit (edited)")
        merged = pull(merge_commit_sha=AFTER, merged_at="2026-12-17T06:00:00Z", merged=True, state="closed")
        self.assertNotEqual(prshadow.digest(open_pull()), prshadow.digest(merged), "a merge (closed)")

    def test_a_rebuilt_test_merge_is_same_not_differ(self):
        carried, _client, _got = tick(answers({("pull", "app", 12): open_pull(BEFORE)}), now=T0)
        objects, client, got = tick(answers({("pull", "app", 12): open_pull(AFTER)}), carried.dump(), bus())
        self.assertEqual(got[1]["merge_commit_sha"], AFTER, "the read is still GitHub's answer")
        self.assertEqual(len(client.asked), 4)
        counts = objects.pulls.counts
        self.assertEqual((counts["same"], counts["differ"]), (4, 0))
        self.assertEqual(objects.pulls.differing, [])
        self.assertIn("0 differently", objects.words("shadow"))


if __name__ == "__main__":
    unittest.main()
