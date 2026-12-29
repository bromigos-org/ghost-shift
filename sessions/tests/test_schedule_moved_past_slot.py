"""A job moved to a time that had already passed that day, on the
Schedules roster (sessions/schedboard.py `job_runs`, `_state`; docs/sessions.md,
"A time that changed"; ticket 4604, from control#4658).

The roster judges each run against the schedule in force when it ran, and
counts slots of the new schedule only from the change onward. A job retimed
at 10:00 AM from 6:00 PM to 6:35 AM missed nothing that morning: its 6:35 AM
slot passed before the new time was in force. The tick's late run of that
slot (agentlib/schedules.py `missed_slot` reads the job's file as it is now)
does not make the roster say a slot was missed.

No database: the company is built as the store reads it, as in
test_schedule_retimed.py. The company and job are made up."""

import unittest
from datetime import timedelta

from test_schedule_retimed import B, REGISTERED, PT, company, pt

OLD = {"title": "Example digest", "when": "daily 18:00", "timezone": PT}
NEW = {**OLD, "when": "daily 06:35"}
CHANGED = pt(10, 10)      # retimed at 10:00 AM on 10 Dec, after the new 6:35 AM slot had passed
NOW = pt(10, 12)


def run(at, detail=None, seq=1):
    return {"at": at, "result": "filed", "words": "a new digest", "url": None, "digest_url": None, "tickets": None,
            "detail": detail or {}, "seq": seq}


def moved(*, effective=None, late_at=None):
    """Example Co: the job said OLD from 1 Dec and NEW from CHANGED (with the
    planner's `effective_at` when given); it ran at 6:00 PM, its old time,
    every day up to 9 Dec; with `late_at`, the tick's late run then."""
    c = company(NEW, runs_days=())
    c.now = NOW
    newer = {**NEW, "effective_at": B.iso(effective)} if effective else NEW
    c.history = {"s1": [(REGISTERED, OLD), (pt(9, 18, 10), OLD), (CHANGED, newer), (CHANGED + timedelta(minutes=30), newer)]}
    c.runs = {"job": [run(pt(d, 18), seq=d) for d in range(3, 10)]}
    if late_at:
        c.runs["job"].append(run(late_at, {"late": True}, seq=99))
    return c


def row(c):
    return B._row(c, ("job", "s1", NEW, True, None, None, REGISTERED), NOW, None, None, "owner", NOW - timedelta(days=7))


def runs(c):
    return B.job_runs(c, ("job", "s1", NEW, True, None, None, REGISTERED), c.since, NOW, planned=False)


class MovedPastItsSlot(unittest.TestCase):
    def test_runs_at_the_old_time_are_judged_by_the_old_time(self):
        c = moved()
        old = [r for r in runs(c) if r["at"] < B.iso(CHANGED)]
        self.assertEqual(len(old), 7)
        self.assertTrue(all((r["started_by"], r["scheduled_for"], r["late_s"]) == ("clock", r["at"], None) for r in old), old)

    def test_the_new_slot_that_passed_before_the_change_is_not_missed(self):
        for effective in (None, CHANGED - timedelta(minutes=5)):
            with self.subTest(effective=effective):
                c = moved(effective=effective)
                self.assertEqual([r for r in runs(c) if r["outcome"] == "missed"], [])
                self.assertEqual((row(c)["state"], row(c)["state_words"]), ("on", "On"))

    def test_a_late_run_of_that_slot_does_not_say_a_slot_was_missed(self):
        # The tick read the new time from the file at 10:10 AM, found 6:35 AM
        # passed with no run since, and ran once, late.
        for effective in (None, CHANGED - timedelta(minutes=5)):
            with self.subTest(effective=effective):
                c = moved(effective=effective, late_at=pt(10, 10, 10))
                # The slot the tick made up is of the new time and passed
                # before the change: the roster could pin the late run to it.
                passed = pt(10, 6, 35)
                self.assertLess(passed, effective or CHANGED)
                late = next(r for r in runs(c) if r["at"] == B.iso(pt(10, 10, 10)))
                # What the roster works out for that run (the fixture gives only
                # the tick's `late` mark): it made up no slot, so none is late.
                # Without the fix it said scheduled_for 6:35 AM, late_s 12900.
                self.assertNotEqual(late["scheduled_for"], B.iso(passed))
                self.assertEqual((late["scheduled_for"], late["late_s"]), (None, None))
                self.assertEqual([r for r in runs(c) if r["outcome"] == "missed"], [])
                r = row(c)
                shown = next(x for x in r["strip"] if x["at"] == B.iso(pt(10, 10, 10)))
                self.assertEqual((shown["scheduled_for"], shown["late_s"]), (None, None))
                self.assertEqual((r["state"], r["state_words"]), ("on", "On"))
                self.assertFalse(r["look"]["needs"])

    def test_a_late_run_of_a_slot_of_the_new_time_still_says_so(self):
        # 6:35 AM on 11 Dec came after the change and no run took it: the late
        # run at 10:10 AM made it up, as before.
        c = moved(late_at=pt(11, 10, 10))
        c.now = pt(11, 12)
        r = B._row(c, ("job", "s1", NEW, True, None, None, REGISTERED), c.now, None, None, "owner", c.now - timedelta(days=7))
        late = next(x for x in r["strip"] if x["at"] == B.iso(pt(11, 10, 10)))
        self.assertEqual((late["scheduled_for"], late["late_s"]), (B.iso(pt(11, 6, 35)), int((pt(11, 10, 10) - pt(11, 6, 35)).total_seconds())))
        self.assertEqual(r["state"], "late")
        self.assertNotIn("missed", [x["outcome"] for x in r["strip"]])

    def test_the_first_slot_of_the_new_time_with_no_run_is_missed(self):
        c = moved()
        c.now = pt(11, 12)
        missed = [r["at"] for r in B.job_runs(c, ("job", "s1", NEW, True, None, None, REGISTERED), c.since, c.now, planned=False)
                  if r["outcome"] == "missed"]
        self.assertEqual(missed, [B.iso(pt(11, 6, 35))])


if __name__ == "__main__":
    unittest.main()
