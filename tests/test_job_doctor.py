"""The jobs doctor (scripts/job_doctor.py, agentlib/jobdoctor.py): every
registered job's live model and its plan's room left, from the routing data
the engine already keeps.

No stand-ins for the data it reads: business.yml and policy.yml are this
checkout's own, loaded by the real loaders (the lab and gateway model names
set by the tests, so a copy for another business runs them alike); jobs are parsed by the real
schedule loader; the feed's `accounts[]` is built by the feed's own code
(agentlib/feed.py `_Feed.accounts`) from a plan's `accounts` block, so its
shape is the one the tick writes (docs/status-feed.md, "accounts[]"). No
network."""

from __future__ import annotations

import dataclasses
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import config, feed as feed_mod, jobdoctor, policy, schedules  # noqa: E402

import job_doctor  # noqa: E402

# This checkout's business.yml, with the three values the routing reads set here: a copy made for another
# business (tests/make_copy.py) has no `schedule_local` block, and the rows must not depend on whose copy it is.
CFG = dataclasses.replace(config.load(os.path.join(ROOT, "business.yml"), need_timezone=False),
                          schedule_local_model="lab-model", schedule_gateway_model="gateway-model",
                          writers_schedules_on_claude=True)
MAX_AGE = policy.load(os.path.join(ROOT, "policy.yml")).claude_order("max_age_hours")
NOW = "2026-12-24T12:00:00Z"


def job(job_id: str, model: str = "", tools: str = "github-read") -> schedules.Schedule:
    head = f"---\nname: {job_id}\nwhen: daily 07:00\ntools: [{tools}]\nmay_file: 0\n" + (f"model: {model}\n" if model else "") + "---\n"
    return schedules.parse(job_id, head + "Write a short digest.\n")


def accounts(usage: dict, limited: dict | None = None, count: int = 3) -> list:
    """The feed's accounts[] as the tick builds it, from a plan's accounts block."""
    plan = {"accounts": {"count": count, "limited": limited or {}, "until": {}, "usage": usage}}
    stub = SimpleNamespace(plan=plan, cfg=SimpleNamespace(limit=lambda key: 5))
    return feed_mod._Feed.accounts(stub)


def reading(fraction: float, as_of: str, window: str = "seven_day") -> dict:
    return {"utilization": fraction, "window": window, "resets_at": "2026-12-28T00:00:00Z", "as_of": as_of}


def feed(usage: dict, limited: dict | None = None, schedules_list: list | None = None) -> dict:
    return {"schema": 1, "generated_at": NOW, "accounts": accounts(usage, limited), "schedules": schedules_list or []}


