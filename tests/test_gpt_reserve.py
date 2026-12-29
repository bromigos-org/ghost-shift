"""The last part of the ChatGPT plan's week is kept for the review's gate and
the Lead (planner `gpt_reserve`, business.yml `writers.gpt_reserve_pct`).

The week to 2026-12-26T21:59Z, as the plan's own readings in the Accounts
ledger had it: 85% at 12-22 11:39Z (the writers' cap), 97% at 16:00Z, 98% at
16:15Z, refused from 21:21Z. Over the seven days to then the gateway counted
2,334M tokens on the plan, 36M of them the review's gate's and 67M the
Lead's (4.4%). The tests replay those readings.

    python3 -m unittest tests/test_gpt_reserve.py
"""

from __future__ import annotations

import dataclasses
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx
from agentlib import planner

UTC = timezone.utc
RESETS = datetime(2026, 12, 26, 21, 59, 35, tzinfo=UTC)
# The plan's readings of 12-22 from noon, (time, share of its week), as written in the Accounts ledger.
READINGS = [("12:01", 0.89), ("12:21", 0.90), ("13:13", 0.90), ("14:20", 0.90), ("15:12", 0.91), ("15:30", 0.93), ("15:36", 0.94),
            ("15:43", 0.95), ("15:51", 0.96), ("15:56", 0.96), ("16:00", 0.97), ("16:15", 0.98)]
# Every GPT start after 16:00Z (the Runs ledger): all fix rounds of attempts already on GPT.
STARTS_AFTER = ["2026-12-22T21:06"] * 3 + ["2026-12-22T22:06"] * 3 + ["2026-12-22T23:53"] * 2 + ["2026-12-23T01:19"] * 2 + ["2026-12-23T02:54"] * 3
# Tokens on the plan over the seven days to 12-22 16:00Z, by the gateway's metrics.
PLAN_WEEK, GATE_WEEK, LEAD_WEEK = 2_334e6, 36e6, 67e6


def at(text: str) -> datetime:
    return datetime.fromisoformat((text if "T" in text else f"2026-12-22T{text}") + ":00+00:00")


def bare(now: datetime, used: float, written: datetime | None = None, pct: int = 5):
    p = planner._Planner.__new__(planner._Planner)
    p.cfg = dataclasses.replace(fx.cfg(), work_gpt_model="gpt-test", writers_gpt_reserve_pct=pct)
    p.now, p.account_count = now, 4
    p.limited, p.usage, p.usage_five, p.actions = {}, {}, {}, []
    p.running_on, p.reading_now, p.paced_out, p.account_reasons, p.ghost_policy = {}, set(), {}, {}, {}
    p.gpt_usage = {"seven_day": {"window": "seven_day", "utilization": used, "resets_at": RESETS, "written": written or now}}
    p.run_lines, p.in_flight, p.shared_in = [], [], None
    return p


class ThisWeek(unittest.TestCase):
    def test_the_reserve_would_have_begun_at_16_00z_at_97_percent(self):
        begun = next(((when, used) for when, used in READINGS if bare(at(when), used).gpt_reserve()), None)
        self.assertEqual(begun, ("16:00", 0.97))
        said = bare(at("16:00"), 0.97).gpt_reserve()
        self.assertIn("keeps the last 3.0% of its week for the review's gate and the Lead", said)
        self.assertEqual(bare(at("15:43"), 0.95).gpt_reserve(), "", "95%: 5% left, more than the 3.0% kept then")

    def test_the_13_gpt_starts_after_it_would_have_gone_elsewhere_fix_rounds_too(self):
        last = at("16:15")
        moved = [when for when in STARTS_AFTER if bare(at(when), 0.98, written=last).gpt_ready(fix=True)]
        self.assertEqual(len(moved), 13)
        self.assertEqual(bare(at(STARTS_AFTER[0]), 0.98, written=last, pct=0).gpt_ready(fix=True), "", "without a reserve each of them started")

    def test_what_is_kept_covers_the_gate_and_the_lead_until_the_reset(self):
        """At 16:00Z the reserve kept 3.0% of the week (5% for the 102 hours of
        168 left). The gate and the Lead took 4.4% of the plan's tokens over the
        seven days before; for the 102 hours to the reset that is 2.7%."""
        onset = at("16:00")
        left = (RESETS - onset) / timedelta(days=7)
        kept = 1.0 - 0.97
        need = (GATE_WEEK + LEAD_WEEK) / PLAN_WEEK * left
        self.assertAlmostEqual(kept, 0.03, places=6)
        self.assertLess(need, kept)
        self.assertAlmostEqual(round(need, 3), 0.027)

    def test_it_shrinks_towards_the_reset_and_is_gone_after_it(self):
        self.assertAlmostEqual(float(bare(RESETS - timedelta(days=7), 0.999).gpt_reserve().split("last ")[1].split("%")[0]), 5.0)
        self.assertIn("last 0.4%", bare(RESETS - timedelta(hours=12), 0.999).gpt_reserve())
        self.assertEqual(bare(RESETS + timedelta(minutes=1), 0.999).gpt_reserve(), "", "a reading of a week that has reset keeps nothing")

    def test_runs_the_reading_does_not_count_yet_count(self):
        p = bare(at("16:00"), 0.96, written=at("15:00"))
        self.assertEqual(p.gpt_reserve(), "", "4% left, 3.0% kept")
        with mock.patch.object(planner._Planner, "unreported", lambda self, family, account=None: 5 if family == "gpt" else 0):
            self.assertNotEqual(p.gpt_reserve(), "", "five GPT runs since the reading, at a quarter point each")

    def test_off_with_no_reserve_or_no_reading(self):
        self.assertEqual(bare(at("16:15"), 0.999, pct=0).gpt_reserve(), "")
        p = bare(at("16:15"), 0.999)
        p.gpt_usage = {}
        self.assertEqual(p.gpt_reserve(), "")


