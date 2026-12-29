"""Evaluate the system: `GET /v1/evaluation` (docs/sessions.md, "Evaluate the
system").

The first part needs only the store's dependencies, the second a Postgres
(SESSIONS_TEST_DSN). The companies, repositories, machines and tickets are made up."""

from __future__ import annotations

import json
import os
import re
import sys
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import evaluation as V  # noqa: E402
import improving as I  # noqa: E402
import mergeline as M  # noqa: E402
import overview as O  # noqa: E402
from agentlib import failcause, handoffnote  # noqa: E402
from test_improving import stepped  # noqa: E402
from test_keeping import carried  # noqa: E402
from test_sessions import DSN  # noqa: E402
from test_stats import REPO_A, Scene, StatsCase  # noqa: E402

UTC = timezone.utc
MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)
T = datetime(2026, 12, 18, 12, tzinfo=UTC)


class CountsTest(unittest.TestCase):
    def test_who_was_at_work_comes_from_the_runs_and_the_limit_from_the_ticks(self):
        # Two runs of an hour, and one whose end nobody told: it counts for the mean of the others.
        work = V.AtWork([(T, T + HOUR), (T + 30 * MINUTE, T + 90 * MINUTE), (T + 2 * HOUR, None)], T + DAY)
        self.assertEqual((work.usual, work.now(T + 45 * MINUTE), work.now(T + 5 * HOUR)), (3600.0, 2, 0))
        # The ticks say 10 of 10 each time: they had just filled the slots, or meant to.
        ticks = [(T, 10, 10, 5, 1), (T + 15 * MINUTE, 10, 10, 9, 0), (T + 2 * HOUR, 10, 10, 0, 0)]
        found = V.slot_hours(ticks, work, T, T + 4 * HOUR)
        # 0:00 to 1:15, an hour of the tick at 0:15 (nobody knows the rest of that gap), then 2:00 to 3:00.
        self.assertEqual((found["known_h"], found["used_h"], found["limit_h"], found["at_work"], found["limit"]), (2.2, 2.8, 22.5, 1.2, 10.0))
        self.assertEqual(found["free_while_ready_h"], 10.8, "12.5 h of slots less 1.75 at work; the free ones at the end had nothing ready")
        self.assertEqual(found["untold"], 1)

    def test_no_reading_is_not_a_zero(self):
        idle, blind = V.AtWork([], T), V.AtWork([(T, None)], T + DAY)
        found = V.slot_hours([(T, None, None, 3, 0)], idle, T, T + HOUR)
        self.assertEqual((found["known_h"], found["used_h"], found["free_while_ready_h"], found["at_work"]), (0.0, None, None, None))
        self.assertEqual(V.slot_hours([(T, 3, 8, 3, 0)], idle, T, T + HOUR)["at_work"], 0.0, "no run and a tick that says so: a real zero")
        self.assertIsNone(V.slot_hours([(T, 3, 8, 3, 0)], blind, T, T + HOUR)["at_work"], "runs, and no end told of any: not known")
        self.assertIsNone(blind.now(T + HOUR))
        long = V.AtWork([(T, T + 8 * HOUR)], T + DAY)
        self.assertEqual((long.usual, long.untold), (8 * 3600.0, []), "a run with its fix rounds can take that long")
        late = V.AtWork([(T, T + HOUR), (T, T + 3 * DAY)], T + 4 * DAY)
        self.assertEqual((late.usual, late.now(T + DAY), len(late.untold)), (3600.0, 0, 1), "an end told days late is no length")
        hours = V.by_hour([(T, 3, 8, 1, 1), (T + 20 * MINUTE, 5, 8, 1, 2)], V.AtWork([(T, T + 15 * MINUTE)], T + 30 * MINUTE), T + 30 * MINUTE,
                          [T - HOUR, T, T + 5 * MINUTE, T + 6 * MINUTE, T + 7 * MINUTE])
        self.assertEqual((len(hours), hours[-1]["at_work"], hours[-1]["limit"], hours[-1]["started"], hours[-1]["partial"]), (25, 0.5, 8, 4, True),
                         "the runs that began, not the 3 the ticks said")
        self.assertEqual((hours[0]["at_work"], hours[0]["started"]), (None, None))

    def test_an_end_goes_with_the_start_before_it_on_the_same_ticket(self):
        rows = [("a", "end", T, "lost"), ("a", "start", T + HOUR, None), ("a", "start", T + 2 * HOUR, None), ("a", "handover", T + 3 * HOUR, None),
                ("a", "end", T + 4 * HOUR, "published"), ("a", "end", T + 5 * HOUR, "cap"), ("a", "start", T + 6 * HOUR, None), ("b", "end", T + 7 * HOUR, "quota")]
        runs, loose = V.paired(rows)
        self.assertEqual(runs, [["a", T + HOUR, None, None, T + 2 * HOUR], ["a", T + 2 * HOUR, T + 4 * HOUR, "published", None], ["a", T + 6 * HOUR, None, None, None]],
                         "one whose end nobody told, one a hand-over went on with, one still open: another ticket's end is not its own")
        self.assertEqual(loose, [(T, "lost"), (T + 5 * HOUR, "cap"), (T + 7 * HOUR, "quota")])

    def test_the_way_times_each_step_from_the_one_before(self):
        none = (None,) * 7
        rows = [(T, T + HOUR, T + 3 * HOUR) + none[3:], (None, T + HOUR) + none[2:], (T + 2 * HOUR, T + HOUR) + none[2:]]
        found = {r["step"]: r for r in V.funnel(rows, T, T + DAY)}
        self.assertEqual((found["started"]["count"], found["started"]["timed"], found["started"]["p50_s"]), (3, 1, 3600),
                         "one never seen ready, one ready again after its start: counted, not timed")
        self.assertEqual((found["change"]["count"], found["change"]["p50_s"], found["ready"]["timed"]), (1, 7200, None))
        self.assertEqual((found["live"]["count"], found["live"]["p50_s"]), (0, None))
        self.assertEqual(V.funnel(rows, T + 2 * HOUR, T + DAY)[1]["count"], 0, "a first outside the window is not in it")

    def test_how_runs_ended(self):
        runs = [(T, "quota", 7200.0), (T, "quota", None), (T, "published", 3600.0), (T - DAY, "cap", 60.0), (T, "no_end", None)]
        found = V.run_ends(runs, T - HOUR, T + HOUR)
        self.assertEqual([(r["how"], r["runs"], r["hours"], r["timed"], r["gave"]) for r in found],
                         [("quota", 2, 2.0, 1, False), ("published", 1, 1.0, 1, True), ("no_end", 1, None, 0, False)])
        self.assertLessEqual(set(handoffnote.STOP_WORDS), set(V.RUN_WORDS), "every way the ledgers say a run stopped has words here")
        self.assertLessEqual(set(V.CLOSER), set(failcause.CAUSES.values()), "a closer reason is one the engine writes")
        self.assertLessEqual(set(V.CLOSER.values()), set(V.RUN_WORDS))

    def test_the_next_unlocks_never_rank_a_slot_against_a_wait(self):
        ticket = {"title": "Publish waits"}
        part = {"tickets": {"hours.publish": ticket}}
        runs = [{"how": h, "words": h, "gave": h == "published", "runs": 2, "hours": n} for h, n in (("published", 90.0), ("quota", 9.0), ("review", 4.0), ("no_end", None))]
        found = V._unlocks(part, runs, {"free_while_ready_h": 6.0}, {"publish": 400.0, "merge": 50.0, "pin": 0.0})
        self.assertEqual([(o["key"], o["ticket"]) for o in found["next"]], [("runs.quota", None), ("slots.free", None), ("hours.publish", ticket)])
        self.assertEqual([o["key"] for o in found["all"]], ["hours.publish", "hours.merge", "runs.quota", "slots.free", "runs.review"])
        few = V._unlocks(part, [], {"free_while_ready_h": None}, {"publish": 4.0, "merge": 5.0, "pin": 6.0, "roll": 1.0})
        self.assertEqual([o["key"] for o in few["next"]], ["hours.pin", "hours.merge", "hours.publish"])
        many = V._unlocks(part, runs[1:3], {"free_while_ready_h": 6.0}, {"publish": 0.0})
        self.assertEqual([o["key"] for o in many["next"]], ["runs.quota", "slots.free", "runs.review"])


