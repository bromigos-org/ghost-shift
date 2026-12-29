"""The App's allowance nearly gone: nothing new starts, and what is left is
for the runs already going (docs/how-it-works.md, "GitHub's rate limit").
2026-12-17 08:38Z: about 1,900 calls were left with 11 runs going, the tick
started nine more, and 13 runs and two reviews failed."""

import re
import unittest
from datetime import datetime, time, timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

import act
from agentlib import dispatchstatus, infrahold, markers, pace, planner, refusedstarts, runtime
from agentlib.github import GitHub, GitHubError

HOUR = int(NOW.timestamp()) + 39 * 60


class Starts(unittest.TestCase):
    def run_act(self, left, going=0, starts=13, reset=HOUR, kinds=("work",), ages=None, moved=0, rounds=0, planned=None):
        """`ages`: minutes each run has gone (else the plan says only their names). `moved`: preparations and ends this
        hour. `rounds`: earlier ones this hour. `planned`: minutes since this Plan began."""
        self.write, self.control = FakeGitHub(), FakeGitHub()
        if left is not None:
            self.write.rate = {"core": {"remaining": left, "limit": 5750, "reset": reset}}
        ago = lambda minutes: markers.iso(NOW - timedelta(minutes=minutes))  # noqa: E731
        active = {"work": [f"app#{n}" for n in range(going if ages is None else len(ages))], "review": [], "schedule": [],
                  **({} if ages is None else {"began": [{"repo": "app", "at": ago(a)} for a in ages]}),
                  "moved": [{"repo": "app", "at": ago(1)}] * moved, "rounds": [{"at": ago(2)}] * rounds}
        plan = {"active_runs": active, **({} if planned is None else {"generated_at": ago(planned)}),
                "actions": [{"type": kind, "repo": "app", "issue": n, "number": n, "pr": n, "id": f"job-{n}", "why": "x"} for kind in kinds for n in range(100, 100 + starts)]}
        self.actor = act.Actor(fx.cfg(), self.write, self.control, "main")
        begun = []
        for kind in act.DISPATCHING:
            setattr(self.actor, kind, lambda action, kind=kind: begun.append(kind) or dispatchstatus.queued(action))
        with mock.patch.object(runtime, "now", lambda: NOW):
            self.actor.run(plan)
        self.plan = plan
        return begun

    def hour_of(self, reset, now, plan, left, going, begun, ended, plans, starts):
        """A recorded round by its own clock times (UTC): `reset`, Act at `now`, its Plan's (began, seconds, REST calls), the runs
        `going` at that Plan, the others `begun` and `ended` within the hour, the hour's earlier `plans`."""
        at = lambda clock: datetime.combine(NOW.date(), datetime.strptime(clock, "%H:%M:%S").time(), tzinfo=NOW.tzinfo)  # noqa: E731
        stamp = lambda clock: markers.iso(at(clock))  # noqa: E731
        write, control = FakeGitHub(), FakeGitHub()
        write.rate = {"core": {"remaining": left, "limit": 5750, "reset": int(at(reset).timestamp())}}
        began, seconds, calls = plan
        self.plan = {"generated_at": stamp(began), "cost": {"seconds": seconds, "calls": calls},
                     "active_runs": {"work": ["app#1"], "began": [{"repo": "app", "at": stamp(a)} for a in going],
                                     "moved": [{"repo": "app", "at": stamp(a)} for a in [*going, *begun]] + [{"repo": "app", "at": stamp(a), "ended": True} for a in ended],
                                     "rounds": [{"at": stamp(a), "seconds": s, "calls": c} for a, s, c in plans]},
                     "actions": [{"type": "work", "repo": "app", "issue": n, "number": n, "why": "x"} for n in range(100, 100 + starts)]}
        self.actor, begun_now = act.Actor(fx.cfg(), write, control, "main"), []
        self.actor.work = lambda action: begun_now.append(action) or dispatchstatus.queued(action)
        with mock.patch.object(runtime, "now", lambda: at(now)):
            self.actor.run(self.plan)
        return len(begun_now)

    # 2026-12-23, the round of run 51371087127: 34 runs going, 21 of them begun within a minute four minutes before the reset, so
    # 17 of those prepared after it; the Plan's 1,250 REST calls (316 more were GraphQL's, which has its own allowance).
    MORNING = ("14:47:20", "15:08:30", "15:12:10", "15:12:20", "15:12:30", "15:13:10", "15:28:00", "15:30:00", "15:31:00", "15:36:00", "15:42:00", "15:47:00", "15:49:00",
               *("15:51:%02d" % n for n in range(8, 60, 5)), *("15:52:%02d" % n for n in range(4, 54, 5)))

    def test_the_round_right_after_the_reset_of_2026_12_23(self):
        """16:11Z, 15 minutes after the reset: 3,912 of 5,750 left, and 7 starts were refused, each half reckoned at 210 calls."""
        self.assertEqual(self.hour_of("16:56:26", "16:10:58", ("15:58:21", 685.0, 1250), 3912, self.MORNING, (), ("15:57:04",),
                                      [("15:40:32", 700.0, 1282)], starts=8), 8)
        ages, moved, rounds, _planned = self.actor.going(self.plan, *(datetime.combine(NOW.date(), time(16, m, s), tzinfo=NOW.tzinfo).timestamp() - back
                                                                     for m, s, back in ((10, 58, 0), (56, 26, 3600))))
        self.assertEqual((len(ages), round(rounds)), (34, 1012), "its own Plan; the one before had ended")
        self.assertGreater(moved, 22)
        self.assertEqual(infrahold.half_calls(5750 - 3912, rounds, moved), infrahold.HALF_CALLS)

    def test_the_night_of_2026_12_17_by_its_own_numbers(self):
        """08:38Z: 21 minutes into the hour 3,850 were gone, 1,288 of them (or less) the Plan's of 08:28. Nine starts emptied the rest."""
        going = ("06:50:53", "07:52:51", "07:53:16", "08:05:44", "08:09:52", "08:10:07", "08:10:15", "08:10:31", "08:10:39", "08:10:46", "08:15:28", "08:27:22")
        self.assertEqual(self.hour_of("09:17:28", "08:38:00", ("08:28:02", 585.8, 1288), 1900, going, ("08:09:44", "08:10:00", "08:10:23"), ("08:18:00", "08:25:00", "08:28:00"),
                                      [("07:46:04", 320.4, 392), ("08:03:30", 314.8, 451)], starts=9), 0)
        half = re.search(r"so (\d+) each", self.plan["actions"][0]["dispatch"]["why"])
        self.assertGreater(int(half[1]), 100, "three times the usual, at least")

    # 2026-12-23, the round of run 51427512753 (its Plan 20:18:40Z, Act 20:28:40Z): every work run whose beginning or end lies in
    # the hour, as GitHub listed them when Act began: (began, ended or None).
    NOON = [("20:18:33", None), ("20:09:54", None), ("20:09:50", None), ("20:09:45", None), ("20:08:51", None), ("20:08:47", None), ("20:08:43", None), ("20:08:38", None),
            ("20:08:34", None), ("20:08:30", None), ("20:08:26", None), ("20:08:21", None), ("20:08:17", "20:20:12"), ("20:08:13", None), ("20:08:08", None), ("20:08:04", None),
            ("20:08:00", None), ("20:07:55", None), ("20:07:43", None), ("20:07:39", None), ("20:07:17", None), ("19:34:29", "20:24:43"), ("19:34:24", "19:56:55"),
            ("19:34:18", "19:56:55"), ("19:34:13", "19:56:36"), ("19:34:06", "20:23:27"), ("19:34:01", "19:56:37"), ("19:33:55", "20:23:27"), ("19:33:50", "20:23:51"),
            ("19:33:45", "20:24:53"), ("19:33:40", "20:25:55"), ("19:33:34", "19:56:55"), ("19:33:28", "20:02:26"), ("19:33:23", "20:08:05"), ("19:33:17", "20:22:20"),
            ("19:32:35", "20:18:55"), ("19:32:31", "20:07:39"), ("19:14:37", "20:04:21"), ("19:12:24", "19:57:39"), ("19:12:21", "19:57:53"), ("19:12:17", "20:06:34"),
            ("19:11:55", "20:13:43"), ("19:11:51", "19:56:56"), ("19:11:48", "20:06:44"), ("19:11:44", "20:09:41"), ("19:11:43", "20:24:09"), ("19:11:35", "20:08:50"),
            ("19:11:33", "20:06:27"), ("19:11:30", "20:12:57"), ("19:11:19", "19:56:56"), ("19:11:16", "20:17:48"), ("19:11:12", "20:10:52"), ("19:11:09", "20:08:03"),
            ("19:11:01", "20:01:14"), ("19:10:54", "20:03:25"), ("19:10:51", "19:59:56"), ("19:02:17", "19:59:30"), ("18:55:19", "19:58:35")]

    def noon(self, listed):
        """That round's starts, by what its plan knew (one page of every workflow's runs, back to 19:40Z) and `listed`, what GitHub lists now."""
        planned = [began for began, ended in self.NOON if (ended is None or ended > "20:18:40")]
        with mock.patch.object(FakeGitHub, "workflow_runs", autospec=True, side_effect=lambda gh, org, repo, workflow=None, created=None: listed(workflow)) as asked:
            begun = self.hour_of("20:56:50", "20:28:40", ("20:18:40", 579.1, 1375), 2042, planned, (), (), [("19:16:37", 709.5, 1240), ("19:56:17", 658.6, 1177)], starts=13)
        return begun, asked.call_count

    def test_the_runs_are_counted_when_act_begins_not_when_the_plan_did(self):
        """20 runs were going, not 30, and the 36 ends the plan's page no longer showed had their share of the hour's calls: 54 a half was 35."""
        stamp = lambda clock: f"{NOW.date()}T{clock}Z"  # noqa: E731
        runs = [{"id": n, "display_title": f"work app#{n + 1} new a1", "status": "completed" if ended else "in_progress", "created_at": stamp(began), "updated_at": stamp(ended or "20:28:00")}
                for n, (began, ended) in enumerate(self.NOON)]
        self.assertEqual(self.noon(lambda workflow: runs if workflow == "work.yml" else []), (9, 1), "nine starts where two went, for one read")
        why = self.plan["actions"][-1]["dispatch"]["why"]
        self.assertIn("for the 20 runs going", why)
        self.assertIn("so 35 each", why)

    def test_runs_that_cannot_be_read_leave_the_plans_own(self):
        def refused(_workflow):
            raise GitHubError(502, "GET", "runs", "bad gateway")
        for listed in (refused, lambda workflow: []):
            begun, _asked = self.noon(listed)
            self.assertLess(begun, 3)
            self.assertNotIn("read_at", self.plan["active_runs"])

    def test_a_run_older_than_a_full_page_is_known_from_the_plan(self):
        actor = act.Actor(fx.cfg(), FakeGitHub(), FakeGitHub(), "main")
        page = [{"display_title": f"work app#{n} new a1", "status": "in_progress", "created_at": markers.iso(NOW - timedelta(minutes=n)), "updated_at": markers.iso(NOW)} for n in range(1, 101)]
        old, listed = ({"repo": "app", "at": markers.iso(NOW - timedelta(minutes=m))} for m in (300, 50))
        for runs, count in ((page, 101), (page[:60], 60)):
            plan = {"active_runs": {"began": [old, listed]}}
            with mock.patch.object(actor.control, "workflow_runs", lambda *a: runs), mock.patch.object(runtime, "now", lambda: NOW):
                actor.runs_now(plan)
            self.assertEqual(len(plan["active_runs"]["began"]), count, "a page that is not full shows every run there is")

    def test_what_the_rounds_took_is_theirs_alone(self):
        hour = 10_000.0
        one = {"at": hour + 60, "seconds": 600.0, "calls": 1000}
        self.assertEqual(infrahold.rounds_spent([one], hour), 825)
        self.assertEqual(infrahold.rounds_spent([dict(one, at=hour - 300)], hour), 412.5, "half of it came before the reset")
        self.assertEqual(infrahold.rounds_spent([dict(one, at=hour - 900)], hour), 0)
        self.assertEqual(infrahold.rounds_spent([dict(one, calls=None, seconds=None)], hour), infrahold.ROUND_CALLS, "a Plan that did not say")

    def test_a_burning_hour_is_seen_however_few_runs_it_had(self):
        """2026-12-21 20:01Z: 3,141 gone ten minutes after the reset, a Plan of 939 calls and three runs."""
        self.assertGreater(infrahold.half_calls(3141, 0.75 * 939 + 75, 3), 700)
        self.assertEqual(infrahold.half_calls(1000, 780, 0), infrahold.HALF_CALLS, "20 calls more than a round and the fit's error are no sign")

    def test_the_night_of_2026_12_17(self):
        """39 minutes to the reset, 3,850 gone in 21: the hour's own spending says what a run costs, however few of its
        beginnings and ends the plan knows."""
        for moved in (0, 3, 9):
            self.assertEqual(self.run_act(1900, going=11, moved=moved), [], moved)
        held = self.plan["actions"][0]["dispatch"]
        self.assertEqual((held["state"], held["cause"]), ("not_started", "allowance"))
        self.assertIn("GitHub's allowance is nearly gone (1900 of 5750 left), and it is kept for the runs already going; it returns at", held["why"])
        self.assertEqual(self.actor.failed, 0, "waiting is not a failed tick")
        self.assertEqual(self.write.log, [], "no label: the next tick plans it as if untouched")
        self.assertEqual([entry[0] for entry in self.control.log if entry[0] != "create_issue"], ["comment"], "one line says how many were refused")

    def test_the_round_of_2026_12_23(self):
        """11:38Z: 2,216 left 16 minutes before the reset, 20 runs going, 48 beginnings and ends in the hour. 100 were kept
        for each run, whatever it still had to do, and 21 of 22 starts were put off."""
        ages = [2, 4, 6, 9, 12, 14, 17, 19, 22, 25, 28, 31, 34, 38, 42, 47, 55, 66, 80, 110]
        self.assertGreaterEqual(len(self.run_act(2216, ages=ages, moved=48, rounds=2, planned=12, reset=int(NOW.timestamp()) + 16 * 60, starts=22)), 17)

    def reset_in(self, minutes):
        return int(NOW.timestamp()) + minutes * 60

    def before(self, minutes, left, starts=40, **more):
        return len(self.run_act(left, **{"ages": [20] * 9, "moved": 60, "rounds": 1, **more}, starts=starts, reset=self.reset_in(minutes)))

    def test_there_is_no_step_at_any_time_to_the_reset(self):
        """Until 2026-12-23 the reserve fell from 1,500 or more to nothing 15 minutes before the reset."""
        for left in (900, 1300, 1800, 2400):
            found = [self.before(minutes, left) for minutes in range(6, 60)]
            self.assertTrue(all(a >= b for a, b in zip(found, found[1:])), (left, found))
            self.assertLessEqual(max(a - b for a, b in zip(found, found[1:])), 6, (left, found))

    def test_only_what_the_runs_going_spend_before_the_reset_is_kept(self):
        self.assertGreater(self.before(12, 1200, ages=[1] * 20), self.before(12, 1200, ages=[30] * 20), "one that just began ends after the reset")
        self.assertEqual(self.before(30, 1000), 0, "a round, and nine runs' ends")
        self.assertGreater(self.before(30, 1700), 5)

    def test_a_round_counts_only_as_far_as_it_comes_before_the_reset(self):
        self.assertGreater(self.before(12, 900, planned=1), self.before(12, 900, planned=12), "the next Plan is 14 minutes away, or 6")
        self.assertEqual(infrahold.round_share(16 * 60, 12 * 60), 1.0)
        self.assertEqual(infrahold.round_share(11 * 60, 12 * 60), 0.5)
        self.assertEqual(infrahold.round_share(11 * 60, 60), 0.0)
        self.assertEqual(infrahold.ROUND_GAP, pace.MOVED_MINUTES * 60)

    def test_an_hour_whose_runs_cost_more_keeps_more(self):
        self.assertGreater(self.before(25, 2300, moved=60), self.before(25, 2300, moved=12))

    def test_a_burst_early_in_the_hour_is_not_a_pace(self):
        self.assertEqual(len(self.run_act(4600, going=5, moved=3, rounds=0, reset=self.reset_in(57))), 13, "one round, and three runs")

    def test_an_ordinary_hour_starts_everything(self):
        self.assertEqual(len(self.run_act(4800, going=12)), 13)
        self.assertEqual(len(self.run_act(None, going=12)), 13, "no answer says what is left: as before")

    def test_a_review_finishes_work_that_is_going(self):
        begun = self.run_act(600, going=5, kinds=("work", "schedule", "review"))
        self.assertEqual(set(begun), {"review"})

    def test_minutes_before_the_allowance_returns_a_start_goes(self):
        self.assertEqual(len(self.run_act(0, going=12, reset=self.reset_in(4))), 13, "its preparation waits that long")
        self.assertEqual(self.before(5, 0), 40, "in the last five nothing is held")

    def test_the_runs_own_check_never_asks_for_more_than_the_tick(self):
        """2026-12-22 17:34 Pacific: seven starts with 2,299 left, 19 minutes before the reset, all taken back 2 to 9 minutes before it, with 1,132 to 675 left."""
        for minutes in range(0, 61):
            for left in range(0, 2700, 25):
                if self.before(minutes, left, starts=1, ages=[], moved=99, rounds=5):
                    self.assertLessEqual(infrahold.start_floor(minutes * 60), left, f"{minutes} minutes before the reset")
        for minutes, left in ((9, 1132), (2, 675)):
            self.assertLessEqual(infrahold.start_floor(minutes * 60), left)
        for minutes in range(5, 32):             # a Plan that began just now: the next round is further off, and the run doesn't know
            for left in range(100, 700, 50):
                for planned in (0, 4):
                    if self.before(minutes, left, starts=1, ages=[], moved=99, rounds=5, planned=planned):
                        self.assertLessEqual(infrahold.start_floor(minutes * 60), left, (minutes, planned))
        self.assertLessEqual(infrahold.start_floor(20 * 60) + 500, infrahold.ROUND_CALLS + infrahold.MARGIN_CALLS, "room for what is spent until the run gets there")

    def test_a_run_comes_to_its_end_as_the_395_did(self):
        self.assertAlmostEqual(infrahold.ends_by(0, 30 * 60), 0.5, places=2)
        self.assertEqual((infrahold.ends_by(0, 0), infrahold.ends_by(0, 2 * 60)), (0.0, 0.0))
        self.assertEqual(infrahold.ends_by(300 * 60, 30 * 60), 0.5, "past the longest")
        for age in range(0, 240, 7):
            found = [infrahold.ends_by(age * 60, minutes * 60) for minutes in range(0, 61)]
            self.assertTrue(all(0 <= a <= b <= 1 for a, b in zip(found, found[1:])), age)

    def test_a_scheduled_job_near_the_reset_counts_like_a_run(self):
        begun = self.run_act(500, ages=[20] * 9, moved=60, rounds=3, starts=4, reset=self.reset_in(7), kinds=("work", "schedule"))
        self.assertEqual(begun, ["work"] * 4 + ["schedule"] * 2, "two of the four jobs wait")

    def test_the_refused_starts_are_written_down_by_reason(self):
        self.run_act(1000, going=9)
        (line,) = [entry[3] for entry in self.control.log if entry[0] == "comment"]
        (entry,) = refusedstarts.entries([fx.comment(line, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)
        self.assertEqual((entry["causes"], entry["reset"].timestamp()), ({"allowance": 13}, HOUR))
        self.assertEqual(refusedstarts.entries([fx.comment(line, user="someone")], fx.ACTIONS_BOT), [])
        self.assertIn("13 starts (GitHub's allowance 13) planned but not started this round.", line)
        self.run_act(4800, going=9)
        self.assertEqual(self.control.log, [], "nothing refused: no line")


def headers(left, reset):
    return {"x-ratelimit-remaining": str(left), "x-ratelimit-limit": "5750", "x-ratelimit-reset": str(reset), "x-ratelimit-resource": "core"}


class TheGauge(unittest.TestCase):
    """GitHub counts one token in two windows, both called `core`."""

    def test_the_lowest_open_window_is_what_is_left(self):
        gh = GitHub("no-token", api="https://api.github.com")
        with mock.patch("agentlib.github.time.time", lambda: HOUR - 2000):
            for left, reset in ((2100, HOUR), (5606, HOUR + 400), (1900, HOUR), (5605, HOUR + 400)):
                gh._note_rate(headers(left, reset), False)
            self.assertEqual(gh.rate_allowance()["core"], {"remaining": 1900, "limit": 5750, "reset": HOUR}, "not the last answer's")
        with mock.patch("agentlib.github.time.time", lambda: HOUR + 1):
            gh._note_rate(headers(5600, HOUR + 400), False)
            self.assertEqual(gh.rate_allowance()["core"]["remaining"], 5600, "a window that ended says nothing")


if __name__ == "__main__":
    unittest.main()
