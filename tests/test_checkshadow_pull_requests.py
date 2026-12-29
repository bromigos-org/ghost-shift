"""The check reads' shadow (agentlib/checkshadow.py) and the field GitHub
changes on a run with no check event: `pull_requests`.

GitHub's REST reference lists on a check run ("Get a check run") and on a
workflow run ("Get a workflow run") `pull_requests`: the open pull requests
whose head matches. A pull request opening, closing or merging changes that
list and sends no `check_suite` event, and the lab's events App keeps no
`check_run` or `workflow_run` event since 2026-12-03 (docs/events.md, "The
events App"). Such a read must be judged `same`. A read that still differs
names the fields that changed on the tick's line, never their values."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "scripts"))

from agentlib import checkshadow, incremental  # noqa: E402
from test_checkshadow import SHA, T0, answers, bus, quiet, tick  # noqa: E402

# A pull request as GitHub lists it on a run (the REST reference's
# "pull-request-minimal": id, number, url, head and base, each ref, sha, repo).
PULL = {"id": 991, "number": 12, "url": "https://api.github.com/repos/acme/app/pulls/12",
        "head": {"ref": "agent/issue-3", "sha": SHA, "repo": {"id": 5, "url": "https://api.github.com/repos/acme/app", "name": "app"}},
        "base": {"ref": "main", "sha": "0" * 40, "repo": {"id": 5, "url": "https://api.github.com/repos/acme/app", "name": "app"}}}


def check_run(pulls, conclusion="success", run_id=7001, name="test"):
    return {"id": run_id, "name": name, "status": "completed", "conclusion": conclusion, "head_sha": SHA,
            "check_suite": {"id": 501}, "output": {"title": "All good", "summary": "secret notes"}, "pull_requests": pulls}


def workflow_run(pulls):
    return {"id": 8001, "name": "CI", "status": "completed", "conclusion": "success", "run_attempt": 1, "head_sha": SHA,
            "pull_requests": pulls}


def with_pulls(pulls, conclusion="success", extra_runs=()):
    return {("check_runs", "app", SHA): [check_run(pulls, conclusion)] + list(extra_runs),
            ("runs_for_sha", "app", SHA): [workflow_run(pulls)]}


def two_ticks(before, after, checks="shadow"):
    """The tick before reads `before` and keeps its answers in the lab; this
    tick reads `after`, with no check event on the bus since."""
    first, _client, _got = tick(answers(before), now=T0)
    now = quiet()
    return tick(answers(after), first.dump(), bus(fetched=now - 60), now=now, checks=checks, lab=first.dump_answers())


class PullRequestsAreNotAChange(unittest.TestCase):
    def test_a_pull_request_merged_is_no_difference(self):
        objects, _client, _got = two_ticks(with_pulls([PULL]), with_pulls([]))
        c = objects.checks.counts
        self.assertEqual((c["differ"], c["same"]), (0, 5), objects.checks.words())
        self.assertEqual(objects.checks.differing, [])

    def test_a_pull_request_opened_is_no_difference(self):
        objects, _client, _got = two_ticks(with_pulls([]), with_pulls([PULL]))
        self.assertEqual((objects.checks.counts["differ"], objects.checks.counts["same"]), (0, 5))

    def test_on_still_answers_from_memory(self):
        objects, client, got = two_ticks(with_pulls([PULL]), with_pulls([]), checks="on")
        self.assertEqual(client.asked, [], "every read settled and quiet: none asks GitHub")
        self.assertEqual(objects.checks.counts["answered"], 5)
        self.assertEqual(got[0][0]["conclusion"], "success")

    def test_a_real_change_still_differs(self):
        objects, _client, _got = two_ticks(with_pulls([PULL]), with_pulls([], conclusion="failure"))
        self.assertEqual((objects.checks.counts["differ"], objects.checks.differing), (1, ["app check_runs 4e5f6a7"]))

    def test_a_carried_part_of_the_older_digest_is_not_compared(self):
        first, _client, _got = tick(answers(with_pulls([PULL])), now=T0)
        carried = first.dump()
        self.assertEqual(carried["checks"]["digest"], checkshadow.DIGEST)
        del carried["checks"]["digest"]
        now = quiet()
        objects, _client, _got = tick(answers(with_pulls([PULL])), carried, bus(fetched=now - 60), now=now, checks="shadow")
        self.assertEqual(objects.checks.old, {}, "an older tick's digests judge nothing")
        self.assertEqual(objects.checks.counts["differ"], 0)
        self.assertEqual(incremental.Objects.load(objects.dump()).checks.old, objects.checks.new, "this tick's are carried again")


class WhatChangedIsNamed(unittest.TestCase):
    def test_names_the_fields_not_the_values(self):
        objects, _client, _got = two_ticks(with_pulls([]), with_pulls([], conclusion="failure"))
        words = objects.checks.words()
        self.assertIn("What changed: app check_runs 4e5f6a7: item 1 conclusion.", words)
        self.assertNotIn("failure", words)
        self.assertNotIn("success", words)

    def test_names_an_item_added_and_a_nested_field(self):
        later = with_pulls([], extra_runs=[check_run([], run_id=7002, name="lint")])
        later[("check_runs", "app", SHA)][0]["output"]["title"] = "Changed"
        objects, _client, _got = two_ticks(with_pulls([]), later)
        self.assertEqual(objects.checks.changes, ["app check_runs 4e5f6a7: +1 item, item 1 output.title"])
        self.assertNotIn("Changed", objects.checks.words())

    def test_names_which_run_changed_which_field(self):
        earlier = with_pulls([], extra_runs=[check_run([], run_id=7002, name="lint")])
        later = with_pulls([], extra_runs=[check_run([], conclusion="failure", run_id=7002, name="lint")])
        later[("check_runs", "app", SHA)][0]["output"]["title"] = "Changed"
        objects, _client, _got = two_ticks(earlier, later)
        self.assertEqual(objects.checks.changes, ["app check_runs 4e5f6a7: item 1 output.title, item 2 conclusion"])
        self.assertIn("What changed: app check_runs 4e5f6a7: item 1 output.title, item 2 conclusion.", objects.checks.words())

    def test_names_a_null_field_added_or_gone(self):
        plain, with_null = with_pulls([]), with_pulls([])
        with_null[("check_runs", "app", SHA)][0]["details_url"] = None
        with_null[("check_runs", "app", SHA)][0]["output"]["text"] = None
        for before, after in ((plain, with_null), (with_null, plain)):
            objects, _client, _got = two_ticks(before, after)
            self.assertEqual(objects.checks.counts["differ"], 1)
            self.assertEqual(objects.checks.changes, ["app check_runs 4e5f6a7: item 1 details_url output.text"])

    def test_names_nothing_without_the_lab_answer(self):
        first, _client, _got = tick(answers(with_pulls([])), now=T0)
        now = quiet()
        objects, _client, _got = tick(answers(with_pulls([], conclusion="failure")), first.dump(), bus(fetched=now - 60), now=now,
                                      checks="shadow")
        self.assertEqual(objects.checks.counts["differ"], 1)
        self.assertEqual(objects.checks.changes, [])
        self.assertNotIn("What changed", objects.checks.words())

    def test_names_a_run_gone(self):
        earlier = with_pulls([], extra_runs=[check_run([], run_id=7002, name="lint")])
        objects, _client, _got = two_ticks(earlier, with_pulls([]))
        self.assertEqual(objects.checks.changes, ["app check_runs 4e5f6a7: -1 item"])
        self.assertIn("What changed: app check_runs 4e5f6a7: -1 item.", objects.checks.words())

    def test_a_key_that_is_not_a_field_name_never_reaches_the_line(self):
        odd = "secret launch-plan!"
        earlier, later = with_pulls([]), with_pulls([])
        earlier[("check_runs", "app", SHA)][0][odd] = 1
        later[("check_runs", "app", SHA)][0][odd] = 2
        objects, _client, _got = two_ticks(earlier, later)
        self.assertEqual(objects.checks.changes, ["app check_runs 4e5f6a7: item 1 ?"])
        self.assertNotIn("launch", objects.checks.words())


if __name__ == "__main__":
    unittest.main()
