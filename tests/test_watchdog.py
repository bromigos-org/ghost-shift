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
        self.assertEqual({k: entry["watch"][k] for k in STALLED}, STALLED)
        self.assertEqual((entry["watch"]["ready_all"], entry["watch"]["idle_m"], entry["watch"]["held"]), (None, None, {}), "a line from before idle")
        older = plancost.ledger_line(plancost.snapshot("ok", 10.0, 5, 0, 1.0, {}, run=8, at=fx.markers.parse_time(fx.ago(minutes=11))))
        (entry,) = plancost.entries([{"user": {"login": "github-actions[bot]"}, "body": older, "created_at": fx.ago(minutes=11)}], "github-actions[bot]")
        self.assertIsNone(entry["watch"], "a line from before the watchdog says nothing")


# 2026-12-07, 13:35 UTC: 73 ready, no work run for over six hours.
IDLE = dict(STALLED, ready=7, queued={"accounts": 7}, ready_all=73, idle_m=382,
            held={"blocked": 44, "stuck": 11, "queued_account": 7, "parked": 4, "needs_file": 3, "split": 2, "has_pr": 1, "review": 1},
            out={"claude": 27})


class IdleNumbers(unittest.TestCase):
    def test_on_the_plan_cost_line_and_back(self):
        cost = plancost.with_watch(plancost.snapshot("ok", 10.0, 5, 0, 1.0, {}, run=9, at=fx.markers.parse_time(fx.ago(minutes=1))), IDLE)
        line = plancost.ledger_line(cost)
        self.assertIn(" ready_all=73 idle_m=382 held=blocked:44,stuck:11,queued_account:7,parked:4,needs_file:3,split:2,has_pr:1,review:1 out=claude:27", line)
        (entry,) = plancost.entries([{"user": {"login": "github-actions[bot]"}, "body": line, "created_at": fx.ago(minutes=1)}], "github-actions[bot]")
        self.assertEqual(entry["watch"], dict(IDLE, groomwhy={"no_done_when": 9}, free=None), "a line from before `free`")

    def test_the_planner_counts_held_classes_and_writers_out(self):
        numbers = watchdog.tick_numbers([], [], 0, 0, {}, [], fx.markers.parse_time(fx.ago(minutes=0)), ready_all=3,
                                        held={"needs-file": 2, "queued-account": 1}, idle_minutes=130, out={"claude": 0, "gpt": 5})
        self.assertEqual((numbers["ready_all"], numbers["idle_m"]), (3, 130))
        self.assertEqual(numbers["held"], {"needs_file": 2, "queued_account": 1})
        self.assertEqual(numbers["out"], {"claude": 0, "gpt": 5}, "a writer out for under an hour is still out")


class IdleCondition(unittest.TestCase):
    def test_no_start_for_two_hours_names_the_causes_largest_first(self):
        (fired,) = watchdog.evaluate([IDLE])
        self.assertEqual(fired["condition"], "starts")
        self.assertEqual(fired["line"], "No work run started for 6.4 h with 73 ticket(s) ready: 44 wait on an answer to a question, "
                                        "11 stuck (VECTOR or a person decides), 7 wait for a writer (every Claude account at its limit, "
                                        "27 h more; the lab's fallback took none of them), 4 wait on another item, 3 refused at preflight "
                                        "(they need a file opened first), 2 wait for an earlier part, 1 wait on their pull request, 1 in review")
        self.assertEqual(fired["top"], "44 wait on an answer to a question")
        self.assertIn("the writers: every Claude account at its limit, 27 h more; the lab's fallback took none of them", fired["evidence"])

    def test_it_fires_on_one_tick_even_when_no_ticket_waited_for_room(self):
        quiet = dict(IDLE, ready=0, queued={}, held={"blocked": 5}, out={})
        (fired,) = watchdog.evaluate([quiet])
        self.assertEqual(fired["line"], "No work run started for 6.4 h with 73 ticket(s) ready: 5 wait on an answer to a question")

    def test_gpt_out_and_the_lab_busy_are_said(self):
        (fired,) = watchdog.evaluate([dict(IDLE, held={"queued_account": 2}, out={"claude": 3, "gpt": 0, "lab_busy": 1})])
        self.assertIn("2 wait for a writer (every Claude account at its limit, 3 h more; GPT at its plan's limit; the lab's writers all busy)",
                      fired["line"])

    def test_not_before_two_hours_nor_with_a_start_nor_with_nothing_ready(self):
        self.assertEqual(watchdog.evaluate([dict(IDLE, idle_m=watchdog.IDLE_MINUTES - 1)]), [])
        self.assertEqual(watchdog.evaluate([dict(IDLE, started=1)]), [])
        self.assertEqual(watchdog.evaluate([dict(IDLE, ready_all=0)]), [])
        self.assertEqual(watchdog.evaluate([dict(IDLE, idle_m=None)]), [], "no start read: not said")

    def test_it_replaces_the_three_tick_line(self):
        fired = [f for f in watchdog.evaluate([IDLE, STALLED, STALLED]) if f["condition"] == "starts"]
        self.assertEqual(len(fired), 1)
        self.assertTrue(fired[0]["line"].startswith("No work run started for 6.4 h"))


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


