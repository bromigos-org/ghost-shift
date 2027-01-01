"""What is settled already never waits on a founder (docs/lead.md, "Standing
decisions"; lead/asking.py, lead/answering.py).

The owner, 2026-12-15: 49 questions waited in Needs you; about 25 were settled
by his standing decisions or repeated a question he had open, and the system
could not answer them. So, before the lead asks: a question the company's
register settles is answered by VECTOR with the rule cited, or, when it is
the founders' (reserved), asked as "Settled by SD-n, confirm" with that answer
recommended; a repeat of an open question is revised or folded into it, never
filed again; and a founder's answer settles a later question about the same
item the same way. Stand-ins as in test_asking.py."""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import answering  # noqa: E402
import asking  # noqa: E402
from test_asking import ITEM, KEY, Store, entry, written  # noqa: E402
from agentlib import founderq, policy, sessionids, standing  # noqa: E402

OTHER_ITEM = "77777777-7777-4777-8777-000000000042"
OTHER_KEY = f"linear/{OTHER_ITEM}"

REGISTER = [
    {"id": "SD-4", "rule": "Build the Take the wheel screens on desktop, phone and the Lab board now.", "date": "2026-12-15",
     "source": "Q-146, answered by the owner in Needs you", "settles": ["Q-146", "ENG-41"], "match": [], "answer": "go",
     "label": "Build all three surfaces now", "effect": "A ghost builds the screens on all three surfaces."},
    {"id": "SD-16", "rule": "Lend and earn pays lenders only from customer job revenue.", "date": "2026-12-15",
     "source": "Q-122 and Q-186, answered by the owner in Needs you", "settles": ["Q-122", "Q-186"], "match": ["lenders + payout"],
     "answer": "note", "label": "Approve revenue-only payouts", "effect": "Payouts come only from customer job revenue."},
    {"id": "SD-30", "rule": "Payments are taken only on the website through Stripe.", "date": "2026-11-06", "source": "the owner, 6 Nov 2026",
     "settles": [], "match": ["play billing"], "answer": "decline", "label": "No: payments stay on the website",
     "effect": "Dropped: payments are taken only on the website."},
]


class Settled(Store):
    standing_feed = REGISTER

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_questions": self.for_questions, "standing": self.standing_feed}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def store_holds(self, *questions):
        page = {"questions": list(questions)}
        self.lead.asking.h["store"] = lambda method, path: (200, page) if path == "/v1/founder-questions" else (404, None)
        return page

    def open_in_store(self, request_id, item=ITEM, short="Q-122", words="Which markets should we launch in first?", version=2, category="direction"):
        return {"request_id": request_id, "short_id": short, "version": version, "question": words, "category": category,
                "options": [{"id": "own1", "label": "x"}], "recommendation": "own1",
                "ticket": {"tracker": "linear", "item": item, "ref": "ENG-41" if item == ITEM else "ENG-42", "title": "t"}}


