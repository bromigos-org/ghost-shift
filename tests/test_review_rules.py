"""Review rules that earn their place (ticket 718, scripts/agentlib/reviewrules.py):
the rules the gate learned live in review-rules.yml with a state, the
reviewer is shown the active and candidate ones, and the retro keeps each
rule's record and proposes promotions, retirements and new candidates."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
from fake_github import NOW

import review
from agentlib import config, controlpaths, retro, reviewrules

RULE = """rules:
  report-matches-what-ran:
    state: candidate
    heading: "Report does not match what ran"
    since: "2026-12-02"
    rule: "What the pull request reports as run must match the diff."
    evidence: ["Learned from the findings"]
  old-rule:
    state: disabled
    heading: "An old rule"
    since: "2026-11-01"
    rule: "Something the reviewer no longer checks for."
  proven:
    state: active
    heading: "A proven rule"
    since: "2026-11-20"
    rule: "Something the reviewer checks every change for."
    evidence: ["caught 4 times, held once"]
"""


class TheFile(unittest.TestCase):
    def test_this_businesss_file_holds_its_shape_and_is_on_the_stricter_path(self):
        # A business's review-rules.yml is its own (none until its gate learns
        # one); agents' first learned rule is in tests/test_this_business.py.
        rules = reviewrules.load(config.repo_root())
        self.assertTrue(all(r["state"] in reviewrules.STATES for r in rules))
        self.assertEqual(controlpaths.control_gated("review-rules.yml"), "review-rules.yml")

    def test_the_shape(self):
        rules = reviewrules.parse(RULE)
        self.assertEqual([(r["id"], r["state"]) for r in rules], [("report-matches-what-ran", "candidate"), ("old-rule", "disabled"), ("proven", "active")])
        bad = {
            "a state of another kind": RULE.replace("state: candidate", "state: trial"),
            "an active rule with no evidence": RULE.replace('    evidence: ["caught 4 times, held once"]\n', ""),
            "a heading with a colon": RULE.replace('"A proven rule"', '"A proven: rule"'),
            "the same heading twice": RULE.replace('"An old rule"', '"A proven rule"'),
            "a rule too short": RULE.replace('"Something the reviewer no longer checks for."', '"Short."'),
            "an unknown field": RULE.replace("    since: \"2026-11-01\"\n", "    since: \"2026-11-01\"\n    weight: 3\n"),
            "no day": RULE.replace('"2026-11-01"', '"yesterday"'),
            "another key": RULE + "notes: x\n",
        }
        for what, text in bad.items():
            with self.assertRaises(reviewrules.RulesError, msg=what):
                reviewrules.parse(text)
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(reviewrules.load(root), [], "no file, no rules")


class TheReviewerIsShownThem(unittest.TestCase):
    def test_active_as_checks_candidates_on_trial_disabled_never(self):
        text = reviewrules.prompt_text(reviewrules.parse(RULE))
        self.assertIn("## Rules learned from earlier reviews", text)
        checks, trial = text.split("On trial:")
        self.assertIn("- A proven rule: Something the reviewer checks every change for.", checks)
        self.assertIn("- Report does not match what ran:", trial)
        self.assertNotIn("An old rule", text)
        self.assertEqual(reviewrules.prompt_text([]), "")

    def test_the_gates_prompt_carries_them_and_a_broken_file_is_left_out(self):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "review-rules.yml"), "w", encoding="utf-8") as handle:
                handle.write(RULE)
            with mock.patch.object(config, "repo_root", lambda: root):
                text = review.build_prompt(fx.cfg(), "app", "S.", "#1", "t", "b", "it", "ib", "diff", [])
            self.assertIn("- A proven rule: Something the reviewer checks every change for.", text)
            with open(os.path.join(root, "review-rules.yml"), "w", encoding="utf-8") as handle:
                handle.write(RULE.replace("state: candidate", "state: trial"))
            with mock.patch.object(config, "repo_root", lambda: root), mock.patch("sys.stdout") as out:
                text = review.build_prompt(fx.cfg(), "app", "S.", "#1", "t", "b", "it", "ib", "diff", [])
            self.assertNotIn("Rules learned from earlier reviews", text)
            self.assertIn("the learned review rules were left out", "".join(c.args[0] for c in out.write.call_args_list))


class TheRecord(unittest.TestCase):
    def test_promote_retire_and_try(self):
        rules = reviewrules.parse(RULE)
        rows = [{"heading": "Report does not match what ran", "given": 5, "catches": 3, "holds": 1},
                {"heading": "A proven rule", "given": 4, "catches": 0, "holds": 3},
                {"heading": "Unchecked return value", "given": 4, "catches": 1, "holds": 0},
                # The rubric's own check since control#1126 (GS-369): never proposed as a new rule.
                {"heading": "Swallowed error", "given": 4, "catches": 1, "holds": 0},
                {"heading": "Stand-in more generous than the real thing", "given": 60, "catches": 5, "holds": 0},
                {"heading": "Design judge, blocking", "given": 9, "catches": 3, "holds": 0},
                {"heading": "Rare finding", "given": 2, "catches": 1, "holds": 0}]
        found = reviewrules.report(rules, rows)
        self.assertEqual([(r["id"], r["proposal"]) for r in found["rules"]], [("report-matches-what-ran", "promote"), ("old-rule", None), ("proven", "disable")])
        self.assertEqual([r["heading"] for r in found["new"]], ["Unchecked return value"], "not the rubric's, not the design judge's, not a rare one")
        held = reviewrules.report(rules, [dict(rows[0], holds=2)])
        self.assertIsNone(held["rules"][0]["proposal"], "too many false holds for its catches")

    def test_the_retro_lists_them(self):
        def verdict(at, verdict_, reasons, by=""):
            return SimpleNamespace(repo="app", issue=7, at=at, verdict=verdict_, reasons=reasons, by=by, error="", engine="gate", risk="low", model="m",
                                   tokens={}, records=None, sha="a" * 40, base="", run=0, round=1)
        entries = [verdict(NOW - timedelta(days=2), "request_changes", ["[must] Report does not match what ran: the PR says the mutation test ran."]),
                   verdict(NOW - timedelta(days=1), "approve", ["[ok] Fine."])]
        with mock.patch.object(reviewrules, "load", lambda root=None: reviewrules.parse(RULE)):
            numbers = retro.compute([], entries, {}, fx.BOT, NOW)
        mine = next(r for r in numbers["review_rules"]["rules"] if r["id"] == "report-matches-what-ran")
        self.assertEqual((mine["given"], mine["catches"]), (1, 1))
        self.assertIn("- Report does not match what ran (candidate): given 1, caught 1, held 0", retro.render(numbers))


if __name__ == "__main__":
    unittest.main()
