"""Which tracker and weekly digest inputs the Goals page job may read under
the page-job guard as it stands (ticket 1187; docs/goals.md, "What the Goals
page may read under the page-job guard").

The guard is not copied here: each case writes a variant of a copy of
schedules/goals-page.md (tests/fixtures/goals_page_inputs/, held to the real
job) into a folder of its own and runs the guard's own
test (tests/test_page_jobs.py, `test_every_page_job_that_reads_the_tracker_
names_its_tickets`) on that folder. The parser is the real one
(`schedules.load_one`), and the tracker cut is the prepare step's own
(`trackerread.narrowed`, scripts/schedule.py, "A job that keeps a page and
names its tickets gets only those"). No network."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import schedules, trackerread, week

import test_page_jobs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOB = "goals-page"
GUARD = "test_every_page_job_that_reads_the_tracker_names_its_tickets"
FIXTURE = os.path.join(ROOT, "tests", "fixtures", "goals_page_inputs", JOB + ".md")
TICKET = "\nSay where ticket 1187 stands.\n"


class GoalsPageInputs(unittest.TestCase):
    def setUp(self):
        # A copy of schedules/goals-page.md, so these checks run in every copy of the engine (the public tree carries its own
        # schedules/, not this one); test_the_fixture_is_the_goals_job_as_the_guard_reads_it holds it to the real job.
        with open(FIXTURE, encoding="utf-8") as handle:
            self.text = handle.read()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def variant(self, tools=None, control=None, more=(), prompt_more=""):
        """The Goals job's file, as it is, or with its `tools` and `control_digests` lines set to these and `more` lines added."""
        text = self.text
        if tools is not None or more:
            head, _sep, body = text.partition("\n---\n")
            lines = [line for line in head.splitlines() if not line.startswith(("tools:", "control_digests:"))]
            lines += [f"tools: [{', '.join(tools or ['goals-read'])}]", f"control_digests: [{', '.join(control or ['own'])}]", *more]
            text = "\n".join(lines) + "\n---\n" + body
        text += prompt_more
        folder = os.path.join(self.tmp.name, f"case{len(os.listdir(self.tmp.name))}")
        os.makedirs(os.path.join(folder, "schedules"))
        with open(os.path.join(folder, "schedules", JOB + ".md"), "w", encoding="utf-8") as handle:
            handle.write(text)
        return folder

    def guard(self, folder):
        """The guard's own test, run on `folder`'s schedules: 'pass', 'fail' or 'not applied'."""
        result = unittest.TestResult()
        with mock.patch.object(test_page_jobs, "ROOT", folder):
            test_page_jobs.Narrowed(GUARD).run(result)
        if result.errors:
            raise AssertionError(result.errors[0][1])
        if result.skipped:
            return "not applied"
        return "fail" if result.failures else "pass"

    def load(self, folder):
        """The real parser: a ScheduleError here is the parser refusing the job."""
        return schedules.load_one(os.path.join(folder, "schedules"), JOB)

    def test_the_job_as_it_stands_reads_no_tracker_and_the_guard_does_not_apply(self):
        folder = self.variant()
        job = self.load(folder)
        self.assertEqual((job.tools, job.control_digests, job.page, job.model), (("goals-read",), (JOB,), True, "local"))
        self.assertEqual(self.guard(folder), "not applied")

    def test_the_fixture_is_the_goals_job_as_the_guard_reads_it(self):
        real = os.path.join(ROOT, "schedules", JOB + ".md")
        if not os.path.exists(real):
            self.skipTest("this copy keeps no Goals page job of its own; the checks above ran on the fixture")
        job, copy = schedules.load_one(os.path.dirname(real), JOB), self.load(self.variant())

        def read(j):
            # What the guard (tests/test_page_jobs.py) and the parser's input rules read.
            return (j.tools, j.control_digests, j.digests_from, j.page, j.model, trackerread.named_refs(j.prompt))

        self.assertEqual(read(copy), read(job), "tests/fixtures/goals_page_inputs/goals-page.md no longer matches schedules/goals-page.md")

    def test_without_the_tracker_it_may_name_the_weekly_recaps_earlier_digests(self):
        folder = self.variant(tools=["goals-read"], control=["own", "weekly-recap"])
        self.load(folder)  # the parser takes it (it refuses `digests_from` without `github-read`, below)
        self.assertEqual(self.guard(folder), "not applied", "a page job that reads no tracker is outside the guard")
        # The same line with the tracker read: now the guard applies and refuses it.
        self.assertEqual(self.guard(self.variant(tools=["goals-read", "tracker-read"], control=["own", "weekly-recap"], prompt_more=TICKET)), "fail")

    def test_with_the_tracker_it_must_name_its_tickets(self):
        self.assertEqual(self.guard(self.variant(tools=["goals-read", "tracker-read"])), "fail")
        named = self.variant(tools=["goals-read", "tracker-read"], prompt_more=TICKET)
        self.load(named)
        self.assertEqual(self.guard(named), "pass")

    def test_with_the_tracker_it_reads_only_its_own_digests(self):
        folder = self.variant(tools=["goals-read", "tracker-read"], control=["own", "weekly-recap"], prompt_more=TICKET)
        self.load(folder)  # the parser takes it; the guard refuses it
        self.assertEqual(self.guard(folder), "fail")

    def test_with_the_tracker_todays_recap_whole_needs_github_read(self):
        with self.assertRaisesRegex(schedules.ScheduleError, "digests_from"):
            self.load(self.variant(tools=["goals-read", "tracker-read"], more=["digests_from: [weekly-recap]"], prompt_more=TICKET))
        folder = self.variant(tools=["goals-read", "github-read", "tracker-read"], more=["digests_from: [weekly-recap]"], prompt_more=TICKET)
        self.load(folder)
        self.assertEqual(self.guard(folder), "pass")


class NarrowedTrackerHasNoCycle(unittest.TestCase):
    """A page job on the lab's model gets the tracker cut to the tickets its
    prompt names: items only, no catalog, so no cycle counts."""

    def snapshot(self):
        catalog = {"cycles": [{"name": "Week of 2026-12-14", "when": "current", "done": 5, "total": 12},
                              {"name": "Week of 2026-12-07", "when": "past", "done": 9, "total": 9}]}
        item = {"ref": "ticket 1187", "url": "https://tracker.example/ticket 1187", "title": "Goals inputs", "state": "Todo", "group": "unstarted"}
        return {"schema": 1, "could_not_fetch": [], "trackers": [{"kind": "plane", "workspace": "bromigos", "web": "", "documents": [], "documents_note": "",
                                                                  "projects": [{"identifier": "BROMI", "found": True, "items": [item], "more": 0,
                                                                                "catalog": catalog}]}]}

    def test_the_whole_snapshot_counts_this_weeks_cycle_and_the_narrowed_one_does_not(self):
        whole = self.snapshot()
        self.assertEqual(week.cycles(whole), [{"project": "BROMI", "name": "Week of 2026-12-14", "done": 5, "total": 12}])
        cut = trackerread.narrowed(whole, ["ticket 1187"])
        self.assertEqual([i["ref"] for i in cut["trackers"][0]["projects"][0]["items"]], ["ticket 1187"])
        self.assertEqual(week.cycles(cut), [])
        self.assertEqual(week.cycle_line(week.cycles(cut)), "This week's cycle: none current in the tracker.")


if __name__ == "__main__":
    unittest.main()