class FakeLab:
    line_company = "example-co"
    orgs = {"example-org": "example-co", "other-org": "other-co"}

    def __init__(self, down=(), midnight=None):
        self.down, self.midnight, self.asked = down, midnight, []

    def fetch(self, query, at):
        self.asked.append(query)
        if any(word in query for word in self.down):
            raise OSError("down")
        row = lambda value, **metric: {"metric": metric, "value": [0, str(value)]}  # noqa: E731
        if "merge_queue_merged_total" in query:
            return [row(5.02, repo="app"), row(2, repo="app:forge"), row("NaN", repo="lab")]
        if "merge_queue_main_landed_total" in query:
            return [row(1, repo="example-org/app"), row(3, repo="example-org/lab")]
        if query == "kube_node_info":
            return [row(1, node="big-one", internal_ip="192.0.2.7")]
        if "node_cpu_seconds_total" in query:
            return [row(0.5, instance="192.0.2.7:9100"), row(0.1, instance="192.0.2.9:9100"), row(0.2, instance="192.0.2.8:9100", host="small-one")]
        if "node_memory" in query:
            return [row(0.25, instance="192.0.2.7:9100")]
        if "gha_job_execution_duration_seconds_sum" in query:
            named = lambda job, hours, repo="engine": row(hours * 3600, organization="example-org", repository=repo, job_name=job)  # noqa: E731
            return [named("Agent", 2), named("Prepare", 0.5), named("Tests (sandbox, no credentials)", 1), named("Unit tests", 40),
                    named("Prepare", 30, "app")]
        return [row(0.75, node="big-one")]


