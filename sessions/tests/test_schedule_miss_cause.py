"""A missed slot's cause record (sessions/schedboard.py `slot_cause`,
`late_run_due`; docs/sessions.md, "A missed slot's cause record";
ticket 3165, from control#3479). Until now a missed slot said why on its strip
(`missed_reason`, `summary`), but not as a record of its own, and not
whether the system would make it up: the tick's one late run, a retry that
came after it, or nothing until its next time. No database: the company is
built as the store's `Company` holds it after its reads, the same way
test_schedule_look.py and test_schedule_retimed.py do."""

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
NOW = SLOT + HOLD + timedelta(minutes=40)            # its window passed; its next slot is tomorrow
REGISTERED = SLOT - timedelta(days=10)
NO_ACCOUNT = "due, but no Claude account is free for it"


def company(now=NOW, definition=JOB, notes=(), runs=(), run_now=None, registered=REGISTERED):
    """A company as the store's Company holds it after its reads (its
    attributes are the ones `Company.__init__` sets): the job `job`
    (session `s1`), its catalog notes at their times, its runs, and a tick
    every ten minutes all along (so a slot with no note was never started)."""
    c = B.Company.__new__(B.Company)
    c.tenant, c.now, c.since = SimpleNamespace(slug="example-co"), now, now - timedelta(days=B.HISTORY_DAYS)
    c.history = {"s1": [(registered, dict(definition))] + [(at, {**definition, "note": note}) for at, note in notes]}
    c.ticks = [registered + timedelta(minutes=10 * n) for n in range(int((now - registered).total_seconds() // 600) + 1)]
    c.heard, c.heard_from = set(), None
    c.runs = {"job": [{"at": at, "result": result, "words": "a digest", "url": None, "digest_url": None, "tickets": [], "detail": {}, "seq": n}
                      for n, (at, result) in enumerate(runs)]}
    c.run_now = run_now or {}
    c.tracker_name = "the tracker"
    return c


def row(definition=JOB, enabled=True, registered=REGISTERED):
    return ("job", "s1", {**definition, "window_hours": 3}, enabled, None, None, registered)


def missed(c, definition=JOB, enabled=True):
    return [r for r in B.job_runs(c, row(definition, enabled), SLOT - timedelta(days=3), c.now, planned=False) if r["outcome"] == "missed"]


GOOD_DAY_BEFORE = [(SLOT - timedelta(days=1) + timedelta(minutes=2), "filed")]


class Cause(unittest.TestCase):
    def test_a_missed_slot_carries_its_own_cause_record(self):
        c = company(notes=[(SLOT + timedelta(minutes=5), NO_ACCOUNT)], runs=GOOD_DAY_BEFORE)
        last = missed(c)[-1]
        self.assertEqual(last["at"], B.iso(SLOT))
        self.assertEqual(last["cause"], {"slot": B.iso(SLOT), "reason": "no_account", "words": "No account was free in its window", "retry": "late"})
        self.assertIn(last["cause"]["retry"], B.MISSED_RETRY)
        self.assertIn(last["cause"]["reason"], B.MISSED_REASONS)

    def test_each_slot_keeps_its_own_cause(self):
        # Two days missed, each for its own reason: only the latest is the late run's.
        c = company(notes=[(SLOT - timedelta(days=1) + timedelta(minutes=5), NO_ACCOUNT)])
        causes = {r["at"]: r["cause"] for r in missed(c)}
        self.assertEqual(causes[B.iso(SLOT - timedelta(days=1))]["reason"], "no_account")
        self.assertEqual(causes[B.iso(SLOT - timedelta(days=1))]["retry"], "none", "not the latest slot of the last 24 hours")
        self.assertEqual((causes[B.iso(SLOT)]["reason"], causes[B.iso(SLOT)]["retry"]), ("not_started", "late"))

    def test_only_missed_slots_carry_a_cause(self):
        c = company(runs=GOOD_DAY_BEFORE)
        got = B.job_runs(c, row(), SLOT - timedelta(days=3), c.now, planned=False)
        self.assertTrue(all(("cause" in r) == (r["outcome"] == "missed") for r in got), got)

    def test_no_late_run_when_the_next_slot_comes_within_its_window(self):
        two = {"when": "daily 06:35,10:35", "timezone": "America/Los_Angeles"}
        early = SLOT - timedelta(hours=4)                 # 06:35 Pacific
        now = early + HOLD + timedelta(minutes=5)         # 09:40: the 10:35 slot is 55 minutes away
        self.assertFalse(B.late_run_due(two, early, now, HOLD, True))
        self.assertEqual(missed(company(now=now, definition=two), definition=two)[-1]["cause"]["retry"], "none")
        # The same miss with its next slot more than the window away is the late run's.
        self.assertTrue(B.late_run_due(JOB, SLOT, NOW, HOLD, True))

    def test_no_late_run_for_a_paused_job_an_hourly_job_or_a_slot_more_than_a_day_old(self):
        # The tick's own rule (scripts/agentlib/schedules.py `missed_slot`) gives none of these a late run.
        self.assertFalse(B.late_run_due(JOB, SLOT, NOW, HOLD, False))
        self.assertFalse(B.late_run_due(JOB, SLOT, SLOT + timedelta(hours=25), HOLD, True))
        hourly = {"when": "hourly :35", "timezone": "UTC"}
        self.assertFalse(B.late_run_due(hourly, SLOT, SLOT + timedelta(minutes=5), timedelta(minutes=0), True))

    def test_a_slot_someone_ran_again_says_it_was_tried(self):
        # An owner's run now, after the window: the slot stays missed, and its cause says a retry came.
        asked = SLOT + HOLD + timedelta(minutes=10)
        c = company(runs=GOOD_DAY_BEFORE + [(asked + timedelta(minutes=1), "filed")], run_now={"job": [(asked, "sub-1", "done")]})
        last = missed(c)[-1]
        self.assertEqual((last["at"], last["followed_by"]["kind"], last["cause"]["retry"]), (B.iso(SLOT), "run_now", "tried"))

    def test_a_slot_the_late_run_made_up_is_not_missed(self):
        c = company(runs=GOOD_DAY_BEFORE)
        late = {"at": NOW - timedelta(minutes=5), "result": "filed", "words": "a digest", "url": None, "digest_url": None, "tickets": [],
                "detail": {"late": True}, "seq": 9}
        c.runs["job"].append(late)
        self.assertNotIn(B.iso(SLOT), [r["at"] for r in missed(c)])


class FirstMiss(unittest.TestCase):
    def test_a_new_jobs_first_miss_has_its_cause_record_on_the_roster(self):
        # Added an hour before its first slot, and that slot missed: its very first expected run.
        added = SLOT - timedelta(hours=1)
        c = company(registered=added)
        got = B._row(c, row(registered=added), NOW, None, None, "owner", NOW - timedelta(days=7))
        self.assertEqual([r["outcome"] for r in got["strip"]], ["missed"], "one slot since it was added, and it was missed")
        self.assertEqual(got["state"], "missed")
        self.assertEqual(got["strip"][-1]["cause"], {"slot": B.iso(SLOT), "reason": "not_started",
                                                     "words": "No run in its 3-hour window: the tick never started it", "retry": "late"})
        # A day on, its late run's time has passed: the same first miss says no retry comes.
        later_now = SLOT + timedelta(hours=25)
        later = B._row(company(now=later_now, registered=added), row(registered=added), later_now, None, None, "owner", later_now - timedelta(days=7))
        self.assertEqual(later["strip"][0]["at"], B.iso(SLOT))
        self.assertEqual((later["strip"][0]["cause"]["reason"], later["strip"][0]["cause"]["retry"]), ("not_started", "none"))


if __name__ == "__main__":
    unittest.main()
