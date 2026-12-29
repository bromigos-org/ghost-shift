"""The writer's entry reads a big ticket's reviewed plan back from the Split
ledger (agentlib/reviewedplan.py; ticket 3022, the writer's half of
ticket 2370; docs/how-it-works.md, "Big tickets plan first").

Every ledger line here is written with the tick's own writer
(`sizecheck.comment`, `sizecheck.block`) and read with its own reader
(`sizecheck.lines`), so a line the real ledger would refuse is refused here
too; the end-to-end cases take the plan line from the real planner
(`sizeplan.plan_gate`, through test_sizecheck's fixtures). Which lines are
trusted is decided by the planner's own run check, not a stand-in:
`tick_run_ok` is what `Planner.lead_line_ok` asks (scripts/agentlib/planner.py
`lead_line_ok` -> `run_ok` -> `starts.checked_run`, files ("tick.yml",), the
default branch, the line's time), over the fake's registered runs.

Business-neutral: every fixture here is made up."""

import json
import unittest
from datetime import timedelta

import fake_github as fx
import test_sizecheck as ts
from fake_github import ACTIONS_BOT

from agentlib import markers, reviewedplan, sizecheck, starts

EPOCH = ts.EPOCH
SIZE_KEY = f"size/app/12/{EPOCH}"
PLAN_KEY = f"plan/app/12/{EPOCH}"
DONE = "The timing test reads a million lines in under two seconds."
REVIEW = {"model": "gpt-6.2-astra", "verdict": "agree", "reason": "The steps are in order and the timing test proves it."}


def line(made, outcome, rule, reason="It is one outcome, but wide.", trial=None, minutes=20, author=ACTIONS_BOT, run=fx.TICK_RUN):
    data = sizecheck.block(reason, [], 0, (), 0, "Rework the parser", trial)
    return fx.comment(sizecheck.comment(made, outcome, rule, 0, "e" * 32, run, data, "note"), user=author, at=fx.ago(minutes=minutes))


def big(minutes=30, epoch=EPOCH):
    return line(f"size/app/12/{epoch}", "big", "split.big", minutes=minutes)


def planned(done=DONE, trial=REVIEW, outcome="whole", rule="plan.in", minutes=10, epoch=EPOCH, run=fx.TICK_RUN):
    return line(f"plan/app/12/{epoch}", outcome, rule, reason=done, trial=trial, minutes=minutes, run=run)


def read(*comments):
    return sizecheck.lines(list(comments), ACTIONS_BOT)


def tick_run_ok(entry):
    """The planner's own trust check for a ledger line (planner.py
    `lead_line_ok`/`run_ok`): written by a tick.yml run of the control
    repository on its default branch, by schedule or dispatch, while alive."""
    gh = fx.FakeGitHub()
    return starts.checked_run(gh, fx.ORG, fx.CONTROL, entry["run"], gh.workflow_run(fx.ORG, fx.CONTROL, entry["run"]), ("tick.yml",), "main",
                              at=entry["at"])


def reason(*comments, trusted=tick_run_ok, epoch=EPOCH):
    return reviewedplan.blocking_reason(read(*comments), "app", 12, epoch, trusted=trusted)