class LabTest(unittest.TestCase):
    def test_the_line_counts_both_mains_and_nothing_twice(self):
        self.assertEqual(V._line(FakeLab(), [(T - DAY, T)], T), {T - DAY: {"app": 6, "lab": 3}})
        lab = FakeLab(down=("merged_total",))
        self.assertIsNone(V._line(lab, [(T - 2 * DAY, T - DAY), (T - DAY, T)], T))
        self.assertEqual(len(lab.asked), 1, "a lab that is away is asked once")

    def test_where_the_hours_of_the_places_went(self):
        lab = FakeLab()
        self.assertEqual(V._job_hours(lab, "example-co", T, T + 4 * HOUR), (2.0, 1.5), "a repository with no ghosts, and other jobs, are left out")
        self.assertIn('organization=~"example-org"}[14400s]', lab.asked[-1])
        self.assertIsNone(V._job_hours(lab, "example-two", T, T + HOUR), "no organization of that company")
        self.assertIsNone(V._job_hours(FakeLab(down=("gha_job",)), "example-co", T, T + HOUR))
        # Two runs of three hours in four, of two places; the ticks cover all of it.
        work = V.AtWork([(T, T + 3 * HOUR), (T, T + 3 * HOUR)], T + DAY)
        ticks = [(T + n * HOUR, 2, 2, 5, 0) for n in range(4)]
        slots = V.slot_hours(ticks, work, T, T + 4 * HOUR)
        self.assertEqual(V.places(slots, work, (2.0, 1.5), T, T + 4 * HOUR),
                         {"places_h": 8.0, "held_h": 6.0, "ghost_h": 2.0, "other_steps_h": 1.5, "waiting_machine_h": 2.5, "empty_ready_h": 2.0, "empty_h": 0.0})
        self.assertIsNone(V.places(slots, work, None, T, T + 4 * HOUR)["waiting_machine_h"], "no lab: not known, never zero")
        self.assertIsNone(V.places(V.slot_hours([], work, T, T + HOUR), work, (1.0, 1.0), T, T + HOUR))

    def test_the_jobs_of_a_work_run_are_the_workflows(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), ".github", "workflows", "work.yml")) as file:
            jobs = file.read().split("\njobs:\n")[1]
        self.assertEqual(set(re.findall(r"^    name: (.+)$", jobs, re.M)), set(V.WORK_JOBS))

    def test_a_machine_with_only_an_address_is_left_out(self):
        found = V._machines(FakeLab(), T)
        self.assertEqual(found["machines"], [{"name": "big-one", "cpu": 0.5, "memory": 0.25, "cpu_booked": 0.75, "memory_booked": 0.75},
                                             {"name": "small-one", "cpu": 0.2, "memory": None, "cpu_booked": None, "memory_booked": None}])
        self.assertNotIn("192.0.2", json.dumps(found))
        self.assertEqual(V._machines(FakeLab(down=("kube_node_info",)), T)["state"], "unavailable")


