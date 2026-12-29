"""The weekly overdue-rule report (scripts/rule_renewal_report.py).

The stored entries are the shift doctor's own: the state is built by
agentlib/doctor.py's `update_state` and saved with its `render_issue`, as the
`Shift doctor` issue holds it, so the report reads the real shape.
"""

import contextlib
import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from agentlib import doctor  # noqa: E402
import rule_renewal_report  # noqa: E402


ADDED = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
OLD, LATE, TODAY = "test_old_rule", "test_late_rule", "test_due_today_rule"
# The doctor's own checks registered after renewal tracking began: the doctor
# gives each an entry on its first snapshot (agentlib/doctor.py check_renewals).
REAL_TRACKED = [name for name, _ in doctor.CHECKS if name not in doctor.LEGACY_CHECKS]


def firing(name):
    def check(github, lab):
        return [doctor.Finding(f"{name}:{repo}", name, "slow", "Check fired", "A problem", [], "none", repo, {})
                for repo in github["affected"].get(name, [])]
    return check


def save(previous, when, names, affected):
    with patch.object(doctor, "CHECKS", (*doctor.CHECKS, *((name, firing(name)) for name in names))):
        findings, problems = doctor.run_checks({"checks": list(names), "affected": affected}, None)
        if problems:
            raise AssertionError(problems)
        state, _ = doctor.update_state(previous, findings, when)
        return doctor.render_issue(state, findings, "observe", "", [])


def issue_body():
    """OLD from 15 Jan (renew by 14 Feb) fires twice; TODAY from 30 Jan
    (renew by 1 Mar) fires once; LATE from 10 Feb (renew by 12 Mar) fires once."""
    body = save({}, ADDED, [OLD], {})
    body = save(doctor.read_state(body), ADDED + timedelta(days=1), [OLD], {OLD: ["one"]})
    body = save(doctor.read_state(body), ADDED + timedelta(days=2), [OLD], {})
    body = save(doctor.read_state(body), ADDED + timedelta(days=3), [OLD], {OLD: ["one", "two"]})
    body = save(doctor.read_state(body), ADDED + timedelta(days=15), [OLD, TODAY], {TODAY: ["one"]})
    body = save(doctor.read_state(body), ADDED + timedelta(days=26), [OLD, TODAY, LATE], {LATE: ["one"]})
    return body


class RuleRenewalReportTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.body = issue_body()
        self.path = os.path.join(self.dir.name, "shift-doctor.md")
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(self.body)

    def run_report(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rule_renewal_report.main(["--issue", self.path, *args])
        return code, out.getvalue(), err.getvalue()

    def test_weekly_report_lists_only_overdue_rules_with_fire_counts(self):
        code, out, _ = self.run_report("--date", "2026-03-01", "--json")
        self.assertEqual(code, 0)
        # The whole report, not a filtered part of it. Besides the three test
        # rules, the state holds the doctor's own tracked checks, registered on
        # the first snapshot (15 Jan) and never fired here. Due 14 Feb, they are
        # overdue with OLD; TODAY (due 1 Mar) and LATE (due 12 Mar) are not.
        jan = {"added_on": "2026-01-15", "renew_by": "2026-02-14", "days_overdue": 15}
        expected = sorted([{"check": name, "fire_count": 0, **jan} for name in REAL_TRACKED] + [{"check": OLD, "fire_count": 2, **jan}],
                          key=lambda row: row["check"])
        self.assertEqual(json.loads(out), {"date": "2026-03-01", "overdue": expected, "unreadable": []})

        code, words, _ = self.run_report("--date", "2026-03-01")
        self.assertEqual(code, 0)
        self.assertIn(f"`{OLD}`", words)
        self.assertIn("fired 2 times", words)
        self.assertNotIn(TODAY, words)
        self.assertNotIn(LATE, words)

        # The stored entries are left as they were: the saved file is byte for byte the same.
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), self.body)

    def test_reading_the_state_does_not_change_its_entries(self):
        state = doctor.read_state(self.body)
        before = copy.deepcopy(state)
        report = rule_renewal_report.overdue(state, date(2026, 3, 13))
        self.assertEqual(state, before)
        report["overdue"][0]["fire_count"] = 99  # the report's rows are copies, not the stored entries
        self.assertEqual(state, before)

    def test_a_later_week_lists_the_newer_rules_too(self):
        code, out, _ = self.run_report("--date", "2026-03-13", "--json")
        self.assertEqual(code, 0)
        rows = [(row["check"], row["fire_count"]) for row in json.loads(out)["overdue"]]
        self.assertEqual(rows, sorted([(name, 0) for name in REAL_TRACKED] + [(OLD, 2)]) + [(TODAY, 1), (LATE, 1)])

    def test_before_any_deadline_says_none_are_overdue(self):
        code, out, _ = self.run_report("--date", "2026-01-20")
        self.assertEqual(code, 0)
        self.assertIn("No rule is past its renewal date", out)

    def test_gh_issue_view_json_is_read_too(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump({"body": self.body}, handle)
        code, out, _ = self.run_report("--date", "2026-03-01", "--json")
        self.assertEqual(code, 0)
        self.assertIn(OLD, [row["check"] for row in json.loads(out)["overdue"]])

    def test_unreadable_state_is_an_error_not_an_empty_report(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("An issue with no state block.")
        code, out, err = self.run_report("--date", "2026-03-01")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no readable", err)

    def test_a_bad_date_is_refused(self):
        code, out, err = self.run_report("--date", "1 March")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--date", err)

    def test_a_damaged_entry_is_named_not_dropped(self):
        state = doctor.read_state(self.body)
        state["check_renewals"]["test_broken_rule"] = {"added_on": "2026-01-01", "renew_by": "soon", "fire_count": "many"}
        body = doctor.render_issue(state, [], "observe", "", [])
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(body)
        code, out, _ = self.run_report("--date", "2026-03-01", "--json")
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["unreadable"], ["test_broken_rule"])
        self.assertNotIn("test_broken_rule", [row["check"] for row in report["overdue"]])

    def write_state(self, state):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(doctor.render_issue(state, [], "observe", "", []))

    def test_a_missing_renewal_map_is_an_error_not_an_empty_report(self):
        state = doctor.read_state(self.body)
        del state["check_renewals"]
        self.write_state(state)
        code, out, err = self.run_report("--date", "2026-03-01")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("check_renewals", err)

    def test_a_malformed_renewal_map_is_an_error_not_an_empty_report(self):
        for bad in (["test_old_rule"], "test_old_rule", 3, None):
            with self.subTest(bad=bad):
                state = doctor.read_state(self.body)
                state["check_renewals"] = bad
                self.write_state(state)
                code, out, err = self.run_report("--date", "2026-03-01", "--json")
                self.assertEqual((code, out), (2, ""))
                self.assertIn("check_renewals", err)

    def test_an_empty_renewal_map_reports_none_overdue(self):
        state = doctor.read_state(self.body)
        state["check_renewals"] = {}
        self.write_state(state)
        code, out, _ = self.run_report("--date", "2026-03-01", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"date": "2026-03-01", "overdue": [], "unreadable": []})

    def test_every_entry_unreadable_is_not_reported_as_none_overdue(self):
        state = doctor.read_state(self.body)
        state["check_renewals"] = {"test_broken_rule": {"added_on": "2026-01-01", "renew_by": "soon", "fire_count": "many"},
                                   "test_other_broken_rule": "not an entry"}
        self.write_state(state)
        code, out, _ = self.run_report("--date", "2026-03-01")
        self.assertEqual(code, 0)
        self.assertNotIn("No rule is past its renewal date", out)
        self.assertIn("incomplete", out)
        self.assertIn("`test_broken_rule`", out)
        self.assertIn("`test_other_broken_rule`", out)

    def test_an_overdue_list_with_an_unreadable_entry_says_it_is_incomplete(self):
        state = doctor.read_state(self.body)
        state["check_renewals"]["test_broken_rule"] = {"added_on": "2026-01-01", "renew_by": "soon", "fire_count": "many"}
        self.write_state(state)
        code, out, _ = self.run_report("--date", "2026-03-01")
        self.assertEqual(code, 0)
        self.assertIn(f"`{OLD}`", out)
        self.assertIn("incomplete", out)
        self.assertIn("`test_broken_rule`", out)

    def test_a_readable_empty_result_is_not_called_incomplete(self):
        code, out, _ = self.run_report("--date", "2026-01-20")
        self.assertEqual(code, 0)
        self.assertNotIn("incomplete", out)

    def test_an_empty_date_is_refused_not_read_as_today(self):
        code, out, err = self.run_report("--date", "")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--date", err)

    def test_runs_as_a_command(self):
        done = subprocess.run([sys.executable, str(SCRIPTS / "rule_renewal_report.py"), "--issue", self.path, "--date", "2026-03-01"],
                              capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(OLD, done.stdout)


if __name__ == "__main__":
    unittest.main()
