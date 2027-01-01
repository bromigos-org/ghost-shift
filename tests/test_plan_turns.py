"""Whose turn it is among Plan's steps when a round is too short for all of
them (agentlib/turns.py; docs/how-it-works.md, "When Plan runs long")."""

import ast
import json
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW
from test_plan_cost import Ticking, build

import plan as plan_script
from agentlib import plancost, planner
from agentlib.turns import STEPS, Turns, of_lines

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOFT, DECISIONS = planner.PLAN_SOFT_SECONDS, planner.PLAN_DECISIONS_SECONDS
HARD = 750      # plan.py's PLAN_STEPS_SECONDS on the days whose times are below
# What each step took on 23 December 2026 (seconds; the trackers' with its grooming), and the last ten whole Plans' time before the first of them.
TOOK = {"follow_shipping": 14, "handle_tickets": 80, "ghost_tickets": 37, "handle_tracker_items": 3, "handle_keep": 7, "handle_unstick": 25}
BEFORE = (424, 478, 530, 509, 531, 582, 520, 492, 500, 506)
AFTER = {"report": 33.0, "facts": 28.0}


def took(name):
    return float(TOOK.get(name, 0.1))


def whole(*left):
    return {"start_new_work": 30.0, **AFTER, **{name: took(name) for name in STEPS if name not in left}}


def round_of(turns, began, took=took):
    """(the steps one round runs, when the last of them ends), as `_Planner.in_time` decides it."""
    at, ran = float(began), []
    for name in STEPS:
        said = turns.say(name, at)
        if said or (said is None and at < (DECISIONS if name in planner.DECISION_PHASES else SOFT)):
            ran.append(name)
            at += took(name)
    return ran, at


class Rule(unittest.TestCase):
    def test_with_time_for_all_every_step_runs(self):
        self.assertEqual(round_of(Turns([whole()], HARD), 400)[0], list(STEPS))
        self.assertEqual(round_of(Turns([whole("ghost_tickets", "handle_keep")], HARD), 400)[0], list(STEPS))

    def test_nothing_known_decides_nothing(self):
        for name in (*STEPS, "forge_kept", "lead_decisions"):
            self.assertIsNone(Turns([], HARD).say(name, 700.0))
        self.assertIsNone(Turns([whole()], HARD).say("forge_kept", 700.0), "a step nobody listed goes by the soft line")

    def test_a_step_gives_way_to_later_ones_that_waited_longer(self):
        turns = Turns([whole("ghost_tickets", "handle_keep"), whole()], HARD)
        ran, _ = round_of(turns, 505)
        self.assertNotIn("handle_tickets", ran)
        self.assertLessEqual({"ghost_tickets", "handle_keep", "follow_shipping"}, set(ran))
        after = Turns([whole(*set(STEPS) - set(ran)), *turns.rounds], HARD)
        self.assertIn("handle_tickets", round_of(after, 505)[0], "its own turn is the next round")

    def test_the_stopped_work_goes_first_after_two_rounds_without_it(self):
        """Also where every step waited as long: VECTOR's asks and the Lead's moves wait for this one."""
        none = whole(*STEPS)
        self.assertNotIn("handle_unstick", round_of(Turns([none, whole()], HARD), 560)[0], "after one round, the steps' own order")
        for rounds in ([none, none, whole()], [none, none, whole("handle_tickets"), whole()]):
            ran, _ = round_of(Turns(rounds, HARD), 560)
            self.assertIn("handle_unstick", ran)
            self.assertNotIn("handle_tickets", ran)

    def test_one_that_waited_starts_past_the_soft_line_with_room_for_the_report(self):
        turns = Turns([whole("ghost_tickets"), whole()], HARD)
        self.assertTrue(turns.say("ghost_tickets", SOFT + 10))
        self.assertIsNone(turns.say("handle_keep", SOFT + 10), "one that ran goes by the soft line")
        self.assertIsNone(turns.say("ghost_tickets", HARD - 50 - 61 - 36), "not when the report would no longer fit")

    def test_a_quick_step_gives_way_to_none(self):
        turns = Turns([whole("ghost_tickets", "handle_tickets")], HARD)
        self.assertTrue(turns.say("split", 560.0))
        self.assertTrue(turns.say("person_merges", 630.0))
        self.assertIsNone(turns.say("person_merges", 640.0), "but the report's time is kept")

    def test_no_step_misses_more_than_two_rounds_at_that_days_pace(self):
        rounds, missed, most, longest = [whole()], dict.fromkeys(STEPS, 0), dict.fromkeys(STEPS, 0), 0.0
        for number in range(200):
            ran, end = round_of(Turns(rounds[:10], HARD), BEFORE[number % len(BEFORE)])
            longest = max(longest, end + sum(AFTER.values()))
            for name in STEPS:
                missed[name] = 0 if name in ran else missed[name] + 1
                most[name] = max(most[name], missed[name])
            rounds.insert(0, whole(*set(STEPS) - set(ran)))
        self.assertLessEqual(max(most.values()), 2, most)
        self.assertLessEqual(longest, HARD - 40, "and no round comes near the hard stop")

    # The rounds 52647889798, 52650529762 and 52653173328 of December 29, 2026, 16:58 to 17:52 PT: when each came to these steps, and what its report
    # and the feed's reads took. No step ran in any of the three; `LATELY` is what each took in the last round that had it.
    LATE = ((688, 9.9, 84.1), (776, 11.6, 103.4), (675, 12.6, 84.6))
    LATELY = {"split": 3.8, "follow_shipping": 13.0, "handle_tickets": 68.5, "ghost_tickets": 106.3, "handle_tracker_items": 1.9, "handle_pile": 0.2, "handle_keep": 12.0,
              "handle_unstick": 51.5, "person_merges": 2.5}

    def test_a_round_that_comes_late_to_these_steps_still_runs_the_backlog_s(self):
        """Every other round, and in none with 750 seconds, the line until that day."""
        def lately(name):
            return self.LATELY.get(name, 0.0)
        for line, runs in ((750, [False, False, False]), (plan_script.PLAN_STEPS_SECONDS, [True, False, True])):
            none = {"report": 28.0, "facts": 90.0}
            rounds, ran_in = [none, {**none, **{name: lately(name) for name in STEPS}}], []
            for began, report, facts in self.LATE:
                ran, end = round_of(Turns(rounds, line), began, lately)
                ran_in.append("handle_tickets" in ran)
                self.assertLess(end + report + facts, plan_script.PLAN_HARD_SECONDS)
                rounds.insert(0, {"report": report, "facts": facts, **{name: lately(name) for name in ran}})
            self.assertEqual(ran_in, runs, f"{line} s: what ran the round before goes by the soft line, which the second round had passed: those left out come first")

    def test_the_rounds_come_from_the_whole_plans_alone(self):
        def line(minutes, phases, **more):
            return {"at": NOW - timedelta(minutes=minutes), "outcome": "ok", "yielded": "", "phases": {k: (v, 1) for k, v in phases.items()}, **more}
        turns = of_lines([line(60, whole("split")), line(20, whole("handle_pile")), line(10, {"pace": 1.0}, yielded="behind_pace"),
                          line(5, {"load_runs": 1.0}), line(3, whole(), outcome="failed")], HARD)
        self.assertEqual([turns.waited(n) for n in ("handle_pile", "split", "handle_keep")], [1, 0, 0])
        self.assertEqual(len(turns.rounds), 2)
        self.assertEqual(turns.since("handle_pile", NOW), timedelta(minutes=60))
        self.assertEqual(turns.since("shipped", NOW), timedelta(minutes=60), "at least as long as the oldest is ago")
        self.assertEqual(of_lines([], HARD).since("shipped", NOW), timedelta(0))


