"""Three kinds of trouble as the event bus's own events, written by the tick's
session step (scripts/agentlib/alertevents.py; docs/events.md, "Alerts that
reach the founders"):

  * the GitHub allowance: plan.py leaves what stopped it beside its plan, the
    tick keeps it as a file with no plan, and the store's run sends it once a
    reset window, carrying nothing the tick did not read (`Allowance`);
  * a shift doctor's `block` finding still found after its time, from the
    doctor's state, named by its check (`DoctorFindings`);
  * a lab alarm firing past its severity's time, of this company or the lab
    as a whole, with when the doctor first saw it (`LabAlarms`).

Every event is one the store takes from the relay writer
(sessions/sessions.py `check_event`), and none carries a finding's text, an
alarm's summary or any other free text. No network."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import plan as plan_mod  # noqa: E402
import session_tick  # noqa: E402
from agentlib import alertevents, doctor, pace  # noqa: E402

from test_session_run import Ticks, zipped  # noqa: E402
from test_session_tick import TENANT, relay_writer, store  # noqa: E402

NOW = datetime(2026, 12, 10, 18, 30, tzinfo=timezone.utc)
SECRET = "ghp_" + "x" * 36
CUSTOMER = "jane.doe@example.com"


def iso(at):
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


class Takes(unittest.TestCase):
    def taken(self, events):
        tenant, writer = relay_writer()
        for event in events:
            store.check_event(event, tenant, writer)
        keys = [e["source"]["key"] for e in events]
        self.assertEqual(len(keys), len(set(keys)), "one key, one event")


class Allowance(Takes):
    def test_a_record_needs_its_reset(self):
        self.assertIsNone(alertevents.allowance_record(12, None, "reserve"), "a window with no end is no window")
        self.assertIsNone(alertevents.allowance_record(12, "2026-12-10T19:00:00Z", "other"))
        record = alertevents.allowance_record(12, datetime(2026, 12, 10, 19, 0, tzinfo=timezone.utc), "reserve")
        self.assertEqual(record, {"schema": 1, "remaining": 12, "reset": "2026-12-10T19:00:00Z", "why": "reserve"})
        self.assertIsNone(alertevents.allowance_record(-1, 1_797_000_000, "planning")["remaining"])

    def test_once_a_reset_window(self):
        first = alertevents.allowance_events(TENANT, alertevents.allowance_record(40, "2026-12-10T19:00:00Z", "reserve"), NOW)
        again = alertevents.allowance_events(TENANT, alertevents.allowance_record(0, "2026-12-10T19:00:00Z", "planning"), NOW + timedelta(minutes=9))
        later = alertevents.allowance_events(TENANT, alertevents.allowance_record(0, "2026-12-10T20:00:00Z", "planning"), NOW + timedelta(hours=1))
        self.taken(first + later)
        self.assertEqual(first, again, "the same window, however it was found: the same event, so the store says duplicate")
        self.assertNotEqual(first[0]["source"]["key"], later[0]["source"]["key"])
        acted = first[1]["payload"]
        self.assertEqual((acted["act"], acted["alert"], acted["resets_at"]), ("money", "allowance", "2026-12-10T19:00:00Z"))

    def test_plan_leaves_it_beside_the_plan_when_the_allowance_stops_it(self):
        with tempfile.TemporaryDirectory() as folder:
            out = os.path.join(folder, "plan.json")
            args = SimpleNamespace(out=out, dry_run=False)
            refused = SimpleNamespace(status=403, method="GET", path="/repos/o/r/issues", reset=1_797_000_000)
            with mock.patch.object(plan_mod.runtime, "summary"), mock.patch.object(plan_mod.runtime, "set_output"):
                plan_mod.no_allowance(args, refused)
            self.assertFalse(os.path.exists(out), "no plan")
            self.assertEqual(alertevents.read_allowance(out)["why"], "planning")
            with mock.patch.object(session_tick.runtime, "env", side_effect=lambda name, default="": {"GITHUB_RUN_ID": "77"}.get(name, default)):
                said = session_tick.keep(out, os.path.join(folder, "feed.json"), folder)
            self.assertIn("the GitHub allowance stopped it", said)
            with open(os.path.join(folder, session_tick.INPUT_FILE), encoding="ascii") as handle:
                kept = json.load(handle)
            self.assertEqual((kept["plan"], kept["feed"], kept["planned"], kept["allowance"]["why"]), ({}, None, False, "planning"))

    def test_no_plan_and_no_allowance_is_still_nothing_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(session_tick.NotSent):
                session_tick.keep(os.path.join(folder, "plan.json"), os.path.join(folder, "feed.json"), folder)

    def test_the_pace_says_what_is_left_and_when(self):
        line = {"at": NOW - timedelta(minutes=30), "outcome": "ok", "rest": 10,
                "rate": {"core": {"remaining": 300, "reset": NOW + timedelta(minutes=20)}}}
        got = pace.decide([line], "heartbeat", NOW, 10, 1000)
        self.assertEqual((got.why, got.left, got.reset), ("no_allowance", 300, NOW + timedelta(minutes=20)))


class StoresRun(Ticks):
    """The store's run over a tick the allowance stopped, between two that planned."""

    def unplanned(self, minutes, reset="2026-12-10T19:00:00Z"):
        run = self.tick(minutes, kept=False)
        record = alertevents.allowance_record(0, reset, "planning")
        self.files[run] = zipped({"schema": 1, "run_id": run, "by": "heartbeat", "plan": {}, "feed": None, "allowance": record, "planned": False})
        return run

    def test_it_is_covered_in_order_and_told_once_a_window(self):
        self.tick(30)
        first = self.once()[0]
        stopped = self.unplanned(20)
        again = self.unplanned(15)
        planned = self.tick(5)
        said, keep = [], self.store.append
        self.store.append = lambda e: said.append((e["source"]["adapter"], keep(e)["status"])) or {"status": said[-1][1]}
        covered, _counts = self.once()
        self.assertEqual(sorted(status for adapter, status in said if adapter == "events"), ["appended", "appended", "duplicate", "duplicate"],
                         "the window's second tick sends the same event: a duplicate, never a conflict")
        self.assertEqual(covered, [stopped, again, planned], "each tick in order, the stopped ones too")
        self.assertEqual(self.store.markers()[-3:], [stopped, again, planned])
        told = [e for e in self.store.appended if e["type"] == "event.acted"]
        self.assertEqual(len(told), 1, "one reset window, one notice")
        self.assertEqual(told[0]["payload"]["alert"], "allowance")
        self.assertTrue(first)
        tenant, writer = relay_writer()
        for event in self.store.appended:
            if event["source"]["adapter"] == "events":
                store.check_event(event, tenant, writer)


