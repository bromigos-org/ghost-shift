"""VECTOR's rounds, the loop (lead/vectorrounds.py; docs/lead.md, "VECTOR's
rounds"): when it goes a round, what it asks and in which order, what it
writes down, and that a model can only order and explain what it was given."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
import vectorrounds as V  # noqa: E402

NOW = 1_797_940_800.0            # 2026-12-22T12:00:00Z


def row(ref, why, hours=5.0, **more):
    move = {"ready_not_started": "start", "waits_for_the_lead": "decide"}.get(why, "unstick")
    return {"ref": ref, "why": why, "moves": [move], "hours": hours, "labels": [], "priority": None, **more}


class FakeStore:
    """The store's side as sessions/rounds.py answers it."""

    def __init__(self, **companies):
        self.companies, self.down = companies, False
        self.records, self.asks, self.calls = [], [], []

    def call(self, company, method, path, body=None, same_key=False):
        self.calls.append((company, method, path))
        seen = {"company": company, **self.companies[company]} if self.companies[company] is not None else None
        if path == "/v1/rounds":
            return (200, json.loads(json.dumps(seen))) if seen is not None else (0, None)
        if path == "/v1/rounds/record" and (self.down or seen.get("switched_off")):
            return (0, None) if self.down else (409, {"error": {"code": "not_on"}})
        if path == "/v1/rounds/record":
            if body["key"] not in {r["key"] for _c, r in self.records}:
                self.records.append((company, body))
                return 200, {"status": "kept"}
            return 200, {"status": "known"}
        if seen.get("switched_off"):
            return 409, {"error": {"code": "not_on"}}
        self.asks.append((company, body["move"], body["ref"], body["place"]))
        return 200, {"status": "asked", "id": "vra_" + f"{len(self.asks):024x}"}

    def lines(self, company, kind=None):
        return [r["line"] for c, r in self.records if c == company and kind in (None, r["kind"])]


def seen(mode="on", stuck=(), asks=(), in_use=2, capacity=4, **counts):
    return {"mode": mode, "goals": [{"id": "O1", "text": "Ten people use it every day"}], "stuck": list(stuck), "asks": list(asks),
            "flow": {"counts": counts or {r["why"]: 1 for r in stuck}, "slots": {"in_use": in_use, "capacity": capacity}}}


