import dataclasses
import unittest
from datetime import timedelta

import fake_github as fx
from agentlib import planner
from test_claude_order import job


class ReviewUsage(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = dataclasses.replace(fx.cfg(), work_gpt_model="gpt-6.2-sol")
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7)
        self.run = fx.register(6000101, "review.yml", f"review app#12 {fx.SHA}")

    def test_exhausted_review_windows_route_new_work_to_gpt(self) -> None:
        for window in ("seven_day", "five_hour"):
            with self.subTest(window=window):
                self.gh.state_issue("Accounts", 1, [fx.usage(1, 1.0, window=window, run=self.run)])

                result = planner.build_plan(self.cfg, self.gh, fx.NOW, 1)

                self.assertEqual([(a["family"], a["account"]) for a in result["actions"] if a["type"] == "work"], [("gpt", 1)])

    def test_review_reading_stays_on_its_account_and_counts_as_coding(self) -> None:
        self.gh.state_issue("Accounts", 1, [fx.usage(2, 1.0, run=self.run, when=fx.ago(hours=1))])

        result = planner.build_plan(self.cfg, self.gh, fx.NOW, 2)

        self.assertEqual([(a["family"], a["account"]) for a in result["actions"] if a["type"] == "work"], [("claude", 1)])
        self.assertEqual(result["accounts"]["usage"], {"2": {
            "window": "seven_day", "utilization": 1.0, "resets_at": fx.markers.iso(fx.NOW + timedelta(days=2)),
            "as_of": fx.ago(hours=1), "scheduled": 0.0, "coding": 1.0,
        }})

    def test_review_usage_requires_the_review_workflow_identity_and_lifetime(self) -> None:
        cases = (
            {"workflow": "tick.yml"},
            {"workflow": "work.yml"},
            {"workflow": "schedule.yml"},
            {"title": "schedule morning"},
            {"title": "work app#7 new a1"},
            {"title": "review app#12 not-a-sha"},
            {"branch": "untrusted"},
            {"event": "pull_request"},
            {"created": fx.ago(minutes=5)},
            {"updated": fx.ago(hours=2)},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                spec = {"workflow": "review.yml", "title": f"review app#12 {fx.SHA}", **overrides}
                run = fx.register(6000102, **spec)
                self.gh.state_issue("Accounts", 1, [fx.usage(1, 1.0, run=run)])

                result = planner.build_plan(self.cfg, self.gh, fx.NOW, 1)

                self.assertEqual(result["accounts"]["usage"], {})
                self.assertEqual([a["family"] for a in result["actions"] if a["type"] == "work"], ["claude"])

    def test_review_usage_rejects_untrusted_author_account_window_and_time(self) -> None:
        for case in ("author", "account-zero", "account-unconfigured", "window", "reset", "future-reset", "missing-time"):
            with self.subTest(case=case):
                line = fx.usage(1, 1.0, run=self.run)
                match case:
                    case "author":
                        line["user"]["login"] = "mallory"
                    case "account-zero":
                        line = fx.usage(0, 1.0, run=self.run)
                    case "account-unconfigured":
                        line = fx.usage(2, 1.0, run=self.run)
                    case "window":
                        line["body"] = line["body"].replace("seven_day", "unknown")
                    case "reset":
                        line = fx.usage(1, 1.0, run=self.run, resets=fx.NOW)
                    case "future-reset":
                        line = fx.usage(1, 1.0, run=self.run, resets=fx.NOW + timedelta(days=9))
                    case "missing-time":
                        line.pop("created_at")
                self.gh.state_issue("Accounts", 1, [line])

                result = planner.build_plan(self.cfg, self.gh, fx.NOW, 1)

                self.assertEqual(result["accounts"]["usage"], {})
                self.assertEqual([a["family"] for a in result["actions"] if a["type"] == "work"], ["claude"])

    def test_review_utilization_without_gpt_waits_for_capacity(self) -> None:
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 1.0, run=self.run)])

        result = planner.build_plan(fx.cfg(), self.gh, fx.NOW, 1)

        self.assertEqual([a for a in result["actions"] if a["type"] == "work"], [])
        self.assertEqual([(w["repo"], w["number"]) for w in result["waiting"]], [("app", 7)])


class ZeroClaudeSchedule(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = dataclasses.replace(fx.cfg(), schedule_gateway_model="gpt-6.2-sol")

    def test_frontier_uses_broker_gateway_ticket_with_zero_accounts(self) -> None:
        for schedules_on_claude in (True, False):
            with self.subTest(schedules_on_claude=schedules_on_claude):
                cfg = dataclasses.replace(self.cfg, writers_schedules_on_claude=schedules_on_claude)

                result = planner.build_plan(cfg, fx.FakeGitHub(), fx.NOW, 0, [job()])

                self.assertEqual([(a["id"], a["account"], a.get("fallback")) for a in result["actions"] if a["type"] == "schedule"],
                                 [("brief", 1, "no_room")])
                self.assertEqual(result["accounts"]["count"], 0)

    def test_zero_accounts_wait_without_a_broker_gateway(self) -> None:
        for cfg in (dataclasses.replace(self.cfg, schedule_gateway_model=""),
                    dataclasses.replace(self.cfg, accounts_source="github-secrets")):
            with self.subTest(source=cfg.accounts_source, model=cfg.schedule_gateway_model):
                result = planner.build_plan(cfg, fx.FakeGitHub(), fx.NOW, 0, [job()])

                self.assertEqual([a for a in result["actions"] if a["type"] == "schedule"], [])
                self.assertIn("AGENT_ACCOUNT_COUNT", result["schedules"][0]["why"])