class FromTheRegister(Settled):
    def test_vectors_item_is_answered_from_the_rule_with_no_card_and_no_model(self):
        self.for_questions = [entry(decides="lead")]
        self.assertEqual(self.lead.asking.pass_once(), 1)
        self.assertEqual(self.events(), [], "no card in Needs you")
        self.assertEqual(self.frontier_calls(), [], "code settles it: no model asked")
        (sent,) = self.taken
        self.assertEqual((sent["by"], sent["decision"], sent["repo"], sent["key"]), ("lead", "go", "app", KEY))
        self.assertTrue(sent["body"].startswith("VECTOR answered from what is settled: Build all three surfaces now."))
        self.assertIn("Settled by standing decision SD-4: Build the Take the wheel screens", sent["body"])
        self.assertIn("Q-146, answered by the owner in Needs you", sent["body"], "where the rule came from")
        self.assertEqual(policy.parse_request(sent)["decision"], "go", "the tick takes it")
        self.assertEqual(self.lead.asking.pass_once(), 0, "answered once")
        self.assertEqual(self.make().asking.pass_once(), 0, "a restart remembers it")
        (logged,) = [e for e in self.log_entries() if e["event"] == "question_decided"]
        self.assertEqual(logged["settled"], "SD-4")

    def test_a_go_with_no_repository_is_a_note_on_the_item(self):
        self.for_questions = [entry(decides="lead", repo="", labels=["needs-founder"], repos=["app", "site"])]
        self.lead.asking.pass_once()
        (sent,) = self.taken
        self.assertEqual((sent["decision"], sent["repo"]), ("other", ""))

    def test_a_reserved_item_is_asked_as_settled_confirm_with_the_rule_recommended(self):
        self.for_questions = [entry(title="Pay lenders their payouts only from real job revenue", ref="ENG-43", owner_only="money",
                                    kind="money", decides="founders")]
        self.assertEqual(self.lead.asking.pass_once(), 1)
        self.assertEqual(self.taken, [], "never VECTOR's: reserved")
        (opened,) = self.events()
        payload = opened["payload"]
        self.assertEqual(payload["category"], "money")
        self.assertEqual(payload["options"][0], {"id": "own1", "label": "Approve revenue-only payouts",
                                                 "effect": "Payouts come only from customer job revenue.", "kind": "owner_does_it"})
        self.assertEqual(payload["recommendation"], "own1", "one tap confirms it")
        self.assertTrue(payload["why"].startswith("Settled by SD-16, confirm: Lend and earn pays lenders only from customer job revenue."))
        self.assertNotIn("choose", [o["kind"] for o in payload["options"]], "the store refuses a choice a ghost acts on in a reserved category")
        self.assertEqual(payload["options"][-1]["id"], "other")
        self.assertEqual(self.lead.asking.pass_once(), 0, "asked once")

    def test_an_open_question_a_rule_now_settles_is_revised_to_say_so(self):
        self.standing_feed = []
        self.for_questions = [entry()]
        self.lead.asking.pass_once()
        (opened,) = self.events()
        self.assertNotIn("Settled by", opened["payload"]["why"])
        request_id = self.lead.asking._asked[KEY]["request_id"]
        self.standing_feed = REGISTER
        self.lead.asking.pass_once()
        revised = self.events()[-1]
        self.assertEqual((revised["type"], revised["payload"]["request_id"]), ("request.revised", request_id))
        self.assertTrue(revised["payload"]["why"].startswith("Settled by SD-4, confirm:"))
        self.assertEqual((revised["payload"]["options"][0]["label"], revised["payload"]["recommendation"]), ("Build all three surfaces now", "go1"))
        self.lead.asking.pass_once()
        self.assertEqual(len(self.events()), 2, "revised once")

    def test_a_card_never_recommends_the_older_of_two_decisions(self):
        """Q-413 and Q-442 (2026-12-26): the card recommended the register's answer of 15 December
        on an item whose own first line says it was decided otherwise on the 18th."""
        for changes in ({"text": "Decided. The owner, 18 December 2026, 17:25 PT: yes, but later."}, {"title": "Pick the launch markets (decided 18 Dec)"}):
            self.for_questions = [entry(decides="founders", **changes)]
            asked = self.make()
            self.assertIsNone(asked.asking.settled_by(self.with_register(asked, **changes)), changes)
        for changes in ({"text": "Decided. The owner, 15 December 2026."}, {"text": "Decided. The owner, 2 December 2026."}, {}):
            asked = self.make()
            self.assertEqual(asked.asking.settled_by(self.with_register(asked, **changes))["id"], "SD-4", changes)

    def test_a_decision_to_confirm_only_recommends_whoever_the_item_is_for(self):
        """SD-34 and SD-35: a newer decision changes what the card recommends; the owner answers."""
        self.standing_feed = [dict(REGISTER[0], confirm=True)] + REGISTER[1:]
        self.for_questions = [entry(decides="lead")]
        self.lead.asking.pass_once()
        self.assertEqual(self.taken, [], "VECTOR answers nothing from it")
        (opened,) = self.events()
        self.assertEqual(opened["type"], "request.opened")
        self.assertTrue(opened["payload"]["why"].startswith("Settled by SD-4, confirm:"))
        self.assertEqual(opened["payload"]["options"][0]["label"], "Build all three surfaces now")
        asked = {"short_id": "Q-146", "category": "direction", "question": "Now?", "options": [{"id": "go1", "kind": "choose", "label": "Build all three surfaces now", "effect": "x"}]}
        self.assertEqual(answering.standing_answer(standing.entries_of(self.standing_feed), asked)["kind"], "for_a_person")
        self.assertEqual(answering.standing_answer(standing.entries_of(REGISTER), asked)["kind"], "answer", "as before without it")

    def test_nor_an_answer_older_than_the_items_own_decision(self):
        lead = self.make()
        item = self.with_register(lead, ref="ENG-60", key=OTHER_KEY, title="Another matter (decided 10 Jan)")
        lead.asking._answers[OTHER_KEY] = {"id": "Q-7", "date": "2027-01-05", "answer": "note", "label": "Sell both", "effect": "x", "kind": "answered",
                                           "at": lead.asking.clock() - 86400}
        self.assertIsNone(lead.asking.settled_by(item))
        self.assertEqual(lead.asking.settled_by(dict(item, title="Another matter"))["id"], "Q-7")

    def with_register(self, lead, **changes) -> dict:
        lead.asking._standing = standing.entries_of(REGISTER)
        return entry(**changes)

    def test_a_reask_label_asks_it_fresh(self):
        self.for_questions = [entry(decides="founders", reask=True)]
        self.store_holds()
        self.lead.asking.pass_once()
        self.assertNotIn("Settled by", self.events()[-1]["payload"]["why"], "a founder asked for it: asked as any question")

    def test_words_of_a_standing_matter_settle_a_new_item(self):
        self.for_questions = [entry(ref="ENG-50", title="Add Play Billing to the Android app", decides="lead")]
        self.lead.asking.pass_once()
        (sent,) = self.taken
        self.assertEqual(sent["decision"], "decline")
        self.assertIn("SD-30", sent["body"])

    def test_an_item_the_founders_have_only_because_its_text_was_not_read_waits(self):
        """Q-148 (SD-1): nothing that is not theirs reaches Needs you; an item whose
        text the tick could not read yet is asked, or decided, once it is."""
        self.standing_feed = []
        self.for_questions = [entry(text="", text_read=False, decides="founders")]
        self.assertEqual(self.lead.asking.pass_once(), 0)
        self.assertEqual((self.events(), self.taken), ([], []))
        self.for_questions = [entry(decides="founders")]
        self.assertEqual(self.lead.asking.pass_once(), 1, "read: asked")


