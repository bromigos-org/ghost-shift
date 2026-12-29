"""Whether a job needs a look (sessions/schedboard.py `look_of`; docs/sessions.md,
"Schedules"). On 2 December 2026 the owner saw 9 jobs under "Needs a look", 8
of them for one slot missed on Monday or Tuesday, and did not know why. No
database."""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import schedboard as B  # noqa: E402
from agentlib import forgejobs  # noqa: E402


def run(outcome, at="2026-12-01T15:00:00Z", **more):
    return {"outcome": outcome, "at": at, **more}


class Look(unittest.TestCase):
    def test_one_miss_while_the_system_was_off_after_good_runs_is_not_a_look(self):
        strip = [run("found", "2026-11-30T15:00:00Z"), run("missed", missed_reason="system_off", summary="The system was off: no tick ran in its 3-hour window")]
        look = B.look_of("missed", "Last run missed", strip)
        self.assertEqual((look["needs"], look["who"], look["since"]), (False, "nobody", "2026-12-01T15:00:00Z"))
        self.assertIn("it runs at its next time", look["why"])
        self.assertTrue(B.look_of("missed", "Last run missed", [run("missed", missed_reason="not_started")])["needs"], "no good run before it")

    def test_what_the_system_cannot_clear_is_the_doctors(self):
        for reason in ("no_account", "tries_used"):
            look = B.look_of("missed", "Last run missed", [run("nothing", "2026-11-30T15:00:00Z"), run("missed", missed_reason=reason, summary="x")])
            self.assertEqual((look["needs"], look["who"]), (True, "doctor"), reason)
        for state in ("failing", "silent", "never_ran", "not_known"):
            look = B.look_of(state, "Last run failed", [run("failed")])
            self.assertEqual((look["needs"], look["who"]), (True, "doctor"), state)
            self.assertIn(look["who"], B.LOOK_WHO)

    def test_a_quiet_job_and_a_good_one_are_not_a_look(self):
        self.assertFalse(B.look_of("gone_quiet", "Ran 4×, nothing new for 3 days", [run("nothing")])["needs"])
        self.assertEqual(B.look_of("on", "On", [run("found")]), {"needs": False, "why": "On", "who": "nobody", "since": None})


UTC = timezone.utc
SLOT = datetime(2026, 12, 1, 18, 35, tzinfo=UTC)   # 10:35 Pacific
HOLD = timedelta(hours=3)
JOB = {"when": "daily 06:35,10:35", "timezone": "America/Los_Angeles"}


def company(notes=(), ticks=None, heard=None, history=None):
    """A company as the store reads it, without a database: the catalog's
    notes for the job `s1` at their times, the ticks' starts, the hours heard."""
    c = B.Company.__new__(B.Company)
    c.now = SLOT + timedelta(days=2)
    c.history = {"s1": history if history is not None else [(at, {**JOB, "note": note}) for at, note in notes]}
    c.ticks = sorted(ticks if ticks is not None else [SLOT + timedelta(minutes=m) for m in range(0, 180, 10)])
    c.heard = set(heard or ())
    c.heard_from = min(c.heard) if c.heard else None
    c.runs, c.run_now = {}, {}
    return c


def why(c):
    return B.missed_reason(c, "s1", JOB, SLOT, HOLD)


