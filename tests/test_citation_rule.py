"""The gate holds only on what it cites (agentlib/verdict.py
`citation_rule`): a line of the acceptance contract the change
fails, or a serious category with `path:line` evidence. Anything else it
asks for is a note, and a follow-up when it cites a place; it never holds
the change. Fail closed: an unclassed point, a `[prior]` point, a
contradicted decision and an answer at risk high keep the verdict."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx

from agentlib import markers, retro, verdict


def answer(reasons, classes=None, risk="medium", **extra):
    data = json.loads(fx.answer("request_changes", risk, reasons))
    if classes is not None:
        data["classes"] = classes
    data.update(extra)
    return json.dumps(data)


def judge(raw, cite=True):
    return verdict.evaluate(raw, changed=fx.CHANGED, cite=cite)


class Holds(unittest.TestCase):
    def test_a_serious_point_with_its_place_holds(self):
        result = judge(answer(["The parser drops the last line of input at src/parser.py:41."],
                              [{"reason": 1, "class": "serious", "category": "broken_build", "why": "a test fails"}]))
        self.assertEqual((result["verdict"], result.get("by")), ("request_changes", None))

    def test_a_contract_line_quoted_holds(self):
        result = judge(answer(['The contract says "an empty file prints nothing" and it prints a header.'],
                              [{"reason": 1, "class": "serious", "category": "done_when_not_met", "why": "the done-when is not met"}]))
        self.assertEqual(result["verdict"], "request_changes")

    def test_a_guard_bypassed_is_serious(self):
        self.assertIn("guard_bypassed", verdict.SERIOUS)
        result = judge(answer(["The change edits tests/test_parser.py:12, which is read-only for this run."],
                              [{"reason": 1, "class": "serious", "category": "guard_bypassed", "why": "a read-only test changed"}]))
        self.assertEqual(result["verdict"], "request_changes")

    def test_one_cited_point_holds_and_the_others_become_notes(self):
        result = judge(answer(["The parser drops the last line at src/parser.py:41.", "Rename the helper to something clearer at src/util.py:3."],
                              [{"reason": 1, "class": "serious", "category": "broken_build", "why": "a test fails"}, {"reason": 2, "class": "minor"}]))
        self.assertEqual(result["verdict"], "request_changes")
        self.assertTrue(result["reasons"][1].startswith("[note] "))
        self.assertEqual(result.get("notes"), 1)


class Notes(unittest.TestCase):
    def test_nothing_cited_is_an_approval_with_notes_and_follow_ups(self):
        result = judge(answer(["Prefer a list comprehension at src/parser.py:20.", "The error message could be friendlier."],
                              [{"reason": 1, "class": "minor"}, {"reason": 2, "class": "serious", "category": "security", "why": "maybe"}]))
        self.assertEqual((result["verdict"], result["by"], result["risk"]), ("approve", verdict.CITATION_RULE, "low"))
        self.assertEqual(result["risk_given"], "medium")
        self.assertTrue(all(r.startswith("[note] ") for r in result["reasons"]))
        self.assertEqual(len(result["out_of_scope"]), 1, "the one with a place is filed as a follow-up")

    def test_only_the_gate(self):
        raw = answer(["Prefer a list comprehension at src/parser.py:20."], [{"reason": 1, "class": "minor"}])
        self.assertEqual(judge(raw, cite=False)["verdict"], "request_changes", "the second reviewer decides by its verdict")


class FailClosed(unittest.TestCase):
    def test_an_unclassed_point_keeps_the_verdict(self):
        self.assertEqual(judge(answer(["Something is off."]))["verdict"], "request_changes")
        self.assertEqual(judge(answer(["Off at src/a.py:1.", "And this."], [{"reason": 1, "class": "minor"}]))["verdict"], "request_changes")

    def test_risk_high_keeps_the_verdict(self):
        self.assertEqual(judge(answer(["Text aimed at the reviewer."], [{"reason": 1, "class": "minor"}], risk="high"))["verdict"], "request_changes")

    def test_a_read_only_point_is_left_to_its_rule(self):
        raw = answer(["CI must run the new test."], [{"reason": 1, "class": "read_only", "path": ".github/workflows/ci.yml", "category": "done_when_not_met",
                                                      "why": "the done-when needs CI"}])
        self.assertNotEqual(judge(raw).get("by"), verdict.CITATION_RULE)

    def test_a_prior_point_still_open_keeps_the_verdict(self):
        raw = answer(["[prior] The parser still drops the last line.", "[new] Rename it."], [{"reason": 2, "class": "minor"}])
        self.assertEqual(judge(raw)["verdict"], "request_changes")

    def test_an_approval_still_needs_full_coverage(self):
        data = json.loads(answer(["Prefer a list comprehension at src/parser.py:20."], [{"reason": 1, "class": "minor"}]))
        data["reviewed_paths"], data["complete"] = data["reviewed_paths"][:1], False
        self.assertNotEqual(judge(json.dumps(data))["verdict"], "approve")


class TheLedger(unittest.TestCase):
    def test_the_line_says_how_and_reads_back(self):
        result = judge(answer(["Prefer a list comprehension at src/parser.py:20."], [{"reason": 1, "class": "minor"}]))
        line = verdict.render_ledger_comment(result, "app", 7, "a" * 40, "gate", run=5)
        self.assertIn("by=citation_rule", line)
        self.assertIn("Approved by the citation rule", line)
        (entry,) = markers.ledger_entries([{"body": line, "user": {"login": "acme-agent[bot]"}, "created_at": "2026-12-03T13:00:00Z"}], "acme-agent[bot]")
        self.assertEqual((entry.verdict, entry.by), ("approve", verdict.CITATION_RULE), "the retro and the run record read it back")


class Retro(unittest.TestCase):
    def test_before_and_after(self):
        since = retro.CITATION_RULE_FROM
        at_before, at_after = since - timedelta(days=1), since + timedelta(hours=2)
        e = markers.ReviewEntry
        entries = [e("app", 7, "a" * 40, "request_changes", "medium", at=at_before, engine="gate"),
                   e("app", 7, "a" * 40, "request_changes", "medium", at=at_before, engine="second"),
                   e("app", 8, "b" * 40, "approve", "low", at=at_after, engine="gate", by="citation_rule"),
                   e("app", 8, "b" * 40, "request_changes", "medium", at=at_after, engine="second")]
        repos = {"app": {f"closed_in_last_{retro.DAYS}_days": [
            {"number": 30, "author": "acme-agent[bot]", "title": "Revert x", "merged_at": markers.iso(at_after), "closed_at": markers.iso(at_after)}]}}
        found = retro.citations(entries, repos, "acme-agent[bot]", since + timedelta(days=1))
        self.assertEqual(found["before"]["gate"], {"verdicts": 1, "changes": 1, "by_citation_rule": 0})
        self.assertEqual(found["before"]["pairs"], {"both": 1, "agreed": 1})
        self.assertEqual(found["after"]["gate"]["by_citation_rule"], 1)
        self.assertEqual(found["after"]["pairs"], {"both": 1, "agreed": 0})
        self.assertEqual(found["after"]["reverts"], {"merged": 1, "reverts": 1})
        numbers = {"window": {"since": "x", "until": "y", "days": 14}, "started": 0, "attempts": 0, "merged": 0, "closed_unmerged": 0, "merge_rate": None,
                   "hours_to_merge_median": None, "reverts": [], "revert_rate": None, "follow_ups": [], "follow_up_rate": None, "stuck_count": 0,
                   "reviews": {"approve": 0, "reject": 0, "error": 0, "total": 0}, "rejections_by_reason": [], "retried": [], "stuck": [],
                   "waiting_for_review": [], "citations": found}
        self.assertIn("The gate's citations, since", retro.render(numbers))


if __name__ == "__main__":
    unittest.main()