class TheIdleTick(unittest.TestCase):
    def test_the_tick_reads_its_newest_start_and_says_the_causes(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7)
        gh.add_issue("app", 5, labels=("agent-ready", "agent-working"))
        gh.runs = [fx.run("work app#5 new a1", status="in_progress")]     # the one slot is taken: ready work waits
        gh.state_issue("Runs", 40, [fx.started("app", 5, at=fx.ago(hours=3))])
        p = planner.build_plan(fx.cfg(max_parallel_work=1), gh, NOW, 2, ())
        self.assertEqual((p["watch"]["ready_all"], p["watch"]["held"]), (2, {"queued_slots": 1, "working": 1}))
        self.assertGreaterEqual(p["watch"]["idle_m"], 180)
        (notice,) = [n for n in p["notices"] if n["kind"] == "watch_starts"]
        self.assertTrue(notice["line"].startswith("No work run started for 3"), notice["line"])
        self.assertIn("1 wait for a work slot", notice["line"])
        self.assertIn("VECTOR has it", notice["line"])
        self.assertLessEqual(len(notice["line"]), 160)

    def test_a_long_line_keeps_who_has_it(self):
        line = watchdog.notice_line(watchdog.evaluate([IDLE])[0]["line"])
        self.assertLessEqual(len(line), 160)
        self.assertTrue(line.startswith("No work run started for 6.4 h with 73 ticket(s) ready: 44 wait on an answer to a question"))
        self.assertTrue(line.endswith("... VECTOR has it."))
        self.assertEqual(watchdog.notice_line("Work has stalled"), "Work has stalled. VECTOR has it (the shift doctor files the ticket).")

    def test_a_running_ticket_is_not_idle_work(self):
        self.assertEqual(watchdog.evaluate([dict(IDLE, ready_all=2, held={"working": 2})]), [])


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

    def test_an_idle_fleet_is_a_ticket_with_its_causes(self):
        github = {"watch_ticks": [dict(IDLE, idle_m=watchdog.ESCALATE_MINUTES - 1)], "taken_at": fx.ago(minutes=0), "control_repo": "control"}
        (ticket,) = doctor.check_watchdog(github)
        self.assertEqual(ticket.key, "watchdog:starts")
        self.assertIn("- No work run started for 4 h with 73 ticket(s) ready: 44 wait on an answer to a question", ticket.ticket_body)
        self.assertIn("## Top reason\n\n44 wait on an answer to a question", ticket.ticket_body)
        self.assertIn("- 3 needs file", ticket.ticket_body)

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


