"""Scoring a candidate change on the replay suite (agentlib/replaycases.py
`score`, `compare`; scripts/replay.py `score`; slice 2): the gate
is asked again on each case with today's prompt and the candidate, scored
against the known outcomes and the second reviewer, and a candidate that
scores worse is refused."""

from __future__ import annotations

import unittest
from unittest import mock

import fake_github as fx

from agentlib import controlpaths, replaycases

import replay

CLEAN = {"id": "app#7", "repo": "app", "issue": 7, "pr": 30, "set": "regression", "base": "f" * 40, "merged_sha": "a" * 40,
         "first_sha": "a" * 40, "first_base": "f" * 40, "second": "approve"}
FIXED = {"id": "app#8", "repo": "app", "issue": 8, "pr": 31, "set": "capability", "base": "f" * 40, "merged_sha": "c" * 40,
         "first_sha": "b" * 40, "first_base": "e" * 40, "second": ""}


class Scoring(unittest.TestCase):
    def test_what_each_case_should_get(self):
        self.assertEqual(replaycases.expected(CLEAN), ("f" * 40, "a" * 40, "approve"))
        self.assertEqual(replaycases.expected(FIXED), ("e" * 40, "b" * 40, "request_changes"), "the commit the gate first judged")

    def test_a_score_and_a_worse_candidate(self):
        good = replaycases.score([CLEAN, FIXED], {"app#7": "approve", "app#8": "request_changes"})
        self.assertEqual({k: good[k] for k in ("answered", "right", "second", "second_agreed")}, {"answered": 2, "right": 2, "second": 1, "second_agreed": 1})
        lax = replaycases.score([CLEAN, FIXED], {"app#7": "approve", "app#8": "approve"})
        self.assertEqual(lax["wrong"], ["app#8"])
        worse, words = replaycases.compare(good, lax)
        self.assertTrue(worse)
        self.assertIn("candidate: 1 of 2 right", words)
        self.assertFalse(replaycases.compare(good, good)[0])
        self.assertEqual(replaycases.score([CLEAN], {"app#7": "unavailable"})["answered"], 0, "an unavailable answer scores nothing")


class TheCommand(unittest.TestCase):
    def test_both_prompts_on_every_readable_case(self):
        gh = mock.Mock()
        gh.issue.return_value = {"title": "Fix it", "body": "Done when it works."}
        gh.get.return_value = {"files": [{"filename": "src/a.py", "patch": "@@ -1 +1 @@\n-x\n+y"}]}
        asked = []

        def ask(cfg, case, found, template, key):
            asked.append((case["id"], template))
            return "approve" if template == "lax" or case["set"] == "regression" else "request_changes"
        with mock.patch.object(replay.prompts, "load_template", return_value="today"):
            base, cand, left = replay.score_candidate(fx.cfg(), gh, [CLEAN, FIXED], "lax", "key", ask=ask)
        self.assertEqual(asked, [("app#7", "today"), ("app#7", "lax"), ("app#8", "today"), ("app#8", "lax")])
        self.assertEqual((base["right"], cand["right"], left), (2, 1, []))
        self.assertTrue(replaycases.compare(base, cand)[0], "the lax candidate scores worse: refused")

    def test_a_case_github_cannot_give_is_left_out(self):
        gh = mock.Mock()
        gh.issue.side_effect = OSError("gone")
        with mock.patch.object(replay.prompts, "load_template", return_value="today"):
            base, cand, left = replay.score_candidate(fx.cfg(), gh, [CLEAN], "x", "key", ask=lambda *a: "approve")
        self.assertEqual((left, base["cases"]), (["app#7"], 0))

    def test_the_judge_is_where_ghosts_cannot_write_it(self):
        for path in ("scripts/agentlib/replaycases.py", "scripts/replay.py"):
            self.assertTrue(controlpaths.control_closed(path), path)


if __name__ == "__main__":
    unittest.main()
