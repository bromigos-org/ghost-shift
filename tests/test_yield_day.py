"""Starts per merge, each day, and why the rest was thrown away (the
shift doctor's `yield_day`, agentlib/yieldwatch.py; the yield audit of
2026-12-14: 979 starts made about 44 merges, and the weekly line named no
cause). Also the retro's rejected count, which read 0 every week
because the Reviews ledger writes `request_changes`, not `reject`
."""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

from agentlib import doctor, retro, schedules, yieldwatch  # noqa: E402
from agentlib.markers import ReviewEntry, iso  # noqa: E402

NOW = datetime(2026, 12, 14, 16, 0, tzinfo=timezone.utc)


def ago(**kw):
    return NOW - timedelta(**kw)


def start(hours, kind="start", trial=False):
    return {"kind": kind, "repo": "agents", "issue": 7, "epoch": "20261214T000000Z", "at": ago(hours=hours), "trial": trial, "round": 0}


def note(hours, ended):
    return {"repo": "agents", "issue": 7, "created_at": iso(ago(hours=hours)), "note": {"ended": ended}}


def review(hours, verdict, error="", engine="gate", risk="medium", reasons=("Fix it.",)):
    return ReviewEntry("agents", 7, "a" * 40, verdict, risk, error=error, reasons=list(reasons), at=ago(hours=hours), engine=engine)


RUNS = [start(1) for _ in range(12)] + [start(2, "refund"), start(3, "refund"), start(30), start(40, trial=True)]
MERGED = [{"at": ago(hours=5), "trial": False}, {"at": ago(hours=50), "trial": False}, {"at": ago(hours=6), "trial": True}]
REVIEWS = [review(1, "request_changes"), review(2, "request_changes"), review(2, "request_changes", error="standins"),
           review(3, "request_changes", error="checks", reasons=["no change since commit abc1234 was sent back (gate, ...)"]),
           review(4, "approve", risk="medium"), review(4, "approve", risk="low"), review(60, "request_changes", error="tests")]
NOTES = [note(1, "no pull request (the agent said it cannot be done honestly as asked; its reason is in the comment above)"),
         note(2, "no pull request (the agent said it cannot be done honestly as asked)"),
         note(3, "no pull request (the reviewer did not approve the commits, so nothing was pushed; its reasons go to the next attempt)"),
         note(4, "pull request #12 (1 commit(s), 2 file(s), approved by the reviewer before the push)"),
         note(70, "no pull request (the reviewer could not give a verdict, so nothing was pushed)")]


class Measured(unittest.TestCase):
    def test_the_day_and_the_week(self):
        m = yieldwatch.measure(RUNS, MERGED, REVIEWS, NOTES, NOW)
        day, week = m["day"], m["week"]
        self.assertEqual((day["starts"], day["merges"], day["starts_per_merge"]), (10, 1, 10.0),
                         "12 starts less 2 refunds; a trial repository's start and merge are not the business's")
        self.assertEqual((week["starts"], week["merges"]), (11, 2))
        self.assertEqual(day["rejected_by"], {"gate": 2, "standins": 1, "risk": 1}, "as the status feed counts them: not the system's checks")
        self.assertEqual(day["sent_back_by"]["unchanged"], 1)
        self.assertEqual(day["endings"], {"cannot_as_written": 2, "reviewer_rejected": 1})
        self.assertEqual(day["pushed"], 1)
        self.assertEqual(week["rejected_by"].get("tests"), 1)
        self.assertEqual(week["endings"].get("no_verdict"), 1)

    def test_endings_in_words(self):
        self.assertEqual(yieldwatch.ending("account 2 hit its usage limit; the same work starts again on account 3"), "usage_limit")
        # The time limit only when the run hit it: until 2026-12-22 every failed job was said to have hit it "or" failed.
        for words, how in (("the agent's job failed before the model reported anything; or it hit the 90-minute limit)", "job_failed"),
                           ("the agent's job was cancelled or hit the 90-minute limit before the model reported anything", "job_failed"),
                           ("the run was cancelled while it waited for a sandbox, before its model began", "job_failed"),
                           ("the agent's job failed before the model reported anything; it hit the 90-minute limit", "run_limit"),
                           ("no pull request (the run hit the 90-minute limit)", "run_limit")):
            self.assertEqual(yieldwatch.ending(words), how, words)
        self.assertEqual(yieldwatch.ending("something new"), "other")
        self.assertEqual(yieldwatch.top_line({"cannot_as_written": 3, "gate": 2}), "the ticket cannot be done as written 3, gate 2")


def checked(found):
    return doctor.check_yield_day({"taken_at": iso(NOW), "control_repo": "agents", "yield_day": found})


class Check(unittest.TestCase):
    def test_every_run_says_the_numbers_and_a_bad_day_files_once_that_day(self):
        found = {f.key: f for f in checked(yieldwatch.measure(RUNS, MERGED, REVIEWS, NOTES, NOW))}
        self.assertEqual(sorted(found), ["yield_day:numbers", "yield_day:over"])
        self.assertEqual((found["yield_day:numbers"].severity, found["yield_day:numbers"].action), ("info", "none"))
        over = found["yield_day:over"]
        self.assertEqual((over.action, over.lane, over.repo, over.facts), ("ticket", "coordinator", "agents", {"what": "yield", "day": "2026-12-14"}))
        self.assertIn("10.0 starts", over.title)
        self.assertIn("the ticket cannot be done as written 2", over.ticket_body)
        self.assertIn("gate 2", over.ticket_body)

    def test_no_merge_at_all_files_too_and_a_quiet_day_does_not(self):
        quiet = {"day": {"starts": 4, "merges": 0, "starts_per_merge": None}, "week": {}}
        self.assertEqual([f.key for f in checked(quiet)], ["yield_day:numbers"])
        none = {"day": {"starts": 25, "merges": 0, "starts_per_merge": None}, "week": {}}
        self.assertIn("25 starts and no merge", [f for f in checked(none) if f.key == "yield_day:over"][0].title)

    def test_a_good_day_is_report_only(self):
        good = {"day": {"starts": 20, "merges": 4, "starts_per_merge": 5.0}, "week": {}}
        self.assertEqual([f.key for f in checked(good)], ["yield_day:numbers"])
        self.assertEqual(checked({}), [])
        self.assertEqual(checked({"day": {"starts": 0, "merges": 0}, "week": {"starts": 0, "merges": 0}}), [], "a week with no work says nothing")
        self.assertEqual(checked(None), [])

    def test_it_is_a_check_a_schedule_may_list(self):
        self.assertIn("yield_day", schedules.DOCTOR_CHECKS)
        self.assertIn(("yield_day", doctor.check_yield_day), doctor.CHECKS)
        self.assertIn("yield_day", doctor.CONTROL_REPO_CHECKS)


class Retro(unittest.TestCase):
    def test_request_changes_counts_as_rejected(self):
        reviews = [review(1, "request_changes"), review(2, "request_changes", error="checks"), review(3, "approve", risk="low"),
                   review(4, "approve", risk="medium"), review(5, "reject")]
        n = retro.compute([], reviews, {}, "acme-agent[bot]", NOW)
        self.assertEqual((n["reviews"]["reject"], n["reviews"]["approve"]), (3, 1),
                         "changes asked by a reviewer, an approval with risk above low, and the old word; never the system's checks")


if __name__ == "__main__":
    unittest.main()
