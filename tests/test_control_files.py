"""The control snapshot as three files, and reads that are counted
(docs/schedules.md, "What `github-read` gives the model" and "What fits the
model"). On 2026-12-02 the other company's funnel-doctor was handed a 297,677-character
`_control.json`, half of it reviewer verdicts it does not use; it paged
200,000 characters and stopped, and only its own words said so. No network."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

import test_prompt_fit as F

from agentlib import localmodel

import schedule  # scripts/schedule.py


class ThreeFiles(unittest.TestCase):
    def test_the_verdicts_and_the_accounts_have_files_of_their_own(self):
        state = {"snapshot_taken_at": "2026-12-02T03:30:00Z", "could_not_fetch": [],
                 "digests_last_8_days": [{"number": 40, "title": "Funnel doctor"}],
                 "review_verdicts_last_7_days": [{"repository": "app", "issue": 7, "verdict": "request_changes", "reasons": ["Stand-in more generous"]}],
                 "accounts_limited_last_7_days": [{"account": 2, "at": "2026-12-01T10:00:00Z", "reported_by": "work app#7"}]}
        with tempfile.TemporaryDirectory() as dest:
            schedule.write_control(dest, state)
            self.assertEqual(sorted(os.listdir(dest)), ["_accounts.json", "_control.json", "_reviews.json"])
            read = lambda name: json.load(open(os.path.join(dest, name)))  # noqa: E731
            self.assertEqual(set(read("_control.json")), {"snapshot_taken_at", "could_not_fetch", "digests_last_8_days"})
            self.assertEqual(read("_reviews.json")["review_verdicts_last_7_days"][0]["issue"], 7)
            self.assertEqual(read("_accounts.json")["accounts_limited_last_7_days"][0]["account"], 2)

    def test_a_list_that_could_not_be_read_is_an_empty_file_not_a_missing_one(self):
        with tempfile.TemporaryDirectory() as dest:
            schedule.write_control(dest, {"snapshot_taken_at": "t", "could_not_fetch": ["502 Bad Gateway"]})
            self.assertEqual(json.load(open(os.path.join(dest, "_reviews.json")))["review_verdicts_last_7_days"], [])
            self.assertEqual(json.load(open(os.path.join(dest, "_control.json")))["could_not_fetch"], ["502 Bad Gateway"])

    def test_every_note_names_the_three_files(self):
        for note in (schedule.DATA_NOTE, schedule.DATA_NOTE_LOCAL, schedule.CONTROL_FILES_NOTE.format(days=8)):
            for name in ("_control.json", "_reviews.json", "_accounts.json"):
                self.assertIn(name, note)
        self.assertEqual(set(schedule.WINDOW_SOURCES) & {"_reviews.json", "_accounts.json"}, {"_reviews.json", "_accounts.json"})


class CountedReads(unittest.TestCase):
    # The same folder and call as test_prompt_fit's (a 300k `_control.json`
    # beside three repositories), without running its tests again.
    setUp = F.Client.setUp
    run_on = F.Client.run_on

    def test_the_record_says_what_was_read_of_each_paged_file(self):
        standin = F.StandIn({"hive": 262_144}, read_first="_control.json")
        result = self.run_on("hive", standin, localmodel.Fit(262_144, 25, 60_000))
        self.assertTrue(result["ok"], result)
        reads = {r["file"]: r for r in result["reads"]}
        self.assertEqual((reads["_control.json"]["calls"], reads["_control.json"]["read"]), (1, 20_000))
        self.assertGreater(reads["_control.json"]["size"], 250_000)
        self.assertTrue(all(r["calls"] == 0 and r["read"] == 0 for name, r in reads.items() if name != "_control.json"),
                        "a paged file it never opened is in the record with nothing read")

    def test_overlapping_reads_count_once(self):
        self.assertEqual(localmodel.covered([(0, 20_000), (10_000, 30_000), (50_000, 60_000)]), 40_000)

    def test_the_cap_says_tool_calls_not_web_calls(self):
        with open(localmodel.__file__, encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("No more tool calls in this run", source)
        self.assertNotIn("No more web calls", source)


class TopLine(unittest.TestCase):
    def test_a_file_paged_and_left_before_its_end_is_said_by_the_script(self):
        result = {"ok": True, "reads": [{"file": "_control.json", "calls": 10, "read": 200_000, "size": 297_677},
                                        {"file": "_tracker.json", "calls": 6, "read": 109_226, "size": 109_226},
                                        {"file": "_reviews.json", "calls": 0, "read": 0, "size": 150_024}]}
        line = schedule.unread_top(result)
        self.assertIn("read 200,000 of 297,677 characters of `_control.json`", line)
        self.assertNotIn("_tracker.json", line, "read to its end")
        self.assertNotIn("_reviews.json", line, "never opened: in the record, not the line")

    def test_nothing_is_said_when_every_opened_file_was_read_to_its_end(self):
        self.assertEqual(schedule.unread_top({"ok": True, "reads": [{"file": "_control.json", "calls": 8, "read": 150_000, "size": 150_000}]}), "")
        self.assertEqual(schedule.unread_top({"ok": True}), "", "a Claude run has no such record")

    def test_the_record_is_held_to_its_shape(self):
        kept = schedule.reads_kept([{"file": "_control.json", "calls": 1, "read": 5, "size": 4},
                                    {"file": "a file\nwith a line break", "calls": 1, "read": 1, "size": 1},
                                    {"file": "x.json", "calls": True, "read": 1, "size": 1}, "junk"])
        self.assertEqual(kept, [{"file": "_control.json", "calls": 1, "read": 4, "size": 4}])


if __name__ == "__main__":
    unittest.main()


class ControlDigestsKey(unittest.TestCase):
    JOB = "---\nname: Funnel doctor\nwhen: daily 08:00\ntools: [github-read]\n{extra}---\nCompare with your last runs.\n"

    def parse(self, extra):
        from agentlib import schedules
        return schedules.parse("funnel-doctor", self.JOB.format(extra=extra))

    def test_own_means_this_job_and_left_out_means_every_job(self):
        self.assertEqual(self.parse("").control_digests, ())
        self.assertEqual(self.parse("control_digests: [own, ig-comment-topics, own]\n").control_digests, ("funnel-doctor", "ig-comment-topics"))

    def test_anything_else_is_refused(self):
        from agentlib import schedules
        for bad in ("control_digests: []\n", "control_digests: own\n", "control_digests: [Not-An-Id]\n",
                    "control_digests: [" + ", ".join(f"job-{n}" for n in range(11)) + "]\n"):
            with self.assertRaises(schedules.ScheduleError, msg=bad):
                self.parse(bad)
