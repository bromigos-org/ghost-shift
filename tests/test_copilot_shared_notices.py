"""Monthly shared-plan threshold notices through the scheduled doctor."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import schedule
from agentlib import doctor


def lab_reading(company_credits):
    # Normalized /v1/observe data, not an HTTP stand-in. Broker.observe runs
    # the configured queries for each admitted business (broker/broker.py:10744).
    # ObserveDesk.run and shape_series emit status/series and labels/value.
    rows = [
        ("copilot-gpt-6.2-sol", "bromigos-review", company_credits - 100),
        ("copilot-claude-sonnet-5.5", "bromigos-schedules", 100),
        ("copilot-claude-sonnet-5.5", "northwind-schedules", company_credits),
        ("gpt-6.2-sol", "northwind-review", 20000),
    ]
    return {"schema": 1, "results": {"copilot_credits_month": {"status": "ok", "series": [
        {"labels": {"requested_model": route, "api_key_alias": alias}, "value": value}
        for route, alias, value in rows
    ]}}}


class SharedCopilotNotices(unittest.TestCase):
    def view(self, company, repo, month, lab, state=None):
        github = {
            "checks": ["copilot"],
            "control_repo": repo,
            "taken_at": f"{month}-03T12:00:00Z",
            "copilot": {"on": True, "month": month, "plan_credits": 20000, "engine_keys": [f"{company}-"]},
        }
        findings, _, next_state, _ = schedule.doctor_view(github, {"state": state or {}}, lab)
        return findings, next_state

    def test_two_companies_cross_both_thresholds_once_per_month(self):
        for company, repo in (("bromigos", "agents"), ("northwind", "northwind-control")):
            with self.subTest(company=company):
                half = "copilot:2026-12:share50"
                four_fifths = "copilot:2026-12:share80"
                findings, _ = self.view(company, repo, "2026-12", lab_reading(4999))
                self.assertEqual(findings, [], "non-Copilot spend cannot trigger a warning")
                findings, _ = self.view(company, repo, "2026-12", lab_reading(5000))
                self.assertEqual([f.key for f in findings], [half])
                findings, _ = self.view(company, repo, "2026-12", lab_reading(7999))
                self.assertEqual([f.key for f in findings], [half])

                # First successful read can already be at 80%. Both notices
                # must be available to the ordinary ticket planner.
                findings, _ = self.view(company, repo, "2026-12", lab_reading(8000))
                self.assertCountEqual([(f.key, f.repo, f.action) for f in findings],
                                      [(half, repo, "ticket"), (four_fifths, repo, "ticket")])
                self.assertTrue(all("About 16,000 of 20,000" in f.summary for f in findings))
                filed = {half: f"{repo}#1", four_fifths: f"{repo}#2"}
                now = doctor.parse_time("2026-12-03T12:00:00Z")
                state, _ = doctor.update_state({}, findings, now, filed)

                findings, state = self.view(company, repo, "2026-12", None, state)
                self.assertEqual(findings, [])
                findings, state = self.view(company, repo, "2026-12", lab_reading(5000), state)
                self.assertEqual([f.key for f in findings], [half])
                findings, _ = self.view(company, repo, "2026-12", lab_reading(8500), state)
                self.assertCountEqual([f.key for f in findings], [half, four_fifths])
                # plan_doctor suppresses a ticket when both its ref and
                # fingerprint are already recorded for this key.
                self.assertEqual({f.key: (state["findings"][f.key]["ticket"],
                                          state["findings"][f.key]["fingerprint"]) for f in findings},
                                 {f.key: (filed[f.key], f.fingerprint) for f in findings})

                findings, state = self.view(company, repo, "2027-01", lab_reading(8000), state)
                self.assertCountEqual([f.key for f in findings], ["copilot:2027-01:share50", "copilot:2027-01:share80"])
                self.assertTrue(all("ticket" not in row for row in state["findings"].values()))


if __name__ == "__main__":
    unittest.main()
