"""A clean run removes a finding without confirming its recovery."""

import unittest
from datetime import timedelta

from test_doctor_health import BOTH, PUSH_ONLY, TAKEN, repo_files
from agentlib import doctor


class UnconfirmedRecovery(unittest.TestCase):
    def setUp(self):
        path = ".github/workflows/ci.yml"
        snapshot = {"org": "acme", "checks": ["ci_gap"]}
        failing = repo_files("engine", (path, PUSH_ONLY))
        findings, problems = doctor.run_checks({**snapshot, "workflow_files": [failing]}, None)
        self.assertEqual(problems, [])
        self.assertEqual([finding.key for finding in findings], ["ci_gap:engine"])
        previous, _ = doctor.update_state({}, findings, TAKEN, ticketed={"ci_gap:engine": "acme/engine#7"})

        # The real workflow reader rejects a gap when CI also runs on pull
        # requests (scripts/agentlib/doctor.py, ci_gaps).
        self.assertIsNone(doctor.ci_gaps(BOTH, "main"))
        clean = repo_files("engine")
        snapshot["workflow_files"] = [clean]
        self.findings, problems = doctor.run_checks(snapshot, None)
        self.assertEqual((self.findings, problems), ([], []))
        later = TAKEN + timedelta(hours=1)
        state, self.changes = doctor.update_state(previous, self.findings, later)
        ran = doctor.checks_that_ran(snapshot, None, problems)
        doctor.track_clearing(previous, state, self.findings, ran, later)
        self.assertEqual(state["clearing"]["ci_gap:engine"]["passes"], 1)
        self.assertEqual(doctor.due_to_close(state), [])

    def test_receipt_labels_the_last_finding_unconfirmed_after_one_clean_run(self):
        receipt = doctor.render_receipt(self.findings, "observe", {}, [], self.changes)
        self.assertIn("Recovery unconfirmed: `ci_gap:engine`.", receipt)
        self.assertIn("no longer detected 1", receipt)

    def test_session_report_labels_the_finding_unconfirmed_after_one_clean_run(self):
        text, _ = doctor.render_report(self.changes, self.findings, "observe")
        self.assertIn("Recovery unconfirmed: `ci_gap:engine`.", text)
        self.assertIn("Open: 0.", text)
