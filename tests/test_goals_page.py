"""The draft Goals page: a daily job keeps a pinned page of
this quarter's objectives, each with its written check and "Not measured",
from goals.md alone: no tracker read, no other job's digests, no live
numbers (schedules/goals-page.md, pages/goals-page.json; docs/goals.md,
"The Goals page").

The page's table is fixed in its file, so it is held here to goals.md as it
stands: an objective added, changed or removed in goals.md fails this test
until the page file says the same."""
import json
import os
import unittest

from fake_github import own_business, taken_copy
from agentlib import goals, pagefile, schedules

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOB = "goals-page"
NOT_MEASURED = "Not measured"
COLUMNS = ["Objective", "What it is", "Check", "Measured"]


class GoalsPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if own_business().org != "bromigos-org" or taken_copy():
            raise unittest.SkipTest("this schedule belongs to Bromigos")

    def setUp(self):
        self.job = schedules.load_one(os.path.join(ROOT, "schedules"), JOB)
        self.page = pagefile.load(ROOT, JOB)
        self.goals = goals.load(os.path.join(ROOT, goals.PATH))
        self.assertIsNotNone(self.goals, "this business keeps goals.md")

    def table(self) -> dict:
        (table,) = [w for w in self.page["widgets"] if w["kind"] == "table"]
        return table

    def test_a_daily_job_keeps_the_page(self):
        self.assertTrue(self.job.page)
        self.assertEqual(self.job.when.split()[0], "daily")
        self.assertFalse(self.job.skip_unchanged)
        self.assertEqual((self.job.may_file, self.job.model), (0, "local"))

    def test_the_job_reads_only_the_goals_file(self):
        # No tracker, no repositories' snapshot, no web: goals.md, and only its own earlier digests.
        self.assertEqual(self.job.tools, ("goals-read",))
        self.assertEqual(self.job.control_digests, (JOB,))

    def test_the_page_is_pinned_and_says_it_is_a_draft(self):
        self.assertEqual(self.page["title"], "Goals")
        self.assertTrue(self.page["pinned"])
        with open(os.path.join(ROOT, "pages", f"{JOB}.json"), encoding="utf-8") as handle:
            self.assertIs(json.load(handle).get("generated_note"), False, "the note is fixed in the file; the model writes nothing on the page")
        (note,) = [w for w in self.page["widgets"] if w["id"] == pagefile.NOTE_ID]
        self.assertIn("draft", note["options"]["text"].lower())
        self.assertIn("no live numbers", note["options"]["text"])
        # Nothing on it reads a source: a draft without live metrics.
        self.assertEqual([w["id"] for w in self.page["widgets"] if w.get("source")], [])
        self.assertEqual(pagefile.fills(self.page), [])

    def test_the_table_is_every_objective_with_its_check_not_measured(self):
        options = self.table()["options"]
        self.assertEqual(options["columns"], COLUMNS)
        expected = [[o.id, o.text, o.check, NOT_MEASURED] for o in self.goals.objectives]
        self.assertEqual(options["rows"], expected,
                         "pages/goals-page.json must list goals.md's objectives, in order, each with its check and \"Not measured\"")

    def test_the_run_sends_the_table_as_the_file_says_it(self):
        body = pagefile.save_body(self.page, JOB, "", f"{JOB}-1-1", "this run")
        self.assertEqual(body["name"], JOB)
        (table,) = [w for w in body["widgets"] if w["kind"] == "table"]
        self.assertEqual(table["options"]["rows"], self.table()["options"]["rows"])
        self.assertTrue(all(row[-1] == NOT_MEASURED for row in table["options"]["rows"]))


if __name__ == "__main__":
    unittest.main()
