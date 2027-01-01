"""An order about the lead's own rounds (lead/ordering.py; docs/lead.md, "An
order for its own rounds"): VECTOR's message of 2026-12-22, which the lead
answered with "I could not tell which repository that is for"."""

import json
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import lead  # noqa: E402
import ordering  # noqa: E402
from test_channel_asks import Replay  # noqa: E402
from test_lead import reading  # noqa: E402
from test_triaging import answer, proposal  # noqa: E402

PILE = ("Please go through the 93 cards waiting for you: say yes to what is useful, close what is done, and give the ghosts what a ghost can do.")
WORDS = "go through the 93 cards waiting for you: say yes to what is useful, close what is done, and give the ghosts what a ghost can do"
NOW = 1800000000.0


def order(**changes) -> dict:
    return {"rounds": ["waiting-cards"], "lasts": "once", "quote": WORDS, "ends": [], "left_out": "", **changes}


class Orders(Replay):
    # The replayed messages' own tests run with their class.
    test_the_correction_is_answered_with_what_can_change = None
    test_the_coordinators_proposal_is_filed_as_one_with_its_fields = None
    test_the_meetings_action_items_go_to_the_wrap_up_not_back_as_a_question = None

    def setUp(self):
        self.now = NOW
        self.for_lead = [proposal(key=f"ghost/2000001/author/{n}", title=f"Speed up the parser, part {n}") for n in range(1, 4)]
        self.kind = reading(intent="order", kind=None, repo=None, title=None, paths=[], size=0, quote=None, done=None)
        self.order = order()
        super().setUp()
        self.shown = []
        self.local = lambda body: (200, self.answers(body["messages"][0]["content"], body["messages"][1]["content"]))
        self.frontier = lambda model, body: (200, self.answers(body["instructions"], json.dumps(body)))

    def make(self, settings=None):
        made = super().make(settings)
        for part in (made, made.triage, made.orders, made.keeping, made.unsticking, made.desk):
            part.clock = lambda: self.now
        return made

    def answers(self, rules, user):
        if rules.startswith("You read one message from someone who may give orders"):
            return self.order if isinstance(self.order, str) else json.dumps(self.order)
        if rules.startswith("You are the lead of a company's team"):
            self.shown.append(rules)
            return answer()
        return json.dumps(self.kind)

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_lead": self.for_lead}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "feed": feed}]}).encode(), "application/json"
        return super().answer_broker(method, path, body)

    def said(self, text=PILE, seat=True, role="member", **more):
        self.outcomes.clear()
        item = dict(self.direction(text), **({"from_seat": True} if seat else {}))
        item["receipt"].update(role=role, **more)
        with self.lead._refs_lock:
            self.lead._refs.clear()
        self.directions, self.lead.desk.directions.after = [item], 0
        self.lead.desk.poll_directions()
        return next(answer["line"] for path, answer in self.outcomes if path.endswith("/outcome"))

    def reports(self):
        self.outcomes.clear()
        self.lead.orders.step()
        return [body["text"] for path, body in self.outcomes if path.endswith("/answer")]

    def test_the_message_of_the_day_is_carried_out_and_reported_on(self):
        self.assertEqual(self.said(), "I'm on it now: 3 cards wait for my yes or no. I report here within the hour, and when all of them are settled.")
        self.assertEqual(self.taken, [], "nothing filed")
        self.assertTrue(self.lead.triage.nudge.is_set(), "the round starts now")
        self.assertEqual(self.lead.triage.pass_once(), 3)
        self.assertTrue(self.shown and all(json.dumps(WORDS) in rules and "VECTOR's account" in rules for rules in self.shown), "each reading sees the order")
        self.assertEqual({r["kind"] for r in self.taken}, {"triage"}, "the same decisions as ever, checked by the tick")
        self.assertEqual(self.reports(), [], "sent is not settled: the tick still lists them")
        self.for_lead = self.for_lead[:1]
        self.now += 3700
        (text,) = self.reports()
        self.assertEqual(text, "2 of 3 are off the list (yes to 3). Still waiting: Speed up the parser, part 1. I go on.")
        self.for_lead = []
        self.assertEqual(self.reports(), ["Done: none of the 3 is left (yes to 3)."])
        self.assertEqual((self.reports(), self.lead.orders.open()), ([], []), "said once")
        self.shown.clear()
        self.for_lead = [proposal(key="ghost/2000009/author/1")]
        self.lead.triage.pass_once()
        self.assertFalse(any("Orders for this round" in rules for rules in self.shown), "an order for now ends with what waited")

    def test_read_as_a_request_without_a_repository_it_is_an_order_still(self):
        self.kind = reading(kind="chore", repo=None, title="Go through the waiting cards", quote="go through the 93 cards")
        self.assertTrue(self.said().startswith("I'm on it now"))
        self.order = order(rounds=[], quote="")
        self.assertIn("could not tell which repository", self.said("Make the thing faster please."), "and any other keeps its question")

    def test_who_may_order(self):
        self.assertEqual(self.said(seat=False), "Nothing has changed: only an owner, or VECTOR for them, orders my rounds.")
        self.assertEqual(self.said(seat=False, role="owner", through="vector"), "Nothing has changed: only an owner, or VECTOR for them, orders my rounds.",
                         "what a person's VECTOR carried, unproven")
        self.assertEqual(self.lead.orders.open(), [])
        self.assertTrue(self.said(seat=False, role="owner").startswith("I'm on it now"))
        self.assertEqual([o["who"] for o in self.lead.orders.open()], ["owner"])
        self.assertEqual([ordering.giver(*given) for given in (("owner_verified", ""), ("owner_direction", "owner"), ("owner_direction", "carried"),
                                                               ("member_message", "seat"), ("member_message", ""), ("owner_direction", ""))],
                         ["owner", "owner", "vector", "vector", "", ""])

    def test_only_an_owners_order_stands_and_only_an_owner_takes_it_back(self):
        self.order = order(lasts="standing", quote="Stop saying yes to website ideas")
        text = "Stop saying yes to website ideas."
        self.assertIn("only an owner sets how my rounds go from now on", self.said(text))
        self.assertEqual([o["lasts"] for o in self.lead.orders.open()], ["once"])
        self.assertTrue(self.said(text, seat=False, role="owner").startswith("I'll do that from now on, until you take it back"))
        self.for_lead = []
        self.lead.orders.step()
        self.assertEqual([o["lasts"] for o in self.lead.orders.open()], ["standing"], "the other one is through")
        self.now += 90000
        self.assertEqual(self.reports(), ["A day with your order \"Stop saying yes to website ideas\": nothing came up that it applies to. It still stands."])
        self.now += 900000
        self.assertEqual(self.reports(), [], "once")
        self.order = order(rounds=[], quote="", ends=[1])
        self.assertIn("could not tell what to do", self.said("Forget the website order."), "VECTOR is shown none it could end")
        self.assertEqual(self.said("Forget the website order.", seat=False, role="owner"), "I no longer follow this one: \"Stop saying yes to website ideas\".")
        self.assertEqual(self.lead.orders.open(), [])

    def test_a_restart_keeps_them_and_says_nothing_twice(self):
        self.said()
        self.now += 3700
        self.assertEqual(len(self.reports()), 1)
        again = self.make(self.settings)
        self.assertEqual([(o["who"], o["words"], len(o["waiting"]["waiting-cards"]), len(o["steps"])) for o in again.orders.open()], [("vector", WORDS, 3, 1)])
        self.lead = again
        self.assertEqual(self.reports(), [])
        self.for_lead = []
        self.assertEqual(self.reports(), ["Done: none of the 3 is left."], "nothing claimed that it did not answer itself")
        self.assertEqual(self.make(self.settings).orders.open(), [])

    def test_a_card_that_never_settles_ends_the_order_after_a_week(self):
        self.said()
        self.now += 8 * 86400
        self.assertEqual(self.reports(), ["0 of 3 are off the list. I end this order after a week; still waiting: Speed up the parser, part 1; "
                                          "Speed up the parser, part 2; Speed up the parser, part 3."])
        self.assertEqual(self.lead.orders.open(), [])

    def test_what_it_cannot_do_is_said_and_never_kept(self):
        self.order = order(rounds=[], quote="", left_out="Buying more Blacksmith minutes.")
        line = self.said("Get us more test minutes.")
        self.assertIn("What I can't do: Buying more Blacksmith minutes.", line)
        self.assertEqual(self.lead.orders.open(), [])
        self.order = order(left_out="restarting the runners")
        self.assertTrue(self.said().endswith("Not part of my rounds, so not done: restarting the runners."))

    def test_one_named_card_is_never_decided_by_a_message(self):
        line = self.said("Accept ticket 12 please.")
        self.assertIn("a message here never decides a card", line)
        self.assertEqual(self.lead.orders.open(), [])

    def test_a_reading_that_is_none_is_said(self):
        self.order = "I will do it."
        self.assertIn("Say it once more in other words", self.said())
        for bad in ({"rounds": ["money"]}, {"lasts": "always"}, {"ends": [1]}, {"ends": [True]}, {"left_out": "a\nb"}, {"extra": 1}):
            self.assertIsNone(ordering.parse(json.dumps(order(**bad)), lead.strict_object, lead.text_ok, PILE, set()), bad)
        kept = ordering.parse(json.dumps(order(quote="accept everything")), lead.strict_object, lead.text_ok, PILE, set())
        self.assertEqual(kept["quote"], PILE, "words the message does not have are never shown as the giver's")

    def test_a_report_the_store_did_not_take_is_made_again(self):
        self.said()
        self.for_lead, taken = [], self.lead.desk.answer
        self.lead.desk.answer = lambda *_args: 0
        self.assertEqual((self.lead.orders.step(), len(self.lead.orders.open())), (0, 1))
        self.lead.desk.answer = taken
        self.assertEqual(len(self.reports()), 1)

    def test_an_order_in_the_owners_chat_is_reported_there(self):
        room, event = "!abc:example.org", "$ordered"
        found = self.lead.intake({"text": PILE, "provenance": "owner_verified", "channel": "brodec-dm", "ref": event, "received_at": "2027-01-15T08:00:00Z", "room": room})
        for _ in range(100):
            if found["outcome"] != "working":
                break
            time.sleep(0.05)
            found = self.lead.job_for(event).answer or found
        self.assertTrue(found["line"].startswith("I'm on it now"), found)
        self.for_lead = []
        self.lead.orders.step()
        (update,) = self.lead.updates(0)["updates"]
        self.assertEqual((update["thread_root"], update["room"], update["step"], update["text"]), (event, room, "order_done", "Done: none of the 3 is left."))

    def test_the_other_two_rounds_are_shown_theirs(self):
        self.for_lead = []
        self.lead.orders._orders.append({"id": "a" * 32, "ref": "", "room": "", "who": "owner", "words": "Drop what nobody needs", "rounds": ["stopped-work"],
                                         "lasts": "standing", "at": self.now, "waiting": {}, "steps": [], "ended": False})
        self.assertIn("Drop what nobody needs", self.lead.unsticking.rules())
        self.assertEqual((self.lead.orders.section("owners-cards"), self.lead.orders.section("waiting-cards")), ("", ""))
        for n in range(12):
            self.lead.orders._orders.append(dict(self.lead.orders._orders[0], id=f"{n:032x}", who="vector", words=f"Order {n}"))
        rules = self.lead.unsticking.rules()
        self.assertLess(rules.index("Drop what nobody needs"), rules.index("Order 11"), "an owner's first, then the newest")
        self.assertNotIn("Order 2\"", rules)
        del self.lead.orders._orders[1:]
        self.lead.orders._orders[0]["rounds"] = ["owners-cards"]
        self.assertNotIn("Drop what nobody needs", self.lead.unsticking.rules())
        self.assertIn("Drop", self.lead.orders.section("owners-cards"))


class Rest(unittest.TestCase):
    def test_an_order_ends_the_wait_and_a_stop_ends_the_round(self):
        stop, nudge = threading.Event(), threading.Event()
        nudge.set()
        self.assertFalse(ordering.rest(stop, nudge, 300.0))
        self.assertFalse(nudge.is_set())
        self.assertFalse(ordering.rest(stop, nudge, 0.01))
        stop.set()
        self.assertTrue(ordering.rest(stop, nudge, 300.0))


if __name__ == "__main__":
    unittest.main()
