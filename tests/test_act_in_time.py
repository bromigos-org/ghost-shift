"""Act's order and its end (scripts/act.py `ORDER`, `Actor.run`, `stop_at`; docs/how-it-works.md, "Act stops in time").

2026-12-23: 22 merges, nine minutes of them, stood before six starts; GitHub cut the job at its 25 minutes, and with it the
rest of Act and every step after it. So the starts go first, Act stops five minutes before the job ends, and what it leaves is
in the next plan again, one test a kind."""

import copy
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx
from fake_actor import ActorFixture
from fake_github import ACTIONS_BOT, FakeGitHub

import act
import test_assignment
import test_desk_live
import test_event_tickets
import test_ghost_messages
import test_held_copies
import test_plane
import test_planner
import test_preflight
import test_sizecheck
import test_tracker_items
import ticklimits
from agentlib import config, forgestarts, infrahold, refusedstarts, runtime, schedules

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAST = datetime(2020, 1, 1, tzinfo=timezone.utc)


def quiet(actor, plan):
    with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}), redirect_stdout(io.StringIO()):
        actor.run(plan)


class Order(ActorFixture, unittest.TestCase):
    def began(self, *actions, stop_after=None):
        """The actions Act began, in order; `stop_after`: its time is up after so many."""
        done = []

        def handler(kind):
            def run(a):
                done.append((kind, a.get("issue") or a.get("number") or a.get("id") or (a.get("item") or {}).get("key")))
                self.actor.record(kind, "there", "done")
            return run
        for kind in {a["type"] for a in actions}:
            setattr(self.actor, kind, handler(kind))
        if stop_after is not None:
            self.actor.time_up = lambda: len(done) >= stop_after
        self.plan = {"actions": list(actions)}
        with mock.patch.object(self.actor, "allowance_kept", return_value=""):
            quiet(self.actor, self.plan)
        return done

    def test_the_starts_come_before_the_merges_the_sizes_the_notes_and_the_filing(self):
        order = self.began({"type": "merge", "repo": "app", "issue": 1}, {"type": "size", "repo": "app", "issue": 2}, {"type": "note", "repo": "app", "issue": 3},
                           {"type": "file_tracker_item", "item": {"key": "k"}, "source": "schedule:x"}, {"type": "review", "repo": "app", "issue": 4},
                           {"type": "work", "repo": "app", "issue": 5})
        self.assertEqual([kind for kind, _ in order], ["work", "review", "size", "merge", "note", "file_tracker_item"])

    def test_a_tickets_own_size_line_still_comes_before_its_start(self):
        order = self.began({"type": "work", "repo": "app", "issue": 5}, {"type": "size", "repo": "app", "issue": 6}, {"type": "size", "repo": "app", "issue": 5},
                           {"type": "size", "repo": "site", "issue": 5})
        self.assertEqual(order, [("size", 5), ("work", 5), ("size", 6), ("size", 5)])

    def test_a_pause_said_with_the_plan_is_written_before_any_job_starts(self):
        order = self.began({"type": "schedule", "id": "brief"}, {"type": "choice", "id": "c1", "target": "brief", "kind": "pause"},
                           {"type": "choice", "id": "c2", "target": "", "kind": "yes"}, {"type": "merge", "repo": "app", "issue": 1})
        self.assertEqual([kind for kind, _ in order], ["choice", "schedule", "merge", "choice"])

    def test_an_item_filed_beside_a_move_is_written_before_the_move(self):
        """The move's own line says it is done: with the item left, no later plan would file it."""
        for source, move in (("coordinator:stall", "stall"), ("coordinator:builder", "for_builder"), ("lead:unstick", "unstick"), ("lead:cliwire", "file_plane_ticket")):
            with self.subTest(source):
                self.setUp()
                order = self.began({"type": move, "repo": "app", "number": 5}, {"type": "file_tracker_item", "item": {"key": "k"}, "source": source})
                self.assertEqual([kind for kind, _ in order], ["file_tracker_item", move])

    def test_a_split_begun_is_finished_and_one_not_begun_is_left_whole(self):
        parts = [{"type": "file_tracker_item", "item": {"key": f"parts/{item}/{n}"}, "source": "lead:parts", "request_id": item} for item in ("aa", "bb") for n in (1, 2, 3)]
        order = self.began(*parts, stop_after=1)
        self.assertEqual([key for _, key in order], ["parts/aa/1", "parts/aa/2", "parts/aa/3"])
        self.assertEqual(self.actor.left, {"file_tracker_item": 3})

    def test_the_source_of_a_split_is_the_one_the_planner_writes(self):
        self.assertIn("lead:parts", act.trackeritems.PART_SOURCES)


