"""ticket 1650 (control#3502): the lab writer's eligibility for Claude pacing
overflow. Decision 20261216-210831 adopts the rule already on main
(ticket 1541, `planner.lab_when_out`; docs/how-it-works.md, "The lab writes when
the plans are out"): a Claude account over its pace line counts as
an account with no room, GPT with room still writes first, and the lab takes
only what it would take with every account at its cap: the same setting, route
table, skip labels, skip lanes, high-risk paths and `model:` labels.

These run the real planner (`planner._Planner.writer_for`) on the fake GitHub's
Accounts ledger (tests/fake_github.py `usage`, written by `markers.usage_line`
and read back by `load_ledgers`), as tests/test_lab_when_plans_out.py does.
No network."""

from __future__ import annotations

import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import NOW

from test_writer_lanes import Base, cfg

OUT = dict(work_local_when_out=True, work_local_out_skip_labels=("deep", "lore"),
           work_local_out_skip_lanes=("ui",), writers_account_pace_margin_pct=5)

# 60% of the week used. Six days before its reset a seven-day week is one day
# gone: its pace line is 14% + 5% = 19%, so 60% is over it. Three days before
# its reset four days are gone: 57% + 5% = 62%, so 60% is under it. Both stay
# under the week's cap (`writers.account_week_pct`, 85).
USED = 0.60
FAR_RESET = NOW + timedelta(days=6)
NEAR_RESET = NOW + timedelta(days=3)


class PacingOverflowEligibility(Base):
    # `Base` opens every route here (tests/test_writer_lanes.py:40), which only
    # makes the lab easier to reach: the exclusions below must hold even so.
    # The case where the lab does take the overflow runs on the real route
    # table instead (PacingOverflowRouteTable).
    def paced(self, *resets, gpt_out=True, c=None):
        """A planner whose accounts read USED with these resets; GPT at its
        limit unless `gpt_out` is False."""
        self.gh.state_issue("Accounts", 1, [fx.usage(account, USED, resets=reset)
                                            for account, reset in enumerate(resets, start=1)])
        p = self.planner_for(c or cfg(**OUT), accounts=len(resets))
        if gpt_out:
            p.gpt_until = NOW + timedelta(hours=30)
        return p

    def test_staggered_resets_pace_each_account_against_its_own_reset(self):
        # The same use on both; only the account whose reset is near has room
        # under its pace line, so Claude writes there and the lab does not.
        self.add(1, title="Count the open items once")
        p = self.paced(FAR_RESET, NEAR_RESET)
        family, account, waits = p.writer_for("app", 1)
        self.assertEqual((family, account, waits), ("claude", 2, ""))
        self.assertEqual(sorted(p.paced_out), [1])
        self.assertIn("over its pace line", p.paced_out[1])

    def test_gpt_with_room_writes_before_the_lab(self):
        # Pacing counts as no room for Claude only: GPT with room still comes first.
        self.add(1, title="Count the open items once")
        p = self.paced(FAR_RESET, FAR_RESET + timedelta(hours=12), gpt_out=False)
        self.assertEqual(p.writer_for("app", 1)[0], "gpt")
        self.assertEqual(sorted(p.paced_out), [1, 2])

    def test_pacing_never_makes_excluded_work_eligible(self):
        # Each of these waits under pacing exactly as it waits with the plans out:
        # a skip label, a skip lane, a high-risk path, a model label.
        self.add(1, labels=("agent-ready", "deep"))
        self.add(2, labels=("agent-ready", "ui"))
        self.add(3, body="agent-may-edit: src/auth/login.py")
        self.add(4, labels=("agent-ready", "lore"))
        self.add(5, labels=("agent-ready", "model:claude"))
        p = self.paced(FAR_RESET, FAR_RESET + timedelta(hours=12))
        for number in (1, 2, 3, 4, 5):
            with self.subTest(number=number):
                family, account, waits = p.writer_for("app", number)
                self.assertNotEqual(family, "lab")
                self.assertIsNone(account)
                self.assertTrue(waits)
        self.assertEqual(sorted(p.paced_out), [1, 2])

    def test_no_overflow_without_the_setting(self):
        self.add(1, title="Count the open items once")
        p = self.paced(FAR_RESET, FAR_RESET + timedelta(hours=12), c=cfg(writers_account_pace_margin_pct=5))
        family, account, waits = p.writer_for("app", 1)
        self.assertEqual((family, account), ("claude", None))
        self.assertIn("GPT has no room", waits)


class PacingOverflowRouteTable(Base):
    # The real route table (agentlib/labroute.py `decide`, learned by the
    # planner's own `lab_route_check` from the empty Runs ledger): with no lab
    # starts yet, a route in scripts/agentlib/routing.yml `lab_routes.default` is the lab's
    # (labroute.py:175-177, rule `lab_default`) and any other waits
    # (`lab_unproven`), under pacing as at the cap.
    lab_routes_open = False

    def paced(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, USED, resets=FAR_RESET),
                                            fx.usage(2, USED, resets=FAR_RESET + timedelta(hours=12))])
        p = self.planner_for(cfg(**OUT), accounts=2)
        p.gpt_until = NOW + timedelta(hours=30)
        return p

    def test_every_account_paced_and_gpt_out_overflows_to_the_lab_on_a_route_it_writes(self):
        # A small ticket that edits a test: route `tests.s`, one of the lab's
        # default routes (as tests/test_account_pacing.py `test_lab_eligibility`).
        self.add(1, title="Cover the store",
                 body="agent-may-edit: tests/test_store.py\n\n### Size and risk\n\nSmall: about 20 lines. Low risk.")
        p = self.paced()
        family, account, waits = p.writer_for("app", 1)
        self.assertEqual((family, waits, p.choice_code), ("lab", "", "plan_room"))
        self.assertIsNotNone(account)
        self.assertEqual(sorted(p.paced_out), [1, 2])
        self.assertEqual(p.route_rules[("app", 1)], "lab_default")
        self.assertIn("over its pace line", p.choice)

    def test_an_unproven_route_waits_for_claude(self):
        self.add(1, title="Count the open items once")
        p = self.paced()
        family, account, waits = p.writer_for("app", 1)
        self.assertEqual((family, account), ("claude", None))
        self.assertEqual(sorted(p.paced_out), [1, 2])
        self.assertEqual(p.route_rules[("app", 1)], "lab_unproven")


if __name__ == "__main__":
    unittest.main()
