"""The paid runners' monthly budget (agentlib/paidbudget.py; docs/shift-doctor.md,
`paid_runner_budget` and the `fallback` action).

What these tests hold:

  * Prices follow the runner's size, minutes round up per job, and each job
    counts in the month it finished (`Ledger`).
  * The collection counts on from the last ledger: only runs of the budget's
    workflows updated since `through`, each paid job once across runs of the
    doctor, and a failed read leaves the ledger as it was (`Collect`).
  * Under 90% the check only reports; at 90% it adds a `fallback` on the
    repository and one ticket a month in the control repository (`Check`).
  * The fallback writes the variable only while it names a paid runner
    (`Fallback`).

No network: GitHub is a fake."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (sets up the import path)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import doctor as doctor_steps  # noqa: E402  (scripts/doctor.py)
import schedule as schedule_steps  # noqa: E402  (scripts/schedule.py)
from agentlib import doctor, paidbudget  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
BIG = "blacksmith-4vcpu-ubuntu-2404"


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def job(label, start, minutes, run_id=1):
    begun = NOW - timedelta(minutes=start)
    return {"id": run_id * 100 + start, "labels": [label], "started_at": iso(begun), "completed_at": iso(begun + timedelta(minutes=minutes)), "status": "completed"}


def run(run_id, updated_minutes_ago, path=".github/workflows/ci.yml"):
    return {"id": run_id, "path": path, "created_at": iso(NOW - timedelta(minutes=updated_minutes_ago + 60)),
            "updated_at": iso(NOW - timedelta(minutes=updated_minutes_ago)), "status": "completed"}


class FakeGitHub:
    def __init__(self, runs=(), jobs=None, fail=(), variable=None):
        self.runs, self.jobs, self.fail, self.variable = list(runs), dict(jobs or {}), set(fail), variable
        self.calls, self.writes = [], []

    def paginate(self, path, params=None, key=None, max_pages=50):
        self.calls.append((path, dict(params or {})))
        if path in self.fail:
            raise GitHubError(502, "GET", path, "bad gateway")
        if path.endswith("/actions/runs"):
            return list(self.runs)
        run_id = int(path.split("/runs/")[1].split("/")[0])
        return list(self.jobs.get(run_id, []))

    def request(self, method, path, params=None, body=None):
        if method == "GET":
            if self.variable is None:
                raise GitHubError(404, method, path, "Not Found")
            return {"name": path.rsplit("/", 1)[1], "value": self.variable}
        self.writes.append((method, path, body))
        self.variable = body["value"]
        return None


def collector(gh, ledger=None):
    return doctor_steps.Collector(gh, "acme", [{"name": "brodec", "private": True}], NOW, control_repo="control", paid_ledger=ledger)


class Ledger(unittest.TestCase):
    def test_price_follows_size(self):
        self.assertAlmostEqual(paidbudget.usd_per_minute("blacksmith-2vcpu-ubuntu-2404"), 0.004)
        self.assertAlmostEqual(paidbudget.usd_per_minute(BIG), 0.008)
        self.assertAlmostEqual(paidbudget.usd_per_minute("blacksmith-16vcpu-ubuntu-2404"), 0.032)
        self.assertAlmostEqual(paidbudget.usd_per_minute("blacksmith-4vcpu-ubuntu-2404-arm"), 0.005)
        self.assertAlmostEqual(paidbudget.usd_per_minute("blacksmith-odd"), 0.064, msg="an unreadable size counts large")

    def test_minutes_round_up_and_count_in_their_month(self):
        ledger = paidbudget.start(None, NOW)
        after = NOW - timedelta(hours=1)
        jobs = [job(BIG, 30, 10.2), job(BIG, 20, 0.1), job("ghost-shift-docker", 30, 20), job(BIG, 120, 5)]
        paidbudget.add(ledger, "brodec", jobs, after, NOW)
        used = paidbudget.spent(ledger, "2026-12", "brodec")
        self.assertEqual((used["jobs"], used["minutes"]), (2, 12), "11 + 1; the lab's job and the one before `after` are not counted")
        self.assertAlmostEqual(used["usd"], 0.10)
        new_year = datetime(2027, 1, 1, 0, 5, tzinfo=timezone.utc)
        late = {"labels": [BIG], "started_at": "2026-12-31T23:58:00Z", "completed_at": "2027-01-01T00:03:00Z"}
        paidbudget.add(ledger, "brodec", [late], NOW, new_year)
        self.assertEqual(paidbudget.spent(ledger, "2027-01", "brodec")["minutes"], 5)

    def test_fresh_ledger_counts_back_a_day(self):
        self.assertEqual(paidbudget.start(None, NOW)["through"], iso(NOW - timedelta(hours=24)))
        future = {"schema": 1, "through": iso(NOW + timedelta(hours=1)), "months": {}}
        self.assertEqual(paidbudget.start(future, NOW)["through"], iso(NOW - timedelta(hours=24)))

    def test_old_months_are_dropped(self):
        ledger = {"schema": 1, "through": iso(NOW), "months": {"2026-10": {}, "2026-11": {}, "2026-12": {}}}
        self.assertEqual(sorted(paidbudget.close(paidbudget.start(ledger, NOW), NOW)["months"]), ["2026-11", "2026-12"])


class Collect(unittest.TestCase):
    def test_counts_on_from_the_last_ledger(self):
        before = {"schema": 1, "through": iso(NOW - timedelta(hours=1)), "since": "2026-12-15T00:00:00Z",
                  "months": {"2026-12": {"brodec": {BIG: [10, 100]}}}}
        gh = FakeGitHub(runs=[run(1, 10), run(2, 90), run(3, 5, path=".github/workflows/media.yml")],
                        jobs={1: [job(BIG, 40, 12, 1), job(BIG, 80, 12, 1)], 2: [job(BIG, 100, 10, 2)], 3: [job(BIG, 20, 10, 3)]})
        ledger = collector(gh, before).paid_ledger()
        self.assertEqual(ledger["through"], iso(NOW))
        self.assertEqual(ledger["months"]["2026-12"]["brodec"][BIG], [11, 112], "only run 1's job that finished in the last hour")
        read = [path for path, _ in gh.calls if path.endswith("/jobs")]
        self.assertEqual(read, ["repos/acme/brodec/actions/runs/1/jobs"], "run 2 not updated since, run 3 another workflow")
        self.assertEqual(gh.calls[1][1], {"filter": "all"}, "every attempt's jobs")
        again = collector(FakeGitHub(runs=[run(1, 10)], jobs={1: [job(BIG, 40, 12, 1)]}), ledger).paid_ledger()
        self.assertEqual(again["months"]["2026-12"]["brodec"][BIG], [11, 112], "a job is counted once across runs of the doctor")

    def test_a_failed_read_leaves_the_ledger(self):
        before = {"schema": 1, "through": iso(NOW - timedelta(hours=1)), "since": "x", "months": {}}
        gh = FakeGitHub(runs=[run(1, 10)], fail={"repos/acme/brodec/actions/runs/1/jobs"})
        c = collector(gh, before)
        self.assertIs(c.paid_ledger(), before)
        self.assertTrue(c.problems)

    def test_no_such_repository_reads_nothing(self):
        gh = FakeGitHub()
        c = doctor_steps.Collector(gh, "acme", [{"name": "site", "private": True}], NOW, paid_ledger=None)
        self.assertEqual(c.paid_ledger()["months"], {})
        self.assertEqual(gh.calls, [])


def github_with(minutes):
    ledger = {"schema": 1, "through": iso(NOW), "since": "2026-12-01T00:00:00Z", "months": {"2026-12": {"brodec": {BIG: [minutes // 15, minutes]}}}}
    return {"taken_at": iso(NOW), "control_repo": "control", "paid_ledger": ledger}


class Check(unittest.TestCase):
    def test_under_the_line_only_reports(self):
        (line,) = doctor.check_paid_runner_budget(github_with(15000))
        self.assertEqual((line.action, line.repo, line.facts), ("none", "control", {"month": "2026-12", "tenth": 4}))
        self.assertIn("$120.00 of $250", line.summary)

    def test_at_ninety_percent_falls_back_and_files_once_a_month(self):
        line, fallback, ticket = doctor.check_paid_runner_budget(github_with(28125))   # $225.00
        self.assertEqual(fallback.action, "fallback")
        self.assertEqual(fallback.fallback, {"repo": "brodec", "variable": "BRODEC_HEAVY_RUNNER", "value": "ghost-shift-docker", "prefix": "blacksmith-",
                                             "default_paid": True})
        self.assertEqual((ticket.action, ticket.repo, ticket.lane), ("ticket", "control", "coordinator"))
        self.assertEqual(ticket.facts, {"month": "2026-12"}, "one ticket a month, whatever the spend does after")
        self.assertIn("BRODEC_HEAVY_RUNNER", ticket.ticket_body)
        self.assertIn("paid_runner_budget", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("paid_runner_budget", dict(doctor.CHECKS))

    def test_its_node_joining_ends_the_allowance_whatever_the_spend(self):
        lab = {"results": {"lab_node_ready": {"status": "ok", "series": [{"labels": {"node": "sideband"}, "value": 1}]}}}
        fallback, ticket = doctor.check_paid_runner_budget(github_with(0), lab)
        self.assertEqual((fallback.action, fallback.key), ("fallback", "paid_budget:brodec:joined"))
        self.assertEqual(fallback.fallback, {"repo": "brodec", "variable": "BRODEC_HEAVY_RUNNER", "value": "ghost-shift-docker",
                                             "prefix": "blacksmith-", "default_paid": True})
        self.assertEqual((ticket.action, ticket.repo), ("ticket", "control"))
        for series in ([{"labels": {"node": "sideband"}, "value": 0}], [{"labels": {"node": "construct"}, "value": 1}]):
            lab = {"results": {"lab_node_ready": {"status": "ok", "series": series}}}
            self.assertEqual(doctor.check_paid_runner_budget(github_with(0), lab), [], series)
        self.assertIn("lab_node_ready", doctor.OPTIONAL_LAB_QUERIES)

    def test_no_minutes_no_line(self):
        self.assertEqual(doctor.check_paid_runner_budget(github_with(0)), [])
        self.assertEqual(doctor.check_paid_runner_budget({"taken_at": iso(NOW)}), [])


class Fallback(unittest.TestCase):
    ITEM = {"repo": "brodec", "variable": "BRODEC_HEAVY_RUNNER", "value": "ghost-shift-docker", "prefix": "blacksmith-", "key": "k"}

    def test_a_paid_runner_is_set_back(self):
        gh = FakeGitHub(variable=BIG)
        said = schedule_steps.runner_fallback(gh, "acme", self.ITEM)
        self.assertEqual(gh.writes, [("PATCH", "repos/acme/brodec/actions/variables/BRODEC_HEAVY_RUNNER",
                                      {"name": "BRODEC_HEAVY_RUNNER", "value": "ghost-shift-docker"})])
        self.assertIn("back to `ghost-shift-docker`", said)

    def test_the_lab_or_unset_is_left_alone(self):
        for value in ("ghost-shift-docker", None):
            gh = FakeGitHub(variable=value)
            schedule_steps.runner_fallback(gh, "acme", self.ITEM)
            self.assertEqual(gh.writes, [])

    def test_unset_means_paid_where_the_workflow_says_so(self):
        """brodec's desktop parts take Blacksmith while the variable is unset (2026-12-17)."""
        gh = FakeGitHub(variable=None)
        said = schedule_steps.runner_fallback(gh, "acme", {**self.ITEM, "default_paid": True})
        self.assertEqual(gh.writes, [("POST", "repos/acme/brodec/actions/variables", {"name": "BRODEC_HEAVY_RUNNER", "value": "ghost-shift-docker"})])
        self.assertIn("unset meant the paid runner", said)
        gh = FakeGitHub(variable="ghost-shift-docker")
        schedule_steps.runner_fallback(gh, "acme", {**self.ITEM, "default_paid": True})
        self.assertEqual(gh.writes, [], "already on the lab")


if __name__ == "__main__":
    unittest.main()
