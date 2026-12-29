"""The plans beside the Claude accounts, the tick's side: the
ChatGPT plan's rest and the Copilot plan's month as the store's
`account.usage` readings, and the shift doctor keeping the Copilot month in
its state from the lab's count."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
import session_tick
from agentlib import doctor, storesources

NOW = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
FEED = {"generated_at": "2026-12-02T20:00:00Z", "accounts": []}
STATE = {"schema": 1, "plans": {"copilot": {"used": 6230, "limit": 20000, "month": "2026-12", "as_of": "2026-12-02T18:00:00Z"}}}


class TheReadings(unittest.TestCase):
    def test_the_chatgpt_plan_rests_until_its_limit_lifts(self):
        (gpt,) = storesources.plan_events("example-co", FEED, {"accounts": {"gpt_until": "2026-12-02T21:00:00Z"}}, None)
        self.assertEqual(gpt["session"]["anchor"], "accounts:codex")
        self.assertEqual(gpt["payload"], {"engine": "codex", "account": "plan", "label": "ChatGPT plan", "state": "resting",
                                          "until": "2026-12-02T21:00:00Z", "as_of": "2026-12-02T20:00:00Z"})
        (free,) = storesources.plan_events("example-co", FEED, {"accounts": {}}, None)
        self.assertEqual((free["payload"]["state"], "until" in free["payload"]), ("available", False))

    def test_the_chatgpt_plans_used_share_as_a_claude_accounts(self):
        """The plan's reading (the gate's headers) reaches the store: used_pct
        was always null, so the plan had no reading of its own there."""
        plan = {"accounts": {"gpt_usage": {"seven_day": {"utilization": 0.01, "resets_at": "2026-12-09T00:14:01Z", "as_of": "2026-12-02T19:30:00Z"},
                                           "five_hour": {"utilization": 0.2, "resets_at": "2026-12-02T23:00:00Z", "as_of": "2026-12-02T19:30:00Z"}}}}
        (gpt,) = storesources.plan_events("example-co", FEED, plan, None)
        self.assertEqual(gpt["payload"], {"engine": "codex", "account": "plan", "label": "ChatGPT plan", "state": "available", "used_pct": 1,
                                          "window": "seven_day", "resets_at": "2026-12-09T00:14:01Z", "as_of": "2026-12-02T19:30:00Z",
                                          "five_hour_pct": 20, "five_hour_resets_at": "2026-12-02T23:00:00Z", "five_hour_as_of": "2026-12-02T19:30:00Z"})
        later = dict(FEED, generated_at="2026-12-02T20:10:00Z")
        self.assertEqual(storesources.plan_events("example-co", later, plan, None)[0]["source"]["key"], gpt["source"]["key"],
                         "the same reading is the same key on the next tick")

    def test_a_plan_out_of_its_week_rests_until_the_week_resets(self):
        plan = {"accounts": {"gpt_until": "2026-12-02T20:15:00Z",
                             "gpt_usage": {"seven_day": {"utilization": 1.0, "resets_at": "2026-12-03T00:13:50Z", "as_of": "2026-12-02T19:00:00Z"}}}}
        (gpt,) = storesources.plan_events("example-co", FEED, plan, None)
        self.assertEqual((gpt["payload"]["state"], gpt["payload"]["until"], gpt["payload"]["used_pct"]), ("resting", "2026-12-03T00:13:50Z", 100))

    def test_the_same_reading_is_the_same_key_every_tick(self):
        later = dict(FEED, generated_at="2026-12-02T20:10:00Z")
        one = storesources.plan_events("example-co", FEED, {}, STATE)
        two = storesources.plan_events("example-co", later, {}, STATE)
        self.assertEqual([e["source"]["key"] for e in one], [e["source"]["key"] for e in two], "no usage share: the time is not the reading")

    def test_the_copilot_month_from_the_doctors_state(self):
        _gpt, copilot = storesources.plan_events("example-co", FEED, {}, STATE)
        self.assertEqual(copilot["session"]["anchor"], "accounts:copilot")
        self.assertTrue(copilot["source"]["key"].startswith("accounts/copilot/plan/"))
        self.assertEqual(copilot["payload"], {"engine": "copilot", "account": "plan", "label": "Copilot plan", "state": "available", "used": 6230,
                                              "limit": 20000, "resets_at": "2027-01-01T00:00:00Z", "as_of": "2026-12-02T18:00:00Z"})
        december = storesources.plan_events("example-co", FEED, {}, {"plans": {"copilot": dict(STATE["plans"]["copilot"], month="2026-11")}})
        self.assertEqual(december[1]["payload"]["resets_at"], "2026-12-01T00:00:00Z")

    def test_odd_state_sends_no_copilot_reading(self):
        for bad in (None, {}, {"plans": "x"}, {"plans": {"copilot": {"used": -1, "limit": 20000, "month": "2026-12", "as_of": "x"}}},
                    {"plans": {"copilot": {"used": 5, "limit": 0, "month": "2026-12", "as_of": "x"}}},
                    {"plans": {"copilot": {"used": 5, "limit": 10, "month": "2026-13", "as_of": "x"}}}):
            self.assertEqual(len(storesources.plan_events("example-co", FEED, {}, bad)), 1, bad)
        self.assertEqual(storesources.plan_events("example-co", None, {}, STATE), [])


class TheDoctorKeepsTheMonth(unittest.TestCase):
    def lab(self, *values):
        return {"results": {"copilot_credits_month": {"status": "ok", "series": [
            {"labels": {"requested_model": model, "api_key_alias": "engine-a"}, "value": value} for model, value in values]}}}

    def test_every_copilot_route_summed_against_the_allowance(self):
        github = {"copilot": {"month": "2026-12", "plan_credits": 20000}}
        found = doctor.plan_readings(github, self.lab(("copilot-gpt-5.2", 4000.4), ("copilot-claude-sonnet-4.6", 2229.8), ("hive", 999)), NOW)
        self.assertEqual(found, {"copilot": {"used": 6230, "limit": 20000, "month": "2026-12", "as_of": "2026-12-02T20:00:00Z"}})

    def test_without_the_lab_the_last_runs_reading_is_kept(self):
        github = {"copilot": {"month": "2026-12", "plan_credits": 20000}}
        self.assertEqual(doctor.plan_readings(github, None, NOW, STATE), STATE["plans"])
        self.assertIsNone(doctor.plan_readings(github, None, NOW, {}))
        self.assertIsNone(doctor.plan_readings({}, self.lab(("copilot-x", 1)), NOW), "no allowance: nothing to measure against")


class TheTickReadsTheStateOnce(unittest.TestCase):
    def test_once_a_tick(self):
        reader = mock.Mock(spec=["gh", "cfg", "warnings"])
        reader.warnings = []
        body = doctor.STATE_START + '{"schema": 1, "plans": {}}' + doctor.STATE_END
        with mock.patch.object(session_tick.runtime, "titled_issue", return_value={"body": body}) as titled:
            self.assertEqual(session_tick.doctor_state(reader), {"schema": 1, "plans": {}})
            self.assertEqual(session_tick.doctor_state(reader), {"schema": 1, "plans": {}})
        self.assertEqual(titled.call_count, 1)


if __name__ == "__main__":
    unittest.main()
