"""A ticket beside what the owner decided (lead/deciding.py; docs/lead.md, "A ticket against a decision"), over the stand-in
gateway and broker of the stopped tickets' tests."""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))

import test_lead as T  # noqa: E402
import deciding  # noqa: E402
import sizing  # noqa: E402
from test_unsticking import KEY, reading, ticket  # noqa: E402

RULE = {"id": "CR-7", "kind": "decision", "area": "product", "for": ["vector"], "date": "2026-12-03", "source": "the owner, 2026-12-03",
        "rule": "The mail of a member is sorted by the ghosts, with labels and filters.", "why": "The owner asked for sorted mail in settings."}
OTHER = dict(RULE, id="CR-8", rule="Sorted mail gets labels and filters the member can read.")
TITLE = "Turn off mail sorting with labels and filters"


def said(title="no longer so", text="no longer so", ids=("CR-7",)):
    return json.dumps({"title_does": "Mail is not sorted.", "text_does": "Mail is not sorted.",
                       "decisions": [{"id": i, "wants": "Sorted mail.", "after_title": title, "after_text": text} for i in ids]})


class Deciding(T.Base):
    def setUp(self):
        self.rules, self.stopped, self.sized = [RULE], [ticket(title=TITLE)], []
        super().setUp()
        self.asked = []
        self.lab, self.frontier_says = said(), said()

        def is_beside(body):
            return "decisions the company's owner has already made" in json.dumps(body)

        def local(body):
            if is_beside(body):
                self.asked.append("lab")
                return 200, self.lab
            return 200, json.dumps({"verdict": "whole", "reason": "One outcome in one file.", "duplicate_of": 0, "children": [], "sure": True}) \
                if self.sized else reading()

        def frontier(model, body):
            if is_beside(body):
                self.asked.append("other")
                return 200, self.frontier_says
            return 200, reading()
        self.local, self.frontier = local, frontier

    def answer_broker(self, method, path, body):
        if path == "/v1/lead/feed":
            feed = {"schema": 1, "repos": self.repos, "for_unstick": self.stopped, "size_check": self.sized, "rules": self.rules}
            return 200, json.dumps({"schema": 1, "feeds": [{"business": "example-co", "received_at": "2027-01-15T08:00:00Z", "feed": feed}]}).encode(), \
                "application/json"
        return super().answer_broker(method, path, body)

    def look(self, title=TITLE, text="Switch it off."):
        return self.lead.deciding.look(title, text, KEY)

    def test_code_picks_the_decisions_and_asks_no_model_for_the_rest(self):
        for title in ("Sort the mail with labels and filters", "Turn off the clock on the wall", ""):
            self.assertIsNone(self.look(title))
        self.assertEqual(self.asked, [])
        many = [dict(RULE, id=f"CR-{n}") for n in range(1, 9)]
        self.assertEqual(len(deciding.beside(many, TITLE)), deciding.MOST)

    def test_two_families_that_name_the_same_decision_end_it_and_less_is_a_note(self):
        both, note = {"id": "CR-7", "date": "2026-12-03", "both": True}, {"id": "CR-7", "date": "2026-12-03", "both": False}
        for name, lab, other, rule, wants, asked in (
                ("both", said(), said(), RULE, both, ["lab", "other"]),
                ("the title alone", said(text="still so"), said(), RULE, note, ["lab"]),
                ("the second says no", said(), said("still so", "still so"), RULE, note, ["lab", "other"]),
                ("the second by its title alone", said(), said(text="not about this"), RULE, note, ["lab", "other"]),
                ("the second is no answer", said(), "Yes, it does.", RULE, note, ["lab", "other"]),
                ("not the owner's decision", said(), said(), dict(RULE, source="the system, 2026-12-03, not the owner's words"), note, ["lab"]),
                ("the lab says no", said("still so", "still so"), said(), RULE, None, ["lab"]),
                ("the lab names another", said(ids=("CR-99",)), said(), RULE, None, ["lab"])):
            with self.subTest(name):
                self.setUp()
                self.lab, self.frontier_says, self.rules = lab, other, [rule]
                self.assertEqual((self.look(), self.asked), (wants, asked))

    def test_two_that_name_different_decisions_do_not_agree(self):
        self.rules, self.lab, self.frontier_says = [RULE, OTHER], said(ids=("CR-7",)), said(ids=("CR-8",))
        self.assertFalse(self.look()["both"])

    def test_the_local_models_own_family_is_no_second_reading(self):
        self.lead.gateway.second_reading = lambda *_a: False
        self.assertFalse(self.look()["both"])

    def test_the_lab_reads_a_ticket_once_and_the_second_is_asked_again_until_it_answers(self):
        real, self.lead.gateway.respond = self.lead.gateway.respond, lambda *_a, **_k: None
        self.assertFalse(self.look()["both"])
        self.lead.gateway.respond = real
        self.assertTrue(self.look()["both"])
        self.assertTrue(self.look()["both"])
        self.assertEqual(self.asked, ["lab", "other"])
        self.look(text="Something else now.")
        self.assertEqual(self.asked.count("lab"), 2, "a changed ticket is read again")

    def test_a_stopped_ticket_is_dropped_with_the_decisions_number_and_never_its_words(self):
        from agentlib import decisionnote, groom, stillfound, unstick
        self.lead.unsticking.pass_once()
        (sent,) = self.taken
        self.assertEqual((sent["decision"], self.asked), ("drop", ["lab", "other"]))
        fields, problem = unstick.parse_body("drop", sent["body"], groom.done_shape)
        self.assertEqual((problem, fields["why"]), ("", decisionnote.against("CR-7", "2026-12-03")))
        self.assertIsNone(stillfound.CLAIM_RE.search(fields["why"]), "a decision, not a claim that something is done")
        self.assertNotIn("sorted", sent["body"].lower())
        self.assertEqual(decisionnote.find(fields["why"]), {"id": "CR-7", "date": "2026-12-03", "both": True})

    def test_a_stopped_ticket_that_is_never_dropped_goes_on_and_says_which_decision(self):
        from agentlib import decisionnote
        for moves, lab, both in ((["rule", "narrow"], said(), True), (["rule", "narrow", "drop"], said(text="still so"), False)):
            with self.subTest(both=both):
                self.setUp()
                self.stopped, self.lab = [ticket(title=TITLE, moves=moves)], lab
                self.lead.unsticking.pass_once()
                (sent,) = self.taken
                why = json.loads(sent["body"])["why"]
                self.assertEqual((sent["decision"], decisionnote.find(why)["both"], len(why) <= 300), ("rule", both, True))
                self.assertIn("the code stands", why)

    def test_a_first_start_is_held_as_not_needed_by_two_and_noted_by_one(self):
        from agentlib import decisionnote, sizecheck
        for lab, verdict in ((said(), "not_needed"), (said(text="still so"), "whole")):
            with self.subTest(verdict):
                self.setUp()
                self.lab, self.stopped = lab, []
                self.sized = [{"key": "size/app/12/20261127T195000Z", "kind": "size", "repo": "app", "issue": 12, "title": TITLE, "text": "Switch it off.", "depth": 0,
                               "max_children": 3, "limits": {}, "declared": {}, "similar": [], "candidates": [], "findings": [], "high_risk": False}]
                self.lead.sizing.pass_once()
                (sent,) = self.taken
                answer = sizecheck.parse_answer(sent["body"])
                self.assertEqual((sent["decision"], answer["verdict"]), (verdict, verdict))
                self.assertEqual(decisionnote.find(answer["reason"])["both"], verdict == "not_needed")


if __name__ == "__main__":
    unittest.main()