def finding(check, severity, title="", action="ticket"):
    return doctor.Finding(f"{check}:one", check, severity, title or f"{check} found something", "summary", [], action, "control")


class DoctorFindings(Takes):
    def state(self, found_hours_ago=3, severity="block", **entry):
        then = NOW - timedelta(hours=found_hours_ago)
        state, _changes = doctor.update_state({}, [finding("failed_runners", severity, title=f"runner for {CUSTOMER} key {SECRET}")], then)
        state, _changes = doctor.update_state(state, [finding("failed_runners", severity, title=f"runner for {CUSTOMER} key {SECRET}")], NOW)
        for value in state["findings"].values():
            value.update(entry)
        return state

    def test_the_doctor_keeps_each_findings_level(self):
        state = self.state()
        (entry,) = state["findings"].values()
        self.assertEqual((entry["severity"], entry["first_seen"]), ("block", iso(NOW - timedelta(hours=3))))

    def test_a_block_finding_past_its_time_is_escalated_once(self):
        events = alertevents.doctor_events(TENANT, self.state(ticket="control#41"), NOW)
        self.taken(events)
        received, acted = events
        self.assertEqual((received["type"], received["session"]["anchor"]), ("event.received", "events:shift-doctor"))
        self.assertEqual((acted["payload"]["act"], acted["payload"]["alert"], acted["payload"]["check"], acted["payload"]["after"]),
                         ("escalated", "finding", "failed_runners", 120))
        self.assertEqual(alertevents.doctor_events(TENANT, self.state(), NOW + timedelta(minutes=10)), events,
                         "the same finding and since: the same event from every tick")
        text = json.dumps(events)
        for never in (CUSTOMER, SECRET, "runner for"):
            self.assertNotIn(never, text, "a finding's text never goes")

    def test_what_is_not_sent(self):
        self.assertEqual(alertevents.doctor_events(TENANT, self.state(severity="slow"), NOW), [], "below the alert level")
        self.assertEqual(alertevents.doctor_events(TENANT, self.state(found_hours_ago=1), NOW), [], "not yet past its time")
        self.assertEqual(alertevents.doctor_events(TENANT, self.state(last_seen=iso(NOW - timedelta(hours=1))), NOW), [], "the last run no longer found it")
        self.assertEqual(alertevents.doctor_events(TENANT, self.state(), NOW + timedelta(hours=4)), [], "a stale state says nothing about now")
        self.assertEqual(alertevents.doctor_events(TENANT, self.state(check="Not A Check"), NOW), [])
        self.assertEqual(alertevents.doctor_events(TENANT, None, NOW), [])


