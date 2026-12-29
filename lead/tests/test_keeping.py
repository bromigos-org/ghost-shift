"""The lead's card keeper (lead/keeping.py; docs/lead.md, "Keeping the cards
true"): the owner's cards from the feed's `for_keeper`, two readings each,
a `keep` request only when both agree (the same pull request for `done`),
in the shape the broker and the tick take; nothing when they disagree. The
stand-in gateway and broker are the lead's tests' own (test_lead.py)."""

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import test_lead as T  # noqa: E402
import keeping  # noqa: E402

KEY = "keep/app#12/20270115T06"


def card(**changes) -> dict:
    base = {"key": KEY, "card": "app#12", "source": "github", "lane": "proposed", "title": "Choose the error page's wording", "text": "The upload page needs words.",
            "kind": "", "labels": ["agent-filed"], "created_at": "2027-01-10T08:00:00Z", "updated_at": "2027-01-12T08:00:00Z", "untouched": False,
            "may_take": True, "last": None,
            "evidence": [{"ref": "site#40", "title": "Error page wording for empty uploads", "merged_at": "2027-01-14T08:00:00Z", "body": "Adds the words."}]}
    base.update(changes)
    return base


def reading(verdict="done", line="The error page wording shipped in site#40.", evidence="site#40", lane=""):
    return json.dumps({"verdict": verdict, "line": line, "evidence": evidence, "lane": lane})


