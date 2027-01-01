"""The pace (agentlib/pace.py; scripts/plan.py; docs/how-it-works.md,
"The pace"): a woken tick yields when GitHub's allowance is behind the
pace, never two full Plans within four minutes, a scheduled tick always
runs unless what is left is under the reserve. A tick that does not run a
full Plan writes no plan, acts on nothing, and says why on its cost line.
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx

import plan as plan_script
from agentlib import ledgerread, markers, pace, plancost, refusedstarts
from agentlib.github import ACTIONS_BOT

NOW = datetime(2026, 12, 2, 0, 40, tzinfo=timezone.utc)


def plancost_time(at):
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def line(minutes_ago, remaining, rest=480, not_modified=0, reset_in=40, outcome="ok", yielded=""):
    """One Plan cost ledger line, as plancost.entries reads it."""
    at = NOW - timedelta(minutes=minutes_ago)
    return {"at": at, "outcome": outcome, "rest": rest, "not_modified": not_modified, "yielded": yielded, "calls": rest,
            "rate": {"core": {"remaining": remaining, "limit": 5650, "reset": NOW + timedelta(minutes=reset_in)}}}


class Decide(unittest.TestCase):
    def test_a_woken_tick_yields_when_the_allowance_is_behind_the_pace(self):
        # 40 minutes to the reset at a 10-minute beat: 4 scheduled Plans, and
        # this one: 5 x 480 = 2,400 and the reserve of 1,000.
        lines = [line(6, 3000)]
        for by in ("work", "review", "bell"):
            got = pace.decide(lines, by, NOW, 10, 1000)
            self.assertEqual((got.go, got.why), (False, "behind_pace"), by)
        got = pace.decide([line(6, 3400)], "work", NOW, 10, 1000)
        self.assertEqual((got.go, got.why), (True, ""))
        # No full Plan for a whole beat: the woken tick is the beat's Plan.
        got = pace.decide([line(10, 3000)], "work", NOW, 10, 1000)
        self.assertEqual((got.go, got.why), (True, ""))
        self.assertIn("the beat's Plan", got.words)

    def test_a_scheduled_tick_runs_unless_under_the_reserve(self):
        for by in ("heartbeat", "", "anything"):
            self.assertTrue(pace.decide([line(10, 1001)], by, NOW, 10, 1000).go, by)
            got = pace.decide([line(10, 999)], by, NOW, 10, 1000)
            self.assertEqual((got.go, got.why), (False, "no_allowance"), by)
        # A woken tick under the reserve: no allowance too.
        self.assertEqual(pace.decide([line(10, 500)], "work", NOW, 10, 1000).why, "no_allowance")

    def test_no_plan_begins_with_less_than_a_plan_costs(self):
        """2026-12-23 16:49 UTC: 1,006 left, a Plan cost about 1,150: it spent 896, ran out and planned nothing."""
        lines = [line(50, 3900, rest=1150), line(34, 2448, rest=1149), line(18, 1006, rest=1268)]
        for by, why in (("heartbeat", "no_allowance"), ("", "no_allowance"), ("work", "no_allowance")):
            got = pace.decide(lines, by, NOW, 10, 1000)
            self.assertEqual((got.go, got.why, got.left), (False, why, 1006), by)
            self.assertIn("under the 1150 a Plan costs and the 0 the runs going still need, until 01:20 UTC; the next full Plan begins with the first tick after that", got.words)
        self.assertTrue(pace.decide([*lines[:2], line(18, 1150, rest=1268)], "", NOW, 10, 1000).go, "enough for one")
        after = [line(50, 3900, rest=1150, reset_in=-1), line(18, 1006, rest=1268, reset_in=-1)]
        self.assertTrue(pace.decide(after, "", NOW, 10, 1000).go, "the allowance came back")
        self.assertIn("under the 1000 kept", pace.decide([line(18, 900, rest=1268)], "", NOW, 10, 1000).words)

    def test_what_the_runs_going_still_need_is_kept_from_a_plan(self):
        """2026-12-23 17:33 UTC: about 1,100 left by GitHub's word, 34 runs going, and the last line still said 4,666."""
        lines = [line(50, 4900, rest=1314), line(16, 4666, rest=1316)]
        live = lambda left: {"remaining": left, "reset": NOW + timedelta(minutes=23)}  # noqa: E731
        for by in ("heartbeat", "work", ""):
            got = pace.decide(lines, by, NOW, 10, 1000, moved=True, need=600, live=live(1100))
            self.assertEqual((got.go, got.why, got.left), (False, "no_allowance", 1100), by)
            self.assertFalse(pace.decide(lines, by, NOW, 10, 1000, moved=True, need=600, live=live(1400)).go, "enough for the Plan, and not for the runs")
            self.assertTrue(pace.decide(lines, by, NOW, 10, 1000, moved=True, need=600, live=live(1920)).go, by)

    def test_after_the_reset_the_put_off_round_begins_at_once_and_only_one(self):
        put_off = [line(12, 2100, rest=1300, reset_in=-1), line(5, 1700, rest=6, reset_in=-1, outcome="no_allowance", yielded="no_allowance"),
                   line(3, 1650, rest=6, reset_in=-1, outcome="yielded", yielded="behind_pace")]
        live = {"remaining": 5700, "reset": NOW + timedelta(minutes=59)}
        self.assertEqual(pace.decide(put_off[:1], "work", NOW, 10, 1000, moved=True, live=live).why, "too_soon", "nothing was put off")
        self.assertTrue(pace.decide(put_off[:2], "work", NOW, 10, 1000, moved=True, live=live).go)
        self.assertTrue(pace.decide([put_off[0], put_off[2]], "heartbeat", NOW, 10, 1000, moved=True, live=live).go)
        begun = [*put_off, line(0.5, 5600, rest=1300, reset_in=59)]
        self.assertEqual(pace.decide(begun, "work", NOW, 10, 1000, moved=True, live=live).why, "too_soon")
        begun = [line(20, 2100, rest=1300, reset_in=-7), line(9, 1700, rest=6, reset_in=-7, outcome="no_allowance", yielded="no_allowance"), line(6, 4300, rest=1300, reset_in=53)]
        self.assertEqual(pace.decide(begun, "work", NOW, 10, 1000, moved=True, live=live).why, "too_soon", "the one round after the reset, then the gap again")

    def test_never_two_full_plans_within_four_minutes(self):
        for by in ("heartbeat", "work", ""):
            got = pace.decide([line(3, 5000)], by, NOW, 10, 1000)
            self.assertEqual((got.go, got.why), (False, "too_soon"), by)
        self.assertTrue(pace.decide([line(5, 5000)], "work", NOW, 10, 1000).go)
        # A tick that yielded, or that ran out, is not a full Plan.
        self.assertTrue(pace.decide([line(10, 5000), line(1, 5000, outcome="yielded", yielded="too_soon")], "work", NOW, 10, 1000).go)
        self.assertTrue(pace.decide([line(10, 5000), line(1, 0, outcome="no_allowance", yielded="no_allowance")], "heartbeat", NOW, 10, 1000).why
                        in ("no_allowance",))

    def test_the_gap_between_full_plans_follows_what_moved(self):
        """2026-12-22: back to back on the tick's own runner the Plans took about 4,500 of the App's 5,750 calls an
        hour. With nothing moved since the last full Plan the next waits QUIET_MINUTES, with work moved MOVED_MINUTES;
        unknown, only the four minutes, as before."""
        lines = [line(12, 5000)]
        for by in ("heartbeat", "work", ""):
            got = pace.decide(lines, by, NOW, 10, 1000, moved=True)
            self.assertEqual((got.go, got.why), (False, "too_soon"), by)
            self.assertIn("work moved", got.words)
        self.assertTrue(pace.decide([line(pace.MOVED_MINUTES, 5000)], "work", NOW, 10, 1000, moved=True).go)
        got = pace.decide([line(pace.MOVED_MINUTES + 2, 5000)], "heartbeat", NOW, 10, 1000, moved=False)
        self.assertEqual((got.go, got.why), (False, "too_soon"))
        self.assertIn("nothing ended", got.words)
        self.assertTrue(pace.decide([line(pace.QUIET_MINUTES, 5000)], "heartbeat", NOW, 10, 1000, moved=False).go)
        self.assertTrue(pace.decide(lines, "work", NOW, 10, 1000).go, "unknown: as before")
        self.assertTrue(pace.decide([], "work", NOW, 10, 1000, moved=False).go, "no full Plan yet")
        # Under the reserve the allowance decides first, whatever moved (Astra on #4845).
        for moved in (True, False):
            self.assertEqual(pace.decide([line(12, 400)], "heartbeat", NOW, 10, 1000, moved=moved).why, "no_allowance", moved)
        # The gap holds with no allowance known and after a reset too (Astra on #4845).
        bare = [{"at": NOW - timedelta(minutes=6), "outcome": "ok", "rest": 400}]
        self.assertEqual(pace.decide(bare, "heartbeat", NOW, 10, 1000, moved=False).why, "too_soon")
        self.assertEqual(pace.decide([line(6, 3000, reset_in=-1)], "heartbeat", NOW, 10, 1000, moved=True).why, "too_soon")
        self.assertTrue(pace.decide([line(16, 3000, reset_in=-1)], "heartbeat", NOW, 10, 1000, moved=True).go)

    def test_after_a_plan_that_missed_a_ledger_the_next_round_plans_once(self):
        """2026-12-27 16:35 PT: a Plan without two ledgers only the store holds read no ready ticket; the round after it yielded."""
        whole = [line(m, 5000, rest=1300) for m in (60, 45, 30)]
        short = lambda minutes: dict(line(minutes, 5000, rest=180), short=True)  # noqa: E731
        for by in ("heartbeat", "work"):
            for moved in (True, False):
                self.assertEqual(pace.decide([*whole, line(6, 5000, rest=1300)], by, NOW, 10, 1000, moved=moved).why, "too_soon", "a whole one: the gap")
                self.assertTrue(pace.decide([*whole, short(6)], by, NOW, 10, 1000, moved=moved).go, (by, moved))
                self.assertEqual(pace.decide([*whole, short(3)], by, NOW, 10, 1000, moved=moved).why, "too_soon", "never within four minutes")
                self.assertEqual(pace.decide([*whole, short(12), short(6)], by, NOW, 10, 1000, moved=moved).why, "too_soon", "two in a row: the store is away for longer")
        # The allowance decides as ever, and by what a whole Plan costs, not by the short one's 180 calls.
        got = pace.decide([*whole, dict(short(6), rate=line(6, 1200)["rate"])], "heartbeat", NOW, 10, 1000, moved=True)
        self.assertEqual((got.go, got.why), (False, "no_allowance"))
        self.assertIn("under the 1300 a Plan costs", got.words)
        self.assertTrue(pace.decide([short(6)], "work", NOW, 10, 1000, moved=True).go, "none but a short one")

    def test_a_plan_that_costs_github_nothing_waits_four_minutes_alone(self):
        """On the lab's forge a Plan asks GitHub for little or nothing: the gap by what moved is GitHub's price, not ours."""
        def plans(*rests, last=6, **more):
            return [line(last + 10 * n, 5000, rest=rest, **more) for n, rest in enumerate(rests)]
        for moved in (True, False):
            for lines, go in ((plans(0, 0, 0), True), (plans(199, 199, 199), True), (plans(200, 200, 200), False), (plans(1400, 1300, 1900), False),
                              (plans(0, 0), False),                              # two known: as before
                              (plans(0, 0, 0, 1400, 1400, 1400, 1400), False),   # just moved: the median says when
                              (plans(0, 1400, 0, 1400, 0), True),
                              (plans(480, 480, 480, not_modified=400), True)):   # the calls GitHub counted
                with self.subTest(moved=moved, rests=[entry["rest"] for entry in lines]):
                    self.assertEqual(pace.decide(lines, "heartbeat", NOW, 10, 1000, moved=moved).go, go)
            self.assertEqual(pace.decide(plans(0, 0, 0, last=3), "heartbeat", NOW, 10, 1000, moved=moved).why, "too_soon", "the four minutes hold")
            low = pace.decide([line(6 + 10 * n, 400, rest=0) for n in range(3)], "heartbeat", NOW, 10, 1000, moved=moved)
            self.assertEqual(low.why, "no_allowance", "under the reserve the allowance decides, however cheap")
        # A line of the forge's says nothing of an allowance.
        bare = [{"at": NOW - timedelta(minutes=6 + 10 * n), "outcome": "ok", "rest": 0} for n in range(3)]
        self.assertTrue(pace.decide(bare, "bell", NOW, 10, 1000, moved=False).go)

    def test_a_reset_after_starts_were_held_plans_at_once(self):
        """2026-12-22: the last Plan read the allowance under the start floor, so every start waited for the reset; once
        it has reset, the next tick plans at once (the four minutes still hold), not a gap later."""
        from agentlib import infrahold
        self.assertEqual(pace.START_FLOOR, infrahold.ALLOWANCE_FLOOR)
        for remaining in (0, 1309, pace.START_FLOOR - 1):
            for moved in (True, False):
                self.assertTrue(pace.decide([line(6, remaining, reset_in=-1)], "heartbeat", NOW, 10, 1000, moved=moved).go, (remaining, moved))
        self.assertEqual(pace.decide([line(2, 0, reset_in=-1)], "heartbeat", NOW, 10, 1000, moved=True).why, "too_soon", "the four minutes hold")
        self.assertEqual(pace.decide([line(6, 0, reset_in=5)], "heartbeat", NOW, 10, 1000, moved=True).why, "no_allowance", "not reset yet")
        self.assertEqual(pace.decide([line(6, pace.START_FLOOR, reset_in=-1)], "heartbeat", NOW, 10, 1000, moved=True).why, "too_soon",
                         "starts weren't held: the gap as before")
        # Since 2026-12-23 also when Act itself refused starts for the allowance, whatever the Plan had read.
        plan = dict(line(6, 2245, reset_in=-1), run=5)
        for run, cause, reset, go in ((5, "allowance", -1, True), (5, "allowance", 5, False), (5, "forge", -1, False), (4, "allowance", -1, False)):
            refused = [{"run": run, "at": NOW, "causes": {cause: 21}, "reset": NOW + timedelta(minutes=reset)}]
            self.assertEqual(pace.decide([plan], "heartbeat", NOW, 10, 1000, moved=True, refused=refused).go, go, (run, cause, reset))
        # Astra on this change: the last full Plan's own reading decides, not a later yielded tick's; and only the start
        # floor, whatever the reserve.
        later_yield = [line(8, 1800, reset_in=-1), line(3, 1300, reset_in=-1, outcome="yielded", yielded="too_soon")]
        self.assertEqual(pace.decide(later_yield, "heartbeat", NOW, 10, 1000, moved=True).why, "too_soon", "the full Plan read 1,800: no hold")
        held_then_yield = [line(8, 1300, reset_in=-1), line(3, 1800, reset_in=-1, outcome="yielded", yielded="too_soon")]
        self.assertTrue(pace.decide(held_then_yield, "heartbeat", NOW, 10, 1000, moved=True).go, "the full Plan read 1,300: held")
        self.assertEqual(pace.decide([line(6, 1800, reset_in=-1)], "heartbeat", NOW, 10, 2000, moved=True).why, "too_soon",
                         "a larger reserve doesn't widen it: 1,800 is above the floor")

    def test_after_the_reset_and_without_lines_it_runs(self):
        self.assertTrue(pace.decide([line(10, 0, reset_in=-1)], "work", NOW, 10, 1000).go)
        self.assertTrue(pace.decide([], "work", NOW, 10, 1000).go)
        self.assertTrue(pace.decide([{"at": NOW - timedelta(minutes=9), "outcome": "ok", "rest": 400}], "work", NOW, 10, 1000).go)

    def test_the_cost_is_the_counted_calls_of_recent_full_plans(self):
        # With answers 304 the counted calls are lower: the same allowance covers more.
        cheap = [line(60 - n, 2000, rest=480, not_modified=300) for n in range(5)] + [line(6, 2000, rest=480, not_modified=300)]
        self.assertTrue(pace.decide(cheap, "work", NOW, 10, 1000).go)
        dear = [line(60 - n, 2000) for n in range(5)] + [line(6, 2000)]
        self.assertFalse(pace.decide(dear, "work", NOW, 10, 1000).go)


