"""A pull request read that differs with no bus event names what changed
(control#5037).

On 2026-12-22 one `pulls_for_branch` read (run 50985649745) answered
differently from the tick before's with no `pull_request` event on the bus,
and the tick's "Pull requests, by the bus" line said only which read it was:
nothing says which part of GitHub's answer moved, so nobody could tell a
field that moves on its own (prshadow.VOLATILE) from an event the bus never
got. The checks' shadow already names the fields of a differing read from
the answer the tick before kept in the lab (checkshadow.changed); the pull
requests' shadow now does the same, field names only, never their values.

The answers below mirror GitHub's REST "List pull requests" and "Get a pull
request" (https://docs.github.com/en/rest/pulls/pulls, API version
2022-11-28, read 2026-12-22): each item has `id`, `number`, `state`,
`title`, `labels` (objects with `name`, `color`), `head` and `base` (each
`ref`, `sha`, `repo`), `updated_at`; tests/test_prshadow.py's `pull` is the
shape, with `id` and a base commit added as GitHub gives them."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from agentlib import plancost  # noqa: E402
from test_prshadow import T0, answers, bus, pull, tick  # noqa: E402

BRANCH_KEY = ("pulls_for_branch", "app", "agent/issue-3", "all")
BASE_BEFORE = "1" * 40
BASE_AFTER = "2" * 40


def listed(base=BASE_BEFORE, **more):
    """One pull request as the branch's list gives it."""
    item = pull(**{"id": 9001, "labels": [{"name": "agent", "color": "0e8a16"}], **more})
    item["base"]["sha"] = base
    return item


def before_and_after(before: dict, after: dict, lab: bool = True):
    """The tick before reads `before` (and keeps its answers in the lab when
    `lab`); this tick reads `after`, with a bus that has no event since."""
    first, _client, _got = tick(answers(before), now=T0)
    kept = first.dump_answers() if lab else None
    objects, _client, got = tick(answers(after), first.dump(), bus(), lab=kept)
    return objects, got


class WhatChanged(unittest.TestCase):
    def test_a_branch_list_names_the_field_that_moved(self):
        objects, got = before_and_after({BRANCH_KEY: [listed()]}, {BRANCH_KEY: [listed(base=BASE_AFTER)]})
        self.assertEqual(got[0][0]["base"]["sha"], BASE_AFTER, "the read is still GitHub's answer")
        self.assertEqual(objects.pulls.counts["differ"], 1)
        self.assertEqual(objects.pulls.differing, ["app pulls_for_branch agent/issue-3"])
        self.assertEqual(objects.pulls.changes, ["app pulls_for_branch agent/issue-3: item 1 base.sha"])
        words = objects.words("shadow")
        self.assertIn("What changed: app pulls_for_branch agent/issue-3: item 1 base.sha.", words)
        self.assertNotIn(BASE_AFTER, words, "never a value")
        self.assertNotIn(BASE_BEFORE, words, "never a value")
        self.assertEqual(objects.pulls.fields()["changes"], ["app pulls_for_branch agent/issue-3: item 1 base.sha"])

    def test_a_pull_request_gone_or_added_to_the_list_is_said(self):
        other = listed(number=13)
        other["id"] = 9002
        objects, _got = before_and_after({BRANCH_KEY: [listed()]}, {BRANCH_KEY: [other, listed()]})
        self.assertEqual(objects.pulls.changes, ["app pulls_for_branch agent/issue-3: +1 item"])

    def test_one_pull_request_names_its_fields(self):
        objects, _got = before_and_after({("pull", "app", 12): listed()},
                                         {("pull", "app", 12): listed(labels=[{"name": "agent", "color": "ffffff"}], draft=True)})
        self.assertEqual(objects.pulls.changes, ["app pull 12: draft, labels"])
        self.assertNotIn("ffffff", objects.words("shadow"))

    def test_what_moves_on_its_own_is_never_named(self):
        moved = listed(updated=T0 - 600, comments=4, mergeable_state="dirty", merge_commit_sha="3" * 40, base=BASE_AFTER)
        objects, _got = before_and_after({BRANCH_KEY: [listed()]}, {BRANCH_KEY: [moved]})
        self.assertEqual(objects.pulls.changes, ["app pulls_for_branch agent/issue-3: item 1 base.sha"],
                         "updated_at, comments, mergeable_state and merge_commit_sha are VOLATILE")

    def test_a_key_that_is_not_a_field_name_never_reaches_the_line(self):
        # The issue asks for field names only, never values: a key that is
        # free text (here a sentence, as a title would be) could carry an
        # answer's words, so it is never written on the tick's line, the
        # Plan cost summary or the kept fields, while the read is still
        # named as differing, with an entry saying what changed.
        text = "Fix the thing now"
        objects, _got = before_and_after({("pull", "app", 12): listed()}, {("pull", "app", 12): listed(**{text: 1})})
        self.assertEqual(objects.pulls.counts["differ"], 1)
        self.assertEqual(len(objects.pulls.changes), 1)
        self.assertTrue(objects.pulls.changes[0].startswith("app pull 12: "), objects.pulls.changes)
        cost = plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 1, None), objects, "shadow")
        for shown in (objects.words("shadow"), repr(objects.pulls.fields()), " ".join(plancost.summary_lines(cost))):
            self.assertIn("app pull 12: ", shown)
            self.assertNotIn(text, shown, "never an answer's words")

    def test_no_kept_answer_says_so_and_still_differs(self):
        objects, got = before_and_after({BRANCH_KEY: [listed()]}, {BRANCH_KEY: [listed(base=BASE_AFTER)]}, lab=False)
        self.assertEqual(got[0][0]["base"]["sha"], BASE_AFTER, "the read is still GitHub's answer")
        self.assertEqual((objects.pulls.counts["differ"], objects.pulls.changes),
                         (1, ["app pulls_for_branch agent/issue-3: (no answer kept in the lab)"]))
        self.assertIn("What changed: app pulls_for_branch agent/issue-3: (no answer kept in the lab).", objects.words("shadow"))

    def test_a_kept_answer_not_the_remembered_one_says_so(self):
        first, _client, _got = tick(answers({BRANCH_KEY: [listed()]}), now=T0)
        lab = first.dump_answers()
        for item in lab["answers"]:
            if item["key"].startswith("pulls_for_branch|"):
                item["answer"] = [listed(title="Changed in the lab")]
                from agentlib import incremental
                item["sha256"] = incremental.digest(item["answer"])
        objects, _client, _got = tick(answers({BRANCH_KEY: [listed(base=BASE_AFTER)]}), first.dump(), bus(), lab=lab)
        self.assertEqual((objects.pulls.counts["differ"], objects.pulls.changes),
                         (1, ["app pulls_for_branch agent/issue-3: (the lab's answer is not the one remembered)"]),
                         "its digest is not the plan-kept one, and that is told from no answer at all")
        self.assertNotIn("Changed in the lab", objects.words("shadow"), "never a value")

    def test_the_cost_summary_says_what_changed(self):
        objects, _got = before_and_after({BRANCH_KEY: [listed()]}, {BRANCH_KEY: [listed(base=BASE_AFTER)]})
        cost = plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 1, None), objects, "shadow")
        text = " ".join(plancost.summary_lines(cost))
        self.assertIn("Differing: app pulls_for_branch agent/issue-3.", text)
        self.assertIn("What changed (field names): app pulls_for_branch agent/issue-3: item 1 base.sha.", text)
        self.assertIn("prs_differ=1", plancost.ledger_line(cost).split())


if __name__ == "__main__":
    unittest.main()
