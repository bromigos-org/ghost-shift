"""What VECTOR asked for, on the tick's side (agentlib/vectorasks.py;
docs/lead.md, "What VECTOR asks for, and who does it"): it changes the order,
passes no check, and each ask gets one plain answer."""

import inspect
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import test_groom as tg  # noqa: E402
import test_unstick as tu  # noqa: E402
import test_work_order_tick as wt  # noqa: E402
import test_plane as tp  # noqa: E402
import tickets_tick  # noqa: E402
import plan as plan_mod  # noqa: E402
from agentlib import groom, markers, planner, vectorasks, workorder  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402
import fake_github as fx  # noqa: E402
from fake_github import BOT, NOW  # noqa: E402

ID = "vra_" + "a" * 24
OTHER = "vra_" + "b" * 24
READ = vectorasks.read


def ask(ref, move="start", id_=ID, hours=0.1, **more):
    return {"id": id_, "move": move, "ref": ref, "asked_at": markers.iso(NOW - timedelta(hours=hours)), **more}


class Shape(unittest.TestCase):
    def test_only_an_ask_of_its_shape_is_read(self):
        good = ask("ACME-3")
        bad = [None, dict(good, id="x"), dict(good, move="stop"), dict(good, ref="acme/3"), dict(good, asked_at=None), {}]
        self.assertEqual([a["ref"] for a in vectorasks.read({"asks": [*bad, good]})], ["ACME-3"])
        self.assertEqual(vectorasks.read({"asks": [ask("GS-4", "unstick", card="../x")]})[0]["card"], "")
        for nothing in (None, {}, [], {"asks": None}, {"asks": "x"}):
            self.assertEqual(vectorasks.read(nothing), [])


class Order(unittest.TestCase):
    def test_after_a_persons_word_and_before_the_rest(self):
        F = workorder.Facts
        facts = {f.ref: f for f in (F("A-1", harm=True), F("A-2", first=True), F("A-3", due="2026-12-23", size="L"), F("A-4", vector=1), F("A-5", vector=0),
                                    F("A-6", priority="urgent"), F("A-7", filler=True), F("A-8", filler=True, vector=2))}
        for score in (None, lambda ref: 5):
            order = workorder.Order("2026-12-22", facts, {}, score=score)
            self.assertEqual([f.ref for f in sorted(facts.values(), key=order.key)], ["A-1", "A-2", "A-3", "A-5", "A-4", "A-8", "A-6", "A-7"])
            self.assertIn("VECTOR asked for it now", order.why(facts["A-5"]))

    def test_what_an_asked_ticket_waits_on_goes_with_it(self):
        facts = {ref: workorder.Facts(ref, vector=v) for ref, v in (("A-1", None), ("A-2", 0), ("A-3", None))}
        order = workorder.Order("2026-12-22", facts, {"A-2": ["A-3"]})
        self.assertEqual(sorted(facts, key=lambda r: order.key(facts[r]))[-1], "A-1")
        self.assertIn("one VECTOR asked for now", order.why(facts["A-3"]))


def asked(case, *asks):
    """VECTOR's asks for every plan the case makes from here on."""
    found = READ({"asks": list(asks)})
    patch = mock.patch.object(planner.vectorasks, "read", return_value=found)
    patch.start()
    case.addCleanup(patch.stop)


def outcomes(plan) -> dict:
    return {o["id"]: (o["result"], o["line"]) for o in plan["ask_outcomes"]}


class Promotion(wt.Tick):
    ONE = tg.pol(tg.GROOM.replace("per_tick: 2", "per_tick: 1"))

    def test_grooming_takes_the_asked_ticket_first_and_says_nothing_until_a_ghost_starts(self):
        rows = [tg.row(21, priority="urgent"), tg.row(22, name="Keep the last line of file 22")]
        self.assertEqual(self.refs(self.plan(*rows, policy=self.ONE)), ["ACME-21"])
        asked(self, ask("ACME-22"))
        plan = self.plan(*rows, policy=self.ONE)
        self.assertEqual((self.refs(plan), outcomes(plan)), (["ACME-22"], {}))

    def test_a_ticket_grooming_may_not_start_is_not_started_and_why_is_said(self):
        rows = [tg.row(21, description_html=tg.GOOD.replace("Repository: app. ", "")), tg.row(22, labels=["needs-owner"]),
                tg.row(23, description_html=tg.GOOD.replace("A ghost fixes the parser", "A ghost buys a parser licence for $40 and fixes the parser"))]
        ids = ["vra_" + c * 24 for c in "123"]
        asked(self, *(ask(f"ACME-{21 + n}", id_=i) for n, i in enumerate(ids)))
        plan = self.plan(*rows)
        self.assertEqual(self.refs(plan), [])
        said = outcomes(plan)
        self.assertEqual({said[i][0] for i in ids}, {"refused"})
        self.assertEqual(said[ids[0]][1], "It can't start now: names no repository, or several, and the lead is asked to name it or split it, "
                                          "one part per repository")
        self.assertEqual(said[ids[2]][1], "It can't start now: is the owner's to decide")

    def test_every_reason_grooming_can_leave_a_ticket_with_has_words(self):
        """An answer VECTOR and the owner read never shows a reason's own name."""
        reasons = set(re.findall(r'\bcount\("([a-z-]+)"\)', inspect.getsource(planner._Planner.groom)))
        self.assertGreater(len(reasons), 20)
        self.assertEqual(reasons - set(groom.REASON_WORDS) - set(vectorasks.MORE_WORDS), set())

    def test_one_that_waits_for_room_stays_asked_for(self):
        asked(self, ask("ACME-21"), ask("ACME-22", id_=OTHER))
        plan = self.plan(tg.row(21), tg.row(22, name="Keep the last line of file 22"), policy=self.ONE)
        self.assertEqual((self.refs(plan), outcomes(plan)), (["ACME-21"], {}))


