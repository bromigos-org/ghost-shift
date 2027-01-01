"""The work brief carries memory and owner preferences supplied in a ticket."""

import re
import unittest
from unittest.mock import patch

import fake_github as fx  # puts scripts/ on the path
import work


class WorkBriefMemoryTests(unittest.TestCase):
    def test_supplied_memory_citation_and_owner_preference_reach_brief(self):
        issue = {
            "title": "Write a rollout note",
            "body": (
                "Draft a rollout note for the service change.\n\n"
                'Memory record MEM-42: "The first rollout used a read-only preview."\n'
                "Applicable owner preference: Put the rollback steps first."
            ),
        }
        inputs = {
            "repo": "agents",
            "issue": 1,
            "branch": "agent/issue-1",
            "timeout_minutes": 10,
            "reason": "start",
            "mode": "new",
            "family": "gpt",
        }

        # Handoff lookup is independent of the ticket body and can read GitHub.
        with patch.object(work, "stored_handoff", return_value=None):
            brief = work.build_prompt(fx.cfg(), None, inputs, "main", issue)

        body = re.search(
            r"^----- BEGIN ISSUE #1 BODY ([0-9a-f]+) -----\n"
            r"(.*?)\n----- END ISSUE #1 BODY \1 -----$",
            brief,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(body)
        self.assertIn(
            'Memory record MEM-42: "The first rollout used a read-only preview."',
            body[2].splitlines(),
        )
        self.assertIn(
            "Applicable owner preference: Put the rollback steps first.",
            body[2].splitlines(),
        )
