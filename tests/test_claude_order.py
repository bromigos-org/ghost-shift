"""The order in which scheduled jobs and coding take the Claude accounts
(docs/schedules.md, "Claude, in order"; policy.yml `schedule_claude`):
coding first, a scheduled job never waits, the load spread. Fixtures only."""

from __future__ import annotations

import dataclasses
import os
import unittest
import unittest.mock
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import planner, policy, quiet, schedcatalog, schedules

import schedule  # scripts/schedule.py
import session_tick  # scripts/session_tick.py

JOB = "---\nname: {name}\nwhen: daily 11:30\ntools: [github-read]\nmodel: frontier\n---\nReport on the repositories in scope, bluntly, with every claim sourced.\n"


def job(name="brief"):
    return schedules.parse(name, JOB.format(name=name.title()))


def cfg():
    return dataclasses.replace(fx.cfg(), schedule_model="local", schedule_local_model="hive", schedule_gateway_model="big-model")


def busy(account, now_used=0.80, earlier=0.60):
    """An account whose coding used 20 points of its week in the last 19 hours:
    at that pace it would pass 90% well before its reset in two days."""
    return [fx.usage(account, earlier, when=fx.ago(hours=20)), fx.usage(account, now_used, when=fx.ago(hours=1))]


def benched():
    """Both accounts benched for everyone: a scheduled run reported a limit on each."""
    return [fx.limit(n, "schedule morning", NOW - timedelta(hours=n)) for n in (1, 2)]



# A policy.yml holding the two blocks these tests read, with the numbers the
# engine's own business uses: the rules on the numbers are the engine's, and
# a business's own values are tested in its tests/test_this_business.py.
POLICY_TEXT = """lead:
  enabled: false
  owner: example-owner
  review_by: "2027-02-27"
schedule_claude:
  ceiling_pct: 90
  run_cost_tenths: 20
  pace_hours: 24
  max_age_hours: 6
  five_hour_ceiling_pct: 90
  five_hour_cost_tenths: 50
schedule_order:
  local_at_once: 2
  at_once: 3
  starts_per_tick: 2
"""

class Order(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def plan(self, jobs, accounts=2, config=None):
        return planner.build_plan(config or cfg(), self.gh, NOW, accounts, jobs)

    def started(self, p):
        return {a["id"]: (a["account"], a.get("fallback")) for a in p["actions"] if a["type"] == "schedule"}

    def test_both_accounts_busy_with_coding_the_job_runs_on_the_gateway_and_says_why(self):
        self.gh.state_issue("Accounts", 1, busy(1) + busy(2))
        p = self.plan([job()])
        (account, fallback), = self.started(p).values()
        self.assertEqual(fallback, "no_room", "it never waits for an account")
        self.assertIn(account, (1, 2), "the ticket job's environment; the broker gives it the gateway's key")
        self.assertIn("pushed coding into a bench", p["schedules"][0]["model_note"])

    def test_one_account_with_room_runs_it_on_claude(self):
        self.gh.state_issue("Accounts", 1, busy(1) + [fx.usage(2, 0.10)])
        self.assertEqual(self.started(self.plan([job()])), {"brief": (2, None)})

    def test_the_load_spreads_over_both_accounts(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.20), fx.usage(2, 0.20)])
        started = self.started(self.plan([job("one"), job("two")]))
        self.assertEqual({fallback for _a, fallback in started.values()}, {None})
        self.assertEqual({account for account, _f in started.values()}, {1, 2}, "two jobs in one tick, one on each")

    def test_coding_goes_first_and_neither_blocks_the_other(self):
        # Both accounts benched: the ghost's run waits for one, and the
        # scheduled job does not take Claude from it; it runs on the gateway now.
        self.gh.state_issue("Accounts", 1, benched())
        self.gh.add_issue("app", 7)
        p = self.plan([job()])
        self.assertEqual([a for a in p["actions"] if a["type"] == "work"], [])
        self.assertEqual(list(self.started(p).values())[0][1], "coding_waits")
        # With room on both, the ghost's run and the scheduled job both start.
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10), fx.usage(2, 0.10)])
        p = self.plan([job()])
        self.assertEqual(len([a for a in p["actions"] if a["type"] == "work"]), 1)
        self.assertEqual(list(self.started(p).values())[0][1], None)

    def test_the_numbers_are_settings_not_caps(self):
        text = POLICY_TEXT
        held = policy.parse(text)
        self.assertEqual(dict(held.schedule_claude), {"ceiling_pct": 90, "run_cost_tenths": 20, "pace_hours": 24, "max_age_hours": 6,
                                                      "five_hour_ceiling_pct": 90, "five_hour_cost_tenths": 50})
        with self.assertRaises(policy.PolicyError):
            policy.parse(text.replace("ceiling_pct: 90", "ceiling_pct: 150"))
        with self.assertRaises(policy.PolicyError):
            policy.parse(text.replace("pace_hours: 24", "pace_hours: 24\n  budget: 3"))
        # A higher ceiling gives the busy accounts' room back to the job.
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.50), fx.usage(2, 0.95)])
        loose = planner.build_plan(cfg(), self.gh, NOW, 2, [job()], ghost_policy={"policy": dataclasses.replace(
            held, schedule_claude=(("ceiling_pct", 100), ("pace_hours", 24), ("run_cost_tenths", 20), ("max_age_hours", 6),
                                   ("five_hour_ceiling_pct", 90), ("five_hour_cost_tenths", 50)))})
        self.assertEqual(self.started(loose), {"brief": (1, None)})

    def test_without_a_gateway_a_claude_job_waits_as_before(self):
        self.gh.state_issue("Accounts", 1, benched())
        p = self.plan([job()], config=dataclasses.replace(cfg(), accounts_source="github-secrets"))
        self.assertEqual(self.started(p), {})