class ReadyIssue(wt.Tick):
    ready = wt.StartLine.ready
    started = wt.StartLine.started

    def test_a_ready_ticket_asked_for_starts_first_and_carries_the_ask(self):
        self.ready(7, 8, 9)
        asked(self, ask("ACME-9"))
        rows = [dict(tg.row(n), state={"name": "In Progress", "group": "started"}, description_html=None) for n in (7, 8, 9)]
        plan = self.plan(*rows)
        works = [a for a in plan["actions"] if a["type"] == "work"]
        self.assertEqual((works[0]["issue"], works[0]["vector_ask"]), (509, ID))
        self.assertIn("VECTOR asked for it now", works[0]["why_next"])
        self.assertFalse([a for a in works[1:] if "vector_ask" in a])
        self.assertEqual(outcomes(plan), {}, "Act says it, once the run exists")


    def test_a_ticket_only_marked_working_is_not_said_to_have_started(self):
        self.ready(7)
        self.gh.items["app"][-1]["labels"].append({"name": "agent-working"})
        self.gh.events[("app", 507)].append(fx.labeled("agent-working", actor=BOT, at=fx.ago(minutes=3)))
        asked(self, ask("ACME-7"))
        row = dict(tg.row(7), state={"name": "In Progress", "group": "started"}, description_html=None)
        plan = self.plan(row)
        self.assertEqual(([a for a in plan["actions"] if a["type"] == "work"], outcomes(plan)), ([], {}), "its run is not here yet: the ask stays open")


class TheLeadsLane(wt.Tick):
    def test_what_vector_asked_the_lead_to_decide_is_listed_first_before_urgent_ones(self):
        rows = [tg.row(100 + n, labels=["for:lead"], created_at=fx.ago(days=20 - n), **({"priority": "urgent"} if n == 5 else {})) for n in range(14)]
        asked(self, ask("ACME-113", "decide"))
        queue = self.plan(*rows)["lead_queue"]
        self.assertEqual((queue[0]["ask"], [e["key"] for e in queue]), (ID, [f"plane/{tp.uid(n)}" for n in (113, 105, 100, 101, 102, 103, 104, *range(106, 113))]))

    def test_an_ask_is_on_the_list_when_not_every_card_fits(self):
        """A company that counts its lead's decisions, and a list too long for the feed: what VECTOR asked for stays on it."""
        rows = [tg.row(100 + n, labels=["for:lead"], created_at=fx.ago(days=20 - n)) for n in range(14)]
        asked(self, ask("ACME-113", "decide"))
        with mock.patch.object(planner._Planner, "triage_left", lambda self, policy: 1):
            self.assertEqual([e["key"] for e in self.plan(*rows)["lead_queue"]], [f"plane/{tp.uid(113)}"])
        with mock.patch.object(planner, "LEAD_QUEUE_BYTES", 3000):
            queue = self.plan(*rows)["lead_queue"]
        self.assertTrue(queue[0]["key"] == f"plane/{tp.uid(113)}" and len(queue) < 14, len(queue))
        asked(self, ask("ACME-113", "decide", hours=2), ask("ACME-112", "decide", OTHER, hours=2))
        with mock.patch.object(planner._Planner, "triage_left", lambda self, policy: 1):
            plan = self.plan(*rows)
        self.assertEqual((len(plan["lead_queue"]), outcomes(plan)), (1, {}), "the other waits for the next tick, not refused")

    def test_several_asks_come_in_vectors_order_not_the_trackers(self):
        rows = [tg.row(100 + n, labels=["for:lead"], created_at=fx.ago(days=20 - n)) for n in range(14)]
        asked(self, ask("ACME-113", "decide"), ask("ACME-105", "decide", OTHER))
        self.assertEqual([e["key"] for e in self.plan(*rows)["lead_queue"]][:3], [f"plane/{tp.uid(n)}" for n in (113, 105, 100)])

    def test_nothing_to_decide_is_said_after_an_hour_and_merged_work_at_once(self):
        rows = [tg.row(21), tg.row(22, labels=["shipping:pin"])]
        asked(self, ask("ACME-21", "decide", hours=0.5), ask("ACME-22", "unstick", OTHER))
        self.assertEqual(outcomes(self.plan(*rows)), {OTHER: ("refused", "Its change is merged and waits to go live. The Lead has no way to speed that up.")})
        asked(self, ask("ACME-21", "decide", hours=2))
        self.assertEqual(outcomes(self.plan(*rows))[ID][0], "refused")