def ledger(entries) -> list:
    """Plan cost lines as comments of the ledger, written by the tick."""
    out = []
    for n, (minutes_ago, remaining, outcome) in enumerate(entries):
        at = NOW - timedelta(minutes=minutes_ago)
        cost = plancost.snapshot(outcome, 200.0, 480, 30, 180.0, {}, "", 1000 + n, at)
        cost["rate"] = {"core": {"remaining": remaining, "limit": 5650, "reset": int((NOW + timedelta(minutes=40)).timestamp())}}
        out.append(fx.comment(plancost.ledger_line(cost), user=ACTIONS_BOT, at=at.strftime("%Y-%m-%dT%H:%M:%SZ"), id=1000 + n))
    return out


class PlanStep(unittest.TestCase):
    def setUp(self):
        # What a Plan missed is kept for its process; here a test of another module may have left something in it.
        clean = mock.patch.dict(ledgerread.AWAY, clear=True)
        clean.start()
        self.addCleanup(clean.stop)

    def run_plan(self, by, comments, event="workflow_dispatch", moved=None):
        from test_plan_cost import busy_org
        out = io.StringIO()
        gh = busy_org()
        gh.state_issue("Plan cost", 9, comments, month=f"{NOW:%Y-%m}")
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), \
                mock.patch.dict(os.environ, {"GH_TOKEN": "t", "GITHUB_RUN_ID": "77", "GITHUB_STEP_SUMMARY": os.path.join(folder, "summary"),
                                             "GITHUB_OUTPUT": os.path.join(folder, "output"), "TICK_BY": by, "GITHUB_EVENT_NAME": event,
                                             "GITHUB_ACTOR": ACTIONS_BOT, "GITHUB_TRIGGERING_ACTOR": ACTIONS_BOT}), \
                mock.patch.object(plan_script, "GitHub", lambda token, api=None: gh), \
                mock.patch.object(plan_script.config, "load", lambda path=None: fx.cfg()), \
                mock.patch.object(plan_script.schedules, "load_all", lambda path: []), \
                mock.patch.object(plan_script.ghosts_mod, "load", lambda root: None), \
                mock.patch.object(plan_script.projects, "trial_refusals", lambda *a: []), \
                mock.patch.object(plan_script, "shipped_due", lambda cfg, now: False), \
                mock.patch.object(plan_script, "moved_since", lambda *a: moved), \
                mock.patch.object(plan_script.runtime, "now", lambda: NOW):
            code = plan_script.main(["--out", os.path.join(folder, "plan.json")])
            written = os.path.exists(os.path.join(folder, "plan.json"))
            if written:
                with open(os.path.join(folder, "plan.json"), encoding="utf-8") as handle:
                    self.plan = json.load(handle)
            with open(os.path.join(folder, plan_script.COST_FILE), encoding="utf-8") as handle:
                cost = json.load(handle)
        return code, out.getvalue(), written, cost

    def test_the_tick_after_the_reset_plans_at_once_when_act_refused_starts(self):
        """2026-12-23 11:38Z: 21 starts refused, back at 11:54Z."""
        lines = ledger([(6, 3000, "ok")])
        code, said, written, _cost = self.run_plan("heartbeat", lines, moved=True)
        self.assertFalse(written, said)
        run = plancost.entries(lines, ACTIONS_BOT)[-1]["run"]
        refused = fx.comment(refusedstarts.line(run, NOW - timedelta(minutes=5), {"allowance": 21}, NOW - timedelta(minutes=1)), user=ACTIONS_BOT, id=1999,
                             at=markers.iso(NOW - timedelta(minutes=5)))
        code, said, written, _cost = self.run_plan("heartbeat", [*lines, refused], moved=True)
        self.assertTrue(written, said)
        self.assertEqual(code, 0)
        # What Act's rule goes by: this Plan's own cost, and the hour's earlier ones', GraphQL left out (scripts/act.py `going`).
        self.assertEqual(self.plan["active_runs"]["rounds"], [{"at": markers.iso(NOW - timedelta(minutes=6)), "seconds": 200.0, "calls": 450}])
        self.assertEqual(set(self.plan["cost"]), {"seconds", "calls"})
        self.assertTrue(0 < self.plan["cost"]["calls"] <= _cost["rest"], (self.plan["cost"], _cost["rest"]))

    def test_a_woken_tick_behind_the_pace_yields_and_says_so(self):
        code, said, written, cost = self.run_plan("work", ledger([(6, 2500, "ok")]))
        self.assertEqual((code, written, cost["outcome"], cost.get("yielded")), (0, False, "yielded", "behind_pace"))
        self.assertIn("Yielded: the allowance is behind the pace", said)
        line_ = plancost.ledger_line(cost)
        self.assertIn(" yielded=behind_pace", line_)
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line_}], ACTIONS_BOT)
        self.assertEqual((entry["outcome"], entry["yielded"]), ("yielded", "behind_pace"))
        # What woke it, for the next ticks' moved_since; a heartbeat's line says nothing.
        self.assertIn(" woke=work", line_)
        self.assertEqual(entry["woke"], "work")
        code, said, written, cost = self.run_plan("heartbeat", ledger([(2, 5000, "ok")]))
        self.assertNotIn("woke", cost)
        self.assertLess(cost["calls"], 6, "a handful of calls")

    def test_a_plan_that_missed_a_ledger_says_so_on_its_line(self):
        with mock.patch.object(plan_script.ledgerread, "away_line", return_value="The session store is away: no copy of ledger Unstick."):
            code, said, written, cost = self.run_plan("heartbeat", ledger([(30, 5000, "ok")]))
            self.assertEqual((code, written, cost["outcome"], cost.get("short")), (0, True, "ok", True))
            (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": plancost.ledger_line(cost)}], ACTIONS_BOT)
            self.assertIs(entry["short"], True)
            code, said, written, cost = self.run_plan("work", ledger([(2, 5000, "ok")]))
            self.assertEqual((cost["outcome"], cost.get("short")), ("yielded", None), "a tick that planned nothing isn't a short Plan")
        code, said, written, cost = self.run_plan("heartbeat", ledger([(30, 5000, "ok")]))
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": plancost.ledger_line(cost)}], ACTIONS_BOT)
        self.assertEqual((cost.get("short"), entry["short"]), (None, False))
        self.assertNotIn(" short=", plancost.ledger_line(cost))

    def test_the_heartbeat_runs_with_the_same_numbers(self):
        code, said, written, cost = self.run_plan("heartbeat", ledger([(6, 2500, "ok")]))
        self.assertEqual((code, written, cost["outcome"]), (0, True, "ok"))
        self.assertNotIn("yielded", cost)
        self.assertIn("pace", cost["phases"])

    def test_too_soon_and_no_allowance(self):
        code, said, written, cost = self.run_plan("heartbeat", ledger([(2, 5000, "ok")]))
        self.assertEqual((written, cost["outcome"], cost.get("yielded")), (False, "yielded", "too_soon"))
        code, said, written, cost = self.run_plan("heartbeat", ledger([(9, 400, "ok")]))
        self.assertEqual((code, written, cost["outcome"], cost.get("yielded")), (0, False, "no_allowance", "no_allowance"))

    def test_the_runs_share_is_the_number_act_keeps(self):
        import act
        from agentlib import infrahold
        reset = int((NOW + timedelta(minutes=23)).timestamp())
        ago = lambda minutes: markers.iso(NOW - timedelta(minutes=minutes))  # noqa: E731
        gh = fx.FakeGitHub()
        gh.rate = {"core": {"remaining": 1100, "limit": 5750, "reset": reset}}
        gh.schedule_runs = [{"id": n, "status": "in_progress", "created_at": ago(3 + n), "updated_at": ago(1)} for n in range(34)]
        gh.schedule_runs += [{"id": 100 + n, "status": "completed", "created_at": ago(30), "updated_at": ago(5)} for n in range(10)]
        rounds = [{"at": ago(16), "seconds": 679.0, "calls": 1316}]
        need, live = plan_script.left_and_needed(fx.cfg(), gh, rounds, NOW)
        self.assertEqual(live, {"remaining": 1100, "reset": datetime.fromtimestamp(reset, timezone.utc)})
        moved = sum(3 + n <= 37 + infrahold.PREPARES / 60 for n in range(34)) + 20
        half = infrahold.half_calls(4650, infrahold.rounds_spent([{**rounds[0], "at": (NOW - timedelta(minutes=16)).timestamp()}], reset - 3600), moved)
        self.assertEqual(need, infrahold.kept_calls(23 * 60, [(3 + n) * 60.0 for n in range(34)], half)["runs"])
        self.assertGreater(need, 400)
        self.assertTrue(act.infrahold is infrahold)
        # GitHub says nothing, or its hour is over: as before, by the last line.
        gh.rate = {}
        self.assertEqual(plan_script.left_and_needed(fx.cfg(), gh, rounds, NOW), (0, None))
        gh.rate = {"core": {"remaining": 1100, "limit": 5750, "reset": int(NOW.timestamp()) - 1}}
        self.assertEqual(plan_script.left_and_needed(fx.cfg(), gh, rounds, NOW), (0, None))

    def test_what_moved_is_read_once_from_the_runs_and_the_bell(self):
        from agentlib.github import GitHubError, RateLimited

        class GH:
            def __init__(self, runs, total=None, error=None):
                self.runs, self.total, self.error, self.asked = runs, len(runs) if total is None else total, error, []

            def get(self, path):
                self.asked.append(path)
                if self.error:
                    raise self.error
                return {"total_count": self.total, "workflow_runs": self.runs}
        cfg = fx.cfg()
        last = [line(8, 5000)]
        ended = lambda m: plancost_time(NOW - timedelta(minutes=m))  # noqa: E731
        work = {"path": ".github/workflows/work.yml", "updated_at": ended(2)}
        old = {"path": ".github/workflows/work.yml", "updated_at": ended(30)}
        other = {"path": ".github/workflows/tick.yml", "updated_at": ended(1)}
        gh = GH([work])
        self.assertIs(plan_script.moved_since(cfg, gh, last, "heartbeat"), True)
        self.assertEqual(len(gh.asked), 1, "one read")
        self.assertIn("created=%3E%3D", gh.asked[0], "runs begun up to MOVED_LOOK_BACK before the last Plan")
        self.assertIs(plan_script.moved_since(cfg, GH([old, other]), last, "heartbeat"), False, "a tick's own run is not work")
        self.assertIsNone(plan_script.moved_since(cfg, GH([old], total=150), last, "heartbeat"), "not every run read: not known")
        # A run begun long before the last Plan that ended after it (Astra on #4845: 192 minutes was the longest).
        long_run = {"path": ".github/workflows/work.yml", "created_at": ended(200), "updated_at": ended(1)}
        gh = GH([long_run])
        self.assertIs(plan_script.moved_since(cfg, gh, last, "heartbeat"), True)
        begun = (NOW - timedelta(minutes=8) - plan_script.MOVED_LOOK_BACK).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertIn(begun, gh.asked[0], "asked from six hours before the last Plan")
        self.assertGreaterEqual(plan_script.MOVED_LOOK_BACK, timedelta(minutes=200))
        self.assertIsNone(plan_script.moved_since(cfg, GH([], error=GitHubError(500, "GET", "x", "boom")), last, "heartbeat"), "a failed read")
        with self.assertRaises(RateLimited):
            plan_script.moved_since(cfg, GH([], error=RateLimited(403, "GET", "x", "rate limit exceeded", 0)), last, "heartbeat")
        gh = GH([])
        self.assertIs(plan_script.moved_since(cfg, gh, last, "bell"), True)
        self.assertEqual(gh.asked, [], "the doorbell is a new event: no read")
        # A tick since the last full Plan that the doorbell (or a run, a review) woke and that yielded: moved, no read.
        gh = GH([])
        woken = dict(line(3, 5000, outcome="yielded", yielded="too_soon"), woke="bell")
        self.assertIs(plan_script.moved_since(cfg, gh, last + [woken], "heartbeat"), True)
        self.assertEqual(gh.asked, [])
        # A heartbeat's own yield is not a movement (Astra on #4845): the runs decide.
        quiet = dict(line(3, 5000, outcome="yielded", yielded="too_soon"), woke="")
        self.assertIs(plan_script.moved_since(cfg, GH([old]), last + [quiet], "heartbeat"), False)
        # Only a wake that yielded: a woken Plan that failed or crashed is not one (Astra on #4845); the runs decide.
        crashed = dict(line(3, 5000, outcome="crashed"), woke="work")
        self.assertIs(plan_script.moved_since(cfg, GH([old]), last + [crashed], "heartbeat"), False)
        self.assertIsNone(plan_script.moved_since(cfg, GH([]), [], "heartbeat"), "no full Plan yet")

    def test_the_plan_step_waits_on_what_moved(self):
        # 12 minutes after the last full Plan: quiet waits (20), moved waits (15), unknown runs (as before).
        code, said, written, cost = self.run_plan("heartbeat", ledger([(12, 5000, "ok")]), moved=False)
        self.assertEqual((written, cost.get("yielded")), (False, "too_soon"))
        self.assertIn("nothing ended", said)
        code, said, written, cost = self.run_plan("heartbeat", ledger([(12, 5000, "ok")]), moved=True)
        self.assertEqual((written, cost.get("yielded")), (False, "too_soon"))
        code, said, written, cost = self.run_plan("heartbeat", ledger([(16, 5000, "ok")]), moved=True)
        self.assertTrue(written)
        code, said, written, cost = self.run_plan("heartbeat", ledger([(12, 5000, "ok")]), moved=None)
        self.assertTrue(written)
        # Under the reserve the allowance still decides first.
        code, said, written, cost = self.run_plan("heartbeat", ledger([(21, 400, "ok")]), moved=False)
        self.assertEqual((written, cost.get("yielded")), (False, "no_allowance"))

    def test_a_person_typing_by_work_is_not_a_wake(self):
        """`by` counts only from a dispatch made with a workflow's own token."""
        code, said, written, cost = self.run_plan("work", ledger([(6, 2500, "ok")]), event="workflow_dispatch")
        self.assertFalse(written)   # the tick's own dispatch: a wake
        with mock.patch.object(plan_script.feed, "driver_of", lambda *a: None):
            code, said, written, cost = self.run_plan("work", ledger([(6, 2500, "ok")]))
        self.assertTrue(written)    # a person's: runs as a scheduled one


if __name__ == "__main__":
    unittest.main()
