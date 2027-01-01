"""Progress keeps a piece's older merges on purpose, and says so (ticket 4786,
control#5534).

A piece's `counts.merged` and its page's `changes` count every merge of the
piece's work, also one from before the window, and an older merge that no
release carried is counted with `release: null`, never called shipped. The
roll-up and the page say this in their `basis`, so a reader does not take
"merged" for "merged in the window".

The first part needs only the standard library; the second a Postgres
(SESSIONS_TEST_DSN), like the other store tests. The company, repository
and tickets here are made up."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import progress as P  # noqa: E402
from test_sessions import DSN  # noqa: E402
import test_stats  # noqa: E402
from test_stats import REPO_A, Scene, StatsCase, tracked, tracker_item  # noqa: E402

UTC = timezone.utc
PIECE = "module:EXA:m1"


def said(test, answer):
    """The words a caller reads in the answer's basis, beside the numbers."""
    merged, shipped = answer["basis"]["merged"], answer["basis"]["shipped"]
    for words in ("before the window", "included on purpose", "no release", "release null", "never called shipped"):
        test.assertIn(words, merged)
    test.assertIn("inside the window", shipped)


class OlderMergesWordingTest(unittest.TestCase):
    """What the roll-up says of its merges, read from the answer itself."""

    def test_the_roll_up_says_older_merges_are_kept_on_purpose_with_no_release(self):
        # No company to read: the answer's frame and its basis, with no store.
        said(self, P.progress(None, [], datetime(2026, 12, 23, 12, 0, tzinfo=UTC), 28))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class OlderMergesStoreTest(StatsCase):
    """example-co: a module "Settings" whose EXA-7 merged 40 days ago with no
    release, and whose EXA-8 merged 2 days ago and was released."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = cls.now
        a = Scene(cls.example, REPO_A, "app")
        old, t0 = now - timedelta(days=40), now - timedelta(days=3)
        events = [
            tracked("tracker.module", {"module": "m1", "name": "Settings", "status": "in-progress", "total": 3, "done": 1}, old),
            tracker_item("i7", "EXA-7", old, group="completed", modules=["Settings"]),
            tracker_item("i8", "EXA-8", t0, group="completed", modules=["Settings"]),
            tracker_item("i9", "EXA-9", t0, group="started", modules=["Settings"]),
            # EXA-7: merged 40 days back, before the 28-day window; no release ever carried it.
            a.ref(7, old, "EXA-7"), a.start(7, old), a.pr(7, old + timedelta(hours=2), 51, "opened"),
            a.pr(7, old + timedelta(hours=4), 51, "merged"),
            # EXA-8: merged inside the window and released.
            a.ref(8, t0, "EXA-8"), a.start(8, t0), a.pr(8, t0 + timedelta(hours=2), 52, "opened"),
            a.pr(8, t0 + timedelta(days=1), 52, "merged"),
        ]
        test_stats.StatsTest._post(cls, events, "example-co")
        at = t0 + timedelta(days=2)
        release = {"type": "release.published", "session": {"anchor": f"release:{REPO_A}", "kind": "release", "title": "Releases of app"},
                   "occurred_at": S.iso(at), "actor": {"kind": "planner", "id": "tick"},
                   "source": {"adapter": "release", "key": f"release/{REPO_A}/release/v2.0"}, "class": "index",
                   "payload": {"repo": "app", "repo_id": REPO_A, "kind": "release", "id": "v2.0", "name": "App 2.0", "at": S.iso(at),
                               "prs": [{"pr": 52}]}}
        test_stats.StatsTest._post(cls, [release], "example-co")

    def test_the_roll_up_counts_the_older_merge_and_says_why(self):
        status, answer = self.get("/v1/progress?days=28")
        self.assertEqual(status, 200, answer)
        settings = {p["id"]: p for p in answer["pieces"] if p["company"] == "example-co"}[PIECE]
        self.assertEqual(settings["counts"]["merged"], 2, "the merge 40 days back is counted with the one in the window")
        self.assertEqual([s["release"] for s in settings["shipped"]], ["v2.0"], "the older merge had no release: not shipped")
        self.assertEqual(sum(d["merged"] for d in settings["merged_by_day"]), 1, "the burn-up keeps its own 14 days")
        said(self, answer)

    def test_the_page_lists_the_older_merge_with_no_release_and_says_why(self):
        status, answer = self.get(f"/v1/t/example-co/progress/{PIECE}?days=28")
        self.assertEqual(status, 200, answer)
        changes = {c["pr"]: c for c in answer["changes"]}
        self.assertEqual(set(changes), {51, 52})
        self.assertIsNotNone(changes[51]["merged_at"])
        self.assertIsNone(changes[51]["release"], "no release carried the older merge")
        self.assertEqual(changes[52]["release"]["tag"], "v2.0")
        said(self, answer)


if __name__ == "__main__":
    unittest.main()
