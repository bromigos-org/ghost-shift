"""The incremental Plan's shadow and changes made while the tick itself was
reading (control#4334): the shift doctor counted 16 of 113 ticks
of 17 December 2026 as memory's differences (issue_events 31, issue 2, and a
since-list a tick or two). A change GitHub made between the tick's list and
its read of an issue, or between its whole list and its since-list, is not
something memory would have answered wrong: the next tick's list carries
its new `updated_at`, and its since-list reads back LIST_MARGIN. The label
events' differences of that day had another cause, a GraphQL batch answer
behind an earlier read: tests/test_incremental_batch_behind.py.

The issue shapes are GitHub's REST ones: GET /repos/{owner}/{repo}/issues/{n}
answers the issue with its own `updated_at`, and GET /repos/{owner}/{repo}/issues
(the open list and the since-list) gives each item's `number`, `state` and
`updated_at` (docs.github.com/en/rest/issues/issues, API version 2022-11-28;
agentlib/github.py `issue`, `open_items`, `items_since`)."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)

from agentlib import incremental

STAMP = "2026-12-17T04:00:00Z"
MOVED = "2026-12-17T06:03:10Z"
# This tick's whole list began at 06:03:00Z; the tick before's at 05:51:00Z.
LISTED = int(incremental.seconds("2026-12-17T06:03:00Z"))
BEFORE = LISTED - 720


def issue(updated, title="Ship it", reactions=0):
    """The issue as REST gives it (the fields that matter here)."""
    return {"number": 7, "title": title, "state": "open", "updated_at": updated, "labels": [{"name": "agent-ready"}],
            "reactions": {"total_count": reactions}}


def compare(kind, old, new, updated=STAMP):
    before = incremental.Objects()
    before.note_listed("app", [{"number": 7, "updated_at": updated}])
    before.observe(kind, "app", 7, (), {}, old, now=LISTED - 600)
    objects = incremental.Objects.load(before.dump())
    objects.note_listed("app", [{"number": 7, "updated_at": updated}])
    objects.observe(kind, "app", 7, (), {}, new, now=LISTED + 30)
    return objects


class IssueMovedDuringTheTick(unittest.TestCase):
    def test_an_issue_whose_own_updated_at_is_not_the_listed_one_is_late(self):
        """Labelled at 06:03:10Z: after this tick's list (which still gave
        04:00:00Z) and before its read of the issue."""
        objects = compare("issue", issue(STAMP), issue(MOVED, title="Ship it today"))
        self.assertEqual((objects.same(), objects.differ(), objects.late, objects.differing), (0, 0, {"issue": 1}, []))

    def test_an_issue_github_answered_behind_its_list_is_late(self):
        objects = compare("issue", issue(STAMP), issue("2026-12-17T03:00:00Z", title="Old"))
        self.assertEqual((objects.differ(), objects.late), (0, {"issue": 1}))

    def test_a_change_that_did_not_move_updated_at_still_differs(self):
        """A reaction does not move an issue's `updated_at`: that is a
        difference memory would have made, and it is named."""
        objects = compare("issue", issue(STAMP), issue(STAMP, reactions=1))
        self.assertEqual((objects.differ(), objects.lated(), objects.differing), (1, 0, ["app#7 issue"]))

    def test_an_issue_with_no_updated_at_is_compared_as_before(self):
        objects = compare("issue", {"title": "a"}, {"title": "b"})
        self.assertEqual((objects.differ(), objects.lated()), (1, 0))


class SinceListDuringTheTick(unittest.TestCase):
    def carried(self, open_items):
        before = incremental.Objects()
        before.note_list("app", [{"number": n, "updated_at": u} for n, u in open_items.items()], BEFORE)
        return incremental.Objects.load(before.dump())

    def test_an_item_changed_after_the_whole_list_began_is_not_compared(self):
        """#3 was labelled and #4 opened after this tick's whole list began:
        the whole list has #3's old row and no #4, the since-list read after
        it has both. Not a miss of the since-list."""
        now = self.carried({1: STAMP, 3: STAMP})
        now.note_list("app", [{"number": 1, "updated_at": STAMP}, {"number": 3, "updated_at": STAMP}], LISTED)
        now.compare_list("app", [{"number": 3, "state": "open", "updated_at": MOVED}, {"number": 4, "state": "open", "updated_at": MOVED}])
        self.assertEqual((now.list_counts, now.list_differing), ([1, 0, 0], []))

    def test_an_item_closed_after_the_whole_list_began_is_not_compared(self):
        now = self.carried({1: STAMP, 2: STAMP})
        now.note_list("app", [{"number": 1, "updated_at": STAMP}, {"number": 2, "updated_at": STAMP}], LISTED)
        now.compare_list("app", [{"number": 2, "state": "closed", "updated_at": MOVED}])
        self.assertEqual(now.list_counts, [1, 0, 0])

    def test_a_miss_from_before_the_list_still_differs(self):
        """#3 moved at 05:58Z, before this tick's list: the whole list has
        it, a since-list that did not is a real miss."""
        now = self.carried({1: STAMP, 3: STAMP})
        now.note_list("app", [{"number": 1, "updated_at": STAMP}, {"number": 3, "updated_at": "2026-12-17T05:58:00Z"}], LISTED)
        now.compare_list("app", [])
        self.assertEqual((now.list_counts, now.list_differing), ([0, 1, 0], ["app (0 missing, 0 extra, 1 moved)"]))

    def test_a_miss_dated_just_before_the_list_began_still_differs(self):
        """#3 moved one second before this tick's whole list began: the whole
        list shows it, so a since-list that gives it otherwise is a miss."""
        now = self.carried({1: STAMP, 3: STAMP})
        just_before = "2026-12-17T06:02:59Z"
        now.note_list("app", [{"number": 1, "updated_at": STAMP}, {"number": 3, "updated_at": just_before}], LISTED)
        now.compare_list("app", [{"number": 3, "state": "closed", "updated_at": just_before}])
        self.assertEqual((now.list_counts, now.list_differing), ([0, 1, 0], ["app (1 missing, 0 extra, 0 moved)"]))

    def test_the_rest_of_the_list_is_still_compared(self):
        """One item changed during the tick does not hide another's miss."""
        now = self.carried({1: STAMP, 2: STAMP})
        now.note_list("app", [{"number": 1, "updated_at": STAMP}], LISTED)        # 2 closed before the list; the since-list missed it
        now.compare_list("app", [{"number": 5, "state": "open", "updated_at": MOVED}])
        self.assertEqual((now.list_counts, now.list_differing), ([0, 1, 0], ["app (0 missing, 1 extra, 0 moved)"]))