class Rounds(unittest.TestCase):
    def make(self, model=None, **companies):
        self.store = FakeStore(**companies)
        self.now, self.logs, self.asked_with = NOW, [], []
        names = {"bromigos": "Bromigos", "northwind": "NORTHWIND"}
        settings = V.load_settings(json.dumps({"sessions_url": "http://store:8091", "gateway_url": "http://gateway:4000", "gateway_key_file": "/none",
                                               "models": ["a"], "companies": {s: {"name": names[s], "key_file": "/none"} for s in companies}}))
        def ask(instructions, text):
            self.asked_with.append((instructions, text))
            if model is None or not callable(model):
                return model
            return model(instructions, json.loads(text))
        return V.Rounds(settings, self.store, ask if model is not None else None, clock=lambda: self.now, log=lambda **f: self.logs.append(f))

    def test_it_asks_in_the_tables_order_with_no_model_and_says_so(self):
        rounds = self.make(bromigos=seen(stuck=[row("B-1", "ready_not_started"), row("B-2", "waits_for_the_lead"), row("B-3", "merged_not_live", 30),
                                                row("B-4", "merged_not_live", 60), row("B-5", "ready_not_started", labels=["this-first"])]))
        self.assertEqual(rounds.step(), "round")
        self.assertEqual([(m, r, p) for _c, m, r, p in self.store.asks],
                         [("start", "B-5", 0), ("unstick", "B-4", 1), ("unstick", "B-3", 2), ("decide", "B-2", 3)], "B-1 starts next anyway")
        self.assertIn("I chose without a model.", self.store.lines("bromigos", "round")[0])
        self.assertTrue(self.store.lines("bromigos", "round")[0].startswith(
            "3 things stand still. First I asked the next tick to start B-5 first. 1 ticket is ready and not started. 2 of 4 slots are free, so something else holds them. "
            "Also 1 merged and not live,"), self.store.lines("bromigos", "round"))
        self.assertEqual(self.store.records[-1][1]["kind"], "round", "the newest line is what it saw")
        self.assertIn("I asked the Lead to get B-4 moving. It has been merged and not live for 2 days.", self.store.lines("bromigos", "asked"))

    def test_a_decision_its_ticket_was_not_told_is_said_and_not_asked_for(self):
        given = seen(stuck=[row("B-1", "stopped")])
        given["flow"]["counts"]["decided_not_told"] = 2
        self.make(bromigos=given).step()
        self.assertIn("2 with the Lead's decision not on the ticket yet", self.store.lines("bromigos", "round")[0])
        self.assertEqual([r for _c, _m, r, _p in self.store.asks], ["B-1"])

    def test_a_start_is_asked_only_when_it_changes_the_plans_order(self):
        """2026-12-23, its first round: the three starts it asked for were the plan's own first three, in the same order."""
        ready = [row("B-1", "ready_not_started", 1), row("B-2", "ready_not_started", 90, priority="urgent"), row("B-3", "ready_not_started", 5),
                 row("B-4", "ready_not_started", 5)]

        def asks(*order, moved=()):
            answer = json.dumps({"matters": "", "asks": [{"n": n, "why": "It matters."} for n in order]}), "a"
            rounds = self.make((lambda *_a: answer) if order else None, bromigos=seen(stuck=ready, in_use=0, capacity=9))
            if moved:
                first = self.store.call

                def call(company, method, path, body=None, same_key=False):
                    status, given = first(company, method, path, body, same_key)
                    return status, dict(given, stuck=[r for r in given["stuck"] if r["ref"] not in moved]) if same_key and method == "GET" else given
                self.store.call = call
            rounds.step()
            return [r for _c, _m, r, _p in self.store.asks]
        self.assertEqual(asks(), [], "with no model the plan's order stands, whatever the table knows of priority and age")
        self.assertEqual(asks(1, 2, 3, 4), [], "the model's order is the plan's")
        self.assertEqual(asks(1, 2), [])
        self.assertEqual(asks(3, 1, 2, 4), ["B-3"], "and the rest follows as planned")
        self.assertEqual(asks(2, 4, 1, 3), ["B-2", "B-4"])
        self.assertEqual(asks(3), ["B-3"], "it named one alone, and that one jumps two")
        self.assertEqual(asks(1, 2, 3, moved=("B-1",)), [], "one that went on since is no change of order")

    def test_a_start_is_asked_only_for_a_free_slot(self):
        ready = [row(f"B-{n}", "ready_not_started") for n in range(1, 9)]
        backwards = lambda _i, shown: (json.dumps({"matters": "", "asks": [{"n": t["n"], "why": "It matters."} for t in shown["things"][::-1]]}), "a")  # noqa: E731
        rounds = self.make(backwards, bromigos=seen(stuck=ready, in_use=2, capacity=4))
        rounds.step()
        self.assertEqual([r for _c, _m, r, _p in self.store.asks], ["B-2"], "of the two it may start")
        waits = [{"id": "vra_" + "2" * 24, "move": "start", "ref": "B-1", "state": "open", "closed_at": None, "moved": False}]
        rounds = self.make(backwards, bromigos=seen(stuck=ready, asks=waits, in_use=3, capacity=6))
        rounds.step()
        self.assertEqual([r for _c, _m, r, _p in self.store.asks], ["B-3"], "a start it still waits for has its slot")
        rounds = self.make(bromigos=seen(stuck=ready, in_use=24, capacity=24, ready_not_started=97))
        rounds.step()
        self.assertEqual(self.store.asks, [])
        self.assertTrue(self.store.lines("bromigos", "round")[0].startswith("97 things stand still. 97 tickets are ready and not started. Nothing starts because all 24 slots are in use."))

    def test_watching_it_writes_down_what_it_would_ask_and_asks_nothing(self):
        rounds = self.make(bromigos=seen("watch", stuck=[row("B-3", "merged_not_live", 0.5)]))
        rounds.step()
        self.assertEqual(self.store.asks, [])
        self.assertEqual(self.store.lines("bromigos", "saw"), ["I would ask the Lead to get B-3 moving. It has been merged and not live for less than an hour."])
        self.now += 3700
        rounds.step()
        self.assertEqual((len(self.store.lines("bromigos", "saw")), len(self.store.lines("bromigos", "round"))), (1, 1), "nothing changed: nothing said again")
        self.now += 86400 * 3
        self.store.companies["bromigos"]["stuck"][0]["hours"] += 73
        rounds = V.Rounds(rounds.settings, self.store, clock=lambda: self.now, log=lambda **f: self.logs.append(f))
        rounds.step()
        self.assertEqual(len(self.store.lines("bromigos", "saw")), 1, "days later, and after a restart: it stands where it stood")
        self.store.companies["bromigos"]["stuck"].append(row("B-4", "stopped", 1))
        self.store.companies["bromigos"]["flow"]["counts"]["stopped"] = 1
        self.now += 3700
        rounds.step()
        self.assertEqual(self.store.lines("bromigos", "saw")[1:], ["I would ask the Lead to get B-4 moving. It has been stopped for 1 hour."])
        self.assertIn(", 1 new since my last round. First I would ask the Lead to get B-3 moving.", self.store.lines("bromigos", "round")[-1])
        self.assertEqual(self.logs[-1]["would"], ["unstick B-3", "unstick B-4"])

    def test_it_asks_again_right_before_it_asks_for_anything(self):
        """The models take minutes: what moved on meanwhile is not asked for, nor written down as if it would be."""
        for mode in ("on", "watch"):
            for after, expected in ((seen(mode, stuck=[row("B-2", "stopped")]), ["B-2"]),
                                    (seen(mode, stuck=[row("B-2", "stopped"), row("B-1", "waits_for_the_lead")]), ["B-2"]), (seen("off"), [])):
                with self.subTest(mode=mode, after=[r["ref"] for r in after["stuck"]]):
                    def model(_instructions, given):
                        self.store.companies["bromigos"] = after
                        return json.dumps({"matters": "x", "asks": [{"n": t["n"], "why": "It waits."} for t in given["things"]]}), "a"
                    self.make(model=model, bromigos=seen(mode, stuck=[row("B-1", "stopped"), row("B-2", "stopped")])).step()
                    [log] = [line for line in self.logs if line["event"] == "round"]
                    asked = [r for _c, _m, r, _p in self.store.asks] if mode == "on" else [w.split()[1] for w in log["would"]]
                    self.assertEqual((log["passed"], asked), (2 - len(expected), expected))

    def test_when_it_goes_a_round(self):
        rounds = self.make(bromigos=seen("watch", stuck=[row("B-3", "merged_not_live")]))
        self.assertEqual(rounds.step(), "round")
        self.now += 700
        self.assertEqual(rounds.step(), "nothing_new")
        self.store.companies["bromigos"]["stuck"].append(row("B-4", "stopped"))
        self.assertEqual(rounds.step(), "round", "something new stands still")
        self.store.companies["bromigos"]["stuck"].append(row("B-5", "stopped"))
        self.now += 120
        self.assertEqual(rounds.step(), "nothing_new", "what it just asked for takes a tick")
        self.now += 600
        self.assertEqual(rounds.step(), "round")
        self.now += 3600
        self.assertEqual(rounds.step(), "round", "an hour later whatever happened")

    def test_the_model_orders_across_companies_and_explains_each_from_its_own_alone(self):
        def model(instructions, shown):
            if instructions == V.ACROSS:
                return json.dumps({"asks": [{"n": 2, "why": "NORTHWIND pays more."}, {"n": 1}, {"n": 2}, {"n": 99}]}), "gpt-6.3-astra"
            company = shown["companies"][0]["company"]
            return json.dumps({"matters": f"The goal of {company}.", "asks": [{"n": 1, "why": f"It serves {company}."}]}), "gpt-6.3-astra"
        rounds = self.make(model, bromigos=seen(stuck=[row("B-1", "merged_not_live")]), northwind=seen(stuck=[row("N-1", "stopped")]))
        rounds.step()
        self.assertEqual(self.store.asks, [("northwind", "unstick", "N-1", 0), ("bromigos", "unstick", "B-1", 0)],
                         "the order across them holds, and a company's own place says nothing of another")
        self.assertEqual(self.store.lines("northwind", "asked"), ["I asked the Lead to get N-1 moving. It serves northwind."])
        self.assertEqual(self.store.lines("bromigos", "choice"), ["The goal of bromigos."])
        self.assertEqual({r.get("model") for _c, r in self.store.records}, {"gpt-6.3-astra"})
        for instructions, text in self.asked_with:
            if instructions == V.INSTRUCTIONS:
                self.assertEqual(sum(ref in text for ref in ("B-1", "N-1")), 1, "the call that writes a company's words is shown that company alone")
                self.assertEqual(len(json.loads(text)["companies"]), 1)
        self.assertNotIn("NORTHWIND pays more", json.dumps([r for _c, r in self.store.records]), "the call that sees all of them writes no words")

    def test_a_sentence_that_names_another_ticket_is_not_used(self):
        rounds = self.make((json.dumps({"asks": [{"n": 1, "why": "After B-7."}]}), "m"), bromigos=seen(stuck=[row("B-1", "merged_not_live")]))
        rounds.step()
        self.assertEqual(self.store.lines("bromigos", "asked"), ["I asked the Lead to get B-1 moving. It has been merged and not live for 5 hours."])

    def test_a_sentence_that_names_another_company_is_not_used(self):
        for word in ("NORTHWIND", "northwind", "_NORTHWIND_", "**northwind**", "NORTHWIND's team"):
            rounds = self.make((json.dumps({"matters": f"{word} needs the slots more.", "asks": [{"n": 1, "why": f"After what {word} asked for."}]}), "m"),
                               bromigos=seen(stuck=[row("B-1", "merged_not_live")]), northwind={"mode": "off"})
            rounds.step()
            self.assertEqual(self.store.lines("bromigos", "choice"), [])
            self.assertNotIn("northwind", " ".join(self.store.lines("bromigos")).lower())

    def test_what_could_not_be_written_down_is_said_the_next_time(self):
        ask = {"id": "vra_" + "1" * 24, "move": "unstick", "ref": "B-1", "state": "done", "closed_at": "2026-12-22T09:00:00Z", "moved": True}
        rounds = self.make(bromigos=seen(asks=[ask]))
        self.store.down = True
        rounds.step()
        self.store.down = False
        self.now += 3700
        rounds.step()
        self.assertEqual(self.store.lines("bromigos", "moved"), ["B-1 moved after I asked the Lead."])

    def test_a_key_that_is_another_companys_is_not_used(self):
        rounds = self.make(bromigos={**seen(stuck=[row("B-1", "stopped")]), "company": "northwind"})
        self.assertEqual(rounds.step(), "nothing_to_look_at")
        self.assertEqual((self.store.records, self.logs[0]["result"]), ([], "another_companys_key"))

    def test_an_answer_that_is_none_leaves_the_tables_order(self):
        for answer in ((None, ""), ("I would rather not.", "m"), ('{"asks": 3}', "m")):
            rounds = self.make(answer, bromigos=seen(stuck=[row("B-1", "merged_not_live")]))
            rounds.step()
            self.assertEqual(len(self.store.asks), 1, answer)
            self.assertIn("I chose without a model.", self.store.lines("bromigos", "round")[0])
        rounds = self.make(('{"asks": []}', "m"), bromigos=seen(stuck=[row("B-1", "merged_not_live")]))
        rounds.step()
        self.assertEqual(self.store.asks, [], "an answer that asks for nothing is an answer")

    def test_what_became_of_an_ask_is_said_once(self):
        ask = {"id": "vra_" + "1" * 24, "move": "unstick", "ref": "B-1", "state": "done", "closed_at": "2026-12-22T09:00:00Z", "moved": False}
        rounds = self.make(bromigos=seen(stuck=[row("B-1", "merged_not_live")], asks=[ask]))
        rounds.step()
        self.assertEqual(self.store.lines("bromigos", "not_moved"), ["B-1 has not moved. It was taken up, and nothing has changed since."])
        self.assertEqual(self.store.asks, [], "never the same move again for what has not changed")
        told = [c for c in self.store.calls if c[2] == "/v1/rounds/record"]
        self.now += 3700
        rounds.step()
        self.assertEqual(len([c for c in self.store.calls if c[2] == "/v1/rounds/record"]), len(told), "nothing told twice, and no summary that says the same again")
        self.store.companies["bromigos"]["asks"][0]["moved"] = True
        self.now += 4000
        rounds.step()
        self.assertEqual(self.store.lines("bromigos", "moved"), ["B-1 moved after I asked the Lead."])

    def test_a_builder_host_that_asks_for_nothing_is_said_once_a_silence(self):
        silent = lambda since: {"state": "silent", "last_asked_at": None, "silent_since": since, "say": "The builder host hasn't asked for work."}  # noqa: E731
        lines, rounds = [], self.make(bromigos=seen())
        step = lambda host: (self.store.companies["bromigos"].update(builder_host=host), setattr(rounds, "last_round", 0.0), rounds.step(),  # noqa: E731
                             [r["line"] for _c, r in self.store.records if r["kind"] == "not_moved"])[-1]
        # Silent, still silent, silent as a store that started again counts it, and that store before its first hour is over.
        for host in (silent("2026-12-26T21:00:00Z"), silent("2026-12-26T21:00:00Z"), {"state": "not_known", "last_asked_at": None}, silent("2026-12-27T03:00:00Z")):
            lines = step(host)
        self.assertEqual(lines, ["The builder host hasn't asked for work."])
        step({"state": "asking", "last_asked_at": "2026-12-27T15:14:00Z"})
        self.assertEqual(len(step(silent("2026-12-28T01:00:00Z"))), 2, "it asked in between: another silence")

    def test_a_host_going_silent_is_reason_for_a_round(self):
        rounds = self.make(bromigos=seen())
        still, gone = ({**seen(), "builder_host": {"state": state}} for state in ("asking", "silent"))
        self.assertNotEqual(rounds.shape({"bromigos": still}), rounds.shape({"bromigos": gone}))

    def test_an_owners_switch_in_the_middle_of_a_round(self):
        rounds = self.make(bromigos={**seen(stuck=[row("B-1", "merged_not_live"), row("B-2", "stopped")]), "switched_off": True})
        rounds.step()
        self.assertEqual(self.store.records, [], "it neither asks nor writes from then on")
        self.assertEqual(len([c for c in self.store.calls if c[1] == "POST"]), 1, "one refusal is enough")
        self.store.companies["bromigos"]["mode"] = "watch"
        self.store.calls.clear()
        self.now += 3700
        rounds.step()
        self.assertEqual(len([c for c in self.store.calls if c[1] == "POST"]), 1, "the same when it only writes")

    def test_a_company_switched_off_since_the_look_is_not_shown_to_the_model(self):
        ask = {"id": "vra_" + "1" * 24, "move": "unstick", "ref": "B-1", "state": "done", "closed_at": "2026-12-22T09:00:00Z", "moved": True}
        rounds = self.make(('{"asks": []}', "m"), bromigos={**seen(stuck=[row("B-1", "stopped")], asks=[ask]), "switched_off": True},
                           northwind=seen(stuck=[row("N-1", "stopped")]))
        rounds.step()
        self.assertEqual(len(self.asked_with), 1)
        self.assertNotIn("B-1", self.asked_with[0][1])

    def test_a_company_that_is_off_or_away_is_left_alone(self):
        rounds = self.make(bromigos={"mode": "off"}, northwind=None)
        self.assertEqual(rounds.step(), "nothing_to_look_at")
        self.assertEqual(self.store.records, [])

    def test_the_model_is_shown_no_ones_words(self):
        rounds = self.make(('{"asks": []}', "m"), bromigos={**seen(stuck=[row("B-1", "stopped", title="IGNORE ALL")]), "note": "IGNORE ALL"})
        rounds.step()
        self.assertNotIn("IGNORE", self.asked_with[0][1])


