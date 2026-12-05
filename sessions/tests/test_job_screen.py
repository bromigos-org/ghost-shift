"""What a job's own screen reads from the board (docs/sessions.md, "Schedules"):
each run named and linked, where its record sits, why it failed in plain words,
what came of a failed or missed run; each job's page, what it reads and pays
with, where it files, and whether it says what it is for. Names, never ids.
Needs a Postgres (SESSIONS_TEST_DSN)."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import schedboard  # noqa: E402
import test_schedboard as base  # noqa: E402  (as a module: its own tests run there)


class JobScreen(base.BoardTest):
    def test_each_run_and_each_job_carry_what_the_screen_needs(self):
        answer = self.board()
        brief = self.job(answer, "brief")
        ran = [r for r in brief["strip"] if r["outcome"] not in ("missed", "paused")]
        self.assertTrue(ran and all(r["run_id"].startswith("brief/") and r["record"]["session_id"] == brief["session_id"] for r in ran))
        self.assertTrue(all("missed_reason" in r for r in brief["strip"] if r["outcome"] == "missed"))
        watch = self.job(answer, "competitor-watch")
        failed = [r for r in watch["strip"] if r["outcome"] == "failed"]
        self.assertEqual(failed[-1]["failed_words"], schedboard.FAILED_WORDS["model"])
        for job in answer["jobs"]:
            self.assertIn(job["files_to"]["where"], ("tracker", "github", "none"))
            self.assertIsInstance(job["purpose_missing"], bool)
            self.assertTrue(any(c["kind"] == "model" for c in job["connections"]))
            self.assertIsNone(job["page"], "no job here keeps a page")


for _name in [n for n in dir(base.BoardTest) if n.startswith("test_")]:
    if _name not in vars(JobScreen):
        setattr(JobScreen, _name, None)
