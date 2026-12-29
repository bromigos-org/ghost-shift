"""The incremental Plan's issue_events differences (control#4334, ticket 3418:
31 of them on 17 December 2026, with no move of the issue's `updated_at`).

The cause: the planner's label events come from one GraphQL query per
repository (agentlib/batchreads.py), and GitHub answers some timelines of
that query behind, for hours, with no error (batchreads.py `_load`, 2 Dec
2026; incremental.py's docstring, 14 Dec 2026). `Batched` refuses a behind
answer only when it no longer explains the issue's labels. One that misses
events which change no label now (a title's rename, a label put on and
taken off again) passes, so a tick that read the events whole is followed
by one that reads fewer: the shadow counts it `differ`, and in `on` such an
answer could be kept and given from memory where a full read gives more.

GitHub only adds label and title events, so an answer with fewer of them
than the tick before read for the same `updated_at` is behind: `Batched`
asks REST for it (`Objects.events_floor`), and the planner, the shadow and
the memory all get what a full read gives.

The stand-in: tests/fake_github.py answers `issue_reads` through the real
client's parser (agentlib/github.py `parse_issue_reads`); `Behind` makes its
GraphQL timeline of one issue the older one GitHub gave, as observed above.
REST (`issue_events`) answers whole, as GitHub's REST did each time
(batchreads.py: "whole when asked alone").
"""

from __future__ import annotations

import contextlib
import io
import unittest

import fake_github as fx
from fake_github import OWNER, FakeGitHub

from agentlib import batchreads, incremental

LABELLED = fx.ago(hours=5)
RENAMED = fx.ago(hours=2)          # the issue's updated_at: nothing since
TICK = incremental.seconds(fx.ago(minutes=0))


class Behind(FakeGitHub):
    """GitHub's GraphQL batch giving some issues' timelines as they were
    earlier (`behind`); REST answers whole."""

    def __init__(self):
        super().__init__()
        self.behind: dict = {}

    def issue_reads(self, owner, name, numbers, branches):
        whole = self.events
        self.events = {**whole, **self.behind}
        try:
            return super().issue_reads(owner, name, numbers, branches)
        finally:
            self.events = whole


def github(extra) -> Behind:
    gh = Behind()
    gh.add_repo("app")
    gh.add_issue("app", 7, labeled_at=LABELLED)
    gh.items["app"][0]["updated_at"] = RENAMED
    gh.events[("app", 7)] += extra
    return gh


def tick(gh, objects, now, how="shadow"):
    """One Plan's reads of app#7's events, wrapped as scripts/plan.py wraps
    them: the batch inside, the incremental Plan's memory outside."""
    cfg = fx.cfg()
    inner = batchreads.Batched(gh, cfg.org, {"ready": cfg.label("ready"), "working": cfg.label("working")})
    client = incremental.Incremental(inner, objects, cfg.org, shadow=True, answer=how == "on", clock=lambda: now)
    client.open_items(cfg.org, "app")
    return client.issue_events(cfg.org, "app", 7), inner


RENAME = [{"event": "renamed", "actor": {"login": OWNER}, "created_at": RENAMED, "rename": {"from": "Do it", "to": "Do the thing"}}]
ON_AND_OFF = [fx.labeled("agent-stuck", OWNER, at=fx.ago(hours=3)),
              {"event": "unlabeled", "label": {"name": "agent-stuck"}, "actor": {"login": OWNER}, "created_at": RENAMED}]


