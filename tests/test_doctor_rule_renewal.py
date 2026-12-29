"""Renewal metadata round-trips through the doctor's saved issue."""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agentlib import doctor


ADDED = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
NAME = "test_renewal"


def new_check(github, lab):
    return [
        doctor.Finding(f"{NAME}:{repo}", NAME, "slow", "Check fired", "A problem", [], "none", repo, {})
        for repo in github["affected"]
    ]


def save(previous, when, affected):
    findings, problems = doctor.run_checks({"checks": [NAME], "affected": affected}, None)
    if problems:
        raise AssertionError(problems)
    state, _ = doctor.update_state(previous, findings, when)
    return doctor.read_state(doctor.render_issue(state, findings, "observe", "", []))


class DoctorRuleRenewalTest(unittest.TestCase):
    def test_new_check_survives_two_firings_and_reloads(self):
        with patch.object(doctor, "CHECKS", (*doctor.CHECKS, (NAME, new_check))):
            state = save({}, ADDED, [])
            self.assertEqual(state.get("check_renewals", {}).get(NAME, {}).get("fire_count"), 0)
            state = save(state, ADDED + timedelta(days=1), ["one", "two"])
            state = save(state, ADDED + timedelta(days=2), [])
            state = save(state, ADDED + timedelta(days=3), ["one"])
            state = save(state, ADDED + timedelta(days=3), ["one"])
        entry = state["check_renewals"][NAME]
        self.assertEqual((entry["added_on"], entry["renew_by"], entry["fire_count"]), ("2026-01-15", "2026-02-14", 2))

    def test_legacy_check_keeps_its_old_shape(self):
        legacy = doctor.Finding("legacy", "stuck", "slow", "Existing finding", "A problem", [], "none", "app", {})
        state, _ = doctor.update_state({}, [legacy], ADDED)
        state, _ = doctor.update_state(state, [legacy], ADDED + timedelta(days=1))
        for name in ("stuck", "plan_pace", "desk_service"):
            self.assertNotIn(name, state.get("check_renewals", {}))
        self.assertFalse({"added_on", "renew_by", "fire_count"} & state["findings"]["legacy"].keys())