class WhoLandedTest(unittest.TestCase):
    def test_a_part_is_never_told_as_the_whole(self):
        whole = {"repo": "example-org/app", "merges": [{"at": 100, "by": "someone", "number": 7}, {"at": None, "by": "x"}, "x"]}
        reader = lambda said: M.Reader("http://queue:9100/line", "example-co", fetch_landed=lambda: said)  # noqa: E731
        found = reader({"schema": 1, "repos": [whole]}).landed(T)
        self.assertEqual(found, {"app": {"merges": [(datetime(1970, 1, 1, 0, 1, 40, tzinfo=UTC), "someone", False, 7)], "behind": False}})
        for said in ({"schema": 1, "repos": [whole, {"repo": "example-org/lab", "merges": None}]}, {"schema": 2, "repos": [whole]}, {"schema": 1, "repos": []}, [], None):
            self.assertIsNone(reader(said).landed(T), said)

    def test_a_queue_too_old_for_it_is_asked_once_a_minute(self):
        asked = []

        def fetch():
            asked.append(1)
            raise OSError("404")
        reader = M.Reader("http://queue:9100/line", "example-co", fetch_landed=fetch)
        self.assertEqual([reader.landed(T), reader.landed(T + timedelta(seconds=30)), reader.landed(T + MINUTE)], [None, None, None])
        self.assertEqual(len(asked), 2)
        with unittest.mock.patch.object(M.Reader, "_fetch", return_value={}) as real:
            M.Reader("http://queue:9100/line", "example-co").landed(T)
        self.assertEqual(real.call_args[0][0], "http://queue:9100/landed")


def tick(at, in_use, capacity, ready, started, run):
    payload = {"run_id": run, "at": O.iso(at), "ok": True, "slots": {"in_use": in_use, "capacity": capacity}, "runners": [], "ready": ready, "started": started}
    return {"type": "fleet.tick", "session": {"anchor": "wakes:engine", "kind": "wakes", "title": "The engine's ticks"}, "occurred_at": O.iso(at),
            "actor": {"kind": "planner", "id": "tick"}, "source": {"adapter": "wakes", "key": f"wakes/tick/{run}/fleet"}, "class": "index", "payload": payload}