class Stopped(tu.Planned):
    def test_a_plan_that_left_a_list_for_the_next_tick_answers_nothing_about_it(self):
        """2026-12-23: four of 14 whole Plans ran out of time before the stopped work. An ask was then answered "The Lead has
        no move for it", though nobody had looked."""
        self.stopped(1)
        asked(self, ask("GS-4", "unstick", card="app#99", hours=2), ask("ACME-21", "decide", OTHER, hours=2))
        self.assertEqual({k: v[0] for k, v in outcomes(self.plan()).items()}, {ID: "refused", OTHER: "refused"})
        real = planner._Planner.in_time
        for left, still in (({"handle_unstick"}, {OTHER}), ({"ghost_tickets", "lead_decisions"}, {ID})):
            with mock.patch.object(planner._Planner, "in_time", lambda self, name: name not in left and real(self, name)):
                self.assertEqual(set(outcomes(self.plan())), still, left)
        for broken, still in (("unstick_offer", {OTHER}), ("triage_queue", {ID})):
            with mock.patch.object(planner._Planner, broken, side_effect=GitHubError(502, "GET", "/x", "away")):
                self.assertEqual(set(outcomes(self.plan())), still, broken)

    def test_stopped_work_asked_about_is_offered_first(self):
        for number in range(1, 9):
            self.stopped(number)
        asked(self, ask("GS-4", "unstick", card="app#6"))
        plan = self.plan()
        self.assertEqual((plan["unstick_queue"][0]["card"], plan["unstick_queue"][0]["ask"]), ("app#6", ID))
        self.assertEqual((len([e for e in plan["unstick_queue"] if "ask" in e]), outcomes(plan)), (1, {}))

    def test_the_store_is_told_what_the_lead_may_move_now(self):
        """2026-12-23: 14 of 41 entries VECTOR would have asked the Lead about were not the Lead's to move."""
        unread = "<!-- agent-unreviewed -->\nNo reviewer could give a verdict on 6b09033052fd.\n\nNeeds a person."
        for number in (1, 2, 3, 4):
            self.stopped(number, stop=unread)
        # Moved again half an hour ago and stopped again: its next move waits an hour. Moved two days ago: it may.
        self.ledger(tu.ledger_line("app#2", "unreviewed", "again", False, at=fx.ago(hours=0.5), id=2), tu.ledger_line("app#3", "unreviewed", "again", False, at=fx.ago(days=2), id=3))
        asked(self, ask("GS-2", "unstick", card="app#2", hours=2), ask("GS-9", "unstick", OTHER, card="app#99", hours=2))
        plan = self.plan()
        self.assertEqual(sorted(plan["lead_may"]), ["app#1", "app#3", "app#4"])
        self.assertEqual({k: v[0] for k, v in outcomes(plan).items()}, {OTHER: "refused"}, "one held back gets no answer: a refused ask isn't made again")
        moving = self.plan([tu.request(card="app#1")])
        self.assertEqual([a["card"] for a in self.moves(moving)], ["app#1"])
        self.assertEqual(sorted(moving["lead_may"]), ["app#3", "app#4"], "nor one this tick moves")
        self.assertIn("app#2", self.later(days=1)["lead_may"], "it comes on by itself when its wait is over")
        real = planner._Planner.in_time
        with mock.patch.object(planner._Planner, "in_time", lambda me, name: name != "handle_unstick" and real(me, name)):
            self.assertIsNone(self.plan()["lead_may"], "a tick that did not look says nothing")

    def later(self, **on):
        return planner.build_plan(self.cfg, self.gh, NOW + timedelta(**on), 2, (), ghost_policy={"policy": tu.pol(), "autostart": True},
                                  lead={"policy": tu.pol(), "autostart": True})

    def test_an_ask_past_the_ticks_reads_or_a_failed_read_is_not_refused(self):
        """2026-12-23: VECTOR would have asked about 40 stopped works, and a tick reads 32."""
        for number in range(1, 5):
            self.stopped(number)
        asked(self, *(ask(f"GS-{n}", "unstick", "vra_" + str(n) * 24, card=f"app#{n}", hours=2) for n in range(1, 5)))
        with mock.patch.object(tu.unstickplan, "MAX_READS", 2):
            plan = self.plan()
        self.assertEqual((len(plan["unstick_queue"]), outcomes(plan), len(plan["lead_may"])), (2, {}, 4))
        with mock.patch.object(planner._Planner, "stop_words", side_effect=GitHubError(502, "GET", "/x", "away")):
            plan = self.plan()
        self.assertEqual((plan["unstick_queue"], outcomes(plan)), ([], {}))

    def test_what_a_tick_had_no_read_left_for_is_judged_by_the_ledger(self):
        for number in range(1, 9):
            self.stopped(number)
        for item in self.gh.items["app"]:
            item["updated_at"] = fx.ago(hours=8) if item["number"] != 6 else fx.ago(hours=0)
        self.ledger(tu.ledger_line("app#7", at=fx.ago(hours=0.5), id=7), tu.ledger_line("app#8", at=fx.ago(days=2), id=8))
        with mock.patch.object(tu.unstickplan, "MAX_READS", 2), mock.patch.object(tu.unstickplan, "MOVED_PLACES", 0):
            told = self.plan()["lead_may"]
            read = {entry["card"] for entry in self.plan()["unstick_queue"]}
        self.assertEqual(len(read), 2)
        self.assertEqual(set(told) - read, {f"app#{n}" for n in (1, 2, 3, 4, 5, 8)} - read, "app#7 may be held back, app#6 changed just now: known once read")

    def test_the_list_goes_to_the_store_with_the_ticks_reading(self):
        import session_tick
        from agentlib import storesources
        (event,) = storesources.fleet_events("acme", 7, NOW, {"lead_may": [], "self_starts": "x"}, "success", None)
        self.assertEqual(event["payload"]["lead_may"], [], "nothing to move is said too")
        (none,) = storesources.fleet_events("acme", 7, NOW, {"lead_may": None}, "success", None)
        self.assertNotIn("lead_may", none["payload"])
        older = session_tick.older_store_copy(event, "payload_key_not_allowed:lead_may")
        self.assertEqual((older["payload"].get("self_starts"), "lead_may" in older["payload"], older["source"]["key"]), ("x", False, event["source"]["key"]))
        self.assertIn("lead_may", session_tick.PLAN_KEYS)


