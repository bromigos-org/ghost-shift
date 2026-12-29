"""The check reads' shadow (agentlib/checkshadow.py) and a run that starts
on a commit whose checks had settled (control#6952).

The Plan's ticks of 2026-12-25 read check runs and workflow runs that
memory would have answered differently with no check event on the bus. Of
the eight ticks the issue lists, the "What changed" names show runs added
to a commit settled the tick before in five ("+1 item" to "+16 item"), a
re-run in one (`run_attempt`, `status`, `conclusion`), a run gone from
GitHub's list in one ("-1 item", back as "+1 item" a tick later), and no
field names in one. The line never said whether an added run had finished,
so how many of them were still running is not known: this module now says
so (`started`) only where the kept answer shows it.

The lab's events App holds Checks: read, and GitHub sends such an App only
`check_suite.completed`: "To receive the requested and rerequested event
types, the app must have at least write-level access for the Checks
permission" (GitHub's webhook reference, "check_suite", at
https://docs.github.com/en/webhooks/webhook-events-and-payloads, read
2026-12-27). The relay keeps that one check type (lab-infra
helm/session-store/values.yaml `eventRelay.types`), and no `check_run` or
`workflow_run` (docs/events.md, "The events App"). So a run that started
and has not finished says nothing on the bus: such a read is `started`,
told apart from an unexplained `differ`, and it still keeps the switch to
memory from being proposed, since memory would have missed that run. A
change that is not only that (an item gone, a finished item changed, no
kept answer to tell it by) stays `differ`; in `on` a `started` read still
blocks, since memory answered it."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(os.path.dirname(ROOT), "scripts"))

import fake_github  # noqa: E402,F401 - puts scripts/ on the path

from agentlib import doctor, plancost  # noqa: E402
from test_checkshadow import SHA, T0, answers, bus, carried, event, quiet, run, tick  # noqa: E402


def two_ticks(before, after, document=None):
    """The tick before reads `before` and keeps its answers in the lab (as
    a shadow tick does); this tick reads `after`, with the bus `document`
    (none since by default)."""
    first, _client, _got = tick(answers(before), now=T0)
    now = quiet()
    return tick(answers(after), first.dump(), document or bus(fetched=now - 60), now=now, lab=first.dump_answers())


def cost_of(objects):
    return plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 1, None), objects, "shadow")


class Started(unittest.TestCase):
    def test_a_new_run_not_finished_is_started_not_differ(self):
        """A workflow started on the settled commit: GitHub lists it queued
        or in progress, and no check event says so."""
        started = {("check_runs", "app", SHA): [run(), run(status="in_progress", conclusion=None, name="review")],
                   ("runs_for_sha", "app", SHA): [{"name": "CI", "status": "completed", "conclusion": "success"},
                                                  {"name": "review", "status": "queued", "conclusion": None}]}
        objects, client, _got = two_ticks(None, started)
        self.assertEqual(len(client.asked), 5, "every read still goes to GitHub")
        c = objects.checks.counts
        self.assertEqual((c["started"], c["differ"], c["same"]), (2, 0, 3))
        self.assertEqual(objects.checks.started, ["app check_runs 4e5f6a7", "app runs_for_sha 4e5f6a7"])
        self.assertEqual(objects.checks.differing, [])
        self.assertEqual(objects.checks.fields()["kinds"], {"check_runs": [1, 0], "statuses": [2, 0]}, "started is neither same nor differ")

    def test_a_rerun_is_started(self):
        """A workflow run re-run keeps its id and goes back to queued."""
        before = {("runs_for_sha", "app", SHA): [{"id": 8001, "name": "CI", "status": "completed", "conclusion": "failure", "run_attempt": 1}]}
        rerun = {("runs_for_sha", "app", SHA): [{"id": 8001, "name": "CI", "status": "queued", "conclusion": None, "run_attempt": 2}]}
        objects, _client, _got = two_ticks(before, rerun)
        self.assertEqual((objects.checks.counts["started"], objects.checks.counts["differ"]), (1, 0))

    def test_a_pending_status_posted_is_started(self):
        pending = {("statuses", "app", SHA): [{"context": "deploy", "state": "success", "updated_at": "2025-12-14T08:13:20Z"},
                                               {"context": "preview", "state": "pending"}]}
        objects, _client, _got = two_ticks({("statuses", "app", SHA): [{"context": "deploy", "state": "success",
                                                                         "updated_at": "2025-12-14T08:13:20Z"}]}, pending)
        self.assertEqual((objects.checks.counts["started"], objects.checks.counts["differ"]), (1, 0))

    def test_a_new_run_already_finished_still_differs(self):
        """A suite that completed sends `check_suite.completed`: a finished
        run with no event is not explained, and stays `differ`."""
        finished = {("check_runs", "app", SHA): [run(), run(name="review")]}
        objects, _client, _got = two_ticks(None, finished)
        self.assertEqual((objects.checks.counts["started"], objects.checks.counts["differ"]), (0, 1))

    def test_a_finished_run_changed_beside_a_queued_one_still_differs(self):
        """A mixed change: a finished run's conclusion changed with no event,
        and a run queued beside it. The queued run does not explain it."""
        mixed = {("check_runs", "app", SHA): [run(conclusion="failure"), run(status="queued", conclusion=None, name="review")]}
        objects, _client, _got = two_ticks(None, mixed)
        self.assertEqual((objects.checks.counts["started"], objects.checks.counts["differ"]), (0, 1))
        self.assertEqual(objects.checks.differing, ["app check_runs 4e5f6a7"])

    def test_a_finished_run_added_beside_a_queued_one_still_differs(self):
        mixed = {("check_runs", "app", SHA): [run(), run(name="lint"), run(status="queued", conclusion=None, name="review")]}
        objects, _client, _got = two_ticks(None, mixed)
        self.assertEqual((objects.checks.counts["started"], objects.checks.counts["differ"]), (0, 1))

    def test_a_run_gone_beside_a_queued_one_still_differs(self):
        """As on 2026-12-25 08:41Z: a run gone from GitHub's list ("-1 item")
        is not a start."""
        before = {("runs_for_sha", "app", SHA): [{"id": 1, "name": "CI", "status": "completed", "conclusion": "success"},
                                                 {"id": 2, "name": "review", "status": "completed", "conclusion": "success"}]}
        after = {("runs_for_sha", "app", SHA): [{"id": 1, "name": "CI", "status": "completed", "conclusion": "success"},
                                                {"id": 3, "name": "review", "status": "queued", "conclusion": None}]}
        objects, _client, _got = two_ticks(before, after)
        self.assertEqual((objects.checks.counts["started"], objects.checks.counts["differ"]), (0, 1))
        gone = {("runs_for_sha", "app", SHA): [{"id": 1, "name": "CI", "status": "completed", "conclusion": "success"}]}
        objects, _client, _got = two_ticks(before, gone)
        self.assertEqual((objects.checks.counts["started"], objects.checks.counts["differ"]), (0, 1))

    def test_without_the_kept_answer_it_stays_differ(self):
        """No answer in the lab to tell a start by: not explained."""
        started = {("check_runs", "app", SHA): [run(), run(status="in_progress", conclusion=None, name="review")]}
        objects, _client, _got = tick(answers(started), carried(), bus())
        self.assertEqual((objects.checks.counts["started"], objects.checks.counts["differ"]), (0, 1))

    def test_an_event_still_moves_and_unsettled_before_is_pending(self):
        started = {("check_runs", "app", SHA): [run(), run(status="in_progress", conclusion=None, name="review")]}
        objects, _client, _got = two_ticks(None, started, bus([event()], fetched=quiet() - 60))
        self.assertEqual((objects.checks.counts["started"], objects.checks.counts["moved"]), (0, 5))
        pending = {("check_runs", "app", SHA): [run(status="in_progress", conclusion=None)]}
        objects, _client, _got = two_ticks(pending, pending)
        self.assertEqual((objects.checks.counts["started"], objects.checks.counts["pending"]), (0, 1))

    def test_the_lines_say_it(self):
        started = {("check_runs", "app", SHA): [run(), run(status="in_progress", conclusion=None, name="review")]}
        objects, _client, _got = two_ticks(None, started)
        self.assertIn("1 started since with no event", objects.words("shadow"))
        cost = cost_of(objects)
        line = [w for w in plancost.summary_lines(cost) if w.startswith("Checks, by the bus")][0]
        self.assertIn("0 differently", line)
        self.assertIn("1 with a run started since (no event comes until it ends)", line)
        self.assertIn("Started: app check_runs 4e5f6a7.", line)
        fields = plancost.ledger_line(cost).split()
        self.assertIn("checks_differ=0", fields)
        self.assertIn("checks_started=1", fields)
        (entry,) = plancost.entries([{"user": {"login": "github-actions[bot]"}, "body": plancost.ledger_line(cost),
                                      "created_at": "2026-12-14T10:00:00Z"}], "github-actions[bot]")
        self.assertEqual((entry["incremental"]["checks"]["started"], entry["incremental"]["checks"]["differ"]), (1, 0))

    def test_no_started_field_when_none(self):
        objects, _client, _got = tick(answers(), carried(), bus())
        self.assertNotIn("checks_started", plancost.ledger_line(cost_of(objects)))


CHECKS = {"same": 8, "differ": 0, "moved": 2, "pending": 3, "unknown": 0, "saved": 8, "bus": "ok", "kinds": {"check_runs": [4, 0], "statuses": [4, 0]}}
SAME = {"run": 1, "mode": "shadow", "same": 1, "differ": 0, "answered": 0, "lists": [3, 0, 0], "kinds": {"comments": [1, 0]}}


class Doctor(unittest.TestCase):
    def day(self, checks=CHECKS):
        end = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)
        return [dict(SAME, run=n, at=(end - timedelta(minutes=10 * n)).strftime("%Y-%m-%dT%H:%M:%SZ"), checks=dict(checks)) for n in range(144)]

    def check(self, ticks):
        return doctor.check_plan_incremental({"incremental_ticks": ticks, "control_repo": "control", "taken_at": "2026-12-15T03:05:00Z"})

    def test_started_files_no_differ_ticket_and_holds_the_switch(self):
        self.assertEqual([t.key for t in self.check(self.day())], ["plan_incremental:checks_switch"], "a quiet day proposes the switch")
        ticks = self.day()
        ticks[3] = dict(ticks[3], checks=dict(CHECKS, started=2))
        self.assertEqual(self.check(ticks), [], "memory would have missed a run that started: no switch, and nothing unexplained")
        ticks[4] = dict(ticks[4], checks=dict(CHECKS, differ=1, started=1, kinds={"check_runs": [3, 1]}))
        (ticket,) = self.check(ticks)
        self.assertEqual(ticket.key, "plan_incremental:checks_differ")

    def test_started_in_on_blocks(self):
        """In `on` memory answered that read while a run it never heard of
        was going: a mismatch that may have decided something."""
        ticks = self.day(checks=dict(CHECKS, mode="on"))
        self.assertEqual(self.check(ticks), [], "already on and quiet: nothing")
        ticks[5] = dict(ticks[5], checks=dict(CHECKS, mode="on", started=1))
        (ticket,) = self.check(ticks)
        self.assertEqual((ticket.key, ticket.severity), ("plan_incremental:checks_differ", "block"))
        self.assertIn("## What to do now", ticket.ticket_body)
        self.assertIn("1 started", " ".join(ticket.evidence))
        ticks[5] = dict(ticks[5], checks=dict(CHECKS, started=1))
        self.assertEqual(self.check(ticks), [], "in shadow it decided nothing: no ticket, and a day with it proposes no switch")


if __name__ == "__main__":
    unittest.main()
