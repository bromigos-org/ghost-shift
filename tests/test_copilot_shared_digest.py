"""The shared Copilot plan in the shift doctor's digest: the
plan's month through the gateway and each company's part, and a notice in
each company, once a month, when the companies disagree on the plan's size."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fake_github as fx
import schedule
from agentlib import config, doctor

COMPANIES = (("bromigos", "agents", "northwind"), ("northwind", "northwind-control", "bromigos"))


def lab_reading():
    rows = [
        ("copilot-gpt-6.2-sol", "bromigos-review", 3000),
        ("copilot-claude-sonnet-5.5", "bromigos-schedules", 1000),
        ("copilot-claude-sonnet-5.5", "northwind-schedules", 5000),
        ("copilot-gemini-4-neon", "builders", 500),
        ("gpt-6.2-sol", "northwind-review", 20000),  # not the Copilot plan's
    ]
    return {"schema": 1, "results": {"copilot_credits_month": {"status": "ok", "series": [
        {"labels": {"requested_model": route, "api_key_alias": alias}, "value": value} for route, alias, value in rows]}}}


def github_view(company, repo, peer, month, ours=20000, theirs=20000):
    return {"checks": ["copilot"], "control_repo": repo, "taken_at": f"{month}-03T12:00:00Z",
            "copilot": {"on": True, "month": month, "plan_credits": ours, "engine_keys": [f"{company}-"], "business": company,
                        "shared_with": {peer: theirs}}}


class SharedPlanDigest(unittest.TestCase):
    def test_the_digest_shows_the_plans_total_and_each_companys_part(self):
        for company, repo, peer in COMPANIES:
            with self.subTest(company=company):
                findings, _problems, state, changes = schedule.doctor_view(github_view(company, repo, peer, "2026-12"), {"state": {}}, lab_reading())
                self.assertEqual(state["plans"]["copilot"]["used"], 9500, "every copilot- route, every key; the ChatGPT plan's left out")
                self.assertEqual(state["plans"]["copilot"]["parts"], {company: 4000 if company == "bromigos" else 5000,
                                                                      peer: 5000 if company == "bromigos" else 4000, "other": 500})
                receipt = doctor.render_receipt(findings, "observe", {}, [], changes, None, state["plans"])
                self.assertIn("### Copilot plan", receipt)
                self.assertIn("about 9,500 of 20,000 credits (47%)", receipt)
                self.assertIn("bromigos about 4,000", receipt)
                self.assertIn("northwind about 5,000", receipt)
                self.assertIn("other keys about 500", receipt)

    def test_no_reading_no_copilot_line(self):
        self.assertNotIn("Copilot plan", doctor.render_receipt([], "observe", {}, [], None, None, None))

    def test_different_plan_sizes_raise_one_notice_per_company_per_month(self):
        key = "copilot:2026-12:plan_mismatch"
        for company, repo, peer in COMPANIES:
            with self.subTest(company=company):
                view = github_view(company, repo, peer, "2026-12", ours=20000, theirs=30000)
                # With the lab's reading and without it: the sizes are the settings', not the gateway's.
                for lab in (lab_reading(), None):
                    findings, _, _, _ = schedule.doctor_view(view, {"state": {}}, lab)
                    mismatch = [f for f in findings if f.key.endswith(":plan_mismatch")]
                    self.assertEqual([(f.key, f.repo, f.action) for f in mismatch], [(key, repo, "ticket")])
                    self.assertIn("20,000", mismatch[0].summary)
                    self.assertIn("30,000", mismatch[0].summary)
                # Filed once: the next run this month has the same key and fingerprint, so the planner files nothing again.
                now = doctor.parse_time("2026-12-03T12:00:00Z")
                state, _ = doctor.update_state({}, mismatch, now, {key: f"{repo}#9"})
                findings, _, state, changes = schedule.doctor_view(view, {"state": state}, lab_reading())
                again = [f for f in findings if f.key == key]
                self.assertEqual(len(again), 1)
                self.assertEqual((state["findings"][key]["ticket"], state["findings"][key]["fingerprint"]), (f"{repo}#9", again[0].fingerprint))
                self.assertNotIn(key, [f.key for f in changes["new"] + changes["changed"]])
                # Next month: one new notice.
                findings, _, _, _ = schedule.doctor_view(github_view(company, repo, peer, "2027-01", theirs=30000), {"state": state}, lab_reading())
                self.assertEqual([f.key for f in findings if f.key.endswith(":plan_mismatch")], ["copilot:2027-01:plan_mismatch"])

    def test_the_same_size_raises_nothing(self):
        for company, repo, peer in COMPANIES:
            findings, _, _, _ = schedule.doctor_view(github_view(company, repo, peer, "2026-12"), {"state": {}}, lab_reading())
            self.assertEqual([f.key for f in findings if f.key.endswith(":plan_mismatch")], [])

    def test_shared_with_is_checked(self):
        cfg = config.parse(fx.BUSINESS + "copilot:\n  on: true\n  shared_with:\n    northwind: 20000\n")
        self.assertEqual(cfg.copilot_shared_with, {"northwind": 20000})
        self.assertEqual(config.parse(fx.BUSINESS + "copilot:\n  on: true\n").copilot_shared_with, {})
        for bad in ("copilot:\n  shared_with: northwind\n", "copilot:\n  shared_with:\n    NORTHWIND: 20000\n",
                    "copilot:\n  shared_with:\n    northwind: lots\n", "copilot:\n  shared_with:\n    northwind: -1\n"):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse(fx.BUSINESS + bad)


if __name__ == "__main__":
    unittest.main()