class TheBatchBehindAnEarlierRead(unittest.TestCase):
    def check(self, extra, why):
        gh = github(extra)
        full = incremental.project("issue_events", gh.issue_events(fx.ORG, "app", 7))
        # Tick 1: the batch answers whole.
        first = incremental.Objects()
        answer, _ = tick(gh, first, TICK - 600)
        self.assertEqual(answer, full, why)
        # Tick 2, ten minutes later, nothing moved: the batch gives the
        # issue's timeline as it was before the last events, which still
        # explains its labels.
        gh.behind[("app", 7)] = gh.events[("app", 7)][:1]
        second = incremental.Objects.load(first.dump())
        second.keep_answers = True
        answer, inner = tick(gh, second, TICK)
        self.assertEqual(incremental.project("issue_events", answer), full, f"{why}: the planner gets what a full read gives")
        self.assertEqual((second.same(), second.differ(), second.differing), (1, 0, []), f"{why}: memory is the same as GitHub")
        self.assertEqual(inner.answered, 0, f"{why}: the behind answer is not used")
        self.assertIn("1 batch answer(s) with fewer events than the tick before", second.words("shadow"), why)
        return gh, second

    def test_a_rename_the_batch_left_out(self):
        self.check(RENAME, "a rename")

    def test_a_label_put_on_and_taken_off_that_the_batch_left_out(self):
        self.check(ON_AND_OFF, "on and off")

    def test_memory_in_on_matches_a_full_read_afterwards(self):
        """The tick after, in `on`, answers from memory what a full read of
        GitHub gives, not the batch's behind answer."""
        gh, second = self.check(RENAME, "a rename")
        third = incremental.Objects.load(second.dump())
        third.answers_old = second.answers_new
        later = next(TICK + 600 * n for n in range(1, 7) if not incremental.resync_due("app", 7, TICK + 600 * n))
        answer, _ = tick(gh, third, later, how="on")
        self.assertEqual(third.answered, {"issue_events": 1}, "answered from memory")
        self.assertEqual(answer, gh.issue_events(fx.ORG, "app", 7))


class StillTheBatch(unittest.TestCase):
    def test_a_whole_answer_and_a_first_read_come_from_the_batch(self):
        gh = github(RENAME)
        first = incremental.Objects()
        _, inner = tick(gh, first, TICK - 600)
        self.assertEqual(inner.answered, 1, "no tick before: the batch answers")
        second = incremental.Objects.load(first.dump())
        _, inner = tick(gh, second, TICK)
        self.assertEqual((inner.answered, second.same()), (1, 1), "as many events as before: the batch answers")

    def test_a_moved_issue_has_no_floor(self):
        """After the issue's updated_at moves, the tick before's count says
        nothing (a label event can only be added, but the floor is per
        `updated_at`): the batch answers."""
        gh = github(RENAME)
        first = incremental.Objects()
        tick(gh, first, TICK - 600)
        gh.items["app"][0]["updated_at"] = fx.ago(minutes=30)
        gh.behind[("app", 7)] = gh.events[("app", 7)][:1]
        second = incremental.Objects.load(first.dump())
        _, inner = tick(gh, second, TICK)
        self.assertEqual(inner.answered, 1)

    def test_without_memory_the_batch_is_as_before(self):
        gh = github(RENAME)
        gh.behind[("app", 7)] = gh.events[("app", 7)][:1]
        cfg = fx.cfg()
        inner = batchreads.Batched(gh, cfg.org, {"ready": cfg.label("ready"), "working": cfg.label("working")})
        inner.open_items(cfg.org, "app")
        self.assertEqual(len(inner.issue_events(cfg.org, "app", 7)), 1)


class FailuresAreSaid(unittest.TestCase):
    """A failure in the memory is never silent, and a failure in noting a
    behind answer never cancels its REST read."""

    def batched(self, memory):
        gh = github(RENAME)
        gh.behind[("app", 7)] = gh.events[("app", 7)][:1]
        cfg = fx.cfg()
        inner = batchreads.Batched(gh, cfg.org, {"ready": cfg.label("ready"), "working": cfg.label("working")})
        inner.memory = memory
        inner.open_items(cfg.org, "app")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            events = inner.issue_events(cfg.org, "app", 7)
        return events, inner, out.getvalue(), gh

    def test_a_failed_note_still_reads_rest(self):
        class Memory:
            def events_floor(self, repo, number):
                return 2

            def note_behind(self, repo, number):
                raise RuntimeError("log full")

        events, inner, said, gh = self.batched(Memory())
        self.assertEqual((events, inner.answered), (gh.issue_events(fx.ORG, "app", 7), 0), "REST, whole")
        self.assertIn("::warning::app#7's batch answer was behind", said)
        self.assertIn("RuntimeError: log full", said)

    def test_a_memory_that_cannot_be_read_is_said(self):
        class Memory:
            def events_floor(self, repo, number):
                raise ValueError("bad row")

        events, inner, said, _ = self.batched(Memory())
        self.assertEqual((len(events), inner.answered), (1, 1), "the batch answers, as without memory")
        self.assertIn("::warning::The incremental Plan's memory of app#7 could not be read (ValueError: bad row)", said)


if __name__ == "__main__":
    unittest.main()
