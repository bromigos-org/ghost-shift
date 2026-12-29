"""No reviewer seat loses an answer or a finding because its words run long (2026-12-17).

The lead dropped plan reviews whose reason was over 300 characters, and big tickets without a review wait for a person. This runs every
reviewer's own parser on a valid answer with one very long field: the words may be cut, the verdict and the finding may not be lost."""

from __future__ import annotations

import json
import unittest

import fake_github  # noqa: F401 - puts scripts/ on the path
from agentlib import standins, testreview, usersession, verdict, visionjudge

LONG = "The old records no longer load after this change, " * 60
CHANGED = ["src/a.py", "tests/test_a.py"]


class LongFindings(unittest.TestCase):
    def test_the_gate_and_the_second_reviewer(self):
        answer = {"verdict": "request_changes", "risk": "high", "reasons": [LONG], "reviewed_paths": CHANGED, "omitted_paths": [], "complete": True, "limitations": []}
        found = verdict.evaluate(json.dumps(answer), "ok", "", changed=CHANGED)
        self.assertEqual((found["verdict"], len(found["reasons"])), ("request_changes", 1))
        self.assertTrue(found["reasons"][0].startswith("The old records"))

    def test_the_test_reviewer(self):
        found = testreview.parse(json.dumps({"verdict": "refuse", "checked": ["tests/test_a.py"],
                                             "findings": [{"path": "tests/test_a.py", "line": 4, "why": LONG}]}), ["tests/test_a.py"])
        self.assertEqual((found["verdict"], len(found["findings"])), ("refuse", 1))
        self.assertEqual(len(found["findings"][0]["why"]), testreview.MAX_WHY_CHARS)

    def test_the_stand_in_check(self):
        found = standins.parse(json.dumps({"hits": [{"kind": "weakened", "path": "tests/test_a.py", "line": 4, "why": LONG}]}), CHANGED)
        self.assertEqual(len(found or []), 1)

    def test_the_design_judge(self):
        answer = {"verdict": "fail", "scores": {key: 1 for key, _ in visionjudge.RUBRIC}, "summary": LONG,
                  "points": [{"plain": LONG, "severity": "blocking", "where": LONG, "detail": LONG}]}
        found = visionjudge.parse(json.dumps(answer))
        self.assertEqual((found["ok"], found["verdict"], len(found["points"])), (True, "fail", 1))

    def test_the_user_session(self):
        found = usersession.parse_turn(json.dumps({"verdict": [{"n": 1, "state": usersession.STATES[1], "evidence": LONG}], "summary": LONG}), {1})
        self.assertEqual(found["verdict"][1]["state"], usersession.STATES[1])


if __name__ == "__main__":
    unittest.main()
