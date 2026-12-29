"""VECTOR decides what no record settles and no founder keeps (docs/sessions.md,
"The lead answers"; decided 2026-12-02 after the other company's Q-5, a design question
with the ghost's own pick, waited for a founder): the store records the lead's
`decided` as an answer said as VECTOR's, refuses it into a person's question
when its words touch what a founder keeps, keeps a `sorting` note from holding,
shows the decision with an overrule card, and lets an owner overrule it once.

Needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import attention  # noqa: E402
import test_lead_answers as base  # noqa: E402  (as a module: its own tests run there)

WHY = "Refusing early costs nothing and needs no stored object, so the change stays smallest."


class VectorDecides(base.LeadAnswers):
    def decide(self, request_id, choice="house", kind="decided", why=WHY):
        return self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": request_id, "version": 1, "kind": kind,
                                                          "choice": choice, "basis": [], "why": why})

    def test_vector_decides_and_says_so(self):
        mine = self.asked("decide-1", anchor="github:42#5201", category="design")
        status, answer = self.decide(mine["request_id"])
        self.assertEqual((status, answer["status"]), (200, "applied"), answer)
        (event,) = self.events_of(answer["resolution"]["event"]["session_id"], "request.answered")
        self.assertEqual((event["payload"]["evidence"]["decided"], event["payload"]["note"][:16]), (True, "VECTOR decided, "))
        self.assertIsNone(self.question(mine["request_id"]), "answered: not offered again")

    def test_a_founders_question_is_never_vectors(self):
        mine = self.asked("decide-2", anchor="github:42#5202", options=[
            {"id": "house", "label": "Raise the price", "effect": "the paid plan costs more", "kind": "choose"},
            {"id": "none", "label": "Keep it", "effect": "nothing changes", "kind": "decline"}])
        status, answer = self.decide(mine["request_id"])
        self.assertEqual((status, answer["status"]), (200, "for_a_person"), answer)
        self.assertIsNone(self.question(mine["request_id"]), "a person's now: never offered to the lead again")

    def test_an_option_nobody_chose_never_makes_it_a_persons(self):
        """#317: widening is judged on the question and the chosen option."""
        mine = self.asked("decide-810a", anchor="github:42#5210", question="Every switcher check must pass but one fails on main. Which way?", options=[
            {"id": "house", "label": "Fix the failing switcher case too", "effect": "every check passes", "kind": "choose"},
            {"id": "skip", "label": "Skip the failing check", "effect": "one check is left out", "kind": "alternative"}])
        status, answer = self.decide(mine["request_id"])
        self.assertEqual((status, answer["status"]), (200, "applied"), answer)
        other = self.asked("decide-810b", anchor="github:42#5211", question="Every switcher check must pass but one fails on main. Which way?", options=[
            {"id": "house", "label": "Fix the failing switcher case too", "effect": "every check passes", "kind": "choose"},
            {"id": "skip", "label": "Skip the failing check", "effect": "one check is left out", "kind": "alternative"}])
        status, answer = self.decide(other["request_id"], choice="skip", why="Skipping the failing check finishes the ticket today, as it asks.")
        self.assertEqual((status, answer["status"]), (200, "for_a_person"), "the chosen option widens")

    def test_has_a_person_looked_at_the_art_keeps_a_founders_word_only_in_its_own_words(self):
        """#49: the design judge's, so a licence word in an option does not make it a founder's."""
        options = [{"id": "house", "label": "Go on; the design judge scores the art", "effect": "the work goes on", "kind": "choose"},
                   {"id": "wait", "label": "Wait for each file's licence check", "effect": "a person checks", "kind": "alternative"}]
        mine = self.asked("decide-810c", anchor="github:42#5212", category="design",
                          question="Has a person looked at the 17 Rime art files and the download index?", options=options)
        status, answer = self.decide(mine["request_id"], why="The design judge reviews pictures; founders do not judge design, so the work goes on.")
        self.assertEqual((status, answer["status"]), (200, "applied"), answer)
        theirs = self.asked("decide-810d", anchor="github:42#5213", category="design",
                            question="Has a person checked the licence of the 17 Rime art files?", options=options)
        status, answer = self.decide(theirs["request_id"], why="The design judge reviews pictures; founders do not judge design, so the work goes on.")
        self.assertEqual((status, answer["status"]), (200, "for_a_person"), "a founders' word in the question itself")

    def test_an_interfaces_contract_and_a_token_a_part_holds_are_vectors(self):
        """Q-162..Q-172 (2026-12-11): the store's answer contract and a token the watch lacks are
        engineering words, never a founder's alone (agentlib/founderwords.py); a token handled
        or named as a secret still is."""
        options = [{"id": "house", "label": "choice = first pick, rest in note", "effect": "works on today's store contract", "kind": "choose"},
                   {"id": "none", "label": "Wait for the store's contract", "effect": "the desktop pauses", "kind": "decline"}]
        mine = self.asked("decide-1112a", anchor="github:42#5214", category="clarify", options=options,
                          question="The watch holds no store token: how do several picks reach the store's answer route?")
        status, answer = self.decide(mine["request_id"], why="Went with the ghost's own pick; nothing on record says otherwise: it works on today's store.")
        self.assertEqual((status, answer["status"]), (200, "applied"), answer)
        theirs = self.asked("decide-1112b", anchor="github:42#5215", category="clarify", options=options,
                            question="Should the bridge share its API token with the watch so picks reach the store?")
        status, answer = self.decide(theirs["request_id"], why="Went with the ghost's own pick; nothing on record says otherwise: it works on today's store.")
        self.assertEqual((status, answer["status"]), (200, "for_a_person"), "a secret, named as one")

    def test_a_machines_budget_is_vectors_and_a_sum_of_money_is_not(self):
        """Q-534 (2026-12-26): the memory a node has to give was taken for money."""
        options = [{"id": "house", "label": "Leave the bookings as they are", "effect": "nothing booking the memory budget can shrink", "kind": "choose"},
                   {"id": "none", "label": "Book less", "effect": "a check gets 2,944 MiB", "kind": "decline"}]
        mine = self.asked("decide-1112c", anchor="github:42#5216", category="direction", options=options, question="The memory budget is full: which way?")
        status, answer = self.decide(mine["request_id"], why="Went with the ghost's own pick; nothing on record says otherwise: nothing can shrink.")
        self.assertEqual((status, answer["status"]), (200, "applied"), answer)
        theirs = self.asked("decide-1112d", anchor="github:42#5217", category="direction", options=options,
                            question="The memory budget is full: is $40 a month for another node all right?")
        status, answer = self.decide(theirs["request_id"], why="Went with the ghost's own pick; nothing on record says otherwise: nothing can shrink.")
        self.assertEqual((status, answer["status"]), (200, "for_a_person"), "money, named as a sum")

    def test_a_sorting_note_never_holds(self):
        mine = self.asked("decide-3", anchor="github:42#5203")
        status, answer = self.decide(mine["request_id"], choice=None, kind="sorting", why="VECTOR is sorting this out: its readings did not agree yet.")
        self.assertEqual((status, answer["status"]), (200, "sorting"), answer)
        self.assertIsNotNone(self.question(mine["request_id"]), "offered again")
        self.assertEqual(self.decide(mine["request_id"], kind="sorting", why="x" * 30)[0], 400, "a sorting note names no choice")

    def test_an_owner_overrules_once_and_never_an_answer_from_the_record(self):
        mine = self.asked("decide-4", anchor="github:42#5204")
        self.decide(mine["request_id"])
        status, answer = self.answer(mine["request_id"], choice="none")
        self.assertEqual((status, answer["status"]), (200, "overruled"), answer)
        self.assertEqual(answer["resolution"]["choice"], "none")
        events = self.events_of(answer["resolution"]["event"]["session_id"], "request.answered")
        self.assertEqual(events[-1]["payload"]["overrules"], {"choice": "house", "by": "VECTOR"})
        status, answer = self.answer(mine["request_id"], choice="house")
        self.assertEqual((status, answer["error"]["code"]), (409, "already_answered"), "once")
        other = self.asked("decide-5", anchor="github:42#5205")
        self.lead("POST", "/v1/questions/answer", {"schema": 1, "request_id": other["request_id"], "version": 1, "kind": "answer", "choice": "house",
                                                   "basis": [{"kind": "issue", "ref": "app#5205"}], "why": "The ticket says so."})
        self.assertEqual(self.answer(other["request_id"], choice="none")[0], 409, "an answer from the record is not overruled this way")

    def test_the_card_says_whose_pick_and_what_vector_decided(self):
        card = attention.card_for_request({"category": "design", "question": "Which code?", "options": [{"id": "a", "label": "A", "kind": "choose"}],
                                           "recommendation": "a", "pick_why": "cheapest"})
        self.assertEqual((card["pick"]["by"], card["pick"]["by_words"]), ("ghost", "The ghost's own pick"))
        decided = attention.decided_card("Which code?", [{"id": "a", "label": "A"}, {"id": "b", "label": "B", "effect": "the other"}], "a", WHY)
        self.assertTrue(decided["decided"]["line"].startswith("VECTOR decided: A, because Refusing"))
        self.assertEqual([c["id"] for c in decided["choices"]], ["b"], "the other options overrule it")


# Only its own tests: the inherited ones run in test_lead_answers.py.
for _name in [n for n in dir(base.LeadAnswers) if n.startswith("test_")]:
    if _name not in vars(VectorDecides):
        setattr(VectorDecides, _name, None)


if __name__ == "__main__":
    unittest.main()