def series(*alarms):
    return [{"labels": labels, "value": 1.0} for labels in alarms]


class LabAlarms(Takes):
    def readings(self, *alarms, first_hours_ago=1):
        before = alertevents.lab_alarm_readings(series(*alarms), {}, NOW - timedelta(hours=first_hours_ago))
        return {"lab_alarms": alertevents.lab_alarm_readings(series(*alarms), {"lab_alarms": before}, NOW)}

    def test_since_is_when_the_doctor_first_saw_it(self):
        state = self.readings({"alertname": "BrodecMatrixDown", "severity": "critical", "namespace": "brodec-matrix", "summary": f"down for {CUSTOMER}"})
        (alarm,) = state["lab_alarms"]["alarms"]
        self.assertEqual(alarm, {"alarm": "BrodecMatrixDown", "severity": "critical", "since": iso(NOW - timedelta(hours=1)), "namespace": "brodec-matrix"})
        self.assertNotIn(CUSTOMER, json.dumps(state), "an alarm's summary is never read")
        gone = alertevents.lab_alarm_readings(series(), state, NOW + timedelta(minutes=5))
        self.assertEqual(gone["alarms"], [], "resolved: gone")
        self.assertEqual(alertevents.lab_alarm_readings(None, state, NOW), state["lab_alarms"], "a lab that could not be read keeps the last reading")

    def test_past_its_severitys_time_of_this_company_or_the_lab(self):
        state = self.readings({"alertname": "BrodecMatrixDown", "severity": "critical"},
                              {"alertname": "NorthwindApiDown", "severity": "critical", "company": "northwind"},
                              {"alertname": "DiskFilling", "severity": "warning", "company": TENANT},
                              {"alertname": "Watchdog", "severity": "none"})
        events = alertevents.alarm_events(TENANT, TENANT, state, NOW)
        self.taken(events)
        told = [e["payload"] for e in events if e["type"] == "event.acted"]
        self.assertEqual([(p["alarm"], p["severity"], p["after"]) for p in told], [("BrodecMatrixDown", "critical", 30)],
                         "another company's alarm is its own; a warning waits two hours; the Watchdog is never one")
        later = alertevents.alarm_events(TENANT, TENANT, self.readings({"alertname": "DiskFilling", "severity": "warning", "company": TENANT},
                                                                       first_hours_ago=3), NOW)
        self.assertEqual([e["payload"]["alarm"] for e in later if e["type"] == "event.acted"], ["DiskFilling"])
        self.assertEqual(alertevents.alarm_events(TENANT, TENANT, state, NOW + timedelta(hours=4)), [], "a stale reading says nothing about now")
        self.assertEqual(alertevents.alarm_events(TENANT, TENANT, state, NOW + timedelta(minutes=10)), events, "every tick's copy is the same")

    def test_the_store_run_sends_them_from_the_doctors_state(self):
        state = dict(self.readings({"alertname": "BrodecMatrixDown", "severity": "critical"}),
                     **DoctorFindings.state(DoctorFindings(), ticket=None))
        reader = SimpleNamespace(now=NOW, cfg=SimpleNamespace(business="Acme"), _doctor_state=state, warnings=[])
        events = session_tick.alert_events(reader, TENANT)
        self.assertEqual(sorted({e["session"]["anchor"] for e in events}), ["events:lab-alarms", "events:shift-doctor"])
        self.taken(events)

    def test_the_doctor_keeps_the_reading_in_its_state(self):
        import schedule
        lab = {"results": {"lab_alarms": {"status": "ok", "series": series({"alertname": "BrodecMatrixDown", "severity": "critical"})}}}
        github = {"taken_at": iso(NOW)}
        with mock.patch.object(schedule.doctor_steps, "findings_from", return_value=([], [])):
            _f, _p, state, _c = schedule.doctor_view(github, {"state": {}}, lab)
        self.assertEqual(state["lab_alarms"]["alarms"][0]["alarm"], "BrodecMatrixDown")
        self.assertIn("lab_alarms", doctor.OPTIONAL_LAB_QUERIES)


if __name__ == "__main__":
    unittest.main()
