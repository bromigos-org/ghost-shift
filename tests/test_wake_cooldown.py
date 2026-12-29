"""The one-hour wake-up cooldown, checked against the unchanged planner
(control#4695, ticket 3390; VECTOR's narrowing and its answer to Q-402).

Nothing in the planner is called a wake. Two things wake work again:

- The planner's stall pass (agentlib/stallplan.py `stall_step`): a ghost's
  pull request with no progress for `stall_hours` gets its next step, and a
  second try on the same head waits `stall.RETRY` (one hour) after the last
  one for its outcome. This is the one-hour rule: a second wake 59 min 59 s
  after the first is blocked, one at exactly 60 min (and later) is started,
  as the next try, when the work is otherwise eligible.
- The tick's event wake (scripts/wake_tick.py): a review's verdict or a run
  that ended starts the tick at once. It has no time cooldown at all: it is
  only kept to one waiting tick. Recorded here so a follow-up under CR-74
  does not assume one.

These tests change nothing; they read what the code on the default branch
does. The fakes are the repository's own (fake_github.FakeGitHub and
test_wake_tick.Hub), as test_stall.py and test_wake_tick.py use them.
"""

import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import NOW

from agentlib import markers

import test_stall as ts
import test_wake_tick as twt


def at(delta: timedelta) -> str:
    return markers.iso(NOW - delta)


class PlannerStallWake(ts.Stalled):
    """A stalled pull request (no checks ran on its head for 3 h) woken once
    by the stall pass: what the planner does with the second wake."""

    def second_wake(self, since_first: timedelta):
        self.main_has_checks()
        self.pull(hours=3)
        self.stalls(ts.stall_line("rerun", at(since_first)))
        return self.plan()

    def assert_blocked(self, since: timedelta):
        p = self.second_wake(since)
        self.assertEqual(ts.kinds(p, "stall"), [], f"no second try {since} after the first")
        (row,) = p["stalled"]["rows"]
        self.assertEqual(row["by"], "its last try (its checks started again) waits for its outcome")

    def assert_allowed(self, since: timedelta):
        p = self.second_wake(since)
        (line,) = ts.kinds(p, "stall")
        self.assertEqual((line["shape"], line["step"], line["try_"], line["pr"]), ("no_checks", "rerun", 2, 12),
                         f"the second try starts {since} after the first")

    def test_a_second_wake_59m59s_after_the_first_is_blocked(self):
        self.assert_blocked(timedelta(minutes=59, seconds=59))

    def test_a_second_wake_60m00s_after_the_first_is_allowed(self):
        self.assert_allowed(timedelta(hours=1))

    def test_a_second_wake_before_one_hour_is_blocked(self):
        for since in (timedelta(minutes=1), timedelta(minutes=30), timedelta(minutes=59, seconds=59)):
            with self.subTest(since=since):
                self.setUp()
                self.assert_blocked(since)

    def test_a_second_wake_at_one_hour_is_allowed(self):
        for since in (timedelta(hours=1), timedelta(hours=1, minutes=1), timedelta(hours=2)):
            with self.subTest(since=since):
                self.setUp()
                self.assert_allowed(since)

    def test_at_one_hour_it_still_needs_to_be_eligible(self):
        # Past the hour, but the pull request had progress 40 minutes ago: not stalled, so no wake.
        self.main_has_checks()
        self.pull(hours=3)
        self.gh.pulls[("app", 12)].update(updated_at=fx.ago(minutes=40))
        self.stalls(ts.stall_line("rerun", at(timedelta(hours=1))))
        p = self.plan()
        self.assertEqual(ts.kinds(p, "stall"), [])
        self.assertEqual(p["stalled"]["count"], 0)

    def test_at_one_hour_with_its_tries_used_it_goes_to_the_lane_not_another_try(self):
        self.main_has_checks()
        self.pull(hours=3.5)
        self.stalls(ts.stall_line("rerun", at(timedelta(hours=5))), ts.stall_line("rerun", at(timedelta(hours=3)), try_=2),
                    ts.stall_line("rerun", at(timedelta(hours=1)), try_=3))
        (line,) = ts.kinds(self.plan(), "stall")
        self.assertEqual((line["step"], line["try_"]), ("lane", 3))


# Only the stall pass's own cases run here; test_stall.py runs the rest of Stalled.
for _name in [n for n in dir(ts.Stalled) if n.startswith("test_")]:
    if _name not in PlannerStallWake.__dict__:
        setattr(PlannerStallWake, _name, None)


class TickWake(twt.Wake):
    """scripts/wake_tick.py: a second event wake soon after the first."""

    def test_a_second_wake_after_the_first_ticks_start_has_no_hour_boundary(self):
        """The first wake's tick, once running, is told apart from a waiting
        one by its status alone: a second wake 1 min, 59 min, 60 min or 2 h
        after it starts a tick each time. A one-hour cooldown would refuse
        the first two and start the last two."""
        started = {}
        for since in (timedelta(minutes=1), timedelta(minutes=59, seconds=59), timedelta(hours=1), timedelta(hours=2)):
            with self.subTest(since=since):
                self.gh.log.clear()
                self.gh.tick_runs = []
                self.run_main(("wake_tick.py", "work"))
                (first,) = self.dispatched()
                # GitHub lists the first wake's tick, started `since` ago and now running.
                self.gh.tick_runs = [{"id": 9, "status": "in_progress", "created_at": at(since)}]
                code, out = self.run_main(("wake_tick.py", "work"))
                self.assertEqual(code, 0)
                started[since] = len(self.dispatched()) - 1
                self.assertIn("Started a tick now", out)
        self.assertEqual(set(started.values()), {1}, f"second wakes started, by time since the first: {started}")

    def test_a_second_wake_while_the_first_still_waits_starts_none_whatever_the_time(self):
        for since in (timedelta(minutes=1), timedelta(hours=1), timedelta(hours=2)):
            with self.subTest(since=since):
                self.gh.log.clear()
                self.gh.tick_runs = [{"id": 9, "status": "queued", "created_at": at(since)}]
                self.assertIn("already waiting", self.run_main()[1])
                self.assertEqual(self.dispatched(), [])


for _name in [n for n in dir(twt.Wake) if n.startswith("test_")]:
    if _name not in TickWake.__dict__:
        setattr(TickWake, _name, None)


if __name__ == "__main__":
    unittest.main()