class Escalation(unittest.TestCase):
    """2026-12-14: 63 ready, 47 of them held by an engine fault (a held path's
    one check taken by a ticket that never started), 18 free writers and no
    start for 13 hours. The lead's watchdog ticket was filed and nothing
    moved; a stall that outlasts it goes to the coordinator's lane too."""

    TICK = {"ready": 47, "started": 0, "promoted": 0, "backlog": 1500, "asked": 43, "stuck_day": 4, "queued": {"infra": 47},
            "groomwhy": {"system": 623}, "askwhy": {"lane": 17}, "ready_all": 63, "idle_m": 846,
            "held": {"queued_read": 47, "parked": 5, "stuck": 4, "split": 2, "untrusted": 2, "base_red": 1, "has_pr": 1, "review": 1},
            "out": {}, "free": 18}

    def github(self, *ticks):
        return {"watch_ticks": list(ticks), "taken_at": "2026-12-14T13:10:00Z", "control_repo": "control"}

    def test_past_the_leads_ticket_one_ticket_on_the_coordinators_lane_a_day(self):
        found = {f.key: f for f in doctor.check_watchdog(self.github(self.TICK))}
        self.assertEqual(found["watchdog:starts"].lane, "lead", "the lead's ticket is still filed")
        ticket = found["watchdog:escalated"]
        self.assertEqual((ticket.action, ticket.repo, ticket.lane, ticket.kind, ticket.severity), ("ticket", "control", "coordinator", "ops", "block"))
        self.assertEqual(ticket.ticket_title, "The fleet has started no work for 14.1 h: fix what holds it (2026-12-14)")
        self.assertIn("- The fleet has started no work: 63 ready ticket(s), no work run started for 14.1 h, past the lead's ticket.", ticket.ticket_body)
        self.assertIn("18 free work slot(s)", ticket.ticket_body)
        self.assertIn("why the queued ones waited, in the planner's words: a path the infrastructure broke is held "
                      "(its check one ticket at a time) (47)", ticket.ticket_body)
        self.assertIn("`cycle-plan` artifact", ticket.ticket_body)
        later = {f.key: f for f in doctor.check_watchdog(dict(self.github(dict(self.TICK, idle_m=900)), taken_at="2026-12-14T14:10:00Z"))}
        self.assertEqual(ticket.fingerprint, later["watchdog:escalated"].fingerprint, "once a day")

    def test_not_before_its_time_nor_with_a_start_nor_with_nothing_ready(self):
        self.assertIsNone(watchdog.escalation([dict(self.TICK, idle_m=watchdog.ESCALATE_MINUTES - 1)]))
        self.assertIsNotNone(watchdog.escalation([dict(self.TICK, idle_m=watchdog.ESCALATE_MINUTES)]))
        self.assertIsNone(watchdog.escalation([dict(self.TICK, started=1)]))
        self.assertIsNone(watchdog.escalation([dict(self.TICK, ready_all=1, held={"working": 1})]), "only running work is ready")
        self.assertIsNone(watchdog.escalation([]))

    def test_without_the_newest_start_it_counts_ticks(self):
        tick = dict(self.TICK, idle_m=None)
        self.assertIsNone(watchdog.escalation([tick] * (watchdog.ESCALATE_TICKS - 1)))
        self.assertIsNone(watchdog.escalation([tick] * (watchdog.ESCALATE_TICKS - 1) + [dict(tick, started=2)] + [tick] * 5), "in a row")
        fired = watchdog.escalation([tick] * watchdog.ESCALATE_TICKS)
        self.assertEqual(fired["line"], "The fleet has started no work: 63 ready ticket(s), nothing started for 12 ticks in a row, past the lead's ticket")
        (ticket,) = [f for f in doctor.check_watchdog(self.github(*[tick] * watchdog.ESCALATE_TICKS)) if f.key == "watchdog:escalated"]
        self.assertTrue(ticket.ticket_title.startswith("The fleet has started no work for 12 ticks: "))

    def test_a_held_path_is_its_own_reason(self):
        why = ("held: GitHub's API allowance ran out, 4 time(s) since 23:01 UTC, on every start; another ticket is checking the path now, "
               "one at a time, and the next starts when that run ends")
        self.assertEqual(watchdog.queued_code(why), "infra")
        self.assertEqual(watchdog.queued_code("ready; no free work slot (4 at once)"), "slots")


class FreeWriters(unittest.TestCase):
    """2026-12-08 17:00Z to 12-09: writers stood free, nothing started for 15
    hours, and 0 of 1,244 backlog items were promoted. Free writers with
    nothing started for two hours is its own condition: one engine ticket a
    day, and the lead fills them from the backlog while it lasts."""

    TICK = {"ready": 0, "started": 0, "promoted": 0, "backlog": 1259, "asked": 0, "stuck_day": 0, "queued": {},
            "groomwhy": {"system": 528, "started": 306}, "askwhy": {}, "ready_all": 0, "held": {}, "idle_m": 900, "out": {}, "free": 4}

    def test_it_fires_with_no_ready_ticket_and_names_the_top_hold(self):
        (fired,) = watchdog.evaluate([self.TICK])
        self.assertEqual(fired["condition"], "idle")
        self.assertEqual(fired["line"], "No work started for 15 h while 4 writer(s) are free; the lead fills them from the backlog; "
                                        "grooming's top hold: system")

    def test_not_with_no_free_writer_a_start_or_before_two_hours(self):
        self.assertEqual(watchdog.evaluate([dict(self.TICK, free=0)]), [])
        self.assertEqual(watchdog.evaluate([dict(self.TICK, started=1)]), [])
        self.assertEqual(watchdog.evaluate([dict(self.TICK, idle_m=watchdog.IDLE_MINUTES - 1)]), [])
        self.assertEqual(watchdog.evaluate([dict(self.TICK, free=None)]), [], "an older line: not said")

    def test_the_line_carries_free_and_reads_back(self):
        fields = watchdog.fields(self.TICK)
        self.assertIn("free=4", fields)
        raw = dict(f.split("=", 1) for f in fields)
        self.assertEqual(watchdog.parse(raw)["free"], 4)

    def test_the_doctor_files_it_and_the_tick_fixes_it(self):
        (ticket,) = doctor.check_watchdog({"watch_ticks": [self.TICK], "taken_at": fx.ago(minutes=0), "control_repo": "control"})
        self.assertEqual((ticket.key, ticket.lane), ("watchdog:idle", "lead"))
        self.assertTrue(ticket.ticket_title.startswith("Writers stand free and nothing starts ("))
        self.assertTrue(watchdog.idle_fill(900, 4))
        self.assertFalse(watchdog.idle_fill(900, 0))
        self.assertFalse(watchdog.idle_fill(60, 4))
