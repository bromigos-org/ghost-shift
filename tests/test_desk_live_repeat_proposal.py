"""The live-call checklist's result for a repeat proposal: the
wrap-up digest proposes an ask again, but the tracker holds only the in-call
ticket. That is neither matched nor filed twice, and the checklist names it
"proposed again". The heading the checklist tells the tester to look under is
the one the real wrap-up (scripts/agentlib/wrapup.py) writes. No network."""

from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import desk as desklib  # noqa: E402
from agentlib import wrapup  # noqa: E402

DOC = os.path.join(ROOT, "docs", "desk-live-call-checklist.md")
HEADING = "Asked for in the call, not captured anywhere"


def read() -> str:
    with open(DOC, encoding="utf-8") as handle:
        return handle.read()


class RepeatProposal(unittest.TestCase):
    def test_step_six_names_the_heading_the_wrapup_writes(self):
        record = "Nick: Action for Nick: add a dark mode toggle to the settings page.\nAlex: Fine by me."
        unfiled = {"identity": "live/1.1/1", "type": "action", "title": "Dark mode toggle", "state": "said",
                   "ticket": None, "ref": None, "quote": "add a dark mode toggle to the settings page"}
        again = wrapup.reconcile({"items": [], "unverified": [], "uncaptured": []},
                                 desklib.live_items({"items": [unfiled]}), record)
        self.assertEqual(len(again["uncaptured"]), 1)
        self.assertIn(f"## {HEADING}", wrapup.render({"date": "2026-12-16"}, again, []))

        step = re.search(r"^6\. \*\*After the wrap-up\*\*(.*)$", read(), re.M).group(1)
        self.assertIn(f'under "{HEADING}"', step)
        self.assertIn("only the in-call ticket", step)
        self.assertIn("**proposed again**", step)

    def test_result_list_names_proposed_again_apart_from_the_others(self):
        outcomes = re.search(r"^The reconciliation result is one of: (.*)$", read(), re.M).group(1)
        for outcome in ("**matched**", "**proposed again**", "**filed twice**", "**not in the record**", "**missing**"):
            self.assertIn(outcome, outcomes)
        definition = re.search(r"\*\*proposed again\*\* \(([^)]*)\)", outcomes).group(1)
        self.assertIn(HEADING, definition)
        self.assertIn("only the in-call ticket", definition)


if __name__ == "__main__":
    unittest.main()