class WhoWrites(unittest.TestCase):
    """Through the planner's own writer choice (`writer_for`), the fake GitHub's Accounts ledger."""

    def setUp(self):
        from test_writer_lanes import Base, cfg
        self.base, self.cfg = Base("setUp"), cfg
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)

    def planner(self, used, claude_used=0.10, weights={"claude": 0, "gpt": 100}, pct=5):
        now = fx.NOW
        resets = now + timedelta(hours=60)
        self.base.gh.state_issue("Accounts", 1, [fx.usage(1, claude_used, resets=now + timedelta(days=3)), fx.usage(2, claude_used, resets=now + timedelta(days=3)),
                                                 fx.usage(0, used, resets=resets)])
        self.base.add(1, title="Count the open items once")      # no lane: the shared draw, all of it GPT's here (`weights`)
        # The writers' week cap and pace line out of the way (at 85% they stop a new attempt before any reserve): the reserve alone.
        p = self.base.planner_for(self.cfg(writers_gpt_reserve_pct=pct, writers_account_week_pct=100, writers_account_pace_margin_pct=100, **({"writers_weights": weights} if weights else {})), accounts=2)
        return p

    def test_a_gpt_ticket_in_the_reserve_writes_on_claude_with_room(self):
        p = self.planner(0.99)
        self.assertIn("keeps the last", p.gpt_ready())
        family, account, waits = p.writer_for("app", 1)
        self.assertEqual((family, waits), ("claude", ""))
        self.assertIsNotNone(account)
        self.base.gh.items["app"].clear()
        self.assertEqual(self.planner(0.99, pct=0).writer_for("app", 1)[0], "gpt", "without the reserve GPT writes it")

    def test_a_fix_round_on_gpt_goes_to_claude_and_waits_named_with_no_room(self):
        p = self.planner(0.99)
        self.assertEqual(p.writer_for("app", 1, keep="gpt", fix=True)[0], "claude")
        p = self.planner(0.99, claude_used=1.0)
        family, account, waits = p.writer_for("app", 1, keep="gpt", fix=True)
        self.assertIsNone(account)
        self.assertIn("keeps the last", waits, "it waits, and the round's list says why by name")

    def test_outside_the_reserve_gpt_writes_as_before(self):
        p = self.planner(0.50)
        self.assertEqual(p.gpt_ready(), "")


class ScheduledRuns(unittest.TestCase):
    def test_the_fallback_input_carries_the_flag(self):
        reserve, ahead, calm = bare(at("16:15"), 0.98), bare(at("12:01"), 0.89), bare(RESETS - timedelta(days=6), 0.05)
        self.assertEqual(reserve.fallback_input("no_room"), {"fallback": "no_room+plan_reserve"})
        self.assertEqual(reserve.fallback_input(""), {"fallback": "plan_reserve"})
        self.assertEqual(ahead.fallback_input(""), {"fallback": "plan_ahead"}, "89% is past the writers' 85% cap: ahead, not yet the reserve")
        self.assertEqual(calm.fallback_input("no_room"), {"fallback": "no_room"})
        self.assertEqual(calm.fallback_input(""), {})


