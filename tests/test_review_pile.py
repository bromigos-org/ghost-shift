"""The reviews that piled up while no second company could answer go in turns
(agentlib/reviewpile.py; docs/how-it-works.md, "A review waits for its
reviewers' reset").

Counted on 27 December 2026: 182 finished changes, all let go at the same
minute, 2027-01-01 00:00 UTC.
"""

from __future__ import annotations

import dataclasses
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, CONTROL, EPOCH, NOW, SHA, TIP, FakeGitHub

from agentlib import markers, planner, reviewpile, spentplans

ENDS = reviewpile.ENDS
PLANS = "plans spent (lists 1a2b3c4d5e6f): copilot, gemini"


def entry(repo, issue, at, engine="second", error=spentplans.CODE, verdict="unavailable"):
    return markers.ReviewEntry(repo, issue, SHA, verdict, "unknown", error, [f"no gate model could serve ({PLANS}; x)"], at, run=11, engine=engine)


class WhoBelongs(unittest.TestCase):
    def test_the_newest_line_before_the_plans_came_back_says_it(self):
        early, late = ENDS - timedelta(days=2), ENDS + timedelta(minutes=1)
        lines = [entry("app", 1, early), entry("app", 2, early), entry("app", 2, early + timedelta(hours=1), error="", verdict="approve"),
                 entry("app", 3, early, engine="gate"), entry("app", 4, late), entry("app", 5, early), entry("app", 5, late, error="", verdict="approve")]
        pile = reviewpile.members(lines)
        self.assertEqual(pile, {("app", 1): early, ("app", 5): early}, "answered since, another seat's and one held later are none of it")
        self.assertEqual(set(reviewpile.waiting(lines, pile)), {("app", 1)})


class TheTurn(unittest.TestCase):
    def turn(self, size=185, day=0, started=0, going=0, answered=True, failed=None, now=ENDS + timedelta(minutes=5)):
        return reviewpile.turn(size, day, started, going, answered, failed, now)

    def test_one_goes_first_and_the_rest_when_it_was_answered(self):
        self.assertEqual(self.turn(answered=False), "")
        for kw in (dict(started=1), dict(going=1)):
            self.assertIn("one review goes first", self.turn(answered=False, **kw))
        self.assertEqual(self.turn(going=1), "")

    def test_a_first_one_that_found_the_plans_spent_is_followed_by_one_an_hour(self):
        failed = ENDS + timedelta(minutes=2)
        self.assertIn(f"one more is asked at {markers.iso(failed + timedelta(hours=1))}", self.turn(answered=False, failed=failed))
        self.assertEqual(self.turn(answered=False, failed=failed, now=failed + timedelta(hours=1)), "")

    def test_six_a_round(self):
        self.assertEqual([bool(self.turn(started=n)) for n in (0, 5, 6)], [False, False, True])

    def test_a_hundred_a_day_and_twice_that_for_a_large_pile(self):
        self.assertEqual([bool(self.turn(day=n)) for n in (99, 100)], [False, True])
        self.assertEqual([bool(self.turn(size=301, day=n)) for n in (100, 199, 200)], [False, False, True])

    def test_every_such_wait_is_a_wait_for_a_reviewer(self):
        for why in (self.turn(started=6), self.turn(day=100), self.turn(answered=False, going=1)):
            self.assertTrue(spentplans.waits(why), "never overdue, and never a stop")
            self.assertEqual(spentplans.plain(why, str), "Waiting its turn for a second company's review: many finished changes waited for the same reviewers, "
                             "and they go a few at a time.")

    def test_the_whole_pile_is_through(self):
        """185 changes, rounds of 15 minutes, each review answered: two days, and the pace ends with them."""
        left, started, rounds, now = 185, [], 0, ENDS + timedelta(minutes=5)
        while left:
            here = 0
            while left and not self.turn(day=sum(at > now - timedelta(hours=24) for at in started), started=here, answered=bool(started), now=now):
                started.append(now)
                here, left = here + 1, left - 1
            rounds, now = rounds + 1, now + timedelta(minutes=15)
            self.assertLess(rounds, 400)
        self.assertLess(started[-1] - ENDS, timedelta(hours=30))