LOCAL = "---\nname: {name}\nwhen: daily 11:30\ntools: [github-read]\nmodel: local\n---\nReport on the repositories in scope, bluntly, with every claim sourced.\n"


def local_job(name):
    return schedules.parse(name, LOCAL.format(name=name.title()))


class Readings(unittest.TestCase):
    """The order sees how old a reading is, and the five-hour window."""

    def setUp(self):
        self.gh = FakeGitHub()

    def plan(self, jobs):
        return planner.build_plan(cfg(), self.gh, NOW, 2, jobs)

    def started(self, p):
        return {a["id"]: (a["account"], a.get("fallback")) for a in p["actions"] if a["type"] == "schedule"}

    def test_an_old_reading_is_no_room_and_the_note_says_so(self):
        # Account 1's 83% was nine hours old on 2026-11-30, and it was at 100%.
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.83, when=fx.ago(hours=9)), fx.usage(2, 0.95, when=fx.ago(hours=1))])
        p = self.plan([job()])
        self.assertEqual(list(self.started(p).values())[0][1], "no_room")
        note = p["schedules"][0]["model_note"]
        self.assertIn("account 1: last reading 9 hours old: treated as no room", note)
        self.assertIn("account 2: 95% of its week", note)

    def test_a_fresh_reading_with_room_runs_on_claude(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.40, when=fx.ago(hours=1)), fx.usage(2, 0.95, when=fx.ago(hours=1))])
        self.assertEqual(self.started(self.plan([job()])), {"brief": (1, None)})

    def test_the_five_hour_window_counts(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.40, when=fx.ago(hours=1)), fx.usage(1, 0.88, window="five_hour", when=fx.ago(hours=1),
                                                                                                resets=NOW + timedelta(hours=2)),
                                            fx.usage(2, 0.95, when=fx.ago(hours=1))])
        p = self.plan([job()])
        self.assertEqual(list(self.started(p).values())[0][1], "no_room")
        self.assertIn("account 1: its five-hour window would be at 93%", p["schedules"][0]["model_note"])
        # The five-hour line is not taken for the week.
        self.assertEqual(p["accounts"]["usage"]["1"]["window"], "seven_day")

    def test_every_window_is_recorded_once(self):
        from agentlib import usage
        info = {"status": "allowed", "unifiedWindows": {"five_hour": {"utilization": 0.3, "resetsAt": int((NOW + timedelta(hours=2)).timestamp())},
                                                 "seven_day": {"utilization": 0.6, "resetsAt": int((NOW + timedelta(days=2)).timestamp())}}}
        windows = usage.every_window(info, NOW)
        self.assertEqual([w["window"] for w in windows], ["seven_day", "five_hour"], "most used first")
        checked = usage.checked_all(windows, NOW)
        self.assertEqual([w["window"] for w in checked], [w["window"] for w in windows])
        # As the run record carries them: what the model's job found, checked once by the trusted job.
        run = {"usage": windows[0], "usage_windows": windows}
        lines = schedule.usage_windows_of(run, NOW)
        self.assertEqual([w["window"] for w in lines], ["seven_day", "five_hour"], "each window once, the binding one first")

    def test_pack_tokens_bounds_the_whole_first_request(self):
        import tempfile
        from agentlib import localmodel
        folder = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, folder)
        for n in range(30):
            with open(os.path.join(folder, f"repo{n}.json"), "w", encoding="utf-8") as handle:
                handle.write("x" * 30_000)
        fit = localmodel.Fit(272_000, 25, 60_000)
        prompt = "Write the weekly recap. " * 400
        self.assertLessEqual(localmodel.first_turn_tokens(prompt, folder, "You write digests.", fit), 60_000 * 1.01)


