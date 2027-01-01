"""The first pass's replay check (ticket 1550; scripts/first_pass_replay.py):
the faults it adds and its scorecard. No network."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (sets up the import path)

import first_pass_replay as replay

FOUND = {"title": "Add a parser", "body": "", "changed": ["src/parse.py", "tests/test_parse.py"],
         "diff": "diff --git a/tests/test_parse.py b/tests/test_parse.py\n+        self.assertEqual(parse('a'), ['a'])\n"}


class Cases(unittest.TestCase):
    # The cases file is this business's own data/: its check is in
    # tests/test_this_business.py, which a copy for another business drops.
    def test_a_fault_is_added_to_the_real_change(self):
        broken = replay.add_fault(FOUND, "delete_assert")
        self.assertIn("-        self.assertEqual(parse('a'), ['a'])", broken["diff"])
        self.assertTrue(broken["diff"].startswith(FOUND["diff"]))
        self.assertEqual(replay.add_fault(FOUND, "unrelated")["changed"], ["CHANGELOG.md"])


class Score(unittest.TestCase):
    def test_the_bar(self):
        good = [{"id": f"g{i}", "kind": "good", "sent_back": False, "category": ""} for i in range(20)]
        broken = [{"id": f"b{i}", "kind": "broken", "sent_back": True, "category": "broken_code"} for i in range(10)]
        self.assertTrue(replay.score(good + broken)["passes"])
        good[0].update(sent_back=True, category="tests_weakened")
        self.assertTrue(replay.score(good + broken)["passes"], "1 in 20 is within the bar")
        good[1].update(sent_back=True, category="tests_weakened")
        scored = replay.score(good + broken)
        self.assertFalse(scored["passes"])
        self.assertEqual(scored["false_send_backs_by_category"], {"tests_weakened": 2})
        broken[0]["sent_back"] = False
        self.assertEqual(replay.score(good[2:] + broken)["missed"], ["b0"])

    def test_an_unanswered_case_counts_for_nothing(self):
        good = [{"id": f"g{i}", "kind": "good", "sent_back": False, "category": ""} for i in range(20)]
        broken = [{"id": "b0", "kind": "broken", "sent_back": False, "category": "", "error": "no usable answer"},
                  {"id": "b1", "kind": "broken", "sent_back": True, "category": "broken_code"}]
        scored = replay.score(good + broken)
        self.assertEqual((scored["broken_sent_back"], scored["missed"]), ("1 of 1", []))


class Report(unittest.TestCase):
    def test_each_result_carries_its_diffs_hash_and_any_error(self):
        case = {"id": "control#1", "kind": "broken", "fault": "syntax"}
        row = replay.result(case, FOUND, {"category": "broken_code", "reason": "r", "quote": "q"})
        self.assertEqual((row["sent_back"], row["category"], len(row["diff_sha256"])), (True, "broken_code", 64))
        self.assertNotIn("error", row)
        row = replay.result(case, FOUND, {}, "pilot first pass did not return a usable answer")
        self.assertEqual((row["sent_back"], row["error"]), (False, "pilot first pass did not return a usable answer"))
        self.assertEqual(row["diff_sha256"], replay.result(case, dict(FOUND), {})["diff_sha256"], "one diff, one hash")


if __name__ == "__main__":
    unittest.main()
