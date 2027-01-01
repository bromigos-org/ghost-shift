"""Offline coverage for Plan's cost record and pacing near the reserve."""

import unittest

import test_pace as fixtures
from agentlib import pace, plancost
from agentlib.github import ACTIONS_BOT


class TickCostPacing(unittest.TestCase):
    def test_woken_tick_reports_pacing_reason(self):
        for by in ("work", "review", "bell"):
            for minutes_ago, reason in ((2, "too_soon"), (6, "behind_pace")):
                with self.subTest(by=by, minutes_ago=minutes_ago):
                    decision = pace.decide(
                        [fixtures.line(minutes_ago, 400)], by, fixtures.NOW, 10, 1000
                    )
                    self.assertEqual((decision.go, decision.why), (False, reason))

    def test_plan_persists_tick_cost(self):
        code, log, plan_written, cost = fixtures.PlanStep().run_plan(
            "work", fixtures.ledger([(6, 400, "ok")])
        )

        self.assertEqual(code, 0)
        self.assertFalse(plan_written)
        self.assertIn("Yielded: the allowance is behind the pace", log)
        (entry,) = plancost.entries(
            [{"user": {"login": ACTIONS_BOT}, "body": plancost.ledger_line(cost)}],
            ACTIONS_BOT,
        )
        self.assertEqual((entry["run"], entry["outcome"], entry["yielded"]),
                         (77, "no_allowance", "behind_pace"))