class Missed(unittest.TestCase):
    """Why a slot passed with no run (docs/sessions.md, "Why a run is missing"),
    from the planner's own note in the window. 29 of a week's misses said
    "the tick never started it", which explained nothing."""

    def test_held_back_by_the_engines_load(self):
        c = company([(SLOT + timedelta(minutes=5), "due, but it waits: 3 scheduled runs already hold lane pods (at most 3 at once; the ghosts' work and the tick go first)")])
        self.assertEqual(why(c), ("held_load", None))
        self.assertIn("other scheduled runs came first", B.MISSED_REASONS["held_load"])

    def test_held_on_the_labs_forge_is_never_called_stopped(self):
        note = forgejobs.HELD[:1].upper() + forgejobs.HELD[1:]
        self.assertEqual(why(company([(SLOT + timedelta(minutes=5), note)])), ("held_forge", None), "the planner's own words")
        strip = [run("missed", f"2026-12-0{day}T15:00:00Z", missed_reason="held_forge", summary=B.MISSED_REASONS["held_forge"]) for day in (1, 2, 3, 4)]
        state, words = B._state(JOB, True, SLOT, strip, {"runs": 0, "days": 0}, SLOT, HOLD)
        self.assertEqual((state, words), ("missed", "Held: it has no version for the lab's forge yet"))
        self.assertEqual(B._state(JOB, True, SLOT, [run("failed", "2026-11-30T15:00:00Z"), *strip], {"runs": 0, "days": 0}, SLOT, HOLD)[0], "missed", "a failure from before")
        # An hourly job has no missed slots: its note alone says it.
        hourly = {**JOB, "when": "hourly :20", "note": note}
        self.assertEqual(B._state(hourly, True, SLOT, [run("failed")], {"runs": 0, "days": 0}, SLOT, HOLD), (state, words))
        self.assertFalse(B.look_of(state, words, [run("failed")])["needs"])
        self.assertEqual(B._state(hourly, True, SLOT - timedelta(days=36), [], {"runs": 0, "days": 0}, SLOT, HOLD), (state, words), "it never ran")
        for doctor in (B.DOCTOR_UNREAD, None):
            look = B.look_of(state, words, strip, doctor=doctor)
            self.assertEqual((look["needs"], look["who"]), (False, "nobody"))

    def test_held_back_while_the_labs_model_was_busy(self):
        c = company([(SLOT + timedelta(minutes=5), "due, but it waits: 2 runs already call the lab's model (at most 2 at once, so nothing slows it for everyone else)")])
        self.assertEqual(why(c), ("lab_busy", None))

    def test_github_down(self):
        c = company([(SLOT + timedelta(minutes=5), "not started while GitHub reports a major outage of Actions (githubstatus.com)")])
        self.assertEqual(why(c), ("github_down", None))

    def test_its_late_run_was_held_too(self):
        late = "its 10:35 run was missed; it runs once, late, but it waits: 3 scheduled runs already hold lane pods (at most 3 at once; …)"
        self.assertEqual(why(company([(SLOT + HOLD + timedelta(minutes=10), late)])), ("late_held", None))
        # Another slot's late run is not this one's.
        self.assertEqual(why(company([(SLOT + HOLD + timedelta(minutes=10), late.replace("10:35", "06:35"))]))[0], "not_started")

    def test_a_note_it_has_no_words_for_is_said_as_it_is(self):
        c = company([(SLOT + timedelta(minutes=5), "  its run of 10:36 failed;   tries again from 11:06 (try 2 of 2).  ")])
        reason, note = why(c)
        self.assertEqual((reason, note), ("tick_said", "Its run of 10:36 failed; tries again from 11:06 (try 2 of 2)"))
        words = B.MISSED_REASONS[reason].format(hours=3, note=note)
        self.assertEqual(words, "No run in its 3-hour window. The tick said: Its run of 10:36 failed; tries again from 11:06 (try 2 of 2)")
        long = why(company([(SLOT + timedelta(minutes=5), "word " * 60)]))[1]
        self.assertTrue(len(long) <= B.NOTE_WORDS + 1 and long.endswith("…"), long)

    def test_not_started_only_when_the_tick_ran_and_left_no_note(self):
        self.assertEqual(why(company()), ("not_started", None))
        # A note on events waiting is about an extra run, not this slot.
        self.assertEqual(why(company([(SLOT + timedelta(minutes=5), "2 event(s) waiting (at most 1 an hour, 4 a day)")]))[0], "not_started")
        for note in ("due, but no Claude account is free for it", "its run is in progress", "ran 2 times today without filing a digest"):
            self.assertNotEqual(why(company([(SLOT + timedelta(minutes=5), note)]))[0], "not_started", note)

    def test_a_tick_that_started_and_stalled_is_the_system_off(self):
        # 18:14Z to 00:20Z on 1 December: one tick began, none finished.
        c = company(ticks=[SLOT - timedelta(minutes=21), SLOT + timedelta(minutes=10), SLOT + timedelta(hours=6)])
        self.assertEqual(why(c), ("system_off", None))

    def test_before_the_store_kept_the_tick_it_says_it_cannot_say(self):
        reason, _ = why(company(ticks=[]))
        self.assertEqual(reason, "no_record")
        self.assertIn("cannot say why", B.MISSED_REASONS[reason])

    def test_a_job_retimed_today_missed_nothing_at_its_old_time(self):
        changed = SLOT + timedelta(days=1, hours=2)
        old, new = {**JOB, "when": "daily 07:00"}, {**JOB, "when": "daily 06:35,10:35"}
        c = company(history=[(SLOT - timedelta(days=3), old), (changed, new), (changed + timedelta(hours=1), {**new, "next_run": "x"})])
        self.assertEqual(c.since_when("s1", new, SLOT - timedelta(days=10)), changed)
        row = ("job", "s1", new, True, None, None, SLOT - timedelta(days=10))
        missed = [r for r in B.job_runs(c, row, SLOT - timedelta(days=5), c.now, planned=False) if r["outcome"] == "missed"]
        self.assertTrue(missed and all(r["at"] > B.iso(changed) for r in missed), missed)
        # A job never retimed counts from when the store first saw it.
        self.assertEqual(company().since_when("s1", JOB, SLOT - timedelta(days=10)), SLOT - timedelta(days=10))


if __name__ == "__main__":
    unittest.main()
