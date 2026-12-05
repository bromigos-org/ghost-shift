"""The fleet row (docs/sessions.md, "The fleet"), the tick's side: the
planner's `fleet` (the work slots and the runs on each runner set), the
shift doctor keeping each runner pool's size in its state, the tick's
`fleet.tick` reading, and the session store's run sending one per tick and
one not-ok reading for each tick that failed and kept nothing.

The store's side (the `fleet` block of `GET /v1/stats`) is in
sessions/tests/test_stats.py."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timezone
from unittest import mock

import fake_github as fx
import session_tick
from agentlib import doctor, planner, storesources

from test_session_run import Ticks, zipped

NOW = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
SIZES = {"schema": 1, "runner_sizes": {"as_of": "2026-12-02T19:20:00Z", "sets": {"acme-lab": 4, "acme-shell": 2}}}


def plan(gh, cfg=None):
    return planner.build_plan(cfg or fx.cfg(), gh, fx.NOW, 2, ())


class ThePlannerSaysIt(unittest.TestCase):
    def setUp(self):
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("app")

    def test_slots_and_the_runs_on_each_set(self):
        self.gh.add_issue("app", 1)
        self.gh.runs = [fx.run("work other#1 new a1"), fx.run(f"review app#4 {fx.SHA}", status="queued"),
                        fx.run("schedule ci-doctor"), fx.run("work other#2 new a2", status="completed")]
        p = plan(self.gh)
        fleet = p["fleet"]
        self.assertEqual(fleet["slots"], {"in_use": 2, "capacity": 2}, "one run not finished and this tick's start, of max_parallel_work")
        self.assertEqual(fleet["runners"], [{"set": "lane", "label": "acme-lab", "running": 2, "queued": 1}])

    def test_nothing_running_is_a_zero_reading_not_none(self):
        fleet = plan(self.gh)["fleet"]
        self.assertEqual(fleet["slots"], {"in_use": 0, "capacity": 2})
        self.assertEqual(fleet["runners"], [{"set": "lane", "label": "acme-lab", "running": 0, "queued": 0}])

    def test_a_public_repository_puts_its_runs_on_the_public_runner(self):
        self.gh.add_repo("site", public=True)
        self.gh.runs = [fx.run("work site#3 new a1", status="queued")]
        runners = plan(self.gh)["fleet"]["runners"]
        self.assertEqual(runners, [{"set": "lane", "label": "acme-lab", "running": 0, "queued": 0},
                                   {"set": "public", "label": "ubuntu-latest", "running": 0, "queued": 1}])


class TheDoctorKeepsTheSizes(unittest.TestCase):
    def test_each_pool_by_label(self):
        github = {"lanes": [{"label": "acme-lab", "max_runners": 4}, {"label": "acme-shell", "max_runners": 2}, {"label": "ci", "max_runners": 6},
                            {"label": "acme-lab", "max_runners": 9}, {"label": "", "max_runners": 1}, {"label": "odd", "max_runners": True}]}
        self.assertEqual(doctor.runner_sizes(github, NOW), {"as_of": "2026-12-02T20:00:00Z", "sets": {"acme-lab": 4, "acme-shell": 2, "ci": 6}})

    def test_without_the_lab_repository_the_last_runs_sizes_are_kept(self):
        self.assertEqual(doctor.runner_sizes({}, NOW, SIZES), SIZES["runner_sizes"])
        self.assertIsNone(doctor.runner_sizes({"lanes": []}, NOW, {}))


class TheReading(unittest.TestCase):
    PLAN = {"ready_held": {"ready": 6, "started": 1}, "execution": {"ready_started": 1, "slots_in_use": 2},
            "fleet": {"slots": {"in_use": 2, "capacity": 2},
                                                               "runners": [{"set": "lane", "label": "acme-lab", "running": 2, "queued": 1},
                                                                           {"set": "public", "label": "ubuntu-latest", "running": 0, "queued": 0}]}}

    def test_a_tick_whose_act_went_through(self):
        (event,) = storesources.fleet_events("example-co", 4601, "2026-12-02T19:50:00Z", self.PLAN, "success", SIZES)
        self.assertEqual((event["type"], event["session"]["anchor"], event["session"]["kind"], event["source"]),
                         ("fleet.tick", "wakes:engine", "wakes", {"adapter": "wakes", "key": "wakes/tick/4601/fleet"}))
        self.assertEqual(event["payload"], {
            "run_id": 4601, "at": "2026-12-02T19:50:00Z", "ok": True, "act": "success", "started": 1, "ready": 6,
            "slots": {"in_use": 2, "capacity": 2},
            "runners": [{"set": "lane", "label": "acme-lab", "running": 2, "queued": 1, "max": 4, "max_as_of": "2026-12-02T19:20:00Z"},
                        {"set": "public", "label": "ubuntu-latest", "running": 0, "queued": 0}]})

    def test_ok_says_only_what_the_tick_said(self):
        failed = storesources.fleet_events("example-co", 4601, NOW, self.PLAN, "failure", None)[0]["payload"]
        self.assertEqual((failed["ok"], failed["at"]), (False, "2026-12-02T20:00:00Z"))
        self.assertNotIn("max", failed["runners"][0], "no size without the doctor's state")
        self.assertTrue(storesources.fleet_events("example-co", 4601, NOW, self.PLAN, "skipped", None)[0]["payload"]["ok"], "nothing to do")
        older = storesources.fleet_events("example-co", 4601, NOW, self.PLAN, "", None)[0]["payload"]
        self.assertNotIn("ok", older, "a tick kept before the tick said")

    def test_nothing_is_filled_in(self):
        bare = storesources.fleet_events("example-co", 4601, NOW, {"ready_held": {"ready": None, "started": 0}}, "success", SIZES)[0]["payload"]
        self.assertEqual(bare, {"run_id": 4601, "at": "2026-12-02T20:00:00Z", "ok": True, "act": "success", "started": 0})
        odd = {"fleet": {"slots": {"in_use": -1, "capacity": 2}, "runners": [{"set": "shell", "label": "x", "running": 1, "queued": 0},
                                                                            {"set": "lane", "label": "y", "running": None, "queued": 0}]}}
        payload = storesources.fleet_events("example-co", 4601, NOW, odd, "success", None)[0]["payload"]
        self.assertEqual((payload.get("slots"), payload["runners"]), (None, []))
        self.assertEqual(storesources.fleet_events("example-co", 0, NOW, self.PLAN, "success", None), [])

    def test_a_failed_tick_is_not_ok_and_nothing_else(self):
        run = {"id": 4602, "conclusion": "failure", "run_started_at": "2026-12-02T19:40:00Z"}
        (event,) = storesources.failed_tick_events("example-co", run)
        self.assertEqual((event["source"]["key"], event["payload"]), ("wakes/tick/4602/fleet", {"run_id": 4602, "at": "2026-12-02T19:40:00Z", "ok": False}))
        for conclusion in ("success", "cancelled", "skipped", None):
            self.assertEqual(storesources.failed_tick_events("example-co", dict(run, conclusion=conclusion)), [], conclusion)


class TheTickKeepsItsActOutcome(unittest.TestCase):
    def test_the_act_outcome_goes_into_the_kept_file(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            plan_path, feed_path = os.path.join(folder, "plan.json"), os.path.join(folder, "feed.json")
            with open(plan_path, "w", encoding="utf-8") as handle:
                json.dump({"fleet": {"slots": {"in_use": 0, "capacity": 2}, "runners": []}, "ready_held": {"ready": 0, "started": 0}, "actions": []}, handle)
            for value, kept in (("failure", "failure"), ("skipped", "skipped"), ("odd", None), ("", None)):
                env = {"GITHUB_RUN_ID": "77", "ACT_OUTCOME": value}
                with mock.patch.object(session_tick.runtime, "env", side_effect=lambda name, default="": env.get(name, default)):
                    session_tick.keep(plan_path, feed_path, folder)
                with open(os.path.join(folder, session_tick.INPUT_FILE), encoding="ascii") as handle:
                    document = json.load(handle)
                self.assertEqual(document.get("act"), kept, value)
                self.assertIn("fleet", document["plan"])
                self.assertNotIn("actions", document["plan"])


class TheRunSendsOnePerTick(Ticks):
    def setUp(self):
        super().setUp()
        self.plan = dict(self.plan, ready_held={"ready": 3, "started": 1},
                         execution={"ready_started": 1, "slots_in_use": 1},
                         fleet={"slots": {"in_use": 1, "capacity": 2}, "runners": [{"set": "lane", "label": "acme-lab", "running": 1, "queued": 0}]})

    def fleet(self) -> dict:
        return {e["payload"]["run_id"]: e["payload"] for e in self.store.appended if e["type"] == "fleet.tick"}

    def test_each_tick_and_each_failed_one_before_it(self):
        self.tick(40)
        self.once()
        failed = self.tick(30, kept=False)
        self.ticks[-1]["conclusion"] = "failure"
        cancelled = self.tick(25, kept=False)
        self.ticks[-1]["conclusion"] = "cancelled"
        good = self.tick(20)
        self.files[good] = zipped({"schema": 1, "run_id": good, "by": "heartbeat", "plan": self.plan, "feed": dict(self.feed), "act": "failure"})
        self.assertEqual(self.once()[0], [good])
        found = self.fleet()
        self.assertEqual(found[failed], {"run_id": failed, "at": self.ticks[1]["run_started_at"], "ok": False})
        self.assertNotIn(cancelled, found, "a cancelled tick did not fail")
        self.assertEqual((found[good]["ok"], found[good]["act"], found[good]["ready"], found[good]["started"], found[good]["slots"]),
                         (False, "failure", 3, 1, {"in_use": 1, "capacity": 2}))
        self.assertEqual(found[good]["runners"], [{"set": "lane", "label": "acme-lab", "running": 1, "queued": 0}])
        # Sent again by a later run: each key once.
        before = len(self.store.appended)
        self.once()
        self.assertEqual(len([e for e in self.store.appended[before:] if e["type"] == "fleet.tick"]), 0)


if __name__ == "__main__":
    unittest.main()
