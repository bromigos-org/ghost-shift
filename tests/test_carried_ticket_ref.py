"""A ticket ref the call already gave an item stays with it in the next
brief (agentlib/carryforward.py, docs/meetings.md "Carried into the next
brief"; ticket 2525, control#4060): when the tracker snapshot has no
evidence of that ticket (closed before its window, or out of its
projects), the brief names the carried ref, never says the item has no
ticket, and never promises to file one. Fixture data only, for any
business."""

import os
import sys
import unittest
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import carryforward, wrapup  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402


def entry(line, title, **more):
    return dict({"identity": f"meeting/2026-11-29/L{line:04d}", "type": "action", "automation": None, "title": title, "owner": None, "due": None,
                 "ticket": None, "proposed": False, "outward": False, "lines": [line]}, **more)


# The snapshot holds ABC-20 only: ABC-9, the ref carried for L0130, is absent
# from it, as a ticket closed before the snapshot's window would be.
SNAPSHOT = {"schema": 1, "could_not_fetch": [], "trackers": [{"kind": "plane", "projects": [{"identifier": "ABC", "items": [
    {"ref": "ABC-20", "url": "https://tracker.example/ABC-20", "title": "Not compared", "state": "Todo", "group": "unstarted", "assignees": [],
     "labels": [], "updated_at": "2026-11-20T10:00:00Z", "text": "An older ticket.", "truncated": False}], "closed": []}]}]}

CARRIED = [
    entry(120, "Draft the pricing page", ticket="ABC-20"),     # carried ref the snapshot shows
    entry(130, "Call the venue back", ticket="ABC-9"),         # carried ref the snapshot does not show
    entry(140, "Book the room"),                               # no ref at all
]


def brief(today=date(2026, 12, 3)):
    body = "Wrap-up.\n\n---\n" + wrapup.block("0123456789abcdef", "2026-11-29", "2026-12-06", CARRIED)
    found = carryforward.find([{"number": 7, "created_at": "2026-11-29T20:00:00Z", "html_url": "https://github.com/acme/control/issues/7",
                                "user": {"login": ACTIONS_BOT}, "body": body}], ACTIONS_BOT)
    result = carryforward.standing(found, SNAPSHOT, today, 3)
    return result, carryforward.render(found, result, "call-wrapup")


def line_of(text, title):
    return next(ln for ln in text.splitlines() if ln.startswith(f"- {title} "))


class CarriedTicketRef(unittest.TestCase):
    def test_the_ref_survives_the_wrap_up_block(self):
        result, _ = brief()
        row = next(r for r in result["rows"] if r["identity"].endswith("L0130"))
        self.assertEqual((row["ticket"], row["state"], row["evidence"]), ("ABC-9", "no evidence", None))

    def test_the_brief_names_the_carried_ref_when_the_tracker_has_no_evidence(self):
        _, text = brief()
        self.assertIn("- Call the venue back [owner unclear]: **no evidence**, ABC-9, carried from the call; the tracker snapshot does not show it, "
                      "which is not the same as missing. Said in the call of 2026-11-29, L0130.", text)

    def test_no_claim_of_a_missing_ticket_or_a_new_one(self):
        result, text = brief(today=date(2026, 12, 5))
        self.assertNotIn("Call the venue back", text.split("### Said in the call, still no ticket")[1].split("\n### ")[0])
        self.assertEqual([r["identity"][-5:] for r in result["untracked"]], ["L0140"])
        for line in (line_of(text, "Call the venue back"), *[ln for ln in text.splitlines() if "Call the venue back" in ln]):
            self.assertIn("ABC-9", line)
            for claim in ("no ticket", "gets a ticket", "will be filed", "file one", "missing from the tracker"):
                self.assertNotIn(claim, line)
        self.assertNotIn("gets a ticket", text)

    def test_the_brief_promises_no_new_ticket_anywhere(self):
        """Not in any section: the yes/no section this branch once carried
        told founders "name one, and it gets a ticket" for ABC-9's item."""
        _, text = brief()
        for promise in ("gets a ticket", "will be filed", "file one"):
            self.assertNotIn(promise, text)

    def test_the_ref_is_kept_in_the_no_movement_list_too(self):
        _, text = brief(today=date(2026, 12, 5))
        still = text.split("### No movement since the call")[1]
        self.assertIn("ABC-9, carried from the call", line_of(still, "Call the venue back"))

    def test_a_ref_the_tracker_shows_still_reads_from_the_tracker(self):
        _, text = brief()
        self.assertIn("- Draft the pricing page [owner unclear]: **not started**, ABC-20 (https://tracker.example/ABC-20), Todo.", text)
        self.assertIn("**said, no ticket**, no evidence in the tracker snapshot", line_of(text, "Book the room"))


if __name__ == "__main__":
    unittest.main()