for inherited in (Stopped,):        # the stand-ins only, not that file's own cases again
    for name in [n for n in dir(inherited) if n.startswith("test_") and n not in vars(inherited)]:
        setattr(inherited, name, None)


class Files(unittest.TestCase):
    def test_from_the_broker_to_the_plan_and_back(self):
        sent = []

        def call(_broker, path, body, _most):
            sent.append((path, json.loads(body)))
            return 200, {"asks": [ask("ACME-3")]} if path.endswith("/asks") else {"status": "done"}
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(tickets_tick, "_choice_broker", return_value="https://broker.example"), \
                mock.patch.object(tickets_tick, "_call", side_effect=call), \
                mock.patch.object(tickets_tick, "_list", side_effect=lambda broker, path, body, _what, _directory: (*call(broker, path, body, 0), 99)):
            tickets_tick.fetch_asks(folder)
            self.assertEqual(vectorasks.read(plan_mod.ask_inputs(os.path.join(folder, "plane.json")))[0]["ref"], "ACME-3")
            made = os.path.join(folder, "plan.json")
            for path, doc in ((made, {"ask_outcomes": [{"id": ID, "result": "refused", "line": "No."}]}),
                              (os.path.join(folder, "ask-results.json"), {"outcomes": [{"id": OTHER, "result": "done", "line": vectorasks.STARTED}, {"id": 1}]})):
                with open(path, "w", encoding="ascii") as out:
                    json.dump(doc, out)
            self.assertIn("2 of 2", tickets_tick.report_asks(made, folder))
        self.assertEqual(sent, [("/v1/sessions/asks", {}), ("/v1/sessions/asks/done", {"id": ID, "result": "refused", "line": "No."}),
                                ("/v1/sessions/asks/done", {"id": OTHER, "result": "done", "line": vectorasks.STARTED})])

    def test_an_older_broker_or_store_asks_nothing(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(tickets_tick, "_choice_broker", return_value="https://broker.example"), \
                mock.patch.object(tickets_tick, "_list", return_value=(404, {}, 2)):
            self.assertIn("no asks of VECTOR's yet", tickets_tick.fetch_asks(folder))
            self.assertIsNone(plan_mod.ask_inputs(os.path.join(folder, "plane.json")))


if __name__ == "__main__":
    unittest.main()