class OurOwnLoad(unittest.TestCase):
    """docs/schedules.md, "Our own load first in line"."""

    def setUp(self):
        self.gh = FakeGitHub()

    def plan(self, jobs, starts_per_tick=20, fair=0):
        # These tests are about the lab model's order and the lane's pods; the
        # per-tick spread has its own test (test_prompt_fit.Stagger).
        held = policy.load(os.path.join(os.path.dirname(__file__), "..", "policy.yml"))
        loose = dataclasses.replace(held, schedule_order=(("at_once", 3), ("local_at_once", 2), ("starts_per_tick", starts_per_tick), ("fair", fair)))
        return planner.build_plan(cfg(), self.gh, NOW, 2, jobs, ghost_policy={"policy": loose})

    def started(self, p):
        return sorted(a["id"] for a in p["actions"] if a["type"] == "schedule")

    def test_runs_on_the_lab_model_start_one_after_another(self):
        p = self.plan([local_job("one"), local_job("two"), local_job("three")])
        self.assertEqual(self.started(p), ["one", "two"], "at most two at once on the lab's model")
        self.assertIn("call the lab's model (at most 2 at once", {s["id"]: s["why"] for s in p["schedules"]}["three"])

    def tight(self, jobs, runs=(), on=True):
        """While the lab's model is the only gate reviewer with room (`lab_gate_now`)."""
        self.gh.runs = list(runs)
        with unittest.mock.patch.object(planner._Planner, "lab_gate_now", lambda planner_self: on):
            return self.plan(jobs)

    def test_while_the_lab_is_the_only_gate_its_jobs_go_one_at_a_time(self):
        """2026-12-23: the scheduled jobs' key took 1.4 M of the lab's tokens in 20 minutes while reviews timed out."""
        p = self.tight([local_job("one"), local_job("two")])
        self.assertEqual(self.started(p), ["one"])
        self.assertIn("one at a time", {s["id"]: s["why"] for s in p["schedules"]}["two"])
        self.assertEqual(self.started(self.tight([local_job("one"), local_job("two")], on=False)), ["one", "two"], "ends by itself")
        running = [fx.run("schedule one", status="in_progress")]
        self.assertEqual(self.started(self.tight([local_job("one"), local_job("two")], runs=running)), [], "one already runs: the next waits")

    def test_what_is_read_at_a_fixed_hour_is_on_time_all_the_same(self):
        brief = dataclasses.replace(local_job("founders-brief"), category="brief")
        doctor = dataclasses.replace(job("shift-doctor"), kind="doctor")
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10), fx.usage(2, 0.10)])
        p = self.tight([local_job("one"), local_job("two"), brief, doctor])
        self.assertEqual(self.started(p), ["founders-brief", "one", "shift-doctor"], "two waits; the brief and the doctor do not")

    def test_a_claude_job_with_no_claude_room_counts_as_the_labs(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.99), fx.usage(2, 0.99)])
        p = self.tight([job("a"), job("b")])
        self.assertEqual(len(self.started(p)), 1, "both would run through the gateway, which ends at the lab's model")
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10), fx.usage(2, 0.10)])
        self.assertEqual(len(self.started(self.tight([job("a"), job("b")]))), 2, "on Claude: not the lab's")

    def test_a_trial_in_progress_counts(self):
        self.gh.runs = [fx.run("schedule ci-doctor (trial)", status="in_progress")]
        self.assertEqual(self.started(self.plan([local_job("one"), local_job("two")])), ["one"])
        self.gh.runs = [fx.run("schedule ci-doctor (trial)", status="completed")]
        self.assertEqual(self.started(self.plan([local_job("one"), local_job("two")])), ["one", "two"])

    def test_the_lane_keeps_pods_for_the_ghosts_and_the_tick(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10), fx.usage(2, 0.10)])
        p = self.plan([job("a"), job("b"), job("c"), job("d")])
        self.assertEqual(len(self.started(p)), 3, "at most three scheduled runs hold lane pods")
        self.assertIn("lane pods", [s["why"] for s in p["schedules"] if s["id"] not in self.started(p)][0])

    def test_the_shift_doctor_goes_first_whatever_the_list_s_order(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10), fx.usage(2, 0.10)])
        doctor = dataclasses.replace(job("shift-doctor"), kind="doctor")
        p = self.plan([job("a"), job("b"), job("c"), doctor], starts_per_tick=2)
        self.assertEqual(self.started(p), ["a", "shift-doctor"])

    def test_fair_order_takes_the_longest_waiting_first(self):
        """2026-12-14 to 17: a due run started 34 minutes late on average and 483 at worst, and
        the jobs latest in the list waited longest: it went by name (ux-walk 442 on average)."""
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10), fx.usage(2, 0.10)])
        early = schedules.parse("zz-early", JOB.format(name="Early").replace("daily 11:30", "daily 08:00"))
        named_first = schedules.parse("aa-late", JOB.format(name="Late").replace("daily 11:30", "daily 11:55"))
        jobs = [named_first, job("mid"), early]
        self.assertEqual(self.started(self.plan(jobs, starts_per_tick=1)), ["aa-late"], "off: the list's order")
        self.assertEqual(self.started(self.plan(jobs, starts_per_tick=1, fair=1)), ["zz-early"], "on: the one due since 08:00")
        doctor = dataclasses.replace(job("shift-doctor"), kind="doctor")
        self.assertEqual(self.started(self.plan(jobs + [doctor], starts_per_tick=1, fair=1)), ["shift-doctor"], "the doctor still first")

    def test_fair_lab_runs_count_only_against_their_own_limit_and_the_pods(self):
        self.gh.state_issue("Accounts", 1, [fx.usage(1, 0.10), fx.usage(2, 0.10)])
        jobs = [job("a"), local_job("one"), local_job("two"), job("b")]
        self.assertEqual(self.started(self.plan(jobs, starts_per_tick=1)), ["a"])
        on = self.plan(jobs, starts_per_tick=1, fair=1)
        self.assertEqual(self.started(on), ["a", "one", "two"], "one Claude run a tick, the lab's two beside it: three pods")
        self.assertIn("at most 1 a tick", {s["id"]: s["why"] for s in on["schedules"]}["b"], "a Claude run still waits its turn")

    def test_the_numbers_are_settings(self):
        text = POLICY_TEXT
        self.assertEqual(dict(policy.parse(text).schedule_order), {"local_at_once": 2, "at_once": 3, "starts_per_tick": 2, "fair": 0})
        self.assertEqual(dict(policy.parse(text.replace("starts_per_tick: 2", "starts_per_tick: 2\n  fair: 1")).schedule_order)["fair"], 1)
        with self.assertRaises(policy.PolicyError):
            policy.parse(text.replace("local_at_once: 2", "local_at_once: 0"))


