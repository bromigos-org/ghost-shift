"""Pending automatic recovery against a stop that needs a look
(sessions/schedboard.py `look_of`; docs/sessions.md, "Whether it needs a
look"; ticket 4629, from the review of control#4674). A missed slot's cause
record says whether the tick's one late run is still to come (`retry:
late`, `slot_cause`), but the look did not read it: a single miss the tick
makes up by itself stood under "Needs a look", and a job that stopped did
not say a late run was coming. The rule now: one miss whose late run is
still to come is not a look (the system recovers it); a job gone silent is
always a look, the shift doctor's, and says so when a late run is to come.
Every clock is fixed, so no result depends on the hour the tests run. No
database: the company is built as the store's `Company` holds it after its
reads, as test_schedule_miss_cause.py does."""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import schedboard as B  # noqa: E402

UTC = timezone.utc
SLOT = datetime(2026, 12, 1, 18, 35, tzinfo=UTC)   # 10:35 Pacific
HOLD = timedelta(hours=3)
JOB = {"when": "daily 10:35", "timezone": "America/Los_Angeles"}
NOW = SLOT + HOLD + timedelta(minutes=40)            # its window passed; its next slot is tomorrow: the late run is to come
PAST_LATE = SLOT + timedelta(hours=22)               # 08:35 Pacific next day: the next slot is within its window, no late run
REGISTERED = SLOT - timedelta(days=10)
NO_ACCOUNT = "due, but no Claude account is free for it"
LATE_WORDS = "its one late run is still to come"


def company(now, notes=(), runs=()):
    """The job `job` (session `s1`), its catalog notes, its runs (each
    `(at, result)`), and a tick every ten minutes all along, so a slot with
    no note was never started."""
    c = B.Company.__new__(B.Company)
    c.tenant, c.now, c.since = SimpleNamespace(slug="example-co"), now, now - timedelta(days=B.HISTORY_DAYS)
    c.history = {"s1": [(REGISTERED, dict(JOB))] + [(at, {**JOB, "note": note}) for at, note in notes]}
    c.ticks = [REGISTERED + timedelta(minutes=10 * n) for n in range(int((now - REGISTERED).total_seconds() // 600) + 1)]
    c.heard, c.heard_from = set(), None
    c.runs = {"job": [{"at": at, "result": result, "words": "a digest", "url": None, "digest_url": None, "tickets": [], "detail": {}, "seq": n}
                      for n, (at, result) in enumerate(runs)]}
    c.run_now = {}
    c.tracker_name = "the tracker"
    return c


def roster_row(c, now):
    """The job's row as the roster gives it (`_row`, which calls `look_of` with the strip and its cause records)."""
    return B._row(c, ("job", "s1", {**JOB, "window_hours": 3}, True, None, None, REGISTERED), now, None, None, "owner", now - timedelta(days=7))


def ran(days_before):
    return (SLOT - timedelta(days=days_before) + timedelta(minutes=2), "filed")


class OneMiss(unittest.TestCase):
    def test_a_miss_whose_late_run_is_to_come_is_not_a_look(self):
        # Held for an account after a good run the day before: the tick's late run makes it up.
        got = roster_row(company(NOW, notes=[(SLOT + timedelta(minutes=5), NO_ACCOUNT)], runs=[ran(1)]), NOW)
        self.assertEqual(got["state"], "missed")
        self.assertEqual(got["strip"][-1]["cause"]["retry"], "late")
        self.assertEqual((got["look"]["needs"], got["look"]["who"], got["look"]["since"]), (False, "nobody", B.iso(SLOT)))
        self.assertIn(LATE_WORDS, got["look"]["why"])
        self.assertFalse(got["needs_a_look"])

    def test_the_same_miss_with_no_late_run_to_come_is_the_doctors(self):
        # The cause record of the same miss once its late run's time passed: no account, and nothing more comes.
        strip = [{"outcome": "found", "at": B.iso(SLOT - timedelta(days=1))},
                 {"outcome": "missed", "at": B.iso(SLOT), "missed_reason": "no_account", "summary": "No account was free in its window",
                  "cause": {"slot": B.iso(SLOT), "reason": "no_account", "words": "No account was free in its window", "retry": "none"}}]
        look = B.look_of("missed", "Last run missed", strip)
        self.assertEqual((look["needs"], look["who"]), (True, "doctor"))
        self.assertNotIn(LATE_WORDS, look["why"])

    def test_a_retry_that_already_came_is_not_a_pending_recovery(self):
        strip = [{"outcome": "missed", "at": B.iso(SLOT), "missed_reason": "no_account", "summary": "x",
                  "cause": {"slot": B.iso(SLOT), "reason": "no_account", "words": "x", "retry": "tried"}}]
        self.assertTrue(B.look_of("missed", "Last run missed", strip)["needs"])

    def test_the_doctors_nothing_holds_over_a_pending_late_run(self):
        strip = [{"outcome": "missed", "at": B.iso(SLOT), "missed_reason": "no_account", "summary": "x",
                  "cause": {"slot": B.iso(SLOT), "reason": "no_account", "words": "x", "retry": "late"}}]
        look = B.look_of("missed", "Last run missed", strip, doctor={"at": B.iso(SLOT + HOLD), "found": "nothing"})
        self.assertEqual((look["needs"], look["who"]), (True, "vector"))


class Silent(unittest.TestCase):
    def silent_row(self, now):
        # A good run four days before, then every slot since not started: three and more in a row.
        got = roster_row(company(now, runs=[ran(4)]), now)
        self.assertEqual(got["state"], "silent", got["state_words"])
        return got

    def test_a_stop_is_a_look_while_its_late_run_is_to_come(self):
        got = self.silent_row(NOW)
        self.assertEqual(got["strip"][-1]["cause"]["retry"], "late")
        self.assertEqual((got["look"]["needs"], got["look"]["who"]), (True, "doctor"))
        self.assertIn(LATE_WORDS, got["look"]["why"])
        self.assertTrue(got["look"]["why"].startswith("Stopped: its last 3 runs did not happen"))
        self.assertTrue(got["needs_a_look"])

    def test_a_stop_is_a_look_with_no_late_run_to_come(self):
        got = self.silent_row(PAST_LATE)
        self.assertEqual(got["strip"][-1]["cause"]["retry"], "none")
        self.assertEqual((got["look"]["needs"], got["look"]["who"]), (True, "doctor"))
        self.assertNotIn(LATE_WORDS, got["look"]["why"])
        self.assertTrue(got["needs_a_look"])


if __name__ == "__main__":
    unittest.main()
