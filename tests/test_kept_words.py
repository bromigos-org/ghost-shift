"""What a kept attempt's issue comment says when its work awaits another
review (scripts/work.py `pending_words`).

On 2026-12-09 a ticket was told twice "The reviewer could not
answer" while no reviewer had been asked: the tests' runner had no `go`
(exit 127), the gate job was skipped, and the run ledger's refund line
already said "a tool the tests need is not installed on the runner". The
comment now says what the run knew."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (sets up the import path)

import work  # scripts/work.py


class PendingWords(unittest.TestCase):
    def test_a_missing_tool_is_named_not_blamed_on_the_reviewer(self):
        said = work.pending_words({"pending_review": True, "pending_cause": "tool_missing", "pending_tool": "go"})
        self.assertEqual(said, "A tool the tests need is not installed on the runner (`go`), so the change could not be checked and no reviewer was asked.")
        self.assertNotIn("reviewer could not answer", said)

    def test_another_infrastructure_cause_without_a_tool(self):
        said = work.pending_words({"pending_review": True, "pending_cause": "github_allowance"})
        self.assertTrue(said.startswith("GitHub's API allowance ran out, so the change could not be checked"), said)

    def test_no_cause_is_the_reviewer_as_before(self):
        for record in ({"pending_review": True}, {"pending_review": True, "pending_cause": ""},
                       {"pending_review": True, "pending_cause": "not-a-cause", "pending_tool": "go"}):
            self.assertEqual(work.pending_words(record), "The reviewer could not answer.", record)

    def test_a_tool_name_that_is_not_a_plain_name_is_left_out(self):
        said = work.pending_words({"pending_review": True, "pending_cause": "tool_missing", "pending_tool": "go`; rm -rf /"})
        self.assertNotIn("rm", said)
        self.assertIn("not installed on the runner, so", said)


if __name__ == "__main__":
    unittest.main()
