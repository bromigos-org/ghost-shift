"""The second-cap card's findings list is card-ready (control#4633, ticket 2966,
as VECTOR narrowed it on 2026-12-21): `caprequeue.second` lists every
unresolved finding the requeue carried forward and every one raised since,
and none that a later row marks fixed or passed; and when the kept line the
requeue carried cannot be read, it refuses (`LedgerError`) rather than make a
card that says "none recorded" with that work's findings dropped.

The ledger lines are the real formats, written and read by markers.py
(`kept_marker`, `kept_entries`, `ReviewEntry`) and caprequeue.py (`marker`,
`requeues`). No network. tests/test_cap_second.py keeps control#3326's
preservation and case tests; this file does not repeat them."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import caprequeue, markers  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

UTC = timezone.utc
LABEL = datetime(2026, 12, 20, 8, tzinfo=UTC)
CAP = 4
REPO, ISSUE = "agents", 4633
HEAD = "a" * 40
HEAD2 = "9" * 40
BASE = "b" * 40
CONTRACT = "d" * 64
ARCHIVE_SHA = "e" * 64

# The kept work the requeue carries forward: two still to answer, two closed already.
CARRIED = (("still open", "Swallowed error: scripts/a.py:12"),
           ("new", "Hollow test: tests/test_a.py:30 asserts nothing"),
           ("fixed", "Report does not match what ran"),
           ("passed", "Contract line 1"),
           ("new", "Stand-in more generous than the real thing: tests/test_b.py:8"))


def comment(body, at, who=ACTIONS_BOT):
    return {"user": {"login": who}, "body": body, "created_at": markers.iso(at)}


def kept_comment(at, findings, run, head, attempt):
    line = markers.kept_marker(REPO, ISSUE, attempt, run, 7001, ARCHIVE_SHA, head, BASE, CONTRACT, [run], False)
    return comment(line + "".join(f"\n- [{state}] {text}" for state, text in findings), at)


def review(n, at, reasons, verdict="request_changes", sha=None):
    return markers.ReviewEntry(REPO, ISSUE, sha or f"{n:040x}", verdict, "high", at=at, run=49500000000 + n, engine="gate",
                               reasons=list(reasons))


class CardReadyFindings(unittest.TestCase):
    def setUp(self):
        start = LABEL + timedelta(hours=1)
        self.first = [review(n, start + timedelta(minutes=10 * n), []) for n in range(1, CAP + 1)]
        kept_at = start + timedelta(hours=2)
        self.requeued_at = kept_at + timedelta(minutes=30)
        self.carried = markers.kept_entries([kept_comment(kept_at, CARRIED, 49600000000, HEAD, 3)], ACTIONS_BOT)
        run_lines = markers.run_entries([comment(markers.run_marker("start", REPO, ISSUE, "0", mode="new"), LABEL + timedelta(minutes=5))],
                                        ACTIONS_BOT)
        requeue, why = caprequeue.plan(self.first, self.carried, run_lines, [], REPO, ISSUE, CAP, self.requeued_at, LABEL)
        self.assertEqual(why, "")
        self.lines = caprequeue.requeues([comment(requeue["line"], self.requeued_at)], ACTIONS_BOT)
        after = self.requeued_at + timedelta(minutes=5)
        # After the requeue: a send-back that fixes one carried finding and raises one, then reviews that repeat nothing,
        # then an approval that closes another carried finding.
        self.entries = self.first + [
            review(101, after, ["[fixed] Swallowed error: scripts/a.py:12", "[new] Fix without a failing reproduction"]),
            review(102, after + timedelta(minutes=10), []),
            review(103, after + timedelta(minutes=20), []),
            review(104, after + timedelta(minutes=30), ["[passed] Hollow test: tests/test_a.py:30 asserts nothing", "[passed] all"],
                   verdict="approve", sha=HEAD2),
        ]

    def card(self, kept_lines=None):
        return caprequeue.second(self.entries, self.carried if kept_lines is None else kept_lines, self.lines, REPO, ISSUE, CAP)

    def test_the_card_lists_every_carried_forward_unresolved_finding_and_no_resolved_one(self):
        card = self.card()
        self.assertEqual(card["findings"], ["[new] Stand-in more generous than the real thing: tests/test_b.py:8",
                                            "[new] Fix without a failing reproduction"])
        for finding in card["findings"]:
            self.assertIn(f"- {finding}", card["text"])
        self.assertIn("Unresolved findings (2):", card["text"])
        # Nothing closed on the kept work, by a send-back or by the approval reaches the card.
        for closed in ("Swallowed error", "Hollow test", "Report does not match what ran", "Contract line 1", "all"):
            self.assertNotIn(f"] {closed}", card["text"])

    def test_the_card_is_refused_when_the_carried_kept_line_cannot_be_read(self):
        # The requeue names kept work whose line is not among those read: its open findings cannot be listed, so no card.
        self.check_refused([])

    def test_the_card_is_refused_when_only_another_kept_line_of_the_ticket_is_read(self):
        other = markers.kept_entries([kept_comment(self.requeued_at + timedelta(minutes=1), (("new", "A later attempt's finding"),),
                                                   49600000100, HEAD2, 4)], ACTIONS_BOT)
        self.check_refused(other)

    def check_refused(self, kept_lines):
        with self.assertRaises(caprequeue.LedgerError) as raised:
            self.card(kept_lines=kept_lines)
        self.assertIn(f"{REPO}#{ISSUE}", str(raised.exception))
        self.assertIn(HEAD[:12], str(raised.exception))

    def test_unresolved_with_no_carried_requeue_reads_only_the_rows_since(self):
        # Without a carried requeue there is nothing to find, so nothing is refused: the rows since are read as before.
        self.assertEqual(caprequeue.unresolved(self.entries, [], REPO, ISSUE, self.requeued_at),
                         ["[new] Fix without a failing reproduction"])


if __name__ == "__main__":
    unittest.main()