class TheRun(unittest.TestCase):
    def test_the_fallback_puts_a_claude_job_on_the_gateway(self):
        with mock.patch.dict(os.environ, {"SCHEDULE_FALLBACK": "no_room"}):
            self.assertEqual(schedule.model_purpose(cfg(), job()), ("gateway", "schedule-local"))
        with mock.patch.dict(os.environ, {"SCHEDULE_FALLBACK": ""}):
            self.assertEqual(schedule.model_purpose(cfg(), job()), ("frontier", "schedule"))
        self.assertEqual(set(schedule.FALLBACKS), set(planner.FALLBACK_WHY))
        self.assertEqual(schedule.FALLBACKS, planner.FALLBACK_WHY)

    def test_which_model_wrote_it_reaches_the_catalog(self):
        self.assertEqual(quiet.read_wrote("x\n" + quiet.wrote_marker("gateway")), "gateway")
        self.assertEqual(quiet.wrote_marker("opus"), "")
        entry = {"last_run_at": "2026-11-30T12:00:00Z", "last_outcome": "success", "last_words": "a new digest", "last_wrote": "claude"}
        self.assertEqual(schedcatalog._last_run(entry)["wrote"], "claude")
        self.assertNotIn("wrote", schedcatalog._last_run(dict(entry, last_wrote=None)))
        self.assertNotIn("wrote", schedcatalog._last_run(dict(entry, last_skipped=True)), "a skip ran no model")

    def test_an_older_store_gets_the_record_without_the_new_keys(self):
        event = {"type": "schedule.changed", "source": {"adapter": "catalog", "key": "schedule/brief/" + "a" * 64},
                 "payload": {"id": "brief", "last_run": {"at": "2026-11-30T12:00:00Z", "result": "filed", "wrote": "claude"}}}
        older = session_tick.older_store_copy(event, "payload.last_run_key_not_allowed:wrote")
        self.assertEqual(older["payload"]["last_run"], {"at": "2026-11-30T12:00:00Z", "result": "filed"})
        self.assertTrue(older["source"]["key"].startswith("schedule/brief/") and older["source"]["key"] != event["source"]["key"])
        self.assertIsNone(session_tick.older_store_copy(event, "anchor_not_valid"))
        usage = {"type": "account.usage", "source": {"adapter": "accounts", "key": "accounts/claude/1/" + "b" * 64},
                 "payload": {"account": "1", "used_pct": 40, "scheduled_pct": 5, "coding_pct": 35}}
        self.assertEqual(session_tick.older_store_copy(usage, "payload_key_not_allowed:coding_pct")["payload"], {"account": "1", "used_pct": 40})


if __name__ == "__main__":
    unittest.main()