class TheRound(unittest.TestCase):
    """The planner asks it for each finished change whose hold is over."""

    def setUp(self):
        self.gh = FakeGitHub()
        for name in ("app", CONTROL):
            self.gh.add_repo(name)
        self.starts, self.reviews, self.n = [], [], 0
        patcher = mock.patch.object(reviewpile, "ENDS", NOW - timedelta(minutes=50))
        patcher.start()
        self.addCleanup(patcher.stop)

    def finished(self, repo, issue, hours):
        """Its work is kept, and its second review found only spent plans, `hours` ago."""
        self.n += 1
        at = NOW - timedelta(hours=hours)
        self.gh.add_issue(repo, issue, labels=("agent-ready",))
        self.gh.events[(repo, issue)] = [fx.labeled("agent-ready", at=fx.ago(hours=60))]
        run = fx.register(1850 + self.n, "work.yml", f"work {repo}#{issue} new a1", created=markers.iso(at - timedelta(minutes=30)))
        self.starts += [fx.started(repo, issue, at=markers.iso(at - timedelta(minutes=20))),
                        fx.comment(markers.run_marker("refund", repo, issue, EPOCH, run=run, infra=spentplans.CODE, waited=True), user=ACTIONS_BOT, at=markers.iso(at + timedelta(minutes=2)))]
        self.reviews += [fx.ledger(repo, issue, SHA, "unavailable", "unknown", error=spentplans.CODE, run=run, at=markers.iso(at), engine="second",
                                   reasons=[f"no gate model could serve ({PLANS}; x)"]),
                         fx.comment(markers.kept_marker(repo, issue, 1, run, run * 10, "e" * 64, SHA, TIP, "c" * 64, [run], False, pending_review=True), user=ACTIONS_BOT,
                                    at=markers.iso(at + timedelta(minutes=1)))]

    def plan(self, answered=True, places=40):
        lines = sorted(self.reviews, key=lambda c: c["created_at"])
        self.gh.run_ledger(*self.starts)
        self.gh.state_issue("Reviews", 2, lines)
        gated = fx.gated_cfg()
        # The hold itself is over (tests/test_spent_reviews.py): the month began.
        with mock.patch.object(planner._Planner, "plan_answered", lambda p, plan, since: answered), mock.patch.object(planner._Planner, "plans_hold", lambda p, repo, n, unanswered: spentplans.Hold(None, ("copilot", "gemini"), second=True) if unanswered else None):
            p = planner.build_plan(dataclasses.replace(gated, limits={**gated.limits, "max_parallel_work": places, "max_new_work_per_tick": 40}), self.gh, NOW, 2)
        return [(a["repo"], a["issue"]) for a in p["actions"] if a["type"] == "work"], {w["number"]: w["why"] for w in p["waiting"]}

    def test_one_first_then_six_a_round_the_systems_own_and_the_oldest_first(self):
        for n in range(8):
            self.finished("app", 10 + n, hours=5 + n)
        self.finished(CONTROL, 7, hours=2)
        started, waits = self.plan(answered=False)
        self.assertEqual(started, [(CONTROL, 7)])
        self.assertIn("one review goes first", waits[17])
        started, waits = self.plan()
        self.assertEqual(started, [(CONTROL, 7), *(("app", n) for n in (17, 16, 15, 14, 13))])
        self.assertIn("6 of the 9 that waited start in one round", waits[10])

    def new(self, issue, **kw):
        self.gh.add_issue("app", issue, labels=("agent-ready",), **kw)
        self.gh.events[("app", issue)] = [fx.labeled("agent-ready", at=fx.ago(hours=70))]      # ready before any of the pile was

    def test_with_more_tickets_ready_than_places_the_pile_starts_and_leaves_room(self):
        for n in range(40):
            self.finished("app", 100 + n, hours=5 + n / 10)
        for n in range(60):
            self.new(200 + n)
        started, _waits = self.plan(places=10)
        self.assertEqual([n for _repo, n in started[:6]], [139, 138, 137, 136, 135, 134], "six of the pile, the oldest first")
        self.assertEqual((len(started), sum(n >= 200 for _repo, n in started)), (10, 4), "and new work has the other places")
        started, _waits = self.plan(answered=False, places=10)
        self.assertEqual((len(started), sum(n >= 200 for _repo, n in started)), (10, 9), "while one goes first, all but its place")

    def test_what_was_put_first_goes_before_it_and_the_systems_own_proposals_after_new_work(self):
        self.finished("app", 10, hours=5)
        for n in (40, 41, 42):
            self.new(n)
        said = {40: (False, True), 42: (True, False)}
        with mock.patch.object(planner._Planner, "front_and_filler", lambda p, c, order, facts: said.get(c[2], (False, False))):
            self.assertEqual(self.plan()[0], [("app", n) for n in (42, 10, 41, 40)])

    def test_the_day_is_full(self):
        for n in range(3):
            self.finished("app", 10 + n, hours=5)
        self.starts.append(fx.started("app", 12, at=fx.ago(minutes=30)))
        with mock.patch.object(reviewpile, "A_DAY", 2 * reviewpile.CREDITS):
            started, waits = self.plan()
        self.assertEqual(len(started), 1)
        self.assertTrue(any("started in the last 24 hours" in why for why in waits.values()), waits)

    def test_after_the_pile_nothing_is_paced(self):
        for n in range(8):
            self.finished("app", 10 + n, hours=0.6)          # held after the plans came back: another matter
        self.assertEqual(len(self.plan()[0]), 8)


if __name__ == "__main__":
    unittest.main()