class Repeats(Settled):
    standing_feed = []

    def test_an_item_whose_question_is_still_open_is_revised_never_filed_again(self):
        """2026-12-15: Q-186 repeated Q-122 on the same item. VECTOR had decided the
        item on 2026-12-11 (its log took it as answered), the tick refused the
        decision, and the next change of its words opened a second card."""
        self.for_questions = [entry()]
        self.lead.asking.pass_once()
        self.assertEqual(len(self.events()), 1)
        request_id = self.lead.asking._asked[KEY]["request_id"]
        self.lead.asking._asked[KEY]["answered"] = True       # the log's question_decided line, as on 2026-12-11
        self.store_holds(self.open_in_store(request_id, version=3))
        self.for_questions = [entry(text="Which markets first? The US and Canada lists are ready.")]
        self.lead.asking.pass_once()
        again = self.events()[-1]
        self.assertEqual((again["type"], again["payload"]["request_id"]), ("request.revised", request_id), "the open card is revised")
        self.assertEqual(self.lead.asking._asked[KEY]["generation"], 1, "its generation found from its id")
        self.assertIn(("folded", "Q-122"), [(e.get("result"), e.get("into")) for e in map(json.loads, self.lines)])

    WORDS = "Should we backfill the zero-cost ledger rows at published rates?"

    def same_words(self):
        self.frontier = lambda model, body: (200, written(question=self.WORDS))
        self.lead = self.make()

    def test_a_question_on_another_item_in_the_same_words_is_folded_into_the_open_one(self):
        twin = "req_" + "2" * 26
        self.same_words()
        self.store_holds(self.open_in_store(twin, item=OTHER_ITEM, short="Q-45", words=self.WORDS))
        self.for_questions = [entry()]
        self.assertEqual(self.lead.asking.pass_once(), 0)
        self.assertEqual([e["type"] for e in self.events()], [], "not filed again")
        self.assertEqual(self.lead.asking._folded[KEY]["short_id"], "Q-45")
        self.assertEqual(self.lead.asking.pass_once(), 0)
        self.assertEqual(len(self.frontier_calls()), 1, "while it waits, not read again")
        self.assertIn(KEY, self.make().asking._folded, "kept across a restart")
        # The founders answer the twin: the folded item is settled the same way (reserved here: confirmed in one tap).
        resolution = {"request_id": twin, "short_id": "Q-45", "choice": "go1", "option_kind": "choose", "role": "owner",
                      "answered_at": "2027-01-15T09:00:00Z"}
        request = {"ticket": {"tracker": "linear", "item": OTHER_ITEM, "ref": "ENG-42"}, "choices": [{"id": "go1", "label": "The US"}],
                   "answered_name": "Nick"}
        outcome = self.lead.asking.follow({"sig": "ed25519:x", "resolution": resolution}, resolution, request,
                                          {"request_id": "e" * 32, "intake_id": "f" * 32})
        self.assertEqual(outcome[0], "filed")
        self.assertNotIn(KEY, self.lead.asking._folded)
        self.store_holds()
        self.for_questions = [entry(decides="founders", owner_only="money", kind="money")]
        self.assertEqual(self.lead.asking.pass_once(), 1)
        opened = self.events()[-1]["payload"]
        self.assertTrue(opened["why"].startswith('Settled by Q-45, confirm: the founders chose "The US" for this in Q-45'))
        self.assertEqual((opened["options"][0]["label"], opened["recommendation"]), ("The US", "own1"))

    THEIRS = {"decides": "founders", "owner_only": "money", "kind": "money"}

    def answered(self, kind):
        """The founders answer this item's money question on 15 January; then a new image reads the log."""
        self.for_questions = [entry(**self.THEIRS)]
        self.lead.asking.pass_once()
        opened = self.events()[-1]["payload"]
        option = next(o for o in opened["options"] if o["kind"] == kind)
        resolution = {"request_id": self.lead.asking._asked[KEY]["request_id"], "short_id": "Q-12", "choice": option["id"], "option_kind": kind,
                      "role": "owner", "answered_at": "2027-01-15T09:00:00Z"}
        request = {"ticket": {"tracker": "linear", "item": ITEM, "ref": "ENG-41"}, "choices": [{"id": option["id"], "label": option["label"]}],
                   "answered_name": "Nick"}
        self.lead.asking.follow({"sig": "ed25519:x", "resolution": resolution}, resolution, request, {"request_id": "e" * 32, "intake_id": "f" * 32})
        self.lead = fresh = self.make()
        self.store_holds()
        self.assertIn(fresh.asking._answers[KEY]["answer"], ("later", "decline") if kind == "decline" else ("go", "note"))
        return fresh

    def test_a_no_stays_answered_when_only_the_items_words_change(self):
        fresh = self.answered("decline")
        for changes in ({"text": "Which markets first? The US and Canada lists are ready."}, {"title": "Pick the launch markets again"}):
            self.for_questions = [entry(**{**self.THEIRS, **changes})]
            before = len(self.events())
            self.assertEqual(fresh.asking.pass_once(), 0, changes)
            self.assertEqual(len(self.events()), before, "not asked again")

    def test_a_newer_decision_asks_after_a_no(self):
        fresh = self.answered("decline")
        fresh.asking._answers[KEY]["date"] = "2027-01-02"
        self.for_questions = [entry(**{**self.THEIRS, "text": "Decided. The owner, 10 January 2027: the US first."})]
        self.assertEqual(fresh.asking.pass_once(), 1, "decided since their no")

    def test_reask_asks_after_a_no(self):
        fresh = self.answered("decline")
        self.for_questions = [entry(**self.THEIRS, reask=True)]
        before = len(self.events())
        fresh.asking.pass_once()
        self.assertGreater(len(self.events()), before, "a founder asked for it")

    def test_a_yes_comes_back_when_the_items_words_change(self):
        """Ghosts and the lead edit items: an old yes never covers changed words by itself."""
        fresh = self.answered("owner_does_it")
        self.for_questions = [entry(**{**self.THEIRS, "text": "Which markets first? All of them, for $5,000."})]
        self.assertEqual(fresh.asking.pass_once(), 1)
        self.assertEqual(self.events()[-1]["type"], "request.opened")

    def test_a_restart_does_not_revise_a_card_that_already_says_what_settles_it(self):
        """2026-12-23 to 26: the cards of one item were revised 36 times, once for nearly every new image."""
        self.standing_feed = REGISTER
        self.for_questions = [entry(decides="founders")]
        self.lead.asking.pass_once()
        self.assertEqual(len(self.events()), 1)
        for _ in range(3):
            self.assertEqual(self.make().asking.pass_once(), 0)
        self.assertEqual(len(self.events()), 1, "the same card, in the same words")

    def test_a_twin_no_longer_open_unfolds_the_item(self):
        twin = "req_" + "2" * 26
        self.same_words()
        self.store_holds(self.open_in_store(twin, item=OTHER_ITEM, short="Q-45", words=self.WORDS))
        self.for_questions = [entry()]
        self.lead.asking.pass_once()
        self.store_holds()
        self.assertEqual(self.lead.asking.pass_once(), 1, "asked as any item")
        self.assertEqual(self.events()[-1]["type"], "request.opened")

    def test_a_founders_answer_settles_the_next_question_on_the_same_item(self):
        self.for_questions = [entry()]
        self.lead.asking.pass_once()
        resolution = {"request_id": self.lead.asking._asked[KEY]["request_id"], "short_id": "Q-12", "choice": "go1", "option_kind": "choose",
                      "role": "owner", "answered_at": "2027-01-15T09:00:00Z"}
        request = {"ticket": {"tracker": "linear", "item": ITEM, "ref": "ENG-41"}, "choices": [{"id": "go1", "label": "The US"}], "answered_name": "Nick"}
        self.lead.asking.follow({"sig": "ed25519:x", "resolution": resolution}, resolution, request, {"request_id": "e" * 32, "intake_id": "f" * 32})
        self.taken.clear()
        # Its words change and it waits on a founder again; VECTOR's: answered the same way, cited.
        self.for_questions = [entry(text="Which markets first? The US and Canada lists are ready.", decides="lead")]
        fresh = self.make()
        self.assertEqual(fresh.asking.pass_once(), 1, "the answer was kept in the log")
        (sent,) = self.taken
        self.assertEqual((sent["decision"], sent["repo"]), ("go", "app"))
        self.assertIn('Answered before: the founders chose "The US" for this in Q-12', sent["body"])

    def test_an_answer_in_the_founders_own_words_settles_nothing(self):
        resolution = {"request_id": "req_" + "3" * 26, "short_id": "Q-12", "choice": "other", "option_kind": "alternative", "role": "owner",
                      "answered_at": "2027-01-15T09:00:00Z"}
        request = {"ticket": {"tracker": "linear", "item": ITEM, "ref": "ENG-41"}, "choices": [{"id": "other", "label": "Other"}], "answered_name": "Nick"}
        self.lead.asking.follow({"sig": "ed25519:x", "resolution": resolution, "note": "Ask the distributor."}, resolution, request,
                                {"request_id": "e" * 32, "intake_id": "f" * 32})
        self.assertEqual(self.lead.asking._answers, {})

    def test_same_question_is_by_words(self):
        self.assertTrue(asking.same_question("Should we pay lenders only from customer job revenue?",
                                             "Pay lenders only from customer job revenue, should we?"))
        self.assertFalse(asking.same_question("Should we pay lenders only from customer job revenue?",
                                              "Should we let customers pause a lab for its storage cost?"))
        self.assertFalse(asking.same_question("Ship it?", "Ship it?"), "too few words to tell")