class Rows(unittest.TestCase):
    def test_claude_job_reads_the_most_room_of_a_fresh_available_account(self):
        f = feed({"1": reading(0.80, "2026-12-24T11:00:00Z"), "2": reading(0.38, "2026-12-24T10:00:00Z"),
                  "3": reading(0.10, "2026-12-24T11:30:00Z")}, limited={"3": "2026-12-24T11:40:00Z"})
        [row] = jobdoctor.rows([job("brief", "frontier")], CFG, f, MAX_AGE)
        self.assertEqual(row.path, "frontier")
        self.assertTrue(row.model.startswith("Claude"))
        # Account 3 has the most room on paper but is resting: it does not count.
        self.assertEqual(row.capacity, "62% of seven_day (account 2; 2 of 3 accounts with room)")

    def test_a_stale_reading_is_no_room_and_the_job_goes_to_the_gateway(self):
        f = feed({"1": reading(0.10, "2026-12-24T03:00:00Z"), "2": reading(1.02, "2026-12-24T11:00:00Z")})
        [row] = jobdoctor.rows([job("brief", "frontier")], CFG, f, MAX_AGE)
        self.assertIn("none: 0 of 3 Claude accounts", row.capacity)
        self.assertIn(f"runs on gateway {CFG.schedule_gateway_model}", row.capacity)

    def test_lab_and_gateway_jobs_draw_on_no_claude_account(self):
        f = feed({"1": reading(0.99, "2026-12-24T11:00:00Z")})
        rows = {r.job: r for r in jobdoctor.rows([job("lab", "local"), job("sol", "gateway")], CFG, f, MAX_AGE)}
        self.assertEqual(rows["lab"].model, f"lab {CFG.schedule_local_model}")
        self.assertIn("no Claude account", rows["lab"].capacity)
        self.assertEqual(rows["sol"].model, f"gateway {CFG.schedule_gateway_model}")
        self.assertIn("ChatGPT plan", rows["sol"].capacity)

    def test_a_job_whose_model_cannot_be_worked_out_is_reported_not_shown_on_claude(self):
        no_lab = dataclasses.replace(CFG, schedule_local_model="")
        [row] = jobdoctor.rows([job("lab", "local")], no_lab, None, MAX_AGE)
        self.assertEqual(row.path, "error")
        self.assertNotIn("Claude", row.model)
        self.assertIn("schedule_local.model", row.note)

    def test_claude_kept_for_writing_sends_frontier_jobs_to_the_gateway(self):
        kept = dataclasses.replace(CFG, writers_schedules_on_claude=False)
        [row] = jobdoctor.rows([job("brief", "frontier")], kept, None, MAX_AGE)
        self.assertIn("gateway", row.model)
        self.assertNotIn("Claude accounts", row.capacity)

    def test_paused_and_held_come_from_the_feed(self):
        f = feed({}, schedules_list=[{"id": "a", "paused": True}, {"id": "b", "paused": False, "held": "its run is in progress"}])
        rows = {r.job: r for r in jobdoctor.rows([job("a", "local"), job("b", "local")], CFG, f, MAX_AGE)}
        self.assertEqual(rows["a"].note, "paused")
        self.assertEqual(rows["b"].note, "its run is in progress")

    def test_no_feed_says_capacity_is_unknown(self):
        [row] = jobdoctor.rows([job("brief", "frontier")], CFG, None, MAX_AGE)
        self.assertIn("unknown: no status feed given", row.capacity)


class FeedShapes(unittest.TestCase):
    def test_broker_envelope_with_one_business(self):
        inner = feed({})
        self.assertIs(jobdoctor.feed_of({"feeds": [{"business": "x", "received_at": NOW, "feed": inner}]}), inner)

    def test_not_a_feed_is_refused(self):
        for bad in ([], {"feeds": []}, {"feeds": [{"feed": {}}, {"feed": {}}]}, {"accounts": []}):
            with self.assertRaises(jobdoctor.FeedError):
                jobdoctor.feed_of(bad)


class Command(unittest.TestCase):
    def test_this_checkout_prints_a_row_per_registered_job(self):
        out = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "job_doctor.py")], capture_output=True, text=True, check=False)
        self.assertIn(out.returncode, (0, 1), out.stderr)
        lines = out.stdout.splitlines()
        self.assertEqual(lines[0].split()[:3], ["JOB", "PATH", "MODEL"])
        self.assertIn("CAPACITY LEFT", lines[0])
        ids = sorted(name[:-3] for name in os.listdir(os.path.join(ROOT, "schedules")) if name.endswith(".md"))
        self.assertEqual([line.split()[0] for line in lines[1:]], ids)

    def test_feed_file_and_json_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "feed.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(feed({"1": reading(0.25, "2026-12-24T11:00:00Z")}), handle)
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = job_doctor.main(["--feed", path, "--json"])
        self.assertEqual(code, 0)
        rows = json.loads(buf.getvalue())
        claude = [r for r in rows if r["path"] == "frontier"]
        self.assertTrue(claude)
        self.assertTrue(all(r["capacity"].startswith("75% of seven_day (account 1;") for r in claude))

    def test_a_feed_that_does_not_load_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "feed.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{not json")
            err = io.StringIO()
            with redirect_stderr(err), redirect_stdout(io.StringIO()):
                code = job_doctor.main(["--feed", path])
        self.assertEqual(code, 2)
        self.assertIn("job_doctor:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