def ended(scene, issue, at, outcome, run, reason=None):
    """As the tick sends it: under the work run's own id, which is never the id of its start (the tick's that wrote that)."""
    run += 7000
    return scene.event("attempt.finished", issue, at, {"outcome": outcome, "workflow": "work", **({"stop_reason": reason} if reason else {})}, attempt={"native": f"ghrun:{run}"})


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class EvaluationTest(StatsCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now, a = cls.now, Scene(cls.example, REPO_A, "app")
        cls.a, was = a, now - 30 * HOUR
        state = lambda issue, at, phrase: a.state(issue, at, "waiting", phrase)  # noqa: E731
        events = [
            # 1: the whole way inside the last day.
            state(1, now - 20 * HOUR, "Queued: starts when a ghost is free"), a.ghost(1, now - 19 * HOUR, "gatekeeper"), a.start(1, now - 19 * HOUR, run=1),
            ended(a, 1, now - 17 * HOUR, "published", 1), a.verdict(1, now - 16 * HOUR, "request_changes", sha="a"),
            a.verdict(1, now - 14 * HOUR, "approve", sha="b"), stepped(a, 1, now - 13 * HOUR, "merge"), a.pr(1, now - 11 * HOUR, 101),
            stepped(a, 1, now - 11 * HOUR, "publish"), stepped(a, 1, now - 7 * HOUR, "live"),
            # 2: a run that ran out of its plan, and one nobody ever heard the end of.
            a.start(2, now - 10 * HOUR, run=2), ended(a, 2, now - 7 * HOUR, "quota", 2), a.start(2, now - 7 * HOUR, mode="restart", run=3),
            # 3: the day before: started, and called off after two hours.
            a.start(3, was, run=4), a.event("attempt.cancelled", 3, was + 2 * HOUR, {"reason": "its ticket closed", "workflow": "work"}, attempt={"native": "ghrun:7004"}),
            # 6: two days ago, finished work no reviewer had room for: its reason is closer than "lost".
            a.start(6, now - 50 * HOUR, run=7), ended(a, 6, now - 49 * HOUR, "lost", 7, failcause.CAUSES["plans_spent"]),
            # 7: three days ago: two starts whose ends nobody told. The feed showed the first gone after 20 minutes, a run that waits
            # for a machine or was not found is not gone; the second had no word but its ticket's next start, called off at once.
            a.start(7, now - 72 * HOUR, run=8), state(7, now - 72 * HOUR + 2 * MINUTE, "Queued: read before the start"),
            state(7, now - 72 * HOUR + 10 * MINUTE, "No active workflow observed"), state(7, now - 72 * HOUR + 15 * MINUTE, "Queued · awaiting runner"),
            state(7, now - 72 * HOUR + 20 * MINUTE, "Workflow finished · awaiting next plan"), a.start(7, now - 71 * HOUR, run=9), a.start(7, now - 70 * HOUR, run=10),
            a.event("attempt.cancelled", 7, now - 70 * HOUR, {"reason": "its dispatch failed", "workflow": "work"}, attempt={"native": "ghrun:7010"}),
            # 4: a review's run is no work run. 5: long before both windows, so both are known.
            a.start(4, now - 5 * HOUR, mode="review", run=5), a.start(5, now - 40 * DAY, run=6), ended(a, 5, now - 40 * DAY + HOUR, "published", 6),
            tick(was, 2, 8, 0, 0, 900), tick(now - 60 * MINUTE, 6, 8, 5, 2, 901), tick(now - 40 * MINUTE, 8, 8, 5, 2, 902), tick(now - 10 * MINUTE, 7, 8, 1, 1, 903),
        ]
        headers = {"authorization": f"Bearer {cls.tokens['writer_broker']}", "session-tenant": "example-co"}
        status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.1", json.dumps({"schema": 1, "events": events}).encode())
        assert status == 200 and all(r["status"] == "appended" for r in answer["receipts"]), answer
        mark = '<!-- improving {"metric": "hours.publish", "before": 300.0, "week_to": "' + O.iso(now - DAY) + '"} -->'
        with cls.pool.connection() as conn, conn.transaction():
            O.as_tenant(conn, cls.example.id)
            conn.execute("INSERT INTO ticket_text (tenant_id, session_id, run_id, title, body, sha256, created_at) VALUES (%s, %s, 1, %s, %s, %s, %s)",
                         (cls.example.id, a.sid(2), "Publish waits", "Why: the publish holds merged work.\n\n" + mark, "0" * 64, now - DAY))

    def one(self, path="/v1/evaluation?companies=example-co"):
        status, answer = self.get(path)
        self.assertEqual(status, 200, answer)
        (found,) = answer["by_company"]
        return found, answer

    def test_the_way_from_ready_to_live(self):
        found, _answer = self.one()
        day = {r["step"]: (r["count"], r["p50_s"]) for r in found["funnel"]["day"]["now"]}
        self.assertEqual(day, {"ready": (1, None), "started": (2, 3600), "change": (1, 7200), "reviewed": (1, 3600), "approved": (1, 7200),
                               "landed": (1, 3 * 3600), "live": (1, 4 * 3600)})
        before = {r["step"]: r["count"] for r in found["funnel"]["day"]["before"]}
        self.assertEqual((before["started"], before["landed"]), (1, 0), "the day before: 3's start, and a real zero")

    def test_the_runs_by_how_they_ended_and_what_they_had_cost(self):
        found, _answer = self.one()
        self.assertEqual({r["how"]: (r["runs"], r["hours"]) for r in found["runs"]["day"]["now"]}, {"published": (1, 2.0), "quota": (1, 3.0), "no_end": (1, None)})
        self.assertEqual({r["how"]: (r["runs"], r["hours"]) for r in found["runs"]["day"]["before"]}, {"cancelled": (1, 2.0)})
        week = {r["how"]: (r["runs"], r["hours"], r["gave"]) for r in found["runs"]["week"]["now"]}
        self.assertEqual((week["reviewers"], "lost" in week), ((1, 1.0, False), False), "no reviewer had room: not a lost run")
        self.assertEqual(week["no_end"], (3, None, False), "each run once: one with an end is never one without")
        self.assertEqual(found["changes"]["day"]["lost_run_h"], {"now": 3.0, "before": 2.0, "good": "down", "moved": "worse"})

    def test_who_was_at_work(self):
        found, _answer = self.one()
        work = found["at_work"]
        self.assertEqual((work["state"], work["now"], work["limit"], work["ready"]), ("ok", 0, 8, 1), "the ticks said 7: nobody's run was open")
        # Told: 2, 3, 2 and 1 hours and one called off at once; shown by the feed or the next start: 20 minutes and an hour.
        self.assertEqual((work["usual_run_s"], work["day"]["now"]["untold"], work["week"]["now"]["untold"]), (4800, 1, 3))
        self.assertEqual((work["day"]["now"]["known_h"], work["day"]["now"]["used_h"], work["day"]["now"]["free_while_ready_h"]), (1.0, 0.0, 6.7))
        self.assertEqual(work["day"]["before"]["at_work"], 1.0, "one run in the hour the tick covers")
        self.assertEqual(len(work["hours"]), 25)

    def test_waiting_and_the_unlocks_with_the_ticket_the_check_filed(self):
        found, _answer = self.one()
        self.assertEqual(found["waiting"]["day"]["now"], {"review": 0.0, "merge": 2.0, "pin": 0.0, "roll": 0.0, "publish": 4.0})
        self.assertEqual([(o["key"], o["hours"]) for o in found["unlocks"]["next"]], [("slots.free", 6.7), ("runs.quota", 3.0), ("hours.publish", 4.0)])
        self.assertIsNone(found["unlocks"]["next"][0]["ticket"])
        self.assertEqual(found["unlocks"]["next"][2]["ticket"]["title"], "Ticket 2 of app")

    def test_landed_by_the_ghosts_and_what_is_not_known_says_so(self):
        found, answer = self.one()
        self.assertEqual(sum(d["ghosts"] for d in found["landed"]["days"]), 1)
        self.assertTrue(all(d["builders"] is None and d["updates"] is None and d["others"] is None for d in found["landed"]["days"]))
        self.assertTrue(found["landed"]["others_split"]["reason"])
        self.assertIsNone(found["landed"]["others_split"]["repos"], "nobody else was counted anywhere")
        self.assertEqual((found["machines"]["state"], bool(found["machines"]["reason"])), ("unavailable", True))
        self.assertTrue(answer["plans"] and all("windows" in p for p in answer["plans"]))

    def test_the_line_and_the_machines_are_the_lines_company_alone(self):
        requests = lambda _tenant, _role: []  # noqa: E731
        answer = V.evaluation(self.pool, [(self.example, "owner"), (self.quiet, "owner")], self.now, requests, S.STALE_AFTER_SECONDS, FakeLab())
        mine, quiet = answer["by_company"]
        today = mine["landed"]["days"][-1]
        self.assertEqual((today["others"], today["builders"], today["updates"]), (9 - today["ghosts"], None, None))
        self.assertIn("does not say who", mine["landed"]["others_split"]["reason"])
        self.assertEqual(mine["landed"]["others_split"]["repos"], ["app", "lab"], "the repositories the line's counter names")
        self.assertEqual(mine["machines"]["machines"][0]["name"], "big-one")
        self.assertEqual((mine["places"]["day"]["now"]["places_h"], mine["places"]["day"]["now"]["empty_ready_h"]), (8.0, 6.7))
        self.assertEqual((quiet["state"], "machines" in quiet), ("unavailable", False))

    def test_ghosts_builders_and_updates_are_told_apart(self):
        at = lambda back: (self.now - back).timestamp()  # noqa: E731
        merge = lambda back, by, number, engine=False: {"at": at(back), "by": by, "number": number, "engine": engine}  # noqa: E731
        said = {"schema": 1, "repos": [
            {"repo": "example-org/app", "behind": False, "merges": [
                merge(11 * HOUR, "the-line[bot]", 101, True),    # the ledgers have it: counted once
                merge(11 * HOUR, "the-line[bot]", 104, True),    # they were not told of this one
                merge(11 * HOUR, "someone", 102), merge(11 * HOUR, "someone", None), merge(11 * HOUR, "updater[bot]", 103), merge(60 * DAY, "someone", 1)]},
            {"repo": "example-org/lab", "behind": True, "merges": [merge(11 * HOUR, "someone", 101)]}]}
        line, lab = M.Reader("http://queue/line", "example-co", fetch_landed=lambda: said), FakeLab()
        answer = V.evaluation(self.pool, [(self.example, "owner"), (self.quiet, "owner")], self.now, lambda *_: [], S.STALE_AFTER_SECONDS, lab, line)
        landed = answer["by_company"][0]["landed"]
        total = lambda key: sum(d[key] for d in landed["days"])  # noqa: E731
        self.assertEqual((total("ghosts"), total("builders"), total("updates"), total("others")), (2, 3, 1, 4))
        self.assertEqual(landed["others_split"], {"state": "ok", "repos": ["app", "lab"], "behind": ["lab"]})
        self.assertFalse([q for q in lab.asked if "merge_queue" in q], "the counter is not asked when the names are known")

    def test_a_company_with_nothing_and_a_bad_question(self):
        found, _answer = self.one("/v1/evaluation?companies=quiet-co")
        self.assertEqual(found["state"], "unavailable")
        self.assertEqual(self.get("/v1/evaluation?days=7")[0], 400)
        self.assertEqual(self.reader.handle("GET", "/v1/evaluation", {}, "192.0.2.2")[0], 401)
        status, answer = self.svc("/v1/svc/evaluation?companies=example-co")
        self.assertEqual((status, answer["by_company"][0]["state"]), (200, "ok"))

    def test_a_window_older_than_the_record_is_not_known(self):
        young = Scene(self.night, 78, "night")
        self.receipts([young.start(1, self.now - 3 * HOUR)], tenant="night-block")
        found, _answer = self.one("/v1/evaluation?companies=night-block")
        self.assertIsNone(found["funnel"]["day"]["before"])
        self.assertEqual(found["changes"]["day"]["started"], {"now": 1, "before": None, "good": "up", "moved": None})
        self.assertEqual(found["at_work"]["state"], "unavailable")

    def test_every_figure_says_what_it_is(self):
        found, _answer = self.one()
        for block in ("landed", "at_work", "funnel", "runs", "waiting", "held", "unlocks"):
            self.assertTrue(found[block]["basis"], block)
        self.assertEqual([s["step"] for s in found["funnel"]["steps"]], [k for k, _l, _b in V.STEPS])
        self.assertEqual(set(found["waiting"]["week"]["now"]), set(I.STUCK_STEPS))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class GoneTest(StatsCase):
    def waits(self):
        answer = V.evaluation(self.pool, [(self.example, "owner")], self.now, lambda *_: [], S.STALE_AFTER_SECONDS)
        return {k: v for k, v in answer["by_company"][0]["waiting"]["day"]["now"].items() if v}

    def test_a_wait_ends_when_its_ticket_leaves_the_feed(self):
        now, a = self.now, Scene(self.example, REPO_A, "app")
        names = lambda *numbers: [a.sid(n) for n in numbers]  # noqa: E731
        self.receipts([stepped(a, 1, now - 20 * HOUR, "review"), stepped(a, 2, now - 20 * HOUR, "merge"), stepped(a, 3, now - 20 * HOUR, "review"),
                       stepped(a, 4, now - 20 * HOUR, "publish"), carried(names(1, 2, 3, 4), now - 15 * HOUR), carried(names(3), now - 2 * HOUR)], tenant="example-co")
        self.assertEqual(self.waits(), {"review": 40.0, "merge": 20.0, "publish": 20.0}, "one list without it says nothing yet")
        self.receipts([carried(names(3), now - HOUR)], tenant="example-co")
        self.assertEqual(self.waits(), {"review": 25.0, "merge": 5.0, "publish": 20.0},
                         "1 and 2 waited until the feed last had them; 3 still does; a merged change waits on, in the feed or not")


if __name__ == "__main__":
    unittest.main()