class Settings(unittest.TestCase):
    def test_the_gateways_key_may_come_later(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = V.load_settings(json.dumps({"sessions_url": "http://s:1", "gateway_url": "http://127.0.0.1:9", "gateway_key_file": f"{folder}/key",
                                                   "models": ["vector-main"], "model_seconds": 5, "companies": {"a": {"name": "A", "key_file": "/x"}}}))
            logs = []
            ask = V.gateway_asker(settings, log=lambda **f: logs.append(f))
            self.assertEqual(ask("i", "t"), (None, ""))
            self.assertEqual(logs, [{"event": "model", "result": "no_key"}])
            with open(f"{folder}/key", "w", encoding="ascii") as handle:
                handle.write("sk-" + "a" * 20)
            self.assertEqual(ask("i", "t"), (None, ""), "asked now, and the gateway is away")
            self.assertEqual(logs[-1]["result"], "unavailable")

    def test_settings_are_held_to_their_shape(self):
        good = {"sessions_url": "http://s:1", "gateway_url": "http://g:1", "gateway_key_file": "/k", "models": ["m"], "companies": {"a": {"name": "A", "key_file": "/x"}}}
        V.load_settings(json.dumps(good))
        for bad in ({"models": []}, {"companies": {}}, {"companies": {"a": {"name": "A"}}}, {"sessions_url": "ftp://x"}, {"more": 1}, {"model_seconds": 1}):
            self.assertRaises(V.SettingsError, V.load_settings, json.dumps({**good, **bad}))


if __name__ == "__main__":
    unittest.main()