class TheJob(unittest.TestCase):
    """scripts/schedule.py: the flag read, and the plan's model giving way."""

    def setUp(self):
        import schedule as schedule_script
        self.s = schedule_script

    def cfg(self, **changes):
        values = {"schedule_gateway_model": "gpt-plan", "schedule_local_model": "hive", "schedule_context_tokens": 262_144,
                  "schedule_gateway_context_tokens": 272_000, "schedule_gateway_fallback_models": ("copilot-claude-sonnet-5.5",)}
        return dataclasses.replace(fx.cfg(), **{**values, **changes})

    def job(self, model):
        return type("S", (), {"id": "a-job", "model": model})()

    def run_with(self, fallback, cfg, model):
        with mock.patch.dict(os.environ, {"SCHEDULE_FALLBACK": fallback}), \
                mock.patch.object(self.s.schedules, "model_of", lambda schedule, cfg: schedule.model), \
                mock.patch.object(self.s.copilot, "usable", lambda cfg, models: list(models)), \
                mock.patch.object(self.s.geminiapi, "usable", lambda cfg, models: list(models)):
            return self.s.fallback_code(), self.s.plan_flag(), self.s.spare_plan(cfg, self.job(model))

    def test_parts_of_the_input(self):
        code, flag, _ = self.run_with("no_room+plan_reserve", self.cfg(), "frontier")
        self.assertEqual((code, flag), ("no_room", "plan_reserve"))
        code, flag, _ = self.run_with("plan_ahead", self.cfg(), "local")
        self.assertEqual((code, flag), ("", "plan_ahead"))
        for bad in ("no_room+coding_waits", "plan_ahead+plan_reserve", "plan_soon"):
            with mock.patch.dict(os.environ, {"SCHEDULE_FALLBACK": bad}), self.assertRaises(SystemExit, msg=bad):
                self.s.fallback_code()

    def test_in_the_reserve_every_job_gives_way_a_pinned_one_too(self):
        for model in ("gateway", "frontier", "local"):
            _code, _flag, (cfg, said) = self.run_with("plan_reserve", self.cfg(), model)
            self.assertEqual(cfg.schedule_gateway_model, "copilot-claude-sonnet-5.5", model)
            self.assertIn("gpt-plan gives way to copilot-claude-sonnet-5.5", said)
            self.assertEqual(self.s.fit_for(cfg, cfg.schedule_gateway_model).context, self.s.FALLBACK_CONTEXT_TOKENS, "the fallback's own window")

    def test_ahead_of_pace_a_pinned_job_keeps_the_plan(self):
        _code, _flag, (cfg, said) = self.run_with("plan_ahead", self.cfg(), "gateway")
        self.assertEqual((cfg.schedule_gateway_model, said), ("gpt-plan", ""), "the job's own `model: gateway`: the owner's pick")
        _code, _flag, (cfg, _said) = self.run_with("no_room+plan_ahead", self.cfg(), "frontier")
        self.assertEqual(cfg.schedule_gateway_model, "copilot-claude-sonnet-5.5", "a Claude job without room goes past the plan")

    def test_with_no_fallback_usable_the_lab_s_own_model(self):
        _code, _flag, (cfg, said) = self.run_with("plan_reserve", self.cfg(schedule_gateway_fallback_models=()), "gateway")
        self.assertEqual((cfg.schedule_gateway_model, cfg.schedule_gateway_context_tokens), ("hive", 262_144))
        self.assertIn("gives way to hive", said)

    def test_no_flag_no_change(self):
        cfg = self.cfg()
        _code, _flag, (same, said) = self.run_with("no_room", cfg, "frontier")
        self.assertIs(same, cfg)
        self.assertEqual(said, "")


if __name__ == "__main__":
    unittest.main()


class EachRequestNamesItsJob(unittest.TestCase):
    def test_the_gateway_user_is_the_job(self):
        import tempfile
        from agentlib import localmodel
        seen = []

        def post(url, key, body, timeout, opener=None):
            seen.append(body["user"])
            return {"choices": [{"message": {"role": "assistant", "content": "The digest."}, "finish_reason": "stop"}], "usage": {}}
        with tempfile.TemporaryDirectory() as data, mock.patch.object(localmodel, "_post", post):
            localmodel.run("Write it.", data, gateway_url="http://gateway.invalid", key="k", model="hive", system_prompt="s", web=False,
                           search_url="", max_turns=2, timeout=60, end_user="schedule:shift-doctor")
            localmodel.run("Write it.", data, gateway_url="http://gateway.invalid", key="k", model="hive", system_prompt="s", web=False,
                           search_url="", max_turns=2, timeout=60)
        self.assertEqual(seen[0], "schedule:shift-doctor")
        self.assertEqual(seen[-1], "lab-job", "any other caller as before")
