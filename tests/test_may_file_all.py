"""`may_file: all`: a job that files everything new it finds, with no count
of its own (docs/schedules.md). What bounds it is what one issue holds, one
ticket per finding, and what the tick creates at once. No network."""

from __future__ import annotations

import unittest
from datetime import date

import fake_github as fx

import schedule as steps
from agentlib import schedcatalog, scheduledraft, schedules, trackeritems

TEXT = ("---\nname: Scout\nwhen: daily 08:00\ntools: [web]\nmodel: local\ncitations: true\nfile_to: tracker\nshape: ticket\nmay_file: {n}\n{extra}---\n"
        "Read the news and propose what is worth building.\n")


def proposal(n, why="It matters. "):
    words = ("alpha", "bravo", "cedar", "delta", "ember", "flint", "gamma", "haven", "indigo", "jumbo", "karma", "lunar", "mango", "noble", "ocean")
    return {"title": f"Add the {words[n % 15]} {words[(n // 15 + 3) % 15]} {words[(n * 7 + 1) % 15]} panel {n}", "why": why, "acceptance": "Done when it shows.",
            "kind": "feature", "repo": "app", "size": 50, "evidence": "https://example.com/a", "paths": []}


class All(unittest.TestCase):
    def job(self, n="all", extra=""):
        return schedules.parse("scout", TEXT.format(n=n, extra=extra))

    def test_it_loads_and_a_number_past_the_engines_still_does_not(self):
        self.assertEqual(self.job().may_file, schedules.ALL)
        for bad in ("11", "many", "-1"):
            with self.assertRaises(schedules.ScheduleError):
                self.job(bad)

    def test_never_with_tickets_that_start_work_by_themselves(self):
        for text in ("---\nname: X\nwhen: daily 08:00\ntools: [github-read]\nmay_file: all\nauto_start: true\n---\nA prompt that is long enough.\n",
                     "---\nname: X\nwhen: daily 08:00\ntools: [github-read]\nmay_file: all\n---\nA prompt that is long enough.\n"):
            with self.assertRaisesRegex(schedules.ScheduleError, "may_file: all"):
                schedules.parse("x", text)

    def test_every_proposal_is_asked_for_and_the_number_still_holds_where_there_is_one(self):
        raw = [proposal(n) for n in range(14)]
        items, notes, _ = steps.shaped_tracker_items(raw, self.job(), fx.cfg())
        self.assertEqual(len(items), 14, notes)
        items, notes, _ = steps.shaped_tracker_items(raw, self.job(2), fx.cfg())
        self.assertEqual(len(items), 2)
        self.assertTrue(any("over this job's 2" in note for note in notes))

    def test_what_one_issue_cannot_hold_is_said_and_the_rest_is_still_read(self):
        items, notes, _ = steps.shaped_tracker_items([proposal(n, "It matters to people. " * 44) for n in range(50)], self.job(), fx.cfg())
        self.assertLess(len(items), 50)
        self.assertTrue(any("as long as one issue can hold" in note for note in notes))
        ((_, _, read),) = trackeritems.requests(trackeritems.block("scout", 9, items))
        self.assertEqual(len(read), len(items))

    def test_a_drafted_change_keeps_it_and_a_new_job_cannot_have_it(self):
        now = TEXT.format(n="all", extra="")
        text, job, _notes, _model = scheduledraft.make({"action": "change", "id": "scout", "set": {"when": "daily 09:00"}, "because": "x"}, now, date(2026, 12, 22))
        self.assertEqual(job.may_file, schedules.ALL)
        with self.assertRaises(scheduledraft.DraftError):
            scheduledraft.check("scout", text, None)
        with self.assertRaises(scheduledraft.DraftError):
            scheduledraft.check("scout", text, TEXT.format(n="2", extra=""))

    def test_the_store_takes_what_it_is_sent(self):
        self.assertEqual(schedcatalog.STORE_MOST, 50)


if __name__ == "__main__":
    unittest.main()
