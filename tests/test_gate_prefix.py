"""The gate's prompt is built for the provider's prompt cache:
the rubric, the learned rules and the decision records come first and are
the same bytes for every review of a repository with the same records; the
per-prompt tag and every block that changes come after. Every gate line
records the prompt's size and that prefix, also when the gateway gives no
usage."""

import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import fake_github as fx  # noqa: E402
import review as reviewing  # noqa: E402
from agentlib import markers, reviewtokens  # noqa: E402

DECISIONS = "## 20261130-214345 — Scheduled jobs run often on local models\nStatus: accepted (the owner, 2026-11-30)\nThe body.\n"


def prompt(issue: str, diff: str, facts, **kw) -> str:
    return reviewing.build_prompt(fx.cfg(), "app", f"Proposed change for issue {issue}.", issue, "A title", "A body", "Issue title", "Issue body",
                                  diff, facts, acceptance="Done when: it works.", changed=["a.py"], decisions=DECISIONS, ci="", **kw)


class StablePrefix(unittest.TestCase):
    def test_two_prompts_for_the_same_repo_share_their_prefix_up_to_the_first_variable_block(self):
        one = prompt("#1", "diff --git a/a.py b/a.py\n+x = 1\n", ["One fact."])
        two = prompt("#2", "diff --git a/b.py b/b.py\n+y = 2\n", ["Another fact."], previous=["a finding"], delta="", round_no=1, rounds=3)
        cut = reviewing.stable_prefix(one)
        self.assertGreater(cut, 0)
        self.assertEqual(cut, reviewing.stable_prefix(two))
        self.assertEqual(one[:cut], two[:cut], "the same bytes up to the data tag line")
        self.assertNotEqual(one[cut:cut + 120], two[cut:cut + 120], "each prompt's own tag starts where the prefix ends")
        prefix = one[:cut]
        self.assertIn("----- END DECISION RECORDS", prefix, "the decision records are in the prefix")
        self.assertIn("Contradicts decision", prefix, "and the rubric's lines on them")
        for variable in ("BEGIN PR TITLE", "BEGIN ISSUE BODY", "BEGIN DIFF", "One fact.", "BEGIN CHANGED FILES"):
            self.assertNotIn(variable, prefix)
            self.assertIn(variable, one)
        # The data blocks carry the tag the line names, and the rubric points there, not at a tag of its own.
        tag = one[cut:].split("\n", 1)[0].rsplit(" ", 1)[1]
        self.assertIn(f"----- BEGIN DIFF {tag} -----", one)
        self.assertIn('the tag named on the line "Data tag:"', prefix)
        self.assertNotIn(tag, prefix)

    def test_another_repository_or_other_records_is_another_prefix(self):
        one = prompt("#1", "+x\n", [])
        other = reviewing.build_prompt(fx.cfg(), "web", "S.", "#1", "", "", "", "", "+x\n", [], decisions=DECISIONS)
        self.assertNotEqual(one[:reviewing.stable_prefix(one)], other[:reviewing.stable_prefix(other)])
        self.assertEqual(reviewing.stable_prefix("no tag line here"), 0)


class Recorded(unittest.TestCase):
    def test_every_gate_line_carries_the_prompt_s_size_and_prefix(self):
        line = markers.review_marker("approve", "low", "a" * 40, "app", 7, base="b" * 40, run=5, model="gpt-6.2-sol",
                                     tokens={"chars": 52_000, "prefix": 31_000})
        self.assertIn("chars=52000 prefix=31000", line)
        fields = markers.parse_review_marker(line)
        self.assertEqual((fields["chars"], fields["prefix"]), ("52000", "31000"))

    def test_the_retro_shows_the_prefix_share_without_the_gateway_s_usage(self):
        entry = type("E", (), {"engine": "gate", "model": "gpt-6.2-sol", "records": None, "at": datetime(2026, 12, 7, tzinfo=timezone.utc),
                               "tokens": {"chars": 40_000, "prefix": 30_000}})()
        numbers = reviewtokens.report([entry], datetime(2026, 12, 8, tzinfo=timezone.utc))
        self.assertEqual((numbers["this_week"]["sized"], numbers["this_week"]["prefix_share"]), (1, 0.75))
        self.assertIn("75% of them a stable prefix", "\n".join(reviewtokens.render(numbers)))


if __name__ == "__main__":
    unittest.main()