class BlockingReason(unittest.TestCase):
    def test_a_ticket_not_found_big_is_not_blocked(self):
        self.assertEqual(reason(), "", "no size line: not a big ticket")
        self.assertEqual(reason(line(SIZE_KEY, "whole", "split.whole")), "")

    def test_big_with_a_reviewed_plan_may_start(self):
        self.assertEqual(reason(big(), planned()), "")

    def test_each_of_the_three_is_needed_on_its_own(self):
        """The complete plan passes, and taking away exactly one of the
        three (usable plan, definition of done, review) blocks it: the pass
        is the presence of all three, not of the lines alone."""
        self.assertEqual(reason(big(), planned()), "")
        for missing, plan in (("not usable", planned(rule="plan.unreviewed")),
                              ("no valid definition of done", planned(done="x")),
                              ("no recorded review", planned(trial=None))):
            got = reason(big(), plan)
            self.assertTrue(got.startswith("plan_required: "), (missing, got))
            self.assertIn(missing, got)

    def test_lines_the_planner_s_run_check_refuses_never_count(self):
        """A plan line by a run that is not a tick (a work run), by a run on
        another branch, or by a run nobody knows: the real run check refuses
        it, so the plan counts as not written."""
        work = fx.work_run("app", 12)
        branch = fx.register(9_100_001, "tick.yml", "tick", branch="feature", event="schedule")
        for run in (work, branch, 9_100_002):
            self.assertIn("no plan was recorded", reason(big(), planned(run=run)), run)

    def test_big_without_a_plan_is_blocked(self):
        got = reason(big())
        self.assertTrue(got.startswith("plan_required: "), got)
        self.assertIn("no plan was recorded", got)

    def test_a_plan_line_that_is_not_a_usable_plan_blocks(self):
        for outcome, rule in (("person", "plan.in"), ("whole", "plan.unreadable"), ("whole", "plan.unreviewed")):
            got = reason(big(), planned(outcome=outcome, rule=rule))
            self.assertIn("plan_required: ", got, (outcome, rule))
            self.assertIn("not usable", got)

    def test_no_valid_definition_of_done_blocks(self):
        for done in ("", "too short"):
            got = reason(big(), planned(done=done))
            self.assertIn("plan_required: ", got, done)
            self.assertIn("no valid definition of done (acceptance contract)", got)

    def test_no_recorded_review_blocks(self):
        got = reason(big(), planned(trial=None))
        self.assertIn("plan_required: ", got)
        self.assertIn("no recorded review", got)
        # A review not of the trial's shape is not kept on the line at all.
        got = reason(big(), planned(trial={"model": "x", "verdict": "maybe", "reason": "r"}))
        self.assertIn("no recorded review", got)

    def test_a_plan_of_another_start_epoch_does_not_count(self):
        other = markers.epoch_of(markers.parse_time(fx.ago(hours=5)))
        self.assertNotEqual(other, EPOCH)
        got = reason(big(), planned(epoch=other))
        self.assertIn("no plan was recorded", got)
        self.assertEqual(reason(big(epoch=other), planned(epoch=other), epoch=other), "")

    def test_a_plan_line_older_than_the_big_line_does_not_count(self):
        self.assertIn("not written after", reason(big(minutes=5), planned(minutes=50)))

    def test_untrusted_lines_count_as_not_written(self):
        def no_plan(entry):
            return entry["kind"] != "plan"
        self.assertIn("no plan was recorded", reason(big(), planned(), trusted=no_plan))
        self.assertEqual(reason(big(), planned(), trusted=lambda entry: entry["kind"] != "size"), "", "a big line not trusted is not known")

    def test_lines_not_written_by_the_tick_or_edited_never_count(self):
        forged = planned()
        forged["user"] = {"login": "someone"}
        self.assertIn("no plan was recorded", reason(big(), forged))
        edited = planned()
        edited["updated_at"] = markers.iso(markers.parse_time(edited["created_at"]) + timedelta(minutes=1))
        self.assertIn("no plan was recorded", reason(big(), edited))

    def test_waiting_longer_or_without_a_lead_changes_nothing(self):
        """No timeout: the reason is read from the ledger alone, so a big
        line days old with no plan, while no lead is heard from, still
        blocks (the function takes no clock and no lead)."""
        self.assertIn("no plan was recorded", reason(big(minutes=60 * 24 * 3)))
        self.assertIn("no recorded review", reason(big(minutes=60 * 24 * 3), planned(trial=None, minutes=60 * 24 * 2)))


class FromThePlanner(unittest.TestCase):
    """The plan line as the real tick writes it (sizeplan.plan_gate)."""

    def setUp(self):
        ts.Planning.setUp(self)

    def plan(self, *requests, split=()):
        return ts.Planning.plan(self, *requests, split=split)

    def written(self, size):
        text = sizecheck.comment(size["key"], size["outcome"], size["rule"], size["depth"], size["request_id"], fx.TICK_RUN, size["block"], size["note"])
        return fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=1))

    def test_the_tick_s_plan_line_lets_the_writer_start(self):
        held = ts.split_line(outcome="big", rule="split.big", children=[], at=fx.ago(minutes=5))
        p = self.plan(ts.plan_request(), split=[held])
        (size,) = ts.of(p, "size")
        self.assertEqual(reviewedplan.blocking_reason(read(held, self.written(size)), "app", 12, EPOCH, trusted=tick_run_ok), "")

    def test_a_plan_without_a_review_writes_no_plan_line_and_the_writer_stays_blocked(self):
        held = ts.split_line(outcome="big", rule="split.big", children=[], at=fx.ago(minutes=5))
        body = json.dumps(dict(ts.PLAN, review=None))
        p = self.plan(ts.plan_request(body=body), split=[held])
        self.assertEqual((ts.of(p, "size"), ts.of(p, "work")), ([], []), "the tick holds it and records no plan")
        got = reviewedplan.blocking_reason(read(held), "app", 12, EPOCH, trusted=tick_run_ok)
        self.assertTrue(got.startswith("plan_required: "), got)


if __name__ == "__main__":
    unittest.main()
