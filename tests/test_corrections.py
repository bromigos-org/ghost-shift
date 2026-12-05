"""The week's corrections (agentlib/corrections.py, the `corrections` kind;
the correction flywheel's first step): every request for changes,
every finding that comes back on several tickets and every revert, collected
by code with the case the replay suite needs; the model attributes each one
and proposes the smallest knowledge edits."""

from __future__ import annotations

import os
import unittest
from datetime import timedelta

import fake_github as fx

from agentlib import corrections, markers, schedules

import schedule as schedule_script

NOW = fx.markers.parse_time(fx.ago(minutes=0))


def review(repo, issue, sha, verdict, reasons, days_ago=1, engine="gate", error=""):
    return markers.ReviewEntry(repo, issue, sha, verdict, "medium", error=error, reasons=reasons, at=NOW - timedelta(days=days_ago), engine=engine)


class Collect(unittest.TestCase):
    def test_the_signals_and_their_cases(self):
        reviews = [review("app", 7, "a" * 40, "reject", ["[new] The migration drops the index users_email_idx without recreating it.", "Add a test."]),
                   review("site", 9, "b" * 40, "reject", ["The migration drops the index users_email_idx and never recreates it."]),
                   review("app", 8, "c" * 40, "approve", []),
                   review("app", 10, "d" * 40, "reject", ["Too old to count."], days_ago=12),
                   review("app", 11, "e" * 40, "reject", [], error="checks")]
        repos = {"app": {"closed_in_last_14_days": [{"number": 30, "title": "Revert \"Fast path\"", "author": "acme-agent[bot]",
                                                     "merged_at": fx.markers.iso(NOW - timedelta(days=2))}]}}
        found = corrections.collect(reviews, repos, "acme-agent[bot]", NOW)
        kinds = [s["kind"] for s in found["signals"]]
        self.assertEqual(kinds, ["repeat", "revert", "request_changes", "request_changes"])
        self.assertEqual(found["counts"], {"repeat": 1, "revert": 1, "request_changes": 2})
        repeat = found["signals"][0]
        self.assertEqual((repeat["tickets"], repeat["count"]), (["app#7", "site#9"], 2))
        first = next(s for s in found["signals"] if s["id"].startswith("rc:app#7:"))
        self.assertEqual((first["repo"], first["issue"], first["sha"]), ("app", 7, "a" * 40), "the case: where the replay finds it again")
        self.assertEqual(first["finding"], "The migration drops the index users_email_idx without recreating it.", "the round tag goes")
        self.assertEqual(found["attributions"], list(corrections.ATTRIBUTIONS))

    def test_capped(self):
        words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel", "india", "juliet", "kilo", "lima"]
        reviews = [review("app", n, f"{n:040x}", "reject", [f"{words[n % 12]}{n} {words[(n + 3) % 12]}{n} {words[(n + 7) % 12]}{n} fails"]) for n in range(60)]
        found = corrections.collect(reviews, {}, "bot", NOW)
        self.assertEqual((len(found["signals"]), found["more"]), (corrections.MAX_SIGNALS, 20))


class Kind(unittest.TestCase):
    TEXT = "---\nname: Corrections\nwhen: fri 16:10\ntools: [github-read]\nkind: corrections\nmay_file: 3\nfile_to: tracker\n---\nThe week's corrections.\n"

    def test_what_it_may_be(self):
        job = schedules.parse("corrections", self.TEXT)
        self.assertEqual((job.kind, job.file_to), ("corrections", "tracker"))
        for change in (("[github-read]", "[web]"), ("file_to: tracker\n", "file_to: tracker\nauto_start: true\n")):
            with self.assertRaises(schedules.ScheduleError, msg=change):
                schedules.parse("corrections", self.TEXT.replace(*change))

    def test_the_prompt_asks_for_an_attribution_per_signal(self):
        job = schedules.parse("corrections", self.TEXT)
        text, _named = schedule_script.build_prompt(fx.cfg(), job, [], NOW, "frontier")
        self.assertIn("`_corrections.json`", text)
        self.assertIn("could the ghost have reached the right answer from the materials it had", text)
        self.assertIn("`knowledge-edit`", text)
        self.assertIn("one line for VECTOR to decide", text)

    def test_this_repositorys_job_loads(self):
        here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schedules")
        if not os.path.exists(os.path.join(here, "corrections.md")):
            self.skipTest("a copy without it")
        job = schedules.load_one(here, "corrections")
        self.assertEqual((job.kind, job.may_file, job.file_to, job.shape, job.skip_unchanged), ("corrections", 3, "tracker", "ticket", True))
        self.assertTrue(job.when.startswith("daily"), "things move more than once a week")
        with open(os.path.join(here, "corrections.md"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("## For VECTOR to decide", text, "an ambiguity is VECTOR's to settle")
        self.assertIn("the founders' list", text)


if __name__ == "__main__":
    unittest.main()
