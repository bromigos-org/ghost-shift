"""A ticket with kept work is requeued exactly once at its review cap, with
a fresh review budget, its kept work and every finding (ticket 2446;
agentlib/caprequeue.py). The ledger lines are the real formats, written and
read by markers.py, and the cap's count is reviewcap.used. No network."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import caprequeue, markers, reviewcap  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

UTC = timezone.utc
LABEL = datetime(2026, 12, 14, 8, tzinfo=UTC)
CAP = 6
HEAD = "c" * 40
BASE = "b" * 40
CONTRACT = "d" * 64
ARCHIVE_SHA = "e" * 64


def review(n, at, verdict="request_changes", engine="gate", sha=None):
    return markers.ReviewEntry("agents", 2446, sha or f"{n:040x}", verdict, "high", at=at, run=49000000000 + n, engine=engine,
                               reasons=[f"[new] Finding {n}: something"])


def comment(body, at, who=ACTIONS_BOT):
    return {"user": {"login": who}, "body": body, "created_at": markers.iso(at)}


def kept_comment(at, findings=(), run=49100000000, session=None, issue=2446):
    line = markers.kept_marker("agents", issue, 3, run, 7001, ARCHIVE_SHA, HEAD, BASE, CONTRACT, [run], False, session=session)
    rows = "".join(f"\n- [{state}] {text}" for state, text in findings)
    return comment(line + rows, at)


def run_comment(kind, at, run=0, gone=0):
    return comment(markers.run_marker(kind, "agents", 2446, "0", mode="new", run=run, gone=gone), at)


FINDINGS = (("fixed", "Swallowed error: scripts/x.py:10 now raises"),
            ("still open", "Stand-in more generous than the real thing: tests/test_x.py:40"),
            ("new", "Report does not match what ran: the receipt says 12 tests"),
            ("passed", "Contract line 2"))


class Capped(unittest.TestCase):
    def setUp(self):
        start = LABEL + timedelta(hours=1)
        self.entries = [review(n, start + timedelta(minutes=20 * n)) for n in range(1, CAP + 1)]
        self.kept_at = start + timedelta(hours=3)
        self.now = self.kept_at + timedelta(hours=1)
        self.kept_lines = markers.kept_entries([kept_comment(self.kept_at, FINDINGS)], ACTIONS_BOT)
        self.run_lines = markers.run_entries([run_comment("start", LABEL + timedelta(minutes=5))], ACTIONS_BOT)

    def plan(self, lines=(), entries=None, kept_lines=None, run_lines=None, now=None, reset_at=None, mode="new"):
        return caprequeue.plan(self.entries if entries is None else entries, self.kept_lines if kept_lines is None else kept_lines,
                               self.run_lines if run_lines is None else run_lines, list(lines), "agents", 2446, CAP,
                               now or self.now, LABEL, reset_at, mode)

    def test_at_the_cap_with_kept_work_it_is_requeued_with_its_kept_work_every_finding_and_a_fresh_budget(self):
        self.assertEqual(reviewcap.used(self.entries, "agents", 2446), CAP)
        requeue, why = self.plan()
        self.assertEqual(why, "")
        self.assertEqual(requeue["kept"]["head"], HEAD)
        self.assertEqual(requeue["resume"], {"prior": f"49100000000.7001.{ARCHIVE_SHA}.{HEAD}.{BASE}.{CONTRACT}"})
        # Every finding, open ones first, none dropped.
        self.assertEqual(requeue["findings"], [
            "[still open] Stand-in more generous than the real thing: tests/test_x.py:40",
            "[new] Report does not match what ran: the receipt says 12 tests",
            "[fixed] Swallowed error: scripts/x.py:10 now raises",
            "[passed] Contract line 2",
        ])
        self.assertEqual(requeue["budget"], (0, CAP))
        self.assertIn("all 4 of its findings (2 still to answer)", requeue["words"])
        # Its ledger line is the bot's and reads back as this requeue.
        lines = caprequeue.requeues([comment(requeue["line"], self.now)], ACTIONS_BOT)
        self.assertEqual(lines, [{"repo": "agents", "issue": 2446, "kept": 49100000000, "head": HEAD, "at": self.now}])
        # From that line the count starts again: the reviews before it no longer count.
        self.assertEqual(caprequeue.budget(self.entries, lines, "agents", 2446, CAP), (0, CAP))
        later = self.entries + [review(20, self.now + timedelta(hours=1))]
        self.assertEqual(caprequeue.budget(later, lines, "agents", 2446, CAP), (1, CAP))

    def test_the_kept_session_goes_with_the_kept_work(self):
        kept = markers.kept_entries([kept_comment(self.kept_at, FINDINGS, session={"artifact": 7002, "sha256": "f" * 64})], ACTIONS_BOT)
        requeue, _ = self.plan(kept_lines=kept)
        self.assertTrue(requeue["resume"]["prior"].endswith(f".r7002.{'f' * 64}"))

    def test_requeued_exactly_once_the_second_cap_goes_to_the_ladder(self):
        requeue, _ = self.plan()
        lines = caprequeue.requeues([comment(requeue["line"], self.now)], ACTIONS_BOT)
        # The requeued attempt: a start after the kept line, its own reviews up to the cap again, and new kept work.
        after = self.now + timedelta(minutes=5)
        entries = self.entries + [review(100 + n, after + timedelta(minutes=20 * n)) for n in range(1, CAP + 1)]
        self.assertEqual(caprequeue.budget(entries, lines, "agents", 2446, CAP), (CAP, CAP))
        kept_again = markers.kept_entries([kept_comment(self.kept_at, FINDINGS),
                                           kept_comment(after + timedelta(hours=3), FINDINGS, run=49100000099)], ACTIONS_BOT)
        runs = markers.run_entries([run_comment("start", LABEL + timedelta(minutes=5)), run_comment("start", after)], ACTIONS_BOT)
        again, why = self.plan(lines, entries=entries, kept_lines=kept_again, run_lines=runs, now=after + timedelta(hours=4))
        self.assertIsNone(again)
        self.assertIn("requeued once at its cap already", why)
        self.assertIn("ladder", why)

    def test_a_requeue_line_written_by_anyone_but_the_bot_does_not_use_up_the_once(self):
        requeue, _ = self.plan()
        forged = caprequeue.requeues([comment(requeue["line"], self.now, who="someone")], ACTIONS_BOT)
        self.assertEqual(forged, [])
        self.assertIsNotNone(self.plan(forged)[0])

    def test_requeued_once_even_after_a_persons_reset(self):
        requeue, _ = self.plan()
        lines = caprequeue.requeues([comment(requeue["line"], self.now)], ACTIONS_BOT)
        reset_at = self.now + timedelta(minutes=1)
        after = reset_at + timedelta(minutes=5)
        entries = self.entries + [review(200 + n, after + timedelta(minutes=20 * n)) for n in range(1, CAP + 1)]
        # The reset gives a fresh count (reviews before it no longer count) ...
        self.assertEqual(caprequeue.budget(self.entries, lines, "agents", 2446, CAP, reset_at), (0, CAP))
        self.assertEqual(caprequeue.budget(entries, lines, "agents", 2446, CAP, reset_at), (CAP, CAP))
        # ... but not a second requeue at the cap after it.
        kept = markers.kept_entries([kept_comment(after + timedelta(hours=3), FINDINGS, run=49100000200)], ACTIONS_BOT)
        again, why = self.plan(lines, entries=entries, kept_lines=kept, run_lines=[], now=after + timedelta(hours=4), reset_at=reset_at)
        self.assertIsNone(again)
        self.assertIn("requeued once at its cap already", why)

    def test_an_unreadable_bot_requeue_line_raises_so_it_is_never_requeued_twice(self):
        requeue, _ = self.plan()
        for bad in ("", "yesterday", None):
            with self.subTest(created_at=bad):
                with self.assertRaises(caprequeue.LedgerError):
                    caprequeue.requeues([{"user": {"login": ACTIONS_BOT}, "body": requeue["line"], "created_at": bad}], ACTIONS_BOT)
        with self.assertRaises(caprequeue.LedgerError):
            caprequeue.requeues([{"user": {"login": ACTIONS_BOT}, "body": requeue["line"]}], ACTIONS_BOT)
        # Someone else's line, or the bot's other lines, with a bad time are not the ledger's: ignored.
        self.assertEqual(caprequeue.requeues([{"user": {"login": "someone"}, "body": requeue["line"], "created_at": ""},
                                              {"user": {"login": ACTIONS_BOT}, "body": "a note", "created_at": ""}], ACTIONS_BOT), [])

    def test_below_the_cap_it_is_not_requeued(self):
        requeue, why = self.plan(entries=self.entries[:-1])
        self.assertIsNone(requeue)
        self.assertIn("below the cap", why)

    def test_unavailable_reviews_do_not_reach_the_cap(self):
        entries = self.entries[:-1] + [review(CAP, self.kept_at - timedelta(minutes=1), verdict="unavailable", engine="none")]
        self.assertIsNone(self.plan(entries=entries)[0])

    def test_without_kept_work_it_is_not_requeued(self):
        requeue, why = self.plan(kept_lines=[])
        self.assertIsNone(requeue)
        self.assertEqual(why, "no kept work in this label period")

    def test_kept_work_from_before_the_label_is_not_carried(self):
        old = markers.kept_entries([kept_comment(LABEL - timedelta(hours=1), FINDINGS)], ACTIONS_BOT)
        self.assertIsNone(self.plan(kept_lines=old)[0])

    def test_kept_work_held_for_its_scope_is_not_requeued(self):
        held = [dict(self.kept_lines[0], scope_hold=True)]
        self.assertEqual(self.plan(kept_lines=held)[1], "its kept work is held for its scope")

    def test_kept_work_past_its_retention_is_not_requeued(self):
        requeue, why = self.plan(now=self.kept_at + timedelta(days=markers.KEPT_DAYS - 1))
        self.assertIsNone(requeue)
        self.assertEqual(why, "its kept work is past its retention")

    def test_a_gone_archive_is_not_requeued(self):
        runs = self.run_lines + markers.run_entries([run_comment("refund", self.kept_at + timedelta(minutes=5), gone=49100000000)], ACTIONS_BOT)
        self.assertEqual(self.plan(run_lines=runs)[1], "its kept archive is gone")

    def test_kept_work_a_start_already_carried_on_is_not_requeued_but_a_refunded_start_does_not_count(self):
        started = self.run_lines + markers.run_entries([run_comment("start", self.kept_at + timedelta(minutes=5))], ACTIONS_BOT)
        self.assertEqual(self.plan(run_lines=started)[1], "its kept work was carried on already")
        refunded = started + markers.run_entries([run_comment("refund", self.kept_at + timedelta(minutes=9))], ACTIONS_BOT)
        self.assertIsNotNone(self.plan(run_lines=refunded)[0])

    def test_the_other_modes_kept_work_is_not_requeued(self):
        self.assertEqual(self.plan(mode="fix")[1], "its kept work is of the other mode")

    def test_another_tickets_lines_do_not_count(self):
        other = markers.kept_entries([kept_comment(self.kept_at, FINDINGS, issue=99)], ACTIONS_BOT)
        self.assertIsNone(self.plan(kept_lines=other)[0])
        foreign = [{"repo": "agents", "issue": 99, "kept": 1, "head": HEAD, "at": self.now - timedelta(minutes=1)}]
        self.assertIsNotNone(self.plan(foreign)[0])


if __name__ == "__main__":
    unittest.main()
