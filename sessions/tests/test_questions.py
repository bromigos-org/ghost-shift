"""The question on every waiting card (sessions/questions.py; docs/sessions.md,
"The question a card asks"; EXAMPLE-911): what is decided, the recommended
answer, who it waits on and when it closes, in fixed words per class, and
cards of the same decision grouped with a count. No database."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import questions as Q  # noqa: E402
from agentlib import held as heldmod  # noqa: E402  (the tick's classes)


class Question(unittest.TestCase):
    def test_every_class_of_the_tick_has_fixed_words(self):
        for cls in heldmod.CLASSES:
            if cls == "other":
                continue
            question, recommendation = Q.QUESTIONS[cls]
            self.assertTrue(question.endswith("?"), cls)
            self.assertTrue(recommendation, cls)

    def test_a_classed_card_carries_its_question_who_and_answer(self):
        snap = {"lane": "waiting", "held": {"class": "queued-slots", "words": "at the work-slot limit", "who": "system"}}
        held = Q.held_of("waiting", snap, "queue")
        self.assertEqual((held["class"], held["who"], held["known"]), ("queued-slots", "system", True))
        self.assertEqual(held["question"], "When is a work slot free?")
        self.assertEqual(held["recommendation"], "Nothing to do: it starts when a ghost is free")
        self.assertIsNone(held["expires_at"])
        self.assertTrue(held["on_expiry"].startswith("No closing time"))
        self.assertEqual(held["words"], "at the work-slot limit")

    def test_a_timed_hold_closes_at_its_until(self):
        snap = {"lane": "waiting", "next_actor": "quota", "until": "2026-12-02T18:00:00Z"}
        held = Q.held_of("waiting", snap, "queue")
        self.assertEqual((held["class"], held["who"], held["expires_at"]), ("queued-account", "system", "2026-12-02T18:00:00Z"))
        self.assertIn("resets", held["on_expiry"])
        self.assertIsNone(Q.held_of("waiting", {"until": "soon"}, "queue")["expires_at"], "only a time is a closing time")

    def test_the_ask_gives_the_question_and_its_pick_the_answer(self):
        snap = {"lane": "needs_you", "held": {"class": "stuck", "words": "stuck", "who": "vector"},
                "ask": {"question": "Try again narrower, hand it over, or drop it?",
                        "choices": [{"id": "retry_narrow", "label": "Try again, narrower", "does": "x", "kind": "retry_narrow"}],
                        "pick": {"choice": "retry_narrow", "why": "the reviewer keeps finding problems"}}}
        held = Q.held_of("needs_you", snap)
        self.assertEqual(held["question"], "Try again narrower, hand it over, or drop it?")
        self.assertEqual((held["recommendation"], held["who"]), ("Try again, narrower", "vector"))

    def test_a_founders_stop_is_his_answer_not_vectors(self):
        held = Q.held_of("needs_you", {"held": {"class": "stuck", "who": "founder"}})
        self.assertEqual(held["who"], "founder")
        self.assertNotIn("VECTOR", held["recommendation"])
        self.assertEqual(Q.held_of("needs_you", {})["who"], "founder", "an unclassed card in Needs you is the owner's")
        self.assertEqual(Q.held_of("needs_you", {"owner_level": False, "triage_lane": "lead"}, "vector")["who"], "vector")

    def test_nothing_known_says_so_and_guesses_nothing(self):
        held = Q.held_of("waiting", {"lane": "waiting", "phrase": "Waiting · something odd"}, "queue")
        self.assertEqual((held["class"], held["known"], held["recommendation"]), ("other", False, None))
        self.assertEqual(held["question"], Q.UNKNOWN)
        nobody = Q.held_of("waiting", {"held": {"class": "other", "words": "waiting", "who": "nobody"}}, "queue")
        self.assertEqual((nobody["who"], nobody["known"]), ("nobody", False))
        self.assertIn("VECTOR is offered it", nobody["on_expiry"])
        draft = Q.held_of("needs_you", {"held": {"class": "other", "words": "waiting", "who": "nobody"}})
        self.assertEqual((draft["class"], draft["who"], draft["known"]), ("other", "nobody", False), "the tick's own `other` is never re-guessed")

    def test_unclassed_cards_are_classed_from_their_own_words(self):
        self.assertEqual(Q.held_of("waiting", {"waiting_on": "free_slot"}, "queue")["class"], "queued-slots")
        self.assertEqual(Q.held_of("waiting", {"phrase": "Parked · waits on: ticket ACME-63 done"}, "ticket")["class"], "parked")
        self.assertEqual(Q.held_of("not_yet", {"plain": "Not yet: the sign-in page ships first."}, "ticket")["class"], "parked")
        self.assertEqual(Q.held_of("waiting", {"phrase": "For a builder · it needs a file"}, "builder")["who"], "builder")
        proposal = Q.held_of("proposed", {"lane": "proposed"})
        self.assertEqual((proposal["question"], proposal["who"], proposal["known"]), ("Should this proposal go ahead?", "founder", True))

    def test_only_a_waiting_card_asks(self):
        for lane in ("working", "done", None):
            self.assertIsNone(Q.held_of(lane, {"held": {"class": "review", "who": "reviewer"}}, "reviewer"))

    def test_a_request_card_closes_when_it_expires(self):
        row = {"question": "Pay the invoice?", "options": [{"id": "yes", "label": "Pay it"}, {"id": "no", "label": "Don't"}],
               "recommendation": "yes", "expires_at": "2026-12-03T09:00:00Z"}
        held = Q.for_request(row)
        self.assertEqual((held["question"], held["recommendation"], held["expires_at"], held["who"]),
                         ("Pay the invoice?", "Pay it", "2026-12-03T09:00:00Z", "founder"))
        self.assertEqual(held["on_expiry"], Q.REQUEST_EXPIRY)
        self.assertIsNone(Q.for_request({"question": "Which?", "options": []})["expires_at"])


class Kind(unittest.TestCase):
    def test_every_card_is_one_of_four_kinds(self):
        for cls in [*heldmod.CLASSES, "other"]:
            for who in heldmod.WHO:
                for lane in Q.WAITING_LANES:
                    self.assertIn(Q.kind_of(cls, who, lane), Q.KINDS, (cls, who, lane))

    def test_the_map(self):
        cases = {("needs-file", "vector", "needs_you"): "permission", ("for-builder", "builder", "waiting"): "permission",
                 ("untrusted", "founder", "needs_you"): "permission", ("paused", "founder", "waiting"): "permission",
                 ("review", "reviewer", "waiting"): "review", ("has-pr", "reviewer", "waiting"): "review", ("checks", "system", "waiting"): "review",
                 ("stuck", "vector", "needs_you"): "decision", ("blocked", "founder", "needs_you"): "decision",
                 ("other", "founder", "proposed"): "decision", ("other", "vector", "waiting"): "decision",
                 ("queued-slots", "system", "waiting"): "report", ("parked", "system", "not_yet"): "report", ("other", "nobody", "waiting"): "report"}
        for (cls, who, lane), kind in cases.items():
            self.assertEqual(Q.kind_of(cls, who, lane), kind, (cls, who, lane))

    def test_cards_and_requests_carry_it(self):
        self.assertEqual(Q.held_of("waiting", {"held": {"class": "queued-slots", "who": "system"}}, "queue")["kind"], "report")
        self.assertEqual(Q.held_of("needs_you", {"held": {"class": "stuck", "who": "vector"}})["kind"], "decision")
        self.assertEqual(Q.held_of("proposed", {})["kind"], "decision")
        self.assertEqual(Q.held_of("waiting", {"held": {"class": "needs-file", "who": "vector"}}, "vector")["kind"], "permission")
        self.assertEqual(Q.for_request({"question": "Pay?", "options": []})["kind"], "decision")


class Groups(unittest.TestCase):
    def test_same_person_same_decision_is_one_group_with_a_count(self):
        slots = {"held": {"class": "queued-slots", "who": "system"}}
        cards = [{"session_id": f"ses_{n}", "held": Q.held_of("waiting", slots, "queue")} for n in range(3)]
        cards.append({"session_id": "ses_x", "held": Q.held_of("needs_you", {"held": {"class": "stuck", "who": "vector"}})})
        cards.append({"session_id": "ses_t", "kind": "intake"})            # a tracker card: no question of the store's
        found = Q.groups(cards)
        self.assertEqual([(g["class"], g["who"], g["kind"], g["count"]) for g in found],
                         [("queued-slots", "system", "report", 3), ("stuck", "vector", "decision", 1)])
        self.assertEqual(found[0]["session_ids"], ["ses_0", "ses_1", "ses_2"])
        self.assertEqual(len(cards), 5, "the cards stay separate")

    def test_another_question_is_another_group(self):
        one = Q.held_of("needs_you", {"held": {"class": "blocked", "who": "vector"}, "ask": {"question": "Which colour?", "choices": []}})
        two = Q.held_of("needs_you", {"held": {"class": "blocked", "who": "vector"}, "ask": {"question": "Which size?", "choices": []}})
        self.assertNotEqual(one["group"], two["group"])
        self.assertEqual(len(Q.groups([{"held": one}, {"held": two}])), 2)


if __name__ == "__main__":
    unittest.main()
