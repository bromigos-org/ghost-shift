"""The shift doctor's `decision_records` check: the linter's
problems and the records whose cited code changed after they were written,
each set one ticket on VECTOR's lane."""

from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
import doctor as doctor_steps
from agentlib import config, doctor, schedules

NOW = datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc)
RECORD = """# 20261120-000000 — Parsers never raise

Status: accepted (the owner, 2026-11-20)
Cites: src/parser.py:1-2, src/gone.py

Said so.
"""


class TheCheck(unittest.TestCase):
    def test_it_is_registered_for_the_control_repository(self):
        self.assertIn(("decision_records", doctor.check_decision_records), doctor.CHECKS)
        self.assertIn("decision_records", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("decision_records", schedules.DOCTOR_CHECKS)

    def test_one_ticket_for_the_lint_and_one_for_the_stale_records(self):
        data = {"control_repo": "control", "decision_records": {
            "problems": ["20261120-000000: cites src/gone.py, which is not in the repository"],
            "stale": [{"id": "20261120-000000", "path": "src/parser.py", "record": "2026-11-20", "changed": "2026-12-01"}]}}
        lint, stale = doctor.check_decision_records(data)
        self.assertEqual((lint.action, lint.repo, lint.lane, lint.ticket_title), ("ticket", "control", "lead", "Decision records: 1 lint problem(s)"))
        self.assertIn("- 20261120-000000: cites src/gone.py", lint.evidence[0])
        self.assertEqual(stale.ticket_title, "Decision records: 1 cite code changed since")
        self.assertEqual(stale.evidence, ["- 20261120-000000: src/parser.py changed 2026-12-01, the record is of 2026-11-20"])
        self.assertIn("## Done when", stale.ticket_body)
        self.assertNotEqual(lint.facts, stale.facts)
        self.assertEqual(doctor.check_decision_records({"control_repo": "control", "decision_records": {"problems": [], "stale": []}}), [])
        self.assertEqual(doctor.check_decision_records({}), [])


class TheCollector(unittest.TestCase):
    def test_it_lints_the_checkout_and_asks_github_when_each_cited_path_changed(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "docs", "decisions"))
            os.makedirs(os.path.join(root, "src"))
            with open(os.path.join(root, "docs", "decisions", "20261120-000000-parsers.md"), "w", encoding="utf-8") as handle:
                handle.write(RECORD)
            with open(os.path.join(root, "src", "parser.py"), "w", encoding="utf-8") as handle:
                handle.write("a\nb\n")
            gh = mock.Mock()
            asked = []

            def request(method, path, params):
                asked.append(params["path"])
                return [{"commit": {"committer": {"date": "2026-12-01T10:00:00Z" if params["path"] == "src/parser.py" else "2026-11-01T10:00:00Z"}}}]
            gh.request.side_effect = request
            collector = doctor_steps.Collector(gh, "acme", [], NOW, control_repo="control")
            with mock.patch.object(config, "repo_root", lambda: root):
                found = collector.decision_records()
        self.assertEqual(found["problems"], ["20261120-000000: cites src/gone.py, which is not in the repository"])
        self.assertEqual(found["stale"], [{"id": "20261120-000000", "path": "src/parser.py", "record": "2026-11-20", "changed": "2026-12-01"}])
        self.assertEqual(sorted(asked), ["src/gone.py", "src/parser.py"], "each cited path once")

    def test_no_records_no_data(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.object(config, "repo_root", lambda: root):
            self.assertEqual(doctor_steps.Collector(mock.Mock(), "acme", [], NOW, control_repo="control").decision_records(), {})


if __name__ == "__main__":
    unittest.main()
