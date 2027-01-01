"""Claude start pacing through the planner's usage ledger and writer rules."""

from __future__ import annotations

from datetime import timedelta

import fake_github as fx
from agentlib import markers, planner
from test_writer_lanes import Base, cfg

# With 4.9 days left in a seven-day week and a five-point margin, the line is 35%.
RESET_AT_35_PERCENT = fx.NOW + timedelta(days=4, hours=21, minutes=36)


class AccountPacing(Base):
    lab_routes_open = False

    @staticmethod
    def record_usage(gh, *readings):
        # Use markers.usage_line via fx.usage and let load_ledgers verify
        # the bot author, unexpired window, and work run on each account.
        gh.state_issue("Accounts", 1, [
            fx.usage(account, used, resets=reset)
            for account, (used, reset) in enumerate(readings, start=1)
        ])

    def claude_plan(self, *readings):
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 1, labels=("agent-ready", "model:claude"))
        self.record_usage(gh, *readings)
        settings = cfg(writers_account_pace_margin_pct=5)
        plan = planner.build_plan(settings, gh, fx.NOW, account_count=len(readings))
        starts = [(a["family"], a["account"]) for a in plan["actions"] if a["type"] == "work"]
        return starts, plan["accounts"].get("paced", {})

    def test_35_percent_boundary(self):
        for used, starts in ((0.3499, True), (0.35, True), (0.3501, False)):
            with self.subTest(used=used):
                work, paced = self.claude_plan((used, RESET_AT_35_PERCENT))
                self.assertEqual(work, [("claude", 1)] if starts else [])
                # After a start at its line, that start takes it past the line: it is paced for the rest of the
                # tick (this tick's starts count against the lines since 2026-12-19).
                self.assertEqual(set(paced), {"1"})

    def test_starts_follow_each_reset(self):
        earlier = RESET_AT_35_PERCENT - timedelta(hours=12)
        later = RESET_AT_35_PERCENT + timedelta(hours=12)
        for first, second, expected in ((earlier, later, 1), (later, earlier, 2)):
            with self.subTest(earlier_account=expected):
                # Utilization and the configured pool stay fixed. Swap only the resets.
                resets = (first, second)
                work, paced = self.claude_plan(*((0.35, reset) for reset in resets))
                self.assertEqual(work, [("claude", expected)])
                paced_account = 3 - expected
                self.assertEqual(set(paced), {str(paced_account)})
                self.assertIn("35% of its week, over its pace line of 28%", paced[str(paced_account)])
                paced_reset = resets[paced_account - 1]
                self.assertIn(f"resets {markers.iso(paced_reset)}", paced[str(paced_account)])

    def test_lab_eligibility(self):
        self.add(1, title="Count the open items once")
        self.add(2, title="Cover the store",
                 body="agent-may-edit: tests/test_store.py\n\n### Size and risk\n\nSmall: about 20 lines. Low risk.")
        self.record_usage(self.gh, (0.36, RESET_AT_35_PERCENT),
                          (0.36, RESET_AT_35_PERCENT + timedelta(hours=12)))
        gpt_until = fx.NOW + timedelta(hours=1)

        # With a wider margin, these same readings leave Claude room to start.
        baseline = self.planner_for(cfg(work_local_when_out=True, writers_account_pace_margin_pct=15))
        baseline.gpt_until = gpt_until
        family, account, waits = baseline.writer_for("app", 1)
        self.assertEqual((family, waits), ("claude", ""))
        self.assertIn(account, (1, 2))
        self.assertEqual(baseline.paced_out, {})
        self.assertFalse(baseline.lab_route_ok("app", 1)[0])
        self.assertEqual(baseline.route_rules[("app", 1)], "lab_unproven")

        p = self.planner_for(cfg(work_local_when_out=True, writers_account_pace_margin_pct=5))
        p.gpt_until = gpt_until

        family, account, waits = p.writer_for("app", 1)
        self.assertEqual((family, account), ("claude", None))
        self.assertIn("no Claude account is free for it", waits)
        self.assertIn("GPT has no room", waits)
        self.assertEqual(set(p.paced_out), {1, 2})
        self.assertEqual(p.route_rules[("app", 1)], "lab_unproven")

        family, account, waits = p.writer_for("app", 2)
        self.assertEqual((family, waits), ("lab", ""))
        self.assertIsNotNone(account)
