"""An invalid review-rules.yml leaves the assembled reviewer prompt whole
(ticket 5200, scripts/review.py `build_prompt`, scripts/agentlib/reviewrules.py).

test_review_rules.py shows that `parse` refuses a file that does not hold
its shape, and that the prompt then lacks the learned rules' heading. This
checks the prompt itself, entry by entry: when one rule of the file is
invalid (a `since` that is no date, among others), no entry of that file
reaches the reviewer, neither the invalid one nor the valid ones beside it,
because a rule file the reviewer cannot trust is no rule file. The same file
made valid shows its active and candidate entries, so the test tells the two
apart."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx

import review
from agentlib import config, reviewrules

VALID = """rules:
  proven-check:
    state: active
    heading: "A proven check"
    since: "2026-11-20"
    rule: "Every change is checked for the proven thing, every time."
    evidence: ["caught 4 times, held once"]
  on-trial:
    state: candidate
    heading: "A rule on trial"
    since: "2026-12-02"
    rule: "Raised when a change does the thing on trial."
  dated-badly:
    state: candidate
    heading: "A rule with its own date"
    since: "2026-12-10"
    rule: "Raised when a change does the thing this rule describes."
"""

# Each a single invalid entry in an otherwise valid file.
INVALID = {
    "a `since` that is no date": VALID.replace('since: "2026-12-10"', 'since: "last week"'),
    "a `since` missing": VALID.replace('    since: "2026-12-10"\n', ""),
    "a `since` in another shape": VALID.replace('since: "2026-12-10"', 'since: "10/12/2026"'),
    "an unknown state": VALID.replace("state: candidate\n    heading: \"A rule with its own date\"", "state: trial\n    heading: \"A rule with its own date\""),
    "an unknown field": VALID.replace('    since: "2026-12-10"\n', '    since: "2026-12-10"\n    expires: "2027-02-08"\n'),
}

# What each entry of VALID would put in the prompt.
ENTRIES = ("A proven check", "Every change is checked for the proven thing", "A rule on trial", "Raised when a change does the thing on trial",
           "A rule with its own date", "Raised when a change does the thing this rule describes")


def prompt_text(text: str | None) -> tuple[str, str]:
    """The assembled reviewer prompt with `text` as the control repository's
    review-rules.yml (None: no such file), and what it wrote to stdout."""
    with tempfile.TemporaryDirectory() as root:
        if text is not None:
            with open(os.path.join(root, reviewrules.FILE), "w", encoding="utf-8") as handle:
                handle.write(text)
        with mock.patch.object(config, "repo_root", lambda: root), mock.patch("sys.stdout") as out:
            prompt = review.build_prompt(fx.cfg(), "app", "S.", "#1", "t", "b", "it", "ib", "diff", [])
    return prompt, "".join(c.args[0] for c in out.write.call_args_list)


def untagged(prompt: str) -> str:
    """The prompt from its data tag on, with that tag masked."""
    tail = prompt.split(review.DATA_TAG_LINE, 1)[1]
    tag = tail.split("\n", 1)[0]
    return tail.replace(tag, "TAG")


def masked(prompt: str) -> str:
    """The whole prompt with its data tag, drawn afresh each time, masked."""
    tag = prompt.split(review.DATA_TAG_LINE, 1)[1].split("\n", 1)[0]
    return prompt.replace(tag, "TAG")


class AnInvalidRuleFile(unittest.TestCase):
    def test_a_valid_file_shows_every_active_and_candidate_entry(self):
        prompt, said = prompt_text(VALID)
        self.assertIn("## Rules learned from earlier reviews", prompt)
        for entry in ENTRIES:
            self.assertIn(entry, prompt)
        self.assertNotIn("left out", said)

    def test_one_invalid_entry_leaves_every_entry_of_the_file_out_of_the_prompt(self):
        for what, text in INVALID.items():
            with self.subTest(what):
                with self.assertRaises(reviewrules.RulesError):
                    reviewrules.parse(text)
                prompt, said = prompt_text(text)
                self.assertNotIn("Rules learned from earlier reviews", prompt)
                for entry in ENTRIES:
                    self.assertNotIn(entry, prompt, f"{what}: no entry of an invalid file reaches the reviewer, valid or not")
                self.assertIn("the learned review rules were left out", said)
                self.assertIn("dated-badly", said, "the warning names the entry that was refused")

    def test_the_rest_of_the_prompt_is_unchanged(self):
        # Leaving the rules out drops exactly their section, nothing else. The
        # section is read off the prompt between its heading and the data tag
        # and checked against VALID's entries written out here by hand, so
        # this does not lean on the code that renders it.
        with_rules, _ = prompt_text(VALID)
        without, _ = prompt_text(INVALID["a `since` that is no date"])
        head = with_rules.split(review.DATA_TAG_LINE)[0]
        start = head.index("\n## Rules learned from earlier reviews\n")
        section = head[start:]
        active, _, trial = section.partition("\nOn trial:")
        self.assertIn("\n- A proven check: Every change is checked for the proven thing, every time.\n", active)
        self.assertNotIn("A rule on trial", active)
        self.assertIn("\n- A rule on trial: Raised when a change does the thing on trial.\n", trial)
        self.assertIn("\n- A rule with its own date: Raised when a change does the thing this rule describes.\n", trial)
        self.assertNotIn("A proven check", trial)
        # After the data tag only the tag itself, drawn afresh for each prompt, may differ.
        self.assertEqual(untagged(with_rules), untagged(without))

    def test_an_invalid_file_leaves_the_prompt_of_no_file_at_all(self):
        # The whole prompt, not just the part before the rules section: an
        # invalid file leaves no trace anywhere in it (no heading, no partial
        # section, no note of the error), so it is the prompt a repository
        # with no review-rules.yml gets.
        none, said = prompt_text(None)
        self.assertNotIn("left out", said)
        for what, text in INVALID.items():
            with self.subTest(what):
                self.assertEqual(masked(prompt_text(text)[0]), masked(none))

if __name__ == "__main__":
    unittest.main()