class Keep(T.Base):
    def setUp(self):
        self.for_keeper = [card()]
        super().setUp()
        self.local = lambda body: (200, reading())
        self.frontier = lambda model, body: (200, reading(line="Settled by site#40, which adds the wording."))

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_keeper": self.for_keeper}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def test_both_agree_and_the_request_has_the_shape_the_tick_takes(self):
        self.assertEqual(self.lead.keeping.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["kind"], sent["target"], sent["key"], sent["decision"], sent["evidence"], sent["lane"], sent["repo"], sent["paths"]),
                         ("keep", "keep", KEY, "done", "site#40", "", "", []))
        self.assertEqual(sent["body"], "Settled by site#40, which adds the wording.", "the frontier's words")
        import broker as broker_mod
        from agentlib import policy
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]), "the broker takes it")
        self.assertEqual(policy.parse_request(sent)["decision"], "done", "and the tick")
        self.assertEqual(self.lead.keeping.pass_once(), 0, "read once a window")
        self.assertEqual(self.make().keeping.waiting(), [], "a restart remembers it from the log")

    def test_disagreeing_readings_change_nothing(self):
        self.local = lambda body: (200, reading("owner", "Open the Plane app and choose a wording; the upload page waits on it.", ""))
        self.assertEqual(self.lead.keeping.pass_once(), 1)
        (sent,) = self.taken
        self.assertEqual((sent["decision"], sent["agreement"], sent["evidence"], sent["lane"]), ("split", "split", "", ""), "only that they differ")
        self.assertEqual(sent["body"], "The lab's model: owner, Open the Plane app and choose a wording; the upload page waits on it.; the frontier: done, "
                         "Settled by site#40, which adds the wording.")
        self.takes(sent)
        self.assertEqual(self.lead.keeping.waiting(), [], "and it is not read again in this window")

    def takes(self, sent):
        import broker as broker_mod
        from agentlib import policy
        self.assertIsNotNone(broker_mod.parse_lead_request(json.dumps(sent).encode(), sent["business"]), "the broker takes it")
        self.assertEqual(policy.parse_request(sent)["decision"], sent["decision"], "and the tick")

    def test_differing_again_on_the_same_words_is_decided_by_the_best_model_with_both_answers(self):
        """ticket 29 was read 47 times from 15 to 22 December: the two models
        never agreed, nothing said so, and it came back every hour."""
        self.for_keeper = [card(key="keep/ticket 29/20270115T06", card="ticket 29", source="plane", settle="any")]
        self.local = lambda body: (200, reading("owner", "Open the Plane app and choose a wording; the page waits on it.", ""))
        asked = []

        def frontier(model, body):
            asked.append(body)
            return 200, reading() if len(asked) == 1 else reading("not_yet", "Waits for one fact: does site#40 cover empty uploads too?", "")
        self.frontier = frontier
        self.assertEqual(self.lead.keeping.pass_once(), 1)
        self.assertEqual(len(asked), 2)
        self.assertIn("choose a wording; the page waits on it", json.dumps(asked[1]), "it reads both answers")
        (sent,) = self.taken
        self.assertEqual((sent["decision"], sent["agreement"], sent["body"]),
                         ("not_yet", "split", "Waits for one fact: does site#40 cover empty uploads too?"))
        self.takes(sent)

    def test_every_reading_of_a_card_is_shown_an_order_for_this_round_the_third_too(self):
        self.lead.orders._orders.append({"id": "a" * 32, "ref": "", "room": "", "who": "owner", "words": "Drop what nobody needs", "rounds": ["owners-cards"],
                                         "lasts": "standing", "at": 0, "waiting": {}, "steps": [], "ended": False})
        self.for_keeper = [card(key="keep/ticket 29/20270115T06", card="ticket 29", source="plane", settle="any")]
        shown = []
        self.local = lambda body: (shown.append(json.dumps(body)), (200, reading("owner", "Open the Plane app and choose a wording; the page waits on it.", "")))[1]
        self.frontier = lambda model, body: (shown.append(json.dumps(body)), (200, reading()))[1]
        self.lead.keeping.pass_once()
        self.assertEqual([("Drop what nobody needs" in one) for one in shown], [True] * 3)

    def third(self, answer, first=None, settle="any", **changes):
        """What a third reading of one card came to: (the request, what that reading was shown)."""
        self.taken.clear()
        self.for_keeper = [card(key="keep/app#7/20270115T06", card="app#7", settle=settle, **changes)]
        self.local = lambda body: (200, reading("owner", "Open the Plane app and choose a wording; the page waits on it.", ""))
        asked = []

        def frontier(model, body):
            asked.append(json.dumps(body))
            return (first or (200, reading())) if len(asked) == 1 else (200, answer)
        self.frontier = frontier
        self.lead = self.make()
        self.lead.keeping._sent.clear()
        self.lead.keeping._read.clear()
        self.lead.keeping.shuffle = lambda both: both.reverse()
        self.assertEqual(self.lead.keeping.pass_once(), 1)
        return self.taken[-1], asked[1]

    def test_the_third_reading_is_not_told_whose_answers_it_reads_and_the_order_is_drawn(self):
        sent, shown = self.third(reading())
        self.assertLess(shown.index("shipped in site#40"), shown.index("choose a wording"), "the order the shuffle gave")
        self.assertIn("in no order", shown)
        for word in ("The lab's model", "the frontier", "your own", "your first", "local_model"):
            self.assertNotIn(word, shown.partition("ANSWERS")[2], word)
        self.takes(sent)

    def test_which_answer_the_third_reading_took_is_written_down(self):
        for answer, sided in ((reading(line="Yes, site#40 settled this one."), "own"),
                              (reading("owner", "Open the Plane app and choose one; the page waits on it.", ""), "other"),
                              (reading("not_yet", "Waits for one fact: does site#40 cover empty uploads too?", ""), "neither")):
            sent, _shown = self.third(answer)
            self.assertEqual(sent.get("sided"), sided)
            self.takes(sent)

    def test_nothing_is_counted_where_it_was_not_free_to_choose(self):
        sent, _shown = self.third(reading("owner", "Open the Plane app and choose one; the page waits on it.", ""), settle="owner")
        self.assertNotIn("sided", sent)
        with mock.patch.object(T.lead.Gateway, "answered", lambda gateway: ("gpt-6.2-sol", "gpt-5.6-sol")):
            sent, _shown = self.third(reading())
        self.assertNotIn("sided", sent, "a fallback gave the first answer: neither was its own")

    def test_a_third_answer_not_from_the_best_model_decides_nothing_and_comes_back(self):
        """What counts is the model the gateway's reply names: a fallback to
        one that gave the first answers is no third opinion."""
        self.local = lambda body: (200, reading("owner", "Open the Plane app and choose a wording; the page waits on it.", ""))
        for n, (names, why) in enumerate((("gpt-5.6-sol", "not decided: gpt-5.6-sol answered, not the lead's best model"),
                                          ("", "not decided: a model the gateway does not name answered, not the lead's best model"),
                                          (503, "the lead's best model did not answer"))):
            self.taken.clear()
            asked = []

            def frontier(model, body):
                asked.append(model)
                return (503, "") if names == 503 and len(asked) > 1 else (200, reading())
            self.frontier = frontier
            self.reported_model = lambda model: names if len(asked) > 1 and names != 503 else model
            self.for_keeper = [card(key=f"keep/app#{n}/20270115T06", card=f"app#{n}", settle="any")]
            self.lead.keeping.pass_once()
            (sent,) = self.taken
            self.assertEqual((sent["decision"], sent["agreement"]), ("unread", "split"), names)
            self.assertTrue(sent["body"].startswith(why + ". The lab's model: owner,"), sent["body"])
            self.assertEqual(set(asked), {"gpt-6.2-sol"}, "the best one alone is asked, no route after it")
            self.takes(sent)

    def test_which_model_answered(self):
        for answered, same in (("gpt-6.2-sol", True), ("chatgpt/gpt-6.2-sol", True), ("gpt-6.2-sol-2026-11-20", True), ("gpt-6.2-sol-mini", False),
                               ("gpt-5.6-sol", False), ("", False), (None, False)):
            self.assertIs(T.lead.answered_by_model("gpt-6.2-sol", answered), same, answered)

    def test_a_third_answer_that_settles_nothing_is_only_a_split(self):
        self.local = lambda body: (200, reading("owner", "Open the Plane app and choose a wording; the page waits on it.", ""))
        for n, (settle, third) in enumerate((("any", reading("not_yet", "Waits for the new page to ship first.", "")), ("owner", reading()), ("any", "not json"))):
            self.taken.clear()
            answers = iter([reading(), third])
            self.for_keeper = [card(key=f"keep/app#{n}/20270115T06", card=f"app#{n}", settle=settle)]
            self.frontier = lambda model, body: (200, next(answers))
            self.lead.keeping.pass_once()
            self.assertEqual([t["decision"] for t in self.taken], ["split"], (settle, third))

    def test_one_model_without_an_answer_is_unread_and_none_at_all_is_no_reading(self):
        self.local = lambda body: (200, "not json")
        self.lead.keeping.pass_once()
        self.assertEqual([(t["decision"], t["agreement"]) for t in self.taken], [("unread", "split")])
        self.takes(self.taken[0])
        self.taken.clear()
        self.for_keeper = [card(key=f"keep/app#{n}/20270115T06", card=f"app#{n}") for n in range(20, 29)]
        self.local, self.frontier = (lambda body: (503, "")), (lambda model, body: (503, ""))
        self.assertEqual(self.lead.keeping.pass_once(), 0)
        self.assertEqual((self.taken, self.lead.keeping.passes.read, self.lead.keeping.passes.ended), ([], 3, "refused"))
        self.assertEqual(len(self.lead.keeping.waiting()), 9, "each is read when a model answers again")

    def test_a_card_no_model_answers_for_gives_up_its_place_while_others_are_read(self):
        bad = card(key="keep/app#90/20270115T06", card="app#90", title="Unreadable")
        self.frontier = lambda model, body: (503, "") if "Unreadable" in json.dumps(body) else (200, reading())
        self.local = lambda body: (503, "") if "Unreadable" in json.dumps(body) else (200, reading())
        for n in range(4):
            self.for_keeper = [bad, card(key=f"keep/app#{n + 30}/20270115T06", card=f"app#{n + 30}")]
            self.lead.keeping.pass_once()
        alone = [card(key=f"keep/app#{n + 60}/20270115T06", card=f"app#{n + 60}", title="Unreadable") for n in range(3)]
        said = [t for t in self.taken if t["key"] == bad["key"]]
        self.assertEqual([(t["decision"], t["agreement"]) for t in said], [("unread", "split")], "once, after three tries")
        self.takes(said[0])
        # Nothing but such cards on offer: an answer the lead got for anything else says the models are there.
        self.taken.clear()
        self.for_keeper = alone
        for _ in range(5):
            self.lead.keeping.pass_once()
        self.assertEqual(self.taken, [], "no model answered anyone: it may be the models")
        self.lead.gateway.answers += 1
        with mock.patch.object(type(self.lead.broker), "leave", lambda *_a, **_k: "queue_full"):
            self.lead.keeping.pass_once()
        self.assertEqual((self.lead.keeping.passes.ended, len(self.lead.keeping._none)), ("queue_full", 3), "a full broker ends the pass, and nothing is forgotten")
        self.lead.keeping.pass_once()
        self.assertEqual({t["decision"] for t in self.taken}, {"unread"})
        self.assertEqual(len(self.taken), 3)

    def test_a_deciding_answer_names_the_words_it_read(self):
        sent, _shown = self.third(reading(), read="a" * 16)
        self.assertEqual(sent["read"], "a" * 16)
        self.takes(sent)

    def test_a_card_whose_reading_waits_is_not_read_again_until_it_changes(self):
        self.lead.keeping.pass_once()
        self.for_keeper = [card(key="keep/app#12/20270115T07")]
        self.assertEqual(self.lead.keeping.waiting(), [], "the next hour, the same card")
        self.assertEqual(self.make().keeping.waiting(), [], "a restart remembers it")
        self.for_keeper = [card(key="keep/app#12/20270115T07", updated_at="2027-01-15T07:10:00Z")]
        self.assertEqual(len(self.lead.keeping.waiting()), 1)

    def test_a_card_no_model_could_read_is_read_again_when_the_tick_offers_it(self):
        self.local = lambda body: (200, "not json")
        self.lead.keeping.pass_once()
        self.assertEqual(self.taken[0]["decision"], "unread")
        self.for_keeper = [card(key="keep/app#12/20270115T07")]
        self.assertEqual((len(self.lead.keeping.waiting()), len(self.make().keeping.waiting())), (1, 1), "an hour later, not a day; after a restart too")

    def test_done_needs_the_same_pull_request_from_the_cards_own_evidence(self):
        self.assertIsNone(keeping.combine(keeping.parse_reading(reading(), T.lead.strict_object, T.lead.text_ok, card()),
                                          keeping.parse_reading(reading(evidence="site#41"), T.lead.strict_object, T.lead.text_ok,
                                                                card(evidence=[{"ref": "site#41"}]))))
        self.assertIsNone(keeping.parse_reading(reading(evidence="site#99"), T.lead.strict_object, T.lead.text_ok, card()), "not offered")

    def test_agent_only_when_the_card_may_be_taken(self):
        def parse(text, **over):
            return keeping.parse_reading(text, T.lead.strict_object, T.lead.text_ok, card(**over))
        self.assertIsNone(parse(reading("agent", "An engineer can choose the words.", "", "coordinator"), may_take=False))
        self.assertEqual(parse(reading("agent", "An engineer can choose the words.", "", "lead"), lane="needs_you")["lane"], "coordinator",
                         "the lead takes proposals only")
        both = keeping.combine(parse(reading("agent", "An engineer can.", "", "lead")), parse(reading("agent", "The coordinator can.", "", "coordinator")))
        self.assertEqual(both["lane"], "coordinator")

    def test_answers_are_read_strictly(self):
        for bad in ('{"verdict": "done"}', reading("maybe"), reading("owner", "short", ""), reading("owner", "Open the app and pick; it waits.", "site#40"),
                    reading("not_yet", "Waits for the sign-in page.", "", "lead"), "not json"):
            self.assertIsNone(keeping.parse_reading(bad, T.lead.strict_object, T.lead.text_ok, card()), bad)


if __name__ == "__main__":
    unittest.main()
