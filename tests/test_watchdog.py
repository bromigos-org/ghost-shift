"""The watchdog (agentlib/watchdog.py): the fleet notices when its work stalls.
Each tick writes what it saw and did on its Plan cost line; three ticks of
ready work with no start, six of grooming promoting nothing, or stuck work
growing, each become one line in the founders' channel (the tick's notice,
once a day) and one engine ticket on VECTOR's lane (the shift doctor, once a
day), with the counts and the tick's reasons."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import timedelta

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import doctor, plancost, planner, schedules, watchdog

STALLED = {"ready": 4, "started": 0, "promoted": 0, "backlog": 12, "asked": 3, "stuck_day": 2, "queued": {"slots": 4},
           "groomwhy": {"no_done_when": 9}, "askwhy": {"lane": 3}}
MOVING = {"ready": 4, "started": 2, "promoted": 1, "backlog": 12, "asked": 0, "stuck_day": 2, "queued": {}, "groomwhy": {}, "askwhy": {}}


class TheNumbers(unittest.TestCase):
    def test_a_ticks_numbers_from_its_plan(self):
        waiting = [{"repo": "app", "number": 7, "kind": "queued", "why": "ready; no free work slot (2 at once)"},
                   {"repo": "app", "number": 8, "kind": "queued", "why": "ready; this tick already started 3 (max_new_work_per_tick)"},
                   {"repo": "app", "number": 9, "kind": "review", "why": "a review is in progress"}]
        numbers = watchdog.tick_numbers(waiting, [{"type": "merge"}], 0, 12, {"no_done_when": 9, "public": 0}, [fx.ago(days=2), fx.ago(hours=3)],
                                        fx.markers.parse_time(fx.ago(minutes=0)))
        self.assertEqual({k: numbers[k] for k in ("ready", "started", "promoted", "backlog", "stuck_day")},
                         {"ready": 2, "started": 0, "promoted": 0, "backlog": 12, "stuck_day": 1})
        self.assertEqual(numbers["queued"], {"slots": 1, "cap": 1})
        self.assertEqual(numbers["groomwhy"], {"no_done_when": 9})

    def test_on_the_plan_cost_line_and_back(self):
        cost = plancost.with_watch(plancost.snapshot("ok", 10.0, 5, 0, 1.0, {}, run=9, at=fx.markers.parse_time(fx.ago(minutes=1))), STALLED)
        line = plancost.ledger_line(cost)
        self.assertIn(" ready=4 started=0 promoted=0 backlog=12 asked=3 stuck_day=2 queued=slots:4 groomwhy=no_done_when:9 askwhy=lane:3 ", line + " ")
        (entry,) = plancost.entries([{"user": {"login": "github-actions[bot]"}, "body": line, "created_at": fx.ago(minutes=1)}], "github-actions[bot]")
        self.assertEqual(entry["watch"], STALLED)
        older = plancost.ledger_line(plancost.snapshot("ok", 10.0, 5, 0, 1.0, {}, run=8, at=fx.markers.parse_time(fx.ago(minutes=11))))
        (entry,) = plancost.entries([{"user": {"login": "github-actions[bot]"}, "body": older, "created_at": fx.ago(minutes=11)}], "github-actions[bot]")
        self.assertIsNone(entry["watch"], "a line from before the watchdog says nothing")


class TheConditions(unittest.TestCase):
    def test_starts_after_three_ticks(self):
        self.assertEqual(watchdog.evaluate([STALLED, STALLED]), [], "two ticks are not three")
        fired = {f["condition"]: f for f in watchdog.evaluate([STALLED] * 3)}
        self.assertIn("starts", fired)
        self.assertIn("top reason: every work slot was taken", fired["starts"]["line"])
        self.assertEqual(watchdog.evaluate([STALLED, MOVING, STALLED]), [])

    def test_grooming_after_six_ticks(self):
        fired = {f["condition"] for f in watchdog.evaluate([dict(STALLED, ready=0)] * 6)}
        self.assertEqual(fired, {"grooming"})
        self.assertEqual(watchdog.evaluate([dict(STALLED, ready=0, backlog=0, asked=0)] * 6), [], "an empty backlog is not a stall")

    def test_grooming_counts_the_owners_asks(self):
        (fired,) = watchdog.evaluate([dict(STALLED, ready=0)] * 6)
        self.assertIn("3 item(s) the owner asked for wait in the backlog", fired["line"])
        self.assertEqual(fired["top"], "lane", "why his asks were not promoted, before the backlog's reasons")
        self.assertIn("3 the owner asked for", fired["evidence"][0])
        self.assertEqual(watchdog.evaluate([dict(STALLED, ready=0, asked=0)] * 6), [], "a backlog with nothing the owner asked for is not a stall")
        older = {k: v for k, v in STALLED.items() if k not in ("asked", "askwhy")}
        (fired,) = watchdog.evaluate([dict(STALLED, ready=0)] + [dict(older, ready=0)] * 5)
        self.assertEqual(fired["condition"], "grooming", "a line from before `asked` counts its open backlog")
        line = " ".join(watchdog.fields(dict(MOVING, asked=None)))
        self.assertIn("asked=-", line)
        self.assertIsNone(watchdog.parse(dict(f.split("=", 1) for f in line.split()))["asked"])

    def test_stuck_growing(self):
        fired = watchdog.evaluate([dict(MOVING, stuck_day=3), dict(MOVING, stuck_day=1)])
        self.assertEqual([f["condition"] for f in fired], ["stuck"])
        self.assertEqual(watchdog.evaluate([dict(MOVING, stuck_day=1), dict(MOVING, stuck_day=3)]), [])


class TheTick(unittest.TestCase):
    def test_a_stall_is_a_line_in_the_founders_channel(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        gh.add_issue("app", 5, labels=("agent-ready", "agent-working"))
        gh.runs = [fx.run("work app#5 new a1", status="in_progress")]     # the one slot is taken: ready work waits
        p = planner.build_plan(fx.cfg(max_parallel_work=1), gh, NOW, 2, (), watch_history=[STALLED, STALLED])
        self.assertEqual(p["watch"]["ready"], 1)
        self.assertEqual(p["watch"]["started"], 0)
        (notice,) = [n for n in p["notices"] if n["kind"] == "watch_starts"]
        self.assertIn("VECTOR has it", notice["line"])
        self.assertLessEqual(len(notice["line"]), 160)
        quiet = planner.build_plan(fx.cfg(), FakeGitHub(), NOW, 2, (), watch_history=[STALLED, STALLED])
        self.assertEqual([n for n in quiet["notices"] if n["kind"].startswith("watch_")], [], "nothing ready: no stall")


class TheDoctor(unittest.TestCase):
    def test_one_engine_ticket_on_vectors_lane_a_day(self):
        github = {"watch_ticks": [STALLED] * 3, "taken_at": fx.ago(minutes=0), "control_repo": "control"}
        found = {f.key: f for f in doctor.check_watchdog(github)}
        ticket = found["watchdog:starts"]
        self.assertEqual((ticket.action, ticket.repo, ticket.lane), ("ticket", "control", "lead"))
        self.assertIn("## Top reason\n\nevery work slot was taken", ticket.ticket_body)
        self.assertTrue(ticket.ticket_title.startswith("Ready work is not being started ("))
        tomorrow = doctor.check_watchdog(dict(github, taken_at=fx.markers.iso(fx.markers.parse_time(fx.ago(minutes=0)) + timedelta(days=1))))
        self.assertNotEqual(ticket.fingerprint, {f.key: f for f in tomorrow}["watchdog:starts"].fingerprint, "a new day, a new ticket")
        self.assertEqual(doctor.check_watchdog({"watch_ticks": [MOVING] * 3, "control_repo": "control"}), [])

    def test_a_check_of_the_doctor(self):
        self.assertIn("watchdog", [name for name, _ in doctor.CHECKS])
        self.assertIn("watchdog", schedules.DOCTOR_CHECKS)
        self.assertIn("watchdog", doctor.CONTROL_REPO_CHECKS)


class TheStore(unittest.TestCase):
    def test_the_notices_are_kinds_the_store_takes(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessions"))
        import keeping
        for kind in ("watch_starts", "watch_grooming", "watch_stuck"):
            self.assertIn(kind, keeping.NOTICE_KINDS)
            self.assertTrue(keeping.NOTICE_KEY_RE.fullmatch(f"keeper/notice/{kind}/2026-12-02"))


if __name__ == "__main__":
    unittest.main()