class TheLogSaysHow(unittest.TestCase):
    def test_a_differing_growing_answer_names_its_counts(self):
        """A reader can tell an answer that shrank (GitHub's batch behind the
        tick before's REST read) from one changed in place."""
        old = [{"event": "labeled", "actor": {"login": "a"}, "created_at": "2026-12-17T01:00:00Z", "label": {"name": "x"}},
               {"event": "unlabeled", "actor": {"login": "a"}, "created_at": "2026-12-17T02:00:00Z", "label": {"name": "x"}}]
        objects = compare("issue_events", old, old[:1])
        self.assertEqual((objects.differ(), objects.differing), (1, ["app#7 issue_events"]))
        self.assertIn("Item counts of those GitHub only adds to: app#7 issue_events 2 then 1.", objects.words("shadow"))

    def test_no_counts_for_an_answer_that_does_not_grow(self):
        """The difference is still named; only the counts, which an issue
        answer has none of, are left out."""
        objects = compare("issue", issue(STAMP), issue(STAMP, reactions=1))
        words = objects.words("shadow")
        self.assertIn("Differing: app#7 issue.", words)
        self.assertNotIn("Item counts", words)


class AnIssueReadBehindItsList(unittest.TestCase):
    """GitHub's REST issue (GET /repos/{owner}/{repo}/issues/{n}) carries its
    own `updated_at` (docs.github.com/en/rest/issues/issues#get-an-issue, API
    version 2022-11-28, read 2026-12-20; agentlib/github.py `issue`). On 17
    December two issue reads gave another `updated_at` than the tick's list.
    One older than the list's is behind: it must not be kept under the
    list's `updated_at`, or `on` would give it again on the next tick where
    a full read of GitHub gives the issue as it is."""

    OLD = "2026-12-17T03:00:00Z"

    class GitHub(fake_github.FakeGitHub):
        """The list gives the issue as it is; its own read, the first time,
        as it was before (`behind`)."""

        def __init__(self):
            super().__init__()
            self.behind = None

        def issue(self, owner, name, number):
            found, self.behind = self.behind, None
            return found if found is not None else super().issue(owner, name, number)

    def tick(self, gh, objects, now, answer):
        client = incremental.Incremental(gh, objects, fake_github.ORG, shadow=True, answer=answer, clock=lambda: now)
        client.open_items(fake_github.ORG, "app")
        return client.issue(fake_github.ORG, "app", 7)

    def test_the_next_tick_in_on_gives_what_a_full_read_gives(self):
        gh = self.GitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        gh.items["app"][0]["updated_at"] = STAMP
        gh.behind = dict(issue(self.OLD, title="Old"))
        first = incremental.Objects()
        first.keep_answers = True
        self.assertEqual(self.tick(gh, first, LISTED, answer=False)["updated_at"], self.OLD, "GitHub's read was behind")
        self.assertNotIn(("app", 7, "issue"), first.answers_new, "a behind answer is not kept for memory")
        second = incremental.Objects.load(first.dump())
        second.answers_old = first.answers_new
        later = next(LISTED + 600 * n for n in range(1, 7) if not incremental.resync_due("app", 7, LISTED + 600 * n))
        answer = self.tick(gh, second, later, answer=True)
        self.assertEqual(answer, gh.issue(fake_github.ORG, "app", 7), "what a full read gives")
        self.assertEqual(second.answered, {}, "not from memory")

    def test_memory_refuses_a_kept_issue_of_another_updated_at(self):
        """An answer kept before this check (or by any other way) whose own
        `updated_at` is not the listed one is not given from memory."""
        objects = incremental.Objects()
        stale = issue(self.OLD, title="Old")
        objects.answers_old = {("app", 7, "issue"): {"updated_at": STAMP, "sha256": incremental.digest(stale), "answer": stale}}
        objects.old = {("app", 7): {"updated_at": STAMP, "reads": {"issue": incremental.digest(stale)}, "counts": {}, "given": {"issue": LISTED}}}
        objects.note_listed("app", [{"number": 7, "updated_at": STAMP}])
        objects.lists_old = {"app": {"listed_at": LISTED, "open": {7: STAMP}}}
        later = next(LISTED + 600 * n for n in range(1, 7) if not incremental.resync_due("app", 7, LISTED + 600 * n))
        self.assertIsNone(objects.from_memory("issue", "app", 7, (), {}, later))
        fresh = issue(STAMP)
        objects.answers_old[("app", 7, "issue")] = {"updated_at": STAMP, "sha256": incremental.digest(fresh), "answer": fresh}
        objects.old[("app", 7)]["reads"]["issue"] = incremental.digest(fresh)
        self.assertEqual(objects.from_memory("issue", "app", 7, (), {}, later), fresh, "its own updated_at: given")


if __name__ == "__main__":
    unittest.main()
