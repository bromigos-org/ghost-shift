"""The planner observer (scripts/agentlib/plannerobserver.py; ticket 2851,
control#4397, narrowed by VECTOR on 2026-12-20 to its detection and clearing
logic): one look at a company's planner (tick.yml) and wake-up job
(heartbeat.yml), apart from the planner, with what it remembered from its
last look. It opens one finding listing each stale signal and its latest
error at the company's limit (three missed cycles unless business.yml says),
keeps it while the runs age out or cannot be read, and clears it only when
both signals are fresh.

The runs come in as the lab would read them: the session store's answer to
`/v1/runs/read` (sessions/sessions.py `read_runs`: {schema, repo, runs,
next, more, newest}, each run with scripts/session_tick.py RUN_FIELDS),
shaped by the planner watch's own `store_runs`."""

import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import fake_github as fx  # noqa: F401  (sets up the import path)

import planner_watch
from agentlib import plannerobserver

TAKEN = datetime(2026, 12, 20, 17, 0, tzinfo=timezone.utc)
TICK_ERROR = "KeyError: 'groom' (scripts/plan.py)"
BEAT_ERROR = "example-events[bot] may not start this workflow (allowed_actors in business.yml)."
CFG = SimpleNamespace(org="acme", control_repo="sandbox-control")


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def kept(number, minutes_ago, path, conclusion="success", length=1, at=TAKEN):
    """A run as the session store keeps it (scripts/session_tick.py RUN_FIELDS)."""
    start = at - timedelta(minutes=minutes_ago)
    return {"id": number, "name": path, "path": f".github/workflows/{path}", "event": "workflow_dispatch", "status": "completed",
            "conclusion": conclusion, "created_at": iso(start), "updated_at": iso(start + timedelta(minutes=length)), "run_attempt": 1}


def store_runs(records, at=TAKEN):
    """The day's kept runs as the planner watch shapes the store's answer."""
    def read(_broker, repo, since, after):
        if repo != CFG.control_repo or after != 0:
            raise AssertionError("one page of this company's runs")
        return {"schema": 1, "repo": repo, "runs": records, "next": len(records), "more": False,
                "newest": max((r["created_at"] for r in records), default=None)}
    return planner_watch.store_runs("http://broker.example:8080", CFG, at, read)


def company(records, at=TAKEN, cycles=3, enabled="true", workflows=None, failed=None, unread=False):
    return {"name": "sandbox", "control_repo": CFG.control_repo, "cycle_minutes": 10, "limit_cycles": cycles, "enabled": enabled,
            "workflows": workflows or {}, "runs": None if unread else store_runs(records, at), "failed": failed or {}}


def running(at=TAKEN):
    return [kept(n, 10 * n - 5, "tick.yml", at=at) for n in range(1, 4)] + [kept(100 + n, 10 * n, "heartbeat.yml", at=at) for n in range(1, 4)]


def both_failing(at=TAKEN):
    """The planner's last cycle 52 min ago, its wake-up job's last success 60
    min ago, each failing since."""
    return ([kept(1, 5, "tick.yml", "failure", at=at), kept(2, 52, "tick.yml", at=at)]
            + [kept(101, 4, "heartbeat.yml", "startup_failure", at=at), kept(102, 60, "heartbeat.yml", at=at)])


FAILED = {"tick": {"id": 1, "at": iso(TAKEN - timedelta(minutes=5)), "url": "https://github.com/acme/sandbox-control/actions/runs/1",
                   "conclusion": "failure", "job": "Tick", "step": "Plan", "error": TICK_ERROR},
          "heartbeat": {"id": 101, "at": iso(TAKEN - timedelta(minutes=4)), "url": "https://github.com/acme/sandbox-control/actions/runs/101",
                        "conclusion": "failure", "job": "Beat", "step": "Start the tick", "error": BEAT_ERROR}}


