"""The replay suite's cases from real tickets (agentlib/replaycases.py),
and the gate's agreement with people, in the retro."""

from __future__ import annotations

import unittest
from datetime import timedelta

import fake_github as fx

from agentlib import markers, replaycases, retro

NOW = fx.markers.parse_time(fx.ago(minutes=0))
SHA1, SHA2, SHA3 = "a" * 40, "b" * 40, "c" * 40


def review(issue, sha, verdict, engine="gate", days_ago=3, base="f" * 40):
    return markers.ReviewEntry("app", issue, sha, verdict, "low", at=NOW - timedelta(days=days_ago), engine=engine, base=base)


def merged(issue, pr, sha, days_ago=2):
    return {"repo": "app", "issue": issue, "pr": pr, "sha": sha, "at": NOW - timedelta(days=days_ago), "trial": False}


RUNS = [{"kind": "start", "repo": "app", "issue": 7, "task": "1" * 32, "at": NOW - timedelta(days=4)},
        {"kind": "start", "repo": "app", "issue": 8, "task": "2" * 32, "at": NOW - timedelta(days=4)}]
CONTRACTS = [{"kind": "contract", "repo": "app", "issue": 7, "task": "1" * 32}]
REVIEWS = [review(7, SHA1, "approve"), review(7, SHA1, "approve", engine="second"),
           review(8, SHA2, "reject", days_ago=4), review(8, SHA3, "approve"), review(8, SHA3, "reject", engine="second")]


class Cases(unittest.TestCase):
    def test_regression_and_capability_cases(self):
        found = {c["id"]: c for c in replaycases.cases([merged(7, 30, SHA1), merged(8, 31, SHA3)], REVIEWS, RUNS, CONTRACTS, NOW)}
        clean, corrected = found["app#7"], found["app#8"]
        self.assertEqual((clean["set"], clean["first_gate"], clean["gate_asked"], clean["contract"], clean["base"]),
                         ("regression", "approve", 0, True, "f" * 40))
        self.assertEqual((corrected["set"], corrected["first_gate"], corrected["gate_asked"], corrected["second"], corrected["contract"]),
                         ("capability", "request_changes", 1, "request_changes", False))
        self.assertEqual(clean["task"], "1" * 32, "what it was asked: the ticket's task, to replay it")

    def test_old_merges_and_trials_are_left_out(self):
        self.assertEqual(replaycases.cases([merged(7, 30, SHA1, days_ago=40), dict(merged(8, 31, SHA3), trial=True)], REVIEWS, RUNS, CONTRACTS, NOW), [])

    def test_a_merged_line_without_its_commit(self):
        line = {k: v for k, v in merged(7, 30, SHA1).items() if k != "sha"}
        (case,) = replaycases.cases([line], REVIEWS, RUNS, CONTRACTS, NOW)
        self.assertEqual((case["merged_sha"], case["base"]), ("", ""), "no commit to replay from, and no crash")

    def test_the_gate_against_people(self):
        found = replaycases.cases([merged(7, 30, SHA1), merged(8, 31, SHA3)], REVIEWS, RUNS, CONTRACTS, NOW)
        self.assertEqual(replaycases.agreement(REVIEWS, {"app#30"}, found), {"both": 2, "agreed": 1, "approved": 1, "reverted": 1})


class InTheRetro(unittest.TestCase):
    def test_the_rows(self):
        repos = {"app": {f"closed_in_last_{retro.DAYS}_days": [{"number": 40, "title": "Revert \"Fast path (#30)\"", "author": "acme-agent[bot]",
                                                                "merged_at": fx.markers.iso(NOW - timedelta(days=1)),
                                                                "closed_at": fx.markers.iso(NOW - timedelta(days=1))}]}}
        numbers = retro.compute(RUNS, REVIEWS, repos, "acme-agent[bot]", NOW, merged_lines=[merged(7, 30, SHA1), merged(8, 31, SHA3)], contracts=CONTRACTS)
        self.assertEqual({k: numbers["replay"][k] for k in ("cases", "regression", "capability", "with_contract")},
                         {"cases": 2, "regression": 1, "capability": 1, "with_contract": 1})
        self.assertEqual(numbers["replay"]["agreement"]["reverted"], 1, "the revert names the change it took back")
        text = retro.render(numbers)
        self.assertIn("| Replay suite (tickets merged in 30 days) | 2 cases: 1 merged with no request for changes, 1 after corrections", text)
        self.assertIn("| The gate as a judge | agreed with the second reviewer on 1 of 2 commits both judged; 1 of its 1 first-time approvals were reverted |", text)


if __name__ == "__main__":
    unittest.main()