class InThePlan(unittest.TestCase):
    def test_the_steps_are_listed_in_the_order_plan_asks_for_them(self):
        with open(os.path.join(ROOT, "scripts", "agentlib", "planner.py"), encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        asked = [(node.lineno, node.args[0].value) for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                 and node.func.attr == "in_time" and node.args and isinstance(node.args[0], ast.Constant)]
        names = [name for _line, name in sorted(asked)]
        self.assertEqual([name for name in names if name in STEPS], list(STEPS))
        # Those have a line of their own: the forge's records only where there are any, the lead's two only in place of `ghost_tickets`.
        self.assertLessEqual(set(names) - set(STEPS), {"forge_kept", "lead_decisions"}, "a new step needs its place in turns.STEPS")

    def plan(self, rounds, began=None):
        clocks = []

        class Late(Ticking):
            def __call__(self):
                if began is not None and clocks and "start_new_work" in clocks[0].phases:
                    return began + 1.0
                self.t += 0.01
                return self.t

        def make(gh):
            clocks.append(plancost.Clock(gh, now=Late()))
            clocks[-1].turns = Turns(rounds, HARD)
            return clocks[-1]
        return json.loads(build(make)[0]), clocks[0]

    def test_with_time_for_all_the_plan_is_the_same(self):
        self.assertEqual(self.plan([])[0], self.plan([whole("ghost_tickets", "handle_keep", "handle_unstick")])[0])

    def test_what_gave_way_is_named_and_what_waited_ran(self):
        plan, clock = self.plan([whole("ghost_tickets", "handle_keep")], began=SOFT + 10)
        self.assertIn("handle_tickets", plan["skipped_phases"])
        self.assertIn("ghost_tickets", clock.phases)
        self.assertIn("handle_keep", clock.phases)
        self.assertNotIn("ghost_tickets", plan["skipped_phases"])
        self.assertTrue(any("left for the next tick" in w and "handle_tickets" in w for w in plan["warnings"]))


class Shipped(unittest.TestCase):
    """What the projects shipped is read once an hour, also when every round is long."""

    def turn(self, minutes, elapsed, skipped=("handle_tickets",), due=False):
        clock = plancost.Clock(None, now=lambda: 0.0)
        clock.elapsed = lambda: elapsed
        clock.turns = Turns([whole(), {**whole(), "shipped": 10.0}], HARD, [NOW - timedelta(minutes=18), NOW - timedelta(minutes=minutes)])
        with mock.patch.object(plan_script, "shipped_due", lambda cfg, now: due):
            return plan_script.shipped_turn(fx.cfg(), clock, NOW, list(skipped))

    def test_it_goes_in_its_tick_and_when_that_one_passed_without_it(self):
        self.assertTrue(self.turn(30, 500.0, skipped=(), due=True))
        self.assertFalse(self.turn(30, 500.0, skipped=()))
        self.assertTrue(self.turn(80, 500.0, skipped=()))

    def test_after_a_long_plan_only_with_room_before_the_hard_stop(self):
        self.assertTrue(self.turn(80, plan_script.PLAN_STEPS_SECONDS - 70.0))
        self.assertFalse(self.turn(80, plan_script.PLAN_STEPS_SECONDS - 55.0))
        clock = plancost.Clock(None, now=lambda: 0.0)
        with mock.patch.object(plan_script, "shipped_due", lambda cfg, now: True):
            self.assertFalse(plan_script.shipped_turn(fx.cfg(), clock, NOW, ["split"]), "no round known: as before")
            self.assertTrue(plan_script.shipped_turn(fx.cfg(), clock, NOW, []))


if __name__ == "__main__":
    unittest.main()