class Stopping(ActorFixture, unittest.TestCase):
    def test_when_it_stops(self):
        with mock.patch.dict(os.environ, {"JOB_BEGAN": "1766528469"}):
            self.assertEqual(act.stop_at(), datetime.fromtimestamp(1766528469, tz=timezone.utc) + timedelta(minutes=25))
        for unknown in ("", "soon", "17665284690", "-766528469"):
            with self.subTest(unknown), mock.patch.dict(os.environ, {"JOB_BEGAN": unknown}):
                self.assertIsNone(act.stop_at(), "no stop where the start is not known")

    def test_the_tick_notes_its_start_first_of_all_and_cuts_when_act_thinks_it_does(self):
        with open(os.path.join(ROOT, ".github", "workflows", "tick.yml"), encoding="utf-8") as handle:
            job = handle.read().split("\n  tick:\n", 1)[1]
        self.assertEqual(ticklimits.of_file()[0], act.JOB_MINUTES)
        first = job.split("    steps:\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn('echo "JOB_BEGAN=$(date +%s)" >> "$GITHUB_ENV"', first)

    def test_it_takes_nothing_new_says_what_it_left_in_one_line_and_ends_well(self):
        said = []
        self.actor.until, self.actor.say = PAST, said.append
        plan = {"actions": [self.work_action(), {"type": "merge", "repo": "app", "issue": 1, "pr": 2}, {"type": "merge", "repo": "app", "issue": 3, "pr": 4}],
                "next_starts": [self.work_action(issue=8, label_number=8)], "next_reviews": [{"type": "review", "account": 0, "repo": "app", "pr": 9, "sha": "a" * 40}]}
        quiet(self.actor, plan)
        self.assertEqual((self.actor.failed, self.write.log), (0, []))
        self.assertEqual([entry[2] for entry in self.control.did("create_issue")], [runtime.ledger_title("Plan cost", runtime.now())], "only the starts it left, for the shift doctor")
        self.assertEqual(said, ["left for the next plan: Act stops 5 minutes before the job's end, for the steps after it: 2 merge, 1 work"])
        self.assertEqual(plan["actions"][0]["dispatch"], {"state": "not_started", "why": "this round's time was up; the next one plans it again", "cause": "time"})
        self.assertEqual(refusedstarts.causes(plan), {"time": 1})
        line = refusedstarts.line(5, fx.NOW, {"time": 1})
        (entry,) = refusedstarts.entries([fx.comment(line, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual(entry["causes"], {"time": 1})

    def test_before_that_time_and_without_one_nothing_changes(self):
        for until in (None, runtime.now() + timedelta(hours=1)):
            with self.subTest(until):
                self.setUp()
                self.control.limit_wait = 360
                self.actor.until, self.actor.note = until, lambda a: self.actor.record("note", "there", "done")
                quiet(self.actor, {"actions": [{"type": "note", "repo": "app", "number": 1}]})
                self.assertEqual((self.actor.results, self.actor.left, self.control.limit_wait), ([("note", "there", "done")], {}, 360))

    def test_a_wait_for_githubs_allowance_ends_with_acts_time(self):
        self.control.limit_wait = 360
        self.actor.until, self.actor.note = runtime.now() + timedelta(seconds=100), lambda a: None
        quiet(self.actor, {"actions": [{"type": "note", "repo": "app", "number": 1}]})
        self.assertTrue(90 <= self.control.limit_wait <= 100, self.control.limit_wait)

    def test_each_result_is_said_as_it_happens(self):
        said = []
        self.actor.say = said.append
        seen = []
        self.actor.note = lambda a: (seen.append(list(said)), self.actor.record("note", f"app#{a['number']}", "written\nthere"))
        quiet(self.actor, {"actions": [{"type": "note", "repo": "app", "number": n} for n in (1, 2)]})
        self.assertEqual(seen, [[], ["note: app#1: written there"]])
        self.assertEqual(len(said), 2, "and not again at the end")


class Kept(ActorFixture, unittest.TestCase):
    def test_the_merges_behind_the_starts_keep_their_calls(self):
        """They came first until 2026-12-23: a start then took only what they had left."""
        self.write.rate = {"core": {"limit": 5750, "remaining": 0, "reset": int(fx.NOW.timestamp()) + 1800}}
        self.actor.on_now, self.actor.going = set(), lambda plan, now, since: ([], 0, 0, None)

        def least():
            for left in range(0, 5750, 5):
                self.write.rate["core"]["remaining"] = left
                self.actor._new_runs = 0
                if not self.actor.allowance_kept({}, self.work_action()):
                    return left
        with mock.patch.object(runtime, "now", return_value=fx.NOW):
            alone = least()
            self.actor.merges_left = 60
            self.assertGreater(least(), alone)
            self.write.rate["core"]["remaining"] = 0
            self.assertIn(f"{60 * infrahold.MERGE_CALLS} for 60 merges", self.actor.allowance_kept({}, self.work_action()))


class Untold(ActorFixture, unittest.TestCase):
    """What the plan says beforehand of an action that was left is not said to the broker."""

    def test_an_answer_goes_with_its_action(self):
        plan = {"actions": [{"type": "size", "repo": "app", "issue": 1, "request_id": "a" * 32}, {"type": "event_ticket_close", "repo": "app", "issue": 78}],
                "lead_results": [{"request_id": "a" * 32, "rule": "size.whole"}, {"request_id": "b" * 32, "rule": "unstick.gone"}],
                "event_results": [{"key": "e1", "closed": "closed", "ref": "app#78"}, {"key": "e2", "closed": "noted", "ref": "app#79"},
                                  {"key": "e3", "outcome": "started", "ref": "app#78"}]}
        whole = copy.deepcopy(plan)
        self.actor.size = self.actor.event_ticket_close = lambda a: None
        quiet(self.actor, whole)
        self.assertEqual((whole["lead_results"], whole["event_results"]), (plan["lead_results"], plan["event_results"]), "carried out: told")
        self.actor.until = PAST
        quiet(self.actor, plan)
        self.assertEqual([r["request_id"][0] for r in plan["lead_results"]], ["b"])
        self.assertEqual([r["key"] for r in plan["event_results"]], ["e2", "e3"])

    def test_a_call_whose_wrap_up_was_left_waits(self):
        for place in ("github", "forge"):
            with self.subTest(place):
                self.setUp()
                self.actor.until = PAST
                plan = {"actions": [{"type": "schedule", "id": "wrap-up", "call_records": ["rec-a"]}],
                        "meet_results": [{"record": "rec-a", "outcome": "started"}, {"record": "rec-b", "outcome": "started"}]}
                with mock.patch.object(forgestarts.Place, "forge", lambda *_, **__: place == "forge"):
                    quiet(self.actor, plan)
                self.assertEqual([r["outcome"] for r in plan["meet_results"]], ["waiting", "started"])


class ComesBack(unittest.TestCase):
    """A plan, an Act whose time was up at once, and a plan of the same state: the same actions, and nothing written between."""

    def again(self, gh, plan, *kinds, cfg=None):
        def of(p):
            return [{k: v for k, v in a.items() if k != "dispatch"} for a in p["actions"] if a["type"] in kinds]
        first = plan()
        planned = copy.deepcopy(of(first))
        self.assertEqual({a["type"] for a in planned}, set(kinds))
        wrote = len(gh.log)
        actor = act.Actor(cfg or fx.cfg(), gh, gh, "main")
        actor.until = PAST
        with mock.patch.object(actor, "waits_line"), mock.patch.object(actor, "refused_line"):      # (the round's own two lines, on ledgers of their own)
            quiet(actor, first)
        self.assertEqual((len(gh.log), actor.failed), (wrote, 0), actor.results)
        self.assertEqual(sum(actor.left.values()), len(first["actions"]))
        self.assertEqual((actor.tracker_creates, actor.lead_results, actor.choice_outcomes, actor.ask_outcomes), ([], [], [], []))
        self.assertFalse(any(actor.ticket_updates.values()))
        self.assertEqual(of(plan()), planned)
        return first

    def of(self, case):
        """One of the kinds' own test cases, for its state."""
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_file_tracker_item(self):
        case = self.of(test_tracker_items.Planner())
        case.digest(case.wanted(2))
        p = self.again(case.gh, case.plan, "file_tracker_item", cfg=test_tracker_items.cfg())
        self.assertEqual(p["tracker_resend"], [], "nor sent without its line")

    def test_size(self):
        case = self.of(test_sizecheck.Planning())
        p = self.again(case.gh, lambda: case.plan(test_sizecheck.size_request(decision="whole", body=test_sizecheck.answer("whole", reason="One small change."))), "size", "work")
        self.assertEqual(p["lead_results"], [], "the lead's answer stays with the broker, which hands it over again")

    def test_size_and_the_parts_of_its_split(self):
        case = self.of(test_sizecheck.TrackerParts())
        p = self.again(case.gh, lambda: case.plan(test_sizecheck.size_request()), "size", "file_tracker_item", cfg=test_plane.cfg())
        self.assertEqual(p["lead_results"], [])

    def test_work(self):
        case = self.of(test_planner.NewWork())
        case.gh.add_issue("app", 7)
        self.again(case.gh, lambda: test_planner.plan(case.gh), "work")

    def test_review(self):
        case = self.of(test_planner.PullRequests())
        case.green()
        case.gh.add_issue("app", 7, labels=("agent-ready", "agent-working"))
        case.gh.run_ledger(fx.started("app", 7))
        self.again(case.gh, lambda: test_planner.plan(case.gh), "review")

    def test_merge(self):
        case = self.of(test_planner.PullRequests())
        case.green()
        case.gh.add_issue("app", 7, labels=("agent-ready", "agent-working"))
        case.gh.run_ledger(fx.started("app", 7))
        case.verdicts(fx.ledger("app", 7, test_planner.SHA, "approve", "low", engine="gate"))
        self.again(case.gh, lambda: test_planner.plan(case.gh), "merge")

    def test_note(self):
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.trees = {"app": test_preflight.TREE}
        gh.add_issue("app", 7, labels=("agent-ready",))
        gh.items["app"][-1].update(title="Fix the parser", body="The parser drops a line.\n\nRaise the timeout in pytest.ini.")
        self.again(gh, lambda: test_preflight.plan(gh), "note")

    def test_size_landed(self):
        case = self.of(test_held_copies.WhatBecameOfTheOther())
        case.copy(12, 9)
        case.ended(9, "completed")
        self.again(case.gh, case.plan, "size_landed")

    def test_file_plane_ticket(self):
        case = self.of(test_plane.Takes())
        self.again(case.gh, lambda: case.plan(test_plane.item()), "file_plane_ticket", cfg=case.cfg)

    def test_send_ghost_message(self):
        case = self.of(test_ghost_messages.Deciding())
        case.reviews(test_ghost_messages.request([test_ghost_messages.GOOD]))
        self.again(case.gh, lambda: case.plan(doc=test_assignment.document()), "send_ghost_message", cfg=case.cfg)

    def test_schedule(self):
        gh, brief = FakeGitHub(), schedules.parse("morning", test_planner.SCHEDULE.format(when="weekdays 10:00"))
        self.again(gh, lambda: test_planner.plan(gh, schedule_list=[brief]), "schedule")

    def test_an_alerts_and_a_desks_ticket(self):
        for case, waiting, results, kind in ((test_event_tickets.TheTick(), {"tickets": [test_event_tickets.waiting()], "closes": []}, "event_results", "event_tickets_line"),
                                             (test_desk_live.TheTick(), test_desk_live.desk(test_desk_live.waiting()), "desk_results", "desk_tickets_line")):
            with self.subTest(kind):
                self.of(case)
                p = self.again(case.gh, lambda: case.plan(waiting), kind)
                self.assertEqual(p[results], [], "not told recorded: the broker hands it over again")


if __name__ == "__main__":
    unittest.main()