class GhostQuestions(unittest.TestCase):
    """A ghost's question the register settles (lead/answering.py `standing_answer`)."""

    def entries(self):
        return standing.entries_of(REGISTER)

    def question(self, **changes):
        base = {"short_id": "Q-200", "category": "direction", "question": "Should the payout screen pay lenders only from job revenue?",
                "scope": "Lend and earn payout rule", "why": "The ticket does not say.",
                "options": [{"id": "rev", "label": "Approve revenue-only payouts", "effect": "pay from revenue", "kind": "choose"},
                            {"id": "flat", "label": "A flat payout", "effect": "pay a flat rate", "kind": "choose"},
                            {"id": "skip", "label": "Leave it", "effect": "nothing", "kind": "decline"}]}
        base.update(changes)
        return base

    def test_answered_from_the_decision_with_it_as_the_basis(self):
        said = answering.standing_answer(self.entries(), self.question(question="Should we pay lenders their payout only from job revenue?",
                                                                        options=[{"id": "rev", "label": "Approve revenue-only payouts",
                                                                                  "effect": "show it", "kind": "choose"},
                                                                                 {"id": "skip", "label": "Leave it", "effect": "x", "kind": "decline"}]))
        self.assertEqual((said["kind"], said["choice"], said["refs"]), ("for_a_person", None, []), "payouts: a founder's, never answered")
        self.assertTrue(said["why"].startswith("Settled by SD-16, confirm option rev:"))
        said = answering.standing_answer(self.entries(), {"short_id": "Q-146", "category": "direction", "question": "Build the screens now?",
                                                          "options": [{"id": "now", "label": "Now", "effect": "build", "kind": "choose"},
                                                                      {"id": "wait", "label": "Wait", "effect": "wait", "kind": "decline"}]})
        self.assertEqual((said["kind"], said["choice"], said["refs"]), ("answer", "now", [{"kind": "decision", "ref": "SD-4"}]))
        self.assertTrue(said["why"].startswith("Settled by standing decision SD-4:"))

    def test_nothing_when_no_option_gives_the_answer(self):
        self.assertIsNone(answering.standing_answer(self.entries(), self.question(options=[
            {"id": "a", "label": "One", "effect": "x", "kind": "choose"}, {"id": "b", "label": "Two", "effect": "y", "kind": "choose"}])),
            "two choices, neither the decision's: the model reads it")
        self.assertIsNone(answering.standing_answer(self.entries(), self.question(question="Fix the parser?", scope="parser")))


if __name__ == "__main__":
    unittest.main()