class Detects(unittest.TestCase):
    def test_a_running_company_has_no_finding(self):
        seen = plannerobserver.observe(company(running()), None, TAKEN)
        self.assertEqual((seen["state"], seen["finding"], seen["event"]), ("running", None, "none"))

    def test_both_stale_in_one_finding_with_each_latest_error(self):
        seen = plannerobserver.observe(company(both_failing(), failed=FAILED), None, TAKEN)
        self.assertEqual(seen["event"], "opened")
        finding = seen["finding"]
        self.assertEqual(finding["key"], "planner_observer:sandbox")
        self.assertEqual(finding["stale"], ["planner", "wakeup"])
        self.assertEqual(len(finding["lines"]), 2)
        self.assertIn(TICK_ERROR, finding["lines"][0])
        self.assertIn(BEAT_ERROR, finding["lines"][1])
        self.assertIn("3 missed cycles of 10 min", finding["summary"])

    def test_the_latest_error_from_the_runs_when_no_error_line_was_read(self):
        seen = plannerobserver.observe(company(both_failing()), None, TAKEN)
        self.assertIn("never started (`startup_failure`)", seen["signals"]["wakeup"]["error"])
        self.assertIn("runs/1)", seen["signals"]["planner"]["error"])

    def test_at_the_companys_limit(self):
        def stale(minutes_ago, cycles):
            records = [kept(1, minutes_ago, "tick.yml", length=0)] + [kept(101, 1, "heartbeat.yml")]
            return plannerobserver.observe(company(records, cycles=cycles), None, TAKEN)["finding"]
        self.assertIsNone(stale(29, 3))
        self.assertEqual(stale(31, 3)["stale"], ["planner"], "default: three missed cycles")
        self.assertIsNone(stale(31, 4))


    def test_a_newer_failed_run_wins_over_an_older_detailed_error(self):
        records = [kept(3, 2, "tick.yml", "failure")] + both_failing()
        seen = plannerobserver.observe(company(records, failed=FAILED), None, TAKEN)
        self.assertIn("runs/3)", seen["signals"]["planner"]["error"])
        self.assertNotIn(TICK_ERROR, seen["signals"]["planner"]["error"])
        self.assertIn(BEAT_ERROR, seen["signals"]["wakeup"]["error"], "the wake-up job's detailed error is still its newest")


class Keeps(unittest.TestCase):
    def setUp(self):
        self.first = plannerobserver.observe(company(both_failing(), failed=FAILED), None, TAKEN)

    def test_kept_when_both_histories_age_out(self):
        later = TAKEN + timedelta(days=2)
        seen = plannerobserver.observe(company([], at=later), self.first["memory"], later)
        self.assertEqual(seen["event"], "kept")
        self.assertEqual(seen["finding"]["fingerprint"], self.first["finding"]["fingerprint"])
        self.assertEqual(seen["finding"]["opened"], iso(TAKEN))
        self.assertEqual(seen["finding"]["stale"], ["planner", "wakeup"])
        self.assertIn(TICK_ERROR, seen["finding"]["summary"], "the latest error remembered past the read window")
        self.assertIn(BEAT_ERROR, seen["finding"]["summary"])
        self.assertIn(f"last finished a cycle at {iso(TAKEN - timedelta(minutes=51))}", seen["line"])
        self.assertIn(f"last succeeded at {iso(TAKEN - timedelta(minutes=59))}", seen["line"])

    def test_the_same_failed_run_read_again_without_its_error_line_keeps_the_line(self):
        later = TAKEN + timedelta(minutes=10)
        seen = plannerobserver.observe(company(both_failing(TAKEN), at=later), self.first["memory"], later)
        self.assertEqual(seen["event"], "kept")
        self.assertIn(TICK_ERROR, seen["signals"]["planner"]["error"])
        self.assertIn(BEAT_ERROR, seen["signals"]["wakeup"]["error"])
        self.assertEqual(seen["finding"]["fingerprint"], self.first["finding"]["fingerprint"])
        self.assertIn(TICK_ERROR, seen["finding"]["summary"])

    def test_kept_when_the_runs_cannot_be_read(self):
        later = TAKEN + timedelta(hours=1)
        seen = plannerobserver.observe(company([], at=later, unread=True), self.first["memory"], later)
        self.assertEqual((seen["state"], seen["event"]), ("unread", "kept"))
        self.assertEqual(seen["finding"], self.first["finding"])
        self.assertIn(f"last finished a cycle at {iso(TAKEN - timedelta(minutes=51))}", seen["line"])

    def test_kept_while_the_company_is_paused(self):
        later = TAKEN + timedelta(hours=1)
        seen = plannerobserver.observe(company([], at=later, enabled="false"), self.first["memory"], later)
        self.assertEqual((seen["state"], seen["event"]), ("paused", "kept"))
        self.assertEqual(seen["finding"], self.first["finding"])

    def test_unread_with_no_finding_opens_none(self):
        seen = plannerobserver.observe(company([], unread=True), None, TAKEN)
        self.assertEqual((seen["state"], seen["finding"], seen["event"]), ("unread", None, "none"))


