"""A scheduled run without its own App's token takes its snapshot on the
fleet's App only while more than half of that App's hour is left
(scripts/schedule.py `fleet_room`; docs/schedules.md, "The scheduled jobs'
own budget"). 2026-12-23: a broker restart at 11:34 PT lost every ticket,
seven runs read their snapshots (385 to 1,734 calls each) on the fleet's
App, and two planning rounds found no allowance (11:42 and 11:45 PT).

    python3 -m unittest tests/test_schedule_fleet_room.py
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

import fake_github  # noqa: F401 - puts scripts/ on the path
import schedule as schedule_script


class Raw:
    def __init__(self, remaining, limit=5750, reset=1767000000):
        self.core = None if remaining is None else {"remaining": remaining, "limit": limit, "reset": reset}
        self.asked = []

    def rate_allowance(self, ask=True):
        return {"core": dict(self.core)} if self.core else {}

    def org_repos(self, org):
        self.asked.append(org)
        raise AssertionError("the snapshot began")


def job(name, category="", hourly=True, days=frozenset(range(7)), times=()):
    """A job every hour unless told otherwise: the kind the rule can hold back (a slot gone is back within the hour)."""
    return type("S", (), {"id": name, "kind": "doctor" if name.endswith("doctor") else "digest", "category": category, "hourly": hourly,
                          "month_day": None, "days": days, "times": times})()


class FleetRoom(unittest.TestCase):
    def test_more_than_half_left_runs(self):
        self.assertEqual(schedule_script.fleet_room(Raw(2876), job("model-costs")), "")

    def test_half_or_less_stops_with_the_numbers(self):
        said = schedule_script.fleet_room(Raw(2875), job("model-costs"))
        self.assertIn("the fleet's App has 2875 of its 5750 calls left this hour", said)
        self.assertIn("resets", said)

    def test_the_shift_doctor_always_runs(self):
        self.assertEqual(schedule_script.fleet_room(Raw(3), job("shift-doctor")), "")

    def test_a_brief_always_runs(self):
        """The founders' brief, Mission Control, a call's agenda: read by people at a fixed hour."""
        self.assertEqual(schedule_script.fleet_room(Raw(3), job("founders-brief", category="brief")), "")

    def test_a_job_whose_next_slot_is_hours_away_always_runs(self):
        from datetime import time as clock
        daily = job("model-costs", hourly=False, times=(clock(9, 40),))
        self.assertEqual(schedule_script.fleet_room(Raw(3), daily), "", "a daily job: its next slot is tomorrow")
        every_two = job("ci-doctor-public", hourly=False, times=tuple(clock(h, 5) for h in range(0, 24, 2)))
        self.assertNotEqual(schedule_script.fleet_room(Raw(3), every_two), "", "every two hours: the next slot does it")
        every_four = job("ui-review", hourly=False, times=tuple(clock(h, 5) for h in range(0, 24, 4)))
        self.assertEqual(schedule_script.fleet_room(Raw(3), every_four), "", "more than three hours apart")

    def test_no_reading_is_room_as_before(self):
        self.assertEqual(schedule_script.fleet_room(Raw(None), job("design-pick")), "")


class Prepare(unittest.TestCase):
    def run_prepare(self, raw, name, fleet="1"):
        out = tempfile.NamedTemporaryFile("w+", delete=False)
        out.close()
        self.addCleanup(os.unlink, out.name)
        env = {"ON_FLEET_APP": fleet, "GITHUB_OUTPUT": out.name}
        with mock.patch.dict(os.environ, env), mock.patch.object(schedule_script, "setup", lambda: (type("C", (), {"org": "example-org"})(), job(name), None)), \
                mock.patch.object(schedule_script.runtime, "require_actor", lambda cfg: None), \
                mock.patch.object(schedule_script.runtime, "github_from_env", lambda name: raw), \
                mock.patch.object(schedule_script.homes, "by_pass", lambda gh, cfg: gh), \
                mock.patch.object(schedule_script, "print") as said:
            try:
                code = schedule_script.prepare()
            except AssertionError as began:
                code = str(began)
        with open(out.name, encoding="utf-8") as handle:
            return code, handle.read(), [str(c.args[0]) for c in said.call_args_list if c.args]

    def test_on_the_fleets_token_at_half_it_takes_no_snapshot(self):
        raw = Raw(1200)
        code, outputs, lines = self.run_prepare(raw, "stale-triage")
        self.assertEqual(code, 0)
        self.assertIn("skipped=allowance", outputs, "the run's later jobs, the model's included, do not run")
        self.assertEqual(raw.asked, [], "not one call of the snapshot")
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("::warning::Not this slot: this run has no token of the scheduled jobs' own App"), lines[0])

    def test_with_room_or_its_own_token_or_the_doctor_it_goes_on(self):
        for raw, name, fleet in ((Raw(4000), "stale-triage", "1"), (Raw(100), "stale-triage", ""), (Raw(100), "shift-doctor", "1")):
            with self.subTest(name=name, fleet=fleet):
                code, outputs, _lines = self.run_prepare(raw, name, fleet)
                self.assertEqual(code, "the snapshot began")
                self.assertNotIn("skipped=", outputs)


if __name__ == "__main__":
    unittest.main()


class OnlyWithItsOwnApp(unittest.TestCase):
    """The rule holds only for a company that has the scheduled jobs' App and whose ticket or token went missing: for one
    without that App it would be a new brake on every job, not a fallback."""

    def test_the_prepare_step_asks_for_the_ledgers_jobs_own_app(self):
        import yaml
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, ".github", "workflows", "schedule.yml"), encoding="utf-8") as handle:
            jobs = yaml.safe_load(handle)["jobs"]
        self.assertEqual(jobs["ledgers"]["outputs"]["own_app"], "${{ steps.ghticket.outputs.own_app }}")
        env = next(s["env"] for s in jobs["prepare"]["steps"] if str(s.get("run", "")).strip() == "python3 scripts/schedule.py prepare")
        self.assertTrue(env["ON_FLEET_APP"].startswith("${{ needs.ledgers.outputs.own_app == '1' && "), env["ON_FLEET_APP"])

    def ticket(self, status, answer):
        import schedule_github
        out = tempfile.NamedTemporaryFile("w+", delete=False)
        out.close()
        self.addCleanup(os.unlink, out.name)
        with mock.patch.dict(os.environ, {"AGENT_BROKER_URL": "http://broker.invalid", "GITHUB_OUTPUT": out.name}), \
                mock.patch.object(schedule_github.brokerclient, "post", lambda *a, **k: (status, answer)), \
                mock.patch.object(schedule_github.brokerclient, "mask", lambda value: None), \
                mock.patch.object(schedule_github.sealed, "put", lambda name, value: None), \
                mock.patch.object(schedule_github.sealed, "announce", lambda **k: None):
            self.assertEqual(schedule_github.ticket(), 0)
        with open(out.name, encoding="utf-8") as handle:
            return handle.read()

    def test_own_app_only_with_a_ticket(self):
        self.assertIn("own_app=1", self.ticket(200, {"ticket": "t" * 43, "uses": 6}))
        self.assertNotIn("own_app", self.ticket(404, {"error": "no_app"}), "no App of its own: the fleet's App as before, no brake")
        self.assertNotIn("own_app", self.ticket(503, {"error": "unavailable"}), "not known: no brake")