class Clears(unittest.TestCase):
    def setUp(self):
        self.first = plannerobserver.observe(company(both_failing(), failed=FAILED), None, TAKEN)
        self.later = TAKEN + timedelta(hours=1)

    def test_one_fresh_signal_leaves_it_open_naming_the_other(self):
        records = [kept(3, 2, "tick.yml", at=self.later)] + both_failing(self.later)
        seen = plannerobserver.observe(company(records, at=self.later), self.first["memory"], self.later)
        self.assertEqual(seen["event"], "updated")
        self.assertEqual(seen["finding"]["stale"], ["wakeup"])
        self.assertEqual(seen["finding"]["opened"], iso(TAKEN))

    def test_the_wakeup_alone_fresh_leaves_it_open(self):
        records = [kept(103, 2, "heartbeat.yml", at=self.later)] + both_failing(self.later)
        seen = plannerobserver.observe(company(records, at=self.later), self.first["memory"], self.later)
        self.assertEqual(seen["finding"]["stale"], ["planner"])

    def test_both_fresh_clears_it(self):
        seen = plannerobserver.observe(company(running(self.later), at=self.later), self.first["memory"], self.later)
        self.assertEqual((seen["event"], seen["finding"]), ("cleared", None))
        self.assertIsNone(seen["memory"]["finding"])

    def test_no_timer_pool_waits_only_for_the_planner(self):
        records = [kept(3, 2, "tick.yml", at=self.later)] + [kept(110 + n, 10 * n, "heartbeat.yml", "skipped", at=self.later) for n in range(1, 4)]
        seen = plannerobserver.observe(company(records, at=self.later), self.first["memory"], self.later)
        self.assertEqual(seen["event"], "cleared")


class Reports(unittest.TestCase):
    def test_both_times_every_look(self):
        seen = plannerobserver.observe(company(running()), None, TAKEN)
        self.assertIn(f"The planner (the tick) last finished a cycle at {iso(TAKEN - timedelta(minutes=4))}", seen["line"])
        self.assertIn(f"The wake-up job (the heartbeat) last succeeded at {iso(TAKEN - timedelta(minutes=9))}", seen["line"])
        self.assertEqual(seen["signals"]["planner"]["last_ok"], iso(TAKEN - timedelta(minutes=4)))

    def test_a_paused_company_with_no_recent_runs(self):
        seen = plannerobserver.observe(company([], workflows={"tick": {"state": "disabled_manually"}}), None, TAKEN)
        self.assertEqual((seen["state"], seen["finding"]), ("paused", None))
        self.assertIn("The company is paused, not broken", seen["line"])

    def test_several_companies_each_with_its_own_memory(self):
        other = dict(company(running()), name="acme")
        seen, memory = plannerobserver.observe_all([company(both_failing()), other], {"gone": {"finding": {"key": "x"}}}, TAKEN)
        self.assertEqual([(s["company"], s["event"]) for s in seen], [("sandbox", "opened"), ("acme", "none")])
        self.assertEqual(sorted(memory), ["acme", "gone", "sandbox"])


class Independent(unittest.TestCase):
    def test_it_does_not_import_the_planner(self):
        scripts = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
        out = subprocess.run([sys.executable, "-c", "import sys; import agentlib.plannerobserver; "
                              "print(sorted(m for m in sys.modules if m.split('.')[-1] in ('planner', 'start_check')))"],
                             cwd=scripts, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
